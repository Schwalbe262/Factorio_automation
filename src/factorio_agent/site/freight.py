"""Station ends for a bidirectional locomotive / cargo wagon / locomotive shuttle.

Power, belt crossings and external ore and fuel connections still need
independent route checks before construction.
"""

from collections import Counter

from ..core.placement import RAIL_COST, placement_bill, rail_bounds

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
        add("small-electric-pole", along, 2.5)
    front = (right - stop if dx + dy > 0 else stop - left) - 0.5
    # The district may start at the next tile. Leave the forced approach
    # and a turning tile inside the base station for cargo and fuel belts.
    if not loading:
        front -= 2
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
            add("small-electric-pole", along, -3.5)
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
    if not segments or not load.name.startswith("rail:load:") or side not in FACING:
        return None
    if segments[0].direction != unload.growth or any(s.direction not in FACING for s in segments):
        return None
    if (FACING[segments[-1].direction] - FACING[side]) % 16 != 8:
        return None
    resource = load.name.split(":")[2]
    base = _station(unload, unload.growth, segments[0].rect, resource, loading=False)
    mine = _station(load, side, segments[-1].rect, resource, loading=True)
    if not base or not mine:
        return None
    track = _connect(base, mine, segments)
    if track is None:
        return None
    bill = Counter(base["required_items"]) + Counter(mine["required_items"])
    bill.update(placement_bill(track))
    return dict(
        resource=resource,
        unload=base,
        load=mine,
        track=track,
        required_items=dict(bill),
    )


def _turn(x, y, incoming, outgoing):
    """Factorio 2 quarter turn. Tangent straight rail centres are 14 tiles away."""
    dx, dy = FORWARD[incoming]
    ux, uy = FORWARD[outgoing]
    clockwise = (outgoing - incoming) % 16 == 4
    first = (incoming + (2 if clockwise else 0)) % 16
    last = (outgoing + (8 if clockwise else 10)) % 16
    for a, b, kind, direction in ((11, 0, "a", first), (6, 2, "b", first), (2, 6, "b", last), (0, 11, "a", last)):
        yield dict(
            name="curved-rail-" + kind,
            position=dict(x=x - a * dx + b * ux, y=y - a * dy + b * uy),
            direction=direction,
            item="rail",
            count=RAIL_COST["curved-rail-" + kind],
        )


def _trim(terminal, count):
    """Short approaches can borrow unused station track beyond the rear engine."""
    if count <= 0:
        return True
    if terminal["required_items"]["rail"] - count < 12:
        return False
    del terminal["entities"][:count]
    terminal["required_items"]["rail"] -= count
    terminal["approach"] = terminal["entities"][0]["position"]
    return True


def _connect(base, mine, segments):
    directions = [(FACING[s.direction] + 8) % 16 for s in segments]
    axes = []
    for i, (s, d) in enumerate(zip(segments, directions)):
        key = "y" if d % 8 else "x"
        lo, hi = edge_range(s.rect, s.direction)
        if i == 0:
            axis = base["approach"][key]
        elif i == len(segments) - 1:
            axis = mine["approach"][key]
        else:
            axis = min(range(lo + 1, hi), key=lambda v: (v % 2 == 0, abs(2 * v - lo - hi)), default=None)
        if axis is None or not axis % 2:
            return None
        axes.append(axis)
    points = [(base["approach"]["x"], base["approach"]["y"])]
    for i, d in enumerate(directions[:-1]):
        if (d - directions[i + 1]) % 8 != 4:
            return None
        points.append((axes[i + 1], axes[i]) if d % 8 else (axes[i], axes[i + 1]))
    points.append((mine["approach"]["x"], mine["approach"]["y"]))
    rows = []
    for i, d in enumerate(directions):
        x, y = points[i]
        u, v = points[i + 1]
        dx, dy = FORWARD[d]
        length = (u - x) * dx + (v - y) * dy
        if (u, v) != (x + dx * length, y + dy * length) or length % 2:
            return None
        first, last = i == 0, i == len(segments) - 1
        if first and last:
            if length < 2:
                return None
        elif first or last:
            if not _trim(base if first else mine, (14 - length) // 2):
                return None
        elif length < 26:
            return None
        for j in range(2 if first else 14, length if last else length - 12, 2):
            pos = dict(x=x + dx * j, y=y + dy * j)
            rows.append(dict(name="straight-rail", position=pos, direction=d % 8, item="rail"))
        if not last:
            rows.extend(_turn(u, v, d, directions[i + 1]))
    return rows


def _track_areas(pair):
    from .geometry import Rect

    for row in pair["track"]:
        yield Rect(*rail_bounds(row))


def terminal_clearance(pair):
    for port in pair["unload"]["ports"]:
        dx, dy = FORWARD[port["facing"]]
        for step in (1, 2):
            n = step if port["direction"] == "output" else -step
            yield port["position"]["x"] + n * dx, port["position"]["y"] + n * dy


def feeder_obstacles(plan):
    """Only the line permits buried feeder crossings. Keep terminals clear."""
    if plan is None or not plan.corridor("corridor:rail:shuttle"):
        return set(), set()
    pair = plan.freight_stations()
    if not pair:
        return set(), set()
    stations = {
        (x + 0.5, y + 0.5)
        for end in ("load", "unload")
        for row in pair[end]["entities"]
        for x, y in plan_rect(row).tiles()
    }
    stations.update(terminal_clearance(pair))
    rail = {(x + 0.5, y + 0.5) for rect in _track_areas(pair) for x, y in rect.tiles()}
    return stations, rail - stations


def extra_clearance(pair, rects):
    """Reserve the inside of each bend beyond the rectangular route bands."""
    from .corridors import subtract_rects

    extra = []
    for area in _track_areas(pair):
        extra.extend(subtract_rects(area, [*rects, *extra]))
    return extra
