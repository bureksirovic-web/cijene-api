import datetime
import json
import logging
from typing import Generator
from urllib.parse import quote

from crawler.store.models import Store

from .base import BaseCrawler, CrawlerBlocked

logger = logging.getLogger(__name__)


class BakmazCrawler(BaseCrawler):
    """
    Crawler for Bakmaz store prices.

    Bakmaz (BAKMAZ d.o.o., Zadar, OIB 27391110825) is a member of the NTL
    group but publishes its price lists under its own OIB. The React page
    bakmaz.hr/cjenici reads the file list from a JSON API, api/cjenici.php,
    which keeps the last 31 days and gives the store name, address, city,
    code and file name of every entry. The CSVs are served from
    /cjenik/<file_name>: quoted semicolon-separated, windows-1250 encoded
    with comma decimals, about 15,000 rows per store.

    Full daily publication started 2026-11-16; before that the API window
    holds a single file per day, which may still carry the pre-NN 132/2026
    anchor column name.
    """

    CHAIN = "bakmaz"
    BASE_URL = "https://www.bakmaz.hr"
    INDEX_URL = f"{BASE_URL}/cjenici"
    API_URL = f"{BASE_URL}/api/cjenici.php"
    CSV_URL = f"{BASE_URL}/cjenik/"

    # About 107 store files per day behind a small nginx; the same pacing
    # Konzum uses for its several hundred requests per run.
    REQUEST_DELAY = 1.0

    # The anchor column is "Bazna cijena" (NN 132/2026), which states no date
    # in its header, so ANCHOR_PRICE_DATE stays None: rows read from it get no
    # anchor date rather than a guessed one, as for NTL and Spar. The older
    # spellings are accepted for the files before 2026-11-16.
    PRICE_MAP = {
        "price": ("Maloprodajna cijena", False),
        "unit_price": ("Cijena za jedinicu mjere", False),
        "special_price": ("MPC za vrijeme posebnog oblika prodaje", False),
        "anchor_price": (
            ["Sidrena cijena na 2.5.2025", "Sidrena cijena", "Bazna cijena"],
            False,
        ),
    }

    FIELD_MAP = {
        "product": ("Naziv proizvoda", True),
        "product_id": ("Šifra proizvoda", True),
        "brand": ("Marka proizvoda", False),
        "quantity": ("Neto količina", False),
        "unit": ("Jedinica mjere", False),
        "barcode": ("Barkod", False),
        "category": ("Kategorija proizvoda", False),
        "special_sale_type": ("Naziv posebnog oblika prodaje", False),
    }

    BOOL_MAP = {
        "available": ("Dostupnost", False),
    }

    REQUIRED_COLUMNS = [
        "Maloprodajna cijena",
        "Cijena za jedinicu mjere",
        ["Sidrena cijena na 2.5.2025", "Sidrena cijena", "Bazna cijena"],
        "Naziv proizvoda",
        "Šifra proizvoda",
        "Marka proizvoda",
        "Jedinica mjere",
        "Barkod",
    ]

    # The 30-day low column was dropped for NN 132/2026 and is not listed as
    # expected, so current files do not warn about it; the special price
    # column is mapped above for the files before 2026-11-16 that still carry
    # it. Availability, the sale name, category and quantity are the columns
    # the parser can do without.
    OPTIONAL_COLUMNS = [
        "Neto količina",
        "Kategorija proizvoda",
        "Naziv posebnog oblika prodaje",
        "Dostupnost",
    ]

    def get_index(self, date: datetime.date) -> list[dict]:
        """
        Fetch the JSON API and return the entries published for the date.

        Args:
            date: The date to fetch price lists for

        Returns:
            List of API entries, each with store_name, address, city,
            store_code and file_name, for the given date

        Raises:
            ValueError: If the API response is not a JSON list of entries
        """
        logger.info(f"Fetching Bakmaz price list index from {self.API_URL}")
        content = self.fetch_text(self.API_URL)

        try:
            entries = json.loads(content)
        except json.JSONDecodeError as e:
            raise ValueError(f"Bakmaz API response is not valid JSON: {e}") from e

        if not isinstance(entries, list):
            raise ValueError(f"Bakmaz API response is not a list: {type(entries)}")

        date_str = date.isoformat()
        selected = [
            entry
            for entry in entries
            if entry.get("published_for") == date_str
            and str(entry.get("file_name", "")).endswith(".csv")
        ]

        logger.info(
            f"Found {len(selected)} Bakmaz price lists for {date} "
            f"(of {len(entries)} API entries)"
        )
        return selected

    def parse_store_info(self, entry: dict) -> Store:
        """
        Build a Store from one API entry.

        The address and city come from the entry as the chain publishes them.
        The store type is the first word of the store name, which sometimes
        carries the company OIB in front of it.

        Args:
            entry: One entry of the API response

        Returns:
            Store with location info and no items
        """
        name_parts = str(entry.get("store_name", "")).split(" ", 1)
        if name_parts and name_parts[0].isdigit():
            # "27391110825 Minimarket ANTUNA BARRCA 3d, ZADAR"
            name_parts = name_parts[1].split(" ", 1)
        store_type = name_parts[0].lower() if name_parts and name_parts[0] else ""

        address = str(entry.get("address", ""))
        city = str(entry.get("city", ""))

        return Store(
            chain=self.CHAIN,
            store_id=str(entry.get("store_code", "")),
            name=f"Bakmaz {address}, {city}",
            store_type=store_type,
            city=city,
            street_address=address,
            zipcode="",  # The address sometimes carries a ZIP, not as a field
            items=[],
        )

    def iter_stores(self, date: datetime.date) -> Generator[Store, None, None]:
        """
        Fetch and parse all price lists published for the given date.

        Downloads the JSON API, selects the entries for the date, then
        downloads and parses each store's CSV into a Store, yielding it when
        it is complete.

        Args:
            date: The date to fetch price lists for

        Yields:
            Store objects, one per store location, each containing the
            parsed product list
        """
        for entry in self.get_index(date):
            file_name = str(entry.get("file_name", ""))
            url = self.CSV_URL + quote(file_name)

            try:
                logger.info(f"Fetching CSV from: {url}")
                csv_content = self.fetch_text(url, encodings=["windows-1250"])
                products = self.parse_csv(csv_content, delimiter=";")
            except CrawlerBlocked:
                raise  # ends the chain; the stores yielded so far are kept
            except Exception as e:
                logger.error(f"Error processing {url}: {e}", exc_info=True)
                continue

            if not products:
                logger.warning(f"No products parsed from {url}")
                continue

            store = self.parse_store_info(entry)
            store.items = products
            yield store

    def fix_product_data(self, data: dict) -> dict:
        """Mirror the promotional price for the NN 132/2026 format."""
        data = super().fix_product_data(data)

        # Since the NN 132/2026 switch the chain publishes one price column
        # plus the name of the special form of sale, having dropped the
        # separate special price column. When a sale name is present the
        # published price is the promotional one, so mirror it into
        # special_price to keep the "on sale" signal, as for NTL and
        # Gavranović. The regular pre-promo price is no longer published.
        if data.get("special_sale_type") and data.get("special_price") is None:
            data["special_price"] = data.get("price")

        return data


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    crawler = BakmazCrawler()
    stores = crawler.crawl(datetime.date.today())
    print(f"Found {len(stores)} stores")
    for store in stores:
        print(f"  {store.name} ({store.store_id}): {len(store.items)} products")
    if stores and stores[0].items:
        print(f"  Sample product: {stores[0].items[0]}")