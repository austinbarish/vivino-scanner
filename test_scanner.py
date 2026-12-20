import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests
from PIL import Image, ImageDraw, ImageFont
from streamlit.testing.v1 import AppTest

from menusource import download, extract, parse
from wines import enrich, normalize, search


class ScannerTests(unittest.TestCase):
    def test_menu_table(self):
        html = (
            b"<h2>Red</h2><table><tr><td>Merlot 2019</td><td>$64.50</td></tr></table>"
        )
        (row,) = parse(extract(html, True))
        self.assertEqual(
            (row["vintage"], row["main_type"], row["menu_price"]), ("2019", "Red", 64.5)
        )

    def test_photo_and_scanned_pdf(self):
        image = Image.new("RGB", (900, 130), "white")
        ImageDraw.Draw(image).text(
            (25, 25),
            "Merlot 2019   $64",
            font=ImageFont.load_default(size=56),
            fill="black",
        )
        for fmt in ["PNG", "PDF"]:
            buf = io.BytesIO()
            image.save(buf, fmt)
            rows = parse(extract(buf.getvalue()))
            self.assertEqual(rows[0]["menu_price"], 64)

    def test_broken_text_and_manual_image_mode(self):
        for text, force in [
            (
                "Re\nd Wi\nne\nWi\nne\nce\nllar\nA long description without prices",
                False,
            ),
            ("This PDF contains a valid wine 2021 $55", True),
        ]:
            with (
                patch("menusource.run", side_effect=[text.encode() + b"\f", b"pixels"]),
                patch("menusource.ocr", return_value="Riesling 2018 $44") as read,
            ):
                result = extract(b"%PDF", force_ocr=force)
                read.assert_called_once_with(b"pixels")
                self.assertEqual(parse(result)[0]["menu_price"], 44)

    def test_scanned_columns_and_cover(self):
        image = Image.new("RGB", (1000, 650), "white")
        draw = ImageDraw.Draw(image)
        for x in [60, 600]:
            draw.rectangle((x, 250, x + 250, 310), fill="black")
        buf = io.BytesIO()
        image.save(buf, "PNG")
        with patch(
            "menusource.read_pixels",
            side_effect=lambda panel: (
                "VINO ROSSO\n* 101 Merlot 11. 36.\n102 Chianti\nClassico 55."
                if panel.getpixel((70, 260)) == 0
                else "Vino Bianco\n203 Chardonnay 48. noise\nVino Frizzante\n222 Prosecco 14, 60."
            ),
        ) as read:
            text = extract(buf.getvalue())
            self.assertEqual(read.call_count, 2)
        rows = parse("Coffee\nCappuccino 5.00\nEspresso 4.00\nLatte 6.00\f" + text)
        self.assertEqual([r["menu_price"] for r in rows], [11, 36, 55, 48, 14, 60])
        self.assertEqual(rows[2]["name"], "Chianti Classico")
        self.assertEqual(rows[-1]["main_type"], "Sparkling")
        self.assertEqual(rows[-1]["page"], 2)
        self.assertEqual(rows[0]["size"], "Glass")

    def test_bad_links(self):
        for url in [
            "file:///etc/passwd",
            "https://127.0.0.1/",
            "https://[::1]/",
            "https://localhost/",
        ]:
            with self.assertRaises(ValueError):
                download(url)

    def test_long_pdf(self):
        pages = [
            "Table of Contents\nRed wines page 42",
            *["WHITE WINES\nEstate Riesling 2021 85"] * 40,
            "RED BURGUNDY\nVILLAGE 1234 Example Clos 2020 165",
            "8100 Domaine One Magnum2021 450\n8111 Domaine Two\n2019 320",
            "COCKTAILS\nReserve spirit 2020 with lime 15",
        ]
        with patch("menusource.run", return_value=("\f".join(pages) + "\f").encode()):
            rows = parse(extract(b"%PDF"))
        self.assertEqual(len(rows), 43)
        self.assertEqual(
            (rows[-1]["page"], rows[-1]["name"], rows[-1]["main_type"]),
            (43, "Domaine Two", "Red"),
        )
        self.assertEqual(
            (rows[-2]["size"], rows[-2]["bin"], rows[-2]["vintage"]),
            ("Magnum", "8100", "2021"),
        )
        with (
            patch("menusource.run", return_value=b"sample\f" * 201),
            self.assertRaisesRegex(ValueError, "200 pages"),
        ):
            extract(b"%PDF")

    def test_glass_and_bottle(self):
        rows = parse(
            "Bubbles by the glass\nn.v. Example brut 20 80\fDESSERT WINE\nPORT 7150 Vintage Port, 375 ml 2001 95 15"
        )
        self.assertEqual(
            [(r["size"], r["menu_price"]) for r in rows],
            [("Glass", 20), ("Bottle", 80), ("Half bottle", 95), ("Glass", 15)],
        )
        self.assertEqual(rows[-1]["bin"], "7150")

    def test_two_columns(self):
        rows = parse(extract(Path("menus/barolo.pdf").read_bytes()))
        self.assertEqual([r["menu_price"] for r in rows[:3]], [48, 88, 96])

    def test_cache(self):
        df = normalize([{"name": "Test Wine", "menu_price": p} for p in (20, 30)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db"
            with patch("wines.download") as get:
                get.return_value = (
                    b'<a href="/en/wine/w/101"><div>Test Wine</div><div>Wine 2020</div><span>4.1 (10 ratings)</span><span>$10</span></a>',
                    True,
                )
                for expected in [0, 1]:
                    out, hits, errors = enrich(df, lambda _: None, path, search)
                    self.assertEqual((hits, errors), (expected, 0))
                    self.assertEqual(out.price_multiplier.tolist(), [2, 3])
                    self.assertEqual(out.rating.tolist(), [4.1, 4.1])
                get.assert_called_once()

    def test_background_missing_only_and_legacy_query(self):
        from wines import local_matches

        rows = normalize(
            [
                {"name": "Saved Wine", "menu_price": 90, "rating": 4.2},
                *[
                    {
                        "name": "Chateau Montrose",
                        "region": "Bordeaux",
                        "vintage": "2016",
                        "menu_price": p,
                    }
                    for p in (45, 120)
                ],
            ]
        )
        good = b'<a href="/en/wine/w/101"><div>Chateau Montrose</div><div>Saint-Estephe (Grand Cru Classe) 2016</div><span>4.6 (111 ratings)</span></a>'
        with (
            tempfile.TemporaryDirectory() as folder,
            patch(
                "wines.vivino_page",
                side_effect=[(b"Showing 0 wines", True), (good, True)],
            ) as fetch,
        ):
            path = Path(folder) / "test.db"
            result, _, _ = enrich(rows, lambda _: None, path)
            self.assertEqual(fetch.call_count, 2)
            self.assertIn("chateau+montrose+2016+Bordeaux", fetch.call_args.args[0])
            self.assertEqual(result.rating.tolist(), [4.2, 4.6, 4.6])
            self.assertEqual(local_matches(rows, path)[1], 2)

    def test_empty_results_cached_by_vintage(self):
        from unittest.mock import Mock

        lookup = Mock(return_value=[])
        with tempfile.TemporaryDirectory() as folder:
            for year in ("2020", "2020", "2021"):
                df = normalize(
                    [{"name": "Blue Estate", "menu_price": 80, "vintage": year}]
                )
                enrich(df, lambda _: None, Path(folder) / "test.db", lookup)
            self.assertEqual(lookup.call_count, 2)

    def test_appellation_does_not_merge_second_label(self):
        from wines import match

        entry = {
            "label": "Château Montrose La Dame de Montrose Saint-Estèphe 2016",
            "year": "2016",
        }
        self.assertIsNone(match("Chateau Montrose", "2016", [entry]))

    def test_outage(self):
        def fail(q):
            raise requests.Timeout()

        with tempfile.TemporaryDirectory() as folder:
            df = normalize([{"name": str(i), "menu_price": 15} for i in range(15)])
            result, _, errors = enrich(df, lambda _: None, Path(folder) / "db", fail)
            self.assertEqual(errors, 4)
            self.assertEqual(len(result), 15)
            self.assertTrue(pd.isna(result.rating).all())

    def test_pdf_workflow(self):
        app = AppTest.from_file("app.py", default_timeout=10).run()
        app.file_uploader[0].upload(
            "elvis.pdf", Path("menus/elvis.pdf").read_bytes(), "application/pdf"
        ).run()
        app.button[0].click().run()
        self.assertEqual(len(app.dataframe[0].value), 41)
        app.number_input[0].set_value(75.0).run()
        app.multiselect(key="pres").select("Red").run()
        app.checkbox[-1].uncheck().run()
        app.button[-1].click().run()
        self.assertFalse(app.exception)
        rows = app.dataframe[-1].value
        self.assertTrue(
            len(rows) > 0
            and rows.menu_price.max() <= 75
            and rows.main_type.eq("Red").all()
        )
        app.slider[0].set_value(4.0).run()
        self.assertTrue(app.info or app.dataframe[-1].value.rating.ge(4.0).all())
        self.assertFalse(app.exception)

    def test_sample(self):
        app = AppTest.from_file("app.py", default_timeout=10).run()
        app.button[2].click().run()
        app.checkbox[-1].uncheck().run()
        app.button[-1].click().run()
        app.slider[0].set_value(4.0).run()
        self.assertFalse(app.exception)
        self.assertGreaterEqual(app.dataframe[-1].value.rating.min(), 4.0)

    def test_link_workflow(self):
        app = AppTest.from_file("app.py", default_timeout=10).run()
        app.segmented_control[0].set_value("Menu link").run()
        app.text_input[0].set_value("https://restaurant.example/menu").run()
        with patch(
            "menusource.download", return_value=(b"<p>Merlot 2019 $60</p>", True)
        ):
            app.button[0].click().run()
        self.assertEqual(app.dataframe[0].value.name.iloc[0], "Merlot")

    def test_openai_pasted_menu(self):
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "test-only"}),
            patch("requests.post") as post,
        ):
            post.return_value.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": '{"wines":[{"name":"Test wine","menu_price":42}]}'
                        }
                    }
                ]
            }
            app = AppTest.from_file("app.py", default_timeout=10).run()
            app.segmented_control[0].set_value("Paste text").run()
            app.text_area[0].set_value("Wine list").run()
            app.radio[0].set_value("OpenAI").run()
            app.button[0].click().run()
            self.assertEqual(
                post.call_args.args[0], "https://api.openai.com/v1/chat/completions"
            )
            self.assertEqual(app.dataframe[0].value.name.iloc[0], "Test wine")

    def test_invalid_google_key(self):
        with (
            patch.dict("os.environ", {"GOOGLE_API_KEY": "test-only"}),
            patch("requests.post") as post,
        ):
            response = requests.Response()
            response.status_code = 400
            response._content = b'{"error":"API_KEY_INVALID"}'
            post.return_value = response
            app = AppTest.from_file("app.py", default_timeout=10).run()
            app.segmented_control[0].set_value("Paste text").run()
            app.text_area[0].set_value("Merlot $64").run()
            app.radio[0].set_value("Gemini").run()
            app.button[0].click().run()
            self.assertIn("Google rejected", app.warning[0].value)
            self.assertEqual(app.dataframe[0].value.name.iloc[0], "Merlot")

    def test_download_revalidates_redirect(self):
        from curl_cffi import CurlInfo, CurlOpt

        with (
            patch("menusource.Curl") as client,
            patch(
                "menusource.socket.getaddrinfo",
                return_value=[(None, None, None, None, ("8.8.8.8", 443))],
            ) as dns,
        ):
            dns.side_effect = lambda host, *args, **kw: [
                (
                    None,
                    None,
                    None,
                    None,
                    (host if host == "127.0.0.1" else "8.8.8.8", 443),
                )
            ]
            handle = client.return_value
            handle.getinfo.side_effect = {
                CurlInfo.RESPONSE_CODE: 302,
                CurlInfo.REDIRECT_URL: b"https://127.0.0.1/menu",
            }.__getitem__
            with self.assertRaises(ValueError):
                download("https://www.leftbankvail.com/wine-list-2023/")
            handle.setopt.assert_any_call(CurlOpt.FOLLOWLOCATION, 0)
            handle.perform.assert_called_once()

    def test_structured_sections_survive_model_selection(self):
        html = b"""<table>
        <tr><td colspan="6">White Burgundy</td></tr>
        <tr><td>Bin</td><td>Vintage</td><td>Wine</td><td>Bin</td><td>Format</td><td>Price</td></tr>
        <tr><td>001</td><td>2022</td><td>Chablis</td><td></td><td></td><td>85</td></tr>
        <tr><td colspan="6">Red Burgundy</td></tr>
        <tr><td>002</td><td>2019</td><td>Pommard</td><td>003</td><td>Half 80</td><td>165</td></tr>
        <tr><td colspan="6">Bordeaux SAINT-EMILION</td></tr>
        <tr><td>004</td><td>2000</td><td>Chateau Cheval Blanc</td><td></td><td>Magnum</td><td>2000</td></tr></table>"""
        with (
            patch.dict("os.environ", {"GOOGLE_API_KEY": "test-only"}),
            patch("menusource.download", return_value=(html, True)),
            patch("menusource.smart_parse") as model,
        ):
            app = AppTest.from_file("app.py", default_timeout=10).run()
            app.segmented_control[0].set_value("Menu link").run()
            app.text_input[0].set_value("https://restaurant.example/menu").run()
            app.radio[0].set_value("Gemini").run()
            app.button[0].click().run()
            model.assert_not_called()
            app.multiselect(key="pres").select("Red").run()
            result = app.dataframe[0].value
            self.assertEqual(result.bin.tolist(), ["002", "004"])
            self.assertEqual(result.menu_price.tolist(), [165, 2000])
            self.assertEqual(result["size"].tolist(), ["Bottle", "Magnum"])

    def test_vivino_vintage_and_label(self):
        from wines import candidates, match, vintage_history

        html = b"""
        <a href="/en/estate/w/1"><div>Example Estate</div><div>Cabernet 2022</div>4.6 (320 ratings) $55</a>
        <a href="/en/estate/w/2"><div>Other Estate</div><div>Cabernet 2020</div>4.7 (100 ratings) $50</a>
        <a href="/en/estate/w/1"><div>Example Estate</div><div>Cabernet 2020</div>4.2 (1,400 ratings) $42.50</a>
        """
        entries = candidates(html)
        query = "Example Estate Cabernet"
        self.assertIsNone(match(query, "2005", entries))
        self.assertIsNone(match(query, "2020", entries[:2]))
        exact = match(query, "2020", entries)
        self.assertEqual(
            (exact["rating"], exact["num_ratings"], exact["vivino_price"]),
            (4.2, 1400, 42.5),
        )
        detail = b'{"vintages":[{"year":2005,"name":"Example Estate Cabernet 2005","has_valid_ratings":true,"statistics":{"ratings_average":4.3,"ratings_count":50}}]}'
        older = match(query, "2005", vintage_history(detail, exact["link"]))
        self.assertEqual(older["rating"], 4.3)
        self.assertIsNone(older["vivino_price"])
        self.assertTrue(older["link"].endswith("?year=2005"))

    def test_rate_limit_preserves_cached_rows(self):
        from menusource import RateLimited

        df = normalize(
            [
                {"name": "Test Winery", "vintage": "2020", "menu_price": 32},
                {"name": "Second Wine", "menu_price": 60},
            ]
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.db"

            def found(query):
                return [
                    {
                        "label": "Test Winery 2020",
                        "year": "2020",
                        "rating": 4.1,
                        "num_ratings": 100,
                        "vivino_price": 15,
                        "link": "https://www.vivino.com/en/test/w/1",
                    }
                ]

            enrich(df.iloc[:1], lambda _: None, path, found)

            def limited(query):
                raise RateLimited("Vivino", 90)

            snapshots = []
            with self.assertRaises(RateLimited):
                enrich(df, lambda _: None, path, limited, snapshots.append)
            self.assertEqual(snapshots[0].rating.iloc[0], 4.1)
            self.assertIn("/search/wines", snapshots[0].link.iloc[1])


class CatalogTests(unittest.TestCase):
    def test_offline_vintages_and_averages(self):
        from contextlib import closing

        import catalog
        from wines import local_matches

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalog.db"
            base = {"link": "https://www.vivino.com/en/test/w/42", "num_ratings": 100}
            records = [
                dict(
                    base,
                    label="Viña Azul Malbec 2018",
                    year="2018",
                    rating=4.2,
                    vivino_price=22,
                ),
                dict(base, label="Viña Azul Malbec", year="", rating=4.0),
            ]
            with closing(catalog.connect(path)) as db, db:
                catalog.save(db, records, "Vivino Explore")
                catalog.save(db, records, "Vivino Explore")
                self.assertEqual(
                    db.execute("SELECT count(*) FROM catalog").fetchone()[0], 2
                )
            menu = normalize(
                [
                    {
                        "name": "Vina Azul Malbec",
                        "vintage": year,
                        "menu_price": 66,
                        "size": size,
                    }
                    for year, size in [
                        (2018, "Bottle"),
                        (2020, "Bottle"),
                        (2018, "Magnum"),
                    ]
                ]
            )
            with patch(
                "wines.download", side_effect=AssertionError("must stay offline")
            ):
                results, hits = local_matches(menu, path)
            self.assertEqual(hits, 3)
            self.assertEqual(results.rating.tolist(), [4.2, 4.0, 4.2])
            self.assertIn("All vintages", results.rating_source[1])
            self.assertEqual(results.price_multiplier[0], 3)
            self.assertTrue(results.vivino_price.iloc[1:].isna().all())

    def test_generic_pdf_columns(self):
        items = parse(
            "RED | USA\n1148   Test Winery / Reserve     2018   350\nBlue Hill    Merlot    2021   Oregon    55"
        )
        self.assertEqual([x["menu_price"] for x in items], [350, 55])
        self.assertEqual(items[0]["name"], "Test Winery / Reserve")
        self.assertEqual(items[1]["vintage"], "2021")

    def test_local_match_rejects_other_cuvee(self):
        from wines import match

        self.assertIsNone(
            match(
                "Estate Riesling Kabinett",
                "2020",
                [{"label": "Estate Riesling Spätlese 2020", "year": "2020"}],
            )
        )
        self.assertIsNone(
            match(
                "Cabernet Sauvignon",
                "2020",
                [{"label": "Some Cabernet Sauvignon 2020", "year": "2020"}],
            )
        )


class CollectionTests(unittest.TestCase):
    def test_label_count_and_resume(self):
        from contextlib import closing

        import catalog
        import collect

        self.assertEqual(
            catalog.label_key("Jordan Cabernet 2018"),
            catalog.label_key("Jordan Cabernet 2020"),
        )
        self.assertEqual(
            catalog.label_key("Ruinart N.V."), catalog.label_key("Ruinart")
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            closing(catalog.connect(Path(folder) / "test.db")) as db,
        ):
            collect.setup(db)
            db.execute("UPDATE explore_queue SET completed=1 WHERE style=2")
            collect.setup(db)
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM explore_queue WHERE style=2 AND completed IS NULL"
                ).fetchone()[0],
                0,
            )
        self.assertEqual(
            collect.plan((2, 10, 20, 1), 1350), [(2, 10, 15, 1), (2, 15, 20, 1)]
        )
        self.assertEqual(
            collect.plan((1, 0, 10, 1), 119), [(1, 0, 10, 2), (1, 0, 10, 3)]
        )
        self.assertEqual(collect.plan((1, 0, 10, 2), 119), [])

    def test_dotted_prices(self):
        from menusource import dotted_columns

        left = [
            "Wines by the Glass",
            "Red",
            "2020 First Wine .... 12.",
            "2021 Second Wine,",
            "Napa ........... 14.",
            "2022 Third Wine ... 16.",
        ]
        right = [
            "Sparkling",
            "N.V. Test Brut ... 68.",
            "2021 Rosé Brut ... 75.",
            "2022 Third Brut,",
            "Loire ..... 60.",
            "",
        ]
        page = "\n".join(a.ljust(42) + b for a, b in zip(left, right, strict=True))
        rows = parse(dotted_columns(page))
        self.assertEqual([x["menu_price"] for x in rows], [12, 14, 16, 68, 75, 60])
        self.assertEqual(rows[3]["vintage"], "NV")
        self.assertEqual(rows[1]["size"], "Glass")
        self.assertEqual(rows[5]["name"], "Third Brut, Loire")


class PresentationTests(unittest.TestCase):
    def test_locations_and_prices(self):
        from visuals import comparison, origin_map, presentation

        frame = normalize(
            [
                {
                    "name": "Estate One (Toscana)",
                    "menu_price": 48,
                    "rating": 4.1,
                    "num_ratings": 2841,
                },
                {"name": "Estate Two", "region": "Rhône", "menu_price": 105},
                {"name": "Unknown Pinot Noir", "menu_price": 75},
                {"name": "Third", "menu_price": 98, "region": "Napa Valley"},
                {"name": "Fourth", "menu_price": 138, "country": "Italy"},
            ]
        )
        display = presentation(frame)
        self.assertEqual(
            display.country.tolist(), ["Italy", "France", "", "United States", "Italy"]
        )
        chart, summary = origin_map(display)
        self.assertEqual(summary.entries.sum(), 4)
        self.assertEqual(summary.iloc[0]["median"], 93)
        self.assertIn("topojson", chart.to_json())
        self.assertEqual(chart.to_dict()["params"][0]["select"]["fields"], ["country"])
        scatter = comparison(display, "rating", "Rating")
        self.assertEqual(scatter.data.iloc[0]["Menu Price"], "$48.00")
        self.assertEqual(scatter.data.iloc[0]["Rating"], "4.1 / 5 · 2,841 ratings")
        self.assertNotIn("Rating", frame)

    def test_origin_survives_local_lookup(self):
        from contextlib import closing

        import catalog
        from wines import candidates, local_matches

        data = b'<a href="/en/test/w/42"><b>Estate Alpha</b><div>Merlot 2019</div><span>Veneto</span><span>,</span><span>Italy</span><span>4.2 (230 ratings)</span></a>'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db"
            with closing(catalog.connect(path)) as db, db:
                catalog.save(db, candidates(data), "Vivino search")
            frame = normalize(
                [{"name": "Estate Alpha Merlot", "vintage": "2019", "menu_price": 60}]
            )
            cached, hits = local_matches(frame, path)
            self.assertEqual(hits, 1)
            self.assertEqual(
                cached.loc[0, ["wine_region", "country", "winery"]].tolist(),
                ["Veneto", "Italy", "Estate Alpha"],
            )

    def test_point_identity_follows_entry_through_reordering(self):
        from visuals import comparison, presentation

        menu = normalize(
            [
                {
                    "name": "Estate Red",
                    "menu_price": price,
                    "vintage": year,
                    "rating": 4.0,
                }
                for price, year in [(60, 2019), (80, 2020), (50, 2019)]
            ]
        )
        frame = presentation(menu)
        for view in [frame, frame.sort_values("menu_price"), frame.iloc[[2, 1]]]:
            chart = comparison(view, "rating", "Rating", 1)
            focus = chart.data[chart.data.focused]
            self.assertEqual(focus.entryId.tolist(), [1])
            self.assertEqual(focus.vintage.tolist(), ["2020"])
            pick = next(p for p in chart.to_dict()["params"] if p["name"] == "pickWine")
            self.assertEqual(pick["select"]["fields"], ["entryId"])
        self.assertFalse(
            comparison(frame.iloc[[0, 2]], "rating", "Rating", 1).data.focused.any()
        )

    def test_chart_pick_pins_table_until_filtered_out(self):
        app = AppTest.from_file("app.py", default_timeout=20).run()
        app.button[2].click().run()
        app.checkbox[-1].uncheck().run()
        app.button[-1].click().run()
        app.session_state["selected_wine"] = 0
        app.session_state["pin_selection"] = True
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.dataframe[-1].value.index[0], 0)
        self.assertEqual(app.session_state["wine_table_0"]["selection"]["rows"], [0])
        app.number_input[0].set_value(1.0).run()
        self.assertIsNone(app.session_state["selected_wine"])


class DiscoveryTests(unittest.TestCase):
    def test_review_dessert_is_opt_in(self):
        app = AppTest.from_file("app.py", default_timeout=20)
        app.session_state["page"] = "Review"
        app.session_state["menu"] = normalize(
            [
                {"name": style, "main_type": style, "menu_price": 60}
                for style in ["Red", "Dessert", "White"]
            ]
        )
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.multiselect(key="pres").value, ["Red", "White"])
        app.multiselect(key="pres").select("Dessert").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 3)

    def test_grape_aliases_blends_and_unknowns(self):
        from discovery import varieties

        self.assertEqual(varieties("Spätburgunder"), ("Pinot Noir",))
        self.assertEqual(
            varieties("Cab Sauv / Merlot"), ("Cabernet Sauvignon", "Merlot")
        )
        self.assertEqual(varieties("Estate Reserve", "CHARDONNAY"), ("Chardonnay",))
        self.assertEqual(varieties("Estate Reserve", "", "Barolo"), ("Nebbiolo",))
        self.assertEqual(varieties("Reserve", "", "Burgundy"), ())

    def test_quick_filters_before_and_after_lookup(self):
        app = AppTest.from_file("app.py", default_timeout=20)
        app.session_state["page"] = "Review"
        app.session_state["menu"] = normalize(
            [
                {
                    "name": name,
                    "section": section,
                    "size": size,
                    "menu_price": 60,
                    "rating": 4,
                }
                for name, section, size in [
                    ("Barolo", "Reds", "Bottle"),
                    ("Pinot Noir", "Reds", "Glass"),
                    ("Chablis", "Whites", "Bottle"),
                ]
            ]
        )
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(
            app.multiselect(key="preGrapes").options,
            ["Chardonnay", "Nebbiolo", "Pinot Noir"],
        )
        app.multiselect(key="preGrapes").select("Nebbiolo").select("Pinot Noir")
        app.multiselect(key="presection").select("Reds")
        app.text_input(key="predish").set_value("Mushrooms").run()
        self.assertEqual(len(app.dataframe[0].value), 2)
        app.multiselect(key="presize").select("Bottle").run()
        self.assertEqual(app.dataframe[0].value.name.tolist(), ["Barolo"])
        app.checkbox[-1].uncheck().run()
        app.button[-1].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.multiselect(key="postGrapes").options, ["Nebbiolo"])
        self.assertEqual(app.dataframe[-1].value.wine_type.tolist(), ["Nebbiolo"])

    def test_scores_and_local_pairing(self):
        from discovery import enrich_list, food_matches
        from visuals import presentation

        rows = [
            {
                "name": "Cabernet Sauvignon",
                "menu_price": price,
                "rating": 4.1,
                "num_ratings": 400,
                "size": size,
            }
            for price, size in [
                (70, "Bottle"),
                (14, "Glass"),
                (35, "Half bottle"),
                (210, "Bottle"),
                (90, "Flight"),
            ]
        ]
        rows.append({"name": "Chablis", "menu_price": 80})
        df = enrich_list(presentation(normalize(rows)))
        self.assertEqual(df.value_score[:3].nunique(), 1)
        self.assertGreater(df.value_score[0], df.value_score[3])
        self.assertTrue(df.value_score[4:].isna().all())
        self.assertTrue(df.value_score.dropna().between(0, 100).all())
        self.assertEqual(
            df[food_matches(df, "grilled ribeye")].index.tolist(), [0, 1, 2, 3, 4]
        )
        self.assertEqual(df[food_matches(df, "oysters")].index.tolist(), [5])

    def test_map_regions_are_real_boundaries(self):
        import regional

        for row in regional.CENTERS:
            geo = regional.boundaries(row["country"])["objects"]["areas"]["geometries"]
            districts = {f["properties"]["district"] for f in geo}
            self.assertTrue(set(regional.AREAS[row["region"]]) <= districts, row)
            for district in regional.SUBREGIONS.get(row["region"], {}):
                self.assertIn(district, districts)
        self.assertEqual(
            len(regional.boundaries("France")["objects"]["areas"]["geometries"]), 96
        )

    def test_narrower_appellation_within_state(self):
        from regional import identify

        self.assertEqual(
            identify("United States", "California", "", "Napa Valley Cabernet", "", ""),
            ("United States", "Napa Valley"),
        )
        self.assertEqual(
            identify("", "", "", "Rioja Reserva", "", ""),
            ("Spain", "Rioja"),
        )

    def test_precise_and_broad_areas(self):
        from regional import locate, region_map
        from visuals import presentation

        labels = [
            "Pauillac",
            "Barolo",
            "Toscana",
            "Rioja",
            "Priorat",
            "Napa Valley",
            "Sonoma County",
            "Mendoza",
            "Unknown",
        ]
        df = locate(
            presentation(normalize([{"name": v, "menu_price": 80} for v in labels]))
        )
        self.assertEqual(
            df.district.tolist(),
            [
                "Gironde",
                "Cuneo",
                "",
                "",
                "Tarragona",
                "Napa, California",
                "Sonoma, California",
                "Mendoza",
                "",
            ],
        )
        for country in ["Spain", "United States", "France", "Italy"]:
            spec, summary = region_map(df, country)
            self.assertEqual(spec["mark"]["type"], "geoshape")
            self.assertEqual(summary.entries.sum(), df.country.eq(country).sum())
            props = [
                g["properties"]
                for g in spec["data"]["values"]["objects"]["areas"]["geometries"]
            ]
            self.assertEqual(
                sum(g["count"] for g in props),
                int((df.district.ne("") & df.country.eq(country)).sum()),
            )
            if country == "Spain":
                self.assertEqual(sum(g["broader"] == "Rioja" for g in props), 3)

        zoom, _ = region_map(
            df[df.district.eq("Gironde")], "France", district_zoom="Gironde"
        )
        self.assertEqual(zoom["params"][0]["select"]["fields"], ["place"])
        features = zoom["data"]["values"]["objects"]["areas"]["geometries"]
        self.assertEqual([g["properties"]["district"] for g in features], ["Gironde"])

    def test_bundle_is_optional_authenticated_and_installed_once(self):
        from contextlib import closing

        from cryptography.fernet import Fernet

        import catalog

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.parquet"
            key = Fernet.generate_key()
            bundle = root / "db.parquet.enc"
            db_path = root / "app.db"
            with closing(catalog.connect(root / "seed.db")) as db, db:
                catalog.save(
                    db,
                    [
                        {
                            "label": "Unique Barolo 2018",
                            "rating": 4.2,
                            "year": "2018",
                            "link": "",
                        }
                    ],
                    "archive",
                )
                catalog.export_snapshot(db, source)
            catalog.encrypt_snapshot(source, bundle, key)
            self.assertNotIn(b"Unique Barolo", bundle.read_bytes())
            settings = {
                "path": root / "missing.parquet",
                "database": db_path,
                "bundle": bundle,
            }
            self.assertFalse(catalog.bootstrap(**settings))
            with self.assertRaises(catalog.BundleError):
                catalog.bootstrap(**settings, key=Fernet.generate_key())
            with closing(catalog.connect(db_path)) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM catalog").fetchone()[0], 0
                )
            self.assertTrue(catalog.bootstrap(**settings, key=key.decode()))
            with patch("catalog.restore") as restore:
                catalog.bootstrap(**settings, key=key.decode())
                restore.assert_not_called()
            with closing(catalog.connect(db_path)) as db:
                self.assertEqual(catalog.find(db, ["barolo"], "2018")[0]["rating"], 4.2)

    def test_snapshot_roundtrip_and_private_storage(self):
        from contextlib import closing

        import pyarrow.parquet as pq

        import catalog

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "wines.parquet"
            with closing(catalog.connect(root / "original.db")) as db, db:
                catalog.save(
                    db,
                    [
                        {
                            "label": "House Wine 2022",
                            "year": "2022",
                            "winery": "House",
                            "rating": 4.2,
                            "country": "Spain",
                            "region": "Priorat",
                            "link": "https://www.vivino.com/en/test/w/123",
                        }
                    ],
                    "Vivino search",
                )
                db.execute("create table searches_v3(query text)")
                catalog.export_snapshot(db, path)
            self.assertNotIn("query", pq.read_schema(path).names)
            with patch("requests.get") as get:
                get.return_value.__enter__.return_value.status_code = 200
                get.return_value.__enter__.return_value.iter_content.return_value = [
                    path.read_bytes()
                ]
                catalog.bootstrap(
                    "https://storage.example/test",
                    "secret",
                    root / "copy.parquet",
                    root / "restored.db",
                )
            with closing(catalog.connect(root / "restored.db")) as db, db:
                self.assertEqual(
                    catalog.find(db, ["House"], "2022")[0]["region"], "Priorat"
                )
                db.execute("update catalog set rating=4.6,fetched=fetched+60")
                catalog.restore(db, path)
                self.assertEqual(
                    db.execute("select rating from catalog").fetchall(), [(4.6,)]
                )
