from pathlib import Path

import duckdb
import openai
import pytest
from streamlit.testing.v1 import AppTest

from app import briefing_generator, market_queries, queries


MAIN = Path(__file__).resolve().parents[1] / "streamlit.py"
MONTH = "2026-03-01"


@pytest.fixture
def market_db(tmp_path, monkeypatch):
    path = str(tmp_path / "market.duckdb")
    with duckdb.connect(path) as con:
        con.execute("""CREATE TABLE fct_transactions (
            district VARCHAR, county VARCHAR, price DOUBLE, date_of_transfer DATE,
            record_status VARCHAR, postcode VARCHAR, property_type VARCHAR)""")

        def sell(district, price, day, count, postcode="AB1", status="A"):
            con.execute("INSERT INTO fct_transactions SELECT ?, 'COUNTY', ?, ?, ?, ?, 'terraced' FROM range(?)",
                        [district, price, day, status, postcode, count])

        for before, now in (("2025-01-31", "2026-01-31"), ("2025-02-15", "2026-02-15"), ("2025-03-31", "2026-03-31")):
            sell("RISING", 200000, before, 20)
            sell("RISING", 220000, now, 20)
            sell("FALLING", 200000, before, 20)
            sell("FALLING", 150000, now, 20)
        sell("THIN", 100000, "2025-02-01", 59)
        sell("THIN", 900000, "2026-02-01", 60)
        # None of these may affect RISING: just outside each window, deleted, or without a postcode.
        for day in ("2024-12-31", "2025-04-01", "2025-12-31", "2026-04-01"):
            sell("RISING", 9000000, day, 200)
        sell("RISING", 9000000, "2026-02-01", 200, status="D")
        sell("RISING", 9000000, "2026-02-01", 200, postcode="")

        con.execute("""CREATE TABLE fct_rents AS SELECT * FROM (VALUES
            ('RISING', 'North', DATE '2025-03-01', 1000), ('RISING', 'North', DATE '2026-03-01', 1100),
            ('RISING', 'North', DATE '2026-04-01', 5000), ('FALLING', 'South', DATE '2026-03-01', 800)
        ) t(district, region_name, time_period, rental_price)""")
        con.execute("""CREATE TABLE fct_price_index AS SELECT * FROM (VALUES
            (DATE '2026-03-01', 'RISING', 'COUNTY', 220000, 1.5, 20, false),
            (DATE '2026-03-01', 'FALLING', 'COUNTY', 150000, -2.5, 20, false),
            (DATE '2026-03-01', 'THIN', 'COUNTY', 900000, NULL, 60, false),
            (DATE '2026-04-01', 'RISING', 'COUNTY', 9000000, 99.0, 200, true)
        ) t(transfer_month, district, county, median_price, mom_change_pct, transaction_count, is_provisional)""")
        con.execute("ALTER TABLE fct_price_index ALTER mom_change_pct TYPE DOUBLE")  # As dbt builds it.
    monkeypatch.setattr(queries, "DB_PATH", path)
    monkeypatch.delenv("WAREHOUSE_DIR", raising=False)
    return path


def open_briefing():
    return AppTest.from_file(str(MAIN), default_timeout=30).run().switch_page("pages/briefing.py").run()


def test_yearly_change_uses_exact_windows_and_drops_thin_districts(market_db):
    assert market_queries.district_yearly_changes(market_db, MONTH) == [
        ("RISING", "COUNTY", 220000, 10.0, 60), ("FALLING", "COUNTY", 150000, -25.0, 60)]
    assert market_queries.region_changes(market_db, MONTH) == [("North", 220000, 10.0, 60), ("South", 150000, -25.0, 60)]
    assert market_queries.property_type_changes(market_db, MONTH)[0][0] == "terraced"
    assert market_queries.market_overview(market_db, MONTH)[2] == 180
    assert market_queries.market_overview(market_db, "2020-01-01") is None


def test_rent_ignores_later_months_and_handles_missing_history(market_db):
    assert market_queries.district_rent(market_db, MONTH, "RISING") == (1100, 10.0)
    assert market_queries.district_rent(market_db, MONTH, "FALLING") == (800, None)
    assert market_queries.district_rent(market_db, MONTH, "NOWHERE") is None


def test_page_shows_every_figure_without_calling_ai(market_db, monkeypatch):
    def forbidden():
        raise AssertionError("AI must not be used to show figures")
    monkeypatch.setattr(briefing_generator, "get_client", forbidden)
    app = open_briefing()
    assert not app.exception and not app.warning
    assert app.selectbox[0].options == ["March 2026"]
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Districts where prices rose"] == "1 of 2"
    assert len(app.dataframe) == 3
    app.radio[0].set_value("Previous month").run()
    assert not app.exception


def test_ai_failure_leaves_the_figures_in_place(market_db, monkeypatch):
    def unavailable():
        raise openai.OpenAIError("no key")
    monkeypatch.setattr(briefing_generator, "get_client", unavailable)
    app = open_briefing()
    app.button[0].click().run()
    assert not app.exception
    assert any("AI summary" in w.value for w in app.warning)
    assert app.metric
