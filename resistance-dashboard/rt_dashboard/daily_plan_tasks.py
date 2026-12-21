"""Daily plan quests synced to Google Tasks (Fitness list).

FitDash owns daily quests (lifts / meals / hydration / sleep / Duchess /
weigh-in / restock). Grocery / restock is never written to Google Tasks
(#554): restock→cart is the default. Day rollover / quest sync must not
recreate purged FitDash grocery GTs. Other FitDash-owned kinds still
mirror to GT unless ``FITDASH_QUEST_GT_SYNC=0``. GTs remain for outside
one-offs and Grok Bot voice capture.

Sync identity:
  * Durable marker in notes: ``[fitdash-quest:YYYY-MM-DD]`` (titles stay human-only).
  * Kind key ``[fitdash-kind:group|slug]`` so title metrics (battery %, grams)
    upsert in place instead of appending a new incomplete leaf.
  * Meal-plan leaves also carry ``[fitdash-meal:YYYY-MM-DD]`` plus
    ``[fitdash-foods:<fp>]`` so same-day food-log regen can purge only those.
  * Local cache when the filesystem persists (Pi). Vercel is ephemeral — do not
    key rollover on cache alone.
  * Known group headers (Training / Cardio / Nutrition / Hydration /
    Shopping / Sleep & recovery) and their children, so unmarked
    user-OAuth leftovers can still be swept.

  ~/.config/resistance-dashboard/daily_quest_cache.json
  { "day": { "list_id": "...", "ids": { "training|group": "taskId", "training|ex-foo": "..." },
             "local_completed": { "training|ex-foo": true } } }

Due date = civil day. Notes = optional motivation + the FitDash marker.
Chris jots, Turo, and Orchestra NOW/NEXT that are not FitDash quests are
never deleted. Meal-plan purge never deletes those either.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import gtasks_bridge as gtb
from .cardio_quest import (
    GROUP as CARDIO_GROUP,
    KIND_KEY as CARDIO_AZM_CACHE_KEY,
    SLUG as CARDIO_AZM_SLUG,
    cardio_spec,
)
from .hydration_quest import (
    GROUP as HYDRATION_GROUP,
    KIND_KEY as HYDRATION_CACHE_KEY,
    SLUG as HYDRATION_SLUG,
    hydration_spec,
)
from .sleep_quest import (
    GROUP as SLEEP_GROUP,
    KIND_KEY as SLEEP_RECOVERY_CACHE_KEY,
    SLUG as SLEEP_RECOVERY_SLUG,
    sleep_spec,
)
from .nutrition_planner import food_logs_fingerprint, format_plan_portion
from .timeutil import local_today_iso


def _coach_hydration_ml():
    """Flat coach-rule water target. Does not write the Hidrate goal."""
    from .hydration_bars import rules_target_ml

    return rules_target_ml()


DEFAULT_LIST_TITLE = "Fitness"
QUEST_MARK_RE = re.compile(r"\[fitdash-quest:(\d{4}-\d{2}-\d{2})\]")
MEAL_MARK_RE = re.compile(r"\[fitdash-meal:(\d{4}-\d{2}-\d{2})\]")
FOODS_FP_RE = re.compile(r"\[fitdash-foods:([0-9a-f]{8,64})\]")
# Planner meal-leaf titles only (issue #321). Not "Cover remaining protein".
MEAL_TITLE_RE = re.compile(
    r"^(Next meal|Later meal|Evening|Optional snack|Earlier meal|Eat)"
    r"(?:\s·\s[^:]+)?:\s",
    re.I,
)
# Stable cache key / slug so gram-in-title updates upsert (issue #345).
PROTEIN_REMAINING_SLUG = "protein-remaining"
PROTEIN_REMAINING_CACHE_KEY = f"nutrition|{PROTEIN_REMAINING_SLUG}"
PROTEIN_REMAINING_TITLE_RE = re.compile(
    r"^cover(?: the)? remaining protein\b",
    re.I,
)
PROTEIN_REMAINING_SLUG_RE = re.compile(
    r"^(protein-remaining|protein-gap)$",
    re.I,
)
PROTEIN_REMAINING_LEGACY_SLUG_RE = re.compile(
    r"^action-nutrition-\d+$",
    re.I,
)
# Stable action slugs so title metrics (hours, grams, clock) cannot
# mint a new incomplete leaf. Identity is kind + civil day (#357).
# One sleep/recovery family: last night vs 8h. Legacy Protect bedtime /
# Sleep battery low titles collapse into sleep-recovery.
PROTECT_BEDTIME_SLUG = "protect-bedtime"
PROTECT_BEDTIME_CACHE_KEY = f"sleep|{PROTECT_BEDTIME_SLUG}"
SLEEP_BATTERY_LOW_SLUG = "sleep-battery-low"
SLEEP_BATTERY_LOW_CACHE_KEY = f"sleep|{SLEEP_BATTERY_LOW_SLUG}"
TRAIN_SESSION_SLUG = "train-session"
TRAIN_SESSION_CACHE_KEY = f"training|{TRAIN_SESSION_SLUG}"
CALORIE_PACE_SLUG = "calorie-pace"
CALORIE_PACE_CACHE_KEY = f"nutrition|{CALORIE_PACE_SLUG}"
SHOP_TOP_SLUG = "shop-top"
SHOP_TOP_CACHE_KEY = f"shopping|{SHOP_TOP_SLUG}"
CARDIO_AZM_TITLE_RE = re.compile(
    r"^(Walk · Zone 2|Cardio)\s+[—-]\s+\d+\s*/\s*\d+\s*AZM\b",
    re.I,
)
HYDRATION_TITLE_RE = re.compile(
    r"^Hydration\s+[—-]\s+\d+\s*/\s*\d+\s*ml\b",
    re.I,
)
KIND_MARK_RE = re.compile(r"\[fitdash-kind:([a-z0-9.|-]+)\]")
PROTECT_BEDTIME_TITLE_RE = re.compile(r"^Protect bedtime\b", re.I)
SLEEP_BATTERY_LOW_TITLE_RE = re.compile(r"^Sleep battery low\b", re.I)
SLEEP_RECOVERY_TITLE_RE = re.compile(
    r"^Sleep\s+[—-]\s+",
    re.I,
)
SLEEP_QUEST_TITLE_RE = re.compile(
    r"^(Protect bedtime|Sleep battery low|Sleep\s+[—-])",
    re.I,
)
PROTECT_BEDTIME_SLUG_RE = re.compile(
    r"^(protect-bedtime|sleep-bed|bedtime)$",
    re.I,
)
PROTECT_BEDTIME_LEGACY_SLUG_RE = re.compile(
    r"^action-sleep-\d+$",
    re.I,
)
SLEEP_BATTERY_LOW_SLUG_RE = re.compile(
    r"^(sleep-battery-low|battery-low)$",
    re.I,
)
TRAIN_SESSION_TITLE_RE = re.compile(
    r"^(Complete today's|Easy |Rest / recover today|Already trained today|(?:Push|Pull|Legs) session complete)\b",
    re.I,
)
CALORIE_PACE_TITLE_RE = re.compile(
    r"^Calorie pace is\b",
    re.I,
)
SHOP_LEAF_TITLE_RE = re.compile(
    r"^(Restock|Get|Add):",
    re.I,
)
GROUP_META = {
    "training": {"title": "Training", "order": 1, "emoji": "🏋️"},
    "cardio": {"title": "Cardio", "order": 2, "emoji": "🏃"},
    "nutrition": {"title": "Nutrition", "order": 3, "emoji": "🍽"},
    "hydration": {"title": "Hydration", "order": 3.5, "emoji": "💧"},
    "shopping": {"title": "Shopping", "order": 4, "emoji": "🛒"},
    "sleep": {"title": "Sleep & recovery", "order": 0, "emoji": "😴"},
    "recovery": {"title": "Sleep & recovery", "order": 0, "emoji": "😴"},
    "other": {"title": "Other", "order": 9, "emoji": "✓"},
}
# FitDash-owned daily quests. Grocery/shopping never seeds GT (#554).
FITDASH_OWNED_QUEST_GROUPS = frozenset(
    {
        "training",
        "cardio",
        "nutrition",
        "hydration",
        "shopping",
        "sleep",
        "recovery",
    }
)
FITDASH_GROCERY_GROUPS = frozenset({"shopping"})
SHOPPING_HEADER_TITLES = frozenset({"Shopping"})
QUEST_GT_SYNC_ENV = "FITDASH_QUEST_GT_SYNC"


def _slug(text: str, limit: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s or "item")[:limit]


def _cache_path() -> Path:
    override = os.environ.get("RESISTANCE_DASHBOARD_CONFIG_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".config" / "resistance-dashboard"
    return base / "daily_quest_cache.json"


def _load_cache() -> dict:
    path = _cache_path()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(data: dict) -> None:
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def cache_key(group: str, slug: str) -> str:
    return f"{group}|{slug}"


def kind_marker(kind_key: str) -> str:
    key = str(kind_key or "").strip()
    return f"[fitdash-kind:{key}]" if key else ""


def kind_from_notes(notes: str) -> Optional[str]:
    match = KIND_MARK_RE.search(notes or "")
    return match.group(1) if match else None


def item_kind_key(item: PlannedItem) -> str:
    if is_protein_remaining_item(item):
        return PROTEIN_REMAINING_CACHE_KEY
    if is_sleep_recovery_item(item):
        return SLEEP_RECOVERY_CACHE_KEY
    if is_cardio_azm_item(item):
        return CARDIO_AZM_CACHE_KEY
    if is_hydration_item(item):
        return HYDRATION_CACHE_KEY
    return cache_key(item.group, item.slug)


def group_header_titles() -> set:
    return {
        str(m.get("title") or "").strip()
        for m in GROUP_META.values()
        if str(m.get("title") or "").strip()
    }


def quest_gt_sync_enabled() -> bool:
    """Non-grocery FitDash quest GT mirror. Default on.

    Grocery is always skipped. Set ``FITDASH_QUEST_GT_SYNC=0`` to stop creating
    lifts/meals/sleep/cardio GTs as well (FitDash-owned; GTs stay for one-offs).
    Completion then uses local daily-tasks state (slug + group + date) so
    Today complete still works without Google Tasks ids. Wearable hits
    (AZM / sleep / hydration) auto-complete that local cache on ensure and
    first paint. A training log or a partial lift check does not (#999).
    """
    raw = (os.environ.get(QUEST_GT_SYNC_ENV) or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def is_grocery_planned_item(item: Optional[PlannedItem]) -> bool:
    if item is None:
        return False
    if str(item.group or "").lower() in FITDASH_GROCERY_GROUPS:
        return True
    if str(item.slug or "").startswith("buy-") or item.slug == SHOP_TOP_SLUG:
        return True
    return bool(SHOP_LEAF_TITLE_RE.match(item.title or ""))


def skip_gt_seed(group: str = "", item: Optional[PlannedItem] = None) -> bool:
    """True → do not create/recreate this leaf as a Google Task."""
    g = str(group or (item.group if item is not None else "") or "").lower()
    if g in FITDASH_GROCERY_GROUPS or is_grocery_planned_item(item):
        return True
    if g in FITDASH_OWNED_QUEST_GROUPS and not quest_gt_sync_enabled():
        return True
    return False


def is_train_session_item(item: PlannedItem) -> bool:
    if str(item.slug or "") == TRAIN_SESSION_SLUG:
        return True
    return looks_like_train_session_title(item.title)


def wearable_quest_hit(
    item: PlannedItem,
    *,
    cardio_hit: bool = False,
    sleep_hit: bool = False,
    train_hit: bool = False,
    hydration_hit: bool = False,
) -> bool:
    """True when the board already meets this leaf's target."""
    # A log hit must not auto-complete the Training session leaf (#999).
    del train_hit
    if is_train_session_item(item):
        return False
    if is_cardio_azm_item(item) and cardio_hit:
        return True
    if is_sleep_recovery_item(item) and sleep_hit:
        return True
    if is_hydration_item(item) and hydration_hit:
        return True
    return False


def is_fitdash_grocery_task(task: Optional[dict]) -> bool:
    """FitDash-originated grocery/restock GT — not a Chris jot."""
    if not isinstance(task, dict):
        return False
    title = str(task.get("title") or "").strip()
    notes = task.get("notes") or ""
    kind = kind_from_notes(notes) or ""
    marked = bool(quest_mark_day(notes) or kind)
    if kind.startswith("shopping|") or kind == "shopping":
        return True
    if title in SHOPPING_HEADER_TITLES and marked:
        return True
    if SHOP_LEAF_TITLE_RE.match(title) and marked:
        return True
    return False


def quest_marker(day: str) -> str:
    return f"[fitdash-quest:{str(day or '')[:10]}]"


def quest_mark_day(notes: str) -> Optional[str]:
    match = QUEST_MARK_RE.search(notes or "")
    if not match:
        return None
    day = match.group(1)
    return day if _is_day_key(day) else None


def quest_notes(motivation: str, day: str, kind_key: str = "") -> str:
    """Human motivation (optional) plus the durable FitDash markers."""
    mark = quest_marker(day)
    extra = QUEST_MARK_RE.sub("", motivation or "")
    extra = MEAL_MARK_RE.sub("", extra)
    extra = FOODS_FP_RE.sub("", extra)
    extra = KIND_MARK_RE.sub("", extra).strip()
    bits = [mark]
    key = str(kind_key or "").strip()
    if key:
        bits.append(kind_marker(key))
    if extra:
        return extra + "\n\n" + "\n".join(bits)
    return "\n".join(bits)


def meal_marker(day: str) -> str:
    return f"[fitdash-meal:{str(day or '')[:10]}]"


def foods_fp_marker(fingerprint: str) -> str:
    fp = str(fingerprint or "").strip()
    return f"[fitdash-foods:{fp}]" if fp else ""


def meal_mark_day(notes: str) -> Optional[str]:
    match = MEAL_MARK_RE.search(notes or "")
    if not match:
        return None
    day = match.group(1)
    return day if _is_day_key(day) else None


def foods_fp_from_notes(notes: str) -> Optional[str]:
    match = FOODS_FP_RE.search(notes or "")
    return match.group(1) if match else None


def meal_quest_notes(
    motivation: str, day: str, foods_fp: str = "", kind_key: str = ""
) -> str:
    """Quest marker + meal-plan ownership + food-log fingerprint."""
    base = quest_notes(motivation, day, kind_key=kind_key)
    marks = [meal_marker(day)]
    fp_mark = foods_fp_marker(foods_fp)
    if fp_mark:
        marks.append(fp_mark)
    return f"{base}\n" + "\n".join(marks)


def is_meal_plan_cache_key(cache_key_s: str) -> bool:
    ck = str(cache_key_s or "")
    return ck.startswith("nutrition|meal-") or ck.startswith("nutrition|food-")


def is_meal_plan_item(item: PlannedItem) -> bool:
    if (item.meal_label or "").strip():
        return True
    slug = str(item.slug or "")
    return slug.startswith("meal-") or slug.startswith("food-")


def looks_like_meal_plan_title(title: str) -> bool:
    return bool(MEAL_TITLE_RE.match((title or "").strip()))


def looks_like_protein_remaining_title(title: str) -> bool:
    return bool(PROTEIN_REMAINING_TITLE_RE.match((title or "").strip()))


def looks_like_cardio_azm_title(title: str) -> bool:
    return bool(CARDIO_AZM_TITLE_RE.match((title or "").strip()))


def is_cardio_azm_cache_key(cache_key_s: str) -> bool:
    ck = str(cache_key_s or "")
    if ck == CARDIO_AZM_CACHE_KEY:
        return True
    if not ck.startswith("cardio|"):
        return False
    slug = ck.split("|", 1)[-1]
    return slug == CARDIO_AZM_SLUG or slug in ("cardio", "azm")


def is_cardio_azm_item(item: PlannedItem) -> bool:
    slug = str(item.slug or "")
    if slug == CARDIO_AZM_SLUG or slug in ("cardio", "azm"):
        return True
    if str(item.group or "") == CARDIO_GROUP:
        return True
    return looks_like_cardio_azm_title(item.title)


def cardio_azm_action_slug(act: dict) -> Optional[str]:
    """Stable slug so AZM progress in the title cannot fork a leaf."""
    aid = str((act or {}).get("id") or "").strip().lower()
    if aid in (CARDIO_AZM_SLUG, "cardio", "azm", CARDIO_AZM_CACHE_KEY):
        return CARDIO_AZM_SLUG
    kind = str((act or {}).get("kind") or "").strip().lower()
    if kind == CARDIO_GROUP:
        return CARDIO_AZM_SLUG
    if looks_like_cardio_azm_title(str((act or {}).get("text") or "")):
        return CARDIO_AZM_SLUG
    return None


def looks_like_hydration_title(title: str) -> bool:
    return bool(HYDRATION_TITLE_RE.match((title or "").strip()))


def is_hydration_item(item: PlannedItem) -> bool:
    slug = str(item.slug or "")
    if slug == HYDRATION_SLUG or slug in ("hydration", "water"):
        return True
    if str(item.group or "") == HYDRATION_GROUP:
        return True
    return looks_like_hydration_title(item.title)


def hydration_action_slug(act: dict) -> Optional[str]:
    """Stable slug so ml progress in the title cannot fork a leaf."""
    aid = str((act or {}).get("id") or "").strip().lower()
    if aid in (HYDRATION_SLUG, "hydration", "water", HYDRATION_CACHE_KEY):
        return HYDRATION_SLUG
    kind = str((act or {}).get("kind") or "").strip().lower()
    if kind == HYDRATION_GROUP:
        return HYDRATION_SLUG
    if looks_like_hydration_title(str((act or {}).get("text") or "")):
        return HYDRATION_SLUG
    return None


def is_protein_remaining_cache_key(cache_key_s: str) -> bool:
    ck = str(cache_key_s or "")
    if ck == PROTEIN_REMAINING_CACHE_KEY:
        return True
    if not ck.startswith("nutrition|"):
        return False
    slug = ck.split("|", 1)[-1]
    return bool(
        PROTEIN_REMAINING_SLUG_RE.match(slug)
        or PROTEIN_REMAINING_LEGACY_SLUG_RE.match(slug)
    )


def is_protein_remaining_item(item: PlannedItem) -> bool:
    slug = str(item.slug or "")
    if slug == PROTEIN_REMAINING_SLUG or PROTEIN_REMAINING_SLUG_RE.match(slug):
        return True
    return looks_like_protein_remaining_title(item.title)


def protein_remaining_action_slug(act: dict) -> Optional[str]:
    """Stable slug for protein-remaining actions even when grams/title shift."""
    aid = str((act or {}).get("id") or "").strip().lower()
    if aid == PROTEIN_REMAINING_SLUG or PROTEIN_REMAINING_SLUG_RE.match(aid):
        return PROTEIN_REMAINING_SLUG
    if looks_like_protein_remaining_title(str((act or {}).get("text") or "")):
        return PROTEIN_REMAINING_SLUG
    return None


def looks_like_protect_bedtime_title(title: str) -> bool:
    return bool(PROTECT_BEDTIME_TITLE_RE.match((title or "").strip()))


def looks_like_sleep_battery_low_title(title: str) -> bool:
    return bool(SLEEP_BATTERY_LOW_TITLE_RE.match((title or "").strip()))


def looks_like_sleep_recovery_title(title: str) -> bool:
    return bool(SLEEP_RECOVERY_TITLE_RE.match((title or "").strip()))


def looks_like_sleep_quest_title(title: str) -> bool:
    """One sleep/recovery family, including legacy Protect bedtime / battery-low."""
    text = (title or "").strip()
    return bool(
        looks_like_protect_bedtime_title(text)
        or looks_like_sleep_battery_low_title(text)
        or looks_like_sleep_recovery_title(text)
        or SLEEP_QUEST_TITLE_RE.match(text)
    )


def is_protect_bedtime_item(item: PlannedItem) -> bool:
    return is_sleep_recovery_item(item)


def is_sleep_battery_low_item(item: PlannedItem) -> bool:
    return is_sleep_recovery_item(item)


def is_sleep_recovery_item(item: PlannedItem) -> bool:
    slug = str(item.slug or "")
    if (
        slug == SLEEP_RECOVERY_SLUG
        or slug == PROTECT_BEDTIME_SLUG
        or slug == SLEEP_BATTERY_LOW_SLUG
        or PROTECT_BEDTIME_SLUG_RE.match(slug)
        or PROTECT_BEDTIME_LEGACY_SLUG_RE.match(slug)
        or SLEEP_BATTERY_LOW_SLUG_RE.match(slug)
    ):
        return True
    if str(item.group or "") in (SLEEP_GROUP, "recovery"):
        return True
    return looks_like_sleep_quest_title(item.title)


def is_protect_bedtime_cache_key(cache_key_s: str) -> bool:
    return is_sleep_recovery_cache_key(cache_key_s)


def is_sleep_battery_low_cache_key(cache_key_s: str) -> bool:
    return is_sleep_recovery_cache_key(cache_key_s)


def is_sleep_recovery_cache_key(cache_key_s: str) -> bool:
    ck = str(cache_key_s or "")
    if ck == SLEEP_RECOVERY_CACHE_KEY:
        return True
    if ck in (PROTECT_BEDTIME_CACHE_KEY, SLEEP_BATTERY_LOW_CACHE_KEY):
        return True
    if not (ck.startswith("sleep|") or ck.startswith("recovery|")):
        return False
    slug = ck.split("|", 1)[-1]
    return bool(
        slug == SLEEP_RECOVERY_SLUG
        or slug == PROTECT_BEDTIME_SLUG
        or slug == SLEEP_BATTERY_LOW_SLUG
        or PROTECT_BEDTIME_SLUG_RE.match(slug)
        or PROTECT_BEDTIME_LEGACY_SLUG_RE.match(slug)
        or SLEEP_BATTERY_LOW_SLUG_RE.match(slug)
    )


def sleep_quest_action_slug(act: dict) -> Optional[str]:
    """One sleep-recovery slug. Legacy Protect bedtime / battery-low collapse."""
    text = str((act or {}).get("text") or "")
    if looks_like_sleep_quest_title(text):
        return SLEEP_RECOVERY_SLUG
    aid = str((act or {}).get("id") or "").strip().lower()
    if aid in (
        SLEEP_RECOVERY_SLUG,
        SLEEP_RECOVERY_CACHE_KEY,
        PROTECT_BEDTIME_SLUG,
        SLEEP_BATTERY_LOW_SLUG,
        PROTECT_BEDTIME_CACHE_KEY,
        SLEEP_BATTERY_LOW_CACHE_KEY,
    ):
        return SLEEP_RECOVERY_SLUG
    if (
        SLEEP_BATTERY_LOW_SLUG_RE.match(aid)
        or PROTECT_BEDTIME_SLUG_RE.match(aid)
        or PROTECT_BEDTIME_LEGACY_SLUG_RE.match(aid)
    ):
        return SLEEP_RECOVERY_SLUG
    kind = str((act or {}).get("kind") or "").strip().lower()
    if kind in (SLEEP_GROUP, "recovery"):
        return SLEEP_RECOVERY_SLUG
    return None


def looks_like_train_session_title(title: str) -> bool:
    return bool(TRAIN_SESSION_TITLE_RE.match((title or "").strip()))


def looks_like_calorie_pace_title(title: str) -> bool:
    return bool(CALORIE_PACE_TITLE_RE.match((title or "").strip()))


def looks_like_shop_leaf_title(title: str) -> bool:
    return bool(SHOP_LEAF_TITLE_RE.match((title or "").strip()))


def meal_food_name_from_title(title: str) -> str:
    """Planner meal-leaf food name. 'Later meal · 3:30 PM: Chicken · 170g' → Chicken.

    Split on ``: `` (label/food), not the first colon — clocks use ``12:00``.
    """
    text = (title or "").strip()
    if ": " not in text:
        return ""
    rest = text.rsplit(": ", 1)[-1].strip()
    return rest.split(" · ", 1)[0].strip()


def lift_name_from_title(title: str) -> str:
    """Exercise name from a lift leaf. Session / meal / sleep titles return ''."""
    text = (title or "").strip()
    if not text:
        return ""
    if looks_like_train_session_title(text):
        return ""
    if looks_like_sleep_quest_title(text):
        return ""
    if looks_like_protein_remaining_title(text):
        return ""
    if looks_like_cardio_azm_title(text):
        return ""
    if looks_like_hydration_title(text):
        return ""
    if looks_like_meal_plan_title(text):
        return ""
    from .rx_format import split_lift_title

    name, detail = split_lift_title(text)
    if detail:
        return name
    return ""


def stable_action_slug(act: dict, index: int) -> str:
    """Kind slug that ignores battery %, grams, clock, and action index."""
    protein = protein_remaining_action_slug(act)
    if protein:
        return protein
    cardio = cardio_azm_action_slug(act)
    if cardio:
        return cardio
    hydration = hydration_action_slug(act)
    if hydration:
        return hydration
    sleep = sleep_quest_action_slug(act)
    if sleep:
        return sleep
    aid = str((act or {}).get("id") or "").strip()
    if aid:
        return _slug(aid)
    kind = str((act or {}).get("kind") or "other").lower()
    text = str((act or {}).get("text") or "")
    if kind in ("sleep", "recovery") or looks_like_sleep_quest_title(text):
        return SLEEP_RECOVERY_SLUG
    if kind == "training" and looks_like_train_session_title(text):
        return TRAIN_SESSION_SLUG
    if looks_like_calorie_pace_title(text):
        return CALORIE_PACE_SLUG
    if kind == "shopping":
        return SHOP_TOP_SLUG
    return f"action-{kind}-{index}"


def _task_on_civil_day(task: dict, day: str) -> bool:
    """True when notes marker or due date belongs to this civil day."""
    want = str(day or "")[:10]
    marked = quest_mark_day((task or {}).get("notes") or "")
    if marked:
        return (not want) or marked == want
    due = _task_due_day(task)
    if due and _is_day_key(due):
        return (not want) or due == want
    return False


def _has_fitdash_kind_or_quest(task: dict) -> bool:
    notes = (task or {}).get("notes") or ""
    return bool(quest_mark_day(notes) or kind_from_notes(notes))


def _sleep_family_owned_task(task: dict, *, day: str, title_match) -> bool:
    if not isinstance(task, dict):
        return False
    if not title_match(task.get("title") or ""):
        return False
    if looks_like_meal_plan_title(task.get("title") or ""):
        return False
    if not _has_fitdash_kind_or_quest(task):
        return False
    return _task_on_civil_day(task, day)


def is_protect_bedtime_owned_task(task: dict, *, day: str = "") -> bool:
    return is_sleep_recovery_owned_task(task, day=day)


def is_sleep_battery_low_owned_task(task: dict, *, day: str = "") -> bool:
    return is_sleep_recovery_owned_task(task, day=day)


def is_sleep_owned_task(task: dict, *, day: str = "") -> bool:
    return is_sleep_recovery_owned_task(task, day=day)


def is_sleep_recovery_owned_task(task: dict, *, day: str = "") -> bool:
    """FitDash sleep/recovery leaf for this civil day, including legacy titles."""
    if not isinstance(task, dict):
        return False
    kind = kind_from_notes(task.get("notes") or "")
    if kind and is_sleep_recovery_cache_key(kind):
        return _task_on_civil_day(task, day)
    return _sleep_family_owned_task(
        task, day=day, title_match=looks_like_sleep_quest_title
    )


def is_train_session_owned_task(task: dict, *, day: str = "") -> bool:
    if not isinstance(task, dict):
        return False
    if not looks_like_train_session_title(task.get("title") or ""):
        return False
    if not _has_fitdash_kind_or_quest(task):
        return False
    return _task_on_civil_day(task, day)


def _task_is_completed(task: Optional[dict]) -> bool:
    return bool(task) and str((task or {}).get("status") or "") == "completed"


def is_training_group_parent_task(task: dict, *, day: str = "") -> bool:
    """Training group header (parent of train-session + ex-* leaves)."""
    if not isinstance(task, dict):
        return False
    kind = kind_from_notes(task.get("notes") or "")
    if kind != "training|group":
        return False
    return _task_on_civil_day(task, day)


def training_day_complete_from_tasks(
    tasks: Sequence[dict],
    *,
    day: str,
    cache_ids: Optional[Dict[str, str]] = None,
) -> bool:
    """True when the Training parent or train-session leaf is completed.

    Day-complete SoT is the Training parent (`train-session` / group header),
    not the presence of a PPL session row.
    """
    ids = cache_ids if isinstance(cache_ids, dict) else {}
    parent_id = str(ids.get("training|group") or "")
    session_id = str(ids.get(TRAIN_SESSION_CACHE_KEY) or "")
    for task in tasks or []:
        if not isinstance(task, dict) or not _task_is_completed(task):
            continue
        tid = str(task.get("id") or "")
        if parent_id and tid == parent_id:
            return True
        if session_id and tid == session_id:
            return True
        if is_train_session_owned_task(task, day=day):
            return True
        if is_training_group_parent_task(task, day=day):
            return True
    return False


def training_day_complete(day: Optional[str] = None) -> bool:
    """True when Training parent or train-session is complete for ``day``.

    GT-less path (#593/#604): ``local_completed`` for ``training|train-session``
    or ``training|group``. Flag-on path still peeks Google Tasks. A quest
    check or a Log-tab row does not set this (#999). Session-row presence
    is not enough (#527).
    """
    day = str(day or local_today_iso())[:10]
    cache = _load_cache()
    day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
    local_completed = {
        str(k): bool(v)
        for k, v in dict(day_cache.get("local_completed") or {}).items()
    }
    if local_completed.get("training|group") or local_completed.get(
        TRAIN_SESSION_CACHE_KEY
    ):
        return True
    try:
        cred = gtb.credentials_status()
        if not cred.get("ok"):
            return False
    except Exception:
        return False
    ids = dict(day_cache.get("ids") or {})
    list_id = str(day_cache.get("list_id") or "")
    if not list_id or not ids:
        return False
    peeked: List[dict] = []
    for key in ("training|group", TRAIN_SESSION_CACHE_KEY):
        tid = str(ids.get(key) or "")
        if not tid:
            continue
        task = _get_task_safe(list_id, tid)
        if task:
            peeked.append(task)
    return training_day_complete_from_tasks(peeked, day=day, cache_ids=ids)


def train_parent_completed_for_planning(
    day: Optional[str] = None,
    *,
    sessions: Sequence[Any] = (),
    last_wake_at: Any = None,
    now: Any = None,
    tz_name: Optional[str] = None,
) -> bool:
    """Explicit Training parent/session flag only.

    A real Log-tab row or a quest check must not blank the day (#999).
    Stale last_wake (weeks-old sleep battery) must not treat that old day's
    flag as today's parent. After-midnight on the current wake still uses
    ``training_day_iso``.
    """
    from .timeutil import local_today_iso
    from .training_day import wake_is_current

    del sessions  # log rows are not a parent complete
    civil = local_today_iso(tz_name, now=now)
    as_of = str(day or civil)[:10]
    if not wake_is_current(
        last_wake_at, civil, now=now, tz_name=tz_name
    ):
        as_of = civil
    return training_day_complete(as_of)


def _strip_training_ex_leaves(planned: List[PlannedGroup]) -> List[PlannedGroup]:
    """Drop remaining ex-* from the planned set (skipped leftovers stay in GT)."""
    out: List[PlannedGroup] = []
    for g in planned:
        if g.group != "training":
            out.append(g)
            continue
        kept = [
            it for it in g.items if not str(it.slug or "").startswith("ex-")
        ]
        out.append(
            PlannedGroup(
                group=g.group, title=g.title, emoji=g.emoji, items=kept
            )
        )
    return out


def _planned_training_lifts_all_complete(
    planned: Sequence[PlannedGroup],
    listed_tasks: Sequence[dict],
    day: str,
) -> bool:
    """True when every planned ex-* leaf is completed in Google Tasks.

    No planned lifts is vacuously true (strip is a no-op). A missing or
    incomplete match stays on the quest set (#934).
    """
    lifts = [
        it
        for g in planned or []
        if g.group == "training"
        for it in g.items
        if str(it.slug or "").startswith("ex-")
    ]
    if not lifts:
        return True
    tasks = [t for t in (listed_tasks or []) if isinstance(t, dict)]
    for it in lifts:
        matched = [t for t in tasks if task_matches_item(t, it, day)]
        if not matched or any(not _task_is_completed(t) for t in matched):
            return False
    return True


def _parent_children_all_complete(
    list_id: str,
    parent_id: str,
    *,
    just_completed_id: str = "",
) -> bool:
    """True when every non-deleted child of ``parent_id`` is completed.

    Fail closed: a lookup error, a non-ok list, or an empty child set does
    not authorize completing the parent. The leaf just completed counts as
    done only when that child is present in the snapshot.
    """
    try:
        listed = gtb.list_tasks(
            list_id, show_completed=True, show_hidden=True
        )
    except Exception:
        return False
    if not isinstance(listed, dict) or not listed.get("ok"):
        return False
    want = str(parent_id or "")
    done_id = str(just_completed_id or "")
    children: List[dict] = []
    saw_done = False
    for task in listed.get("tasks") or []:
        if not isinstance(task, dict) or task.get("deleted"):
            continue
        if str(task.get("parent") or "") != want:
            continue
        children.append(task)
        if done_id and str(task.get("id") or "") == done_id:
            saw_done = True
    if not children:
        return False
    if done_id and not saw_done:
        return False
    for task in children:
        tid = str(task.get("id") or "")
        if done_id and tid == done_id:
            continue
        if not _task_is_completed(task):
            return False
    return True


def _attach_existing_training_leaves(
    planned: List[PlannedGroup],
    listed_tasks: Sequence[dict],
    day: str,
) -> List[PlannedGroup]:
    """Keep leftover same-day lift leaves visible after parent complete (skips)."""
    existing: List[PlannedItem] = []
    seen = set()
    for task in listed_tasks or []:
        if not isinstance(task, dict):
            continue
        if not _task_on_civil_day(task, day):
            continue
        title = str(task.get("title") or "").strip()
        name = lift_name_from_title(title)
        if not name:
            continue
        kind = kind_from_notes(task.get("notes") or "")
        if kind and not str(kind).startswith("training|ex-"):
            continue
        slug = f"ex-{_slug(name)}"
        if slug in seen:
            continue
        seen.add(slug)
        existing.append(
            PlannedItem(group="training", slug=slug, title=title[:200])
        )
    if not existing:
        return planned
    out: List[PlannedGroup] = []
    attached = False
    for g in planned:
        if g.group != "training":
            out.append(g)
            continue
        have = {it.slug for it in g.items}
        extra = [it for it in existing if it.slug not in have]
        out.append(
            PlannedGroup(
                group=g.group,
                title=g.title,
                emoji=g.emoji,
                items=list(g.items) + extra,
            )
        )
        attached = True
    if not attached:
        meta = GROUP_META.get("training") or GROUP_META["other"]
        out.append(
            PlannedGroup(
                group="training",
                title=meta["title"],
                emoji=meta.get("emoji") or "✓",
                items=existing,
            )
        )
    return out


def _ex_leaf(item: PlannedItem) -> bool:
    return str(getattr(item, "slug", "") or "").startswith("ex-")


def _leaf_record(item: PlannedItem) -> dict:
    from .training_day import frozen_prescription_fields

    record = {
        "slug": str(item.slug),
        "title": str(item.title or "")[:200],
        "notes_extra": str(item.notes_extra or "")[:400],
    }
    # Structured numbers win over the display title, so a reps-first
    # string cannot flip the frozen sets/reps/volume.
    if getattr(item, "sets", None) is not None:
        record["sets"] = int(item.sets)
    if getattr(item, "reps", None) is not None:
        record["reps"] = int(item.reps)
    if getattr(item, "weight_lbs", None) is not None:
        record["weight_lbs"] = float(item.weight_lbs)
    record.update(frozen_prescription_fields(record))
    return record


def cached_training_objective(day: Optional[str]) -> Optional[dict]:
    """Frozen session target for ``day``.

    Returns the cached objective when it is frozen or has lift leaves.
    Missing cache and an unfrozen empty day stay ``None`` so the first
    plan can still be ranked.
    """
    key = str(day or "")[:10]
    if len(key) < 10:
        return None
    cache = _load_cache()
    row = cache.get(key) if isinstance(cache, dict) else None
    if not isinstance(row, dict):
        return None
    objective = row.get("training_objective")
    if not isinstance(objective, dict):
        return None
    leaves = objective.get("leaves") or []
    has_lifts = any(
        isinstance(raw, dict) and str(raw.get("slug") or "").startswith("ex-")
        for raw in leaves
    )
    if objective.get("frozen") is True or has_lifts:
        return objective
    return None


def _item_from_leaf(raw: dict) -> PlannedItem:
    from .rx_format import split_lift_title

    title = str(raw.get("title") or "")[:200]
    item = PlannedItem(
        group="training",
        slug=str(raw.get("slug") or ""),
        title=title,
        notes_extra=str(raw.get("notes_extra") or "")[:400],
    )
    name, detail = split_lift_title(title)
    if detail:
        item.name = name
        if " \u00b7 " in detail:
            item.cue = detail.split(" \u00b7 ", 1)[1].strip()
    for key, cast in (("sets", int), ("reps", int), ("weight_lbs", float)):
        if raw.get(key) is None or raw.get(key) == "":
            continue
        try:
            setattr(item, key, cast(raw[key]))
        except (TypeError, ValueError):
            continue
    return item


def _objective_session_type(workout: Optional[dict]) -> str:
    """Today's open PPL letter, or "" once trained / rest (#1304)."""
    wo = workout if isinstance(workout, dict) else {}
    if wo.get("is_rest_day") or wo.get("already_trained_today"):
        return ""
    st = str(wo.get("session_type") or "").lower()
    logged = str(wo.get("ppl_logged_today") or "").lower()
    # A letter logged today closes only that letter. An open next-letter
    # plan (e.g. Pull after a closed Push) is still today's objective (#1304).
    if logged and (logged == st or st not in ("push", "pull", "legs")):
        return ""
    return st if st in ("push", "pull", "legs") else ""


def _saved_objective_is_stale(
    saved: dict, session_type: str, current_slugs: Optional[set] = None
) -> bool:
    """A frozen target from another PPL letter must not survive (#1304).

    E.g. a Legs session closed after midnight froze Legs lifts on the new
    civil day; today's plan is Push, so those leaves must be rebuilt.
    """
    if session_type not in ("push", "pull", "legs"):
        return False
    saved_st = str(saved.get("session_type") or "").lower()
    if saved_st in ("push", "pull", "legs"):
        return saved_st != session_type
    # Legacy cache rows carry no letter. If none of the saved lifts are in
    # today's plan, it is another session's target (catalogs may not know
    # every lift name, e.g. prism's).
    saved_slugs = {
        str(raw.get("slug") or "")
        for raw in (saved.get("leaves") or [])
        if isinstance(raw, dict) and str(raw.get("slug") or "").startswith("ex-")
    }
    if current_slugs and saved_slugs and not (saved_slugs & set(current_slugs)):
        return True
    # Otherwise check lifts against the catalog.
    from .workout_planner import session_types_for_lift_name

    for raw in saved.get("leaves") or []:
        if not isinstance(raw, dict):
            continue
        if not str(raw.get("slug") or "").startswith("ex-"):
            continue
        name = lift_name_from_title(str(raw.get("title") or ""))
        try:
            types = session_types_for_lift_name(name) if name else ()
        except Exception:  # noqa: BLE001
            types = ()
        if types and session_type not in types:
            return True
    return False


def _done_lift_slugs(
    local_completed: Optional[dict],
    listed_tasks: Sequence[dict] = (),
    day: str = "",
) -> set:
    """ex-* slugs already completed today (local or GT)."""
    out = set()
    for key, val in dict(local_completed or {}).items():
        k = str(key)
        if val and k.startswith("training|ex-"):
            out.add(k.split("|", 1)[1])
    for task in listed_tasks or []:
        if not isinstance(task, dict) or not _task_is_completed(task):
            continue
        if day and not _task_on_civil_day(task, day):
            continue
        name = lift_name_from_title(str(task.get("title") or ""))
        if name:
            out.add(f"ex-{_slug(name)}")
    return out


def _leaves_include_retired(leaves: Sequence[dict]) -> bool:
    """True when a frozen quest leaf resolves to a retired catalog row."""
    from .workout_planner import (
        catalog_exercises,
        default_catalog,
        exercise_is_retired,
        match_catalog_id,
    )

    by_id = {
        ex["id"]: ex
        for ex in catalog_exercises(default_catalog(), available_only=False)
    }
    for raw in leaves or []:
        if not isinstance(raw, dict):
            continue
        name = lift_name_from_title(str(raw.get("title") or ""))
        if not name:
            continue
        cid = match_catalog_id(name, by_id)
        row = by_id.get(cid) if cid else None
        if row is not None and exercise_is_retired(row):
            return True
    return False


def _quest_exercise_name(name: str) -> str:
    """Show the successor when a plan row still names a retired lift."""
    from .workout_planner import (
        catalog_exercises,
        default_catalog,
        exercise_is_retired,
        match_catalog_id,
    )

    by_id = {
        ex["id"]: ex
        for ex in catalog_exercises(default_catalog(), available_only=False)
    }
    cid = match_catalog_id(name, by_id)
    row = by_id.get(cid) if cid else None
    if row is None or not exercise_is_retired(row):
        return name
    succ = by_id.get(str(row.get("replaced_by") or ""))
    if succ and not exercise_is_retired(succ) and succ.get("name"):
        return str(succ["name"])
    return name


def apply_training_objective(
    planned: Sequence[PlannedGroup],
    saved: Optional[dict],
    *,
    session_type: str = "",
    done_slugs: Optional[set] = None,
) -> Tuple[List[PlannedGroup], dict]:
    """Keep today's lift list stable across reload and regen (#999).

    The first non-empty ex-* set is the session target. Later planner
    passes may be a shorter delta or the next letter. Uncompleted leaves
    stay. Titles refresh when the same slug is still in the new plan.
    Logged work is not added back once it has fallen out of that target.
    New suggestions are not appended past the frozen target.
    """
    saved = saved if isinstance(saved, dict) else {}
    session_type = str(session_type or "").lower()
    # Work already done on the frozen target keeps it (#999); an untouched
    # target from another letter is stale and is rebuilt from today (#1304).
    saved_letter = str(saved.get("session_type") or "").lower()
    progressed = any(
        isinstance(raw, dict) and str(raw.get("slug") or "") in (done_slugs or set())
        for raw in (saved.get("leaves") or [])
    )
    saved_leaves = [
        x
        for x in (saved.get("leaves") or [])
        if isinstance(x, dict) and str(x.get("slug") or "").startswith("ex-")
    ]
    saved_by_slug = {str(x.get("slug")): x for x in saved_leaves}
    # A frozen quest that still names a retired lift (Cable Crunch) was chosen
    # by rotation, not by today's plan. Drop it and rebuild from the plan.
    if saved_leaves and _leaves_include_retired(saved_leaves):
        saved = {}
        saved_leaves = []
        saved_by_slug = {}
        saved_letter = ""
        progressed = False
    current: List[PlannedItem] = []
    for group in planned or []:
        if group.group != "training":
            continue
        for item in group.items or []:
            if _ex_leaf(item):
                current.append(item)
    current_by_slug = {item.slug: item for item in current}
    # Untouched target that no longer equals today's plan is rebuilt: the
    # plan (agent plan_exercises) is the source of truth (#1304).
    # A plan that only shrank (lifts done / remainder) keeps the target (#999).
    drifted = bool(session_type) and bool(
        set(current_by_slug) - set(saved_by_slug)
    )
    if saved and not progressed and (
        drifted
        or _saved_objective_is_stale(saved, session_type, set(current_by_slug))
    ):
        saved = {}
        saved_by_slug = {}
        saved_letter = ""
    kept_target = bool(saved_by_slug)

    if saved_by_slug:
        from .training_day import frozen_prescription_fields

        leaves = []
        for slug, raw in saved_by_slug.items():
            saved = {
                "slug": slug,
                "title": str(raw.get("title") or slug)[:200],
                "notes_extra": str(raw.get("notes_extra") or "")[:400],
            }
            for key in ("sets", "reps", "weight_lbs", "volume"):
                if raw.get(key) is not None:
                    saved[key] = raw.get(key)
            saved.update(frozen_prescription_fields(saved))
            fresh = current_by_slug.get(slug)
            # A shorter remainder must not move the frozen bar. A same-size
            # replan (weight change) still refreshes the quest title.
            if fresh is not None:
                fresh_record = _leaf_record(fresh)
                saved_sets = int(saved.get("sets") or 0)
                fresh_sets = int(fresh_record.get("sets") or 0)
                if fresh_sets >= saved_sets:
                    record = fresh_record
                else:
                    record = saved
            else:
                record = saved
            leaves.append(record)
        target_n = max(int(saved.get("target_n") or 0), len(saved_by_slug))
        frozen = True
    else:
        leaves = [_leaf_record(item) for item in current]
        target_n = len(leaves)
        frozen = bool(leaves)

    objective = {"frozen": frozen, "target_n": target_n, "leaves": leaves}
    # Never stamp today's letter onto kept leaves: a legacy target without a
    # letter would then pass as today's split forever (#1304).
    st_keep = saved_letter if kept_target else session_type
    if st_keep in ("push", "pull", "legs"):
        objective["session_type"] = st_keep
    leaf_items = [_item_from_leaf(raw) for raw in leaves]
    out: List[PlannedGroup] = []
    replaced = False
    for group in planned or []:
        if group.group != "training":
            out.append(group)
            continue
        kept = [item for item in group.items if not _ex_leaf(item)]
        out.append(
            PlannedGroup(
                group=group.group,
                title=group.title,
                emoji=group.emoji,
                items=kept + leaf_items,
            )
        )
        replaced = True
    if leaf_items and not replaced:
        meta = GROUP_META.get("training") or GROUP_META["other"]
        out.append(
            PlannedGroup(
                group="training",
                title=meta["title"],
                emoji=meta.get("emoji") or "✓",
                items=leaf_items,
            )
        )
    return out, objective


def _objective_include_planned(planned: Sequence[PlannedGroup], objective: dict) -> dict:
    """Remember same-day leaves that attach put back after a purge."""
    obj = dict(objective or {})
    leaves = [
        dict(raw)
        for raw in (obj.get("leaves") or [])
        if isinstance(raw, dict) and str(raw.get("slug") or "").startswith("ex-")
    ]
    have = {str(raw.get("slug")) for raw in leaves}
    for group in planned or []:
        if group.group != "training":
            continue
        for item in group.items or []:
            if not _ex_leaf(item) or item.slug in have:
                continue
            leaves.append(_leaf_record(item))
            have.add(item.slug)
    obj["leaves"] = leaves
    obj["target_n"] = max(int(obj.get("target_n") or 0), len(leaves))
    obj["frozen"] = bool(leaves) or bool(obj.get("frozen"))
    return obj


def is_calorie_pace_owned_task(task: dict, *, day: str = "") -> bool:
    if not isinstance(task, dict):
        return False
    if not looks_like_calorie_pace_title(task.get("title") or ""):
        return False
    if not _has_fitdash_kind_or_quest(task):
        return False
    return _task_on_civil_day(task, day)


def collect_kind_tasks(
    tasks: Sequence[dict],
    *,
    day: str,
    match,
    incomplete_only: bool = False,
) -> List[dict]:
    out: List[dict] = []
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        if not match(task):
            continue
        if incomplete_only and not _is_incomplete(task):
            continue
        out.append(task)
    return out


def collect_sleep_quest_tasks(
    tasks: Sequence[dict],
    *,
    day: str,
    incomplete_only: bool = False,
) -> List[dict]:
    return collect_kind_tasks(
        tasks,
        day=day,
        match=lambda t: is_sleep_owned_task(t, day=day),
        incomplete_only=incomplete_only,
    )


def collect_protect_bedtime_tasks(
    tasks: Sequence[dict],
    *,
    day: str,
    incomplete_only: bool = False,
) -> List[dict]:
    return collect_kind_tasks(
        tasks,
        day=day,
        match=lambda t: is_protect_bedtime_owned_task(t, day=day),
        incomplete_only=incomplete_only,
    )


def collect_sleep_battery_low_tasks(
    tasks: Sequence[dict],
    *,
    day: str,
    incomplete_only: bool = False,
) -> List[dict]:
    return collect_kind_tasks(
        tasks,
        day=day,
        match=lambda t: is_sleep_battery_low_owned_task(t, day=day),
        incomplete_only=incomplete_only,
    )


def _shopping_name_from_title(title: str) -> str:
    text = (title or "").strip()
    match = re.match(
        r"^(?:Restock|Get|Add):?\s+(.+?)(?:\s+[—-]\s+.+)?$",
        text,
        re.I,
    )
    return (match.group(1) or "").strip() if match else ""


def task_matches_item(task: dict, item: PlannedItem, day: str) -> bool:
    """True when this Fitness task is the same kind+day as the planned leaf.

    Title-shape families (protein, cardio AZM, sleep/recovery) beat kind-mark
    equality so a fresh action id cannot fork a leaf. Legacy Protect bedtime
    and Sleep battery low titles match the sleep-recovery family.
    Other kinds still match the kind marker first. Exact title is last-resort.
    Jots without a FitDash day hint never match.
    """
    if not isinstance(task, dict) or not isinstance(item, PlannedItem):
        return False
    if not _task_on_civil_day(task, day):
        return False
    if is_protein_remaining_item(item):
        return is_protein_remaining_owned_task(task, day=day)
    if is_cardio_azm_item(item):
        return is_cardio_azm_owned_task(task, day=day)
    if is_hydration_item(item):
        return is_hydration_owned_task(task, day=day)
    if is_sleep_recovery_item(item):
        return is_sleep_recovery_owned_task(task, day=day)
    marked_kind = kind_from_notes(task.get("notes") or "")
    want_kind = item_kind_key(item)
    if marked_kind:
        return marked_kind == want_kind
    title = task.get("title") or ""
    if item.slug == TRAIN_SESSION_SLUG or (
        item.group == "training" and looks_like_train_session_title(item.title)
    ):
        return is_train_session_owned_task(task, day=day)
    if item.slug == CALORIE_PACE_SLUG or looks_like_calorie_pace_title(item.title):
        return is_calorie_pace_owned_task(task, day=day)
    if is_meal_plan_item(item):
        if not is_meal_plan_owned_task(task, day=day):
            return False
        want = (item.item_name or meal_food_name_from_title(item.title)).strip().lower()
        got = meal_food_name_from_title(title).strip().lower()
        if want and got:
            return want == got
        return (title or "").strip() == (item.title or "").strip()
    if item.group == "training" and str(item.slug or "").startswith("ex-"):
        name = lift_name_from_title(title)
        return bool(name) and item.slug == f"ex-{_slug(name)}"
    if item.group == "shopping":
        want = ""
        if str(item.slug or "").startswith("buy-"):
            want = str(item.slug)[4:]
            want = re.sub(r"-\d+$", "", want)
        if not want:
            want = _slug(_shopping_name_from_title(item.title) or item.title)
        got = _slug(_shopping_name_from_title(title) or title)
        if want and got:
            return want == got or got.startswith(want) or want.startswith(got)
        return (title or "").strip() == (item.title or "").strip()
    return (title or "").strip() == (item.title or "").strip()


def is_protein_remaining_owned_task(task: dict, *, day: str = "") -> bool:
    """True for FitDash protein-remaining leaves on this civil day.

    Title shape plus ``[fitdash-quest:day]`` or due date. Never meal slots,
    lifts, shopping, sleep, or unmarked jots.
    """
    if not isinstance(task, dict):
        return False
    if not looks_like_protein_remaining_title(task.get("title") or ""):
        return False
    if looks_like_meal_plan_title(task.get("title") or ""):
        return False
    notes = task.get("notes") or ""
    marked = quest_mark_day(notes)
    want = str(day or "")[:10]
    if marked:
        return (not want) or marked == want
    due = _task_due_day(task)
    if due and _is_day_key(due):
        return (not want) or due == want
    return False


def collect_protein_remaining_tasks(
    tasks: Sequence[dict],
    *,
    day: str,
    incomplete_only: bool = False,
) -> List[dict]:
    out: List[dict] = []
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        if not is_protein_remaining_owned_task(task, day=day):
            continue
        if incomplete_only and not _is_incomplete(task):
            continue
        out.append(task)
    return out


def protein_remaining_payload(
    *,
    kept: Optional[str] = None,
    purged: Optional[Sequence[str]] = None,
    upserted: bool = False,
    created: bool = False,
) -> Dict[str, Any]:
    return {
        "kept": kept or None,
        "purged": list(purged or []),
        "upserted": bool(upserted),
        "created": bool(created),
    }


def _kind_keeper(
    tasks: Sequence[dict],
    *,
    match,
    cache_ids: Optional[Dict[str, str]] = None,
    cache_key_s: str = "",
    prefer_title: str = "",
) -> Optional[dict]:
    incompletes = [
        t
        for t in (tasks or [])
        if isinstance(t, dict) and match(t) and _is_incomplete(t)
    ]
    if not incompletes:
        return None
    stable_tid = str((cache_ids or {}).get(cache_key_s) or "")
    if stable_tid:
        for task in incompletes:
            if str(task.get("id") or "") == stable_tid:
                return task
    want = (prefer_title or "").strip()
    if want:
        exact = [
            t for t in incompletes if (t.get("title") or "").strip() == want
        ]
        if exact:
            return sorted(exact, key=lambda t: str(t.get("id") or ""))[0]
    marked = [
        t for t in incompletes if quest_mark_day(t.get("notes") or "")
    ]
    pool = marked or incompletes
    return sorted(pool, key=lambda t: str(t.get("id") or ""))[0]


def is_cardio_azm_owned_task(task: dict, *, day: str = "") -> bool:
    """FitDash cardio|azm leaf for this civil day. Not a PPL lift."""
    if not isinstance(task, dict):
        return False
    title = task.get("title") or ""
    kind = kind_from_notes(task.get("notes") or "")
    if kind == CARDIO_AZM_CACHE_KEY:
        return _task_on_civil_day(task, day)
    if not looks_like_cardio_azm_title(title):
        return False
    if looks_like_meal_plan_title(title) or looks_like_protein_remaining_title(title):
        return False
    if not _has_fitdash_kind_or_quest(task):
        return False
    return _task_on_civil_day(task, day)


def is_hydration_cache_key(cache_key_s: str) -> bool:
    ck = str(cache_key_s or "")
    if ck == HYDRATION_CACHE_KEY:
        return True
    if not ck.startswith("hydration|"):
        return False
    slug = ck.split("|", 1)[-1]
    return slug in (HYDRATION_SLUG, "hydration", "water")


def is_hydration_owned_task(task: dict, *, day: str = "") -> bool:
    """FitDash hydration|water leaf for this civil day. Not a lift."""
    if not isinstance(task, dict):
        return False
    title = task.get("title") or ""
    kind = kind_from_notes(task.get("notes") or "")
    if is_hydration_cache_key(kind):
        return _task_on_civil_day(task, day)
    if not looks_like_hydration_title(title):
        return False
    if looks_like_meal_plan_title(title) or looks_like_protein_remaining_title(title):
        return False
    if not _has_fitdash_kind_or_quest(task):
        return False
    return _task_on_civil_day(task, day)


def _family_remap_cache_key(item: PlannedItem):
    if is_protein_remaining_item(item):
        return is_protein_remaining_cache_key
    if is_cardio_azm_item(item):
        return is_cardio_azm_cache_key
    if is_hydration_item(item):
        return is_hydration_cache_key
    if is_sleep_recovery_item(item):
        return is_sleep_recovery_cache_key
    return None


def collapse_kind_tasks(
    *,
    list_id: str,
    day: str,
    match,
    cache_key_s: str,
    cache: Optional[dict] = None,
    save: bool = True,
    listed_tasks: Optional[Sequence[dict]] = None,
    prefer_title: str = "",
    remap_cache_key=None,
) -> Dict[str, Any]:
    """Keep ≤1 incomplete Fitness leaf for this kind+civil day.

    Extra incompletes are deleted. Completed copies stay history. Tasks
    that fail ``match`` (other families, jots) are never touched.
    """
    day = str(day or "")[:10]
    empty = protein_remaining_payload()
    if not list_id or not day or not _is_day_key(day) or not cache_key_s:
        return {**empty, "ok": False, "error": "missing list_id, day, or kind"}
    if cache is None:
        cache = _load_cache()
    day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
    ids = dict(day_cache.get("ids") or {})
    tasks: List[dict] = list(listed_tasks or [])
    errors: List[str] = []
    if listed_tasks is None:
        try:
            listed = gtb.list_tasks(list_id, show_completed=True, show_hidden=True)
            if listed.get("ok"):
                tasks = [t for t in (listed.get("tasks") or []) if isinstance(t, dict)]
            else:
                return {
                    **empty,
                    "ok": True,
                    "error": str(listed.get("error") or "list_tasks failed")[:160],
                }
        except Exception as exc:  # noqa: BLE001
            return {**empty, "ok": True, "error": str(exc)[:160]}

    keeper = _kind_keeper(
        tasks,
        match=match,
        cache_ids=ids,
        cache_key_s=cache_key_s,
        prefer_title=prefer_title,
    )
    incompletes = [
        t
        for t in tasks
        if isinstance(t, dict) and match(t) and _is_incomplete(t)
    ]
    keep_id = str((keeper or {}).get("id") or "")
    extras = [
        t for t in incompletes if keep_id and str(t.get("id") or "") != keep_id
    ]
    purged: List[str] = []
    for task in extras:
        tid = str(task.get("id") or "")
        if not tid:
            continue
        try:
            result = gtb.delete_task(list_id, tid)
            if result.get("ok"):
                purged.append(tid)
            else:
                errors.append(f"{tid}: {result.get('error') or 'delete failed'}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{tid}: {exc}")

    if keep_id:
        ids[cache_key_s] = keep_id
    drop = set(purged)
    for ck in list(ids.keys()):
        if str(ids.get(ck) or "") in drop:
            ids.pop(ck, None)
        elif (
            ck != cache_key_s
            and str(ids.get(ck) or "") == keep_id
            and (
                (remap_cache_key and remap_cache_key(ck))
                or ck.split("|", 1)[-1].startswith("action-")
            )
        ):
            ids.pop(ck, None)
            ids[cache_key_s] = keep_id
    if isinstance(day_cache, dict) and (purged or keep_id):
        day_cache = dict(day_cache)
        day_cache["ids"] = ids
        cache[day] = day_cache
        if save:
            _save_cache(cache)

    return {
        **protein_remaining_payload(kept=keep_id or None, purged=purged),
        "ok": True,
        "errors": errors[:20],
        "error": errors[0] if errors else None,
    }


def collapse_protein_remaining_tasks(
    *,
    list_id: str,
    day: str,
    cache: Optional[dict] = None,
    save: bool = True,
    listed_tasks: Optional[Sequence[dict]] = None,
    prefer_title: str = "",
) -> Dict[str, Any]:
    """Keep ≤1 incomplete protein-remaining leaf for this civil day.

    Extra incompletes are deleted. Completed / checked copies stay history.
    Meal slots, lifts, shopping, sleep, and jots are never touched.
    """
    day = str(day or "")[:10]
    return collapse_kind_tasks(
        list_id=list_id,
        day=day,
        cache=cache,
        save=save,
        listed_tasks=listed_tasks,
        prefer_title=prefer_title,
        cache_key_s=PROTEIN_REMAINING_CACHE_KEY,
        match=lambda t: is_protein_remaining_owned_task(t, day=day),
        remap_cache_key=is_protein_remaining_cache_key,
    )


def is_meal_plan_owned_task(task: dict, *, day: str = "") -> bool:
    """True only for FitDash meal-plan leaves — never hand jots.

    Ownership: ``[fitdash-meal:day]`` in notes, or a ``[fitdash-quest:day]``
    leftover whose title matches the planner meal-leaf shape.
    """
    if not isinstance(task, dict):
        return False
    notes = task.get("notes") or ""
    marked = meal_mark_day(notes)
    want = str(day or "")[:10]
    if marked:
        return (not want) or marked == want
    qday = quest_mark_day(notes)
    if qday and ((not want) or qday == want) and looks_like_meal_plan_title(
        task.get("title") or ""
    ):
        return True
    return False


def collect_meal_plan_task_ids(
    tasks: Sequence[dict],
    *,
    day: str,
    cache_ids: Optional[Dict[str, str]] = None,
) -> set:
    """Ids FitDash wrote for this day's meal plan. Jots and lift quests omitted."""
    owned: set = set()
    for ck, tid in (cache_ids or {}).items():
        if is_meal_plan_cache_key(ck) and tid:
            owned.add(str(tid))
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        if tid and is_meal_plan_owned_task(task, day=day):
            owned.add(tid)
    return owned


def board_food_logs_fingerprint(today_board: dict, *, day: str = "") -> str:
    """Fingerprint from the today board the planner already built."""
    board = today_board or {}
    want = str(day or board.get("date") or "")[:10]
    nut = board.get("nutrition") or {}
    stamped = str(nut.get("food_logs_fp") or "").strip()
    if stamped:
        return stamped
    meal = board.get("meal") or {}
    logs = meal.get("food_logs_today") or []
    return food_logs_fingerprint(
        logs, consumed=nut.get("consumed"), day=want
    )


def meal_regen_payload(
    *,
    triggered: bool = False,
    reason: Optional[str] = None,
    purged: Optional[Sequence[str]] = None,
    created: Optional[Sequence[str]] = None,
    fingerprint: Optional[str] = None,
    prior_fingerprint: Optional[str] = None,
    silent: bool = True,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Assay hook: before/after GT ids for one meal-plan purge/recreate.

    ``reason`` is ``food_logs`` when the foods fingerprint or food-identity
    set changed (or legacy leaves had no fp). Same-food title shifts
    upsert in place and do not set this payload.
    """
    return {
        "triggered": bool(triggered),
        "reason": reason,
        "purged": list(purged or []),
        "created": list(created or []),
        "fingerprint": fingerprint or None,
        "prior_fingerprint": prior_fingerprint or None,
        "silent": bool(silent),
        "error": error,
    }


def _is_incomplete(task: dict) -> bool:
    return str((task or {}).get("status") or "") != "completed"


def _quest_civil_day(task: dict) -> str:
    """Civil day this quest belongs to: marker first, then due."""
    marked = quest_mark_day((task or {}).get("notes") or "")
    if marked:
        return marked
    return _task_due_day(task)


def collect_fitdash_quest_ids(tasks: Sequence[dict]) -> set:
    """Ids FitDash wrote: marker, known group header, or child of those.

    Unmarked user-OAuth leftovers are still identifiable when they sit under
    Training / Cardio / Nutrition / Shopping / Sleep & recovery. Top-level
    jots and other lists are not included.
    """
    headers = group_header_titles()
    quest_ids: set = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        if not tid:
            continue
        if quest_mark_day(task.get("notes") or ""):
            quest_ids.add(tid)
        if (task.get("title") or "").strip() in headers:
            quest_ids.add(tid)
    changed = True
    while changed:
        changed = False
        for task in tasks:
            if not isinstance(task, dict):
                continue
            tid = str(task.get("id") or "")
            parent = str(task.get("parent") or "")
            if tid and parent and parent in quest_ids and tid not in quest_ids:
                quest_ids.add(tid)
                changed = True
    return quest_ids


def _belonging_day(task: dict, by_id: Dict[str, dict]) -> str:
    day = _quest_civil_day(task)
    if day:
        return day
    parent = by_id.get(str((task or {}).get("parent") or ""))
    if parent:
        return _quest_civil_day(parent)
    return ""


@dataclass
class PlannedItem:
    group: str
    slug: str
    title: str
    notes_extra: str = ""
    meal_label: str = ""  # e.g. Next meal · 3:30 PM (UI / quest grouping)
    eat_at: str = ""  # ISO from meal bucket; empty → no Calendar event
    meal_slot: str = ""  # e.g. meal-0; one Calendar reminder per slot
    cal_label: str = ""  # bucket label without clock (Calendar title)
    item_name: str = ""
    portion_g: Optional[float] = None
    name: str = ""
    sets: Optional[int] = None
    reps: Optional[int] = None
    weight_lbs: Optional[float] = None
    cue: str = ""
    load_source: str = ""
    weight_unit_hint: str = ""


@dataclass
class PlannedGroup:
    group: str
    title: str
    emoji: str = "✓"
    items: List[PlannedItem] = field(default_factory=list)


_COMPLETE_SESSION_RE = re.compile(
    r"^Complete today's (?P<st>\S+) session \((?P<n>\d+) lifts(?P<tail>[^)]*)\)(?P<end>.*)$",
    re.I,
)
_SESSION_QUEST_RE = re.compile(
    r"^(?:Complete today's (?P<open>push|pull|legs) session|(?P<done>push|pull|legs) session complete|Already trained today)\b",
    re.I,
)


def session_display_name(letter: str) -> str:
    """Push / Pull / Legs. Unknown letters are not rendered as SESSION."""
    return {"push": "Push", "pull": "Pull", "legs": "Legs"}.get(
        str(letter or "").strip().lower(), ""
    )


def format_session_quest(letter: str, matched: int, planned: int, *, done: bool) -> str:
    """Quest title for an open or finished PPL session.

    ``matched`` is the planner's prescribed_match_count. ``planned`` is the
    morning plan size. The noun follows ``planned``.
    """
    try:
        matched_n = max(0, int(matched))
    except (TypeError, ValueError):
        matched_n = 0
    try:
        planned_n = max(0, int(planned))
    except (TypeError, ValueError):
        planned_n = 0
    if planned_n < matched_n:
        planned_n = matched_n
    noun = "lift" if planned_n == 1 else "lifts"
    progress = f"{matched_n} of {planned_n} {noun} as prescribed"
    name = session_display_name(letter)
    if done:
        head = f"{name} session complete" if name else "Session complete"
    elif name:
        head = f"Complete today's {name} session"
    else:
        head = "Complete today's session"
    return f"{head} \u2014 {progress}"


def session_quest_counts(workout: Optional[dict], open_lifts: int) -> Tuple[int, int]:
    """(matched, planned) for the quest line.

    prescribed_match_count wins. Without it, nothing is matched yet and the
    open plan is the planned count. A closed day with no remaining lifts
    uses the match count as the plan size.
    """
    wo = workout if isinstance(workout, dict) else {}
    raw_matched = wo.get("prescribed_match_count")
    raw_planned = wo.get("prescribed_planned_count")
    if raw_planned is None:
        ctx = wo.get("context") if isinstance(wo.get("context"), dict) else {}
        raw_planned = ctx.get("prescribed_planned_count")
        if raw_matched is None:
            raw_matched = ctx.get("prescribed_match_count")
    try:
        matched = int(raw_matched) if raw_matched is not None else 0
    except (TypeError, ValueError):
        matched = 0
    if raw_planned is not None:
        try:
            planned = int(raw_planned)
        except (TypeError, ValueError):
            planned = matched
    elif wo.get("already_trained_today") and int(open_lifts or 0) <= 0:
        planned = matched
    else:
        planned = matched + int(open_lifts or 0)
    if planned < matched:
        planned = matched
    return max(0, matched), max(0, planned)


_PPL = ("push", "pull", "legs")

# Name fallback when neither the plan row nor the catalog says (#1304).
# Ordered, first match wins. Covers prism's real titles such as
# "Assisted Pullups", "Machine Row", "Tricep Pushdowns (Rope)".
_NAME_LETTER_RULES = (
    ("legs", r"squat|leg press|leg curl|leg ext|lunge|split squat|calf|hamstring|"
             r"quad|glute|hip thrust|rdl|romanian|deadlift|step[- ]?up|adductor|abductor"),
    ("push", r"pushdown|push[- ]?down|tricep|dip|bench|chest press|incline|decline|"
             r"fly|flye|pec|shoulder press|overhead press|ohp|military|lateral raise|"
             r"front raise|push[- ]?up|skull"),
    ("pull", r"pull[- ]?up|pullup|chin[- ]?up|pulldown|pull[- ]?down|row|curl|"
             r"face pull|rear delt|reverse fly|shrug|lat\b|lats\b|bicep"),
)
_NAME_LETTER_RES = tuple((l, re.compile(rx, re.I)) for l, rx in _NAME_LETTER_RULES)


def letter_for_lift_name(name: str) -> str:
    """push / pull / legs from the lift name alone, or ''. No catalog needed."""
    text = str(name or "").strip()
    if not text:
        return ""
    for letter, rx in _NAME_LETTER_RES:
        if rx.search(text):
            return letter
    return ""


def _lift_letters(lift: Any) -> Tuple[str, ...]:
    """PPL slots for one lift: plan row metadata, then catalog, then name."""
    meta: Tuple[str, ...] = ()
    name = ""
    if isinstance(lift, dict):
        name = str(lift.get("name") or lift.get("exercise") or "")
        raw = lift.get("session_types") or lift.get("session_type") or lift.get("slot")
        if isinstance(raw, str):
            raw = [raw]
        if isinstance(raw, (list, tuple)):
            meta = tuple(str(t).lower() for t in raw if str(t).lower() in _PPL)
    else:
        name = str(lift or "")
    if meta:
        return meta
    try:
        from .workout_planner import session_types_for_lift_name

        types = tuple(
            str(t).lower() for t in (session_types_for_lift_name(name) or ()) if str(t).lower() in _PPL
        )
    except Exception:  # noqa: BLE001
        types = ()
    if types:
        return types
    guess = letter_for_lift_name(name)
    return (guess,) if guess else ()


def session_header_from_lifts(
    lifts: List[Any], fallback_letter: str = ""
) -> Tuple[str, int]:
    """(LETTER, count) from the lifts actually in the plan (#1304).

    Each lift votes with its plan metadata, else catalog slots, else a
    name rule, so an empty catalog cannot fall back to a stale letter.
    Most votes wins; the plan letter only breaks ties or covers no votes.
    """
    votes: Dict[str, int] = {}
    for lift in lifts:
        for t in _lift_letters(lift):
            votes[t] = votes.get(t, 0) + 1
    fallback = str(fallback_letter or "").strip().lower()
    if votes:
        best = max(votes.values())
        tops = [t for t, v in votes.items() if v == best]
        letter = fallback if fallback in tops else sorted(tops)[0]
    else:
        letter = fallback
    return (letter.upper() if letter else "SESSION", len(lifts))


def _retitle_train_session_header(group, workout: dict) -> None:
    """Keep the session quest on the prescribed match count, not leftover leaves.

    A stale "1 lifts" header is the number of ex-* rows still open. The
    quest uses prescribed_match_count of the morning plan instead.
    """
    if group is None:
        return
    lifts = [it for it in group.items if str(it.slug or "").startswith("ex-")]
    by_slug = {}
    for ex in (workout or {}).get("exercises") or []:
        if isinstance(ex, dict) and str(ex.get("name") or "").strip():
            by_slug[f"ex-{_slug(str(ex.get('name')).strip())}"] = ex
    names = [
        by_slug.get(str(it.slug)) or (lift_name_from_title(it.title) or it.title)
        for it in lifts
    ]
    for it in group.items:
        if str(it.slug or "") != TRAIN_SESSION_SLUG:
            continue
        title = str(it.title or "")
        progress = _SESSION_QUEST_RE.match(title) or _COMPLETE_SESSION_RE.match(title)
        stale_closed = (
            lifts
            and not (workout or {}).get("already_trained_today")
            and title.lower().startswith("already trained today")
        )
        if not progress and not stale_closed:
            continue
        has_counts = (workout or {}).get("prescribed_match_count") is not None or (
            workout or {}
        ).get("prescribed_planned_count") is not None
        # A header with no leaves and no planner counts stays as written.
        # Rest-day and empty-plan fixtures are not an open session to recount.
        if not lifts and not (workout or {}).get("already_trained_today") and not has_counts:
            continue
        voted, _count = session_header_from_lifts(
            names, str((workout or {}).get("session_type") or "")
        )
        # Lift votes pick the letter. A title that already names Push/Pull/Legs
        # is the fallback when the leaves do not vote (and "SESSION" is not a letter).
        letter = str(voted or "").strip().lower()
        if letter not in _PPL:
            parsed = _SESSION_QUEST_RE.match(title)
            from_title = ""
            if parsed:
                from_title = parsed.group("open") or parsed.group("done") or ""
            letter = str(from_title or (workout or {}).get("session_type") or "").strip().lower()
        matched, planned = session_quest_counts(workout, len(lifts))
        done = bool((workout or {}).get("already_trained_today")) and not lifts
        it.title = format_session_quest(letter, matched, planned, done=done)[:200]
        it.name = it.title.split(" \u2014 ", 1)[0]


def _optional_count(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _quest_item_fields(it: PlannedItem) -> dict:
    """Structured lift fields for the quest card. Title stays the Tasks string."""
    from .rx_format import format_rx, parse_rx, split_lift_title

    name = str(getattr(it, "name", "") or "").strip()
    cue = str(getattr(it, "cue", "") or "").strip()
    sets = getattr(it, "sets", None)
    reps = getattr(it, "reps", None)
    weight = getattr(it, "weight_lbs", None)
    if str(getattr(it, "slug", "") or "").startswith("ex-"):
        parsed_name, detail = split_lift_title(str(it.title or ""))
        if detail:
            if not name:
                name = parsed_name
            if not cue and " \u00b7 " in detail:
                cue = detail.split(" \u00b7 ", 1)[1].strip()
            parsed_w, parsed_reps, parsed_sets = parse_rx(detail)
            if sets is None:
                sets = parsed_sets
            if reps is None:
                reps = parsed_reps
            if weight is None:
                weight = parsed_w
    rx = None
    rx_text = None
    if sets is not None and reps is not None:
        try:
            sets_i = int(sets)
            reps_i = int(reps)
        except (TypeError, ValueError):
            sets_i = reps_i = None
        else:
            weight_f = None
            if weight is not None and weight != "":
                try:
                    weight_f = float(weight)
                except (TypeError, ValueError):
                    weight_f = None
            rx = {"weight_lbs": weight_f, "reps": reps_i, "sets": sets_i}
            rx_text = format_rx(weight_f, reps_i, sets_i)
    out_rx: Dict[str, Any] = {
        "name": name or None,
        "rx": rx,
        "rx_text": rx_text,
        "cue": cue or None,
    }
    ls = str(getattr(it, "load_source", "") or "").strip()
    if ls:
        out_rx["load_source"] = ls
    wuh = str(getattr(it, "weight_unit_hint", "") or "").strip()
    if wuh:
        out_rx["weight_unit_hint"] = wuh
    return out_rx


def plan_from_today_board(today: dict, *, day: Optional[str] = None) -> List[PlannedGroup]:
    """Build desired group → leaf items from coach.today board."""
    day = day or str((today or {}).get("date") or local_today_iso())
    groups: Dict[str, PlannedGroup] = {}

    def _g(kind: str) -> PlannedGroup:
        key = "sleep" if kind == "recovery" else kind
        if key not in groups:
            m = GROUP_META.get(key) or GROUP_META["other"]
            groups[key] = PlannedGroup(
                group=key, title=m["title"], emoji=m.get("emoji") or "✓", items=[]
            )
        return groups[key]

    # High-level actions (skip pure nutrition "eat through plan" if we expand meals)
    saw_family: set = set()
    for i, act in enumerate((today or {}).get("actions") or []):
        if not isinstance(act, dict):
            continue
        kind = str(act.get("kind") or "other").lower()
        text = str(act.get("text") or "").strip()
        if not text:
            continue
        # Prefer meal-bucket leaves over generic "eat through planned meals"
        if kind == "nutrition" and "planned meal" in text.lower():
            continue
        slug = stable_action_slug(act, i)
        if slug in (
            PROTEIN_REMAINING_SLUG,
            SLEEP_RECOVERY_SLUG,
            PROTECT_BEDTIME_SLUG,
            SLEEP_BATTERY_LOW_SLUG,
            TRAIN_SESSION_SLUG,
            CALORIE_PACE_SLUG,
            SHOP_TOP_SLUG,
            CARDIO_AZM_SLUG,
            HYDRATION_SLUG,
        ):
            if slug in saw_family:
                continue
            saw_family.add(slug)
        _g(kind).items.append(
            PlannedItem(
                group=("sleep" if kind == "recovery" else kind),
                slug=_slug(slug),
                title=text[:200],
                notes_extra=str(act.get("motivation") or "")[:400],
            )
        )

    # Training exercises. Already-trained days keep completed leaves as
    # history and must not seed the next PPL's ex-* cards.
    workout = (today or {}).get("workout") or {}
    if not workout.get("is_rest_day") and not workout.get("already_trained_today"):
        for ex in workout.get("exercises") or []:
            if not isinstance(ex, dict):
                continue
            name = _quest_exercise_name(str(ex.get("name") or "").strip())
            if not name:
                continue
            from .rx_format import format_rx, lift_task_title

            sets_n = _optional_count(ex.get("sets"))
            reps_n = _optional_count(ex.get("reps"))
            weight_raw = ex.get("weight_lbs")
            weight_f = None
            if weight_raw is not None and weight_raw != "":
                try:
                    weight_f = float(weight_raw)
                except (TypeError, ValueError):
                    weight_f = None
            # Catalog guard: no-history lift with no related log shows the cue,
            # never a reps × sets row with a blank load.
            rx_any = ex.get("prescription") if isinstance(ex.get("prescription"), dict) else {}
            weight_text = ex.get("weight_text") or rx_any.get("weight_text")
            cue = str(weight_text) if (weight_raw is None and weight_text) else ""
            if sets_n is not None and reps_n is not None:
                rx = format_rx(weight_f, reps_n, sets_n)
                title = lift_task_title(name, rx, cue)
            else:
                title = name
                cue = ""
            _g("training").items.append(
                PlannedItem(
                    group="training",
                    slug=f"ex-{_slug(name)}",
                    title=title[:200],
                    notes_extra=str(ex.get("rationale") or "")[:400],
                    name=name,
                    sets=sets_n,
                    reps=reps_n,
                    weight_lbs=weight_f,
                    cue=cue,
                    load_source=str(ex.get("load_source") or rx_any.get("load_source") or ""),
                    weight_unit_hint=str(ex.get("weight_unit_hint") or rx_any.get("weight_unit_hint") or ""),
                )
            )

    _retitle_train_session_header(groups.get("training"), workout)

    # Nutrition: meal-plan buckets (Next meal / Later / Evening) — not flat day dump
    meal = (today or {}).get("meal") or {}
    meals = list(meal.get("meals") or [])
    if meals:
        for mi, bucket in enumerate(meals):
            if not isinstance(bucket, dict):
                continue
            bucket_label = str(bucket.get("label") or f"Meal {mi + 1}").strip()
            label = bucket_label
            clock = str(bucket.get("eat_at_label") or "").strip()
            if not clock and bucket.get("eat_at"):
                try:
                    raw_eat = str(bucket.get("eat_at") or "")
                    if raw_eat.endswith("Z"):
                        raw_eat = raw_eat[:-1] + "+00:00"
                    eat_dt = datetime.fromisoformat(raw_eat)
                    h24 = eat_dt.hour
                    h = h24 % 12 or 12
                    clock = f"{h}:{eat_dt.minute:02d} {'AM' if h24 < 12 else 'PM'}"
                except ValueError:
                    clock = ""
            if clock:
                label = f"{label} · {clock}"
            recipe_name = str(bucket.get("recipe_name") or "").strip()
            if recipe_name:
                _g("nutrition").items.append(
                    PlannedItem(
                        group="nutrition",
                        slug=f"meal-{mi}-{_slug(recipe_name)}",
                        title=f"{label}: {recipe_name}"[:200],
                        meal_label=label,
                        eat_at=str(bucket.get("eat_at") or "").strip(),
                        meal_slot=f"meal-{mi}",
                        cal_label=bucket_label,
                        item_name=recipe_name,
                        portion_g=None,
                    )
                )
                continue
            items = list(bucket.get("items") or [])
            if not items:
                continue
            for j, it in enumerate(items):
                if not isinstance(it, dict):
                    continue
                name = str(it.get("name") or "").strip()
                if not name:
                    continue
                portion = format_plan_portion(it)
                title = f"{label}: {name}"
                if portion:
                    title = f"{label}: {name} · {portion}"
                portion_g = None
                raw_pg = it.get("portion_g")
                if raw_pg is not None and str(raw_pg).strip() != "":
                    try:
                        pg = float(raw_pg)
                        if pg > 0:
                            portion_g = pg
                    except (TypeError, ValueError):
                        portion_g = None
                _g("nutrition").items.append(
                    PlannedItem(
                        group="nutrition",
                        slug=f"meal-{mi}-{_slug(name)}-{j}",
                        title=title[:200],
                        meal_label=label,
                        eat_at=str(bucket.get("eat_at") or "").strip(),
                        meal_slot=f"meal-{mi}",
                        cal_label=bucket_label,
                        item_name=name,
                        portion_g=portion_g,
                    )
                )
    else:
        # Fallback flat items if meals buckets empty
        for j, it in enumerate(meal.get("items") or []):
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "").strip()
            if not name:
                continue
            portion = format_plan_portion(it)
            title = f"Eat: {name}" + (f" · {portion}" if portion else "")
            _g("nutrition").items.append(
                PlannedItem(
                    group="nutrition",
                    slug=f"food-{_slug(name)}-{j}",
                    title=title[:200],
                )
            )

    for p in (today or {}).get("purchases") or []:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        if not name:
            continue
        g = _g("shopping")
        if any(name.lower() in it.title.lower() for it in g.items):
            continue
        act = "Restock" if p.get("action") == "restock" else "Get"
        g.items.append(
            PlannedItem(
                group="shopping",
                slug=f"buy-{_slug(name)}",
                title=f"{act}: {name}"[:200],
                notes_extra=str(p.get("reason") or "")[:400],
            )
        )

    spec = cardio_spec(today, as_of=day)
    cardio_g = groups.get(CARDIO_GROUP)
    cardio_items = [
        it for it in (cardio_g.items if cardio_g else []) if is_cardio_azm_item(it)
    ]
    if cardio_items:
        leaf = cardio_items[0]
        leaf.group = CARDIO_GROUP
        leaf.slug = CARDIO_AZM_SLUG
        leaf.title = spec["title"][:200]
        if not leaf.notes_extra:
            leaf.notes_extra = str(spec.get("motivation") or "")[:400]
    else:
        _g(CARDIO_GROUP).items.append(
            PlannedItem(
                group=CARDIO_GROUP,
                slug=CARDIO_AZM_SLUG,
                title=spec["title"][:200],
                notes_extra=str(spec.get("motivation") or "")[:400],
            )
        )

    hyd = hydration_spec(today, as_of=day, target_ml=_coach_hydration_ml())
    hyd_g = groups.get(HYDRATION_GROUP)
    hyd_items = [
        it for it in (hyd_g.items if hyd_g else []) if is_hydration_item(it)
    ]
    if hyd_items:
        leaf = hyd_items[0]
        leaf.group = HYDRATION_GROUP
        leaf.slug = HYDRATION_SLUG
        leaf.title = hyd["title"][:200]
        if not leaf.notes_extra:
            leaf.notes_extra = str(hyd.get("motivation") or "")[:400]
        if hyd_g is not None and len(hyd_items) > 1:
            keep = {id(leaf)}
            hyd_g.items = [
                it
                for it in hyd_g.items
                if id(it) in keep or not is_hydration_item(it)
            ]
    else:
        _g(HYDRATION_GROUP).items.append(
            PlannedItem(
                group=HYDRATION_GROUP,
                slug=HYDRATION_SLUG,
                title=hyd["title"][:200],
                notes_extra=str(hyd.get("motivation") or "")[:400],
            )
        )

    sleep = sleep_spec(today, as_of=day)
    sleep_g = groups.get(SLEEP_GROUP)
    sleep_items = [
        it for it in (sleep_g.items if sleep_g else []) if is_sleep_recovery_item(it)
    ]
    if sleep_items:
        leaf = sleep_items[0]
        leaf.group = SLEEP_GROUP
        leaf.slug = SLEEP_RECOVERY_SLUG
        leaf.title = sleep["title"][:200]
        if not leaf.notes_extra:
            leaf.notes_extra = str(sleep.get("motivation") or "")[:400]
        if sleep_g is not None and len(sleep_items) > 1:
            keep = {id(leaf)}
            sleep_g.items = [
                it
                for it in sleep_g.items
                if id(it) in keep or not is_sleep_recovery_item(it)
            ]
    else:
        _g(SLEEP_GROUP).items.append(
            PlannedItem(
                group=SLEEP_GROUP,
                slug=SLEEP_RECOVERY_SLUG,
                title=sleep["title"][:200],
                notes_extra=str(sleep.get("motivation") or "")[:400],
            )
        )

    ordered = sorted(
        [g for g in groups.values() if g.items],
        key=lambda g: (GROUP_META.get(g.group) or GROUP_META["other"])["order"],
    )
    return ordered


def _get_task_safe(list_id: str, task_id: str) -> Optional[dict]:
    try:
        r = gtb.get_task(list_id, task_id)
        if r.get("ok"):
            return r.get("task")
    except Exception:
        return None
    return None


def _task_due_day(task: dict) -> str:
    return str((task or {}).get("due") or "")[:10]


def _hydrate_ids_from_listed(
    ids: Dict[str, str],
    planned: List[PlannedGroup],
    listed: dict,
    day: str,
) -> Dict[str, str]:
    """Reuse existing Fitness tasks when the local cache is empty (Vercel).

    Leaves match by kind+day (title metrics may differ). Group headers
    still match exact title.
    """
    tasks = [t for t in (listed.get("tasks") or []) if isinstance(t, dict)]
    unused = list(tasks)
    used_ids = {str(v) for v in (ids or {}).values() if v}

    def take(title: str, parent_id: Optional[str] = None) -> Optional[dict]:
        want = (title or "").strip()
        for i, t in enumerate(unused):
            tid = str(t.get("id") or "")
            if tid and tid in used_ids:
                continue
            if (t.get("title") or "").strip() != want:
                continue
            due = _task_due_day(t)
            if due and due != day:
                continue
            if parent_id and str(t.get("parent") or "") not in ("", parent_id):
                continue
            unused.pop(i)
            return t
        return None

    def take_for_item(
        item: PlannedItem, parent_id: Optional[str] = None
    ) -> Optional[dict]:
        candidates: List[Tuple[int, int, dict]] = []
        for i, t in enumerate(unused):
            tid = str(t.get("id") or "")
            if tid and tid in used_ids:
                continue
            if not task_matches_item(t, item, day):
                continue
            due = _task_due_day(t)
            if due and due != day:
                continue
            if parent_id and str(t.get("parent") or "") not in ("", parent_id):
                continue
            incomplete = 0 if _is_incomplete(t) else 1
            candidates.append((incomplete, i, t))
        if not candidates:
            return None
        candidates.sort(key=lambda row: (row[0], row[1]))
        _inc, idx, found = candidates[0]
        unused.pop(idx)
        return found

    out = dict(ids)
    by_id = {str(t.get("id") or ""): t for t in tasks if t.get("id")}
    for ck, tid in list(out.items()):
        if not tid:
            continue
        task = by_id.get(str(tid))
        if not task:
            continue
        for g in planned:
            for it in g.items:
                stable = item_kind_key(it)
                if ck == stable:
                    continue
                if task_matches_item(task, it, day):
                    out.setdefault(stable, tid)
    for g in planned:
        parent_ck = cache_key(g.group, "group")
        parent_id = out.get(parent_ck)
        if not parent_id:
            found = take(g.title)
            if found and found.get("id"):
                parent_id = str(found["id"])
                out[parent_ck] = parent_id
                used_ids.add(parent_id)
        for it in g.items:
            ck = item_kind_key(it)
            if out.get(ck):
                continue
            found = take_for_item(it, parent_id=parent_id)
            if found and found.get("id"):
                out[ck] = str(found["id"])
                used_ids.add(str(found["id"]))
    return out


def _is_day_key(key: str) -> bool:
    return bool(re.match(r"^\d{4}-\d{2}-\d{2}$", str(key or "")))


def _delete_order(ids: Dict[str, str]) -> List[Tuple[str, str]]:
    """Children first, group parents last (so leaves are gone before headers)."""
    items = [(str(ck), str(tid)) for ck, tid in (ids or {}).items() if ck and tid]

    def sort_key(item: Tuple[str, str]) -> Tuple[int, str]:
        ck, _tid = item
        is_parent = ck.endswith("|group")
        return (1 if is_parent else 0, ck)

    return sorted(items, key=sort_key)


def purge_stale_quest_tasks(
    *,
    list_id: str,
    today: str,
    cache: Optional[dict] = None,
    save: bool = True,
) -> Dict[str, Any]:
    """Delete yesterday's incomplete FitDash quests; leave everything else.

    User-OAuth writes on Vercel have no durable local cache. Identity is the
    notes marker, known group headers + children, then cache ids when present.
    Completed prior-day quests are left completed (never uncompleted).
    Non-FitDash tasks on this list (jots) and every other list are untouched.

    Returns stats: ``{days_purged, deleted, orphan_deleted, failed, errors}``.
    """
    today = str(today or "")[:10]
    if cache is None:
        cache = _load_cache()
    if not list_id or not today or not _is_day_key(today):
        return {
            "days_purged": [],
            "deleted": 0,
            "orphan_deleted": 0,
            "failed": 0,
            "errors": [],
            "ok": False,
            "error": "missing list_id or today",
        }

    stale_days = sorted(
        k
        for k in list(cache.keys())
        if _is_day_key(k) and k != today and isinstance(cache.get(k), dict)
    )
    deleted = 0
    failed = 0
    errors: List[str] = []
    days_purged: List[str] = []
    already: set = set()
    headers = group_header_titles()

    def _delete(target_list: str, tid: str, label: str) -> bool:
        nonlocal deleted, failed
        try:
            result = gtb.delete_task(target_list, tid)
            already.add(tid)
            if result.get("ok"):
                deleted += 1
                return True
            failed += 1
            errors.append(f"{label}: {result.get('error') or 'delete failed'}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            errors.append(f"{label}: {e}")
        return False

    for stale in stale_days:
        entry = cache.get(stale) or {}
        entry_list = str(entry.get("list_id") or list_id)
        ids = dict(entry.get("ids") or {})
        for ck, tid in _delete_order(ids):
            if tid in already:
                continue
            target_list = entry_list or list_id
            task = _get_task_safe(target_list, tid)
            if task and not _is_incomplete(task):
                already.add(tid)
                continue
            _delete(target_list, tid, f"{stale}/{ck}")
        cache.pop(stale, None)
        days_purged.append(stale)

    # Vercel / empty-cache safety net: identify FitDash quests on this list
    # and drop incomplete ones that belong to a prior civil day.
    orphan_deleted = 0
    try:
        listed = gtb.list_tasks(list_id, show_completed=True, show_hidden=True)
        if listed.get("ok"):
            tasks = [t for t in (listed.get("tasks") or []) if isinstance(t, dict)]
            quest_ids = collect_fitdash_quest_ids(tasks)
            by_id = {str(t.get("id")): t for t in tasks if t.get("id")}
            stale_tasks = []
            for task in tasks:
                tid = str(task.get("id") or "")
                if not tid or tid not in quest_ids or tid in already:
                    continue
                if not _is_incomplete(task):
                    continue
                day = _belonging_day(task, by_id)
                if not day or not _is_day_key(day) or day >= today:
                    continue
                stale_tasks.append(task)
            stale_tasks.sort(
                key=lambda t: (
                    1 if (t.get("title") or "").strip() in headers else 0,
                    str(t.get("id") or ""),
                )
            )
            for task in stale_tasks:
                tid = str(task.get("id") or "")
                if tid in already:
                    continue
                if _delete(list_id, tid, f"orphan/{tid}"):
                    orphan_deleted += 1
    except Exception as e:  # noqa: BLE001
        errors.append(f"orphan_sweep: {e}")

    if save and (days_purged or orphan_deleted):
        _save_cache(cache)

    return {
        "ok": True,
        "days_purged": days_purged,
        "deleted": deleted,
        "orphan_deleted": orphan_deleted,
        "failed": failed,
        "errors": errors[:20],
    }


def purge_grocery_quest_tasks(
    *,
    list_id: str,
    cache: Optional[dict] = None,
    save: bool = True,
    listed_tasks: Optional[Sequence[dict]] = None,
) -> Dict[str, Any]:
    """Delete incomplete FitDash grocery/restock GTs so rollover cannot recreate them.

    Completed grocery history stays. Chris jots without FitDash markers stay.
    """
    stats: Dict[str, Any] = {
        "ok": True,
        "deleted": [],
        "failed": 0,
        "errors": [],
    }
    if not list_id:
        stats["ok"] = False
        stats["error"] = "missing list_id"
        return stats
    if cache is None:
        cache = _load_cache()
    if listed_tasks is None:
        try:
            listed = gtb.list_tasks(list_id, show_completed=True, show_hidden=True)
            listed_tasks = [
                t for t in (listed.get("tasks") or []) if isinstance(t, dict)
            ] if listed and listed.get("ok") else []
        except Exception as exc:  # noqa: BLE001
            stats["ok"] = False
            stats["error"] = str(exc) or type(exc).__name__
            return stats
    already: set = set()
    for task in listed_tasks or []:
        if not is_fitdash_grocery_task(task) or not _is_incomplete(task):
            continue
        tid = str(task.get("id") or "")
        if not tid or tid in already:
            continue
        try:
            result = gtb.delete_task(list_id, tid)
            already.add(tid)
            if result.get("ok"):
                stats["deleted"].append(tid)
            else:
                stats["failed"] += 1
                stats["errors"].append(result.get("error") or "delete failed")
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            stats["errors"].append(str(exc) or type(exc).__name__)
    if already:
        for day_key, entry in list(cache.items()):
            if not isinstance(entry, dict) or not isinstance(entry.get("ids"), dict):
                continue
            ids = entry["ids"]
            for ck, cached in list(ids.items()):
                if cached in already or str(ck).startswith("shopping|"):
                    ids.pop(ck, None)
        if save:
            _save_cache(cache)
    return stats


def meal_food_identities_from_planned(planned: Sequence[PlannedGroup]) -> set:
    names = set()
    for group in planned or []:
        if group.group != "nutrition":
            continue
        for item in group.items:
            if not is_meal_plan_item(item):
                continue
            name = (item.item_name or meal_food_name_from_title(item.title)).strip().lower()
            if name:
                names.add(name)
    return names


def meal_food_identities_from_tasks(tasks: Sequence[dict], day: str) -> set:
    names = set()
    for task in tasks or []:
        if not isinstance(task, dict) or not is_meal_plan_owned_task(task, day=day):
            continue
        name = meal_food_name_from_title(task.get("title") or "").strip().lower()
        if name:
            names.add(name)
    return names


def purge_unplanned_training_leaves(
    *,
    list_id: str,
    day: str,
    planned: Sequence[PlannedGroup],
    listed_tasks: Optional[Sequence[dict]] = None,
    cache: Optional[dict] = None,
    save: bool = True,
) -> Dict[str, Any]:
    """Delete incomplete same-day training leaves that are not in today's plan.

    Completed copies stay history. Nutrition / shopping / sleep / jots are
    never touched. The Training group header is kept.
    """
    day = str(day or "")[:10]
    stats: Dict[str, Any] = {"deleted": [], "failed": 0, "errors": []}
    if not list_id or not day or not _is_day_key(day):
        stats["ok"] = False
        stats["error"] = "missing list_id or day"
        return stats
    keep: set = {"training|group"}
    for g in planned or []:
        if str(getattr(g, "group", "") or "") != "training":
            continue
        for it in g.items or []:
            keep.add(item_kind_key(it))
    tasks = [t for t in (listed_tasks or []) if isinstance(t, dict)]
    if cache is None:
        cache = _load_cache()
    day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
    ids = dict(day_cache.get("ids") or {})
    deleted: List[str] = []
    for task in tasks:
        if not _is_incomplete(task):
            continue
        if not _has_fitdash_kind_or_quest(task):
            continue
        if not _task_on_civil_day(task, day):
            continue
        notes = task.get("notes") or ""
        kind = kind_from_notes(notes) or ""
        if not kind.startswith("training|"):
            continue
        if kind in keep:
            continue
        tid = str(task.get("id") or "")
        if not tid:
            continue
        try:
            result = gtb.delete_task(list_id, tid)
            if result.get("ok"):
                deleted.append(tid)
            else:
                stats["failed"] += 1
                stats["errors"].append(
                    f"{tid}: {result.get('error') or 'delete failed'}"
                )
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            stats["errors"].append(f"{tid}: {exc}")
    drop = set(deleted)
    for ck in list(ids.keys()):
        if str(ids.get(ck) or "") in drop:
            ids.pop(ck, None)
    if deleted:
        prev = cache.get(day) if isinstance(cache.get(day), dict) else {}
        nxt = {
            "list_id": list_id,
            "ids": ids,
            "local_completed": dict(prev.get("local_completed") or {}),
        }
        if isinstance(prev.get("training_objective"), dict):
            nxt["training_objective"] = prev["training_objective"]
        cache[day] = nxt
        if save:
            _save_cache(cache)
    stats["deleted"] = deleted
    stats["ok"] = True
    return stats


def purge_wrong_rotation_lifts(
    *,
    list_id: str,
    day: str,
    pin: str,
    listed_tasks: Sequence[dict],
    cache: Optional[dict] = None,
    save: bool = True,
    catalog: Optional[dict] = None,
) -> Dict[str, Any]:
    """Delete incomplete same-day lift leaves that belong to another PPL slot.

    After a session is logged, dashboard paint used to generate the *next*
    rotation and seed those ``ex-*`` leaves. Completed copies stay. Same-type
    incomplete lifts (mid-session remainder) stay. Hand jots stay. Unknown
    catalog names stay — do not guess a letter.
    """
    from .workout_planner import session_types_for_lift_name

    day = str(day or "")[:10]
    pin_st = str(pin or "").lower()
    empty = {"ok": True, "purged": [], "failed": 0, "errors": []}
    if not list_id or not day or not _is_day_key(day) or pin_st not in (
        "push",
        "pull",
        "legs",
    ):
        return {**empty, "ok": False, "error": "missing list_id, day, or pin"}
    if cache is None:
        cache = _load_cache()
    day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
    ids = dict(day_cache.get("ids") or {})
    purged: List[str] = []
    errors: List[str] = []
    for task in listed_tasks or []:
        if not isinstance(task, dict) or not _is_incomplete(task):
            continue
        if not _has_fitdash_kind_or_quest(task):
            continue
        if not _task_on_civil_day(task, day):
            continue
        title = task.get("title") or ""
        if looks_like_train_session_title(title):
            continue
        name = lift_name_from_title(title)
        if not name:
            continue
        types = session_types_for_lift_name(name, catalog)
        if not types or pin_st in types:
            continue
        tid = str(task.get("id") or "")
        if not tid:
            continue
        try:
            result = gtb.delete_task(list_id, tid)
            if result.get("ok"):
                purged.append(tid)
            else:
                errors.append(f"{tid}: {result.get('error') or 'delete failed'}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{tid}: {exc}")
    drop = set(purged)
    if drop:
        for ck in list(ids.keys()):
            if str(ids.get(ck) or "") in drop:
                ids.pop(ck, None)
        if isinstance(day_cache, dict):
            day_cache = dict(day_cache)
            day_cache["ids"] = ids
            cache[day] = day_cache
            if save:
                _save_cache(cache)
    return {
        "ok": True,
        "purged": purged,
        "failed": len(errors),
        "errors": errors,
    }


def _existing_meal_foods_fp(tasks: Sequence[dict], day: str) -> Optional[str]:
    fps = {
        foods_fp_from_notes(t.get("notes") or "")
        for t in tasks
        if isinstance(t, dict) and is_meal_plan_owned_task(t, day=day)
    }
    fps.discard(None)
    if len(fps) == 1:
        return next(iter(fps))  # type: ignore[return-value]
    return None


def purge_meal_plan_tasks(
    *,
    list_id: str,
    day: str,
    cache: Optional[dict] = None,
    save: bool = True,
    listed_tasks: Optional[Sequence[dict]] = None,
) -> Dict[str, Any]:
    """Delete same-day meal-plan-owned GT items. Silent if none exist.

    Only ``[fitdash-meal:]`` / planner meal-leaf leftovers. Never hand jots,
    training, shopping, sleep, or non-meal nutrition actions. Does not delete
    the Nutrition group header (ensure reuses it). Soft-fails on list errors.
    """
    day = str(day or "")[:10]
    empty = meal_regen_payload(silent=True)
    if not list_id or not day or not _is_day_key(day):
        return {
            "ok": False,
            "purged": [],
            "failed": 0,
            "errors": ["missing list_id or day"],
            "silent": True,
            "error": "missing list_id or day",
        }
    if cache is None:
        cache = _load_cache()
    day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
    ids = dict(day_cache.get("ids") or {})
    tasks: List[dict] = list(listed_tasks or [])
    errors: List[str] = []
    if listed_tasks is None:
        try:
            listed = gtb.list_tasks(list_id, show_completed=True, show_hidden=True)
            if listed.get("ok"):
                tasks = [t for t in (listed.get("tasks") or []) if isinstance(t, dict)]
            else:
                errors.append(str(listed.get("error") or "list_tasks failed")[:160])
                return {
                    "ok": True,
                    "purged": [],
                    "failed": 0,
                    "errors": errors,
                    "silent": True,
                    "error": errors[0] if errors else None,
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": True,
                "purged": [],
                "failed": 0,
                "errors": [str(exc)[:160]],
                "silent": True,
                "error": str(exc)[:160],
            }

    owned = collect_meal_plan_task_ids(tasks, day=day, cache_ids=ids)
    if not owned:
        return {
            "ok": True,
            "purged": [],
            "failed": 0,
            "errors": [],
            "silent": True,
            "error": None,
        }

    purged: List[str] = []
    failed = 0
    for tid in sorted(owned):
        try:
            result = gtb.delete_task(list_id, tid)
            if result.get("ok"):
                purged.append(tid)
            else:
                failed += 1
                errors.append(f"{tid}: {result.get('error') or 'delete failed'}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append(f"{tid}: {exc}")

    if purged:
        drop = set(purged) | owned
        for ck in list(ids.keys()):
            if is_meal_plan_cache_key(ck) and str(ids.get(ck) or "") in drop:
                ids.pop(ck, None)
        if isinstance(day_cache, dict):
            day_cache = dict(day_cache)
            day_cache["ids"] = ids
            cache[day] = day_cache
            if save:
                _save_cache(cache)

    return {
        "ok": True,
        "purged": purged,
        "failed": failed,
        "errors": errors[:20],
        "silent": False,
        "error": None,
    }


def _persist_local_quest_day(
    planned: List[PlannedGroup],
    today_board: Optional[dict],
    day: str,
) -> None:
    """Remember wearable hits and the frozen training target. No Google Tasks."""
    board = today_board if isinstance(today_board, dict) else {}
    day_key = str(day or "")[:10]
    if not day_key:
        return
    cardio_hit = bool(cardio_spec(board, as_of=day_key).get("hit")) if board else False
    hydration_hit = (
        bool(hydration_spec(board, as_of=day_key, target_ml=_coach_hydration_ml()).get("hit")) if board else False
    )
    sleep_hit = bool(sleep_spec(board, as_of=day_key).get("hit")) if board else False
    train_hit = bool((board.get("workout") or {}).get("already_trained_today"))
    cache = _load_cache()
    raw = cache.get(day_key) if isinstance(cache.get(day_key), dict) else {}
    local_completed = {
        str(k): bool(v)
        for k, v in dict(raw.get("local_completed") or {}).items()
    }
    saved_objective = raw.get("training_objective")
    planned_frozen, objective = apply_training_objective(
        planned,
        saved_objective if isinstance(saved_objective, dict) else None,
        session_type=_objective_session_type(board.get("workout")),
        done_slugs=_done_lift_slugs(local_completed),
    )
    objective = _objective_include_planned(planned_frozen, objective)
    for group in planned_frozen:
        for item in group.items:
            if wearable_quest_hit(
                item,
                cardio_hit=cardio_hit,
                sleep_hit=sleep_hit,
                train_hit=train_hit,
                hydration_hit=hydration_hit,
            ):
                local_completed[item_kind_key(item)] = True
    day_cache = dict(raw)
    day_cache["local_completed"] = local_completed
    day_cache["training_objective"] = objective
    cache[day_key] = day_cache
    _save_cache(cache)


def _completed_by_cache_key(groups: Sequence[dict]) -> Dict[str, bool]:
    completed_by_ck: Dict[str, bool] = {}
    for grp in groups or []:
        if not isinstance(grp, dict):
            continue
        kind = str(grp.get("group") or "")
        for row in grp.get("items") or []:
            if not isinstance(row, dict):
                continue
            slug = str(row.get("slug") or "")
            if slug:
                completed_by_ck[cache_key(kind, slug)] = bool(row.get("completed"))
    return completed_by_ck


def ensure_daily_tasks(
    today_board: dict,
    *,
    list_title: str = DEFAULT_LIST_TITLE,
    day: Optional[str] = None,
    create_missing: bool = True,
    sleep_battery: Optional[dict] = None,
    user_id: Optional[str] = None,
) -> dict:
    """Ensure / refresh quests. Titles stay human-only; notes carry markers.

    On each ensure for civil day D: remove incomplete FitDash quests that
    belong to any day other than D, then create/refresh today's groups and
    leaves. Completed prior-day quests are left completed.

    Every FitDash leaf upserts by kind + civil day (issue #357). Title
    metrics (battery %, wake time, grams, clock, lift load) may change in
    place. Incomplete extras of the same kind+day collapse to one.
    Completed copies stay history and are not resurrected.

    Meal-plan leaves still purge+recreate when the food-log fingerprint
    or the food-identity set changes (#321). Same foods with a clock /
    portion / slot-label shift upsert like every other family. Hand jots
    and non-FitDash Tasks are never touched.
    """
    today_board = dict(today_board or {})
    if isinstance(sleep_battery, dict):
        today_board["sleep_battery"] = sleep_battery
    day = day or str((today_board or {}).get("date") or local_today_iso())
    planned = plan_from_today_board(today_board or {}, day=day)
    cardio = cardio_spec(today_board or {}, as_of=day)
    cardio_hit = bool(cardio.get("hit"))
    hyd = hydration_spec(today_board or {}, as_of=day, target_ml=_coach_hydration_ml())
    hydration_hit = bool(hyd.get("hit"))
    sleep = sleep_spec(today_board or {}, as_of=day)
    sleep_hit = bool(sleep.get("hit"))
    train_hit = bool(
        ((today_board or {}).get("workout") or {}).get("already_trained_today")
    )
    foods_fp = board_food_logs_fingerprint(today_board or {}, day=day)
    meal_stats = meal_regen_payload(fingerprint=foods_fp, silent=True)
    protein_title = next(
        (
            it.title
            for g in planned
            if g.group == "nutrition"
            for it in g.items
            if is_protein_remaining_item(it)
        ),
        "",
    )
    protein_stats = protein_remaining_payload()

    if not quest_gt_sync_enabled():
        # Retired Tasks mirror. Local cache is the checklist. Meal reminders
        # still upsert here; they no-op without a Calendar grant.
        _persist_local_quest_day(planned, today_board, day)
        local = _local_payload(
            planned,
            day=day,
            meal_regen=meal_stats,
            today_board=today_board,
        )
        local["calendar"] = _sync_meal_calendar(
            planned,
            {},
            _completed_by_cache_key(local.get("groups") or []),
            day,
        )
        return _with_gym_calendar(local, today_board, day, user_id=user_id)

    cred = gtb.credentials_status()
    if not cred.get("ok"):
        return _with_gym_calendar(
            _local_payload(
                planned,
                day=day,
                error=cred.get("error") or "Google Tasks not configured",
                meal_regen=meal_stats,
                today_board=today_board,
            ),
            today_board,
            day,
            user_id=user_id,
        )

    try:
        list_id = gtb.resolve_list_id(list_title)
        if not list_id:
            return _with_gym_calendar(
                _local_payload(
                    planned,
                    day=day,
                    error=f"Task list '{list_title}' not found",
                    meal_regen=meal_stats,
                    today_board=today_board,
                ),
                today_board,
                day,
                user_id=user_id,
            )

        cache = _load_cache()
        # Day rollover cleanup — must run before creating today's tasks
        purge_stats = purge_stale_quest_tasks(
            list_id=list_id, today=day, cache=cache, save=True
        )
        grocery_purge = purge_grocery_quest_tasks(
            list_id=list_id, cache=cache, save=True
        )
        purge_stats["grocery"] = grocery_purge

        day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
        if day_cache.get("list_id") != list_id:
            kept_local = dict(day_cache.get("local_completed") or {})
            kept_objective = day_cache.get("training_objective")
            day_cache = {
                "list_id": list_id,
                "ids": {},
                "local_completed": kept_local,
            }
            if isinstance(kept_objective, dict):
                day_cache["training_objective"] = kept_objective
        ids: Dict[str, str] = dict(day_cache.get("ids") or {})
        local_completed: Dict[str, bool] = {
            str(k): bool(v)
            for k, v in dict(day_cache.get("local_completed") or {}).items()
        }
        try:
            listed = gtb.list_tasks(
                list_id, show_completed=True, show_hidden=True
            )
        except Exception:
            listed = None
        listed_tasks = (
            [t for t in (listed.get("tasks") or []) if isinstance(t, dict)]
            if listed and listed.get("ok")
            else []
        )
        workout_board = (today_board or {}).get("workout") or {}
        train_day_complete = bool(
            workout_board.get("already_trained_today")
        ) or training_day_complete_from_tasks(
            listed_tasks, day=day, cache_ids=ids
        )
        planned, training_objective = apply_training_objective(
            planned,
            day_cache.get("training_objective")
            if isinstance(day_cache, dict)
            else None,
            session_type=_objective_session_type(workout_board),
            done_slugs=_done_lift_slugs(local_completed, listed_tasks, day),
        )
        if train_day_complete and _planned_training_lifts_all_complete(
            planned, listed_tasks, day
        ):
            # Every planned lift is already complete in GT, so do not
            # re-seed it. A complete parent with a lift still open keeps
            # that lift visible (#934) and does not uncomplete the parent.
            planned = _strip_training_ex_leaves(planned)
        owned_meal = collect_meal_plan_task_ids(
            listed_tasks, day=day, cache_ids=ids
        )
        prior_fp = _existing_meal_foods_fp(listed_tasks, day)
        meal_stats["prior_fingerprint"] = prior_fp
        nut = (today_board or {}).get("nutrition") or {}
        try:
            log_n = int(nut.get("food_log_count") or 0)
        except (TypeError, ValueError):
            log_n = 0
        if not log_n:
            meal_logs = ((today_board or {}).get("meal") or {}).get(
                "food_logs_today"
            ) or []
            log_n = len(meal_logs)
        planned_foods = meal_food_identities_from_planned(planned)
        existing_foods = meal_food_identities_from_tasks(listed_tasks, day)
        # Recreate only when the meal *foods* changed (fp or identity set).
        # Clock / portion / slot-label shifts upsert in place (#357).
        foods_diverged = bool(planned_foods or existing_foods) and (
            planned_foods != existing_foods
        )
        fp_changed = prior_fp is not None and prior_fp != foods_fp
        legacy_stale = prior_fp is None and log_n > 0 and foods_diverged
        if owned_meal and (fp_changed or foods_diverged):
            meal_purge = purge_meal_plan_tasks(
                list_id=list_id,
                day=day,
                cache=cache,
                save=True,
                listed_tasks=listed_tasks,
            )
            purged_ids = list(meal_purge.get("purged") or [])
            for tid in purged_ids:
                for ck, cached in list(ids.items()):
                    if cached == tid:
                        ids.pop(ck, None)
            day_cache = cache.get(day) if isinstance(cache.get(day), dict) else day_cache
            if isinstance(day_cache, dict) and day_cache.get("ids"):
                ids = dict(day_cache.get("ids") or ids)
            listed_tasks = [
                t
                for t in listed_tasks
                if str(t.get("id") or "") not in set(purged_ids)
            ]
            listed = {"ok": True, "tasks": listed_tasks}
            reason = (
                "food_logs"
                if (fp_changed or legacy_stale)
                else "refresh_resync"
            )
            meal_stats = meal_regen_payload(
                triggered=True,
                reason=reason,
                purged=purged_ids,
                fingerprint=foods_fp,
                prior_fingerprint=prior_fp,
                silent=not purged_ids,
                error=meal_purge.get("error"),
            )

        # Collapse same-day incomplete extras per kind before seed (#357).
        collapsed: set = set()
        for g in planned:
            for it in g.items:
                ck = item_kind_key(it)
                if ck in collapsed:
                    continue
                collapsed.add(ck)
                prefer = protein_title if is_protein_remaining_item(it) else it.title
                kind_collapse = collapse_kind_tasks(
                    list_id=list_id,
                    day=day,
                    cache=cache,
                    save=True,
                    listed_tasks=listed_tasks,
                    prefer_title=prefer,
                    cache_key_s=ck,
                    match=lambda t, item=it: task_matches_item(t, item, day),
                    remap_cache_key=_family_remap_cache_key(it),
                )
                kind_purged = list(kind_collapse.get("purged") or [])
                if is_protein_remaining_item(it) and (
                    kind_collapse.get("kept") or kind_purged
                ):
                    protein_stats = protein_remaining_payload(
                        kept=kind_collapse.get("kept"),
                        purged=kind_purged,
                    )
                if kind_purged:
                    listed_tasks = [
                        t
                        for t in listed_tasks
                        if str(t.get("id") or "") not in set(kind_purged)
                    ]
                    listed = {"ok": True, "tasks": listed_tasks}
        workout = (today_board or {}).get("workout") or {}
        pin = str(
            workout.get("ppl_logged_today") or workout.get("session_type") or ""
        ).lower()
        partial_or_done = pin in ("push", "pull", "legs") and (
            train_day_complete or bool(workout.get("ppl_logged_today"))
        )
        if partial_or_done:
            # Keep leftover same-letter lifts (partial remainder or skipped
            # leftovers). Unplanned purge would drop them.
            wrong = purge_wrong_rotation_lifts(
                list_id=list_id,
                day=day,
                pin=pin,
                listed_tasks=listed_tasks,
                cache=cache,
                save=True,
            )
            unplanned_ids = set(wrong.get("purged") or [])
        else:
            unplanned = purge_unplanned_training_leaves(
                list_id=list_id,
                day=day,
                planned=planned,
                listed_tasks=listed_tasks,
                cache=cache,
                save=True,
            )
            unplanned_ids = set(unplanned.get("deleted") or [])
        if unplanned_ids:
            listed_tasks = [
                t
                for t in listed_tasks
                if str(t.get("id") or "") not in unplanned_ids
            ]
            listed = {"ok": True, "tasks": listed_tasks}
            day_cache = cache.get(day) if isinstance(cache.get(day), dict) else day_cache
            if isinstance(day_cache, dict) and day_cache.get("ids"):
                ids = dict(day_cache.get("ids") or ids)
        day_cache = cache.get(day) if isinstance(cache.get(day), dict) else day_cache
        if isinstance(day_cache, dict) and day_cache.get("ids"):
            ids = dict(day_cache.get("ids") or ids)

        if train_day_complete:
            planned = _attach_existing_training_leaves(
                planned, listed_tasks, day
            )
            listed = {"ok": True, "tasks": listed_tasks}
        training_objective = _objective_include_planned(
            planned, training_objective
        )

        if listed and listed.get("ok"):
            ids = _hydrate_ids_from_listed(ids, planned, listed, day)

        groups_out: List[dict] = []
        created_meal_ids: List[str] = []

        for g in planned:
            skip_group = skip_gt_seed(g.group)
            parent_ck = cache_key(g.group, "group")
            parent_id = ids.get(parent_ck)
            parent_task = _get_task_safe(list_id, parent_id) if parent_id else None
            if skip_group:
                parent_task = None
                parent_id = None
            if not parent_task and create_missing and not skip_group:
                created = gtb.create_task(
                    list_id,
                    g.title,  # no date stamp in the title
                    notes=quest_notes("", day, kind_key=parent_ck),
                    due=day,
                )
                if created.get("ok") and created.get("task"):
                    parent_task = created["task"]
                    parent_id = str(parent_task.get("id") or "")
                    if parent_id:
                        ids[parent_ck] = parent_id
            elif not parent_task:
                parent_id = None

            items_out: List[dict] = []
            for it in g.items:
                protein_item = is_protein_remaining_item(it)
                ck = item_kind_key(it)
                skip_item = skip_group or skip_gt_seed(g.group, it)
                tid = None if skip_item else ids.get(ck)
                task = _get_task_safe(list_id, tid) if tid else None
                existing_kind = [] if skip_item else collect_kind_tasks(
                    listed_tasks,
                    day=day,
                    match=lambda t, item=it: task_matches_item(t, item, day),
                )
                if not task and existing_kind:
                    incompletes = [
                        t for t in existing_kind if _is_incomplete(t)
                    ]
                    pick = incompletes[0] if incompletes else existing_kind[0]
                    if pick and pick.get("id"):
                        task = pick
                        tid = str(pick["id"])
                        ids[ck] = tid
                if (
                    task
                    and create_missing
                    and not skip_item
                    and _is_incomplete(task)
                    and (task.get("title") or "").strip() != it.title.strip()
                ):
                    notes_now = task.get("notes") or ""
                    kind_mark = kind_marker(ck)
                    new_notes = None
                    if kind_mark and kind_mark not in notes_now:
                        new_notes = (
                            (notes_now.rstrip() + "\n" + kind_mark).strip()
                            if notes_now
                            else kind_mark
                        )
                    updated = gtb.update_task(
                        list_id,
                        str(task.get("id") or tid),
                        title=it.title,
                        notes=new_notes,
                    )
                    if updated.get("ok") and updated.get("task"):
                        task = updated["task"]
                        listed_tasks = [
                            updated["task"]
                            if str(t.get("id") or "") == str(task.get("id") or "")
                            else t
                            for t in listed_tasks
                        ]
                    if protein_item:
                        protein_stats["upserted"] = True
                        protein_stats["kept"] = str(task.get("id") or tid)
                if not task and create_missing and not existing_kind and not skip_item:
                    if is_meal_plan_item(it):
                        notes = meal_quest_notes(
                            it.notes_extra or "", day, foods_fp, kind_key=ck
                        )
                    else:
                        notes = quest_notes(
                            it.notes_extra or "", day, kind_key=ck
                        )
                    created = gtb.create_task(
                        list_id,
                        it.title,
                        notes=notes,
                        due=day,
                        parent=str(parent_id) if parent_id else None,
                    )
                    if created.get("ok") and created.get("task"):
                        task = created["task"]
                        tid = str(task.get("id") or "")
                        if tid:
                            ids[ck] = tid
                            listed_tasks.append(task)
                            if is_meal_plan_item(it):
                                created_meal_ids.append(tid)
                            if protein_item:
                                protein_stats["created"] = True
                                protein_stats["kept"] = tid
                if (
                    create_missing
                    and task
                    and _is_incomplete(task)
                    and wearable_quest_hit(
                        it,
                        cardio_hit=cardio_hit,
                        sleep_hit=sleep_hit,
                        train_hit=train_hit,
                        hydration_hit=hydration_hit,
                    )
                ):
                    tid_done = str(task.get("id") or tid)
                    done = gtb.complete_task(
                        list_id, tid_done, completed=True
                    )
                    if done.get("ok") and isinstance(done.get("task"), dict):
                        task = done["task"]
                    else:
                        task = dict(task)
                        task["status"] = "completed"
                if (
                    skip_item
                    and create_missing
                    and wearable_quest_hit(
                        it,
                        cardio_hit=cardio_hit,
                        sleep_hit=sleep_hit,
                        train_hit=train_hit,
                        hydration_hit=hydration_hit,
                    )
                ):
                    local_completed[ck] = True
                if not task:
                    items_out.append(
                        {
                            "slug": it.slug,
                            "title": it.title,
                            "completed": bool(local_completed.get(ck))
                            if skip_item
                            else False,
                            "task_id": tid,
                            "list_id": list_id if tid else None,
                            "group": g.group,
                            "meal_label": it.meal_label or None,
                            **_quest_item_fields(it),
                        }
                    )
                    continue
                completed = str(task.get("status") or "") == "completed"
                items_out.append(
                    {
                        "slug": it.slug,
                        "title": task.get("title") or it.title,
                        "completed": completed,
                        "task_id": task.get("id"),
                        "list_id": list_id,
                        "group": g.group,
                        "meal_label": it.meal_label or None,
                        **_quest_item_fields(it),
                    }
                )

            all_done = bool(items_out) and all(x["completed"] for x in items_out)
            parent_completed = (
                parent_task is not None
                and str(parent_task.get("status") or "") == "completed"
            ) or bool(local_completed.get(parent_ck))
            if g.group == "training":
                # Leaf checks, a log hit, and a full card count must not
                # complete the Training parent (#999). parent_completed
                # stays an explicit GT parent or local training|group flag.
                # Leftover incomplete lifts must not uncomplete that flag.
                pass
            elif parent_id and create_missing:
                if all_done and not parent_completed:
                    gtb.complete_task(list_id, str(parent_id), completed=True)
                    parent_completed = True
                elif not all_done and parent_completed:
                    gtb.complete_task(list_id, str(parent_id), completed=False)
                    parent_completed = False

            done_n = sum(1 for x in items_out if x["completed"])
            # Nest open items under meal_label for UI
            items_out_open = [x for x in items_out if not x["completed"]]
            groups_out.append(
                {
                    "group": g.group,
                    "title": g.title,
                    "emoji": g.emoji,
                    "task_id": parent_id,
                    "list_id": list_id,
                    "completed": (
                        parent_completed
                        if g.group == "training"
                        else parent_completed
                        or (bool(items_out) and done_n == len(items_out))
                    ),
                    "done": done_n,
                    "total": len(items_out),
                    "items": items_out,
                    "open_items": items_out_open,
                }
            )

        day_cache = {
            "list_id": list_id,
            "ids": ids,
            "local_completed": local_completed,
            "training_objective": training_objective,
        }
        cache[day] = day_cache
        # prune old days (keep last 14)
        if len(cache) > 16:
            keys = sorted(k for k in cache.keys() if re.match(r"\d{4}-\d{2}-\d{2}", k))
            for old in keys[:-14]:
                cache.pop(old, None)
        _save_cache(cache)

        total = sum(g["total"] for g in groups_out)
        done = sum(g["done"] for g in groups_out)
        if created_meal_ids:
            meal_stats["created"] = list(created_meal_ids)
            if meal_stats.get("triggered"):
                meal_stats["silent"] = False
            elif owned_meal:
                # Hydrate-miss create while meal-owned GT already existed —
                # never leave triggered=false / empty created while ids rotate.
                meal_stats["triggered"] = True
                meal_stats["reason"] = meal_stats.get("reason") or "refresh_resync"
                meal_stats["silent"] = False
        completed_by_ck: Dict[str, bool] = {}
        for grp in groups_out:
            kind = str(grp.get("group") or "")
            for row in grp.get("items") or []:
                if not isinstance(row, dict):
                    continue
                slug = str(row.get("slug") or "")
                if slug:
                    completed_by_ck[cache_key(kind, slug)] = bool(row.get("completed"))
        calendar = _sync_meal_calendar(planned, ids, completed_by_ck, day)
        return _with_gym_calendar(
            {
                "ok": True,
                "source": "google_tasks",
                "quest_gt_sync": quest_gt_sync_enabled(),
                "list_title": list_title,
                "list_id": list_id,
                "day": day,
                "groups": groups_out,
                "summary": {"done": done, "total": total},
                "purge": purge_stats,
                "meal_regen": meal_stats,
                "protein_remaining": protein_stats,
                "calendar": calendar,
                "error": None,
            },
            today_board,
            day,
            user_id=user_id,
        )
    except Exception as e:
        return _with_gym_calendar(
            _local_payload(
                planned,
                day=day,
                error=str(e),
                meal_regen=meal_stats,
                protein_remaining=protein_stats,
                today_board=today_board,
            ),
            today_board,
            day,
            user_id=user_id,
        )


def plan_preview(today_board: dict, *, day: Optional[str] = None) -> dict:
    """Fast local structure for UI skeleton before GT ensure finishes."""
    day = day or str((today_board or {}).get("date") or local_today_iso())
    planned = plan_from_today_board(today_board or {}, day=day)
    return _stamp_gym_quest_time(
        _local_payload(
            planned,
            day=day,
            error=None,
            source="plan_preview",
            today_board=today_board,
        ),
        day,
    )


def _local_payload(
    planned: List[PlannedGroup],
    *,
    day: str,
    error: Optional[str] = None,
    source: str = "local_preview",
    meal_regen: Optional[dict] = None,
    protein_remaining: Optional[dict] = None,
    today_board: Optional[dict] = None,
) -> dict:
    board = today_board if isinstance(today_board, dict) else {}
    cardio_hit = bool(cardio_spec(board, as_of=day).get("hit")) if board else False
    hydration_hit = (
        bool(hydration_spec(board, as_of=day, target_ml=_coach_hydration_ml()).get("hit")) if board else False
    )
    sleep_hit = bool(sleep_spec(board, as_of=day).get("hit")) if board else False
    train_hit = bool((board.get("workout") or {}).get("already_trained_today"))
    saved_day: dict = {}
    raw_cache = _load_cache()
    raw_day = (
        raw_cache.get(str(day)[:10]) if isinstance(raw_cache, dict) else None
    )
    if isinstance(raw_day, dict):
        saved_day = raw_day
    local_completed = {
        str(k): bool(v)
        for k, v in dict(saved_day.get("local_completed") or {}).items()
    }
    saved_objective = saved_day.get("training_objective")
    planned, _objective = apply_training_objective(
        planned,
        saved_objective if isinstance(saved_objective, dict) else None,
        session_type=_objective_session_type(board.get("workout")),
        done_slugs=_done_lift_slugs(local_completed),
    )
    del _objective  # preview and creds-fail must not persist the snapshot
    groups_out = []
    summary_done = 0
    for g in planned:
        items = []
        for it in g.items:
            ck = item_kind_key(it)
            done = bool(local_completed.get(ck)) or wearable_quest_hit(
                it,
                cardio_hit=cardio_hit,
                sleep_hit=sleep_hit,
                train_hit=train_hit,
                hydration_hit=hydration_hit,
            )
            items.append(
                {
                    "slug": it.slug,
                    "title": it.title,
                    "completed": done,
                    "task_id": None,
                    "list_id": None,
                    "group": g.group,
                    "meal_label": it.meal_label or None,
                    "local": True,
                    **_quest_item_fields(it),
                }
            )
        done_n = sum(1 for x in items if x["completed"])
        summary_done += done_n
        if g.group == "training":
            group_completed = bool(local_completed.get("training|group"))
        else:
            group_completed = bool(items) and done_n == len(items)
        groups_out.append(
            {
                "group": g.group,
                "title": g.title,
                "emoji": g.emoji,
                "task_id": None,
                "list_id": None,
                "completed": group_completed,
                "done": done_n,
                "total": len(items),
                "items": items,
                "open_items": [x for x in items if not x["completed"]],
            }
        )
    total = sum(g["total"] for g in groups_out)
    return {
        "ok": error is None,
        "source": source,
        "quest_gt_sync": quest_gt_sync_enabled(),
        "list_title": DEFAULT_LIST_TITLE,
        "list_id": None,
        "day": day,
        "groups": groups_out,
        "summary": {"done": summary_done, "total": total},
        "error": error,
        "meal_regen": meal_regen
        or meal_regen_payload(
            fingerprint=board_food_logs_fingerprint({"date": day}, day=day),
            silent=True,
        ),
        "protein_remaining": protein_remaining or protein_remaining_payload(),
    }


def _meal_slots_from_plan(
    planned: List[PlannedGroup],
    ids: Dict[str, str],
    completed_by_ck: Dict[str, bool],
    day: str,
) -> list:
    """One reminder per meal bucket that has eat_at. No invented times."""
    from .meal_calendar import MealSlotReminder, calendar_event_title

    buckets: Dict[str, dict] = {}
    order: List[str] = []
    for g in planned:
        if g.group != "nutrition":
            continue
        for it in g.items:
            eat = str(it.eat_at or "").strip()
            slot = str(it.meal_slot or "").strip()
            if not eat or not slot:
                continue
            if slot not in buckets:
                buckets[slot] = {
                    "slot": slot,
                    "title": calendar_event_title(
                        it.cal_label, it.item_name, it.portion_g
                    ),
                    "eat_at": eat,
                    "task_ids": [],
                    "completed": [],
                }
                order.append(slot)
            ck = cache_key(g.group, it.slug)
            tid = str(ids.get(ck) or "").strip()
            if tid:
                buckets[slot]["task_ids"].append(tid)
            buckets[slot]["completed"].append(bool(completed_by_ck.get(ck)))
    slots = []
    for i, key in enumerate(order):
        raw = buckets[key]
        next_eat = ""
        if i + 1 < len(order):
            next_eat = str(buckets[order[i + 1]].get("eat_at") or "")
        done_flags = raw["completed"]
        slots.append(
            MealSlotReminder(
                day=day,
                slot=raw["slot"],
                title=str(raw["title"] or "")[:200],
                eat_at=str(raw["eat_at"] or ""),
                task_ids=list(raw["task_ids"]),
                all_completed=bool(done_flags) and all(done_flags),
                next_eat_at=next_eat,
            )
        )
    return slots


def _sync_meal_calendar(
    planned: List[PlannedGroup],
    ids: Dict[str, str],
    completed_by_ck: Dict[str, bool],
    day: str,
) -> dict:
    """Best-effort Calendar upsert beside GT publish. Never fails the checklist."""
    try:
        from .meal_calendar import sync_meal_reminders

        slots = _meal_slots_from_plan(planned, ids, completed_by_ck, day)
        return sync_meal_reminders(slots, day=day)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "skipped": True,
            "error": str(exc),
            "error_code": "calendar_error",
            "upserted": 0,
            "deleted": 0,
        }


def _sync_gym_calendar(
    today_board: Optional[dict], day: str, user_id: Optional[str] = None
) -> dict:
    """Best-effort gym event upsert beside plan publish. Never fails the checklist."""
    try:
        from .gym_calendar import sync_gym_from_workout

        workout = dict((today_board or {}).get("workout") or {})
        return sync_gym_from_workout(
            workout, day=day, role="coach", user_id=user_id
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "skipped": True,
            "error": str(exc),
            "error_code": "calendar_error",
            "upserted": 0,
            "deleted": 0,
        }


def _sleep_battery_from_board(today_board: Optional[dict]) -> Optional[dict]:
    board = today_board if isinstance(today_board, dict) else {}
    bat = board.get("sleep_battery")
    if isinstance(bat, dict):
        return bat
    rec = board.get("recovery") if isinstance(board.get("recovery"), dict) else {}
    nested = rec.get("sleep_battery") if isinstance(rec, dict) else None
    return nested if isinstance(nested, dict) else None


def _sync_sleep_block_calendar(today_board: Optional[dict]) -> dict:
    """Best-effort 9h sleep-block upsert from sleep battery empty_at (#672)."""
    try:
        from .sleep_block_calendar import sync_sleep_block_from_battery

        return sync_sleep_block_from_battery(_sleep_battery_from_board(today_board))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "skipped": True,
            "error": str(exc),
            "error_code": "calendar_error",
            "upserted": 0,
            "deleted": 0,
        }


def apply_gym_quest_time_label(payload: dict, label: str) -> dict:
    """Stamp ``meal_label`` on training quest cards so Today reuses the nutrition clock header.

    Empty label is a silent skip (rest day / no tagged gym event). Display-only —
    does not change complete / GT identity.
    """
    text = str(label or "").strip()
    if not text or not isinstance(payload, dict):
        return payload
    for group in payload.get("groups") or []:
        if str(group.get("group") or "") != "training":
            continue
        for key in ("items", "open_items"):
            for item in group.get(key) or []:
                if not isinstance(item, dict):
                    continue
                item["meal_label"] = text
    return payload


def _stamp_gym_quest_time(payload: dict, day: str) -> dict:
    try:
        from .gym_calendar import gym_quest_label_for_day

        label = gym_quest_label_for_day(day)
    except Exception:  # noqa: BLE001 — quests still render without a clock
        return payload
    return apply_gym_quest_time_label(payload, label)


def _with_gym_calendar(
    payload: dict,
    today_board: Optional[dict],
    day: str,
    user_id: Optional[str] = None,
) -> dict:
    out = dict(payload)
    out["gym_calendar"] = _sync_gym_calendar(today_board, day, user_id=user_id)
    out["sleep_block_calendar"] = _sync_sleep_block_calendar(today_board)
    return _stamp_gym_quest_time(out, day)


def _training_rollup_blocked(
    list_id: str,
    parent_id: Optional[str],
    group: Optional[str],
    slug: Optional[str],
) -> bool:
    """Child checks never complete the Training parent (#999)."""
    g = str(group or "").strip().lower()
    s = str(slug or "").strip().lower()
    if g == "training":
        return True
    if s == TRAIN_SESSION_SLUG or s.startswith("ex-"):
        return True
    if not parent_id:
        return False
    parent = _get_task_safe(list_id, parent_id)
    if not parent:
        return False
    kind = kind_from_notes(parent.get("notes") or "") or ""
    return kind == "training|group"


def _clear_training_parent_flags(day: str) -> None:
    """Drop sticky parent flags so an uncheck can reopen the workout."""
    day = str(day or "")[:10]
    if not _is_day_key(day):
        return
    cache = _load_cache()
    raw = cache.get(day) if isinstance(cache.get(day), dict) else None
    if not isinstance(raw, dict):
        return
    local = dict(raw.get("local_completed") or {})
    changed = False
    for key in ("training|group", TRAIN_SESSION_CACHE_KEY):
        if local.get(key):
            local[key] = False
            changed = True
    if not changed:
        return
    day_cache = dict(raw)
    day_cache["local_completed"] = local
    cache[day] = day_cache
    _save_cache(cache)


def _complete_local_leaf(
    *,
    group: Optional[str] = None,
    slug: Optional[str] = None,
    date: Optional[str] = None,
    title: Optional[str] = None,
    completed: bool = True,
) -> dict:
    """Mark a GT-less FitDash-owned quest complete in local daily-tasks cache."""
    g = str(group or "").strip()
    s = str(slug or "").strip()
    if not g or not s or not skip_gt_seed(g):
        return {"ok": False, "error": "missing list_id or task_id"}
    day = str(date or local_today_iso())[:10]
    cache = _load_cache()
    day_cache = cache.get(day) if isinstance(cache.get(day), dict) else {}
    local_completed = dict(day_cache.get("local_completed") or {})
    ck = item_kind_key(PlannedItem(group=g, slug=s, title=str(title or "")))
    local_completed[ck] = bool(completed)
    if g == "training" and not completed:
        local_completed["training|group"] = False
        local_completed[TRAIN_SESSION_CACHE_KEY] = False
    day_cache = dict(day_cache)
    day_cache["local_completed"] = local_completed
    cache[day] = day_cache
    _save_cache(cache)
    return {
        "ok": True,
        "local": True,
        "group": g,
        "slug": s,
        "day": day,
        "completed": bool(completed),
        "task": None,
        "parent_id": None,
        "calendar": None,
    }


def complete_leaf(
    list_id: str,
    task_id: str,
    *,
    completed: bool = True,
    parent_id: Optional[str] = None,
    sibling_all_done: Optional[bool] = None,
    group: Optional[str] = None,
    slug: Optional[str] = None,
    date: Optional[str] = None,
    title: Optional[str] = None,
) -> dict:
    # Flag off: stale task ids from an old GT payload must not hit Google Tasks.
    if not quest_gt_sync_enabled() or not list_id or not task_id:
        return _complete_local_leaf(
            group=group,
            slug=slug,
            date=date,
            title=title,
            completed=completed,
        )
    try:
        result = gtb.complete_task(list_id, task_id, completed=completed)
        if not result.get("ok"):
            return result
        training_blocked = _training_rollup_blocked(
            list_id, parent_id, group, slug
        )
        if parent_id and sibling_all_done is not None:
            # Client sibling_all_done is a hint. Complete the parent only
            # when every GT child is actually done (#934). Training never
            # rolls up (#999). Uncheck still clears the parent.
            if sibling_all_done and not training_blocked:
                verified = _parent_children_all_complete(
                    list_id,
                    parent_id,
                    just_completed_id=task_id if completed else "",
                )
                if verified:
                    gtb.complete_task(list_id, parent_id, completed=True)
            elif not sibling_all_done:
                gtb.complete_task(list_id, parent_id, completed=False)
        if training_blocked and not completed:
            flag_day = str(date or "")[:10]
            if not flag_day:
                flag_day = quest_mark_day(
                    str((result.get("task") or {}).get("notes") or "")
                ) or ""
            if flag_day:
                _clear_training_parent_flags(flag_day)
        calendar = None
        if completed:
            task = result.get("task") or {}
            notes = str(task.get("notes") or "")
            if not notes:
                fetched = _get_task_safe(list_id, task_id)
                notes = str((fetched or {}).get("notes") or "")
            try:
                from .meal_calendar import cancel_reminder_for_task

                calendar = cancel_reminder_for_task(
                    task_id, day=quest_mark_day(notes), notes=notes
                )
            except Exception as exc:  # noqa: BLE001
                calendar = {
                    "ok": False,
                    "skipped": True,
                    "error": str(exc),
                    "deleted": 0,
                }
        return {
            "ok": True,
            "task": result.get("task"),
            "parent_id": parent_id,
            "calendar": calendar,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
