"""Legacy entrypoint retired: the Dagster job owns all warehouse writes."""

if __name__ == "__main__":
    raise SystemExit("Launch the housing_refresh job in Dagster. First runs reconcile Price Paid, HPI and rents automatically.")
