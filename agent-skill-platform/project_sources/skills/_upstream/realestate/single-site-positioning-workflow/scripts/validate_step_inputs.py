#!/usr/bin/env python3

import argparse
import json
import sys


REQUIREMENTS = {
    "0": ["city", "parcel_name", "parcel_location", "study_objective", "current_date", "output_requirements"],
    "1": ["step0", "parcel_coordinates", "city_anchors", "town_anchors", "travel_modes"],
    "2": ["step1", "sector_standard", "poi_scope", "archetype_list"],
    "3": ["step2", "residential_pool", "employment_pool", "funnel_assumptions"],
    "4": ["step3", "payment_assumptions", "competitor_anchoring", "site_quality"],
    "5": ["step4", "land_conditions", "competitor_candidates"],
    "6": ["step5", "final_assumptions"],
    "7": ["step0", "step1", "step2", "step3", "step4", "step5", "step6"],
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate required inputs for a workflow step.")
    parser.add_argument("step", help="Step number: 0-7")
    parser.add_argument("json_file", help="Path to a JSON file containing available inputs")
    args = parser.parse_args()

    if args.step not in REQUIREMENTS:
        print(f"Unsupported step: {args.step}", file=sys.stderr)
        return 2

    with open(args.json_file, "r", encoding="utf-8") as file:
        payload = json.load(file)

    missing = [field for field in REQUIREMENTS[args.step] if field not in payload or payload[field] in (None, "", [], {})]

    result = {
        "step": args.step,
        "required": REQUIREMENTS[args.step],
        "missing": missing,
        "ready": not missing,
    }

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
