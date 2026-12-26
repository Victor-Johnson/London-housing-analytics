"""Read-only aggregate queries for Find My Area; no changes to existing marts."""

from dataclasses import dataclass
from datetime import date

import duckdb

from app.recommendations import Area


PROPERTY_TYPES = ("All types", "flat_maisonette", "terraced", "semi_detached", "detached")
RENT_COLUMNS = {
    "All property sizes": "rental_price",
    "1 bedroom": "rental_price_one_bed",
    "2 bedrooms": "rental_price_two_bed",
    "3 bedrooms": "rental_price_three_bed",
    "4+ bedrooms": "rental_price_four_or_more_bed",
}


@dataclass(frozen=True)
class AreaDataset:
    areas: list[Area]
    source_month: date | None


def load_areas(db_path: str, buying: bool, category: str) -> AreaDataset:
    with duckdb.connect(db_path, read_only=True) as con:
        if buying:
            if category not in PROPERTY_TYPES:
                raise ValueError("Unknown property type")
            latest = con.execute("SELECT CAST(MAX(date_of_transfer) AS DATE) FROM fct_transactions").fetchone()[0]
            if latest is None:
                return AreaDataset([], None)
            rows = con.execute("""
                WITH bounds AS (
                    SELECT date_trunc('month', CAST(? AS DATE)) - INTERVAL '13 months' AS start_date,
                           date_trunc('month', CAST(? AS DATE)) - INTERVAL '1 month' AS end_exclusive
                )
                SELECT district, coalesce(county, 'Unknown county'), median(price),
                       CAST(start_date AS DATE), CAST(end_exclusive - INTERVAL '1 day' AS DATE), count(*)
                FROM fct_transactions CROSS JOIN bounds
                WHERE date_of_transfer >= start_date AND date_of_transfer < end_exclusive
                  AND price > 1 AND ppd_category_type = 'A'
                  AND coalesce(record_status, '') <> 'D'
                  AND postcode IS NOT NULL AND trim(postcode) <> ''
                  AND district IS NOT NULL AND trim(district) <> ''
                  AND (? = 'All types' OR property_type = ?)
                GROUP BY district, county, start_date, end_exclusive
                HAVING count(*) >= 20
                ORDER BY district, county
            """, [latest, latest, category, category]).fetchall()
        else:
            if category not in RENT_COLUMNS:
                raise ValueError("Unknown bedroom category")
            column = RENT_COLUMNS[category]  # SQL identifier comes only from this allowlist.
            latest = con.execute("SELECT CAST(MAX(time_period) AS DATE) FROM fct_rents").fetchone()[0]
            if latest is None:
                return AreaDataset([], None)
            rows = con.execute(f"""
                SELECT district, coalesce(region_name, 'Unknown region'), {column},
                       CAST(time_period AS DATE), CAST(time_period AS DATE), NULL
                FROM fct_rents
                WHERE CAST(time_period AS DATE) = ? AND {column} > 0
                  AND district IS NOT NULL AND trim(district) <> ''
                ORDER BY district, region_name
            """, [latest]).fetchall()
    return AreaDataset([Area(*row) for row in rows], latest)
