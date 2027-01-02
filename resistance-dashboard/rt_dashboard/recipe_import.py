"""Import a recipe page, video link, screenshot, or pasted text into a preview.

Cheapest extraction first: schema.org Recipe JSON-LD, then page or caption
text, then a hosted transcript, then 4–6 frames or one screenshot vision
call, then ``grok_ask.chat_completions``. Preview writes an import draft
only. Save stores the dish in ``nutrition_recipes`` and may add new pantry
rows as out of stock. Neither path writes food logs, stock, cart, or holds.

Macros and fitting read applied targets via ``read_targets_record`` /
``build_targets``. Coaching targets and default target tables are not used.
A missing macro stays missing; it is never counted as 0.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

ENSURE_RECIPE_IMPORTS_SQL = """
CREATE TABLE IF NOT EXISTS nutrition_recipe_imports (
  user_id TEXT NOT NULL,
  id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  source_hash TEXT NOT NULL,
  extraction_stage TEXT NOT NULL,
  status TEXT NOT NULL,
  source TEXT,
  raw_extract TEXT,
  parsed_result TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, id)
)
"""

MAX_IMPORT_BODY_BYTES = 256 * 1024
MAX_FETCH_BYTES = 512 * 1024
MAX_REDIRECTS = 5
FETCH_TIMEOUT_S = 12
BLOCKED_MESSAGE = (
    "This link is blocked or unreadable. Paste the recipe text or a screenshot."
)
TARGETS_UNAVAILABLE = "targets_unavailable"
MACRO_KEYS = ("calories", "protein_g", "carbs_g", "fat_g")
MICRO_KEYS = ("fiber_g", "sugar_g")
FIT_KEYS = MACRO_KEYS + MICRO_KEYS
USDA_ENV_KEYS = ("USDA_FDC_API_KEY", "FDC_API_KEY")
USDA_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
SLOT_SHARE = {
    "breakfast": 0.25,
    "first": 0.25,
    "lunch": 0.30,
    "dinner": 0.35,
    "snack": 0.10,
    "post-workout": 0.25,
    "pre-workout": 0.15,
}
DEFAULT_MEAL_SHARE = 0.30
SCALE_MIN = 0.5
SCALE_MAX = 2.0
COMPONENT_TRIM = 0.25
DAILY_SUGAR_FLAG_G = 50.0

# Volume / count → grams. Water-like density unless a food override matches.
_UNIT_GRAMS = {
    "g": 1.0,
    "gram": 1.0,
    "grams": 1.0,
    "kg": 1000.0,
    "oz": 28.3495,
    "ounce": 28.3495,
    "ounces": 28.3495,
    "lb": 453.592,
    "lbs": 453.592,
    "pound": 453.592,
    "pounds": 453.592,
    "ml": 1.0,
    "milliliter": 1.0,
    "milliliters": 1.0,
    "l": 1000.0,
    "liter": 1000.0,
    "liters": 1000.0,
    "tsp": 5.0,
    "teaspoon": 5.0,
    "teaspoons": 5.0,
    "tbsp": 15.0,
    "tablespoon": 15.0,
    "tablespoons": 15.0,
    "cup": 240.0,
    "cups": 240.0,
}
_CUP_OVERRIDES = (
    (("oat", "oats"), 90.0),
    (("rice",), 185.0),
    (("flour",), 120.0),
    (("berry", "berries", "blueberry", "blueberries"), 150.0),
)
_COUNT_GRAMS = (
    (("egg white", "egg whites"), 33.0),
    (("egg", "eggs"), 50.0),
    (("banana", "bananas"), 118.0),
    (("clove", "cloves"), 3.0),
)
# Piece sizes used when a caption line says "large banana" / "large egg".
# Medium banana 118 g matches grocery_list PACKS["banana"]; large banana 136 g
# and large egg 50 g are USDA household weights. Count conversions stay estimated.
_PIECE_GRAMS = (
    (("large banana", "large bananas"), 136.0),
    (("large egg", "large eggs"), 50.0),
)
_PREFIX_RE = re.compile(
    r"^\s*(?:[\u25A2\u2610\u25A1\u25FB\u25FC\u2022\u00B7\-\*\u2023\u2043▪▫●○]+"
    r"|\d+[\).\:]|\(\d+\))\s*"
)
_OR_SPLIT_RE = re.compile(r"\s+or\s+", re.I)
# A line is optional only when it carries one of these cues. Amount-less
# lines without a cue stay missing rather than being dropped from totals.
_OPTIONAL_CUES = (
    "optional",
    "to taste",
    "for frying",
    "for greasing",
    "for garnish",
    "for serving",
    "as needed",
    "(optional)",
)
_LINE_RE = re.compile(
    r"^\s*(?P<qty>\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|\d*\.\d+)?"
    r"\s*(?P<unit>kg|g|grams?|oz|ounces?|lbs?|pounds?|ml|milliliters?|"
    r"l|liters?|tsp|teaspoons?|tbsp|tablespoons?|cups?|cloves?)?\b"
    r"\s*(?P<name>.+?)\s*$",
    re.I,
)
_QTY_KEYS = ("qty", "quantity", "count", "servings", "grams_on_hand", "quantity_g", "qty_g")
_USDA_NUTRIENT = {
    1008: "calories",
    1003: "protein_g",
    1005: "carbs_g",
    1004: "fat_g",
    1079: "fiber_g",
    2000: "sugar_g",
}
# Search payloads sometimes omit nutrientId and only send the nutrient number.
_USDA_NUMBER = {
    "208": "calories",
    "203": "protein_g",
    "205": "carbs_g",
    "204": "fat_g",
    "291": "fiber_g",
    "269": "sugar_g",
}
_USDA_MACRO_KEYS = ("calories", "protein_g", "carbs_g", "fat_g")
_USDA_PREFERRED_TYPES = ("Foundation", "SR Legacy")
_USDA_PENALTY_WORDS = (
    "dried",
    "dehydrated",
    "powder",
    "chips",
    "frozen",
    "canned",
    "sweetened",
    "candied",
    "syrup",
    "cooked",
    "boiled",
    "fried",
    "scrambled",
)
_USDA_STATE_WORDS = frozenset(
    {
        "raw",
        "fresh",
        "cooked",
        "boiled",
        "fried",
        "baked",
        "roasted",
        "grilled",
        "steamed",
        "ground",
        "mixed",
        "dried",
        "frozen",
        "canned",
        "large",
        "medium",
        "small",
        "pure",
        "organic",
        "ripe",
        "whole",
        "boneless",
        "skinless",
        "unsalted",
        "salted",
        "chopped",
        "sliced",
        "diced",
        "and",
        "or",
        "of",
        "with",
        "the",
        "a",
    }
)
_USDA_PART_WORDS = frozenset({"leaf", "leaves", "bran", "bar", "bars", "snack", "snacks"})
_USDA_COOKED_WORDS = frozenset(
    {"cooked", "boiled", "fried", "baked", "roasted", "grilled", "steamed", "scrambled"}
)


class RecipeImportError(ValueError):
    def __init__(self, message: str, *, error: str = "import_failed", status: int = 400):
        super().__init__(message)
        self.error = error
        self.status = status
        self.message = message


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _as_float(value: Any) -> Optional[float]:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s or f"item-{uuid.uuid4().hex[:8]}"


def source_hash(source_key: str) -> str:
    return hashlib.sha256((source_key or "").encode("utf-8")).hexdigest()


def usda_api_key() -> str:
    for key in USDA_ENV_KEYS:
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    return ""


# ---------------------------------------------------------------- targets
def applied_targets_from_record(rec: Optional[dict]) -> dict:
    """Applied kcal / macros / fiber / sugar. No defaults, no coaching targets."""
    from .agent_read import build_targets

    if not isinstance(rec, dict):
        raise RecipeImportError(
            "Applied nutrition targets are unavailable.",
            error=TARGETS_UNAVAILABLE,
            status=409,
        )
    built, _as_of = build_targets(rec)
    payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
    kcal = _as_float(payload.get("calories"))
    if kcal is None:
        kcal = _as_float(built.get("kcal"))
    macros = built.get("macros") if isinstance(built.get("macros"), dict) else {}
    protein = _as_float(payload.get("protein_g"))
    if protein is None:
        protein = _as_float(macros.get("protein_g"))
    carbs = _as_float(payload.get("carbs_g"))
    if carbs is None:
        carbs = _as_float(macros.get("carbs_g"))
    fat = _as_float(payload.get("fat_g"))
    if fat is None:
        fat = _as_float(macros.get("fat_g"))
    if None in (kcal, protein, carbs, fat) or kcal <= 0:
        raise RecipeImportError(
            "Applied nutrition targets are unavailable.",
            error=TARGETS_UNAVAILABLE,
            status=409,
        )
    fiber = _as_float(payload.get("fiber_g"))
    if fiber is None:
        fiber = _as_float(macros.get("fiber_g"))
    sugar = _as_float(payload.get("sugar_g"))
    if sugar is None:
        sugar = _as_float(macros.get("sugar_g"))
    return {
        "calories": kcal,
        "protein_g": protein,
        "carbs_g": carbs,
        "fat_g": fat,
        "fiber_g": fiber,
        "sugar_g": sugar,
        "source": rec.get("source"),
        "updated_at": rec.get("updated_at") or built.get("updated_at"),
    }


def load_applied_targets(user_id: str = "") -> dict:
    """Live Turso targets only. File seed and default tables are unavailable."""
    from .agent_read import read_targets_record

    rec = read_targets_record(user_id)
    source = str((rec or {}).get("source") or "")
    if source != "turso":
        raise RecipeImportError(
            "Applied nutrition targets are unavailable.",
            error=TARGETS_UNAVAILABLE,
            status=409,
        )
    return applied_targets_from_record(rec)


# ---------------------------------------------------------------- fetch / SSRF
def _host_ips(hostname: str) -> List[str]:
    host = (hostname or "").strip().strip("[]")
    if not host:
        return []
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    found: List[str] = []
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link") from exc
    for info in infos:
        addr = info[4][0]
        if addr not in found:
            found.append(addr)
    return found


def _ip_blocked(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_public_http_url(url: str) -> str:
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link")
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link")
    for addr in _host_ips(host):
        if _ip_blocked(addr):
            raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link")
    return raw


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def fetch_public_url(
    url: str,
    *,
    opener: Optional[Callable] = None,
    timeout: float = FETCH_TIMEOUT_S,
) -> str:
    """GET a public http(s) page. Private hops and blocked statuses fail closed."""
    current = assert_public_http_url(url)
    open_url = opener or _default_open
    for _ in range(MAX_REDIRECTS + 1):
        try:
            status, headers, body, location = open_url(current, timeout)
        except RecipeImportError:
            raise
        except HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location") if exc.headers else None
                status, headers, body = exc.code, exc.headers, b""
            elif exc.code in (401, 403, 404, 429, 451) or exc.code >= 500:
                raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link") from exc
            else:
                raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link") from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link") from exc
        if status in (301, 302, 303, 307, 308):
            nxt = urljoin(current, str(location or (headers or {}).get("Location") or ""))
            try:
                current = assert_public_http_url(nxt)
            except RecipeImportError as exc:
                raise RecipeImportError(
                    BLOCKED_MESSAGE,
                    error="ssrf_blocked",
                    status=400,
                ) from exc
            continue
        if status >= 400 or not body:
            raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link")
        if isinstance(body, bytes):
            text = body[:MAX_FETCH_BYTES].decode("utf-8", errors="replace")
        else:
            text = str(body)[:MAX_FETCH_BYTES]
        if not text.strip():
            raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link")
        return text
    raise RecipeImportError(BLOCKED_MESSAGE, error="blocked_link")


def _default_open(url: str, timeout: float) -> Tuple[int, dict, bytes, Optional[str]]:
    req = Request(url, headers={"User-Agent": "FitDashRecipeImport/1.0"})
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            headers = {k: v for k, v in (resp.headers.items() if resp.headers else [])}
            body = resp.read(MAX_FETCH_BYTES + 1)
            return status, headers, body, headers.get("Location")
    except HTTPError as exc:
        headers = {k: v for k, v in (exc.headers.items() if exc.headers else [])}
        return int(exc.code), headers, b"", headers.get("Location")


# ---------------------------------------------------------------- extract
class _JSONLDParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._capture = False
        self._buf: List[str] = []
        self.blocks: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "script":
            return
        attr = {str(k).lower(): str(v or "") for k, v in attrs}
        if "ld+json" in attr.get("type", "").lower():
            self._capture = True
            self._buf = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._capture:
            self.blocks.append("".join(self._buf))
            self._capture = False
            self._buf = []

    def handle_data(self, data):
        if self._capture:
            self._buf.append(data)


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self.parts: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in {"script", "style", "noscript"}:
            self._skip += 1
        if tag.lower() in {"p", "br", "li", "div", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1
        if tag.lower() in {"p", "li", "div", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _walk_jsonld(node: Any) -> List[dict]:
    found: List[dict] = []
    if isinstance(node, list):
        for item in node:
            found.extend(_walk_jsonld(item))
        return found
    if not isinstance(node, dict):
        return found
    types = node.get("@type") or node.get("type") or ""
    labels = [types] if isinstance(types, str) else list(types or [])
    if any(str(t).lower() == "recipe" for t in labels):
        found.append(node)
    for key in ("@graph", "graph", "itemListElement"):
        if key in node:
            found.extend(_walk_jsonld(node.get(key)))
    return found


def extract_jsonld_recipe(html: str) -> Optional[dict]:
    parser = _JSONLDParser()
    try:
        parser.feed(html or "")
    except Exception:
        return None
    for block in parser.blocks:
        try:
            data = json.loads(block)
        except (TypeError, json.JSONDecodeError):
            continue
        recipes = _walk_jsonld(data)
        if recipes:
            return _recipe_from_jsonld(recipes[0])
    return None


def _text_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    out: List[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                text = str(item.get("text") or item.get("name") or "").strip()
                if text:
                    out.append(text)
                elif item.get("itemListElement"):
                    out.extend(_text_list(item.get("itemListElement")))
    return out


def _yield_servings(raw: Any) -> float:
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        n = float(raw)
        return n if n > 0 else 1.0
    text = str(raw or "")
    match = re.search(r"(\d+(?:\.\d+)?)", text)
    if match:
        n = float(match.group(1))
        return n if n > 0 else 1.0
    return 1.0


def _recipe_from_jsonld(node: dict) -> dict:
    ingredients = _text_list(node.get("recipeIngredient") or node.get("ingredients"))
    steps = _text_list(node.get("recipeInstructions") or node.get("instructions"))
    return {
        "name": clean_recipe_name(node.get("name")),
        "yield_servings": _yield_servings(node.get("recipeYield") or node.get("yield")),
        "ingredient_lines": ingredients,
        "instructions": steps,
    }


def html_to_text(html: str) -> str:
    parser = _TextParser()
    try:
        parser.feed(html or "")
    except Exception:
        return re.sub(r"<[^>]+>", " ", html or "")
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_qty(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    text = raw.strip()
    mixed = re.match(r"^(\d+)\s+(\d+)/(\d+)$", text)
    if mixed:
        den = float(mixed.group(3))
        if den == 0:
            return None
        return float(mixed.group(1)) + float(mixed.group(2)) / den
    frac = re.match(r"^(\d+)/(\d+)$", text)
    if frac:
        den = float(frac.group(2))
        if den == 0:
            return None
        return float(frac.group(1)) / den
    return _as_float(text)


def strip_ingredient_prefix(line: str) -> str:
    text = str(line or "").strip()
    prev = None
    while text and text != prev:
        prev = text
        text = _PREFIX_RE.sub("", text).strip()
        text = text.lstrip("-*•·▢☐□").strip()
    return text.rstrip(" .…")


def first_alternative(text: str) -> str:
    parts = _OR_SPLIT_RE.split(str(text or "").strip(), maxsplit=1)
    return parts[0].strip() if parts else str(text or "").strip()


def grams_from_amount(qty: Optional[float], unit: str, name: str) -> Tuple[Optional[float], bool]:
    """Return (grams, estimated). Count/volume conversions are estimated."""
    if qty is None or qty <= 0:
        return None, True
    token = (unit or "").strip().lower()
    food = (name or "").lower()
    if token in ("g", "gram", "grams"):
        return qty, False
    if token in _UNIT_GRAMS:
        grams = qty * _UNIT_GRAMS[token]
        estimated = token not in {"g", "gram", "grams", "kg"}
        if token in {"cup", "cups"}:
            for keys, cup_g in _CUP_OVERRIDES:
                if any(k in food for k in keys):
                    grams = qty * cup_g
                    break
        return round(grams, 1), estimated
    if not token:
        # Count × piece weight once. A pantry serving_g is the macro basis,
        # not a second grams multiplier, and "large" is already in the piece
        # weight rather than an extra factor on top of serving_g.
        for keys, each_g in _PIECE_GRAMS:
            if any(k in food for k in keys):
                return round(qty * each_g, 1), True
        for keys, each_g in _COUNT_GRAMS:
            if any(k in food for k in keys):
                return round(qty * each_g, 1), True
        try:
            from .grocery_list import PACKS

            for iid, pack in PACKS.items():
                if not isinstance(pack, tuple) or len(pack) < 2:
                    continue
                kind, each_g = pack[0], pack[1]
                if kind == "each" and iid.replace("-", " ") in food:
                    return round(qty * float(each_g), 1), True
        except Exception:
            pass
        return None, True
    return None, True


def _looks_like_ingredient_line(line: str) -> bool:
    text = strip_ingredient_prefix(line)
    match = _LINE_RE.match(text)
    if not match:
        return False
    return bool(match.group("qty") or match.group("unit"))


def line_is_optional(text: str) -> bool:
    blob = str(text or "").lower()
    return any(cue in blob for cue in _OPTIONAL_CUES)


_HASHTAG_RE = re.compile(r"(?<!\w)#\w+", re.UNICODE)


def clean_recipe_name(name: Any) -> str:
    """Drop hashtags and collapse whitespace. Empty names become the import fallback."""
    text = _HASHTAG_RE.sub(" ", str(name or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text or "Imported recipe"


def parse_ingredient_line(line: str) -> dict:
    raw = str(line or "").strip()
    text = first_alternative(strip_ingredient_prefix(raw))
    match = _LINE_RE.match(text)
    qty = _parse_qty(match.group("qty") if match else None)
    unit = (match.group("unit") if match else "") or ""
    name = (match.group("name") if match else text).strip(" ,.-")
    grams, estimated = grams_from_amount(qty, unit, name)
    optional = grams is None and line_is_optional(raw)
    return {
        "raw": raw,
        "name": name or text,
        "qty": qty,
        "unit": unit or None,
        "grams": grams,
        "grams_estimated": estimated or grams is None,
        "optional": optional,
    }


def parse_plain_recipe_text(text: str) -> Optional[dict]:
    blob = str(text or "").strip()
    if not blob:
        return None
    lines = [ln.strip() for ln in blob.splitlines()]
    name = ""
    ingredients: List[str] = []
    steps: List[str] = []
    mode = ""
    yield_servings = 1.0
    for ln in lines:
        if not ln:
            continue
        low = ln.lower().rstrip(":")
        if low in {"ingredients", "ingredient"}:
            mode = "ing"
            continue
        if low in {"instructions", "instruction", "method", "directions", "steps"}:
            mode = "steps"
            continue
        yld = re.search(r"(?:serves|yield|makes)\s*:?\s*(\d+(?:\.\d+)?)", ln, re.I)
        if yld:
            yield_servings = float(yld.group(1)) or 1.0
            continue
        if not name and mode == "" and not _looks_like_ingredient_line(ln):
            name = clean_recipe_name(ln)
            continue
        if mode == "steps" or (mode == "" and re.match(r"^\d+[\).]", ln)):
            steps.append(re.sub(r"^\d+[\).]\s*", "", ln))
            continue
        if mode == "ing" or _looks_like_ingredient_line(ln):
            ingredients.append(ln)
            mode = mode or "ing"
    if not ingredients:
        return None
    if not steps:
        steps = ["Cook the listed ingredients together until they are one dish."]
    return {
        "name": clean_recipe_name(name),
        "yield_servings": yield_servings if yield_servings > 0 else 1.0,
        "ingredient_lines": ingredients,
        "instructions": steps,
    }


def parse_recipe_with_llm(
    text: str,
    *,
    user_id: str = "",
    chat: Optional[Callable] = None,
    timeout: Optional[float] = None,
) -> dict:
    from .grok_ask import GrokAskError, chat_completions

    caller = chat or chat_completions
    prompt = (
        "Extract a recipe as JSON only with keys name, yield_servings, "
        "ingredients (array of strings with amounts), instructions (array of strings). "
        "Do not invent ingredients.\n\n"
        + (text or "")[:12000]
    )
    kwargs = {
        "max_tokens": 1200,
        "temperature": 0.1,
        "user_id": user_id or None,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    try:
        result = caller(
            [{"role": "user", "content": prompt}],
            **kwargs,
        )
    except GrokAskError as exc:
        raise RecipeImportError(
            str(exc) or "Recipe parse is unavailable.",
            error=getattr(exc, "kind", "") or "llm_parse_failed",
            status=int(getattr(exc, "status", 0) or 502),
        ) from exc
    answer = ""
    if isinstance(result, dict):
        answer = str(result.get("answer") or "")
    else:
        answer = str(result or "")
    blob = answer.strip()
    if blob.startswith("```"):
        blob = re.sub(r"^```(?:json)?", "", blob).strip()
        blob = re.sub(r"```$", "", blob).strip()
    try:
        data = json.loads(blob)
    except json.JSONDecodeError as exc:
        parsed = parse_plain_recipe_text(answer)
        if parsed:
            return parsed
        raise RecipeImportError(
            "Could not parse the recipe. Paste the recipe text or a screenshot.",
            error="unreadable",
        ) from exc
    if not isinstance(data, dict):
        raise RecipeImportError(
            "Could not parse the recipe. Paste the recipe text or a screenshot.",
            error="unreadable",
        )
    ingredients = _text_list(data.get("ingredients") or data.get("ingredient_lines"))
    steps = _text_list(data.get("instructions") or data.get("steps"))
    if not ingredients:
        raise RecipeImportError(
            "Could not parse the recipe. Paste the recipe text or a screenshot.",
            error="unreadable",
        )
    return {
        "name": clean_recipe_name(data.get("name")),
        "yield_servings": _yield_servings(data.get("yield_servings") or data.get("servings")),
        "ingredient_lines": ingredients,
        "instructions": steps
        or ["Cook the listed ingredients together until they are one dish."],
    }


def extract_recipe(
    *,
    html: str = "",
    text: str = "",
    user_id: str = "",
    chat: Optional[Callable] = None,
) -> Tuple[dict, str, str]:
    """Return (parsed, stage, raw_extract). JSON-LD, then text, then LLM."""
    if html:
        jsonld = extract_jsonld_recipe(html)
        if jsonld and jsonld.get("ingredient_lines"):
            return jsonld, "jsonld", html[:MAX_FETCH_BYTES]
        page_text = html_to_text(html)
        parsed = parse_plain_recipe_text(page_text)
        if parsed:
            return parsed, "page_text", page_text
        llm = parse_recipe_with_llm(page_text or html, user_id=user_id, chat=chat)
        return llm, "llm", page_text or html[:MAX_FETCH_BYTES]
    parsed = parse_plain_recipe_text(text)
    if parsed:
        return parsed, "plain_text", text
    llm = parse_recipe_with_llm(text, user_id=user_id, chat=chat)
    return llm, "llm", text


# ---------------------------------------------------------------- match / USDA
_MATCH_DROP = frozenset(
    {
        "large",
        "medium",
        "small",
        "pure",
        "fresh",
        "organic",
        "ripe",
        "chopped",
        "diced",
        "minced",
        "sliced",
        "raw",
        "cooked",
        "whole",
        "boneless",
        "skinless",
        "unsalted",
        "salted",
        "extra",
        "virgin",
    }
)
_MATCH_SYNONYMS = {
    "egg": "whole egg",
    "eggs": "whole egg",
    "whole egg": "whole egg",
    "whole eggs": "whole egg",
}


def _singular_token(token: str) -> str:
    if len(token) > 3 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def normalize_match_name(name: str) -> str:
    """Drop size/quality words and plurals so caption names can match pantry rows."""
    tokens = [_singular_token(tok) for tok in _norm_name(name).split() if tok]
    kept = [tok for tok in tokens if tok not in _MATCH_DROP]
    text = " ".join(kept).strip()
    return _MATCH_SYNONYMS.get(text, text)


def _inventory_rows(inventory: Optional[dict]) -> List[dict]:
    ings = (inventory or {}).get("ingredients") if isinstance(inventory, dict) else None
    if not isinstance(ings, list):
        return []
    return [row for row in ings if isinstance(row, dict)]


def match_pantry_or_nourish(
    name: str,
    inventory: Optional[dict],
    nourish_foods: Optional[Sequence[dict]] = None,
) -> Tuple[Optional[dict], str]:
    want = normalize_match_name(name)
    if not want:
        return None, ""
    want_tokens = set(want.split())
    best = None
    best_score = 0
    for row in _inventory_rows(inventory):
        have = normalize_match_name(str(row.get("name") or ""))
        iid = normalize_match_name(str(row.get("id") or "").replace("-", " "))
        have_tokens = set(have.split()) if have else set()
        iid_tokens = set(iid.split()) if iid else set()
        score = 0
        if want == have or want == iid:
            score = 100
        elif have_tokens and (want_tokens <= have_tokens or have_tokens <= want_tokens):
            # "egg white" must not collapse onto "whole egg".
            if "white" in want_tokens or "white" in have_tokens:
                if ("white" in want_tokens) != ("white" in have_tokens):
                    score = 0
                else:
                    score = 80
            else:
                score = 80
        elif iid_tokens and (want_tokens <= iid_tokens or iid_tokens <= want_tokens):
            score = 70
        if score > best_score:
            best = row
            best_score = score
    if best is not None and best_score >= 70:
        return dict(best), "matched"
    for food in nourish_foods or []:
        if not isinstance(food, dict):
            continue
        have = normalize_match_name(str(food.get("name") or ""))
        iid = normalize_match_name(str(food.get("id") or "").replace("-", " "))
        have_tokens = set(have.split()) if have else set()
        if want == have or want == iid or (
            have_tokens and (want_tokens <= have_tokens or have_tokens <= want_tokens)
            and (("white" in want_tokens) == ("white" in have_tokens))
        ):
            return dict(food), "matched"
    return None, ""


def _nourish_foods() -> List[dict]:
    from .recipe_store import load_nourish_doc

    foods = load_nourish_doc().get("foods") or []
    return [f for f in foods if isinstance(f, dict)]


def _macro_value(row: Optional[dict], key: str) -> Optional[float]:
    if not isinstance(row, dict) or key not in row:
        return None
    if row.get(key) is None or row.get(key) == "":
        return None
    return _as_float(row.get(key))


def usda_food_to_ingredient(food: dict, name: str) -> dict:
    """Map a FoodData Central food (nutrients per 100 g) onto a pantry-shaped row."""
    nutrients = {}
    for item in food.get("foodNutrients") or []:
        if not isinstance(item, dict):
            continue
        nid = item.get("nutrientId") or item.get("id")
        key = None
        try:
            key = _USDA_NUTRIENT.get(int(nid)) if nid not in (None, "") else None
        except (TypeError, ValueError):
            key = None
        if not key:
            key = _USDA_NUMBER.get(str(item.get("nutrientNumber") or "").strip())
        if not key:
            continue
        val = _as_float(item.get("value") if "value" in item else item.get("amount"))
        if val is None:
            continue
        nutrients[key] = val
    row = {
        "id": _slug(name),
        "name": name,
        "serving_g": 100.0,
        "serving_label": "100g",
        "fdc_id": food.get("fdcId") or food.get("fdc_id"),
        "category": "other",
    }
    for key in FIT_KEYS:
        if key in nutrients:
            row[key] = nutrients[key]
    return row


def lookup_usda(
    name: str,
    *,
    api_key: str = "",
    search: Optional[Callable] = None,
) -> Optional[dict]:
    key = (api_key or usda_api_key()).strip()
    if search is None and not key:
        return None
    if search is not None:
        food = search(name)
        if isinstance(food, list):
            return _best_usda_food(food, name)
        if isinstance(food, dict):
            if food.get("description") and not _usda_food_confident(food, name):
                return None
            return food
        return None
    from urllib.parse import urlencode
    from urllib.request import urlopen

    qs = urlencode({"query": name, "pageSize": 25, "api_key": key})
    try:
        with urlopen(f"{USDA_SEARCH_URL}?{qs}", timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    foods = payload.get("foods") if isinstance(payload, dict) else None
    if not isinstance(foods, list) or not foods:
        return None
    return _best_usda_food(foods, name)


def _usda_macro_count(food: dict) -> int:
    row = usda_food_to_ingredient(food, str(food.get("description") or "food"))
    return sum(1 for key in _USDA_MACRO_KEYS if _macro_value(row, key) is not None)


def _usda_tokens(text: str) -> set:
    return {tok for tok in re.findall(r"[a-z0-9]+", str(text or "").lower()) if tok}


def _usda_singular_tokens(text: str) -> set:
    return {_singular_token(tok) for tok in _usda_tokens(text)}


def _usda_head_nouns(name: str) -> List[str]:
    heads = []
    for tok in _usda_singular_tokens(name):
        if tok in _USDA_STATE_WORDS or tok in heads:
            continue
        heads.append(tok)
    return heads


def _usda_query_wants_cooked(name: str) -> bool:
    return bool(_usda_tokens(name) & _USDA_COOKED_WORDS)


def usda_lookup_name(name: str, nutrition: Optional[dict] = None) -> str:
    """Include a cooked serving label so a cooked pantry row does not take raw USDA."""
    label = str((nutrition or {}).get("serving_label") or "")
    if _usda_query_wants_cooked(label) and not _usda_query_wants_cooked(name):
        return f"cooked {name}".strip()
    return name


def _usda_food_confident(food: dict, name: str) -> bool:
    """True when the USDA row is a confident match for this query."""
    if not isinstance(food, dict):
        return False
    desc = str(food.get("description") or "")
    if not desc:
        return False
    desc_tokens = _usda_singular_tokens(desc)
    desc_raw = _usda_tokens(desc)
    query_tokens = _usda_singular_tokens(name)
    query_raw = _usda_tokens(name)
    heads = _usda_head_nouns(name)
    if not heads or any(head not in desc_tokens for head in heads):
        return False
    for part in _USDA_PART_WORDS:
        if (part in desc_tokens or part in desc_raw) and part not in query_tokens and part not in query_raw:
            return False
    if _usda_query_wants_cooked(name):
        if not (desc_tokens & _USDA_COOKED_WORDS):
            return False
        if "raw" in desc_tokens and not (desc_tokens & _USDA_COOKED_WORDS):
            return False
    if str(food.get("dataType") or "") == "Branded":
        if any(tok not in desc_tokens for tok in query_tokens):
            return False
        extra = desc_tokens - query_tokens - _USDA_STATE_WORDS
        if extra:
            return False
    return True


def _best_usda_food(foods: Sequence[Any], name: str) -> Optional[dict]:
    """Prefer a confident Foundation or SR Legacy hit.

    USDA search ranks branded and processed rows first. "banana" must not land
    on dried banana, and a weak branded or wrong-part hit is skipped.
    """
    query_tokens = _usda_tokens(name)
    want = set(normalize_match_name(name).split())
    wants_cooked = _usda_query_wants_cooked(name)
    ranked = []
    for food in foods:
        if not isinstance(food, dict):
            continue
        if food.get("description") and not _usda_food_confident(food, name):
            continue
        desc = str(food.get("description") or "")
        desc_tokens = _usda_tokens(desc)
        have = set(normalize_match_name(desc).split())
        overlap = len(want & have) if want else 0
        macros = _usda_macro_count(food)
        preferred = 1 if str(food.get("dataType") or "") in _USDA_PREFERRED_TYPES else 0
        penalty = sum(
            1
            for word in _USDA_PENALTY_WORDS
            if word in desc_tokens and word not in query_tokens
        )
        extra = len(_usda_singular_tokens(desc) - _usda_singular_tokens(name) - _USDA_STATE_WORDS)
        if wants_cooked:
            state_bonus = 1 if desc_tokens & _USDA_COOKED_WORDS else 0
        else:
            state_bonus = 1 if (("raw" in desc_tokens or "fresh" in desc_tokens) and penalty == 0) else 0
        ranked.append(
            (
                preferred,
                -penalty,
                state_bonus,
                -extra,
                overlap,
                macros == len(_USDA_MACRO_KEYS),
                macros,
                food,
            )
        )
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[:7], reverse=True)
    return ranked[0][7]


def _scale_usda_to_serving(per_100: Optional[float], serving_g: Optional[float]) -> Optional[float]:
    if per_100 is None or serving_g is None or serving_g <= 0:
        return None
    scaled = Decimal(str(per_100)) * Decimal(str(serving_g)) / Decimal("100")
    return float(scaled.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def fiber_sugar_usda_match(
    name: str,
    serving_g: Optional[float],
    *,
    usda_search: Optional[Callable] = None,
    api_key: str = "",
) -> dict:
    """Look up USDA fiber/sugar and scale them to serving_g. No gram serving skips."""
    serving = _as_float(serving_g)
    info = {
        "name": name,
        "serving_g": serving,
        "food": None,
        "description": None,
        "data_type": None,
        "fdc_id": None,
        "per_100": {"fiber_g": None, "sugar_g": None},
        "scaled": {"fiber_g": None, "sugar_g": None},
        "reason": "",
    }
    if serving is None or serving <= 0:
        info["reason"] = "no gram serving"
        return info
    food = lookup_usda(name, api_key=api_key, search=usda_search)
    if not food:
        info["reason"] = "no confident match"
        return info
    mapped = usda_food_to_ingredient(food, name)
    info["food"] = food
    info["description"] = food.get("description")
    info["data_type"] = food.get("dataType")
    info["fdc_id"] = food.get("fdcId") or food.get("fdc_id")
    for key in ("fiber_g", "sugar_g"):
        per_100 = _macro_value(mapped, key)
        info["per_100"][key] = per_100
        info["scaled"][key] = _scale_usda_to_serving(per_100, serving)
    return info


def fill_missing_fiber_sugar(
    nutrition: Optional[dict],
    name: str,
    *,
    usda_search: Optional[Callable] = None,
    api_key: str = "",
) -> dict:
    """Fill only missing fiber_g and sugar_g from USDA, scaled to serving_g.

    Never overwrite a stored value. No gram serving, or no confident USDA match,
    leaves the field unknown.
    """
    out = dict(nutrition) if isinstance(nutrition, dict) else {}
    missing = [key for key in ("fiber_g", "sugar_g") if _macro_value(out, key) is None]
    if not missing:
        return out
    lookup_name = usda_lookup_name(name, out)
    match = fiber_sugar_usda_match(
        lookup_name,
        out.get("serving_g"),
        usda_search=usda_search,
        api_key=api_key,
    )
    for key in missing:
        val = match["scaled"].get(key)
        if val is not None:
            out[key] = val
    return out


def _line_needs_nutrition(line: dict) -> bool:
    if line.get("optional"):
        return False
    if _as_float(line.get("grams_batch")) is None:
        return False
    nutrition = line.get("nutrition") if isinstance(line.get("nutrition"), dict) else {}
    return not any(_macro_value(nutrition, key) is not None for key in FIT_KEYS)


def estimate_nutrition_with_llm(
    names: Sequence[str],
    *,
    user_id: str = "",
    chat: Optional[Callable] = None,
    timeout: Optional[float] = None,
) -> Dict[str, dict]:
    """One batched per-100 g estimate. Missing values stay absent, never 0-filled."""
    wanted = [str(n).strip() for n in names if str(n).strip()]
    if not wanted:
        return {}
    from .grok_ask import GrokAskError, chat_completions

    caller = chat or chat_completions
    prompt = (
        "Return JSON only: an object whose keys are the ingredient names below. "
        "Each value is per 100 g with keys calories, protein_g, carbs_g, fat_g, "
        "fiber_g, sugar_g. Use null when a value is unknown. Do not use 0 for unknown.\n"
        + json.dumps(wanted)
    )
    kwargs = {
        "max_tokens": 800,
        "temperature": 0.1,
        "user_id": user_id or None,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    try:
        result = caller([{"role": "user", "content": prompt}], **kwargs)
    except (GrokAskError, RecipeImportError, TypeError, ValueError):
        return {}
    except Exception:
        return {}
    answer = str((result or {}).get("answer") if isinstance(result, dict) else result or "")
    blob = answer.strip()
    if blob.startswith("```"):
        blob = re.sub(r"^```(?:json)?", "", blob).strip()
        blob = re.sub(r"```$", "", blob).strip()
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, dict] = {}
    for name in wanted:
        row = data.get(name)
        if not isinstance(row, dict):
            # Allow a case-insensitive key match.
            for key, val in data.items():
                if str(key).strip().lower() == name.lower() and isinstance(val, dict):
                    row = val
                    break
        if not isinstance(row, dict):
            continue
        nutrition = {"serving_g": 100.0}
        any_macro = False
        for key in FIT_KEYS:
            val = _as_float(row.get(key))
            if val is None:
                continue
            nutrition[key] = val
            any_macro = True
        if any_macro:
            out[name] = nutrition
    return out


def apply_llm_nutrition_estimates(
    lines: List[dict],
    *,
    user_id: str = "",
    chat: Optional[Callable] = None,
    timeout: Optional[float] = None,
    usda_search: Optional[Callable] = None,
) -> List[dict]:
    """When USDA is unavailable, fill unmatched lines with one LLM estimate call."""
    if usda_search is not None or usda_api_key():
        return lines
    pending = [line for line in lines if _line_needs_nutrition(line)]
    if not pending:
        return lines
    names = []
    for line in pending:
        label = str(line.get("name") or line.get("raw") or "").strip()
        if label and label not in names:
            names.append(label)
    estimates = estimate_nutrition_with_llm(
        names, user_id=user_id, chat=chat, timeout=timeout
    )
    if not estimates:
        return lines
    for line in lines:
        if not _line_needs_nutrition(line):
            continue
        label = str(line.get("name") or line.get("raw") or "").strip()
        nutrition = estimates.get(label)
        if not nutrition:
            continue
        merged = dict(line.get("nutrition") or {})
        merged.update(nutrition)
        line["nutrition"] = merged
        line["match"] = "estimated"
        line["source"] = "llm_estimate"
        line["grams_estimated"] = True
    return lines


def resolve_ingredient_line(
    parsed_line: dict,
    inventory: Optional[dict],
    *,
    nourish_foods: Optional[Sequence[dict]] = None,
    usda_search: Optional[Callable] = None,
    api_key: str = "",
) -> dict:
    name = str(parsed_line.get("name") or parsed_line.get("raw") or "").strip()
    grams = _as_float(parsed_line.get("grams"))
    matched, flag = match_pantry_or_nourish(name, inventory, nourish_foods)
    nutrition = matched
    source_flag = flag
    usda_food = None
    if nutrition is None:
        usda_food = lookup_usda(name, api_key=api_key, search=usda_search)
        if usda_food:
            nutrition = usda_food_to_ingredient(usda_food, name)
            source_flag = "usda"
        else:
            nutrition = {"id": _slug(name), "name": name}
            source_flag = "estimated"
    else:
        lookup_name = usda_lookup_name(str(nutrition.get("name") or name), nutrition)
        nutrition = fill_missing_fiber_sugar(
            nutrition, lookup_name, usda_search=usda_search, api_key=api_key
        )
    iid = str((nutrition or {}).get("id") or _slug(name)).strip()
    pantry_row = None
    for row in _inventory_rows(inventory):
        if str(row.get("id") or "") == iid or _norm_name(str(row.get("name") or "")) == _norm_name(
            str((nutrition or {}).get("name") or name)
        ):
            pantry_row = row
            break
    line = {
        "ingredient_id": iid,
        "name": str((nutrition or {}).get("name") or name),
        "raw": parsed_line.get("raw") or name,
        "grams_batch": grams,
        "grams_estimated": bool(parsed_line.get("grams_estimated") or grams is None),
        "optional": bool(parsed_line.get("optional")),
        "match": source_flag,
        "new_ingredient": pantry_row is None,
        "nutrition": {
            k: (nutrition or {}).get(k) if k == "serving_label" else _macro_value(nutrition, k)
            for k in list(FIT_KEYS) + ["serving_g", "serving_label", "sodium_mg"]
        },
    }
    if pantry_row is not None:
        line["pantry"] = pantry_check_line(pantry_row, grams)
    else:
        line["pantry"] = {
            "status": "new",
            "qty": None,
            "unit": None,
            "pantry_deducted_g": None,
        }
    return line


def _pantry_qty(ing: dict) -> Optional[float]:
    for key in _QTY_KEYS:
        if key not in ing:
            continue
        n = _as_float(ing.get(key))
        if n is None:
            if ing.get(key) not in (None, ""):
                return None
            continue
        return n if n >= 0 else None
    return None


def pantry_check_line(ing: dict, grams_needed: Optional[float]) -> dict:
    """Never subtract a unitless pantry qty from recipe grams."""
    qty = _pantry_qty(ing)
    unit = ing.get("unit")
    unit_txt = str(unit).strip() if unit not in (None, "") else ""
    if qty is not None and not unit_txt:
        return {
            "status": "check",
            "qty": qty,
            "unit": None,
            "pantry_deducted_g": None,
            "reason": "have (qty unknown unit), check",
        }
    deducted = None
    status = "ok"
    if qty is not None and unit_txt.lower() in {"g", "gram", "grams"} and grams_needed:
        deducted = min(float(grams_needed), float(qty))
        status = "ok"
    elif qty is None:
        status = "check"
    return {
        "status": status,
        "qty": qty,
        "unit": unit_txt or None,
        "pantry_deducted_g": deducted,
    }


# ---------------------------------------------------------------- macros / fit
def macro_basis_g(nutrition: Optional[dict]) -> Optional[float]:
    """Gram basis the stored macros are per.

    A pantry row can gain a piece serving_g such as banana 118 while its macros
    and serving_label are still per 100 g. Scaling those macros by 118 understates
    the food and makes target fitting inflate the recipe grams.
    """
    if not isinstance(nutrition, dict):
        return None
    label = str(nutrition.get("serving_label") or "").lower().replace(" ", "")
    if label.startswith("100g"):
        return 100.0
    return _as_float(nutrition.get("serving_g"))


def _scale_nutrient(per_serving_g: Optional[float], grams: Optional[float], serving_g: Optional[float]) -> Optional[float]:
    if per_serving_g is None or grams is None or not serving_g:
        return None
    return per_serving_g * (grams / serving_g)


def line_macros_honest(line: dict, nutrition: Optional[dict], yield_servings: float) -> dict:
    """Per-serving macros. Missing nutrients stay None, never 0."""
    from .recipe_store import _line_macros

    yld = yield_servings if yield_servings > 0 else 1.0
    honest = _line_macros(line, nutrition, yld, honest_missing=True)
    return honest


def compute_preview_macros(lines: Sequence[dict], yield_servings: float) -> dict:
    yld = yield_servings if yield_servings > 0 else 1.0
    per: Dict[str, Optional[float]] = {k: 0.0 for k in FIT_KEYS}
    missing: List[str] = []
    missing_lines: List[dict] = []
    estimated = False
    resolved = []
    contributed = 0
    incomplete = False
    for line in lines:
        nutrition = line.get("nutrition") if isinstance(line.get("nutrition"), dict) else {}
        serving_g = macro_basis_g(nutrition) or _as_float(nutrition.get("serving_g"))
        grams_batch = _as_float(line.get("grams_batch"))
        optional = bool(line.get("optional"))
        grams_serving = round(grams_batch / yld, 1) if grams_batch else None
        macros = {}
        line_missing = []
        if optional:
            for key in FIT_KEYS:
                macros[key] = None
        elif grams_batch is None:
            incomplete = True
            missing_lines.append(
                {
                    "ingredient_id": line.get("ingredient_id"),
                    "name": line.get("name"),
                    "raw": line.get("raw"),
                    "reason": "grams_unknown",
                }
            )
            for key in FIT_KEYS:
                macros[key] = None
                line_missing.append(key)
                if key not in missing:
                    missing.append(key)
        else:
            has_nutrition = any(_macro_value(nutrition, key) is not None for key in FIT_KEYS)
            if not has_nutrition or not serving_g:
                incomplete = True
                reason = "no_nutrition_match" if not has_nutrition else "serving_g_unknown"
                missing_lines.append(
                    {
                        "ingredient_id": line.get("ingredient_id"),
                        "name": line.get("name"),
                        "raw": line.get("raw"),
                        "reason": reason,
                    }
                )
                for key in FIT_KEYS:
                    macros[key] = None
                    line_missing.append(key)
                    if key not in missing:
                        missing.append(key)
                    per[key] = None
            else:
                contributed += 1
                line_incomplete = False
                for key in FIT_KEYS:
                    val = _macro_value(nutrition, key)
                    scaled = _scale_nutrient(val, grams_serving, serving_g)
                    macros[key] = None if scaled is None else round(scaled, 1)
                    if scaled is None:
                        line_missing.append(key)
                        if key not in missing:
                            missing.append(key)
                        per[key] = None
                        incomplete = True
                        line_incomplete = True
                    elif per[key] is not None:
                        per[key] = round(float(per[key]) + scaled, 1)
                if line_incomplete:
                    missing_lines.append(
                        {
                            "ingredient_id": line.get("ingredient_id"),
                            "name": line.get("name"),
                            "raw": line.get("raw"),
                            "reason": "missing_macros",
                            "missing_macros": list(line_missing),
                        }
                    )
        if (
            line.get("match") in {"estimated", "llm_estimate"}
            or line.get("source") == "llm_estimate"
            or line.get("grams_estimated")
            or (grams_batch and not serving_g and not optional)
        ):
            estimated = True
        row = dict(line)
        row["grams_per_serving"] = grams_serving
        row["macros_per_serving"] = macros
        row["missing_macros"] = line_missing
        resolved.append(row)
    if contributed == 0:
        for key in FIT_KEYS:
            per[key] = None
        incomplete = True
    if incomplete and not missing_lines:
        for row in resolved:
            if row.get("optional"):
                continue
            missing_lines.append(
                {
                    "ingredient_id": row.get("ingredient_id"),
                    "name": row.get("name"),
                    "raw": row.get("raw"),
                    "reason": "incomplete_totals",
                }
            )
    batch = {}
    for key in FIT_KEYS:
        batch[key] = None if per[key] is None else round(float(per[key]) * yld, 1)
    return {
        "ingredients": resolved,
        "macros_per_serving": per,
        "macros_batch": batch,
        "missing_macros": missing,
        "missing_lines": missing_lines,
        "incomplete": incomplete,
        "estimated": estimated,
        "yield_servings": yld,
    }


def _meal_budget(targets: dict, slot: str = "") -> dict:
    share = SLOT_SHARE.get(str(slot or "").strip().lower(), DEFAULT_MEAL_SHARE)
    out = {}
    for key in FIT_KEYS:
        val = targets.get(key)
        out[key] = None if val is None else float(val) * share
    out["share"] = share
    return out


def _compute_fit_scale(preview: dict, budget: dict) -> float:
    protein = preview["macros_per_serving"].get("protein_g")
    kcal = preview["macros_per_serving"].get("calories")
    factor = 1.0
    # Incomplete totals must not be scaled. A partial USDA hit can leave protein
    # missing while calories exist, and calorie-only fitting then rewrites grams.
    if preview.get("incomplete"):
        factor = 1.0
    elif protein and budget.get("protein_g"):
        factor = float(budget["protein_g"]) / float(protein)
    elif kcal and budget.get("calories"):
        factor = float(budget["calories"]) / float(kcal)
    return max(SCALE_MIN, min(SCALE_MAX, factor))


def _preview_fit_display(
    as_written: dict,
    fitted_macros: dict,
    targets: dict,
    changes: Sequence[dict],
    *,
    slot: str = "",
) -> dict:
    """Read-only display metadata for the preview (never alters fitting)."""
    budget = _meal_budget(targets, slot)
    raw_factor = _compute_fit_scale(as_written, budget)
    applied_factor = 1.0 if abs(raw_factor - 1.0) <= 0.02 else round(raw_factor, 2)
    fitted_sugar = (fitted_macros.get("macros_per_serving") or {}).get("sugar_g")
    sugar_over_50 = fitted_sugar is not None and float(fitted_sugar) > DAILY_SUGAR_FLAG_G
    return {
        "scale_factor": applied_factor,
        "slot": slot or None,
        "meal_share": budget["share"],
        "trimmed": any("lower " in str(c.get("reason") or "") for c in (changes or ())),
        "sugar_over_daily_flag": sugar_over_50,
        "sugar_flag_limit_g": DAILY_SUGAR_FLAG_G,
    }


def fit_lines_to_targets(
    lines: Sequence[dict],
    targets: dict,
    *,
    yield_servings: float = 1.0,
    slot: str = "",
) -> Tuple[List[dict], List[dict]]:
    """Scale portions toward the live meal budget. Records what changed."""
    budget = _meal_budget(targets, slot)
    preview = compute_preview_macros(lines, yield_servings)
    factor = _compute_fit_scale(preview, budget)
    changes: List[dict] = []
    fitted: List[dict] = []
    for line in lines:
        row = dict(line)
        grams = _as_float(row.get("grams_batch"))
        if grams and abs(factor - 1.0) > 0.02:
            new_g = round(grams * factor, 1)
            changes.append(
                {
                    "ingredient_id": row.get("ingredient_id"),
                    "name": row.get("name"),
                    "from_g": grams,
                    "to_g": new_g,
                    "reason": "scaled to live targets",
                }
            )
            row["grams_batch"] = new_g
        fitted.append(row)
    preview = compute_preview_macros(fitted, yield_servings)
    # Incomplete totals stay incomplete. Do not trim or drop a line to make
    # a partial recipe look fitted.
    if preview.get("incomplete"):
        return fitted, changes
    fat = preview["macros_per_serving"].get("fat_g")
    if fat and budget.get("fat_g") and fat > float(budget["fat_g"]) * 1.05:
        fitted, extra = _trim_component(fitted, "fat_g", yield_servings)
        changes.extend(extra)
        preview = compute_preview_macros(fitted, yield_servings)
    carbs = preview["macros_per_serving"].get("carbs_g")
    if carbs and budget.get("carbs_g") and carbs > float(budget["carbs_g"]) * 1.15:
        fitted, extra = _trim_component(fitted, "carbs_g", yield_servings)
        changes.extend(extra)
    return fitted, changes


def _trim_component(
    lines: List[dict], nutrient: str, yield_servings: float
) -> Tuple[List[dict], List[dict]]:
    best_i = None
    best_density = -1.0
    for i, line in enumerate(lines):
        nutrition = line.get("nutrition") if isinstance(line.get("nutrition"), dict) else {}
        serving_g = _as_float(nutrition.get("serving_g")) or 100.0
        val = _macro_value(nutrition, nutrient)
        grams = _as_float(line.get("grams_batch"))
        if val is None or not grams or serving_g <= 0:
            continue
        density = val / serving_g
        if density > best_density:
            best_density = density
            best_i = i
    if best_i is None:
        return lines, []
    row = dict(lines[best_i])
    grams = float(row["grams_batch"])
    new_g = round(grams * (1.0 - COMPONENT_TRIM), 1)
    if new_g <= 0 or new_g == grams:
        return lines, []
    out = list(lines)
    out[best_i] = {**row, "grams_batch": new_g}
    change = {
        "ingredient_id": row.get("ingredient_id"),
        "name": row.get("name"),
        "from_g": grams,
        "to_g": new_g,
        "reason": f"lower {nutrient} toward live targets",
    }
    return out, [change]


def fiber_sugar_day_check(preview_macros: dict, targets: dict) -> dict:
    notes = []
    out = {}
    for key, label in (("fiber_g", "fiber"), ("sugar_g", "sugar")):
        got = (preview_macros or {}).get(key)
        limit = targets.get(key)
        if got is None:
            out[key] = {"status": "missing", "value": None, "daily_target": limit}
            notes.append(f"{label} missing on one or more lines")
            continue
        if limit is None:
            out[key] = {"status": "target_missing", "value": got, "daily_target": None}
            continue
        status = "ok"
        if key == "sugar_g" and got > float(limit):
            status = "over_daily"
        if key == "fiber_g" and got > float(limit):
            status = "over_daily"
        out[key] = {"status": status, "value": got, "daily_target": limit}
    return {"checks": out, "notes": notes}


# ---------------------------------------------------------------- store
def _turso():
    from .turso_http import connect, turso_enabled

    return connect, turso_enabled


class MemoryImportStore:
    def __init__(self) -> None:
        self.rows: Dict[Tuple[str, str], dict] = {}

    def ensure(self) -> None:
        return None

    def put(self, row: dict) -> dict:
        key = (str(row["user_id"]), str(row["id"]))
        self.rows[key] = dict(row)
        return dict(row)

    def get(self, user_id: str, import_id: str) -> Optional[dict]:
        row = self.rows.get((str(user_id), str(import_id)))
        return dict(row) if row else None

    def find_hash(self, user_id: str, digest: str) -> Optional[dict]:
        for (uid, _iid), row in self.rows.items():
            if uid == str(user_id) and row.get("source_hash") == digest:
                return dict(row)
        return None


class TursoImportStore:
    def ensure(self) -> None:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return
        with connect() as conn:
            conn.execute(ENSURE_RECIPE_IMPORTS_SQL)

    def put(self, row: dict) -> dict:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            raise RuntimeError("turso env missing")
        self.ensure()
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO nutrition_recipe_imports(
                  user_id, id, source_key, source_hash, extraction_stage, status,
                  source, raw_extract, parsed_result, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, id) DO UPDATE SET
                  source_key = excluded.source_key,
                  source_hash = excluded.source_hash,
                  extraction_stage = excluded.extraction_stage,
                  status = excluded.status,
                  source = excluded.source,
                  raw_extract = excluded.raw_extract,
                  parsed_result = excluded.parsed_result,
                  error = excluded.error,
                  updated_at = excluded.updated_at
                """,
                (
                    row["user_id"],
                    row["id"],
                    row["source_key"],
                    row["source_hash"],
                    row["extraction_stage"],
                    row["status"],
                    row.get("source"),
                    row.get("raw_extract"),
                    row.get("parsed_result"),
                    row.get("error"),
                    row["created_at"],
                    row["updated_at"],
                ),
            )
        return row

    def get(self, user_id: str, import_id: str) -> Optional[dict]:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return None
        self.ensure()
        with connect() as conn:
            row = conn.execute(
                """
                SELECT user_id, id, source_key, source_hash, extraction_stage, status,
                       source, raw_extract, parsed_result, error, created_at, updated_at
                FROM nutrition_recipe_imports
                WHERE user_id = ? AND id = ?
                """,
                (user_id, import_id),
            ).fetchone()
        return _row_to_import(row)

    def find_hash(self, user_id: str, digest: str) -> Optional[dict]:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return None
        self.ensure()
        with connect() as conn:
            row = conn.execute(
                """
                SELECT user_id, id, source_key, source_hash, extraction_stage, status,
                       source, raw_extract, parsed_result, error, created_at, updated_at
                FROM nutrition_recipe_imports
                WHERE user_id = ? AND source_hash = ?
                ORDER BY updated_at DESC
                """,
                (user_id, digest),
            ).fetchone()
        return _row_to_import(row)


def _row_to_import(row: Any) -> Optional[dict]:
    if not row:
        return None
    if isinstance(row, dict):
        return dict(row)
    keys = (
        "user_id",
        "id",
        "source_key",
        "source_hash",
        "extraction_stage",
        "status",
        "source",
        "raw_extract",
        "parsed_result",
        "error",
        "created_at",
        "updated_at",
    )
    try:
        return {keys[i]: row[i] for i in range(len(keys))}
    except Exception:
        return None


def default_store():
    _connect, turso_enabled = _turso()
    if turso_enabled():
        return TursoImportStore()
    return MemoryImportStore()


# ---------------------------------------------------------------- preview / save
def _source_key(body: dict) -> str:
    screenshot = body.get("screenshot_bytes")
    if isinstance(screenshot, (bytes, bytearray)) and screenshot:
        return "screenshot:" + hashlib.sha256(bytes(screenshot)).hexdigest()
    url = str(body.get("url") or "").strip()
    if url:
        return url
    text = str(body.get("text") or body.get("pasted_text") or "").strip()
    if text:
        return "text:" + source_hash(text)
    raise RecipeImportError(
        "Provide a recipe link, pasted text, or a screenshot.",
        error="missing_source",
    )


def build_preview(
    user_id: str,
    body: dict,
    *,
    inventory: Optional[dict] = None,
    targets_record: Optional[dict] = None,
    store=None,
    fetch: Optional[Callable] = None,
    usda_search: Optional[Callable] = None,
    chat: Optional[Callable] = None,
    nourish_foods: Optional[Sequence[dict]] = None,
    transcribe: Optional[Callable] = None,
    vision_chat: Optional[Callable] = None,
    media_runner: Optional[Callable] = None,
    media_lookup: Optional[Callable] = None,
    media_http: Optional[Callable] = None,
) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise RecipeImportError("user_id required", error="auth_required", status=401)
    payload = dict(body) if isinstance(body, dict) else {}
    screenshot = payload.get("screenshot_bytes")
    check_payload = {k: v for k, v in payload.items() if k != "screenshot_bytes"}
    encoded = json.dumps(check_payload, separators=(",", ":"), default=str).encode("utf-8")
    if len(encoded) > MAX_IMPORT_BODY_BYTES:
        raise RecipeImportError("Request body too large.", error="body_too_large", status=413)
    if isinstance(screenshot, (bytes, bytearray)) and len(screenshot) > 4 * 1024 * 1024:
        raise RecipeImportError("Screenshot is too large.", error="body_too_large", status=413)

    if targets_record is None:
        targets = load_applied_targets(uid)
    else:
        targets = applied_targets_from_record(targets_record)

    store = store or default_store()
    foods = list(nourish_foods) if nourish_foods is not None else _nourish_foods()
    inv = inventory if isinstance(inventory, dict) else {"ingredients": []}

    # Edited preview rescale: client sends lines back.
    if isinstance(payload.get("ingredients"), list) and payload.get("import_id"):
        return _preview_from_edits(uid, payload, inv, targets, store, foods, usda_search)

    key = _source_key(payload)
    digest = source_hash(key)
    url = str(payload.get("url") or "").strip()
    cached = None
    if not payload.get("refresh") and hasattr(store, "find_hash"):
        cached = store.find_hash(uid, digest)
    parsed = None
    stage = ""
    raw = ""
    import_id = ""
    created_at = ""
    from_cache = False
    if cached and cached.get("parsed_result"):
        try:
            parsed_cached = json.loads(cached["parsed_result"])
        except (TypeError, json.JSONDecodeError):
            parsed_cached = None
        if isinstance(parsed_cached, dict) and isinstance(parsed_cached.get("parsed"), dict):
            parsed = parsed_cached["parsed"]
            stage = str(cached.get("extraction_stage") or parsed_cached.get("extraction_stage") or "")
            raw = str(cached.get("raw_extract") or "")
            import_id = str(cached.get("id") or "")
            created_at = str(cached.get("created_at") or "")
            from_cache = True
    clock = None
    if parsed is None:
        html = ""
        text = str(payload.get("text") or payload.get("pasted_text") or "")
        screenshot = payload.get("screenshot_bytes")
        if isinstance(screenshot, (bytes, bytearray)) and screenshot:
            from .recipe_import_media import MediaJobError, parse_screenshot_recipe

            try:
                parsed, stage, raw = parse_screenshot_recipe(
                    bytes(screenshot),
                    mime=str(payload.get("screenshot_mime") or ""),
                    user_id=uid,
                    chat=vision_chat or chat,
                    http=media_http,
                )
            except MediaJobError as exc:
                raise RecipeImportError(exc.message, error=exc.error, status=exc.status) from exc
        elif url:
            from .recipe_import_media import (
                JobClock,
                MediaJobError,
                extract_video_recipe,
                is_video_url,
            )

            html = ""
            fetch_error = None
            video = is_video_url(url)
            clock = JobClock() if video else None
            if video:
                try:
                    assert_public_http_url(url)
                except RecipeImportError:
                    raise
            fetch_timeout = FETCH_TIMEOUT_S
            if clock is not None:
                try:
                    fetch_timeout = min(FETCH_TIMEOUT_S, clock.remaining())
                except MediaJobError as exc:
                    raise RecipeImportError(exc.message, error=exc.error, status=exc.status) from exc
            try:
                html = fetch_public_url(url, opener=fetch, timeout=fetch_timeout)
            except RecipeImportError as exc:
                fetch_error = exc
                if not video or exc.error != "blocked_link":
                    raise
                # SSRF and redirect-to-internal failures use ssrf_blocked and never reach yt-dlp.
            if video:
                try:
                    parsed, stage, raw = extract_video_recipe(
                        url,
                        user_id=uid,
                        html=html,
                        chat=chat,
                        transcribe=transcribe,
                        vision_chat=vision_chat,
                        runner=media_runner,
                        lookup=media_lookup,
                        http=media_http,
                        clock=clock,
                    )
                except MediaJobError as exc:
                    raise RecipeImportError(exc.message, error=exc.error, status=exc.status) from exc
            else:
                if fetch_error is not None:
                    raise fetch_error
                parsed, stage, raw = extract_recipe(html=html, text=text, user_id=uid, chat=chat)
        else:
            parsed, stage, raw = extract_recipe(html=html, text=text, user_id=uid, chat=chat)
    parsed_lines = [parse_ingredient_line(raw_line) for raw_line in (parsed.get("ingredient_lines") or [])]
    missing_grams = [row for row in parsed_lines if row.get("grams") is None]
    if parsed_lines and len(missing_grams) > len(parsed_lines) / 2:
        timeout = None
        if clock is not None:
            try:
                timeout = clock.remaining()
            except Exception as exc:
                from .recipe_import_media import MediaJobError

                if isinstance(exc, MediaJobError):
                    raise RecipeImportError(exc.message, error=exc.error, status=exc.status) from exc
                timeout = None
        try:
            llm = parse_recipe_with_llm(
                "\n".join(str(x) for x in (parsed.get("ingredient_lines") or [])),
                user_id=uid,
                chat=chat,
                timeout=timeout,
            )
            if llm.get("ingredient_lines"):
                parsed = {**parsed, **llm, "name": parsed.get("name") or llm.get("name")}
                stage = stage or "llm"
                parsed_lines = [parse_ingredient_line(raw_line) for raw_line in parsed.get("ingredient_lines") or []]
        except RecipeImportError:
            pass
    lines = []
    for parsed_line in parsed_lines:
        lines.append(
            resolve_ingredient_line(
                parsed_line,
                inv,
                nourish_foods=foods,
                usda_search=usda_search,
            )
        )
    timeout = None
    if clock is not None:
        try:
            timeout = clock.remaining()
        except Exception:
            timeout = None
    lines = apply_llm_nutrition_estimates(
        lines,
        user_id=uid,
        chat=chat,
        timeout=timeout,
        usda_search=usda_search,
    )
    yld = float(parsed.get("yield_servings") or 1.0) or 1.0
    slot = str(payload.get("slot") or payload.get("meal_slot") or "")
    as_written = compute_preview_macros(lines, yld)
    fitted, changes = fit_lines_to_targets(lines, targets, yield_servings=yld, slot=slot)
    macros = compute_preview_macros(fitted, yld)
    day = fiber_sugar_day_check(macros["macros_per_serving"], targets)
    fit_display = _preview_fit_display(as_written, macros, targets, changes, slot=slot)
    now = _iso_now()
    if not import_id:
        import_id = _new_id()
    preview = {
        "import_id": import_id,
        "name": clean_recipe_name(parsed.get("name")),
        "yield_servings": yld,
        "instructions": list(parsed.get("instructions") or []),
        "ingredients": macros["ingredients"],
        "as_written_macros_per_serving": as_written["macros_per_serving"],
        "as_written_macros_batch": as_written["macros_batch"],
        "macros_per_serving": macros["macros_per_serving"],
        "macros_batch": macros["macros_batch"],
        "missing_macros": macros["missing_macros"],
        "missing_lines": macros.get("missing_lines") or [],
        "incomplete": bool(macros.get("incomplete")),
        "estimated": macros["estimated"],
        "changes": changes,
        "fit": fit_display,
        "targets": {
            "calories": targets["calories"],
            "protein_g": targets["protein_g"],
            "carbs_g": targets["carbs_g"],
            "fat_g": targets["fat_g"],
            "fiber_g": targets.get("fiber_g"),
            "sugar_g": targets.get("sugar_g"),
            "slot": slot or None,
            "source": targets.get("source"),
        },
        "day_check": day,
        "source_url": url or None,
        "extraction_stage": stage,
        "wrote_recipe": False,
        "wrote_food_log": False,
        "wrote_stock": False,
    }
    row = {
        "user_id": uid,
        "id": import_id,
        "source_key": key,
        "source_hash": digest,
        "extraction_stage": stage,
        "status": "preview",
        "source": json.dumps(
            {
                "url": url or None,
                "kind": (
                    "screenshot"
                    if isinstance(payload.get("screenshot_bytes"), (bytes, bytearray))
                    and payload.get("screenshot_bytes")
                    else ("url" if url else "text")
                ),
            }
        ),
        "raw_extract": raw,
        "parsed_result": json.dumps(
            {
                "preview": preview,
                "parsed": parsed,
                "as_written_lines": lines,
                "as_written_slot": slot,
            },
            separators=(",", ":"),
        ),
        "error": None,
        "created_at": created_at or now,
        "updated_at": now,
    }
    store.put(row)
    return {"ok": True, "cached": from_cache, "preview": preview}


def _load_import_parsed(existing) -> dict:
    if not existing:
        return {}
    raw = existing.get("parsed_result")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _preview_slot(payload: dict, stored: dict) -> str:
    slot = str(payload.get("slot") or payload.get("meal_slot") or "").strip()
    if slot:
        return slot
    stored_slot = str(stored.get("as_written_slot") or "").strip()
    if stored_slot:
        return stored_slot
    preview = stored.get("preview") if isinstance(stored.get("preview"), dict) else {}
    fit = preview.get("fit") if isinstance(preview.get("fit"), dict) else {}
    targets = preview.get("targets") if isinstance(preview.get("targets"), dict) else {}
    return str(fit.get("slot") or targets.get("slot") or "").strip()


def _ingredient_fingerprint(line: dict) -> tuple:
    grams = _as_float(
        line.get("grams_batch") if line.get("grams_batch") is not None else line.get("grams")
    )
    return (
        str(line.get("ingredient_id") or ""),
        str(line.get("name") or ""),
        None if grams is None else round(float(grams), 1),
    )


def _same_preview_ingredients(submitted: Sequence[dict], preview_ings) -> bool:
    if not isinstance(preview_ings, list) or len(submitted) != len(preview_ings):
        return False
    if not all(isinstance(row, dict) for row in preview_ings):
        return False
    return [_ingredient_fingerprint(row) for row in submitted] == [
        _ingredient_fingerprint(row) for row in preview_ings
    ]


def _preview_from_edits(uid, payload, inv, targets, store, foods, usda_search) -> dict:
    import_id = str(payload.get("import_id") or "").strip()
    existing = store.get(uid, import_id) if import_id else None
    stored = _load_import_parsed(existing)
    lines = []
    for raw in payload.get("ingredients") or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("nutrition") and raw.get("ingredient_id"):
            line = dict(raw)
            iid = str(line.get("ingredient_id") or "")
            pantry_row = None
            for row in _inventory_rows(inv):
                if str(row.get("id") or "") == iid:
                    pantry_row = row
                    break
            grams = _as_float(line.get("grams_batch") or line.get("grams"))
            line["grams_batch"] = grams
            nutrition = line.get("nutrition") if isinstance(line.get("nutrition"), dict) else {}
            if pantry_row is not None:
                merged = dict(pantry_row)
                merged.update({k: v for k, v in nutrition.items() if v is not None})
                nutrition = merged
            line["nutrition"] = fill_missing_fiber_sugar(
                nutrition,
                str(line.get("name") or (pantry_row or {}).get("name") or ""),
                usda_search=usda_search,
            )
            line["pantry"] = (
                pantry_check_line(pantry_row, grams)
                if pantry_row is not None
                else {"status": "new", "qty": None, "unit": None, "pantry_deducted_g": None}
            )
            lines.append(line)
            continue
        parsed_line = parse_ingredient_line(
            str(raw.get("raw") or raw.get("name") or "")
        )
        if raw.get("grams_batch") or raw.get("grams"):
            parsed_line["grams"] = _as_float(raw.get("grams_batch") or raw.get("grams"))
            parsed_line["grams_estimated"] = False
        lines.append(
            resolve_ingredient_line(
                parsed_line, inv, nourish_foods=foods, usda_search=usda_search
            )
        )
    lines = apply_llm_nutrition_estimates(
        lines, user_id=uid, chat=None, usda_search=usda_search
    )
    yld = _as_float(payload.get("yield_servings")) or 1.0
    slot = _preview_slot(payload, stored)
    stored_as_written_lines = stored.get("as_written_lines")
    prev_preview = stored.get("preview") if isinstance(stored.get("preview"), dict) else {}
    # Refresh posts the previously fitted grams. Keep the parse-time as-written
    # baseline unless the cook actually changed an ingredient.
    if (
        isinstance(stored_as_written_lines, list)
        and stored_as_written_lines
        and _same_preview_ingredients(lines, prev_preview.get("ingredients") or [])
    ):
        as_written_lines = stored_as_written_lines
    else:
        as_written_lines = lines
    as_written = compute_preview_macros(as_written_lines, yld)
    fitted, changes = fit_lines_to_targets(lines, targets, yield_servings=yld, slot=slot)
    macros = compute_preview_macros(fitted, yld)
    fit_display = _preview_fit_display(as_written, macros, targets, changes, slot=slot)
    preview = {
        "import_id": import_id or _new_id(),
        "name": str(payload.get("name") or "Imported recipe"),
        "yield_servings": yld,
        "instructions": list(payload.get("instructions") or []),
        "ingredients": macros["ingredients"],
        "as_written_macros_per_serving": as_written["macros_per_serving"],
        "as_written_macros_batch": as_written["macros_batch"],
        "macros_per_serving": macros["macros_per_serving"],
        "macros_batch": macros["macros_batch"],
        "missing_macros": macros["missing_macros"],
        "missing_lines": macros.get("missing_lines") or [],
        "incomplete": bool(macros.get("incomplete")),
        "estimated": macros["estimated"],
        "changes": changes,
        "fit": fit_display,
        "targets": {
            "calories": targets["calories"],
            "protein_g": targets["protein_g"],
            "carbs_g": targets["carbs_g"],
            "fat_g": targets["fat_g"],
            "fiber_g": targets.get("fiber_g"),
            "sugar_g": targets.get("sugar_g"),
            "slot": slot or None,
            "source": targets.get("source"),
        },
        "day_check": fiber_sugar_day_check(macros["macros_per_serving"], targets),
        "source_url": payload.get("source_url"),
        "extraction_stage": "edit",
        "wrote_recipe": False,
        "wrote_food_log": False,
        "wrote_stock": False,
    }
    now = _iso_now()
    row = {
        "user_id": uid,
        "id": preview["import_id"],
        "source_key": (existing or {}).get("source_key") or f"edit:{preview['import_id']}",
        "source_hash": (existing or {}).get("source_hash") or source_hash(preview["import_id"]),
        "extraction_stage": "edit",
        "status": "preview",
        "source": (existing or {}).get("source"),
        "raw_extract": (existing or {}).get("raw_extract"),
        "parsed_result": json.dumps(
            {
                "preview": preview,
                **(
                    {"parsed": stored["parsed"]}
                    if isinstance(stored.get("parsed"), dict)
                    else {}
                ),
                "as_written_lines": as_written_lines,
                "as_written_slot": slot,
            },
            separators=(",", ":"),
        ),
        "error": None,
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
    }
    store.put(row)
    return {"ok": True, "cached": False, "preview": preview}


def _pantry_row_from_line(line: dict) -> dict:
    nutrition = line.get("nutrition") if isinstance(line.get("nutrition"), dict) else {}
    name = str(line.get("name") or line.get("ingredient_id") or "ingredient")
    row = {
        "id": str(line.get("ingredient_id") or _slug(name)),
        "name": name,
        "category": "other",
        "serving_g": _as_float(nutrition.get("serving_g")) or 100.0,
        "serving_label": "100g",
        "in_stock": False,
        "stock": "out",
    }
    for key in list(FIT_KEYS) + ["sodium_mg"]:
        val = _macro_value(nutrition, key)
        if val is not None:
            row[key] = val
    if nutrition.get("fdc_id"):
        row["fdc_id"] = nutrition.get("fdc_id")
    return row


def add_new_ingredients_out_of_stock(inventory: dict, lines: Sequence[dict]) -> Tuple[dict, List[str]]:
    """Append unmatched ingredients as out-of-stock. Does not change existing stock."""
    from copy import deepcopy

    inv = deepcopy(inventory) if isinstance(inventory, dict) else {"ingredients": []}
    ingredients = inv.setdefault("ingredients", [])
    by_id = {
        str(row.get("id") or ""): row
        for row in ingredients
        if isinstance(row, dict) and row.get("id")
    }
    added: List[str] = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        iid = str(line.get("ingredient_id") or "").strip()
        if not iid or iid in by_id:
            continue
        row = _pantry_row_from_line(line)
        ingredients.append(row)
        by_id[iid] = row
        added.append(iid)
    return inv, added


def save_import(
    user_id: str,
    body: dict,
    *,
    inventory: Optional[dict] = None,
    store=None,
    upsert: Optional[Callable] = None,
    persist_inventory: Optional[Callable] = None,
) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise RecipeImportError("user_id required", error="auth_required", status=401)
    payload = body if isinstance(body, dict) else {}
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_IMPORT_BODY_BYTES:
        raise RecipeImportError("Request body too large.", error="body_too_large", status=413)
    preview = payload.get("preview") if isinstance(payload.get("preview"), dict) else payload
    instructions = preview.get("instructions") or payload.get("instructions") or []
    ingredients_in = preview.get("ingredients") or payload.get("ingredients") or []
    if not ingredients_in:
        raise RecipeImportError("Edited preview is missing ingredients.", error="bad_request")
    inv = inventory if isinstance(inventory, dict) else {"ingredients": []}
    lines = []
    for raw in ingredients_in:
        if not isinstance(raw, dict):
            continue
        iid = str(raw.get("ingredient_id") or "").strip()
        grams = _as_float(raw.get("grams_batch") or raw.get("grams"))
        if not iid or not grams:
            continue
        lines.append(
            {
                "ingredient_id": iid,
                "name": str(raw.get("name") or iid),
                "grams_batch": grams,
                "nutrition": raw.get("nutrition") if isinstance(raw.get("nutrition"), dict) else {},
                "match": raw.get("match"),
            }
        )
    if not lines:
        raise RecipeImportError("Edited preview is missing grams.", error="bad_request")
    updated_inv, added = add_new_ingredients_out_of_stock(inv, ingredients_in)
    recipe_body = {
        "name": str(preview.get("name") or payload.get("name") or "Imported recipe"),
        "yield_servings": _as_float(preview.get("yield_servings") or payload.get("yield_servings"))
        or 1.0,
        "ingredients": [
            {
                "ingredient_id": ln["ingredient_id"],
                "grams_batch": ln["grams_batch"],
                "name": ln["name"],
                "fiber_g": _macro_value(ln.get("nutrition") if isinstance(ln.get("nutrition"), dict) else {}, "fiber_g"),
                "sugar_g": _macro_value(ln.get("nutrition") if isinstance(ln.get("nutrition"), dict) else {}, "sugar_g"),
            }
            for ln in lines
        ],
        "instructions": [str(s).strip() for s in instructions if str(s).strip()],
        "source": "user",
        "source_url": preview.get("source_url") or payload.get("source_url") or payload.get("url"),
        "import_id": preview.get("import_id") or payload.get("import_id"),
    }
    if upsert is None:
        from .recipe_store import upsert_recipe

        upsert = upsert_recipe
    saved = upsert(uid, recipe_body, inventory=updated_inv)
    write = {"ok": True, "skipped": True}
    if added:
        if persist_inventory is None:
            from .inventory_store import persist_inventory_result

            persist_inventory = persist_inventory_result
        write = persist_inventory(
            updated_inv, uid, message="nutrition: import new ingredients out of stock"
        )
        if not write.get("ok"):
            raise RecipeImportError(
                str(write.get("error") or "inventory persist failed"),
                error="inventory_write_failed",
                status=500,
            )
    store = store or default_store()
    import_id = str(recipe_body.get("import_id") or "").strip()
    if import_id:
        existing = store.get(uid, import_id) or {}
        now = _iso_now()
        store.put(
            {
                "user_id": uid,
                "id": import_id,
                "source_key": existing.get("source_key") or recipe_body.get("source_url") or import_id,
                "source_hash": existing.get("source_hash") or source_hash(import_id),
                "extraction_stage": existing.get("extraction_stage") or "save",
                "status": "saved",
                "source": existing.get("source"),
                "raw_extract": existing.get("raw_extract"),
                "parsed_result": json.dumps(
                    {"preview": preview, "recipe_id": saved.get("id")},
                    separators=(",", ":"),
                ),
                "error": None,
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
            }
        )
    return {
        "ok": True,
        "recipe": saved,
        "added_ingredient_ids": added,
        "inventory_write": write,
        "wrote_food_log": False,
        "wrote_stock": False,
    }


def get_import(user_id: str, import_id: str, *, store=None) -> Optional[dict]:
    store = store or default_store()
    row = store.get(str(user_id or ""), str(import_id or ""))
    if not row:
        return None
    parsed = None
    try:
        parsed = json.loads(row.get("parsed_result") or "null")
    except (TypeError, json.JSONDecodeError):
        parsed = None
    return {"ok": True, "import": row, "parsed": parsed}


def respond_preview(user_id: str, payload: dict, **kwargs) -> Tuple[int, dict]:
    try:
        return 200, build_preview(user_id, payload, **kwargs)
    except RecipeImportError as exc:
        return exc.status, {"ok": False, "error": exc.error, "message": exc.message}


def read_preview_request(handler) -> dict:
    """Bounded streaming read for preview. Screenshot uploads skip whole-body _read_json."""
    from .recipe_import_media import MediaJobError, read_import_http_body

    try:
        return read_import_http_body(handler)
    except MediaJobError as exc:
        raise RecipeImportError(exc.message, error=exc.error, status=exc.status) from exc


def respond_save(user_id: str, payload: dict, **kwargs) -> Tuple[int, dict]:
    try:
        return 200, save_import(user_id, payload, **kwargs)
    except RecipeImportError as exc:
        return exc.status, {"ok": False, "error": exc.error, "message": exc.message}
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}


def respond_get(user_id: str, import_id: str, **kwargs) -> Tuple[int, dict]:
    found = get_import(user_id, import_id, **kwargs)
    if not found:
        return 404, {"ok": False, "error": "not_found"}
    return 200, found
