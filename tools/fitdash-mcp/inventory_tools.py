"""FitDash ingredient inventory tools for the live FitDash MCP connector.

Wraps the FitDash agent inventory API on prism-gateway:

  list_ingredients    GET    /api/agent/inventory                  (read token)
  create_ingredient   POST   /api/agent/inventory/items            (inventory token)
  edit_ingredient     PATCH  /api/agent/inventory/items/<id>       (inventory token)
  delete_ingredient   DELETE /api/agent/inventory/items/<id>       (inventory token)

Reads use the read-only agent token (FITDASH_AGENT_TOKEN_FILE, default
/workspace/.fitdash_agent_token). Writes use the Chris-bound pantry token
(FITDASH_INVENTORY_AGENT_TOKEN_FILE, default
/workspace/.fitdash_inventory_agent_token). Tokens are read at call time and
never logged, printed or returned.

Stock status is the app's flag: "in", "low" or "out". ``qty`` is a number
(>= 0) and ``unit`` is an optional short string saying what qty counts
(e.g. "cans", "lb", "g").
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx

STOCK_VALUES = ("in", "low", "out")
DEFAULT_INVENTORY_TOKEN_FILE = "/workspace/.fitdash_inventory_agent_token"
ITEMS_PATH = "/api/agent/inventory/items"


class InventoryToolError(Exception):
    """Plain, token-free error."""


def _read_token_file(env: str, default: str, label: str) -> str:
    path = Path(os.environ.get(env) or default)
    try:
        tok = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise InventoryToolError(f"FitDash {label} token file unreadable ({type(exc).__name__})") from None
    if not tok:
        raise InventoryToolError(f"FitDash {label} token file is empty")
    return tok


def inventory_write_token() -> str:
    direct = (os.environ.get("FITDASH_INVENTORY_AGENT_TOKEN") or "").strip()
    if direct:
        return direct
    return _read_token_file("FITDASH_INVENTORY_AGENT_TOKEN_FILE", DEFAULT_INVENTORY_TOKEN_FILE, "inventory agent")


def check_stock(value: Optional[str]) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    s = str(value).strip().lower()
    if s not in STOCK_VALUES:
        raise InventoryToolError("stock must be one of in, low, out")
    return s


def check_qty(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise InventoryToolError("qty must be a finite number or null")
    if value < 0:
        raise InventoryToolError("qty must be >= 0")
    return value


def check_unit(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InventoryToolError("unit must be a string or null")
    u = value.strip()
    if len(u) > 24:
        raise InventoryToolError("unit must be 24 characters or fewer")
    return u or None


def check_id(value: Any) -> str:
    s = str(value or "").strip()
    if not s:
        raise InventoryToolError("ingredient_id is required")
    if "/" in s or "?" in s or "#" in s:
        raise InventoryToolError("ingredient_id must not contain / ? or #")
    return s


def _stock_of(item: dict) -> Optional[str]:
    s = item.get("stock")
    if isinstance(s, str) and s.strip().lower() in STOCK_VALUES:
        return s.strip().lower()
    if isinstance(item.get("in_stock"), bool):
        return "in" if item["in_stock"] else "out"
    return None


class InventoryClient:
    def __init__(self, base: str, proxy: Optional[str], timeout: float, read_token: Callable[[], str],
                 write_token: Callable[[], str] = inventory_write_token,
                 transport: Optional[httpx.BaseTransport] = None) -> None:
        self.base = base.rstrip("/")
        self.proxy = proxy
        self.timeout = timeout
        self.read_token = read_token
        self.write_token = write_token
        self.transport = transport

    def request(self, method: str, path: str, *, body: Optional[dict] = None, write: bool = False) -> dict:
        tok = self.write_token() if write else self.read_token()
        kwargs: dict = {"timeout": self.timeout}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        elif self.proxy:
            kwargs["proxy"] = self.proxy
        try:
            with httpx.Client(**kwargs) as c:
                r = c.request(method, self.base + path, json=body,
                              headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
        except InventoryToolError:
            raise
        except httpx.HTTPError as exc:
            raise InventoryToolError(f"FitDash unreachable: {method} {path} failed ({type(exc).__name__})") from None
        try:
            out = r.json()
        except ValueError:
            out = None
        if r.status_code == 401:
            which = "inventory agent token" if write else "agent token"
            raise InventoryToolError(f"FitDash {method} {path} -> 401 Unauthorized ({which} missing, wrong or rotated)")
        if r.status_code >= 400 or (isinstance(out, dict) and out.get("ok") is False):
            msg = ""
            if isinstance(out, dict):
                msg = str(out.get("message") or out.get("error") or "")[:160]
            raise InventoryToolError(f"FitDash {method} {path} -> {r.status_code}: {msg}".rstrip(": "))
        if not isinstance(out, dict):
            raise InventoryToolError(f"FitDash {method} {path} -> {r.status_code} but body is not a JSON object")
        return out

    def list_ingredients(self, stock: Optional[str] = None, query: Optional[str] = None,
                         ingredient_id: Optional[str] = None) -> dict:
        want = check_stock(stock)
        body = self.request("GET", "/api/agent/inventory")
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        items = []
        for it in data.get("items") or []:
            if not isinstance(it, dict):
                continue
            row = dict(it)
            row["stock"] = _stock_of(it)
            row.setdefault("unit", None)
            items.append(row)
        if ingredient_id:
            iid = check_id(ingredient_id).lower()
            items = [i for i in items if str(i.get("id") or "").lower() == iid]
            if not items:
                raise InventoryToolError(f"ingredient not found: {ingredient_id}")
        if want:
            items = [i for i in items if i.get("stock") == want]
        if query:
            q = query.strip().lower()
            items = [i for i in items if q in str(i.get("name") or "").lower() or q in str(i.get("id") or "").lower()]
        counts = {s: sum(1 for i in items if i.get("stock") == s) for s in STOCK_VALUES}
        return {"count": len(items), "stock_counts": counts, "items": items,
                "updated_at": data.get("updated_at"), "generated_at": body.get("generated_at")}

    def create_ingredient(self, name: str, stock: Optional[str] = None, qty: Optional[float] = None,
                          unit: Optional[str] = None, category: Optional[str] = None,
                          serving_g: Optional[float] = None, serving_label: Optional[str] = None,
                          updated_by: str = "mcp") -> dict:
        if not isinstance(name, str) or not name.strip():
            raise InventoryToolError("name is required")
        body: dict = {"name": name.strip(), "updated_by": updated_by or "mcp"}
        s = check_stock(stock)
        if s:
            body["stock"] = s
        if qty is not None:
            body["qty"] = check_qty(qty)
        if unit is not None:
            body["unit"] = check_unit(unit)
        for k, v in (("category", category), ("serving_g", serving_g), ("serving_label", serving_label)):
            if v is not None:
                body[k] = v
        return self.request("POST", ITEMS_PATH, body=body, write=True)

    def edit_ingredient(self, ingredient_id: str, name: Optional[str] = None, stock: Optional[str] = None,
                        qty: Optional[float] = None, unit: Optional[str] = None, clear_qty: bool = False,
                        clear_unit: bool = False, updated_by: str = "mcp") -> dict:
        iid = check_id(ingredient_id)
        body: dict = {"updated_by": updated_by or "mcp"}
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise InventoryToolError("name must be a non-empty string")
            body["name"] = name.strip()
        s = check_stock(stock)
        if s:
            body["stock"] = s
        if clear_qty:
            body["qty"] = None
        elif qty is not None:
            body["qty"] = check_qty(qty)
        if clear_unit:
            body["unit"] = None
        elif unit is not None:
            body["unit"] = check_unit(unit)
        if len(body) == 1:
            raise InventoryToolError("nothing to change: pass name, stock, qty, unit, clear_qty or clear_unit")
        return self.request("PATCH", f"{ITEMS_PATH}/{quote(iid, safe='')}", body=body, write=True)

    def delete_ingredient(self, ingredient_id: str) -> dict:
        iid = check_id(ingredient_id)
        return self.request("DELETE", f"{ITEMS_PATH}/{quote(iid, safe='')}", write=True)
