"""Tests for the spatial OCR timetable parser and /addclassimage offline flow."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "main_bot"))

for _mod in ("cv2", "onnxruntime", "numpy", "pyclipper", "shapely", "shapely.geometry"):
    try:
        __import__(_mod)
    except ImportError:
        sys.modules[_mod] = MagicMock()

from ocr.engine import OcrLine  # noqa: E402
from ocr.table_parser import parse_schedule_table  # noqa: E402
from ocr.class_schedule_parser import parse_classtime  # noqa: E402
from components.schedule_components import (  # noqa: E402
    AddClassModal,
    ConfirmDeleteAllView,
    DelClassView,
    OcrFallbackView,
    OcrReviewView,
    ResolvedCourse,
    _clean_section,
    build_ocr_review_embed,
    delSubjectSelect,
    editSubjectSelect,
    generate_options,
    write_course_to_schedule,
)
from cogs.academic.schedule import Schedule, _validate_year_semester, MAX_OCR_IMAGE_BYTES  # noqa: E402
import discord  # noqa: E402
from discord.ext import commands  # noqa: E402


def _line(x1: int, y1: int, x2: int, y2: int, text: str, conf: float = 0.95) -> OcrLine:
    return OcrLine(
        text=text,
        confidence=conf,
        det_score=0.95,
        box=[(x1, y1), (x2, y1), (x2, y2), (x1, y2)],
    )


def _sample_reg_table_lines() -> list[OcrLine]:
    """Mirrors real ThaiOCREngine output on a KMUTNB 4-row registration table screenshot."""
    return [
        # Header row
        _line(18, 10, 57, 24, "รหัสวิชา"),
        _line(74, 10, 156, 24, "ดอนเรียนรายวิชา"),
        _line(415, 12, 518, 23, "หน่วยกิตอาจารย์ผู้สอน"),
        _line(689, 10, 745, 24, "วันเวลาเรียน"),
        _line(769, 9, 794, 25, "ห้อง"),
        _line(813, 12, 874, 23, "สอบกลางภาค"),
        _line(888, 12, 948, 23, "สอบปลายภาค"),
        _line(964, 11, 1008, 25, "หมายเหตุ"),
        # Row 1
        _line(5, 30, 55, 46, "040613113"),
        _line(88, 31, 104, 45, "S.1"),
        _line(123, 33, 310, 44, "ระเบียบวิธีวิจัยเบื้องตันทางวิทยาการคอมพิวเตอร์"),
        _line(416, 33, 625, 44, "3(3-O-6)Y ผู้ช่วยศาสตราจารย์ ตร.ธรรศฎภณ สุระศักดิ์"),
        _line(690, 33, 756, 44, "S.1 อ.09:00-12:00"),
        _line(769, 33, 803, 45, "75-1203"),
        _line(814, 34, 862, 45, "12 ม.ค. 2570"),
        _line(887, 31, 940, 46, "26 มี.ค. 2570"),
        _line(123, 46, 371, 57, "Introduction to Research Methods in Computer Science"),
        _line(812, 46, 876, 57, "เวลา 16.30-1930"),
        _line(888, 46, 952, 57, "เวลา 13:00-16:00"),
        # Row 2 (section column misread as "5.2", class time has "S.2")
        _line(6, 63, 62, 79, "080203908"),
        _line(87, 64, 105, 77, "5.2"),
        _line(123, 66, 298, 76, "การพัฒนาคุณภาพชีวิตในการทำงานและสังคม"),
        _line(416, 66, 607, 77, "3(3-O-6) รองศาสตราจารย์ ดรสักรินทร์ อยู่ผ่อง"),
        _line(690, 66, 757, 77, "S.2 พ.13:00-16:00"),
        _line(769, 66, 799, 77, "72-401"),
        _line(814, 66, 862, 77, "14 ม.ค. 2570"),
        _line(123, 79, 376, 90, "Development of Quality of Life in Work and Socialization"),
        _line(813, 79, 877, 90, "เวลา 13:00-15:00"),
        # Row 3 ("ศ." misread as "ค.", room has letter "46-B503")
        _line(5, 96, 60, 112, "080303103"),
        _line(87, 97, 105, 110, "54"),
        _line(123, 98, 263, 109, "จิตวิทยาเพื่อความสุขในการดำรงชีวิต"),
        _line(416, 99, 576, 110, "3(3-O-6)อาจารย์ ตร.ภราดี บุตรศักดิ์ศรี"),
        _line(690, 99, 759, 110, "S4 ค.09:00-12:00"),
        _line(770, 99, 807, 110, "46-B503"),
        _line(123, 112, 242, 123, "Psychology for Happy Life"),
        # Row 4
        _line(6, 129, 60, 144, "080303601"),
        _line(87, 130, 104, 144, "S.3"),
        _line(123, 132, 179, 143, "มนุษยสัมพันธ์"),
        _line(416, 132, 661, 143, "3(3-O-6)Y รองศาสตราจารย์ ดร.ปิ่นกนก วงศ์ปิ่นเพ็ชร์ พิบูลแถว"),
        _line(690, 132, 755, 143, "S3 ศ.13:00-16:00"),
        _line(770, 132, 798, 144, "78-313"),
        _line(123, 145, 199, 156, "Human Relations"),
    ]


def test_parse_full_kmutnb_table():
    courses = parse_schedule_table(_sample_reg_table_lines())
    assert len(courses) == 4

    c1, c2, c3, c4 = courses
    assert c1.course_code == "040613113"
    assert c1.section == "1"
    assert c1.name_th.startswith("ระเบียบวิธีวิจัย")
    assert c1.name_en.startswith("Introduction to Research")
    assert c1.professor == "ผู้ช่วยศาสตราจารย์ ดร.ธรรศฎภณ สุระศักดิ์"
    assert len(c1.meetings) == 1
    assert (c1.meetings[0].day_en, c1.meetings[0].start_time, c1.meetings[0].end_time, c1.meetings[0].room) == (
        "Tue", "09:00", "12:00", "75-1203"
    )

    assert c2.course_code == "080203908"
    assert c2.section == "2"
    assert c2.professor == "รองศาสตราจารย์ ดร.สักรินทร์ อยู่ผ่อง"
    assert (c2.meetings[0].day_en, c2.meetings[0].start_time, c2.meetings[0].room) == ("Wed", "13:00", "72-401")

    # "ค." OCR lookalike resolves to Friday ("ศ.") and alphanumeric room "46-B503" is preserved
    assert c3.course_code == "080303103"
    assert c3.section == "4"
    assert c3.professor == "อาจารย์ ดร.ภราดี บุตรศักดิ์ศรี"
    assert (c3.meetings[0].day_en, c3.meetings[0].room) == ("Fri", "46-B503")
    cc3 = c3.to_course_class()
    parsed_meetings = parse_classtime(cc3.classtime)
    assert len(parsed_meetings) == 1
    assert parsed_meetings[0].room == "46-B503"
    assert parsed_meetings[0].day_en == "Fri"

    assert c4.course_code == "080303601"
    assert c4.section == "3"
    assert c4.name_th == "มนุษยสัมพันธ์"
    assert (c4.meetings[0].day_en, c4.meetings[0].room) == ("Fri", "78-313")


def test_parse_multi_meeting_row_pairs_rooms_by_y():
    lines = [
        _line(5, 30, 60, 46, "040613201"),
        _line(85, 30, 105, 45, "S.1"),
        _line(120, 30, 260, 44, "โครงสร้างข้อมูล"),
        _line(415, 30, 560, 44, "3(2-2-5) อาจารย์ ดร.สมชาย"),
        _line(690, 30, 760, 44, "S.1 จ.09:00-11:00"),
        _line(770, 30, 810, 44, "78-615"),
        _line(690, 50, 760, 64, "L.1 พฤ.13:00-15:00"),
        _line(770, 50, 810, 64, "78-618/1"),
    ]
    courses = parse_schedule_table(lines)
    assert len(courses) == 1
    m = courses[0].meetings
    assert len(m) == 2
    assert (m[0].day_en, m[0].start_time, m[0].room) == ("Mon", "09:00", "78-615")
    assert (m[1].day_en, m[1].start_time, m[1].room) == ("Thu", "13:00", "78-618/1")


def test_parse_without_header_still_skips_exam_times_and_normalizes_fuzzy_code():
    lines = [
        _line(5, 30, 60, 46, "O40613113"),
        _line(120, 30, 250, 44, "วิชาทดสอบ"),
        _line(690, 30, 760, 44, "S.1 อ.09:00-12:00"),
        _line(770, 30, 805, 44, "75-1203"),
        _line(820, 30, 880, 44, "12 ม.ค. 2570"),
        _line(820, 48, 885, 60, "เวลา 13:00-16:00"),
    ]
    courses = parse_schedule_table(lines)
    assert len(courses) == 1
    assert courses[0].course_code == "040613113"
    assert len(courses[0].meetings) == 1
    assert courses[0].meetings[0].start_time == "09:00"


def test_parse_code_only_layout_returns_course_without_schedule():
    lines = [_line(10, 10, 120, 26, "040613113 S.2")]
    courses = parse_schedule_table(lines)
    assert len(courses) == 1
    assert courses[0].course_code == "040613113"
    assert courses[0].section == "2"
    assert courses[0].has_schedule is False


@pytest.mark.asyncio
async def test_add_class_image_logs_ocr_and_resolves_from_ocr_when_api_403(capsys):
    bot = MagicMock()
    bot.db.schedules = MagicMock()
    bot.db.schedules.get = AsyncMock(return_value=None)
    bot.db.schedules.add = AsyncMock()

    cog = Schedule(bot)
    fake_engine = MagicMock()
    fake_engine.read_bytes.return_value = _sample_reg_table_lines()
    cog._ocr_engine = fake_engine
    cog._kmutnb.fetch_courses_by_code = AsyncMock(side_effect=RuntimeError("HTTP 403"))

    ctx = MagicMock()
    ctx.author = SimpleNamespace(id=42, __str__=lambda self: "tester#0001")
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    attachment = MagicMock()
    attachment.content_type = "image/png"
    attachment.filename = "timetable.png"
    attachment.size = 1024
    attachment.read = AsyncMock(return_value=b"fake-png")

    await cog.add_class_image.callback(cog, ctx, attachment)

    captured = capsys.readouterr().out
    assert "[OCR] /addclassimage" in captured
    assert "040613113" in captured
    assert "[OCR PARSED]" in captured
    assert "KMUTNB API unavailable" in captured

    # Short-circuited after the first API error (not called 4 times)
    assert cog._kmutnb.fetch_courses_by_code.await_count == 1

    # Sent the OcrReviewView directly with all 4 courses resolved from OCR
    ctx.send.assert_awaited_once()
    kwargs = ctx.send.call_args.kwargs
    view = kwargs["view"]
    embed = kwargs["embed"]
    assert len(view.resolved) == 4
    assert all(r.from_ocr for r in view.resolved)
    assert "อ่านจากภาพตารางโดยตรง" in embed.description

    # Writing one OCR course saves room 46-B503 cleanly
    assert await write_course_to_schedule(bot.db.schedules, 42, view.resolved[2].course) == (1, 0, 0)
    bot.db.schedules.add.assert_awaited_once()
    args = bot.db.schedules.add.call_args.args
    assert args[1] == "Fri"
    assert args[3] == "09:00-12:00"
    assert args[4] == "46-B503"
    assert args[6] == "S.4"


LAB = "040613201 COMPUTER PROGRAMMING I"


def _lab_course():
    """A lab course as the Reg API returns it: lecture and lab back to back, one name and room."""
    from kmutnb_api import CourseClass
    return CourseClass.from_raw({
        "coursecode": "040613201", "coursename": "COMPUTER PROGRAMMING I", "sectioncode": "1",
        "classtime": "S.1 พ. 08:30-10:30<br>  ห้อง 78-621<br>L.1 พ. 10:30-12:30<br>  ห้อง 78-621",
    })


def _schedule_db(**days):
    return MagicMock(get=AsyncMock(return_value=days or None), add=AsyncMock(), update=AsyncMock(), delete=AsyncMock())


@pytest.mark.asyncio
async def test_import_saves_each_meetings_own_section():
    db = _schedule_db()
    assert await write_course_to_schedule(db, 42, _lab_course()) == (2, 0, 0)
    assert [(c.args[3], c.args[6]) for c in db.add.await_args_list] == [("08:30-10:30", "S.1"), ("10:30-12:30", "L.1")]


@pytest.mark.asyncio
async def test_import_leaves_section_blank_when_ocr_could_not_read_one():
    lines = [_line(5, 30, 60, 46, "040613113"), _line(120, 30, 250, 44, "วิชาทดสอบ"),
             _line(690, 30, 760, 44, "อ.09:00-12:00")]
    db = _schedule_db()
    assert await write_course_to_schedule(db, 42, parse_schedule_table(lines)[0].to_course_class()) == (1, 0, 0)
    assert db.add.await_args.args[6] == ""


@pytest.mark.asyncio
async def test_reimport_fills_missing_section_without_duplicating_or_overwriting():
    # Saved before sections existed, under the Thai name OCR read off the screenshot
    thai = "040613201 การเขียนโปรแกรมคอมพิวเตอร์ 1"
    db = _schedule_db(Wed=[
        {"name": thai, "time": "08:30-10:30", "room": "78-621", "professor": "Dr A", "section": ""},
        {"name": thai, "time": "10:30-12:30", "room": "78-621", "professor": "Dr A", "section": "L.9"},
    ])
    assert await write_course_to_schedule(db, 42, _lab_course()) == (0, 1, 1)
    db.add.assert_not_awaited()
    db.update.assert_awaited_once_with(
        42, "Wed", thai, "08:30-10:30", thai, "08:30-10:30", "78-621", "Dr A", "S.1"
    )


@pytest.mark.asyncio
async def test_editing_or_deleting_the_lab_targets_the_lab_not_the_lecture():
    row = {"name": LAB, "room": "78-621", "professor": "อาจารย์ ดร.ชื่อยาวมาก " * 10}
    db = _schedule_db(Wed=[{**row, "time": "08:30-10:30", "section": "S.1"},
                           {**row, "time": "10:30-12:30", "section": "L.1"}])
    author = SimpleNamespace(id=42, guild=SimpleNamespace(id=1))
    options = await generate_options(db, 1, 42)
    assert [o.description for o in options] == ["พุธ S.1 08:30-10:30 - ห้อง 78-621", "พุธ L.1 10:30-12:30 - ห้อง 78-621"]

    def pick(select_cls):
        select = select_cls(db, author, options)
        select._values = [options[1].value]
        inter = MagicMock(user=author)
        inter.response.send_modal = AsyncMock()
        inter.response.send_message = AsyncMock()
        inter.response.edit_message = AsyncMock()
        inter.message.edit = AsyncMock()
        return select, inter

    select, inter = pick(editSubjectSelect)
    await select.callback(inter)
    modal = inter.response.send_modal.await_args.args[0]
    assert len(modal.children) == 5  # Discord's limit
    assert modal.section_input.default == "L.1"
    assert len(modal.prof_input.default) <= modal.prof_input.max_length
    for item in modal.children:
        item._value = item.default
    modal.section_input._value = "l2"
    await modal.on_submit(inter)
    args = db.update.await_args.args
    assert (args[3], args[8]) == ("10:30-12:30", "L.2")

    select, inter = pick(delSubjectSelect)
    await select.callback(inter)
    confirm_view = inter.response.send_message.await_args.kwargs["view"]
    await confirm_view.confirm.callback(inter)
    assert db.delete.await_args.args[3] == "10:30-12:30"


@pytest.mark.parametrize("typed, saved", [
    ("1", "S.1"), ("s1", "S.1"), ("S.12", "S.12"), (" l. 3 ", "L.3"), ("", ""), ("-", ""), ("ภาคค่ำ", "ภาคค่ำ"),
])
def test_clean_section(typed, saved):
    assert _clean_section(typed) == saved


@pytest.mark.asyncio
async def test_manual_add_after_unreadable_screenshot_keeps_the_section_ocr_read():
    author = SimpleNamespace(id=42)
    db = _schedule_db()
    cand = parse_schedule_table([_line(10, 10, 120, 26, "040613113 S.2")])[0]
    day_select = OcrFallbackView(author, db, [cand]).children[0]
    day_select._values = ["จันทร์"]
    inter = MagicMock(user=author)
    inter.response.send_modal = AsyncMock()
    inter.response.send_message = AsyncMock()
    inter.message.edit = AsyncMock()
    await day_select.callback(inter)
    modal = inter.response.send_modal.await_args.args[0]
    assert isinstance(modal, AddClassModal) and len(modal.children) == 5
    assert (modal.subject_input.default, modal.section_input.default) == ("040613113", "S.2")

    for item, value in zip(modal.children, ("09:00-12:00", "040613113", "72-405", "-", "S.2")):
        item._value = value
    await modal.on_submit(inter)
    db.add.assert_awaited_once_with(42, "Mon", "040613113", "09:00-12:00", "72-405", "-", "S.2")


def test_validate_year_semester():
    assert _validate_year_semester("2569", "2") == ("2569", "2", None)
    assert _validate_year_semester("2026", "1")[2] is not None  # Gregorian rejected
    assert _validate_year_semester("abcd", "1")[2] is not None
    assert _validate_year_semester("2569", "4")[2] is not None


@pytest.mark.asyncio
async def test_add_class_image_rejects_oversized_or_empty_image():
    bot = MagicMock()
    bot.db.schedules = MagicMock()
    cog = Schedule(bot)

    ctx = MagicMock()
    ctx.send = AsyncMock()
    ctx.defer = AsyncMock()

    big = MagicMock(content_type="image/png", filename="big.png", size=MAX_OCR_IMAGE_BYTES + 1)
    await cog.add_class_image.callback(cog, ctx, big)
    ctx.defer.assert_not_awaited()
    assert "ไฟล์ใหญ่เกินไป" in ctx.send.call_args.kwargs["embed"].title

    ctx.send.reset_mock()
    empty = MagicMock(content_type="image/png", filename="empty.png", size=0)
    await cog.add_class_image.callback(cog, ctx, empty)
    assert "ไฟล์ว่างเปล่า" in ctx.send.call_args.kwargs["embed"].title


@pytest.mark.asyncio
async def test_cog_command_error_handles_missing_attachment():
    cog = Schedule(MagicMock())
    ctx = MagicMock()
    ctx.send = AsyncMock()
    param = MagicMock()
    param.name = "image"
    await cog.cog_command_error(ctx, commands.MissingRequiredAttachment(param))
    ctx.send.assert_awaited_once()
    assert "กรุณาแนบไฟล์รูปภาพ" in ctx.send.call_args.kwargs["embed"].title


@pytest.mark.asyncio
async def test_edit_class_handles_empty_schedule():
    bot = MagicMock()
    bot.db.schedules = MagicMock()
    bot.db.schedules.get = AsyncMock(return_value=None)
    cog = Schedule(bot)

    ctx = MagicMock()
    ctx.guild = SimpleNamespace(id=1)
    ctx.author = SimpleNamespace(id=42)
    ctx.send = AsyncMock()

    await cog.edit_class_info.callback(cog, ctx)
    ctx.send.assert_awaited_once()
    assert "ยังไม่มีตารางเรียน" in ctx.send.call_args.args[0]


@pytest.mark.asyncio
async def test_del_class_view_delete_all_confirm_and_cancel():
    db = MagicMock()
    db.get = AsyncMock(return_value={"Mon": [{"name": "A"}, {"name": "B"}], "Tue": [{"name": "C"}]})
    db.delete_all = AsyncMock(return_value=3)

    author = SimpleNamespace(id=42)
    selector = delSubjectSelect(db, author, [discord.SelectOption(label="A", value="Mon-A")])
    view = DelClassView(author, db, selector)

    del_all_btn = next(c for c in view.children if getattr(c, "label", None) == "ลบวิชาทั้งหมด")
    orig_msg = MagicMock(edit=AsyncMock())
    inter = MagicMock()
    inter.user = author
    inter.message = orig_msg
    inter.response.send_message = AsyncMock()

    await del_all_btn.callback(inter)
    inter.response.send_message.assert_awaited_once()
    confirm_view = inter.response.send_message.call_args.kwargs["view"]
    assert isinstance(confirm_view, ConfirmDeleteAllView)
    assert "3 คาบ" in inter.response.send_message.call_args.kwargs["embed"].description

    # Cancel should NOT delete anything
    cancel_btn = next(c for c in confirm_view.children if getattr(c, "label", None) == "ยกเลิก")
    cancel_inter = MagicMock(user=author)
    cancel_inter.response.edit_message = AsyncMock()
    await cancel_btn.callback(cancel_inter)
    db.delete_all.assert_not_awaited()

    # Confirm should wipe all classes and update both messages
    confirm_view2 = ConfirmDeleteAllView(db, 42, 3, orig_msg)
    confirm_btn = next(c for c in confirm_view2.children if getattr(c, "label", None) == "ยืนยันลบทั้งหมด")
    ok_inter = MagicMock(user=author)
    ok_inter.response.edit_message = AsyncMock()
    await confirm_btn.callback(ok_inter)
    db.delete_all.assert_awaited_once_with(42)
    ok_inter.response.edit_message.assert_awaited_once()
    orig_msg.edit.assert_awaited_once()


@pytest.mark.asyncio
async def test_ocr_review_view_reports_db_write_failure_cleanly():
    courses = parse_schedule_table(_sample_reg_table_lines())[:2]
    resolved = [ResolvedCourse(c.to_course_class(), c.source_text, from_ocr=True) for c in courses]

    db = MagicMock()
    db.get = AsyncMock(side_effect=[None, RuntimeError("db down")])
    db.add = AsyncMock()

    author = SimpleNamespace(id=42)
    view = OcrReviewView(author, db, resolved, [], [])
    confirm_btn = next(c for c in view.children if getattr(c, "label", None) == "ยืนยันเพิ่มลงตาราง")

    inter = MagicMock(user=author)
    inter.response.edit_message = AsyncMock()
    inter.edit_original_response = AsyncMock()

    await confirm_btn.callback(inter)
    content = inter.edit_original_response.call_args.kwargs["content"]
    assert "เพิ่มแล้ว 1 วิชา" in content
    assert "บันทึกไม่สำเร็จ (1 วิชา)" in content
    assert courses[1].course_code in content


def test_parse_hyphen_time_separator_and_column_boundary():
    lines = [
        _line(18, 10, 57, 24, "รหัสวิชา"),
        _line(415, 12, 518, 23, "หน่วยกิตอาจารย์ผู้สอน"),
        _line(689, 10, 745, 24, "วันเวลาเรียน"),
        _line(769, 9, 794, 25, "ห้อง"),
        _line(5, 96, 60, 112, "080303103"),
        _line(87, 97, 105, 110, "S.4"),
        _line(123, 98, 263, 109, "จิตวิทยาเพื่อความสุขในการดำรงชีวิต"),
        _line(416, 99, 576, 110, "3(3-0-6) อาจารย์ ดร.ภราดี บุตรศักดิ์ศรี"),
        _line(690, 99, 759, 110, "S.4 ศ.09:00-12-00"),
        _line(770, 99, 807, 110, "46-B503"),
    ]
    courses = parse_schedule_table(lines)
    assert len(courses) == 1
    c = courses[0]
    assert c.professor == "อาจารย์ ดร.ภราดี บุตรศักดิ์ศรี"
    assert len(c.meetings) == 1
    assert (c.meetings[0].day_en, c.meetings[0].start_time, c.meetings[0].end_time, c.meetings[0].room) == (
        "Fri", "09:00", "12:00", "46-B503"
    )


@pytest.mark.asyncio
async def test_add_class_image_auto_switches_semester_when_guessed_term_mismatches():
    from kmutnb_api import CourseClass

    bot = MagicMock()
    bot.db.schedules = MagicMock()
    cog = Schedule(bot)

    fake_engine = MagicMock()
    fake_engine.read_bytes.return_value = _sample_reg_table_lines()
    cog._ocr_engine = fake_engine

    def _cc(code, sec, name, classtime):
        return CourseClass(
            classid=1, coursecode=code, coursename=name, sectioncode=sec,
            totalseat=50, enrollseat=10, classstatusdes="", classinstructorname="",
            classtime=classtime, classexam="", courseunit="", campusname="", levelname="", raw={},
        )

    # Semester 1 has conflicting times (Mon 17:00-20:00, Wed 09:00-12:00); Semester 2 matches all 4
    async def fake_fetch(year, sem, code):
        if sem == "1":
            return {
                "040613113": [],
                "080203908": [_cc("080203908", "2", "WRONG TERM", "S.2 จ. 17:00-20:00<br>ห้อง 31-1102B")],
                "080303103": [_cc("080303103", "4", "PSYCH", "S.4 ศ. 09:00-12:00<br>ห้อง 31-1103B")],
                "080303601": [_cc("080303601", "3", "WRONG TERM", "S.3 พ. 09:00-12:00<br>ห้อง 31-1104B")],
            }[code]
        return {
            "040613113": [_cc("040613113", "1", "RESEARCH", "S.1 อ. 09:00-12:00<br>ห้อง 75-1203")],
            "080203908": [_cc("080203908", "2", "QUALITY LIFE", "S.2 พ. 13:00-16:00<br>ห้อง 72-401")],
            "080303103": [_cc("080303103", "4", "PSYCH", "S.4 ศ. 09:00-12:00<br>ห้อง 46-B503")],
            "080303601": [_cc("080303601", "3", "HUMAN REL", "S.3 ศ. 13:00-16:00<br>ห้อง 78-313")],
        }[code]

    cog._kmutnb.fetch_courses_by_code = AsyncMock(side_effect=fake_fetch)

    ctx = MagicMock()
    ctx.author = SimpleNamespace(id=42, __str__=lambda self: "tester#0001")
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    attachment = MagicMock(content_type="image/png", filename="t.png", size=1024)
    attachment.read = AsyncMock(return_value=b"fake")

    # Omit semester -> guesses semester "1", auto-switches to semester "2"
    await cog.add_class_image.callback(cog, ctx, attachment, year="2569", semester=None)

    view = ctx.send.call_args.kwargs["view"]
    assert len(view.resolved) == 4
    rooms = {r.course.coursecode: parse_classtime(r.course.classtime)[0].room for r in view.resolved}
    assert rooms == {
        "040613113": "75-1203",
        "080203908": "72-401",
        "080303103": "46-B503",
        "080303601": "78-313",
    }
    assert all(not r.from_ocr for r in view.resolved)


def test_course_class_from_raw_extracts_instructor_list():
    from kmutnb_api import CourseClass
    from ocr.class_schedule_parser import format_instructors

    raw = {
        "classid": 1,
        "coursecode": "040613113",
        "coursename": "RESEARCH METHODS IN COMP SCI",
        "sectioncode": "1",
        "classinstructorname": None,
        "instructor": [
            {"prefixname": "ผู้ช่วยศาสตราจารย์ ดร.", "officername": "ธรรศฎภณ", "officersurname": "สุระศักดิ์"},
            {"prefixname": "อาจารย์", "officername": "สมชาย", "officersurname": "ใจดี"},
        ],
    }
    cc = CourseClass.from_raw(raw)
    assert format_instructors(cc.classinstructorname) == (
        "ผู้ช่วยศาสตราจารย์ ดร.ธรรศฎภณ สุระศักดิ์, อาจารย์ สมชาย ใจดี"
    )
