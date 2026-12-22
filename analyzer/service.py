"""High-level orchestration service for analyzing addresses, recomputing scenarios, and parsing CSV comps."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from .comps_engine import analyze_direct_comps, normalize_property_type
from .financials import run_financial_analysis
from .models import DEFAULT_ASSUMPTIONS, MarketContext, RentalComp, SaleComp, SubjectProperty
from .providers import (
    fetch_census_market_context,
    fetch_homeharvest_bundle,
    fetch_rentcast_bundle,
    generate_sample_bundle,
    geocode_address,
    is_homeharvest_available,
)
from .storage import get_settings


def _coerce_subject(data: dict[str, Any]) -> SubjectProperty:
    allowed = SubjectProperty.__dataclass_fields__.keys()
    clean = {k: v for k, v in data.items() if k in allowed}
    if "address" not in clean:
        clean["address"] = clean.get("formatted_address", "")
    return SubjectProperty(**clean)


def _coerce_rental_comp(data: dict[str, Any], idx: int = 0) -> RentalComp:
    allowed = RentalComp.__dataclass_fields__.keys()
    clean = {k: v for k, v in data.items() if k in allowed}
    clean.setdefault("id", f"comp_{idx}_{uuid.uuid4().hex[:6]}")
    clean.setdefault("address", f"Direct Comp #{idx+1}")
    clean["rent"] = float(clean.get("rent") or 0.0)
    clean["bedrooms"] = float(clean.get("bedrooms") or 0.0)
    clean["bathrooms"] = float(clean.get("bathrooms") or 0.0)
    clean["square_footage"] = float(clean.get("square_footage") or 0.0)
    distance = clean.get("distance_miles")
    clean["distance_miles"] = float(distance) if distance is not None and str(distance).strip() else None
    clean["days_old"] = int(clean.get("days_old") or 14)
    clean["property_type"] = normalize_property_type(clean.get("property_type"))
    return RentalComp(**clean)


def _coerce_market(data: dict[str, Any]) -> MarketContext:
    allowed = MarketContext.__dataclass_fields__.keys()
    return MarketContext(**{k: v for k, v in data.items() if k in allowed})


def analyze_address(
    address: str,
    overrides: Optional[dict[str, Any]] = None,
    assumptions: Optional[dict[str, Any]] = None,
    manual_comps: Optional[list[dict[str, Any]]] = None,
    force_demo: bool = False,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """Run a full market analysis using HomeHarvest -> RentCast -> Census + Manual Comps."""
    clean_addr = address.strip()
    if not clean_addr:
        raise ValueError("Please enter a property address.")

    settings = get_settings()
    rc_key = "" if force_demo else settings.get("rentcast_api_key", "")
    census_key = settings.get("census_api_key", "")

    merged_assumptions = dict(DEFAULT_ASSUMPTIONS)
    merged_assumptions.update(settings.get("defaults") or {})
    if assumptions:
        for k, v in assumptions.items():
            if v is not None:
                merged_assumptions[k] = v

    ov = overrides or {}
    notices: list[str] = []
    data_mode = "sample_demo"
    provider_rent = None
    provider_rent_low = None
    provider_rent_high = None

    subject: Optional[SubjectProperty] = None
    rental_comps: list[RentalComp] = []
    sale_comps: list[SaleComp] = []
    market: Optional[MarketContext] = None

    # 1A. Primary Live Provider: HomeHarvest (free, NO API key required!)
    if not force_demo and is_homeharvest_available():
        hh_res = fetch_homeharvest_bundle(
            clean_addr,
            overrides=ov,
            max_radius=float(merged_assumptions.get("max_radius_miles", 2.0)),
            max_days_old=int(merged_assumptions.get("max_days_old", 180)),
            bypass_cache=bypass_cache,
        )
        if hh_res.get("ok"):
            subject = hh_res["subject"]
            rental_comps = hh_res["rental_comps"]
            sale_comps = hh_res["sale_comps"]
            data_mode = "homeharvest_live"
            # Pre-fill real HOA & insurance from HomeHarvest unless caller explicitly supplied them
            if subject.hoa_fee is not None and (not assumptions or assumptions.get("monthly_hoa") is None):
                merged_assumptions["monthly_hoa"] = round(subject.hoa_fee, 0)
            if subject.monthly_insurance is not None and (not assumptions or assumptions.get("annual_insurance") is None):
                merged_assumptions["annual_insurance"] = round(subject.monthly_insurance * 12.0, 0)
            if hh_res.get("errors"):
                notices.extend(hh_res["errors"])
            if not rental_comps:
                notices.append(
                    "HomeHarvest found the property record, but no active/recent rentals were returned in that radius. "
                    "Try increasing the Max Radius slider or adding direct comps manually."
                )
        elif hh_res.get("errors"):
            notices.append("HomeHarvest lookup note: " + "; ".join(hh_res["errors"]))

    # 1B. Optional Live Provider: RentCast API (if key configured & HomeHarvest unavailable/failed)
    if subject is None and rc_key:
        rc_res = fetch_rentcast_bundle(
            clean_addr,
            rc_key,
            overrides=ov,
            max_radius=float(merged_assumptions.get("max_radius_miles", 2.0)),
            max_days_old=int(merged_assumptions.get("max_days_old", 180)),
        )
        if rc_res.get("ok"):
            subject = rc_res["subject"]
            rental_comps = rc_res["rental_comps"]
            sale_comps = rc_res["sale_comps"]
            provider_rent = rc_res.get("provider_rent_estimate")
            provider_rent_low = rc_res.get("provider_rent_low")
            provider_rent_high = rc_res.get("provider_rent_high")
            data_mode = "rentcast_live"
            if rc_res.get("errors"):
                notices.extend(rc_res["errors"])
        else:
            notices.append(
                "RentCast API request failed (" + "; ".join(rc_res.get("errors") or ["unknown error"]) + ")."
            )

    # 2. Geocode & fetch live US Census ACS market stats when a key is configured
    geocoded = None
    if subject and subject.latitude is not None and subject.longitude is not None:
        market = fetch_census_market_context(subject.latitude, subject.longitude, census_api_key=census_key)
    else:
        geocoded = geocode_address(clean_addr)
        if geocoded and geocoded.get("latitude") is not None and geocoded.get("longitude") is not None:
            market = fetch_census_market_context(geocoded["latitude"], geocoded["longitude"], census_api_key=census_key)

    # 3. Handle missing live RentCast provider honestly:
    # Only generate synthetic sample/demo comps when explicitly requested (force_demo=True).
    # For real addresses without a RentCast key, NEVER fabricate fake property specs or fake comps.
    if subject is None and force_demo:
        sample = generate_sample_bundle(clean_addr, geocoded=geocoded, census_ctx=market, overrides=ov)
        subject = sample["subject"]
        rental_comps = sample["rental_comps"]
        sale_comps = sample["sale_comps"]
        market = sample["market"]
        if market.source == "us_census_acs":
            data_mode = "census_plus_sample"
            notices.append(
                "DEMO MODE: Live US Census ACS neighborhood stats loaded. Property specs and direct comps are synthetic sample data."
            )
        else:
            data_mode = "sample_demo"
            notices.append(
                "DEMO MODE: Showing synthetic sample property specs and comps. Do not use these numbers for a real purchase."
            )
    elif subject is None:
        if market is None:
            market = MarketContext()
        city = (geocoded or {}).get("city") or ""
        state = (geocoded or {}).get("state") or ""
        zip_code = (geocoded or {}).get("zip_code") or ""
        county = (geocoded or {}).get("county") or ""
        formatted = (geocoded or {}).get("formatted_address") or clean_addr
        subject = SubjectProperty(
            address=clean_addr,
            formatted_address=formatted,
            city=city,
            state=state,
            zip_code=zip_code,
            county=county,
            latitude=(geocoded or {}).get("latitude"),
            longitude=(geocoded or {}).get("longitude"),
            property_type=normalize_property_type(ov.get("property_type") or "Single Family"),
            bedrooms=float(ov.get("bedrooms") if ov.get("bedrooms") is not None else 3),
            bathrooms=float(ov.get("bathrooms") if ov.get("bathrooms") is not None else 2.0),
            square_footage=float(ov.get("square_footage") if ov.get("square_footage") is not None else 1500),
            year_built=int(ov["year_built"]) if ov.get("year_built") is not None else None,
            purchase_price=float(ov["purchase_price"]) if ov.get("purchase_price") else None,
            source="manual_input_needed",
        )
        rental_comps = []
        sale_comps = []
        if market.source == "us_census_acs":
            data_mode = "live_census_manual_comps"
            notices.append(
                "No live property record or direct comps were returned, and no synthetic property or comp data was added. "
                "US Census ACS neighborhood data below is real. Enter property details or add comps manually."
            )
        else:
            data_mode = "manual_only"
            notices.append(
                "No live property record or direct comps were returned, and no synthetic property or comp data was added. "
                "Enter property details or add comps manually."
            )
            if market.notes:
                notices.append(market.notes)

    # Apply any explicit user overrides for subject property
    if ov.get("purchase_price"):
        subject.purchase_price = float(ov["purchase_price"])
    else:
        subject.purchase_price = float(subject.list_price or 0.0)
    if ov.get("bedrooms") is not None:
        subject.bedrooms = float(ov["bedrooms"])
    if ov.get("bathrooms") is not None:
        subject.bathrooms = float(ov["bathrooms"])
    if ov.get("square_footage") is not None:
        subject.square_footage = float(ov["square_footage"])
    if ov.get("property_type"):
        subject.property_type = normalize_property_type(ov["property_type"])
    if ov.get("year_built") is not None:
        subject.year_built = int(ov["year_built"])
    if ov.get("annual_tax") is not None:
        subject.annual_tax = float(ov["annual_tax"])

    # Attach any manual comps supplied at request time
    if manual_comps:
        for i, mc in enumerate(manual_comps):
            c = _coerce_rental_comp(mc, i)
            c.source = "manual"
            rental_comps.insert(0, c)

    if market is None:
        market = MarketContext()

    comp_analysis = analyze_direct_comps(subject, rental_comps, merged_assumptions)
    financials = run_financial_analysis(subject, comp_analysis, market, merged_assumptions)

    return {
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "data_mode": data_mode,
        "notices": notices,
        "provider_benchmark": {
            "provider": "RentCast AVM" if provider_rent else None,
            "rent": provider_rent,
            "rent_low": provider_rent_low,
            "rent_high": provider_rent_high,
        },
        "subject": subject.to_dict(),
        "market": market.to_dict(),
        "comp_analysis": comp_analysis,
        "sale_comps": [s.to_dict() for s in sale_comps],
        "financials": financials,
    }


def recompute_analysis(payload: dict[str, Any]) -> dict[str, Any]:
    """Re-run direct comp weighting & financial underwriting instantaneously without hitting external APIs."""
    subject = _coerce_subject(payload.get("subject") or {})
    market = _coerce_market(payload.get("market") or {})
    raw_comps = payload.get("comps") or payload.get("comp_analysis", {}).get("comps") or []
    comps = [_coerce_rental_comp(c, i) for i, c in enumerate(raw_comps)]

    settings = get_settings()
    assumptions = dict(DEFAULT_ASSUMPTIONS)
    assumptions.update(settings.get("defaults") or {})
    incoming_assumptions = payload.get("assumptions") or payload.get("financials", {}).get("assumptions") or {}
    for k, v in incoming_assumptions.items():
        if k in assumptions:
            assumptions[k] = v
        elif k == "annual_tax_override" and v is not None:
            assumptions[k] = v
    if payload.get("excluded_comp_ids") is not None:
        assumptions["excluded_comp_ids"] = payload["excluded_comp_ids"]

    comp_analysis = analyze_direct_comps(subject, comps, assumptions)
    financials = run_financial_analysis(subject, comp_analysis, market, assumptions)

    return {
        "analyzed_at": payload.get("analyzed_at") or datetime.now(timezone.utc).isoformat(),
        "data_mode": payload.get("data_mode", "sample_demo"),
        "notices": payload.get("notices", []),
        "provider_benchmark": payload.get("provider_benchmark") or {},
        "subject": subject.to_dict(),
        "market": market.to_dict(),
        "comp_analysis": comp_analysis,
        "sale_comps": payload.get("sale_comps") or [],
        "financials": financials,
    }


def parse_comps_csv(csv_text: str) -> list[dict[str, Any]]:
    """Parse pasted CSV/TSV rental comps with flexible column header names."""
    text = (csv_text or "").strip()
    if not text:
        return []

    first_line = text.splitlines()[0]
    delimiter = "\t" if "\t" in first_line and "," not in first_line else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)

    def _pick(row: dict[str, Any], aliases: list[str], default: Any = None) -> Any:
        norm = {str(k).strip().lower().replace("_", " ").replace("-", " "): v for k, v in row.items() if k is not None}
        for a in aliases:
            if a in norm and str(norm[a]).strip() != "":
                return str(norm[a]).strip()
        return default

    def _num(val: Any, default: float = 0.0) -> float:
        if val is None:
            return default
        s = str(val).replace("$", "").replace(",", "").replace("mi", "").replace("sqft", "").strip()
        try:
            return float(s)
        except ValueError:
            return default

    parsed: list[dict[str, Any]] = []
    for i, row in enumerate(reader):
        rent = _num(_pick(row, ["rent", "monthly rent", "price", "listed rent", "asking rent"]))
        if rent <= 0:
            continue
        addr = _pick(row, ["address", "street", "property", "listing", "name"], f"Imported Comp #{i+1}")
        beds = _num(_pick(row, ["beds", "bed", "bedrooms", "br"]), 3.0)
        baths = _num(_pick(row, ["baths", "bath", "bathrooms", "ba"]), 2.0)
        sqft = _num(_pick(row, ["sqft", "sq ft", "square footage", "square feet", "area", "sf"]), 1400.0)
        dist_raw = _pick(row, ["distance", "dist", "miles", "distance miles"])
        dist = _num(dist_raw) if dist_raw is not None else None
        days = int(_num(_pick(row, ["days old", "age", "days", "days on market", "dom"]), 14))
        ptype = _pick(row, ["type", "property type", "home type"], "Single Family")
        status = _pick(row, ["status", "listing status"], "Manual")
        notes = _pick(row, ["notes", "comment", "url", "link"], "")

        parsed.append({
            "id": f"manual_{uuid.uuid4().hex[:8]}",
            "address": addr,
            "rent": rent,
            "bedrooms": beds,
            "bathrooms": baths,
            "square_footage": sqft,
            "property_type": normalize_property_type(ptype),
            "distance_miles": round(dist, 2) if dist is not None else None,
            "status": status,
            "days_old": max(1, days),
            "source": "manual",
            "included": True,
            "notes": notes,
        })
    return parsed
