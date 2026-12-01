"""
Minimal async client for KMUTNB's public course-registration API (reg.kmutnb.ac.th).

This is a Python port of the same calls the kmutnb-planner web app makes (see that project's
src/lib/api.ts): fetch an anonymous bearer token, then query Classinfo by course code. The
token carries no student identity (it's the same anonymous token anyone gets by opening the
planner site) -- this module only ever reads public course-catalog data, never a student's own
registration or timetable, and never accepts or stores a student's university credentials.
"""
from __future__ import annotations

import base64
import gzip
import json
import random
import time
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

REQUEST_TIMEOUT_SECONDS = 15
TOKEN_EXPIRY_SECONDS = 1700  # the API itself expires tokens around 1800s; refresh a bit early
DEFAULT_USER_AGENT = "MochiBot/1.0"  # IIS on reg.kmutnb.ac.th returns 403 for default Python/aiohttp UA


def _base_api_url() -> str:
    return f"https://reg.kmutnb.ac.th/regapiweb{random.randint(1, 3)}/api/th"


def _extract_instructor_names(d: dict) -> str:
    """Read instructor names from either legacy `classinstructorname` or the `instructor` list."""
    legacy = (d.get("classinstructorname") or "").strip()
    if legacy:
        return legacy
    instructors = d.get("instructor")
    if not isinstance(instructors, list):
        return ""
    names = []
    for item in instructors:
        if not isinstance(item, dict):
            continue
        prefix = (item.get("prefixname") or "").strip()
        first = (item.get("officername") or "").strip()
        last = (item.get("officersurname") or "").strip()
        full = " ".join(p for p in (first, last) if p)
        if prefix and full:
            combined = f"{prefix}{full}" if prefix.endswith(".") else f"{prefix} {full}"
        else:
            combined = prefix or full
        if combined:
            names.append(combined)
    return "<LI>".join(names)


@dataclass
class CourseClass:
    classid: int
    coursecode: str
    coursename: str
    sectioncode: str
    totalseat: int
    enrollseat: int
    classstatusdes: str
    classinstructorname: str
    classtime: str
    classexam: str
    courseunit: str
    campusname: str
    levelname: str
    raw: dict

    @staticmethod
    def from_raw(d: dict) -> "CourseClass":
        return CourseClass(
            classid=d.get("classid"),
            coursecode=d.get("coursecode", ""),
            coursename=d.get("coursename", ""),
            sectioncode=d.get("sectioncode", ""),
            totalseat=d.get("totalseat", 0),
            enrollseat=d.get("enrollseat", 0),
            classstatusdes=d.get("classstatusdes", ""),
            classinstructorname=_extract_instructor_names(d),
            classtime=d.get("classtime") or "",
            classexam=d.get("classexam") or "",
            courseunit=d.get("courseunit", ""),
            campusname=d.get("campusname", ""),
            levelname=d.get("levelname", ""),
            raw=d,
        )


class KmutnbApiError(RuntimeError):
    pass


class KmutnbClient:
    """One instance per bot process. Reuses a single aiohttp session and caches the anonymous
    token in memory (mirrors the planner web app's own localStorage caching)."""

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._token: Optional[str] = None
        self._token_time: float = 0.0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
                headers={"User-Agent": DEFAULT_USER_AGENT},
            )
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def _get_token(self) -> str:
        now = time.monotonic()
        if self._token and (now - self._token_time) < TOKEN_EXPIRY_SECONDS:
            return self._token
        session = await self._get_session()
        url = f"{_base_api_url()}/Validate/tokenservice"
        async with session.get(url) as resp:
            if resp.status != 200:
                raise KmutnbApiError(f"tokenservice returned HTTP {resp.status}")
            data = await resp.json(content_type=None)
        token = data.get("token")
        if not token:
            raise KmutnbApiError("tokenservice response had no 'token' field")
        self._token = token
        self._token_time = now
        return token

    @staticmethod
    def _decode_result(result_b64: str) -> Any:
        decompressed = gzip.decompress(base64.b64decode(result_b64))
        return json.loads(decompressed.decode("utf-8"))

    async def fetch_courses_by_code(
        self,
        academic_year: str,
        semester: str,
        course_code: str,
        *,
        campus: str = "10",
        level: str = "61",
        faculty: str = "00",
        department: str = "0",
        course_name: str = "-",
        retry_on_401: bool = True,
    ) -> list[CourseClass]:
        """Looks up every section of one 9-digit course code for a given Thai academic year
        and semester. Returns an empty list if the course isn't offered that term."""
        token = await self._get_token()
        session = await self._get_session()
        url = (
            f"{_base_api_url()}/Classinfo/Classinfo/{academic_year}/{semester}/{campus}/-/"
            f"{level}/{faculty}/{department}/{course_code or '-'}/{course_name or '-'}/-/0"
        )
        headers = {"Authorization": f"Bearer {token}"}
        async with session.get(url, headers=headers) as resp:
            if resp.status == 401 and retry_on_401:
                self._token = None  # force a fresh token, same as the planner's axios interceptor
                return await self.fetch_courses_by_code(
                    academic_year, semester, course_code,
                    campus=campus, level=level, faculty=faculty, department=department,
                    course_name=course_name, retry_on_401=False,
                )
            if resp.status != 200:
                raise KmutnbApiError(f"Classinfo returned HTTP {resp.status}")
            data = await resp.json(content_type=None)
        result = data.get("result")
        if not result:
            return []
        decoded = self._decode_result(result)
        return [CourseClass.from_raw(d) for d in decoded]


def current_thai_academic_year() -> int:
    """Thai Buddhist calendar year = Gregorian year + 543, but the academic year starts in
    August: Jan-Jul (semesters 2 and 3) still belong to the year that began last August."""
    now = time.localtime()
    return now.tm_year + 543 - (1 if now.tm_mon <= 7 else 0)


def guess_current_semester() -> str:
    """KMUTNB's usual term layout: semester 1 ~ Aug-Dec, semester 2 ~ Jan-May,
    semester 3 (summer) ~ Jun-Jul. This is only a convenience default for the Discord
    command -- the command also lets the user override it."""
    month = time.localtime().tm_mon
    if month >= 8:
        return "1"
    if month <= 5:
        return "2"
    return "3"
