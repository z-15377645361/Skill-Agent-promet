#!/usr/bin/env python3

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import time
from pathlib import Path
from typing import Any

import requests

MODE_ENDPOINTS = {
    "driving": "https://restapi.amap.com/v5/direction/driving",
    "transit": "https://restapi.amap.com/v5/direction/transit/integrated",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Build or execute Step 1 isochrone routing requests. "
            "IMPORTANT: 所有输入坐标（origin / anchors）必须是 GCJ-02 坐标系（高德底图坐标系），"
            "不是 WGS-84。WGS-84 输入会让 marker/polygon 整体偏移约 500m。"
        )
    )
    parser.add_argument("--config", required=True, help="Path to JSON config")
    parser.add_argument("--output", required=True, help="Path to JSON output")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not execute API calls; emit a manifest only",
    )
    parser.add_argument(
        "--execute", action="store_true", help="Execute routing requests"
    )
    parser.add_argument(
        "--api-key", help="Amap Web Service API key; falls back to AMAP_WEBSERVICE_KEY"
    )
    parser.add_argument(
        "--sample-bearing-step",
        type=int,
        default=30,
        help="Bearing step in degrees for sample points",
    )
    parser.add_argument(
        "--sample-distance-km",
        type=float,
        default=12.0,
        help="Single-ring radial sampling distance in km; used when --sample-distances-km is not set",
    )
    parser.add_argument(
        "--sample-distances-km",
        help="Comma-separated multi-ring radial sampling distances in km (e.g. '4,8,12,16,20'); enables true isochrone polygon construction. Overrides --sample-distance-km.",
    )
    parser.add_argument(
        "--mock-response-file", help="JSON file for deterministic test responses"
    )
    parser.add_argument(
        "--output-geojson",
        help="Path to write isochrone polygons as GeoJSON (execute mode only; requires multi-ring sampling)",
    )
    parser.add_argument(
        "--output-html",
        help="Path to write a self-contained AMap HTML rendering the isochrones (requires --output-geojson)",
    )
    parser.add_argument(
        "--amap-js-key",
        help="AMap JavaScript Web API key for the HTML map (this is the JS API key, distinct from the Web Service routing key)",
    )
    parser.add_argument(
        "--amap-js-security-code",
        help="AMap JS API security code (安全密钥). Recommended for production keys.",
    )
    parser.add_argument(
        "--isochrone-modes",
        default="driving,transit",
        help="Comma list of modes to include in isochrone polygons (subset of travel_modes); default 'driving,transit'",
    )
    return parser.parse_args()


def parse_distances(
    args: argparse.Namespace, config_payload: dict[str, Any] | None = None
) -> list[float]:
    if args.sample_distances_km:
        values = [
            float(x.strip()) for x in args.sample_distances_km.split(",") if x.strip()
        ]
        if not values:
            raise ValueError("--sample-distances-km parsed to empty list")
        return sorted(values)
    if config_payload and config_payload.get("sample_distances_km"):
        raw = config_payload["sample_distances_km"]
        values = (
            [float(x) for x in raw]
            if isinstance(raw, list)
            else [float(x.strip()) for x in str(raw).split(",") if x.strip()]
        )
        if values:
            print(f"[info] using sample_distances_km from config: {values}")
            return sorted(values)
    print(
        "[warn] no multi-ring distances set; falling back to single ring at "
        f"{args.sample_distance_km} km — isochrone polygons will be coarse. "
        "Set 'sample_distances_km':[4,8,12,16,20] in config or --sample-distances-km on CLI for true isochrones."
    )
    return [float(args.sample_distance_km)]


def destination_point(
    lng: float, lat: float, distance_km: float, bearing_deg: float
) -> dict[str, float]:
    radius_km = 6371.0
    bearing = math.radians(bearing_deg)
    lat1 = math.radians(lat)
    lng1 = math.radians(lng)
    angular_distance = distance_km / radius_km

    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular_distance)
        + math.cos(lat1) * math.sin(angular_distance) * math.cos(bearing)
    )
    lng2 = lng1 + math.atan2(
        math.sin(bearing) * math.sin(angular_distance) * math.cos(lat1),
        math.cos(angular_distance) - math.sin(lat1) * math.sin(lat2),
    )

    return {"lng": round(math.degrees(lng2), 6), "lat": round(math.degrees(lat2), 6)}


def build_sample_points(
    origin: dict[str, Any], bearing_step: int, distances_km: list[float]
) -> list[dict[str, Any]]:
    points = []
    for bearing in range(0, 360, bearing_step):
        for distance_km in distances_km:
            target = destination_point(
                origin["lng"], origin["lat"], distance_km, bearing
            )
            points.append(
                {
                    "name": f"sample_b{bearing:03d}_r{distance_km:g}",
                    "bearing": bearing,
                    "radius_km": distance_km,
                    **target,
                }
            )
    return points


def build_requests(
    origin: dict[str, Any],
    targets: list[dict[str, Any]],
    travel_modes: list[str],
    transit_city: str = "110000",
) -> list[dict[str, Any]]:
    requests_plan = []
    for mode in travel_modes:
        endpoint = MODE_ENDPOINTS.get(mode)
        if not endpoint:
            raise ValueError(f"Unsupported travel mode: {mode}")
        for target in targets:
            requests_plan.append(
                {
                    "mode": mode,
                    "endpoint": endpoint,
                    "origin": f"{origin['lng']},{origin['lat']}",
                    "destination": f"{target['lng']},{target['lat']}",
                    "target_name": target["name"],
                    "target_type": target.get("target_type", "anchor"),
                    "sector": target.get("sector", ""),
                    "bearing": target.get("bearing"),
                    "radius_km": target.get("radius_km"),
                    "transit_city": transit_city,
                }
            )
    return requests_plan


def build_manifest(
    payload: dict[str, Any], bearing_step: int, distances_km: list[float], dry_run: bool
) -> dict[str, Any]:
    origin = payload["origin"]
    thresholds = payload["thresholds_minutes"]
    travel_modes = payload["travel_modes"]
    anchors = payload.get("anchors", [])
    sample_points = build_sample_points(origin, bearing_step, distances_km)
    request_targets = [{**anchor, "target_type": "anchor"} for anchor in anchors] + [
        {**point, "target_type": "sample"} for point in sample_points
    ]

    return {
        "status": "dry-run" if dry_run else "planned",
        "origin": origin,
        "thresholds_minutes": thresholds,
        "travel_modes": travel_modes,
        "anchors": anchors,
        "sample_distances_km": distances_km,
        "sample_points": sample_points,
        "request_count": len(request_targets) * len(travel_modes),
        "requests": build_requests(
            origin,
            request_targets,
            travel_modes,
            str(payload.get("transit_city_adcode", "110000")),
        ),
        "notes": [
            "Dry-run only emits a request manifest.",
            "Execute mode requires Amap Web Service routing access.",
            "Multi-ring sampling (--sample-distances-km) is required for isochrone polygon construction.",
        ],
    }


def get_api_key(cli_key: str | None) -> str:
    api_key = cli_key or os.getenv("AMAP_WEBSERVICE_KEY")
    if not api_key:
        raise ValueError(
            "Missing API key. Provide --api-key or set AMAP_WEBSERVICE_KEY."
        )
    return api_key


def band_minutes(duration_seconds: int, thresholds: list[int]) -> int | None:
    minutes = duration_seconds / 60
    for threshold in sorted(thresholds):
        if minutes <= threshold:
            return threshold
    return None


def extract_route_metrics(mode: str, payload: dict[str, Any]) -> tuple[int, int]:
    if mode == "driving":
        paths = payload.get("route", {}).get("paths", [])
        if not paths:
            raise ValueError("No driving paths returned")
        first = paths[0]
    elif mode == "transit":
        transits = payload.get("route", {}).get("transits", [])
        if not transits:
            raise ValueError("No transit routes returned")
        first = transits[0]
    else:
        raise ValueError(f"Unsupported mode: {mode}")
    # 高德 v5：耗时在 cost.duration（不是顶层 duration）；兼容旧结构作 fallback
    cost = first.get("cost") if isinstance(first.get("cost"), dict) else {}
    duration = cost.get("duration", first.get("duration"))
    if duration is None:
        raise ValueError(f"No duration in {mode} response")
    return int(float(duration)), int(float(first.get("distance", 0)))


def fetch_route(
    request_plan: dict[str, Any], api_key: str, mock_payloads: dict[str, Any] | None
) -> dict[str, Any] | None:
    mock_key = f"{request_plan['mode']}|{request_plan['target_name']}"
    if mock_payloads is not None:
        return mock_payloads.get(mock_key)

    params = {
        "key": api_key,
        "origin": request_plan["origin"],
        "destination": request_plan["destination"],
        "show_fields": "cost",
    }
    if request_plan["mode"] == "transit":
        # 高德 v5 transit/integrated 必填 city1/city2（adcode），否则 MISSING_REQUIRED_PARAMS
        city = request_plan.get("transit_city", "110000")
        params["city1"] = city
        params["city2"] = city
    # 批量请求对偶发 TLS/连接中断容错：指数退避重试
    last_err: Exception | None = None
    for attempt in range(5):
        try:
            response = requests.get(request_plan["endpoint"], params=params, timeout=30)
            response.raise_for_status()
            return response.json()
        except (
            requests.exceptions.SSLError,
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ) as err:
            last_err = err
            time.sleep(0.6 * (attempt + 1))
    raise last_err or RuntimeError("isochrone request failed without an exception")


def execute_manifest(
    manifest: dict[str, Any],
    api_key: str,
    mock_payloads: dict[str, Any] | None,
    output_path: Path,
) -> dict[str, Any]:
    thresholds = manifest["thresholds_minutes"]
    anchor_results: dict[str, dict[str, Any]] = {
        mode: {} for mode in manifest["travel_modes"]
    }
    sample_results: dict[str, list[dict[str, Any]]] = {
        mode: [] for mode in manifest["travel_modes"]
    }
    csv_rows = []

    total = len(manifest["requests"])
    import sys as _sys

    for idx, request_plan in enumerate(manifest["requests"], 1):
        print(
            f"[progress] {idx}/{total} {request_plan['mode']} -> {request_plan['target_name']}",
            file=_sys.stderr,
            flush=True,
        )
        payload = fetch_route(request_plan, api_key, mock_payloads)
        if payload is None:
            continue
        try:
            duration_seconds, distance_meters = extract_route_metrics(
                request_plan["mode"], payload
            )
        except ValueError as err:
            # 单个目的地无路线/异常响应不应中断整批；跳过并告警
            print(
                f"[warn] skip {request_plan['mode']} {request_plan['target_name']}: {err}",
                file=_sys.stderr,
                flush=True,
            )
            continue
        band = band_minutes(duration_seconds, thresholds)
        record = {
            "name": request_plan["target_name"],
            "sector": request_plan["sector"],
            "duration_seconds": duration_seconds,
            "duration_minutes": round(duration_seconds / 60, 1),
            "distance_meters": distance_meters,
            "band_minutes": band,
            "reachable": band is not None,
            "target_type": request_plan["target_type"],
            "bearing": request_plan.get("bearing"),
            "radius_km": request_plan.get("radius_km"),
        }
        csv_rows.append({"mode": request_plan["mode"], **record})
        if request_plan["target_type"] == "anchor":
            anchor_results[request_plan["mode"]][request_plan["target_name"]] = record
        else:
            sample_results[request_plan["mode"]].append(record)

    csv_path = output_path.with_suffix(".csv")
    write_csv(csv_rows, csv_path)

    summary = {}
    for mode in manifest["travel_modes"]:
        anchors = anchor_results[mode]
        reachable_count = sum(1 for item in anchors.values() if item["reachable"])
        summary[mode] = {
            "reachable_anchor_count": reachable_count,
            "total_anchor_count": len(anchors),
            "csv_path": str(csv_path),
        }

    return {
        "status": "executed",
        "origin": manifest["origin"],
        "thresholds_minutes": thresholds,
        "travel_modes": manifest["travel_modes"],
        "anchors": manifest["anchors"],
        "anchor_results": anchor_results,
        "sample_results": sample_results,
        "summary": summary,
        "artifacts": {"csv": str(csv_path)},
    }


def write_csv(rows: list[dict[str, Any]], csv_path: Path) -> None:
    fieldnames = [
        "mode",
        "name",
        "sector",
        "duration_seconds",
        "duration_minutes",
        "distance_meters",
        "band_minutes",
        "reachable",
        "target_type",
        "bearing",
        "radius_km",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in fieldnames})


def interpolate_boundary_radius(
    samples: list[dict[str, Any]], threshold_minutes: float
) -> float | None:
    """Given samples on one bearing (each with radius_km + duration_minutes), find the
    radius at which travel time equals threshold_minutes via linear interpolation.
    Returns None if no usable data."""
    usable = [
        s
        for s in samples
        if s.get("radius_km") is not None and s.get("duration_minutes") is not None
    ]
    if not usable:
        return None
    sorted_samples = sorted(usable, key=lambda s: s["radius_km"])
    if sorted_samples[0]["duration_minutes"] > threshold_minutes:
        s = sorted_samples[0]
        if s["duration_minutes"] <= 0:
            return s["radius_km"]
        return s["radius_km"] * threshold_minutes / s["duration_minutes"]
    if sorted_samples[-1]["duration_minutes"] <= threshold_minutes:
        return sorted_samples[-1]["radius_km"]
    for i in range(1, len(sorted_samples)):
        prev_s, curr_s = sorted_samples[i - 1], sorted_samples[i]
        if (
            curr_s["duration_minutes"]
            >= threshold_minutes
            >= prev_s["duration_minutes"]
        ):
            t_prev, t_curr = prev_s["duration_minutes"], curr_s["duration_minutes"]
            r_prev, r_curr = prev_s["radius_km"], curr_s["radius_km"]
            if t_curr == t_prev:
                return r_prev
            ratio = (threshold_minutes - t_prev) / (t_curr - t_prev)
            return r_prev + (r_curr - r_prev) * ratio
    return None


def build_isochrone_polygons(
    sample_results: dict[str, list[dict[str, Any]]],
    thresholds: list[int],
    origin: dict[str, Any],
    modes_filter: list[str] | None = None,
) -> dict[str, dict[int, list[list[float]]]]:
    """Returns {mode: {threshold_min: [[lng,lat], ...closed ring]}}."""
    polygons: dict[str, dict[int, list[list[float]]]] = {}
    for mode, samples in sample_results.items():
        if modes_filter and mode not in modes_filter:
            continue
        by_bearing: dict[int, list[dict[str, Any]]] = {}
        for s in samples:
            bearing = s.get("bearing")
            if bearing is None:
                continue
            by_bearing.setdefault(int(bearing), []).append(s)
        if not by_bearing:
            continue
        mode_polys: dict[int, list[list[float]]] = {}
        for threshold in sorted(thresholds):
            ring: list[list[float]] = []
            for bearing in sorted(by_bearing.keys()):
                r = interpolate_boundary_radius(by_bearing[bearing], threshold)
                if r is None or r <= 0:
                    continue
                pt = destination_point(origin["lng"], origin["lat"], r, bearing)
                ring.append([pt["lng"], pt["lat"]])
            if len(ring) >= 3:
                ring.append(ring[0])
                mode_polys[threshold] = ring
        if mode_polys:
            polygons[mode] = mode_polys
    return polygons


def build_geojson(
    origin: dict[str, Any],
    polygons: dict[str, dict[int, list[list[float]]]],
    anchors: list[dict[str, Any]],
) -> dict[str, Any]:
    features: list[dict[str, Any]] = []
    features.append(
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [origin["lng"], origin["lat"]],
            },
            "properties": {"role": "origin", "name": origin.get("name", "origin")},
        }
    )
    for anchor in anchors:
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [anchor["lng"], anchor["lat"]],
                },
                "properties": {
                    "role": "anchor",
                    "name": anchor.get("name", ""),
                    "sector": anchor.get("sector", ""),
                },
            }
        )
    for mode, mode_polys in polygons.items():
        for threshold in sorted(mode_polys.keys(), reverse=True):
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [mode_polys[threshold]],
                    },
                    "properties": {
                        "role": "isochrone",
                        "mode": mode,
                        "threshold_minutes": threshold,
                    },
                }
            )
    return {"type": "FeatureCollection", "features": features}


AMAP_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  html, body { margin:0; padding:0; height:100%; font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; color:#1f2a37; }
  #container { width:100%; height:100%; }
  .panel { position:absolute; top:14px; left:14px; background:rgba(255,255,255,0.95); border-radius:8px;
           padding:10px 12px; box-shadow:0 2px 8px rgba(15,23,42,0.18); z-index:10; min-width:200px; }
  .panel h3 { margin:0 0 6px; font-size:13px; font-weight:600; }
  .panel label { display:block; font-size:12px; margin:3px 0; cursor:pointer; }
  .panel label .sw { display:inline-block; width:12px; height:12px; border-radius:2px; vertical-align:middle; margin-right:6px; }
  .panel .note { font-size:11px; color:#64748b; margin-top:6px; line-height:1.4; }
  .legend-row { display:flex; align-items:center; gap:6px; margin:2px 0; font-size:12px; }
  .legend-row .sw { width:18px; height:10px; border-radius:2px; }
</style>
<script>window._AMapSecurityConfig = { securityJsCode: "__SEC__" };</script>
<script src="https://webapi.amap.com/maps?v=2.0&key=__KEY__&plugin=AMap.Scale,AMap.ToolBar"
        onerror="document.getElementById('amap-fallback').style.display='block'"></script>
</head>
<body>
<div id="amap-fallback" style="display:none;padding:14px;margin:10px;border:1px solid #e1932a;background:#fff8e6;color:#5c4a1a;font-size:13px;line-height:1.6">
  ⚠ 高德地图未能加载。常见原因：① 用了「Web 服务」key 而非「Web 端(JS API)」key（两者不同，会报 USERKEY_PLAT_NOMATCH）；
  ② 缺「安全密钥」securityJsCode；③ 离线/网络不通。请在高德控制台另建「Web 端(JS API)」应用取 key 与安全密钥后重生成本文件。
  （等时圈的 GeoJSON / 锚点 CSV 不受影响，仍可用。）
</div>
<div id="container"></div>
<div class="panel">
  <h3>__TITLE__</h3>
  <div id="mode-toggles"></div>
  <div id="legend">
    <div class="legend-row"><span class="sw" style="background:#52c41a;opacity:.5"></span>30 分钟可达</div>
    <div class="legend-row"><span class="sw" style="background:#faad14;opacity:.4"></span>45 分钟可达</div>
    <div class="legend-row"><span class="sw" style="background:#fa541c;opacity:.3"></span>60 分钟可达</div>
  </div>
  <div class="note">数据：高德路径规划 driving/transit，按 12 方向 × 多环采样后线性插值边界。坐标系：GCJ-02（与高德底图一致）。</div>
</div>
<script>
var GEOJSON = __GEOJSON__;
var THRESHOLD_STYLE = {
  30: { strokeColor:'#389e0d', fillColor:'#52c41a', fillOpacity:0.30, strokeWeight:2 },
  45: { strokeColor:'#d48806', fillColor:'#faad14', fillOpacity:0.22, strokeWeight:2 },
  60: { strokeColor:'#d4380d', fillColor:'#fa541c', fillOpacity:0.16, strokeWeight:2 }
};
var MODE_STROKE = { driving:'solid', transit:'dashed' };
var origin = null, anchors = [], polygons = {};
GEOJSON.features.forEach(function (f) {
  if (f.properties.role === 'origin') origin = f.geometry.coordinates;
  else if (f.properties.role === 'anchor') anchors.push(f);
  else if (f.properties.role === 'isochrone') {
    var mode = f.properties.mode, t = f.properties.threshold_minutes;
    polygons[mode] = polygons[mode] || {};
    polygons[mode][t] = f.geometry.coordinates[0];
  }
});
var map = new AMap.Map('container', {
  zoom: 11,
  center: origin || [116.39, 39.9],
  mapStyle: 'amap://styles/light'
});
map.addControl(new AMap.Scale());
map.addControl(new AMap.ToolBar({ position:'RB' }));
var modeOverlays = {};
function renderMode(mode, visible) {
  if (!polygons[mode]) return;
  if (!modeOverlays[mode]) {
    modeOverlays[mode] = [];
    Object.keys(polygons[mode]).sort(function(a,b){return b-a;}).forEach(function(t) {
      var style = THRESHOLD_STYLE[+t] || { strokeColor:'#666', fillColor:'#999', fillOpacity:0.18, strokeWeight:1.5 };
      var poly = new AMap.Polygon({
        path: polygons[mode][t],
        strokeColor: style.strokeColor,
        strokeWeight: style.strokeWeight,
        strokeOpacity: 0.85,
        strokeStyle: MODE_STROKE[mode] || 'solid',
        fillColor: style.fillColor,
        fillOpacity: style.fillOpacity,
        zIndex: 30 + (60 - (+t))
      });
      poly.setMap(map);
      modeOverlays[mode].push(poly);
    });
  }
  modeOverlays[mode].forEach(function (p) { visible ? p.show() : p.hide(); });
}
if (origin) {
  var oMarker = new AMap.Marker({ position: origin, title: '地块', zIndex: 200,
    content: '<div style="width:14px;height:14px;border-radius:50%;background:#1d4ed8;border:2px solid #fff;box-shadow:0 0 0 2px #1d4ed8aa;"></div>',
    offset: new AMap.Pixel(-7,-7) });
  oMarker.setMap(map);
}
anchors.forEach(function(a) {
  var m = new AMap.Marker({ position: a.geometry.coordinates, title: a.properties.name, zIndex: 150,
    content: '<div style="padding:2px 6px;background:#fff;border:1px solid #94a3b8;border-radius:4px;font-size:11px;color:#1f2a37;white-space:nowrap;">' + a.properties.name + '</div>',
    offset: new AMap.Pixel(0,-6) });
  m.setMap(map);
});
var togglesEl = document.getElementById('mode-toggles');
Object.keys(polygons).forEach(function(mode) {
  var checked = (mode === 'driving') || Object.keys(polygons).length === 1;
  renderMode(mode, checked);
  var label = document.createElement('label');
  label.innerHTML = '<input type="checkbox" data-mode="' + mode + '" ' + (checked ? 'checked' : '') + '> '
                  + (mode === 'driving' ? '自驾' : (mode === 'transit' ? '公共交通' : mode));
  togglesEl.appendChild(label);
});
togglesEl.addEventListener('change', function(e) {
  if (e.target.tagName !== 'INPUT') return;
  renderMode(e.target.getAttribute('data-mode'), e.target.checked);
});
map.setFitView();
</script>
</body>
</html>
"""


def render_amap_html(
    geojson: dict[str, Any],
    title: str,
    amap_js_key: str,
    amap_js_security_code: str,
) -> str:
    geojson_str = json.dumps(geojson, ensure_ascii=False)
    html = AMAP_HTML_TEMPLATE
    html = html.replace("__TITLE__", title)
    html = html.replace("__KEY__", amap_js_key)
    html = html.replace("__SEC__", amap_js_security_code or "")
    html = html.replace("__GEOJSON__", geojson_str)
    return html


def main() -> int:
    args = parse_args()
    payload = json.loads(Path(args.config).read_text(encoding="utf-8"))
    output_path = Path(args.output)
    distances = parse_distances(args, payload)
    manifest = build_manifest(
        payload, args.sample_bearing_step, distances, args.dry_run
    )

    if args.dry_run or not args.execute:
        output_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 0

    api_key = get_api_key(args.api_key)
    mock_payloads = None
    if args.mock_response_file:
        mock_payloads = json.loads(
            Path(args.mock_response_file).read_text(encoding="utf-8")
        )
    result = execute_manifest(manifest, api_key, mock_payloads, output_path)

    artifacts = result.setdefault("artifacts", {})
    if args.output_geojson:
        if len(distances) < 2:
            print(
                "[warn] --output-geojson set but only one sampling ring; polygons will be coarse. Use --sample-distances-km '4,8,12,16,20' for true isochrones."
            )
        modes_filter = [
            m.strip() for m in (args.isochrone_modes or "").split(",") if m.strip()
        ]
        polygons = build_isochrone_polygons(
            result["sample_results"],
            result["thresholds_minutes"],
            result["origin"],
            modes_filter or None,
        )
        geojson = build_geojson(result["origin"], polygons, result["anchors"])
        geojson_path = Path(args.output_geojson)
        geojson_path.write_text(
            json.dumps(geojson, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        artifacts["geojson"] = str(geojson_path)
        result["isochrone_polygons"] = polygons

        if args.output_html:
            js_key = args.amap_js_key or os.getenv("AMAP_JS_KEY")
            if not js_key:
                print(
                    "[warn] --output-html requested but no --amap-js-key / AMAP_JS_KEY set; HTML will contain a __KEY__ placeholder and not render until you fill it in."
                )
                js_key = "__KEY__"
            # B1：高德 JS 地图 key 与 Web 服务(路径规划) key 是两种不同应用类型，不能混用
            elif js_key == api_key:
                print(
                    "[warn] --amap-js-key 与 Web 服务 key 相同：高德的『Web端(JS API)』key 和『Web服务』key 是两种不同应用，"
                    "用 Web 服务 key 渲染 JS 地图会报 USERKEY_PLAT_NOMATCH / INVALID_USER_SCOP 而白图。"
                    "请在高德控制台另建一个『Web端(JS API)』应用，用它的 key 传 --amap-js-key，并配套『安全密钥』传 --amap-js-security-code。"
                )
            sec_code = (
                args.amap_js_security_code or os.getenv("AMAP_JS_SECURITY_CODE") or ""
            )
            if js_key not in ("__KEY__",) and not sec_code:
                print(
                    "[warn] 未设置 --amap-js-security-code / AMAP_JS_SECURITY_CODE：2021 年后的高德 JS API key 通常必须配安全密钥，否则地图可能不渲染。"
                )
            title = f"{result['origin'].get('name', '地块')} · 等时通勤圈（{','.join(str(t) for t in sorted(result['thresholds_minutes']))} 分钟）"
            html = render_amap_html(geojson, title, js_key, sec_code)
            html_path = Path(args.output_html)
            html_path.write_text(html, encoding="utf-8")
            artifacts["html"] = str(html_path)
    elif args.output_html:
        print(
            "[warn] --output-html requires --output-geojson; skipping HTML rendering."
        )

    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
