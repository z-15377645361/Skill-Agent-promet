#!/usr/bin/env python3
"""把"候选板块全集"逐个归入 Step 1 等时圈的通勤档（point-in-polygon）。

为什么要这个脚本：Step 1 的锚点只是"可达性校验样本"，不是板块全集。
若直接拿手挑锚点当板块清单做 Step 2 装箱，会漏掉落在 30/45/60 等时圈内、
但没被列为锚点的板块（典型：天通苑、立水桥、沙河、生命科学园…）。
本脚本读「板块全集中心点 + Step 1 等时圈 GeoJSON」，对每个板块做几何归档，
保证 Step 2 板块装箱穷尽、可复现、与等时圈边界一致。

用法：
    python3 scripts/assign_boards_to_bands.py \
        --boards inputs/boards.json \
        --geojson outputs/step1-isochrone.geojson \
        --mode driving \
        --output outputs/board-bands.json

boards.json 形如： [{"name":"清河","lng":116.3387,"lat":40.0288,"sector":"海淀北"}, ...]
坐标须与等时圈同坐标系（GCJ-02）。输出每个板块在该 mode 下的最紧通勤档（30/45/60 或 None=圈外）。
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path


def point_in_ring(lng: float, lat: float, ring: list) -> bool:
    """射线法判断点是否在单个环内。ring: [[lng,lat], ...]"""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_in_geometry(lng: float, lat: float, geom: dict) -> bool:
    t = geom["type"]
    if t == "Polygon":
        rings = geom["coordinates"]
        if not rings or not point_in_ring(lng, lat, rings[0]):
            return False
        # 落在外环内、且不在任一内环（洞）内
        return not any(point_in_ring(lng, lat, hole) for hole in rings[1:])
    if t == "MultiPolygon":
        for poly in geom["coordinates"]:
            if poly and point_in_ring(lng, lat, poly[0]) and not any(point_in_ring(lng, lat, h) for h in poly[1:]):
                return True
        return False
    return False


def load_polygons(geojson: dict, mode: str) -> dict:
    """返回 {threshold_minutes: geometry}，仅取指定 mode 的 isochrone 多边形。"""
    out = {}
    for f in geojson.get("features", []):
        props = f.get("properties", {})
        if props.get("role") == "isochrone" and props.get("mode") == mode and f["geometry"]["type"] in ("Polygon", "MultiPolygon"):
            out[int(props["threshold_minutes"])] = f["geometry"]
    return out


def assign_band(lng: float, lat: float, polys: dict) -> int | None:
    """返回包含该点的最小阈值档；都不含则 None（圈外）。"""
    for t in sorted(polys):  # 30, 45, 60 —— 取最紧
        if point_in_geometry(lng, lat, polys[t]):
            return t
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="把板块全集逐个归入 Step 1 等时圈通勤档（point-in-polygon）")
    ap.add_argument("--boards", required=True, help="板块全集 JSON：[{name,lng,lat,sector?}]")
    ap.add_argument("--geojson", required=True, help="Step 1 等时圈 GeoJSON")
    ap.add_argument("--mode", default="driving", help="归档依据模式：driving / transit（默认 driving）")
    ap.add_argument("--output", help="输出 JSON 路径（不填则只打印）")
    args = ap.parse_args()

    boards = json.loads(Path(args.boards).read_text(encoding="utf-8"))
    geojson = json.loads(Path(args.geojson).read_text(encoding="utf-8"))
    polys = load_polygons(geojson, args.mode)
    if not polys:
        raise SystemExit(f"GeoJSON 中找不到 mode={args.mode} 的 isochrone 多边形")

    rows = []
    for b in boards:
        band = assign_band(float(b["lng"]), float(b["lat"]), polys)
        rows.append({"name": b["name"], "sector": b.get("sector", ""), "mode": args.mode, "band_minutes": band})

    # 按档分组打印，方便人工核对穷尽性
    print(f"=== 板块归档（mode={args.mode}，共 {len(rows)} 个板块）===")
    for t in sorted(polys) + [None]:
        label = f"{t} 分钟内" if t else ">60 分钟（圈外）"
        names = [r["name"] for r in rows if r["band_minutes"] == t]
        print(f"【{label}】{len(names)} 个：" + "、".join(names))

    if args.output:
        Path(args.output).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写出 {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
