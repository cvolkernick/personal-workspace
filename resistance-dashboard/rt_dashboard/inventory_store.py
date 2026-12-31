"""Named pantry SoT: Turso when live, else fitness/nutrition/inventory.json.

Preferred SoT is Turso. File is the empty-start seed and the honest fallback
when Turso is dark — never silent mix, never invent ingredients or macros.
Public FitDash and Pi share this read/write contract.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Tuple

from .nutrition_planner import INVENTORY_PATH, load_json_file

ENSURE_INVENTORY_SQL = """
CREATE TABLE IF NOT EXISTS nutrition_inventory (
  user_id TEXT PRIMARY KEY,
  payload TEXT NOT NULL,
  updated_at TEXT NOT NULL
)
"""

INVENTORY_ROW_DEFAULT = "default"
SOT_TURSO = "turso"
SOT_FILE = INVENTORY_PATH
FALLBACK_TURSO_DARK = "turso_dark"
NAMED_INVENTORY_SOTS = (SOT_TURSO, SOT_FILE)

# #581: pantry row is one sandwich; logged serving is a sold 2-pack.
UNCRUSTABLE_NAMES = frozenset({"honey uncrustable"})
UNCRUSTABLE_IDS = frozenset({"honey-uncrustable", "honey_uncrustable"})
UNCRUSTABLE_2PACK_LABEL = "2-pack (2 sandwiches)"
_UNCRUSTABLE_SKIP_KEYS = frozenset(
    {
        "id",
        "name",
        "category",
        "serving_label",
        "notes",
        "stock",
        "in_stock",
        "qty",
        "quantity",
        "count",
        "servings",
        "venue",
        "updated_at",
    }
)
_UNCRUSTABLE_DOUBLE_KEYS = frozenset({"calories", "serving_g"})
_UNCRUSTABLE_DOUBLE_SUFFIXES = ("_g", "_mg", "_mcg", "_iu")

# #912: the 93g Kirkland stir-fry cup is 35 kcal and 2g protein (label).
# The live row kept 35 kcal / 93g and stored protein_g as 20.
KIRKLAND_STIRFRY_ID = "kirkland-stir-fry-vegetable-blend"
KIRKLAND_LABEL_CALORIES = 35.0
KIRKLAND_LABEL_SERVING_G = 93.0
KIRKLAND_LABEL_PROTEIN_G = 2.0
KIRKLAND_MISKEYED_PROTEIN_G = 20.0


def canonicalize_inventory_source(source: str) -> str:
    """Named SoT only: turso vs fitness/nutrition/inventory.json. Never unset."""
    raw = (source or "").strip()
    if raw == SOT_TURSO or raw.startswith("turso"):
        return SOT_TURSO
    return SOT_FILE


def inventory_source_fields(source: str) -> dict:
    """API/config pantry SoT. File reads are labeled turso_dark, never mixed."""
    active = canonicalize_inventory_source(source)
    return {
        "inventory": active,
        "inventory_sot": active,
        "inventory_fallback": None if active == SOT_TURSO else FALLBACK_TURSO_DARK,
    }


def _workspace_file_candidates(rel: str) -> list:
    """Repo-root SoT first, then the Vercel-bundled copy under resistance-dashboard/."""
    here = Path(__file__).resolve()
    rel_path = Path(rel)
    ordered = []
    if len(here.parents) >= 3:
        ordered.append(here.parents[2] / rel_path)
    if len(here.parents) >= 2:
        ordered.append(here.parents[1] / rel_path)
    cwd = Path.cwd().resolve()
    ordered.append(cwd / rel_path)
    for parent in cwd.parents:
        ordered.append(parent / rel_path)
    seen = set()
    out = []
    for cand in ordered:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def _inventory_file_candidates() -> list:
    return _workspace_file_candidates(INVENTORY_PATH)


def _as_inventory(raw: Any) -> dict:
    """Keep file/Turso ingredients as stored. Do not invent items or macros."""
    if not isinstance(raw, dict):
        return {"ingredients": []}
    ings = raw.get("ingredients")
    if not isinstance(ings, list):
        ings = []
    kept = [i for i in ings if isinstance(i, dict) and str(i.get("name") or "").strip()]
    out = {k: v for k, v in raw.items() if k != "ingredients"}
    out["ingredients"] = kept
    return out


def _is_honey_uncrustable(ing: dict) -> bool:
    name = " ".join(str(ing.get("name") or "").lower().split())
    iid = str(ing.get("id") or "").strip().lower()
    return name in UNCRUSTABLE_NAMES or iid in UNCRUSTABLE_IDS


def _double_uncrustable_field(key: str, value: Any) -> Any:
    k = str(key or "").strip().lower()
    if k in _UNCRUSTABLE_SKIP_KEYS:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if k in _UNCRUSTABLE_DOUBLE_KEYS or k.endswith(_UNCRUSTABLE_DOUBLE_SUFFIXES):
        return value * 2
    return None


def apply_honey_uncrustable_2pack(inventory: dict) -> Tuple[dict, bool]:
    """Double honey uncrustable nutrients to a 2-pack serving. Idempotent.

    Only that row. Stock qty / identity fields stay. Already-2-pack (label
    contains ``2-pack``) is a no-op. Does not invent the item if missing.
    """
    inv = _as_inventory(deepcopy(inventory) if inventory else {"ingredients": []})
    changed = False
    for ing in inv.get("ingredients") or []:
        if not _is_honey_uncrustable(ing):
            continue
        label = str(ing.get("serving_label") or "").lower()
        if "2-pack" in label:
            continue
        for key, value in list(ing.items()):
            doubled = _double_uncrustable_field(key, value)
            if doubled is not None:
                ing[key] = doubled
        ing["serving_label"] = UNCRUSTABLE_2PACK_LABEL
        changed = True
    return inv, changed


def _heal_honey_uncrustable_2pack(user_id: str, inventory: dict) -> dict:
    """Persist #581 2-pack once on a live Turso row. Fail open to the stored row."""
    patched, changed = apply_honey_uncrustable_2pack(inventory)
    if not changed:
        return inventory
    try:
        _turso_put_inventory(user_id, patched)
        readback = _turso_get_inventory(user_id)
    except Exception:
        return inventory
    if _turso_row_empty(readback):
        return inventory
    return _as_inventory(readback)


def _is_kirkland_stirfry(ing: dict) -> bool:
    iid = str(ing.get("id") or "").strip().lower()
    if iid == KIRKLAND_STIRFRY_ID:
        return True
    name = " ".join(str(ing.get("name") or "").lower().split())
    return "kirkland" in name and "stir" in name and "vegetable" in name


def _near(value: Any, target: float, tol: float = 0.51) -> bool:
    try:
        return abs(float(value) - target) <= tol
    except (TypeError, ValueError):
        return False


def apply_kirkland_stirfry_label(inventory: dict) -> Tuple[dict, bool]:
    """Correct protein_g 20 → 2 on the 93g / 35 kcal Kirkland stir-fry cup.

    Idempotent. Does not invent the item, rewrite calories (already the 93g
    label, not the older 30 kcal / 85g line), or touch any other row. A
    different serving or an already-correct 2g protein is left alone.
    """
    inv = _as_inventory(deepcopy(inventory) if inventory else {"ingredients": []})
    changed = False
    for ing in inv.get("ingredients") or []:
        if not _is_kirkland_stirfry(ing):
            continue
        if not (
            _near(ing.get("calories"), KIRKLAND_LABEL_CALORIES)
            and _near(ing.get("serving_g"), KIRKLAND_LABEL_SERVING_G)
            and _near(ing.get("protein_g"), KIRKLAND_MISKEYED_PROTEIN_G)
        ):
            continue
        ing["protein_g"] = KIRKLAND_LABEL_PROTEIN_G
        changed = True
    return inv, changed


def _heal_kirkland_stirfry_label(user_id: str, inventory: dict) -> dict:
    """Persist the #912 label correction once on a live Turso row."""
    patched, changed = apply_kirkland_stirfry_label(inventory)
    if not changed:
        return inventory
    try:
        _turso_put_inventory(user_id, patched)
        readback = _turso_get_inventory(user_id)
    except Exception:
        return inventory
    if _turso_row_empty(readback):
        return inventory
    return _as_inventory(readback)


def load_workspace_inventory() -> Tuple[dict, str]:
    """Read fitness/nutrition/inventory.json (same file Pi uses).

    Vercel Root Directory is resistance-dashboard/, so a byte-identical copy
    ships at resistance-dashboard/fitness/nutrition/inventory.json (includeFiles).
    Source is INVENTORY_PATH when the file is found, else "default".
    Never "unset".
    """
    for path in _inventory_file_candidates():
        if not path.is_file():
            continue
        raw = load_json_file(path, {})
        inv = _as_inventory(raw)
        if not inv.get("ingredients"):
            continue
        return inv, INVENTORY_PATH
    return {"ingredients": []}, "default"


def _inventory_uid(user_id: str = "", *, allow_default: bool = True) -> str:
    """Map a principal onto a Turso row. Agent writes must pass allow_default=False."""
    uid = (user_id or "").strip()
    if uid:
        return uid
    if not allow_default:
        raise ValueError("inventory user_id required")
    return INVENTORY_ROW_DEFAULT


def inventory_principal_uid(user_id: str) -> str:
    """Fail closed: never the shared ``default`` pantry row."""
    return _inventory_uid(user_id, allow_default=False)


def _turso_row_empty(raw: Any) -> bool:
    """Missing/invalid row only. A stored ingredients list (even []) is SoT."""
    if raw is None:
        return True
    if not isinstance(raw, dict):
        return True
    if "ingredients" not in raw:
        return True
    if not isinstance(raw.get("ingredients"), list):
        return True
    return False


def _missing_inventory_table(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    return "no such table" in text and "nutrition_inventory" in text


def _turso_get_inventory(user_id: str, *, ensure: bool = True) -> Optional[dict]:
    from .turso_http import connect, turso_enabled

    if not turso_enabled():
        return None
    uid = _inventory_uid(user_id)
    with connect() as conn:
        if ensure:
            conn.execute(ENSURE_INVENTORY_SQL)
        try:
            row = conn.execute(
                "SELECT payload FROM nutrition_inventory WHERE user_id = ?",
                (uid,),
            ).fetchone()
        except Exception as exc:
            if not ensure and _missing_inventory_table(exc):
                return None
            raise
    if not row:
        return None
    payload = row["payload"] if isinstance(row, dict) else row[0]
    if not payload:
        return None
    try:
        data = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _turso_put_inventory(user_id: str, inventory: dict) -> None:
    from .turso_http import connect, turso_enabled

    if not turso_enabled():
        raise RuntimeError("turso env missing")
    uid = _inventory_uid(user_id)
    inv = _as_inventory(inventory)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    blob = json.dumps(inv, separators=(",", ":"))
    with connect() as conn:
        conn.execute(ENSURE_INVENTORY_SQL)
        conn.execute(
            """
            INSERT INTO nutrition_inventory(user_id, payload, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
              payload = excluded.payload,
              updated_at = excluded.updated_at
            """,
            (uid, blob, now),
        )


def save_preview_inventory(inventory: dict, user_id: str = "") -> dict:
    """Persist Kitchen edits to Turso. Fail honest if the write cannot land."""
    from .turso_http import turso_enabled

    if not turso_enabled():
        raise RuntimeError("turso env missing")
    inv = _as_inventory(inventory)
    _turso_put_inventory(user_id, inv)
    existing = _turso_get_inventory(user_id)
    if _turso_row_empty(existing):
        raise RuntimeError("turso write not visible on readback")
    return _as_inventory(existing)


def load_inventory_readonly(user_id: str = "") -> Tuple[dict, str]:
    """Read the pantry without seeding Turso or persisting nutrient corrections."""
    from .turso_http import turso_enabled

    file_inv, file_src = load_workspace_inventory()
    file_src = canonicalize_inventory_source(file_src)
    if not turso_enabled():
        return file_inv, file_src
    try:
        existing = _turso_get_inventory(user_id, ensure=False)
    except Exception:
        return file_inv, file_src
    if not _turso_row_empty(existing):
        return _as_inventory(existing), SOT_TURSO
    return file_inv, file_src


def load_preview_inventory(user_id: str = "") -> Tuple[dict, str]:
    """Turso pantry if present; seed from bundled file when the row is missing.

    After seed, Turso is SoT. File is the empty-start seed only.
    Source is "turso" or INVENTORY_PATH (never "unset"). Turso-dark reads
    keep the file name — inventory_source_fields labels the fallback.
    """
    from .turso_http import turso_enabled

    file_inv, file_src = load_workspace_inventory()
    file_src = canonicalize_inventory_source(file_src)
    if not turso_enabled():
        return file_inv, file_src
    try:
        existing = _turso_get_inventory(user_id)
    except Exception:
        return file_inv, file_src
    if not _turso_row_empty(existing):
        inv = _as_inventory(existing)
        inv = _heal_honey_uncrustable_2pack(user_id, inv)
        inv = _heal_kirkland_stirfry_label(user_id, inv)
        return inv, SOT_TURSO
    if not file_inv.get("ingredients"):
        return file_inv, file_src
    try:
        _turso_put_inventory(user_id, file_inv)
    except Exception:
        return file_inv, file_src
    return file_inv, SOT_TURSO


def persist_inventory(
    inventory: dict,
    user_id: str = "",
    *,
    file_client=None,
    message: str = "nutrition: pantry write",
) -> dict:
    """Write the named SoT. Turso when live; file only when Turso is dark."""
    from .turso_http import turso_enabled

    inv = _as_inventory(inventory)
    if turso_enabled():
        saved = save_preview_inventory(inv, user_id)
        return {
            "ok": True,
            "source": SOT_TURSO,
            "path": None,
            "verified_on_readback": True,
            "inventory": saved,
        }
    if file_client is None:
        raise RuntimeError("turso env missing")
    from .nutrition_store import write_nutrition_file

    write = dict(
        write_nutrition_file(file_client, SOT_FILE, inv, message=message) or {}
    )
    write["ok"] = not write.get("error")
    write["source"] = SOT_FILE
    write["inventory"] = inv
    return write


def persist_inventory_result(
    inventory: dict,
    user_id: str = "",
    *,
    file_client=None,
    message: str = "nutrition: pantry write",
) -> dict:
    """persist_inventory, with a failure dict instead of a raised error."""
    try:
        write = persist_inventory(
            inventory,
            user_id,
            file_client=file_client,
            message=message,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc) or type(exc).__name__}
    if isinstance(write, dict) and write.get("ok") is True:
        return write
    error = ""
    if isinstance(write, dict):
        error = str(write.get("error") or "")
    return {"ok": False, "error": error or "inventory persist failed"}
