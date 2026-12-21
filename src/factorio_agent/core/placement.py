"""Placement costs for the ground rail pieces supported by the site planner."""

from collections import Counter

RAIL_COST = {"straight-rail": 1, "curved-rail-a": 3, "curved-rail-b": 3}


def rail_bounds(row):
    """Conservative half-open bounds shared by site planning and the live ore check."""
    x, y = row["position"]["x"], row["position"]["y"]
    px = py = 1
    if row["name"] == "curved-rail-b":
        px = py = 3
    elif row["name"] == "curved-rail-a":
        px, py = (4, 2) if row.get("direction", 0) & 4 else (2, 4)
    return x - px, y - py, x + px, y + py


def placement_count(row):
    return RAIL_COST.get(row["name"], 1)


def placement_bill(rows):
    bill = Counter()
    for row in rows:
        name = row["name"]
        item = row.get("item") or ("rail" if name in RAIL_COST else name)
        bill[item] += placement_count(row)
    return dict(bill)
