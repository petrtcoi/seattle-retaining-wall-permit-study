"""Draw the study's SVG and PNG charts using only the computed data profile."""
import json
import shutil
import subprocess
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT.parent.parent / "public/data/research/permit-study-2026-12"
INK, MUTED, PAPER = "#17231f", "#5f6b66", "#fbfaf6"
CITY, APPLICANT = "#007a5e", "#c9772b"
WEBSITE = "seattleslopeandwall.com/field-notes/seattle-retaining-wall-permit-times-and-costs/"


def label(x, y, value, size=24, *, ink=INK, anchor="start", weight=400):
    return (f'<text x="{x:g}" y="{y:g}" fill="{ink}" font-size="{size}" '
            f'text-anchor="{anchor}" font-weight="{weight}">{escape(str(value))}</text>')


def frame(profile, title, subtitle, description):
    width, height = (profile["study"]["display"][key] for key in ("chart_width", "chart_height"))
    version = profile["study"]["license_version"]
    updated = profile["study"]["rows_updated_at"][:10]
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'role="img" aria-labelledby="title desc" font-family="Helvetica,Arial,sans-serif">',
        f'<title id="title">{escape(title)}</title><desc id="desc">{escape(description)}</desc>',
        f'<rect width="{width}" height="{height}" fill="{PAPER}"/>',
        label(60, 83, title, 44, weight=700), label(60, 126, subtitle, 24, ink=MUTED),
        '<path d="M60 587H1140" stroke="#c8cec8"/>',
        label(60, 615, f"Source: Seattle Slope & Wall analysis of City of Seattle SDCI building permit records, updated {updated}. CC BY {version}.", 17, ink=MUTED),
        label(60, 641, WEBSITE, 17, ink=MUTED),
    ]


def grouped(profile):
    timing = profile["timing"]
    split = timing["eca_by_buffer"]["0m"]
    groups = [
        (["All permits"], timing["all"]),
        (["Outside mapped", "landslide-prone areas"], split["outside"]),
        (["Inside mapped", "landslide-prone areas"], split["inside"]),
    ]
    metrics = (("days_city", "City review time", CITY), ("days_applicant", "Applicant correction time", APPLICANT))
    maximum = max(data[metric]["median"] for _, data in groups for metric, _, _ in metrics)
    description = "; ".join(f"{' '.join(names)} (n={data['permits']}): " +
                            ", ".join(f"{label}: {data[key]['median']:g} median days" for key, label, _ in metrics)
                            for names, data in groups)
    parts = frame(profile, "City and applicant time", "Median calendar days during plan review", description)
    for x, (_, name, color) in zip((60, 340), metrics):
        parts.extend([f'<rect x="{x}" y="163" width="20" height="20" rx="4" fill="{color}"/>',
                      label(x + 30, 181, name, 22)])
    bar_x = 400
    parts.append(f'<path d="M{bar_x} 228V553" stroke="#c8cec8"/>')
    for index, (names, data) in enumerate(groups):
        top = 239 + index * 112
        for line_index, name in enumerate(names):
            parts.append(label(60, top + 15 + line_index * 26, name, 26, weight=700))
        parts.append(label(60, top + 21 + len(names) * 26, f"n = {data['permits']}", 21, ink=MUTED))
        for bar_index, (key, _, color) in enumerate(metrics):
            value = data[key]["median"]
            length = value / maximum * 595
            y = top + bar_index * 35
            parts.append(f'<rect x="{bar_x}" y="{y}" width="{length:g}" height="29" rx="4" fill="{color}"/>')
            parts.append(label(bar_x + length + 12, y + 22, f"{value:g} days", 23, weight=700))
    return parts


def cycles(profile):
    bands = profile["timing"]["by_review_cycles"]
    groups = [(name, stats["days_total"]) for name, stats in bands.items() if name != "Unknown"]
    maximum = max(data["median"] for _, data in groups)
    description = ", ".join(f"{name} cycles: {data['median']:g} median days (n={data['n']})" for name, data in groups)
    parts = frame(profile, "Permit time by review cycles", "Median calendar days from accepted application to issuance", description)
    baseline, height = 470, 282
    parts.append(f'<path d="M60 {baseline}H1140" stroke="#c8cec8"/>')
    for index, (name, data) in enumerate(groups):
        center = 160 + index * 220
        days = data["median"]
        bar = days / maximum * height
        parts.append(f'<rect x="{center - 53}" y="{baseline - bar:g}" width="106" height="{bar:g}" rx="4" fill="{CITY}"/>')
        parts.extend([label(center, baseline - bar - 13, f"{days:g} days", 24, anchor="middle", weight=700),
                      label(center, 509, name, 25, anchor="middle", weight=700),
                      label(center, 540, f"n = {data['n']}", 21, ink=MUTED, anchor="middle")])
    return parts


def areas(profile):
    timing, costs = profile["timing"]["by_area"], profile["cost"]["by_area"]
    named = sorted(((name, data["days_total"]) for name, data in timing.items() if name != "Other areas"),
                   key=lambda item: (-item[1]["median"], item[0]))
    groups = named + [("Other areas", timing["Other areas"]["days_total"])]
    maximum = max(data["median"] for _, data in groups)
    description = "; ".join(f"{name}: {data['median']:g} median days (n={data['n']}), median declared estimate "
                            f"${costs[name]['median']:,}" for name, data in groups)
    parts = frame(profile, "Permit time by Seattle area", "Median calendar days from accepted application to issuance", description)
    bar_x, step = 330, 44
    parts.append(f'<path d="M{bar_x} 160V{160 + step * len(groups) - 12}" stroke="#c8cec8"/>')
    for index, (name, data) in enumerate(groups):
        top = 166 + index * step
        days = data["median"]
        length = days / maximum * 600
        color = MUTED if name == "Other areas" else CITY
        parts.append(label(60, top + 23, name, 24, weight=700))
        parts.append(f'<rect x="{bar_x}" y="{top}" width="{length:g}" height="30" rx="4" fill="{color}"/>')
        parts.append(label(bar_x + length + 12, top + 23, f"{days:g} days", 23, weight=700))
        parts.append(label(bar_x + length + 30 + 13.5 * len(f"{days:g} days"), top + 23, f"n = {data['n']}", 20, ink=MUTED))
    return parts


def main():
    profile = json.loads((ROOT / "data-profile.json").read_text())
    output = PUBLIC if PUBLIC.parent.parent.parent.is_dir() else ROOT / "chart"
    output.mkdir(parents=True, exist_ok=True)
    converter = shutil.which("rsvg-convert") or "/opt/homebrew/bin/rsvg-convert"
    for name, render in (("time", grouped), ("cycles", cycles), ("area", areas)):
        stem = output / f"seattle-wall-permit-{name}-chart"
        svg, png = stem.with_suffix(".svg"), stem.with_suffix(".png")
        svg.write_text("\n".join([*render(profile), "</svg>", ""]))
        subprocess.run([converter, "--zoom", "2", "--output", str(png), str(svg)], check=True)
        if output == PUBLIC:
            (ROOT / "chart").mkdir(exist_ok=True)
            for file in (svg, png):
                shutil.copy2(file, ROOT / "chart" / file.name)
        print(f"{svg.name}, {png.name}")


if __name__ == "__main__":
    main()
