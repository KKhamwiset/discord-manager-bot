"""Repository tests against a real PostgreSQL.

    TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:54329/mochi_test pytest tests

Skipped when TEST_DATABASE_URL is unset. The tables are wiped before every test, so
point it at a scratch database, never a real one.
"""

import os

import pytest
import pytest_asyncio

from main_bot.db import Database

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

TABLES = (
    "guild_config, guild_tnt_user, guild_channel, guild_channel_command, command_config, "
    "student_id, authorized_user, schedule_class, easycard, restaurant"
)


@pytest_asyncio.fixture
async def db():
    database = Database(URL, max_size=3)
    await database.connect()
    async with database.pool.acquire() as con:
        await con.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    yield database
    await database.close()


@pytest.mark.asyncio
async def test_schema_is_idempotent(db):
    await db.apply_schema()
    await db.apply_schema()
    await db.ping()


@pytest.mark.asyncio
async def test_guild_config_lifecycle(db):
    g = db.guilds
    assert await g.get(1) == {}

    # new channel -> guild flips to whitelist
    assert await g.set_channel(1, 10, "only", ["ping", "help"]) is False
    cfg = await g.get(1)
    assert cfg["mode"] == "whitelist"
    assert cfg["allowed_channels"] == [
        {"channel_id": "10", "cmd_mode": "only", "allowed_commands": ["ping", "help"]}
    ]

    # overwrite in place
    assert await g.set_channel(1, 10, "exclude", ["xdd"]) is True
    assert (await g.get(1))["allowed_channels"][0]["allowed_commands"] == ["xdd"]

    # command-add creates a channel entry, then is idempotent per command
    await g.add_channel_command(1, 20, "ping")
    await g.add_channel_command(1, 20, "ping")
    await g.add_channel_command(1, 20, "info")
    chans = {c["channel_id"]: c for c in (await g.get(1))["allowed_channels"]}
    assert chans["20"]["cmd_mode"] == "only" and chans["20"]["allowed_commands"] == ["ping", "info"]

    # command-allow-all replaces the list wholesale
    await g.replace_channels(1, [
        {"channel_id": "30", "cmd_mode": "all"},
        {"channel_id": "31", "cmd_mode": "only", "allowed_commands": ["a", "b"]},
    ])
    assert [c["channel_id"] for c in (await g.get(1))["allowed_channels"]] == ["30", "31"]

    # removing the last channel falls back to mode 'all'
    assert await g.remove_channel(1, 999) is None
    assert await g.remove_channel(1, 30) == 1
    assert (await g.get(1))["mode"] == "whitelist"
    assert await g.remove_channel(1, 31) == 0
    cfg = await g.get(1)
    assert cfg["mode"] == "all" and cfg["allowed_channels"] == []

    await g.add_tnt_user(1, 5)
    await g.add_tnt_user(1, 5)  # idempotent


@pytest.mark.asyncio
async def test_schedule_crud(db):
    s = db.schedules
    assert await s.get(7) is None
    await s.add(7, "Mon", "CS101 Intro", "09:00-12:00", "72-405", "Dr A")
    await s.add(7, "Mon", "CS102 Data", "13:00-15:00", "72-406", "Dr B")
    await s.add(7, "Wed", "CS101 Intro", "09:00-12:00", "72-405", "Dr A")
    await s.add(8, "Mon", "Other user", "09:00-10:00", "-", "-")

    got = await s.get(7)
    assert list(got) == ["Mon", "Wed"]
    assert [c["name"] for c in got["Mon"]] == ["CS101 Intro", "CS102 Data"]
    assert got["Mon"][0] == {
        "name": "CS101 Intro", "time": "09:00-12:00", "room": "72-405", "professor": "Dr A"
    }

    assert await s.update(7, "Mon", "CS101 Intro", "CS101 Renamed", "10:00-12:00", "1-111", "Dr Z") is True
    assert await s.update(7, "Mon", "nope", "x", "x", "x", "x") is False
    got = await s.get(7)
    assert got["Mon"][0]["name"] == "CS101 Renamed"
    assert got["Wed"][0]["name"] == "CS101 Intro"  # other day untouched

    assert await s.delete(7, "Mon", "CS102 Data", "72-406", "Dr B") == 1
    assert await s.delete(7, "Mon", "CS102 Data", "72-406", "Dr B") == 0
    assert (await s.get(8))["Mon"][0]["name"] == "Other user"


@pytest.mark.asyncio
async def test_students_easycards_commands(db):
    assert await db.students.get(1) is None
    await db.students.set(1, "6501")
    await db.students.set(1, "6502")
    assert await db.students.get(1) == "6502"

    assert await db.easycards.get(1, 2) is None
    await db.easycards.set(1, 2, "1234567890")
    await db.easycards.set(1, 2, "0987654321")
    assert await db.easycards.get(1, 2) == "0987654321"
    assert await db.easycards.get(9, 2) is None  # scoped per guild

    async with db.pool.acquire() as con:
        await con.execute(
            "INSERT INTO command_config (command_name, enabled) VALUES ('a', false), ('b', true)"
        )
    assert await db.commands.disabled_names() == ["a"]


@pytest.mark.asyncio
async def test_restaurants(db):
    r = db.restaurants
    await r.add(1, "Pad Thai", "sr")
    await r.add(1, "pad thai", "sr")  # same name, different case: collapses
    await r.add(1, "Pad Thai", "ssr")  # same name, other list: allowed
    assert await r.exists(1, "PAD THAI", "sr") is True
    assert await r.exists(1, "Pad Thai", "ssr") is True
    assert await r.exists(2, "Pad Thai", "sr") is False
    assert [(i["restaurant"], i["type"]) for i in await r.list(1)] == [("Pad Thai", "sr"), ("Pad Thai", "ssr")]

    assert await r.delete(1, "pad thai") == 0  # delete is exact-name, like the old $pull
    assert await r.delete(1, "Pad Thai") == 2
    assert await r.list(1) == []
