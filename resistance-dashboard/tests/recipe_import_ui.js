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
  ingredients: [{ ingredient_id: "chicken", name: "Chicken", grams_batch: 680 }],
});
assert.strictEqual(edit.import_id, "imp1");
assert.strictEqual(edit.ingredients[0].grams_batch, 680);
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

console.log("recipe_import_ui ok");
