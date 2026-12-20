import logging
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from threading import Thread

import pandas as pd
import requests
import streamlit as st
from PIL import Image

from catalog import BundleError, bootstrap, checkpoint, counts
from discovery import enrich_list, food_matches
from menusource import RateLimited, download, extract, parse, smart_parse, wine_table
from regional import AREAS, LAND, locate, region_map
from visuals import comparison, origin_map, presentation
from wines import enrich, local_matches, normalize, with_catalog

st.set_page_config(
    page_title="Wine Scanner", page_icon=":material/wine_bar:", layout="wide"
)
state = st.session_state
state.setdefault("page", "Menu")
st.html(Path(__file__).with_name("style.css"))
steps = "".join(
    f'<span class="{"active" if state.page == page else ""}"><b>0{i}</b>{label}</span>'
    for i, (page, label) in enumerate(
        [("Menu", "Import"), ("Review", "Review"), ("Explore", "Compare")], 1
    )
)
st.markdown(
    f"""
<div class="mast">
<div class="wordmark">
<svg width="34" height="34" viewBox="0 0 36 36" aria-hidden="true">
<rect width="36" height="36" fill="#922444" rx="3"/>
<path d="M9 6h18l-1 8a8 8 0 0 1-16 0zM18 21v8m-6 0h12" stroke="white" fill="none" stroke-width="1.8"/>
<path d="M10 13q4-2 8 0t8 0a8 8 0 0 1-16 0" fill="white"/>
</svg>Wine Scanner</div><div class="steps">{steps}</div></div>
""",
    unsafe_allow_html=True,
)


def go(page):
    state.page = page
    st.rerun()


def read_menu():
    st.html("""<div class="intro"><h1>Import a Wine List</h1>
    <p>Compare menu prices, retail prices and Vivino ratings for the wines on your list.</p></div>""")
    primary, examples = st.columns([2.05, 1], gap="large")
    with primary:
        mode = st.segmented_control(
            "Menu source",
            ["Upload", "Menu link", "Paste text", "Camera"],
            default="Upload",
            label_visibility="collapsed",
        )
        file = None
        url = ""
        pasted = ""
        if mode == "Menu link":
            url = st.text_input(
                "Public HTTPS link", placeholder="https://restaurant.com/wines.pdf"
            )
            st.caption(
                "Direct PDF, image or static web page. For interactive sites, upload a screenshot."
            )
        elif mode == "Paste text":
            pasted = st.text_area(
                "Paste wine list", placeholder="Red wines\nMerlot 2020 $64", height=180
            )
        elif mode == "Camera":
            file = st.camera_input("Photograph the menu")
        else:
            file = st.file_uploader(
                "PDF (up to 200 pages), photo or saved CSV · up to 16 MB",
                type=["pdf", "jpg", "jpeg", "png", "webp", "csv"],
                max_upload_size=16,
            )
        force_ocr = False
        if mode == "Menu link" or (file and file.name.lower().endswith(".pdf")):
            force_ocr = st.checkbox(
                "Read PDF pages as pictures",
                help="Use this for missing wines or scrambled text. Scans and photos are recognized automatically. Processing every page takes longer.",
            )
        keys = {}
        for provider, variable in [
            ("Gemini", "GOOGLE_API_KEY"),
            ("OpenAI", "OPENAI_API_KEY"),
        ]:
            key = os.getenv(variable)
            if not key and (
                Path(".streamlit/secrets.toml").exists()
                or Path.home().joinpath(".streamlit/secrets.toml").exists()
            ):
                key = st.secrets.get(variable)
            if key:
                keys[provider] = key
        provider = "Local"
        if keys and not (file and file.name.lower().endswith(".csv")):
            provider = st.radio("Extraction Method", ["Local", *keys], horizontal=True)
            if provider != "Local":
                st.caption(
                    f"Menu text will be sent to {provider}. API charges may apply. PDFs over 10 pages are read locally."
                )
        if st.button(
            "Read Menu  →",
            type="primary",
            disabled=not (file or url.strip() or pasted.strip()),
            width="stretch",
        ):
            state.pop("fallback", None)
            state.pop("scan_text", None)
            scanned = []

            def show_scan(i, n):
                scanned.append(i)
                progress.progress(i / n, text=f"Reading scanned page {i} of {n}…")

            try:
                with st.spinner("Reading the menu…"):
                    if file and file.name.lower().endswith(".csv"):
                        rows = pd.read_csv(file)
                    else:
                        structured = []
                        if pasted:
                            text = pasted
                        else:
                            data, html = (
                                download(url) if url else (file.getvalue(), False)
                            )
                            structured = wine_table(data) if html else []
                            progress = st.empty()
                            try:
                                text = (
                                    extract(
                                        data,
                                        html,
                                        on_ocr=show_scan,
                                        force_ocr=force_ocr,
                                    )
                                    if not structured
                                    else ""
                                )
                            finally:
                                progress.empty()
                            if scanned or (not html and not data.startswith(b"%PDF")):
                                state.scan_text = text
                        if not structured and not text.strip():
                            raise ValueError(
                                "No menu text found. Try Paste text or upload a screenshot."
                            )
                        if structured:
                            rows = structured
                            if provider != "Local":
                                state.fallback = "Read the structured wine table directly to preserve all sections. No AI request was needed."
                        elif "\f" in text and (
                            provider == "Local" or text.count("\f") >= 10
                        ):
                            rows = parse(text)
                            total = text.count("\f") + 1
                            found = len({r["page"] for r in rows})
                            state.fallback = f"Read all {total} PDF pages locally. Found entries on {found} {'page' if found == 1 else 'pages'}. Page numbers follow the PDF viewer."
                            if provider != "Local":
                                state.fallback += " Long PDFs use local extraction to avoid truncation. No AI request was sent."
                        elif provider != "Local":
                            try:
                                rows = smart_parse(text, keys[provider], provider)
                            except (
                                requests.RequestException,
                                ValueError,
                                KeyError,
                                IndexError,
                                TypeError,
                            ) as exc:
                                response = getattr(exc, "response", None)
                                if (
                                    response is not None
                                    and b"API_KEY_INVALID" in response.content
                                ):
                                    reason = "Google rejected GOOGLE_API_KEY. Update it in environment settings."
                                elif response is not None:
                                    reason = f"{provider} returned HTTP {response.status_code}."
                                else:
                                    reason = f"{provider} could not process this menu."
                                state.fallback = (
                                    reason + " Used local extraction instead."
                                )
                                rows = parse(text)
                        else:
                            rows = parse(text)
                    state.menu = normalize(rows)
                    if state.menu.empty:
                        raise ValueError("No named wines found.")
            except ValueError as exc:
                if "fallback" in state:
                    st.warning(state.pop("fallback"))
                st.error(str(exc))
                if state.get("scan_text"):
                    with st.expander("View extracted text"):
                        st.code(state.scan_text, language=None, wrap_lines=True)
            except FileNotFoundError as exc:
                tool = Path(exc.filename or "").name
                if tool in {"pdftotext", "pdftoppm", "tesseract"}:
                    st.error(
                        f"The server is missing {tool}. Paste menu text while PDF and photo support is restored."
                    )
                else:
                    st.error("The menu file is unavailable. Please select it again.")
            except subprocess.TimeoutExpired:
                st.error("Reading the document timed out. Try a smaller page range.")
            except subprocess.CalledProcessError:
                st.error(
                    "Document extraction failed. Check that the PDF opens without a password or upload a screenshot."
                )
            except Image.DecompressionBombError:
                st.error("Image too large. Resize the photo to under 32 megapixels.")
            except (OSError, requests.RequestException) as exc:
                if url:
                    st.error(
                        f"Could not open the linked menu ({type(exc).__name__}). Try downloading it and using Upload."
                    )
                else:
                    st.error(
                        f"Could not open the file ({type(exc).__name__}). Check the file format and try again."
                    )
            except (KeyError, IndexError, TypeError) as exc:
                logging.getLogger(__name__).exception("Menu reader failed")
                st.error(
                    f"The menu reader encountered an internal error ({type(exc).__name__}). Please report this error with the menu source."
                )
            else:
                go("Review")
    samples = examples.container(key="samples")
    with samples:
        st.subheader("Example Menus")
        st.caption("Explore a saved list or load the current menu from Left Bank Vail.")
    for label in ["Elvis", "Barolo"]:
        if samples.button(label, width="stretch"):
            state.menu = normalize(pd.read_csv(f"examples/{label.lower()}.csv"))
            go("Review")

    if samples.button("Left Bank Vail", width="stretch"):
        try:
            with st.spinner("Reading Left Bank’s wine list…"):
                data, _ = download("https://www.leftbankvail.com/wine-list-2023/")
                state.menu = normalize(wine_table(data))
        except (ValueError, OSError) as exc:
            st.error(str(exc))
        else:
            go("Review")


def quick_filters(df, prefix):
    food_box, grape_box, price_box = st.columns([1.2, 1.2, 0.8])
    food = food_box.text_input(
        "Pair With",
        placeholder="Steak, sushi, pasta…",
        key=prefix + "dish",
        help="Search pairing notes and local suggestions by grape, label and style.",
    )
    grapes = df.wine_type.str.split(", ")
    options = sorted(set(grapes.explode().dropna()) - {""})
    selected = grape_box.multiselect(
        "Wine Type",
        options,
        key=prefix + "Grapes",
        placeholder="All grape varieties" if options else "No grapes identified",
        disabled=not options,
        help="Matches grape names, common synonyms and selected appellations. Blends match any selected grape.",
    )
    budget = price_box.number_input(
        "Max Price ($)", min_value=0.0, value=None, placeholder="Any", key=prefix + "b"
    )
    sections = list(df.section.dropna().unique()) if "section" in df else []
    sizes = sorted(set(df["size"]) - {""})
    countries = sorted(set(df.country) - {""})
    fields = []
    if len(sections) > 1:
        fields.append(("section", "Menu Section", sections, "All sections", "section"))
    if len(sizes) > 1 or (sizes and df["size"].eq("").any()):
        fields.append(("size", "Serving Size", sizes, "All sizes", "size"))
    if countries:
        fields.append(("country", "Country", countries, "All countries", "Country"))
    mask = pd.Series(True, index=df.index)
    if food.strip():
        mask &= food_matches(df, food)
    if selected:
        mask &= ~grapes.map(set(selected).isdisjoint)
    if budget is not None:
        mask &= df.menu_price <= budget
    chosen_countries = []
    if fields:
        for box, (field, label, values, hint, suffix) in zip(
            st.columns(len(fields)), fields
        ):
            choices = box.multiselect(
                label, values, placeholder=hint, key=prefix + suffix
            )
            if field == "country":
                chosen_countries = choices
            elif choices:
                mask &= df[field].isin(choices)
    return df[mask], chosen_countries


def advanced_filters(df, prefix, all_styles):
    a, b = st.columns(2)
    query = a.text_input(
        "Find a Wine", placeholder="Name, producer, region…", key=prefix + "q"
    )
    exclude_dessert = prefix == "pre" and "Dessert" in all_styles
    styles = b.multiselect(
        "Style",
        all_styles,
        default=[s for s in all_styles if s != "Dessert"] if exclude_dessert else [],
        key=prefix + "s",
        placeholder="Choose styles" if exclude_dessert else "All styles",
    )
    if (
        "page" in df
        and pd.api.types.is_numeric_dtype(df.page)
        and df.page.nunique() > 1
    ):
        first, last = int(df.page.min()), int(df.page.max())
        low, high = st.slider(
            "PDF Pages", first, last, (first, last), key=prefix + "pages"
        )
        df = df[df.page.between(low, high)]
    if query.strip() and not df.empty:
        haystack = df[["name", "producer", "region", "vintage", "food_pairings"]].agg(
            " ".join, axis=1
        )
        df = df[haystack.str.contains(query.strip(), case=False, regex=False)]
    if styles or exclude_dessert:
        df = df[df.main_type.isin(styles)]
    return df


def phone():
    agent = st.context.headers.get("User-Agent", "").lower()
    return any(token in agent for token in ("iphone", "android", "mobile"))


columns = {
    "name": st.column_config.TextColumn(
        "Wine", width=155 if phone() else 230, pinned=True
    ),
    "section": "Section",
    "bin": "Bin",
    "page": st.column_config.NumberColumn("PDF Page", disabled=True),
    "size": "Size",
    "matched_wine": "Vivino Match",
    "rating_source": "Rating Source",
    "producer": "Producer",
    "vintage": "Vintage",
    "region": "Region",
    "country": "Country",
    "wine_area": "Wine Region",
    "district": "District / County",
    "suggestions": "Suggested Pairings",
    "value_score": st.column_config.NumberColumn(
        "Value",
        format="%d / 100",
        help="Estimated from rating, review count, menu price and available retail comparisons.",
    ),
    "main_type": "Style",
    "wine_type": "Wine Type",
    "menu_price": st.column_config.NumberColumn(
        "Menu Price", format="$%.2f", min_value=0.0
    ),
    "vivino_price": st.column_config.NumberColumn(
        "Retail Price",
        help="Reported retail price in USD. Availability varies.",
        format="$%.2f",
    ),
    "price_multiplier": st.column_config.NumberColumn(
        "Menu / Retail",
        help="Menu price divided by retail price. A 2× bottle costs twice its retail price.",
        format="%.2f×",
    ),
    "rating": st.column_config.NumberColumn("Rating", format="%.1f ★"),
    "num_ratings": st.column_config.NumberColumn(
        "Ratings",
        format="localized",
        help="Number of ratings behind the displayed score.",
    ),
    "food_pairings": "Food Pairings",
    "link": st.column_config.LinkColumn("Vivino", display_text="View ↗"),
}


@st.cache_resource(show_spinner="Preparing wine catalog…", ttl=21600)
def prepare_catalog():
    def setting(name):
        if os.getenv(name):
            return os.environ[name]
        try:
            return st.secrets.get(name, "")
        except FileNotFoundError:
            return ""

    return bootstrap(
        setting("WINE_CATALOG_URL"),
        setting("WINE_CATALOG_TOKEN"),
        key=setting("WINE_CATALOG_KEY"),
    )


def choose_card(entry):
    state.selected_wine = entry
    state.pin_selection = False


def cards(display, selected):
    pages = (len(display) + 7) // 8
    if pages > 1:
        if state.get("cardPage", 1) > pages:
            state.cardPage = 1
        page = st.number_input(
            f"Page (1–{pages})", min_value=1, max_value=pages, step=1, key="cardPage"
        )
    else:
        page = 1
    for idx, row in display.iloc[8 * (page - 1) : 8 * page].iterrows():
        with st.container(border=True, key=f"card_{idx}"):
            st.text(" · ".join(filter(None, [row["name"], row.vintage])))
            st.caption(
                " · ".join(
                    filter(
                        None,
                        [
                            row.producer,
                            row["size"],
                            row.district or row.wine_area or row.region,
                            row.country,
                        ],
                    )
                )
            )
            price = f"${row.menu_price:,.2f}" if pd.notna(row.menu_price) else "—"
            rating = f"{row.rating:.1f} / 5" if pd.notna(row.rating) else "Unrated"
            score = f"{row.value_score}/100" if pd.notna(row.value_score) else "—"
            st.markdown(f"**{price}**　 Rating **{rating}**　 Value **{score}**")
            if row.suggestions:
                st.caption("Pairs with " + row.suggestions)
            with st.container(horizontal=True):
                if idx == selected:
                    st.button("Deselect", key=f"off{idx}", on_click=clear_selection)
                else:
                    st.button(
                        "Highlight",
                        key=f"select{idx}",
                        on_click=choose_card,
                        args=(idx,),
                    )
                if row.link:
                    st.link_button("Vivino", row.link)


def set_place(country="", areas=(), district=""):
    state.postCountry = [country] if country else []
    state.wineRegions = list(areas)
    state.wineDistricts = [district] if district else []
    state.cardPage = 1


def change_focus():
    country = state.mapFocus
    set_place("" if country == "World" else country)


def change_zoom(country):
    area = state[f"zoom_{country}"]
    set_place(country, [] if area == "Full country" else [area])


def pick_place(key, country, districts, areas, countries):
    picks = state[key]["selection"].get("pickPlace", [])
    if not picks:
        return
    point = picks[0]
    if not country:
        if point.get("country") in countries:
            set_place(point["country"])
        return
    district = point.get("place")
    if district in districts:
        set_place(country, district=district)
    else:
        # Wider regions can overlap several districts. Keep their real labels.
        matches = [area for area in areas if district in AREAS[area]]
        if matches:
            set_place(country, matches)


def show_map(df, selected, geography):
    focus = df.at[selected, "country"] if selected is not None else ""
    available = sorted(set(geography.country) - {""})
    choices = state.get("postCountry", [])
    view = choices[0] if len(choices) == 1 else "World"
    if (
        not choices
        and len(available) == 1
        and available[0] in LAND
        and state.get("mapFocus") != "World"
    ):
        view = available[0]
    if state.get("mapFocus") != view:
        state.mapFocus = view
    st.selectbox(
        "Map Focus", ["World", *available], key="mapFocus", on_change=change_focus
    )
    country = view if view in LAND and df.wine_area.ne("").any() else ""
    districts = set(df.district) - {""}
    broad = sorted(set(df.loc[df.district.eq(""), "wine_area"]) - {""})
    district_zoom = ""
    center = ""
    if not country:
        world, summary = origin_map(df, focus, view if view != "World" else "")
        st.caption(
            f"{df.country.ne('').sum():,} of {len(df):,} entries mapped by country. Select a shaded country to zoom in and filter the list."
        )
        fields = ["country", "entries", "price", "score"]
        title = "Country"
    else:
        options = sorted(
            set(geography.loc[geography.country.eq(view), "wine_area"]) - {""}
        )
        regions = state.get("wineRegions", [])
        chosen = state.get("wineDistricts", [])
        if len(chosen) == 1 and chosen[0] in districts:
            district_zoom = chosen[0]
        elif len(regions) == 1 and regions[0] in options:
            center = regions[0]
        if district_zoom or len(regions) > 1:
            st.button(f"← All of {view}", on_click=set_place, args=(view,))
            st.caption(district_zoom or ", ".join(regions))
        elif options:
            key = f"zoom_{view}"
            if state.get(key) != (center or "Full country"):
                state[key] = center or "Full country"
            st.selectbox(
                "Zoom to Region",
                ["Full country", *options],
                key=key,
                on_change=change_zoom,
                args=(view,),
            )
        world, summary = region_map(
            df,
            view,
            df.at[selected, "district"] if focus == view else "",
            center,
            district_zoom,
            fit_regions=len(regions) > 1,
        )
        fields = ["wine_area", "entries", "median", "average"]
        title = "Region"
        located = int((df.country.eq(view) & df.district.ne("")).sum())
        district_label = {
            "France": "department",
            "Italy": "province",
            "Spain": "province",
            "United States": "county",
        }.get(view, "district")
        st.caption(
            f"{summary.entries.sum():,} of {df.country.eq(view).sum():,} entries mapped by wine region · {located:,} linked to one {district_label}. Select a shaded area to zoom in and filter the list."
        )
        st.html(
            """<div class="map-key"><span>Single district</span><span>Wider region only</span><span>No match</span></div>"""
        )
    geo, ranking = st.columns([1.85, 1], gap="medium")
    key = f"map_{view}_{center}_{district_zoom}"
    geo.vega_lite_chart(
        spec=world if country else world.to_dict(),
        width="stretch",
        theme=None,
        key=key,
        on_select=lambda: pick_place(key, country, districts, broad, set(df.country)),
        selection_mode="pickPlace",
    )
    if country:
        geo.caption(
            "Darker red indicates more entries. Light shading shows possible districts for broader regions. Counts exclude those wider matches. Boundaries from Natural Earth and U.S. Census via US Atlas."
        )
    ranking.dataframe(
        summary[fields].set_axis(
            [title, "Entries", "Median Price", "Avg. Rating"], axis=1
        ),
        hide_index=True,
        height=min(390, 38 + 35 * len(summary)),
        width="stretch",
    )


def review():
    try:
        if not prepare_catalog():
            st.caption(
                "The bundled catalog is locked. Add WINE_CATALOG_KEY to Streamlit secrets to enable it."
            )
    except BundleError:
        st.warning(
            "Could not unlock the bundled catalog. Check WINE_CATALOG_KEY in Streamlit secrets."
        )
    except (ValueError, OSError, sqlite3.Error, KeyError, requests.RequestException):
        st.warning("Catalog restore unavailable. Using the local data on this server.")
    heading, action = st.columns([4, 1], vertical_alignment="center")
    heading.title("Review Wine List")
    if action.button("New Menu", width="stretch"):
        state.pop("scan_text", None)
        go("Menu")
    if "fallback" in state:
        (st.info if state.fallback.startswith("Read ") else st.warning)(
            state.pop("fallback")
        )
    st.caption(
        "Check names, sizes and USD menu prices before searching. Edit cells or remove misread rows."
    )
    if state.get("scan_text"):
        with st.expander("View extracted text · check scanned names and prices"):
            st.code(state.scan_text, language=None, wrap_lines=True)
    if state.menu.empty:
        st.info("No wines remain. Import a new menu to continue.")
        return
    full = enrich_list(locate(presentation(state.menu)))
    filtered, countries = quick_filters(full, "pre")
    if countries:
        filtered = filtered[filtered.country.isin(countries)]
    with st.expander("Advanced Filters"):
        filtered = advanced_filters(filtered, "pre", sorted(full.main_type.unique()))
    # Keep inferred fields separate from editable menu content and lookup queries.
    df = state.menu.loc[filtered.index]
    st.write(
        f"**{len(df)} of {len(state.menu)} {'menu entries' if 'page' in state.menu else 'wines'}**"
    )
    if df.empty:
        st.info(
            "Select at least one style in Advanced Filters. Dessert is off by default."
            if not state.pres and "Dessert" in state.menu.main_type.values
            else "Widen your filters to include more wines."
        )
        return
    fields = ["name", "menu_price", "main_type", "vintage", "producer", "region"]
    if {"section", "bin", "size"} <= set(df):
        fields = fields[:4] + ["section", "size", "bin", "region"]
    elif df["size"].ne("").any():
        fields.insert(2, "size")

    if "page" in df:
        fields.append("page")
    editor_key = f"review_{state.get('revision', 0)}_{hash(tuple(df.index))}"

    def save_edits():
        changes = state[editor_key]
        state.revision = state.get("revision", 0) + 1
        for position, patch in changes["edited_rows"].items():
            index = df.index[position]
            if set(patch) - {"menu_price"}:
                state.menu.loc[
                    index,
                    [
                        "rating",
                        "num_ratings",
                        "vivino_price",
                        "link",
                        "food_pairings",
                        "matched_wine",
                        "rating_source",
                    ],
                ] = None
            for field, value in patch.items():
                state.menu.at[index, field] = value
        state.menu = normalize(state.menu.drop(df.index[changes["deleted_rows"]]))

    edited = st.data_editor(
        key=editor_key,
        on_change=save_edits,
        data=df[fields],
        placeholder="—",
        column_config=columns,
        hide_index=True,
        num_rows="delete",
        height=min(390, 38 + 35 * len(df)),
        width="stretch",
    )
    try:
        labels, records = counts()
        st.caption(
            f"{labels:,} wine labels · {records:,} saved ratings · local search runs first"
        )
    except (sqlite3.Error, OSError):
        st.caption("Saved ratings unavailable.")
    online = st.checkbox(
        "Fill missing ratings from Vivino in the background",
        value=True,
        help="Sends wine names, producers, regions and vintages to Vivino. Matches are approximate.",
    )
    if online:
        if len(df) > 30:
            st.caption(
                "Large lists can take several minutes. Choose a section or budget to see your top choices sooner."
            )
        st.caption(
            "Only unrated selections are sent to Vivino. Local results appear first, then the app makes at most one search request every 5 seconds. Turn this off for local-only results."
        )
    if st.button(
        "Compare Wines  →", type="primary", disabled=edited.empty, width="stretch"
    ):
        catalog = normalize(
            pd.concat(
                [pd.read_csv(p) for p in Path("examples").glob("*.csv")],
                ignore_index=True,
            )
        )
        try:
            chosen, local = local_matches(normalize(df))
        except (OSError, sqlite3.Error):
            chosen, local = normalize(df), 0
        chosen, matched = with_catalog(chosen, catalog)
        state.notice = (
            f"{matched} possible matches from archived sample lists. Ratings and prices may be dated. "
            if matched
            else ""
        )
        if local:
            state.notice += f"{local} local matches. Check the rating source and label. Archived ratings may be dated. "
        state.pop("lookup_notice", None)
        clear_selection()
        state.results = chosen
        state.can_resume = False
        if online and chosen.rating.isna().any():
            state.lookup = Lookup(chosen)
        go("Explore")


class Lookup:
    """Publish immutable snapshots to the session without calling Streamlit on a worker."""

    def __init__(self, frame):
        self.snapshot = frame
        self.progress = 0
        self.initial_missing = int(frame.rating.isna().sum())
        self.retry_at = 0
        self.done = False
        self.stop = False
        self.can_resume = True
        self.summary = "Search interrupted. Showing available results."
        self.last_poll = time.monotonic()
        Thread(target=self.run, daemon=True).start()

    def publish(self, frame):
        self.snapshot = frame
        return not self.stop and time.monotonic() - self.last_poll < 90

    def run(self):
        try:
            for attempt in range(3):
                try:
                    result, hits, errors = enrich(
                        self.snapshot,
                        lambda value: setattr(self, "progress", value),
                        publish=self.publish,
                    )
                    break
                except RateLimited as exc:
                    if attempt == 2:
                        raise
                    self.retry_at = time.monotonic() + exc.retry_after
                    while time.monotonic() < self.retry_at:
                        if self.stop or time.monotonic() - self.last_poll >= 90:
                            return
                        time.sleep(1)
                    self.retry_at = 0
            added = self.initial_missing - int(result.rating.isna().sum())
            self.snapshot = result
            self.summary = f"Vivino filled {added} of {self.initial_missing} missing ratings · {hits} cached searches."
            self.can_resume = bool(errors or self.progress < 1)
            if errors:
                self.summary += " Some searches failed. Use the Vivino links to check missing bottles."
            elif self.progress < 1 and self.progress > 0:
                self.summary += " Search paused."
        except RateLimited as exc:
            self.summary = f"Vivino paused requests (HTTP 429). Cached ratings are still visible. Retry after at least {exc.retry_after} seconds."
        except (OSError, sqlite3.Error, ValueError):
            self.summary = "Search interrupted. Showing available results."
        finally:
            self.done = True
            try:
                checkpoint()
            except (OSError, sqlite3.Error, ValueError):
                logging.getLogger(__name__).warning(
                    "Parquet checkpoint failed. SQLite ratings retained."
                )


def select_row(ids, table_key):
    # Row positions refer to the sorted frame at the time of the click.
    selection = state[table_key]["selection"]
    state.pin_selection = False
    rows = selection["rows"]
    cells = selection.get("cells", [])
    pos = cells[0][0] if cells else rows[0] if rows else None
    state.selected_wine = ids[pos] if pos is not None and 0 <= pos < len(ids) else None


def select_point(chart_key):
    points = state[chart_key]["selection"].get("pickWine", [])
    if points:
        state.selected_wine = points[0]["entryId"]
        state.pin_selection = True
        state.cardPage = 1


def clear_selection():
    state.selected_wine = None
    state.pin_selection = False


def selection_details(df, selected, plotted, axis, show_chart):
    row = df.loc[selected]
    price = f"${row.menu_price:,.2f}" if pd.notna(row.menu_price) else ""
    rating = f"{row.rating:.1f} / 5" if pd.notna(row.rating) else "Unrated"
    value = f"Value {row.value_score}/100" if pd.notna(row.value_score) else ""
    details = "  ·  ".join(
        str(s)
        for s in (
            row.producer,
            row.vintage,
            row["size"],
            price,
            rating,
            value,
            row.wine_area,
            row.district,
            row.country,
        )
        if s
    )
    with st.container(key="selection", horizontal=True, vertical_alignment="center"):
        with st.container():
            st.text(row["name"])
            st.caption(details)
            if row.suggestions:
                st.caption("Suggested pairings · " + row.suggestions)
            if show_chart and selected not in plotted.index:
                st.caption(f"Missing menu price or {axis.lower()} data for this chart.")
        st.button("Clear Selection", on_click=clear_selection)


@st.fragment(run_every=2 if "lookup" in state else None)
def explore():
    job = state.get("lookup")
    if job:
        job.last_poll = time.monotonic()
        state.results = job.snapshot
        if job.done:
            state.results = job.snapshot
            state.can_resume = job.can_resume
            state.lookup_notice = job.summary
            del state.lookup
            st.rerun()
    heading, back, reset = st.columns([4, 1.4, 1], vertical_alignment="center")
    heading.title("Compare Wines")
    if reset.button("New Menu", width="stretch"):
        if job:
            state.pop("lookup").stop = True
        go("Menu")
    if back.button("Edit Selection", width="stretch"):
        if job:
            state.pop("lookup").stop = True
        go("Review")
    if job:
        remaining = int(state.results.rating.isna().sum())
        wait = max(0, int(job.retry_at - time.monotonic()))
        status = (
            f"Vivino rate limit · retrying in {wait}s"
            if wait
            else f"Checking Vivino · {job.progress:.0%}"
        )
        st.progress(
            job.progress,
            text=f"{status} · {job.initial_missing - remaining} of {job.initial_missing} missing ratings filled",
        )
        if st.button("Stop search"):
            job.stop = True
            state.pop("lookup")
            state.can_resume = True
            state.lookup_notice = "Search stopped. Showing available results."
            st.rerun()

    if state.get("lookup_notice") and not job:
        st.info(state.lookup_notice)
    if not job and state.results.rating.isna().any():
        label = (
            "Resume missing ratings"
            if state.can_resume
            else "Check missing ratings on Vivino"
        )
        if st.button(label):
            state.lookup = Lookup(state.results)
            st.rerun()
    full = enrich_list(locate(presentation(state.results)))
    df, countries = quick_filters(full, "post")
    with st.expander("Advanced Filters"):
        df = advanced_filters(df, "post", sorted(full.main_type.unique()))
        left, right = st.columns(2)
        minimum = left.slider(
            "Minimum Rating",
            0.0,
            5.0,
            0.0,
            0.1,
            format="%.1f",
            help="Set to zero to include unrated wines.",
        )
        axis = right.selectbox(
            "Compare By", ["Rating", "Value Score", "Markup", "Reviews", "Style"]
        )
        geography = df
        if countries:
            df = df[df.country.isin(countries)]
        areas = sorted(set(df.wine_area) - {""})
        if areas:
            chosen_areas = st.multiselect(
                "Wine Region", areas, placeholder="All regions", key="wineRegions"
            )
            if chosen_areas:
                df = df[df.wine_area.isin(chosen_areas)]
        districts = sorted(set(df.district) - {""})
        if districts:
            chosen_districts = st.multiselect(
                "District / County",
                districts,
                placeholder="All districts",
                key="wineDistricts",
            )
            if chosen_districts:
                df = df[df.district.isin(chosen_districts)]
        if df.rating_source.str.startswith("All vintages").any() and st.checkbox(
            "Hide wine-wide ratings",
            help="All Vintages combines ratings across years for the same label.",
        ):
            df = df[~df.rating_source.str.startswith("All vintages")]
        if minimum:
            df = df[df.rating >= minimum]
    selected = state.get("selected_wine")
    if selected not in df.index:
        selected = None
        clear_selection()
    if df.empty:
        st.info("No wines match. Widen your filters or lower the rating.")
        return
    with st.container(horizontal=True):
        a, b, c, d = (st.container() for _ in range(4))
    a.metric("Menu Entries", f"{len(df):,}")
    d.metric("Countries", len(set(df.country) - {""}))
    b.metric(
        "Median Menu Price",
        f"${df.menu_price.median():,.0f}" if df.menu_price.count() else "—",
    )
    c.metric("Rated", f"{df.rating.count()} / {len(df)}")
    field = {
        "Rating": "rating",
        "Value Score": "value_score",
        "Markup": "price_multiplier",
        "Reviews": "num_ratings",
        "Style": "main_type",
    }[axis]
    plotted = df.dropna(subset=["menu_price", field])
    if plotted.empty:
        st.caption(f"No {axis.lower()} data to plot. Showing prices by style.")
        field, axis, plotted = "main_type", "Style", df.dropna(subset=["menu_price"])
    prices, origins = st.tabs(
        ["Price Comparison", "Wine Map"], key="chartView", on_change="rerun"
    )
    if selected is not None:
        selection_details(df, selected, plotted, axis, prices.open)
    if prices.open:
        with prices:
            if not plotted.empty:
                chart_key = f"wine_plot_{selected}"
                st.altair_chart(
                    comparison(plotted, field, axis, selected),
                    width="stretch",
                    theme=None,
                    key=chart_key,
                    on_select=lambda: select_point(chart_key),
                    selection_mode="pickWine",
                )
                st.caption(
                    f"{len(plotted):,} entries plotted. Select a point or table row to highlight a wine. Drag to highlight a group."
                )
            else:
                st.caption("No menu prices available for this selection.")
    if origins.open:
        with origins:
            known = int(df.country.ne("").sum())
            if known:
                show_map(df, selected, geography)
            else:
                st.caption(
                    "No known origins for these wines. Add a region in Review or check for Vivino matches."
                )
    st.subheader("Wine List")
    choices = [
        "Top rated",
        "Best value",
        "Lowest price",
        "Lowest markup",
        "Most reviewed",
    ]
    with st.expander("How Value Scores Work"):
        st.write(
            "Up to 60 points come from the rating, adjusted toward 3.7 when reviews are sparse. Up to 40 reward a lower menu price per 750 ml. When a standard bottle has a retail comparison, half of those 40 points reward a lower markup. Glasses assume five pours per bottle. Missing ratings, prices or unsupported sizes leave the score blank."
        )
    sort_column, layout = st.columns([4, 1], vertical_alignment="bottom")
    compact = layout.toggle("Cards", value=phone(), key="layoutCards")
    sort = (
        sort_column.selectbox("Sort By", choices)
        if compact
        else sort_column.segmented_control("Sort By", choices, default=choices[0])
    )
    sort_field = {
        "Best value": "value_score",
        "Lowest price": "menu_price",
        "Lowest markup": "price_multiplier",
        "Most reviewed": "num_ratings",
    }.get(sort, "rating")
    df = df.sort_values(
        sort_field, ascending=sort_field in ("menu_price", "price_multiplier")
    )
    order = [
        "name",
        "vintage",
        "menu_price",
        "rating",
        "value_score",
        "num_ratings",
        "main_type",
        "wine_type",
        "producer",
        "region",
        "country",
        "wine_area",
        "district",
        "suggestions",
        "vivino_price",
        "price_multiplier",
        "link",
        "matched_wine",
        "rating_source",
        "food_pairings",
    ]
    if df["size"].ne("").any():
        order.insert(3, "size")
    if {"section", "bin", "size"} <= set(df):
        order.extend(["section", "bin"])
    if "page" in df:
        order.append("page")
    visible = [
        col
        for col in order
        if col in ("name", "menu_price", "rating")
        or df[col].replace("", None).notna().any()
    ]
    # Bring an off-screen chart choice into view without reordering the export.
    display = df
    pin = state.get("pin_selection") and selected is not None
    if pin:
        display = pd.concat([df.loc[[selected]], df.drop(index=selected)])
    if compact:
        cards(display, selected)
    else:
        table_key = f"wine_table_{selected}" if pin else "wine_table"
        ids = tuple(display.index)
        target = [ids.index(selected)] if selected is not None else []
        previous = state.get(table_key, {}).get("selection", {})
        if previous.get("rows", []) != target or previous.get("cells"):
            state[table_key] = {
                "selection": {"rows": target, "cells": [], "columns": []}
            }
        st.dataframe(
            display[visible],
            key=table_key,
            selection_mode=["single-row", "single-cell"],
            on_select=lambda: select_row(ids, table_key),
            column_config=columns,
            hide_index=True,
            width="stretch",
            placeholder="—",
            row_height=39,
        )
    if state.notice:
        with st.expander("Rating Sources"):
            st.write(state.notice)
            st.caption(
                "Verify matched labels and vintages before ordering. Retail comparisons apply to standard bottles."
            )
    st.download_button(
        "Download filtered CSV", df[order].to_csv(index=False), "wines.csv", "text/csv"
    )


{"Menu": read_menu, "Review": review, "Explore": explore}[state.page]()
