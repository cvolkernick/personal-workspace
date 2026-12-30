"""Scrub sensitive patterns from contact lookup text before it leaves the CRM."""

from __future__ import annotations

import re

MAX_SUMMARY = 200

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:https?://|www\.)\S+", re.I), "[link]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (
        re.compile(
            r"\b(?:password|passwd|passcode)\b\s*(?:(?:is\b|:|=)\s*)+\S+",
            re.I,
        ),
        "[code]",
    ),
    (
        re.compile(
            r"\b(?:access\s*code|gate\s*code|door\s*code|lock\s*box|lockbox|passcode|code|pin|combination)\b"
            r"(?:\s+(?:is|was))?\s*[:#=-]?\s*"
            r"(?:(?:code|is)\s+)?(?=[\w-]*\d)[\w-]+",
            re.I,
        ),
        "[code]",
    ),
    (
        re.compile(
            r"\b(?:license\s*plate|licence\s*plate|driver'?s?\s*licen[cs]e|plate|licen[cs]e|DL|SSN|VIN|tag)\b"
            r"[\s:#-]*(?:(?:no\.?|number|is)\s*[:#-]?\s*)*"
            r"(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]*",
            re.I,
        ),
        "[id]",
    ),
    (
        re.compile(
            r"\b\d{1,6}\s+(?:(?:[NSEW]\.?|north|south|east|west)\s+)?"
            r"(?:[\w'.-]+\s+){1,4}"
            r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pl|Place|Pkwy|Parkway|Hwy|Highway|Cir|Circle|Ter|Terrace|Trl|Trail)\b\.?"
            r"(?:\s*(?:apt|apartment|unit|suite|ste|#)\s*[\w-]+)?",
            re.I,
        ),
        "[address]",
    ),
    (re.compile(r"\b(?:apt|apartment|suite)\.?\s*#?\s*[\w-]*\d[\w-]*", re.I), "[address]"),
)

_NUMBERS = re.compile(r"\+?\(?\d(?:[\d ().-]*\d)?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATE_SPLIT = re.compile(r"(\b\d{4}-\d{2}-\d{2}\b)")
_ALNUM_ID = re.compile(r"\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{5,17}\b")
_SHORT_DIGITS = re.compile(r"\b\d{4,}\b")


def _redact_numbers(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        value = match.group(0)
        if _DATE.fullmatch(value):
            return value
        prefix = re.match(r"\d{4}-\d{2}-\d{2}(?!\d)", value)
        if prefix:
            return prefix.group(0) + _redact_numbers(value[prefix.end():])
        digits = "".join(ch for ch in value if ch.isdigit())
        if len(digits) >= 7:
            if len(digits) == 10 or (len(digits) == 11 and digits.startswith("1")):
                return "[phone]"
            return "[number]"
        return value

    return _NUMBERS.sub(replace, text)


def scrub(text: object, limit: int = MAX_SUMMARY) -> str:
    out = " ".join(str(text or "").split())[:4000]
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    out = _redact_numbers(out)
    out = _ALNUM_ID.sub("[id]", out)
    out = "".join(
        part if _DATE.fullmatch(part) else _SHORT_DIGITS.sub("[number]", part)
        for part in _DATE_SPLIT.split(out)
    )
    return truncate(out, limit)


def truncate(text: str, limit: int = MAX_SUMMARY) -> str:
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text
