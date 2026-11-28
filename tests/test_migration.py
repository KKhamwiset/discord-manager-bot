"""Mongo -> Postgres migration script, run against mongomock + a real PostgreSQL.

    TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:54329/mochi_test pytest tests
"""

import importlib.util
import os
import sys
from datetime import datetime
from pathlib import Path

import mongomock
import psycopg
import pytest

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate_mongo_to_postgres.py"
spec = importlib.util.spec_from_file_location("migrate_script", SCRIPT)
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)


@pytest.fixture
def mongo(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setattr(migrate, "MongoClient", lambda *a, **k: client)
    db = client["src"]
    db["guild_config"].insert_many([
        {"_id": "111", "mode": "whitelist", "tnt_allowed_users": ["5", "5", "6"], "allowed_channels": [
            {"channel_id": "10", "cmd_mode": "only", "allowed_commands": ["ping", "ping", "help"]},
            {"channel_id": "10", "cmd_mode": "all", "allowed_commands": []},   # duplicate channel
            {"channel_id": "oops", "cmd_mode": "all"},                          # bad id
            {"channel_id": "11", "cmd_mode": "exclude", "allowed_commands": ["xdd"]},
        ]},
        {"_id": "222"},  # no mode / channels at all
    ])
    db["command_config"].insert_many([
        {"command_name": "a", "enabled": False, "updated_by": "u1", "updated_at": datetime(2026, 1, 2)},
        {"command_name": "b", "enabled": True},
        {"enabled": True},  # no name -> skipped
    ])
    db["std_id"].insert_many([
        {"user_id": 1, "std_id": "6501"},
        {"guild_id": "111", "member_id": [{"user_id": 1, "std_id": "OLD"}, {"user_id": 2, "std_id": "6502"}]},
    ])
    db["schedules"].insert_many([
        {"user_id": 1, "Mon": [
            {"name": "CS101", "time": "09:00-12:00", "room": "72-405", "professor": "A"},
            {"name": "CS102", "time": "13:00-14:00"},   # room/prof default
            {"name": "broken"},                          # no time -> skipped
        ], "Tue": [], "Fri": [{"name": "CS103", "time": "08:00-09:00", "room": "-", "professor": "-"}]},
        {"user_id": 2},
        # legacy aggregate: nested lists of per-user docs
        {"guild_id": "111", "schedules": [[{"user_id": 3, "Sun": [
            {"name": "CS201", "time": "10:00-11:00", "room": "-", "professor": "-"}]}]]},
    ])
    db["easycard"].insert_one({"guild_id": "111", "easycards": [
        {"user_id": "1", "card_number": "1234567890"}, {"user_id": "1", "card_number": "dup"},
        {"user_id": "2", "card_number": "1234567890123456"},
    ]})
    db["restaurant_choices"].insert_one({"guild_id": "111", "restaurant": [
        {"restaurant": "Pad Thai", "type": "sr"}, {"restaurant": "pad thai", "type": "sr"},
        {"restaurant": "Sushi", "type": "ssr"}, {"restaurant": "bad", "type": "zzz"},
    ]})
    db["authorize_user"].insert_one({"guild_id": "111", "user_id": ["7", "8", "7"]})
    db["homework"].insert_one({"legacy": True})  # unmigrated collection is reported, not fatal
    return db


def run(*extra):
    sys.argv = ["migrate", "--mongo-uri", "mongodb://ignored", "--mongo-db", "src",
                "--database-url", URL, *extra]
    return migrate.main()


def counts():
    with psycopg.connect(URL) as con:
        return {
            t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in migrate.TARGET_TABLES
        }


def test_full_migration_force_and_dry_run(mongo, capsys):
    assert run("--force", "--dry-run") == 0
    assert sum(counts().values()) == 0, "dry run must not write anything"

    assert run("--force") == 0
    assert counts() == {
        "guild_config": 2, "guild_tnt_user": 2, "guild_channel": 2, "guild_channel_command": 3,
        "command_config": 2, "student_id": 2, "authorized_user": 2, "schedule_class": 4, "easycard": 2, "restaurant": 2,
    }
    out = capsys.readouterr().out
    assert "MISMATCH" not in out
    assert "homework" in out  # reported as not migrated

    with psycopg.connect(URL) as con:
        assert con.execute("SELECT std_id FROM student_id WHERE user_id = 1").fetchone()[0] == "6501"  # flat shape wins
        assert con.execute("SELECT mode FROM guild_config WHERE guild_id = 222").fetchone()[0] == "all"
        assert con.execute(
            "SELECT room, professor FROM schedule_class WHERE name = 'CS102'"
        ).fetchone() == ("ไม่ระบุ", "ไม่ระบุ")
        assert con.execute("SELECT enabled FROM command_config WHERE command_name = 'a'").fetchone()[0] is False

    # source is untouched
    assert mongo["guild_config"].count_documents({}) == 2


def test_refuses_to_overwrite_without_force(mongo):
    assert run("--force") == 0
    before = counts()
    assert run() == 2
    assert counts() == before
