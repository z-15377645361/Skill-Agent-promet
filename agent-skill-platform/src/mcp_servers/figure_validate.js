/*
 * Node SSR validation harness for the `figures.validate_figures` MCP tool.
 *
 * Usage: node figure_validate.js <renderer.js path> <figures.json path>
 *
 * Loads the canonical figures.json → ECharts renderer (the SAME file the
 * report HTML embeds, so a pass here means the report will render) and runs
 * every figure through ECharts SSR `setOption`. A malformed figure-spec
 * (wrong shape, bad data indices, missing field) throws exactly as it would
 * in the browser — we catch it and report it instead of shipping a report
 * that blanks on load.
 *
 * Prints a single JSON object to stdout: {ok, total, failures:[{id,type,error}]}.
 * Never throws to the OS — harness-level failures (echarts missing, unreadable
 * input) come back as {ok:false, harness_error:"..."} so the Python side can
 * surface a clean message.
 */
"use strict";

function main() {
  const fs = require("fs");
  const rendererPath = process.argv[2];
  const figuresPath = process.argv[3];

  let echarts, buildEChartsOption, figures;
  try {
    echarts = require("echarts");
  } catch (e) {
    return { ok: false, harness_error: "echarts not available in Node runtime: " + e.message };
  }
  try {
    buildEChartsOption = require(rendererPath).buildEChartsOption;
    if (typeof buildEChartsOption !== "function") {
      return { ok: false, harness_error: "renderer did not export buildEChartsOption: " + rendererPath };
    }
  } catch (e) {
    return { ok: false, harness_error: "cannot load renderer " + rendererPath + ": " + e.message };
  }
  try {
    figures = JSON.parse(fs.readFileSync(figuresPath, "utf8"));
  } catch (e) {
    return { ok: false, harness_error: "cannot read/parse figures json: " + e.message };
  }
  if (!Array.isArray(figures)) {
    return { ok: false, harness_error: "figures.json must be a JSON array of figure-specs" };
  }

  const failures = [];
  let checked = 0;
  for (const fig of figures) {
    const id = (fig && fig.id) || "<no-id>";
    const type = (fig && fig.type) || "<no-type>";
    let opt;
    try {
      opt = buildEChartsOption(fig);
    } catch (e) {
      failures.push({ id, type, stage: "build", error: e.message });
      continue;
    }
    if (opt === null) { checked++; continue; } // external_html → not an echarts figure
    let chart;
    try {
      chart = echarts.init(null, null, { renderer: "svg", ssr: true, width: 600, height: 400 });
      chart.setOption(opt);
      const svg = chart.renderToSVGString();
      if (!svg || svg.length < 100) {
        failures.push({ id, type, stage: "render", error: "produced empty/degenerate SVG" });
      }
    } catch (e) {
      failures.push({ id, type, stage: "render", error: e.message });
    } finally {
      if (chart) try { chart.dispose(); } catch (_) { /* ignore */ }
    }
    checked++;
  }
  return { ok: failures.length === 0, total: figures.length, checked, failures };
}

try {
  process.stdout.write(JSON.stringify(main()));
} catch (e) {
  process.stdout.write(JSON.stringify({ ok: false, harness_error: "unexpected: " + e.message }));
}
