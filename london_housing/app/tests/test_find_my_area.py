from pathlib import Path

import duckdb
from streamlit.testing.v1 import AppTest

from app import queries
from app.tests.test_area_queries import area_db  # Shared representative warehouse fixture.


PAGE = Path(__file__).resolve().parents[1] / "pages" / "find_my_area.py"


def number(app, label):
    return next(widget for widget in app.number_input if widget.label == label)


def test_renter_comparison_and_budget_changes(area_db, monkeypatch):
    monkeypatch.setattr(queries, "DB_PATH", area_db)
    app = AppTest.from_file(str(PAGE)).run(timeout=30)
    assert not app.exception
    assert any(s.value == "Your shortlist" for s in app.subheader)
    app.multiselect(key="compare_Renting").set_value([("Good", "Region")]).run()
    assert len(app.dataframe) == 1
    number(app, "Monthly housing budget (£)").set_value(500).run()
    assert not app.exception
    assert any(s.value == "No districts meet all your limits" for s in app.subheader)
    app.selectbox[0].set_value("3 bedrooms").run()
    assert not app.exception
    assert any("enough usable data" in i.value for i in app.info)


def test_buyer_joint_inputs_and_income_limit(area_db, monkeypatch):
    monkeypatch.setattr(queries, "DB_PATH", area_db)
    app = AppTest.from_file(str(PAGE)).run(timeout=30)
    app.radio[0].set_value("Buying").run(timeout=30)
    assert not app.exception
    assert any(s.value == "Your shortlist" for s in app.subheader)
    number(app, "Your gross annual income (£)").set_value(10000).run()
    assert any("higher monthly budget alone" in w.value for w in app.warning)
    app.radio[1].set_value("Together").run()
    assert not app.exception
    assert any(s.value == "Your shortlist" for s in app.subheader)


def test_unavailable_database(monkeypatch, tmp_path):
    monkeypatch.setattr(queries, "DB_PATH", str(tmp_path / "missing.duckdb"))
    app = AppTest.from_file(str(PAGE)).run(timeout=30)
    assert not app.exception
    assert any("unavailable" in w.value for w in app.warning)


def test_stale_data_and_empty_source(area_db, monkeypatch):
    with duckdb.connect(area_db) as con:
        con.execute("UPDATE fct_rents SET time_period = time_period - INTERVAL '10 years'")
    monkeypatch.setattr(queries, "DB_PATH", area_db)
    app = AppTest.from_file(str(PAGE)).run(timeout=30)
    assert not app.exception
    assert any("three calendar months" in w.value for w in app.warning)
    with duckdb.connect(area_db) as con:
        con.execute("DELETE FROM fct_rents")
    app.run(timeout=30)
    assert not app.exception
    assert any("No source data" in i.value for i in app.info)
