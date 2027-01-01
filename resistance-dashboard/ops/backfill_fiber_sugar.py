#!/usr/bin/env python3
"""Fill missing pantry fiber_g and sugar_g from USDA.

Default is --dry-run: print a per-item diff and write nothing.
Pass --apply to write only the missing fields. A second run is a no-op.
Unknown USDA values stay absent. This script never writes 0 for unknown.
USDA values are per 100 g and are scaled to the item's serving_g.
A weak name match is skipped and listed as no confident match.

Do not run this against the Pi until a Turso backup exists.

  python3 resistance-dashboard/ops/backfill_fiber_sugar.py --user-id USER
  python3 resistance-dashboard/ops/backfill_fiber_sugar.py --user-id USER --apply
"""

from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard.recipe_import import (  # noqa: E402
    fiber_sugar_usda_match,
    usda_lookup_name,
)


def _present(row: dict, key: str) -> bool:
    if not isinstance(row, dict) or key not in row:
        return False
    if row.get(key) is None or row.get(key) == "":
        return False
    try:
        float(row.get(key))
    except (TypeError, ValueError):
        return False
    return True


def _missing(row: dict, key: str) -> bool:
    return not _present(row, key)


def plan_backfill(
    inventory: dict,
    *,
    usda_search: Optional[Callable] = None,
    api_key: str = "",
) -> Tuple[dict, List[dict]]:
    """Return (updated inventory, per-item diffs). Does not write."""
    updated = copy.deepcopy(inventory) if isinstance(inventory, dict) else {"ingredients": []}
    diffs: List[dict] = []
    for row in updated.get("ingredients") or []:
        if not isinstance(row, dict):
            continue
        need = [key for key in ("fiber_g", "sugar_g") if _missing(row, key)]
        if not need:
            continue
        name = str(row.get("name") or row.get("id") or "").strip()
        lookup_name = usda_lookup_name(name, row)
        match = fiber_sugar_usda_match(
            lookup_name,
            row.get("serving_g"),
            usda_search=usda_search,
            api_key=api_key,
        )
        changes = {}
        for key in need:
            new = match["scaled"].get(key)
            if new is None:
                changes[key] = {"from": None, "to": None}
                continue
            row[key] = new
            changes[key] = {"from": None, "to": new}
        diffs.append(
            {
                "id": row.get("id"),
                "name": name,
                "serving_g": match.get("serving_g"),
                "description": match.get("description"),
                "data_type": match.get("data_type"),
                "fdc_id": match.get("fdc_id"),
                "per_100": match.get("per_100") or {},
                "scaled": match.get("scaled") or {},
                "reason": match.get("reason") or "",
                "changes": changes,
            }
        )
    return updated, diffs


def _fmt_num(value) -> str:
    return "unknown" if value is None else str(value)


def format_diff(diffs: List[dict]) -> str:
    lines = []
    for item in diffs:
        head = f"{item.get('id') or '?'} {item.get('name') or ''}"
        reason = item.get("reason") or ""
        if reason:
            lines.append(f"{head}: {reason}")
            continue
        per_100 = item.get("per_100") or {}
        scaled = item.get("scaled") or {}
        lines.append(
            f"{head}: matched {item.get('description')!s} "
            f"{item.get('data_type') or '?'} fdcId {item.get('fdc_id')}; "
            f"serving_g {item.get('serving_g')}; "
            f"per 100g fiber_g {_fmt_num(per_100.get('fiber_g'))} "
            f"sugar_g {_fmt_num(per_100.get('sugar_g'))}; "
            f"scaled fiber_g {_fmt_num(scaled.get('fiber_g'))} "
            f"sugar_g {_fmt_num(scaled.get('sugar_g'))}"
        )
        bits = []
        for key, change in (item.get("changes") or {}).items():
            dest = "unknown" if change.get("to") is None else change.get("to")
            bits.append(f"{key}: {change.get('from')} -> {dest}")
        if bits:
            lines.append("  " + "; ".join(bits))
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    apply = bool(args.apply)

    from rt_dashboard.inventory_store import _turso_get_inventory, persist_inventory
    from rt_dashboard.recipe_import import usda_api_key

    if not usda_api_key():
        print("USDA_FDC_API_KEY or FDC_API_KEY is required", file=sys.stderr)
        return 2
    inventory = _turso_get_inventory(args.user_id, ensure=False)
    if not isinstance(inventory, dict):
        print("nutrition_inventory payload missing", file=sys.stderr)
        return 2
    updated, diffs = plan_backfill(inventory)
    print(format_diff(diffs) or "no missing fiber_g or sugar_g")
    writable = any(
        change.get("to") is not None
        for item in diffs
        for change in (item.get("changes") or {}).values()
    )
    if not apply:
        print("dry-run: no write")
        return 0
    if not writable:
        print("apply: nothing to write")
        return 0
    persist_inventory(updated, args.user_id, message="nutrition: backfill fiber and sugar")
    print("apply: wrote missing fiber_g and sugar_g")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
