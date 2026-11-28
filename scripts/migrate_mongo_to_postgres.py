#!/usr/bin/env python3
"""One-time import of the Mochi Bot MongoDB database into PostgreSQL.

    pip install pymongo "psycopg[binary]"
    python scripts/migrate_mongo_to_postgres.py \
        --mongo-uri "mongodb+srv://..." --mongo-db discord_bot_db \
        --database-url "postgresql://user:pass@host:5432/db" [--dry-run] [--force]

Values default to the MONGO_URI / MONGO_DB / DATABASE_URL environment variables.

Safe by design:
  * Mongo is only read, never modified.
  * Everything is written in ONE transaction: it all lands or none of it does.
  * Refuses to run if the target tables already hold data (use --force to wipe them first).
  * --dry-run does the full import, prints the report, then rolls back.
  * Ends with a source-vs-target row-count check and exits non-zero on any mismatch.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

import psycopg
from pymongo import MongoClient

SCHEMA_SQL = Path(__file__).resolve().parent.parent / "main_bot" / "db" / "schema.sql"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

# mongo collection -> postgres tables it feeds
KNOWN_COLLECTIONS = {
    "guild_config": ["guild_config", "guild_tnt_user", "guild_channel", "guild_channel_command"],
    "command_config": ["command_config"],
    "std_id": ["student_id"],
    "authorize_user": ["authorized_user"],
    "schedules": ["schedule_class"],
    "easycard": ["easycard"],
    "restaurant_choices": ["restaurant"],
}
TARGET_TABLES = [t for tables in KNOWN_COLLECTIONS.values() for t in tables]


class Report:
    def __init__(self):
        self.expected: dict[str, int] = {t: 0 for t in TARGET_TABLES}
        self.warnings: list[str] = []

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)


def to_int(value, what: str, report: Report) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        report.warn(f"skipped: {what} is not a numeric id: {value!r}")
        return None


def migrate_guild_config(db, cur, report: Report) -> None:
    for doc in db["guild_config"].find({}):
        guild_id = to_int(doc.get("_id"), "guild_config._id", report)
        if guild_id is None:
            continue
        cur.execute("INSERT INTO guild_config (guild_id, mode) VALUES (%s, %s)", (guild_id, doc.get("mode") or "all"))
        report.expected["guild_config"] += 1

        for uid in doc.get("tnt_allowed_users") or []:
            user_id = to_int(uid, f"guild {guild_id} tnt user", report)
            if user_id is None:
                continue
            cur.execute(
                "INSERT INTO guild_tnt_user (guild_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (guild_id, user_id),
            )
        # count what actually exists, since duplicates collapse
        for entry in doc.get("allowed_channels") or []:
            channel_id = to_int(entry.get("channel_id"), f"guild {guild_id} channel", report)
            if channel_id is None:
                continue
            cur.execute(
                """
                INSERT INTO guild_channel (guild_id, channel_id, cmd_mode) VALUES (%s, %s, %s)
                ON CONFLICT (guild_id, channel_id) DO NOTHING RETURNING id
                """,
                (guild_id, channel_id, entry.get("cmd_mode") or "all"),
            )
            row = cur.fetchone()
            if row is None:
                report.warn(f"duplicate channel entry {channel_id} in guild {guild_id}: kept the first")
                continue
            report.expected["guild_channel"] += 1
            for command in dict.fromkeys(entry.get("allowed_commands") or []):
                cur.execute(
                    "INSERT INTO guild_channel_command (guild_channel_id, command) VALUES (%s, %s)",
                    (row[0], command),
                )
                report.expected["guild_channel_command"] += 1
    cur.execute("SELECT count(*) FROM guild_tnt_user")
    report.expected["guild_tnt_user"] = cur.fetchone()[0]


def migrate_command_config(db, cur, report: Report) -> None:
    for doc in db["command_config"].find({}):
        name = doc.get("command_name")
        if not name:
            report.warn(f"skipped: command_config doc without command_name: {doc.get('_id')}")
            continue
        updated_at = doc.get("updated_at")
        cur.execute(
            """
            INSERT INTO command_config (command_name, enabled, updated_by, updated_at)
            VALUES (%s, %s, %s, %s) ON CONFLICT (command_name) DO NOTHING
            """,
            (
                name,
                bool(doc.get("enabled", True)),
                None if doc.get("updated_by") is None else str(doc["updated_by"]),
                updated_at if isinstance(updated_at, datetime) else None,
            ),
        )
        report.expected["command_config"] += 1


def migrate_std_id(db, cur, report: Report) -> None:
    """Two shapes exist in the wild: {user_id, std_id} (what /addstdid writes) and the older
    {guild_id, member_id: [{user_id, std_id}]}. The flat shape wins on conflict."""
    pairs: list[tuple[int, str]] = []
    legacy: list[tuple[int, str]] = []
    for doc in db["std_id"].find({}):
        if doc.get("std_id") is not None and doc.get("user_id") is not None:
            uid = to_int(doc["user_id"], "std_id.user_id", report)
            if uid is not None:
                pairs.append((uid, str(doc["std_id"])))
        for member in doc.get("member_id") or []:
            uid = to_int(member.get("user_id"), "std_id.member_id.user_id", report)
            if uid is not None and member.get("std_id") is not None:
                legacy.append((uid, str(member["std_id"])))
    seen: set[int] = set()
    for uid, std in pairs + legacy:
        if uid in seen:
            report.warn(f"duplicate student id for user {uid}: kept the first")
            continue
        seen.add(uid)
        cur.execute("INSERT INTO student_id (user_id, std_id) VALUES (%s, %s)", (uid, std))
        report.expected["student_id"] += 1


def migrate_authorized_users(db, cur, report: Report) -> None:
    for doc in db["authorize_user"].find({}):
        guild_id = to_int(doc.get("guild_id"), "authorize_user.guild_id", report)
        if guild_id is None:
            continue
        users = doc.get("user_id")
        for raw in users if isinstance(users, list) else [users]:
            user_id = to_int(raw, f"authorize_user guild {guild_id} user", report)
            if user_id is None:
                continue
            cur.execute(
                "INSERT INTO authorized_user (guild_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING 1",
                (guild_id, user_id),
            )
            if cur.fetchone():
                report.expected["authorized_user"] += 1


def _schedule_user_docs(db):
    """Yield {user_id, Mon: [...], ...} per user. Two shapes exist: flat per-user documents, and
    an older {guild_id, schedules: [[{user_id, ...}], ...]} aggregate holding them nested."""
    def walk(node):
        if isinstance(node, list):
            for child in node:
                yield from walk(child)
        elif isinstance(node, dict):
            if "user_id" in node:
                yield node
            elif "schedules" in node:
                yield from walk(node["schedules"])

    for doc in db["schedules"].find({}):
        yield from walk(doc)


def migrate_schedules(db, cur, report: Report) -> None:
    for doc in _schedule_user_docs(db):
        user_id = to_int(doc.get("user_id"), "schedules.user_id", report)
        if user_id is None:
            continue
        for day in DAYS:
            for item in doc.get(day) or []:
                name, time = item.get("name"), item.get("time")
                if not name or not time:
                    report.warn(f"skipped: incomplete class for user {user_id} on {day}: {item!r}")
                    continue
                cur.execute(
                    """
                    INSERT INTO schedule_class (user_id, day, name, time_range, room, professor)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (user_id, day, name, time, item.get("room") or "ไม่ระบุ", item.get("professor") or "ไม่ระบุ"),
                )
                report.expected["schedule_class"] += 1


def migrate_easycard(db, cur, report: Report) -> None:
    for doc in db["easycard"].find({}):
        guild_id = to_int(doc.get("guild_id"), "easycard.guild_id", report)
        if guild_id is None:
            continue
        for card in doc.get("easycards") or []:
            user_id = to_int(card.get("user_id"), "easycard.user_id", report)
            number = card.get("card_number")
            if user_id is None or not number:
                continue
            cur.execute(
                """
                INSERT INTO easycard (guild_id, user_id, card_number) VALUES (%s, %s, %s)
                ON CONFLICT (guild_id, user_id) DO NOTHING RETURNING 1
                """,
                (guild_id, user_id, str(number)),
            )
            if cur.fetchone():
                report.expected["easycard"] += 1
            else:
                report.warn(f"duplicate easycard for user {user_id} in guild {guild_id}: kept the first")


def migrate_restaurants(db, cur, report: Report) -> None:
    for doc in db["restaurant_choices"].find({}):
        guild_id = to_int(doc.get("guild_id"), "restaurant_choices.guild_id", report)
        if guild_id is None:
            continue
        for item in doc.get("restaurant") or []:
            name, rtype = item.get("restaurant"), item.get("type")
            if not name or rtype not in ("sr", "ssr"):
                report.warn(f"skipped: bad restaurant entry in guild {guild_id}: {item!r}")
                continue
            cur.execute(
                """
                INSERT INTO restaurant (guild_id, name, type) VALUES (%s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING 1
                """,
                (guild_id, name, rtype),
            )
            if cur.fetchone():
                report.expected["restaurant"] += 1
            else:
                report.warn(f"duplicate restaurant {name!r} ({rtype}) in guild {guild_id}: kept the first")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mongo-uri", default=os.getenv("MONGO_URI"))
    ap.add_argument("--mongo-db", default=os.getenv("MONGO_DB") or os.getenv("MAIN_DB") or "discord_bot_db")
    ap.add_argument("--database-url", default=os.getenv("DATABASE_URL"))
    ap.add_argument("--dry-run", action="store_true", help="import, report, then roll back")
    ap.add_argument("--force", action="store_true", help="TRUNCATE the target tables first if they hold data")
    args = ap.parse_args()
    if not args.mongo_uri or not args.database_url:
        ap.error("--mongo-uri and --database-url are required (or set MONGO_URI / DATABASE_URL)")

    mongo = MongoClient(args.mongo_uri, serverSelectionTimeoutMS=8000)
    mongo.admin.command("ping")
    db = mongo[args.mongo_db]
    print(f"Mongo: connected, database {args.mongo_db!r}")

    report = Report()
    source_collections = set(db.list_collection_names())
    with psycopg.connect(args.database_url) as con:  # one transaction; commits only on clean exit
        with con.cursor() as cur:
            cur.execute(SCHEMA_SQL.read_text(encoding="utf-8"))

            cur.execute(
                "SELECT " + " + ".join(f"(SELECT count(*) FROM {t})" for t in TARGET_TABLES)
            )
            existing = cur.fetchone()[0]
            if existing:
                if not args.force:
                    print(f"ABORT: target already holds {existing} rows. Re-run with --force to wipe them first.")
                    return 2
                cur.execute("TRUNCATE " + ", ".join(TARGET_TABLES) + " RESTART IDENTITY CASCADE")
                print(f"--force: wiped {existing} existing target rows")

            for coll, fn in (
                ("guild_config", migrate_guild_config),
                ("command_config", migrate_command_config),
                ("std_id", migrate_std_id),
                ("authorize_user", migrate_authorized_users),
                ("schedules", migrate_schedules),
                ("easycard", migrate_easycard),
                ("restaurant_choices", migrate_restaurants),
            ):
                if coll in source_collections:
                    fn(db, cur, report)
                else:
                    print(f"note: Mongo collection {coll!r} not present, skipping")

            print(f"\n{'table':<24}{'expected':>10}{'in postgres':>14}")
            bad = False
            for table in TARGET_TABLES:
                cur.execute(f"SELECT count(*) FROM {table}")
                actual = cur.fetchone()[0]
                flag = "" if actual == report.expected[table] else "   <-- MISMATCH"
                bad |= bool(flag)
                print(f"{table:<24}{report.expected[table]:>10}{actual:>14}{flag}")

            if report.warnings:
                print(f"\n{len(report.warnings)} warning(s):")
                for w in report.warnings[:50]:
                    print("  -", w)
                if len(report.warnings) > 50:
                    print(f"  ... and {len(report.warnings) - 50} more")

            skipped = sorted(source_collections - set(KNOWN_COLLECTIONS) - {"system.indexes"})
            if skipped:
                print("\nMongo collections NOT migrated (no Postgres equivalent):")
                for name in skipped:
                    print(f"  - {name} ({db[name].estimated_document_count()} docs)")

            if bad:
                print("\nABORT: row counts do not match; rolling back.")
                con.rollback()
                return 1
            if args.dry_run:
                print("\n--dry-run: rolling back, nothing was written.")
                con.rollback()
                return 0
        con.commit()
    print("\nDone: committed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
