"""Practice data: a project to try things with, for who has no file at hand.

The customers of a made-up shop and their orders. The rows are drawn by code with a fixed seed, and only with what
gives the same numbers on every system: `random()` of the standard library, additions and comparisons. So nothing is
downloaded, no file is shipped, and an example in the guide shows what everybody sees.

Customers with a monthly contract, and those who call the support often, leave more often. Age, city, the day of joining
and the newsletter have nothing to do with it. `closing_fee` is only known once somebody has left, so the app has
something to warn about. Some ages are blank, and one city is rare.
"""

from __future__ import annotations

import csv
import datetime as dt
import random
import tempfile
from pathlib import Path

from . import counted
from .data import import_table
from .portable import PipelineError
from .project import Progress, Store, silent

NAME = "practice"
CUSTOMERS, ORDERS = 3000, 9000
CITIES = {"Lisbon": 0.34, "Oslo": 0.29, "Pune": 0.21, "Quito": 0.15, "Tartu": 0.01}
CALLS = {0: 0.30, 1: 0.26, 2: 0.18, 3: 0.12, 4: 0.07, 5: 0.04, 6: 0.02, 7: 0.01}
PRODUCTS = {"coffee": (0.45, 9), "tea": (0.30, 6), "cups": (0.17, 18), "machine": (0.08, 140)}  # share, price
OPENED, FIRST_ORDER, CLOSED = dt.date(2022, 1, 1), dt.date(2024, 1, 1), dt.date(2025, 12, 31)


def rows(seed: int = 11) -> dict[str, list[dict]]:
    """The tables `customers` and `orders`."""
    chance = random.Random(seed).random

    def one_of(shares: dict):
        at = chance()
        for value in shares:
            at -= shares[value]
            if at < 0:
                return value
        return value  # the shares add up to a hair less than 1

    def day(first: dt.date, last: dt.date) -> dt.date:
        return first + dt.timedelta(days=int(chance() * ((last - first).days + 1)))

    customers = []
    for number in range(1001, 1001 + CUSTOMERS):
        monthly, calls = chance() < 0.55, one_of(CALLS)
        leaves = chance() < (0.07 if monthly else 0.01) + calls * (0.09 if monthly else 0.03)
        customers.append(
            {
                "customer_id": number,
                "joined": day(OPENED, FIRST_ORDER),
                "age": 18 + int((chance() + chance()) * 31) if chance() >= 0.08 else None,
                "city": one_of(CITIES),
                "contract": "monthly" if monthly else "yearly",
                "support_calls": calls,
                "newsletter": "yes" if chance() < 0.4 else "no",
                "closing_fee": 10 + 5 * int(chance() * 9) if leaves else 0,
                "left": "yes" if leaves else "no",
            }
        )
    orders = []
    for _ in range(ORDERS):
        product = one_of({name: share for name, (share, _) in PRODUCTS.items()})
        pieces = 1 if product == "machine" else 1 + int(chance() * 4)
        orders.append(
            {
                "customer_id": 1001 + int(chance() * CUSTOMERS),
                "day": max(day(FIRST_ORDER, CLOSED), day(FIRST_ORDER, CLOSED)),  # the shop grows
                "product": product,
                "pieces": pieces,
                "amount": pieces * PRODUCTS[product][1],
            }
        )
    orders.sort(key=lambda o: (o["day"], o["customer_id"]))
    return {"customers": customers, "orders": [{"order_id": n, **o} for n, o in enumerate(orders, 1)]}


def write(folder: Path) -> dict[str, Path]:
    """The tables as CSV files, byte for byte the same everywhere."""
    out = {}
    for name, table in rows().items():
        out[name] = folder / f"{name}.csv"
        with open(out[name], "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, table[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(table)
    return out


def start(path: str | Path = NAME, progress: Progress = silent) -> tuple[Store, bool]:
    """The practice project in this folder, and whether it was made now. One that is there is opened as it was left."""
    path = Path(path).resolve()
    made = not (path / "project.toml").is_file()
    store = Store.create(path, "classification") if made else Store(path)
    if made:
        store.update(lambda manifest: manifest.update(practice=True))
    elif not store.manifest().get("practice"):
        raise PipelineError(f"{path} holds a project of your own. Choose another folder.", "exists")
    if not store.manifest()["tables"]:  # also when the first start was cut off
        with tempfile.TemporaryDirectory() as folder:
            for name, file in write(Path(folder)).items():
                import_table(store, file, name, progress=progress)
        counted.as_it_looks(store)
    return store, made
