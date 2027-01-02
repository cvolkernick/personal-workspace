#!/usr/bin/env node
"use strict";

const assert = require("assert");
const ui = require("../static/recipe-import.js");

assert.strictEqual(ui.looksLikeUrl("https://example.com/recipes/chicken-burrito-bowls"), true);
assert.strictEqual(ui.looksLikeUrl("2 bananas"), false);
assert.strictEqual(ui.isVideoUrl("https://www.instagram.com/reel/example/"), true);
assert.strictEqual(ui.formatMacro(null, " g"), "—");
assert.strictEqual(ui.formatMacro(undefined, ""), "—");
assert.notStrictEqual(ui.formatMacro(null, " g"), "0 g");
assert.strictEqual(ui.formatMacro(53.9, " g"), "53.9 g");

assert.strictEqual(ui.lineNeedsCheck({ grams_batch: null }), true);
assert.strictEqual(ui.lineNeedsCheck({ grams_batch: 680, pantry: { status: "check" } }), true);
assert.strictEqual(ui.lineNeedsCheck({ grams_batch: 320, pantry: { status: "ok" } }), false);
assert.strictEqual(ui.lineNeedsCheck({ optional: true, grams_batch: null }), false);

assert.deepStrictEqual(ui.matchBadge({ source: "llm_estimate" }), { cls: "estimated", label: "estimate" });
assert.deepStrictEqual(ui.matchBadge({ match: "usda" }), { cls: "usda", label: "USDA" });
assert.deepStrictEqual(ui.matchBadge({ match: "matched", grams_estimated: true }), { cls: "estimated", label: "estimate" });

assert.strictEqual(
  ui.errorMessage({ error: "blocked_link", message: "This link is blocked or unreadable. Paste the recipe text or a screenshot." }, 400),
  "That link can't be opened from FitDash."
);
assert.strictEqual(
  ui.errorMessage({ error: "ssrf_blocked", message: "That link is not allowed." }, 400),
  "That link can't be opened from FitDash."
);
assert.ok(!ui.errorMessage({ error: "blocked_link" }, 400).includes("blocked_link"));
assert.strictEqual(ui.missingReason("serving_g_unknown"), "no serving weight in pantry");
assert.strictEqual(ui.missingReason("missing_macros"), "partial nutrition");
assert.strictEqual(
  ui.missingReason("missing_macros", { missing_macros: ["fiber_g", "sugar_g"] }),
  "partial: missing fiber, sugar"
);
assert.strictEqual(ui.missingReason("no_nutrition_match"), "no nutrition data");
assert.ok(!ui.missingReason("serving_g_unknown").includes("serving_g_unknown"));
assert.strictEqual(ui.isFallbackError({ error: "blocked_link" }), true);
assert.strictEqual(ui.isFallbackError({ error: "targets_unavailable" }), false);

assert.deepStrictEqual(ui.buildPreviewBody("https://youtu.be/abc", null), { url: "https://youtu.be/abc" });
assert.deepStrictEqual(ui.buildPreviewBody("2 eggs", null), { text: "2 eggs" });
assert.deepStrictEqual(
  ui.buildPreviewBody("", { base64: "abc", mime: "image/png" }),
  { screenshot_base64: "abc", screenshot_mime: "image/png" }
);

const edit = ui.previewEditBody({
  import_id: "imp1",
  name: "Bowls",
  yield_servings: 4,
  instructions: ["Cook."],
  fit: { scale_factor: 1.5, slot: "breakfast" },
  targets: { slot: "breakfast" },
  ingredients: [{ ingredient_id: "chicken", name: "Chicken", grams_batch: 680 }],
});
assert.strictEqual(edit.import_id, "imp1");
assert.strictEqual(edit.ingredients[0].grams_batch, 680);
assert.strictEqual(edit.slot, "breakfast");
assert.ok(ui.MAX_SCREENSHOT_BYTES === 4 * 1024 * 1024);

assert.strictEqual(ui.esc("<img src=x onerror=alert(1)>"), "&lt;img src=x onerror=alert(1)&gt;");
assert.strictEqual(
  ui.fallbackCopy("That link can't be opened from FitDash."),
  "That link can't be opened from FitDash. Paste the recipe text below or add a screenshot instead."
);
assert.strictEqual(
  (ui.fallbackCopy("That link can't be opened from FitDash.").match(/screenshot/g) || []).length,
  1
);

const gate = ui.createRequestGate();
const first = gate.next();
assert.strictEqual(gate.isCurrent(first), true);
gate.cancel();
assert.strictEqual(gate.isCurrent(first), false);
const second = gate.next();
assert.strictEqual(gate.isCurrent(second), true);

const xssName = "<img src=x onerror=alert(1)>";
const html = ui.previewHtml({
  name: xssName,
  source_url: "https://example.com/" + xssName,
  yield_servings: 2,
  instructions: [xssName],
  ingredients: [{
    name: xssName,
    grams_batch: 100,
    new_ingredient: true,
    source: "usda",
  }],
  missing_lines: [{ name: xssName, reason: "serving_g_unknown" }],
});
assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"));
assert.ok(!html.includes("<img"));
assert.ok(html.includes("new ingredients (&lt;img src=x onerror=alert(1)&gt;)"));
assert.ok(html.includes("no serving weight in pantry"));
assert.ok(!html.includes("serving_g_unknown"));

function elementsFromHtml(markup) {
  const tags = [];
  const re = /<\/?([a-zA-Z][a-zA-Z0-9:-]*)\b/g;
  let match;
  while ((match = re.exec(markup))) tags.push(match[1].toLowerCase());
  return tags;
}
const tags = elementsFromHtml(html);
assert.ok(!tags.includes("img"), "escaped recipe text must not create an img element");
assert.ok(!tags.includes("script"));

const { spawnSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const chrome = ["/usr/local/bin/google-chrome", "/usr/bin/google-chrome", "/usr/bin/chromium"].find((bin) => fs.existsSync(bin));
if (chrome) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ri-xss-"));
  const page = path.join(dir, "preview.html");
  fs.writeFileSync(
    page,
    "<!doctype html><html><body><div id=\"host\"></div><script>" +
      "var host = document.getElementById('host');" +
      "host.innerHTML = " + JSON.stringify(html) + ";" +
      "host.setAttribute('data-img-count', String(host.querySelectorAll('img').length));" +
      "host.setAttribute('data-onerror-count', String(host.querySelectorAll('[onerror]').length));" +
      "</script></body></html>"
  );
  const dumped = spawnSync(chrome, ["--headless=new", "--disable-gpu", "--no-sandbox", "--dump-dom", "file://" + page], {
    encoding: "utf8",
    timeout: 20000,
  });
  assert.strictEqual(dumped.status, 0, dumped.stderr || "chrome render failed");
  assert.ok(/data-img-count="0"/.test(dumped.stdout), "rendered preview created an img element");
  assert.ok(/data-onerror-count="0"/.test(dumped.stdout), "rendered preview created an onerror handler");
  assert.ok(!/<div id="host"[^>]*>[\s\S]*<img[\s>]/i.test(dumped.stdout), "rendered preview created an img element");
}

const css = fs.readFileSync(path.join(__dirname, "..", "static", "recipe-import.css"), "utf8");
assert.ok(css.includes("overflow-wrap:anywhere"));
assert.ok(css.includes(".ri-missing"));
assert.ok(css.includes(".ri-method li"));
const longPreview = ui.previewHtml({
  name: "A".repeat(105),
  source_url: "https://example.com/" + "A".repeat(105),
  yield_servings: 2,
  instructions: ["A".repeat(105)],
  ingredients: [
    { name: "pure vanilla extract", grams_batch: 10, source: "usda" },
    { name: "A".repeat(105), grams_batch: 20, source: "usda" },
  ],
  missing_lines: [{ name: "A".repeat(105), reason: "missing_macros" }],
});
assert.ok(longPreview.includes("pure vanilla extract"));
assert.ok(longPreview.includes("partial nutrition"));
assert.ok(longPreview.includes("A".repeat(105)));

assert.strictEqual(ui.DAILY_SUGAR_LIMIT_G, 50);
assert.strictEqual(ui.formatScaleFactor(1.5), "×1.5");
assert.strictEqual(ui.formatScaleFactor(2), "×2");
assert.strictEqual(ui.formatScaleFactor(1), "×1");
assert.strictEqual(ui.formatScaleFactor(null), null);

assert.strictEqual(
  ui.fittedLabel({ fit: { scale_factor: 1.5, slot: "breakfast" } }),
  "fitted ×1.5 for breakfast"
);
assert.strictEqual(
  ui.fittedLabel({ fit: { scale_factor: 2, slot: "dinner" } }),
  "fitted ×2 for dinner"
);
assert.strictEqual(
  ui.fittedLabel({ fit: { scale_factor: 1.5, slot: null } }),
  "fitted ×1.5 for meal"
);
assert.strictEqual(
  ui.fittedLabel({
    targets: { slot: "lunch" },
    changes: [{ from_g: 100, to_g: 150, reason: "scaled to live targets" }],
  }),
  "fitted ×1.5 for lunch"
);
assert.strictEqual(ui.fittedLabel({}), "fitted");

assert.ok(ui.fittedSugarFlag({ macros_per_serving: { sugar_g: 54 } }));
assert.strictEqual(ui.fittedSugarFlag({ macros_per_serving: { sugar_g: 50 } }), null);
assert.strictEqual(ui.fittedSugarFlag({ macros_per_serving: { sugar_g: 24 } }), null);
assert.strictEqual(ui.fittedSugarFlag({ macros_per_serving: { sugar_g: 0 } }), null);
assert.strictEqual(ui.fittedSugarFlag({ macros_per_serving: { sugar_g: null } }), null);
assert.strictEqual(
  ui.fittedSugarFlag({
    as_written_macros_per_serving: { sugar_g: 62 },
    macros_per_serving: { sugar_g: 31 },
  }),
  null
);

const sideBySideHighSugar = ui.previewHtml({
  name: "Sweet Breakfast Shake",
  yield_servings: 2,
  instructions: ["Blend."],
  ingredients: [{ name: "sweet shake mix", grams_batch: 300, grams_per_serving: 150, source: "matched" }],
  as_written_macros_per_serving: {
    calories: 312,
    protein_g: 35,
    carbs_g: 34,
    fat_g: 4,
    fiber_g: 2,
    sugar_g: 36,
  },
  macros_per_serving: {
    calories: 468,
    protein_g: 52.5,
    carbs_g: 51,
    fat_g: 6,
    fiber_g: 3,
    sugar_g: 54,
  },
  macros_batch: {
    calories: 936,
    protein_g: 105,
    carbs_g: 102,
    fat_g: 12,
    fiber_g: 6,
    sugar_g: 108,
  },
  fit: { scale_factor: 1.5, slot: "breakfast" },
  targets: { calories: 2100, protein_g: 210, carbs_g: 180, fat_g: 55, sugar_g: 50, slot: "breakfast" },
});
assert.ok(sideBySideHighSugar.includes("As-written"));
assert.ok(sideBySideHighSugar.includes("fitted ×1.5 for breakfast"));
assert.ok(sideBySideHighSugar.includes("<td>312</td><td>468</td><td>936</td>"));
assert.ok(sideBySideHighSugar.includes("<td>35 g</td><td>52.5 g</td><td>105 g</td>"));
assert.ok(sideBySideHighSugar.includes("<td>34 g</td><td>51 g</td><td>102 g</td>"));
assert.ok(sideBySideHighSugar.includes("<td>4 g</td><td>6 g</td><td>12 g</td>"));
assert.ok(sideBySideHighSugar.includes("<td>2 g</td><td>3 g</td><td>6 g</td>"));
assert.ok(sideBySideHighSugar.includes('<td>36 g</td><td class="ri-sugar-over">54 g</td><td>108 g</td>'));
assert.ok(sideBySideHighSugar.includes('class="ri-sugar-flag" role="alert"'));
assert.ok(sideBySideHighSugar.includes("54 g sugar"));
assert.ok(sideBySideHighSugar.includes("50 g"));

const sideBySideOkSugar = ui.previewHtml({
  name: "Protein Oats",
  yield_servings: 2,
  instructions: ["Stir."],
  ingredients: [{ name: "protein oat mix", grams_batch: 300, grams_per_serving: 150, source: "matched" }],
  as_written_macros_per_serving: {
    calories: 300,
    protein_g: 35,
    carbs_g: 28,
    fat_g: 6,
    fiber_g: 4,
    sugar_g: 12,
  },
  macros_per_serving: {
    calories: 450,
    protein_g: 52.5,
    carbs_g: 42,
    fat_g: 9,
    fiber_g: 6,
    sugar_g: 18,
  },
  macros_batch: {
    calories: 900,
    protein_g: 105,
    carbs_g: 84,
    fat_g: 18,
    fiber_g: 12,
    sugar_g: 36,
  },
  fit: { scale_factor: 1.5, slot: "breakfast" },
  targets: { calories: 2100, protein_g: 210, carbs_g: 180, fat_g: 55, sugar_g: 50, slot: "breakfast" },
});
assert.ok(sideBySideOkSugar.includes("fitted ×1.5 for breakfast"));
assert.ok(sideBySideOkSugar.includes("<td>12 g</td><td>18 g</td><td>36 g</td>"));
assert.ok(!sideBySideOkSugar.includes("ri-sugar-flag"));
assert.ok(!sideBySideOkSugar.includes("ri-sugar-over"));

const renamedPreview = Object.assign({}, {
  name: "Protein Oats",
  yield_servings: 1,
  instructions: ["Stir."],
  ingredients: [{ name: "protein oat mix", grams_batch: 150, grams_per_serving: 150, source: "matched" }],
  as_written_macros_per_serving: {
    calories: 300,
    protein_g: 35,
    carbs_g: 28,
    fat_g: 6,
    fiber_g: 4,
    sugar_g: 12,
  },
  macros_per_serving: {
    calories: 450,
    protein_g: 52.5,
    carbs_g: 42,
    fat_g: 9,
    fiber_g: 6,
    sugar_g: 18,
  },
  macros_batch: {
    calories: 450,
    protein_g: 52.5,
    carbs_g: 42,
    fat_g: 9,
    fiber_g: 6,
    sugar_g: 18,
  },
  fit: { scale_factor: 1.5, slot: "breakfast" },
  targets: { calories: 2100, protein_g: 210, carbs_g: 180, fat_g: 55, sugar_g: 50, slot: "breakfast" },
}, { name: "Renamed Protein Oats" });
const renamedHtml = ui.previewHtml(renamedPreview);
assert.ok(renamedHtml.includes("Renamed Protein Oats"));
assert.ok(renamedHtml.includes("<td>300</td><td>450</td><td>450</td>"));
assert.ok(renamedHtml.includes("fitted ×1.5 for breakfast"));
assert.ok(!renamedHtml.includes("<td>450</td><td>450</td><td>450</td>"));
assert.strictEqual(ui.previewEditBody(renamedPreview).slot, "breakfast");
assert.strictEqual(ui.previewEditBody(renamedPreview).name, "Renamed Protein Oats");

const unknownNutrientsHtml = ui.previewHtml({
  name: "Partial Bowl",
  yield_servings: 1,
  instructions: ["Cook."],
  as_written_macros_per_serving: {
    calories: 200,
    protein_g: 30,
    carbs_g: 7,
    fat_g: 4,
    fiber_g: null,
    sugar_g: null,
  },
  macros_per_serving: {
    calories: 200,
    protein_g: 30,
    carbs_g: 7,
    fat_g: 4,
    fiber_g: null,
    sugar_g: null,
  },
  macros_batch: {
    calories: 200,
    protein_g: 30,
    carbs_g: 7,
    fat_g: 4,
    fiber_g: null,
    sugar_g: null,
  },
  fit: { scale_factor: 1, slot: "lunch" },
});
assert.ok(unknownNutrientsHtml.includes("fitted ×1 for lunch"));
assert.ok(unknownNutrientsHtml.includes("Fiber</th><td>—</td><td>—</td><td>—</td>"));
assert.ok(unknownNutrientsHtml.includes("Sugar</th><td>—</td><td>—</td><td>—</td>"));
assert.ok(!unknownNutrientsHtml.includes("Sugar</th><td>0 g</td>"));
assert.ok(!unknownNutrientsHtml.includes("ri-sugar-flag"));

const xssSlotHtml = ui.previewHtml({
  name: "Safe Bowl",
  yield_servings: 1,
  fit: { scale_factor: 1.5, slot: xssName },
});
assert.ok(!elementsFromHtml(xssSlotHtml).includes("img"));
assert.ok(xssSlotHtml.includes("fitted ×1.5 for &lt;img src=x onerror=alert(1)&gt;"));

console.log("recipe_import_ui ok");
