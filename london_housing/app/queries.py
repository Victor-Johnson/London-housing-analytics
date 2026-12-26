import duckdb
import os
from warehouse import current_db_path

DB_PATH = os.getenv(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "london_housing.duckdb")
)


def get_db_path():
    return current_db_path(DB_PATH)

def get_complete_months(db_path: str) -> list[str]:
    """Months fit for month-on-month comparison, newest first."""
    with duckdb.connect(db_path, read_only=True) as con:
        columns = {row[0] for row in con.execute("DESCRIBE fct_price_index").fetchall()}
        # Snapshots published before this column existed are still served until the next refresh.
        complete = "NOT is_provisional" if "is_provisional" in columns else "true"
        rows = con.execute(f"""
            SELECT DISTINCT strftime(transfer_month, '%Y-%m-%d')
            FROM fct_price_index
            WHERE {complete}
            ORDER BY 1 DESC
        """).fetchall()
    return [row[0] for row in rows]


def get_top_rising(month: str, min_transactions: int = 20, limit: int = 3):
    con = duckdb.connect(get_db_path(), read_only=True)
    result = con.execute("""
        select
            district,
            county,
            median_price,
            mom_change_pct,
            transaction_count
        from fct_price_index
        where transfer_month = ?
        and transaction_count >= ?
        and mom_change_pct is not null
        order by mom_change_pct desc
        limit ?
    """, [month, min_transactions, limit]).fetchall()
    con.close()
    return result

def get_district_prices():
    con = duckdb.connect(get_db_path(), read_only=True)
    result = con.execute("""
        SELECT
            district,
            county,
            avg_price,
            median_price,
            transaction_count
        FROM fct_price_index
        WHERE transfer_month = (SELECT MAX(transfer_month) FROM fct_price_index)
        AND transaction_count >= 20
        ORDER BY avg_price ASC
    """).fetchall()
    con.close()
    return result


def get_district_rents():
    con = duckdb.connect(get_db_path(), read_only=True)
    result = con.execute("""
        SELECT
            district,
            region_name,
            rental_price,
            rental_price_one_bed,
            rental_price_two_bed,
            rental_price_three_bed,
            rental_price_four_or_more_bed
        FROM fct_rents
        WHERE time_period = (SELECT MAX(time_period) FROM fct_rents)
        ORDER BY rental_price ASC
    """).fetchall()
    con.close()
    return result


def get_top_falling(month: str, min_transactions: int = 20, limit: int = 3):
    con = duckdb.connect(get_db_path(), read_only=True)
    result = con.execute("""
        select
            district,
            county,
            median_price,
            mom_change_pct,
            transaction_count
        from fct_price_index
        where transfer_month = ?
        and transaction_count >= ?
        and mom_change_pct is not null
        order by mom_change_pct asc
        limit ?
    """, [month, min_transactions, limit]).fetchall()
    con.close()
    return result
