"""Guided, explainable district matching using existing warehouse data."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import duckdb
import pandas as pd
import streamlit as st

from app.area_queries import PROPERTY_TYPES, RENT_COLUMNS, load_areas
from app.queries import get_db_path
from app.recommendations import Household, is_stale, rank_areas, shortlist


@st.cache_data(show_spinner=False)
def cached_areas(path, modified_ns, size, buying, category):
    # Modification time and size invalidate aggregates after a warehouse refresh.
    return load_areas(path, buying, category)


st.title("Find My Area")
st.caption("Find districts that fit your housing budget, then compare your options.")
st.info("These are district-level estimates, not available homes or mortgage offers. "
        "Matching considers financial fit only—not schools, safety, lifestyle or commute.")

mode = st.radio("Are you buying or renting?", ["Renting", "Buying"], horizontal=True)
buying = mode == "Buying"
joint = st.radio("Who is moving?", ["Just me", "Together"], horizontal=True) == "Together"
st.caption("Goal: minimize monthly housing costs and leave more room in your housing budget.")

left, right = st.columns(2)
with left:
    if buying:
        income = st.number_input("Your gross annual income (£)", min_value=0.0, value=50000.0, step=1000.0)
        partner = st.number_input("Partner's gross annual income (£)", min_value=0.0, value=35000.0, step=1000.0) if joint else 0.0
        deposit = st.number_input("Available deposit (£)", min_value=0.0, value=30000.0, step=1000.0,
                                  help="Exclude money reserved for purchase fees, taxes, moving and emergencies.")
        category = st.selectbox("Property type", PROPERTY_TYPES, format_func=lambda x: x.replace("_", " ").title())
        bills = 0.0
        limit = st.number_input("Comfortable monthly mortgage limit (£)", min_value=0.0, value=1500.0, step=50.0)
    else:
        income = partner = deposit = 0.0
        category = st.selectbox("Bedrooms", list(RENT_COLUMNS))
        budget_mode = st.radio("Your budget covers", ["Rent only", "Rent and bills"], horizontal=True)
        limit = st.number_input("Combined monthly housing budget (£)" if joint else "Monthly housing budget (£)",
                                min_value=0.0, value=1500.0, step=50.0)
        bills = st.number_input("Estimated monthly bills (£)", min_value=0.0, value=250.0, step=25.0) if budget_mode == "Rent and bills" else 0.0
with right:
    buffer = st.number_input("Monthly budget to keep in reserve (£)", min_value=0.0, value=100.0, step=25.0,
                             help="Deducted from your entered housing budget, in addition to any bills.")
    rate = st.number_input("Mortgage interest rate (%)", min_value=0.0, max_value=30.0, value=4.5, step=0.1) if buying else 4.5
    term = st.slider("Mortgage term (years)", min_value=1, max_value=40, value=25) if buying else 25
    if buying:
        st.caption("We combine a 4.5× household gross income borrowing estimate with your payment limit. "
                   "Lenders assess other commitments too. Payments exclude maintenance, insurance and service charges.")

household = Household(limit, buffer, bills, income, partner, deposit, rate, term)
st.metric("Monthly mortgage budget" if buying else "Monthly rent budget", f"£{household.housing_budget:,.0f}")
if buffer + bills > limit:
    st.warning("Your reserve and bills exceed your budget. Increase the budget or reduce those amounts.")
    st.stop()

try:
    DB_PATH = get_db_path()
    file_stat = os.stat(DB_PATH)
    with st.spinner("Checking area data..."):
        dataset = cached_areas(DB_PATH, file_stat.st_mtime_ns, file_stat.st_size, buying, category)
except (OSError, duckdb.Error):
    st.warning("Area data is unavailable right now. Please try again after the warehouse has been refreshed.")
    st.stop()

if dataset.source_month is None:
    st.info("No source data is available yet.")
    st.stop()
st.caption(f"Latest source period: {dataset.source_month:%B %Y}. "
           "Source dates describe the data, not the last successful pipeline refresh.")
if is_stale(dataset.source_month):
    st.warning("This source is more than three calendar months old. Treat these estimates as historical guidance.")
with st.expander("How these recommendations work"):
    st.write("We filter by your location and property requirements, then rank affordable districts by lowest "
             "estimated monthly cost. Equal costs are ordered alphabetically. Remaining housing budget is not disposable income.")
    st.write("Buying uses median sales prices over a common 12-month window ending two months before the latest "
             "recorded sales month, with at least 20 qualifying sales. Recent registrations are incomplete. "
             "Renting uses the latest available month and the selected bedroom category; missing prices are excluded.")
    st.write("Existing ingestion issues may affect historical records. These results do not verify that all source "
             "corrections have been applied. No personal inputs are saved to a user database.")

if not dataset.areas:
    st.info("There are no areas with enough usable data for this property selection. Try another property type or bedroom count.")
    st.stop()

regions = sorted({a.region for a in dataset.areas})
region_label = "Counties" if buying else "Regions"
selected_regions = st.multiselect(region_label, regions, key=f"regions_{mode}", placeholder="All locations")
areas = [a for a in dataset.areas if not selected_regions or a.region in selected_regions]
area_lookup = {a.key: a for a in areas}
# Remove selections no longer present after changing filters.
district_key = f"districts_{mode}"
if district_key in st.session_state:
    st.session_state[district_key] = [k for k in st.session_state[district_key] if k in area_lookup]
districts = st.multiselect("Specific districts (optional)", list(area_lookup),
                           format_func=lambda k: f"{k[0].title()} · {k[1].title()}", key=district_key)
areas = [a for a in areas if not districts or a.key in districts]
matches, misses = shortlist(rank_areas(areas, household, buying))
shown = matches or misses

if matches:
    st.subheader("Your shortlist")
    st.caption("Up to five districts within your limits, ordered by lowest monthly cost.")
else:
    st.subheader("No districts meet all your limits")
    st.write("These are the closest budget misses, not recommendations within your current budget.")

def record(result):
    area = result.area
    row = {
        "District": area.district.title(), "Location": area.region.title(),
        "Within limits": result.eligible,
        "Estimated monthly cost (£)": round(result.monthly_cost, 2),
        "Remaining housing budget (£)": round(result.headroom, 2),
        "Period start": area.period_start.isoformat(), "Period end": area.period_end.isoformat(),
    }
    if buying:
        row.update({"Median sale price (£)": round(area.price, 2), "Qualifying sales": area.transactions,
                    "Income borrowing limit met": result.income_limit_met})
    if not result.eligible:
        row["Extra monthly budget (£)"] = round(result.extra_monthly_budget, 2)
        if buying:
            row["Extra deposit at unchanged limits (£)"] = round(result.extra_deposit, 2)
    return row

for result in shown:
    area = result.area
    with st.container(border=True):
        st.subheader(f"{area.district.title()} · {area.region.title()}")
        a, b = st.columns(2)
        a.metric("Estimated mortgage payment" if buying else "Typical monthly rent", f"£{result.monthly_cost:,.0f}/month")
        b.metric("Remaining housing budget", f"£{result.headroom:,.0f}/month")
        if result.eligible:
            st.write("Fits your selected locations and property requirements, within your monthly budget"
                     + (" and illustrative income-based borrowing limit." if buying else "."))
        else:
            st.write(f"Additional monthly budget at your current deposit: £{result.extra_monthly_budget:,.0f}." if buying
                     else f"Additional monthly rent budget needed: £{result.extra_monthly_budget:,.0f}.")
            if buying:
                st.write(f"Alternatively, an additional £{result.extra_deposit:,.0f} deposit would meet both your unchanged income and payment limits.")
                if not result.income_limit_met:
                    st.warning("A higher monthly budget alone will not resolve the income-based borrowing limit.")
        if buying:
            st.caption(f"Median sale price £{area.price:,.0f} · {area.transactions:,} sales · "
                       f"{area.period_start:%b %Y}–{area.period_end:%b %Y}")
        else:
            st.caption(f"{category} · {area.period_end:%B %Y}")

if shown:
    st.subheader("Compare your options")
    lookup = {r.area.key: r for r in shown}
    comparison_key = f"compare_{mode}"
    if comparison_key in st.session_state:
        st.session_state[comparison_key] = [k for k in st.session_state[comparison_key] if k in lookup]
    chosen = st.multiselect("Choose up to three districts", list(lookup), max_selections=3,
                            format_func=lambda k: f"{k[0].title()} · {k[1].title()}", key=comparison_key)
    if chosen:
        st.dataframe(pd.DataFrame([record(lookup[k]) for k in chosen]), hide_index=True)
    export = pd.DataFrame([record(lookup[k]) for k in chosen] if chosen else [record(r) for r in shown])
    st.download_button("Download comparison" if chosen else "Download shortlist", export.to_csv(index=False),
                       file_name="find_my_area.csv", mime="text/csv")
st.caption("Adjust the budget, deposit or reserve above to explore another scenario.")
