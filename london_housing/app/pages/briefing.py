import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from datetime import date

import openai
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app import market_queries as market
from app.briefing_generator import generate_briefing
from app.queries import get_complete_months, get_db_path


BLUE, BRONZE = "#2a78d6", "#B5793A"
YEARLY, MONTHLY = "Same three months a year earlier", "Previous month"


@st.cache_data(ttl=3600, max_entries=200, show_spinner="Loading figures...")
def load(name, db_path, *args):
    """Cached by snapshot path, so newly published data is picked up immediately."""
    return get_complete_months(db_path) if name == "months" else getattr(market, name)(db_path, *args)


def signed(change):
    return f"{change:+.1f}%"


def month_name(value):
    return date.fromisoformat(value).strftime("%B %Y")


def movers_chart(rows):
    # Largest rise at the top. The sign is in the label and direction as well as the colour.
    rows = rows[::-1]
    changes = [r[3] for r in rows]
    # Room beyond each end for the labels, so they never overlap the district names.
    room = 0.3 * (max(changes + [0]) - min(changes + [0]))
    fig = go.Figure(go.Bar(
        x=[r[3] for r in rows], y=[r[0].title() for r in rows], orientation="h",
        marker={"color": [BLUE if r[3] >= 0 else BRONZE for r in rows], "cornerradius": 4},
        text=[signed(r[3]) for r in rows], textposition="outside", cliponaxis=False,
        customdata=[[r[2], r[4]] for r in rows],
        hovertemplate="<b>%{y}</b><br>%{text}<br>Median £%{customdata[0]:,.0f}<br>%{customdata[1]:,} sales<extra></extra>",
    ))
    fig.update_layout(height=60 + 34 * len(rows), margin={"l": 0, "r": 50, "t": 10, "b": 10}, bargap=0.35,
                      xaxis={"title": "Change in median price", "range": [min(changes + [0]) - room, max(changes + [0]) + room],
                             "ticksuffix": "%", "gridcolor": "#E8E4DD"},
                      yaxis={"automargin": True})
    return fig


def trend_chart(series):
    fig = go.Figure()
    for (name, rows), color in zip(series.items(), (BLUE, BRONZE)):
        # Reindex by month so missing months show as gaps rather than a joined line.
        prices = pd.Series([r[1] for r in rows], index=pd.to_datetime([r[0] for r in rows])).asfreq("MS")
        fig.add_scatter(x=prices.index, y=prices.values, name=name, mode="lines", line={"color": color, "width": 2},
                        hovertemplate="£%{y:,.0f}")
    fig.update_layout(height=320, margin={"l": 0, "r": 10, "t": 30, "b": 10}, hovermode="x unified",
                      showlegend=len(series) > 1, legend={"orientation": "h", "y": 1.12, "x": 0},
                      xaxis={"showgrid": False, "hoverformat": "%B %Y"},
                      yaxis={"title": "Median price", "tickprefix": "£", "tickformat": ",.0f", "gridcolor": "#E8E4DD"})
    return fig


def change_table(rows, labels):
    table = pd.DataFrame(rows, columns=[*labels, "Median", "Change", "Sales"])
    for label in labels:
        table[label] = table[label].fillna("").str.replace("_", " ").str.replace("flat maisonette", "flat or maisonette")
        table[label] = table[label].str.replace("Yorkshire and The Humber", "Yorkshire and Humber")
        if label != "Region":
            table[label] = table[label].str.title() if label != "Type" else table[label].str.capitalize()
    st.dataframe(table, hide_index=True, width="stretch", column_config={
        "Region": st.column_config.TextColumn(width=150),
        "Median": st.column_config.NumberColumn(format="£%,d"),
        "Change": st.column_config.NumberColumn(format="%+.1f%%"),
        "Sales": st.column_config.NumberColumn(format="%,d"),
    })


st.title("Market Briefing")
st.caption("What homes sold for in England and Wales, from HM Land Registry and ONS data")

link_col1, link_col2 = st.columns(2)
link_col1.page_link("pages/affordability.py", label="Can you afford to buy in these areas?", icon="🏠")
link_col2.page_link("pages/rent_affordability.py", label="Can you afford to rent in these areas?", icon="🔑")

with st.expander("Where this data comes from"):
    st.markdown(
        "Every figure and chart is calculated directly from HM Land Registry's record of "
        "residential sales and ONS rent statistics. AI is only used if you ask for the written "
        "summary at the end.\n\n"
        "Prices are medians, so a few very expensive homes don't distort them. Yearly changes "
        "compare three months of sales with the same three months a year earlier and need at least "
        "60 sales in both. Monthly changes need 20 in both, and are much noisier. They don't adjust "
        "for which types of home happened to sell. The two newest months are left out because many "
        "of their sales aren't registered yet, and recent sales counts will still rise."
    )

db_path = get_db_path()
months = load("months", db_path)
if not months:
    st.info("No price history is available yet.")
    st.stop()
month = st.selectbox("Three months ending", months, format_func=month_name)

# ── Whole market ──────────────────────────────────────────────────────────────
overview = load("market_overview", db_path, month)
types = load("property_type_changes", db_path, month)
regions = load("region_changes", db_path, month)
yearly = load("district_yearly_changes", db_path, month)

if overview:
    k1, k2, k3 = st.columns(3)
    k1.metric("Median price", f"£{overview[0]:,.0f}", signed(overview[1]) + " on a year earlier", delta_color="off")
    k2.metric("Sales registered so far", f"{overview[2]:,}", help="Sales can take months to be registered, so recent totals will rise.")
    if yearly:
        up = sum(r[3] > 0 for r in yearly)
        k3.metric("Districts where prices rose", f"{up} of {len(yearly)}", help="Compared with the same three months a year earlier.")
else:
    st.info("There isn't a comparable period a year earlier for this month.")

trend = load("price_trend", db_path, month)
if trend:
    st.subheader("Median price by month")
    st.plotly_chart(trend_chart({"England and Wales": trend}), width="stretch", key="market_trend")

# ── Districts ─────────────────────────────────────────────────────────────────
st.subheader("Biggest movers")
basis = st.radio("Compare with", [YEARLY, MONTHLY], horizontal=True,
                 help="Yearly is more reliable. Monthly changes jump around because few homes sell in one district each month.")
movers = yearly if basis == YEARLY else load("district_monthly_changes", db_path, month)
rising = [r for r in movers if r[3] > 0][:5]
falling = [r for r in movers if r[3] < 0][-5:]
if movers:
    st.plotly_chart(movers_chart(rising + falling), width="stretch", key="movers")
    with st.expander(f"All {len(movers)} districts"):
        change_table(movers, ["District", "County"])
else:
    st.info("No districts have enough sales to compare for this month.")

# ── Breakdowns ────────────────────────────────────────────────────────────────
left, right = st.columns(2)
with left:
    st.subheader("By property type")
    if types:
        change_table(types, ["Type"])
    else:
        st.info("Not enough sales to compare.")
with right:
    st.subheader("By region")
    if regions:
        change_table(regions, ["Region"])
    else:
        st.info("Not enough sales to compare.")
st.caption("Changes compare the three months with the same three months a year earlier.")

# ── One district ──────────────────────────────────────────────────────────────
if yearly:
    st.subheader("Look up a district")
    choices = {(r[0], r[1]): r for r in sorted(yearly, key=lambda r: (r[0], r[1] or ""))}
    choice = st.selectbox("District", list(choices), format_func=lambda c: c[0].title())
    _, _, price, change, sales = choices[choice]
    rent = load("district_rent", db_path, month, choice[0])
    d1, d2, d3 = st.columns(3)
    d1.metric("Median price", f"£{price:,.0f}", signed(change) + " on a year earlier", delta_color="off")
    d2.metric("Sales registered so far", f"{sales:,}")
    if rent:
        d3.metric("Average monthly rent", f"£{rent[0]:,.0f}",
                  signed(rent[1]) + " on a year earlier" if rent[1] is not None else None, delta_color="off")
    st.plotly_chart(trend_chart({"England and Wales": trend, choice[0].title(): load("price_trend", db_path, month, choice[0])}),
                    width="stretch", key="district_trend")

# ── Optional AI summary ───────────────────────────────────────────────────────
if overview and rising and falling:
    st.subheader("Written summary")
    st.caption("Optional. AI turns the figures above into a few short paragraphs; it doesn't calculate anything.")
    summary_key = f"summary:{db_path}:{month}:{basis}"
    if st.button("Write a summary with AI"):
        try:
            with st.spinner("Writing..."):
                st.session_state[summary_key] = generate_briefing(
                    month_name(month), rising, falling, overview, types, regions, basis.lower())
        except openai.OpenAIError:
            st.warning("The AI summary isn't available right now. All the figures above are unaffected.")
    if summary_key in st.session_state:
        # Escape dollar signs so Streamlit doesn't treat them as maths.
        st.write(st.session_state[summary_key].replace("$", "\\$"))
