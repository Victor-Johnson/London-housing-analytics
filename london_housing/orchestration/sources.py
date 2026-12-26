"""Source discovery, conditional downloads, and immutable S3 archives."""

import hashlib
import os
import re
import shutil
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import boto3
import requests


PP_PAGE = "https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads"
PP_FULL_PAGE = "https://www.gov.uk/government/statistical-data-sets/price-paid-data-single-file"
HPI_PAGE = "https://www.gov.uk/government/collections/uk-house-price-index-reports"
RENT_PAGE = "https://www.ons.gov.uk/economy/inflationandpriceindices/datasets/priceindexofprivaterentsukmonthlypricestatistics"


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs)


def get_links(url: str) -> list[dict]:
    with requests.get(url, timeout=(15, 90)) as response:
        response.raise_for_status()
        return [{**link, "href": urljoin(url, link["href"])} for link in Links(response.text).links]


def one_link(links: list[dict], pattern: str) -> str:
    candidates = sorted({link["href"] for link in links if re.search(pattern, link["href"], re.I)})
    if len(candidates) != 1:
        raise ValueError(f"Expected one source link matching {pattern}; found {len(candidates)}")
    # The official legacy S3 website endpoint only supports HTTP. Use its HTTPS object endpoint.
    return candidates[0].replace(
        "http://prod.publicdata.landregistry.gov.uk.s3-website-eu-west-1.amazonaws.com/",
        "https://s3.eu-west-1.amazonaws.com/prod.publicdata.landregistry.gov.uk/",
    )


def latest_pp_page(links: list[dict]) -> str:
    candidates = []
    for link in links:
        match = re.fullmatch(r"https://www\.gov\.uk/government/statistical-data-sets/price-paid-data-([a-z]+)-(\d{4})", link["href"])
        if match:
            try:
                candidates.append((datetime.strptime("-".join(match.groups()), "%B-%Y"), link["href"]))
            except ValueError:
                continue  # Not a month name.
    if not candidates:
        raise ValueError("No monthly Price Paid page found; the GOV.UK layout may have changed")
    return max(candidates)[1]


def discover_pp(full=False) -> str:
    override = os.getenv("PP_FULL_URL" if full else "PP_MONTHLY_URL")
    if override:
        return override
    links = get_links(PP_FULL_PAGE if full else PP_PAGE)
    pattern = r"/pp-complete\.csv(?:\?|$)" if full else r"/pp-monthly-update-new-version\.csv(?:\?|$)"
    if not full and not any(re.search(pattern, link["href"], re.I) for link in links):
        # GOV.UK now publishes each month on its own dated page.
        page = latest_pp_page(links)
        links = get_links(page)
    return one_link(links, pattern)


def discover_hpi() -> str:
    if os.getenv("HPI_CSV_URL"):
        return os.environ["HPI_CSV_URL"]
    candidates = []
    for link in get_links(HPI_PAGE):
        match = re.search(r"uk-house-price-index-data-downloads-([a-z]+)-(\d{4})", link["href"])
        if match:
            candidates.append((datetime.strptime("-".join(match.groups()), "%B-%Y"), link["href"]))
    if not candidates:
        raise ValueError("No HPI release pages found; the collection layout may have changed")
    return one_link(get_links(max(candidates)[1]), r"/UK-HPI-full-file-[^/?]+\.csv(?:\?|$)")


def latest_rent_link(links: list[dict]) -> str:
    candidates = []
    for link in links:
        if ".xlsx" not in link["href"].lower():
            continue
        match = re.search(r"\b(\d{1,2} \w+ \d{4})\b", link.get("aria-label", ""))
        if match:
            candidates.append((datetime.strptime(match[1], "%d %B %Y"), link["href"]))
    if not candidates:
        raise ValueError("No dated PIPR workbook links found; refusing to guess a release")
    return max(candidates)[1]


def discover_rents() -> str:
    return os.getenv("PIPR_XLSX_URL") or latest_rent_link(get_links(RENT_PAGE))


def download_release(source: str, url: str, work: Path, previous: dict | None = None) -> dict:
    previous = previous or {}
    headers = {"Accept-Encoding": "identity"}
    if previous.get("url") == url:
        if previous.get("etag"):
            headers["If-None-Match"] = previous["etag"]
        elif previous.get("last_modified"):
            headers["If-Modified-Since"] = previous["last_modified"]
    with requests.get(url, headers=headers, stream=True, timeout=(15, 180)) as response:
        if response.status_code == 304 and previous.get("sha256"):
            return {**previous, "changed": False}
        response.raise_for_status()
        if "text/html" in response.headers.get("Content-Type", "").lower():
            raise ValueError(f"{source} returned HTML instead of a dataset")
        size = int(response.headers.get("Content-Length", 0))
        # Leave room for downloads, candidate tables, dbt marts and rollback snapshots.
        reserve = max(int(os.getenv("WAREHOUSE_MIN_FREE_BYTES", str(4 * 1024**3))), size * 4)
        if shutil.disk_usage(work).free < reserve:
            raise RuntimeError(f"Insufficient disk space for {source}: need at least {reserve:,} free bytes")
        path = work / (source + (".xlsx" if source == "rents" else ".csv"))
        checksum = hashlib.sha256()
        received = 0
        with path.open("wb") as handle:
            for chunk in response.iter_content(1024 * 1024):
                if chunk:
                    checksum.update(chunk)
                    handle.write(chunk)
                    received += len(chunk)
        if not received or (size and received != size):
            raise ValueError(f"Empty or truncated {source} download")
        digest = checksum.hexdigest()
        unchanged = digest == previous.get("sha256")
        # An identical file is not archived again, so keep pointing at its existing archive.
        archived = {"s3_uri": previous["s3_uri"]} if unchanged and previous.get("s3_uri") else {}
        return {**archived, "url": url, "sha256": digest, "local_path": str(path), "bytes": received,
                "etag": response.headers.get("ETag"), "last_modified": response.headers.get("Last-Modified"),
                "changed": not unchanged}


def archive_release(source: str, release: dict) -> dict:
    if not release["changed"]:
        return release
    bucket = os.environ["AWS_BUCKET"]
    path = Path(release["local_path"])
    key = f"raw/{source}/{release['sha256']}/{path.name}"
    client = boto3.client("s3", region_name=os.getenv("AWS_REGION", "eu-west-2"),
                          aws_access_key_id=os.getenv("AWS_KEY_ID"), aws_secret_access_key=os.getenv("AWS_SECRET"))
    client.upload_file(str(path), bucket, key)
    return {**release, "s3_uri": f"s3://{bucket}/{key}"}
