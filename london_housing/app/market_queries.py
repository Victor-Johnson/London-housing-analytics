"""Figures for the market briefing. Everything here is plain SQL; no AI involved."""

import duckdb


MIN_SALES = 20
# Same rules as fct_price_index: fct_transactions already excludes non-market transfers.
SALES = """(
    SELECT district, county, property_type, price, date_of_transfer
    FROM fct_transactions
    WHERE coalesce(record_status, '') <> 'D'
      AND postcode IS NOT NULL AND trim(postcode) <> ''
      AND district IS NOT NULL
)"""
# The three months ending with the chosen month, and the same three a year earlier.
WINDOWS = """(
    SELECT CAST(? AS DATE) - INTERVAL 2 MONTH AS now_start, CAST(? AS DATE) + INTERVAL 1 MONTH AS now_end,
           CAST(? AS DATE) - INTERVAL 14 MONTH AS then_start, CAST(? AS DATE) - INTERVAL 11 MONTH AS then_end
)"""


def _rows(db_path, sql, parameters=()):
    with duckdb.connect(db_path, read_only=True) as con:
        return con.execute(sql, list(parameters)).fetchall()


def _yearly_change(db_path, month, groups, source=SALES):
    """Rows of: groups, median now, % change on a year earlier, sales now. Thin groups are dropped."""
    return _rows(db_path, f"""
        WITH windowed AS (
            SELECT {groups}, price, date_of_transfer >= now_start AS is_now
            FROM {source} CROSS JOIN {WINDOWS}
            WHERE (date_of_transfer >= now_start AND date_of_transfer < now_end)
               OR (date_of_transfer >= then_start AND date_of_transfer < then_end)
        ), grouped AS (
            SELECT {groups},
                   median(price) FILTER (WHERE is_now) AS price_now,
                   median(price) FILTER (WHERE NOT is_now) AS price_then,
                   count(*) FILTER (WHERE is_now) AS sales_now,
                   count(*) FILTER (WHERE NOT is_now) AS sales_then
            FROM windowed GROUP BY {groups}
        )
        SELECT {groups}, price_now, round(100.0 * (price_now / price_then - 1), 1) AS change_pct, sales_now
        FROM grouped
        WHERE least(sales_now, sales_then) >= {MIN_SALES * 3}
        ORDER BY change_pct DESC, {groups}
    """, [month] * 4)


def district_yearly_changes(db_path, month):
    return _yearly_change(db_path, month, "district, county")


def property_type_changes(db_path, month):
    return _yearly_change(db_path, month, "property_type")


def region_changes(db_path, month):
    # Regions come from the ONS rent data, which uses the same district names.
    source = f"""(
        SELECT sales.*, regions.region_name FROM {SALES} sales
        JOIN (SELECT district, arg_max(region_name, time_period) AS region_name FROM fct_rents GROUP BY district) regions
        USING (district)
    )"""
    return _yearly_change(db_path, month, "region_name", source)


def district_monthly_changes(db_path, month):
    return _rows(db_path, """
        SELECT district, county, median_price, mom_change_pct, transaction_count
        FROM fct_price_index
        WHERE transfer_month = ? AND transaction_count >= ? AND mom_change_pct IS NOT NULL
        ORDER BY mom_change_pct DESC, district
    """, [month, MIN_SALES])


def market_overview(db_path, month):
    """Median price, % change on a year earlier and sales, for the whole market."""
    rows = _yearly_change(db_path, month, "market", f"(SELECT 'All' AS market, * FROM {SALES})")
    return rows[0][1:] if rows else None


def price_trend(db_path, month, district=None, years=3):
    """Monthly median price. A district's months with too few sales are left out."""
    return _rows(db_path, f"""
        SELECT CAST(date_trunc('month', date_of_transfer) AS DATE) AS sale_month, median(price), count(*)
        FROM {SALES}
        WHERE date_of_transfer >= CAST(? AS DATE) - to_months(?)
          AND date_of_transfer < CAST(? AS DATE) + INTERVAL 1 MONTH
          AND (CAST(? AS VARCHAR) IS NULL OR district = ?)
        GROUP BY sale_month HAVING count(*) >= {MIN_SALES}
        ORDER BY sale_month
    """, [month, years * 12, month, district, district])


def district_rent(db_path, month, district):
    """Average rent in the latest month up to the chosen one, and its change on a year earlier."""
    rows = _rows(db_path, """
        SELECT now.rental_price, round(100.0 * (now.rental_price / nullif(before.rental_price, 0) - 1), 1)
        FROM fct_rents now
        LEFT JOIN fct_rents before
          ON before.district = now.district AND before.time_period = now.time_period - INTERVAL 1 YEAR
        WHERE now.district = ? AND now.time_period <= CAST(? AS DATE)
        ORDER BY now.time_period DESC LIMIT 1
    """, [district, month])
    return rows[0] if rows else None
