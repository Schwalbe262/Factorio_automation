"""Station ends for a bidirectional locomotive / cargo wagon / locomotive shuttle.

Only the straight station tracks are included. The connecting line, power
feed and external ore and fuel connections need independent route checks.
"""

from collections import Counter

from .geometry import plan_rect
from .orientation import edge_range

FACING = {"N": 8, "E": 12, "S": 0, "W": 4}  # train arrives through this edge
FORWARD = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}


def _station(zone, side, approach, resource, *, loading):
    rect = zone.rect
    direction = FACING[side]
    dx, dy = FORWARD[direction]
    lo, hi = edge_range(rect, side)
    begin, end = edge_range(approach, side)
    # Rail centres are odd in both axes. Keep the two-tile track inside
    # the approach, with room for parallel cargo and locomotive service.
    axes = [v for v in range(max(lo + 5, begin + 1), min(hi - 5, end - 1) + 1) if v % 2]
    if not axes:
        return None
    axis = min(axes, key=lambda v: (abs(2 * v - begin - end), abs(2 * v - lo - hi)))
    left, right = (rect.x0, rect.x1) if dx else (rect.y0, rect.y1)
    centres = [v for v in range(left + 1, right) if v % 2]
    if len(centres) < 12:
        return None
    if dx + dy < 0:
        centres.reverse()
    stop = centres[-2]
    x, y = (stop, axis) if dx else (axis, stop)
    rows = []
    ports = []

    def add(name, along, across, turn=0):
        pos = dict(x=x + dx * along - dy * across, y=y + dy * along + dx * across)
        row = dict(name=name, position=pos, direction=turn)
        rows.append(row)
        return row

    for v in centres:
        add("straight-rail", (v - stop) * (dx + dy), 0, direction % 8)["item"] = "rail"
    add("train-stop", 0, 2, direction)
    # Four central cargo positions leave clearance at both couplers.
    pickup = (direction + (4 if loading else 12)) % 16
    belt = (direction + 8) % 16 if loading else direction
    for offset in range(4):
        along = -7.5 - offset
        add("fast-inserter", along, 1.5, pickup)
        add("iron-chest", along, 2.5)
        add("fast-inserter", along, 3.5, pickup)
    for along in (-1.5, -6.5, -11.5):
        add("medium-electric-pole", along, 2.5)
    front = (right - stop if dx + dy > 0 else stop - left) - 0.5
    for i in range(int(front + 10.5) + 1):
        row = add("transport-belt", front - i, 4.5, belt)
        if i == 0:
            ports.append(
                dict(
                    kind="item",
                    item=resource,
                    position=row["position"],
                    facing=belt,
                    direction="input" if loading else "output",
                )
            )
    if not loading:
        # Both outward-facing locomotives refuel on the same visit.
        for along in (-2.5, -16.5):
            add("inserter", along, -1.5, (direction + 12) % 16)
        for along in (-2.5, -9.5, -16.5):
            add("medium-electric-pole", along, -3.5)
        for i in range(int(front + 16.5) + 1):
            row = add("transport-belt", front - i, -2.5, (direction + 8) % 16)
            if i == 0:
                ports.append(
                    dict(kind="item", item="coal", position=row["position"], facing=row["direction"], direction="input")
                )
    occupied = set()
    for row in rows:
        for tile in plan_rect(row).tiles():
            if tile in occupied or not rect.contains(*tile):
                return None
            occupied.add(tile)
    return dict(
        zone=zone.name,
        loading=loading,
        entities=rows,
        ports=ports,
        approach=rows[0]["position"],
        required_items=dict(Counter(q.get("item", q["name"]) for q in rows)),
    )


def station_pair(unload, load, side, segments):
    """Compile both ends against the actual route bands; no terrain changes."""
    if not segments or not load.name.startswith("rail:load:"):
        return None
    resource = load.name.split(":")[2]
    base = _station(unload, unload.growth, segments[0].rect, resource, loading=False)
    mine = _station(load, side, segments[-1].rect, resource, loading=True)
    if not base or not mine:
        return None
    if len(segments) == 1:
        cross = "y" if unload.growth in "EW" else "x"
        if base["approach"][cross] != mine["approach"][cross]:
            return None
    return dict(
        resource=resource,
        unload=base,
        load=mine,
        required_items=dict(Counter(base["required_items"]) + Counter(mine["required_items"])),
    )
