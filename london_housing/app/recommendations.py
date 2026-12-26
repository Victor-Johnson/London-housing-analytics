"""Deterministic financial matching, independent of Streamlit and the database."""

from dataclasses import dataclass
from datetime import date
from math import isfinite

from app.calculators import monthly_repayment


def affordable_principal(payment: float, annual_rate: float, term_years: int) -> float:
    if payment < 0 or annual_rate < 0 or term_years <= 0:
        raise ValueError("Payment and rate must be nonnegative; term must be positive.")
    return payment / monthly_repayment(1, annual_rate, term_years)


@dataclass(frozen=True)
class Household:
    monthly_limit: float
    buffer: float = 0
    bills: float = 0
    annual_income: float = 0
    partner_income: float = 0
    deposit: float = 0
    annual_rate: float = 4.5
    term_years: int = 25

    def __post_init__(self):
        values = (self.monthly_limit, self.buffer, self.bills, self.annual_income,
                  self.partner_income, self.deposit, self.annual_rate)
        if any(not isfinite(v) or v < 0 for v in values) or self.term_years <= 0:
            raise ValueError("Amounts must be finite and nonnegative; term must be positive.")

    @property
    def housing_budget(self) -> float:
        return max(0, self.monthly_limit - self.buffer - self.bills)

    @property
    def borrowing_limit(self) -> float:
        return 4.5 * (self.annual_income + self.partner_income)


@dataclass(frozen=True)
class Area:
    district: str
    region: str
    price: float
    period_start: date
    period_end: date
    transactions: int | None = None

    @property
    def key(self) -> tuple[str, str]:
        return self.district, self.region


@dataclass(frozen=True)
class Recommendation:
    area: Area
    monthly_cost: float
    headroom: float
    eligible: bool
    extra_monthly_budget: float
    extra_deposit: float
    income_limit_met: bool


def rank_areas(areas: list[Area], household: Household, buying: bool) -> list[Recommendation]:
    results = []
    principal_limit = min(household.borrowing_limit, affordable_principal(
        household.housing_budget, household.annual_rate, household.term_years))
    for area in areas:
        if not isfinite(area.price) or area.price <= 0:
            continue
        principal = max(0, area.price - household.deposit)
        cost = monthly_repayment(principal, household.annual_rate, household.term_years) if buying else area.price
        income_met = not buying or principal <= household.borrowing_limit + 1e-7
        headroom = household.housing_budget - cost
        results.append(Recommendation(
            area, cost, headroom, income_met and headroom >= -1e-7,
            max(0, -headroom),
            max(0, area.price - household.deposit - principal_limit) if buying else 0,
            income_met,
        ))
    return sorted(results, key=lambda r: (r.monthly_cost, r.area.district, r.area.region))


def shortlist(results: list[Recommendation]) -> tuple[list[Recommendation], list[Recommendation]]:
    matches = [r for r in results if r.eligible][:5]
    # Deposit needed resolves both borrowing and payment constraints for buyers.
    misses = sorted((r for r in results if not r.eligible), key=lambda r: (
        r.extra_deposit, r.extra_monthly_budget, r.area.district, r.area.region))[:3]
    return matches, [] if matches else misses


def is_stale(source_month: date, today: date | None = None) -> bool:
    today = today or date.today()
    return (today.year - source_month.year) * 12 + today.month - source_month.month > 3
