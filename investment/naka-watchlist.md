# Naka fund watchlist

- **Owner:** Naka. **Maintained by:** Naka (edit this file directly; one line per name).
- **Role:** this file is the source of the daily monitored set for Naka's fund monitoring and feeds Level 3 dynamic pool candidate discovery alongside [`watchlist.json`](./watchlist.json).
- **Dynamic watchlist rule (Chris 2026-12-19 12:37 AM ET):** Watchlist names are no longer static watch-only entries; each new deposit runs a 3-level waterfall (`targets.deploy.mode = "dynamic_waterfall"` in [`fund_manager.json`](./fund_manager.json)):
  1. **Level 1 (Macro):** 60/40 Stocks vs Sound Money & Digital Credit (35% BTC+DC + 5% GLDM); pick the underweight side.
  2. **Level 2 (Sub-sleeve):** Pick the most underweight sub-sleeve inside the light side. Every Stocks sub-sleeve is a dynamic pool: Autonomy 17.5%, Space 17.5%, Pure AI 5%, AI Defense 10%, Energy 10%.
  3. **Level 3 (Point-in-time ticker selection):** Pull all current holdings + watchlist candidates tagged to the winning sub-sleeve, evaluate which ticker(s) are best suited at that moment, and split new capital across one or more names at dynamic weights.
- **Execution authorization:** Auto-buy automatically with **no per-buy approval card**, including first-time watchlist tickers. Standing **no-sell, buy-only from new deposits** rule stays strictly enforced.
- **Last refreshed:** 2026-12-19 (Chris 10:49 PM ET: removed `ANT` — Anthropic — from Section D watchlist. Earlier 2026-12-19 12:37 AM ET: 3-level dynamic allocation waterfall & auto-buy ruling. Earlier 2026-12-19 12:12 AM ET: confirmed `AMZN` in Section D AI-stack watchlist. Earlier 2026-12-03: Pure AI 5% / Autonomy 17.5% / Space 17.5% / AI Defense 10% / Energy 10%; Sound Money 35% BTC+DC + 5% GLDM). Tickers only: no quantities, balances or prices.
- A name marked `unverified` has not been confirmed against a primary source; verify before relying on it.

## A. Stocks dynamic sub-sleeve pools (60% whole fund)

| Sub-sleeve | Whole-fund target | Seed & watchlist pool |
|---|---|---|
| Autonomy (`autonomy`) | 17.5% | `TSLA` |
| Space (`space`) | 17.5% | `SPCX`, `RKLB` |
| Pure AI (`pure_ai`) | 5.0% | `NVDA`, `GOOGL`, `AMZN`, `AAPL`, `ASML` |
| AI Defense (`ai_defense`) | 10.0% | `PLTR`, `CRWD`, `S` |
| Energy (`energy`) | 10.0% | `CCJ`, `GEV`, `VRT`, `OKLO`, `MARA`, `BWXT`, `VST`, `CEG`, `EVGO` (`BE` remains on `guardrails.blocked_symbols` / `status: pass`) |

## B. Sound Money & Digital Credit (40% whole fund = 35% BTC+DC + 5% GLDM)

| Ticker | Sub-sleeve | Why |
|---|---|---|
| STRC | `btc_digital_credit` | Strategy variable-rate preferred; digital-credit income seat (25% of sleeve). |
| SATA | `btc_digital_credit` | Strive variable-rate daily-dividend preferred; digital-credit income seat (25% of sleeve). |
| STRK | `btc_digital_credit` | Strategy 8% convertible preferred; digital-credit sibling of STRC (15% of sleeve). |
| SATS | `btc_digital_credit` | Strive 15% Series A perpetual preferred (10% of sleeve; no price cap, no stop-buy guard). |
| MSTR | `btc_digital_credit` | Strategy common; BTC-treasury parent (9% of sleeve). |
| ASST | `btc_digital_credit` | Strive common; BTC-treasury issuer of SATA and SATS (8% of sleeve). |
| BITA | `btc_digital_credit` | Digital-credit name on the BTC-complex list (8% of sleeve). |
| IBIT | `btc_digital_credit` | iShares Bitcoin Trust ETF; held shares count toward 35%, gets NO new money. |
| RIOT, CLSK, WULF, IREN | `btc_digital_credit` | Held miners count toward 35%, get no new money under fixed BTC+DC weights. |
| GLDM | `gldm` | SPDR Gold MiniShares Trust; permanent 5% all-weather Sound Money sub-sleeve (auto-buy). |

## C. Energy & nuclear dynamic pool candidates (`energy`, 10% whole fund)

`XLE` is explicitly **excluded**. `ASML` is tagged to `pure_ai`, not energy.

| Ticker | Why |
|---|---|
| CCJ | Cameco; uranium and fuel cycle, Westinghouse stake. |
| GEV | GE Vernova; gas turbines, grid equipment, nuclear SMRs. |
| VRT | Vertiv; data-center thermal and power infrastructure. |
| OKLO | Oklo; advanced-fission developer. |
| MARA | Marathon; energy/compute pivot (counts toward energy sleeve; never sell/trim). |
| BWXT | BWX Technologies; naval nuclear components and fuel, microreactor work. |
| VST | Vistra; power producer with nuclear fleet, AI-load power demand. |
| CEG | Constellation Energy; largest US nuclear fleet, hyperscaler PPAs. |
| EVGO | EV fast charging; electrification watch. |
| BE | Bloom Energy; currently `status: pass` / `guardrails.blocked_symbols` until explicitly unblocked. |

## D. AI-stack & AI-defense names (`pure_ai` 5% + `ai_defense` 10%)

| Ticker | Sub-sleeve | Why |
|---|---|---|
| NVDA | `pure_ai` | AI infrastructure and GPUs; co-lead of the AI stack. |
| GOOGL | `pure_ai` | Cloud, Gemini foundation models and ad cash engine. |
| AMZN | `pure_ai` | AWS cloud, AI capex and power deals (confirmed 2026-12-19; eligible for dynamic Pure AI auto-buy). |
| AAPL | `pure_ai` | Devices and services; AI edge ecosystem. |
| ASML | `pure_ai` | Semiconductor lithography; foundational AI-stack supplier. |
| PLTR | `ai_defense` | Application and harness layer; government and enterprise AI. |
| CRWD | `ai_defense` | CrowdStrike; endpoint and cloud security. |
| S | `ai_defense` | SentinelOne; AI-driven endpoint security. |

Note: `ANT` (Anthropic, PBC Class A Common Stock) was added 2026-12-19 12:12 AM ET and explicitly **removed** by Chris on 2026-12-19 10:49 PM ET (`2026-12-19-remove-ant-watchlist.patch`).

## E. Macro & other monitored names

- Macro items are covered by Meridian's daily file at `investment/brief/macro/YYYY-MM-DD.md`; this file does not duplicate them.
- `RKLB` (Rocket Lab) is tagged to the `space` dynamic pool (17.5% whole fund) alongside `SPCX`.
- `HYPD` (Hyperion DeFi) and `BTC` (spot reference) are tracked outside the 5 Stocks dynamic sub-sleeves.
- Private names (Anduril, Saronic, Boom Supersonic, Sail Research, Glow, Figure AI) are tracked in [`private_watchlist.json`](./private_watchlist.json), not here.
