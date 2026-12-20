"""Build the study tables from the SHA-256-verified SDCI snapshot."""
import csv
import gzip
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from collect import digest, public_description, public_value

ROOT = Path(__file__).resolve().parent
PERMITS_HEADER = (
    "permitnum issued applied permit_class scope repair_or_new material_group days_total days_city days_applicant "
    "days_issue_tail review_cycles no_plan_review reviewed_under_other_record declared_cost_usd cost_included district eca_point eca_15m eca_30m "
    "status description_clean official_record_url other_property_type"
).split()
APPLICATIONS_HEADER = "permitnum applied outcome status age_days_at_snapshot district eca_point".split()
TIME_METRICS = "days_total days_city days_applicant days_issue_tail days_initial_review review_cycles".split()


def read_csv(name):
    with (ROOT / name).open(newline="") as stream:
        return {row["permitnum"]: row for row in csv.DictReader(stream)}


def write_csv(name, fields, rows):
    with (ROOT / name).open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows([row.get(key) for key in fields] for row in rows)


def load_source(manifest, rules):
    private = ROOT / "private/source-full.json.gz"
    public = ROOT / "source.csv.gz"
    for path in (public, private):
        if path == private and not path.exists():
            continue
        if digest(path) != manifest["sha256"][path.name]:
            raise ValueError(f"SHA-256 mismatch: {path.name}")
    if private.exists():
        with gzip.open(private, "rt", encoding="utf-8") as stream:
            rows = json.load(stream)
        clean = []
        for row in rows:
            record = {key: public_value(value) for key, value in row.items() if key not in rules["public_omit"]}
            record["description"] = public_description(record.get("description", ""), rules, row["permitnum"], row.get("originaladdress1", ""))
            clean.append(record)
    else:
        with gzip.open(public, "rt", encoding="utf-8", newline="") as stream:
            clean = list(csv.DictReader(stream))
    numbers = [row["permitnum"] for row in clean]
    if len(numbers) != manifest["rows"] or numbers != sorted(set(numbers)):
        raise ValueError("Snapshot row count, ordering or unique permit check failed")
    return clean


def in_window(value, window):
    return window[0] <= value[:10] < window[1]


def number(value):
    if not value:
        return None
    parsed = Decimal(value)
    return int(parsed) if parsed == int(parsed) else float(parsed)


def elapsed(start, finish):
    if not (start and finish):
        return None
    return (date.fromisoformat(finish[:10]) - date.fromisoformat(start[:10])).days


def scope_for(source, rules, matches):
    if (source.get("permittypedesc") in rules["building_permit_types"]
            or source.get("permittypemapped") in rules["building_mapped_types"] or matches["build"]):
        return "building-project"
    return "wall-plus-site" if matches["site"] else "wall-only"


def classify(source, rules, manifest, geo, overrides, reviewed):
    permit_rows, application_rows = [], []
    source_by_number = {row["permitnum"]: row for row in source}
    patterns = {key: re.compile(pattern, re.I) for key, pattern in rules["patterns"].items()}
    materials = [(key, re.compile(pattern, re.I)) for key, pattern in rules["materials_ordered"].items()]
    used = set()
    for record in source:
        permitnum = record["permitnum"]
        applied, issued = [record.get(key, "")[:10] for key in ("applieddate", "issueddate")]
        in_issue = in_window(issued, rules["windows"]["issued"])
        in_application = in_window(applied, rules["windows"]["applied"])
        description = record["description"]
        if not ((in_issue or in_application) and patterns["wall"].search(description)):
            continue
        used.add(permitnum)
        matches = {key: pattern.search(description) for key, pattern in patterns.items()}
        scope = scope_for(record, rules, matches)
        override = overrides.get(permitnum, {})
        final = override.get("final_scope", scope)
        audit = reviewed[permitnum]
        if (scope, final, str(int(in_issue)), str(int(in_application))) != (
            audit["rule_scope"], audit["final_scope"], audit["issue_window"], audit["application_window"]
        ) or override.get("rule_scope", scope) != scope:
            raise ValueError(f"Review mismatch: {permitnum}")
        if final not in rules["included_scopes"]:
            continue
        if matches["marine"] and not matches["marine_wall_exception"]:
            raise ValueError(f"Marine bulkhead without retaining-wall or rockery work: {permitnum}")

        location = geo[permitnum]
        geography = {key: number(location[key]) for key in ("eca_point", "eca_15m", "eca_30m")}
        district = location["district"]
        permit_class = record.get("permitclass", "")
        other = permit_class != rules["main_permit_class"]
        status = record.get("statuscurrent", "")
        if in_application and not other:
            outcome = "issued" if issued else "canceled-withdrawn" if status in rules["canceled_statuses"] else "open"
            application_rows.append({
                "permitnum": permitnum, "applied": applied, "outcome": outcome, "status": status,
                "age_days_at_snapshot": elapsed(applied, manifest["collectionFinishedAt"]) if outcome == "open" else None,
                "district": district, "eca_point": geography["eca_point"],
            })
        if not in_issue:
            continue
        cost = number(record.get("estprojectcost"))
        cost_reason = None
        if cost is None:
            cost_reason = "missing"
        elif cost < rules["minimum_cost_usd"]:
            cost_reason = "below minimum"
        elif override.get("cost_excluded") == "1":
            cost_reason = "manual exclusion"
        if not other and cost is not None and (cost < rules["minimum_cost_usd"] or cost > rules["manual_check_above_usd"]):
            if not audit["cost_review"]:
                raise ValueError(f"Missing cost review: {permitnum}")
        cycles = number(record.get("numberreviewcycles"))
        linked_review = cycles == rules["no_review_cycles"] and bool(matches["linked_review"])
        permit_rows.append({
            "permitnum": permitnum, "issued": issued, "applied": applied, "permit_class": permit_class, "scope": final,
            "repair_or_new": override.get("repair_override") or ("repair-or-replacement" if matches["repair"] else "new"),
            "material_group": override.get("material_override") or next((key for key, expr in materials if expr.search(description)), "unspecified"),
            "days_total": elapsed(applied, issued), "days_city": number(record.get("daysplanreviewcity")),
            "days_applicant": number(record.get("daysoutcorrections")), "days_issue_tail": elapsed(record.get("planreviewcompletedate"), issued),
            "days_initial_review": number(record.get("daysinitialplanreview")), "review_cycles": cycles,
            # Field inspection counts only without recorded plan review cycles and without a linked review,
            # so a late STFI revision on a reviewed permit stays out and the two groups never overlap.
            "no_plan_review": int(bool(matches["no_plan_review"]) and (cycles or 0) == rules["no_review_cycles"] and not linked_review),
            "reviewed_under_other_record": int(linked_review),
            "declared_cost_usd": cost, "cost_included": int(cost_reason is None), "cost_exclusion_reason": cost_reason,
            "district": district, **geography, "status": status, "description_clean": description,
            "official_record_url": json.loads(record["link"])["url"], "other_property_type": int(other),
        })
    if used != set(reviewed) or used != set(geo) or not set(overrides) <= used:
        raise ValueError("Candidate, review, override or geographic coverage does not reconcile")
    return permit_rows, application_rows, source_by_number


def summarize(values, minimum, cost=False):
    values = sorted(value for value in values if value is not None)
    n = len(values)
    result = {"n": n, "small_sample": n < minimum}
    if not n or (cost and n < minimum):
        return result
    result["median"] = values[math.ceil(0.5 * n) - 1] if cost else statistics.median(values)
    if n >= minimum:
        for quantile in ((25, 75, 90) if cost else (90,)):
            result[f"p{quantile}"] = values[math.ceil(quantile * n / 100) - 1]
    return result


def duration_stats(rows, rules):
    result = {"permits": len(rows)}
    for metric in TIME_METRICS:
        # A record issued before its accepted application date has no usable elapsed time; the row stays in the data.
        values = [row[metric] for row in rows if metric != "days_total" or row[metric] is None or row[metric] >= 0]
        result[metric] = summarize(values, rules["minimum_group_size"])
    corrections = [row["days_applicant"] for row in rows if row["days_applicant"] is not None]
    pairs = [(row["days_applicant"], row["days_city"]) for row in rows
             if row["days_applicant"] is not None and row["days_city"] is not None]
    applicant_sum = sum(a for a, _ in pairs)
    both_sum = sum(a + c for a, c in pairs)
    result["corrections"] = {
        "reported_n": len(corrections), "zero_n": corrections.count(0),
        "zero_share": corrections.count(0) / len(corrections) if corrections else None,
        "paired_n": len(pairs), "applicant_days_sum": applicant_sum, "combined_days_sum": both_sum,
        "applicant_share_of_review_days": applicant_sum / both_sum if both_sum else None,
        "permit_applicant_shares": summarize([a / (a + c) for a, c in pairs if a + c > 0], rules["minimum_group_size"]),
    }
    return result


def cost_stats(rows, rules):
    values = [row["declared_cost_usd"] for row in rows if row["cost_included"]]
    result = summarize(values, rules["minimum_group_size"], cost=True)
    if not result["small_sample"]:
        multiple = sum(value % rules["rounding_multiple_usd"] == 0 for value in values)
        exact = values.count(rules["rounding_exact_usd"])
        result.update({"multiple_n": multiple, "multiple_share": multiple / len(values),
                       "exact_n": exact, "exact_share": exact / len(values)})
    return result


def group_by(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return dict(sorted(groups.items()))


def linked_groups(rows, source, rules):
    indexed = {row["permitnum"]: row for row in rows}
    aliases = {key.split("-")[0]: key for key in indexed if key.endswith("-CN")}
    linked = {key: {key} for key in indexed}
    dates = ("applieddate", "planreviewcompletedate", "issueddate")
    spans = {key: tuple(source[key].get(field, "")[:10] for field in dates) for key in indexed}
    anchors = {}
    for key, row in indexed.items():
        if not all(spans[key]):
            continue
        description = row["description_clean"]
        cue = re.search(rules["patterns"]["linked_review"], description, re.I)
        references = re.findall(rules["patterns"]["permit_reference"], description[cue.start():], re.I) if cue else []
        references.append(source[key].get("parentpermitnum", ""))
        for target in references:
            if not target:
                continue
            target = aliases.get(target, target.upper() if "-" in target else target + "-CN")
            anchor = (target, spans[key])
            sibling = anchors.setdefault(anchor, key)
            union = linked[key] | linked[sibling]
            if target in spans and spans[key] == spans[target]:
                union |= linked[target]
            for member in union:
                linked[member] = union
    return [sorted(group) for key, group in linked.items() if len(group) > 1 and key == min(group)]


def cycle_band(cycles, bands):
    if cycles is None:
        return "Unknown"
    for low, high in bands:
        if high is None and cycles >= low:
            return f"{low}+"
        if high is not None and low <= cycles <= high:
            return str(low) if low == high else f"{low}-{high}"
    raise ValueError(f"Unexpected review-cycle value: {cycles}")


def calculate(permits, applications, source, geo, reviewed, overrides, rules, manifest):
    main = [row for row in permits if not row["other_property_type"]]
    others = [row for row in permits if row["other_property_type"]]
    minimum = rules["minimum_group_size"]
    by_year = group_by(main, lambda row: row["issued"][:4])
    by_scope = group_by(main, lambda row: row["scope"])
    district = group_by(main, lambda row: row["district"])
    large = {key for key, rows in district.items() if key and len(rows) >= minimum}
    by_district = group_by(main, lambda row: row["district"] if row["district"] in large else "Other areas")
    last = [row for row in main if in_window(row["issued"], rules["windows"]["last_24_months"])]
    eca = {}
    flags = {radius: flag for radius, flag in zip(rules["eca_buffer_metres"], ("eca_point", "eca_15m", "eca_30m"))}
    for radius, flag in flags.items():
        eca[f"{radius}m"] = {
            group: [row for row in main if row[flag] == value]
            for group, value in (("inside", 1), ("outside", 0), ("unknown", None))
        }
    timing_groups = {
        "by_issue_year": by_year, "by_scope": by_scope, "by_area": by_district,
        "by_review_cycles": group_by([row for row in main if not row["reviewed_under_other_record"]],
                                     lambda row: cycle_band(row["review_cycles"], rules["review_cycle_bands"])),
    }
    time = {
        "all": duration_stats(main, rules), "last_24_months": duration_stats(last, rules),
        "other_property_types": duration_stats(others, rules),
        "no_plan_review": duration_stats([row for row in main if row["no_plan_review"]], rules),
        "reviewed_under_other_record": duration_stats([row for row in main if row["reviewed_under_other_record"]], rules),
        **{key: {name: duration_stats(rows, rules) for name, rows in groups.items()} for key, groups in timing_groups.items()},
        "eca_by_buffer": {radius: {key: duration_stats(rows, rules) for key, rows in groups.items()} for radius, groups in eca.items()},
    }
    cost_groups = {
        "by_issue_year": by_year, "by_scope": by_scope, "by_area": by_district, "by_eca_point": eca["0m"],
        "by_repair_or_new": group_by(main, lambda row: row["repair_or_new"]),
        "by_material": group_by(main, lambda row: row["material_group"]),
    }
    costs = {
        "all": cost_stats(main, rules), "last_24_months": cost_stats(last, rules),
        **{key: {name: cost_stats(rows, rules) for name, rows in groups.items()} for key, groups in cost_groups.items()},
    }

    open_rows = [row for row in applications if row["outcome"] == "open"]
    app_stats = {
        "by_application_year": {},
        "open_statuses": dict(Counter(row["status"] for row in open_rows)),
        "open_age_days": summarize([row["age_days_at_snapshot"] for row in open_rows], minimum),
    }
    for key, rows in group_by(applications, lambda row: row["applied"][:4]).items():
        counts = Counter(row["outcome"] for row in rows)
        app_stats["by_application_year"][key] = {
            "n": len(rows), **{outcome: counts[outcome] for outcome in ("issued", "open", "canceled-withdrawn")},
            "issued_share": counts["issued"] / len(rows),
        }

    group_ids = linked_groups(main, source, rules)
    duplicates = {number for group in group_ids for number in group[1:]}
    collapsed = [row for row in main if row["permitnum"] not in duplicates]
    sensitivity = {"groups": group_ids, "permits_in_groups": sum(map(len, group_ids)),
                   "timing": duration_stats(collapsed, rules), "cost": cost_stats(collapsed, rules)}
    identity = ("days_total", "days_city", "days_applicant", "days_issue_tail")
    complete = [row for row in permits if all(row[key] is not None for key in identity)]
    violations = {}
    for row in complete:
        difference = row["days_total"] - sum(row[key] for key in identity[1:])
        if abs(difference) > rules["identity_tolerance_days"]:
            violations[row["permitnum"]] = difference
    transitions = Counter(f"{r['rule_scope']} -> {r['final_scope']}" for r in reviewed.values() if r["rule_scope"] != r["final_scope"])
    quality = {
        "source_rows": len(source), "reviewed_candidates": len(reviewed),
        "reviewed_issue_window": sum(int(r["issue_window"]) for r in reviewed.values()),
        "reviewed_application_window": sum(int(r["application_window"]) for r in reviewed.values()),
        "scope_changes": sum(transitions.values()), "scope_transitions": dict(transitions),
        "repair_changes": sum(bool(r["repair_override"]) for r in overrides.values()),
        "material_changes": sum(bool(r["material_override"]) for r in overrides.values()),
        "building_projects_issued": sum(r["final_scope"] == "building-project" and r["issue_window"] == "1" for r in reviewed.values()),
        "building_projects_applied": sum(r["final_scope"] == "building-project" and r["application_window"] == "1" for r in reviewed.values()),
        "descriptions_with_address_removed": sum(rules["address_replacement"] in row["description"] for row in source.values()),
        "missing_applied_date": sum(not row["applied"] for row in main),
        "missing_time_fields": {key: sum(row[key] is None for row in main) for key in TIME_METRICS},
        "missing_any_identity_field": len(permits) - len(complete),
        "identity_checked_n": len(complete), "identity_violations_days": violations,
        "negative_elapsed_days": {row["permitnum"]: row["days_total"] for row in permits
                                  if row["days_total"] is not None and row["days_total"] < 0},
        "all_days_total_including_negative": summarize([row["days_total"] for row in main], minimum),
        "cost_exclusions": dict(Counter(row["cost_exclusion_reason"] for row in main if row["cost_exclusion_reason"])),
        "cost_excluded_records": {row["permitnum"]: row["cost_exclusion_reason"] for row in main if row["cost_exclusion_reason"]},
        "cost_review_records": {key: row["cost_review"] for key, row in reviewed.items() if row["cost_review"]},
        "linked_groups": len(group_ids),
        "area_counts_before_pooling": {key or "Unknown": len(rows) for key, rows in district.items()},
    }
    return {"timing": time, "cost": costs, "applications": app_stats, "linked_permit_sensitivity": sensitivity, "quality": quality}


def main():
    rules = json.loads((ROOT / "scope-rules.json").read_text())
    manifest = json.loads((ROOT / "source-manifest.json").read_text())
    source = load_source(manifest, rules)
    geo, overrides, reviewed = [read_csv(name) for name in ("permit-geo.csv", "scope-overrides.csv", "scope-reviewed.csv")]
    permits, applications, source_index = classify(source, rules, manifest, geo, overrides, reviewed)
    profile = calculate(permits, applications, source_index, geo, reviewed, overrides, rules, manifest)
    profile["study"] = {
        "dataset": manifest["dataset"], "rows_updated_at": manifest["rowsUpdatedAt"],
        "collected_from": manifest["collectionStartedAt"], "collected_to": manifest["collectionFinishedAt"],
        "windows": rules["windows"], "minimum_group_size": rules["minimum_group_size"], "min_cost_usd": rules["minimum_cost_usd"],
        "eca_buffers_metres": rules["eca_buffer_metres"], "rounding_multiple_usd": rules["rounding_multiple_usd"],
        "rounding_exact_usd": rules["rounding_exact_usd"], "license_version": rules["license_version"],
        "portal": manifest.get("portal", {}), "external_sources": manifest.get("externalSources", []),
        "display": manifest.get("display", {}),
    }
    write_csv("seattle-wall-permits.csv", PERMITS_HEADER, permits)
    write_csv("seattle-wall-applications.csv", APPLICATIONS_HEADER, applications)
    (ROOT / "data-profile.json").write_text(json.dumps(profile, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"{profile['timing']['all']['permits']} main permits, {len(permits)} issued rows, {len(applications)} application rows")
    print(f"{len(profile['quality']['identity_violations_days'])} time identity violations")


if __name__ == "__main__":
    main()
