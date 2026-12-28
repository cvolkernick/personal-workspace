# FitDash CSS Token Audit

Read-only audit of `resistance-dashboard/static/styles.css` (5,818 lines) and its color-test and service-worker cache-busting pins against `master`. This document makes **zero** runtime or stylesheet changes; it is the baseline map before any future CSS tokenization or theme work.

---

## 1. `:root` Blocks and Custom Properties in `resistance-dashboard/static/styles.css`

### 1.1 Every `:root` block (2 total)

| # | Lines | Enclosing scope | Declarations | Notes |
| --- | --- | --- | --- | --- |
| 1 | `L1–L15` | Top-level `:root` | 12 custom properties (`L2–L13`) + `font-family: "Segoe UI", system-ui, -apple-system, sans-serif;` (`L14`) | Sole global design-token block in `styles.css`. |
| 2 | `L4531–L4533` | `@media (max-width: 720px)` (`L4530`, phone density) | `font-size: 16px;` (`L4532`) | Declares **0** custom properties; only locks root `rem` scaling on phone viewports. |

### 1.2 Every custom property declared in `styles.css`

Across the entire stylesheet there are **22 distinct custom property names** declared across **31 declarations**, referenced **340 times** via `var(--name)` (and **0** undeclared `var(--...)` references).

#### Global `:root` tokens (`L1–L15`, 12 properties, 330 `var()` uses)

| Custom property | Value | Decl. line | `var(--name)` uses | Notes / example usage lines |
| --- | --- | ---: | ---: | --- |
| `--bg` | `#0f1419` | `L2` | 18 | `L25`, `L38`, `L182`, `L943`, `L960`, … |
| `--bg-card` | `#1a2332` | `L3` | 10 | `L304`, `L993`, `L2532`, `L2587`, `L2739`, … |
| `--bg-elevated` | `#243044` | `L4` | 15 | `L161`, `L248`, `L1582`, `L2248`, `L2324`, … |
| `--text` | `#e7ecf3` | `L5` | 45 | `L108`, `L162`, `L183`, `L249`, `L622`, … (10 uses include a fallback; see note below) |
| `--muted` | `#8b9bb4` | `L6` | 62 | `L87`, `L152`, `L218`, `L321`, `L555`, … (5 uses include `#8b9bb4` fallback) |
| `--accent` | `#3d9cf0` | `L7` | 26 | `L213`, `L264`, `L541`, `L1502`, `L1504`, … (25 distinct lines; used twice on `L5279`: `.bm-up` & `.bm-down`) |
| `--accent-2` | `#5ce1a8` | `L8` | 27 | `L537`, `L1840`, `L2390`, `L2465`, `L2489`, … (1 use includes `#5ce1a8` fallback) |
| `--warn` | `#f0b429` | `L9` | 24 | `L545`, `L1262`, `L1275`, `L2299`, `L2338`, … |
| `--danger` | `#f07178` | `L10` | 16 | `L120`, `L549`, `L1915`, `L2433`, `L2498`, … (1 use includes `#f07178` fallback) |
| `--border` | `#2d3a4f` | `L11` | 78 | `L46`, `L47`, `L56`, `L76`, `L160`, … (most-used token) |
| `--radius` | `14px` | `L12` | 6 | `L57`, `L306`, `L1762`, `L4927`, `L4956`, `L5125` |
| `--shadow` | `0 8px 24px rgba(0, 0, 0, 0.35)` | `L13` | 3 | `L59`, `L308`, `L5127` |

> **`var(--name, fallback)` audit (18 occurrences):**
> - **Exact `:root` hex fallbacks (8):** `var(--danger, #f07178)` (`L3049`), `var(--accent-2, #5ce1a8)` (`L3099`), `var(--accent, #3d9cf0)` (`L3111`), `var(--muted, #8b9bb4)` (`L3716`, `L3927`, `L3956`, `L4094`, `L4124`).
> - **Drifted `--text` fallbacks (8):** `var(--text, #e8eef7)` (`L2897`, `L2953`, `L4102`, `L4129`, `L4154`) and `var(--text, #e8eef8)` (`L5708`, `L5761`, `L5799`) — both differ slightly from `--text: #e7ecf3`.
> - **Keyword fallbacks (2):** `var(--text, inherit)` (`L5559`, `L5577`).

#### Scoped / component custom properties (10 distinct names, 19 declarations, 10 `var()` uses)

| Custom property | Scope / selector | Value | Decl. line | `var(--name)` uses | Usage line(s) |
| --- | --- | --- | ---: | ---: | --- |
| `--td-1` | `#recovery-card` | `#f07178` | `L821` | 1 | `L880` |
| `--td-2` | `#recovery-card` | `#f08c3a` | `L822` | 1 | `L883` |
| `--td-3` | `#recovery-card` | `#f0c44a` | `L823` | 1 | `L886` |
| `--td-4` | `#recovery-card` | `#2db866` | `L824` | 1 | `L889` |
| `--td-5` | `#recovery-card` | `#2db866` | `L825` | 1 | `L892` |
| `--td-6` | `#recovery-card` | `#f0c44a` | `L826` | 1 | `L895` |
| `--td-7` | `#recovery-card` | `#f08c3a` | `L827` | 1 | `L898` |
| `--td-empty` | `#recovery-card` | `#2a3546` | `L828` | 1 | `L863` (`.td-seg`) |
| `--td-fill` | `.training-days[data-count="1"]` | `var(--td-1)` | `L880` | 1 | `L868` (`.td-seg.filled`) |
| `--td-fill` | `.training-days[data-count="2"]` | `var(--td-2)` | `L883` | *(shared above)* | `L868` |
| `--td-fill` | `.training-days[data-count="3"]` | `var(--td-3)` | `L886` | *(shared above)* | `L868` |
| `--td-fill` | `.training-days[data-count="4"]` | `var(--td-4)` | `L889` | *(shared above)* | `L868` |
| `--td-fill` | `.training-days[data-count="5"]` | `var(--td-5)` | `L892` | *(shared above)* | `L868` |
| `--td-fill` | `.training-days[data-count="6"]` | `var(--td-6)` | `L895` | *(shared above)* | `L868` |
| `--td-fill` | `.training-days[data-count="7"]` | `var(--td-7)` | `L898` | *(shared above)* | `L868` |
| `--muscle-glow` | `.body-region.map-under` | `rgba(240, 180, 41, 0.85)` | `L5629` | 1 | `L5637` (`.body-region.is-active, .body-region:focus-visible`) |
| `--muscle-glow` | `.body-region.map-on` | `rgba(92, 225, 168, 0.85)` | `L5630` | *(shared above)* | `L5637` |
| `--muscle-glow` | `.body-region.map-over` | `rgba(240, 113, 120, 0.9)` | `L5631` | *(shared above)* | `L5637` |
| `--muscle-glow` | `.body-region.map-gap` | `rgba(120, 135, 165, 0.8)` | `L5632` | *(shared above)* | `L5637` |

---

## 2. Literal Colors in `resistance-dashboard/static/styles.css`

All counts below exclude CSS comments (comments contain 8 `#...` strings, e.g., `#3d9cf0` at `L213` and issue numbers `#650`, `#118`, `#955`, `#986`, `#763`, `#392`, `#1482`, and 0 `rgba()`/`rgb()`/`hsl()` tokens).

### 2.1 Summary counts

| Category | Total occurrences | Distinct values | Inside `:root` (`L1–L15`) | Outside `:root` |
| --- | ---: | ---: | ---: | ---: |
| Hex literals (`#rgb` / `#rgba` / `#rrggbb` / `#rrggbbaa`) | **143** | **50** | 10 | 133 (47 distinct) |
| — `#rgb` (3-digit) | 3 | 1 (`#fff`) | 0 | 3 |
| — `#rgba` (4-digit) | 1 | 1 (`#000a`) | 0 | 1 |
| — `#rrggbb` (6-digit) | 139 | 48 | 10 | 129 |
| — `#rrggbbaa` (8-digit) | 0 | 0 | 0 | 0 |
| `rgba(...)` literals | **265** | **122** | 1 (`L13`) | 264 |
| `rgb(...)` literals | **0** | 0 | 0 | 0 |
| `hsl(...)` / `hsla(...)` literals | **0** | 0 | 0 | 0 |
| Modern color functions (`color-mix()`, `oklch()`, etc.) | **0** | 0 | 0 | 0 |

All 143 hex literals are lowercase in source (0 uppercase variants). All 265 `rgba(...)` literals use canonical `rgba(r, g, b, a)` spacing.

### 2.2 Literal hex values grouped by value (50 distinct, 143 total)

| Hex | Total | Outside `:root` | Example lines | Duplicates existing token? |
| --- | ---: | ---: | --- | --- |
| `#5ce1a8` | 16 | 15 | `L8`, `L433`, `L444`, `L447`, `L1903`, `L1957`, … | **Yes** — `--accent-2` (14 standalone, 1 `var()` fallback) |
| `#3d9cf0` | 12 | 11 | `L7`, `L168`, `L258`, `L469`, `L1834`, `L1903`, … | **Yes** — `--accent` (10 standalone, 1 `var()` fallback) |
| `#f07178` | 12 | 11 | `L10`, `L487`, `L821`, `L1966`, `L2694`, `L3049`, … | **Yes** — `--danger` (10 standalone incl. `--td-1` at `L821`, 1 `var()` fallback) |
| `#f0c14d` | 9 | 9 | `L462`, `L465`, `L1467`, `L2554`, `L2690`, `L3412`, … | No |
| `#8b9bb4` | 7 | 6 | `L6`, `L3716`, `L3927`, `L3956`, `L3972`, `L4094`, … | **Yes** — `--muted` (1 standalone, 5 `var()` fallbacks) |
| `#f0b429` | 7 | 6 | `L9`, `L451`, `L1831`, `L1906`, `L1963`, `L5329` (×2) | **Yes** — `--warn` (6 standalone) |
| `#6db7f5` | 6 | 6 | `L480`, `L483`, `L2558`, `L3419`, `L3804`, `L3899` | No |
| `#e8eef7` | 5 | 5 | `L2897`, `L2953`, `L4102`, `L4129`, `L4154` | No (near `--text` `#e7ecf3`; all 5 are `var(--text, …)` fallbacks) |
| `#f09098` | 5 | 5 | `L495`, `L498`, `L501`, `L3812`, `L3907` | No |
| `#2b7fd4` | 3 | 3 | `L168`, `L258`, `L4402` | No |
| `#5c6b82` | 3 | 3 | `L5332` (×2), `L5370` | No |
| `#e8eef8` | 3 | 3 | `L5708`, `L5761`, `L5799` | No (near `--text` `#e7ecf3`; all 3 are `var(--text, …)` fallbacks) |
| `#f5a3a8` | 3 | 3 | `L1171`, `L2494`, `L2507` | No |
| `#fff` | 3 | 3 | `L171`, `L4401`, `L5635` | No |
| `#0a121a` | 2 | 2 | `L660`, `L761` | No |
| `#1a2332` | 2 | 1 | `L3`, `L75` | **Yes** — `--bg-card` (1 standalone) |
| `#243044` | 2 | 1 | `L4`, `L75` | **Yes** — `--bg-elevated` (1 standalone) |
| `#2db866` | 2 | 2 | `L824`, `L825` | Local `#recovery-card` `--td-4` / `--td-5` decls only |
| `#7c9cff` | 2 | 2 | `L704`, `L772` | No |
| `#7dce91` | 2 | 2 | `L2566`, `L2663` | No |
| `#9deed0` | 2 | 2 | `L441`, `L1177` | No |
| `#c084fc` | 2 | 2 | `L1837`, `L1912` | No |
| `#c5d0de` | 2 | 2 | `L2570`, `L2679` | No |
| `#f08c3a` | 2 | 2 | `L822`, `L827` | Local `#recovery-card` `--td-2` / `--td-7` decls only |
| `#f0a0a0` | 2 | 2 | `L428`, `L1993` | No |
| `#f0b27a` | 2 | 2 | `L2574`, `L2671` | No |
| `#f0c44a` | 2 | 2 | `L823`, `L826` | Local `#recovery-card` `--td-3` / `--td-6` decls only |
| `#000a` | 1 | 1 | `L715` | No |
| `#0b0f14` | 1 | 1 | `L680` | No |
| `#0f1419` | 1 | 0 | `L2` | Defines `--bg` only (0 outside `:root`) |
| `#121820` | 1 | 1 | `L5367` | No |
| `#141824` | 1 | 1 | `L5603` | No |
| `#2a3546` | 1 | 1 | `L828` | Local `#recovery-card` `--td-empty` decl only |
| `#2d3a4f` | 1 | 0 | `L11` | Defines `--border` only (0 outside `:root`) |
| `#3dd68c` | 1 | 1 | `L701` | No |
| `#5b7cff` | 1 | 1 | `L772` | No |
| `#5b9fd4` | 1 | 1 | `L704` | No |
| `#6ecf9a` | 1 | 1 | `L701` | No |
| `#8fc4f5` | 1 | 1 | `L477` | No |
| `#d0a4ff` | 1 | 1 | `L2562` | No |
| `#d4a017` | 1 | 1 | `L2438` | No |
| `#e7ecf3` | 1 | 0 | `L5` | Defines `--text` only (0 outside `:root`) |
| `#e9edf7` | 1 | 1 | `L5686` | No |
| `#f0c36a` | 1 | 1 | `L2751` | No |
| `#f0d080` | 1 | 1 | `L459` | No |
| `#f5c542` | 1 | 1 | `L698` | No |
| `#f5d76e` | 1 | 1 | `L698` | No |
| `#f6d889` | 1 | 1 | `L1165` | No |
| `#ff6b6b` | 1 | 1 | `L695` | No |
| `#ff8a8a` | 1 | 1 | `L695` | No |

### 2.3 Duplicate-of-token hexes (candidates for later tokenization)

**7 of the 10 `:root` color tokens** are duplicated as literal hexes outside `:root`, totaling **51 non-`:root` occurrences** (**43 standalone** + **8 redundant `var(--token, #hex)` fallbacks**). The other 3 `:root` color tokens (`--bg` `#0f1419`, `--text` `#e7ecf3`, `--border` `#2d3a4f`) have **0** literal hex duplicates outside `:root`.

| Existing token | Hex | Non-`:root` duplicates | Exact lines (standalone) | Exact lines (`var()` fallback) | Test-pinned lines (see §3) |
| --- | --- | ---: | --- | --- | --- |
| `--accent-2` | `#5ce1a8` | 15 | `L433`, `L444`, `L447`, `L1903`, `L1957`, `L2687`, `L3033`, `L3169`, `L3769`, `L3785`, `L3989`, `L4071`, `L5330` (×2) | `L3099` | Selector-pinned: `L1903`, `L1957`, `L3989`; whole-file/JS-coupled: `L5330` (×2) |
| `--accent` | `#3d9cf0` | 11 | `L168`, `L258`, `L469`, `L1834`, `L1903`, `L1909`, `L1960`, `L3033`, `L3976`, `L4402` | `L3111` | Selector-pinned: `L469`, `L1834`, `L1903`, `L1909`, `L1960`, `L3976` |
| `--danger` | `#f07178` | 11 | `L487`, `L821` (`--td-1`), `L1966`, `L2694`, `L3777`, `L3788`, `L3982`, `L4076`, `L5331` (×2) | `L3049` | Selector-pinned: `L487`, `L821`, `L1966`, `L3982`; whole-file/JS-coupled: `L5331` (×2) |
| `--warn` | `#f0b429` | 6 | `L451`, `L1831`, `L1906`, `L1963`, `L5329` (×2) | — | Selector-pinned: `L451`, `L1831`, `L1906`, `L1963`; whole-file/JS-coupled: `L5329` (×2) |
| `--muted` | `#8b9bb4` | 6 | `L3972` | `L3716`, `L3927`, `L3956`, `L4094`, `L4124` | Selector-pinned: `L3972` |
| `--bg-card` | `#1a2332` | 1 | `L75` (`.auth-gate-mark` gradient) | — | None |
| `--bg-elevated` | `#243044` | 1 | `L75` (`.auth-gate-mark` gradient) | — | None |

> **High-leverage takeaway:** Of the **43** standalone duplicate-of-token hex occurrences:
> - **19** are completely unpinned by tests (`L75` ×2, `L168`, `L258`, `L433`, `L444`, `L447`, `L2687`, `L2694`, `L3033` ×2, `L3169`, `L3769`, `L3777`, `L3785`, `L3788`, `L4071`, `L4076`, `L4402`).
> - **18** are directly pinned as literal hex substrings inside specific selectors/declarations (`L451`, `L469`, `L487`, `L821`, `L1831`, `L1834`, `L1903` ×2, `L1906`, `L1909`, `L1957`, `L1960`, `L1963`, `L1966`, `L3972`, `L3976`, `L3982`, `L3989`; see §3).
> - **6** (`L5329` ×2, `L5330` ×2, `L5331` ×2) are muscle-map rules whose hexes are asserted whole-file by `test_muscle_coverage_2026_11_11.py` (which continues to pass as long as `:root` retains those hexes, though visually coupled to `muscleMapColor()` in `app.js`).

### 2.4 `rgba()` literals grouped by value (122 distinct, 265 total)

Of the 265 `rgba()` occurrences, **191 (72.1%)** use the exact RGB triplet of an existing `:root` color token across varying alpha values:

- `--accent-2` (`92, 225, 168`): 48 uses across 17 alphas
- `--warn` (`240, 180, 41`): 43 uses across 14 alphas
- `--danger` (`240, 113, 120`): 40 uses across 17 alphas
- `--accent` (`61, 156, 240`): 33 uses across 16 alphas
- `--bg-card` (`26, 35, 50`): 10 uses across 4 alphas
- `--bg` (`15, 20, 25`): 8 uses across 6 alphas
- `--border` (`45, 58, 79`): 6 uses across 3 alphas
- `--bg-elevated` (`36, 48, 68`): 2 uses across 2 alphas
- `--muted` (`139, 155, 180`): 1 use across 1 alpha

| `rgba()` literal | Count | Example lines | Matching `:root` RGB triplet |
| --- | ---: | --- | --- |
| `rgba(92, 225, 168, 0.45)` | 9 | `L2038`, `L2041`, `L2549`, `L3653`, `L3658`, `L3661`, … | `--accent-2` |
| `rgba(240, 180, 41, 0.45)` | 8 | `L1458`, `L2044`, `L2047`, `L3665`, `L3669`, `L3887`, … | `--warn` |
| `rgba(255, 255, 255, 0.1)` | 8 | `L3567`, `L3621`, `L3837`, `L4026`, `L4170`, `L5576`, … | — |
| `rgba(240, 113, 120, 0.45)` | 7 | `L2050`, `L2053`, `L2506`, `L3647`, `L3672`, `L3675`, … | `--danger` |
| `rgba(255, 255, 255, 0.08)` | 7 | `L1154`, `L3321`, `L3732`, `L4067`, `L4147`, `L5659`, … | — |
| `rgba(26, 35, 50, 0.9)` | 7 | `L437`, `L455`, `L473`, `L491`, `L2667`, `L2675`, … | `--bg-card` |
| `rgba(240, 113, 120, 0.95)` | 6 | `L2050`, `L2053`, `L2103`, `L3647`, `L3672`, `L3675` | `--danger` |
| `rgba(240, 180, 41, 0.35)` | 6 | `L1164`, `L1264`, `L3792`, `L4041`, `L5429`, `L5494` | `--warn` |
| `rgba(240, 180, 41, 0.95)` | 6 | `L2044`, `L2047`, `L2100`, `L3583`, `L3665`, `L3669` | `--warn` |
| `rgba(92, 225, 168, 0.95)` | 6 | `L2038`, `L2041`, `L3168`, `L3653`, `L3658`, `L3661` | `--accent-2` |
| `rgba(240, 113, 120, 0.55)` | 5 | `L1987`, `L2103`, `L4936`, `L4969`, `L5202` | `--danger` |
| `rgba(240, 180, 41, 0.55)` | 5 | `L2100`, `L3583`, `L4932`, `L4965`, `L5201` | `--warn` |
| `rgba(255, 255, 255, 0.03)` | 5 | `L59`, `L3064`, `L3320`, `L4027`, `L4146` | — |
| `rgba(255, 255, 255, 0.06)` | 5 | `L3369`, `L3566`, `L3620`, `L5573`, `L5797` | — |
| `rgba(92, 225, 168, 0.35)` | 5 | `L3068`, `L3765`, `L4031`, `L5215`, `L5423` | `--accent-2` |
| `rgba(0, 0, 0, 0.35)` | 4 | `L13` (`:root --shadow`), `L77`, `L3609`, `L4276` | — |
| `rgba(240, 113, 120, 0.1)` | 4 | `L3774`, `L3904`, `L4197`, `L4837` | `--danger` |
| `rgba(240, 113, 120, 0.35)` | 4 | `L1170`, `L2063`, `L3773`, `L4036` | `--danger` |
| `rgba(45, 58, 79, 0.9)` | 4 | `L1891`, `L1946`, `L2002`, `L3025` | `--border` |
| `rgba(61, 156, 240, 0.12)` | 4 | `L1575`, `L3007`, `L3298`, `L3896` | `--accent` |
| `rgba(61, 156, 240, 0.14)` | 4 | `L472`, `L4393`, `L4493`, `L5706` | `--accent` |
| `rgba(61, 156, 240, 0.45)` | 4 | `L2787`, `L3587`, `L3895`, `L4492` | `--accent` |
| `rgba(92, 225, 168, 0.55)` | 4 | `L1754`, `L2097`, `L3578`, `L3592` | `--accent-2` |
| `rgba(92, 225, 168, 0.9)` | 4 | `L2097`, `L3162`, `L3578`, `L3592` | `--accent-2` |
| `rgba(15, 20, 25, 0.35)` | 3 | `L1228`, `L1435`, `L3170` | `--bg` |
| `rgba(240, 180, 41, 0.08)` | 3 | `L1263`, `L4829`, `L5493` | `--warn` |
| `rgba(240, 180, 41, 0.12)` | 3 | `L1163`, `L3888`, `L5427` | `--warn` |
| `rgba(255, 255, 255, 0.04)` | 3 | `L3731`, `L3836`, `L5718` | — |
| `rgba(255, 255, 255, 0.05)` | 3 | `L3403`, `L5648`, `L5670` | — |
| `rgba(255, 255, 255, 0.14)` | 3 | `L378`, `L2648`, `L5798` | — |
| `rgba(61, 156, 240, 0.18)` | 3 | `L2952`, `L3341`, `L4249` | `--accent` |
| `rgba(61, 156, 240, 0.35)` | 3 | `L1576`, `L3800`, `L5707` | `--accent` |
| `rgba(92, 225, 168, 0.08)` | 3 | `L3007`, `L3298`, `L4192` | `--accent-2` |
| `rgba(92, 225, 168, 0.15)` | 3 | `L536`, `L2488`, `L4072` | `--accent-2` |
| `rgba(0, 0, 0, 0.28)` | 2 | `L1635`, `L1645` | — |
| `rgba(240, 113, 120, 0.08)` | 2 | `L37`, `L3809` | `--danger` |
| `rgba(240, 113, 120, 0.15)` | 2 | `L548`, `L4077` | `--danger` |
| `rgba(240, 180, 41, 0.06)` | 2 | `L1460`, `L4042` | `--warn` |
| `rgba(240, 180, 41, 0.1)` | 2 | `L3793`, `L4188` | `--warn` |
| `rgba(240, 180, 41, 0.14)` | 2 | `L454`, `L5760` | `--warn` |
| `rgba(240, 180, 41, 0.15)` | 2 | `L544`, `L4082` | `--warn` |
| `rgba(255, 255, 255, 0.28)` | 2 | `L1978`, `L3679` | — |
| `rgba(61, 156, 240, 0.08)` | 2 | `L3147`, `L3340` | `--accent` |
| `rgba(61, 156, 240, 0.15)` | 2 | `L540`, `L1503` | `--accent` |
| `rgba(61, 156, 240, 0.16)` | 2 | `L5412`, `L5437` | `--accent` |
| `rgba(61, 156, 240, 0.4)` | 2 | `L5414`, `L5439` | `--accent` |
| `rgba(92, 225, 168, 0.06)` | 2 | `L3069`, `L4032` | `--accent-2` |
| `rgba(92, 225, 168, 0.1)` | 2 | `L1175`, `L3766` | `--accent-2` |
| `rgba(92, 225, 168, 0.12)` | 2 | `L36`, `L436` | `--accent-2` |
| `rgba(92, 225, 168, 0.85)` | 2 | `L3817`, `L5630` | `--accent-2` |
| `rgba(0, 0, 0, 0.18)` | 1 | `L3864` | — |
| `rgba(0, 0, 0, 0.45)` | 1 | `L5615` | — |
| `rgba(120, 135, 165, 0.8)` | 1 | `L5632` | — |
| `rgba(139, 155, 180, 0.35)` | 1 | `L3781` | `--muted` |
| `rgba(148, 163, 184, 0.16)` | 1 | `L2682` | — |
| `rgba(148, 163, 184, 0.25)` | 1 | `L3598` | — |
| `rgba(148, 163, 184, 0.5)` | 1 | `L3598` | — |
| `rgba(148, 163, 184, 0.55)` | 1 | `L2569` | — |
| `rgba(15, 20, 25, 0.25)` | 1 | `L1326` | `--bg` |
| `rgba(15, 20, 25, 0.45)` | 1 | `L104` | `--bg` |
| `rgba(15, 20, 25, 0.92)` | 1 | `L4268` | `--bg` |
| `rgba(15, 20, 25, 0.94)` | 1 | `L4472` | `--bg` |
| `rgba(15, 20, 25, 0.96)` | 1 | `L4561` | `--bg` |
| `rgba(192, 132, 252, 0.5)` | 1 | `L2561` | — |
| `rgba(232, 176, 64, 0.55)` | 1 | `L2386` | — |
| `rgba(240, 113, 120, 0.06)` | 1 | `L4037` | `--danger` |
| `rgba(240, 113, 120, 0.12)` | 1 | `L1169` | `--danger` |
| `rgba(240, 113, 120, 0.14)` | 1 | `L490` | `--danger` |
| `rgba(240, 113, 120, 0.16)` | 1 | `L1988` | `--danger` |
| `rgba(240, 113, 120, 0.18)` | 1 | `L2493` | `--danger` |
| `rgba(240, 113, 120, 0.25)` | 1 | `L5271` | `--danger` |
| `rgba(240, 113, 120, 0.3)` | 1 | `L3808` | `--danger` |
| `rgba(240, 113, 120, 0.4)` | 1 | `L3903` | `--danger` |
| `rgba(240, 113, 120, 0.7)` | 1 | `L1969` | `--danger` |
| `rgba(240, 113, 120, 0.9)` | 1 | `L5631` | `--danger` |
| `rgba(240, 180, 41, 0.18)` | 1 | `L2483` | `--warn` |
| `rgba(240, 180, 41, 0.3)` | 1 | `L2060` | `--warn` |
| `rgba(240, 180, 41, 0.5)` | 1 | `L2553` | `--warn` |
| `rgba(240, 180, 41, 0.85)` | 1 | `L5629` | `--warn` |
| `rgba(240, 195, 106, 0.55)` | 1 | `L2778` | — |
| `rgba(240, 80, 90, 0.2)` | 1 | `L3824` | — |
| `rgba(240, 80, 90, 0.9)` | 1 | `L3822` | — |
| `rgba(244, 162, 97, 0.14)` | 1 | `L2674` | — |
| `rgba(244, 162, 97, 0.5)` | 1 | `L2573` | — |
| `rgba(255, 255, 255, 0.075)` | 1 | `L5650` | — |
| `rgba(255, 255, 255, 0.12)` | 1 | `L3863` | — |
| `rgba(255, 255, 255, 0.18)` | 1 | `L869` | — |
| `rgba(255, 255, 255, 0.22)` | 1 | `L5667` | — |
| `rgba(255, 255, 255, 0.26)` | 1 | `L5670` | — |
| `rgba(255, 255, 255, 0.45)` | 1 | `L3696` | — |
| `rgba(255, 255, 255, 0.55)` | 1 | `L2014` | — |
| `rgba(255, 255, 255, 0.7)` | 1 | `L3702` | — |
| `rgba(255, 255, 255, 0.75)` | 1 | `L3632` | — |
| `rgba(255, 255, 255, 0.88)` | 1 | `L5602` | — |
| `rgba(255, 255, 255, 0.92)` | 1 | `L3608` | — |
| `rgba(26, 35, 50, 0.35)` | 1 | `L1763` | `--bg-card` |
| `rgba(26, 35, 50, 0.85)` | 1 | `L4171` | `--bg-card` |
| `rgba(26, 35, 50, 0.98)` | 1 | `L55` | `--bg-card` |
| `rgba(36, 48, 68, 0.55)` | 1 | `L1763` | `--bg-elevated` |
| `rgba(36, 48, 68, 0.95)` | 1 | `L55` | `--bg-elevated` |
| `rgba(45, 127, 212, 0.35)` | 1 | `L140` | — |
| `rgba(45, 58, 79, 0.85)` | 1 | `L105` | `--border` |
| `rgba(45, 58, 79, 0.95)` | 1 | `L864` | `--border` |
| `rgba(61, 156, 240, 0.1)` | 1 | `L3801` | `--accent` |
| `rgba(61, 156, 240, 0.22)` | 1 | `L5712` | `--accent` |
| `rgba(61, 156, 240, 0.25)` | 1 | `L2955` | `--accent` |
| `rgba(61, 156, 240, 0.28)` | 1 | `L35` | `--accent` |
| `rgba(61, 156, 240, 0.5)` | 1 | `L2557` | `--accent` |
| `rgba(61, 156, 240, 0.65)` | 1 | `L2951` | `--accent` |
| `rgba(61, 156, 240, 0.9)` | 1 | `L3587` | `--accent` |
| `rgba(8, 10, 18, 0.26)` | 1 | `L5618` | — |
| `rgba(9, 12, 22, 0.62)` | 1 | `L5624` | — |
| `rgba(90, 200, 160, 0.12)` | 1 | `L4867` | — |
| `rgba(92, 225, 168, 0.14)` | 1 | `L5421` | `--accent-2` |
| `rgba(92, 225, 168, 0.2)` | 1 | `L3819` | `--accent-2` |
| `rgba(92, 225, 168, 0.25)` | 1 | `L2057` | `--accent-2` |
| `rgba(92, 225, 168, 0.3)` | 1 | `L1176` | `--accent-2` |
| `rgba(92, 225, 168, 0.4)` | 1 | `L4191` | `--accent-2` |
| `rgba(92, 225, 168, 0.65)` | 1 | `L3160` | `--accent-2` |
| `rgba(94, 196, 120, 0.14)` | 1 | `L2666` | — |
| `rgba(94, 196, 120, 0.5)` | 1 | `L2565` | — |
| `rgba(96, 124, 205, 0.16)` | 1 | `L5612` | — |

---

## 3. Literal-Hex Tests

### 3.1 `resistance-dashboard/tests/test_macro_colors.py`

Reads `resistance-dashboard/static/styles.css` (`L12`) and `resistance-dashboard/static/app.js` (`L13`) as raw text and performs **substring assertions** via `rule_body(CSS, selector)` (`L19–L25`, slicing `selector + " {"` to the next `"}"`) and `dataset(label)` (`L28–L35`). Because it checks raw source text rather than computed styles, replacing any pinned literal hex/rgba with `var(--...)` inside these selectors will fail the test unless the test is updated in lockstep.

Forbidden-family constants:
- `YELLOW` (`L15`): `("#f0b429", "#f0c14d", "#f0d080", "240, 180, 41", "240,180,41")`
- `BLUE` (`L16`): `("#3d9cf0", "#6db7f5", "#8fc4f5", "61, 156, 240", "61,156,240")`

#### CSS pins in `test_macro_colors.py`

| Test method (`test_macro_colors.py`) | CSS selector / declaration pinned | `styles.css` lines | Required literal substrings | Forbidden substrings |
| --- | --- | --- | --- | --- |
| `test_protein_uses_yellow_family` (`L39–L57`) | `#nutrition-stats .macro-stat.macro-protein` | `L450–L457` | `#f0b429`, `rgba(240, 180, 41, 0.14)` | `BLUE` |
| ″ | `#nutrition-stats .macro-stat.macro-protein .label` | `L458–L460` | `#f0d080` | `BLUE` |
| ″ | `#nutrition-stats .macro-stat.macro-protein .macro-split-v` | `L461–L463` | `#f0c14d` | `BLUE` |
| ″ | `.macro-chip.macro-protein` | `L1830–L1832` | `#f0b429` | `BLUE` |
| ″ | `.macro-progress-fill.macro-protein` | `L1905–L1907` | `#f0b429` | `BLUE` |
| ″ | `.inv-macro-pill.macro-protein` | `L2552–L2555` | `rgba(240, 180, 41, 0.5)`, `#f0c14d` | `BLUE` |
| ″ | `.chart-summary-chip.chip-protein` | `L3791–L3794` | `rgba(240, 180, 41, 0.35)`, `rgba(240, 180, 41, 0.1)` | `BLUE` |
| ″ | `.chart-summary-chip.chip-protein .chip-v` | `L3795–L3797` | `#f0c14d` | `BLUE` |
| ″ | `.macro-target-pill.pill-p` | `L3886–L3889` | `rgba(240, 180, 41, 0.45)`, `rgba(240, 180, 41, 0.12)` | `BLUE` |
| ″ | `.macro-target-pill.pill-p .mtp-v` | `L3890–L3892` | `#f0c14d` | `BLUE` |
| `test_carbs_use_blue_family` (`L59–L77`) | `#nutrition-stats .macro-stat.macro-carbs` | `L468–L475` | `#3d9cf0`, `rgba(61, 156, 240, 0.14)` | `YELLOW` |
| ″ | `#nutrition-stats .macro-stat.macro-carbs .label` | `L476–L478` | `#8fc4f5` | `YELLOW` |
| ″ | `#nutrition-stats .macro-stat.macro-carbs .macro-split-v` | `L479–L481` | `#6db7f5` | `YELLOW` |
| ″ | `.macro-chip.macro-carbs` | `L1833–L1835` | `#3d9cf0` | `YELLOW` |
| ″ | `.macro-progress-fill.macro-carbs` | `L1908–L1910` | `#3d9cf0` | `YELLOW` |
| ″ | `.inv-macro-pill.macro-carbs` | `L2556–L2559` | `rgba(61, 156, 240, 0.5)`, `#6db7f5` | `YELLOW` |
| ″ | `.chart-summary-chip.chip-carbs` | `L3799–L3802` | `rgba(61, 156, 240, 0.35)`, `rgba(61, 156, 240, 0.1)` | `YELLOW` |
| ″ | `.chart-summary-chip.chip-carbs .chip-v` | `L3803–L3805` | `#6db7f5` | `YELLOW` |
| ″ | `.macro-target-pill.pill-c` | `L3894–L3897` | `rgba(61, 156, 240, 0.45)`, `rgba(61, 156, 240, 0.12)` | `YELLOW` |
| ″ | `.macro-target-pill.pill-c .mtp-v` | `L3898–L3900` | `#6db7f5` | `YELLOW` |
| `test_fat_stays_purple_on_tiles_and_red_on_trends` (`L79–L104`) | `#nutrition-stats .macro-stat.macro-fat` | `L486–L493` | `#f07178`, `rgba(240, 113, 120, 0.14)` | `#c084fc` |
| ″ | `#nutrition-stats .macro-stat.macro-fat .label` | `L494–L496` | `#f09098` | — |
| ″ | `#nutrition-stats .macro-stat.macro-fat .macro-split-v` | `L497–L499` | `#f09098` | `#d0a4ff`, `#c084fc` |
| ″ | `#nutrition-stats .macro-stat.macro-fat .bar-logged` | `L500–L502` | `#f09098` | — |
| ″ | `.macro-chip.macro-fat` | `L1836–L1838` | `#c084fc` | — |
| ″ | `.macro-progress-fill.macro-fat` | `L1911–L1913` | `#c084fc` | — |
| ″ | `.inv-macro-pill.macro-fat` | `L2560–L2563` | `#d0a4ff` | — |
| ″ | `.chart-summary-chip.chip-fat .chip-v` | `L3811–L3813` | `#f09098` | — |
| ″ | `.macro-target-pill.pill-f .mtp-v` | `L3906–L3908` | `#f09098` | — |
| `test_global_tokens_and_non_macro_series_keep_their_hexes` (`L119–L147`) | `:root` declarations (whole-file check) | `L7`, `L9` | `--accent: #3d9cf0;`, `--warn: #f0b429;` | — |
| ″ | `.macro-progress-fill.macro-cals` | `L1902–L1904` | `linear-gradient(90deg, #5ce1a8, #3d9cf0)` | — |
| ″ | `.azm-swatch-roll` | `L3975–L3978` | `#3d9cf0` | — |
| ″ | `.guardrail-chip.yellow` | `L5201` | `rgba(240, 180, 41, 0.55)` | — |

#### `app.js` Chart.js dataset pins in `test_macro_colors.py`

- `test_fat_stays_purple_on_tiles_and_red_on_trends` (`L102–L103`): `"Fat %"` (`app.js:2748`, `rgba(240,113,120,0.4)`), `"Fat 7d avg"` (`app.js:2783`, `#f07178`).
- `test_trends_macro_chart_swaps_protein_and_carbs_only` (`L106–L117`): `"Protein %"` (`app.js:2737`, `rgba(240,180,41,0.45)`), `"Carbs %"` (`app.js:2726`, `rgba(61,156,240,0.45)`), `"Protein 7d avg"` (`app.js:2771`, `#f0b429`), `"Carbs 7d avg"` (`app.js:2759`, `#3d9cf0`).
- `test_global_tokens_and_non_macro_series_keep_their_hexes` (`L127–L147`): `"Weight (lb)"` (`app.js:1947`, `#3d9cf0`), `"Body fat (%)"` (`app.js:2002`, `rgba(240,180,41,0.28)`), `"Sleep (h)"` (`app.js:2177`, `rgba(240,180,41,0.45)` + `#3d9cf0`), `"14d median"` (`app.js:2296`, `#3d9cf0`), `"Daily tonnage (lb)"` (`app.js:1731`, `rgba(61,156,240,0.55)` + `#f0b429`), `"Water (ml)"` (`app.js:3084`, `rgba(61,156,240,0.45)` + `#f0b429`), `"first set (lb)"` (`app.js:3297`, `#3d9cf0`), `"Est. 1RM (Epley)"` (`app.js:3309`, `#f0b429`).

### 3.2 `resistance-dashboard/tests/muscle_map_colors.js`

Standalone Node test (also executed via subprocess by `resistance-dashboard/tests/test_muscle_coverage_2026_11_11.py` at `L974–L986`).

- **Source & extracted functions (`L6`, `L8–L21`, `L59–L64`):** Reads `resistance-dashboard/static/app.js` and extracts 4 functions into a minimal DOM harness:
  - `phaseBaroEsc` (`app.js:9183`)
  - `muscleMapColor` (`app.js:9296`)
  - `paintMuscleBodyMap` (`app.js:9327`)
  - `renderMuscleSets` (`app.js:9454`)
- **Pinned `FILLS` palette (`L69`):**
  - `under`: `#f0b429` (matches `--warn`)
  - `on`: `#5ce1a8` (matches `--accent-2`)
  - `over`: `#f07178` (matches `--danger`)
  - `gap`: `#5c6b82` (no `:root` token)
- **What is asserted:**
  - `muscleMapColor(state)` and `muscleMapColor({ id, state })` return `{ state, fill }` matching `FILLS` for all 4 states, and unknown/null inputs fall back to `gap` (`#5c6b82`) (`L71–L80`).
  - `renderMuscleSets(...)` renders each list dot as `<span class="muscle-map-dot map-(\w+)" style="background:(#[0-9a-f]+)" ...>` whose inline hex matches `FILLS[state]` (`L102–L109`, `L128–L132`, `L151–L152`) — note the regex explicitly requires a **literal lowercase `#hex`** in `style="background:..."`, not `var(--...)`.
  - List HTML does **not** include `#3b82f6` or `guardrail-dot` (`L120–L121`).
  - Each `.body-region` SVG node gets `class="body-region map-<state>"` and inline `node.style.fill === FILLS[state]` (`L133–L141`, `L153–L154`).
- **Coupled CSS pin in `test_muscle_coverage_2026_11_11.py` (`L960–L966`):** In addition to running `muscle_map_colors.js`, `test_list_dots_use_the_map_fill` asserts `for fill in ("#f0b429", "#5ce1a8", "#f07178", "#5c6b82"): self.assertIn(fill, color); self.assertIn(fill, CSS)`, which couples to `styles.css` `L5329–L5332` and `L5370`.

### 3.3 Other tests pinning literal hexes in `styles.css`

Beyond the two files above, 4 additional Python tests directly assert literal hexes in `resistance-dashboard/static/styles.css` (worth knowing before any tokenization pass):

- `resistance-dashboard/tests/test_header_brand_1027.py` (`L53–L54`): pins `--text: #e7ecf3;` and `--accent: #3d9cf0;`.
- `resistance-dashboard/tests/test_today_macro_bars.py` (`L60–L85`): pins `#5ce1a8`, `#3d9cf0`, `#f0b429`, `#f07178`, `rgba(240, 113, 120, 0.7)`, `#f0a0a0`, `linear-gradient(90deg, #5ce1a8, #3d9cf0)`, `#c084fc`, `var(--danger)`, `#7dce91`, `#f0b27a`, `#c5d0de` on `#nutrition-stats` / `.macro-progress-fill` / `#nutrition-micros` rules (`styles.css` `L1902–L1993`, `L2663–L2679`).
- `resistance-dashboard/tests/test_training_days_bar.py` (`L56–L65`): pins `--td-1: #f07178;` through `--td-7: #f08c3a;` and `--td-empty: #2a3546;` plus `--td-fill: var(--td-N);` (`styles.css` `L821–L828`, `L880–L898`) and matching uppercase hexes in `static/training-days.js`.
- `resistance-dashboard/tests/test_trends_azm.py` (`L69–L72`): pins `#8b9bb4` (`.azm-swatch-daily`, `L3972`), `#3d9cf0` (`.azm-swatch-roll`, `L3976`), `#f07178` (`.azm-swatch-trend`, `L3982`), `#5ce1a8` (`.azm-swatch-target`, `L3989`).

---

## 4. Service-Worker Cache-Busting Pins

`resistance-dashboard/server.py` (`static_cache_control`, `L2289–L2297`) serves every `?v=` static URL with `Cache-Control: public, max-age=31536000, immutable` (1 year) and `/sw.js` with `no-cache`. `sw.js` (`L62–L76`) additionally serves `?v=` assets **stale-while-revalidate**. If `styles.css` bytes change without a new `?v=` tag, phones keep the stale CSS for up to a year (the regression documented from `#1343`).

### 4.1 Current `styles.css` pin locations

| File | Line(s) | Current value | Role |
| --- | --- | --- | --- |
| `resistance-dashboard/static/index.html` | `L16` | `<link rel="stylesheet" href="/styles.css?v=ux-overhaul-1" />` | Browser stylesheet load URL (`?v=` tag) |
| `resistance-dashboard/static/sw.js` | `L5` | `const CACHE = "fitdash-shell-v194";` | Active SW cache bucket; `activate` (`L39–L45`) evicts all other buckets |
| `resistance-dashboard/static/sw.js` | `L9` (in `PRECACHE` `L6–L31`) | `"/styles.css?v=ux-overhaul-1",` | Precache list installed on SW activation (`L33–L37`) |
| `resistance-dashboard/tests/static_asset_pins.json` | `L38–L41` | `"styles.css": { "sha256": "b456ab0e32b3f9c940c9b1aca4932d3d48b6fca0c6718764f0ff317e76494a06", "v": "ux-overhaul-1" }` | Expected `v` tag + content digest for CI pin guard (1 of 15 pinned assets) |

*(Note: `resistance-dashboard/static/index.html` `L6` also sets `<meta name="theme-color" content="#0f1419" />`, matching `--bg`.)*

### 4.2 Steps required by `resistance-dashboard/tests/test_static_asset_pins.py`

When any byte of a pinned asset (such as `styles.css`) changes, `test_static_asset_pins.py` (`L11–L17`, `L42–L87`) requires **all three** of the following updates in the same change:

1. **Bump the `?v=` tag** in both `resistance-dashboard/static/index.html` (`L16`) **and** the `PRECACHE` array in `resistance-dashboard/static/sw.js` (`L9`).
2. **Bump `CACHE`** in `resistance-dashboard/static/sw.js` (`L5`, e.g., `fitdash-shell-v194` → `fitdash-shell-v195`) so old precached buckets are deleted on `activate`.
3. **Update both `v` and `sha256`** for `"styles.css"` in `resistance-dashboard/tests/static_asset_pins.json` (`L38–L41`). Updating only `sha256` while keeping the old `v` defeats the guard and breaks immutable-cached mobile clients.

What `StaticAssetPinTests` (`L64–L87`) enforces:
- `test_every_changed_asset_has_a_new_version_tag` (`L68–L70`): runs `stale_tag_problems()` (`L42–L61`), failing if `pin["v"] == tag` while `sha256(file) != pin["sha256"]`, or if `pin["v"] != tag`, or if an asset is missing from `static_asset_pins.json`.
- `test_pins_cover_exactly_the_versioned_assets` (`L72–L74`): `sorted(pins)` must equal `sorted(versioned_assets(index.html))` matched by `_ASSET_RE` (`L31`).
- `test_sw_precaches_the_same_versioned_urls` (`L76–L78`): every `/{name}?v={tag}` from `index.html` must appear verbatim in `sw.js`.
- `test_detects_content_change_under_old_tag` (`L80–L87`): self-test replaying `#1343` against `stale_tag_problems()`.

### 4.3 Secondary test blast radius when bumping `styles.css?v=` and `CACHE`

In addition to `test_static_asset_pins.py`, many feature tests hardcode the current version strings and must be updated whenever `styles.css?v=` or `CACHE` bumps:
- **16 test files** assert `styles.css?v=ux-overhaul-1`: `test_energy_weight_align.py`, `test_guardrail_gap_ff4.py`, `test_guardrails_1026.py`, `test_header_brand_1027.py`, `test_hidrate_client.py`, `test_kitchen_collapse.py`, `test_manual_log_last_perf_920.py`, `test_meal_carousel_fill.py`, `test_more_collapse.py`, `test_pace_rows_mobile.py`, `test_planet_fitness_launch.py`, `test_refresh_scopes.py`, `test_today_macro_bars.py`, `test_training_days_bar.py`, `test_trends_azm.py`, `test_trends_order_2026_11_14.py`.
- **33 test files** assert `fitdash-shell-v194`: the 16 above (except `test_hidrate_client.py`) plus `test_body_fat_google_health.py`, `test_calorie_rolling_avg.py`, `test_edit_log_date.py`, `test_history_sets.py`, `test_hsa.py`, `test_ingredient_form_micros.py`, `test_log_library_select.py`, `test_log_only_session_1411.py`, `test_main_lifts_1024.py`, `test_manual_log_second_set_963.py`, `test_quest_resync_1304.py`, `test_speed_golden_1172.py`, `test_targets_write.py`, `test_trends_layout_1070.py`, `test_trends_rhr.py`, `test_trends_steps.py`, `test_trends_volume_7d.py`, `test_weekly_review_trends.py`.

---

## 5. Risks and Prerequisites Before Any `styles.css` Edit

1. **Immutable 1-year cache + SW precache lockstep (Risk: stale mobile UI like `#1343`):** Any byte change to `styles.css` requires bumping `?v=` in `static/index.html` (`L16`) and `static/sw.js` (`L9`), bumping `CACHE` in `static/sw.js` (`L5`), updating `styles.css` (`v` + `sha256`) in `tests/static_asset_pins.json` (`L38–L41`), and updating the 16 (`?v=`) / 33 (`CACHE`) tests that pin those strings. Batch CSS token edits into coherent slices rather than many tiny PRs to avoid churn across 33+ test files.
2. **Raw-text color assertions block blind hex-to-`var()` swaps:** `test_macro_colors.py`, `test_today_macro_bars.py`, `test_trends_azm.py`, `test_training_days_bar.py`, `test_header_brand_1027.py`, and `test_muscle_coverage_2026_11_11.py` assert literal `#hex` / `rgba(...)` strings inside `styles.css` rule bodies (and exact `:root` declarations for `--text`, `--accent`, `--warn`). Tokenizing any of those 18 selector-pinned standalone hexes or macro `rgba()` values requires updating the corresponding tests intentionally, not silently.
3. **JS/Canvas/SVG inline colors are decoupled from CSS tokens:** Chart.js datasets in `static/app.js`, muscle-map inline `style.fill` / `style="background:#hex"` in `muscleMapColor()` (`app.js:9296`, pinned by `tests/muscle_map_colors.js`), the training-days palette in `static/training-days.js`, and `<meta name="theme-color" content="#0f1419">` (`static/index.html:6`) all duplicate `:root` hex values outside CSS. Changing a `:root` token value without a JS token bridge (e.g., `getComputedStyle(document.documentElement)`) will cause visual drift between CSS chrome and charts/SVG diagrams.
4. **265 `rgba()` literals (191 matching `:root` RGB triplets):** Tokenizing hex colors alone leaves 264 non-`:root` `rgba()` literals hardcoded. Before introducing a second theme or changing palette values, decide on an alpha strategy (e.g., `color-mix(in srgb, var(--accent) 14%, transparent)` vs. RGB-channel tokens like `--accent-rgb: 61, 156, 240`) and verify iOS Safari / PWA WebKit support.
5. **Preserve selector formatting and media-query boundaries:** Multiple tests parse `styles.css` with naive string slicing (`selector + " {"` in `test_macro_colors.py` / `test_today_macro_bars.py`, `@media (max-width: 720px)` / `@media (min-width: 720px)` / `@media (min-width: 800px)` markers in `test_today_macro_bars.py`, `test_training_days_bar.py`, `test_muscle_coverage_2026_11_11.py`). Avoid reformatting selectors, renaming media breakpoints, or moving `:root` blocks without running the full Python + Node test suites (`cd resistance-dashboard && python3 -m pytest -q tests` and `python3 scripts/run_ci_tests.py`).
6. **Clean up minor pre-existing drift deliberately:** The 8 `var(--text, #e8eef7)` / `var(--text, #e8eef8)` fallbacks (`L2897`, `L2953`, `L4102`, `L4129`, `L4154`, `L5708`, `L5761`, `L5799`) are dead fallbacks (since `--text: #e7ecf3` is always defined on `:root`) and can be simplified to `var(--text)` in a future cleanup pass.
