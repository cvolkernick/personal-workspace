/* Kitchen recipe import. Preview and save use the live import endpoints only. */
(function (root) {
  "use strict";

  var MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024;
  var DAILY_SUGAR_LIMIT_G = 50;
  var NUTRIENTS = [
    ["calories", "kcal", "kcal", ""],
    ["protein_g", "Protein", "protein", " g"],
    ["carbs_g", "Carbs", "carbs", " g"],
    ["fat_g", "Fat", "fat", " g"],
    ["fiber_g", "Fiber", "fiber", " g"],
    ["sugar_g", "Sugar", "sugar", " g"],
  ];

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  var FALLBACK_INSTRUCTION = "Paste the recipe text below or add a screenshot instead.";

  function fallbackCopy(message) {
    var plain = String(message || "").trim();
    if (!plain) return FALLBACK_INSTRUCTION;
    return plain + " " + FALLBACK_INSTRUCTION;
  }

  function createRequestGate() {
    var seq = 0;
    return {
      next: function () { seq += 1; return seq; },
      current: function () { return seq; },
      isCurrent: function (id) { return id === seq; },
      cancel: function () { seq += 1; return seq; },
    };
  }

  function looksLikeUrl(text) {
    return /^https?:\/\/\S+$/i.test(String(text || "").trim());
  }

  function isVideoUrl(text) {
    return /(?:youtube\.com|youtu\.be|tiktok\.com|instagram\.com)\//i.test(String(text || ""));
  }

  function formatMacro(value, suffix) {
    if (value == null || value === "") return "—";
    var n = Number(value);
    if (!isFinite(n)) return "—";
    var shown = Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : n.toFixed(1);
    return shown + (suffix || "");
  }

  function formatScaleFactor(value) {
    if (value == null || value === "") return null;
    var n = Number(value);
    if (!isFinite(n) || n <= 0) return null;
    var rounded = Math.round(n * 10) / 10;
    var shown = Math.abs(rounded - Math.round(rounded)) < 0.05
      ? String(Math.round(rounded))
      : rounded.toFixed(1);
    return "\u00d7" + shown;
  }

  function inferScaleFactor(preview) {
    preview = preview || {};
    if (preview.fit && preview.fit.scale_factor != null && preview.fit.scale_factor !== "") {
      var direct = Number(preview.fit.scale_factor);
      if (isFinite(direct) && direct > 0) return direct;
    }
    var changes = Array.isArray(preview.changes) ? preview.changes : [];
    for (var i = 0; i < changes.length; i += 1) {
      var c = changes[i];
      if (c && c.reason === "scaled to live targets" && Number(c.from_g) > 0 && Number(c.to_g) > 0) {
        return Number(c.to_g) / Number(c.from_g);
      }
    }
    return null;
  }

  function fittedLabel(preview) {
    preview = preview || {};
    var fit = preview.fit || {};
    var targets = preview.targets || {};
    var rawSlot = fit.slot != null ? fit.slot : targets.slot;
    var slot = String(rawSlot || "").trim();
    var scale = formatScaleFactor(inferScaleFactor(preview));
    if (scale && slot) return "fitted " + scale + " for " + slot;
    if (scale) return "fitted " + scale + " for meal";
    if (slot) return "fitted for " + slot;
    return "fitted";
  }

  function fittedSugarFlag(preview) {
    preview = preview || {};
    var per = preview.macros_per_serving || {};
    var raw = per.sugar_g;
    if (raw == null || raw === "") return null;
    var sugar = Number(raw);
    if (!isFinite(sugar)) return null;
    if (sugar <= DAILY_SUGAR_LIMIT_G) return null;
    return {
      sugar_g: sugar,
      limit_g: DAILY_SUGAR_LIMIT_G,
      message: "Fitted serving alone has " + formatMacro(sugar, " g") + " sugar \u2014 pushes the day past " + DAILY_SUGAR_LIMIT_G + " g.",
    };
  }

  function lineNeedsCheck(line) {
    if (!line || line.optional) return false;
    var grams = line.grams_batch;
    if (grams == null || grams === "" || Number(grams) <= 0) return true;
    var pantry = line.pantry || {};
    return pantry.status === "check";
  }

  function matchBadge(line) {
    var source = String((line && (line.source || line.match)) || "");
    if (source === "llm_estimate" || source === "estimated" || (line && line.grams_estimated)) {
      return { cls: "estimated", label: "estimate" };
    }
    if (source === "usda") return { cls: "usda", label: "USDA" };
    if (source === "matched") return { cls: "matched", label: "matched" };
    return { cls: "estimated", label: "estimate" };
  }

  var ERROR_COPY = {
    blocked_link: "That link can't be opened from FitDash.",
    ssrf_blocked: "That link can't be opened from FitDash.",
    unreadable: "FitDash couldn't read a recipe from that source.",
    media_too_long: "That video is too long to import.",
    captions_only: "FitDash could only read captions from that link.",
    nothing_found: "No recipe was found in that source.",
    media_tools_missing: "Video import isn't available right now.",
    targets_unavailable: "Daily targets aren't available, so this recipe can't be fitted.",
    body_too_large: "That upload is too large.",
    bad_request: "That recipe couldn't be saved as edited.",
    auth_required: "Sign in to import a recipe.",
  };

  var MISSING_REASONS = {
    serving_g_unknown: "no serving weight in pantry",
    missing_macros: "partial nutrition",
    no_nutrition_match: "no nutrition data",
    grams_unknown: "grams are missing",
    incomplete_totals: "totals are incomplete",
  };

  function stripPasteHint(text) {
    return String(text || "")
      .replace(/\s*Paste the recipe text(?: below)? or (?:add )?a screenshot(?: instead)?\.?/ig, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function looksLikeCode(text) {
    return /^[a-z][a-z0-9_]*$/.test(String(text || ""));
  }

  function errorMessage(data, status) {
    var code = String((data && (data.error || data.error_code)) || "");
    if (ERROR_COPY[code]) return ERROR_COPY[code];
    var message = stripPasteHint((data && data.message) || "");
    if (message && message !== code && !looksLikeCode(message)) return message;
    return "Import failed.";
  }

  function missingReason(reason, row) {
    var code = String(reason || "").trim();
    if (code === "missing_macros") {
      var fields = (row && (row.missing_macros || row.missing_fields)) || [];
      var labels = fields.map(function (key) {
        return String(key || "").replace(/_g$/, "").replace(/_/g, " ");
      }).filter(Boolean);
      if (labels.length) return "partial: missing " + labels.join(", ");
      return "partial nutrition";
    }
    if (MISSING_REASONS[code]) return MISSING_REASONS[code];
    if (!code || looksLikeCode(code)) return "incomplete";
    return code;
  }

  function isFallbackError(data) {
    var code = String((data && data.error) || "");
    return (
      code === "blocked_link" ||
      code === "unreadable" ||
      code === "ssrf_blocked" ||
      code === "media_too_long" ||
      code === "captions_only" ||
      code === "nothing_found"
    );
  }

  function buildPreviewBody(input, screenshot) {
    var body = {};
    if (screenshot && screenshot.base64) {
      body.screenshot_base64 = screenshot.base64;
      body.screenshot_mime = screenshot.mime || "";
      return body;
    }
    var text = String(input || "").trim();
    if (looksLikeUrl(text)) body.url = text;
    else body.text = text;
    return body;
  }

  function previewEditBody(preview) {
    preview = preview || {};
    var fit = preview.fit || {};
    var targets = preview.targets || {};
    var slot = fit.slot != null ? fit.slot : targets.slot;
    return {
      import_id: preview.import_id,
      name: preview.name,
      yield_servings: preview.yield_servings,
      instructions: preview.instructions || [],
      source_url: preview.source_url || "",
      slot: slot || "",
      ingredients: (preview.ingredients || []).map(function (line) {
        return {
          ingredient_id: line.ingredient_id,
          name: line.name,
          raw: line.raw,
          grams_batch: line.grams_batch,
          optional: !!line.optional,
          match: line.match,
          source: line.source,
          nutrition: line.nutrition || {},
          grams_estimated: !!line.grams_estimated,
        };
      }),
    };
  }

  var api = {
    MAX_SCREENSHOT_BYTES: MAX_SCREENSHOT_BYTES,
    DAILY_SUGAR_LIMIT_G: DAILY_SUGAR_LIMIT_G,
    looksLikeUrl: looksLikeUrl,
    isVideoUrl: isVideoUrl,
    formatMacro: formatMacro,
    formatScaleFactor: formatScaleFactor,
    fittedLabel: fittedLabel,
    fittedSugarFlag: fittedSugarFlag,
    lineNeedsCheck: lineNeedsCheck,
    matchBadge: matchBadge,
    errorMessage: errorMessage,
    missingReason: missingReason,
    isFallbackError: isFallbackError,
    buildPreviewBody: buildPreviewBody,
    previewEditBody: previewEditBody,
    esc: esc,
    fallbackCopy: fallbackCopy,
    createRequestGate: createRequestGate,
    previewHtml: previewHtml,
  };
  root.FitDashRecipeImport = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;

  if (typeof document === "undefined") return;

  var state = {
    busy: false,
    abort: null,
    preview: null,
    screenshot: null,
    timers: [],
    seq: 0,
    refreshing: false,
    pendingRefresh: false,
  };

  function bumpSeq() {
    state.seq += 1;
    return state.seq;
  }

  function $(id) {
    return document.getElementById(id);
  }

  function clearTimers() {
    state.timers.forEach(function (id) { clearTimeout(id); });
    state.timers = [];
  }

  function setProgress(step, title) {
    var head = $("ri-progress-title");
    var label = $("ri-progress-step");
    if (head) head.textContent = title;
    if (label) label.textContent = "Step " + step + " of 3";
    var items = document.querySelectorAll("#ri-steps li");
    items.forEach(function (li, idx) {
      li.classList.toggle("current", idx === step - 1);
    });
  }

  function showImport() {
    var form = $("recipe-import");
    var preview = $("recipe-import-preview");
    if (form) form.hidden = false;
    if (preview) preview.hidden = true;
  }

  function showPreview() {
    var form = $("recipe-import");
    var preview = $("recipe-import-preview");
    if (form) form.hidden = true;
    if (preview) preview.hidden = false;
  }

  function setBusy(busy) {
    state.busy = busy;
    var input = $("ri-input");
    var file = $("ri-screenshot");
    var go = $("ri-go");
    var upload = $("ri-upload");
    if (input) input.disabled = busy;
    if (file) file.disabled = busy;
    if (go) {
      go.disabled = busy;
      go.textContent = busy ? "Importing…" : "Import";
    }
    if (upload) upload.classList.toggle("is-disabled", busy);
    var progress = $("ri-progress");
    if (progress) progress.hidden = !busy;
  }

  function showFallback(url, message) {
    var alert = $("ri-alert");
    if (!alert) return;
    alert.hidden = false;
    var errLine = $("ri-alert-error");
    var detail = $("ri-alert-detail");
    var shown = $("ri-alert-url");
    if (errLine) errLine.textContent = String(message || "");
    if (detail) detail.textContent = "Paste the recipe text below or add a screenshot instead.";
    if (shown) shown.textContent = url || "";
    var input = $("ri-input");
    if (input) {
      input.value = "";
      input.placeholder = "Paste ingredients and method…";
    }
  }

  function hideFallback() {
    var alert = $("ri-alert");
    if (alert) alert.hidden = true;
    var errLine = $("ri-alert-error");
    if (errLine) errLine.textContent = "";
  }

  function readFile(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var result = String(reader.result || "");
        var comma = result.indexOf(",");
        resolve({
          base64: comma >= 0 ? result.slice(comma + 1) : result,
          mime: file.type || "",
          size: file.size || 0,
        });
      };
      reader.onerror = function () { reject(new Error("Could not read the screenshot.")); };
      reader.readAsDataURL(file);
    });
  }

  async function postJson(url, body, signal) {
    var res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: signal,
    });
    var data = await res.json().catch(function () { return {}; });
    return { res: res, data: data };
  }

  function startProgress(video) {
    clearTimers();
    setProgress(1, video ? "Reading video…" : "Reading page…");
    state.timers.push(setTimeout(function () {
      setProgress(2, "Matching ingredients…");
    }, video ? 8000 : 1200));
    state.timers.push(setTimeout(function () {
      setProgress(3, "Fitting to your daily targets…");
    }, video ? 20000 : 2800));
  }

  async function runImport() {
    if (state.busy) return;
    var input = $("ri-input");
    var text = input ? input.value : "";
    if (!state.screenshot && !String(text || "").trim()) {
      var status = $("ri-status");
      if (status) status.textContent = "Paste a link or recipe text, or add a screenshot.";
      return;
    }
    hideFallback();
    var statusEl = $("ri-status");
    if (statusEl) statusEl.textContent = "";
    state.abort = typeof AbortController !== "undefined" ? new AbortController() : null;
    var seq = bumpSeq();
    setBusy(true);
    startProgress(isVideoUrl(text));
    try {
      var body = buildPreviewBody(text, state.screenshot);
      var out = await postJson(
        "/api/recipes/import/preview",
        body,
        state.abort ? state.abort.signal : undefined
      );
      if (seq !== state.seq) return;
      if (!out.res.ok || !out.data.ok) {
        var msg = errorMessage(out.data, out.res.status);
        if (isFallbackError(out.data) || looksLikeUrl(text)) showFallback(looksLikeUrl(text) ? text.trim() : "", msg);
        else if (statusEl) statusEl.textContent = msg;
        return;
      }
      state.preview = out.data.preview || {};
      renderPreview();
      showPreview();
    } catch (err) {
      if (seq !== state.seq) return;
      if (err && err.name === "AbortError") return;
      if (statusEl) statusEl.textContent = (err && err.message) || String(err);
    } finally {
      if (seq === state.seq) {
        clearTimers();
        setBusy(false);
        state.abort = null;
      }
    }
  }

  function cancelImport() {
    bumpSeq();
    state.pendingRefresh = false;
    if (state.abort) state.abort.abort();
    clearTimers();
    setBusy(false);
  }

  function collectPreviewFromDom() {
    var preview = state.preview || {};
    var name = $("ri-name");
    var source = $("ri-source");
    var servings = $("ri-servings");
    if (name) preview.name = name.value;
    if (source) preview.source_url = source.value;
    if (servings) preview.yield_servings = Number(servings.value) || 1;
    var rows = document.querySelectorAll("#ri-ing-list .ri-ing");
    var lines = [];
    rows.forEach(function (row, idx) {
      var prev = (preview.ingredients || [])[idx] || {};
      var nameInput = row.querySelector(".ri-ing-name");
      var gramInput = row.querySelector(".ri-grams input");
      var grams = gramInput && gramInput.value !== "" ? Number(gramInput.value) : null;
      lines.push(Object.assign({}, prev, {
        name: nameInput ? nameInput.value : prev.name,
        grams_batch: grams,
      }));
    });
    preview.ingredients = lines;
    state.preview = preview;
    return preview;
  }

  async function refreshPreview() {
    if (!state.preview) return;
    state.pendingRefresh = true;
    if (state.refreshing) return;
    state.refreshing = true;
    try {
      while (state.pendingRefresh && state.preview) {
        state.pendingRefresh = false;
        var seq = bumpSeq();
        var preview = collectPreviewFromDom();
        var out = await postJson("/api/recipes/import/preview", previewEditBody(preview));
        if (seq !== state.seq || !state.preview) continue;
        if (state.pendingRefresh) continue;
        if (!out.res.ok || !out.data.ok) {
          var status = $("ri-preview-status");
          if (status) status.textContent = errorMessage(out.data, out.res.status);
          continue;
        }
        state.preview = out.data.preview || preview;
        renderPreview();
      }
    } catch (err) {
      if (state.preview && !state.pendingRefresh) {
        var st = $("ri-preview-status");
        if (st) st.textContent = (err && err.message) || String(err);
      }
    } finally {
      state.refreshing = false;
      if (state.pendingRefresh && state.preview) refreshPreview();
    }
  }

  function previewHtml(preview) {
    preview = preview || {};
    var servings = Number(preview.yield_servings) || 1;
    var lines = preview.ingredients || [];
    var rows = lines.map(function (line, idx) {
      var check = lineNeedsCheck(line);
      var badge = matchBadge(line);
      var grams = line.grams_batch == null ? "" : line.grams_batch;
      var per = line.grams_per_serving == null ? "— g / serving" : line.grams_per_serving + " g / serving";
      var lineMacros = line.macros_per_serving || {};
      var fiberText = lineMacros.fiber_g == null ? "—" : formatMacro(lineMacros.fiber_g, " g");
      var sugarText = lineMacros.sugar_g == null ? "—" : formatMacro(lineMacros.sugar_g, " g");
      var microLine = '<span class="ri-micros muted">Fiber ' + esc(fiberText) + " · Sugar " + esc(sugarText) + "</span>";
      var note = "";
      if (check) {
        note = '<p class="ri-ing-note ri-warn-text">Pantry amount has no unit, or grams are missing. Confirm the batch grams before save.</p>';
      } else if (badge.label === "estimate") {
        note = '<p class="ri-ing-note ri-warn-text">Estimate. Check the amount.</p>';
      }
      var badges = '<span class="ri-badge ' + badge.cls + '">' + esc(badge.label) + "</span>";
      if (check) badges += '<span class="ri-badge check">check</span>';
      if (line.new_ingredient) badges = '<span class="ri-new">New to pantry</span>' + badges;
      return (
        '<div class="ri-ing' + (check ? " needs-check" : "") + '">' +
        '<input aria-label="Ingredient ' + (idx + 1) + ' name" class="ri-ing-name" type="text" value="' + esc(line.name || "") + '"/>' +
        '<div class="ri-grams"><input aria-label="' + esc(line.name || "Ingredient") + ' batch grams" min="0" step="1" type="number" value="' + esc(grams) + '"/><span>g</span></div>' +
        '<span class="ri-per muted">' + esc(per) + "</span>" +
        microLine +
        '<div class="ri-badges">' + badges + "</div>" +
        note +
        "</div>"
      );
    }).join("");
    var missing = preview.missing_lines || [];
    var missingHtml = "";
    if (missing.length) {
      missingHtml = '<div class="ri-missing"><h4>Missing lines</h4><ul>' + missing.map(function (row) {
        return "<li>" + esc(row.name || row.raw || "Ingredient") + " — " + esc(missingReason(row.reason, row)) + "</li>";
      }).join("") + "</ul></div>";
    }
    var asWritten = preview.as_written_macros_per_serving || {};
    var per = preview.macros_per_serving || {};
    var batch = preview.macros_batch || {};
    var fitText = fittedLabel(preview);
    var sugarFlag = fittedSugarFlag(preview);
    var nutRows = NUTRIENTS.map(function (item) {
      var key = item[0];
      var fittedCellCls = (key === "sugar_g" && sugarFlag) ? ' class="ri-sugar-over"' : "";
      return "<tr><th scope=\"row\"><i class=\"ri-dot " + item[2] + "\"></i>" + item[1] + "</th><td>" +
        esc(formatMacro(asWritten[key], item[3])) + "</td><td" + fittedCellCls + ">" +
        esc(formatMacro(per[key], item[3])) + "</td><td>" +
        esc(formatMacro(batch[key], item[3])) + "</td></tr>";
    }).join("");
    var sugarFlagHtml = sugarFlag
      ? '<div class="ri-sugar-flag" role="alert"><strong>High sugar</strong> \u00b7 ' + esc(sugarFlag.message) + "</div>"
      : "";
    var targets = preview.targets || {};
    var fit = [
      ["calories", "kcal", "fill-kcal", ""],
      ["protein_g", "Protein", "fill-protein", " g"],
      ["carbs_g", "Carbs", "fill-carbs", " g"],
      ["fat_g", "Fat", "fill-fat", " g"],
    ].map(function (item) {
      var got = per[item[0]];
      var target = targets[item[0]];
      var pct = got != null && target ? Math.round((Number(got) / Number(target)) * 100) : null;
      var width = pct == null ? 0 : Math.max(0, Math.min(100, pct));
      var label = got == null || target == null
        ? "—"
        : formatMacro(got, item[3]) + " / " + formatMacro(target, item[3]) + " (" + pct + "%)";
      return '<div class="ri-target"><div class="ri-target-label"><span>' + item[1] +
        "</span><span>" + esc(label) + '</span></div><div class="ri-track" role="progressbar"><span class="' +
        item[2] + '" style="width:' + width + '%"></span></div></div>';
    }).join("");
    var steps = preview.instructions || [];
    var incomplete = preview.incomplete
      ? '<p class="ri-incomplete">Totals are partial. Missing macros are shown as —.</p>'
      : "";
    var newcomers = lines.filter(function (line) { return line.new_ingredient; }).map(function (line) {
      return line.name;
    }).filter(Boolean);
    var pantryNote = newcomers.length
      ? "When you save, new ingredients (" + newcomers.map(esc).join(" and ") + ") get added to the pantry as <strong>out of stock</strong>. Nothing is saved until you tap Save."
      : "Nothing is saved until you tap Save.";
    return (
      '<div class="ri-heading"><h3 id="ri-preview-title">Review recipe</h3><span class="muted">Tap any field to edit</span></div>' +
      '<div class="ri-meta">' +
      '<label>Recipe name<input id="ri-name" type="text" value="' + esc(preview.name || "") + '"/></label>' +
      '<label>Source<input id="ri-source" type="text" value="' + esc(preview.source_url || "") + '"/></label>' +
      '<div class="ri-servings"><label for="ri-servings">Makes (servings)</label><div class="ri-stepper">' +
      '<button aria-label="Fewer servings" type="button" data-ri="serv-minus">−</button>' +
      '<input id="ri-servings" min="1" step="1" type="number" value="' + esc(servings) + '"/>' +
      '<button aria-label="More servings" type="button" data-ri="serv-plus">+</button>' +
      "</div></div></div>" +
      '<p class="muted ri-hint ri-serving-note">Servings divide this batch. Changing them updates the amount per serving.</p>' +
      '<div class="ri-preview-grid"><div class="ri-ingredients">' +
      '<div class="ri-subhead"><h4>Ingredients</h4><span class="muted">Grams for the whole batch</span></div>' +
      '<div class="ri-ing-list" id="ri-ing-list">' + rows + "</div>" +
      '<button class="ri-add" type="button" data-ri="add">Add ingredient</button>' +
      missingHtml +
      '<p class="muted ri-legend"><strong>matched</strong> your saved foods · <strong>USDA</strong> food database · <strong>estimate</strong> check the amount</p>' +
      '<details class="ri-method"><summary>Method <span class="muted">· ' + steps.length + " steps</span></summary><ol>" +
      steps.map(function (step) { return "<li>" + esc(step) + "</li>"; }).join("") +
      "</ol></details></div>" +
      '<div class="ri-summary"><div class="ri-subhead"><h4>Nutrition</h4><span class="muted">' +
      (preview.estimated ? "Includes estimates" : "Per serving &amp; batch") +
      "</span></div>" +
      sugarFlagHtml +
      '<table class="ri-nutrition"><thead><tr><th scope="col">Nutrient</th>' +
      '<th scope="col">As-written<span class="ri-col-sub">per serving</span></th>' +
      '<th scope="col">Fitted<span class="ri-col-sub ri-fit-label">' + esc(fitText) + "</span></th>" +
      '<th scope="col">Batch <span class="ri-batch-label">(' + esc(servings) + ')</span><span class="ri-col-sub">fitted</span></th>' +
      "</tr></thead><tbody>" + nutRows + "</tbody></table>" +
      incomplete +
      '<div class="ri-fit"><div class="ri-subhead"><h4>fits your targets</h4><span class="muted">' + esc(fitText) + "</span></div>" +
      '<p class="muted ri-hint">One fitted serving compared with daily targets.</p>' + fit + "</div></div></div>" +
      '<div class="ri-footer"><p class="ri-pantry">' + pantryNote + "</p>" +
      '<div class="ri-final-actions"><button type="button" data-ri="cancel">Cancel</button>' +
      '<button class="primary" type="button" data-ri="save">Save</button></div></div>' +
      '<p class="ri-status muted" id="ri-preview-status"></p>'
    );
  }

  function renderPreview() {
    var host = $("recipe-import-preview");
    if (!host) return;
    host.innerHTML = previewHtml(state.preview || {});
  }

  async function savePreview() {
    if (state.busy || !state.preview) return;
    var preview = collectPreviewFromDom();
    var blocked = (preview.ingredients || []).some(function (line) {
      return !line.optional && (line.grams_batch == null || Number(line.grams_batch) <= 0);
    });
    var status = $("ri-preview-status");
    if (blocked) {
      if (status) status.textContent = "Enter grams for every line marked check before save.";
      return;
    }
    bumpSeq();
    state.pendingRefresh = false;
    state.busy = true;
    try {
      var out = await postJson("/api/recipes/import", { preview: preview });
      if (!out.res.ok || !out.data.ok) {
        if (status) status.textContent = errorMessage(out.data, out.res.status);
        return;
      }
      state.preview = null;
      state.screenshot = null;
      showImport();
      var input = $("ri-input");
      if (input) input.value = "";
      if (status) status.textContent = "";
      try {
        var listed = await fetch("/api/recipes");
        var data = await listed.json().catch(function () { return {}; });
        document.dispatchEvent(new CustomEvent("fitdash-recipes-saved", { detail: data }));
      } catch (e) { /* list refresh is best-effort */ }
      var formStatus = document.getElementById("recipe-form-status");
      if (formStatus) formStatus.textContent = "Saved " + ((out.data.recipe && out.data.recipe.name) || "recipe");
    } catch (err) {
      if (status) status.textContent = (err && err.message) || String(err);
    } finally {
      state.busy = false;
    }
  }

  function bind() {
    var form = $("recipe-import");
    if (!form || form.dataset.bound === "1") return;
    form.dataset.bound = "1";
    var go = $("ri-go");
    if (go) go.addEventListener("click", function (ev) { ev.preventDefault(); runImport(); });
    var cancel = $("ri-cancel");
    if (cancel) cancel.addEventListener("click", function (ev) { ev.preventDefault(); cancelImport(); });
    var file = $("ri-screenshot");
    if (file) {
      file.addEventListener("change", async function () {
        var picked = file.files && file.files[0];
        var status = $("ri-status");
        if (!picked) { state.screenshot = null; return; }
        if (picked.size > MAX_SCREENSHOT_BYTES) {
          state.screenshot = null;
          file.value = "";
          if (status) status.textContent = "body_too_large: Screenshot is too large.";
          return;
        }
        try {
          state.screenshot = await readFile(picked);
          if (status) status.textContent = "Screenshot ready. Tap Import.";
        } catch (err) {
          if (status) status.textContent = (err && err.message) || String(err);
        }
      });
    }
    var preview = $("recipe-import-preview");
    if (preview) {
      preview.addEventListener("click", function (ev) {
        var btn = ev.target.closest("[data-ri]");
        if (!btn) return;
        var action = btn.getAttribute("data-ri");
        if (action === "cancel") {
          bumpSeq();
          state.pendingRefresh = false;
          state.preview = null;
          showImport();
        } else if (action === "save") {
          savePreview();
        } else if (action === "add") {
          bumpSeq();
          var current = collectPreviewFromDom();
          current.ingredients = (current.ingredients || []).concat([{ name: "", grams_batch: null, match: "estimated" }]);
          state.preview = current;
          renderPreview();
          if (state.refreshing) state.pendingRefresh = true;
        } else if (action === "serv-minus" || action === "serv-plus") {
          var input = $("ri-servings");
          var next = Number(input && input.value) || 1;
          next = action === "serv-plus" ? next + 1 : Math.max(1, next - 1);
          if (input) input.value = String(next);
          refreshPreview();
        }
      });
      preview.addEventListener("change", function (ev) {
        if (ev.target.closest(".ri-ing") || ev.target.id === "ri-servings" || ev.target.id === "ri-name") {
          refreshPreview();
        }
      });
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})(typeof window !== "undefined" ? window : globalThis);
