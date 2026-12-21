"""Repositories: one small class per domain, all talking to the shared asyncpg pool.

Reads return plain dicts shaped like the old Mongo documents so the cog/view logic
that consumed them stays unchanged.
"""

from __future__ import annotations

from typing import Any, Iterable


class _Repo:
    def __init__(self, database):
        self._database = database

    @property
    def pool(self):
        return self._database.pool


def _rowcount(status: str) -> int:
    """asyncpg returns command tags like 'UPDATE 3' / 'DELETE 0'."""
    try:
        return int(status.rsplit(" ", 1)[-1])
    except ValueError:
        return 0


# --------------------------------------------------------------------------
# guild_config: which channels the bot answers in, and which commands there
# --------------------------------------------------------------------------
class GuildConfigRepo(_Repo):
    async def get(self, guild_id: int) -> dict[str, Any]:
        """{} if the guild has no config, else
        {"mode": str, "allowed_channels": [{"channel_id": str, "cmd_mode": str,
        "allowed_commands": [str]}]}."""
        async with self.pool.acquire() as con:
            row = await con.fetchrow("SELECT mode FROM guild_config WHERE guild_id = $1", int(guild_id))
            if row is None:
                return {}
            channels = await con.fetch(
                """
                SELECT gc.channel_id, gc.cmd_mode,
                       COALESCE(array_agg(c.command ORDER BY c.id) FILTER (WHERE c.id IS NOT NULL), '{}') AS commands
                FROM guild_channel gc
                LEFT JOIN guild_channel_command c ON c.guild_channel_id = gc.id
                WHERE gc.guild_id = $1
                GROUP BY gc.id
                ORDER BY gc.id
                """,
                int(guild_id),
            )
        return {
            "mode": row["mode"],
            "allowed_channels": [
                {
                    "channel_id": str(r["channel_id"]),
                    "cmd_mode": r["cmd_mode"],
                    "allowed_commands": list(r["commands"]),
                }
                for r in channels
            ],
        }

    @staticmethod
    async def _ensure(con, guild_id: int) -> None:
        await con.execute(
            "INSERT INTO guild_config (guild_id) VALUES ($1) ON CONFLICT DO NOTHING", int(guild_id)
        )

    @staticmethod
    async def _insert_commands(con, guild_channel_id: int, commands: Iterable[str]) -> None:
        cmds = list(dict.fromkeys(commands))
        if cmds:
            await con.execute(
                """
                INSERT INTO guild_channel_command (guild_channel_id, command)
                SELECT $1, unnest($2::text[]) ON CONFLICT DO NOTHING
                """,
                guild_channel_id,
                cmds,
            )

    async def add_tnt_user(self, guild_id: int, user_id: int) -> None:
        async with self.pool.acquire() as con, con.transaction():
            await self._ensure(con, guild_id)
            await con.execute(
                "INSERT INTO guild_tnt_user (guild_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                int(guild_id),
                int(user_id),
            )

    async def remove_channel(self, guild_id: int, channel_id: int) -> int | None:
        """Drop a channel entry. Returns how many channels remain, or None if it wasn't listed.
        When the last one goes, the guild falls back to mode 'all'."""
        async with self.pool.acquire() as con, con.transaction():
            deleted = await con.execute(
                "DELETE FROM guild_channel WHERE guild_id = $1 AND channel_id = $2",
                int(guild_id),
                int(channel_id),
            )
            if _rowcount(deleted) == 0:
                return None
            remaining = await con.fetchval("SELECT count(*) FROM guild_channel WHERE guild_id = $1", int(guild_id))
            if remaining == 0:
                await con.execute("UPDATE guild_config SET mode = 'all' WHERE guild_id = $1", int(guild_id))
            return remaining

    async def replace_channels(self, guild_id: int, entries: list[dict[str, Any]]) -> None:
        """Replace the whole channel list (mode untouched)."""
        async with self.pool.acquire() as con, con.transaction():
            await self._ensure(con, guild_id)
            await con.execute("DELETE FROM guild_channel WHERE guild_id = $1", int(guild_id))
            for entry in entries:
                channel_pk = await con.fetchval(
                    """
                    INSERT INTO guild_channel (guild_id, channel_id, cmd_mode) VALUES ($1, $2, $3)
                    ON CONFLICT (guild_id, channel_id) DO UPDATE SET cmd_mode = EXCLUDED.cmd_mode
                    RETURNING id
                    """,
                    int(guild_id),
                    int(entry["channel_id"]),
                    entry.get("cmd_mode", "only"),
                )
                await self._insert_commands(con, channel_pk, entry.get("allowed_commands") or [])

    async def add_channel_command(self, guild_id: int, channel_id: int, command: str) -> None:
        """Allow `command` in the channel, creating a whitelist-only entry for it if needed."""
        async with self.pool.acquire() as con, con.transaction():
            await self._ensure(con, guild_id)
            channel_pk = await con.fetchval(
                """
                INSERT INTO guild_channel (guild_id, channel_id, cmd_mode) VALUES ($1, $2, 'only')
                ON CONFLICT (guild_id, channel_id) DO UPDATE SET guild_id = EXCLUDED.guild_id
                RETURNING id
                """,
                int(guild_id),
                int(channel_id),
            )
            await self._insert_commands(con, channel_pk, [command])

    async def set_channel(self, guild_id: int, channel_id: int, cmd_mode: str, commands: list[str]) -> bool:
        """Create or overwrite one channel's mode + command list. Creating a new entry also
        switches the guild to 'whitelist'. Returns True if the entry already existed."""
        async with self.pool.acquire() as con, con.transaction():
            await self._ensure(con, guild_id)
            channel_pk = await con.fetchval(
                "SELECT id FROM guild_channel WHERE guild_id = $1 AND channel_id = $2",
                int(guild_id),
                int(channel_id),
            )
            existed = channel_pk is not None
            if existed:
                await con.execute("UPDATE guild_channel SET cmd_mode = $2 WHERE id = $1", channel_pk, cmd_mode)
                await con.execute("DELETE FROM guild_channel_command WHERE guild_channel_id = $1", channel_pk)
            else:
                channel_pk = await con.fetchval(
                    "INSERT INTO guild_channel (guild_id, channel_id, cmd_mode) VALUES ($1, $2, $3) RETURNING id",
                    int(guild_id),
                    int(channel_id),
                    cmd_mode,
                )
                await con.execute("UPDATE guild_config SET mode = 'whitelist' WHERE guild_id = $1", int(guild_id))
            await self._insert_commands(con, channel_pk, commands)
            return existed


# --------------------------------------------------------------------------
# command_config: dashboard enable/disable switches
# --------------------------------------------------------------------------
class CommandConfigRepo(_Repo):
    async def disabled_names(self) -> list[str]:
        async with self.pool.acquire() as con:
            rows = await con.fetch("SELECT command_name FROM command_config WHERE NOT enabled")
        return [r["command_name"] for r in rows]


# --------------------------------------------------------------------------
# student_id: KMUTNB student ID per Discord user
# --------------------------------------------------------------------------
class StudentRepo(_Repo):
    async def get(self, user_id: int) -> str | None:
        async with self.pool.acquire() as con:
            return await con.fetchval("SELECT std_id FROM student_id WHERE user_id = $1", int(user_id))

    async def set(self, user_id: int, std_id: str) -> None:
        async with self.pool.acquire() as con:
            await con.execute(
                """
                INSERT INTO student_id (user_id, std_id) VALUES ($1, $2)
                ON CONFLICT (user_id) DO UPDATE SET std_id = EXCLUDED.std_id
                """,
                int(user_id),
                std_id,
            )


# --------------------------------------------------------------------------
# schedule_class: a user's weekly timetable
# --------------------------------------------------------------------------
class ScheduleRepo(_Repo):
    async def get(self, user_id: int) -> dict[str, list[dict[str, str]]] | None:
        """{"Mon": [{"name","time","room","professor","section"}, ...], ...} with only non-empty
        days, or None if the user has no classes at all. `section` is "" when unknown."""
        async with self.pool.acquire() as con:
            rows = await con.fetch(
                """
                SELECT day, name, time_range, room, professor, section
                FROM schedule_class WHERE user_id = $1 ORDER BY id
                """,
                int(user_id),
            )
        if not rows:
            return None
        by_day: dict[str, list[dict[str, str]]] = {}
        for r in rows:
            by_day.setdefault(r["day"], []).append(
                {"name": r["name"], "time": r["time_range"], "room": r["room"],
                 "professor": r["professor"], "section": r["section"]}
            )
        return by_day

    async def add(self, user_id: int, day: str, name: str, time: str, room: str, professor: str,
                  section: str = "") -> None:
        async with self.pool.acquire() as con:
            await con.execute(
                """
                INSERT INTO schedule_class (user_id, day, name, time_range, room, professor, section)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                int(user_id), day, name, time, room, professor, section,
            )

    # A lab course meets twice on one day under the same name, room and professor (S.1 then
    # L.1), so update and delete also need the time to hit the right one.
    async def update(self, user_id: int, day: str, old_name: str, old_time: str,
                     name: str, time: str, room: str, professor: str, section: str) -> bool:
        """Edit the class on `day` called `old_name` at `old_time`."""
        async with self.pool.acquire() as con:
            status = await con.execute(
                """
                UPDATE schedule_class
                SET name = $5, time_range = $6, room = $7, professor = $8, section = $9
                WHERE id = (
                    SELECT id FROM schedule_class
                    WHERE user_id = $1 AND day = $2 AND name = $3 AND time_range = $4
                    ORDER BY id LIMIT 1
                )
                """,
                int(user_id), day, old_name, old_time, name, time, room, professor, section,
            )
        return _rowcount(status) > 0

    async def delete(self, user_id: int, day: str, name: str, time: str, room: str, professor: str) -> int:
        async with self.pool.acquire() as con:
            status = await con.execute(
                """
                DELETE FROM schedule_class
                WHERE user_id = $1 AND day = $2 AND name = $3 AND time_range = $4
                  AND room = $5 AND professor = $6
                """,
                int(user_id), day, name, time, room, professor,
            )
        return _rowcount(status)

    async def delete_all(self, user_id: int) -> int:
        async with self.pool.acquire() as con:
            status = await con.execute(
                "DELETE FROM schedule_class WHERE user_id = $1",
                int(user_id),
            )
        return _rowcount(status)


# --------------------------------------------------------------------------
# easycard
# --------------------------------------------------------------------------
class EasyCardRepo(_Repo):
    async def get(self, guild_id: int, user_id: int) -> str | None:
        async with self.pool.acquire() as con:
            return await con.fetchval(
                "SELECT card_number FROM easycard WHERE guild_id = $1 AND user_id = $2",
                int(guild_id), int(user_id),
            )

    async def set(self, guild_id: int, user_id: int, card_number: str) -> None:
        async with self.pool.acquire() as con:
            await con.execute(
                """
                INSERT INTO easycard (guild_id, user_id, card_number) VALUES ($1, $2, $3)
                ON CONFLICT (guild_id, user_id) DO UPDATE SET card_number = EXCLUDED.card_number
                """,
                int(guild_id), int(user_id), card_number,
            )


# --------------------------------------------------------------------------
# restaurant: the randomizer's choices ('sr' = standard, 'ssr' = special)
# --------------------------------------------------------------------------
class RestaurantRepo(_Repo):
    async def list(self, guild_id: int) -> list[dict[str, str]]:
        async with self.pool.acquire() as con:
            rows = await con.fetch(
                "SELECT name, type FROM restaurant WHERE guild_id = $1 ORDER BY id", int(guild_id)
            )
        return [{"restaurant": r["name"], "type": r["type"]} for r in rows]

    async def exists(self, guild_id: int, name: str, rtype: str) -> bool:
        async with self.pool.acquire() as con:
            return bool(await con.fetchval(
                "SELECT 1 FROM restaurant WHERE guild_id = $1 AND lower(name) = lower($2) AND type = $3",
                int(guild_id), name, rtype,
            ))

    async def add(self, guild_id: int, name: str, rtype: str) -> None:
        async with self.pool.acquire() as con:
            await con.execute(
                "INSERT INTO restaurant (guild_id, name, type) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
                int(guild_id), name, rtype,
            )

    async def delete(self, guild_id: int, name: str) -> int:
        async with self.pool.acquire() as con:
            status = await con.execute(
                "DELETE FROM restaurant WHERE guild_id = $1 AND name = $2", int(guild_id), name
            )
        return _rowcount(status)
