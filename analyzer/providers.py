"""Data providers: RentCast API v1, US Census Geocoder + ACS 5-year, OSM Nominatim, and Sample Demo data."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Optional

from .comps_engine import haversine_miles, normalize_property_type
from .models import MarketContext, RentalComp, SaleComp, SubjectProperty
from .storage import get_cached, set_cached

USER_AGENT = "RentalMarketAnalyzer/1.0 (local underwriting app)"


def _http_get_json(url: str, headers: Optional[dict[str, str]] = None, timeout: int = 12) -> tuple[Optional[Any], Optional[str]]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw), None
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:260]
            detail = f" ({body})" if body else ""
        except Exception:
            pass
        return None, f"HTTP {e.code}{detail}"
    except Exception as e:
        return None, str(e)


def _parse_days_old(iso_date: Optional[str], fallback: int = 30) -> int:
    if not iso_date:
        return fallback
    try:
        clean = iso_date.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (datetime.now(timezone.utc) - dt).days
        return max(1, min(999, delta))
    except Exception:
        return fallback


# ---------------------------------------------------------------------------
# US Census Geocoder + ACS 5-Year API (keyless!)
# ---------------------------------------------------------------------------

def geocode_address(address: str) -> Optional[dict[str, Any]]:
    """Try US Census Geocoder first, then OpenStreetMap Nominatim."""
    cached = get_cached("geocode", address, max_age_seconds=86400 * 30)
    if cached:
        return cached

    # 1. US Census one-line address geocoder
    params = urllib.parse.urlencode({
        "address": address,
        "benchmark": "Public_AR_Current",
        "format": "json",
    })
    data, err = _http_get_json(f"https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?{params}", timeout=10)
    if data and not err:
        matches = data.get("result", {}).get("addressMatches", [])
        if matches:
            m = matches[0]
            comps = m.get("addressComponents", {})
            out = {
                "formatted_address": m.get("matchedAddress", address),
                "latitude": float(m["coordinates"]["y"]),
                "longitude": float(m["coordinates"]["x"]),
                "city": comps.get("city", "").title(),
                "state": comps.get("state", "").upper(),
                "zip_code": comps.get("zip", ""),
                "source": "census_geocoder",
            }
            set_cached("geocode", address, out)
            return out

    # 2. Nominatim fallback
    nom_params = urllib.parse.urlencode({
        "q": address,
        "format": "json",
        "addressdetails": 1,
        "limit": 1,
    })
    nom_data, nom_err = _http_get_json(f"https://nominatim.openstreetmap.org/search?{nom_params}", timeout=10)
    if isinstance(nom_data, list) and nom_data and not nom_err:
        m = nom_data[0]
        addr = m.get("address", {})
        city = addr.get("city") or addr.get("town") or addr.get("village") or ""
        out = {
            "formatted_address": address,
            "latitude": float(m["lat"]),
            "longitude": float(m["lon"]),
            "city": city,
            "state": addr.get("ISO3166-2-lvl4", "").replace("US-", "") or addr.get("state", ""),
            "zip_code": addr.get("postcode", ""),
            "county": addr.get("county", ""),
            "source": "nominatim",
        }
        set_cached("geocode", address, out)
        return out

    return None


def fetch_census_market_context(lat: float, lon: float, census_api_key: str = "") -> MarketContext:
    """Fetch tract-level (with county fallback) US Census ACS 5-year housing & income stats."""
    key_str = f"{lat:.4f},{lon:.4f}"
    cached = get_cached("census_acs", key_str, max_age_seconds=86400 * 30)
    if cached:
        return MarketContext(**cached)
    if not census_api_key.strip():
        return MarketContext(
            notes="A Census API key is required for ACS neighborhood statistics, but none is configured on the server."
        )

    geo_params = urllib.parse.urlencode({
        "x": lon,
        "y": lat,
        "benchmark": "Public_AR_Current",
        "vintage": "Current_Current",
        "format": "json",
    })
    geo_data, err = _http_get_json(
        f"https://geocoding.geo.census.gov/geocoder/geographies/coordinates?{geo_params}",
        timeout=10,
    )
    if not geo_data or err:
        return MarketContext(notes=f"Census geography lookup unavailable ({err or 'no response'}).")

    geogs = geo_data.get("result", {}).get("geographies", {})
    tracts = geogs.get("Census Tracts") or []
    counties = geogs.get("Counties") or []
    if not tracts and not counties:
        return MarketContext(notes="Coordinates did not map to a US Census tract.")

    t = tracts[0] if tracts else counties[0]
    state_fips = str(t.get("STATE", ""))
    county_fips = str(t.get("COUNTY", ""))
    tract = str(t.get("TRACT", "")) if tracts else ""
    geo_name = t.get("NAME", "")

    variables = "NAME,B25064_001E,B25077_001E,B19013_001E,B25003_001E,B25003_003E,B25004_002E,B25004_003E"

    def _safe_num(val: Any) -> Optional[float]:
        try:
            n = float(val)
            return None if n < -1000 else n
        except (TypeError, ValueError):
            return None

    # Try latest ACS 5-year vintages gracefully
    for year in ("2023", "2022"):
        for geo_level in ("tract", "county"):
            if geo_level == "tract" and not tract:
                continue
            if geo_level == "tract":
                scope = f"&for=tract:{tract}&in=state:{state_fips}%20county:{county_fips}"
            else:
                scope = f"&for=county:{county_fips}&in=state:{state_fips}"
            key_q = f"&key={urllib.parse.quote(census_api_key)}" if census_api_key else ""
            url = f"https://api.census.gov/data/{year}/acs/acs5?get={variables}{scope}{key_q}"
            rows, acs_err = _http_get_json(url, timeout=10)
            if isinstance(rows, list) and len(rows) >= 2 and not acs_err:
                hdr, vals = rows[0], rows[1]
                row = dict(zip(hdr, vals))
                med_rent = _safe_num(row.get("B25064_001E"))
                med_val = _safe_num(row.get("B25077_001E"))
                med_inc = _safe_num(row.get("B19013_001E"))
                tot_occ = _safe_num(row.get("B25003_001E"))
                renter_occ = _safe_num(row.get("B25003_003E"))
                for_rent = _safe_num(row.get("B25004_002E"))
                rented_not_occ = _safe_num(row.get("B25004_003E")) or 0.0

                if med_rent is None and med_inc is None and geo_level == "tract":
                    continue

                renter_share = round((renter_occ / tot_occ) * 100.0, 1) if (renter_occ is not None and tot_occ and tot_occ > 0) else None
                denom = (renter_occ or 0.0) + (for_rent or 0.0) + rented_not_occ
                vac_rate = round((for_rent / denom) * 100.0, 1) if (for_rent is not None and denom > 0) else None

                ctx = MarketContext(
                    geography_name=str(row.get("NAME", geo_name)),
                    state_fips=state_fips,
                    county_fips=county_fips,
                    tract=tract if geo_level == "tract" else "",
                    median_gross_rent=med_rent,
                    median_home_value=med_val,
                    median_household_income=med_inc,
                    total_occupied_units=int(tot_occ) if tot_occ is not None else None,
                    renter_occupied_units=int(renter_occ) if renter_occ is not None else None,
                    renter_share_pct=renter_share,
                    vacant_for_rent_units=int(for_rent) if for_rent is not None else None,
                    rental_vacancy_rate_pct=vac_rate,
                    data_year=f"{year} ACS 5-Year ({geo_level.title()})",
                    source="us_census_acs",
                    notes="Official US Census Bureau ACS 5-year neighborhood statistics.",
                )
                set_cached("census_acs", key_str, ctx.to_dict())
                return ctx

    return MarketContext(
        geography_name=geo_name,
        state_fips=state_fips,
        county_fips=county_fips,
        tract=tract,
        notes="Census tract matched, but ACS 5-year data request was unreachable.",
    )


# ---------------------------------------------------------------------------
# HomeHarvest Live Provider (NO API KEY REQUIRED — Realtor.com/MLS data)
# ---------------------------------------------------------------------------

def is_homeharvest_available() -> bool:
    try:
        import homeharvest  # noqa: F401
        return True
    except ImportError:
        return False


def _clean_val(val: Any) -> Any:
    """Convert pandas NA/NaN/numpy scalars to plain Python types or None."""
    if val is None:
        return None
    if isinstance(val, (list, dict, tuple)):
        return val
    # Check float NaN or pandas NA without importing pandas strictly
    try:
        if val != val:  # NaN != NaN
            return None
    except Exception:
        return None
    # Handle pandas NA / numpy scalars
    type_name = type(val).__name__
    if type_name in ("NAType", "NaTType"):
        return None
    if hasattr(val, "item"):
        try:
            v = val.item()
            if isinstance(v, float) and math.isnan(v):
                return None
            return v
        except Exception:
            pass
    if isinstance(val, str) and val.strip() in ("", "None", "nan", "NaN", "<NA>"):
        return None
    return val


def _hh_float(row: dict[str, Any], key: str) -> Optional[float]:
    v = _clean_val(_hh_value(row, key))
    if v is None:
        return None
    try:
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return None


def _hh_nested(row: dict[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = row
    for part in path:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return _clean_val(value)


def _hh_unit_total(row: dict[str, Any], field: str) -> Optional[float]:
    units = _clean_val(row.get("units"))
    if not isinstance(units, list) or not units:
        return None

    total = 0.0
    for unit in units:
        if not isinstance(unit, dict):
            return None
        description = _clean_val(unit.get("description"))
        if not isinstance(description, dict):
            return None
        value = _clean_val(description.get(field))
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number < 0 or math.isnan(number) or math.isinf(number):
            return None
        total += number
    return total


def _hh_value(row: dict[str, Any], key: str) -> Any:
    if key == "beds":
        unit_beds = _hh_unit_total(row, "beds")
        if unit_beds is not None:
            return unit_beds

    value = _clean_val(row.get(key))
    if value is not None:
        return value

    field_paths: dict[str, tuple[tuple[str, ...], ...]] = {
        "formatted_address": (
            ("location", "address", "formatted_address"),
            ("address", "formatted_address"),
        ),
        "full_street_line": (
            ("location", "address", "line"),
            ("location", "address", "street"),
            ("address", "full_line"),
            ("address", "street"),
        ),
        "street": (("location", "address", "street"), ("address", "street")),
        "city": (("location", "address", "city"), ("address", "city")),
        "state": (("location", "address", "state_code"), ("address", "state")),
        "zip_code": (("location", "address", "postal_code"), ("address", "zip")),
        "latitude": (
            ("location", "address", "coordinate", "lat"),
            ("location", "address", "coordinate", "latitude"),
            ("address", "latitude"),
        ),
        "longitude": (
            ("location", "address", "coordinate", "lon"),
            ("location", "address", "coordinate", "longitude"),
            ("address", "longitude"),
        ),
        "county": (("location", "county"),),
        "style": (
            ("description", "style"),
            ("description", "type"),
            ("description", "name"),
        ),
        "beds": (("description", "beds"),),
        "full_baths": (("description", "baths_full"),),
        "half_baths": (("description", "baths_half"),),
        "sqft": (("description", "sqft"),),
        "lot_sqft": (("description", "lot_sqft"),),
        "year_built": (("description", "year_built"),),
        "property_url": (("href",), ("permalink",)),
        "hoa_fee": (("hoa", "fee"),),
    }
    for path in field_paths.get(key, ()):
        value = _hh_nested(row, path)
        if value is not None:
            return value

    if key == "estimated_value":
        estimates = row.get("current_estimates")
        if isinstance(estimates, list):
            best = next(
                (
                    estimate
                    for estimate in estimates
                    if isinstance(estimate, dict)
                    and (estimate.get("isBestHomeValue") or estimate.get("is_best_home_value"))
                ),
                None,
            )
            if best is None:
                best = next((e for e in estimates if isinstance(e, dict)), None)
            if best is not None:
                return _clean_val(best.get("estimate"))
    return None


def _hh_str(row: dict[str, Any], key: str) -> str:
    value = _clean_val(_hh_value(row, key))
    if value is not None:
        return str(value).strip()
    if key == "formatted_address":
        street = _hh_str(row, "full_street_line") or _hh_str(row, "street")
        locality = ", ".join(part for part in (_hh_str(row, "city"), _hh_str(row, "state")) if part)
        postal_code = _hh_str(row, "zip_code")
        if postal_code:
            locality = f"{locality} {postal_code}".strip()
        return ", ".join(part for part in (street, locality) if part)
    return ""


def _hh_photo(row: dict[str, Any]) -> Optional[str]:
    photo = _clean_val(row.get("primary_photo"))
    if isinstance(photo, dict):
        photo = photo.get("href") or photo.get("url")
    if isinstance(photo, str):
        photo = photo.strip()
        if photo.startswith(("http://", "https://")):
            return photo
    return None


def _hh_style_to_type(style: str) -> str:
    s = (style or "").strip().upper()
    mapping = {
        "SINGLE_FAMILY": "Single Family",
        "TOWNHOMES": "Townhouse",
        "TOWNHOUSE": "Townhouse",
        "CONDOS": "Condo",
        "CONDO": "Condo",
        "CONDO_TOWNHOME": "Townhouse",
        "CONDO_TOWNHOME_ROWHOME_COOP": "Condo",
        "MULTI_FAMILY": "Multi-Family",
        "DUPLEX_TRIPLEX": "Multi-Family",
        "APARTMENT": "Apartment",
        "MOBILE": "Manufactured",
        "MANUFACTURED": "Manufactured",
    }
    return mapping.get(s, normalize_property_type(style.replace("_", " ")))


def _hh_status_label(status: str) -> str:
    s = (status or "").strip().upper()
    if s in ("FOR_RENT", "FOR_SALE"):
        return "Active"
    if s == "PENDING":
        return "Pending"
    if s == "SOLD":
        return "Sold"
    if s == "OFF_MARKET":
        return "Off Market"
    return status.replace("_", " ").title() if status else "Active"


def _df_to_records(df: Any) -> list[dict[str, Any]]:
    if df is None:
        return []
    if isinstance(df, list):
        return df
    try:
        if len(df) == 0:
            return []
        return df.to_dict(orient="records")
    except Exception:
        return []


def _hh_total_baths(row: dict[str, Any]) -> Optional[float]:
    unit_baths = _hh_unit_total(row, "baths")
    if unit_baths is not None:
        return round(unit_baths, 1)

    full = _hh_float(row, "full_baths")
    half = _hh_float(row, "half_baths") or 0.0
    if full is None:
        return None
    return round(full + 0.5 * half, 1)


def _total_baths(row: dict[str, Any], fallback: float = 2.0) -> float:
    total = _hh_total_baths(row)
    return total if total is not None else fallback


def _norm_street_key(addr: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (addr or "").lower().split(",")[0])


def fetch_homeharvest_bundle(
    address: str,
    overrides: Optional[dict[str, Any]] = None,
    max_radius: float = 2.5,
    max_days_old: int = 180,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """Fetch real property record, direct rental comps, and sold comps via HomeHarvest (no API key)."""
    if not is_homeharvest_available():
        return {"ok": False, "errors": ["homeharvest package is not installed in this Python environment."]}

    cache_key = f"v3:{address.strip().lower()}|r={max(2.0, max_radius):.1f}|d={max(180, max_days_old)}"
    if not bypass_cache:
        cached = get_cached("homeharvest_bundle", cache_key, max_age_seconds=86400)
        if cached and cached.get("ok"):
            return {
                "ok": True,
                "subject": SubjectProperty(**cached["subject"]),
                "rental_comps": [RentalComp(**c) for c in cached.get("rental_comps", [])],
                "sale_comps": [SaleComp(**s) for s in cached.get("sale_comps", [])],
                "errors": cached.get("errors", []),
                "from_cache": True,
            }

    from homeharvest import scrape_property

    ov = overrides or {}
    errors: list[str] = []

    # 1. Subject property lookup (extra_property_data=True pulls tax, HOA, insurance, estimated_value, zip_median_rent)
    subj_row: Optional[dict[str, Any]] = None
    try:
        subj_df = scrape_property(
            location=address,
            extra_property_data=True,
            limit=5,
            return_type="raw",
        )
        subj_records = _df_to_records(subj_df)
        if subj_records:
            target_key = _norm_street_key(address)
            subj_row = next(
                (r for r in subj_records if _norm_street_key(_hh_str(r, "formatted_address")) == target_key),
                subj_records[0],
            )
    except Exception as exc:
        errors.append(f"Subject lookup error: {exc}")

    # Fall back to exact matched formatted_address for tighter radius queries if available
    query_loc = _hh_str(subj_row, "formatted_address") if subj_row else address
    if not query_loc:
        query_loc = address

    # 2. Direct rental comps (radius around exact subject address)
    search_radius = max(2.5, float(max_radius))
    search_days = max(180, int(max_days_old))
    rent_records: list[dict[str, Any]] = []
    try:
        rent_df = scrape_property(
            location=query_loc,
            listing_type="for_rent",
            radius=search_radius,
            past_days=search_days,
            limit=50,
            return_type="raw",
        )
        rent_records = _df_to_records(rent_df)
        # If tight radius returned very few rentals, widen slightly once
        if len(rent_records) < 5 and search_radius < 4.5:
            rent_df2 = scrape_property(
                location=query_loc,
                listing_type="for_rent",
                radius=4.5,
                past_days=max(240, search_days),
                limit=50,
                return_type="raw",
            )
            rent_records = _df_to_records(rent_df2) or rent_records
    except Exception as exc:
        errors.append(f"Rental comps error: {exc}")

    # 3. Direct sold comps (valuation check)
    sold_records: list[dict[str, Any]] = []
    try:
        sold_df = scrape_property(
            location=query_loc,
            listing_type="sold",
            radius=min(3.0, search_radius),
            past_days=max(180, search_days),
            limit=25,
            return_type="raw",
        )
        sold_records = _df_to_records(sold_df)
    except Exception as exc:
        errors.append(f"Sold comps error: {exc}")

    if not subj_row and not rent_records and not sold_records:
        return {"ok": False, "errors": errors or ["No property or rental listings found via HomeHarvest."]}

    sr = subj_row or {}
    list_price = _hh_float(sr, "list_price")
    est_value = _hh_float(sr, "estimated_value")
    subject_beds = _hh_float(sr, "beds")
    subject_baths = _hh_total_baths(sr)
    raw_status = _hh_str(sr, "status")
    last_sold_price = _hh_float(sr, "last_sold_price") or _hh_float(sr, "sold_price")
    last_sold_date_raw = _hh_str(sr, "last_sold_date")
    last_sold_date = last_sold_date_raw[:10] if last_sold_date_raw else None
    annual_tax = _hh_float(sr, "tax")
    if annual_tax is None:
        th = _clean_val(sr.get("tax_history"))
        if isinstance(th, list):
            for entry in th:
                if isinstance(entry, dict) and entry.get("tax"):
                    annual_tax = float(entry["tax"])
                    break

    hoa_fee = _hh_float(sr, "hoa_fee")
    monthly_ins = _hh_float(sr, "monthly_home_insurance")
    # Use active list_price as default purchase price when listed for sale, else est_value
    default_price = list_price if (raw_status.upper() in ("FOR_SALE", "PENDING") and list_price) else (est_value or list_price)

    has_bed_count = subject_beds is not None or ov.get("bedrooms") is not None
    has_bath_count = subject_baths is not None or ov.get("bathrooms") is not None
    if subj_row and subject_beds is not None and subject_baths is not None:
        subject_source = "homeharvest_live"
    elif has_bed_count and has_bath_count:
        subject_source = "user_entered"
    else:
        subject_source = "manual_input_needed"

    subject = SubjectProperty(
        address=address,
        formatted_address=_hh_str(sr, "formatted_address") or address,
        city=_hh_str(sr, "city"),
        state=_hh_str(sr, "state"),
        zip_code=_hh_str(sr, "zip_code"),
        county=_hh_str(sr, "county"),
        latitude=_hh_float(sr, "latitude"),
        longitude=_hh_float(sr, "longitude"),
        property_type=normalize_property_type(ov.get("property_type") or _hh_style_to_type(_hh_str(sr, "style"))),
        bedrooms=(
            float(ov["bedrooms"])
            if ov.get("bedrooms") is not None
            else (subject_beds if subject_beds is not None else 3.0)
        ),
        bathrooms=(
            float(ov["bathrooms"])
            if ov.get("bathrooms") is not None
            else (subject_baths if subject_baths is not None else 2.0)
        ),
        square_footage=float(ov["square_footage"]) if ov.get("square_footage") is not None else (_hh_float(sr, "sqft") or 1500.0),
        lot_size=_hh_float(sr, "lot_sqft"),
        year_built=int(ov["year_built"]) if ov.get("year_built") is not None else (int(_hh_float(sr, "year_built")) if _hh_float(sr, "year_built") else None),
        estimated_value=est_value,
        value_low=round(est_value * 0.93, -2) if est_value else None,
        value_high=round(est_value * 1.07, -2) if est_value else None,
        annual_tax=annual_tax,
        last_sale_price=last_sold_price,
        last_sale_date=last_sold_date,
        purchase_price=float(ov["purchase_price"]) if ov.get("purchase_price") else default_price,
        list_price=list_price,
        listing_status=_hh_status_label(raw_status) if raw_status else None,
        hoa_fee=hoa_fee,
        monthly_insurance=monthly_ins,
        property_url=_hh_str(sr, "property_url") or None,
        primary_photo=_hh_photo(sr),
        mls_id=_hh_str(sr, "mls_id") or None,
        zip_median_rent=_hh_float(sr, "zip_median_rent"),
        neighborhood_median_rent=_hh_float(sr, "neighborhood_median_rent"),
        source=subject_source,
    )

    # Parse direct rental comps
    subj_key = _norm_street_key(subject.formatted_address)
    subj_id = _hh_str(sr, "property_id")
    seen_ids: set[str] = set()
    rental_comps: list[RentalComp] = []

    for idx, r in enumerate(rent_records):
        pid = _hh_str(r, "property_id") or _hh_str(r, "formatted_address") or f"hh_rc_{idx}"
        if pid in seen_ids or (subj_id and pid == subj_id):
            continue
        c_addr = _hh_str(r, "formatted_address") or _hh_str(r, "full_street_line")
        if _norm_street_key(c_addr) == subj_key and subj_key:
            continue
        seen_ids.add(pid)

        # Rent price: prefer list_price; for range listings use midpoint only if reasonable
        rent_val = _hh_float(r, "list_price")
        if rent_val is None:
            rmin = _hh_float(r, "list_price_min")
            rmax = _hh_float(r, "list_price_max")
            if rmin and rmax:
                rent_val = round((rmin + rmax) / 2.0, 0)
            else:
                rent_val = rmin or rmax
        if not rent_val or rent_val < 300 or rent_val > 35000:
            continue

        c_lat = _hh_float(r, "latitude")
        c_lon = _hh_float(r, "longitude")
        dist = None
        if subject.latitude is not None and subject.longitude is not None and c_lat is not None and c_lon is not None:
            dist = round(haversine_miles(subject.latitude, subject.longitude, c_lat, c_lon), 2)

        list_date_raw = _hh_str(r, "list_date")
        dom = _hh_float(r, "days_on_mls")
        days_old = int(dom) if (dom is not None and dom > 0) else _parse_days_old(list_date_raw, 21)
        c_sqft = _hh_float(r, "sqft") or subject.square_footage
        c_beds = _hh_float(r, "beds")
        if c_beds is None:
            c_beds = subject.bedrooms
        c_baths = _total_baths(r, subject.bathrooms)
        c_type = _hh_style_to_type(_hh_str(r, "style"))
        c_year = _hh_float(r, "year_built")

        rental_comps.append(
            RentalComp(
                id=f"hh_{pid}",
                address=c_addr or f"Rental Comp #{idx+1}",
                rent=round(rent_val, 0),
                bedrooms=float(c_beds),
                bathrooms=float(c_baths),
                square_footage=float(c_sqft),
                property_type=c_type,
                distance_miles=dist,
                latitude=c_lat,
                longitude=c_lon,
                year_built=int(c_year) if c_year else None,
                status=_hh_status_label(_hh_str(r, "status")),
                listed_date=list_date_raw[:10] if list_date_raw else None,
                days_on_market=int(dom) if dom is not None else None,
                days_old=max(1, min(999, days_old)),
                source="homeharvest_live",
                property_url=_hh_str(r, "property_url") or None,
            )
        )

    # Sort and keep the 25 closest/most-similar-sized comps to keep UI snappy
    if len(rental_comps) > 25:
        rental_comps.sort(
            key=lambda c: (
                0 if c.property_type == subject.property_type else 1,
                abs(c.bedrooms - subject.bedrooms),
                c.distance_miles if c.distance_miles is not None else float("inf"),
            )
        )
        rental_comps = rental_comps[:25]

    # Parse sold comps
    sale_comps: list[SaleComp] = []
    seen_sales: set[str] = set()
    for idx, r in enumerate(sold_records):
        pid = _hh_str(r, "property_id") or f"hh_sc_{idx}"
        if pid in seen_sales or (subj_id and pid == subj_id):
            continue
        c_addr = _hh_str(r, "formatted_address") or _hh_str(r, "full_street_line")
        if _norm_street_key(c_addr) == subj_key and subj_key:
            continue
        seen_sales.add(pid)
        price_val = _hh_float(r, "sold_price") or _hh_float(r, "last_sold_price") or _hh_float(r, "list_price")
        if not price_val or price_val < 20000:
            continue
        c_sqft = _hh_float(r, "sqft") or subject.square_footage
        c_lat = _hh_float(r, "latitude")
        c_lon = _hh_float(r, "longitude")
        dist = None
        if subject.latitude is not None and subject.longitude is not None and c_lat is not None and c_lon is not None:
            dist = round(haversine_miles(subject.latitude, subject.longitude, c_lat, c_lon), 2)
        sd_raw = _hh_str(r, "last_sold_date")
        c_year = _hh_float(r, "year_built")
        sale_comps.append(
            SaleComp(
                id=f"hh_sc_{pid}",
                address=c_addr or f"Sold Comp #{idx+1}",
                price=round(price_val, 0),
                bedrooms=float(_hh_float(r, "beds") or subject.bedrooms),
                bathrooms=_total_baths(r, subject.bathrooms),
                square_footage=float(c_sqft),
                property_type=_hh_style_to_type(_hh_str(r, "style")),
                distance_miles=dist,
                latitude=c_lat,
                longitude=c_lon,
                year_built=int(c_year) if c_year else None,
                status="Sold",
                days_old=_parse_days_old(sd_raw, 60),
                price_per_sqft=round(price_val / c_sqft, 0) if c_sqft > 0 else 0.0,
                property_url=_hh_str(r, "property_url") or None,
                source="homeharvest_live",
            )
        )

    # Sort sale comps prioritizing same property type, beds, and proximity
    sale_comps.sort(
        key=lambda sc: (
            0 if sc.property_type == subject.property_type else 1,
            abs(sc.bedrooms - subject.bedrooms),
            sc.distance_miles if sc.distance_miles is not None else float("inf"),
        )
    )
    sale_comps = sale_comps[:8]

    # Cache serializable payload
    set_cached(
        "homeharvest_bundle",
        cache_key,
        {
            "ok": True,
            "subject": subject.to_dict(),
            "rental_comps": [c.to_dict() for c in rental_comps],
            "sale_comps": [s.to_dict() for s in sale_comps],
            "errors": errors,
        },
    )

    return {
        "ok": True,
        "subject": subject,
        "rental_comps": rental_comps,
        "sale_comps": sale_comps,
        "errors": errors,
        "from_cache": False,
    }


# ---------------------------------------------------------------------------
# RentCast API v1 Provider (optional real property details + direct comps)
# ---------------------------------------------------------------------------

def _rentcast_get(path: str, params: dict[str, Any], api_key: str, cache_provider: str, ttl_days: int = 7) -> tuple[Optional[Any], Optional[str]]:
    clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
    query = urllib.parse.urlencode(clean_params)
    cache_key = f"{path}?{query}"
    cached = get_cached(cache_provider, cache_key, max_age_seconds=86400 * ttl_days)
    if cached is not None:
        return cached, None
    url = f"https://api.rentcast.io{path}?{query}"
    data, err = _http_get_json(url, headers={"X-Api-Key": api_key}, timeout=15)
    if data is not None and not err:
        set_cached(cache_provider, cache_key, data)
    return data, err


def fetch_rentcast_bundle(
    address: str,
    api_key: str,
    overrides: Optional[dict[str, Any]] = None,
    max_radius: float = 2.0,
    max_days_old: int = 180,
) -> dict[str, Any]:
    """Fetch subject property record, direct rental comps, and sale comps from RentCast v1."""
    ov = overrides or {}
    errors: list[str] = []

    # 1. Property record
    prop_raw, prop_err = _rentcast_get("/v1/properties", {"address": address}, api_key, "rentcast_prop", ttl_days=14)
    prop_obj = None
    if isinstance(prop_raw, list) and prop_raw:
        prop_obj = prop_raw[0]
    elif isinstance(prop_raw, dict) and prop_raw.get("id"):
        prop_obj = prop_raw
    elif prop_err:
        errors.append(f"Property lookup: {prop_err}")

    # 2. Long-term rent AVM + direct comparables
    avm_params: dict[str, Any] = {
        "address": address,
        "compCount": 18,
        "maxRadius": max(1.0, max_radius),
        "daysOld": max(30, max_days_old),
    }
    if ov.get("property_type"):
        avm_params["propertyType"] = normalize_property_type(ov["property_type"])
    if ov.get("bedrooms") is not None:
        avm_params["bedrooms"] = ov["bedrooms"]
    if ov.get("bathrooms") is not None:
        avm_params["bathrooms"] = ov["bathrooms"]
    if ov.get("square_footage") is not None:
        avm_params["squareFootage"] = ov["square_footage"]
    if ov.get("year_built") is not None:
        avm_params["yearBuilt"] = ov["year_built"]

    rent_raw, rent_err = _rentcast_get("/v1/avm/rent/long-term", avm_params, api_key, "rentcast_rent", ttl_days=7)
    if rent_err:
        errors.append(f"Rent comps lookup: {rent_err}")

    # 3. Value AVM + sale comparables (optional enrichment)
    val_params = {"address": address, "compCount": 8}
    val_raw, val_err = _rentcast_get("/v1/avm/value", val_params, api_key, "rentcast_value", ttl_days=14)
    if val_err:
        errors.append(f"Value comps lookup: {val_err}")

    if not rent_raw and not prop_obj:
        return {"ok": False, "errors": errors}

    # Build SubjectProperty
    avm_subj = (rent_raw or {}).get("subjectProperty") or {}
    val_subj = (val_raw or {}).get("subjectProperty") or {}
    merged = {}
    for src in (val_subj, avm_subj, prop_obj or {}):
        for k, v in src.items():
            if v is not None and v != "":
                merged[k] = v

    # Extract latest property tax from propertyTaxes dict
    annual_tax = None
    taxes_map = (prop_obj or {}).get("propertyTaxes") or {}
    if isinstance(taxes_map, dict) and taxes_map:
        latest_yr = sorted(taxes_map.keys())[-1]
        tax_entry = taxes_map.get(latest_yr)
        if isinstance(tax_entry, dict) and tax_entry.get("total"):
            annual_tax = float(tax_entry["total"])

    est_value = None
    val_low = None
    val_high = None
    if isinstance(val_raw, dict) and val_raw.get("price"):
        est_value = float(val_raw["price"])
        val_low = float(val_raw.get("priceRangeLow") or est_value * 0.92)
        val_high = float(val_raw.get("priceRangeHigh") or est_value * 1.08)

    subject = SubjectProperty(
        address=address,
        formatted_address=str(merged.get("formattedAddress") or address),
        city=str(merged.get("city") or ""),
        state=str(merged.get("state") or ""),
        zip_code=str(merged.get("zipCode") or ""),
        county=str(merged.get("county") or ""),
        latitude=float(merged["latitude"]) if merged.get("latitude") is not None else None,
        longitude=float(merged["longitude"]) if merged.get("longitude") is not None else None,
        property_type=normalize_property_type(ov.get("property_type") or merged.get("propertyType")),
        bedrooms=float(ov.get("bedrooms") if ov.get("bedrooms") is not None else (merged.get("bedrooms") or 3)),
        bathrooms=float(ov.get("bathrooms") if ov.get("bathrooms") is not None else (merged.get("bathrooms") or 2)),
        square_footage=float(ov.get("square_footage") if ov.get("square_footage") is not None else (merged.get("squareFootage") or 1500)),
        lot_size=float(merged["lotSize"]) if merged.get("lotSize") else None,
        year_built=int(ov.get("year_built") if ov.get("year_built") is not None else merged["yearBuilt"]) if (ov.get("year_built") or merged.get("yearBuilt")) else None,
        estimated_value=est_value,
        value_low=val_low,
        value_high=val_high,
        annual_tax=annual_tax,
        last_sale_price=float(merged["lastSalePrice"]) if merged.get("lastSalePrice") else None,
        last_sale_date=str(merged["lastSaleDate"])[:10] if merged.get("lastSaleDate") else None,
        owner_occupied=bool(merged["ownerOccupied"]) if merged.get("ownerOccupied") is not None else None,
        purchase_price=float(ov["purchase_price"]) if ov.get("purchase_price") else est_value,
        source="rentcast_live",
    )

    # Parse direct rental comps
    rental_comps: list[RentalComp] = []
    for idx, c in enumerate((rent_raw or {}).get("comparables") or []):
        rent_val = c.get("price") or c.get("rent")
        if not rent_val or float(rent_val) <= 0:
            continue
        dist = c.get("distance")
        if dist is None and subject.latitude and subject.longitude and c.get("latitude") and c.get("longitude"):
            dist = haversine_miles(subject.latitude, subject.longitude, float(c["latitude"]), float(c["longitude"]))
        days_old = int(c["daysOld"]) if c.get("daysOld") is not None else _parse_days_old(c.get("lastSeenDate") or c.get("listedDate"))
        status = str(c.get("status") or ("Inactive" if c.get("removedDate") else "Active"))
        rental_comps.append(
            RentalComp(
                id=str(c.get("id") or f"rc_{idx}"),
                address=str(c.get("formattedAddress") or c.get("addressLine1") or f"Comparable #{idx+1}"),
                rent=float(rent_val),
                bedrooms=float(c.get("bedrooms") if c.get("bedrooms") is not None else subject.bedrooms),
                bathrooms=float(c.get("bathrooms") if c.get("bathrooms") is not None else subject.bathrooms),
                square_footage=float(c.get("squareFootage") or subject.square_footage),
                property_type=normalize_property_type(c.get("propertyType") or subject.property_type),
                distance_miles=round(float(dist), 2) if dist is not None else None,
                latitude=float(c["latitude"]) if c.get("latitude") is not None else None,
                longitude=float(c["longitude"]) if c.get("longitude") is not None else None,
                year_built=int(c["yearBuilt"]) if c.get("yearBuilt") else None,
                status=status,
                listed_date=str(c["listedDate"])[:10] if c.get("listedDate") else None,
                removed_date=str(c["removedDate"])[:10] if c.get("removedDate") else None,
                days_on_market=int(c["daysOnMarket"]) if c.get("daysOnMarket") is not None else None,
                days_old=max(1, days_old),
                source="rentcast_live",
                provider_correlation=float(c["correlation"]) if c.get("correlation") is not None else None,
            )
        )

    # Parse sale comps
    sale_comps: list[SaleComp] = []
    for idx, c in enumerate((val_raw or {}).get("comparables") or []):
        price_val = c.get("price")
        if not price_val or float(price_val) <= 0:
            continue
        sqft_val = float(c.get("squareFootage") or subject.square_footage)
        dist = c.get("distance")
        if dist is None and subject.latitude is not None and subject.longitude is not None and c.get("latitude") is not None and c.get("longitude") is not None:
            dist = haversine_miles(subject.latitude, subject.longitude, float(c["latitude"]), float(c["longitude"]))
        sale_comps.append(
            SaleComp(
                id=str(c.get("id") or f"sc_{idx}"),
                address=str(c.get("formattedAddress") or f"Sale Comp #{idx+1}"),
                price=float(price_val),
                bedrooms=float(c.get("bedrooms") if c.get("bedrooms") is not None else subject.bedrooms),
                bathrooms=float(c.get("bathrooms") if c.get("bathrooms") is not None else subject.bathrooms),
                square_footage=sqft_val,
                property_type=normalize_property_type(c.get("propertyType") or subject.property_type),
                distance_miles=round(float(dist), 2) if dist is not None else None,
                latitude=float(c["latitude"]) if c.get("latitude") is not None else None,
                longitude=float(c["longitude"]) if c.get("longitude") is not None else None,
                year_built=int(c["yearBuilt"]) if c.get("yearBuilt") else None,
                status=str(c.get("status") or "Sold"),
                days_old=int(c["daysOld"]) if c.get("daysOld") is not None else _parse_days_old(c.get("lastSeenDate") or c.get("listedDate"), 60),
                correlation=float(c["correlation"]) if c.get("correlation") is not None else None,
                price_per_sqft=round(float(price_val) / sqft_val, 0) if sqft_val > 0 else 0.0,
                source="rentcast_live",
            )
        )

    return {
        "ok": True,
        "subject": subject,
        "rental_comps": rental_comps,
        "sale_comps": sale_comps,
        "provider_rent_estimate": float(rent_raw["rent"]) if isinstance(rent_raw, dict) and rent_raw.get("rent") else None,
        "provider_rent_low": float(rent_raw["rentRangeLow"]) if isinstance(rent_raw, dict) and rent_raw.get("rentRangeLow") else None,
        "provider_rent_high": float(rent_raw["rentRangeHigh"]) if isinstance(rent_raw, dict) and rent_raw.get("rentRangeHigh") else None,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Curated Demo / Sample Provider (clearly labeled as sample data!)
# ---------------------------------------------------------------------------

SAMPLE_MARKETS: list[dict[str, Any]] = [
    {
        "match": ["san antonio", "78244", "grand lake"],
        "formatted_address": "5500 Grand Lake Dr, San Antonio, TX 78244",
        "city": "San Antonio", "state": "TX", "zip_code": "78244", "county": "Bexar",
        "lat": 29.4648, "lon": -98.3627,
        "property_type": "Single Family", "bedrooms": 3, "bathrooms": 2.0, "square_footage": 1480,
        "lot_size": 6800, "year_built": 1998, "estimated_value": 248000, "annual_tax": 4380,
        "last_sale_price": 236000, "last_sale_date": "2023-08-14",
        "base_rent": 1825, "ppsf_sale": 168,
        "streets": ["Walzem Rd", "Woodlake Pkwy", "Meadow Way", "Lakefront Dr", "Crestview Ln", "Pecan Grove", "Briarwood Dr", "Cedar Ridge", "Sunrise Blvd", "Oakcrest Ct"],
        "market": {"median_gross_rent": 1520, "median_home_value": 241000, "median_household_income": 66400, "renter_share_pct": 44.2, "rental_vacancy_rate_pct": 5.8},
    },
    {
        "match": ["columbus", "43214", "clintonville", "high st"],
        "formatted_address": "412 E Como Ave, Columbus, OH 43202",
        "city": "Columbus", "state": "OH", "zip_code": "43202", "county": "Franklin",
        "lat": 40.0217, "lon": -83.0056,
        "property_type": "Single Family", "bedrooms": 3, "bathrooms": 1.5, "square_footage": 1340,
        "lot_size": 5200, "year_built": 1948, "estimated_value": 298000, "annual_tax": 4950,
        "last_sale_price": 272000, "last_sale_date": "2022-05-20",
        "base_rent": 2050, "ppsf_sale": 222,
        "streets": ["Tibet Rd", "Weber Rd", "Calumet St", "Arcadia Ave", "Dunedin Rd", "Maynard Ave", "Glenmawr Ave", "Pacemont Rd", "Clinton St", "Northridge Rd"],
        "market": {"median_gross_rent": 1410, "median_home_value": 284000, "median_household_income": 74800, "renter_share_pct": 51.6, "rental_vacancy_rate_pct": 4.9},
    },
    {
        "match": ["indianapolis", "46220", "broad ripple", "meridian"],
        "formatted_address": "6124 N College Ave, Indianapolis, IN 46220",
        "city": "Indianapolis", "state": "IN", "zip_code": "46220", "county": "Marion",
        "lat": 39.8669, "lon": -86.1456,
        "property_type": "Single Family", "bedrooms": 3, "bathrooms": 2.0, "square_footage": 1420,
        "lot_size": 6100, "year_built": 1956, "estimated_value": 215000, "annual_tax": 2650,
        "last_sale_price": 198000, "last_sale_date": "2023-03-11",
        "base_rent": 1920, "ppsf_sale": 152,
        "streets": ["Guilford Ave", "Carrollton Ave", "Winthrop Ave", "Monon Blvd", "Ferguson St", "Cornell Ave", "Ralston Ave", "Compton St", "Kessler Blvd", "Evanston Ave"],
        "market": {"median_gross_rent": 1340, "median_home_value": 218000, "median_household_income": 69200, "renter_share_pct": 46.8, "rental_vacancy_rate_pct": 5.4},
    },
    {
        "match": ["austin", "78704", "south congress", "barton"],
        "formatted_address": "2108 S 3rd St, Austin, TX 78704",
        "city": "Austin", "state": "TX", "zip_code": "78704", "county": "Travis",
        "lat": 30.2469, "lon": -97.7611,
        "property_type": "Single Family", "bedrooms": 3, "bathrooms": 2.0, "square_footage": 1560,
        "lot_size": 6400, "year_built": 1984, "estimated_value": 595000, "annual_tax": 9850,
        "last_sale_price": 620000, "last_sale_date": "2022-07-08",
        "base_rent": 2950, "ppsf_sale": 381,
        "streets": ["S 5th St", "S 1st St", "Bouldin Ave", "Mary St", "Oltorf St", "Annie St", "Jewell St", "Monroe St", "Brackenridge St", "Gibson St"],
        "market": {"median_gross_rent": 1890, "median_home_value": 565000, "median_household_income": 96500, "renter_share_pct": 56.1, "rental_vacancy_rate_pct": 8.4},
    },
]


def _extract_address_parts(address: str) -> dict[str, str]:
    city, state, zip_code = "", "", ""
    m = re.search(r",\s*([^,]+),\s*([A-Z]{2})\s*(\d{5})?", address, re.IGNORECASE)
    if m:
        city = m.group(1).strip().title()
        state = m.group(2).strip().upper()
        zip_code = (m.group(3) or "").strip()
    return {"city": city, "state": state, "zip_code": zip_code}


def generate_sample_bundle(
    address: str,
    geocoded: Optional[dict[str, Any]] = None,
    census_ctx: Optional[MarketContext] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Generate deterministic, realistic sample comps anchored to the real address/Census metrics."""
    ov = overrides or {}
    lower = address.lower()
    preset = None
    for p in SAMPLE_MARKETS:
        if any(tok in lower for tok in p["match"]):
            preset = p
            break

    seed = int(hashlib.md5(lower.strip().encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)
    parts = _extract_address_parts(address)

    if preset:
        city = geocoded.get("city") if geocoded and geocoded.get("city") else preset["city"]
        state = geocoded.get("state") if geocoded and geocoded.get("state") else preset["state"]
        zip_code = geocoded.get("zip_code") if geocoded and geocoded.get("zip_code") else preset["zip_code"]
        lat = geocoded["latitude"] if geocoded else preset["lat"]
        lon = geocoded["longitude"] if geocoded else preset["lon"]
        formatted = geocoded.get("formatted_address") if geocoded else (address if "," in address else preset["formatted_address"])
        base_beds = float(ov.get("bedrooms") if ov.get("bedrooms") is not None else preset["bedrooms"])
        base_baths = float(ov.get("bathrooms") if ov.get("bathrooms") is not None else preset["bathrooms"])
        base_sqft = float(ov.get("square_footage") if ov.get("square_footage") is not None else preset["square_footage"])
        prop_type = normalize_property_type(ov.get("property_type") or preset["property_type"])
        year_built = int(ov.get("year_built") if ov.get("year_built") is not None else preset["year_built"])
        est_value = float(preset["estimated_value"])
        base_rent = float(preset["base_rent"])
        annual_tax = float(preset["annual_tax"])
        streets = preset["streets"]
        county = preset["county"]
        lot_size = float(preset["lot_size"])
        last_sale_price = float(preset["last_sale_price"])
        last_sale_date = preset["last_sale_date"]
        sample_mkt = preset["market"]
    else:
        city = (geocoded or {}).get("city") or parts["city"] or "Sample City"
        state = (geocoded or {}).get("state") or parts["state"] or "US"
        zip_code = (geocoded or {}).get("zip_code") or parts["zip_code"] or ""
        county = (geocoded or {}).get("county") or ""
        lat = (geocoded or {}).get("latitude") or 39.7684
        lon = (geocoded or {}).get("longitude") or -86.1581
        formatted = (geocoded or {}).get("formatted_address") or address
        base_beds = float(ov.get("bedrooms") if ov.get("bedrooms") is not None else 3)
        base_baths = float(ov.get("bathrooms") if ov.get("bathrooms") is not None else 2.0)
        base_sqft = float(ov.get("square_footage") if ov.get("square_footage") is not None else 1500)
        prop_type = normalize_property_type(ov.get("property_type") or "Single Family")
        year_built = int(ov.get("year_built") if ov.get("year_built") is not None else rng.randint(1965, 2016))

        # Anchor sample comps to real Census ACS figures when available!
        if census_ctx and census_ctx.median_home_value:
            est_value = round(census_ctx.median_home_value * rng.uniform(0.95, 1.12), -3)
        else:
            est_value = round(rng.uniform(240000, 420000), -3)

        if census_ctx and census_ctx.median_gross_rent:
            # SFH typically rents ~18-28% above ACS overall median gross rent (which includes studios/1br apts)
            bed_mult = 0.85 + 0.14 * max(1.0, base_beds - 1.0)
            base_rent = round(census_ctx.median_gross_rent * bed_mult, -1)
        else:
            base_rent = round(est_value * rng.uniform(0.0058, 0.0085), -1)

        annual_tax = round(est_value * 0.0125, -1)
        lot_size = float(rng.randint(4800, 8500))
        last_sale_price = round(est_value * rng.uniform(0.86, 0.98), -3)
        last_sale_date = f"{rng.randint(2020, 2024)}-{rng.randint(1,12):02d}-{rng.randint(10,27):02d}"
        streets = ["Oak Ridge Dr", "Maple Ave", "Cedar Ln", "Parkview Blvd", "Elmwood Ct", "Highland Ter", "Willowbrook Way", "Birch St", "Sycamore Rd", "Valley View Dr"]
        sample_mkt = {
            "median_gross_rent": round(base_rent * 0.82, -1),
            "median_home_value": round(est_value * 0.96, -3),
            "median_household_income": round(base_rent * 12 * 3.1, -2),
            "renter_share_pct": round(rng.uniform(36, 54), 1),
            "rental_vacancy_rate_pct": round(rng.uniform(4.5, 8.2), 1),
        }

    # Adjust sample rent if user overrode beds/baths/sqft on a preset
    if preset:
        bed_d = base_beds - preset["bedrooms"]
        bath_d = base_baths - preset["bathrooms"]
        sqft_d = base_sqft - preset["square_footage"]
        base_rent = max(900.0, base_rent + bed_d * (base_rent * 0.12) + bath_d * (base_rent * 0.05) + sqft_d * 0.25)
        est_value = max(80000.0, est_value + bed_d * 18000 + bath_d * 9000 + sqft_d * 95)

    subject = SubjectProperty(
        address=address,
        formatted_address=formatted,
        city=city,
        state=state,
        zip_code=zip_code,
        county=county,
        latitude=lat,
        longitude=lon,
        property_type=prop_type,
        bedrooms=base_beds,
        bathrooms=base_baths,
        square_footage=base_sqft,
        lot_size=lot_size,
        year_built=year_built,
        estimated_value=round(est_value, -2),
        value_low=round(est_value * 0.93, -2),
        value_high=round(est_value * 1.07, -2),
        annual_tax=round(annual_tax, 0),
        last_sale_price=last_sale_price,
        last_sale_date=last_sale_date,
        owner_occupied=False,
        purchase_price=float(ov["purchase_price"]) if ov.get("purchase_price") else round(est_value, -2),
        source="sample_demo",
    )

    # Generate 10 direct rental comps (mix of exact matches, slight variations, 1 wider comp)
    comp_specs = [
        (0.0, 0.0, -40, prop_type, 0.22, "Leased", 18, 16),
        (0.0, 0.0, 85, prop_type, 0.38, "Active", 11, 14),
        (0.0, 0.5, 130, prop_type, 0.49, "Leased", 34, 21),
        (0.0, -0.5, -110, prop_type, 0.62, "Active", 24, 19),
        (0.0, 0.0, 20, "Townhouse" if prop_type == "Single Family" else prop_type, 0.74, "Leased", 52, 26),
        (1.0, 0.0, 260, prop_type, 0.88, "Active", 19, 22),
        (-1.0, 0.0, -240, prop_type, 1.02, "Leased", 63, 29),
        (0.0, 0.0, 175, prop_type, 1.18, "Inactive", 88, 34),
        (0.0, 0.5, 95, prop_type, 1.36, "Active", 12, 11),
        (1.0, 0.5, 340, prop_type, 1.72, "Inactive", 142, 31),
    ]

    rental_comps: list[RentalComp] = []
    for i, (bd, ba, sq, ctype, dist, status, days_old, dom) in enumerate(comp_specs):
        c_beds = max(1.0, base_beds + bd)
        c_baths = max(1.0, base_baths + ba)
        c_sqft = max(650.0, round(base_sqft + sq, -1))
        bearing = rng.uniform(0, 2 * math.pi)
        # 1 deg lat ~ 69 mi
        d_lat = (dist * math.cos(bearing)) / 69.0
        d_lon = (dist * math.sin(bearing)) / (69.0 * max(0.3, math.cos(math.radians(lat))))
        type_mult = -0.03 if (prop_type == "Single Family" and ctype == "Townhouse") else 0.0
        # Synthesize fair rent reflecting bed/bath/sqft differences + realistic noise
        fair_rent = (
            base_rent
            + (c_beds - base_beds) * (base_rent * 0.11)
            + (c_baths - base_baths) * (base_rent * 0.055)
            + (c_sqft - base_sqft) * (base_rent / max(800.0, base_sqft) * 0.30)
            + base_rent * type_mult
        )
        noise = rng.uniform(-0.055, 0.065)
        comp_rent = round(max(650.0, fair_rent * (1.0 + noise)) / 5.0) * 5.0
        house_num = rng.randint(102, 8890)
        street = streets[i % len(streets)]
        c_addr = f"{house_num} {street}, {city}, {state} {zip_code}".strip()
        rental_comps.append(
            RentalComp(
                id=f"sample_rc_{i+1}",
                address=c_addr,
                rent=float(comp_rent),
                bedrooms=c_beds,
                bathrooms=c_baths,
                square_footage=c_sqft,
                property_type=ctype,
                distance_miles=round(dist, 2),
                latitude=round(lat + d_lat, 6),
                longitude=round(lon + d_lon, 6),
                year_built=year_built + rng.randint(-12, 12),
                status=status,
                days_on_market=dom,
                days_old=days_old,
                source="sample_demo",
                notes="Synthetic demo comp — connect RentCast API key or add real comps to replace.",
            )
        )

    # 4 Sample Sale Comps
    sale_comps: list[SaleComp] = []
    for i in range(4):
        dist = round(0.28 + i * 0.31, 2)
        c_sqft = round(base_sqft + rng.randint(-180, 220), -1)
        c_price = round((est_value / max(800.0, base_sqft)) * c_sqft * rng.uniform(0.94, 1.07), -3)
        bearing = rng.uniform(0, 2 * math.pi)
        d_lat = (dist * math.cos(bearing)) / 69.0
        d_lon = (dist * math.sin(bearing)) / (69.0 * max(0.3, math.cos(math.radians(lat))))
        sale_comps.append(
            SaleComp(
                id=f"sample_sc_{i+1}",
                address=f"{rng.randint(200, 7400)} {streets[(i+3) % len(streets)]}, {city}, {state} {zip_code}".strip(),
                price=float(c_price),
                bedrooms=max(1.0, base_beds + rng.choice([0, 0, 0, 1])),
                bathrooms=max(1.0, base_baths + rng.choice([0, 0, 0.5])),
                square_footage=c_sqft,
                property_type=prop_type,
                distance_miles=dist,
                latitude=round(lat + d_lat, 6),
                longitude=round(lon + d_lon, 6),
                year_built=year_built + rng.randint(-10, 10),
                status="Sold",
                days_old=rng.randint(25, 130),
                correlation=round(rng.uniform(0.84, 0.96), 2),
                price_per_sqft=round(c_price / c_sqft, 0),
                source="sample_demo",
            )
        )

    if not census_ctx or census_ctx.source == "unavailable":
        market = MarketContext(
            geography_name=f"{city}, {state} (Sample Baseline)",
            median_gross_rent=sample_mkt["median_gross_rent"],
            median_home_value=sample_mkt["median_home_value"],
            median_household_income=sample_mkt["median_household_income"],
            renter_share_pct=sample_mkt["renter_share_pct"],
            rental_vacancy_rate_pct=sample_mkt["rental_vacancy_rate_pct"],
            data_year="Sample Baseline",
            source="sample_demo",
            notes="Estimated baseline shown because live US Census API could not be reached.",
        )
    else:
        market = census_ctx

    return {
        "ok": True,
        "subject": subject,
        "rental_comps": rental_comps,
        "sale_comps": sale_comps,
        "market": market,
    }
