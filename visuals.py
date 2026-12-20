"""Chart presentation and country-level menu origins. No remote map requests."""

import ast
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import altair as alt
import pandas as pd

WORLD = json.loads((Path(__file__).parent / "assets/countries-110m.json").read_text())
COUNTRIES = {
    g["properties"]["name"] for g in WORLD["objects"]["countries"]["geometries"]
}
REGIONS = {
    "France": "Bordeaux|Bourgogne|Burgundy|Champagne|Loire|Loire Valley|Alsace|Savoie|Jura|Languedoc|Auvergne|Roussillon|Rhône|Ardèche|Beaujolais-Villages|Beaujolais|Cahors|Chablis|Sancerre|Pomerol|Provence|Damery|Saint-Émilion|Southern France|Red Burgundy|White Burgundy|Côtes du Rhône|Châteauneuf-du-Pape|Margaux|Pauillac|Meursault|Médoc|Chinon|Vouvray|Côte de Nuits|Francia",
    "Italy": "Italia|Veneto|Lombardia|Lombardy|Piemonte|Piedmont|Abruzzo|Alto Adige|Friuli|Campania|Sicilia|Sicily|Umbria|Toscana|Tuscany|Marche|Puglia|Barolo|Barbaresco|Chianti|Chianti Classico|Brunello di Montalcino|Valpolicella|Sardegna|Sardinia|Liguria|Trentino|Lazio|Emilia-Romagna",
    "United States of America": "United States|US|USA|U.S.A.|California|West Sonoma Coast|Napa Valley|Napa|Sonoma|Sonoma Coast|Sonoma County|Willamette Valley|Oregon|Washington State|Walla Walla|Paso Robles|Russian River Valley|Santa Barbara|Santa Barbara County|Anderson Valley|Alexander Valley|Santa Cruz Mountains|Carneros|Oakville|Rutherford|Stags Leap District|Finger Lakes",
    "Germany": "Germania|Mosel|Rheingau|Pfalz|Rheinhessen|Nahe",
    "Spain": "España|Rioja|Ribera del Duero|Priorat|Rías Baixas|Catalunya|Bierzo",
    "Portugal": "Douro|Vinho Verde|Madeira|Dão|Alentejo",
    "Switzerland": "Valais|SUI",
    "New Zealand": "Marlborough|Central Otago|Hawke's Bay",
    "Australia": "Barossa Valley|Margaret River|Yarra Valley|McLaren Vale",
    "South Africa": "Stellenbosch|Swartland",
    "Austria": "Wachau|Kamptal|Burgenland|Kremstal",
    "Argentina": "Mendoza|Salta|Uco Valley",
    "Chile": "Maipo Valley|Colchagua Valley",
    "Canada": "Okanagan Valley|Niagara Peninsula",
    "Greece": "Santorini|Naoussa",
    "Hungary": "Tokaj",
}


def key(s):
    return (
        unicodedata.normalize("NFKD", s.casefold())
        .encode("ascii", "ignore")
        .decode()
        .strip()
    )


PLACES = {key(country): country for country in COUNTRIES}
PLACES.update(
    {
        key(region): country
        for country, regions in REGIONS.items()
        for region in regions.split("|")
    }
)


@lru_cache(maxsize=16384)
def origin(country, region, wine_region, section, name):
    # Only use explicit countries or recognized place names, never grape varieties.
    for value in (country, region, wine_region, name, section):
        for part in reversed(re.split(r"[,()|;/]", value)):
            match = PLACES.get(key(part))
            if match:
                return "United States" if match == "United States of America" else match
    return ""


def pairings(value):
    if value.startswith("[") and len(value) < 1000:
        try:
            items = ast.literal_eval(value)
            if isinstance(items, list) and all(isinstance(v, str) for v in items):
                return ", ".join(items)
        except (SyntaxError, ValueError):
            pass
    return value


def presentation(df):
    result = df.copy()
    result["size"] = df["size"].str.capitalize()
    result["country"] = [
        origin(
            r.country,
            r.region,
            r.wine_region,
            str(getattr(r, "section", "")) + "|" + str(getattr(r, "origin_hint", "")),
            r.name,
        )
        for r in df.itertuples()
    ]
    result["producer"] = df.producer.where(df.producer.ne(""), df.winery)
    result["region"] = df.region.where(df.region.ne(""), df.wine_region)
    result["food_pairings"] = df.food_pairings.map(pairings)
    return result


def pretty(n, fmt, suffix=""):
    return "—" if pd.isna(n) else format(n, fmt) + suffix


def comparison(data, field, axis, selected=None):
    data = data.copy()

    def join(*values):
        return " · ".join(v for v in values if v)

    def tip_values(row):
        rated = pd.notna(row.rating)
        count = f"{row.num_ratings:,.0f} ratings" if pd.notna(row.num_ratings) else ""
        retail = f"${row.vivino_price:,.2f}" if pd.notna(row.vivino_price) else ""
        return {
            "Wine": join(row.name, row.vintage),
            "Producer": row.producer,
            "Origin": ", ".join(
                dict.fromkeys(
                    x
                    for x in (row.region, getattr(row, "district", ""), row.country)
                    if x
                )
            ),
            "Style": join(row.main_type, row.size),
            "Menu Price": f"${row.menu_price:,.2f}",
            "Retail Price": join(
                retail,
                pretty(row.price_multiplier, ".2f", "× markup")
                if pd.notna(row.price_multiplier)
                else "",
            ),
            "Value Score": f"{row.value_score} / 100"
            if pd.notna(getattr(row, "value_score", None))
            else "",
            "Rating": join(f"{row.rating:.1f} / 5", count) if rated else "Unrated",
            "Rating Source": row.rating_source,
            "Food Pairings": row.food_pairings or getattr(row, "suggestions", ""),
        }

    details = pd.DataFrame([tip_values(r) for r in data.itertuples()], index=data.index)
    tips = []
    for title, values in details.items():
        if values.ne("").any():
            data[title] = values.where(values.ne(""), "—")
            tips.append(alt.Tooltip(title + ":N", title=title))
    data["entryId"] = data.index
    data["focused"] = data.index == selected
    focus = selected in data.index
    pick = alt.selection_point(
        name="pickWine", fields=["entryId"], toggle=False, clear=False
    )
    brush = alt.selection_interval(name="brush")
    colors = {
        "Red": "#982845",
        "White": "#b67c11",
        "Sparkling": "#127871",
        "Rosé": "#d56682",
        "Dessert": "#7058a4",
        "Orange": "#d65317",
        "Other": "#63738a",
    }
    styles = sorted(data.main_type.unique())
    return (
        alt.Chart(data)
        .mark_circle(cursor="pointer", strokeWidth=1.5)
        .encode(
            x=alt.X(
                "menu_price:Q",
                title="Menu Price",
                axis=alt.Axis(format="$,.0f", tickCount=6),
                scale=alt.Scale(zero=False),
            ),
            y=alt.Y(
                field + (":N" if field == "main_type" else ":Q"),
                title=axis,
                scale=alt.Scale(zero=False),
            ),
            color=alt.Color(
                "main_type:N",
                title=None,
                scale=alt.Scale(
                    domain=styles, range=[colors.get(s, "#63738a") for s in styles]
                ),
                legend=alt.Legend(orient="top"),
            ),
            size=alt.condition("datum.focused", alt.value(330), alt.value(106)),
            stroke=alt.condition(
                "datum.focused", alt.value("#101923"), alt.value("#ffffff")
            ),
            order=alt.Order("focused:Q", sort="ascending"),
            opacity=alt.when("datum.focused")
            .then(alt.value(1))
            .when(brush)
            .then(alt.value(0.33))
            .otherwise(alt.value(0.08))
            if focus
            else alt.condition(brush, alt.value(0.9), alt.value(0.14)),
            tooltip=tips,
        )
        .add_params(brush, pick)
        .properties(height=255)
        .configure_axis(
            domain=False,
            gridColor="#e6eaf0",
            tickSize=0,
            labelPadding=8,
            titlePadding=12,
            labelColor="#475666",
            titleColor="#253245",
        )
        .configure_view(stroke=None)
    )


def origin_map(df, selected_country="", zoom=""):
    def region_summary(values):
        names = values[values.ne("")].value_counts()
        more = f" +{len(names) - 3} more" if len(names) > 3 else ""
        return ", ".join(names.index[:3]) + more or "—"

    groups = (
        df[df.country.ne("")]
        .groupby("country")
        .agg(
            entries=("name", "size"),
            median=("menu_price", "median"),
            regions=("region", region_summary),
            avg=("rating", "mean"),
        )
        .reset_index()
    )
    groups["map_name"] = groups.country.replace(
        {"United States": "United States of America"}
    )
    groups["price"] = groups["median"].map(
        lambda n: "—" if pd.isna(n) else f"${n:,.2f}"
    )
    groups["score"] = groups.avg.map(lambda n: pretty(n, ".1f", " / 5"))
    topo = alt.InlineData(
        values=WORLD, format=alt.TopoDataFormat(type="topojson", feature="countries")
    )
    chart = (
        alt.Chart(topo)
        .mark_geoshape(cursor=alt.ExprRef(expr="datum.entries ? 'pointer' : 'default'"))
        .add_params(
            alt.selection_point(
                name="pickPlace", fields=["country"], toggle=False, clear=False
            )
        )
        .transform_filter("datum.properties.name != 'Antarctica'")
        .transform_lookup(
            lookup="properties.name",
            from_=alt.LookupData(
                groups, "map_name", ["entries", "country", "score", "price", "regions"]
            ),
        )
        .transform_calculate(
            volume="datum.entries || 0",
            location="datum.country || datum.properties.name",
            total="datum.entries || 0",
            cost="datum.price || '—'",
            rating="datum.score || '—'",
            places="datum.regions || '—'",
        )
        .encode(
            stroke=alt.condition(
                alt.datum.country == selected_country,
                alt.value("#152439"),
                alt.value("white"),
            ),
            strokeWidth=alt.condition(
                alt.datum.country == selected_country, alt.value(2), alt.value(0.6)
            ),
            color=alt.condition(
                "datum.entries > 0",
                alt.Color(
                    "volume:Q",
                    legend=None,
                    scale=alt.Scale(
                        domain=[0, max(1, int(groups.entries.max()))],
                        range=["#db9eaf", "#771738"],
                        type="sqrt",
                    ),
                ),
                alt.value("#e2e7eb"),
            ),
            tooltip=[
                alt.Tooltip("location:N", title="Country"),
                alt.Tooltip("total:Q", title="Menu Entries"),
                alt.Tooltip("places:N", title="Regions"),
                alt.Tooltip("cost:N", title="Median Price"),
                alt.Tooltip("rating:N", title="Average Rating"),
            ],
        )
        .project(type="equalEarth")
        .properties(height=320)
        .configure_view(stroke=None)
    )
    if zoom:
        chart = chart.transform_filter(alt.datum.country == zoom)
    return chart, groups.sort_values("entries", ascending=False)
