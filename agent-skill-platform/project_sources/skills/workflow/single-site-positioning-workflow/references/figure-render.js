/*
 * Canonical figures.json → ECharts option renderer.
 *
 * SINGLE SOURCE OF TRUTH for turning a figure-spec (the declarative shape
 * documented in report-figure-spec.zh-CN.md) into an ECharts option. Used in
 * two places so they can never drift:
 *   1. The report HTML embeds this file verbatim and calls renderAllFigures()
 *      — the model must NOT hand-write its own option-building code.
 *   2. The platform `mcp__figures__validate_figures` tool require()s it under
 *      Node + ECharts SSR to catch a malformed figure BEFORE delivery.
 *
 * Why this exists: when the model freelanced the option mapping per report it
 * shipped subtly-wrong shapes (e.g. radar `indicator` placed on the series
 * instead of the `radar` component → ECharts throws `reading 'push' of
 * undefined`, and with no try/catch the first bad chart blanked every chart
 * after it). A reviewed, shared mapping + per-figure try/catch removes both
 * the bug class and the cascade.
 *
 * Pure data → option. No DOM / network access inside buildEChartsOption, so it
 * runs identically in the browser and in Node SSR.
 */
(function (global) {
  "use strict";

  // data_layer → visual treatment (fact=solid, inference=semi, hypothesis=light).
  // Cosmetic only; never changes the option SHAPE (which is what breaks ECharts).
  function layerOpacity(fig) {
    if (fig && fig.data_layer === "hypothesis") return 0.45;
    if (fig && fig.data_layer === "inference") return 0.7;
    return 1.0;
  }

  var PALETTE = [
    "#1a73e8", "#34a853", "#fbbc04", "#ea4335", "#9c27b0",
    "#00acc1", "#ff7043", "#8d6e63", "#5c6bc0", "#26a69a"
  ];

  function need(fig, field) {
    if (fig[field] === undefined || fig[field] === null) {
      throw new Error(
        'figure "' + fig.id + '" (type=' + fig.type + ') missing required field "' + field + '"'
      );
    }
    return fig[field];
  }

  function buildEChartsOption(fig) {
    if (!fig || !fig.type) throw new Error("figure-spec missing type");
    var op = layerOpacity(fig);
    var base = { tooltip: {}, color: PALETTE };

    switch (fig.type) {
      case "pie": {
        var pdata = need(fig, "data");
        return Object.assign(base, {
          tooltip: { trigger: "item" },
          legend: { bottom: 0 },
          series: [{
            type: "pie", radius: ["35%", "65%"],
            data: pdata, itemStyle: { opacity: op },
            label: { formatter: "{b}: {d}%" }
          }]
        });
      }

      case "bar":
      case "stacked_bar": {
        var cats = need(fig, "categories");
        var bseries = need(fig, "series");
        var stacked = fig.type === "stacked_bar";
        return Object.assign(base, {
          tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
          legend: { bottom: 0 },
          grid: { left: "3%", right: "4%", bottom: "12%", top: "8%", containLabel: true },
          xAxis: { type: "category", data: cats },
          yAxis: { type: "value" },
          series: bseries.map(function (s) {
            return {
              type: "bar", name: s.name, data: s.data,
              stack: stacked ? "total" : undefined,
              itemStyle: { opacity: op }
            };
          })
        });
      }

      case "line": {
        var lcats = need(fig, "categories");
        var lseries = need(fig, "series");
        return Object.assign(base, {
          tooltip: { trigger: "axis" },
          legend: { bottom: 0 },
          grid: { left: "3%", right: "4%", bottom: "12%", top: "8%", containLabel: true },
          xAxis: { type: "category", data: lcats, boundaryGap: false },
          yAxis: { type: "value" },
          series: lseries.map(function (s) {
            return { type: "line", name: s.name, data: s.data, smooth: true, lineStyle: { opacity: op } };
          })
        });
      }

      case "radar": {
        // THE gotcha this whole file exists for: indicators go on the `radar`
        // COMPONENT, not on the series. Series carries only {name, value:[]}.
        var indicators = need(fig, "indicators");
        var rseries = need(fig, "series");
        return Object.assign(base, {
          tooltip: { trigger: "item" },
          legend: { bottom: 0 },
          radar: { shape: "polygon", splitNumber: 5, indicator: indicators },
          series: [{
            type: "radar",
            data: rseries.map(function (s) {
              return { name: s.name, value: s.data, areaStyle: { opacity: 0.1 } };
            })
          }]
        });
      }

      case "funnel": {
        var fdata = need(fig, "data");
        return Object.assign(base, {
          tooltip: { trigger: "item", formatter: "{b}: {c}" },
          legend: { bottom: 0 },
          series: [{
            type: "funnel", left: "10%", width: "80%", sort: "descending",
            label: { formatter: "{b}: {c}" }, data: fdata, itemStyle: { opacity: op }
          }]
        });
      }

      case "scatter": {
        var sc = need(fig, "series");
        return Object.assign(base, {
          tooltip: {
            trigger: "item",
            formatter: function (p) {
              var v = p.value;
              return (v[3] || p.seriesName) + "<br/>" + (fig.xName || "x") + ": " + v[0] +
                "<br/>" + (fig.yName || "y") + ": " + v[1];
            }
          },
          legend: { bottom: 0 },
          grid: { left: "3%", right: "5%", bottom: "12%", top: "8%", containLabel: true },
          xAxis: { type: "value", name: fig.xName || "", scale: true },
          yAxis: { type: "value", name: fig.yName || "", scale: true },
          series: sc.map(function (s) {
            return {
              type: "scatter", name: s.name,
              symbolSize: function (v) { return v[2] ? Math.max(8, Math.sqrt(v[2]) * 3) : 14; },
              data: s.data, itemStyle: { opacity: Math.min(op, 0.85) }
            };
          })
        });
      }

      case "waterfall": {
        // ECharts has no native waterfall: stack a transparent "base" series
        // under the visible delta so each bar floats at its running total.
        var wcats = need(fig, "categories");
        var vals = need(fig, "values");
        var base_ = [], rises = [], falls = [], run = 0;
        for (var i = 0; i < vals.length; i++) {
          var v = vals[i];
          if (v >= 0) { base_.push(run); rises.push(v); falls.push("-"); run += v; }
          else { run += v; base_.push(run); rises.push("-"); falls.push(-v); }
        }
        return Object.assign(base, {
          tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
          grid: { left: "3%", right: "4%", bottom: "10%", top: "8%", containLabel: true },
          xAxis: { type: "category", data: wcats },
          yAxis: { type: "value" },
          series: [
            { type: "bar", stack: "wf", itemStyle: { color: "transparent" }, data: base_ },
            { type: "bar", stack: "wf", name: "增", itemStyle: { color: "#34a853", opacity: op }, data: rises },
            { type: "bar", stack: "wf", name: "减", itemStyle: { color: "#ea4335", opacity: op }, data: falls }
          ]
        });
      }

      case "heatmap": {
        var xc = need(fig, "xCategories");
        var yc = need(fig, "yCategories");
        var hd = need(fig, "data");
        // Index-bounds check: ECharts SSR renders out-of-range [x,y,v] without
        // error but the cell silently vanishes — catch it here so the figure
        // is flagged instead of shipping a heatmap with missing cells.
        hd.forEach(function (d) {
          if (!Array.isArray(d) || d[0] < 0 || d[0] >= xc.length || d[1] < 0 || d[1] >= yc.length) {
            throw new Error(
              'heatmap "' + fig.id + '" data cell ' + JSON.stringify(d) +
              " out of range (x:0.." + (xc.length - 1) + ", y:0.." + (yc.length - 1) + ")"
            );
          }
        });
        var hmin = fig.min !== undefined ? fig.min : 0;
        var hmax = fig.max !== undefined ? fig.max : 5;
        return Object.assign(base, {
          tooltip: { position: "top" },
          grid: { left: "3%", right: "8%", bottom: "12%", top: "8%", containLabel: true },
          xAxis: { type: "category", data: xc, splitArea: { show: true } },
          yAxis: { type: "category", data: yc, splitArea: { show: true } },
          visualMap: {
            min: hmin, max: hmax, calculable: true, orient: "vertical", right: 0, top: "center",
            inRange: { color: ["#e8f0fe", "#1a73e8", "#0b3d91"] }
          },
          series: [{
            type: "heatmap", data: hd, label: { show: true },
            itemStyle: { opacity: op }
          }]
        });
      }

      case "sankey": {
        var nodes = need(fig, "nodes");
        var links = need(fig, "links");
        // Referential-integrity check: every link endpoint must name a node.
        // ECharts SSR tolerates a dangling/numeric ref but the browser canvas
        // throws "Cannot set properties of undefined (setting 'dataIndex')" —
        // the exact crash a freelanced sankey (numeric indices vs string node
        // names) produced. Validate here so it's caught before delivery.
        // Duplicate node names also crash the browser with the same
        // "setting 'dataIndex'" error (ECharts: "Graph nodes have duplicate
        // name or id"), and SSR tolerates it — so check explicitly.
        var nodeNames = {};
        nodes.forEach(function (n) {
          if (!n || n.name == null) return;
          if (nodeNames[n.name]) {
            throw new Error(
              'sankey "' + fig.id + '" has duplicate node name "' + n.name +
              '" (ECharts requires unique node names)'
            );
          }
          nodeNames[n.name] = true;
        });
        links.forEach(function (l) {
          if (!nodeNames[l.source] || !nodeNames[l.target]) {
            throw new Error(
              'sankey "' + fig.id + '" link ' + JSON.stringify([l.source, l.target]) +
              " references a node not in nodes[] (source/target must be a node name, not an index)"
            );
          }
        });
        return Object.assign(base, {
          tooltip: { trigger: "item", triggerOn: "mousemove" },
          series: [{
            type: "sankey", data: nodes, links: links,
            emphasis: { focus: "adjacency" },
            lineStyle: { color: "gradient", curveness: 0.5, opacity: Math.min(op, 0.6) },
            label: { fontSize: 12 }
          }]
        });
      }

      case "treemap": {
        var td = need(fig, "data");
        return Object.assign(base, {
          tooltip: { formatter: "{b}: {c}" },
          series: [{
            type: "treemap", data: td, roam: false,
            label: { show: true, formatter: "{b}" }, itemStyle: { opacity: op }
          }]
        });
      }

      case "quadrant": {
        // Scatter + two markLines at the split values to draw the四象限 cross.
        var items = need(fig, "items");
        var xSplit = fig.xSplit, ySplit = fig.ySplit;
        return Object.assign(base, {
          tooltip: {
            trigger: "item",
            formatter: function (p) { return p.value[2] + "<br/>" + (fig.xName || "x") + ": " + p.value[0] + "<br/>" + (fig.yName || "y") + ": " + p.value[1]; }
          },
          grid: { left: "3%", right: "5%", bottom: "10%", top: "8%", containLabel: true },
          xAxis: { type: "value", name: fig.xName || "", scale: true },
          yAxis: { type: "value", name: fig.yName || "", scale: true },
          series: [{
            type: "scatter", symbolSize: 16,
            data: items.map(function (it) { return { value: [it.x, it.y, it.name], label: { show: true, formatter: it.name, position: "right" } }; }),
            itemStyle: { opacity: Math.min(op, 0.85) },
            markLine: (xSplit === undefined && ySplit === undefined) ? undefined : {
              silent: true, symbol: "none", lineStyle: { type: "dashed", color: "#999" },
              data: [].concat(
                xSplit !== undefined ? [{ xAxis: xSplit }] : [],
                ySplit !== undefined ? [{ yAxis: ySplit }] : []
              )
            }
          }]
        });
      }

      case "external_html":
        // Not an ECharts figure — the model embeds it as an <iframe srcdoc>
        // with the referenced file's content INLINED (self-contained report;
        // see report-figure-spec "external_html 在报告 HTML 里必须真嵌入").
        // Returning null signals "skip echarts" to the bootstrap / validator.
        return null;

      default:
        throw new Error('figure "' + fig.id + '" has unsupported type "' + fig.type + '"');
    }
  }

  // Browser bootstrap: render every figure into its [data-fig-id] container.
  // Per-figure try/catch so one malformed figure degrades to a single error
  // placeholder instead of aborting the whole script (the cascade bug).
  function renderAllFigures(figures) {
    if (typeof echarts === "undefined") {
      console.error("[figure-render] echarts not loaded");
      return;
    }
    (figures || []).forEach(function (fig) {
      var dom = document.querySelector('[data-fig-id="' + fig.id + '"]');
      if (!dom) return;
      var opt;
      try {
        opt = buildEChartsOption(fig);
      } catch (e) {
        console.warn("[figure-render] build failed " + fig.id + ": " + (e && e.message));
        dom.innerHTML = '<div class="fig-error" style="padding:1em;color:#b00;font-size:13px">图渲染失败（' + fig.id + "）：" + (e && e.message) + "</div>";
        return;
      }
      if (opt === null) return; // external_html → handled by iframe in markup
      try {
        echarts.init(dom).setOption(opt);
      } catch (e2) {
        console.warn("[figure-render] render failed " + fig.id + ": " + (e2 && e2.message));
        dom.innerHTML = '<div class="fig-error" style="padding:1em;color:#b00;font-size:13px">图渲染失败（' + fig.id + "）：" + (e2 && e2.message) + "</div>";
      }
    });
  }

  var api = { buildEChartsOption: buildEChartsOption, renderAllFigures: renderAllFigures };
  global.FigureRender = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
