#!/usr/bin/env python3
"""逐板块 × 类目 用高德 POI 检索建 Step 2 的 POI 底表（修 A2：POI 不能只来自 Step 1 锚点采样）。

为什么要这个脚本：Step 2 要求"所有扫描到的 POI 必须归入板块"，但若 POI 只取 Step 1 的十几个手挑锚点，
板块的学校/商业/医疗/产业/轨交刻画就是采样、会漏。本脚本对每个候选板块中心点，按关键类目做高德 POI
around 检索，产出结构化 POI 底表（名称/类型/所属板块/坐标/来源），喂 Step 2 板块装箱与职业构成佐证。

用法：
    AMAP_WEBSERVICE_KEY=... python3 scripts/collect_pois.py \
        --boards inputs/boards.json \
        --radius 3000 \
        --output outputs/step2-poi.json

boards.json 形如：[{"name":"清河","lng":116.3387,"lat":40.0288,"sector":"海淀北"}, ...]（GCJ-02）。
默认类目可用 --categories 覆盖（"学校:小学|中学;商业:购物中心|商场" 这种 名:关键词 形式）。
"""
from __future__ import annotations
import argparse
import json
import os
import time
from pathlib import Path

import requests

POI_AROUND = "https://restapi.amap.com/v5/place/around"

DEFAULT_CATEGORIES = {
    "学校": "小学|中学|学校",
    "商业": "购物中心|商场|万象汇|奥莱",
    "医疗": "医院|三甲医院",
    "产业就业": "产业园|科技园|写字楼",
    "轨交": "地铁站",
}


def fetch(location: str, keywords: str, radius: int, key: str) -> list:
    params = {"key": key, "location": location, "keywords": keywords,
              "radius": str(radius), "page_size": "25", "page_num": "1"}
    for attempt in range(5):
        try:
            r = requests.get(POI_AROUND, params=params, timeout=30)
            r.raise_for_status()
            d = r.json()
            if d.get("status") != "1":
                return []  # info 如 INVALID_PARAMS/无结果
            return d.get("pois", [])
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            time.sleep(0.6 * (attempt + 1))
    return []


def parse_categories(s: str | None) -> dict:
    if not s:
        return DEFAULT_CATEGORIES
    out = {}
    for part in s.split(";"):
        if ":" in part:
            name, kw = part.split(":", 1)
            out[name.strip()] = kw.strip()
    return out or DEFAULT_CATEGORIES


def main() -> int:
    ap = argparse.ArgumentParser(description="逐板块×类目 高德 POI 检索，建 Step 2 POI 底表")
    ap.add_argument("--boards", required=True, help="板块全集 JSON：[{name,lng,lat,sector?}]")
    ap.add_argument("--radius", type=int, default=3000, help="每板块检索半径(米)，默认 3000")
    ap.add_argument("--categories", help="自定义类目：'学校:小学|中学;商业:商场' 形式")
    ap.add_argument("--output", help="输出 JSON 路径（不填只打印汇总）")
    ap.add_argument("--api-key", help="高德 Web 服务 key；缺省读 AMAP_WEBSERVICE_KEY")
    args = ap.parse_args()

    key = args.api_key or os.getenv("AMAP_WEBSERVICE_KEY")
    if not key:
        raise SystemExit("缺 key：--api-key 或 AMAP_WEBSERVICE_KEY")

    boards = json.loads(Path(args.boards).read_text(encoding="utf-8"))
    cats = parse_categories(args.categories)
    rows, seen = [], set()
    for b in boards:
        loc = f"{b['lng']},{b['lat']}"
        for cat, kw in cats.items():
            for poi in fetch(loc, kw, args.radius, key):
                name = poi.get("name", "")
                dedup = (name, b.get("name"))
                if not name or dedup in seen:
                    continue
                seen.add(dedup)
                rows.append({
                    "name": name, "category": cat, "type": poi.get("type", ""),
                    "sector": b.get("name", ""), "location": poi.get("location", ""),
                    "address": poi.get("address", ""), "source": "高德 POI around",
                })

    by_sector: dict = {}
    for r in rows:
        by_sector.setdefault(r["sector"], {})
        by_sector[r["sector"]].setdefault(r["category"], 0)
        by_sector[r["sector"]][r["category"]] += 1

    print(f"=== POI 底表：{len(rows)} 条，覆盖 {len(by_sector)} 板块 × {len(cats)} 类目 ===")
    for sec, c in by_sector.items():
        print(f"  {sec}: " + "，".join(f"{k} {v}" for k, v in c.items()))

    if args.output:
        Path(args.output).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写出 {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
