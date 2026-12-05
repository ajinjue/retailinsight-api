"""Generate the synthetic retail datasets and test fixtures (Build Guide step 3.1).

Usage:
  uv run python scripts/generate_data.py            write every file under the repository
  uv run python scripts/generate_data.py --check    regenerate in a temporary folder and compare
                                                    with tests/fixtures/data_checksums.json
  uv run python scripts/generate_data.py --out DIR  write under DIR instead of the repository

Everything is seeded and platform-independent: money is kept in integer cents, numbers and dates
are formatted by hand (no locale module, no float repr), text files are written as exact bytes,
and the expected profiles use exact fractions. For .xlsx files the checksum covers each zip
member's contents, because zlib versions compress the same bytes differently.

Outputs (paths relative to the root):
  sample-data/demo_retail_clean.csv        about 20,000 order lines, 2025-06-01 to 2026-11-30
  sample-data/demo_retail_messy.csv/.xlsx  the same lines with data-quality problems
  sample-data/manifest.json                seed, date range and the deliberate patterns
  tests/fixtures/uploads/                  platform variants of the first 1,000 clean lines
  tests/fixtures/edge/                     edge-case files (headers, NaN/inf, long text, DST)
  tests/fixtures/expected_profile_*.json   exact expected profile numbers
  tests/fixtures/data_checksums.json       checksum of every file above
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import pathlib
import re
import statistics
import sys
import tempfile
import zipfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Any

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEED = 20250601
START = date(2025, 6, 1)
END = date(2026, 11, 30)  # 18 months, inclusive
TARGET_LINES = 20_000
SAMPLE_LINES = 1_000  # platform variants use the first 1,000 clean lines (small, fast fixtures)
FIXED_XLSX_TIME = datetime(2026, 1, 1, 0, 0, 0)

COLUMNS = [
    "transaction_id",
    "transaction_date",
    "product_id",
    "product_name",
    "category",
    "quantity",
    "unit_price",
    "discount_amount",
    "sales_amount",
    "cost_amount",
    "sales_channel",
    "store_location",
    "payment_method",
]
MONEY_COLUMNS = ["unit_price", "discount_amount", "sales_amount", "cost_amount"]
CATEGORICAL_COLUMNS = ["category", "sales_channel", "store_location", "payment_method"]
STRING_COLUMNS = ["transaction_id", "product_id", "product_name"]

# Deliberate patterns (also written to sample-data/manifest.json for the answer key).
WEEKDAY_FACTOR = [0.80, 0.85, 0.90, 1.00, 1.15, 1.35, 1.10]  # Monday .. Sunday
SPECIAL_DAYS = {
    date(2025, 11, 28): 2.6,  # Black Friday
    date(2026, 11, 27): 2.6,  # Black Friday
    date(2025, 12, 26): 2.2,  # Boxing Day
    date(2025, 12, 25): 0.3,  # Christmas Day: most stores closed
    date(2026, 1, 1): 0.4,  # New Year's Day
}
DECEMBER_PEAK = 1.6  # 1-24 December
TREND = 0.15  # demand grows 15 % across the 18 months
OUTLIER_DAYS = [date(2025, 8, 14), date(2026, 2, 10), date(2026, 7, 22)]
OUTLIER_BULK_LINES = 5  # extra bulk lines (20-60 units) on each outlier day

CHANNELS = (["Online", "In-store", "Marketplace"], [0.35, 0.50, 0.15])
LOCATIONS = ["Toronto Downtown", "Mississauga", "Ottawa", "Montréal"]
LOCATION_WEIGHTS = {
    "In-store": [0.35, 0.25, 0.20, 0.20],
    "Online": [0.40, 0.40, 0.10, 0.10],
    "Marketplace": [0.20, 0.60, 0.10, 0.10],
}
PAYMENTS = {
    "In-store": (["Credit card", "Debit card", "Cash", "Gift card"], [0.45, 0.35, 0.15, 0.05]),
    "Online": (["Credit card", "PayPal", "Gift card"], [0.60, 0.30, 0.10]),
    "Marketplace": (["Credit card", "PayPal", "Gift card"], [0.60, 0.30, 0.10]),
}
DISCOUNT_RATES = [5, 10, 15, 20, 25, 30]  # percent

# category: (min price cents, max price cents, cost ratio low, high, 15 product names).
# Names include accented French and a euro sign, all encodable in Windows-1252.
CATALOGUE: dict[str, tuple[int, int, float, float, list[str]]] = {
    "Electronics": (
        1_500,
        40_000,
        0.55,
        0.75,
        [
            "Wireless Earbuds",
            "Bluetooth Speaker",
            "USB-C Charger 65W",
            "Smart Watch",
            "Noise-Cancelling Headphones",
            "Portable Power Bank",
            "4K Streaming Stick",
            "Mechanical Keyboard",
            "Wireless Mouse",
            "HDMI Cable 2 m",
            "Webcam 1080p",
            "Smart Plug (2-pack)",
            "Tablet Stand",
            "Adaptateur de voyage € (EU)",
            "Écouteurs sport",
        ],
    ),
    "Home & Kitchen": (
        1_000,
        25_000,
        0.45,
        0.65,
        [
            "Chef's Knife 8 in",
            "Non-Stick Frying Pan",
            "French Press 1 L",
            "Café au lait mug",
            "Mélangeur 5 vitesses",
            "Cast Iron Skillet",
            "Cutting Board Set",
            "Electric Kettle",
            "Crème brûlée torch",
            "Glass Storage Containers",
            "Bath Towel Set",
            "Scented Candle",
            "Throw Blanket",
            "Desk Lamp",
            "Spice Rack",
        ],
    ),
    "Apparel": (
        1_500,
        15_000,
        0.40,
        0.60,
        [
            "Merino Wool Socks",
            "Rain Jacket",
            "Tuque en laine",
            "Écharpe tricotée",
            "Classic Hoodie",
            "Slim Fit Jeans",
            "Cotton T-Shirt",
            "Fleece Vest",
            "Leather Gloves",
            "Running Shorts",
            "Winter Parka",
            "Baseball Cap",
            "Linen Shirt",
            "Chino Pants",
            "Puffer Jacket",
        ],
    ),
    "Beauty": (
        800,
        8_000,
        0.35,
        0.55,
        [
            "Hydrating Face Cream",
            "Lip Balm Trio",
            "Shampoo 500 ml",
            "Conditioner 500 ml",
            "Sunscreen SPF 50",
            "Body Lotion",
            "Crème mains karité",
            "Eau de toilette 50 ml",
            "Makeup Brush Set",
            "Nail Polish",
            "Face Mask (5-pack)",
            "Hair Dryer",
            "Beard Oil",
            "Bath Bombs (4-pack)",
            "Sérum vitamine C",
        ],
    ),
    "Toys & Games": (
        1_000,
        12_000,
        0.45,
        0.65,
        [
            "Building Blocks Set",
            "Jigsaw Puzzle 1000 pc",
            "Board Game: Trade Routes",
            "Plush Bear",
            "Remote Control Car",
            "Card Game Classic",
            "Science Kit",
            "Wooden Train Set",
            "Art Supplies Kit",
            "Doll House",
            "Yo-yo Pro",
            "Puzzle Cube",
            "Jeu de société Québec",
            "Kite",
            "Marble Run",
        ],
    ),
    "Sports & Outdoors": (
        1_500,
        30_000,
        0.50,
        0.70,
        [
            "Yoga Mat",
            "Water Bottle 1 L",
            "Hiking Backpack 30 L",
            "Resistance Bands",
            "Camping Lantern",
            "Trekking Poles",
            "Bike Helmet",
            "Foam Roller",
            "Insulated Tumbler",
            "Sleeping Bag",
            "Raquettes à neige",
            "Fitness Tracker Band",
            "Jump Rope",
            "Tent 2-Person",
            "Hockey Stick",
        ],
    ),
    "Grocery": (
        300,
        3_000,
        0.55,
        0.75,
        [
            "Sirop d'érable 500 ml",
            "Pâte à crêpes mix",
            "Thé glacé pêche",
            "Dark Roast Coffee 1 kg",
            "Organic Granola",
            "Extra Virgin Olive Oil",
            "Sea Salt Chips",
            "Almond Butter",
            "Green Tea (20 bags)",
            "Sparkling Water 12-pack",
            "Pasta Sauce",
            "Chocolat noir 70 %",
            "Trail Mix",
            "Honey 500 g",
            "Oat Milk 1 L",
        ],
    ),
    "Books & Stationery": (
        300,
        6_000,
        0.40,
        0.60,
        [
            "Cahier ligné A5",
            "Pens, 12-pack",
            "Hardcover Notebook",
            "Desk Planner 2026",
            "Sticky Notes",
            "Fountain Pen",
            "Highlighters (6)",
            "Bestseller Novel",
            "Cookbook: Weeknight Meals",
            "Watercolour Set",
            "Sketchbook",
            "Bookmarks (3)",
            "Agenda français",
            "Gel Pens (10)",
            "Colouring Book",
        ],
    ),
}

# Messy-file problems.
CATEGORY_VARIANTS = {
    "Electronics": ["electronics ", "Elec."],
    "Home & Kitchen": ["Home and Kitchen", "home & kitchen"],
    "Toys & Games": ["Toys and Games"],
    "Apparel": ["apparel"],
    "Books & Stationery": ["Books and Stationery"],
}
VARIANT_SHARE = 0.12
MISSING_SHARE = {
    "transaction_date": 0.003,
    "product_name": 0.005,
    "category": 0.010,
    "quantity": 0.003,
    "discount_amount": 0.010,
    "cost_amount": 0.030,
    "store_location": 0.015,
    "payment_method": 0.020,
}
CURRENCY_SHARE = {"unit_price": 0.05, "sales_amount": 0.08}
NEGATIVE_QUANTITIES = 15
DUPLICATE_SHARE = 0.02
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DATE_FORMATS: list[tuple[str, float, Callable[[date], str]]] = [
    ("iso", 0.70, lambda d: d.isoformat()),
    ("ymd_slash", 0.10, lambda d: f"{d.year}/{d.month:02d}/{d.day:02d}"),
    ("mon_d_y", 0.10, lambda d: f"{MONTHS[d.month - 1]} {d.day:02d}, {d.year}"),
    ("d_mon_y", 0.10, lambda d: f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year}"),
]
DATE_FORMAT_PATTERNS = {
    "iso": r"\d{4}-\d{2}-\d{2}",
    "ymd_slash": r"\d{4}/\d{2}/\d{2}",
    "mon_d_y": r"[A-Z][a-z]{2} \d{2}, \d{4}",
    "d_mon_y": r"\d{2}-[A-Z][a-z]{2}-\d{4}",
}


# ----- clean data -----


@dataclass(frozen=True)
class Product:
    product_id: str
    name: str
    category: str
    price_cents: int
    cost_cents: int


@dataclass(frozen=True)
class Line:
    transaction_id: str
    day: date
    product: Product
    quantity: int
    discount_cents: int
    channel: str
    location: str
    payment: str

    @property
    def sales_cents(self) -> int:  # gross: quantity x unit price (net_sales comes from enrichment)
        return self.quantity * self.product.price_cents

    @property
    def cost_cents(self) -> int:
        return self.quantity * self.product.cost_cents


def build_products(rng: np.random.Generator) -> list[Product]:
    products = []
    number = 1001
    for category, (low, high, cost_low, cost_high, names) in CATALOGUE.items():
        for name in names:
            price = int(rng.integers(low // 50, high // 50 + 1)) * 50 - 1  # prices end in .49/.99
            ratio = cost_low + (cost_high - cost_low) * float(rng.random())
            cost = int(round(price * ratio))
            products.append(Product(f"P{number}", name, category, price, cost))
            number += 1
    return products


def day_weights() -> list[tuple[date, float]]:
    total_days = (END - START).days
    weights = []
    for offset in range(total_days + 1):
        day = START + timedelta(days=offset)
        weight = WEEKDAY_FACTOR[day.weekday()] * (1 + TREND * offset / total_days)
        if day.month == 12 and day.day <= 24:
            weight *= DECEMBER_PEAK
        weight *= SPECIAL_DAYS.get(day, 1.0)
        weights.append((day, weight))
    return weights


def _pick(rng: np.random.Generator, options: Sequence[str], weights: Sequence[float]) -> str:
    return options[int(rng.choice(len(options), p=weights))]


def _discount(rng: np.random.Generator, day: date, gross_cents: int) -> int:
    promo = day.month == 12 or day in SPECIAL_DAYS
    if rng.random() >= (0.60 if promo else 0.25):
        return 0
    rate = DISCOUNT_RATES[int(rng.integers(len(DISCOUNT_RATES)))]
    return gross_cents * rate // 100


def _line(
    rng: np.random.Generator, day: date, product: Product, quantity: int, number: int
) -> Line:
    channel = _pick(rng, *CHANNELS)
    location = _pick(rng, LOCATIONS, LOCATION_WEIGHTS[channel])
    payment = _pick(rng, *PAYMENTS[channel])
    discount = _discount(rng, day, quantity * product.price_cents)
    return Line(f"TX{number:06d}", day, product, quantity, discount, channel, location, payment)


def build_lines(rng: np.random.Generator, products: list[Product]) -> list[Line]:
    weights = day_weights()
    total = sum(w for _, w in weights)
    popularity = np.array([1 / (rank + 1) ** 0.8 for rank in range(len(products))])
    rng.shuffle(popularity)
    popularity /= popularity.sum()
    lines: list[Line] = []
    for day, weight in weights:
        count = int(rng.poisson(TARGET_LINES * weight / total))
        for _ in range(count):
            product = products[int(rng.choice(len(products), p=popularity))]
            quantity = min(int(rng.geometric(0.55)), 8)
            lines.append(_line(rng, day, product, quantity, len(lines) + 1))
        if day in OUTLIER_DAYS:
            for _ in range(OUTLIER_BULK_LINES):
                product = products[int(rng.integers(len(products)))]
                quantity = int(rng.integers(20, 61))
                lines.append(_line(rng, day, product, quantity, len(lines) + 1))
    return lines


# ----- formatting -----


def money(cents: int, decimal_sep: str = ".") -> str:
    sign = "-" if cents < 0 else ""
    whole, rest = divmod(abs(cents), 100)
    return f"{sign}{whole}{decimal_sep}{rest:02d}"


def currency_string(cents: int) -> str:
    whole, rest = divmod(cents, 100)
    return f"${whole:,}.{rest:02d}"


def line_values(line: Line) -> dict[str, Any]:
    """Typed values (date, int, cents as int) for profiles and spreadsheets."""
    return {
        "transaction_id": line.transaction_id,
        "transaction_date": line.day,
        "product_id": line.product.product_id,
        "product_name": line.product.name,
        "category": line.product.category,
        "quantity": line.quantity,
        "unit_price": line.product.price_cents,
        "discount_amount": line.discount_cents,
        "sales_amount": line.sales_cents,
        "cost_amount": line.cost_cents,
        "sales_channel": line.channel,
        "store_location": line.location,
        "payment_method": line.payment,
    }


def line_strings(
    line: Line, decimal_sep: str = ".", day_format: Callable[[date], str] = date.isoformat
) -> list[str]:
    values = line_values(line)
    out = []
    for column in COLUMNS:
        value = values[column]
        if column in MONEY_COLUMNS:
            out.append(money(value, decimal_sep))
        elif column == "transaction_date":
            out.append(day_format(value))
        else:
            out.append(str(value))
    return out


def csv_text(rows: Sequence[Sequence[str]], delimiter: str = ",", newline: str = "\n") -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator=newline)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    return buffer.getvalue()


# ----- messy data -----


def _mask(rng: np.random.Generator, n: int, share: float) -> list[int]:
    return sorted(int(i) for i in rng.choice(n, size=round(n * share), replace=False))


def make_messy(rng: np.random.Generator, lines: list[Line]) -> list[list[str]]:
    rows = [line_strings(line) for line in lines]
    n = len(rows)
    col = {name: i for i, name in enumerate(COLUMNS)}
    for i, line in enumerate(lines):
        variants = CATEGORY_VARIANTS.get(line.product.category)
        if variants and rng.random() < VARIANT_SHARE:
            rows[i][col["category"]] = variants[int(rng.integers(len(variants)))]
        fmt = int(rng.choice(len(DATE_FORMATS), p=[share for _, share, _ in DATE_FORMATS]))
        rows[i][col["transaction_date"]] = DATE_FORMATS[fmt][2](line.day)
    for column, share in CURRENCY_SHARE.items():
        for i in _mask(rng, n, share):
            cents = line_values(lines[i])[column]
            rows[i][col[column]] = currency_string(cents)
    for i in _mask(rng, n, NEGATIVE_QUANTITIES / n):
        rows[i][col["quantity"]] = str(-lines[i].quantity)
    for column, share in MISSING_SHARE.items():
        for i in _mask(rng, n, share):
            rows[i][col[column]] = ""
    duplicates = set(_mask(rng, n, DUPLICATE_SHARE))
    messy = []
    for i, row in enumerate(rows):
        messy.append(row)
        if i in duplicates:
            messy.append(list(row))
    return messy


# ----- spreadsheets -----

PLAIN_NUMBER = re.compile(r"-?\d+(\.\d+)?")


def typed_cell(column: str, text: str) -> Any:
    """How a person's Excel would hold a messy CSV value: numbers and ISO dates typed, rest text."""
    if text == "":
        return None
    if column == "transaction_date" and re.fullmatch(DATE_FORMAT_PATTERNS["iso"], text):
        return date.fromisoformat(text)
    if column in MONEY_COLUMNS or column == "quantity":
        match = PLAIN_NUMBER.fullmatch(text)
        if match:
            return float(text) if match.group(1) else int(text)
    return text


def clean_cells(line: Line) -> list[Any]:
    values = line_values(line)
    return [values[c] / 100 if c in MONEY_COLUMNS else values[c] for c in COLUMNS]


def write_openpyxl(path: pathlib.Path, rows: Sequence[Sequence[Any]]) -> None:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    workbook = Workbook(write_only=True)  # streams rows: several times faster for 20,000 lines
    sheet = workbook.create_sheet("Sales")
    sheet.append(COLUMNS)
    for row in rows:
        cells: list[Any] = []
        for value in row:
            if isinstance(value, date):
                cell = WriteOnlyCell(sheet, value=value)
                cell.number_format = "yyyy-mm-dd"
                cells.append(cell)
            else:
                cells.append(value)
        sheet.append(cells)
    workbook.properties.creator = "RetailInsight AI generator"
    workbook.properties.created = FIXED_XLSX_TIME
    workbook.properties.modified = FIXED_XLSX_TIME
    workbook.save(path)
    normalise_xlsx(path)


def write_xlsxwriter(path: pathlib.Path, rows: Sequence[Sequence[Any]]) -> None:
    import xlsxwriter

    # in_memory: no temporary text files, whose newlines Windows would turn into CRLF.
    workbook = xlsxwriter.Workbook(str(path), {"in_memory": True})
    workbook.set_properties({"author": "RetailInsight AI generator", "created": FIXED_XLSX_TIME})
    sheet = workbook.add_worksheet("Sales")
    date_format = workbook.add_format({"num_format": "yyyy-mm-dd"})
    sheet.write_row(0, 0, COLUMNS)
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            if isinstance(value, date):
                sheet.write_datetime(
                    r, c, datetime(value.year, value.month, value.day), date_format
                )
            else:
                sheet.write(r, c, value)
    workbook.close()
    normalise_xlsx(path)


def normalise_xlsx(path: pathlib.Path) -> None:
    """Fixed zip timestamps and document dates, so a rerun gives the same members."""
    with zipfile.ZipFile(path) as source:
        members = [(info.filename, source.read(info)) for info in source.infolist()]
    stamp = FIXED_XLSX_TIME.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in members:
            if name == "docProps/core.xml":
                data = re.sub(
                    rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*", rb"\g<1>" + stamp, data
                )
            info = zipfile.ZipInfo(name, date_time=FIXED_XLSX_TIME.timetuple()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, data)


# ----- platform variants and edge cases -----


def upload_variants(sample: list[Line]) -> dict[str, bytes]:
    plain = [line_strings(line) for line in sample]
    comma = [line_strings(line, ",") for line in sample]
    european = [line_strings(line, ",", lambda d: d.strftime("%d/%m/%Y")) for line in sample]
    return {
        "clean_crlf.csv": csv_text(plain, newline="\r\n").encode("utf-8"),
        "clean_utf8_bom.csv": b"\xef\xbb\xbf" + csv_text(plain).encode("utf-8"),
        "clean_cp1252.csv": csv_text(plain, newline="\r\n").encode("cp1252"),
        # French-Canadian Excel ("CSV UTF-8"): semicolons, decimal commas, ISO dates.
        "clean_semicolon_fr_ca.csv": b"\xef\xbb\xbf" + csv_text(comma, ";", "\r\n").encode("utf-8"),
        # European Excel ("CSV"): semicolons, decimal commas, day/month/year, Windows-1252.
        "clean_semicolon_eu.csv": csv_text(european, ";", "\r\n").encode("cp1252"),
        "clean_tab.tsv": csv_text(plain, "\t").encode("utf-8"),
    }


def edge_files() -> dict[str, bytes]:
    long_text = "Lorem ipsum dolor sit amet. " * 1_500  # 42,000 characters, above Excel's limit
    return {
        "headers_blank_duplicate_emoji.csv": (
            ",sales_amount,sales_amount,📦 product, ,Unnamed: 5,category\n"
            "r1,10.50,11.00,Mug,x,y,Home & Kitchen\n"
            "r2,20.00,21.00,Kite,x,y,Toys & Games\n"
            "r3,30.25,31.00,Yoga Mat,x,y,Sports & Outdoors\n"
        ).encode(),
        "nan_infinite.csv": (
            b"transaction_id,sales_amount,quantity,cost_amount\n"
            b"e1,10.00,1,4.00\ne2,NaN,2,nan\ne3,inf,3,5.00\ne4,-inf,1,-Infinity\n"
            b"e5,,2,\ne6,1e309,1,3.00\ne7,12.50,#N/A,6.00\ne8,7.25,1,NULL\n"
        ),
        "long_text.csv": (
            "transaction_id,product_name,note\n"
            f'l1,Mug,"{long_text}"\n'
            f'l2,"{long_text[:5_000]}",short\n'
            'l3,Kite,"line one\nline two, with a comma and ""quotes"""\n'
        ).encode(),
        "dst_toronto.csv": (
            b"transaction_id,transaction_datetime,sales_amount,note\n"
            b"d1,2025-03-09 01:30:00,10.00,before the spring-forward gap\n"
            b"d2,2025-03-09 02:30:00,11.00,does not exist in America/Toronto\n"
            b"d3,2025-03-09 03:30:00,12.00,after the gap (EDT)\n"
            b"d4,2025-11-02 00:59:59,13.00,before the fall-back hour\n"
            b"d5,2025-11-02 01:30:00,14.00,ambiguous: EDT or EST\n"
            b"d6,2025-11-02 01:30:00-05:00,15.00,explicit EST offset\n"
            b"d7,2025-11-02 01:30:00-04:00,16.00,explicit EDT offset\n"
            b"d8,2026-03-08 02:15:00,17.00,does not exist in America/Toronto\n"
            b"d9,2026-11-01 01:45:00,18.00,ambiguous: EDT or EST\n"
            b"d10,2026-11-01T06:45:00Z,19.00,UTC\n"
        ),
    }


# ----- expected profiles (exact) -----


def _number(value: Fraction | float, places: int = 6) -> float:
    return round(float(value), places)


def numeric_summary(values: list[int], scale: int = 1) -> dict[str, Any]:
    ordered = sorted(values)
    n = len(ordered)
    mean = Fraction(sum(ordered), n * scale)
    median = Fraction(statistics.median_low(ordered) + statistics.median_high(ordered), 2 * scale)
    std = math.sqrt(statistics.variance([Fraction(v, scale) for v in ordered])) if n > 1 else 0.0
    return {
        "count": n,
        "mean": _number(mean),
        "median": _number(median),
        "min": _number(Fraction(ordered[0], scale)),
        "max": _number(Fraction(ordered[-1], scale)),
        "std": _number(std),
        "sum": _number(Fraction(sum(ordered), scale), 2),
    }


def top_values(values: list[str], k: int = 5) -> list[list[Any]]:
    counts = Counter(values)
    return [[v, c] for v, c in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:k]]


def clean_profile(lines: list[Line], source: str) -> dict[str, Any]:
    records = [line_values(line) for line in lines]
    columns: dict[str, Any] = {}
    for column in COLUMNS:
        values = [r[column] for r in records]
        entry: dict[str, Any] = {"missing": 0, "missing_pct": 0.0, "unique": len(set(values))}
        if column == "transaction_date":
            entry |= {
                "type": "date",
                "min": min(values).isoformat(),
                "max": max(values).isoformat(),
            }
        elif column == "quantity":
            entry |= {"type": "integer"} | numeric_summary(values)
        elif column in MONEY_COLUMNS:
            entry |= {"type": "decimal"} | numeric_summary(values, scale=100)
        elif column in CATEGORICAL_COLUMNS:
            entry |= {"type": "category", "top_values": top_values(values)}
        else:
            entry |= {"type": "string"}
        columns[column] = entry
    return {
        "source": source,
        "rows": len(records),
        "columns": len(COLUMNS),
        "column_names": COLUMNS,
        "duplicate_rows": 0,
        "column_profiles": columns,
        "notes": "numeric std is the sample standard deviation (ddof=1); median of an even count "
        "is the mean of the two middle values; top_values ties break alphabetically",
    }


def _date_format_of(text: str) -> str:
    for name, pattern in DATE_FORMAT_PATTERNS.items():
        if re.fullmatch(pattern, text):
            return name
    return "missing" if text == "" else "other"


def messy_profile(rows: list[list[str]], source: str) -> dict[str, Any]:
    col = {name: i for i, name in enumerate(COLUMNS)}
    seen: set[tuple[str, ...]] = set()
    duplicates = 0
    for row in rows:
        key = tuple(row)
        duplicates += key in seen
        seen.add(key)
    canonical = set(CATALOGUE)
    return {
        "source": source,
        "rows": len(rows),
        "columns": len(COLUMNS),
        "column_names": COLUMNS,
        "duplicate_rows": duplicates,
        "missing": {c: sum(1 for r in rows if r[col[c]] == "") for c in COLUMNS},
        "injected": {
            "date_formats": dict(
                Counter(_date_format_of(r[col["transaction_date"]]) for r in rows)
            ),
            "currency_strings": {
                c: sum(1 for r in rows if r[col[c]].startswith("$")) for c in CURRENCY_SHARE
            },
            "category_variants": dict(
                Counter(r[col["category"]] for r in rows if r[col["category"]] not in canonical)
                - Counter({"": len(rows)})
            ),
            "negative_quantities": sum(1 for r in rows if r[col["quantity"]].startswith("-")),
        },
        "notes": "counts are of raw cells in the CSV; an exact duplicate is a row identical to an "
        "earlier row in every column; the .xlsx holds the same values (plain numbers and ISO dates "
        "as typed cells, everything else as text), so these counts hold for it too",
    }


# ----- writing and checksums -----


def write_bytes(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def file_checksum(path: pathlib.Path) -> str:
    if path.suffix == ".xlsx":
        digest = hashlib.sha256()
        with zipfile.ZipFile(path) as archive:
            for name in sorted(archive.namelist()):
                digest.update(name.encode() + b"\0" + archive.read(name) + b"\0")
        return "zip-content:" + digest.hexdigest()
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(lines: list[Line], messy_rows: int) -> dict[str, Any]:
    return {
        "seed": SEED,
        "business": "Demo Retail Co.",
        "date_range": [START.isoformat(), END.isoformat()],
        "clean_rows": len(lines),
        "messy_rows": messy_rows,
        "sample_rows": SAMPLE_LINES,
        "sales_amount": "gross: quantity x unit_price; net sales = sales_amount - discount_amount",
        "weekday_factor_mon_to_sun": WEEKDAY_FACTOR,
        "december_peak_1_to_24": DECEMBER_PEAK,
        "special_days": {d.isoformat(): f for d, f in SPECIAL_DAYS.items()},
        "trend_over_period": TREND,
        "outlier_days": [d.isoformat() for d in OUTLIER_DAYS],
        "outlier_bulk_lines_per_day": OUTLIER_BULK_LINES,
    }


def generate(root: pathlib.Path) -> list[pathlib.Path]:
    """Write every output under root; return the written paths (for the checksum file)."""
    rng = np.random.default_rng(SEED)
    products = build_products(rng)
    lines = build_lines(rng, products)
    messy = make_messy(rng, lines)
    sample = lines[:SAMPLE_LINES]
    sample_text = "".join(line.product.name for line in sample)
    assert "€" in sample_text and "é" in sample_text  # noqa: S101 - the cp1252 variants need both

    data_dir, fixtures = root / "sample-data", root / "tests" / "fixtures"
    outputs: dict[pathlib.Path, bytes] = {
        data_dir / "demo_retail_clean.csv": csv_text([line_strings(x) for x in lines]).encode(),
        data_dir / "demo_retail_messy.csv": csv_text(messy).encode(),
        data_dir / "manifest.json": json_bytes(manifest(lines, len(messy))),
        fixtures / "expected_profile_clean.json": json_bytes(
            clean_profile(lines, "sample-data/demo_retail_clean.csv")
        ),
        fixtures / "expected_profile_clean_sample.json": json_bytes(
            clean_profile(sample, "tests/fixtures/uploads/* (first 1,000 clean lines)")
        ),
        fixtures / "expected_profile_messy.json": json_bytes(
            messy_profile(messy, "sample-data/demo_retail_messy.csv and .xlsx")
        ),
    }
    outputs |= {fixtures / "uploads" / k: v for k, v in upload_variants(sample).items()}
    outputs |= {fixtures / "edge" / k: v for k, v in edge_files().items()}
    for path, data in outputs.items():
        write_bytes(path, data)

    spreadsheets = {
        data_dir / "demo_retail_messy.xlsx": (
            write_openpyxl,
            [[typed_cell(c, v) for c, v in zip(COLUMNS, r, strict=True)] for r in messy],
        ),
        fixtures / "uploads" / "clean_openpyxl.xlsx": (
            write_openpyxl,
            [clean_cells(x) for x in sample],
        ),
        fixtures / "uploads" / "clean_xlsxwriter.xlsx": (
            write_xlsxwriter,
            [clean_cells(x) for x in sample],
        ),
    }
    for path, (writer, rows) in spreadsheets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        writer(path, rows)
    return sorted([*outputs, *spreadsheets])


CHECKSUMS = pathlib.Path("tests") / "fixtures" / "data_checksums.json"


def checksums(root: pathlib.Path, paths: list[pathlib.Path]) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): file_checksum(p) for p in paths}


def compare(expected: dict[str, str], actual: dict[str, str]) -> list[str]:
    problems = [f"missing: {name}" for name in sorted(expected.keys() - actual.keys())]
    problems += [f"unexpected: {name}" for name in sorted(actual.keys() - expected.keys())]
    problems += [
        f"changed: {name}"
        for name in sorted(expected.keys() & actual.keys())
        if expected[name] != actual[name]
    ]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--out", type=pathlib.Path, default=ROOT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        expected = json.loads((ROOT / CHECKSUMS).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            problems = compare(expected, checksums(root, generate(root)))
        for problem in problems:
            print("FAIL", problem)
        print("generate_data: reproducible" if not problems else f"{len(problems)} difference(s)")
        return 1 if problems else 0
    root = args.out.resolve()
    sums = checksums(root, generate(root))
    write_bytes(root / CHECKSUMS, json_bytes(sums))
    print(f"wrote {len(sums)} files and {CHECKSUMS.as_posix()} under {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
