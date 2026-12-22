"""Comprehensive unit and integration tests for the Rental Property Market Analyzer."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from analyzer import storage
from analyzer.comps_engine import analyze_direct_comps, haversine_miles
from analyzer.financials import monthly_mortgage_payment, remaining_loan_balance, run_financial_analysis
from analyzer.models import MarketContext, RentalComp, SubjectProperty
from analyzer.providers import fetch_census_market_context, fetch_homeharvest_bundle, fetch_rentcast_bundle
from analyzer.service import analyze_address, parse_comps_csv, recompute_analysis
from server import AnalyzerHandler


class TestHomeHarvestProvider(unittest.TestCase):
    def test_requests_raw_records_and_maps_subject_photo(self) -> None:
        photo_url = "https://images.example.test/property.jpg"
        subject_record = {
            "property_id": "subject-1",
            "formatted_address": "100 Main St, San Antonio, TX 78244",
            "city": "San Antonio",
            "state": "TX",
            "zip_code": "78244",
            "status": "FOR_SALE",
            "style": "SINGLE_FAMILY",
            "beds": 3,
            "full_baths": 2,
            "half_baths": 0,
            "sqft": 1500,
            "estimated_value": 235000,
            "list_price": 235000,
            "primary_photo": {"href": photo_url},
        }

        def scrape_records(location: str, listing_type: str | None = None, **kwargs: object) -> list[dict[str, object]]:
            return [subject_record] if listing_type is None else []

        fake_scrape_property = mock.Mock(side_effect=scrape_records)
        fake_homeharvest = mock.Mock(scrape_property=fake_scrape_property)
        with (
            mock.patch.dict(sys.modules, {"homeharvest": fake_homeharvest}),
            mock.patch("analyzer.providers.get_cached", return_value=None) as get_cached,
            mock.patch("analyzer.providers.set_cached"),
        ):
            result = fetch_homeharvest_bundle("100 Main St, San Antonio, TX 78244")

        self.assertTrue(result["ok"])
        self.assertEqual(result["subject"].primary_photo, photo_url)
        self.assertTrue(get_cached.call_args.args[1].startswith("v3:"))
        self.assertTrue(
            all(call.kwargs["return_type"] == "raw" for call in fake_scrape_property.call_args_list)
        )

    def test_maps_nested_raw_listing_fields_and_sums_unit_counts(self) -> None:
        subject_record = {
            "property_id": "subject-1",
            "status": "OFF_MARKET",
            "list_price": 245000,
            "href": "https://listings.example.test/subject",
            "primary_photo": {"href": "https://images.example.test/subject.jpg"},
            "location": {
                "county": "Bexar County",
                "address": {
                    "line": "100 Main St",
                    "city": "San Antonio",
                    "state_code": "TX",
                    "postal_code": "78244",
                    "coordinate": {"lat": 29.4648, "lon": -98.3627},
                },
            },
            "units": [
                {"description": {"beds": 2, "baths": 1.5}},
                {"description": {"beds": 1, "baths": 1.0}},
            ],
            "description": {
                "type": "SINGLE_FAMILY",
                "beds": 2,
                "baths_full": 1,
                "baths_half": 0,
                "sqft": 1500,
                "year_built": 2000,
            },
            "current_estimates": [{"estimate": 240000, "isBestHomeValue": True}],
        }
        rental_record = {
            "property_id": "rental-1",
            "status": "FOR_RENT",
            "list_price": 1850,
            "href": "https://listings.example.test/rental",
            "list_date": "2025-01-15",
            "location": {
                "address": {
                    "line": "200 Oak St",
                    "city": "San Antonio",
                    "state_code": "TX",
                    "postal_code": "78245",
                    "coordinate": {"lat": 29.4700, "lon": -98.3600},
                },
            },
            "units": [
                {"description": {"beds": 1, "baths": 1.0}},
                {"description": {"beds": 2, "baths": 1.0}},
            ],
            "description": {
                "type": "SINGLE_FAMILY",
                "beds": 2,
                "baths_full": 1,
                "baths_half": 0,
                "sqft": 1450,
                "year_built": 2001,
            },
        }

        def scrape_records(location: str, listing_type: str | None = None, **kwargs: object) -> list[dict[str, object]]:
            if listing_type == "for_rent":
                return [rental_record]
            if listing_type == "sold":
                return []
            return [subject_record]

        fake_homeharvest = mock.Mock(scrape_property=mock.Mock(side_effect=scrape_records))
        with (
            mock.patch.dict(sys.modules, {"homeharvest": fake_homeharvest}),
            mock.patch("analyzer.providers.get_cached", return_value=None),
            mock.patch("analyzer.providers.set_cached"),
        ):
            result = fetch_homeharvest_bundle("100 Main St, San Antonio, TX 78244")
            overridden_result = fetch_homeharvest_bundle(
                "100 Main St, San Antonio, TX 78244",
                overrides={"purchase_price": 260000},
            )

        self.assertTrue(result["ok"])
        subject = result["subject"]
        self.assertEqual(subject.formatted_address, "100 Main St, San Antonio, TX 78244")
        self.assertEqual((subject.city, subject.state, subject.zip_code), ("San Antonio", "TX", "78244"))
        self.assertEqual((subject.latitude, subject.longitude), (29.4648, -98.3627))
        self.assertEqual((subject.bedrooms, subject.bathrooms, subject.square_footage), (3.0, 2.5, 1500.0))
        self.assertEqual(subject.estimated_value, 240000.0)
        self.assertEqual(subject.purchase_price, 245000.0)
        self.assertEqual(overridden_result["subject"].purchase_price, 260000.0)
        self.assertEqual(subject.property_url, "https://listings.example.test/subject")

        subject_record["list_price"] = None
        with (
            mock.patch.dict(sys.modules, {"homeharvest": fake_homeharvest}),
            mock.patch("analyzer.providers.get_cached", return_value=None),
            mock.patch("analyzer.providers.set_cached"),
        ):
            no_list_price_result = fetch_homeharvest_bundle("100 Main St, San Antonio, TX 78244")
        self.assertEqual(no_list_price_result["subject"].purchase_price, 0.0)

        comp = result["rental_comps"][0]
        self.assertEqual(comp.address, "200 Oak St, San Antonio, TX 78245")
        self.assertEqual((comp.bedrooms, comp.bathrooms, comp.square_footage), (3.0, 2.0, 1450.0))
        self.assertGreater(comp.distance_miles, 0)
        self.assertEqual(comp.property_url, "https://listings.example.test/rental")

    def test_marks_missing_multiunit_counts_for_manual_verification(self) -> None:
        record = {
            "property_id": "multifamily-1",
            "description": {
                "type": "MULTI_FAMILY",
                "beds": None,
                "baths_full": None,
                "baths_half": None,
            },
            "units": None,
        }

        def scrape_records(location: str, listing_type: str | None = None, **kwargs: object) -> list[dict[str, object]]:
            return [record] if listing_type is None else []

        fake_homeharvest = mock.Mock(scrape_property=mock.Mock(side_effect=scrape_records))
        with (
            mock.patch.dict(sys.modules, {"homeharvest": fake_homeharvest}),
            mock.patch("analyzer.providers.get_cached", return_value=None),
            mock.patch("analyzer.providers.set_cached"),
        ):
            result = fetch_homeharvest_bundle("145 Walnut St, Corning, NY 14830")
            corrected_result = fetch_homeharvest_bundle(
                "145 Walnut St, Corning, NY 14830",
                overrides={"bedrooms": 4, "bathrooms": 3.5},
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["subject"].source, "manual_input_needed")
        self.assertEqual(corrected_result["subject"].bedrooms, 4)
        self.assertEqual(corrected_result["subject"].bathrooms, 3.5)
        self.assertEqual(corrected_result["subject"].source, "user_entered")


class TestCensusProvider(unittest.TestCase):
    def test_reports_missing_server_key_without_requesting_acs(self) -> None:
        with mock.patch("analyzer.providers.get_cached", return_value=None), mock.patch(
            "analyzer.providers._http_get_json"
        ) as get_json:
            context = fetch_census_market_context(40.0, -75.0)

        self.assertIn("API key is required", context.notes)
        get_json.assert_not_called()

    def test_uses_configured_key_for_acs_market_data(self) -> None:
        geography = {
            "result": {
                "geographies": {
                    "Census Tracts": [{"STATE": "42", "COUNTY": "101", "TRACT": "123456", "NAME": "Test Tract"}],
                    "Counties": [],
                }
            }
        }
        acs_rows = [
            ["NAME", "B25064_001E", "B25077_001E", "B19013_001E", "B25003_001E", "B25003_003E", "B25004_002E", "B25004_003E"],
            ["Test Tract", "1500", "250000", "70000", "100", "60", "10", "5"],
        ]
        with (
            mock.patch("analyzer.providers.get_cached", return_value=None),
            mock.patch("analyzer.providers.set_cached"),
            mock.patch("analyzer.providers._http_get_json", side_effect=[(geography, None), (acs_rows, None)]) as get_json,
        ):
            context = fetch_census_market_context(40.0, -75.0, "test-census-key")

        self.assertEqual(context.source, "us_census_acs")
        self.assertEqual(context.median_gross_rent, 1500.0)
        self.assertIn("key=test-census-key", get_json.call_args_list[1].args[0])


class TestCompsEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.subject = SubjectProperty(
            address="100 Main St, San Antonio, TX 78244",
            latitude=29.4648,
            longitude=-98.3627,
            property_type="Single Family",
            bedrooms=3,
            bathrooms=2.0,
            square_footage=1500,
            year_built=2000,
        )

    def test_exact_match_ranks_highest_and_adjustments_normalize(self) -> None:
        comps = [
            RentalComp(id="exact", address="102 Main St", rent=1850, bedrooms=3, bathrooms=2.0, square_footage=1500, distance_miles=0.15, status="Leased", days_old=12, source="rentcast_live"),
            RentalComp(id="smaller", address="200 Oak St", rent=1620, bedrooms=2, bathrooms=2.0, square_footage=1250, distance_miles=0.45, status="Active", days_old=20, source="rentcast_live"),
            RentalComp(id="larger", address="300 Pine St", rent=2120, bedrooms=4, bathrooms=2.5, square_footage=1850, distance_miles=0.75, status="Active", days_old=28, source="rentcast_live"),
            RentalComp(id="far", address="900 Elm St", rent=1950, bedrooms=3, bathrooms=2.0, square_footage=1520, distance_miles=2.9, status="Active", days_old=15, source="rentcast_live"),
        ]
        res = analyze_direct_comps(self.subject, comps, {"max_radius_miles": 2.0})
        by_id = {c["id"]: c for c in res["comps"]}

        self.assertEqual(res["active_comp_count"], 3)
        self.assertGreater(by_id["exact"]["weight_pct"], by_id["smaller"]["weight_pct"])
        self.assertGreater(by_id["exact"]["weight_pct"], by_id["larger"]["weight_pct"])
        # Smaller comp adjusted UP, larger comp adjusted DOWN
        self.assertGreater(by_id["smaller"]["total_adjustment"], 0)
        self.assertLess(by_id["larger"]["total_adjustment"], 0)
        # Far comp filtered out beyond 2.0 mi
        self.assertIn("2.0 mi", by_id["far"]["filtered_out_reason"])
        self.assertEqual(by_id["far"]["weight_pct"], 0.0)
        self.assertGreaterEqual(res["estimated_rent"], 1750)
        self.assertLessEqual(res["estimated_rent"], 1950)
        self.assertGreaterEqual(res["confidence_score"], 50)

    def test_outlier_detection_flags_extreme_comp(self) -> None:
        comps = [
            RentalComp(id=f"c{i}", address=f"{i} St", rent=1800 + i * 20, bedrooms=3, bathrooms=2, square_footage=1500, distance_miles=0.3 + i * 0.1, days_old=20)
            for i in range(5)
        ]
        comps.append(RentalComp(id="bad", address="99 Luxury St", rent=4200, bedrooms=3, bathrooms=2, square_footage=1500, distance_miles=0.5, days_old=15))
        res = analyze_direct_comps(self.subject, comps)
        by_id = {c["id"]: c for c in res["comps"]}
        self.assertTrue(by_id["bad"]["is_outlier"])
        self.assertEqual(res["outlier_count"], 1)
        self.assertLess(res["estimated_rent"], 2000)

    def test_unknown_distance_is_not_reported_as_zero_or_filtered_out(self) -> None:
        subject = SubjectProperty(address="100 Main St", bedrooms=3, bathrooms=2, square_footage=1500)
        comp = RentalComp(
            id="unknown-distance",
            address="200 Oak St",
            rent=1800,
            bedrooms=3,
            bathrooms=2,
            square_footage=1500,
            source="homeharvest_live",
            days_old=20,
        )

        result = analyze_direct_comps(subject, [comp], {"max_radius_miles": 2.0})

        self.assertEqual(result["active_comp_count"], 1)
        self.assertIsNone(result["avg_distance_miles"])
        self.assertIsNone(result["comps"][0]["distance_miles"])
        self.assertEqual(result["comps"][0]["filtered_out_reason"], "")
        self.assertTrue(any("Proximity unavailable" in factor for factor in result["confidence_factors"]))

    def test_haversine_known_distance(self) -> None:
        # ~1 degree latitude ≈ 69.0 miles
        d = haversine_miles(30.0, -97.0, 31.0, -97.0)
        self.assertAlmostEqual(d, 69.09, delta=0.5)


class TestFinancials(unittest.TestCase):
    def test_mortgage_payment_and_balance(self) -> None:
        # $200,000 at 6.0% for 30 years -> $1,199.10
        pmt = monthly_mortgage_payment(200000, 6.0, 30)
        self.assertAlmostEqual(pmt, 1199.10, places=2)
        self.assertAlmostEqual(remaining_loan_balance(200000, 6.0, 30, 360), 0.0, places=2)
        self.assertLess(remaining_loan_balance(200000, 6.0, 30, 120), 200000)

    def test_underwriting_and_mao(self) -> None:
        subj = SubjectProperty(address="Test", purchase_price=200000, estimated_value=220000, annual_tax=2400)
        comp_sum = {"estimated_rent": 2200.0, "rent_low": 2050.0, "rent_high": 2350.0, "confidence_score": 82, "active_comp_count": 7}
        mkt = MarketContext(median_household_income=72000, rental_vacancy_rate_pct=5.2)
        fin = run_financial_analysis(subj, comp_sum, mkt, {"down_payment_pct": 20, "interest_rate_pct": 6.5})
        base = fin["base"]
        no_price_fin = run_financial_analysis(
            SubjectProperty(address="No Price", purchase_price=0, estimated_value=220000),
            comp_sum,
            mkt,
            {"down_payment_pct": 20, "interest_rate_pct": 6.5},
        )
        self.assertEqual(no_price_fin["base"]["purchase_price"], 0.0)
        self.assertGreater(base["monthly"]["cash_flow"], 0)
        self.assertTrue(base["kpis"]["passes_one_percent"])
        self.assertGreater(base["kpis"]["dscr"], 1.2)
        self.assertEqual(len(fin["projections"]), 10)
        self.assertGreater(fin["projections"][-1]["equity"], fin["projections"][0]["equity"])
        self.assertIn(fin["verdict"]["rating"], ("STRONG BUY", "CONSIDER BUYING"))
        self.assertIsNotNone(fin["max_allowable_offer"]["for_breakeven"])
        self.assertEqual(fin["max_allowable_offer"]["for_one_percent_rule"], 220000)


class TestCsvAndRentCast(unittest.TestCase):
    def test_parse_comps_csv_flexible_headers(self) -> None:
        raw = """Property,Monthly Rent,Beds,Baths,Sq Ft,Miles,Status
101 Oak Dr,"$1,895",3,2,1480,0.35 mi,Leased
102 Pine Ave,$2050,4,2.5,1720,0.62,Active
"""
        parsed = parse_comps_csv(raw)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["rent"], 1895.0)
        self.assertEqual(parsed[0]["distance_miles"], 0.35)
        self.assertEqual(parsed[1]["bedrooms"], 4.0)
        self.assertEqual(parsed[1]["source"], "manual")

    def test_parse_comps_csv_keeps_missing_distance_unknown(self) -> None:
        parsed = parse_comps_csv("address,rent,beds,baths,sqft\n123 Main St,1900,3,2,1500")
        self.assertIsNone(parsed[0]["distance_miles"])

    def test_rentcast_bundle_parsing_mocked(self) -> None:
        fake_prop = [{
            "id": "5500-Grand-Lake-Dr",
            "formattedAddress": "5500 Grand Lake Dr, San Antonio, TX 78244",
            "city": "San Antonio", "state": "TX", "zipCode": "78244",
            "latitude": 29.4648, "longitude": -98.3627,
            "propertyType": "Single Family", "bedrooms": 3, "bathrooms": 2, "squareFootage": 1480, "yearBuilt": 1998,
            "lastSalePrice": 235000, "lastSaleDate": "2024-02-01T00:00:00.000Z",
            "propertyTaxes": {"2024": {"year": 2024, "total": 4065}},
        }]
        fake_rent = {
            "rent": 1840, "rentRangeLow": 1700, "rentRangeHigh": 1980,
            "subjectProperty": fake_prop[0],
            "comparables": [
                {
                    "id": "c1", "formattedAddress": "5510 Grand Lake Dr", "price": 1860,
                    "bedrooms": 3, "bathrooms": 2, "squareFootage": 1500, "propertyType": "Single Family",
                    "distance": 0.14, "correlation": 0.96, "status": "Active", "daysOld": 10,
                    "latitude": 29.4655, "longitude": -98.3612,
                }
            ],
        }
        fake_val = {
            "price": 252000, "priceRangeLow": 238000, "priceRangeHigh": 266000,
            "comparables": [
                {
                    "id": "s1", "formattedAddress": "5520 Grand Lake Dr", "price": 249000,
                    "bedrooms": 3, "bathrooms": 2, "squareFootage": 1490, "distance": 0.2, "daysOld": 45,
                }
            ],
        }

        def fake_get(path, params, api_key, cache_provider, ttl_days=7):
            if path == "/v1/properties":
                return fake_prop, None
            if path == "/v1/avm/rent/long-term":
                return fake_rent, None
            if path == "/v1/avm/value":
                return fake_val, None
            return None, "unknown"

        with mock.patch("analyzer.providers._rentcast_get", side_effect=fake_get):
            res = fetch_rentcast_bundle("5500 Grand Lake Dr, San Antonio, TX 78244", "test-key")
        self.assertTrue(res["ok"])
        self.assertEqual(res["subject"].annual_tax, 4065.0)
        self.assertEqual(res["subject"].estimated_value, 252000.0)
        self.assertEqual(len(res["rental_comps"]), 1)
        self.assertEqual(res["rental_comps"][0].provider_correlation, 0.96)
        self.assertEqual(len(res["sale_comps"]), 1)


class TestHttpServerIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(cls.tmp.name) / "test.db"
        os.environ["QUIET_SERVER"] = "1"
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), AnalyzerHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_full_api_and_static_workflow(self) -> None:
        st, html = self._req("/")
        self.assertEqual(st, 200)
        self.assertIn("RentLens", html)

        st, js = self._req("/app.js")
        self.assertEqual(st, 200)
        self.assertIn("renderCompsRadar", js)

        st, raw = self._req("/api/analyze", "POST", {
            "address": "5500 Grand Lake Dr, San Antonio, TX 78244",
            "overrides": {"purchase_price": 235000},
            "force_demo": True,
        })
        self.assertEqual(st, 200)
        report = json.loads(raw)
        self.assertGreater(report["comp_analysis"]["estimated_rent"], 1000)
        self.assertGreaterEqual(report["comp_analysis"]["active_comp_count"], 5)

        # Recompute with higher down payment -> higher cash flow
        base_cf = report["financials"]["base"]["monthly"]["cash_flow"]
        st, raw2 = self._req("/api/recompute", "POST", {
            **report,
            "assumptions": {**report["financials"]["assumptions"], "down_payment_pct": 35},
        })
        self.assertEqual(st, 200)
        r2 = json.loads(raw2)
        self.assertGreater(r2["financials"]["base"]["monthly"]["cash_flow"], base_cf)

        # Save -> List -> Load -> Delete
        st, saved_raw = self._req("/api/saved", "POST", r2)
        self.assertEqual(st, 201)
        rec_id = json.loads(saved_raw)["id"]

        st, list_raw = self._req("/api/saved")
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(list_raw)["items"]), 1)

        st, got_raw = self._req(f"/api/saved/{rec_id}")
        self.assertEqual(st, 200)
        self.assertIn("San Antonio", json.loads(got_raw)["subject"]["city"])

        st, _ = self._req(f"/api/saved/{rec_id}", "DELETE")
        self.assertEqual(st, 200)

        # CSV parse
        st, csv_raw = self._req("/api/comps/parse-csv", "POST", {
            "csv_text": "address,rent,beds,baths,sqft,distance\n123 Test St,1900,3,2,1500,0.4"
        })
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(csv_raw)["count"], 1)

        # CSV export
        st, exp = self._req("/api/comps/export-csv", "POST", {"comps": report["comp_analysis"]["comps"]})
        self.assertEqual(st, 200)
        self.assertIn("adjusted_rent", exp)

        # Real address without API key, HomeHarvest, or force_demo MUST NOT fabricate fake comps
        with mock.patch("analyzer.service.is_homeharvest_available", return_value=False):
            st, raw_real = self._req("/api/analyze", "POST", {
                "address": "80 Hickory Crse, Ocala, FL 34472",
                "force_demo": False,
            })
        self.assertEqual(st, 200)
        real_rep = json.loads(raw_real)
        self.assertEqual(real_rep["comp_analysis"]["active_comp_count"], 0)
        self.assertEqual(real_rep["financials"]["verdict"]["rating"], "NEEDS DIRECT COMPS")
        self.assertIn(real_rep["data_mode"], ("manual_only", "live_census_manual_comps"))

    def test_public_demo_disables_shared_state_and_forces_sample_data(self) -> None:
        with mock.patch.dict(os.environ, {
            "PUBLIC_DEMO": "true",
            "PUBLIC_DEMO_LIVE_DATA": "",
            "RENTCAST_API_KEY": "must-not-be-used",
            "CENSUS_API_KEY": "must-not-be-used",
        }):
            st, settings_raw = self._req("/api/settings")
            settings = json.loads(settings_raw)
            self.assertEqual(st, 200)
            self.assertTrue(settings["public_demo_mode"])
            self.assertTrue(settings["public_synthetic_mode"])
            self.assertFalse(settings["rentcast_configured"])
            self.assertFalse(settings["census_key_configured"])

            for path, method, body in (
                ("/api/settings", "POST", {"rentcast_api_key": "tester-key"}),
                ("/api/cache/clear", "POST", {}),
                ("/api/saved", "GET", None),
                ("/api/saved", "POST", {}),
                ("/api/saved/example", "DELETE", None),
            ):
                with self.subTest(path=path, method=method):
                    with self.assertRaises(HTTPError) as raised:
                        self._req(path, method, body)
                    self.assertEqual(raised.exception.code, 403)
                    raised.exception.close()

            with mock.patch("server.analyze_address", return_value={"data_mode": "sample_demo"}) as analyze:
                st, _ = self._req("/api/analyze", "POST", {
                    "address": "5500 Grand Lake Dr, San Antonio, TX 78244",
                    "force_demo": False,
                })
            self.assertEqual(st, 200)
            self.assertTrue(analyze.call_args.kwargs["force_demo"])

    def test_public_live_data_keeps_shared_state_disabled_and_allows_lookups(self) -> None:
        with mock.patch.dict(os.environ, {
            "PUBLIC_DEMO": "true",
            "PUBLIC_DEMO_LIVE_DATA": "true",
            "RENTCAST_API_KEY": "must-not-be-used",
            "CENSUS_API_KEY": "test-census-key",
        }):
            st, settings_raw = self._req("/api/settings")
            settings = json.loads(settings_raw)
            self.assertEqual(st, 200)
            self.assertTrue(settings["public_demo_mode"])
            self.assertFalse(settings["public_synthetic_mode"])
            self.assertFalse(settings["rentcast_configured"])
            self.assertTrue(settings["census_key_configured"])
            self.assertNotIn("test-census-key", settings_raw)

            for path, method, body in (
                ("/api/settings", "POST", {"defaults": {"interest_rate_pct": 1}}),
                ("/api/saved", "GET", None),
                ("/api/saved", "POST", {}),
            ):
                with self.subTest(path=path, method=method):
                    with self.assertRaises(HTTPError) as raised:
                        self._req(path, method, body)
                    self.assertEqual(raised.exception.code, 403)
                    raised.exception.close()

            with mock.patch("server.analyze_address", return_value={"data_mode": "homeharvest_live"}) as analyze:
                st, _ = self._req("/api/analyze", "POST", {
                    "address": "100 Main St, San Antonio, TX 78244",
                    "force_demo": False,
                })
            self.assertEqual(st, 200)
            self.assertFalse(analyze.call_args.kwargs["force_demo"])


if __name__ == "__main__":
    unittest.main()
