#!/usr/bin/env python3
"""Build treasury snapshot, evaluate policy, write dashboard JSON.

Usage:
  python3 treasury/run_treasury.py
  python3 treasury/run_treasury.py --offline   # skip live Coinbase CLI
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury.adapters import (  # noqa: E402
    SNAPSHOTS_DIR,
    build_snapshot,
    load_config,
    save_json,
)
from treasury.fund_manager import (  # noqa: E402
    evaluate_fund_manager,
    shown_weight,
    write_fund_manager_snapshot,
)
from treasury.fcc_guardrails import (  # noqa: E402
    adapt_snapshot_v2,
    guard_snapshot_merge,
)
from treasury.policy import evaluate_treasury  # noqa: E402
from treasury.x_money_glance import (  # noqa: E402
    attach_plaid_x_money,
    failed_row,
    pins_from_config,
    read_prior_plaid_x_money,
    stale_after_hours,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate dual-venue treasury policy")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Use Coinbase/YNAB snapshot files only (no live CLI/API)",
    )
    parser.add_argument(
        "--skip-ynab",
        action="store_true",
        help="Do not call YNAB live (use one_card snapshot if present)",
    )
    parser.add_argument(
        "--skip-coinbase",
        action="store_true",
        help="Do not call Coinbase CLI (keep coinbase_latest.json)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=SNAPSHOTS_DIR / "treasury_latest.json",
        help="Output path for full evaluation JSON",
    )
    args = parser.parse_args(argv)

    cfg = load_config()
    live = not args.offline
    snap = build_snapshot(
        config=cfg,
        prefer_live_coinbase=live and not args.skip_coinbase,
        prefer_live_ynab=live and not args.skip_ynab,
        prefer_live_expenses=live,
    )
    dash_out = ROOT / "financial-command" / "treasury_latest.json"
    # Same live/offline gate as the rest of the snapshot. A failed Plaid read
    # does not keep the previous balances; --offline keeps the prior block.
    try:
        prior_plaid = read_prior_plaid_x_money(args.out, dash_out)
        # Torn or pre-Plaid treasury_latest files have no source=plaid block.
        # x_money_latest.json counts only when it already is that block (#1013).
        if not (isinstance(prior_plaid, dict) and prior_plaid.get("source") == "plaid"):
            alt = read_prior_plaid_x_money(SNAPSHOTS_DIR / "x_money_latest.json")
            if isinstance(alt, dict) and alt.get("source") == "plaid":
                prior_plaid = alt
        snap["plaid_x_money"] = attach_plaid_x_money(
            config=cfg,
            prefer_live=live,
            prior=prior_plaid,
        )
    except Exception as exc:  # noqa: BLE001 — Glance row must not fail treasury
        snap["plaid_x_money"] = failed_row(
            pins_from_config(cfg),
            f"Plaid X Money attach failed: {exc}",
            hours=stale_after_hours(cfg),
        )
    # Per-source monotonic never-clobber: --offline or partial writers must
    # never overwrite fresher per-source timestamps or live marks on disk.
    existing_doc = None
    for cand in (args.out, dash_out):
        if cand.is_file():
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing_doc = loaded
                    break
            except (OSError, json.JSONDecodeError):
                pass
    writer_tag = "run_treasury --offline" if args.offline else "run_treasury"
    snap, _blocked = guard_snapshot_merge(
        existing_doc,
        snap,
        writer=writer_tag,
        target=args.out.name,
        log_path=args.out.parent / "blocked_writes.json",
    )
    snap = adapt_snapshot_v2(snap)
    result = evaluate_treasury(snap, policy=cfg.get("policy") or {})
    # Agentic fund manager (agentic RH account only; see investment/fund_manager.json)
    try:
        fm = evaluate_fund_manager(rh_snapshot=snap.get("robinhood") or {})
        write_fund_manager_snapshot(fm)
    except Exception as e:  # noqa: BLE001 — never fail treasury for FM
        fm = {"ok": False, "error": str(e)}
    result["fund_manager"] = fm
    out = {
        "snapshot": snap,
        "evaluation": result,
        "fund_manager": fm,
    }
    save_json(args.out, out)
    # Also publish to financial-command UI path
    save_json(dash_out, out)

    stress = result["stress"]["overall"]
    n = len(result["actions"])
    print(json.dumps({"ok": True, "stress": stress, "actions": n, "out": str(args.out)}, indent=2))
    for a in result["actions"][:8]:
        print(f"  P{a['priority']} [{a['actor']}] {a['title']}")
    fa = (fm.get("analysis") or {}) if isinstance(fm, dict) else {}
    if fa.get("ok"):
        deployed = fa.get("weights_of_deployed") or {}
        stale = ""
        if fa.get("price_stale"):
            stale = f" stale as of {fa.get('price_as_of') or ''}"
        print(
            f"  fund_manager nav=${fa.get('nav_usd')} bp=${fa.get('buying_power_usd')} "
            f"deployed=BTC {shown_weight(deployed.get('btc_digital_credit'))} "
            f"stocks {shown_weight(deployed.get('stocks_growth'))}{stale}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

