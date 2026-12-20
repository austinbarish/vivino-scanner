"""Regional lookup and administrative polygons. Coordinates only control zoom."""

import csv
import json
import re
from functools import lru_cache
from pathlib import Path

import altair as alt
import pandas as pd

from discovery import fold

ASSETS = Path(__file__).parent / "assets"
LAND = {
    "France": "FRA",
    "Italy": "ITA",
    "Spain": "ESP",
    "United States": "USA",
    "Germany": "DEU",
    "Austria": "AUT",
    "Portugal": "PRT",
    "Argentina": "ARG",
    "Chile": "CHL",
    "Australia": "AUS",
    "New Zealand": "NZL",
    "South Africa": "ZAF",
    "Canada": "CAN",
    "Greece": "GRC",
    "Hungary": "HUN",
    "Switzerland": "CHE",
}


@lru_cache(maxsize=16)
def boundaries(country):
    return json.loads((ASSETS / "districts" / (LAND[country] + ".json")).read_text())


with (ASSETS / "regions.csv").open() as stream:
    CENTERS = list(csv.DictReader(stream))


def clean(text):
    return re.sub("[^a-z0-9]+", " ", fold(text)).strip()


ALIASES = {
    clean(label): (r["country"], r["region"])
    for r in CENTERS
    for label in [r["region"], *r["aliases"].split("|")]
    if label
}
PATTERN = re.compile(
    r"\b(?:" + "|".join(sorted(ALIASES, key=len, reverse=True)) + r")\b"
)
POINTS = {r["region"]: (float(r["lon"]), float(r["lat"])) for r in CENTERS}


@lru_cache(maxsize=20000)
def identify(country, region, vivino, name, hint, section):
    best = ""
    for field in (region, vivino, name, hint, section):
        text = clean(field)
        for match in PATTERN.finditer(text):
            place = match[0]
            found, label = ALIASES[place]
            if country and found != country:
                continue
            if (
                field == name
                and place
                in {
                    "asti",
                    "alba",
                    "toro",
                    "madeira",
                    "washington",
                    "madrid",
                    "salta",
                    "tufo",
                    "new york",
                }
                and place != text
                and place not in [clean(t) for t in re.split("[,()]", name)]
            ):
                continue
            # A narrower compatible place can refine a broad field, e.g.
            # California in the region column and Napa Valley on the label.
            if not best or set(AREAS[label]) < set(AREAS[best]):
                country, best = found, label
                if len(AREAS[best]) == 1:
                    return country, best
    return country, best


AREAS = {r["region"]: tuple(r["districts"].split("|")) for r in CENTERS}
# More specific appellations take precedence over broad administrative regions.
SUBREGIONS = {
    "Piedmont": {
        "Cuneo": "barolo|barbaresco|la morra|serralunga|monforte d alba",
        "Alessandria": "gavi",
    },
    "Tuscany": {
        "Siena": "brunello|montalcino|vino nobile di montepulciano",
        "Livorno": "bolgheri",
    },
    "Veneto": {"Verona": "valpolicella|amarone|soave|verona"},
    "Sicily": {"Catania": "etna", "Trapani": "marsala"},
    "Lombardy": {"Brescia": "franciacorta", "Sondrio": "valtellina"},
    "Campania": {"Avellino": "taurasi|avellino|greco di tufo"},
    "Trentino-Alto Adige": {"Bolzano": "alto adige|sudtirol", "Trento": "trentino"},
    "Burgundy": {
        "Côte-d'Or": "beaune|meursault|gevrey chambertin|vosne romanee|nuits saint georges|volnay|pommard|corton|chambolle musigny",
        "Saône-et-Loire": "pouilly fuisse|maconnais",
        "Yonne": "chablis",
    },
    "Rhône Valley": {
        "Vaucluse": "chateauneuf du pape|gigondas|vacqueyras",
        "Rhône": "cote rotie",
        "Drôme": "hermitage|crozes hermitage",
        "Ardèche": "cornas",
    },
    "Loire Valley": {
        "Cher": "sancerre",
        "Indre-et-Loire": "vouvray|chinon|bourgueil",
        "Nièvre": "pouilly fume",
        "Maine-et-Loire": "saumur",
    },
    "Provence": {"Var": "bandol"},
    "Rioja": {"Álava": "rioja alavesa", "La Rioja": "la rioja"},
    "Galicia": {"Orense": "valdeorras|ribeiro"},
    "Catalonia": {"Tarragona": "priorat|montsant"},
    "Willamette Valley": {"Yamhill, Oregon": "dundee hills"},
    "Columbia Valley": {"Benton, Washington": "red mountain"},
    "Central Coast": {"Monterey, California": "monterey|santa lucia highlands"},
}


@lru_cache(maxsize=15000)
def specific_district(area, details):
    if not area:
        return ""
    districts = AREAS[area]
    if len(districts) == 1:
        return districts[0]
    text = clean(details)
    matches = {
        d
        for d, pattern in SUBREGIONS.get(area, {}).items()
        if re.search(r"\b(?:" + pattern + r")\b", text)
    }
    if len(matches) == 1:
        return matches.pop()
    return ""


def locate(df):
    locations = [
        identify(
            r.country,
            r.region,
            r.wine_region,
            r.name,
            str(getattr(r, "origin_hint", "")),
            str(getattr(r, "section", "")),
        )
        for r in df.itertuples()
    ]
    df["country"] = [c for c, _ in locations]
    df["wine_area"] = [a for _, a in locations]
    df["district"] = [
        specific_district(
            r.wine_area,
            " ".join(
                [
                    r.name,
                    r.region,
                    r.wine_region,
                    str(getattr(r, "origin_hint", "")),
                    str(getattr(r, "section", "")),
                ]
            ),
        )
        for r in df.itertuples()
    ]
    return df


def region_map(
    df, country, selected="", center="", district_zoom="", fit_regions=False
):
    rows = df[(df.country == country) & df.wine_area.ne("")]
    groups = (
        rows.groupby("wine_area")
        .agg(
            entries=("name", "size"),
            price=("menu_price", "median"),
            score=("rating", "mean"),
            rated=("rating", "count"),
        )
        .reset_index()
        .sort_values("entries", ascending=False)
    )
    groups["average"] = groups.score.map(
        lambda n: "—" if pd.isna(n) else f"{n:.1f} / 5"
    )
    groups["median"] = groups.price.map(lambda n: "—" if pd.isna(n) else f"${n:,.2f}")
    # Keep the cached topology immutable across sessions. Attach aggregate
    # properties to a new geometry list; the large coordinate arrays are shared.
    topo = boundaries(country)
    geo = topo["objects"]["areas"]
    exact = rows[rows.district.ne("")].groupby("district")
    by_district = {
        k: (len(v), ", ".join(sorted(v.wine_area.unique())), v.menu_price.median())
        for k, v in exact
    }
    broad = {}
    for area in rows.loc[rows.district.eq(""), "wine_area"].unique():
        for district in AREAS[area]:
            broad.setdefault(district, []).append(area)
    features = []
    for feature in geo["geometries"]:
        district = feature["properties"]["district"]
        if fit_regions and district not in by_district and district not in broad:
            continue
        if district_zoom and district != district_zoom:
            continue
        n, labels, price = by_district.get(district, (0, "", None))
        props = {
            "district": district,
            "count": n,
            "labels": labels or "—",
            "price": f"${price:,.2f}" if pd.notna(price) else "—",
            "broader": ", ".join(sorted(broad.get(district, []))) or "—",
            "shade": "#d8adbc" if district in broad else "#e6ebef",
            "selected": district == selected if selected else False,
        }
        features.append({**feature, "properties": props})
    data = {**topo, "objects": {"areas": {**geo, "geometries": features}}}
    district_title = {
        "France": "Department",
        "United States": "County / State",
        "Italy": "Province",
        "Spain": "Province",
    }.get(country, "District")
    chart = (
        alt.Chart(alt.Data(name="boundaries"))
        .transform_calculate(place="datum.properties.district")
        .add_params(
            alt.selection_point(
                name="pickPlace", fields=["place"], toggle=False, clear=False
            )
        )
        .mark_geoshape(
            clip=True,
            cursor=alt.ExprRef(
                expr="datum.properties.count || datum.properties.broader != '—' ? 'pointer' : 'default'"
            ),
        )
        .encode(
            color=alt.condition(
                "datum.properties.count > 0",
                alt.Color(
                    "properties.count:Q",
                    legend=None,
                    scale=alt.Scale(
                        type="sqrt",
                        domain=[
                            0,
                            max(
                                1, max((v[0] for v in by_district.values()), default=0)
                            ),
                        ],
                        range=["#bd536d", "#67132f"],
                    ),
                ),
                alt.ColorValue(alt.ExprRef(expr="datum.properties.shade")),
            ),
            stroke=alt.condition(
                "datum.properties.selected", alt.value("#00584c"), alt.value("#ffffff")
            ),
            strokeWidth=alt.condition(
                "datum.properties.selected",
                alt.value(2.8),
                alt.value(0.25 if country == "United States" and not center else 0.8),
            ),
            tooltip=[
                alt.Tooltip("properties.district:N", title=district_title),
                alt.Tooltip("properties.count:Q", title="Located Entries"),
                alt.Tooltip("properties.labels:N", title="Wine Regions"),
                alt.Tooltip("properties.price:N", title="Median Price"),
                alt.Tooltip("properties.broader:N", title="Wider Regions"),
            ],
        )
    )
    projection = {"type": "mercator"}
    if center:
        projection.update(
            center=list(POINTS[center]), scale=alt.ExprRef(expr="min(width, height)*13")
        )
    # Avoid validating hundreds of thousands of prebuilt coordinates on each rerun.
    spec = (
        chart.project(**projection)
        .properties(height=360)
        .configure_view(stroke=None)
        .to_dict()
    )
    spec["data"] = {"values": data, "format": {"type": "topojson", "feature": "areas"}}
    return spec, groups
