# FitDash Lift Prescription Text Formats

Reference for [`resistance-dashboard/rt_dashboard/rx_format.py`](../rt_dashboard/rx_format.py), which is the source of truth for formatting, parsing, splitting, and annotating lift prescription strings across FitDash.

---

## Overview and Constants

`rt_dashboard.rx_format` supports two prescription text shapes—the **current explicit (v2) format** and the **legacy compact format**—so both parse to the same `(weight_lbs, reps, sets)` triple and exercise title split `(name, detail)`.

| Constant / Symbol | Value | Unicode | Role |
| --- | --- | --- | --- |
| `TIMES` | `×` | `U+00D7` (MULTIPLICATION SIGN) | Multiplier between load, reps, and sets. |
| `DASH` | `—` | `U+2014` (EM DASH) | Separator between exercise name and prescription (or cue-only text) in v2 titles. |
| Middle dot (in `lift_task_title`) | `·` | `U+00B7` (MIDDLE DOT) | Separator between a prescription and a trailing cue (`<name> — <rx> · <cue>`). |
| `TITLE_NEW` | `r"^(?P<name>.+?)\s+\u2014\s+(?P<detail>.+)$"` | — | Matches em-dash v2 titles (accepted by `split_lift_title` only when `detail` parses with non-`None` `reps`). |
| `TITLE_LEGACY` | `r"^(?P<name>.+?)\s+\((?P<detail>[^)]*)\)\s*$"` | — | Matches legacy parenthesized titles (`Name (detail)`), preserving any earlier parentheses in `Name`. |

---

## Prescription and Title Formats

### Current Explicit Format (v2)

- **Order:** **reps first, sets second**, with optional load prepended.
- **Spacing:** Spaces are always emitted around `×` (`U+00D7`). During parsing, at least one whitespace character on **both** sides of `×` between reps and sets (`\s+×\s+`) is what distinguishes the v2 format from the legacy format.
- **Text shapes:**
  - Weighted explicit: `<load> lb × <reps> rep(s) × <sets> set(s)` — e.g. `75 lb × 5 reps × 3 sets`
  - Unweighted explicit: `<reps> rep(s) × <sets> set(s)` — e.g. `12 reps × 2 sets`
  - Compact (`explicit=False`): omits the `rep(s)` / `set(s)` words while keeping **reps first** and spaces around `×` — e.g. `75 lb × 5 × 3`, `12 × 2`
- **Exercise title shapes (`lift_task_title`):**
  - Prescription only: `<Name> — <rx>` — e.g. `Incline Press — 75 lb × 5 reps × 3 sets`
  - Prescription + cue: `<Name> — <rx> · <cue>` — e.g. `Incline Press — 75 lb × 5 reps × 3 sets · Pause 1s at chest`
  - Cue only (empty `rx`): `<Name> — <cue>` — e.g. `Band Pull-Apart — Controlled tempo`
  - Name only (empty `rx` and `cue`): `<Name>` — e.g. `Band Pull-Apart`

### Legacy Format

- **Order:** **sets first, reps second**, with no spaces around `×`.
- **Characters:** Originally emitted with `×` (`U+00D7`); when parsing, `_LEGACY` also accepts ASCII `x` or `X` (with optional surrounding whitespace) and extracts load separately via `<load> lb`.
- **Text shapes:**
  - Weighted: `<load> lb <sets>×<reps>` — e.g. `75.0 lb 3×5`
  - Unweighted: `<sets>×<reps>` — e.g. `2×7`
- **Exercise title shape:**
  - `<Name> (<detail>)` — e.g. `Incline Press (75.0 lb 3×5)`, `Ab Crunch Machine (2×12)`
  - Exercise names containing parentheses are supported because `TITLE_LEGACY` matches only the final `(...)` group: `Cable Curl (EZ Bar) (35 lb 3×12)` splits into `("Cable Curl (EZ Bar)", "35 lb 3×12")`.

### Side-by-Side Comparison

| Form | Prescription / Title | `split_lift_title` | `parse_rx` on detail / text |
| --- | --- | --- | --- |
| Explicit weighted | `75 lb × 5 reps × 3 sets` | — | `(75.0, 5, 3)` |
| Legacy weighted | `75.0 lb 3×5` | — | `(75.0, 5, 3)` |
| Explicit unweighted | `12 reps × 2 sets` | — | `(None, 12, 2)` |
| Legacy unweighted | `2×12` | — | `(None, 12, 2)` |
| Explicit title | `Incline Press — 75 lb × 5 reps × 3 sets` | `("Incline Press", "75 lb × 5 reps × 3 sets")` | `(75.0, 5, 3)` |
| Legacy title | `Incline Press (75.0 lb 3×5)` | `("Incline Press", "75.0 lb 3×5")` | `(75.0, 5, 3)` |
| Explicit title with parens in name | `Cable Curl (EZ Bar) — 35 lb × 12 reps × 3 sets` | `("Cable Curl (EZ Bar)", "35 lb × 12 reps × 3 sets")` | `(35.0, 12, 3)` |
| Legacy title with parens in name | `Cable Curl (EZ Bar) (35 lb 3×12)` | `("Cable Curl (EZ Bar)", "35 lb 3×12")` | `(35.0, 12, 3)` |

---

## Public Functions

| Function | Inputs | Output | Synthetic Examples |
| --- | --- | --- | --- |
| `fmt_load(w)` | `w`: int, float, or numeric string accepted by `float()` | `str`: integer string if within `1e-9` of a whole number, else `f"{float(w):g}"` | `fmt_load(75.0)` → `"75"`<br>`fmt_load(42.5)` → `"42.5"`<br>`fmt_load("60.0")` → `"60"` |
| `format_rx(weight_lbs, reps, sets, *, explicit=True)` | `weight_lbs`: numeric or `None`; `reps`: int-like; `sets`: int-like; `explicit`: keyword-only `bool` (default `True`) | `str`: formatted v2 prescription (reps first, sets second, spaced `×`) | `format_rx(75.0, 5, 3)` → `"75 lb × 5 reps × 3 sets"`<br>`format_rx(None, 12, 2)` → `"12 reps × 2 sets"`<br>`format_rx(50, 8, 1)` → `"50 lb × 8 reps × 1 set"`<br>`format_rx(75, 5, 3, explicit=False)` → `"75 lb × 5 × 3"` |
| `lift_task_title(name, rx, cue="")` | `name: str`, `rx: str`, `cue: str = ""` | `str`: combined task title using `—` (`U+2014`) and optional `·` (`U+00B7`) | `lift_task_title("Incline Press", "75 lb × 5 reps × 3 sets")` → `"Incline Press — 75 lb × 5 reps × 3 sets"`<br>`lift_task_title("Incline Press", "75 lb × 5 reps × 3 sets", "Pause 1s at chest")` → `"Incline Press — 75 lb × 5 reps × 3 sets · Pause 1s at chest"`<br>`lift_task_title("Band Pull-Apart", "", "Controlled tempo")` → `"Band Pull-Apart — Controlled tempo"` |
| `parse_rx(text)` | `text: str` (handles `""` and `None`) | `Tuple[Optional[float], Optional[int], Optional[int]]`: `(weight_lbs, reps, sets)` | `parse_rx("75 lb × 5 reps × 3 sets")` → `(75.0, 5, 3)`<br>`parse_rx("75.0 lb 3×5")` → `(75.0, 5, 3)`<br>`parse_rx("2×7 · Find working weight")` → `(None, 7, 2)`<br>`parse_rx("Warm up 5 min")` → `(None, None, None)` |
| `split_lift_title(title)` | `title: str` (handles `""` and `None`) | `Tuple[str, str]`: `(name, detail)` for either title shape, or `(stripped_title, "")` when neither matches | `split_lift_title("Incline Press — 75 lb × 5 reps × 3 sets")` → `("Incline Press", "75 lb × 5 reps × 3 sets")`<br>`split_lift_title("Cable Curl (EZ Bar) (35 lb 3×12)")` → `("Cable Curl (EZ Bar)", "35 lb 3×12")`<br>`split_lift_title("Sleep — 7.5h target")` → `("Sleep — 7.5h target", "")` |
| `catalog_unit_hint(cat_ex)` | `cat_ex: Optional[dict]` (exercise catalog entry with optional `weight_unit_hint`, `unit_hint`, `name`, `equipment`) | `str`: human-readable load unit hint (defaults to `"lbs"`) | `catalog_unit_hint({"name": "DB Flat Press", "equipment": ["bench"]})` → `"lbs per dumbbell"`<br>`catalog_unit_hint({"name": "Lat Pulldown", "equipment": ["cable"]})` → `"lbs (pin stack)"`<br>`catalog_unit_hint(None)` → `"lbs"` |

---

## Detailed Behavior and Edge Cases

### Load Formatting (`fmt_load`)

- Converts input with `n = float(w)`.
- If `abs(n - round(n)) < 1e-9`, formats as `str(int(round(n)))` so whole-number floats have no trailing `.0`:
  - `fmt_load(75.0)` → `"75"`
  - `fmt_load(0)` → `"0"`
  - `fmt_load(75.0000000001)` → `"75"`
- Otherwise uses Python's general format `f"{n:g}"`, dropping trailing fractional zeros:
  - `fmt_load(42.5)` → `"42.5"`
  - `fmt_load(12.25)` → `"12.25"`

### Singular and Plural Forms (`format_rx`)

When `explicit=True` (the default), `format_rx` casts `reps` and `sets` to `int` and uses singular for `1` and plural for all other integers (including `0`):

| Call | Output |
| --- | --- |
| `format_rx(50, 1, 1)` | `"50 lb × 1 rep × 1 set"` |
| `format_rx(50, 8, 1)` | `"50 lb × 8 reps × 1 set"` |
| `format_rx(50, 1, 4)` | `"50 lb × 1 rep × 4 sets"` |
| `format_rx(42.5, 13, 2)` | `"42.5 lb × 13 reps × 2 sets"` |
| `format_rx(None, 0, 3)` | `"0 reps × 3 sets"` |

When `explicit=False` (keyword-only), the words `rep`/`reps` and `set`/`sets` are omitted, but the order remains **reps first, sets second** with spaces around `×`:

- `format_rx(75, 5, 3, explicit=False)` → `"75 lb × 5 × 3"`
- `format_rx(None, 12, 2, explicit=False)` → `"12 × 2"`

`format_rx` never emits the legacy sets-first unspaced form (`3×5`).

### Missing or Nonpositive Weights

- In `format_rx`, the load prefix (`<load> lb × `) is included **only** when `weight_lbs is not None and float(weight_lbs) > 0`.
- `None`, `0`, `0.0`, and negative values all omit the weight prefix:
  - `format_rx(None, 12, 2)` → `"12 reps × 2 sets"`
  - `format_rx(0, 8, 3)` → `"8 reps × 3 sets"`
  - `format_rx(-10, 8, 3)` → `"8 reps × 3 sets"`
- In `parse_rx`, when no load matches, the returned `weight_lbs` element is `None` (e.g. `parse_rx("12 reps × 2 sets")` → `(None, 12, 2)`).

### Cues

- `lift_task_title(name, rx, cue="")` handles all four truthiness combinations of `rx` and `cue`:
  - Both `rx` and `cue`: `f"{name} — {rx} · {cue}"`
    - `lift_task_title("Incline Press", "75 lb × 5 reps × 3 sets", "Pause 1s at chest")` → `"Incline Press — 75 lb × 5 reps × 3 sets · Pause 1s at chest"`
  - `rx` only (`cue == ""`): `f"{name} — {rx}"`
    - `lift_task_title("Incline Press", "75 lb × 5 reps × 3 sets")` → `"Incline Press — 75 lb × 5 reps × 3 sets"`
  - `cue` only (`rx == ""`): `f"{name} — {cue}"` (uses `—`, not `·`)
    - `lift_task_title("Band Pull-Apart", "", "Controlled tempo")` → `"Band Pull-Apart — Controlled tempo"`
  - Neither `rx` nor `cue`: `name`
    - `lift_task_title("Band Pull-Apart", "")` → `"Band Pull-Apart"`
- **Splitting titles with cues:**
  - When `rx` is present, `split_lift_title` keeps the trailing `· <cue>` inside `detail`:
    - `split_lift_title("Incline Press — 75 lb × 5 reps × 3 sets · Pause 1s")` → `("Incline Press", "75 lb × 5 reps × 3 sets · Pause 1s")`
  - When `rx` is absent (`<Name> — <cue>`), `parse_rx(cue)[1]` is `None`, so `split_lift_title` does **not** split on `—`:
    - `split_lift_title("Band Pull-Apart — Controlled tempo")` → `("Band Pull-Apart — Controlled tempo", "")`
- **Parsing text with cues:**
  - `parse_rx` uses `.search(...)`, so trailing cues are normally ignored:
    - `parse_rx("75 lb × 5 reps × 3 sets · Pause 1s")` → `(75.0, 5, 3)`
    - `parse_rx("2×7 · Find working weight")` → `(None, 7, 2)`
  - Subtlety with numbers + `lb` inside a cue: in the v2 path (`_NEW`), weight must immediately precede `× <reps>`, so a trailing weight in a cue is ignored (`parse_rx("12 reps × 2 sets · Try 20 lb next time")` → `(None, 12, 2)`). In the legacy/fallback path, `_WEIGHT` searches the entire string, so a trailing `<N> lb` in a cue will be captured (`parse_rx("2×7 · Try 20 lb next time")` → `(20.0, 7, 2)`).

### Parsing Precedence and Regex Rules (`parse_rx`)

`parse_rx(text)` tries `_NEW` first, then falls back to `_LEGACY` and `_WEIGHT`:

1. **v2 / explicit pattern (`_NEW`, case-insensitive):**
   ```text
   (?:(?P<w>\d+(?:\.\d+)?)\s*lb\s*×\s*)?(?P<reps>\d+)(?:\s*reps?)?\s+×\s+(?P<sets>\d+)(?:\s*sets?)?
   ```
   - Requires Unicode `×` (`U+00D7`) with **at least one space on both sides** between reps and sets (`\s+×\s+`).
   - Words `rep`/`reps` and `set`/`sets` are optional and case-insensitive:
     - `parse_rx("50 LB × 1 REP × 1 SET")` → `(50.0, 1, 1)`
     - `parse_rx("75 lb × 5 × 3")` → `(75.0, 5, 3)`
     - `parse_rx("5 × 3")` → `(None, 5, 3)` (reps=5, sets=3)
   - Because the optional load group requires `lb` immediately followed by `\s*×` (not `lbs`), `"75 lbs × 5 reps × 3 sets"` matches `_NEW` without the weight group and returns `(None, 5, 3)`.
2. **Legacy pattern (`_LEGACY`) + independent weight pattern (`_WEIGHT`, case-insensitive):**
   - `_LEGACY`: `(?P<sets>\d+)\s*[×xX]\s*(?P<reps>\d+)` — interprets **first number as sets, second as reps**.
   - `_WEIGHT`: `(\d+(?:\.\d+)?)\s*lb` — searches anywhere in `text` (also matches `"75 lbs"` because there is no trailing boundary).
   - Examples that fall through `_NEW` into `_LEGACY`:
     - Unspaced `×`: `parse_rx("75.0 lb 3×5")` → `(75.0, 5, 3)`
     - ASCII `x` or `X` (with or without spaces): `parse_rx("75 lb 3x5")`, `parse_rx("75 lb 3 x 5")`, `parse_rx("75 lb 3X5")` → all `(75.0, 5, 3)`
     - Space on only one side of `×`: `parse_rx("3× 5")` → `(None, 5, 3)` (sets=3, reps=5)
     - Plural `lbs` with legacy multiplier: `parse_rx("75 lbs 3×5")` → `(75.0, 5, 3)`

### Exercise Titles and Legacy Parentheses (`split_lift_title`)

`split_lift_title(title)` strips outer whitespace (`t = (title or "").strip()`), then applies two matchers in order:

1. **`TITLE_NEW` (`<name> — <detail>`):**
   - Splits at the first `\s+—\s+` (`name` is non-greedy `.+?`).
   - **Guard:** Accepted **only** if `parse_rx(detail)[1] is not None` (i.e. `detail` contains a parseable reps/sets expression—either v2 or legacy).
   - Non-lift em-dash titles fail this guard and are not split on `—`:
     - `split_lift_title("Sleep — 7.5h target")` → `("Sleep — 7.5h target", "")`
     - `split_lift_title("Weighted Carry — 40 lb")` → `("Weighted Carry — 40 lb", "")` (weight only, `reps` is `None`)
2. **`TITLE_LEGACY` (`<name> (<detail>)`):**
   - Anchored at the end of the string with `[^)]*` inside the final parentheses, so earlier parenthesized qualifiers in the exercise name stay intact in `name`:
     - `split_lift_title("Cable Curl (EZ Bar) (35 lb 3×12)")` → `("Cable Curl (EZ Bar)", "35 lb 3×12")`
     - `split_lift_title("Cable Curl (EZ Bar) — 35 lb × 12 reps × 3 sets")` → `("Cable Curl (EZ Bar)", "35 lb × 12 reps × 3 sets")` (matched by `TITLE_NEW`)
   - **Important existing behavior:** `TITLE_LEGACY` does **not** run the `parse_rx` guard on `detail`. Any title ending with ` (<text>)` splits at that trailing parenthetical group even without a prescription:
     - `split_lift_title("Cable Curl (EZ Bar)")` → `("Cable Curl", "EZ Bar")`

### Unrecognized Input

| Function | Unrecognized Input | Return Value |
| --- | --- | --- |
| `parse_rx` | `""`, `None`, `"Warm up 5 min"` | `(None, None, None)` |
| `parse_rx` | `"75 lb"` (load only, no reps/sets) | `(75.0, None, None)` |
| `split_lift_title` | `""`, `None` | `("", "")` |
| `split_lift_title` | `"Walk 20 min"` (plain text) | `("Walk 20 min", "")` |
| `split_lift_title` | `"Sleep — 7.5h target"` (em-dash without reps/sets) | `("Sleep — 7.5h target", "")` |
| `catalog_unit_hint` | `None`, `"barbell"` (non-`dict`), `{}` (empty `dict`), unknown equipment | `"lbs"` |

---

## `catalog_unit_hint` Precedence and Load-Unit Categories

`catalog_unit_hint(cat_ex)` inspects an exercise catalog dictionary (`weight_unit_hint`, `unit_hint`, `name`, and `equipment`) and returns the first matching load-unit hint in strict top-to-bottom order. Both `name` and each element of `equipment` are lowercased before matching.

| Priority | Category | Match Condition (First Match Wins) | Returned Hint | Synthetic Example |
| ---: | --- | --- | --- | --- |
| 0 | Non-dict guard | `not isinstance(cat_ex, dict)` | `"lbs"` | `catalog_unit_hint(None)` → `"lbs"` |
| 1 | Explicit catalog override | `str(cat_ex.get("weight_unit_hint") or cat_ex.get("unit_hint") or "").strip()` is non-empty | Trimmed override value | `{"name": "Sled Push", "weight_unit_hint": "lbs on sled", "unit_hint": "ignored"}` → `"lbs on sled"`<br>`{"name": "Band Row", "unit_hint": "band color"}` → `"band color"` |
| 2 | Assisted / counterbalance | `"assisted"` in `name` **or** `"assisted_bodyweight"` in `eq_set` (exact token) | `"lbs counterbalance"` | `{"name": "Assisted Pull-Up", "equipment": ["machine"]}` → `"lbs counterbalance"`<br>`{"name": "Dip", "equipment": ["assisted_bodyweight"]}` → `"lbs counterbalance"` |
| 3 | Dumbbell | `"dumbbell"` in any equipment item **or** `name.startswith("db ")` **or** `"dumbbell"` in `name` | `"lbs per dumbbell"` | `{"name": "DB Flat Press", "equipment": ["bench"]}` → `"lbs per dumbbell"`<br>`{"name": "Lateral Raise", "equipment": ["dumbbells"]}` → `"lbs per dumbbell"` |
| 4 | Kettlebell | `"kettlebell"` in any equipment item **or** `name.startswith("kb ")` **or** `"kettlebell"` in `name` | `"lbs per kettlebell"` | `{"name": "KB Swing", "equipment": []}` → `"lbs per kettlebell"`<br>`{"name": "Goblet Squat", "equipment": ["kettlebell"]}` → `"lbs per kettlebell"` |
| 5 | Smith machine | `"smith"` in any equipment item **or** `"smith"` in `name` | `"lbs (plates + bar)"` | `{"name": "Smith Squat", "equipment": ["smith_machine"]}` → `"lbs (plates + bar)"` |
| 6 | Barbell / specialty bars | Any equipment item contains `"barbell"`, `"ez_bar"`, `"ez bar"`, or `"trap_bar"` *(checks `equipment` only)* | `"lbs total (bar + plates)"` | `{"name": "Back Squat", "equipment": ["barbell"]}` → `"lbs total (bar + plates)"`<br>`{"name": "Deadlift", "equipment": ["trap_bar"]}` → `"lbs total (bar + plates)"` |
| 7 | Plate-loaded / sled | Any equipment item contains `"plate_loaded"` or `"sled"` **or** `"leg press"` in `name` | `"lbs (plates loaded)"` | `{"name": "Leg Press", "equipment": ["machine"]}` → `"lbs (plates loaded)"`<br>`{"name": "Hack Squat", "equipment": ["plate_loaded", "machine"]}` → `"lbs (plates loaded)"` |
| 8 | Cable / pin-stack machine | Any equipment item contains `"cable"`, `"machine"`, `"pulley"`, `"stack"`, or `"pec_deck"` *(checks `equipment` only)* | `"lbs (pin stack)"` | `{"name": "Lat Pulldown", "equipment": ["cable"]}` → `"lbs (pin stack)"`<br>`{"name": "Chest Fly", "equipment": ["pec_deck"]}` → `"lbs (pin stack)"` |
| 9 | Bodyweight-only set | `eq_set` is non-empty **and** `eq_set <= {"bodyweight", "pullup_bar", "dip_bars", "bench", "mat"}` *(exact token subset)* | `"lbs added (or BW)"` | `{"name": "Pull-Up", "equipment": ["bodyweight", "pullup_bar"]}` → `"lbs added (or BW)"`<br>`{"name": "Dip", "equipment": ["dip_bars"]}` → `"lbs added (or BW)"` |
| 10 | Default fallback | Everything else | `"lbs"` | `{"name": "Ring Dip", "equipment": ["bodyweight", "rings"]}` → `"lbs"`<br>`{"name": "Plank", "equipment": []}` → `"lbs"` |

### Notable Precedence Details

- **Explicit overrides win over all heuristics**, with `weight_unit_hint` evaluated before `unit_hint` via Python `or`.
- **Assisted beats equipment heuristics:** `{"name": "Assisted DB Split Squat", "equipment": ["dumbbells"]}` returns `"lbs counterbalance"`, not `"lbs per dumbbell"`.
- **Smith and plate-loaded beat generic `"machine"`:** `{"name": "Smith Squat", "equipment": ["smith_machine"]}` returns `"lbs (plates + bar)"`, and `{"name": "Leg Press", "equipment": ["machine"]}` returns `"lbs (plates loaded)"`, because both rules run before the `"machine"` pin-stack check.
- **Equipment-only categories (priorities 6 and 8):** Barbell/specialty-bar and cable/pin-stack rules inspect `equipment` only, not `name`. For example, `{"name": "Barbell Row", "equipment": []}` and `{"name": "Cable Fly", "equipment": []}` both fall through to `"lbs"`.
- **Bodyweight subset requirement (priority 9):** `equipment` must be non-empty and contain only tokens from `{"bodyweight", "pullup_bar", "dip_bars", "bench", "mat"}`. An empty `equipment` list (`[]`) or an extra unlisted token (such as `"rings"`) falls through to `"lbs"`.
