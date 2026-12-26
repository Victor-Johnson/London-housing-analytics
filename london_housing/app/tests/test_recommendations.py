from datetime import date

import pytest

from app.calculators import monthly_repayment
from app.recommendations import Area, Household, affordable_principal, is_stale, rank_areas, shortlist


def area(price, name="Area"):
    return Area(name, "Region", price, date(2025, 1, 1), date(2025, 12, 31), 25)


@pytest.mark.parametrize("rate,term", [(0, 25), (4.5, 30), (12, 1)])
def test_payment_inverse(rate, term):
    assert affordable_principal(monthly_repayment(200000, rate, term), rate, term) == pytest.approx(200000)


def test_joint_income_and_payment_limits_are_both_required():
    solo = Household(2000, annual_income=30000, deposit=30000)
    joint = Household(2000, annual_income=30000, partner_income=30000, deposit=30000)
    assert not rank_areas([area(250000)], solo, True)[0].eligible
    assert rank_areas([area(250000)], joint, True)[0].eligible
    assert not rank_areas([area(250000)], Household(100, annual_income=100000), True)[0].eligible


def test_cash_purchase_with_no_income_or_payment_budget():
    result = rank_areas([area(200000)], Household(0, deposit=200000), True)[0]
    assert result.eligible and result.monthly_cost == 0


def test_rent_boundary_buffer_and_deterministic_order():
    results = rank_areas([area(650, "B"), area(651, "C"), area(650, "A")],
                         Household(1000, buffer=100, bills=250), False)
    matches, misses = shortlist(results)
    assert [r.area.district for r in matches] == ["A", "B"]
    assert matches[0].headroom == 0
    assert not misses


def test_extra_deposit_resolves_both_constraints():
    household = Household(700, annual_income=20000, deposit=10000)
    result = rank_areas([area(200000)], household, True)[0]
    assert not result.income_limit_met
    assert result.extra_deposit == pytest.approx(100000)
    improved = Household(700, annual_income=20000, deposit=10000 + result.extra_deposit)
    assert rank_areas([area(200000)], improved, True)[0].eligible


def test_payment_constrained_deposit_and_miss_limit():
    household = Household(500, annual_income=100000)
    _, misses = shortlist(rank_areas([area(p, str(p)) for p in (400000, 300000, 200000, 100000)], household, True))
    assert len(misses) == 3
    for result in misses:
        improved = Household(500, annual_income=100000, deposit=result.extra_deposit)
        assert rank_areas([result.area], improved, True)[0].eligible


def test_calendar_freshness_and_invalid_inputs():
    assert not is_stale(date(2025, 12, 1), date(2026, 3, 31))
    assert is_stale(date(2025, 12, 1), date(2026, 4, 1))
    with pytest.raises(ValueError):
        Household(float("nan"))
    assert shortlist([]) == ([], [])
