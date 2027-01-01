"""Named dishes in Turso. Macros computed from inventory — never stored.

A recipe is ingredients transformed by a method into one dish. Yield is
servings of that finished dish. Loose pantry items eaten as themselves
are not recipes — they stay on the meal-plan quick-add path.

Turso is SoT. A user or coach saves a dish with preparation steps. The
nourish library seeds missing ids only — file JSON never overwrites a
Turso row. A coach-composed recipe gets steps at creation from the
ingredient set already on the draft — names and quantities only,
nothing added or resized.

Servings: yield_servings is the batch size of the finished dish.
Ingredient grams_batch are totals for that yield. Per-serving =
grams_batch / yield. Logging multiplies by N servings (fractional OK).

Drift:
- Ingredient **edit** (macros/name): recipes recompute on read. No stored macros.
- Ingredient **delete**: block (409) only while a dish (preparation steps
  present) references it. Instruction-less groupings are not dishes — a
  read deletes them and they never block removal.
  ``force=True`` marks those dishes stale and drops the id from inventory;
  dish lines stay (stale) so nothing silently vanishes.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .timeutil import local_today_iso

SOT_TURSO = "turso"
FALLBACK_TURSO_DARK = "turso_dark"
SOURCES = ("coach", "user", "nourish")
MACRO_KEYS = ("calories", "protein_g", "carbs_g", "fat_g")
MICRO_KEYS = ("fiber_g", "sugar_g", "sodium_mg")

ENSURE_RECIPES_SQL = """
CREATE TABLE IF NOT EXISTS nutrition_recipes (
  user_id TEXT NOT NULL,
  id TEXT NOT NULL,
  payload TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, id)
)
"""

ENSURE_RECIPE_LOGS_SQL = """
CREATE TABLE IF NOT EXISTS nutrition_recipe_logs (
  user_id TEXT NOT NULL,
  local_today TEXT NOT NULL,
  id TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, local_today, id)
)
"""


class IngredientInUseError(ValueError):
    """Delete blocked because recipes still point at this ingredient."""

    def __init__(self, ingredient_id: str, recipes: Sequence[dict]):
        names = [
            str(r.get("name") or r.get("id") or "").strip()
            for r in recipes
            if isinstance(r, dict)
        ]
        names = [n for n in names if n]
        detail = ", ".join(names[:6]) if names else str(ingredient_id)
        super().__init__(f"ingredient in use by recipes: {detail}")
        self.ingredient_id = str(ingredient_id or "").strip()
        self.recipes = [r for r in recipes if isinstance(r, dict)]
        self.error_code = "ingredient_in_use"


class RecipeNotADishError(ValueError):
    """Save rejected: no preparation method, so it is a grouping not a dish."""

    def __init__(
        self,
        message: str = "recipe requires preparation steps — a dish, not a grouping",
    ):
        super().__init__(message)
        self.error_code = "recipe_not_a_dish"


def _instruction_steps(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    return [str(s).strip() for s in raw if str(s).strip()]


def is_dish(recipe: Optional[dict]) -> bool:
    """True when preparation combines ingredients into one finished dish."""
    if not isinstance(recipe, dict):
        return False
    return bool(_instruction_steps(recipe.get("instructions")))


def dish_yield_label(recipe: Optional[dict]) -> str:
    rec = recipe if isinstance(recipe, dict) else {}
    yld = _as_float(rec.get("yield_servings"), 1.0)
    if yld <= 0:
        yld = 1.0
    name = str(rec.get("name") or "this dish").strip() or "this dish"
    unit = "serving" if yld == 1 else "servings"
    return f"Makes {yld:g} {unit} of {name}"


def servings_of_dish_label(servings: float, name: str) -> str:
    n = _as_float(servings, 0.0)
    dish = str(name or "this dish").strip() or "this dish"
    unit = "serving" if n == 1 else "servings"
    return f"{n:g} {unit} of {dish}"


def require_dish(recipe: dict) -> None:
    if not is_dish(recipe):
        raise RecipeNotADishError()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _as_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if n != n:  # NaN
        return default
    return n


def _inventory_by_id(inventory: Optional[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    ings = (inventory or {}).get("ingredients") if isinstance(inventory, dict) else None
    if not isinstance(ings, list):
        return out
    for ing in ings:
        if not isinstance(ing, dict):
            continue
        iid = str(ing.get("id") or "").strip()
        if iid:
            out[iid] = ing
    return out


def _ingredient_serving_g(ing: dict) -> Optional[float]:
    raw = ing.get("serving_g")
    if raw is None or raw == "":
        return None
    n = _as_float(raw, 0.0)
    return n if n > 0 else None


def fingerprint_ingredients(
    ingredients: Sequence[dict], yield_servings: float
) -> str:
    rows = []
    for line in ingredients or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or "").strip()
        if not iid:
            continue
        grams = _as_float(line.get("grams_batch"), 0.0)
        servings = _as_float(line.get("servings_batch"), 0.0)
        grams_key = round(grams / 5.0) * 5.0 if grams > 0 else 0.0
        rows.append((iid, grams_key, round(servings, 2)))
    rows.sort()
    return json.dumps(
        {"y": round(_as_float(yield_servings, 1.0), 2), "i": rows},
        separators=(",", ":"),
    )


def name_from_items(items: Sequence[dict]) -> str:
    names = [
        str(it.get("name") or "").strip()
        for it in items or []
        if isinstance(it, dict) and str(it.get("name") or "").strip()
    ]
    if not names:
        return "Untitled recipe"
    if len(names) == 1:
        return names[0][:80]
    if len(names) == 2:
        return f"{names[0]} + {names[1]}"[:80]
    extra = len(names) - 2
    return f"{names[0]}, {names[1]} + {extra} more"[:80]


def compose_from_meal_items(
    items: Sequence[dict],
    *,
    yield_servings: float = 1.0,
    name: str = "",
    source: str = "coach",
    instructions: Optional[Sequence[str]] = None,
) -> dict:
    """Draft a recipe dict from planner meal lines. Does not invent grams.

    A draft without ``instructions`` is a grouping, not a dish — callers
    must not persist it. Fingerprint matching against saved dishes is OK.
    """
    lines: List[dict] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        iid = str(it.get("id") or it.get("ingredient_id") or "").strip()
        if not iid:
            continue
        grams = _as_float(it.get("portion_g") or it.get("grams_batch"), 0.0)
        servings = _as_float(it.get("servings") or it.get("servings_batch"), 0.0)
        row: Dict[str, Any] = {"ingredient_id": iid}
        if grams > 0:
            row["grams_batch"] = grams
        elif servings > 0:
            row["servings_batch"] = servings
        else:
            continue
        lines.append(row)
    yld = _as_float(yield_servings, 1.0)
    if yld <= 0:
        yld = 1.0
    steps = [
        str(s).strip()
        for s in (instructions or [])
        if str(s).strip()
    ]
    src = str(source or "coach").strip().lower()
    if src not in SOURCES:
        src = "coach"
    title = str(name or "").strip() or name_from_items(items)
    now = _iso_now()
    return {
        "id": "",
        "name": title[:80],
        "yield_servings": yld,
        "ingredients": lines,
        "instructions": steps,
        "source": src,
        "fingerprint": fingerprint_ingredients(lines, yld),
        "created_at": now,
        "updated_at": now,
        "stale": False,
        "stale_ingredient_ids": [],
        "instructions_stale": False,
    }


def _qty_token(grams: float, servings: float) -> str:
    if grams > 0:
        return f"{grams:g}g"
    if servings > 0:
        return f"{servings:g} servings"
    return ""


def _join_phrases(parts: Sequence[str]) -> str:
    items = [p for p in parts if p]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _named_lines(
    lines: Sequence[dict],
    items: Optional[Sequence[dict]] = None,
    inventory: Optional[dict] = None,
) -> List[dict]:
    by_item: Dict[str, dict] = {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        iid = str(it.get("id") or it.get("ingredient_id") or "").strip()
        if iid:
            by_item[iid] = it
    by_inv = _inventory_by_id(inventory)
    named: List[dict] = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or "").strip()
        if not iid:
            continue
        src = by_item.get(iid) or {}
        ing = by_inv.get(iid) or {}
        name = str(src.get("name") or ing.get("name") or line.get("name") or iid).strip() or iid
        named.append({**line, "ingredient_id": iid, "name": name})
    return named


def _method_verb(title: str) -> str:
    text = str(title or "").lower()
    if any(key in text for key in ("smoothie", "shake", "blend")):
        return "blend"
    if any(key in text for key in ("soup", "stew", "chili", "broth")):
        return "simmer"
    if any(key in text for key in ("stir-fry", "stir fry", "skillet", "saute", "sauté")):
        return "skillet"
    if any(key in text for key in ("oat", "overnight")):
        return "rest"
    if "salad" in text:
        return "toss"
    return "cook"


def _doneness_clause(names: Sequence[str]) -> str:
    """Food-safety temps for ingredients already on the recipe. No new foods."""
    notes: List[str] = []
    for name in names:
        low = name.lower()
        if any(word in low for word in ("chicken", "turkey", "poultry")):
            notes.append(f"Cook {name} to 165F")
        elif "ground" in low and any(word in low for word in ("beef", "pork")):
            notes.append(f"Cook {name} to 160F")
        elif any(word in low for word in ("salmon", "shrimp", "tuna", "cod", "fish")):
            notes.append(f"Cook {name} to 145F")
    if not notes:
        return ""
    unique: List[str] = []
    for note in notes:
        if note not in unique:
            unique.append(note)
    return " " + ". ".join(unique) + "."


def coach_preparation_steps(name: str, lines: Sequence[dict]) -> List[str]:
    """Ordered prep, cook, and portion steps.

    Every step names only ingredients and quantities already on ``lines``.
    The dish title picks a verb. It is not copied in, so a title cannot
    smuggle in a food the batch does not have.
    """
    measured: List[str] = []
    names: List[str] = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        label = str(line.get("name") or line.get("ingredient_id") or "").strip()
        grams = _as_float(line.get("grams_batch"), 0.0)
        servings = _as_float(line.get("servings_batch"), 0.0)
        token = _qty_token(grams, servings)
        if not label or not token:
            continue
        names.append(label)
        measured.append(f"{token} {label}")
    if not measured:
        return []
    listed = _join_phrases(measured)
    verb = _method_verb(name)
    done = _doneness_clause(names)
    if verb == "blend":
        cook = f"Blend {listed} until smooth.{done}"
    elif verb == "simmer":
        cook = f"Simmer {listed} until they are one dish.{done}"
    elif verb == "skillet":
        cook = f"Cook {listed} in a pan until they are one dish.{done}"
    elif verb == "rest":
        cook = f"Combine {listed} and rest until they are one dish.{done}"
    elif verb == "toss":
        cook = f"Toss {listed} together until they are one dish.{done}"
    else:
        cook = f"Cook {listed} together until they are one dish.{done}"
    return [
        f"Measure {listed}.",
        cook,
        f"Portion the finished dish. The batch was {listed}.",
    ]


def _qty_mentioned(blob: str, token: str) -> bool:
    if not token:
        return False
    return re.search(rf"(?<![\d.]){re.escape(token.lower())}", blob) is not None


def steps_cover_lines(steps: Sequence[str], lines: Sequence[dict]) -> bool:
    """True when every line's name and quantity appear in the steps."""
    named = [line for line in lines or [] if isinstance(line, dict)]
    if not named:
        return False
    blob = "\n".join(str(step) for step in steps or []).lower()
    if not blob.strip():
        return False
    for line in named:
        name = str(line.get("name") or line.get("ingredient_id") or "").strip().lower()
        token = _qty_token(
            _as_float(line.get("grams_batch"), 0.0),
            _as_float(line.get("servings_batch"), 0.0),
        ).lower()
        if not name or not token or name not in blob or not _qty_mentioned(blob, token):
            return False
    return True


def _ingredient_signature(lines: Sequence[dict]) -> tuple:
    rows = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or "").strip()
        if not iid:
            continue
        rows.append(
            (
                iid,
                round(_as_float(line.get("grams_batch"), 0.0), 4),
                round(_as_float(line.get("servings_batch"), 0.0), 4),
            )
        )
    return tuple(sorted(rows))


def create_dish_from_items(
    items: Sequence[dict],
    *,
    yield_servings: float = 1.0,
    name: str = "",
    source: str = "coach",
    inventory: Optional[dict] = None,
    instructions: Optional[Sequence[str]] = None,
) -> dict:
    """Create a recipe draft from an ingredient set.

    Coach creation with no method gets preparation steps from the real
    lines. A draft that still has no steps is a grouping: do not present
    or save it. Explicit steps are kept (manual entry). Ingredient grams
    and servings are the compose result — this does not resize them.
    """
    draft = compose_from_meal_items(
        items,
        yield_servings=yield_servings,
        name=name,
        source=source,
        instructions=None,
    )
    named = _named_lines(draft.get("ingredients") or [], items, inventory)
    explicit = _instruction_steps(instructions) if instructions is not None else []
    if explicit:
        draft["instructions"] = explicit
        draft["instructions_stale"] = False
    else:
        draft["instructions"] = coach_preparation_steps(draft.get("name") or "", named)
        draft["instructions_stale"] = False
    return draft


def present_recipe(recipe: Optional[dict]) -> Optional[dict]:
    """A grouping is not a recipe. Stale steps are not the current method."""
    if not is_dish(recipe):
        return None
    out = dict(recipe or {})
    if out.get("instructions_stale"):
        out["stale_instructions"] = list(out.get("instructions") or [])
        out["instructions"] = []
    return out


def _reject_bad_recipe_lines(lines: Sequence[dict]) -> None:
    """Whole eggs and egg whites travel together. Jar salsa is not an ingredient."""
    from .nutrition_planner import egg_role

    roles = set()
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or "").strip()
        name = str(line.get("name") or "")
        role = egg_role({"id": iid, "name": name})
        if role:
            roles.add(role)
        token = iid.lower()
        if token in {"pico-de-gallo", "rotel"} or "pico" in token or token == "rotel":
            continue
        blob = f"{token} {name.lower()}"
        if "salsa" in blob:
            raise ValueError("salsa ingredients must be pico-de-gallo or rotel")
    if len(roles) == 1:
        raise ValueError("whole eggs and egg whites must be in the same recipe")


def normalize_recipe(raw: dict, *, existing: Optional[dict] = None) -> dict:
    base = dict(existing) if isinstance(existing, dict) else {}
    data = dict(raw) if isinstance(raw, dict) else {}
    rid = str(data.get("id") or base.get("id") or "").strip() or _new_id()
    name = str(data.get("name") or base.get("name") or "").strip() or "Untitled recipe"
    yld = _as_float(data.get("yield_servings"), _as_float(base.get("yield_servings"), 1.0))
    if yld <= 0:
        yld = 1.0
    src = str(data.get("source") or base.get("source") or "user").strip().lower()
    if src not in SOURCES:
        src = "user"
    raw_ings = data.get("ingredients")
    if not isinstance(raw_ings, list):
        raw_ings = base.get("ingredients") if isinstance(base.get("ingredients"), list) else []
    lines: List[dict] = []
    for line in raw_ings:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or line.get("id") or "").strip()
        if not iid:
            continue
        grams = _as_float(line.get("grams_batch"), 0.0)
        if grams <= 0:
            grams = _as_float(line.get("grams"), 0.0)
        servings = _as_float(line.get("servings_batch"), 0.0)
        row: Dict[str, Any] = {"ingredient_id": iid}
        if grams > 0:
            row["grams_batch"] = grams
        if servings > 0:
            row["servings_batch"] = servings
        if "grams_batch" not in row and "servings_batch" not in row:
            continue
        if line.get("role"):
            row["role"] = str(line.get("role")).strip()
        if line.get("name"):
            row["name"] = str(line.get("name")).strip()
        if line.get("match"):
            row["match"] = str(line.get("match")).strip()
        for micro in ("fiber_g", "sugar_g"):
            if micro in line:
                raw_micro = line.get(micro)
                row[micro] = None if raw_micro is None or raw_micro == "" else _as_float(raw_micro)
        lines.append(row)
    _reject_bad_recipe_lines(lines)
    raw_steps = data.get("instructions")
    if not isinstance(raw_steps, list):
        raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        raw_steps = base.get("instructions") if isinstance(base.get("instructions"), list) else []
    steps = [str(s).strip() for s in raw_steps if str(s).strip()]
    now = _iso_now()
    created = str(base.get("created_at") or data.get("created_at") or now)
    stale_ids = [
        str(x).strip()
        for x in (data.get("stale_ingredient_ids") or base.get("stale_ingredient_ids") or [])
        if str(x).strip()
    ]
    out = {
        "id": rid,
        "name": name[:80],
        "yield_servings": yld,
        "ingredients": lines,
        "instructions": steps,
        "source": src,
        "fingerprint": fingerprint_ingredients(lines, yld),
        "created_at": created,
        "updated_at": now,
        "stale": bool(data.get("stale") if "stale" in data else base.get("stale")),
        "stale_ingredient_ids": stale_ids,
        "instructions_stale": bool(
            data["instructions_stale"]
            if "instructions_stale" in data
            else base.get("instructions_stale")
        ),
    }
    for key in ("source_url", "import_id", "source_kind", "source_hash"):
        if key in data and data.get(key) not in (None, ""):
            out[key] = data.get(key)
        elif key in base and base.get(key) not in (None, ""):
            out[key] = base.get(key)
    for key in (
        "slots",
        "cuisine",
        "prep_min",
        "batch_friendly",
        "fridge_days",
        "primary_protein",
        "scalable",
    ):
        if key in data:
            out[key] = data.get(key)
        elif key in base:
            out[key] = base.get(key)
    return out


def _apply_method(
    rec: dict,
    raw: Optional[dict],
    existing: Optional[dict],
    inventory: Optional[dict],
) -> dict:
    """Fill a coach method, and replace steps that no longer match the batch.

    A manual method is kept on first save. After the ingredient set changes,
    steps that do not name the current lines are regenerated. They are not
    left in place as if they still described the dish.
    """
    named = _named_lines(rec.get("ingredients") or [], inventory=inventory)
    existing_steps = _instruction_steps((existing or {}).get("instructions"))
    ing_changed = existing is not None and _ingredient_signature(
        rec.get("ingredients") or []
    ) != _ingredient_signature((existing or {}).get("ingredients") or [])
    raw_steps = raw.get("instructions") if isinstance(raw, dict) else None
    submitted = _instruction_steps(raw_steps) if isinstance(raw_steps, list) else None
    steps_rewritten = (
        submitted is not None and submitted != existing_steps and bool(submitted)
    )
    fresh = coach_preparation_steps(str(rec.get("name") or ""), named)
    if not _instruction_steps(rec.get("instructions")):
        if rec.get("source") == "coach" and fresh:
            rec["instructions"] = fresh
        rec["instructions_stale"] = False
        return rec
    if ing_changed and not steps_cover_lines(rec.get("instructions") or [], named):
        if fresh:
            rec["instructions"] = fresh
            rec["instructions_stale"] = False
        else:
            rec["instructions_stale"] = True
        return rec
    if (
        existing
        and existing.get("instructions_stale")
        and not steps_rewritten
        and not steps_cover_lines(rec.get("instructions") or [], named)
        and fresh
    ):
        rec["instructions"] = fresh
        rec["instructions_stale"] = False
        return rec
    rec["instructions_stale"] = False
    return rec


def _macro_present(ing: dict, key: str) -> bool:
    return key in ing and ing.get(key) is not None and ing.get(key) != ""


def _line_macros(
    line: dict,
    ing: Optional[dict],
    yield_servings: float,
    *,
    honest_missing: bool = False,
) -> dict:
    """Per-serving macros for one recipe line. Missing ingredient → zeros + stale.

    ``honest_missing`` is for imports: a nutrient absent on the ingredient
    stays None and is listed in ``missing_macros``. Existing callers keep
    the historical zero fill.
    """
    yld = yield_servings if yield_servings > 0 else 1.0
    zeros = {k: 0.0 for k in MACRO_KEYS}
    zeros.update({k: 0.0 for k in MICRO_KEYS})
    if not isinstance(ing, dict) or not ing:
        if honest_missing:
            missing = {k: None for k in list(MACRO_KEYS) + list(MICRO_KEYS)}
            return {
                **missing,
                "stale": True,
                "missing_macros": list(MACRO_KEYS) + list(MICRO_KEYS),
            }
        return {**zeros, "stale": True}
    grams = _as_float(line.get("grams_batch"), 0.0)
    servings_batch = _as_float(line.get("servings_batch"), 0.0)
    sg = _ingredient_serving_g(ing)
    if grams > 0 and sg and sg > 0:
        n = (grams / sg) / yld
    elif servings_batch > 0:
        n = servings_batch / yld
    else:
        if honest_missing:
            missing = {k: None for k in list(MACRO_KEYS) + list(MICRO_KEYS)}
            return {
                **missing,
                "stale": False,
                "missing_macros": list(MACRO_KEYS) + list(MICRO_KEYS),
            }
        return {**zeros, "stale": False}
    if not honest_missing:
        out = {k: round(float(ing.get(k) or 0) * n, 1) for k in MACRO_KEYS}
        for mk in MICRO_KEYS:
            if ing.get(mk) is None or ing.get(mk) == "":
                continue
            out[mk] = round(_as_float(ing.get(mk), 0.0) * n, 1 if mk != "sodium_mg" else 0)
        out["stale"] = False
        return out
    out: Dict[str, Any] = {}
    missing_macros: List[str] = []
    for k in MACRO_KEYS:
        if not _macro_present(ing, k):
            out[k] = None
            missing_macros.append(k)
        else:
            out[k] = round(float(ing.get(k)) * n, 1)
    for mk in MICRO_KEYS:
        if not _macro_present(ing, mk):
            out[mk] = None
            missing_macros.append(mk)
            continue
        out[mk] = round(_as_float(ing.get(mk), 0.0) * n, 1 if mk != "sodium_mg" else 0)
    out["stale"] = False
    out["missing_macros"] = missing_macros
    return out


def _imported_recipe(recipe: Optional[dict]) -> bool:
    rec = recipe if isinstance(recipe, dict) else {}
    return bool(str(rec.get("import_id") or "").strip() or str(rec.get("source_url") or "").strip())


def compute_recipe_macros(recipe: dict, inventory: Optional[dict]) -> dict:
    """Attach per-serving and batch macros. Marks stale lines; never invents food.

    Imported recipes keep a missing nutrient as missing. Totals that cannot
    be completed are flagged incomplete instead of summed as 0. Existing
    recipes keep the historical zero fill.
    """
    rec = dict(recipe or {})
    yld = _as_float(rec.get("yield_servings"), 1.0)
    if yld <= 0:
        yld = 1.0
        rec["yield_servings"] = yld
    honest = _imported_recipe(rec)
    by_id = _inventory_by_id(inventory)
    stale_ids: List[str] = []
    incomplete: List[str] = []
    per: Dict[str, Optional[float]] = {k: 0.0 for k in MACRO_KEYS}
    per.update({k: 0.0 for k in MICRO_KEYS})
    resolved: List[dict] = []
    for line in rec.get("ingredients") or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or "").strip()
        ing = by_id.get(iid)
        macros = _line_macros(line, ing, yld, honest_missing=honest)
        grams = _as_float(line.get("grams_batch"), 0.0)
        per_g = round(grams / yld, 1) if grams > 0 else None
        row = {
            **line,
            "name": str((ing or {}).get("name") or "") or iid,
            "per_serving_g": per_g,
            "macros_per_serving": {k: macros.get(k) for k in MACRO_KEYS},
            "missing": ing is None,
        }
        if honest:
            row["missing_macros"] = list(macros.get("missing_macros") or [])
            for mk in MICRO_KEYS:
                row["macros_per_serving"][mk] = macros.get(mk)
        if macros.get("stale") or ing is None:
            stale_ids.append(iid)
            row["missing"] = True
        resolved.append(row)
        if ing is None:
            if honest:
                for k in list(MACRO_KEYS) + list(MICRO_KEYS):
                    per[k] = None
                    if k not in incomplete:
                        incomplete.append(k)
            continue
        for k in MACRO_KEYS:
            if honest and macros.get(k) is None:
                per[k] = None
                if k not in incomplete:
                    incomplete.append(k)
            elif per[k] is not None:
                per[k] = float(per[k]) + float(macros.get(k) or 0)
        for k in MICRO_KEYS:
            if honest:
                if macros.get(k) is None:
                    per[k] = None
                    if k not in incomplete:
                        incomplete.append(k)
                elif per[k] is not None:
                    per[k] = float(per[k]) + float(macros.get(k) or 0)
            elif k in macros:
                per[k] = float(per[k] or 0) + float(macros.get(k) or 0)
    rec["ingredients"] = resolved
    rec["macros_per_serving"] = {
        k: (None if per[k] is None else round(float(per[k]), 1 if k != "sodium_mg" else 0))
        for k in per
    }
    rec["macros_batch"] = {
        k: (
            None
            if rec["macros_per_serving"][k] is None
            else round(float(rec["macros_per_serving"][k]) * yld, 1 if k != "sodium_mg" else 0)
        )
        for k in rec["macros_per_serving"]
    }
    rec["stale"] = bool(stale_ids)
    rec["stale_ingredient_ids"] = stale_ids
    rec["is_dish"] = is_dish(rec)
    rec["yield_label"] = dish_yield_label(rec)
    if honest:
        rec["macros_incomplete"] = bool(incomplete)
        rec["missing_macros"] = incomplete
    return rec


def scale_servings(recipe: dict, servings: float, inventory: Optional[dict] = None) -> dict:
    """Macros for N servings via batch arithmetic. Fractional servings OK."""
    n = _as_float(servings, 0.0)
    if n < 0:
        n = 0.0
    computed = compute_recipe_macros(recipe, inventory)
    yld = _as_float(computed.get("yield_servings"), 1.0) or 1.0
    batch = computed.get("macros_batch") or {}
    factor = n / yld
    macros = {}
    for k in list(MACRO_KEYS) + list(MICRO_KEYS):
        if k not in batch and k not in MACRO_KEYS:
            continue
        if batch.get(k) is None:
            macros[k] = None
        else:
            macros[k] = round(float(batch.get(k) or 0) * factor, 1 if k != "sodium_mg" else 0)
    lines = []
    for line in computed.get("ingredients") or []:
        grams = _as_float(line.get("grams_batch"), 0.0)
        scaled = dict(line)
        if grams > 0:
            scaled["grams"] = round(grams * factor, 1)
        lines.append(scaled)
    return {
        "recipe_id": computed.get("id"),
        "name": computed.get("name"),
        "servings": n,
        "yield_servings": yld,
        "macros": macros,
        "ingredients": lines,
        "stale": bool(computed.get("stale")),
    }


def recipes_using_ingredient(recipes: Sequence[dict], ingredient_id: str) -> List[dict]:
    want = str(ingredient_id or "").strip()
    if not want:
        return []
    hit = []
    for rec in recipes or []:
        if not isinstance(rec, dict):
            continue
        for line in rec.get("ingredients") or []:
            if not isinstance(line, dict):
                continue
            if str(line.get("ingredient_id") or "").strip() == want:
                hit.append(rec)
                break
    return hit


def mark_stale_for_ingredient(recipe: dict, ingredient_id: str) -> dict:
    rec = dict(recipe or {})
    want = str(ingredient_id or "").strip()
    ids = [
        str(x).strip()
        for x in (rec.get("stale_ingredient_ids") or [])
        if str(x).strip()
    ]
    if want and want not in ids:
        ids.append(want)
    rec["stale_ingredient_ids"] = ids
    rec["stale"] = True
    rec["updated_at"] = _iso_now()
    return rec


def shopping_from_plans(
    plans: Sequence[dict],
    inventory: Optional[dict],
    recipes: Optional[Sequence[dict]] = None,
) -> List[dict]:
    """Recipe demand minus pantry qty. In-stock rows stay. Does not write stock."""
    from .grocery_list import lines_from_plans

    return lines_from_plans(plans, inventory, recipes)


def _turso():
    from .turso_http import connect, turso_enabled

    return connect, turso_enabled


def _parse_payload(raw: Any) -> Optional[dict]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _row_recipe_id(row: Any, data: Optional[dict]) -> str:
    rid = ""
    if isinstance(row, dict):
        rid = str(row.get("id") or "").strip()
    elif row is not None:
        try:
            rid = str(row[0] or "").strip()
        except (IndexError, KeyError, TypeError):
            rid = ""
    if not rid and isinstance(data, dict):
        rid = str(data.get("id") or "").strip()
    return rid


def _delete_grouping(conn: Any, user_id: str, recipe_id: str) -> None:
    """Drop one instruction-less row. A failed delete leaves the row for the next read."""
    uid = str(user_id or "").strip()
    rid = str(recipe_id or "").strip()
    if not uid or not rid:
        return
    try:
        conn.execute(
            "DELETE FROM nutrition_recipes WHERE user_id = ? AND id = ?",
            (uid, rid),
        )
    except Exception:
        return None


def list_recipes(user_id: str, inventory: Optional[dict] = None) -> Tuple[List[dict], str]:
    """Turso dishes for the user. Groupings are deleted. Empty + turso_dark when Turso is down."""
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    if not uid or not turso_enabled():
        return [], FALLBACK_TURSO_DARK
    try:
        with connect() as conn:
            conn.execute(ENSURE_RECIPES_SQL)
            rows = conn.execute(
                """
                SELECT id, payload FROM nutrition_recipes
                WHERE user_id = ?
                ORDER BY updated_at DESC
                """,
                (uid,),
            ).fetchall()
            kept: List[dict] = []
            for row in rows or []:
                payload = row["payload"] if isinstance(row, dict) else row[1]
                data = _parse_payload(payload)
                if not data:
                    continue
                if not data.get("id"):
                    data["id"] = _row_recipe_id(row, data)
                if not is_dish(data):
                    _delete_grouping(conn, uid, _row_recipe_id(row, data))
                    continue
                kept.append(data)
    except Exception:
        return [], FALLBACK_TURSO_DARK
    out: List[dict] = []
    for data in kept:
        try:
            out.append(compute_recipe_macros(normalize_recipe(data), inventory))
        except ValueError:
            continue
    return out, SOT_TURSO


def get_recipe(user_id: str, recipe_id: str, inventory: Optional[dict] = None) -> Optional[dict]:
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    rid = str(recipe_id or "").strip()
    if not uid or not rid or not turso_enabled():
        return None
    try:
        with connect() as conn:
            conn.execute(ENSURE_RECIPES_SQL)
            row = conn.execute(
                """
                SELECT payload FROM nutrition_recipes
                WHERE user_id = ? AND id = ?
                """,
                (uid, rid),
            ).fetchone()
            if not row:
                return None
            payload = row["payload"] if isinstance(row, dict) else row[0]
            data = _parse_payload(payload)
            if not data:
                return None
            data.setdefault("id", rid)
            if not is_dish(data):
                _delete_grouping(conn, uid, rid)
                return None
    except Exception:
        return None
    return compute_recipe_macros(normalize_recipe(data), inventory)


def upsert_recipe(
    user_id: str,
    raw: dict,
    inventory: Optional[dict] = None,
    *,
    require_method: bool = True,
) -> dict:
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    if not uid:
        raise ValueError("user_id required")
    if not turso_enabled():
        raise RuntimeError("turso env missing")
    existing = None
    rid = str((raw or {}).get("id") or "").strip()
    if rid:
        existing = get_recipe(uid, rid, inventory=None)
    rec = normalize_recipe(raw or {}, existing=existing)
    rec = _apply_method(rec, raw if isinstance(raw, dict) else {}, existing, inventory)
    # require_method=False still cannot store a grouping. It only skips the
    # check when the row is already a dish (stale-mark rewrite).
    if require_method or not is_dish(rec):
        require_dish(rec)
    blob = json.dumps(
        {
            k: rec[k]
            for k in rec
            if k not in ("macros_per_serving", "macros_batch", "is_dish", "yield_label")
        },
        separators=(",", ":"),
    )
    with connect() as conn:
        conn.execute(ENSURE_RECIPES_SQL)
        conn.execute(
            """
            INSERT INTO nutrition_recipes(user_id, id, payload, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, id) DO UPDATE SET
              payload = excluded.payload,
              updated_at = excluded.updated_at
            """,
            (uid, rec["id"], blob, rec["updated_at"]),
        )
    saved = get_recipe(uid, rec["id"], inventory=inventory)
    if not saved:
        raise RuntimeError("turso write not visible on readback")
    return saved


def find_recipe_by_fingerprint(
    user_id: str, fingerprint: str, inventory: Optional[dict] = None
) -> Optional[dict]:
    fp = str(fingerprint or "").strip()
    if not fp:
        return None
    recipes, _src = list_recipes(user_id, inventory=inventory)
    for rec in recipes:
        if str(rec.get("fingerprint") or "") == fp:
            return rec
    return None


def delete_recipe(user_id: str, recipe_id: str) -> bool:
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    rid = str(recipe_id or "").strip()
    if not uid or not rid:
        raise ValueError("id required")
    if not turso_enabled():
        raise RuntimeError("turso env missing")
    with connect() as conn:
        conn.execute(ENSURE_RECIPES_SQL)
        conn.execute(
            "DELETE FROM nutrition_recipes WHERE user_id = ? AND id = ?",
            (uid, rid),
        )
    return True


def recipes_blocking_ingredient(user_id: str, ingredient_id: str) -> List[dict]:
    """Dishes that reference this ingredient. Groupings never block removal."""
    recipes, _src = list_recipes(user_id, inventory=None)
    return [
        rec
        for rec in recipes_using_ingredient(recipes, ingredient_id)
        if is_dish(rec)
    ]


def assert_ingredient_not_in_use(user_id: str, ingredient_id: str) -> None:
    hit = recipes_blocking_ingredient(user_id, ingredient_id)
    if hit:
        raise IngredientInUseError(ingredient_id, hit)


def mark_recipes_stale_for_ingredient(user_id: str, ingredient_id: str) -> int:
    hit = recipes_blocking_ingredient(user_id, ingredient_id)
    n = 0
    for rec in hit:
        upsert_recipe(
            user_id,
            mark_stale_for_ingredient(rec, ingredient_id),
            require_method=False,
        )
        n += 1
    return n


def _strip_recipe_stamp(row: dict) -> dict:
    """Leave loose items as items — do not dress a grouping as a recipe."""
    out = dict(row)
    out.pop("recipe_id", None)
    out.pop("recipe_name", None)
    out.pop("recipe", None)
    out["is_dish"] = False
    return out


def _stamp_dish(row: dict, rec: dict) -> dict:
    out = dict(row)
    out["recipe_id"] = rec.get("id")
    out["recipe_name"] = rec.get("name")
    out["servings"] = _as_float(out.get("servings"), 1.0) or 1.0
    out["recipe"] = rec
    out["is_dish"] = True
    return out


def attach_recipes_to_plan(
    plan: dict,
    inventory: Optional[dict],
    user_id: str,
) -> dict:
    """Stamp a saved dish onto a meal when one already exists.

    Does **not** wrap loose pantry items into a new recipe. Groupings stay
    on the quick-add path. A meal becomes a dish only when a saved recipe
    with preparation steps matches ``recipe_id`` or ingredient fingerprint.
    """
    out = dict(plan or {})
    meals = list(out.get("meals") or [])
    uid = str(user_id or "").strip()
    stamped: List[dict] = []
    for meal in meals:
        if not isinstance(meal, dict):
            continue
        row = dict(meal)
        rec = None
        existing_id = str(row.get("recipe_id") or "").strip()
        if existing_id and uid:
            try:
                rec = get_recipe(uid, existing_id, inventory=inventory)
            except Exception:
                rec = None
        if rec is None and uid:
            items = [it for it in (row.get("items") or []) if isinstance(it, dict)]
            drafted = compose_from_meal_items(items, yield_servings=1.0, source="coach")
            if drafted.get("ingredients"):
                try:
                    rec = find_recipe_by_fingerprint(
                        uid, drafted["fingerprint"], inventory=inventory
                    )
                except Exception:
                    rec = None
        if rec and is_dish(rec):
            stamped.append(_stamp_dish(row, rec))
        else:
            stamped.append(_strip_recipe_stamp(row))
    out["meals"] = stamped
    return out


def log_recipe_servings(
    user_id: str,
    recipe_id: str,
    servings: float,
    *,
    day: Optional[str] = None,
    inventory: Optional[dict] = None,
) -> dict:
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    rid = str(recipe_id or "").strip()
    n = _as_float(servings, 0.0)
    if not uid:
        raise ValueError("user_id required")
    if not rid:
        raise ValueError("recipe_id required")
    if n <= 0:
        raise ValueError("servings must be > 0")
    if not turso_enabled():
        raise RuntimeError("turso env missing")
    rec = get_recipe(uid, rid, inventory=inventory)
    if not rec:
        raise ValueError("recipe not found")
    scaled = scale_servings(rec, n, inventory=inventory)
    civil = str(day or local_today_iso())[:10]
    log_id = _new_id()
    now = _iso_now()
    dish_name = str(rec.get("name") or "Recipe")
    payload = {
        "id": log_id,
        "recipe_id": rid,
        "name": dish_name,
        "servings": n,
        "date": civil,
        "macros": scaled.get("macros") or {},
        "serving_label": servings_of_dish_label(n, dish_name),
        "source": "fitdash_recipe",
        "created_at": now,
    }
    blob = json.dumps(payload, separators=(",", ":"))
    with connect() as conn:
        conn.execute(ENSURE_RECIPE_LOGS_SQL)
        conn.execute(
            """
            INSERT INTO nutrition_recipe_logs(
              user_id, local_today, id, payload, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (uid, civil, log_id, blob, now),
        )
    return payload


def list_recipe_logs(user_id: str, day: str) -> List[dict]:
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    civil = str(day or "")[:10]
    if not uid or not civil or not turso_enabled():
        return []
    try:
        with connect() as conn:
            conn.execute(ENSURE_RECIPE_LOGS_SQL)
            rows = conn.execute(
                """
                SELECT payload FROM nutrition_recipe_logs
                WHERE user_id = ? AND local_today = ?
                ORDER BY created_at ASC
                """,
                (uid, civil),
            ).fetchall()
    except Exception:
        return []
    out: List[dict] = []
    for row in rows or []:
        payload = row["payload"] if isinstance(row, dict) else row[0]
        data = _parse_payload(payload)
        if data:
            out.append(data)
    return out


def recipe_logs_as_food_entries(logs: Sequence[dict]) -> List[dict]:
    """Shape recipe logs like Health food_logs_today rows for the Logged today UI."""
    out: List[dict] = []
    for log in logs or []:
        if not isinstance(log, dict):
            continue
        macros = log.get("macros") if isinstance(log.get("macros"), dict) else {}
        servings = _as_float(log.get("servings"), 0.0)
        name = str(log.get("name") or "Recipe")
        serve = str(log.get("serving_label") or "").strip() or servings_of_dish_label(
            servings, name
        )
        out.append(
            {
                "date": str(log.get("date") or "")[:10],
                "name": name,
                "calories": macros.get("calories"),
                "protein_g": macros.get("protein_g"),
                "carbs_g": macros.get("carbs_g"),
                "fat_g": macros.get("fat_g"),
                "fiber_g": macros.get("fiber_g"),
                "sugar_g": macros.get("sugar_g"),
                "sodium_mg": macros.get("sodium_mg"),
                "meal_type": "recipe",
                "serving_label": serve,
                "source": "fitdash_recipe",
                "recipe_id": log.get("recipe_id"),
                "servings": servings,
            }
        )
    return out


def add_recipe_logs_to_consumed(consumed: Optional[dict], logs: Sequence[dict]) -> dict:
    """Add FitDash recipe-log macros onto today's consumed (not Health double-count)."""
    out = dict(consumed or {})
    extra = {k: 0.0 for k in MACRO_KEYS}
    n = 0
    for log in logs or []:
        if not isinstance(log, dict):
            continue
        macros = log.get("macros") if isinstance(log.get("macros"), dict) else {}
        n += 1
        for k in MACRO_KEYS:
            extra[k] += _as_float(macros.get(k), 0.0)
    if not n:
        return out
    for k in MACRO_KEYS:
        out[k] = round(_as_float(out.get(k), 0.0) + extra[k], 1)
    out["recipe_log_count"] = n
    return out


def overlay_recipes_on_nutrition(
    *,
    user_id: str,
    day: str,
    inventory: Optional[dict],
    meal_plan: Optional[dict],
    consumed: Optional[dict],
    food_logs_today: Optional[list],
    log_day: Optional[str] = None,
    recipe_logs: Optional[Sequence[dict]] = None,
) -> dict:
    """Attach recipes, logs, shopping onto the nutrition_store slice.

    ``day`` keys the meal plans (nutrition-day id, unchanged). ``log_day`` is
    the ET calendar date used only to *read* today's recipe logs, which are
    stored under ``local_today`` = the ET calendar date at log time, so a
    12:30 AM log belongs to the new day (t371u / #1446 rule). Read-only: no
    stored row is rewritten. When omitted, ``day`` is used (old behavior).
    """
    uid = str(user_id or "").strip()
    civil = str(day or "")[:10]
    logs_day = str(log_day or day or "")[:10]
    plan = dict(meal_plan or {})
    recipes: List[dict] = []
    source = FALLBACK_TURSO_DARK
    if uid:
        plan = attach_recipes_to_plan(plan, inventory, uid)
        recipes, source = list_recipes(uid, inventory=inventory)
    if recipe_logs is not None:
        # Already read by the caller (same ET-date key) before the planner ran.
        logs = list(recipe_logs)
    else:
        logs = list_recipe_logs(uid, logs_day) if uid and logs_day else []
    food_rows = list(food_logs_today or [])
    food_rows.extend(recipe_logs_as_food_entries(logs))
    consumed_out = add_recipe_logs_to_consumed(consumed, logs)
    week_plans = [plan]
    if uid and civil:
        week_plans = _week_plans(uid, civil, plan)
    from .grocery_list import assemble_week

    week_list = assemble_week(week_plans, inventory, recipes)
    shopping = week_list["grocery_week"]
    plan["grocery_week"] = shopping
    return {
        "meal_plan": plan,
        "recipes": recipes,
        "recipes_sot": source,
        "recipe_logs_today": logs,
        "food_logs_today": food_rows,
        "today_consumed": consumed_out,
        "recipe_shopping": shopping,
        "grocery_week": shopping,
    }


def _week_plans(user_id: str, day: str, today_plan: dict) -> List[dict]:
    plans = [today_plan]
    try:
        from .meal_plan_store import load_last_good_meal_plan

        start = datetime.strptime(str(day)[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return plans
    for i in range(1, 7):
        other = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        loaded = load_last_good_meal_plan(user_id, other)
        if loaded:
            plans.append(loaded)
    return plans


def nourish_library_path() -> Path:
    return Path(__file__).resolve().parents[2] / "nourish" / "meal-system" / "meals.json"


def _seed_payload(raw: dict) -> dict:
    lines = []
    for line in raw.get("ingredients") or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or line.get("id") or "").strip()
        if not iid:
            continue
        row: Dict[str, Any] = {"ingredient_id": iid}
        grams = line.get("grams_batch")
        if grams in (None, "", 0):
            grams = line.get("grams")
        if grams not in (None, ""):
            row["grams_batch"] = grams
        if line.get("servings_batch"):
            row["servings_batch"] = line.get("servings_batch")
        if line.get("role"):
            row["role"] = line.get("role")
        lines.append(row)
    steps = raw.get("instructions") if isinstance(raw.get("instructions"), list) else raw.get("steps") or []
    out: Dict[str, Any] = {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "source": raw.get("source") or "nourish",
        "yield_servings": raw.get("yield_servings") or 1,
        "ingredients": lines,
        "instructions": list(steps),
    }
    for key in (
        "slots",
        "cuisine",
        "prep_min",
        "batch_friendly",
        "fridge_days",
        "primary_protein",
        "scalable",
    ):
        if key in raw:
            out[key] = raw[key]
    return out


def load_nourish_doc() -> dict:
    path = nourish_library_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_nourish_recipes(inventory: Optional[dict] = None) -> List[dict]:
    """Library dishes computed against inventory. Does not write Turso."""
    data = load_nourish_doc()
    out: List[dict] = []
    for raw in data.get("recipes") or []:
        if not isinstance(raw, dict):
            continue
        try:
            out.append(compute_recipe_macros(normalize_recipe(_seed_payload(raw)), inventory))
        except ValueError:
            continue
    return out


def merge_nourish_ingredients(inventory: Optional[dict], foods: Optional[Sequence[dict]] = None) -> List[str]:
    """Add missing library foods out of stock. Never overwrite macros already on a row.

    Chicken breast gains serving_g 236 when that field is absent so a logged
    serving stays 389 kcal. The burrito bowl gains serving_g 1 for the same reason.
    """
    if not isinstance(inventory, dict):
        return []
    if foods is None:
        foods = load_nourish_doc().get("foods") or []
    ingredients = inventory.setdefault("ingredients", [])
    by_id = {
        str(row.get("id") or ""): row
        for row in ingredients
        if isinstance(row, dict) and row.get("id")
    }
    added: List[str] = []
    for food in foods or []:
        if not isinstance(food, dict):
            continue
        iid = str(food.get("id") or "").strip()
        if not iid:
            continue
        if iid in by_id:
            row = by_id[iid]
            if iid == "boneless-skinless-chicken-breast" and not row.get("serving_g"):
                row["serving_g"] = 236
            elif iid == "chicken-burrito-bowl" and not row.get("serving_g"):
                row["serving_g"] = 1
            continue
        row = dict(food)
        row["in_stock"] = False
        row["stock"] = "out"
        ingredients.append(row)
        by_id[iid] = row
        added.append(iid)
    return added


def _existing_recipe_ids(user_id: str) -> Optional[set]:
    """Raw ids. None when Turso is dark so a seed cannot guess and overwrite."""
    connect, turso_enabled = _turso()
    uid = str(user_id or "").strip()
    if not uid or not turso_enabled():
        return None
    try:
        with connect() as conn:
            conn.execute(ENSURE_RECIPES_SQL)
            rows = conn.execute(
                "SELECT id FROM nutrition_recipes WHERE user_id = ?",
                (uid,),
            ).fetchall()
    except Exception:
        return None
    found = set()
    for row in rows or []:
        if isinstance(row, dict):
            rid = str(row.get("id") or "").strip()
        else:
            try:
                rid = str(row[0] or "").strip()
            except (IndexError, TypeError):
                rid = ""
        if rid:
            found.add(rid)
    return found


def seed_nourish_recipes(user_id: str, inventory: Optional[dict] = None) -> dict:
    """Insert library recipes whose ids are missing. Never update an existing row."""
    added_ings = merge_nourish_ingredients(inventory)
    existing = _existing_recipe_ids(user_id)
    if existing is None:
        return {"seeded": [], "ingredients_added": added_ings, "sot": FALLBACK_TURSO_DARK}
    seeded: List[str] = []
    for raw in load_nourish_doc().get("recipes") or []:
        if not isinstance(raw, dict):
            continue
        rid = str(raw.get("id") or "").strip()
        if not rid or rid in existing:
            continue
        try:
            upsert_recipe(user_id, _seed_payload(raw), inventory=inventory)
        except Exception:
            continue
        existing.add(rid)
        seeded.append(rid)
    return {"seeded": seeded, "ingredients_added": added_ings, "sot": SOT_TURSO}


def recent_recipe_history(user_id: str, day: str, *, lookback: int = 3) -> List[dict]:
    """Recipe ids from the previous few nutrition days. Same day is not included."""
    from .meal_plan_store import load_last_good_meal_plan

    try:
        start = datetime.strptime(str(day or "")[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return []
    out: List[dict] = []
    for offset in range(1, max(1, lookback) + 1):
        other = (start - timedelta(days=offset)).strftime("%Y-%m-%d")
        try:
            loaded = load_last_good_meal_plan(user_id, other)
        except Exception:
            loaded = None
        if not isinstance(loaded, dict):
            continue
        for meal in loaded.get("meals") or []:
            if not isinstance(meal, dict):
                continue
            rid = str(meal.get("recipe_id") or "").strip()
            if not rid:
                continue
            out.append(
                {
                    "date": other,
                    "recipe_id": rid,
                    "primary_protein": meal.get("primary_protein"),
                    "cuisine": meal.get("cuisine"),
                }
            )
    return out
