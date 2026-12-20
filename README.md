# Seattle retaining wall permits: review times and declared costs

Seattle Slope & Wall research desk. Published December 9, 2026.

Study page: https://seattleslopeandwall.com/field-notes/seattle-retaining-wall-permit-times-and-costs/

## Main result

For 320 retaining wall and related site-work permits for single-family homes and duplexes issued January 1, 2021 through November 30, 2026, the median from accepted application to issuance was 144 calendar days and P90 was 589 (319 usable durations). Median plan-review time was 69 days under city control (309 records) and 67.5 days with applicants for corrections (308 records). The median estimated project cost declared on an application was $25,000 across 315 eligible estimates. The middle half fell between $12,000 and $50,000.

## Sources

Seattle SDCI Building Permits, dataset `76t5-zqzr`. The city updated the source at 2026-12-09 02:19:28 UTC. The download ran from 2026-12-09 08:56:56 to 08:57:03 UTC and returned 2,797 records. The manifest records the filter, query URLs, SHA-256 digests and the GIS layers downloaded that day. Address-level source kept offline for privacy.

- [Seattle SDCI Building Permits](https://data.seattle.gov/Built-Environment/Building-Permits/76t5-zqzr/about_data)
- [Dataset metadata and field dictionary](https://data.seattle.gov/api/views/76t5-zqzr.json)

## Files

| File | Contents |
| --- | --- |
| `source.csv.gz` | Public copy of the saved city snapshot with address details removed. |
| `source-manifest.json` | Dataset, timestamps, queries, SHA-256 digests, GIS sources and Portal check coverage. |
| `scope-rules.json` | Date windows, classification patterns, privacy rules and thresholds. |
| `scope-reviewed.csv` | Final scope for every manually reviewed candidate and notes on the cost checks. |
| `scope-overrides.csv` | Changes to draft scope, repair or material codes, and the manual valuation exclusion. |
| `permit-geo.csv` | Large neighborhood area, address-point flag, buffer flags and matched ECA layers. |
| `eca-portal-check.csv` | Sampled records, map flag, the applicant's Portal answer on environmentally critical areas, status and UTC timestamp. |
| `seattle-wall-permits.csv` | 350 issued records, including 30 flagged as other property types. |
| `seattle-wall-applications.csv` | 376 accepted applications and their outcomes at the snapshot, including 68 open records. |
| `data-profile.json` | Counts, percentiles, application outcomes, sensitivity results and quality checks. |
| `collect.py`, `enrich_geo.py` | Source download and geographic processing. |
| `build_cohort.py`, `verify_cohort.py` | Cohort calculation and independent SQLite verification. |
| `make_chart.py`, `chart/` | Chart generator and three charts in SVG and PNG: city and applicant time, time by review cycles, time by large neighborhood area. On the site the chart files are alongside the other downloads, with embed code on the study page. |

## How to recompute

Run from this folder with Python 3.9 or newer. The build and verifier use the standard library.

```sh
python3 build_cohort.py
python3 verify_cohort.py
```

The build verifies the saved snapshot hash before reading the archive. The verifier independently reconstructs both CSVs and the profile tables using SQLite, then compares a clean public-only rebuild byte for byte. SQLite needs JSON functions and recursive common table expressions.

`enrich_geo.py` requires the address-level snapshot kept offline for privacy, Seattle GIS GeoJSON files, Shapely 2.2.0 and pyproj 3.7.2. The layer downloads can be stored outside the research folder with `python3 enrich_geo.py /path/to/gis --fetch`. The saved flags suffice to reproduce the study from public files. `python3 make_chart.py` rebuilds all three charts from the profile using `rsvg-convert` for the PNG outputs. Collecting current records with `python3 collect.py` starts a new snapshot and requires a fresh review and geographic pass.

## Method in brief

- **Unit and windows.** One permit number. Issue dates and accepted application dates each use the interval from January 1, 2021 through November 30, 2026. The recent issue window starts December 1, 2024. Application outcomes use status and issue dates at collection.
- **Scope.** We manually read all 555 candidates (438 in the issue window and 510 in the overlapping application window). We changed 88 scope assignments, 91 repair flags and 9 material codes. Building projects and mentions without wall work were removed. Headline results use SDCI's Single Family/Duplex class. Other property types have an explicit flag in the issued CSV.
- **Timing.** Calendar days start at accepted application. Timing counts reflect available fields. The city, applicant and post-review components are summarized independently. The P90 is the value at position `ceil(0.9 * n)`; groups with fewer than 20 observations have no P90. `reviewed_under_other_record` marks permits with zero recorded cycles whose description points to a linked review. `no_plan_review` marks permits described as subject to field inspection that have zero recorded cycles and are not in the linked group, so a late field-inspection revision on a reviewed permit stays out and the two groups never overlap. The cycle table leaves out the linked group, because zero cycles there do not mean no review. Its 0-1 band includes the field-inspection permits.
- **Related permits.** Five review groups contained 11 permits with the same accepted, review completion and issue dates and a common review reference. Keeping the lowest permit number in each group gives 314 permits (313 usable durations), a median of 142 days, P90 of 587 days and a cost median of $25,000.
- **Geography.** A flag marks a point covered by a steep-slope, potential-slide or known-slide affected property polygon. The sensitivity test repeats the spatial comparison within 15 and 30 metres in UTM zone 10N (EPSG:32610). The district field uses Seattle's `L_HOOD` layer.
- **Portal.** Automated requests to the Seattle Services Portal received a Cloudflare challenge on all 10 attempts. A second pass in a regular browser session read the applicant's answer to the Portal question on environmentally critical areas for 40 records. This is a spot check, not a probability sample. Flagged: 20 drawn with `random.Random(20261209).sample` from the 95 flagged issued or open records. Unflagged: the same generator drew 60 of 293 records, and the 20 lowest permit numbers among them were checked, so this group leans toward older records (19 of 20 applications accepted 2020-2022). One unflagged record did not load. The answer was yes for 17 of 20 flagged records and 9 of 19 unflagged records. The question covers every critical area category, including wetlands, liquefaction and flood-prone areas, so it does not measure how many parcels the address-point test misses. That would need parcel outlines tested against the same slope and landslide layers.
- **Cost.** The analysis uses `estprojectcost` in nominal dollars and nearest-rank P25, median, P75 and P90. Four entries under $1,000 and one valuation that primarily covered a parking lot and billboard removal were excluded. Two valuations over $500,000 remained after review. Of 315 eligible estimates, 225 were multiples of $5,000 and 26 were exactly $10,000. Small groups report counts without cost percentiles.
- **Source discrepancies.** Of 326 issued records with all timing components, 38 differed from the timing identity by more than one day. In 37 cases the recorded components fell short by two days. One linked record, 6917270-CN, lists issuance seven days before accepted application. It stays in the data and in counts, but its negative elapsed time is left out of the application-to-issuance statistics. Including it gives a median of 143 days and P90 of 587 (`quality.all_days_total_including_negative`). The profile lists all discrepancies, and the other results retain the city's recorded dates and durations.

### Scope changes

| Draft scope | Final scope | Records | Example |
| --- | --- | ---: | --- |
| Building project | Wall only | 14 | 7156532-CN, additions to the retaining wall itself |
| Building project | Wall plus site | 10 | 7071298-CN, exterior deck and rockery site work |
| Building project | No qualifying wall work | 2 | 7110555-CN, deck beside an existing wall |
| Wall only | Building project | 31 | 6800403-CN, house alterations and new retaining walls |
| Wall only | Wall plus site | 14 | 6706448-CN, wall and new parking |
| Wall only | No qualifying wall work | 4 | 7158680-CN, shoring with no permanent wall described |
| Wall plus site | Building project | 7 | 6914016-CN, roof, siding and porch work with retaining walls |
| Wall plus site | Wall only | 3 | 6890291-CN, terracing describes the old wall |
| Wall plus site | No qualifying wall work | 3 | 6970399-CN, ecology blocks used as temporary antenna anchors |

## Limits

The clock starts at accepted intake. Preparation, engineering studies and preliminary checks are outside the measured period. Timing distributions describe issued permits. Open and canceled applications are reported separately. Text matching can miss differently described work. Wall work attached to larger building projects is excluded. Values are rounded estimates declared on applications and lack reliable dimensions for unit-cost comparisons. The map measures address points and is sensitive to the buffer chosen. City records change after the snapshot.

## License and citation

The compilation, derived fields, scripts and charts are licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The underlying Seattle SDCI records follow the [Seattle Open Data terms of use](https://data.seattle.gov/stories/s/Terms-of-Use/6ukr-wvup/).

Seattle Slope & Wall. Seattle retaining wall permits: review times and declared costs. Published December 9, 2026. City of Seattle open data updated December 9, 2026. https://seattleslopeandwall.com/field-notes/seattle-retaining-wall-permit-times-and-costs/
