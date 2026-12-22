"""Hermes running bot commands: who they run as, which ones may run, and what must not trigger one.

Messages go in as raw Discord payloads, so discord.py itself works out the author, the mentions and
the replied-to message. Nothing connects to Discord or to a database.
"""

import contextlib
import os
import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from discord.ext import commands

BOT_DIR = Path(__file__).resolve().parent.parent / "main_bot"
SOUL = BOT_DIR.parent / "hermes" / "config" / "SOUL.md"
sys.path.insert(0, str(BOT_DIR))

for _mod in ("cv2", "onnxruntime", "numpy", "pyclipper", "shapely", "shapely.geometry"):
    try:
        __import__(_mod)
    except ImportError:
        sys.modules[_mod] = MagicMock()

os.environ.setdefault("CAPTCHA_WAIT_SECONDS", "1")  # easy_card needs it to load
with patch("dotenv.load_dotenv"):  # a developer's real .env stays out of the tests
    import main as bot_main  # noqa: E402

pytestmark = pytest.mark.asyncio

OWNER, STRANGER, FRIEND, MOCHI, OTHER_BOT = (10**17 + n for n in range(5))
NAMES = {OWNER: "owner", STRANGER: "stranger", FRIEND: "friend", MOCHI: "mochi", OTHER_BOT: "otherbot"}
GUILD, CHANNEL, HEARTBEATS = 1, 2, 1514163672857972757


def user(uid):
    return {"id": str(uid), "username": NAMES[uid], "discriminator": "0", "avatar": None,
            "global_name": None, "bot": uid in (MOCHI, OTHER_BOT)}


def payload(author, content, *, to=None, tags=(), channel=CHANNEL, files=()):
    """One message as Discord sends it. `to` is the payload of the message it replies to."""
    data = {
        "id": "900", "channel_id": str(channel), "guild_id": str(GUILD), "author": user(author),
        "content": content, "timestamp": "2026-12-22T00:00:00+00:00", "edited_timestamp": None,
        "tts": False, "type": 0, "pinned": False, "embeds": [], "mention_everyone": False,
        "mentions": [user(u) for u in tags], "mention_roles": [],
        "attachments": [{"id": "7", "filename": f, "size": 10, "url": "https://x/f",
                         "proxy_url": "https://x/f", "content_type": "image/png"} for f in files],
    }
    if to:
        data.update(type=19, referenced_message=to, message_reference={
            "message_id": to["id"], "channel_id": str(channel), "guild_id": str(GUILD)})
    return data


ASKED = payload(STRANGER, "โมจิ ตารางเรียนวันนี้มีอะไร")


def hermes(content, to=ASKED, tags=(STRANGER,)):
    """A Hermes answer. Discord lists the person replied to among the mentions."""
    return payload(MOCHI, content, to=to, tags=tags)


@contextlib.asynccontextmanager
async def mochi(monkeypatch):
    """The real bot with every cog loaded, sitting in one server."""
    monkeypatch.chdir(BOT_DIR)  # cogs are found relative to the bot's folder
    monkeypatch.setattr(bot_main, "TOKEN", "unused")
    monkeypatch.setattr(bot_main, "DATABASE_URL", "unused")
    async with bot_main.BotInitDB() as bot:
        bot.owner_id = OWNER
        bot.db.guilds.get = AsyncMock(return_value=None)  # no per-channel command rules
        bot.change_presence = AsyncMock()
        state = bot._connection
        state.user = discord.ClientUser(state=state, data=user(MOCHI))
        state._add_guild_from_data({
            "id": str(GUILD), "name": "g", "owner_id": str(OWNER), "member_count": len(NAMES),
            "features": [], "emojis": [], "stickers": [], "premium_tier": 0, "verification_level": 0,
            "default_message_notifications": 0, "explicit_content_filter": 0, "mfa_level": 0,
            "nsfw_level": 0, "preferred_locale": "en-US", "system_channel_flags": 0,
            "roles": [{"id": str(GUILD), "name": "@everyone", "permissions": "0", "position": 0, "color": 0,
                       "hoist": False, "managed": False, "mentionable": False, "flags": 0}],
            "channels": [{"id": str(c), "type": 0, "name": "c", "position": 0, "permission_overwrites": [],
                          "nsfw": False, "parent_id": None} for c in (CHANNEL, HEARTBEATS)],
            "members": [{"user": user(u), "roles": [], "joined_at": "2026-01-01T00:00:00+00:00",
                         "deaf": False, "mute": False, "flags": 0} for u in NAMES],
        })
        await bot.add_cog(bot_main.Core(bot))
        with patch("dotenv.load_dotenv"):
            await bot._load_all_extensions()
        yield bot


async def feed(bot, data):
    channel = bot.get_channel(int(data["channel_id"]))
    await bot.on_message(discord.Message(state=bot._connection, channel=channel, data=data))


async def ran(bot, data):
    """Feed one message and return the context of the command it would run, or None. Permission checks
    and argument parsing are the real ones; only the command body is skipped."""
    contexts = []

    async def invoke(ctx):
        ctx.send = AsyncMock()
        if ctx.command:
            with contextlib.suppress(commands.CommandError):
                await ctx.command.prepare(ctx)
                contexts.append(ctx)

    bot.invoke = invoke
    await feed(bot, data)
    assert len(contexts) < 2, "one command per message"
    return contexts[0] if contexts else None


async def test_asking_for_the_schedule_shows_the_askers_own(monkeypatch):
    async with mochi(monkeypatch) as bot:
        bot.db.schedules.get = AsyncMock(return_value={"Tue": [
            {"name": "040613201 Programming", "time": "08:30-10:30", "room": "78-621", "professor": "-", "section": "S.1"}
        ]})
        sent = AsyncMock()
        monkeypatch.setattr(commands.Context, "send", sent)
        await feed(bot, hermes("ได้เลยค่า~ เปิดตารางให้นะคะ ✨\ntmc"))
    bot.db.schedules.get.assert_awaited_once_with(STRANGER)
    assert "S.1" in sent.call_args.kwargs["embed"].fields[0].value


async def test_runs_as_the_person_replied_to_whoever_the_text_tags(monkeypatch):
    async with mochi(monkeypatch) as bot:
        for tags in ((OWNER, STRANGER), (STRANGER, OWNER), ()):
            ctx = await ran(bot, hermes(f"<@{OWNER}> ลองดูนะคะ\ntmc", tags=tags))
            assert (ctx.command.name, ctx.author.id) == ("myschedule", STRANGER), tags


async def test_the_ways_an_ai_may_write_the_command_line(monkeypatch):
    async with mochi(monkeypatch) as bot:
        for text in ("tmc", "ได้ค่า\n`tmc`", "ได้ค่า\n**tmc**", "ได้ค่า\n```\ntmc\n```", "ได้ค่า\n\ntmc \n",
                     "ได้ค่า\ntmc\n\nดูได้เลยนะคะ~ ✨", "bye\ntmc", "tmc\ntexam"):
            assert (await ran(bot, hermes(text))).command.name == "myschedule", text
        ctx = await ran(bot, hermes("เช็คให้นะคะ\n`twash 2`"))
        assert (ctx.command.name, ctx.args[2]) == ("twash", "2")


async def test_what_must_not_run_anything(monkeypatch):
    deleted = {**hermes("tmc"), "referenced_message": None}
    async with mochi(monkeypatch) as bot:
        for label, data in {
            "second half of a long answer": payload(MOCHI, "tmc"),
            "Mochi's own output, member named 'tmc'": payload(MOCHI, "tmc has been kicked from the thread."),
            "question was deleted": deleted,
            "reply to another bot": hermes("tmc", to=payload(OTHER_BOT, "hi")),
            "another bot replying": payload(OTHER_BOT, "tmc", to=ASKED),
            "command inside a sentence": hermes("พิมพ์ tmc ได้เลยค่ะ"),
            "command in a list": hermes("มีแบบนี้ค่ะ\n- `tmc` ดูตารางเรียน\n- `texam` ดูตารางสอบ"),
            "an acronym, not `tls`": hermes("ใช้อันนี้ค่ะ\nTLS 1.3"),
            "a LaTeX block, not `tex`": hermes("ลองแบบนี้ค่ะ\n```tex\n\\frac{1}{2}\n```"),
            "no text": hermes(""),
        }.items():
            assert await ran(bot, data) is None, label


async def test_only_listed_commands_run_even_for_the_server_owner(monkeypatch):
    async with mochi(monkeypatch) as bot:
        everything = {c.name for c in bot.commands}
        assert bot_main.HERMES_COMMANDS < everything  # also catches a typo in the list
        for name in everything - bot_main.HERMES_COMMANDS:
            assert await ran(bot, hermes(f"t{name}", to=payload(OWNER, "โมจิ"), tags=(OWNER,))) is None, name
        # The owner may type these, so it is the list that stops them above, not a missing permission.
        assert (await ran(bot, payload(OWNER, "tpause"))).command.name == "pause"


async def test_arguments_and_attachments_come_from_the_person_asking(monkeypatch):
    async with mochi(monkeypatch) as bot:
        bot.db.schedules.get = AsyncMock(return_value=None)
        monkeypatch.setattr(commands.Context, "send", AsyncMock())
        # Pinging Mochi to ask must not turn into "Mochi's schedule".
        asked = payload(STRANGER, f"<@{MOCHI}> ตารางของ friend มีอะไร", tags=(MOCHI,))
        await feed(bot, hermes("ได้ค่า\ntmc fri", to=asked))
        bot.db.schedules.get.assert_awaited_once_with(FRIEND)

        asked = payload(STRANGER, "โมจิ เพิ่มตารางจากรูปนี้หน่อย", files=("reg.png",))
        ctx = await ran(bot, hermes("ได้ค่า\ntaddclassimage", to=asked))
        assert [a.filename for a in ctx.args if isinstance(a, discord.Attachment)] == ["reg.png"]


async def test_heartbeats_and_typed_commands_still_work(monkeypatch):
    async with mochi(monkeypatch) as bot:
        monitor = bot.get_cog("HeartbeatMonitor")
        assert monitor.last_heartbeat is None
        assert await ran(bot, payload(MOCHI, "💓", channel=HEARTBEATS)) is None
        assert monitor.last_heartbeat is not None

        ctx = await ran(bot, payload(STRANGER, "tmc"))
        assert (ctx.command.name, ctx.author.id) == ("myschedule", STRANGER)
        assert await ran(bot, payload(STRANGER, "tpause")) is None


async def test_hermes_is_only_taught_commands_it_may_run(monkeypatch):
    section = SOUL.read_text(encoding="utf-8").split("## 🤖", 1)[1].split("\n---", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")]
    async with mochi(monkeypatch) as bot:
        taught = {bot.get_command(name).name for name in re.findall(r"`t([a-z]+)", "\n".join(rows))}
    assert "myschedule" in taught
    assert taught <= bot_main.HERMES_COMMANDS
