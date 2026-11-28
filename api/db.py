"""PostgreSQL access for the dashboard API (psycopg 3, sync).

The bot creates/owns the schema (main_bot/db/schema.sql) on startup; this module only
reads and writes the tables the dashboard needs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


class Database:
    def __init__(self, url: str, *, max_size: int = 10):
        # open=False + explicit open() so a bad URL fails at startup, not on first request.
        self.pool = ConnectionPool(
            url, min_size=1, max_size=max_size, kwargs={"row_factory": dict_row}, open=False
        )
        self.pool.open(wait=True, timeout=10)

    def close(self) -> None:
        self.pool.close()

    # ---- guild_config (dashboard channel editor) ----
    def list_allowed_channels(self, guild_id: int) -> list[dict[str, Any]]:
        with self.pool.connection() as con:
            rows = con.execute(
                """
                SELECT gc.channel_id, gc.cmd_mode,
                       COALESCE(array_agg(c.command ORDER BY c.id) FILTER (WHERE c.id IS NOT NULL), '{}') AS commands
                FROM guild_channel gc
                LEFT JOIN guild_channel_command c ON c.guild_channel_id = gc.id
                WHERE gc.guild_id = %s
                GROUP BY gc.id
                ORDER BY gc.id
                """,
                (guild_id,),
            ).fetchall()
        return [
            {"channel_id": str(r["channel_id"]), "cmd_mode": r["cmd_mode"], "allowed_commands": list(r["commands"])}
            for r in rows
        ]

    def add_channel_command(self, guild_id: int, channel_id: int, command: str) -> bool:
        """True if the command was newly added to an existing channel entry."""
        with self.pool.connection() as con:
            cur = con.execute(
                """
                INSERT INTO guild_channel_command (guild_channel_id, command)
                SELECT id, %s FROM guild_channel WHERE guild_id = %s AND channel_id = %s
                ON CONFLICT DO NOTHING
                """,
                (command, guild_id, channel_id),
            )
            return cur.rowcount > 0

    def remove_channel_command(self, guild_id: int, channel_id: int, command: str) -> bool:
        """True if the command was removed from the channel entry."""
        with self.pool.connection() as con:
            cur = con.execute(
                """
                DELETE FROM guild_channel_command
                WHERE command = %s
                  AND guild_channel_id = (SELECT id FROM guild_channel WHERE guild_id = %s AND channel_id = %s)
                """,
                (command, guild_id, channel_id),
            )
            return cur.rowcount > 0

    # ---- command_config (enable/disable switches) ----
    def command_states(self) -> dict[str, bool]:
        with self.pool.connection() as con:
            rows = con.execute("SELECT command_name, enabled FROM command_config").fetchall()
        return {r["command_name"]: r["enabled"] for r in rows}

    def set_command_enabled(self, command_name: str, enabled: bool, updated_by: str) -> None:
        with self.pool.connection() as con:
            con.execute(
                """
                INSERT INTO command_config (command_name, enabled, updated_by, updated_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (command_name) DO UPDATE
                SET enabled = EXCLUDED.enabled, updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at
                """,
                (command_name, enabled, str(updated_by), datetime.now(timezone.utc)),
            )
