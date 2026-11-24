"""Turn raw OCR lines into candidate (course_code, section_or_none) pairs.

KMUTNB course codes are always 9 digits. The section is often printed right next to the code
("010013305 S.1"); this module only commits to a section when it sees that explicit "S.<n>"
token on the SAME line as the code. Layouts where the section is a bare number in its own column
(e.g. a results table's "ตอนเรียน" cell) are deliberately not guessed at here -- a lone digit is
too easily confused with a seat count, a credit value, or anything else in a nearby cell. When no
section is found, the caller should query every section of that course code and let the user pick
the right one (e.g. a Discord Select menu) rather than have this module guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from .engine import OcrLine

_CODE_RE = re.compile(r"\b(\d{9})\b")
_SECTION_RE = re.compile(r"[Ss]\.?\s*(\d{1,2})\b")


@dataclass
class CandidateClass:
    course_code: str
    section: Optional[str]  # e.g. "1" (digits only, no "S." prefix), or None if not found
    source_text: str
    confidence: float


def extract_candidates(lines: List[OcrLine], min_confidence: float = 0.3) -> List[CandidateClass]:
    candidates: List[CandidateClass] = []
    seen = set()

    for line in lines:
        code_m = _CODE_RE.search(line.text)
        if not code_m or line.confidence < min_confidence:
            continue
        code = code_m.group(1)

        same_line_m = _SECTION_RE.search(line.text)
        section = same_line_m.group(1) if same_line_m else None

        key = (code, section)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(CandidateClass(
            course_code=code, section=section, source_text=line.text,
            confidence=line.confidence,
        ))

    return candidates
