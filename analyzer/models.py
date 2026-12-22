"""Data models and default configuration for the Rental Market Analyzer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


DEFAULT_ASSUMPTIONS: dict[str, Any] = {
    "down_payment_pct": 0.0,
    "interest_rate_pct": 6.75,
    "loan_term_years": 30,
    "closing_costs_pct": 3.0,
    "rehab_budget": 0.0,
    "property_tax_rate_pct": 1.25,  # Used only if annual tax override / record unavailable
    "annual_insurance": 1650.0,
    "monthly_hoa": 0.0,
    "monthly_utilities": 0.0,
    "vacancy_pct": 6.0,
    "maintenance_pct": 6.0,
    "capex_pct": 6.0,
    "management_pct": 0.0,
    "annual_appreciation_pct": 3.25,
    "annual_rent_growth_pct": 3.0,
    "annual_expense_growth_pct": 2.5,
    "selling_costs_pct": 6.0,
    "target_coc_pct": 8.0,
    "target_dscr": 1.25,
    # Comp search & adjustment defaults
    "max_radius_miles": 2.0,
    "max_days_old": 180,
    "bed_adjustment": None,   # None = auto-scale to market rent
    "bath_adjustment": None,  # None = auto-scale to market rent
    "sqft_adjustment": None,  # None = auto-scale to market rent
    "include_inactive": True,
}


@dataclass
class SubjectProperty:
    address: str
    formatted_address: str = ""
    city: str = ""
    state: str = ""
    zip_code: str = ""
    county: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    property_type: str = "Single Family"
    # Multi-unit values represent the total across units when unit details are available.
    bedrooms: float = 3.0
    bathrooms: float = 2.0
    square_footage: float = 1500.0
    lot_size: Optional[float] = None
    year_built: Optional[int] = None
    estimated_value: Optional[float] = None
    value_low: Optional[float] = None
    value_high: Optional[float] = None
    annual_tax: Optional[float] = None
    last_sale_price: Optional[float] = None
    last_sale_date: Optional[str] = None
    owner_occupied: Optional[bool] = None
    purchase_price: Optional[float] = None
    list_price: Optional[float] = None
    listing_status: Optional[str] = None
    hoa_fee: Optional[float] = None
    monthly_insurance: Optional[float] = None
    property_url: Optional[str] = None
    primary_photo: Optional[str] = None
    mls_id: Optional[str] = None
    zip_median_rent: Optional[float] = None
    neighborhood_median_rent: Optional[float] = None
    source: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RentalComp:
    id: str
    address: str
    rent: float
    # Multi-unit values represent the total across units when unit details are available.
    bedrooms: float
    bathrooms: float
    square_footage: float
    property_type: str = "Single Family"
    distance_miles: Optional[float] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    year_built: Optional[int] = None
    status: str = "Active"  # Active, Leased, Inactive, Manual
    listed_date: Optional[str] = None
    removed_date: Optional[str] = None
    days_on_market: Optional[int] = None
    days_old: int = 30
    source: str = "manual"
    provider_correlation: Optional[float] = None
    property_url: Optional[str] = None
    included: bool = True
    notes: str = ""
    # Computed fields populated by comps_engine
    similarity_score: float = 0.0
    weight_pct: float = 0.0
    adjustments: dict[str, float] = field(default_factory=dict)
    total_adjustment: float = 0.0
    adjusted_rent: float = 0.0
    rent_per_sqft: float = 0.0
    is_outlier: bool = False
    outlier_reason: str = ""
    filtered_out_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SaleComp:
    id: str
    address: str
    price: float
    bedrooms: float
    bathrooms: float
    square_footage: float
    property_type: str = "Single Family"
    distance_miles: Optional[float] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    year_built: Optional[int] = None
    status: str = "Sold"
    days_old: int = 60
    correlation: Optional[float] = None
    price_per_sqft: float = 0.0
    property_url: Optional[str] = None
    source: str = "sample"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MarketContext:
    geography_name: str = ""
    state_fips: str = ""
    county_fips: str = ""
    tract: str = ""
    median_gross_rent: Optional[float] = None
    median_home_value: Optional[float] = None
    median_household_income: Optional[float] = None
    total_occupied_units: Optional[int] = None
    renter_occupied_units: Optional[int] = None
    renter_share_pct: Optional[float] = None
    vacant_for_rent_units: Optional[int] = None
    rental_vacancy_rate_pct: Optional[float] = None
    data_year: str = ""
    source: str = "unavailable"
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
