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
    if isinstance(value, dict):
        return coerce_number(value)
    text = str(value).strip()
    if text == "":
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def coerce_number(value: Any) -> Optional[float]:
    """Accept a plain number or a small producer dict."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in (
            "combined",
            "amount",
            "total",
            "value",
            "usd",
            "payout",
            "avg",
            "actual",
            "per_day",
        ):
            if key in value:
                found = coerce_number(value.get(key))
                if found is not None:
                    return found
        nums = []
        for item in value.values():
            if isinstance(item, (dict, list, bool)) or item is None:
                continue
            num = as_float(item) if not isinstance(item, dict) else None
            if num is not None:
                nums.append(num)
        if len(nums) == 1:
            return nums[0]
        return None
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


def _json_as_of(payload: dict) -> Optional[str]:
    raw = payload.get("as_of") or payload.get("date") or payload.get("asof")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _avg_key_for_window(window: int) -> str:
    return f"avg_{window}d"


def _source_avg_key(source: str, window: int) -> str:
    return f"{source}_{window}d_avg"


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

    per_source = {name: None for name in SOURCE_FIELDS}
    target = None
    window_start = None
    window_end = None
    avg_7d = None
    avg_90d = None
    as_of = None
    avg = None
    source = None
    source_file = None
    path = None

    if payload is not None:
        # Producer JSON wins. Do not recompute per-source averages from the CSV.
        avg = coerce_number(payload.get(_avg_key_for_window(window)))
        if avg is None and window == 28:
            avg = coerce_number(payload.get("avg_28d"))
        as_of = _json_as_of(payload)
        source_file = avg_path.name if avg_path is not None else AVG_NAME
        path = None if avg_path is None else str(avg_path)
        source = source_file
        target = coerce_number(payload.get("target"))
        window_start = str(payload.get("window_start") or "")[:10] or None
        window_end = str(payload.get("window_end") or "")[:10] or None
        avg_7d = coerce_number(payload.get("avg_7d"))
        avg_90d = coerce_number(payload.get("avg_90d"))
        for name in SOURCE_FIELDS:
            key = _source_avg_key(name, window)
            if key in payload:
                per_source[name] = coerce_number(payload.get(key))
            else:
                per_source[name] = None
    else:
        table = load_daily_table()
        rows = table["rows"]
        last_day = parse_iso(rows[-1]["date"]) if rows else None
        if last_day is not None and rows:
            window_rows = _window_rows(rows, last_day, window)
            avg = _mean(row.get("total") for row in window_rows)
            as_of = last_day.isoformat()
            window_end = last_day.isoformat()
            window_start = (last_day - timedelta(days=window - 1)).isoformat()
            for name in SOURCE_FIELDS:
                if name not in table["present_sources"]:
                    per_source[name] = None
                else:
                    per_source[name] = _mean(row.get(name) for row in window_rows)
        source = "computed_from_csv"
        source_file = table["source_file"] if table["path"] else None
        path = table["path"]

    return {
        "ok": True,
        "window_days": window,
        "avg": avg,
        "uber": per_source["uber"],
        "lyft": per_source["lyft"],
        "grubhub": per_source["grubhub"],
        "instacart": per_source["instacart"],
        "as_of": as_of,
        "target": target,
        "window_start": window_start,
        "window_end": window_end,
        "source": source,
        "source_file": source_file,
        "path": path,
        "avg_28d": avg if window == 28 else (coerce_number(payload.get("avg_28d")) if payload else None),
        "avg_7d": avg_7d if payload is not None else None,
        "avg_90d": avg_90d if payload is not None else None,
    }


def parse_weekly_filename(filename: str) -> Tuple[Optional[date], Optional[date]]:
    """Match weekly_gig_actuals_<start>_to_<end>.json, including short end dates."""
    if not (filename.startswith(WEEKLY_PREFIX) and filename.endswith(".json")):
        return None, None
    stem = filename[len(WEEKLY_PREFIX) : -len(".json")]
    start_s, _, end_s = stem.partition("_to_")
    start = parse_iso(start_s)
    end = None
    if end_s:
        if parse_iso(end_s) is not None:
            end = parse_iso(end_s)
        elif start is not None and len(end_s) == 5 and end_s[2] == "-":
            try:
                month = int(end_s[:2])
                day = int(end_s[3:])
                year = start.year
                candidate = date(year, month, day)
                if candidate < start:
                    candidate = date(year + 1, month, day)
                end = candidate
            except ValueError:
                end = None
    return start, end


def _week_blob(payload: dict) -> dict:
    week = payload.get("week")
    return week if isinstance(week, dict) else payload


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
    file_start, file_end = parse_weekly_filename(filename)
    for item in items:
        if not isinstance(item, dict):
            continue
        week = _week_blob(item)
        start = (
            parse_iso(item.get("week_start"))
            or parse_iso(item.get("start"))
            or parse_iso(item.get("week_of"))
            or parse_iso(item.get("monday"))
            or file_start
        )
        total = coerce_number(week.get("combined"))
        if total is None:
            total = _pick_number(
                item,
                ("total", "actual", "actuals", "payout", "earnings", "week_total", "amount"),
            )
        if start is None or total is None:
            continue
        start = week_monday(start)
        end = (
            parse_iso(item.get("week_end"))
            or parse_iso(item.get("end"))
            or file_end
            or (start + timedelta(days=6))
        )
        as_of = item.get("as_of") or week.get("as_of") or (end.isoformat() if end else None)
        if as_of is not None:
            as_of = str(as_of).strip() or None
        days_covered = item.get("days_covered")
        try:
            days_n = int(days_covered) if days_covered is not None else None
        except (TypeError, ValueError):
            days_n = None
        rows.append(
            {
                "week_start": start.isoformat(),
                "week_end": end.isoformat() if end else (start + timedelta(days=6)).isoformat(),
                "total": float(total),
                "days_covered": days_n,
                "as_of": as_of,
                "boundary": item.get("boundary") or week.get("boundary"),
                "lyft": coerce_number(week.get("lyft")),
                "grubhub": coerce_number(week.get("grubhub")),
                "instacart": coerce_number(week.get("instacart")),
                "doordash": coerce_number(week.get("doordash")),
                "combined": float(total),
                "per_day": coerce_number(week.get("per_day")),
                "run_rate_target": coerce_number(week.get("run_rate_target")),
                "vs_run_rate": coerce_number(week.get("vs_run_rate")),
                "source_file": filename,
                "source": filename,
            }
        )
    return rows


def _weekly_from_files(week_start: date) -> Optional[dict]:
    wanted = week_start.isoformat()
    for path in weekly_files():
        file_start, _file_end = parse_weekly_filename(path.name)
        try:
            payload = _read_json(path)
        except GigDataError:
            continue
        rows = _weekly_rows_from_payload(payload, path.name)
        for row in rows:
            if row["week_start"] == wanted:
                return row
        if file_start is not None and week_monday(file_start).isoformat() == wanted and rows:
            return rows[0]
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
            "week_start": official.get("week_start") or start.isoformat(),
            "week_end": official.get("week_end") or week_end.isoformat(),
            "total": official["total"],
            "combined": official.get("combined", official["total"]),
            "days_covered": covered,
            "as_of": official.get("as_of") or week_end.isoformat(),
            "boundary": official.get("boundary"),
            "lyft": official.get("lyft"),
            "grubhub": official.get("grubhub"),
            "instacart": official.get("instacart"),
            "doordash": official.get("doordash"),
            "per_day": official.get("per_day"),
            "run_rate_target": official.get("run_rate_target"),
            "vs_run_rate": official.get("vs_run_rate"),
            "source": official.get("source") or official.get("source_file"),
            "source_file": official.get("source_file"),
        }
    return {
        "ok": True,
        "week_start": start.isoformat(),
        "week_end": week_end.isoformat(),
        "total": daily_total,
        "combined": daily_total,
        "days_covered": days_covered,
        "as_of": daily_as_of,
        "boundary": None,
        "source": "daily_csv",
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
