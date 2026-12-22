# Rental Property Market Analyzer

An interactive rental property underwriting tool that takes a U.S. street address, analyzes **direct comparable rentals** with transparent physical and proximity adjustments, combines local **US Census ACS** neighborhood data, and tells you whether the property is worth buying as a rental.

Zero external Python packages required (runs purely on the Python 3.10+ standard library).

## Quick Start

### Web Dashboard (recommended)
Double-click `start.bat`, or run:

```powershell
python server.py --open
```

Then open **http://127.0.0.1:8765**.

## Publish a Public Demo on Render

This project includes a `render.yaml` Blueprint for a shareable, read-only public app:

1. Push the project to a GitHub repository (it can be private).
2. In Render, choose **New → Blueprint**, connect the repository, and deploy.
3. Share the generated `onrender.com` URL with testers.

The Blueprint enables `PUBLIC_DEMO` and `PUBLIC_DEMO_LIVE_DATA`: visitors can search addresses and adjust the analysis on the page, while shared settings and saved-deal endpoints stay disabled. HomeHarvest provides live property listings, comps, and photos when available; its results may be incomplete or unavailable. Property addresses are sent to HomeHarvest, and Census or OpenStreetMap may also be contacted for location and market context. Do not enter private personal information. Census ACS neighborhood statistics require a server-side Census API key. The included sample-market buttons still use clearly labeled synthetic data. The free Render service may sleep when idle, so the first visit can take a little longer.

Render installs the pinned HomeHarvest dependency from `requirements.txt`. To enable live lookups locally, install the same requirements before starting the server.

The root `.gitignore` excludes the local database, virtual environment, and `.env` files; keep API keys and local data out of the repository.

### Command Line (CLI)

```powershell
python cli.py "5500 Grand Lake Dr, San Antonio, TX 78244" --price 245000
python cli.py "6124 N College Ave, Indianapolis, IN 46220" --price 210000 --down 20 --rate 6.5
python cli.py "123 Main St, Columbus, OH 43202" --comps-csv my_comps.csv
```

## Live Data vs Demo Mode

1. **Live public demo:**
   - HomeHarvest provides live property records, listing photos, and rental or sale comps where available.
   - Census ACS neighborhood statistics require a [Census API key](https://api.census.gov/data/key_signup.html). Set it as `CENSUS_API_KEY` in Render's environment settings; `render.yaml` declares it as an unsynced secret so it is never committed to the repository. The public app only exposes whether the key is configured, not the key itself.
   - Census statistics are shown as unavailable until the key is configured; the app does not substitute invented neighborhood values.
2. **Add your own real comps:**
   - Click **+ Add Comp** or **Import CSV** to paste real active/leased comps from Zillow, Redfin, or Apartments.com. The similarity-weighted comp adjustment engine recalculates rent, cash flow, DSCR, and your Buy/Pass verdict instantly.
3. **Live RentCast API (real property records + direct rental & sale comps):**
   - Open **Settings** in the app (or set `RENTCAST_API_KEY` environment variable) and enter a [RentCast](https://www.rentcast.io/api) API key (free tier includes 50 calls/month).
   - Responses are **cached locally** in `data/rental_analyzer.db` so tweaking financing terms, filters, or comp adjustments never burns extra API calls.

## How Direct Comp Valuation Works

Every comparable rental is evaluated with:
- **Similarity Score (0–100%):** Weighted by distance (exponential decay), bedroom match, bathroom match, square footage match, property type match, listing recency, and year built (blended with RentCast's correlation score when live).
- **Transparent Dollar Adjustments:** Each comp is normalized to the subject property using market-scaled (and editable) adjustments for **beds, baths, sq ft, property type, and age**, capped at ±35% of listed rent.
- For multi-unit listings, bedroom and bathroom totals are summed across units when the provider supplies unit-level details. Missing totals are flagged for manual verification rather than presented as provider data.
- **Outlier Detection:** IQR/median fence automatically flags extreme high/low outliers without deleting them (you can toggle any comp in or out).
- **Confidence Score (0–100):** Reflects active sample size, average similarity, average distance, pricing dispersion, and recency.
- **Target Rent:** 75% similarity²-weighted adjusted rent + 25% median adjusted rent, alongside Conservative (P25) and Optimistic (P75) sensitivity bands.

## Investment Metrics Calculated

- Monthly & Annual Cash Flow, NOI, Cap Rate, Cash-on-Cash Return
- DSCR (Gross Rent / PITIA and NOI / P&I)
- GRM, 1% Rule check, Break-Even Occupancy, Operating Expense Ratio
- **Max Allowable Offer (MAO)** for breakeven, target Cash-on-Cash, target DSCR, and 1% Rule
- **10-Year Wealth Projection** (appreciation, rent growth, expense inflation, loan paydown, equity, cumulative cash flow, total ROI)
- **Buy / Consider / Caution / Pass Verdict (0–100)** with pros, risks, and score breakdown
