"""Behaviour of the shared UI kit (owner-only views, confirm/cancel/timeout, close, pager)."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "main_bot"))

# The OCR stack is heavy and irrelevant here; stub whatever isn't installed.
for _mod in ("cv2", "onnxruntime", "numpy", "pyclipper", "shapely", "shapely.geometry"):
    try:
        __import__(_mod)
    except ImportError:
        sys.modules[_mod] = MagicMock()

from components import kit  # noqa: E402
from components.pagination_view import PaginationView, ClassEmbedStrategy  # noqa: E402

pytestmark = pytest.mark.asyncio


def make_interaction(user_id: int):
    inter = MagicMock()
    inter.user = SimpleNamespace(id=user_id)
    inter.response.send_message = AsyncMock()
    inter.response.edit_message = AsyncMock()
    return inter


def owner(user_id=1):
    return SimpleNamespace(id=user_id)


def button(view, label):
    return next(c for c in view.children if getattr(c, "label", None) == label)


async def test_owner_check_blocks_strangers_with_ephemeral_error():
    view = kit.OwnerView(owner(1))
    stranger = make_interaction(2)
    assert await view.interaction_check(stranger) is False
    kwargs = stranger.response.send_message.call_args.kwargs
    assert kwargs["ephemeral"] is True and kwargs["embed"].color == kit.ERR
    assert await view.interaction_check(make_interaction(1)) is True


async def test_on_timeout_disables_buttons_and_edits_message():
    view = kit.OwnerView(owner())
    view.add_item(kit.CloseButton())
    view.message = MagicMock(edit=AsyncMock())
    await view.on_timeout()
    assert all(c.disabled for c in view.children)
    view.message.edit.assert_awaited_once_with(view=view)


async def test_confirm_true_only_on_explicit_confirm():
    sent = {}

    class Dest:
        async def send(self, **kw):
            sent.update(kw)
            return MagicMock(edit=AsyncMock())

    async def click(label):
        await asyncio.sleep(0)  # let confirm() send the prompt
        view = sent["view"]
        await button(view, label).callback(make_interaction(1))

    t = asyncio.create_task(click("Confirm"))
    assert await kit.confirm(Dest(), owner(1), "Sure?", "text", timeout=5) is True
    await t

    t = asyncio.create_task(click("Cancel"))
    assert await kit.confirm(Dest(), owner(1), "Sure?", "text", timeout=5) is False
    await t


async def test_confirm_times_out_to_false_and_says_so():
    msg = MagicMock(edit=AsyncMock())

    class Dest:
        async def send(self, **kw):
            kw["view"]._start_listening_from_store(MagicMock())  # what a real send does: arms the timeout
            return msg

    assert await kit.confirm(Dest(), owner(1), "Sure?", "text", timeout=0.05,
                             timeout_text="too slow") is False
    await asyncio.sleep(0.05)  # discord.py runs on_timeout as its own task after wait() returns
    embed = msg.edit.call_args.kwargs["embed"]
    assert "too slow" in embed.description and msg.edit.call_args.kwargs["view"] is None


async def test_confirm_ignores_other_users_clicks():
    sent = {}

    class Dest:
        async def send(self, **kw):
            sent.update(kw)
            kw["view"]._start_listening_from_store(MagicMock())
            return MagicMock(edit=AsyncMock())

    async def stranger_then_timeout():
        await asyncio.sleep(0)
        view = sent["view"]
        assert await view.interaction_check(make_interaction(99)) is False  # blocked before callback

    t = asyncio.create_task(stranger_then_timeout())
    assert await kit.confirm(Dest(), owner(1), "Sure?", "text", timeout=0.05) is False
    await t


async def test_close_button_stops_and_clears_view():
    view = kit.OwnerView(owner())
    view.add_item(kit.CloseButton(text="bye"))
    inter = make_interaction(1)
    await view.children[0].callback(inter)
    kwargs = inter.response.edit_message.call_args.kwargs
    assert kwargs["view"] is None and "bye" in kwargs["embed"].description
    assert view.is_finished()


async def test_pagination_buttons_and_close():
    data = [("Mon", [{"name": "A", "time": "09:00-10:00"}]), ("Tue", [{"name": "B", "time": "09:00-10:00"}]),
            ("Wed", [{"name": "C", "time": "09:00-10:00"}])]
    user = SimpleNamespace(id=1, display_name="u", display_avatar=SimpleNamespace(url="http://x/a.png"))
    view = PaginationView(data, ClassEmbedStrategy(), user, user, sep=1)
    assert view.total_pages == 3
    assert view.prev_button.disabled and not view.next_button.disabled
    inter = make_interaction(1)
    await view.next_button.callback(inter)
    await view.next_button.callback(inter)
    assert view.current_page == 2 and view.next_button.disabled and not view.prev_button.disabled
    assert isinstance(inter.response.edit_message.call_args.kwargs["embed"], discord.Embed)
    assert any(isinstance(c, kit.CloseButton) for c in view.children)


async def test_class_schedule_shows_section_only_when_known():
    user = SimpleNamespace(id=1, display_name="u", display_avatar=SimpleNamespace(url="http://x/a.png"))
    lab = {"name": "040613201 COM PROG", "room": "78-621", "professor": "Dr A"}
    day = ("พุธ (Wed)", [{**lab, "time": "10:30-12:30", "section": "L.1"},
                         {**lab, "time": "08:30-10:30", "section": "S.1"},
                         {**lab, "time": "13:00-15:00", "section": ""}])
    text = ClassEmbedStrategy().create_embed([day], 0, 1, user).fields[0].value
    details = [line for line in text.splitlines() if line.startswith("╚")]
    assert details == ["╚ **S.1** | **78-621** | 👨‍🏫 **Dr A**",
                       "╚ **L.1** | **78-621** | 👨‍🏫 **Dr A**",
                       "╚ **78-621** | 👨‍🏫 **Dr A**"]


async def test_class_schedule_day_never_exceeds_discords_field_limit():
    user = SimpleNamespace(id=1, display_name="u", display_avatar=SimpleNamespace(url="http://x/a.png"))
    busy = [{"name": "N" * 100, "time": f"{h:02d}:00-{h + 1:02d}:00", "room": "78-621",
             "professor": "P" * 283, "section": "S.1"} for h in range(8, 12)]
    assert len(ClassEmbedStrategy().create_embed([("Mon", busy)], 0, 1, user).fields[0].value) <= 1024


async def test_result_embeds_use_one_palette():
    assert kit.success("t", "d").color == kit.OK
    assert kit.error(description="x").description.startswith("❌")
    assert kit.warn("t").title.startswith("⚠️")
    assert kit.info("t").footer.text == kit.FOOTER
