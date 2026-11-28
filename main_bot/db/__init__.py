"""PostgreSQL access layer for the bot (asyncpg)."""

from __future__ import annotations

from pathlib import Path

import asyncpg

from .repos import (
    CommandConfigRepo,
    EasyCardRepo,
    GuildConfigRepo,
    RestaurantRepo,
    ScheduleRepo,
    StudentRepo,
)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class Database:
    """Owns the connection pool and exposes one repository per domain."""

    def __init__(self, dsn: str, *, max_size: int = 10):
        self._dsn = dsn
        self._max_size = max_size
        self.pool: asyncpg.Pool | None = None
        self.guilds = GuildConfigRepo(self)
        self.commands = CommandConfigRepo(self)
        self.students = StudentRepo(self)
        self.schedules = ScheduleRepo(self)
        self.easycards = EasyCardRepo(self)
        self.restaurants = RestaurantRepo(self)

    async def connect(self) -> None:
        self.pool = await asyncpg.create_pool(
            self._dsn, min_size=1, max_size=self._max_size, command_timeout=30
        )
        await self.apply_schema()

    async def apply_schema(self) -> None:
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        async with self.pool.acquire() as con:
            # Several instances (dev + prod) may boot at once; serialise DDL.
            async with con.transaction():
                await con.execute("SELECT pg_advisory_xact_lock(727274)")
                await con.execute(sql)

    async def ping(self) -> None:
        async with self.pool.acquire() as con:
            await con.execute("SELECT 1")

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None
