"""Read-only loader for Nakatoshi gig producer files.

FCC Cash Streams currently classifies Lyft/Grubhub from live YNAB payees and
does not load these files. There is no FCC gig loader to reuse. Nakatoshi
writes:

- ``treasury/gig_earnings_daily.csv``
- ``feeds/gig_daily_avg.json`` (also accepted under ``treasury/``)
- ``treasury/weekly_gig_actuals_<start>_to_<end>.json``

On the Pi the clone is ``/home/prism-agent/personal-workspace``. Override with
``CASH_STREAMS_DATA_DIR``, ``CASH_STREAMS_TREASURY_DIR``, or
``CASH_STREAMS_FEEDS_DIR``.

Missing source columns and empty cells stay ``None``. They are never coerced
to 0.
"""

from __future__ import annotations

import csv
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MAX_RANGE_DAYS = 92
MAX_WINDOW_DAYS = 92
SOURCE_FIELDS = ("uber", "lyft", "grubhub", "instacart")
CSV_NAME = "gig_earnings_daily.csv"
AVG_NAME = "gig_daily_avg.json"
WEEKLY_PREFIX = "weekly_gig_actuals_"

PI_ROOT = Path("/home/prism-agent/personal-workspace")
BOX_ROOT = Path("/workspace")


class GigDataError(ValueError):
    """Invalid tool input or unreadable producer files."""


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "treasury").is_dir() and (parent / "tools" / "cash-streams-mcp").is_dir():
            return parent
    return here.parents[2]


def _env_path(name: str) -> Optional[Path]:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def search_dirs() -> List[Path]:
    """Directories that may hold Nakatoshi gig producer files, first match wins."""
    dirs: List[Path] = []
    seen = set()

    def add(path: Optional[Path]) -> None:
        if path is None:
            return
        resolved = path.expanduser()
        key = str(resolved)
        if key in seen:
            return
        seen.add(key)
        dirs.append(resolved)

    add(_env_path("CASH_STREAMS_DATA_DIR"))
    add(_env_path("CASH_STREAMS_TREASURY_DIR"))
    add(_env_path("CASH_STREAMS_FEEDS_DIR"))
    root = repo_root()
    add(root / "treasury")
    add(root / "feeds")
    add(PI_ROOT / "treasury")
    add(PI_ROOT / "feeds")
    add(BOX_ROOT / "treasury")
    add(BOX_ROOT / "feeds")
    return dirs


def find_file(name: str) -> Optional[Path]:
    for directory in search_dirs():
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def weekly_files() -> List[Path]:
    found: List[Path] = []
    seen = set()
    for directory in search_dirs():
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob(f"{WEEKLY_PREFIX}*.json")):
            key = path.name
            if key in seen:
                continue
            seen.add(key)
            found.append(path)
    return found


def parse_iso(value: Any) -> Optional[date]:
    text = str(value or "").strip()[:10]
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def require_iso(name: str, value: Any) -> date:
    parsed = parse_iso(value)
    if parsed is None:
        raise GigDataError(f"{name} must be YYYY-MM-DD")
    return parsed


def week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def as_float(value: Any) -> Optional[float]:
    """Parse a number. Missing/blank stays None. Never invent 0."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text == "":
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        raise GigDataError(f"unreadable {path.name}: {type(exc).__name__}") from None


def _header_map(fieldnames: Optional[Sequence[str]]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for raw in fieldnames or []:
        if raw is None:
            continue
        key = str(raw).strip()
        if key:
            mapping[key.lower()] = key
    return mapping


def load_daily_table() -> dict:
    path = find_file(CSV_NAME)
    result = {
        "path": None if path is None else str(path),
        "source_file": CSV_NAME,
        "header": [],
        "present_sources": [],
        "rows": [],
    }
    if path is None:
        return result
    try:
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = _header_map(reader.fieldnames)
            result["header"] = [headers[k] for k in headers]
            result["present_sources"] = [name for name in SOURCE_FIELDS if name in headers]
            rows = []
            for raw in reader:
                day = parse_iso(raw.get(headers.get("date", "date")))
                if day is None:
                    continue
                row = {"date": day.isoformat(), "source_file": path.name}
                for name in SOURCE_FIELDS:
                    if name not in headers:
                        row[name] = None
                    else:
                        row[name] = as_float(raw.get(headers[name]))
                if "total" not in headers:
                    row["total"] = None
                else:
                    row["total"] = as_float(raw.get(headers["total"]))
                rows.append(row)
            result["rows"] = rows
    except (OSError, csv.Error, UnicodeError) as exc:
        raise GigDataError(f"unreadable {CSV_NAME}: {type(exc).__name__}") from None
    return result


def _pick_number(payload: dict, keys: Sequence[str]) -> Optional[float]:
    for key in keys:
        if key in payload:
            num = as_float(payload.get(key))
            if num is not None:
                return num
    lowered = {str(k).lower(): v for k, v in payload.items()}
    for key in keys:
        if key.lower() in lowered:
            num = as_float(lowered[key.lower()])
            if num is not None:
                return num
    return None


def _source_avg_from_payload(payload: dict, source: str, window_days: int) -> Optional[float]:
    nested = payload.get("sources") if isinstance(payload.get("sources"), dict) else {}
    per = payload.get("per_source") if isinstance(payload.get("per_source"), dict) else {}
    keys = (
        f"{source}_avg_{window_days}d",
        f"avg_{window_days}d_{source}",
        f"{source}_{window_days}d",
        f"{source}_avg",
        source,
    )
    for blob in (payload, nested, per):
        if not isinstance(blob, dict):
            continue
        found = _pick_number(blob, keys)
        if found is not None:
            return found
        if source in blob and not isinstance(blob.get(source), dict):
            found = as_float(blob.get(source))
            if found is not None:
                return found
    return None


def _mean(values: Iterable[Optional[float]]) -> Optional[float]:
    nums = [float(v) for v in values if v is not None]
    if not nums:
        return None
    return round(sum(nums) / len(nums), 4)


def _window_rows(rows: Sequence[dict], end: date, window_days: int) -> List[dict]:
    start = end - timedelta(days=window_days - 1)
    out = []
    for row in rows:
        day = parse_iso(row.get("date"))
        if day is None:
            continue
        if start <= day <= end:
            out.append(row)
    return out


def get_gig_daily(start: Any, end: Any) -> dict:
    start_d = require_iso("start", start)
    end_d = require_iso("end", end)
    if end_d < start_d:
        raise GigDataError("end must be on or after start")
    span = (end_d - start_d).days + 1
    if span > MAX_RANGE_DAYS:
        raise GigDataError(f"date range cannot exceed {MAX_RANGE_DAYS} days")
    table = load_daily_table()
    rows = []
    for row in table["rows"]:
        day = parse_iso(row.get("date"))
        if day is None or day < start_d or day > end_d:
            continue
        rows.append(
            {
                "date": row["date"],
                "uber": row.get("uber"),
                "lyft": row.get("lyft"),
                "grubhub": row.get("grubhub"),
                "instacart": row.get("instacart"),
                "total": row.get("total"),
            }
        )
    as_of = rows[-1]["date"] if rows else None
    return {
        "ok": True,
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "rows": rows,
        "as_of": as_of,
        "source_file": table["source_file"] if table["path"] else None,
        "path": table["path"],
        "present_sources": table["present_sources"],
        "has_instacart_column": "instacart" in table["present_sources"],
    }


def get_gig_average(window_days: Any = 28) -> dict:
    try:
        window = int(window_days)
    except (TypeError, ValueError):
        raise GigDataError("window_days must be an integer") from None
    if window < 1 or window > MAX_WINDOW_DAYS:
        raise GigDataError(f"window_days must be between 1 and {MAX_WINDOW_DAYS}")

    avg_path = find_file(AVG_NAME)
    payload = None
    if avg_path is not None:
        loaded = _read_json(avg_path)
        if isinstance(loaded, dict):
            payload = loaded

    table = load_daily_table()
    rows = table["rows"]
    last_day = parse_iso(rows[-1]["date"]) if rows else None
    as_of = None
    avg = None
    source_file = None
    per_source = {name: None for name in SOURCE_FIELDS}

    if payload is not None and window == 28:
        avg = _pick_number(
            payload,
            (
                "avg_28d",
                "avg",
                "rolling_28d",
                "avg28",
                "twenty_eight_day",
                "avg_28",
                "payout_28d",
                "daily_avg_28",
            ),
        )
        as_of = str(payload.get("as_of") or payload.get("date") or payload.get("asof") or "")[:10] or None
        source_file = avg_path.name if avg_path is not None else None
        for name in SOURCE_FIELDS:
            per_source[name] = _source_avg_from_payload(payload, name, window)
    elif payload is not None and window == 7:
        avg = _pick_number(payload, ("avg_7d", "rolling_7d", "avg7", "seven_day", "avg_7", "payout_7d"))
        as_of = str(payload.get("as_of") or payload.get("date") or payload.get("asof") or "")[:10] or None
        source_file = avg_path.name if avg_path is not None else None
        for name in SOURCE_FIELDS:
            per_source[name] = _source_avg_from_payload(payload, name, window)

    end = parse_iso(as_of) or last_day
    if end is not None and rows:
        window_rows = _window_rows(rows, end, window)
        if avg is None:
            avg = _mean(row.get("total") for row in window_rows)
            source_file = source_file or table["source_file"]
            as_of = as_of or end.isoformat()
        for name in SOURCE_FIELDS:
            if per_source[name] is None:
                if name not in table["present_sources"]:
                    per_source[name] = None
                else:
                    per_source[name] = _mean(row.get(name) for row in window_rows)

    return {
        "ok": True,
        "window_days": window,
        "avg": avg,
        "uber": per_source["uber"],
        "lyft": per_source["lyft"],
        "grubhub": per_source["grubhub"],
        "instacart": per_source["instacart"],
        "as_of": as_of,
        "source_file": source_file,
        "path": None if avg_path is None else str(avg_path),
        "avg_28d": avg if window == 28 else None,
        "avg_7d": _pick_number(payload, ("avg_7d",)) if isinstance(payload, dict) else None,
    }


def _weekly_rows_from_payload(payload: Any, filename: str) -> List[dict]:
    rows: List[dict] = []
    if payload is None:
        return rows
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("weeks"), list):
        items = payload["weeks"]
    elif isinstance(payload, dict):
        items = [payload]
    else:
        return rows
    stem = filename[len(WEEKLY_PREFIX) : -len(".json")] if filename.startswith(WEEKLY_PREFIX) else ""
    file_week = parse_iso(stem.split("_to_")[0] if stem else "")
    for item in items:
        if not isinstance(item, dict):
            continue
        start = (
            parse_iso(item.get("week_start"))
            or parse_iso(item.get("start"))
            or parse_iso(item.get("week_of"))
            or parse_iso(item.get("monday"))
            or file_week
        )
        total = _pick_number(
            item,
            ("total", "actual", "actuals", "payout", "earnings", "week_total", "amount"),
        )
        if start is None or total is None:
            continue
        start = week_monday(start)
        as_of = (
            str(item.get("as_of") or item.get("week_end") or item.get("end") or "")[:10]
            or (start + timedelta(days=6)).isoformat()
        )
        days_covered = item.get("days_covered")
        try:
            days_n = int(days_covered) if days_covered is not None else None
        except (TypeError, ValueError):
            days_n = None
        rows.append(
            {
                "week_start": start.isoformat(),
                "week_end": (start + timedelta(days=6)).isoformat(),
                "total": float(total),
                "days_covered": days_n,
                "as_of": as_of,
                "source_file": filename,
            }
        )
    return rows


def _weekly_from_files(week_start: date) -> Optional[dict]:
    wanted = week_start.isoformat()
    for path in weekly_files():
        try:
            payload = _read_json(path)
        except GigDataError:
            continue
        for row in _weekly_rows_from_payload(payload, path.name):
            if row["week_start"] == wanted:
                return row
    return None


def _days_covered_from_daily(week_start: date) -> Tuple[Optional[int], Optional[float], Optional[str]]:
    table = load_daily_table()
    week_end = week_start + timedelta(days=6)
    covered = 0
    total = 0.0
    saw_total = False
    last = None
    for row in table["rows"]:
        day = parse_iso(row.get("date"))
        if day is None or day < week_start or day > week_end:
            continue
        covered += 1
        last = day.isoformat()
        if row.get("total") is not None:
            total += float(row["total"])
            saw_total = True
    if covered == 0:
        return None, None, None
    return covered, (round(total, 4) if saw_total else None), last


def get_gig_week(week_start: Any) -> dict:
    start = week_monday(require_iso("week_start", week_start))
    week_end = start + timedelta(days=6)
    official = _weekly_from_files(start)
    days_covered, daily_total, daily_as_of = _days_covered_from_daily(start)
    if official is not None:
        covered = official.get("days_covered")
        if covered is None:
            covered = days_covered
        return {
            "ok": True,
            "week_start": start.isoformat(),
            "week_end": week_end.isoformat(),
            "total": official["total"],
            "days_covered": covered,
            "as_of": official.get("as_of") or week_end.isoformat(),
            "source_file": official.get("source_file"),
        }
    return {
        "ok": True,
        "week_start": start.isoformat(),
        "week_end": week_end.isoformat(),
        "total": daily_total,
        "days_covered": days_covered,
        "as_of": daily_as_of,
        "source_file": CSV_NAME if daily_total is not None or days_covered else None,
    }


def data_paths() -> dict:
    csv_path = find_file(CSV_NAME)
    avg_path = find_file(AVG_NAME)
    return {
        "csv": None if csv_path is None else str(csv_path),
        "avg": None if avg_path is None else str(avg_path),
        "weekly": [str(p) for p in weekly_files()],
        "search_dirs": [str(p) for p in search_dirs()],
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
