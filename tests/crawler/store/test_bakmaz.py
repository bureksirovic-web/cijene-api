"""Offline tests for the Bakmaz crawler.

The CSV fixture is the header and three rows of a real store file from
2026-12-06 (quoted semicolon, comma decimals), covering a regular row, an
"Akcija" sale row and an unavailable row. The API fixture is two entries in
the shape of bakmaz.hr/api/cjenici.php.
"""

import datetime
import json

import pytest

from crawler.store.bakmaz import BakmazCrawler

# Header and rows of "27391110825_Minimarket_ANTUNA BARRCA 3d_ZADAR_4201_
# cjenik_robe_15035_20261206_0642.csv", as published (windows-1250, CRLF).
CSV_TEXT = (
    '"Naziv proizvoda";"Šifra proizvoda";"Marka proizvoda";"Neto količina";'
    '"Jedinica mjere";"Maloprodajna cijena";"Naziv posebnog oblika prodaje";'
    '"Cijena za jedinicu mjere";"Barkod";"Bazna cijena";"Kategorija '
    'proizvoda";"Dostupnost"\r\n'
    '"ACETO BALSAMICO MONARI STANDARD 250ml";"4025857";"SALVIA D.O.O.";",25";'
    '"kg";"2,49";"";"9,96";"8003185006012";"2,49";"Hrana";"nedostupno"\r\n'
    '"BOBI PIKANT SNACK 70g  #20";"1514497";"FILIR d.o.o.";",07";"kg";",79";'
    '"Akcija";"11,29";"3858891590080";",95";"Hrana";"dostupno"\r\n'
    '"BOMB.BEBETO SPAGHETTI APPLE 80g";"1520158";"FILIR d.o.o.";",08";"kg";'
    '",75";"";"9,38";"8690146679615";"1,05";"Hrana";"nedostupno"\r\n'
)

API_ENTRY = {
    "id": "40806aae",
    "store_name": "27391110825 Minimarket ANTUNA BARRCA 3d, ZADAR",
    "store_type": "27391110825",
    "address": "Minimarket ANTUNA BARRCA 3d",
    "city": "ZADAR",
    "store_code": "4201",
    "file_name": "27391110825_Minimarket_ANTUNA BARRCA 3d_ZADAR_4201_"
    "cjenik_robe_15035_20261206_0642.csv",
    "published_for": "2026-12-06",
    "published_at": "2026-12-06T05:42:38+00:00",
}


def test_current_format_parses():
    products = BakmazCrawler().parse_csv(CSV_TEXT, delimiter=";")

    assert len(products) == 3
    regular, sale, unavailable = products

    assert regular.product == "ACETO BALSAMICO MONARI STANDARD 250ml"
    assert regular.product_id == "4025857"
    assert str(regular.price) == "2.49"
    assert str(regular.unit_price) == "9.96"
    assert str(regular.anchor_price) == "2.49"
    assert regular.anchor_price_date is None  # "Bazna cijena" states no date
    assert regular.available is False
    assert regular.barcode == "8003185006012"


def test_sale_row_mirrors_the_promotional_price():
    products = BakmazCrawler().parse_csv(CSV_TEXT, delimiter=";")
    sale = products[1]

    assert sale.special_sale_type == "Akcija"
    assert str(sale.price) == "0.79"
    # The separate special price column is gone; the published price is the
    # sale price, so it is mirrored into special_price.
    assert str(sale.special_price) == "0.79"
    assert str(sale.anchor_price) == "0.95"
    assert sale.available is True


def test_pre_migration_anchor_spelling_still_parses():
    text = CSV_TEXT.replace('"Bazna cijena"', '"Sidrena cijena na 2.5.2025"')
    products = BakmazCrawler().parse_csv(text, delimiter=";")

    assert len(products) == 3
    assert str(products[0].anchor_price) == "2.49"


def test_unknown_anchor_column_abandons_the_file():
    text = CSV_TEXT.replace('"Bazna cijena"', '"Sidrena cijena na 1.1.2030"')
    with pytest.raises(ValueError, match="Missing required column"):
        BakmazCrawler().parse_csv(text, delimiter=";")


def test_missing_required_column_raises():
    text = CSV_TEXT.replace('"Bazna cijena";', "")
    with pytest.raises(ValueError, match="Missing required column"):
        BakmazCrawler().parse_csv(text, delimiter=";")


def test_store_info_from_api_entry():
    store = BakmazCrawler().parse_store_info(API_ENTRY)

    assert store.chain == "bakmaz"
    assert store.store_id == "4201"
    assert store.store_type == "minimarket"
    assert store.city == "ZADAR"
    assert store.street_address == "Minimarket ANTUNA BARRCA 3d"


def test_store_info_without_oib_prefix():
    entry = dict(
        API_ENTRY,
        store_name="Minimarket Ante Starcevica 57, PRIDRAGA",
        address="Minimarket Ante Starcevica 57",
        city="PRIDRAGA",
    )
    store = BakmazCrawler().parse_store_info(entry)

    assert store.store_type == "minimarket"
    assert store.city == "PRIDRAGA"


def _fake_fetch(entries):
    def fetch(url, **kwargs):
        if url == BakmazCrawler.API_URL:
            return json.dumps(entries)
        raise AssertionError(f"unexpected URL {url}")

    return fetch


def test_index_selects_only_the_requested_date(monkeypatch):
    other = dict(API_ENTRY, published_for="2026-12-05")
    crawler = BakmazCrawler()
    monkeypatch.setattr(crawler, "fetch_text", _fake_fetch([API_ENTRY, other]))

    selected = crawler.get_index(datetime.date(2026, 12, 6))

    assert selected == [API_ENTRY]


def test_index_drops_entries_without_csv(monkeypatch):
    bad = dict(API_ENTRY, file_name="readme.txt")
    crawler = BakmazCrawler()
    monkeypatch.setattr(crawler, "fetch_text", _fake_fetch([API_ENTRY, bad]))

    selected = crawler.get_index(datetime.date(2026, 12, 6))

    assert selected == [API_ENTRY]


def test_date_without_entries_yields_no_stores(monkeypatch):
    crawler = BakmazCrawler()
    monkeypatch.setattr(crawler, "fetch_text", _fake_fetch([]))

    assert list(crawler.iter_stores(datetime.date(2026, 12, 6))) == []