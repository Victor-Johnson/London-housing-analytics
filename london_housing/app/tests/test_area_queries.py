from datetime import date

import duckdb
import pytest

from app.area_queries import load_areas


@pytest.fixture
def area_db(tmp_path):
    path = str(tmp_path / "areas.duckdb")
    with duckdb.connect(path) as con:
        con.execute("""CREATE TABLE fct_transactions (
            district VARCHAR, county VARCHAR, price DOUBLE, date_of_transfer DATE,
            ppd_category_type VARCHAR, record_status VARCHAR, postcode VARCHAR, property_type VARCHAR)""")
        con.execute("""INSERT INTO fct_transactions
            SELECT 'Good', 'County', 200000, DATE '2025-06-01', 'A', 'A', 'AB1', 'terraced' FROM range(20)""")
        con.execute("""INSERT INTO fct_transactions VALUES
            ('Latest', 'County', 900000, '2026-08-01', 'A', 'A', 'AB1', 'terraced'),
            ('Good', 'County', 900000, '2026-07-01', 'A', 'A', 'AB1', 'terraced')""")
        # The window is July 2025–June 2026; move the valid rows to its first day.
        con.execute("UPDATE fct_transactions SET date_of_transfer = '2025-07-01' WHERE price = 200000")
        for district, category, status, postcode in [
            ('Deleted', 'A', 'D', 'AB1'), ('Nonmarket', 'B', 'A', 'AB1'), ('Missing', 'A', 'A', '')]:
            con.execute("INSERT INTO fct_transactions SELECT ?, 'County', 100000, DATE '2026-06-30', ?, ?, ?, 'terraced' FROM range(20)",
                        [district, category, status, postcode])
        con.execute("INSERT INTO fct_transactions SELECT 'Sparse', 'County', 100000, DATE '2026-06-30', 'A', 'A', 'AB1', 'terraced' FROM range(19)")
        con.execute("""CREATE TABLE fct_rents AS SELECT * FROM (VALUES
            ('Good', 'Region', DATE '2026-08-01', 1200, 900, 1300, NULL, 2000),
            ('Older', 'Region', DATE '2026-07-01', 800, 600, 900, 1000, 1100)
        ) t(district, region_name, time_period, rental_price, rental_price_one_bed,
            rental_price_two_bed, rental_price_three_bed, rental_price_four_or_more_bed)""")
    return path


def test_sales_window_and_quality_filters(area_db):
    dataset = load_areas(area_db, True, "terraced")
    assert dataset.source_month == date(2026, 8, 1)
    assert len(dataset.areas) == 1
    result = dataset.areas[0]
    assert result.district == "Good" and result.price == 200000 and result.transactions == 20
    assert result.period_start == date(2025, 7, 1)
    assert result.period_end == date(2026, 6, 30)
    assert not load_areas(area_db, True, "detached").areas


def test_rents_use_latest_month_and_exact_bedroom_column(area_db):
    results = load_areas(area_db, False, "2 bedrooms").areas
    assert len(results) == 1 and results[0].price == 1300
    assert not load_areas(area_db, False, "3 bedrooms").areas
    with pytest.raises(ValueError):
        load_areas(area_db, False, "untrusted_column")
