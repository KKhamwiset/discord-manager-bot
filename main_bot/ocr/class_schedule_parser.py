"""
Python port of kmutnb-planner's src/lib/extractClassInformation.ts (parseClasstime), used to turn
one matched CourseClass's `classtime` string from the KMUTNB API into the day/time/room entries
this bot's schedule DB expects. Same format, same regexes -- not reverse-engineered from
anything third-party, this project's own prior work on the planner repo.

Example `classtime`: "S.1 อ. 09:00-12:00<br>ห้อง 88-705" (one pair of lines per meeting day).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List

DAY_ABBR_TO_EN = {
    "จ.": "Mon", "อ.": "Tue", "พ.": "Wed", "พฤ.": "Thu",
    "ศ.": "Fri", "ส.": "Sat", "อา.": "Sun",
}
DAY_ABBR_TO_TH = {
    "จ.": "จันทร์", "อ.": "อังคาร", "พ.": "พุธ", "พฤ.": "พฤหัสบดี",
    "ศ.": "ศุกร์", "ส.": "เสาร์", "อา.": "อาทิตย์",
}

_SECTION_RE = re.compile(r"^([A-Z0-9.]+)")
_DAY_RE = re.compile(r" (\S{1,3}) ")
_TIME_RE = re.compile(r" (\d{2}:\d{2})-(\d{2}:\d{2})")
_ROOM_RE = re.compile(r"ห้อง ([^\s<]*)")

# What _validate_time_room() in components/schedule_components.py accepts for a room code.
_VALID_ROOM_RE = re.compile(r"(^[A-Za-z]?\d{0,3}-[A-Za-z0-9]{2,6}(?:/[A-Za-z0-9]+)?$)|^-$")


@dataclass
class MeetingEntry:
    day_en: str
    day_th: str
    start_time: str  # "HH:MM"
    end_time: str  # "HH:MM"
    room: str
    section: str


def parse_classtime(classtime: str) -> List[MeetingEntry]:
    """Returns one MeetingEntry per day the class meets. Lines that don't match the expected
    shape are skipped rather than raising -- real API data occasionally has odd/short entries."""
    entries: List[MeetingEntry] = []
    if not classtime or not classtime.strip():
        return entries

    lines = classtime.split("<br>")
    for i in range(0, len(lines), 2):
        class_info = lines[i].strip()
        room_info = lines[i + 1].strip() if i + 1 < len(lines) else ""

        section_m = _SECTION_RE.match(class_info)
        day_m = _DAY_RE.search(class_info)
        time_m = _TIME_RE.search(class_info)
        if not (section_m and day_m and time_m):
            continue

        day_abbr = day_m.group(1)
        day_en = DAY_ABBR_TO_EN.get(day_abbr)
        if not day_en:
            continue  # unrecognized day token; skip rather than guess

        room_m = _ROOM_RE.search(room_info)
        room = room_m.group(1) if room_m else "-"
        if not _VALID_ROOM_RE.match(room):
            room = "-"  # keep the import going; the user can fix the room with /editclass

        entries.append(MeetingEntry(
            day_en=day_en, day_th=DAY_ABBR_TO_TH[day_abbr],
            start_time=time_m.group(1), end_time=time_m.group(2),
            room=room, section=section_m.group(1),
        ))
    return entries


def format_instructors(classinstructorname: str) -> str:
    if not classinstructorname:
        return "-"
    names = [n.strip() for n in classinstructorname.split("<LI>") if n.strip()]
    return ", ".join(names) if names else "-"
