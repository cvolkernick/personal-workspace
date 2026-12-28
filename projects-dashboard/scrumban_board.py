#!/usr/bin/env python3
"""Read-only 2D Scrumban board over GitHub Issues across cvolkernick repos.

Thin, read-only projection over GitHub Issues (no separate DB, no write-back).
Supports:
- Configurable repo allowlist (scrumban_repos.json + SCRUMBAN_REPOS / SCRUMBAN_CONFIG env)
- Server-side 60s TTL cache + manual refresh (?refresh=1 / POST /api/scrumban/refresh)
- Conditional ETag requests (If-None-Match -> 304 Not Modified reuses cached payload)
- PR exclusion from issue cards + linked open PR attachment with CI status badge
- Top pinned Needs Chris lane (sorted P0 -> P2, collapses cleanly at 0)
- 2D Matrix: 7 lane:* swimlanes (+ Unassigned Lane fallback) x 6 SDLC columns
- Legacy unprefixed label + repo-default lane auto-mapping so zero issues drop
- WIP counts per column and per budget pool (x-ultra, muse, antigravity)
- Age warnings: In Progress > 48h, Pending Review > 7d, Ready > 21d
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from collections import OrderedDict
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

API_HOST = "https://api.github.com"
ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = ROOT / "scrumban_repos.json"
DEFAULT_TTL_SECONDS = 60.0
DONE_WINDOW_DAYS = 7
MAX_PAGES = 10
# Bound the ETag cache: closed-issue URLs embed a per-refresh `since=` timestamp and CI
# URLs embed commit SHAs, so an unbounded dict grows forever (workflow-dashboard leak, 2026-12-28).
ETAG_CACHE_MAX_ENTRIES = 512
TOKEN_ENV_KEYS = ("PI_SCRUMBAN_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "BUZZ_BOARD_GITHUB_TOKEN")

DEFAULT_REPOS: tuple[dict[str, str], ...] = (
    {"repo": "cvolkernick/personal-workspace", "short": "pw", "default_lane": "unassigned"},
    {"repo": "cvolkernick/panamerica-auto-rentals", "short": "panamerica", "default_lane": "lane:panamerica"},
    {"repo": "cvolkernick/booking-engine", "short": "booking", "default_lane": "lane:panamerica"},
    {"repo": "cvolkernick/gethelpfrom-ai", "short": "gethelp", "default_lane": "lane:ventures"},
    {"repo": "cvolkernick/mikrafts", "short": "mikrafts", "default_lane": "lane:ventures"},
    {"repo": "cvolkernick/atlasgo-demo", "short": "atlasgo", "default_lane": "lane:ventures"},
    {"repo": "cvolkernick/1cd-app-stripe", "short": "1cd", "default_lane": "lane:ventures"},
)

DEFAULT_WIP_LIMITS: dict[str, int] = {
    "ready": 10,
    "in_progress": 6,
    "pending_review": 6,
    "blocked": 3,
}

DEFAULT_BUDGET_LIMITS: dict[str, int] = {
    "x-ultra": 2,
    "muse": 2,
    "antigravity": 2,
}

COLUMNS: tuple[dict[str, Any], ...] = (
    {"id": "backlog", "title": "Backlog", "collapsible": False},
    {"id": "ready", "title": "Groomed & Ready", "collapsible": False},
    {"id": "in_progress", "title": "In Progress", "collapsible": False},
    {"id": "pending_review", "title": "Pending Review", "collapsible": False},
    {"id": "blocked", "title": "Blocked", "collapsible": False},
    {"id": "done", "title": "Done (7d)", "collapsible": True},
)

LANES: tuple[dict[str, str], ...] = (
    {"id": "lane:fcc", "title": "FCC / Treasury"},
    {"id": "lane:fitdash", "title": "FitDash"},
    {"id": "lane:panamerica", "title": "Panamerica"},
    {"id": "lane:horizon", "title": "Horizon"},
    {"id": "lane:growth", "title": "Growth"},
    {"id": "lane:platform", "title": "Platform"},
    {"id": "lane:ventures", "title": "Ventures"},
    {"id": "unassigned", "title": "Unassigned Lane"},
)

VALID_LANE_IDS = {lane["id"] for lane in LANES}

LEGACY_LABEL_TO_LANE: dict[str, str] = {
    # FCC
    "fcc": "lane:fcc",
    "treasury": "lane:fcc",
    "financial-command": "lane:fcc",
    "finance": "lane:fcc",
    # FitDash
    "fitdash": "lane:fitdash",
    "fitness": "lane:fitdash",
    "nourish": "lane:fitdash",
    "health": "lane:fitdash",
    # Panamerica
    "panamerica": "lane:panamerica",
    "auto-fleet": "lane:panamerica",
    "fleet": "lane:panamerica",
    "booking-engine": "lane:panamerica",
    "rentals": "lane:panamerica",
    # Horizon
    "horizon": "lane:horizon",
    "daily-brief": "lane:horizon",
    "brief": "lane:horizon",
    # Growth
    "growth": "lane:growth",
    "youtube": "lane:growth",
    "marketing": "lane:growth",
    "content": "lane:growth",
    "seo": "lane:growth",
    "byline": "lane:growth",
    # Platform
    "platform": "lane:platform",
    "infra": "lane:platform",
    "ops": "lane:platform",
    "orchestra": "lane:platform",
    "projects-dashboard": "lane:platform",
    "ci": "lane:platform",
    "devops": "lane:platform",
    # Ventures
    "ventures": "lane:ventures",
    "mikrafts": "lane:ventures",
    "gethelpfrom-ai": "lane:ventures",
    "atlasgo": "lane:ventures",
    "1cd": "lane:ventures",
    "1cd-app-stripe": "lane:ventures",
    "delivery": "lane:ventures",
}

STATUS_PRECEDENCE: tuple[tuple[str, str], ...] = (
    ("status:blocked", "blocked"),
    ("status:pending-review", "pending_review"),
    ("status:in-progress", "in_progress"),
    ("status:ready", "ready"),
)

BUDGET_POOLS: tuple[str, ...] = ("x-ultra", "muse", "antigravity")

PRIORITY_ORDER: dict[str | None, int] = {
    "P0": 0,
    "P1": 1,
    "P2": 2,
    None: 3,
}

# Age warning thresholds in hours: (amber_hours, red_hours, reason_label)
AGE_THRESHOLDS: dict[str, tuple[float, float, str]] = {
    "in_progress": (48.0, 96.0, "In Progress > 48h"),
    "pending_review": (168.0, 336.0, "Pending Review > 7d"),
    "ready": (504.0, 840.0, "Ready > 21d"),
}

_PR_REF_RE = re.compile(
    r"(?i)\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?|refs?)\s*:?\s*"
    r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)\b"
)

_REASON_PREFIX_RE = re.compile(
    r"(?i)^(?:[-*]\s*)?(?:\*\*)?(needs[- ]chris|decision|poker(?:[- ]spread)?|spread|reason|blocked(?: on)?|ask)(?:\*\*)?\s*:\s*(.+)$"
)

_FENCE = chr(96) * 3
_INLINE_CODE_RE = re.compile(chr(96) + r"([^" + chr(96) + r"]+)" + chr(96))


class ScrumbanAuthError(RuntimeError):
    """Raised when no GitHub token is configured."""


class ScrumbanGitHubError(RuntimeError):
    """Raised on upstream GitHub API errors."""


def _gh_auth_token() -> str:
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def resolve_token(env: Mapping[str, str] | None = None) -> str:
    """Resolve GitHub token from env vars (or 'gh auth token' when env is omitted)."""
    source = os.environ if env is None else env
    for key in TOKEN_ENV_KEYS:
        value = (source.get(key) or "").strip()
        if value:
            return value
    if env is None:
        token = _gh_auth_token()
        if token:
            return token
    raise ScrumbanAuthError("GitHub token is not configured")


def _short_repo_name(full_repo: str) -> str:
    known = {r["repo"].lower(): r["short"] for r in DEFAULT_REPOS}
    if full_repo.lower() in known:
        return known[full_repo.lower()]
    return full_repo.split("/")[-1][:14]


def _default_lane_for_repo(full_repo: str) -> str:
    known = {r["repo"].lower(): r["default_lane"] for r in DEFAULT_REPOS}
    return known.get(full_repo.lower(), "unassigned")


def load_config(
    config_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load repo allowlist, WIP limits, and budget limits from JSON + env overrides."""
    source = os.environ if env is None else env
    path = config_path
    if path is None:
        env_path = (source.get("SCRUMBAN_CONFIG") or "").strip()
        path = Path(env_path) if env_path else DEFAULT_CONFIG_PATH

    raw: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            raw = {}

    repos: list[dict[str, str]] = []
    env_repos = (source.get("SCRUMBAN_REPOS") or "").strip()
    if env_repos:
        parsed_list: list[str] = []
        if env_repos.startswith("["):
            try:
                arr = json.loads(env_repos)
                if isinstance(arr, list):
                    parsed_list = [str(x).strip() for x in arr if str(x).strip()]
            except json.JSONDecodeError:
                parsed_list = []
        else:
            parsed_list = [x.strip() for x in env_repos.split(",") if x.strip()]
        for full in parsed_list:
            if "/" in full:
                repos.append(
                    {
                        "repo": full,
                        "short": _short_repo_name(full),
                        "default_lane": _default_lane_for_repo(full),
                    }
                )
    else:
        raw_repos = raw.get("repos")
        if isinstance(raw_repos, list) and raw_repos:
            for item in raw_repos:
                if isinstance(item, str) and "/" in item:
                    repos.append(
                        {
                            "repo": item,
                            "short": _short_repo_name(item),
                            "default_lane": _default_lane_for_repo(item),
                        }
                    )
                elif isinstance(item, dict) and "/" in str(item.get("repo") or ""):
                    full = str(item["repo"]).strip()
                    lane = str(item.get("default_lane") or _default_lane_for_repo(full)).strip()
                    if lane not in VALID_LANE_IDS:
                        lane = "unassigned"
                    repos.append(
                        {
                            "repo": full,
                            "short": str(item.get("short") or _short_repo_name(full)).strip(),
                            "default_lane": lane,
                        }
                    )

    if not repos:
        repos = [dict(r) for r in DEFAULT_REPOS]

    wip_limits = dict(DEFAULT_WIP_LIMITS)
    if isinstance(raw.get("wip_limits"), dict):
        for k, v in raw["wip_limits"].items():
            if k in wip_limits and isinstance(v, int) and v >= 0:
                wip_limits[k] = v

    budget_limits = dict(DEFAULT_BUDGET_LIMITS)
    if isinstance(raw.get("budget_limits"), dict):
        for k, v in raw["budget_limits"].items():
            if k in budget_limits and isinstance(v, int) and v >= 0:
                budget_limits[k] = v

    return {
        "repos": repos,
        "wip_limits": wip_limits,
        "budget_limits": budget_limits,
    }


def parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _label_names(issue: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for lbl in issue.get("labels") or []:
        if isinstance(lbl, str):
            name = lbl.strip()
        elif isinstance(lbl, Mapping):
            name = str(lbl.get("name") or "").strip()
        else:
            name = ""
        if name:
            out.append(name)
    return out


def classify_column(state: str, labels: list[str]) -> str:
    if str(state).lower() == "closed":
        return "done"
    lowered = {lbl.lower() for lbl in labels}
    for label_name, col_id in STATUS_PRECEDENCE:
        if label_name in lowered:
            return col_id
    return "backlog"


def classify_lane(labels: list[str], default_lane: str = "unassigned") -> str:
    lowered = [lbl.lower() for lbl in labels]
    # 1. Explicit lane:* label wins
    for lbl in lowered:
        if lbl in VALID_LANE_IDS:
            return lbl
    # 2. Legacy unprefixed label mapping
    for lbl in lowered:
        mapped = LEGACY_LABEL_TO_LANE.get(lbl)
        if mapped:
            return mapped
    # 3. Repo default lane fallback
    if default_lane in VALID_LANE_IDS:
        return default_lane
    return "unassigned"


def extract_priority(labels: list[str]) -> str | None:
    for lbl in labels:
        low = lbl.lower().strip()
        if low in ("p0", "priority:p0", "prio:p0"):
            return "P0"
        if low in ("p1", "priority:p1", "prio:p1"):
            return "P1"
        if low in ("p2", "priority:p2", "prio:p2"):
            return "P2"
    return None


def extract_budget(labels: list[str]) -> str | None:
    for lbl in labels:
        low = lbl.lower().strip()
        if low.startswith("budget:"):
            val = low.split(":", 1)[1].strip()
            if val in BUDGET_POOLS:
                return val
        if low in BUDGET_POOLS:
            return low
    return None


def extract_estimate(labels: list[str]) -> str | None:
    for lbl in labels:
        low = lbl.lower().strip()
        if low.startswith("est:") and len(low) > 4:
            return lbl.strip()
    return None


def extract_needs_chris_reason(body: str | None) -> str:
    """Extract a concise 1-line reason / poker-spread note from an issue body."""
    if not body:
        return ""
    fallback = ""
    for raw_line in str(body).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(_FENCE) or line.startswith("---"):
            continue
        m = _REASON_PREFIX_RE.match(line)
        if m:
            note = m.group(2).strip()
            return note[:140] + ("…" if len(note) > 140 else "")
        if not fallback:
            clean = re.sub(r"^[-*]\s+", "", line)
            clean = _INLINE_CODE_RE.sub(r"\1", clean)
            fallback = clean
    if not fallback:
        return ""
    return fallback[:140] + ("…" if len(fallback) > 140 else "")


def compute_age_warning(
    column: str,
    age_hours: float | None,
) -> dict[str, Any] | None:
    if age_hours is None or column not in AGE_THRESHOLDS:
        return None
    amber_h, red_h, reason = AGE_THRESHOLDS[column]
    if age_hours <= amber_h:
        return None
    level = "red" if age_hours > red_h else "amber"
    if age_hours >= 48.0:
        label = f"{int(age_hours // 24)}d"
    else:
        label = f"{int(age_hours)}h"
    return {
        "level": level,
        "label": label,
        "reason": reason,
        "age_hours": round(age_hours, 1),
    }


def extract_pr_issue_refs(
    pr: Mapping[str, Any],
    pr_repo: str,
) -> list[tuple[str, int]]:
    """Return list of (target_repo_lower, issue_number) referenced by a PR."""
    text = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
    seen: set[tuple[str, int]] = set()
    refs: list[tuple[str, int]] = []
    for match in _PR_REF_RE.finditer(text):
        repo_part = (match.group(1) or pr_repo).strip().lower()
        num = int(match.group(2))
        key = (repo_part, num)
        if key not in seen:
            seen.add(key)
            refs.append(key)
    return refs


class GitHubETagClient:
    """GitHub REST client with conditional ETag caching (If-None-Match -> 304)."""

    def __init__(
        self,
        token: str,
        api_host: str = API_HOST,
        opener: Callable[..., Any] | None = None,
        etag_cache_max: int = ETAG_CACHE_MAX_ENTRIES,
    ) -> None:
        self.token = token
        self.api_host = api_host.rstrip("/")
        self._opener = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._etag_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._etag_cache_max = max(1, int(etag_cache_max))
        self.stats = {"requests": 0, "etag_hits": 0, "network_200": 0}

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> "GitHubETagClient":
        return cls(resolve_token(env))

    def get_json(self, path_or_url: str) -> tuple[Any, bool, dict[str, str]]:
        """GET JSON with ETag conditional request.

        Returns (data, from_304_cache, response_headers_lower).
        """
        url = (
            path_or_url
            if path_or_url.startswith("http://") or path_or_url.startswith("https://")
            else f"{self.api_host}{path_or_url}"
        )
        with self._lock:
            cached = self._etag_cache.get(url)
            if cached is not None:
                self._etag_cache.move_to_end(url)
            etag = cached.get("etag") if cached else None

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "projects-dashboard-scrumban",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if etag:
            headers["If-None-Match"] = etag

        req = urllib.request.Request(url, headers=headers, method="GET")
        with self._lock:
            self.stats["requests"] += 1

        try:
            with self._opener(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                data = json.loads(raw) if raw else None
                new_etag = resp_headers.get("etag")
                with self._lock:
                    self.stats["network_200"] += 1
                    self._etag_cache[url] = {
                        "etag": new_etag,
                        "data": data,
                        "headers": resp_headers,
                    }
                    self._etag_cache.move_to_end(url)
                    while len(self._etag_cache) > self._etag_cache_max:
                        self._etag_cache.popitem(last=False)
                return data, False, resp_headers
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and cached is not None:
                with self._lock:
                    self.stats["etag_hits"] += 1
                return cached["data"], True, dict(cached.get("headers") or {})
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            raise ScrumbanGitHubError(f"GitHub HTTP {exc.code} on {url}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ScrumbanGitHubError(f"GitHub network error on {url}: {exc.reason}") from exc

    def _get_paginated(self, initial_path: str, max_pages: int = MAX_PAGES) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = initial_path
        pages = 0
        while next_url and pages < max_pages:
            data, _hit, headers = self.get_json(next_url)
            if isinstance(data, list):
                items.extend(x for x in data if isinstance(x, dict))
            pages += 1
            next_url = _parse_next_link(headers.get("link"))
        return items

    def fetch_repo_bundle(self, repo: str, since_iso: str) -> dict[str, Any]:
        open_issues = self._get_paginated(
            f"/repos/{repo}/issues?state=open&per_page=100&sort=updated&direction=desc"
        )
        closed_issues = self._get_paginated(
            f"/repos/{repo}/issues?state=closed&since={urllib.parse.quote(since_iso)}&per_page=100&sort=updated&direction=desc"
        )
        open_prs = self._get_paginated(
            f"/repos/{repo}/pulls?state=open&per_page=100&sort=updated&direction=desc"
        )
        pr_ci: dict[int, str] = {}
        for pr in open_prs[:30]:
            pr_num = pr.get("number")
            head = pr.get("head") if isinstance(pr.get("head"), Mapping) else {}
            sha = str(head.get("sha") or "").strip()
            if pr_num is None or not sha:
                continue
            pr_ci[int(pr_num)] = self.fetch_commit_ci_state(repo, sha)
        return {
            "open_issues": open_issues,
            "closed_issues": closed_issues,
            "open_prs": open_prs,
            "pr_ci": pr_ci,
        }

    def fetch_commit_ci_state(self, repo: str, sha: str) -> str:
        """Return normalized CI state: success | failure | pending | unknown."""
        try:
            data, _hit, _hdrs = self.get_json(f"/repos/{repo}/commits/{sha}/status")
            if isinstance(data, Mapping):
                state = str(data.get("state") or "").lower()
                total = int(data.get("total_count") or 0)
                if total > 0 and state in ("success", "failure", "error", "pending"):
                    return "failure" if state == "error" else state
        except ScrumbanGitHubError:
            pass
        try:
            checks, _hit, _hdrs = self.get_json(f"/repos/{repo}/commits/{sha}/check-runs")
            if isinstance(checks, Mapping):
                runs = checks.get("check_runs") or []
                if isinstance(runs, list) and runs:
                    conclusions = {str(r.get("conclusion") or "").lower() for r in runs if isinstance(r, Mapping)}
                    statuses = {str(r.get("status") or "").lower() for r in runs if isinstance(r, Mapping)}
                    if any(c in ("failure", "timed_out", "cancelled", "action_required") for c in conclusions):
                        return "failure"
                    if any(s in ("queued", "in_progress") for s in statuses):
                        return "pending"
                    if all(c in ("success", "neutral", "skipped") for c in conclusions if c):
                        return "success"
        except ScrumbanGitHubError:
            pass
        return "unknown"


def _parse_next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        if 'rel="next"' in part:
            m = re.search(r"<([^>]+)>", part)
            if m:
                return m.group(1)
    return None


def project_board(
    repo_bundles: Mapping[str, Mapping[str, Any]],
    config: Mapping[str, Any],
    now: datetime | None = None,
    repo_errors: Mapping[str, str] | None = None,
    cache_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the full 2D Scrumban JSON payload from raw repo issue/PR bundles."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    done_cutoff = current - timedelta(days=DONE_WINDOW_DAYS)

    # Index open PRs by (target_repo_lower, issue_number)
    linked_prs_by_issue: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for repo_name, bundle in repo_bundles.items():
        repo_lower = repo_name.lower()
        pr_ci = bundle.get("pr_ci") or {}
        for pr in bundle.get("open_prs") or []:
            if not isinstance(pr, Mapping):
                continue
            pr_num = pr.get("number")
            if pr_num is None:
                continue
            pr_info = {
                "repo": repo_name,
                "repo_short": _short_repo_name(repo_name),
                "number": int(pr_num),
                "title": str(pr.get("title") or ""),
                "url": str(pr.get("html_url") or pr.get("url") or ""),
                "draft": bool(pr.get("draft")),
                "ci_state": str(pr_ci.get(int(pr_num)) or pr.get("ci_state") or "unknown"),
            }
            for target_repo, issue_num in extract_pr_issue_refs(pr, repo_lower):
                key = (target_repo, issue_num)
                bucket = linked_prs_by_issue.setdefault(key, [])
                if not any(
                    existing["repo"].lower() == repo_lower and existing["number"] == pr_info["number"]
                    for existing in bucket
                ):
                    bucket.append(pr_info)

    cards: list[dict[str, Any]] = []
    seen_cards: set[tuple[str, int]] = set()

    for repo_entry in config["repos"]:
        repo_name = repo_entry["repo"]
        repo_lower = repo_name.lower()
        bundle = repo_bundles.get(repo_name) or repo_bundles.get(repo_lower) or {}
        raw_items = list(bundle.get("open_issues") or []) + list(bundle.get("closed_issues") or [])

        for issue in raw_items:
            if not isinstance(issue, Mapping):
                continue
            # Exclude PRs from issue cards
            if issue.get("pull_request"):
                continue
            number = issue.get("number")
            if number is None:
                continue
            card_key = (repo_lower, int(number))
            if card_key in seen_cards:
                continue

            state = str(issue.get("state") or "open").lower()
            if state == "closed":
                closed_dt = parse_iso_utc(issue.get("closed_at"))
                if closed_dt is None or closed_dt < done_cutoff:
                    continue

            seen_cards.add(card_key)
            labels = _label_names(issue)
            lowered_labels = {lbl.lower() for lbl in labels}

            column = classify_column(state, labels)
            lane = classify_lane(labels, default_lane=repo_entry.get("default_lane", "unassigned"))
            priority = extract_priority(labels)
            budget = extract_budget(labels)
            estimate = extract_estimate(labels)
            risk_dangerous = "risk:dangerous" in lowered_labels
            needs_chris = "needs-chris" in lowered_labels and state == "open"
            parked = "status:parked" in lowered_labels or "parked" in lowered_labels

            ref_dt = parse_iso_utc(issue.get("updated_at")) or parse_iso_utc(issue.get("created_at"))
            age_hours: float | None = None
            if ref_dt is not None:
                age_hours = max(0.0, (current - ref_dt).total_seconds() / 3600.0)

            age_warning = compute_age_warning(column, age_hours)
            linked_prs = linked_prs_by_issue.get(card_key, [])

            card = {
                "id": f"{repo_name}#{int(number)}",
                "repo": repo_name,
                "repo_short": repo_entry.get("short") or _short_repo_name(repo_name),
                "number": int(number),
                "title": str(issue.get("title") or ""),
                "url": str(issue.get("html_url") or issue.get("url") or f"https://github.com/{repo_name}/issues/{int(number)}"),
                "state": state,
                "column": column,
                "lane": lane,
                "priority": priority,
                "budget": budget,
                "estimate": estimate,
                "risk_dangerous": risk_dangerous,
                "needs_chris": needs_chris,
                "parked": parked,
                "labels": labels,
                "updated_at": issue.get("updated_at"),
                "created_at": issue.get("created_at"),
                "closed_at": issue.get("closed_at"),
                "age_hours": round(age_hours, 1) if age_hours is not None else None,
                "age_warning": age_warning,
                "linked_prs": linked_prs,
                "reason": extract_needs_chris_reason(issue.get("body")) if needs_chris else "",
            }
            cards.append(card)

    # Sort cards inside cells: P0 -> P2 -> unranked, then newest updated first
    cards.sort(
        key=lambda c: (
            PRIORITY_ORDER.get(c["priority"], 3),
            -(parse_iso_utc(c.get("updated_at")).timestamp() if parse_iso_utc(c.get("updated_at")) else 0.0),
            c["number"],
        )
    )

    needs_chris_items = [
        {
            "id": c["id"],
            "repo": c["repo"],
            "repo_short": c["repo_short"],
            "number": c["number"],
            "title": c["title"],
            "url": c["url"],
            "priority": c["priority"],
            "lane": c["lane"],
            "column": c["column"],
            "reason": c["reason"],
            "risk_dangerous": c["risk_dangerous"],
        }
        for c in cards
        if c["needs_chris"]
    ]
    needs_chris_items.sort(
        key=lambda c: (PRIORITY_ORDER.get(c["priority"], 3), c["repo_short"], c["number"])
    )

    # Column counts vs WIP limits (non-parked open items for active columns)
    col_counts: dict[str, int] = {col["id"]: 0 for col in COLUMNS}
    for c in cards:
        if c["parked"] and c["column"] != "done":
            continue
        col_counts[c["column"]] = col_counts.get(c["column"], 0) + 1

    wip_limits = dict(config["wip_limits"])
    column_wip = {
        col["id"]: {
            "count": col_counts.get(col["id"], 0),
            "limit": wip_limits.get(col["id"]),
            "over": (
                wip_limits.get(col["id"]) is not None
                and col_counts.get(col["id"], 0) > wip_limits[col["id"]]
            ),
        }
        for col in COLUMNS
    }

    # Budget pool active WIP breakdown (in_progress non-parked items)
    budget_limits = dict(config["budget_limits"])
    budget_counts: dict[str, int] = {pool: 0 for pool in BUDGET_POOLS}
    for c in cards:
        if c["column"] == "in_progress" and not c["parked"] and c["budget"] in budget_counts:
            budget_counts[c["budget"]] += 1

    budget_wip = {
        pool: {
            "count": budget_counts[pool],
            "limit": budget_limits.get(pool, 2),
            "over": budget_counts[pool] > budget_limits.get(pool, 2),
        }
        for pool in BUDGET_POOLS
    }

    # Build 2D matrix index: lane_id -> column_id -> list[card_id]
    matrix: dict[str, dict[str, list[str]]] = {
        lane["id"]: {col["id"]: [] for col in COLUMNS} for lane in LANES
    }
    for c in cards:
        matrix[c["lane"]][c["column"]].append(c["id"])

    return {
        "ok": True,
        "generated_at": current.isoformat(),
        "repos": list(config["repos"]),
        "columns": [dict(c) for c in COLUMNS],
        "lanes": [dict(l) for l in LANES],
        "needs_chris": needs_chris_items,
        "cards": cards,
        "matrix": matrix,
        "kpi": {
            "columns": column_wip,
            "budgets": budget_wip,
            "total_open": sum(1 for c in cards if c["state"] == "open"),
            "total_done_7d": sum(1 for c in cards if c["column"] == "done"),
            "total_parked": sum(1 for c in cards if c["parked"]),
            "total_needs_chris": len(needs_chris_items),
        },
        "repo_errors": dict(repo_errors or {}),
        "cache": dict(cache_meta or {}),
    }


class ScrumbanService:
    """Thread-safe 60s TTL cache + conditional ETag GitHub fetcher."""

    def __init__(
        self,
        client_factory: Callable[[], GitHubETagClient] | None = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        config_path: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._client_factory = client_factory or (lambda: GitHubETagClient.from_environment(env))
        self._client: GitHubETagClient | None = None
        self.ttl_seconds = ttl_seconds
        self._clock = clock or time.monotonic
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._config_path = config_path
        self._env = env
        self._lock = threading.Lock()
        self._cached_payload: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    def _get_client(self) -> GitHubETagClient:
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    def get_board(self, refresh: bool = False) -> dict[str, Any]:
        now_mono = self._clock()
        with self._lock:
            if (
                not refresh
                and self._cached_payload is not None
                and (now_mono - self._cached_at) < self.ttl_seconds
            ):
                age_s = round(now_mono - self._cached_at, 1)
                payload = dict(self._cached_payload)
                payload["cache"] = {
                    **dict(payload.get("cache") or {}),
                    "hit": True,
                    "age_seconds": age_s,
                    "ttl_seconds": self.ttl_seconds,
                }
                return payload

        client = self._get_client()
        config = load_config(config_path=self._config_path, env=self._env)
        current = self._now_fn().astimezone(timezone.utc)
        since_iso = (current - timedelta(days=DONE_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")

        before_reqs = client.stats["requests"]
        before_etag = client.stats["etag_hits"]

        bundles: dict[str, dict[str, Any]] = {}
        repo_errors: dict[str, str] = {}
        for entry in config["repos"]:
            repo = entry["repo"]
            try:
                bundles[repo] = client.fetch_repo_bundle(repo, since_iso)
            except ScrumbanGitHubError as exc:
                repo_errors[repo] = str(exc)

        cache_meta = {
            "hit": False,
            "age_seconds": 0.0,
            "ttl_seconds": self.ttl_seconds,
            "requests": client.stats["requests"] - before_reqs,
            "etag_hits": client.stats["etag_hits"] - before_etag,
            "total_etag_hits": client.stats["etag_hits"],
        }
        payload = project_board(
            bundles,
            config,
            now=current,
            repo_errors=repo_errors,
            cache_meta=cache_meta,
        )
        with self._lock:
            self._cached_payload = payload
            self._cached_at = self._clock()
        return payload


_DEFAULT_SERVICE = ScrumbanService()


def get_scrumban_board(refresh: bool = False, fixture: bool = False) -> dict[str, Any]:
    """Entry point used by server.py."""
    if fixture or (os.environ.get("SCRUMBAN_FIXTURE", "").strip().lower() in ("1", "true", "yes")):
        return fixture_board_payload()
    return _DEFAULT_SERVICE.get_board(refresh=refresh)


def fixture_board_payload(now: datetime | None = None) -> dict[str, Any]:
    """Deterministic multi-repo fixture payload for local preview & visual proof."""
    current = (now or datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)).astimezone(timezone.utc)

    def iso_ago(hours: float) -> str:
        return (current - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    config = load_config()
    bundles: dict[str, dict[str, Any]] = {
        "cvolkernick/personal-workspace": {
            "open_issues": [
                {
                    "number": 1481,
                    "title": "FCC P1/P2 refactor: cashflow waterfall & schema adapter hardening",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1481",
                    "labels": [{"name": "lane:fcc"}, {"name": "status:in-progress"}, {"name": "P0"}, {"name": "budget:x-ultra"}, {"name": "est:L"}, {"name": "risk:dangerous"}],
                    "updated_at": iso_ago(62),
                    "created_at": iso_ago(96),
                    "body": "Non-destructive schema adapter + waterfall cards.",
                },
                {
                    "number": 1482,
                    "title": "FitDash UX overhaul: mobile macro rings & ingredient stock flags",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1482",
                    "labels": [{"name": "fitdash"}, {"name": "status:in-progress"}, {"name": "P1"}, {"name": "budget:muse"}, {"name": "est:M"}],
                    "updated_at": iso_ago(14),
                    "created_at": iso_ago(40),
                    "body": "Legacy unprefixed fitdash label maps to lane:fitdash.",
                },
                {
                    "number": 1485,
                    "title": "Upgrade projects-dashboard into 2D Scrumban board across 7 repos",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1485",
                    "labels": [{"name": "lane:platform"}, {"name": "status:pending-review"}, {"name": "P1"}, {"name": "budget:x-ultra"}, {"name": "est:M"}],
                    "updated_at": iso_ago(6),
                    "created_at": iso_ago(12),
                    "body": "Thin read-only projection over GitHub Issues.",
                },
                {
                    "number": 1410,
                    "title": "Horizon daily brief: add 72h cashflow runway callout",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1410",
                    "labels": [{"name": "horizon"}, {"name": "status:ready"}, {"name": "P2"}, {"name": "budget:antigravity"}, {"name": "est:S"}],
                    "updated_at": iso_ago(560),
                    "created_at": iso_ago(600),
                    "body": "Ready > 21d triggers amber age badge.",
                },
                {
                    "number": 1460,
                    "title": "YouTube channel analytics OAuth token auto-renewal",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1460",
                    "labels": [{"name": "youtube"}, {"name": "status:blocked"}, {"name": "P1"}, {"name": "needs-chris"}, {"name": "est:S"}],
                    "updated_at": iso_ago(30),
                    "created_at": iso_ago(120),
                    "body": "Needs Chris: Approve Google Cloud OAuth consent screen re-verification on personal account.",
                },
                {
                    "number": 1399,
                    "title": "Archive old treasury history scrub script",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1399",
                    "labels": [{"name": "status:parked"}, {"name": "P2"}],
                    "updated_at": iso_ago(200),
                    "created_at": iso_ago(300),
                    "body": "Parked until Phase 2 Wave 4.",
                },
            ],
            "closed_issues": [
                {
                    "number": 1480,
                    "title": "Pi cutover: FCC live root follows master",
                    "state": "closed",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/issues/1480",
                    "labels": [{"name": "lane:platform"}, {"name": "P0"}],
                    "updated_at": iso_ago(18),
                    "created_at": iso_ago(50),
                    "closed_at": iso_ago(18),
                },
            ],
            "open_prs": [
                {
                    "number": 1486,
                    "title": "feat(projects-dashboard): 2D Scrumban board upgrade",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/pull/1486",
                    "draft": False,
                    "body": "Fixes #1485",
                    "ci_state": "success",
                },
                {
                    "number": 1487,
                    "title": "feat(fcc): cashflow waterfall hardening",
                    "html_url": "https://github.com/cvolkernick/personal-workspace/pull/1487",
                    "draft": True,
                    "body": "Refs #1481",
                    "ci_state": "pending",
                },
            ],
            "pr_ci": {1486: "success", 1487: "pending"},
        },
        "cvolkernick/panamerica-auto-rentals": {
            "open_issues": [
                {
                    "number": 142,
                    "title": "Owner portal: add GPS tracker & kill-switch billing line item",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/panamerica-auto-rentals/issues/142",
                    "labels": [{"name": "status:pending-review"}, {"name": "P1"}, {"name": "budget:x-ultra"}, {"name": "est:M"}],
                    "updated_at": iso_ago(192),
                    "created_at": iso_ago(240),
                    "body": "Pending review > 7d triggers amber warning.",
                },
                {
                    "number": 145,
                    "title": "Confirm Stripe payout reserve threshold for Q1 fleet expansion",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/panamerica-auto-rentals/issues/145",
                    "labels": [{"name": "status:blocked"}, {"name": "P0"}, {"name": "needs-chris"}, {"name": "risk:dangerous"}],
                    "updated_at": iso_ago(5),
                    "created_at": iso_ago(20),
                    "body": "Poker spread: 10% vs 15% reserve — needs Chris call before flipping live settlement rule.",
                },
            ],
            "closed_issues": [
                {
                    "number": 140,
                    "title": "Publish Final v2026-12-21 Management Agreement & Exhibit A PDFs",
                    "state": "closed",
                    "html_url": "https://github.com/cvolkernick/panamerica-auto-rentals/issues/140",
                    "labels": [{"name": "P0"}],
                    "updated_at": iso_ago(8),
                    "created_at": iso_ago(24),
                    "closed_at": iso_ago(8),
                }
            ],
            "open_prs": [
                {
                    "number": 143,
                    "title": "feat(portal): telematics expense line item",
                    "html_url": "https://github.com/cvolkernick/panamerica-auto-rentals/pull/143",
                    "draft": False,
                    "body": "Closes #142",
                    "ci_state": "failure",
                }
            ],
            "pr_ci": {143: "failure"},
        },
        "cvolkernick/booking-engine": {
            "open_issues": [
                {
                    "number": 3,
                    "title": "Mobile visual checkout + ID/insurance attestation preview UI",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/booking-engine/issues/3",
                    "labels": [{"name": "status:in-progress"}, {"name": "P0"}, {"name": "budget:antigravity"}, {"name": "est:M"}],
                    "updated_at": iso_ago(4),
                    "created_at": iso_ago(10),
                    "body": "Cloudflare Pages preview URL for phone walkthrough.",
                }
            ],
            "closed_issues": [
                {
                    "number": 1,
                    "title": "[spec] Core booking engine v1 - locked D1-D10",
                    "state": "closed",
                    "html_url": "https://github.com/cvolkernick/booking-engine/issues/1",
                    "labels": [{"name": "P0"}],
                    "updated_at": iso_ago(12),
                    "created_at": iso_ago(36),
                    "closed_at": iso_ago(12),
                }
            ],
            "open_prs": [],
            "pr_ci": {},
        },
        "cvolkernick/mikrafts": {
            "open_issues": [
                {
                    "number": 4,
                    "title": "Relink Vercel production project to cvolkernick/mikrafts",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/mikrafts/issues/4",
                    "labels": [{"name": "status:ready"}, {"name": "P1"}, {"name": "needs-chris"}, {"name": "est:S"}],
                    "updated_at": iso_ago(3),
                    "created_at": iso_ago(3),
                    "body": "Decision: Tap Connect Git Repository in Vercel dashboard for mikrafts.",
                }
            ],
            "closed_issues": [],
            "open_prs": [],
            "pr_ci": {},
        },
        "cvolkernick/gethelpfrom-ai": {
            "open_issues": [
                {
                    "number": 2,
                    "title": "Landing page waitlist form spam protection",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/gethelpfrom-ai/issues/2",
                    "labels": [{"name": "P2"}, {"name": "est:S"}],
                    "updated_at": iso_ago(48),
                    "created_at": iso_ago(72),
                    "body": "Backlog item with no status:* label.",
                }
            ],
            "closed_issues": [],
            "open_prs": [],
            "pr_ci": {},
        },
        "cvolkernick/atlasgo-demo": {
            "open_issues": [
                {
                    "number": 1,
                    "title": "Polish invoice PDF fixture & partner demo walkthrough",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/atlasgo-demo/issues/1",
                    "labels": [{"name": "status:ready"}, {"name": "P2"}, {"name": "budget:muse"}, {"name": "est:S"}],
                    "updated_at": iso_ago(20),
                    "created_at": iso_ago(24),
                    "body": "Internal demo prep.",
                }
            ],
            "closed_issues": [],
            "open_prs": [],
            "pr_ci": {},
        },
        "cvolkernick/1cd-app-stripe": {
            "open_issues": [
                {
                    "number": 7,
                    "title": "Webhook idempotency check for payout retries",
                    "state": "open",
                    "html_url": "https://github.com/cvolkernick/1cd-app-stripe/issues/7",
                    "labels": [{"name": "status:in-progress"}, {"name": "P1"}, {"name": "budget:x-ultra"}, {"name": "est:M"}],
                    "updated_at": iso_ago(110),
                    "created_at": iso_ago(150),
                    "body": "In Progress > 96h triggers red age badge.",
                }
            ],
            "closed_issues": [],
            "open_prs": [],
            "pr_ci": {},
        },
    }
    return project_board(
        bundles,
        config,
        now=current,
        cache_meta={"hit": False, "fixture": True, "age_seconds": 0.0, "ttl_seconds": DEFAULT_TTL_SECONDS, "etag_hits": 0, "requests": 0},
    )
