"""Direct comparable rental valuation engine.

Scores each comparable rental by physical similarity, proximity, property type,
and recency, applies transparent dollar adjustments to normalize each comp to
the subject property, detects statistical outliers, and produces a weighted
rent estimate with confidence bands.
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Optional

from .models import RentalComp, SubjectProperty


PROPERTY_TYPE_FAMILY = {
    "single family": "sfh",
    "single-family": "sfh",
    "sfh": "sfh",
    "house": "sfh",
    "townhouse": "attached",
    "townhome": "attached",
    "rowhouse": "attached",
    "condo": "condo",
    "condominium": "condo",
    "apartment": "apt",
    "multi-family": "multi",
    "multifamily": "multi",
    "duplex": "multi",
    "triplex": "multi",
    "quadplex": "multi",
    "manufactured": "mfg",
}


def normalize_property_type(raw: Optional[str]) -> str:
    if not raw:
        return "Single Family"
    key = raw.strip().lower()
    mapping = {
        "single family": "Single Family",
        "single-family": "Single Family",
        "sfh": "Single Family",
        "house": "Single Family",
        "townhouse": "Townhouse",
        "townhome": "Townhouse",
        "condo": "Condo",
        "condominium": "Condo",
        "apartment": "Apartment",
        "multi-family": "Multi-Family",
        "multifamily": "Multi-Family",
        "duplex": "Multi-Family",
        "triplex": "Multi-Family",
        "quadplex": "Multi-Family",
        "manufactured": "Manufactured",
    }
    return mapping.get(key, raw.strip().title())


def _type_family(prop_type: str) -> str:
    return PROPERTY_TYPE_FAMILY.get(prop_type.strip().lower(), "other")


def _type_match_factor(subject_type: str, comp_type: str) -> float:
    sf = _type_family(subject_type)
    cf = _type_family(comp_type)
    if sf == cf:
        return 1.0
    close_pairs = {
        ("sfh", "attached"),
        ("attached", "condo"),
        ("condo", "apt"),
        ("attached", "multi"),
    }
    if (sf, cf) in close_pairs or (cf, sf) in close_pairs:
        return 0.78
    if ("sfh" in (sf, cf)) and ("apt" in (sf, cf)):
        return 0.45
    return 0.60


def _type_rent_pct_adj(subject_type: str, comp_type: str) -> float:
    """Adjustment applied to comp rent to normalize comp toward subject type."""
    sf = _type_family(subject_type)
    cf = _type_family(comp_type)
    if sf == cf:
        return 0.0
    # Relative rental desirability rank (approximate typical US market premium)
    rank = {"sfh": 0.06, "attached": 0.02, "multi": 0.0, "condo": -0.01, "apt": -0.05, "mfg": -0.08, "other": 0.0}
    diff = rank.get(sf, 0.0) - rank.get(cf, 0.0)
    return max(-0.10, min(0.10, diff))


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two coordinates in miles."""
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def auto_adjustment_rates(comps: list[RentalComp], subject: SubjectProperty) -> dict[str, float]:
    """Derive sensible local dollar adjustment rates from the comp pool."""
    valid_rents = [c.rent for c in comps if c.rent > 0]
    median_rent = statistics.median(valid_rents) if valid_rents else 1800.0
    valid_ppsf = [c.rent / c.square_footage for c in comps if c.rent > 0 and c.square_footage >= 250]
    median_ppsf = statistics.median(valid_ppsf) if valid_ppsf else (median_rent / max(subject.square_footage, 800.0))

    # Incremental value of extra bed/bath/sqft is lower than average per-unit rent
    bed_adj = round(max(125.0, min(500.0, median_rent * 0.11)), -1)
    bath_adj = round(max(60.0, min(275.0, median_rent * 0.055)), -1)
    # Marginal $/sqft is typically ~28-35% of gross $/sqft once bed/bath are accounted for
    sqft_adj = round(max(0.15, min(1.25, median_ppsf * 0.30)), 2)

    return {
        "bed_adjustment": bed_adj,
        "bath_adjustment": bath_adj,
        "sqft_adjustment": sqft_adj,
    }


def _compute_similarity(subject: SubjectProperty, comp: RentalComp) -> float:
    """Compute a 0..1 similarity score prioritizing direct comps."""
    # Distance decay (0 mi -> 1.0, 0.5 mi -> 0.87, 1.0 mi -> 0.72, 2.0 mi -> 0.44)
    if comp.distance_miles is None:
        dist_score = 0.5
    else:
        dist = max(0.0, comp.distance_miles)
        dist_score = math.exp(-0.36 * (dist ** 1.15))

    # Bedroom match (exact match = 1.0, +/-1 bed = 0.58, +/-2 = 0.25)
    bed_diff = abs((subject.bedrooms or 0) - (comp.bedrooms or 0))
    bed_score = math.exp(-0.55 * bed_diff) if bed_diff <= 3 else 0.12

    # Bathroom match
    bath_diff = abs((subject.bathrooms or 0) - (comp.bathrooms or 0))
    bath_score = math.exp(-0.42 * bath_diff)

    # Square footage match
    subj_sqft = max(subject.square_footage or 1.0, 300.0)
    comp_sqft = max(comp.square_footage or subj_sqft, 300.0)
    sqft_pct_diff = abs(subj_sqft - comp_sqft) / subj_sqft
    sqft_score = math.exp(-2.1 * sqft_pct_diff)

    # Property type match
    type_score = _type_match_factor(subject.property_type, comp.property_type)

    # Recency (0 days -> 1.0, 90 days -> 0.82, 180 days -> 0.67)
    days = max(0, comp.days_old or 0)
    recency_score = math.exp(-0.0022 * days)

    # Year built bonus (soft weight)
    if subject.year_built and comp.year_built:
        age_diff = abs(subject.year_built - comp.year_built)
        age_score = math.exp(-0.015 * min(age_diff, 60))
    else:
        age_score = 0.75

    # Weighted blend
    raw_score = (
        0.26 * dist_score
        + 0.22 * bed_score
        + 0.12 * bath_score
        + 0.16 * sqft_score
        + 0.12 * type_score
        + 0.08 * recency_score
        + 0.04 * age_score
    )

    # Blend gently with provider correlation (e.g. RentCast) when available
    if comp.provider_correlation is not None and 0 < comp.provider_correlation <= 1.0:
        score = 0.70 * raw_score + 0.30 * comp.provider_correlation
    else:
        score = raw_score

    # Slight preference for verified/leased or manual direct comps
    if comp.status.lower() in ("leased", "rented"):
        score = min(1.0, score * 1.04)
    elif comp.source == "manual":
        score = min(1.0, score * 1.05)

    return round(max(0.05, min(0.99, score)), 4)


def analyze_direct_comps(
    subject: SubjectProperty,
    comps: list[RentalComp],
    options: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run direct comp normalization, outlier detection, weighting, and confidence scoring."""
    opts = options or {}
    max_radius = float(opts.get("max_radius_miles", 2.0))
    max_days = int(opts.get("max_days_old", 180))
    include_inactive = bool(opts.get("include_inactive", True))
    excluded_ids = set(opts.get("excluded_comp_ids") or [])

    # Compute missing distances from coordinates if available
    for c in comps:
        if (c.distance_miles is None or c.distance_miles == 0.0) and (
            subject.latitude is not None
            and subject.longitude is not None
            and c.latitude is not None
            and c.longitude is not None
        ):
            c.distance_miles = round(haversine_miles(subject.latitude, subject.longitude, c.latitude, c.longitude), 2)
        c.property_type = normalize_property_type(c.property_type)
        if c.square_footage and c.square_footage > 0:
            c.rent_per_sqft = round(c.rent / c.square_footage, 2)
        else:
            c.rent_per_sqft = 0.0

    # Derive adjustment rates (allow explicit user overrides)
    derived_rates = auto_adjustment_rates(comps, subject)
    bed_rate = float(opts["bed_adjustment"]) if opts.get("bed_adjustment") is not None else derived_rates["bed_adjustment"]
    bath_rate = float(opts["bath_adjustment"]) if opts.get("bath_adjustment") is not None else derived_rates["bath_adjustment"]
    sqft_rate = float(opts["sqft_adjustment"]) if opts.get("sqft_adjustment") is not None else derived_rates["sqft_adjustment"]

    # First pass: score and adjust EVERY comp so even filtered comps show normalized figures
    for c in comps:
        c.is_outlier = False
        c.outlier_reason = ""
        c.filtered_out_reason = ""
        c.weight_pct = 0.0

        bed_diff = (subject.bedrooms or 0) - (c.bedrooms or 0)
        bath_diff = (subject.bathrooms or 0) - (c.bathrooms or 0)
        sqft_diff = 0.0
        if subject.square_footage and c.square_footage:
            raw_sqft_diff = subject.square_footage - c.square_footage
            # Cap sqft adjustment at +/- 600 sqft equivalent to avoid skewing tiny/huge comps
            sqft_diff = max(-600.0, min(600.0, raw_sqft_diff))

        bed_adj = round(bed_diff * bed_rate, 0)
        bath_adj = round(bath_diff * bath_rate, 0)
        sqft_adj = round(sqft_diff * sqft_rate, 0)
        type_adj = round(c.rent * _type_rent_pct_adj(subject.property_type, c.property_type), 0)

        # Light year-built adjustment (0.12% per yr capped at +/- 4%)
        age_adj = 0.0
        if subject.year_built and c.year_built:
            yr_diff = subject.year_built - c.year_built
            age_pct = max(-0.04, min(0.04, yr_diff * 0.0012))
            age_adj = round(c.rent * age_pct, 0)

        total_adj = bed_adj + bath_adj + sqft_adj + type_adj + age_adj
        # Safety cap: total adjustment never exceeds +/- 35% of listed rent
        cap = c.rent * 0.35
        if abs(total_adj) > cap and c.rent > 0:
            scale = cap / abs(total_adj)
            bed_adj = round(bed_adj * scale, 0)
            bath_adj = round(bath_adj * scale, 0)
            sqft_adj = round(sqft_adj * scale, 0)
            type_adj = round(type_adj * scale, 0)
            age_adj = round(age_adj * scale, 0)
            total_adj = bed_adj + bath_adj + sqft_adj + type_adj + age_adj

        c.adjustments = {
            "bedrooms": bed_adj,
            "bathrooms": bath_adj,
            "sqft": sqft_adj,
            "property_type": type_adj,
            "age": age_adj,
        }
        c.total_adjustment = round(total_adj, 0)
        c.adjusted_rent = round(max(250.0, c.rent + total_adj), 0)
        c.similarity_score = _compute_similarity(subject, c)

        # Filter checks (user manual comps bypass radius/days filter unless excluded)
        if c.id in excluded_ids or not c.included:
            c.included = False
            c.filtered_out_reason = "Excluded by user"
        elif c.source != "manual":
            if c.distance_miles is not None and c.distance_miles > max_radius:
                c.filtered_out_reason = f"Beyond {max_radius:.1f} mi radius"
            elif c.days_old > max_days:
                c.filtered_out_reason = f"Older than {max_days} days"
            elif not include_inactive and c.status.lower() == "inactive":
                c.filtered_out_reason = "Inactive listing"

    eligible = [c for c in comps if not c.filtered_out_reason]

    # Detect statistical outliers on adjusted rent using IQR / MAD when we have >= 4 eligible comps
    if len(eligible) >= 4:
        adj_vals = sorted(c.adjusted_rent for c in eligible)
        q1 = _percentile(adj_vals, 0.25)
        q3 = _percentile(adj_vals, 0.75)
        iqr = q3 - q1
        med = statistics.median(adj_vals)
        # Use generous fence so legitimate market variance stays included
        low_fence = min(q1 - 1.65 * iqr, med * 0.72)
        high_fence = max(q3 + 1.65 * iqr, med * 1.28)
        for c in eligible:
            if c.adjusted_rent < low_fence:
                c.is_outlier = True
                c.outlier_reason = "Low outlier vs peer comps"
            elif c.adjusted_rent > high_fence:
                c.is_outlier = True
                c.outlier_reason = "High outlier vs peer comps"

    active_comps = [c for c in eligible if not c.is_outlier]
    # Never leave active pool empty if all were flagged
    if not active_comps and eligible:
        active_comps = eligible

    # Sort all comps: active first, then similarity descending
    comps.sort(key=lambda c: (0 if (not c.filtered_out_reason and not c.is_outlier) else 1, -c.similarity_score))

    if not active_comps:
        return {
            "estimated_rent": 0.0,
            "rent_low": 0.0,
            "rent_high": 0.0,
            "weighted_adjusted_rent": 0.0,
            "median_adjusted_rent": 0.0,
            "median_raw_rent": 0.0,
            "mean_raw_rent": 0.0,
            "rent_per_sqft": 0.0,
            "spread_pct": 0.0,
            "confidence_score": 0,
            "confidence_label": "None",
            "confidence_factors": ["No eligible direct comps matched your current filters."],
            "active_comp_count": 0,
            "total_comp_count": len(comps),
            "outlier_count": 0,
            "avg_distance_miles": 0.0,
            "avg_similarity": 0.0,
            "adjustment_rates": {
                "bed_adjustment": bed_rate,
                "bath_adjustment": bath_rate,
                "sqft_adjustment": sqft_rate,
            },
            "comps": [c.to_dict() for c in comps],
        }

    # Sharpen weights (similarity^2) so the closest direct comps strongly drive rent
    raw_weights = [(c.similarity_score ** 2.2) for c in active_comps]
    w_sum = sum(raw_weights)
    for c, w in zip(active_comps, raw_weights):
        c.weight_pct = round((w / w_sum) * 100.0, 1)

    weighted_adj_rent = sum(c.adjusted_rent * w for c, w in zip(active_comps, raw_weights)) / w_sum
    adj_sorted = sorted(c.adjusted_rent for c in active_comps)
    raw_sorted = sorted(c.rent for c in active_comps)

    med_adj = statistics.median(adj_sorted)
    med_raw = statistics.median(raw_sorted)
    mean_raw = statistics.mean(raw_sorted)

    # Use conservative blend: 75% similarity-weighted adjusted rent + 25% median adjusted rent
    estimated_rent = round(0.75 * weighted_adj_rent + 0.25 * med_adj, -1)

    # Low / High range from weighted spread or P25/P75
    if len(adj_sorted) >= 3:
        p25 = _percentile(adj_sorted, 0.25)
        p75 = _percentile(adj_sorted, 0.75)
        rent_low = round(min(p25, estimated_rent * 0.94), -1)
        rent_high = round(max(p75, estimated_rent * 1.06), -1)
    else:
        rent_low = round(estimated_rent * 0.93, -1)
        rent_high = round(estimated_rent * 1.07, -1)

    spread_pct = round(((rent_high - rent_low) / estimated_rent * 100.0) if estimated_rent > 0 else 0.0, 1)
    std_dev = statistics.pstdev(adj_sorted) if len(adj_sorted) > 1 else 0.0
    cv_pct = (std_dev / med_adj * 100.0) if med_adj > 0 else 0.0

    known_distances = [c.distance_miles for c in active_comps if c.distance_miles is not None]
    avg_dist = sum(known_distances) / len(known_distances) if known_distances else None
    avg_sim = sum(c.similarity_score for c in active_comps) / len(active_comps)
    avg_days = sum(c.days_old for c in active_comps) / len(active_comps)

    # Confidence score (0..100)
    count_pts = min(28.0, len(active_comps) * 4.2)  # Max at ~7+ strong comps
    sim_pts = min(28.0, avg_sim * 33.0)
    dist_pts = 9.0 if avg_dist is None else max(0.0, min(18.0, 18.0 * math.exp(-0.55 * avg_dist)))
    tight_pts = max(0.0, min(16.0, 16.0 - max(0.0, cv_pct - 4.0) * 0.85))
    recency_pts = max(0.0, min(10.0, 10.0 * math.exp(-0.004 * avg_days)))

    confidence = int(round(max(10.0, min(98.0, count_pts + sim_pts + dist_pts + tight_pts + recency_pts))))
    if confidence >= 80:
        conf_label = "High"
    elif confidence >= 62:
        conf_label = "Moderate"
    elif confidence >= 42:
        conf_label = "Fair"
    else:
        conf_label = "Low"

    factors = []
    if len(active_comps) >= 6:
        factors.append(f"Strong sample size ({len(active_comps)} active direct comps)")
    elif len(active_comps) >= 3:
        factors.append(f"Adequate sample size ({len(active_comps)} active direct comps)")
    else:
        factors.append(f"Thin sample ({len(active_comps)} active comp{'s' if len(active_comps) != 1 else ''}) — widen radius or add comps")

    if avg_dist is None:
        factors.append("Proximity unavailable for some or all comps")
    elif avg_dist <= 0.75:
        factors.append(f"Very close proximity ({avg_dist:.2f} mi avg distance)")
    elif avg_dist <= 1.5:
        factors.append(f"Good neighborhood proximity ({avg_dist:.2f} mi avg distance)")
    else:
        factors.append(f"Wider comp spread ({avg_dist:.2f} mi avg distance)")

    if cv_pct <= 8.0:
        factors.append(f"Tight pricing consistency ({cv_pct:.1f}% dispersion)")
    elif cv_pct <= 14.0:
        factors.append(f"Moderate rent dispersion ({cv_pct:.1f}%)")
    else:
        factors.append(f"Wide rent dispersion ({cv_pct:.1f}%) — verify finish level & amenities")

    est_ppsf = round(estimated_rent / subject.square_footage, 2) if subject.square_footage else 0.0
    outlier_count = sum(1 for c in eligible if c.is_outlier)

    return {
        "estimated_rent": estimated_rent,
        "rent_low": rent_low,
        "rent_high": rent_high,
        "weighted_adjusted_rent": round(weighted_adj_rent, 0),
        "median_adjusted_rent": round(med_adj, 0),
        "median_raw_rent": round(med_raw, 0),
        "mean_raw_rent": round(mean_raw, 0),
        "rent_per_sqft": est_ppsf,
        "spread_pct": spread_pct,
        "dispersion_cv_pct": round(cv_pct, 1),
        "confidence_score": confidence,
        "confidence_label": conf_label,
        "confidence_factors": factors,
        "active_comp_count": len(active_comps),
        "total_comp_count": len(comps),
        "outlier_count": outlier_count,
        "avg_distance_miles": round(avg_dist, 2) if avg_dist is not None else None,
        "avg_similarity": round(avg_sim * 100.0, 1),
        "adjustment_rates": {
            "bed_adjustment": bed_rate,
            "bath_adjustment": bath_rate,
            "sqft_adjustment": sqft_rate,
        },
        "comps": [c.to_dict() for c in comps],
    }
