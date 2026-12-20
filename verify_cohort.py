"""Independently reproduce the public study from the snapshot in SQLite."""
import csv
import gzip
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
TIMES = ("days_total", "days_city", "days_applicant", "days_issue_tail", "days_initial_review", "review_cycles")
CSV_FIELDS = {
    "permits": ("permitnum issued applied permit_class scope repair_or_new material_group days_total days_city days_applicant "
                "days_issue_tail review_cycles no_plan_review reviewed_under_other_record declared_cost_usd cost_included district eca_point eca_15m eca_30m "
                "status description_clean official_record_url other_property_type").split(),
    "applications": "permitnum applied outcome status age_days_at_snapshot district eca_point".split(),
}


def check(expected, actual, label):
    if expected != actual:
        raise AssertionError(f"{label}: expected {str(expected)[:300]}, got {str(actual)[:300]}")
    print(f"OK {label}")


def checksums(manifest, rules):
    public = ROOT / "source.csv.gz"
    paths = (public, ROOT / "private/source-full.json.gz")
    for path in paths:
        if path.exists():
            check(manifest["sha256"][path.name], hashlib.sha256(path.read_bytes()).hexdigest(), f"SHA-256 {path.name}")
    with gzip.open(public, "rt", newline="") as stream:
        source = list(csv.DictReader(stream))
    check(manifest["rows"], len(source), "public snapshot row count")
    check(sorted({row["permitnum"] for row in source}), [row["permitnum"] for row in source], "snapshot order and unique IDs")
    if paths[1].exists():
        with gzip.open(paths[1], "rt") as stream:
            private = json.load(stream)
        check([row["permitnum"] for row in source], [row["permitnum"] for row in private], "private snapshot IDs and row count")
    else:
        print("OK public-only mode; address-level archive hash is recorded in manifest")
    check(manifest["rows"], sum(manifest["pageSizes"]), "manifest page row counts")
    check(True, manifest["pageSizes"][-1] < manifest["pageLimit"], "terminal page below limit")
    start = rules["source_start"] + "T00:00:00"
    expected_filter = f"(applieddate >= '{start}' OR issueddate >= '{start}') AND (" + " OR ".join(
        f"upper(description) like '%{keyword}%'" for keyword in rules["source_keywords"]
    ) + ")"
    check(expected_filter, manifest["where"], "snapshot filter and keyword list")
    check(len(manifest["pageSizes"]), len(manifest["queryUrls"]), "one URL per requested page")
    offset = 0
    for url, size in zip(manifest["queryUrls"], manifest["pageSizes"]):
        params = parse_qs(urlsplit(url).query)
        check([manifest["where"], str(manifest["pageLimit"]), "permitnum", str(offset)],
              [params[key][0] for key in ("$where", "$limit", "$order", "$offset")], "manifest query parameters")
        offset += size
    return source


def inspect_privacy(rules, source):
    forbidden = re.compile(r"(?:address|^lat(?:itude)?$|^lon(?:gitude)?$|^location\d*$|(?:^|original)zip|contractorcompanyname|^parcel|^owner)", re.I)
    privacy_patterns = [re.compile(rules["patterns"][key], re.I)
                        for key in ("address", "extended_address", "parcel", "personal_residence_name")]
    for name, rows in [
        ("source.csv.gz", source),
        *[(filename, list(csv.DictReader((ROOT / filename).open(newline="")))) for filename in (
            "seattle-wall-permits.csv", "seattle-wall-applications.csv", "permit-geo.csv", "eca-portal-check.csv",
        )],
    ]:
        leaks = [key for key in rows[0] if forbidden.search(key)] if rows else []
        check([], leaks, f"{name} restricted column check")
        descriptions = [(row["permitnum"], row.get("description_clean", row.get("description", ""))) for row in rows]
        check([], [key for key, text in descriptions if any(pattern.search(text) for pattern in privacy_patterns)],
              f"{name} address and personal text check")


def create_table(db, name, rows):
    columns = tuple(rows[0])
    db.execute(f'CREATE TABLE {name} ({", ".join(columns)})')
    db.executemany(f'INSERT INTO {name} VALUES ({", ".join("?" for _ in columns)})',
                   [tuple(row[key] for key in columns) for row in rows])


def load_database(db, source, rules, manifest):
    db.create_function("rx", 2, lambda pattern, text: int(bool(re.search(pattern, text or "", re.I))))
    create_table(db, "source", source)
    for name, filename in (("geo", "permit-geo.csv"), ("overrides", "scope-overrides.csv"), ("reviewed", "scope-reviewed.csv")):
        with (ROOT / filename).open(newline="") as stream:
            create_table(db, name, list(csv.DictReader(stream)))
    parameters = {**rules["patterns"], "study_class": rules["main_permit_class"], "zero": rules["no_review_cycles"],
                  "cutoff": manifest["collectionFinishedAt"][:10], "min_cost": rules["minimum_cost_usd"]}
    for label, (a, b) in rules["windows"].items():
        parameters[label + "_from"] = a
        parameters[label + "_to"] = b
    def list_sql(values, prefix):
        for i, value in enumerate(values):
            parameters[f"{prefix}{i}"] = value
        return ",".join(f":{prefix}{i}" for i in range(len(values)))

    direct_build = list_sql(rules["building_permit_types"], "type")
    mapped_build = list_sql(rules["building_mapped_types"], "mapped")
    included = list_sql(rules["included_scopes"], "scope")
    canceled = list_sql(rules["canceled_statuses"], "canceled")
    material_tests = []
    for i, (group, regex) in enumerate(rules["materials_ordered"].items()):
        parameters[f"material_rule{i}"] = regex
        parameters[f"material_name{i}"] = group
        material_tests.append(f"WHEN rx(:material_rule{i}, description) THEN :material_name{i}")
    db.execute(f"""
        CREATE TEMP TABLE screened AS
        WITH dated AS (
            SELECT *, substr(applieddate,1,10) AS applied, substr(issueddate,1,10) AS issued,
                   substr(planreviewcompletedate,1,10) AS review_end,
                   substr(applieddate,1,10) >= :applied_from AND substr(applieddate,1,10) < :applied_to AS in_application,
                   substr(issueddate,1,10) >= :issued_from AND substr(issueddate,1,10) < :issued_to AS in_issue
            FROM source
        )
        SELECT dated.*, CASE
            WHEN permittypedesc IN ({direct_build}) OR permittypemapped IN ({mapped_build}) OR rx(:build, description)
                THEN 'building-project'
            WHEN rx(:site, description) THEN 'wall-plus-site' ELSE 'wall-only' END AS rule_scope
        FROM dated WHERE (in_application OR in_issue) AND rx(:wall, description)
    """, parameters)
    db.execute(f"""
        CREATE TEMP TABLE classified AS
        SELECT s.*, coalesce(o.final_scope,s.rule_scope) AS scope, o.repair_override, o.material_override, o.cost_excluded,
            g.district, NULLIF(g.eca_point,'')+0 AS eca_point, NULLIF(g.eca_15m,'')+0 AS eca_15m, NULLIF(g.eca_30m,'')+0 AS eca_30m,
            permitclass<>:study_class AS other_property_type
        FROM screened s LEFT JOIN overrides o USING(permitnum) JOIN geo g USING(permitnum)
    """, parameters)
    check(0, db.execute("""
        SELECT count(*) FROM classified c LEFT JOIN reviewed r USING (permitnum)
        WHERE r.permitnum IS NULL OR c.rule_scope<>r.rule_scope OR c.scope<>r.final_scope
           OR c.in_issue<>CAST(r.issue_window AS INTEGER) OR c.in_application<>CAST(r.application_window AS INTEGER)
    """).fetchone()[0], "independent scope and reviewed candidate reconciliation")
    for name in ("classified", "reviewed", "geo"):
        check(db.execute("SELECT count(*) FROM screened").fetchone()[0], db.execute(f"SELECT count(*) FROM {name}").fetchone()[0], f"{name} candidate count")
    db.execute(f"""
        CREATE TEMP TABLE permits AS
        SELECT permitnum, issued, applied, permitclass AS permit_class, scope,
            coalesce(nullif(repair_override,''),CASE WHEN rx(:repair,description) THEN 'repair-or-replacement' ELSE 'new' END) AS repair_or_new,
            coalesce(nullif(material_override,''),CASE {' '.join(material_tests)} ELSE 'unspecified' END) AS material_group,
            CAST(julianday(issued)-julianday(applied) AS INTEGER) AS days_total,
            nullif(daysplanreviewcity,'')+0 AS days_city, nullif(daysoutcorrections,'')+0 AS days_applicant,
            CAST(julianday(issued)-julianday(review_end) AS INTEGER) AS days_issue_tail,
            nullif(numberreviewcycles,'')+0 AS review_cycles,
            rx(:no_plan_review,description) AND coalesce(nullif(numberreviewcycles,'')+0,0)=:zero
                AND NOT (coalesce(nullif(numberreviewcycles,'')+0=:zero,0) AND rx(:linked_review,description)) AS no_plan_review,
            coalesce(nullif(numberreviewcycles,'')+0=:zero,0) AND rx(:linked_review,description) AS reviewed_under_other_record,
            nullif(estprojectcost,'')+0 AS declared_cost_usd,
            CASE WHEN estprojectcost='' THEN 'missing' WHEN estprojectcost+0<:min_cost THEN 'below minimum'
                 WHEN cost_excluded='1' THEN 'manual exclusion' END AS cost_exclusion_reason,
            CASE WHEN estprojectcost='' OR estprojectcost+0<:min_cost OR cost_excluded='1' THEN 0 ELSE 1 END AS cost_included,
            district, eca_point, eca_15m, eca_30m, statuscurrent AS status, description AS description_clean,
            json_extract(link,'$.url') AS official_record_url, other_property_type,
            nullif(daysinitialplanreview,'')+0 AS days_initial_review,
            review_end, parentpermitnum
        FROM classified WHERE scope IN ({included}) AND in_issue
    """, parameters)
    db.execute(f"""
        CREATE TEMP TABLE applications AS
        WITH selected AS (
            SELECT *, CASE WHEN issued<>'' THEN 'issued' WHEN statuscurrent IN ({canceled}) THEN 'canceled-withdrawn'
                           ELSE 'open' END AS outcome
            FROM classified WHERE scope IN ({included}) AND in_application AND NOT other_property_type
        )
        SELECT permitnum, applied, outcome, statuscurrent AS status,
               CASE WHEN outcome='open' THEN CAST(julianday(:cutoff)-julianday(applied) AS INTEGER) END AS age_days_at_snapshot,
               district, eca_point
        FROM selected
    """, parameters)
    db.execute("CREATE TEMP VIEW main_permits AS SELECT * FROM permits WHERE NOT other_property_type")


def verify_csv(db, table, filename):
    with (ROOT / filename).open(newline="") as stream:
        rows = list(csv.reader(stream))
    columns, expected = rows[0], rows[1:]
    check(CSV_FIELDS[table], columns, f"{filename} header")
    sql = f'SELECT {", ".join(columns)} FROM {table} ORDER BY permitnum'
    actual = [["" if value is None else format(value, ".15g") if isinstance(value, float) else str(value) for value in row]
              for row in db.execute(sql)]
    check(len(expected), len(actual), f"{filename} row count")
    differences = [(exp[0], {key: (a, b) for key, a, b in zip(columns, exp, got) if a != b})
                   for exp, got in zip(expected, actual) if exp != got]
    check([], differences, f"{filename} every field of every row")


def distribution(db, relation, expr, minimum, cost=False):
    order = f"FROM {relation} WHERE ({expr}) IS NOT NULL ORDER BY {expr}"
    n = db.execute(f"SELECT count(*) FROM {relation} WHERE ({expr}) IS NOT NULL").fetchone()[0]
    result = {"n": n, "small_sample": n < minimum}
    if n == 0 or (cost and n < minimum):
        return result

    def at(position):
        value = db.execute(f"SELECT {expr} {order} LIMIT 1 OFFSET ?", (position - 1,)).fetchone()[0]
        return int(value) if value == int(value) else value

    lo = at((n + 1) // 2)
    result["median"] = lo if cost else (lo + at(n // 2 + 1)) / 2
    if n >= minimum:
        for q in ((25, 75, 90) if cost else (90,)):
            result[f"p{q}"] = at((n * q + 99) // 100)
    return result


def timing(db, relation, minimum):
    size, known, zero, pairs, applicant, both = db.execute(f"""
        SELECT count(*), count(days_applicant), count(CASE WHEN days_applicant=0 THEN 1 END),
               count(days_applicant+days_city), coalesce(sum(CASE WHEN days_city IS NOT NULL THEN days_applicant END),0),
               coalesce(sum(days_applicant+days_city),0) FROM {relation}
    """).fetchone()
    usable = {"days_total": "CASE WHEN days_total>=0 THEN days_total END"}
    return {"permits": size, **{key: distribution(db, relation, usable.get(key, key), minimum) for key in TIMES}, "corrections": {
        "reported_n": known, "zero_n": zero, "zero_share": zero / known if known else None,
        "paired_n": pairs, "applicant_days_sum": applicant, "combined_days_sum": both,
        "applicant_share_of_review_days": applicant / both if both else None,
        "permit_applicant_shares": distribution(db, relation,
            "CASE WHEN days_applicant+days_city>0 THEN CAST(days_applicant AS REAL)/(days_applicant+days_city) END", minimum),
    }}


def costs(db, relation, rules):
    expr = "CASE WHEN cost_included THEN declared_cost_usd END"
    result = distribution(db, relation, expr, rules["minimum_group_size"], cost=True)
    if not result["small_sample"]:
        multiple, exact = db.execute(f"""
            SELECT sum(CASE WHEN declared_cost_usd / ? = CAST(declared_cost_usd / ? AS INTEGER) THEN 1 ELSE 0 END),
                   sum(declared_cost_usd=?) FROM {relation} WHERE cost_included
        """, (float(rules["rounding_multiple_usd"]), float(rules["rounding_multiple_usd"]), rules["rounding_exact_usd"])).fetchone()
        result.update(multiple_n=multiple, exact_n=exact, multiple_share=multiple/result["n"], exact_share=exact/result["n"])
    return result


def by_group(db, source, expr, aggregate, keys=None):
    if keys is None:
        keys = [row[0] for row in db.execute(f"SELECT DISTINCT {expr} FROM {source} ORDER BY 1")]
    result = {}
    for key in keys:
        value = {"inside": 1, "outside": 0, "unknown": None}.get(key) if key in ("inside", "outside", "unknown") else key
        predicate = db.execute("SELECT quote(?)", (value,)).fetchone()[0]
        result[key] = aggregate(f"(SELECT * FROM {source} WHERE ({expr}) IS {predicate})")
    return result


def verify_tables(db, profile, rules):
    minimum = rules["minimum_group_size"]

    def t(relation):
        return timing(db, relation, minimum)

    def c(relation):
        return costs(db, relation, rules)

    start, end = rules["windows"]["last_24_months"]
    last = f"(SELECT * FROM main_permits WHERE issued>='{start}' AND issued<'{end}')"
    area = f"""CASE WHEN district<>'' AND district IN
        (SELECT district FROM main_permits GROUP BY district HAVING count(*)>={minimum})
        THEN district ELSE 'Other areas' END"""
    cases = []
    for low, high in rules["review_cycle_bands"]:
        if high is None:
            cases.append(f"WHEN review_cycles>={low} THEN '{low}+'")
        elif low == high:
            cases.append(f"WHEN review_cycles={low} THEN '{low}'")
        else:
            cases.append(f"WHEN review_cycles BETWEEN {low} AND {high} THEN '{low}-{high}'")
    cycle = "CASE " + " ".join(cases) + " ELSE 'Unknown' END"
    times = {
        "all": t("main_permits"), "last_24_months": t(last),
        "no_plan_review": t("(SELECT * FROM main_permits WHERE no_plan_review)"),
        "reviewed_under_other_record": t("(SELECT * FROM main_permits WHERE reviewed_under_other_record)"),
        "other_property_types": t("(SELECT * FROM permits WHERE other_property_type)"),
        "by_issue_year": by_group(db, "main_permits", "substr(issued,1,4)", t),
        "by_scope": by_group(db, "main_permits", "scope", t),
        "by_review_cycles": by_group(db, "(SELECT * FROM main_permits WHERE NOT reviewed_under_other_record)", cycle, t),
        "by_area": by_group(db, "main_permits", area, t),
        "eca_by_buffer": {f"{radius}m": by_group(db, "main_permits", field, t, ("inside", "outside", "unknown"))
                          for radius, field in zip(rules["eca_buffer_metres"], ("eca_point", "eca_15m", "eca_30m"))},
    }
    valuations = {
        "all": c("main_permits"), "last_24_months": c(last),
        "by_issue_year": by_group(db, "main_permits", "substr(issued,1,4)", c),
        "by_scope": by_group(db, "main_permits", "scope", c),
        "by_repair_or_new": by_group(db, "main_permits", "repair_or_new", c),
        "by_material": by_group(db, "main_permits", "material_group", c),
        "by_area": by_group(db, "main_permits", area, c),
        "by_eca_point": by_group(db, "main_permits", "eca_point", c, ("inside", "outside", "unknown")),
    }
    for section, independent in (("timing", times), ("cost", valuations)):
        check(set(profile[section]), set(independent), f"{section} profile keys")
        for group, value in independent.items():
            check(profile[section][group], value, f"{section}.{group}")

    by_year = {}
    for year, n, issued, open_n, canceled in db.execute("""
        SELECT substr(applied,1,4), count(*), sum(outcome='issued'),sum(outcome='open'),sum(outcome='canceled-withdrawn')
        FROM applications GROUP BY 1
    """):
        by_year[year] = {"n": n, "issued": issued, "open": open_n, "canceled-withdrawn": canceled, "issued_share": issued/n}
    open_status = dict(db.execute("SELECT status,count(*) FROM applications WHERE outcome='open' GROUP BY status"))
    open_dist = distribution(db, "(SELECT * FROM applications WHERE outcome='open')", "age_days_at_snapshot", minimum)
    check(profile["applications"], {"by_application_year": by_year, "open_statuses": open_status, "open_age_days": open_dist}, "application outcomes and age")


def verify_links(db, profile, rules):
    cue = re.compile(rules["patterns"]["linked_review"], re.I)
    references = re.compile(rules["patterns"]["permit_reference"], re.I)
    edges = []
    for number, description, parent in db.execute("SELECT permitnum, description_clean, parentpermitnum FROM main_permits"):
        match = cue.search(description)
        for raw in [parent, *(references.findall(description[match.start():]) if match else [])]:
            if raw:
                edges.append((number, raw.upper() if "-" in raw else raw + "-CN"))
    db.execute("CREATE TEMP TABLE links (permitnum, target)")
    db.executemany("INSERT INTO links VALUES (?,?)", edges)
    groups = list(db.execute("""
        WITH RECURSIVE valid(permitnum,target) AS (
            SELECT a.permitnum,b.permitnum FROM links l JOIN main_permits a ON a.permitnum=l.permitnum
            JOIN main_permits b ON a.applied=b.applied AND a.review_end=b.review_end AND a.issued=b.issued
            WHERE a.applied<>'' AND a.review_end<>'' AND a.permitnum<>b.permitnum
              AND (l.target=b.permitnum OR EXISTS (
                SELECT 1 FROM links sibling WHERE sibling.permitnum=b.permitnum AND sibling.target=l.target
              ))
        ), neighbors(a,b) AS (SELECT permitnum,target FROM valid UNION SELECT target,permitnum FROM valid),
        reach(root,node) AS (SELECT a,a FROM neighbors UNION SELECT root,b FROM reach JOIN neighbors ON a=node),
        representatives AS (SELECT node,min(root) AS representative FROM reach GROUP BY node)
        SELECT representative,node FROM representatives ORDER BY representative,node
    """))
    independent = {}
    for representative, member in groups:
        independent.setdefault(representative, []).append(member)
    check(profile["linked_permit_sensitivity"]["groups"], list(independent.values()), "linked permit groups")
    check(profile["linked_permit_sensitivity"]["permits_in_groups"], len(groups), "linked group membership count")
    db.execute("CREATE TEMP TABLE excluded (permitnum)")
    db.executemany("INSERT INTO excluded VALUES (?)", [(member,) for representative, member in groups if member != representative])
    collapsed = "(SELECT * FROM main_permits WHERE permitnum NOT IN (SELECT permitnum FROM excluded))"
    check(profile["linked_permit_sensitivity"]["timing"], timing(db, collapsed, rules["minimum_group_size"]), "linked sensitivity timing")
    check(profile["linked_permit_sensitivity"]["cost"], costs(db, collapsed, rules), "linked sensitivity cost")


def verify_quality(db, profile, rules):
    q = profile["quality"]

    def scalar(sql, values=()):
        return db.execute(sql, values).fetchone()[0]

    verify_n = scalar("SELECT count(days_total+days_city+days_applicant+days_issue_tail) FROM permits")
    diff = "days_total-days_city-days_applicant-days_issue_tail"
    violations = dict(db.execute(f"SELECT permitnum,{diff} FROM permits WHERE abs({diff})>?", (rules["identity_tolerance_days"],)))
    check(q["identity_violations_days"], violations, f"time identity exceptions within {rules['identity_tolerance_days']} day tolerance")
    for number, delta in sorted(violations.items()):
        print(f"  Source discrepancy {number}: total minus components = {delta} days")
    audit = {
        "source_rows": scalar("SELECT count(*) FROM source"),
        "reviewed_candidates": scalar("SELECT count(*) FROM reviewed"),
        "reviewed_issue_window": scalar("SELECT sum(in_issue) FROM classified"),
        "reviewed_application_window": scalar("SELECT sum(in_application) FROM classified"),
        "scope_changes": scalar("SELECT count(*) FROM classified WHERE rule_scope<>scope"),
        "scope_transitions": dict(db.execute("SELECT rule_scope || ' -> ' || scope,count(*) FROM classified WHERE rule_scope<>scope GROUP BY 1")),
        "repair_changes": scalar("SELECT count(*) FROM overrides WHERE repair_override<>''"),
        "material_changes": scalar("SELECT count(*) FROM overrides WHERE material_override<>''"),
        "building_projects_issued": scalar("SELECT count(*) FROM classified WHERE scope='building-project' AND in_issue"),
        "building_projects_applied": scalar("SELECT count(*) FROM classified WHERE scope='building-project' AND in_application"),
        "descriptions_with_address_removed": scalar("SELECT count(*) FROM source WHERE instr(description,?)>0", (rules["address_replacement"],)),
        "missing_applied_date": scalar("SELECT count(*) FROM main_permits WHERE applied=''"),
        "missing_time_fields": {key: scalar(f"SELECT count(*)-count({key}) FROM main_permits") for key in TIMES},
        "missing_any_identity_field": scalar("SELECT count(*) FROM permits") - verify_n,
        "identity_checked_n": verify_n, "identity_violations_days": violations,
        "negative_elapsed_days": dict(db.execute("SELECT permitnum,days_total FROM permits WHERE days_total<0")),
        "all_days_total_including_negative": distribution(db, "main_permits", "days_total", rules["minimum_group_size"]),
        "cost_exclusions": dict(db.execute("SELECT cost_exclusion_reason,count(*) FROM main_permits WHERE cost_exclusion_reason IS NOT NULL GROUP BY 1")),
        "cost_excluded_records": dict(db.execute("SELECT permitnum,cost_exclusion_reason FROM main_permits WHERE cost_exclusion_reason IS NOT NULL")),
        "cost_review_records": dict(db.execute("SELECT permitnum,cost_review FROM reviewed WHERE cost_review<>''")),
        "linked_groups": len(profile["linked_permit_sensitivity"]["groups"]),
        "area_counts_before_pooling": dict(db.execute("SELECT coalesce(nullif(district,''),'Unknown'),count(*) FROM main_permits GROUP BY 1")),
    }
    check(q, audit, "all quality counters")


def public_rebuild():
    with tempfile.TemporaryDirectory(prefix="seattle-public-check-") as tmp:
        destination = Path(tmp)
        for file in ROOT.iterdir():
            if file.is_file() and file.suffix not in (".png", ".svg"):
                shutil.copy2(file, destination / file.name)
        subprocess.run([sys.executable, "build_cohort.py"], cwd=destination, check=True, capture_output=True)
        for name in ("data-profile.json", "seattle-wall-permits.csv", "seattle-wall-applications.csv"):
            check(True, (ROOT / name).read_bytes() == (destination / name).read_bytes(), f"public-only rebuild byte equality {name}")


def main():
    rules = json.loads((ROOT / "scope-rules.json").read_text())
    manifest = json.loads((ROOT / "source-manifest.json").read_text())
    profile = json.loads((ROOT / "data-profile.json").read_text())
    source = checksums(manifest, rules)
    inspect_privacy(rules, source)
    with sqlite3.connect(":memory:") as db:
        load_database(db, source, rules, manifest)
        verify_csv(db, "permits", "seattle-wall-permits.csv")
        verify_csv(db, "applications", "seattle-wall-applications.csv")
        verify_tables(db, profile, rules)
        verify_links(db, profile, rules)
        verify_quality(db, profile, rules)
    public_rebuild()
    print("OK all snapshot, SQLite and public reproduction checks")


if __name__ == "__main__":
    main()
