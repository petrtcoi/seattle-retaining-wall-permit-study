"""Download Seattle GIS features and compute address-point and buffer flags."""
import argparse
import csv
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from pyproj import Transformer
from shapely import make_valid, transform
from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from collect import get_json, public_value, utc_now

ROOT = Path(__file__).resolve().parent
GROUP = "https://www.arcgis.com/sharing/rest/content/items/24f879b022504fc082c7eb45cc5a7f70/data?f=json"
NEIGHBORHOODS = "https://services.arcgis.com/ZOyb2t4B0UYuYNYH/arcgis/rest/services/nma_nhoods_sub/FeatureServer/0"
LAYERS = {
    "steep-slope": "ECA - Steep Slope",
    "potential-slide": "ECA - Potential Slide Areas",
    "known-slide-areas": "ECA - Known Slide (Affected Property)",
}


def flatten(layers):
    for layer in layers:
        yield layer
        yield from flatten(layer.get("layers", []))


def fetch(directory, resume=False):
    checked = utc_now()
    available = {layer["title"]: layer["url"] for layer in flatten(get_json(GROUP)["layers"]) if layer.get("url")}
    urls = {key: available[title] for key, title in LAYERS.items()} | {"neighborhoods": NEIGHBORHOODS}
    directory.mkdir(parents=True, exist_ok=True)

    def save(item):
        key, url = item
        path = directory / f"{key}.geojson"
        count = get_json(f"{url}/query?where=1%3D1&returnCountOnly=true&f=json")["count"]
        if resume and path.exists():
            features = json.loads(path.read_text())["features"]
            if len(features) == count and len({feature["id"] for feature in features}) == count:
                print(f"{key}: {count} features (verified existing download)", flush=True)
                return
        features = []
        offset = 0
        while True:
            params = {
                "where": "1=1", "outFields": "*" if key == "neighborhoods" else "OBJECTID",
                "outSR": 4326, "returnGeometry": "true", "resultOffset": offset,
                "resultRecordCount": 2000, "f": "geojson",
            }
            response = get_json(f"{url}/query?{urlencode(params)}")
            page = response["features"]
            features.extend(page)
            if not page or (len(page) < 2000 and not response.get("properties", {}).get("exceededTransferLimit")):
                break
            offset += len(page)
        if len(features) != count or len({feature["id"] for feature in features}) != count:
            raise ValueError(f"{key}: expected {count} distinct features, received {len(features)}")
        (directory / f"{key}.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}))
        print(f"{key}: {count} features", flush=True)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(save, urls.items()))
    (directory / "source-manifest.json").write_text(json.dumps({"checkedAt": checked, "groupDataUrl": GROUP, "sources": urls}))


def enrich(directory):
    root_manifest = ROOT / "source-manifest.json"
    manifest = json.loads(root_manifest.read_text())
    rules = json.loads((ROOT / "scope-rules.json").read_text())
    layer_manifest = json.loads((directory / "source-manifest.json").read_text())
    dates = tuple(datetime.fromisoformat(value.replace("Z", "+00:00")).date()
                  for value in (manifest["collectionFinishedAt"], layer_manifest["checkedAt"]))
    if not 0 <= (dates[0] - dates[1]).days <= rules["eca_cache_max_age_days"]:
        raise ValueError(f"GIS download is outside the allowed interval: {dates}")

    private = ROOT / "private/source-full.json.gz"
    if hashlib.sha256(private.read_bytes()).hexdigest() != manifest["sha256"][private.name]:
        raise ValueError("Address-level snapshot hash mismatch")
    with gzip.open(private, "rt") as stream:
        rows = json.load(stream)

    csv_file = ROOT / "scope-reviewed.csv"
    with csv_file.open(newline="") as stream:
        candidates = {row["permitnum"] for row in csv.DictReader(stream)}

    project = Transformer.from_crs("EPSG:4326", rules["eca_crs"], always_xy=True).transform
    index = {}
    gis_sources = []
    for key in (*LAYERS, "neighborhoods"):
        file = directory / f"{key}.geojson"
        data = json.loads(file.read_text())
        pairs = [(feature["properties"].get("L_HOOD"), shape(feature["geometry"]))
                 for feature in data["features"] if feature["geometry"]]
        geometries = []
        for _, geom in pairs:
            # The source can contain self-intersections. Repair before projecting.
            geometries.append(transform(geom if geom.is_valid else make_valid(geom), project, interleaved=False))
        index[key] = STRtree(geometries), [name for name, _ in pairs]
        gis_sources.append({
            "key": key, "url": layer_manifest["sources"][key], "checkedAt": layer_manifest["checkedAt"],
            "features": len(data["features"]), "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
        })

    flags = rules["eca_buffer_metres"]
    fields = ["permitnum", "district", "eca_point", "eca_15m", "eca_30m", "eca_layers"]
    count, missing = 0, 0
    with (ROOT / "permit-geo.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        for row in rows:
            number = row["permitnum"]
            if number not in candidates:
                continue
            count += 1
            if not row.get("longitude") or not row.get("latitude"):
                writer.writerow([number, "", "", "", "", ""])
                missing += 1
                continue
            point = Point(project(float(row["longitude"]), float(row["latitude"])))
            neighborhood_index, names = index["neighborhoods"]
            districts = sorted({names[i] for i in neighborhood_index.query(point, predicate="covered_by") if names[i]})
            layers_at_point = [key for key in LAYERS if len(index[key][0].query(point, predicate="covered_by"))]
            near = [int(any(len(index[key][0].query(point, predicate="dwithin", distance=radius)) for key in LAYERS))
                    for radius in flags[1:]]
            writer.writerow([number, public_value(districts[0]) if districts else "", int(bool(layers_at_point)), *near, "|".join(layers_at_point)])
    if count != len(candidates):
        raise ValueError(f"Expected {len(candidates)} candidate numbers, wrote {count}")
    manifest["gis"] = {"groupUrl": layer_manifest["groupDataUrl"], "projection": rules["eca_crs"], "sources": gis_sources}
    root_manifest.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"{count} geographic flags, {missing} without source coordinates")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layers", type=Path, help="Directory for city GIS downloads, outside the public package")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--resume-download", action="store_true", help="reuse verified files from the current download")
    parser.add_argument("--fetch-only", action="store_true", help="download and verify layers before review is complete")
    args = parser.parse_args()
    if args.fetch or args.fetch_only:
        fetch(args.layers, args.resume_download)
    if not args.fetch_only:
        enrich(args.layers)
