"""Download the SDCI snapshot and write address-level and public copies."""
import csv
import gzip
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DATASET = "76t5-zqzr"
API = f"https://data.seattle.gov/resource/{DATASET}.json"
METADATA = f"https://data.seattle.gov/api/views/{DATASET}.json"
LIMIT = 50_000
AGENT = "SeattleSlopeAndWall-research/1"
DASHES = str.maketrans({0x2013: "-", 0x2014: "-"})


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def get_json(url):
    with urlopen(Request(url, headers={"User-Agent": AGENT}), timeout=120) as response:
        return json.load(response)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def public_description(description, rules, permitnum, source_address=""):
    if rules["redact_source_address"] and source_address:
        exact = r"\b" + r"\s+".join(re.escape(part) for part in source_address.split()) + r"\b"
        description = re.sub(exact, rules["address_replacement"], description, flags=re.I)
    for pattern in ("extended_address", "address"):
        description = re.sub(rules["patterns"][pattern], rules["address_replacement"], description, flags=re.I)
    description = re.sub(rules["patterns"]["parcel"], rules["parcel_replacement"], description, flags=re.I)
    if permitnum in rules["descriptions_with_personal_name"]:
        description = re.sub(rules["patterns"]["personal_residence_name"], "[name removed]", description, flags=re.I)
    return description


def public_value(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).translate(DASHES)


def write_public(public, rows, columns, rules):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=[key for key in columns if key not in rules["public_omit"]])
    writer.writeheader()
    removed = 0
    for row in rows:
        record = {key: public_value(row.get(key)) for key in writer.fieldnames}
        clean = public_description(record["description"], rules, row["permitnum"], row.get("originaladdress1", ""))
        removed += rules["address_replacement"] in clean
        record["description"] = clean
        writer.writerow(record)
    public.write_bytes(gzip.compress(output.getvalue().encode(), mtime=0))
    return removed


def main():
    rules = json.loads((ROOT / "scope-rules.json").read_text())
    started = utc_now()
    metadata = get_json(METADATA)
    columns = [column["fieldName"] for column in metadata["columns"]]
    threshold = rules["source_start"] + "T00:00:00"
    date_filter = f"(applieddate >= '{threshold}' OR issueddate >= '{threshold}')"
    word_filter = " OR ".join(f"upper(description) like '%{word}%'" for word in rules["source_keywords"])
    where = f"{date_filter} AND ({word_filter})"
    urls, rows, page_sizes = [], [], []
    while True:
        url = API + "?" + urlencode({"$where": where, "$limit": LIMIT, "$order": "permitnum", "$offset": len(rows)})
        urls.append(url)
        page = get_json(url)
        if not isinstance(page, list) or len(page) > LIMIT:
            raise ValueError(f"Invalid response for {url}")
        page_sizes.append(len(page))
        rows.extend(page)
        if len(page) < LIMIT:
            break
    updated = metadata["rowsUpdatedAt"]
    if get_json(METADATA)["rowsUpdatedAt"] != updated:
        raise ValueError("City data changed during the download. Collect again.")
    finished = utc_now()
    permit_numbers = [row["permitnum"] for row in rows]
    if permit_numbers != sorted(set(permit_numbers)):
        raise ValueError("Invalid pagination: permit numbers are not sorted and unique")
    unknown = {key for row in rows for key in row} - set(columns)
    if unknown:
        raise ValueError(f"Unknown source fields: {sorted(unknown)}")

    private = ROOT / "private/source-full.json.gz"
    private.parent.mkdir(exist_ok=True)
    private.write_bytes(gzip.compress(json.dumps(rows, ensure_ascii=False).encode(), mtime=0))
    public = ROOT / "source.csv.gz"
    removed = write_public(public, rows, columns, rules)

    manifest = {
        "dataset": DATASET, "metadataUrl": METADATA,
        "rowsUpdatedAt": datetime.fromtimestamp(updated, timezone.utc).isoformat().replace("+00:00", "Z"),
        "collectionStartedAt": started, "collectionFinishedAt": finished,
        "where": where, "queryUrls": urls, "pageSizes": page_sizes, "pageLimit": LIMIT,
        "rows": len(rows), "descriptionsWithAddressRemoved": removed,
        "sha256": {"source-full.json.gz": digest(private), "source.csv.gz": digest(public)},
    }
    (ROOT / "source-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"{len(rows)} records, terminal page {page_sizes[-1]} < {LIMIT}, city updated {manifest['rowsUpdatedAt']}")


if __name__ == "__main__":
    main()
