# London Housing — Analytics Engineering Pipeline

**Stack:** Dagster · dbt · DuckDB · Python · S3 · Streamlit · OpenAI · Docker · GitHub Actions

See which UK districts you can actually afford to buy or rent in, and get an AI-written take on where prices are moving this month — backed by a real analytics engineering pipeline underneath. Ingests HM Land Registry Price Paid data, the UK House Price Index, and ONS rental statistics, transforms them through a layered dbt model, and surfaces them through a four-page Streamlit app.

## Live demo

**[housing.victorjohnson.dev](https://housing.victorjohnson.dev)**

## Streamlit app

**Find My Area** — a guided shortlist for renters and buyers, with location filters,
bedroom/property preferences, a monthly reserve, and side-by-side comparison of up
to three districts. Download the shortlist or comparison as CSV. Buying combines
an illustrative 4.5× household income limit with the entered mortgage-payment
limit; renting deducts any entered bills and reserve from the housing budget.
When nothing fits, the page shows budget shortfalls separately.

Recommendations describe district-level financial fit, not available homes,
mortgage approval, schools, safety or commute quality. Buyer estimates use median
prices from a common 12-month window ending two months before the latest sales
month, with at least 20 qualifying transactions. Rental estimates use the latest
source month and exact bedroom category. Source periods and stale-data notices
are displayed. Existing ingestion correction gaps remain a separate pipeline
workstream; the page does not certify source correctness. Personal inputs are
kept only in the active Streamlit session, with no account or user database.

**Market briefing** — median prices, the biggest district rises and falls, breakdowns by property type and region, and a district lookup with rents. Every figure is calculated in SQL and compares three months of sales with the same three months a year earlier. An AI model can optionally put those figures into words.

![London Housing Market Briefing](Pictures/app_screenshot.png)

**Buy affordability calculator** — enter a salary, deposit, and mortgage terms to see which of the UK's 300+ districts are within budget on a live choropleth map.

![Affordability calculator](Pictures/affordability_screenshot.png)

**Rent affordability calculator** — same idea for renters: enter a salary and a target rent-to-income ratio, pick a property size, and see which districts fit on the same map pattern.

![Rent affordability calculator](Pictures/rent_affordability_screenshot.png)

## Architecture

```text
Dagster daily schedule / manual job
    ├── Land Registry Price Paid → immutable S3 archive
    ├── UK HPI → immutable S3 archive
    └── ONS PIPR → immutable S3 archive
        └── isolated DuckDB candidate → dbt build → app/data checks
            └── atomic snapshot publication → Streamlit
```

See [OPERATIONS.md](OPERATIONS.md) for setup, first-run reconciliation, the
Dagster UI, CI/CD, deployment secrets and rollback. Docker Compose runs the app,
Dagster code service, webserver, daemon and PostgreSQL. The daily schedule starts
disabled until the first successful refresh is reviewed.

## Data sources

| Source | Description |
| --- | --- |
| HM Land Registry Price Paid | Individual property transactions across England & Wales |
| UK House Price Index (HPI) | Monthly regional average prices and index values |
| ONS Price Index of Private Rents (PIPR) | Monthly local-authority average rents, England & Wales |

Dagster discovers the latest releases and archives original files to S3. Loaders read downloaded local files into a candidate database. Legacy direct-write entrypoints are retired.

## Project structure

```text
london_housing/
├── orchestration/                       # Dagster assets, source discovery, safe publishing and tests
├── warehouse.py                         # Shared snapshot resolution for app and pipeline
├── ingest/
│   ├── load_raw.py                        # retired direct-write entrypoint
│   ├── load_rents.py                      # legacy helpers; direct execution retired
│   └── refresh.py                         # compatibility wrapper that submits a Dagster job
├── models/
│   ├── staging/
│   │   ├── stg_transactions.sql           # decoded property types, tenure, address cleanup
│   │   ├── stg_hpi.sql                    # renamed HPI columns, buyer/transaction type splits
│   │   └── stg_rents.sql                  # renamed PIPR columns, district-name normalisation
│   ├── intermediate/
│   │   ├── int_transactions_enriched.sql  # filters non-market transfers, adds price bands
│   │   ├── int_price_index.sql            # monthly district aggregates with MoM change
│   │   └── int_rents_enriched.sql         # filters to local authorities, adds MoM change
│   └── marts/
│       ├── fct_transactions.sql
│       ├── fct_price_index.sql
│       ├── fct_rents.sql
│       ├── dim_district.sql                # one row per district, with ONS area code
│       ├── dim_location.sql
│       ├── dim_property.sql
│       └── dim_date.sql                    # complete daily calendar
├── app/
│   ├── streamlit.py                       # Streamlit UI entrypoint + theme
│   ├── queries.py                         # DuckDB query functions
│   ├── market_queries.py                  # SQL behind the market briefing
│   ├── briefing_generator.py             # OpenAI market briefing
│   ├── calculators.py                     # Pure mortgage/rent-affordability math
│   ├── geo.py                             # Shared district boundary GeoJSON loader
│   ├── pages/                             # Market briefing, buy and rent affordability pages
│   ├── tests/                             # pytest suite for the app layer
│   └── .streamlit/config.toml             # Brand theme
└── utils/                                 # schema sniffing and bucket inspection scripts
```

## Quickstart

1. Preserve your existing `.env`, or copy `.env.example` and fill in the required
   credentials and PostgreSQL password.
2. Follow the [first setup / migration steps](OPERATIONS.md#first-setup--migration).
   The first reconciliation uses the full Price Paid dataset and needs substantially
   more disk space than a monthly update.
3. Launch `housing_refresh` in Dagster, check the result, then enable its daily schedule.

For local tests:

```bash
pip install -r requirements-dev.txt
cd london_housing
python -m pytest -q
```

CI tests the app and complete fixture-based pipeline, including actual dbt builds,
then builds and smoke-tests the container stack. Successful trusted main pushes
can deploy the exact tested commit to the VPS with preflight validation and rollback.
See [CI and deployment](OPERATIONS.md#ci-and-deployment) for required server settings
and GitHub secrets. The server `.env` is not rewritten by deployments.

## Resources

- [dbt docs](https://docs.getdbt.com)
- [Land Registry Price Paid Data](https://www.gov.uk/government/collections/price-paid-data)
- [UK House Price Index](https://www.gov.uk/government/collections/uk-house-price-index-reports)
