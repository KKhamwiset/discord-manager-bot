"""Spatial OCR parser for KMUTNB timetable / registration table screenshots.

Groups OCR lines into course rows anchored by 9-digit KMUTNB course codes,
then extracts section, Thai/English subject names, instructor, class meeting
day/time, and room from each row using bounding-box layout + pattern matching.

Works both when the KMUTNB Reg API is reachable (providing course_code +
section) and when it is unreachable (producing complete CourseClass objects
directly from the screenshot).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from kmutnb_api import CourseClass
from .class_schedule_parser import DAY_ABBR_TO_EN, DAY_ABBR_TO_TH
from .engine import OcrLine

# Exact 9-digit course code, or 9-char OCR token with O/o/I/l lookalikes (>= 7 real digits).
_EXACT_CODE_RE = re.compile(r"\b(\d{9})\b")
_FUZZY_CODE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([0-9OoIl]{9})(?![A-Za-z0-9])")
_CODE_TRANS = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"})

# Standalone section token in the "ตอนเรียน" column or next to a course code.
_EXPLICIT_SECTION_RE = re.compile(r"\b([SLsl])\.?\s*(\d{1,2})\b")
_STANDALONE_SECTION_RE = re.compile(r"^(?:([SLsl5])\.?\s*)?(\d{1,2})$")

# Credit expression like "3(3-0-6)" or OCR'd "3(3-O-6)Y" (trailing dropdown arrow icon).
_CREDIT_PREFIX_RE = re.compile(
    r"^\d\s*\(\s*\d+\s*[-–]\s*[\dOo]\s*[-–]\s*\d+\s*\)\s*(?:[A-Za-z▶►▸>•»]\s*)?"
)
_CREDIT_ONLY_RE = re.compile(
    r"^\d\s*\(\s*\d+\s*[-–]\s*[\dOo]\s*[-–]\s*\d+\s*\)\s*[A-Za-z▶►▸>•»]?$"
)

# Academic title prefixes for instructor detection when not merged with credits.
_PROF_TITLE_RE = re.compile(
    r"^(?:ผู้ช่วยศาสตราจารย์|รองศาสตราจารย์|ศาสตราจารย์|อาจารย์|ผศ\.|รศ\.|ศ\.|ดร\.|ตร\.|Prof\.|Dr\.)"
)

# Thai weekday abbreviations + common OCR confusion ("ค." for "ศ.").
_DAY_TOKEN_MAP = {
    "จ": "จ.", "จ.": "จ.",
    "อ": "อ.", "อ.": "อ.",
    "พ": "พ.", "พ.": "พ.",
    "พฤ": "พฤ.", "พฤ.": "พฤ.",
    "ศ": "ศ.", "ศ.": "ศ.",
    "ค": "ศ.", "ค.": "ศ.",
    "ส": "ส.", "ส.": "ส.",
    "อา": "อา.", "อา.": "อา.",
}

_CLASS_TIME_RE = re.compile(
    r"(?:(?P<sec_prefix>[SLsl5])\.?\s*(?P<sec_num>\d{1,2})\s+)?"
    r"(?P<day>พฤ\.?|อา\.?|[จอพศคส]\.?)\s*"
    r"(?P<sh>\d{1,2})[:.\-](?P<sm>\d{2})\s*[-–]\s*(?P<eh>\d{1,2})[:.\-](?P<em>\d{2})"
)

# Room codes like 75-1203, 72-401, 46-B503, 81-415/1, B1-201.
_ROOM_CELL_RE = re.compile(
    r"^(?:ห้อง\s*)?([A-Za-z]?\d{1,3}-[A-Za-z0-9]{2,6}(?:/[A-Za-z0-9]+)?)$"
)

# Exam date / exam time cells to exclude from class scheduling.
_EXAM_DATE_RE = re.compile(
    r"\d{1,2}\s*(?:ม\.ค|ก\.พ|มี\.ค|มิ\.ค|เม\.ย|พ\.ค|มิ\.ย|ก\.ค|ส\.ค|ก\.ย|ต\.ค|พ\.ย|ธ\.ค)"
)
_EXAM_TIME_ONLY_RE = re.compile(r"^เวลา\s*\d")

_THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")


@dataclass
class ParsedMeeting:
    section: str          # e.g. "S.1", "L.1", or ""
    day_abbr: str         # canonical Thai abbr e.g. "อ.", "พ.", "ศ."
    day_en: str           # "Mon" .. "Sun"
    day_th: str           # "จันทร์" .. "อาทิตย์"
    start_time: str       # "09:00"
    end_time: str         # "12:00"
    room: str = "-"       # e.g. "75-1203", "46-B503", or "-"


@dataclass
class ParsedCourse:
    course_code: str
    section: Optional[str] = None         # digits only e.g. "1" (matches KmutnbClient)
    section_label: str = ""               # e.g. "S.1"
    name_th: str = ""
    name_en: str = ""
    professor: str = ""
    meetings: List[ParsedMeeting] = field(default_factory=list)
    source_text: str = ""
    confidence: float = 0.0

    @property
    def has_schedule(self) -> bool:
        return bool(self.meetings)

    @property
    def display_name(self) -> str:
        return (self.name_th or self.name_en).strip()

    def to_course_class(self) -> CourseClass:
        """Convert into a CourseClass so existing review/write components can consume it."""
        classtime_parts = []
        for m in self.meetings:
            sec = m.section or self.section_label or "S.1"
            classtime_parts.append(
                f"{sec} {m.day_abbr} {m.start_time}-{m.end_time}<br>ห้อง {m.room or '-'}"
            )
        return CourseClass(
            classid=0,
            coursecode=self.course_code,
            coursename=self.display_name,
            sectioncode=self.section or "",
            totalseat=0,
            enrollseat=0,
            classstatusdes="OCR",
            classinstructorname=self.professor or "-",
            classtime="<br>".join(classtime_parts),
            classexam="",
            courseunit="",
            campusname="",
            levelname="",
            raw={"source": "ocr", "name_th": self.name_th, "name_en": self.name_en},
        )


@dataclass
class _LineBox:
    line: OcrLine
    x_min: float
    y_min: float
    x_max: float
    y_max: float

    @property
    def x_center(self) -> float:
        return (self.x_min + self.x_max) / 2.0

    @property
    def y_center(self) -> float:
        return (self.y_min + self.y_max) / 2.0

    @property
    def height(self) -> float:
        return max(self.y_max - self.y_min, 1.0)


def _wrap_line(line: OcrLine) -> _LineBox:
    if line.box:
        xs = [p[0] for p in line.box]
        ys = [p[1] for p in line.box]
        return _LineBox(line=line, x_min=float(min(xs)), y_min=float(min(ys)),
                        x_max=float(max(xs)), y_max=float(max(ys)))
    return _LineBox(line=line, x_min=0.0, y_min=0.0, x_max=0.0, y_max=0.0)


def _extract_course_code(text: str) -> Optional[str]:
    m = _EXACT_CODE_RE.search(text)
    if m:
        return m.group(1)
    for fm in _FUZZY_CODE_TOKEN_RE.finditer(text):
        token = fm.group(1)
        if sum(ch.isdigit() for ch in token) >= 7:
            normalized = token.translate(_CODE_TRANS)
            if normalized.isdigit():
                return normalized
    return None


def _clean_professor(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip(" -:|•▶►▸>")
    # Common OCR confusion in Thai doctoral title ("ตร." -> "ดร.")
    cleaned = re.sub(r"(^|\s)ตร\.", r"\1ดร.", cleaned)
    cleaned = re.sub(r"(^|\s)ดร([^\s.])", r"\1ดร.\2", cleaned)
    return cleaned.strip()


def _parse_class_time_token(text: str) -> List[Tuple[str, Optional[str], ParsedMeeting]]:
    """Return list of (section_label, section_digits, ParsedMeeting) found in one text cell."""
    found: List[Tuple[str, Optional[str], ParsedMeeting]] = []
    for m in _CLASS_TIME_RE.finditer(text):
        sh, sm, eh, em = int(m.group("sh")), int(m.group("sm")), int(m.group("eh")), int(m.group("em"))
        if not (0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm <= 59 and 0 <= em <= 59):
            continue
        day_abbr = _DAY_TOKEN_MAP.get(m.group("day"))
        if not day_abbr:
            continue
        sec_prefix = m.group("sec_prefix")
        sec_num = m.group("sec_num")
        if sec_prefix and sec_num:
            norm_prefix = "L" if sec_prefix.upper() == "L" else "S"
            sec_label = f"{norm_prefix}.{sec_num}"
        else:
            sec_label = ""
            sec_num = None

        meeting = ParsedMeeting(
            section=sec_label,
            day_abbr=day_abbr,
            day_en=DAY_ABBR_TO_EN[day_abbr],
            day_th=DAY_ABBR_TO_TH[day_abbr],
            start_time=f"{sh:02d}:{sm:02d}",
            end_time=f"{eh:02d}:{em:02d}",
            room="-",
        )
        found.append((sec_label, sec_num, meeting))
    return found


def _detect_header_columns(header_boxes: List[_LineBox]) -> dict[str, float]:
    """Detect approximate left x-positions of key columns from the table header row."""
    cols: dict[str, float] = {}
    for lb in header_boxes:
        t = lb.line.text
        if "สอบ" in t:
            cols["exam_x"] = min(cols.get("exam_x", lb.x_min), lb.x_min)
        if "หมายเหตุ" in t:
            cols["exam_x"] = min(cols.get("exam_x", lb.x_min), lb.x_min)
        if "วันเวลา" in t:
            cols["time_x"] = lb.x_min
        if "ห้อง" in t:
            cols["room_x"] = lb.x_min
        if "หน่วยกิต" in t or "อาจารย์" in t:
            cols["credit_or_prof_x"] = min(cols.get("credit_or_prof_x", lb.x_min), lb.x_min)
    return cols


def parse_schedule_table(lines: List[OcrLine], min_confidence: float = 0.3) -> List[ParsedCourse]:
    """Parse OCR lines from a KMUTNB timetable screenshot into structured ParsedCourse entries."""
    wrapped = [_wrap_line(ln) for ln in lines if ln.text and ln.confidence >= min_confidence]
    if not wrapped:
        return []

    # 1. Find 9-digit course-code anchors (one per table row).
    anchors: List[Tuple[str, _LineBox]] = []
    for lb in wrapped:
        code = _extract_course_code(lb.line.text)
        if code:
            anchors.append((code, lb))

    if not anchors:
        return []

    # Sort anchors top-to-bottom (left-to-right tie-breaker).
    anchors.sort(key=lambda item: (item[1].y_center, item[1].x_min))

    # Deduplicate same course code appearing on virtually the same y band.
    deduped_anchors: List[Tuple[str, _LineBox]] = []
    for code, lb in anchors:
        if deduped_anchors and deduped_anchors[-1][0] == code and \
                abs(deduped_anchors[-1][1].y_center - lb.y_center) < max(lb.height, 10.0):
            continue
        deduped_anchors.append((code, lb))
    anchors = deduped_anchors

    first_anchor_box = anchors[0][1]
    top_margin = max(4.0, first_anchor_box.height * 0.35)

    # Lines above the first course row are treated as the table header.
    header_boxes = [lb for lb in wrapped if lb.y_center < first_anchor_box.y_min - top_margin]
    header_cols = _detect_header_columns(header_boxes)
    exam_cutoff_x = header_cols.get("exam_x")
    credit_col_x = header_cols.get("credit_or_prof_x")
    time_col_x = header_cols.get("time_x")
    room_col_x = header_cols.get("room_x")

    # 2. Group lines into rows bounded by consecutive course-code anchors.
    courses: List[ParsedCourse] = []
    for idx, (code, anchor_lb) in enumerate(anchors):
        row_y_start = anchor_lb.y_min - max(4.0, anchor_lb.height * 0.35)
        if idx + 1 < len(anchors):
            next_lb = anchors[idx + 1][1]
            row_y_end = next_lb.y_min - max(4.0, next_lb.height * 0.35)
        else:
            row_y_end = float("inf")

        row_boxes = [
            lb for lb in wrapped
            if row_y_start <= lb.y_center < row_y_end
        ]
        row_boxes.sort(key=lambda lb: (lb.x_min, lb.y_center))

        course = _parse_row(code, anchor_lb, row_boxes, exam_cutoff_x, credit_col_x, time_col_x, room_col_x)
        courses.append(course)

    return courses


def _parse_row(
    code: str,
    anchor_lb: _LineBox,
    row_boxes: List[_LineBox],
    exam_cutoff_x: Optional[float],
    credit_col_x: Optional[float],
    time_col_x: Optional[float] = None,
    room_col_x: Optional[float] = None,
) -> ParsedCourse:
    section_digits: Optional[str] = None
    section_label: str = ""
    standalone_section_digits: Optional[str] = None
    standalone_section_label: str = ""

    # Check if an explicit S.N or class time sits on the anchor line itself (compact/mobile layouts).
    anchor_sec = _EXPLICIT_SECTION_RE.search(anchor_lb.line.text)
    if anchor_sec:
        standalone_section_digits = anchor_sec.group(2)
        standalone_section_label = f"{anchor_sec.group(1).upper()}.{anchor_sec.group(2)}"

    meeting_items: List[Tuple[float, ParsedMeeting]] = []  # (y_center, ParsedMeeting)
    for s_label, s_num, meeting in _parse_class_time_token(anchor_lb.line.text):
        meeting_items.append((anchor_lb.y_center, meeting))
        if s_num and not section_digits:
            section_digits = s_num
            section_label = s_label

    room_items: List[Tuple[float, str]] = []               # (y_center, room_str)
    prof_parts: List[str] = []
    name_th_parts: List[Tuple[float, str]] = []
    name_en_parts: List[Tuple[float, str]] = []

    anchor_width = max(anchor_lb.x_max - anchor_lb.x_min, 40.0)
    col_margin = max(10.0, anchor_lb.height * 0.8)
    row_credit_x = credit_col_x
    time_x_min: Optional[float] = time_col_x
    right_of_prof_x: Optional[float] = min(
        (x for x in (time_col_x, room_col_x) if x is not None),
        default=None,
    )

    # Pass A: classify structured cells (exam, class time, room, credit/professor, section).
    remaining: List[_LineBox] = []
    for lb in row_boxes:
        if lb is anchor_lb:
            continue
        text = lb.line.text.strip()
        if not text:
            continue

        # Exclude exam / remark columns by header x-position or exam text pattern.
        if exam_cutoff_x is not None and lb.x_min >= exam_cutoff_x - col_margin:
            continue
        if _EXAM_DATE_RE.search(text) or _EXAM_TIME_ONLY_RE.match(text):
            continue

        # 1) Class day/time cell (e.g. "S.1 อ.09:00-12:00", "S4 ค.09:00-12:00")
        parsed_times = _parse_class_time_token(text)
        if parsed_times:
            time_x_min = lb.x_min if time_x_min is None else min(time_x_min, lb.x_min)
            for s_label, s_num, meeting in parsed_times:
                meeting_items.append((lb.y_center, meeting))
                if s_num and not section_digits:
                    section_digits = s_num
                    section_label = s_label
            continue

        # 2) Room cell (e.g. "75-1203", "46-B503", "78-313")
        room_m = _ROOM_CELL_RE.match(text)
        if room_m:
            room_items.append((lb.y_center, room_m.group(1)))
            continue

        # 3) Credit-only or Credit + Professor merged cell
        if _CREDIT_ONLY_RE.match(text):
            row_credit_x = lb.x_min if row_credit_x is None else min(row_credit_x, lb.x_min)
            continue
        credit_m = _CREDIT_PREFIX_RE.match(text)
        if credit_m:
            row_credit_x = lb.x_min if row_credit_x is None else min(row_credit_x, lb.x_min)
            after_credit = _clean_professor(text[credit_m.end():])
            if after_credit:
                prof_parts.append(after_credit)
            continue

        # 4) Standalone section token (only when near the course code column, left of subject)
        sec_m = _STANDALONE_SECTION_RE.match(text)
        if sec_m and lb.x_min < anchor_lb.x_max + anchor_width * 2.5:
            prefix, digits = sec_m.group(1), sec_m.group(2)
            # "54" (no dot, 2 digits starting with 5) is often OCR for "S4"; keep digits
            # cleanly if explicit S/L or dotted "5.2", otherwise only trust when no time section.
            if prefix:
                norm_p = "L" if prefix.upper() == "L" else "S"
                standalone_section_digits = digits
                standalone_section_label = f"{norm_p}.{digits}"
            elif "." in text:
                standalone_section_digits = digits
                standalone_section_label = f"S.{digits}"
            elif len(digits) == 2 and digits.startswith("5"):
                # Likely "S4" misread as "54" in the narrow section column
                standalone_section_digits = digits[1]
                standalone_section_label = f"S.{digits[1]}"
            else:
                standalone_section_digits = digits
                standalone_section_label = f"S.{digits}"
            continue

        remaining.append(lb)

    # Pass B: classify remaining cells into professor vs subject name (Thai/English).
    prof_upper_x = min(
        (x for x in (time_x_min, right_of_prof_x) if x is not None),
        default=None,
    )
    for lb in remaining:
        text = lb.line.text.strip()
        # Never let cells in the class-time or room columns leak into professor/subject names.
        if prof_upper_x is not None and lb.x_min >= prof_upper_x - col_margin:
            continue
        is_prof = bool(_PROF_TITLE_RE.match(text))
        if not is_prof and row_credit_x is not None and lb.x_min >= row_credit_x - col_margin:
            is_prof = True

        if is_prof:
            cleaned = _clean_professor(text)
            if cleaned:
                prof_parts.append(cleaned)
        elif _THAI_CHAR_RE.search(text):
            name_th_parts.append((lb.y_center, text))
        elif _ASCII_LETTER_RE.search(text):
            name_en_parts.append((lb.y_center, text))

    # Pair each meeting with its vertically closest room (if rooms exist in this row).
    meetings: List[ParsedMeeting] = []
    for m_y, meeting in sorted(meeting_items, key=lambda item: item[0]):
        if room_items:
            _, best_room = min(room_items, key=lambda r: abs(r[0] - m_y))
            meeting.room = best_room
        meetings.append(meeting)

    final_sec_digits = section_digits or standalone_section_digits
    final_sec_label = section_label or standalone_section_label
    name_th = " ".join(t for _, t in sorted(name_th_parts, key=lambda item: item[0])).strip()
    name_en = " ".join(t for _, t in sorted(name_en_parts, key=lambda item: item[0])).strip()
    professor = ", ".join(prof_parts).strip()

    return ParsedCourse(
        course_code=code,
        section=final_sec_digits,
        section_label=final_sec_label,
        name_th=name_th,
        name_en=name_en,
        professor=professor,
        meetings=meetings,
        source_text=anchor_lb.line.text,
        confidence=anchor_lb.line.confidence,
    )
