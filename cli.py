"""Command-line interface for running rental property market analyses."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from analyzer.service import analyze_address, parse_comps_csv


def _money(v: float) -> str:
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v):,.0f}"


def print_report(report: dict) -> None:
    s = report["subject"]
    ca = report["comp_analysis"]
    f = report["financials"]
    base = f["base"]
    k = base["kpis"]
    v = f["verdict"]
    m = report["market"]
    mao = f["max_allowable_offer"]

    print("=" * 78)
    print(f"  RENTAL MARKET ANALYSIS  |  {v['rating']} (Score: {v['score']}/100)")
    print("=" * 78)
    print(f"Property:   {s.get('formatted_address') or s.get('address')}")
    print(f"Details:    {s.get('property_type')} | {s.get('bedrooms'):g} bd / {s.get('bathrooms'):g} ba | {s.get('square_footage'):,.0f} sqft | Built {s.get('year_built') or 'N/A'}")
    print(f"Data Mode:  {report['data_mode']}")
    for n in report.get("notices") or []:
        print(f"  [!] {n}")

    print("\n--- DIRECT RENTAL COMP VALUATION ---")
    print(f"Estimated Rent:     {_money(ca['estimated_rent'])}/mo  (Range: {_money(ca['rent_low'])} - {_money(ca['rent_high'])})")
    print(f"Weighted Adjusted:  {_money(ca['weighted_adjusted_rent'])}/mo | Median Raw: {_money(ca['median_raw_rent'])}/mo | $/SqFt: ${ca['rent_per_sqft']:.2f}")
    avg_distance = ca["avg_distance_miles"]
    avg_distance_text = f"{avg_distance:.2f} mi" if avg_distance is not None else "unavailable"
    print(f"Confidence:         {ca['confidence_score']}/100 ({ca['confidence_label']}) across {ca['active_comp_count']} active comps (avg distance {avg_distance_text})")
    print(f"Adjustment Rates:   Bed ${_money(ca['adjustment_rates']['bed_adjustment'])[1:]} | Bath ${_money(ca['adjustment_rates']['bath_adjustment'])[1:]} | SqFt ${ca['adjustment_rates']['sqft_adjustment']:.2f}/sf")
    print()
    print(f"{'Address':<34} {'Dist':>5} {'Bd/Ba':>6} {'SqFt':>6} {'Raw':>7} {'Adj':>7} {'AdjRent':>8} {'Wt%':>5}")
    print("-" * 86)
    for c in ca["comps"][:12]:
        flag = "*" if c.get("is_outlier") else ("x" if c.get("filtered_out_reason") else " ")
        bdba = f"{c['bedrooms']:g}/{c['bathrooms']:g}"
        addr = (c["address"][:31] + "...") if len(c["address"]) > 34 else c["address"]
        adj_str = f"{c['total_adjustment']:+.0f}"
        distance = c["distance_miles"]
        distance_text = f"{distance:5.2f}" if distance is not None else "  N/A"
        print(f"{flag}{addr:<33} {distance_text} {bdba:>6} {c['square_footage']:>6.0f} {_money(c['rent']):>7} {adj_str:>7} {_money(c['adjusted_rent']):>8} {c['weight_pct']:>5.1f}")

    print("\n--- DEAL UNDERWRITING & RETURNS ---")
    print(f"Purchase Price:     {_money(base['purchase_price'])}  | Cash Needed: {_money(base['total_cash_needed'])}")
    print(f"Monthly Cash Flow:  {_money(base['monthly']['cash_flow'])}/mo  ({_money(base['annual']['cash_flow'])}/yr)")
    print(f"NOI (Annual):       {_money(base['annual']['noi'])}  | Mortgage P&I: {_money(base['monthly']['mortgage_pi'])}/mo")
    print(f"Cap Rate:           {k['cap_rate_pct']:.2f}%  | Cash-on-Cash: {k['cash_on_cash_pct']:.2f}%  | DSCR: {k['dscr']:.2f}x")
    print(f"1% Rule Ratio:      {k['one_percent_ratio_pct']:.2f}% ({'PASS' if k['passes_one_percent'] else 'BELOW 1%'}) | GRM: {k['grm']:.1f}x")
    print(f"Max Offer Targets:  Breakeven {_money(mao['for_breakeven'] or 0)} | Target CoC {_money(mao['for_target_coc'] or 0)} | 1% Rule {_money(mao['for_one_percent_rule'] or 0)}")

    if m.get("median_gross_rent") or m.get("median_household_income"):
        print(f"\n--- MARKET CONTEXT ({m.get('data_year') or m.get('source')}) ---")
        print(f"Median Gross Rent:  {_money(m['median_gross_rent']) if m.get('median_gross_rent') else 'N/A'} | Median Home Value: {_money(m['median_home_value']) if m.get('median_home_value') else 'N/A'}")
        print(f"Median HH Income:   {_money(m['median_household_income']) if m.get('median_household_income') else 'N/A'} | Renter Share: {m.get('renter_share_pct') or 'N/A'}% | Rental Vacancy: {m.get('rental_vacancy_rate_pct') or 'N/A'}%")

    print("\nVERDICT:", v["summary"])
    print("  Pros:")
    for p in v["pros"]:
        print(f"   + {p}")
    print("  Risks:")
    for r in v["risks"]:
        print(f"   - {r}")
    print("=" * 78)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze an address for rental investment potential using direct comps.")
    parser.add_argument("address", help="Property street address, city, state ZIP")
    parser.add_argument("--price", type=float, default=None, help="Purchase price override")
    parser.add_argument("--beds", type=float, default=None, help="Bedrooms override")
    parser.add_argument("--baths", type=float, default=None, help="Bathrooms override")
    parser.add_argument("--sqft", type=float, default=None, help="Square footage override")
    parser.add_argument("--down", type=float, default=None, help="Down payment percentage (e.g. 20)")
    parser.add_argument("--rate", type=float, default=None, help="Mortgage interest rate percentage (e.g. 6.75)")
    parser.add_argument("--tax", type=float, default=None, help="Annual property tax override ($)")
    parser.add_argument("--radius", type=float, default=None, help="Max comp radius in miles")
    parser.add_argument("--comps-csv", type=str, default=None, help="Path to CSV file of direct rental comps")
    parser.add_argument("--demo", action="store_true", help="Force sample/demo mode")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    args = parser.parse_args()

    overrides = {
        k: v for k, v in {
            "purchase_price": args.price,
            "bedrooms": args.beds,
            "bathrooms": args.baths,
            "square_footage": args.sqft,
            "annual_tax": args.tax,
        }.items() if v is not None
    }
    assumptions = {
        k: v for k, v in {
            "down_payment_pct": args.down,
            "interest_rate_pct": args.rate,
            "max_radius_miles": args.radius,
        }.items() if v is not None
    }
    manual_comps = None
    if args.comps_csv:
        csv_text = Path(args.comps_csv).read_text(encoding="utf-8")
        manual_comps = parse_comps_csv(csv_text)

    try:
        report = analyze_address(
            args.address,
            overrides=overrides,
            assumptions=assumptions,
            manual_comps=manual_comps,
            force_demo=args.demo,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_report(report)


if __name__ == "__main__":
    main()
