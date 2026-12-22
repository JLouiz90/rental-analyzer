"""Rental property underwriting, sensitivity, MAO, projections, and verdict engine."""

from __future__ import annotations

from typing import Any, Optional

from .models import DEFAULT_ASSUMPTIONS, MarketContext, SubjectProperty


def monthly_mortgage_payment(principal: float, annual_rate_pct: float, term_years: int) -> float:
    """Standard fixed-rate monthly principal & interest payment."""
    if principal <= 0 or term_years <= 0:
        return 0.0
    r = (annual_rate_pct / 100.0) / 12.0
    n = term_years * 12
    if r <= 0:
        return principal / n
    factor = (1.0 + r) ** n
    return principal * (r * factor) / (factor - 1.0)


def remaining_loan_balance(principal: float, annual_rate_pct: float, term_years: int, months_paid: int) -> float:
    if principal <= 0 or term_years <= 0:
        return 0.0
    n = term_years * 12
    if months_paid >= n:
        return 0.0
    r = (annual_rate_pct / 100.0) / 12.0
    if r <= 0:
        return principal * (1.0 - months_paid / n)
    factor_n = (1.0 + r) ** n
    factor_p = (1.0 + r) ** months_paid
    return principal * (factor_n - factor_p) / (factor_n - 1.0)


def _compute_cashflow_bundle(
    purchase_price: float,
    monthly_rent: float,
    assumptions: dict[str, Any],
    annual_tax_override: Optional[float] = None,
) -> dict[str, Any]:
    down_pct = max(0.0, min(100.0, float(assumptions["down_payment_pct"])))
    rate_pct = max(0.0, float(assumptions["interest_rate_pct"]))
    term_years = int(assumptions["loan_term_years"])
    closing_pct = max(0.0, float(assumptions["closing_costs_pct"]))
    rehab = max(0.0, float(assumptions["rehab_budget"]))

    down_payment = purchase_price * (down_pct / 100.0)
    loan_amount = max(0.0, purchase_price - down_payment)
    closing_costs = purchase_price * (closing_pct / 100.0)
    total_cash_needed = down_payment + closing_costs + rehab

    pi_monthly = monthly_mortgage_payment(loan_amount, rate_pct, term_years)

    if annual_tax_override is not None and annual_tax_override > 0:
        annual_tax = float(annual_tax_override)
    else:
        tax_rate = float(assumptions["property_tax_rate_pct"])
        annual_tax = purchase_price * (tax_rate / 100.0)
    tax_monthly = annual_tax / 12.0

    insurance_monthly = float(assumptions["annual_insurance"]) / 12.0
    hoa_monthly = float(assumptions["monthly_hoa"])
    utilities_monthly = float(assumptions["monthly_utilities"])

    vacancy_pct = max(0.0, float(assumptions["vacancy_pct"])) / 100.0
    maint_pct = max(0.0, float(assumptions["maintenance_pct"])) / 100.0
    capex_pct = max(0.0, float(assumptions["capex_pct"])) / 100.0
    mgmt_pct = max(0.0, float(assumptions["management_pct"])) / 100.0

    vacancy_monthly = monthly_rent * vacancy_pct
    effective_gross_income = monthly_rent - vacancy_monthly
    maint_monthly = monthly_rent * maint_pct
    capex_monthly = monthly_rent * capex_pct
    mgmt_monthly = effective_gross_income * mgmt_pct

    total_opex_monthly = (
        tax_monthly
        + insurance_monthly
        + hoa_monthly
        + utilities_monthly
        + maint_monthly
        + capex_monthly
        + mgmt_monthly
    )
    noi_monthly = effective_gross_income - total_opex_monthly
    noi_annual = noi_monthly * 12.0

    total_monthly_outflow = total_opex_monthly + vacancy_monthly + pi_monthly
    cash_flow_monthly = noi_monthly - pi_monthly
    cash_flow_annual = cash_flow_monthly * 12.0

    cap_rate_pct = (noi_annual / purchase_price * 100.0) if purchase_price > 0 else 0.0
    coc_pct = (cash_flow_annual / total_cash_needed * 100.0) if total_cash_needed > 0 else 0.0

    # Lender DSCR typically compares EGI (or NOI) to PITIA; show both standard PITIA DSCR and NOI DSCR
    pitia_monthly = pi_monthly + tax_monthly + insurance_monthly + hoa_monthly
    dscr_rent_pitia = (monthly_rent / pitia_monthly) if pitia_monthly > 0 else 9.99
    dscr_noi_pi = (noi_monthly / pi_monthly) if pi_monthly > 0 else 9.99

    grm = (purchase_price / (monthly_rent * 12.0)) if monthly_rent > 0 else 0.0
    one_pct_ratio = (monthly_rent / purchase_price * 100.0) if purchase_price > 0 else 0.0

    # Break-even occupancy: (OpEx excluding variable mgmt + P&I) / (Gross Rent * (1 - mgmt_pct))
    fixed_plus_reserves = tax_monthly + insurance_monthly + hoa_monthly + utilities_monthly + maint_monthly + capex_monthly + pi_monthly
    net_factor = 1.0 - mgmt_pct
    break_even_occ_pct = (fixed_plus_reserves / (monthly_rent * net_factor) * 100.0) if (monthly_rent > 0 and net_factor > 0) else 100.0

    # Operating expense ratio (total OpEx / EGI)
    opex_ratio_pct = (total_opex_monthly / effective_gross_income * 100.0) if effective_gross_income > 0 else 0.0

    return {
        "purchase_price": round(purchase_price, 0),
        "monthly_rent": round(monthly_rent, 0),
        "down_payment": round(down_payment, 0),
        "loan_amount": round(loan_amount, 0),
        "closing_costs": round(closing_costs, 0),
        "rehab_budget": round(rehab, 0),
        "total_cash_needed": round(total_cash_needed, 0),
        "monthly": {
            "gross_rent": round(monthly_rent, 2),
            "vacancy": round(vacancy_monthly, 2),
            "effective_gross_income": round(effective_gross_income, 2),
            "property_tax": round(tax_monthly, 2),
            "insurance": round(insurance_monthly, 2),
            "hoa": round(hoa_monthly, 2),
            "utilities": round(utilities_monthly, 2),
            "maintenance": round(maint_monthly, 2),
            "capex": round(capex_monthly, 2),
            "management": round(mgmt_monthly, 2),
            "total_opex": round(total_opex_monthly, 2),
            "noi": round(noi_monthly, 2),
            "mortgage_pi": round(pi_monthly, 2),
            "pitia": round(pitia_monthly, 2),
            "total_outflow": round(total_monthly_outflow, 2),
            "cash_flow": round(cash_flow_monthly, 2),
        },
        "annual": {
            "gross_rent": round(monthly_rent * 12.0, 0),
            "vacancy": round(vacancy_monthly * 12.0, 0),
            "effective_gross_income": round(effective_gross_income * 12.0, 0),
            "total_opex": round(total_opex_monthly * 12.0, 0),
            "noi": round(noi_annual, 0),
            "debt_service": round(pi_monthly * 12.0, 0),
            "cash_flow": round(cash_flow_annual, 0),
        },
        "kpis": {
            "cap_rate_pct": round(cap_rate_pct, 2),
            "cash_on_cash_pct": round(coc_pct, 2),
            "dscr": round(dscr_rent_pitia, 2),
            "dscr_noi": round(dscr_noi_pi, 2),
            "grm": round(grm, 2),
            "one_percent_ratio_pct": round(one_pct_ratio, 2),
            "passes_one_percent": one_pct_ratio >= 1.0,
            "break_even_occupancy_pct": round(break_even_occ_pct, 1),
            "opex_ratio_pct": round(opex_ratio_pct, 1),
            "price_to_rent_ratio": round(grm, 1),
        },
    }


def _solve_max_offer(
    monthly_rent: float,
    assumptions: dict[str, Any],
    annual_tax_override: Optional[float],
    predicate,
    hi_hint: float,
) -> Optional[float]:
    """Binary search maximum purchase price satisfying a underwriting threshold."""
    if monthly_rent <= 0:
        return None
    lo = 25000.0
    hi = max(150000.0, hi_hint * 1.8)
    if not predicate(_compute_cashflow_bundle(lo, monthly_rent, assumptions, annual_tax_override)):
        return None
    if predicate(_compute_cashflow_bundle(hi, monthly_rent, assumptions, annual_tax_override)):
        return round(hi, -2)
    for _ in range(32):
        mid = (lo + hi) / 2.0
        res = _compute_cashflow_bundle(mid, monthly_rent, assumptions, annual_tax_override)
        if predicate(res):
            lo = mid
        else:
            hi = mid
    return round(lo, -2)


def build_projections(
    base_bundle: dict[str, Any],
    assumptions: dict[str, Any],
    years: int = 10,
) -> list[dict[str, Any]]:
    price = base_bundle["purchase_price"]
    loan = base_bundle["loan_amount"]
    cash_in = base_bundle["total_cash_needed"]
    rate = float(assumptions["interest_rate_pct"])
    term = int(assumptions["loan_term_years"])
    apprec = float(assumptions["annual_appreciation_pct"]) / 100.0
    rent_g = float(assumptions["annual_rent_growth_pct"]) / 100.0
    exp_g = float(assumptions["annual_expense_growth_pct"]) / 100.0
    sell_pct = float(assumptions["selling_costs_pct"]) / 100.0

    start_rent_yr = base_bundle["annual"]["gross_rent"]
    vacancy_rate = float(assumptions["vacancy_pct"]) / 100.0
    fixed_opex_yr = (
        base_bundle["monthly"]["property_tax"]
        + base_bundle["monthly"]["insurance"]
        + base_bundle["monthly"]["hoa"]
        + base_bundle["monthly"]["utilities"]
    ) * 12.0
    var_pct_of_rent = (
        float(assumptions["maintenance_pct"]) / 100.0
        + float(assumptions["capex_pct"]) / 100.0
    )
    mgmt_pct = float(assumptions["management_pct"]) / 100.0
    debt_service_yr = base_bundle["annual"]["debt_service"]

    rows: list[dict[str, Any]] = []
    cum_cf = 0.0

    for yr in range(1, years + 1):
        prop_val = price * ((1.0 + apprec) ** yr)
        gross_rent = start_rent_yr * ((1.0 + rent_g) ** (yr - 1))
        egi = gross_rent * (1.0 - vacancy_rate)
        fixed_exp = fixed_opex_yr * ((1.0 + exp_g) ** (yr - 1))
        var_exp = gross_rent * var_pct_of_rent + egi * mgmt_pct
        noi = egi - (fixed_exp + var_exp)
        cf = noi - debt_service_yr
        cum_cf += cf

        bal = remaining_loan_balance(loan, rate, term, yr * 12)
        equity = prop_val - bal
        net_equity_after_sale = equity - (prop_val * sell_pct)
        principal_paid = loan - bal
        total_return_dollars = net_equity_after_sale + cum_cf - cash_in
        total_roi_pct = (total_return_dollars / cash_in * 100.0) if cash_in > 0 else 0.0

        rows.append({
            "year": yr,
            "property_value": round(prop_val, 0),
            "gross_rent": round(gross_rent, 0),
            "noi": round(noi, 0),
            "annual_cash_flow": round(cf, 0),
            "cumulative_cash_flow": round(cum_cf, 0),
            "loan_balance": round(bal, 0),
            "principal_paydown": round(principal_paid, 0),
            "equity": round(equity, 0),
            "net_proceeds_if_sold": round(net_equity_after_sale, 0),
            "total_wealth_gain": round(total_return_dollars, 0),
            "total_roi_pct": round(total_roi_pct, 1),
        })
    return rows


def compute_verdict(
    base: dict[str, Any],
    comp_summary: dict[str, Any],
    subject: SubjectProperty,
    market: MarketContext,
    assumptions: dict[str, Any],
) -> dict[str, Any]:
    """Produce a transparent 0-100 Buy/Hold/Caution/Pass investment score and narrative."""
    k = base["kpis"]
    cf_m = base["monthly"]["cash_flow"]
    coc = k["cash_on_cash_pct"]
    cap = k["cap_rate_pct"]
    dscr = k["dscr"]
    conf = comp_summary.get("confidence_score", 0)
    est_rent = comp_summary.get("estimated_rent", 0.0)
    active_comps = comp_summary.get("active_comp_count", 0)

    # Do not render a fake Buy/Pass verdict when no direct comps exist yet!
    if active_comps <= 0 or est_rent <= 0:
        return {
            "score": 0,
            "rating": "NEEDS DIRECT COMPS",
            "color": "amber",
            "summary": "Add real direct rental comps (via free RentCast API key in Settings, + Add Direct Comp, or CSV import) to calculate rent, cash flow, and a Buy/Pass verdict.",
            "rent_to_income_pct": None,
            "value_delta_pct": None,
            "breakdown": [
                {"label": "Cash Flow & CoC", "score": 0.0, "max": 30},
                {"label": "DSCR Safety", "score": 0.0, "max": 20},
                {"label": "Cap Rate Yield", "score": 0.0, "max": 20},
                {"label": "Comp Confidence", "score": 0.0, "max": 15},
                {"label": "Value & Affordability", "score": 0.0, "max": 15},
            ],
            "pros": ["Real address matched — ready for live underwriting as soon as direct comps are added."],
            "risks": ["No fake comps were generated. Verify the subject property's actual beds, baths, sq ft, and purchase price before evaluating."],
        }

    target_coc = float(assumptions.get("target_coc_pct", 8.0))
    target_dscr = float(assumptions.get("target_dscr", 1.25))

    # Component scores (sum = 100)
    # 1. Cash Flow & Cash-on-Cash (30 pts)
    if coc >= target_coc + 2:
        cf_score = 30.0
    elif coc >= target_coc:
        cf_score = 25.0 + 5.0 * ((coc - target_coc) / 2.0)
    elif coc >= 4.0:
        cf_score = 15.0 + 10.0 * ((coc - 4.0) / max(1.0, target_coc - 4.0))
    elif coc >= 0.0:
        cf_score = 8.0 + 7.0 * (coc / 4.0)
    else:
        cf_score = max(0.0, 8.0 + coc * 0.9)

    # 2. DSCR Safety (20 pts)
    if dscr >= 1.35:
        dscr_score = 20.0
    elif dscr >= target_dscr:
        dscr_score = 16.0 + 4.0 * ((dscr - target_dscr) / max(0.05, 1.35 - target_dscr))
    elif dscr >= 1.10:
        dscr_score = 10.0 + 6.0 * ((dscr - 1.10) / max(0.05, target_dscr - 1.10))
    elif dscr >= 0.95:
        dscr_score = 4.0 + 6.0 * ((dscr - 0.95) / 0.15)
    else:
        dscr_score = max(0.0, 4.0 * (dscr / 0.95))

    # 3. Cap Rate / Yield Efficiency (20 pts)
    if cap >= 8.0:
        cap_score = 20.0
    elif cap >= 6.5:
        cap_score = 16.0 + 4.0 * ((cap - 6.5) / 1.5)
    elif cap >= 5.0:
        cap_score = 10.0 + 6.0 * ((cap - 5.0) / 1.5)
    elif cap >= 3.5:
        cap_score = 4.0 + 6.0 * ((cap - 3.5) / 1.5)
    else:
        cap_score = max(0.0, cap * 1.1)

    # 4. Direct Comp Confidence (15 pts)
    comp_score = max(0.0, min(15.0, conf * 0.15))

    # 5. Purchase Price vs Estimated Value / Market Affordability (15 pts)
    price_pts = 8.0
    val_delta_pct = None
    if subject.estimated_value and subject.estimated_value > 0 and base["purchase_price"] > 0:
        val_delta_pct = ((base["purchase_price"] - subject.estimated_value) / subject.estimated_value) * 100.0
        if val_delta_pct <= -10:
            price_pts = 11.0
        elif val_delta_pct <= -3:
            price_pts = 9.5
        elif val_delta_pct <= 3:
            price_pts = 7.5
        elif val_delta_pct <= 10:
            price_pts = 4.5
        else:
            price_pts = 2.0
    else:
        price_pts = 6.5

    afford_pts = 3.0
    rent_to_income_pct = None
    if market.median_household_income and market.median_household_income > 0 and est_rent > 0:
        rent_to_income_pct = (est_rent * 12.0 / market.median_household_income) * 100.0
        if rent_to_income_pct <= 28.0:
            afford_pts = 4.0
        elif rent_to_income_pct <= 35.0:
            afford_pts = 2.8
        elif rent_to_income_pct <= 42.0:
            afford_pts = 1.6
        else:
            afford_pts = 0.5

    value_afford_score = min(15.0, price_pts + afford_pts)

    total_score = int(round(max(0.0, min(100.0, cf_score + dscr_score + cap_score + comp_score + value_afford_score))))

    if total_score >= 76:
        rating = "STRONG BUY"
        verdict_color = "green"
        summary = "Direct comps support strong rent coverage with attractive cash-on-cash return and DSCR cushion."
    elif total_score >= 62:
        rating = "CONSIDER BUYING"
        verdict_color = "teal"
        summary = "Viable rental fundamentals; negotiating slightly lower price or optimizing financing strengthens the return."
    elif total_score >= 46:
        rating = "CAUTION / NEGOTIATE"
        verdict_color = "amber"
        summary = "Tight yield at the current purchase price. Look for a price discount, value-add rent upside, or lower rate."
    else:
        rating = "PASS AT THIS PRICE"
        verdict_color = "red"
        summary = "Current price outpaces comp-supported rental income, leading to weak cash flow or negative carry."

    pros: list[str] = []
    risks: list[str] = []

    if cf_m >= 250:
        pros.append(f"Positive cash flow of ${cf_m:,.0f}/mo (${cf_m*12:,.0f}/yr) after full vacancy, CapEx, maintenance & management reserves.")
    elif cf_m > 0:
        pros.append(f"Modestly cash-flow positive at ${cf_m:,.0f}/mo after full reserve budgeting.")
    else:
        risks.append(f"Negative cash flow of -${abs(cf_m):,.0f}/mo at current price and financing terms.")

    if dscr >= target_dscr:
        pros.append(f"Healthy DSCR of {dscr:.2f}x exceeds typical lender minimum ({target_dscr:.2f}x).")
    elif dscr >= 1.0:
        risks.append(f"Thin DSCR of {dscr:.2f}x sits below your {target_dscr:.2f}x target — DSCR lenders may require larger down payment.")
    else:
        risks.append(f"Gross rent does not cover PITIA debt service (DSCR {dscr:.2f}x).")

    if k["passes_one_percent"]:
        pros.append(f"Meets the 1% rule ({k['one_percent_ratio_pct']:.2f}% monthly rent-to-price ratio).")
    elif k["one_percent_ratio_pct"] < 0.72:
        risks.append(f"Low rent-to-price ratio ({k['one_percent_ratio_pct']:.2f}%) — appreciation-dependent market.")

    if val_delta_pct is not None:
        if val_delta_pct <= -4:
            pros.append(f"Purchase price is {abs(val_delta_pct):.1f}% below estimated market value (${subject.estimated_value:,.0f}).")
        elif val_delta_pct >= 5:
            risks.append(f"Purchase price is {val_delta_pct:.1f}% above estimated market value (${subject.estimated_value:,.0f}).")

    if conf >= 75:
        pros.append(f"High direct comp confidence ({conf}/100) from {comp_summary.get('active_comp_count', 0)} nearby rentals.")
    elif conf < 55:
        risks.append(f"Lower comp confidence ({conf}/100) — verify additional active & leased rentals manually before bidding.")

    if rent_to_income_pct is not None:
        if rent_to_income_pct <= 30:
            pros.append(f"Rent is affordable locally ({rent_to_income_pct:.1f}% of area median household income).")
        elif rent_to_income_pct >= 38:
            risks.append(f"Stretched local rent affordability ({rent_to_income_pct:.1f}% of median household income) may limit renewal growth.")

    if market.rental_vacancy_rate_pct is not None:
        vac_src = " per US Census ACS" if market.source == "us_census_acs" else " (baseline estimate)"
        if market.rental_vacancy_rate_pct <= 6.0:
            pros.append(f"Tight local rental vacancy ({market.rental_vacancy_rate_pct:.1f}%{vac_src}).")
        elif market.rental_vacancy_rate_pct >= 9.0:
            risks.append(f"Elevated area rental vacancy ({market.rental_vacancy_rate_pct:.1f}%{vac_src}) — consider higher vacancy buffer.")

    if not pros:
        pros.append("Long-term equity buildup via principal paydown and appreciation can offset tight year-1 yield.")
    if not risks:
        risks.append("Always confirm actual property taxes post-reassessment, insurance quotes, roof/HVAC age, and HOA rental caps.")

    return {
        "score": total_score,
        "rating": rating,
        "color": verdict_color,
        "summary": summary,
        "rent_to_income_pct": round(rent_to_income_pct, 1) if rent_to_income_pct is not None else None,
        "value_delta_pct": round(val_delta_pct, 1) if val_delta_pct is not None else None,
        "breakdown": [
            {"label": "Cash Flow & CoC", "score": round(cf_score, 1), "max": 30},
            {"label": "DSCR Safety", "score": round(dscr_score, 1), "max": 20},
            {"label": "Cap Rate Yield", "score": round(cap_score, 1), "max": 20},
            {"label": "Comp Confidence", "score": round(comp_score, 1), "max": 15},
            {"label": "Value & Affordability", "score": round(value_afford_score, 1), "max": 15},
        ],
        "pros": pros,
        "risks": risks,
    }


def run_financial_analysis(
    subject: SubjectProperty,
    comp_summary: dict[str, Any],
    market: MarketContext,
    raw_assumptions: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    assumptions = dict(DEFAULT_ASSUMPTIONS)
    if raw_assumptions:
        for k, v in raw_assumptions.items():
            if v is not None and k in assumptions:
                assumptions[k] = v

    purchase_price = float(
        subject.purchase_price
        if subject.purchase_price is not None
        else (
            subject.list_price
            if subject.list_price is not None
            else (subject.estimated_value or market.median_home_value or 285000.0)
        )
    )
    est_rent = float(comp_summary.get("estimated_rent") or 0.0)
    rent_low = float(comp_summary.get("rent_low") or est_rent * 0.92)
    rent_high = float(comp_summary.get("rent_high") or est_rent * 1.08)

    tax_override = subject.annual_tax if (subject.annual_tax and subject.annual_tax > 0) else None
    # Note: if user explicitly overrides annual_tax in assumptions, honor it
    if raw_assumptions and raw_assumptions.get("annual_tax_override"):
        tax_override = float(raw_assumptions["annual_tax_override"])

    base = _compute_cashflow_bundle(purchase_price, est_rent, assumptions, tax_override)
    conservative = _compute_cashflow_bundle(purchase_price, rent_low, assumptions, tax_override)
    optimistic = _compute_cashflow_bundle(purchase_price, rent_high, assumptions, tax_override)

    target_coc = float(assumptions["target_coc_pct"])
    target_dscr = float(assumptions["target_dscr"])

    mao_coc = _solve_max_offer(
        est_rent, assumptions, tax_override,
        lambda b: b["kpis"]["cash_on_cash_pct"] >= target_coc,
        purchase_price,
    )
    mao_dscr = _solve_max_offer(
        est_rent, assumptions, tax_override,
        lambda b: b["kpis"]["dscr"] >= target_dscr,
        purchase_price,
    )
    mao_breakeven = _solve_max_offer(
        est_rent, assumptions, tax_override,
        lambda b: b["monthly"]["cash_flow"] >= 0.0,
        purchase_price,
    )
    mao_one_pct = round(est_rent * 100.0, -2) if est_rent > 0 else None

    projections = build_projections(base, assumptions, years=10)
    verdict = compute_verdict(base, comp_summary, subject, market, assumptions)

    # Also compute a clean tax source indicator
    tax_source = "Property record / override" if tax_override else f"Estimated ({assumptions['property_tax_rate_pct']:.2f}% of price)"

    return {
        "assumptions": assumptions,
        "tax_source": tax_source,
        "annual_tax_used": round(tax_override if tax_override else purchase_price * (float(assumptions["property_tax_rate_pct"]) / 100.0), 0),
        "base": base,
        "sensitivity": {
            "conservative": {
                "label": "Conservative (Low Comp)",
                "monthly_rent": conservative["monthly_rent"],
                "cash_flow_monthly": conservative["monthly"]["cash_flow"],
                "cash_on_cash_pct": conservative["kpis"]["cash_on_cash_pct"],
                "cap_rate_pct": conservative["kpis"]["cap_rate_pct"],
                "dscr": conservative["kpis"]["dscr"],
            },
            "target": {
                "label": "Target (Weighted Comps)",
                "monthly_rent": base["monthly_rent"],
                "cash_flow_monthly": base["monthly"]["cash_flow"],
                "cash_on_cash_pct": base["kpis"]["cash_on_cash_pct"],
                "cap_rate_pct": base["kpis"]["cap_rate_pct"],
                "dscr": base["kpis"]["dscr"],
            },
            "optimistic": {
                "label": "Optimistic (High Comp)",
                "monthly_rent": optimistic["monthly_rent"],
                "cash_flow_monthly": optimistic["monthly"]["cash_flow"],
                "cash_on_cash_pct": optimistic["kpis"]["cash_on_cash_pct"],
                "cap_rate_pct": optimistic["kpis"]["cap_rate_pct"],
                "dscr": optimistic["kpis"]["dscr"],
            },
        },
        "max_allowable_offer": {
            "for_target_coc": mao_coc,
            "for_target_dscr": mao_dscr,
            "for_breakeven": mao_breakeven,
            "for_one_percent_rule": mao_one_pct,
        },
        "projections": projections,
        "verdict": verdict,
    }
