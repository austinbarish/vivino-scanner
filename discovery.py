"""Local food suggestions and transparent, filter-independent value estimates."""

import math
import re
from functools import lru_cache
from unicodedata import normalize

import pandas as pd

# One label can match several dishes. Keep authored suggestions separate from
# imported pairing notes, which may have come from a particular producer.
DISHES = {
    "Steak": (
        "steak|beef|ribeye|rib eye|filet|brisket|burger|sirloin|wagyu",
        "cabernet|malbec|syrah|shiraz|bordeaux|barolo|brunello|tempranillo|rioja",
    ),
    "Lamb": (
        "lamb|mutton",
        "syrah|shiraz|rioja|grenache|garnacha|bordeaux|cabernet|malbec|chianti",
    ),
    "Pork": (
        "pork|ham|bacon|sausage",
        "pinot noir|riesling|chenin|beaujolais|gamay|zinfandel",
    ),
    "Duck": ("duck|goose", "pinot noir|red burgundy|gamay|barbaresco|nebbiolo"),
    "Chicken": (
        "chicken|poultry|turkey",
        "chardonnay|chenin|pinot noir|gamay|white burgundy|viognier",
    ),
    "Salmon": (
        "salmon|tuna|trout|oily fish",
        "pinot noir|rose|chardonnay|gamay|chenin",
    ),
    "White Fish": (
        "white fish|lean fish|halibut|cod|sole|branzino|sea bass|seafood",
        "sancerre|chablis|sauvignon blanc|pinot grigio|vermentino|albarino|muscadet",
    ),
    "Shellfish": (
        "shellfish|lobster|shrimp|prawn|scallop|crab|oyster|mussel|clam|seafood",
        "champagne|chablis|albarino|muscadet|sancerre|chardonnay|vermentino|sparkling",
    ),
    "Sushi": (
        "sushi|sashimi|nigiri|maki",
        "riesling|champagne|gruner|sparkling|chablis|sauvignon blanc",
    ),
    "Tomato Pasta": (
        "pasta|tomato|pizza|bolognese|marinara|lasagna",
        "sangiovese|chianti|montepulciano|barbera|brunello|nero d.avola",
    ),
    "Mushrooms": (
        "mushroom|truffle|risotto",
        "pinot noir|burgundy|nebbiolo|barolo|barbaresco|chardonnay",
    ),
    "Spicy Food": (
        "spicy|thai|curry|chili|chilli|szechuan",
        "riesling|gewurztraminer|moscato|chenin|demi.sec",
    ),
    "Vegetables": (
        "vegetarian|vegetable|vegan|salad|asparagus",
        "sauvignon blanc|gruner|sancerre|vermentino|rose",
    ),
    "Cheese": (
        "cheese|brie|cheddar|goat cheese|camembert",
        "champagne|chenin|sauvignon blanc|port|sauternes|riesling",
    ),
    "Dessert": (
        "dessert|chocolate|cake|tiramisu",
        "port|sauternes|moscato|tokaji|madeira|vin santo|dessert",
    ),
}


def fold(text):
    return normalize("NFKD", text.casefold()).encode("ascii", "ignore").decode()


# Match whole names, including common alternative names on European lists.
GRAPES = {
    "Cabernet Sauvignon": ("cab sauv", "cab sauvignon", "cabernet sauv"),
    "Cabernet Franc": ("cab franc",),
    "Pinot Noir": ("pinot nero", "spatburgunder"),
    "Pinot Grigio": ("pinot gris", "grauburgunder"),
    "Pinot Blanc": ("pinot bianco", "weissburgunder"),
    "Syrah": ("shiraz",),
    "Grenache": ("garnacha", "cannonau"),
    "Tempranillo": ("tinto fino", "tinta del pais", "tinto de toro"),
    "Zinfandel": ("primitivo",),
    "Nebbiolo": ("chiavennasca", "spanna"),
    "Mourvèdre": ("monastrell", "mataro"),
    "Sauvignon Blanc": ("sauv blanc", "fume blanc"),
    "Albariño": ("alvarinho",),
    "Muscat": ("moscato", "moscatel"),
    "Carignan": ("carinena", "carignano"),
    "Gamay": ("gamay noir",),
    "Sangiovese": ("sangiovese grosso",),
    "Grüner Veltliner": ("gruner",),
    **dict.fromkeys(
        (
            "Chardonnay",
            "Merlot",
            "Malbec",
            "Barbera",
            "Dolcetto",
            "Riesling",
            "Chenin Blanc",
            "Viognier",
            "Petit Verdot",
            "Petite Sirah",
            "Carménère",
            "Gewürztraminer",
            "Sémillon",
            "Vermentino",
            "Garganega",
            "Cortese",
            "Arneis",
            "Fiano",
            "Falanghina",
            "Verdicchio",
            "Trebbiano",
            "Glera",
            "Nero d'Avola",
            "Nerello Mascalese",
            "Aglianico",
            "Corvina",
            "Mencía",
            "Touriga Nacional",
            "Tannat",
            "Pinotage",
            "Assyrtiko",
            "Xinomavro",
            "Roussanne",
            "Marsanne",
            "Melon de Bourgogne",
            "Verdejo",
            "Godello",
            "Torrontés",
            "Furmint",
            "Blaufränkisch",
            "Zweigelt",
            "Cinsault",
        ),
        (),
    ),
}


def words(value):
    return re.sub("[^a-z0-9]+", " ", fold(value)).strip()


GRAPE_NAMES = {
    words(name): grape
    for grape, aliases in GRAPES.items()
    for name in (grape, *aliases)
}
GRAPE_RE = re.compile(
    r"\b(?:" + "|".join(sorted(GRAPE_NAMES, key=len, reverse=True)) + r")\b"
)
# Use a small set of grape-specific appellations only when the grape is omitted.
APPELLATIONS = {
    "Nebbiolo": r"barolo|barbaresco",
    "Chardonnay": r"chablis|pouilly fuisse|saint veran",
    "Sangiovese": r"brunello di montalcino",
    "Chenin Blanc": r"vouvray",
    "Melon de Bourgogne": r"muscadet",
    "Gamay": r"morgon|fleurie",
    "Cortese": r"gavi",
}


@lru_cache(maxsize=20000)
def varieties(label, section="", origin=""):
    for field in (label, section, origin):
        matches = {GRAPE_NAMES[m[0]] for m in GRAPE_RE.finditer(words(field))}
        if matches:
            return tuple(sorted(matches))
    for field in (label, origin, section):
        text = words(field)
        if "barolo chinato" in text:
            return ()
        matches = [
            grape
            for grape, names in APPELLATIONS.items()
            if re.search(r"\b(?:" + names + r")\b", text)
        ]
        if matches:
            return tuple(matches) if len(matches) == 1 else ()
    return ()


def row_varieties(row):
    label = " ".join(
        str(getattr(row, key, ""))
        for key in (
            "name",
            "type",
            "grape",
            "grapes",
            "variety",
            "varietal",
            "main_type",
            "matched_wine",
        )
    )
    return varieties(
        label,
        str(getattr(row, "section", "")),
        f"{row.region} {row.wine_region} {getattr(row, 'origin_hint', '')}",
    )


def pattern(s):
    return re.compile(r"\b(?:" + s + r")s?\b")


RULES = {
    dish: (pattern(foods), pattern(wines)) for dish, (foods, wines) in DISHES.items()
}


@lru_cache(maxsize=12000)
def suggestions(label):
    text = fold(label)
    return ", ".join(dish for dish, (_, wine) in RULES.items() if wine.search(text))


def food_matches(df, query):
    text = fold(query.strip())
    notes = df.food_pairings.fillna("").map(fold)
    mask = notes.str.contains(text, regex=False)
    for dish, (food, _) in RULES.items():
        if food.search(text) or text == fold(dish):
            mask |= notes.str.contains(food) | df.suggestions.str.contains(
                dish, regex=False
            )
    return mask | df.suggestions.map(fold).str.contains(text, regex=False)


def value_score(row):
    """Normalize servings to an approximate 750 ml price. No credit for missing data."""
    if pd.isna(row.rating) or pd.isna(row.menu_price) or row.menu_price <= 0:
        return None
    factor = {
        "": 1,
        "bottle": 1,
        "750ml": 1,
        "750 ml": 1,
        "glass": 5,
        "half bottle": 2,
        "375ml": 2,
        "375 ml": 2,
        "magnum": 0.5,
        "1.5l": 0.5,
    }.get(row.size.casefold())
    if not factor:
        return None
    n = 0 if pd.isna(row.num_ratings) else row.num_ratings
    adjusted = (row.rating * (n + 10) + 3.7 * 40) / (n + 50)
    quality = max(0, min(1, (adjusted - 3.1) / 1.5))
    price = max(0, min(1, math.log2(400 / (factor * row.menu_price)) / 4))
    cost = price
    if factor == 1 and pd.notna(row.price_multiplier) and row.price_multiplier > 0:
        markup = max(0, min(1, (4 - row.price_multiplier) / 3))
        cost = (price + markup) / 2
    return round(60 * quality + 40 * cost)


def enrich_list(frame):
    frame = frame.copy()
    records = list(frame.itertuples())
    frame["value_score"] = pd.array(
        [value_score(row) for row in records], dtype="Int64"
    )
    frame["wine_type"] = [", ".join(row_varieties(r)) for r in records]
    frame["suggestions"] = [
        suggestions(
            " ".join(
                [
                    r.name,
                    r.main_type,
                    grape,
                    r.region,
                    r.matched_wine,
                    str(getattr(r, "section", "")),
                ]
            )
        )
        for r, grape in zip(records, frame.wine_type)
    ]
    return frame
