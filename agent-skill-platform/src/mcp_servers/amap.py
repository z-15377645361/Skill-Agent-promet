"""Amap (高德) routing MCP server — commute-circle reachability.

Lift-and-shift of the former ``single-site-positioning-workflow`` bundled
script ``scripts/build_isochrones.py`` into a platform-provided MCP tool.
The narrow boundary-crossing piece (route-duration lookups against the Amap
Web Service) now runs *inside the platform process* instead of a sandboxed
Bash script, so:

- the API key (``AMAP_WEBSERVICE_KEY``) never reaches the skill sandbox
  (it can't read ``.env``, and passing a key via Bash argv would land in the
  audit log);
- egress goes through the deployment's squid whitelist
  (``restapi.amap.com``) like every other platform outbound call;
- the tool result flows through the PostToolUse untrusted-data boundary scan.

Env:
    AMAP_WEBSERVICE_KEY — required to enable. Amap Web Service key.

The provider-agnostic logic (radial sampling, threshold banding, reachability
table assembly) is bundled here too — it is the "thick" shape the original
script already had; the skill calls one tool and gets the table back.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from typing import Any

import httpx
from claude_agent_sdk import create_sdk_mcp_server, tool

from _logging import get_logger

logger = get_logger(__name__)

_AMAP_KEY = os.environ.get("AMAP_WEBSERVICE_KEY", "")
_SERVER_NAME = "amap"
_TOOL_NAME = "commute_reachability"
_POI_TOOL_NAME = "poi_search"

# Full tool name(s) the model sees — see ``mcp_servers.ALL_MCP_TOOL_NAMES``.
# Adding a tool here automatically flows it into ``ALL_MCP_TOOL_NAMES`` →
# ``config.allowed_tools`` + the output-sanitizer denylist (single source of
# truth), so no other wiring is needed for the model to call / not-leak it.
TOOL_NAMES: tuple[str, ...] = (
    f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",
    f"mcp__{_SERVER_NAME}__{_POI_TOOL_NAME}",
)

# Amap Web Service v5 routing endpoints, one per supported travel mode.
_MODE_ENDPOINTS = {
    "driving": "https://restapi.amap.com/v5/direction/driving",
    "transit": "https://restapi.amap.com/v5/direction/transit/integrated",
}

# Reverse-geocode endpoint — transit routing requires origin/destination city
# codes (``city1``/``city2``), which driving does not. We resolve the origin's
# city once per call (a commute circle is intra-city) and reuse it for both.
_REGEO_ENDPOINT = "https://restapi.amap.com/v3/geocode/regeo"

# POI "around" search endpoint (Amap Web Service v5). Same host as routing, so
# already covered by the deployment squid whitelist (``restapi.amap.com``).
_POI_AROUND_ENDPOINT = "https://restapi.amap.com/v5/place/around"

# Per-request network timeout. A single call fans out to many requests, so
# keep each one short; a slow anchor degrades to "unreachable" rather than
# stalling the whole tool.
_REQUEST_TIMEOUT_S = 15.0

# Default multi-ring radial sampling distances (km). Multi-ring sampling is what
# lets the tool interpolate, per bearing, the radius where travel time crosses
# each threshold — i.e. assemble a real isochrone polygon — instead of leaving
# that geometry to the model (which used to write + run a sandboxed Python
# script for it). The skill's reference (``references/amap-commute.md``)
# recommends exactly this set.
_DEFAULT_SAMPLE_DISTANCES_KM: tuple[float, ...] = (4.0, 8.0, 12.0, 16.0, 20.0)

_TOOL_DESCRIPTION = (
    "Measure commute-circle reachability for ONE origin location against "
    "a set of anchor nodes, using Amap driving/transit routing. Returns, per "
    "mode, each anchor's travel duration, the threshold band it falls in "
    "(e.g. 30/45/60 min), and a reachability summary. It also fans radial "
    "sample points out at multiple ring distances and ASSEMBLES the isochrone "
    "polygons for you: the result includes `isochrones_geojson` (a GeoJSON "
    "FeatureCollection with one closed Polygon per mode × threshold, plus "
    "origin/anchor points). Write that GeoJSON straight to your output — do "
    "NOT re-derive the polygon geometry with a script.\n"
    "\n"
    "RULES (violating these wastes API calls and wall-clock):\n"
    "1. ONE origin per call. Pass ALL anchors for that origin in the same call "
    "— the tool batches them internally. Bad: one call per anchor. "
    "Good: one call with the full anchor list.\n"
    "2. Each call fans out to (anchors + bearings × sample rings) × modes "
    "routing requests and can take 10–60s. Multi-ring sampling (the default, "
    "needed for real isochrone polygons) costs more than single-ring — raise "
    "sample_bearing_step or trim sample_distances_km to cut requests.\n"
    "3. Coordinates are lng,lat order (Amap GCJ-02). This measures the CURRENT "
    "network only — distinguish planned-network effects yourself.\n"
    "4. Consume the returned fields directly — each anchor already carries its "
    "`duration_minutes`, `band_minutes` (the 30/45/60-style band), and "
    "`reachable`. Do NOT point-in-polygon / ray-cast anchors against "
    "`isochrones_geojson` to re-decide their band, and do NOT re-open this "
    "result from disk to re-parse it: a hand-rolled geometry test disagrees "
    "with the real routing-based band and just re-derives what is already here. "
    "Bad: write a script that tests which polygon a point falls in. "
    "Good: read the anchor's `band_minutes`."
)

# Default POI categories → Amap keyword expressions. Used when the caller omits
# ``categories``. Keyed by the business category name the skill reports under.
_DEFAULT_POI_CATEGORIES: dict[str, str] = {
    "学校": "小学|中学|学校",
    "商业": "购物中心|商场|万象汇|奥莱",
    "医疗": "医院|三甲医院",
    "产业就业": "产业园|科技园|写字楼",
    "轨交": "地铁站",
}

# POI requests are cheap relative to routing; cap pages so one board×category
# pull stays bounded (Amap returns up to 25 per page).
_POI_PAGE_SIZE = 25

# Transient-error retry for a single POI request (ports collect_pois.py). Only
# transport-level failures are retried; backoff is linear (attempt+1)×base.
_POI_RETRY_ATTEMPTS = 3
_POI_RETRY_BACKOFF_S = 0.5

_POI_TOOL_DESCRIPTION = (
    "Build a structured POI (point-of-interest) base table for a SET of areas "
    "(sectors/boards/neighbourhoods), by running Amap 'around' POI search per "
    "area × category. Returns deduped POI rows (name, category, area, type, "
    "location, address) plus a per-area category-count summary, so each area's "
    "facilities (schools / retail / medical / employment / transit, or your own "
    "categories) are characterised by an actual category sweep rather than a few "
    "sampled points.\n"
    "\n"
    "RULES (violating these wastes API calls and wall-clock):\n"
    "1. Pass ALL areas in ONE call — the tool batches areas × categories "
    "internally. Bad: one call per area.\n"
    "2. Each call fans out to areas × categories POI requests. Keep the area "
    "list and categories focused.\n"
    "3. Coordinates are lng,lat order (Amap GCJ-02). Omit `categories` to use "
    "the default set (学校/商业/医疗/产业就业/轨交).\n"
    "4. The per-area category counts are already computed in `by_sector` and the "
    "rows in `pois`. Read them directly — do NOT re-open this result from disk "
    "or write a script to re-parse / re-aggregate the counts; that just "
    "re-derives what is already returned. Bad: a script that loops `pois` to "
    "rebuild per-area totals. Good: read `by_sector`."
)


# ---------------------------------------------------------------------------
# Provider-agnostic geometry + banding (pure, no network)
# ---------------------------------------------------------------------------


def _destination_point(
    lng: float, lat: float, distance_km: float, bearing_deg: float
) -> dict[str, float]:
    """Great-circle projection: origin + distance + bearing → destination coord."""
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


def _build_sample_points(
    origin: dict[str, Any], bearing_step: int, distances_km: list[float]
) -> list[dict[str, Any]]:
    """Fan sample points out around the origin every ``bearing_step`` degrees,
    at each radial distance in ``distances_km``.

    Multi-ring (more than one distance) is what makes the per-bearing
    threshold-radius interpolation possible — see ``_build_isochrone_polygons``.
    Each point carries its ``bearing`` and ``radius_km`` so the duration
    measured at it can be tied back to a (direction, radius) for that math.
    """
    points = []
    for bearing in range(0, 360, max(1, bearing_step)):
        for distance_km in distances_km:
            target = _destination_point(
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


def _band_minutes(duration_seconds: int, thresholds: list[int]) -> int | None:
    """Bin a travel duration into the smallest threshold band it satisfies."""
    minutes = duration_seconds / 60
    for threshold in sorted(thresholds):
        if minutes <= threshold:
            return threshold
    return None


def _interpolate_boundary_radius(
    samples: list[dict[str, Any]], threshold_minutes: float
) -> float | None:
    """For samples on ONE bearing (each with ``radius_km`` + ``duration_minutes``),
    find the radius at which travel time equals ``threshold_minutes`` by linear
    interpolation. ``None`` when there is no usable data.

    Ported from the bundled ``scripts/build_isochrones.py`` (the script this MCP
    replaced); keeping the math identical means the tool-assembled polygon
    matches what the skill's reference flow produced.
    """
    usable = [
        s
        for s in samples
        if s.get("radius_km") is not None and s.get("duration_minutes") is not None
    ]
    if not usable:
        return None
    ordered = sorted(usable, key=lambda s: s["radius_km"])
    # Threshold tighter than the innermost ring: scale the nearest radius down
    # proportionally (linear time↔distance near the origin).
    if ordered[0]["duration_minutes"] > threshold_minutes:
        nearest = ordered[0]
        if nearest["duration_minutes"] <= 0:
            return nearest["radius_km"]
        return nearest["radius_km"] * threshold_minutes / nearest["duration_minutes"]
    # Reachable even at the outermost ring: clamp to that radius.
    if ordered[-1]["duration_minutes"] <= threshold_minutes:
        return ordered[-1]["radius_km"]
    # Threshold falls between two measured rings: interpolate.
    for i in range(1, len(ordered)):
        prev_s, curr_s = ordered[i - 1], ordered[i]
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


def _build_isochrone_polygons(
    sample_results: dict[str, list[dict[str, Any]]],
    thresholds: list[int],
    origin: dict[str, Any],
) -> dict[str, dict[int, list[list[float]]]]:
    """Assemble closed isochrone rings per mode × threshold.

    Returns ``{mode: {threshold_min: [[lng, lat], ...closed ring]}}``. For each
    bearing the threshold radius is interpolated from that bearing's samples,
    then projected back to a coordinate; the per-bearing points form the ring.
    A ring needs ≥3 points to be a polygon (single-ring / sparse-bearing calls
    may yield none — that's fine, the caller just emits no isochrone feature).
    """
    polygons: dict[str, dict[int, list[list[float]]]] = {}
    for mode, samples in sample_results.items():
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
                r = _interpolate_boundary_radius(by_bearing[bearing], threshold)
                if r is None or r <= 0:
                    continue
                pt = _destination_point(origin["lng"], origin["lat"], r, bearing)
                ring.append([pt["lng"], pt["lat"]])
            if len(ring) >= 3:
                ring.append(ring[0])  # close
                mode_polys[threshold] = ring
        if mode_polys:
            polygons[mode] = mode_polys
    return polygons


def _build_isochrone_geojson(
    origin: dict[str, Any],
    polygons: dict[str, dict[int, list[list[float]]]],
    anchors: list[dict[str, Any]],
) -> dict[str, Any]:
    """Wrap the assembled polygons + origin/anchor points into a GeoJSON
    FeatureCollection the skill can write straight to ``output/``."""
    features: list[dict[str, Any]] = [
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [origin["lng"], origin["lat"]],
            },
            "properties": {"role": "origin", "name": origin.get("name", "origin")},
        }
    ]
    for anchor in anchors:
        if "lng" not in anchor or "lat" not in anchor:
            continue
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
        # Larger bands first so smaller (tighter) bands paint on top.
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


def _extract_route_metrics(mode: str, payload: dict[str, Any]) -> tuple[int, int]:
    """Parse Amap v5's per-mode response into (duration_seconds, distance_meters).

    v5 moved travel duration out of the top-level path/transit object into a
    ``cost`` sub-block that is **only present when the request asks for
    ``show_fields=cost``** (see ``_fetch_route``); the legacy v3/v4 top-level
    ``duration`` is gone. Distance stays top-level. A missing ``cost`` block
    raises ``ValueError`` (caught upstream → that target degrades to
    unreachable) rather than a bare ``KeyError``.
    """
    route = payload.get("route", {})
    if mode == "driving":
        paths = route.get("paths", [])
        if not paths:
            raise ValueError("no driving paths returned")
        first = paths[0]
    elif mode == "transit":
        transits = route.get("transits", [])
        if not transits:
            raise ValueError("no transit routes returned")
        first = transits[0]
    else:
        raise ValueError(f"unsupported mode: {mode}")
    duration = first.get("cost", {}).get("duration")
    if duration is None:
        raise ValueError(f"{mode} route missing cost.duration (show_fields=cost?)")
    return int(float(duration)), int(float(first.get("distance", 0)))


# ---------------------------------------------------------------------------
# Network execution (Amap-specific)
# ---------------------------------------------------------------------------


async def _fetch_route(
    client: httpx.AsyncClient,
    endpoint: str,
    origin: str,
    destination: str,
    extra: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Single Amap routing request. Raises on HTTP / API error.

    ``extra`` carries per-mode params — always ``show_fields=cost`` (v5 omits
    the duration block otherwise), plus ``city1``/``city2`` for transit.
    """
    params = {"key": _AMAP_KEY, "origin": origin, "destination": destination}
    if extra:
        params.update(extra)
    response = await client.get(endpoint, params=params, timeout=_REQUEST_TIMEOUT_S)
    response.raise_for_status()
    return response.json()


async def _resolve_citycode(client: httpx.AsyncClient, lng: float, lat: float) -> str:
    """Reverse-geocode a coord to its Amap city code (for transit city1/city2).

    Prefers ``citycode``; falls back to ``adcode`` when citycode is empty (some
    municipalities return it as ``[]``). Raises on HTTP / API error so the
    caller can degrade transit to unavailable instead of erroring every target.
    """
    response = await client.get(
        _REGEO_ENDPOINT,
        params={"key": _AMAP_KEY, "location": f"{lng},{lat}"},
        timeout=_REQUEST_TIMEOUT_S,
    )
    response.raise_for_status()
    comp = response.json().get("regeocode", {}).get("addressComponent", {})
    citycode = comp.get("citycode")
    if isinstance(citycode, list):
        citycode = citycode[0] if citycode else None
    code = citycode or comp.get("adcode")
    if not code:
        raise ValueError("regeo returned no citycode/adcode")
    return str(code)


async def _compute_reachability(
    origin: dict[str, Any],
    thresholds: list[int],
    travel_modes: list[str],
    anchors: list[dict[str, Any]],
    bearing_step: int,
    distances_km: list[float],
) -> dict[str, Any]:
    """Run the full thick pipeline: sample → route every target → band →
    summarize → assemble isochrone polygons."""
    sample_points = _build_sample_points(origin, bearing_step, distances_km)
    targets = [{**a, "target_type": "anchor"} for a in anchors] + [
        {**p, "target_type": "sample"} for p in sample_points
    ]
    origin_str = f"{origin['lng']},{origin['lat']}"

    anchor_results: dict[str, dict[str, Any]] = {mode: {} for mode in travel_modes}
    sample_results: dict[str, list[dict[str, Any]]] = {
        mode: [] for mode in travel_modes
    }
    errors: list[dict[str, str]] = []

    async with httpx.AsyncClient() as client:
        # Transit needs city codes (driving doesn't). Resolve the origin's city
        # once and reuse it for both city1/city2 — a commute circle is intra-city.
        # If resolution fails, transit degrades to unavailable (one recorded
        # error) rather than erroring on every target.
        transit_city: str | None = None
        if "transit" in travel_modes:
            try:
                transit_city = await _resolve_citycode(
                    client, origin["lng"], origin["lat"]
                )
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                errors.append(
                    {
                        "mode": "transit",
                        "error": f"city resolution failed: {type(exc).__name__}: {exc}",
                    }
                )

        for mode in travel_modes:
            endpoint = _MODE_ENDPOINTS.get(mode)
            if not endpoint:
                errors.append({"mode": mode, "error": "unsupported travel mode"})
                continue
            if mode == "transit":
                if transit_city is None:
                    continue  # city-resolution error already recorded above
                extra = {
                    "show_fields": "cost",
                    "city1": transit_city,
                    "city2": transit_city,
                }
            else:
                extra = {"show_fields": "cost"}
            for target in targets:
                destination = f"{target['lng']},{target['lat']}"
                try:
                    payload = await _fetch_route(
                        client, endpoint, origin_str, destination, extra
                    )
                    duration_s, distance_m = _extract_route_metrics(mode, payload)
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    # A failed lookup degrades that target to unreachable rather
                    # than aborting the whole table.
                    errors.append(
                        {
                            "mode": mode,
                            "target": target["name"],
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                    continue
                band = _band_minutes(duration_s, thresholds)
                record = {
                    "name": target["name"],
                    "sector": target.get("sector", ""),
                    "duration_seconds": duration_s,
                    "duration_minutes": round(duration_s / 60, 1),
                    "distance_meters": distance_m,
                    "band_minutes": band,
                    "reachable": band is not None,
                    "target_type": target["target_type"],
                }
                if target["target_type"] == "anchor":
                    anchor_results[mode][target["name"]] = record
                else:
                    # Samples carry their (bearing, radius) so the polygon
                    # builder can interpolate the threshold boundary per bearing.
                    record["bearing"] = target.get("bearing")
                    record["radius_km"] = target.get("radius_km")
                    sample_results[mode].append(record)

    summary = {}
    for mode in travel_modes:
        anchors_for_mode = anchor_results.get(mode, {})
        summary[mode] = {
            "reachable_anchor_count": sum(
                1 for r in anchors_for_mode.values() if r["reachable"]
            ),
            "total_anchor_count": len(anchors_for_mode),
        }

    polygons = _build_isochrone_polygons(sample_results, thresholds, origin)

    return {
        "origin": origin,
        "thresholds_minutes": thresholds,
        "travel_modes": travel_modes,
        "anchor_results": anchor_results,
        "sample_results": sample_results,
        "summary": summary,
        "errors": errors,
        "isochrones_geojson": _build_isochrone_geojson(origin, polygons, anchors),
    }


# ---------------------------------------------------------------------------
# POI search (Amap-specific) — Step 2 board POI base table
# ---------------------------------------------------------------------------


async def _fetch_pois(
    client: httpx.AsyncClient, location: str, keywords: str, radius: int
) -> list[dict[str, Any]]:
    """Single Amap 'around' POI request, with transient-error retry.

    Returns the ``pois`` list, or ``[]`` when Amap reports an API-level miss
    (``status != "1"``, e.g. no results / invalid params) — that is a normal
    empty result, not an error, so it does not abort the sweep.

    Retries only **transport-level** failures (connect / timeout / SSL) up to
    ``_POI_RETRY_ATTEMPTS`` with linear backoff — porting the original
    ``collect_pois.py`` retry loop. HTTP status errors are NOT retried (they
    propagate → that board×category cell degrades to a recorded error). Unlike
    ``commute_reachability`` (which single-shots, since a failed anchor only
    degrades one node), POI search is the Step-2 data backbone where a dropped
    cell silently understates a board's facilities, so the transient retry is
    worth the extra robustness.
    """
    params = {
        "key": _AMAP_KEY,
        "location": location,
        "keywords": keywords,
        "radius": str(radius),
        "page_size": str(_POI_PAGE_SIZE),
        "page_num": "1",
    }
    for attempt in range(_POI_RETRY_ATTEMPTS):
        try:
            response = await client.get(
                _POI_AROUND_ENDPOINT, params=params, timeout=_REQUEST_TIMEOUT_S
            )
            response.raise_for_status()
            data = response.json()
            if data.get("status") != "1":
                return []
            return data.get("pois", []) or []
        except httpx.TransportError:
            # On the last attempt let it propagate → the caller records that
            # board×category cell as an error; otherwise back off and retry.
            if attempt >= _POI_RETRY_ATTEMPTS - 1:
                raise
            await asyncio.sleep(_POI_RETRY_BACKOFF_S * (attempt + 1))
    return []  # unreachable: the loop above always returns or raises


async def _collect_pois(
    boards: list[dict[str, Any]],
    categories: dict[str, str],
    radius: int,
) -> dict[str, Any]:
    """Run the full sweep: each board × category → POI rows, deduped + summarized.

    A failed board×category lookup degrades to a recorded error (that cell is
    empty) rather than aborting the whole table — same shape as the reachability
    pipeline. Dedup is by (poi name, sector): the same chain in two sectors is
    kept once per sector, a duplicate within one sector is dropped.
    """
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    errors: list[dict[str, str]] = []

    async with httpx.AsyncClient() as client:
        for board in boards:
            location = f"{board['lng']},{board['lat']}"
            sector = str(board.get("name", ""))
            for category, keywords in categories.items():
                try:
                    pois = await _fetch_pois(client, location, keywords, radius)
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    errors.append(
                        {
                            "sector": sector,
                            "category": category,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                    continue
                for poi in pois:
                    name = str(poi.get("name", ""))
                    dedup = (name, sector)
                    if not name or dedup in seen:
                        continue
                    seen.add(dedup)
                    rows.append(
                        {
                            "name": name,
                            "category": category,
                            "type": poi.get("type", ""),
                            "sector": sector,
                            "location": poi.get("location", ""),
                            "address": poi.get("address", ""),
                            "source": "高德 POI around",
                        }
                    )

    by_sector: dict[str, dict[str, int]] = {}
    for row in rows:
        bucket = by_sector.setdefault(row["sector"], {})
        bucket[row["category"]] = bucket.get(row["category"], 0) + 1

    return {
        "radius_meters": radius,
        "categories": list(categories.keys()),
        "board_count": len(boards),
        "poi_count": len(rows),
        "pois": rows,
        "by_sector": by_sector,
        "errors": errors,
    }


# Full JSON Schema (not the ``{name: type}`` shorthand) so only origin + anchors
# are required; the four tuning params have server-side defaults and stay
# optional. ``create_sdk_mcp_server`` passes a dict through verbatim when it
# carries top-level ``type`` + ``properties``, otherwise it marks every key
# required — which would force the model to send defaults on every call.
@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "origin": {
                "type": "object",
                "description": "Origin location: {lng, lat, name?}. lng,lat order (GCJ-02).",
            },
            "anchors": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Anchor nodes to test: [{lng, lat, name, sector?}, ...]. Pass all anchors for this origin in one call.",
            },
            "thresholds_minutes": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Reachability bands in minutes, ascending. Default [30, 45, 60].",
            },
            "travel_modes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Subset of ['driving', 'transit']. Default both.",
            },
            "sample_bearing_step": {
                "type": "integer",
                "description": "Degrees between radial sample bearings (higher = fewer samples). Default 30.",
            },
            "sample_distances_km": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Multi-ring radial sampling distances in km, e.g. [4,8,12,16,20]. This is what enables real isochrone polygons (interpolated boundary per bearing). Default [4,8,12,16,20]. More rings = finer polygon but more API calls.",
            },
            "sample_distance_km": {
                "type": "number",
                "description": "Single-ring sampling distance in km (back-compat / coarse). Ignored when sample_distances_km is set; produces no real polygon on its own.",
            },
        },
        "required": ["origin", "anchors"],
    },
)
async def commute_reachability(args: dict[str, Any]) -> dict[str, Any]:
    """Measure commute-circle reachability for one origin against anchor nodes."""
    if not _AMAP_KEY:
        return {
            "content": [
                {"type": "text", "text": "Error: AMAP_WEBSERVICE_KEY not configured."}
            ],
            "is_error": True,
        }

    origin = args.get("origin") or {}
    anchors = args.get("anchors") or []
    if not isinstance(origin, dict) or "lng" not in origin or "lat" not in origin:
        return {
            "content": [
                {"type": "text", "text": "Error: origin must be {lng, lat, name?}."}
            ],
            "is_error": True,
        }

    thresholds = args.get("thresholds_minutes") or [30, 45, 60]
    travel_modes = args.get("travel_modes") or ["driving", "transit"]
    bearing_step = int(args.get("sample_bearing_step") or 30)

    # Multi-ring (default) → real isochrone polygons. Explicit
    # sample_distances_km wins; a lone sample_distance_km stays single-ring for
    # back-compat; otherwise the multi-ring default produces polygons so the
    # model never has to script the geometry itself.
    raw_distances = args.get("sample_distances_km")
    if raw_distances:
        distances_km = sorted(float(x) for x in raw_distances)
    elif args.get("sample_distance_km") is not None:
        distances_km = [float(args["sample_distance_km"])]
    else:
        distances_km = list(_DEFAULT_SAMPLE_DISTANCES_KM)

    result = await _compute_reachability(
        origin, thresholds, travel_modes, anchors, bearing_step, distances_km
    )
    logger.info(
        "[amap-commute] anchors=%d modes=%s errors=%d",
        len(anchors),
        ",".join(travel_modes),
        len(result["errors"]),
    )
    return {
        "content": [
            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
        ]
    }


@tool(
    _POI_TOOL_NAME,
    _POI_TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "boards": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Candidate boards/sectors to sweep: [{name, lng, lat, sector?}, ...]. lng,lat order (GCJ-02). Pass the full candidate-board universe in ONE call.",
            },
            "categories": {
                "type": "object",
                "description": 'Map of category name → Amap keyword expression, e.g. {"学校": "小学|中学"}. Omit to use the default set (学校/商业/医疗/产业就业/轨交).',
            },
            "radius_meters": {
                "type": "integer",
                "description": "POI search radius per board, in meters. Default 3000.",
            },
        },
        "required": ["boards"],
    },
)
async def poi_search(args: dict[str, Any]) -> dict[str, Any]:
    """Build a per-area POI base table via Amap 'around' search."""
    if not _AMAP_KEY:
        return {
            "content": [
                {"type": "text", "text": "Error: AMAP_WEBSERVICE_KEY not configured."}
            ],
            "is_error": True,
        }

    boards = args.get("boards") or []
    if not isinstance(boards, list) or not boards:
        return {
            "content": [
                {
                    "type": "text",
                    "text": "Error: boards must be a non-empty list of {lng, lat, name?}.",
                }
            ],
            "is_error": True,
        }
    for board in boards:
        if not isinstance(board, dict) or "lng" not in board or "lat" not in board:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "Error: each board must be {lng, lat, name?}.",
                    }
                ],
                "is_error": True,
            }

    categories = args.get("categories")
    if not isinstance(categories, dict) or not categories:
        categories = _DEFAULT_POI_CATEGORIES
    radius = int(args.get("radius_meters") or 3000)

    result = await _collect_pois(boards, categories, radius)
    logger.info(
        "[amap-poi] boards=%d categories=%d pois=%d errors=%d",
        len(boards),
        len(categories),
        result["poi_count"],
        len(result["errors"]),
    )
    return {
        "content": [
            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
        ]
    }


def build_amap_server() -> Any:
    """Create the SDK MCP server (``amap``). None when no API key is configured."""
    if not _AMAP_KEY:
        return None
    return create_sdk_mcp_server(
        name=_SERVER_NAME, tools=[commute_reachability, poi_search]
    )
