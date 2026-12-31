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
  ui.errorMessage({ error: "ssrf_blocked", message: "That link is not allowed." }, 400),
  "ssrf_blocked: That link is not allowed."
);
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

console.log("recipe_import_ui ok");
