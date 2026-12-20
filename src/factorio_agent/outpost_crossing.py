"""Extend a pending mine crossing past a later perpendicular belt."""

import json
from copy import deepcopy

from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .obsolete import guarded_mine, room_action
from .planning import overlap, preflight
from .transport import VECTORS, compile_crossings, xy


def _published(controller, obs, bank):
    path = controller.path.parent / "pcb-board.json"
    if not path.exists():
        return None
    board = json.loads(path.read_text(encoding="utf-8"))
    if board.get("world_id") != obs["world_id"] or bank.get("world_id") != obs["world_id"]:
        return None
    blocks = board["blocks"]
    owners = [k for k, v in blocks.items() if v.get("entities") == bank["plan"]["entities"]]
    if len(owners) != 1:
        return None
    return [v for k, v in blocks.items() if k != owners[0]]


def _radar_tunnel(controller, obs, bank, blocked):
    """Pass under a published radar on an unfinished, empty straight collector."""
    plan = bank["plan"]
    specs = plan["entities"]
    if blocked not in specs or blocked.get("direction") not in VECTORS:
        return None
    i = specs.index(blocked)
    if i < 2 or i + 4 >= len(specs):
        return None
    d = blocked["direction"]
    dx, dy = VECTORS[d]
    x, y = xy(blocked)
    line = [(x + n * dx, y + n * dy) for n in range(-2, 5)]
    if any(
        q["name"] != "transport-belt" or q.get("direction") != d or xy(q) != p
        for q, p in zip(specs[i - 2 : i + 5], line)
    ):
        return None
    foreign = _published(controller, obs, bank)
    if not foreign or not any(
        q["name"] == "radar" and xy(q) == line[3] and q.get("_width") == q.get("_height") == 3
        for b in foreign
        for q in b.get("entities", [])
    ):
        return None
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    if live.get(line[3], {}).get("name") != "radar" or any(p in live for p in (line[2], line[4])):
        return None
    for p in (line[0], line[1], line[-2], line[-1]):
        e = live.get(p, {})
        if e.get("name") != "transport-belt" or e.get("direction") != d or e.get("belt_inventory"):
            return None
    old = [live[line[1]], live[line[-2]]]
    mouths = [xy(e) for e in old]
    others = [q for b in foreign for q in b.get("entities", [])]
    if any(xy(q) in mouths for q in others + plan["ports"] + specs[: i - 1] + specs[i + 4 :]):
        return None
    span = controller.game.query('return {span=prototypes.entity["underground-belt"].max_underground_distance}').get(
        "span", 0
    )
    if span < 4:
        return None
    for q in others + specs + list(live.values()):
        if q["name"] == "underground-belt" and q.get("direction") == d:
            a, b = xy(q)
            if any((a - u) * dy == (b - v) * dx and abs(a - u) + abs(b - v) <= span for u, v in mouths):
                return None
    new = [
        dict(entity("underground-belt", *p, d), belt_to_ground_type=role)
        for p, role in zip(mouths, ("input", "output"))
    ]
    check = preflight(controller.game, controller.builder, obs, new, ignored_units=[e["unit_number"] for e in old])
    if not check.get("ok") or check.get("clear_obstacles"):
        return None
    revised = deepcopy(plan)
    revised["entities"][i - 1 : i + 4] = new
    revised["underground_pairs"].append(dict(input=list(mouths[0]), output=list(mouths[1]), direction=d, span=4))
    revised["required_items"] = _plan(revised["entities"], [])["required_items"]
    return revised, [dict(position=e["position"], direction=d, unit_number=e["unit_number"]) for e in old]


def detour(controller, obs, bank, blocked):
    """Move a right-angle approach back one row, keeping both foreign lanes live."""
    if (
        not isinstance(blocked, dict)
        or bank.get("ready")
        or not bank.get("consumer_connection")
        or bank.get("crossing_repair")
    ):
        return None
    if blocked.get("name") == "transport-belt":
        return _radar_tunnel(controller, obs, bank, blocked)
    if blocked.get("name") != "underground-belt" or blocked.get("belt_to_ground_type") != "input":
        return None
    plan = bank["plan"]
    specs = plan["entities"]
    if blocked not in specs:
        return None
    i = specs.index(blocked)
    if i < 3 or i + 2 >= len(specs):
        return None
    before, first, turn, mouth, outlet, after = specs[i - 3 : i + 3]
    d = mouth["direction"]
    side = first.get("direction")
    if side not in VECTORS or side % 8 == d % 8:
        return None
    dx, dy = VECTORS[d]
    sx, sy = VECTORS[side]
    x, y = xy(mouth)

    def tile(a, b):
        return x + a * dx + b * sx, y + a * dy + b * sy

    pair = dict(input=list(tile(0, 0)), output=list(tile(2, 0)), direction=d, span=2)
    if (
        pair not in plan.get("underground_pairs", [])
        or outlet.get("belt_to_ground_type") != "output"
        or outlet.get("direction") != d
        or xy(outlet) != tile(2, 0)
        or xy(after) != tile(3, 0)
        or any(
            q["name"] != "transport-belt" or xy(q) != tile(-1, k) or q.get("direction") != direction
            for q, k, direction in ((before, -2, side), (first, -1, side), (turn, 0, d))
        )
    ):
        return None
    foreign = _published(controller, obs, bank)
    if foreign is None:
        return None
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    old = [live.get(xy(q), {}) for q in (first, turn)]
    if any(
        e.get("name") != "transport-belt" or e.get("direction") != q["direction"] or e.get("belt_inventory")
        for e, q in zip(old, (first, turn))
    ):
        return None
    if xy(outlet) in live or any(live.get(tile(a, 0), {}).get("name") != "transport-belt" for a in (0, 1)):
        return None
    if not all(
        any(
            q.get("name") == "transport-belt"
            and xy(q) == tile(a, 0)
            and q.get("direction") == live[tile(a, 0)].get("direction")
            for v in foreign
            for q in v.get("entities", [])
        )
        for a in (0, 1)
    ):
        return None
    cells = {tile(a, b) for a in (-1, -2) for b in (-1, 0)}
    if any(xy(q) in cells for q in specs[: i - 2] + specs[i + 1 :] + plan["ports"]):
        return None
    for block in foreign:
        if any(xy(e) in cells for e in block.get("entities", [])):
            return None
        area = block.get("reserved_area")
        if area and any(overlap(area, [[u - 0.5, v - 0.5], [u + 0.5, v + 0.5]]) for u, v in cells):
            return None
    segments = [
        before,
        entity("transport-belt", *tile(-1, -1), (d + 8) % 16),
        entity("transport-belt", *tile(-2, -1), side),
    ]
    segments.extend(entity("transport-belt", *tile(a, 0), d) for a in range(-2, 3))
    segments.append(after)
    excluded = {xy(q) for q in (before, first, turn, after)}
    others = [e for p, e in live.items() if p not in excluded and e["name"] in ("transport-belt", "underground-belt")]
    span = controller.game.query('return {span=prototypes.entity["underground-belt"].max_underground_distance}')
    if span.get("span", 0) < 3:
        return None
    route = compile_crossings(dict(ok=True, segments=segments, metrics={}), others, maximum_span=span["span"])
    if not route.get("ok") or len(route["underground_pairs"]) != 1:
        return None
    new = route["entities"][1:-1]
    check = preflight(controller.game, controller.builder, obs, new, ignored_units=[e["unit_number"] for e in old])
    if not check.get("ok") or check.get("clear_obstacles"):
        return None
    revised = deepcopy(plan)
    revised["underground_pairs"][revised["underground_pairs"].index(pair)] = route["underground_pairs"][0]
    revised["entities"][i - 2 : i + 2] = new
    revised["required_items"] = _plan(revised["entities"], [])["required_items"]
    return revised, [dict(position=e["position"], direction=e["direction"], unit_number=e["unit_number"]) for e in old]


def replace_corner(controller, obs, bank):
    repair = bank.get("crossing_repair")
    if not repair or repair.get("cleared"):
        return None
    foreign = _published(controller, obs, bank)
    stop = dict(status="blocked", reason="mine_crossing_repair_identity_changed")
    if foreign is None or bank.get("ready"):
        return stop
    for old in repair["old"]:
        if any(xy(q) == xy(old) for v in foreign for q in v.get("entities", [])):
            return stop
        e = next((e for e in obs["entities"] if e["name"] == "transport-belt" and xy(e) == xy(old)), None)
        if e is None:
            continue
        if (
            e.get("unit_number") != old["unit_number"]
            or e.get("direction") != old["direction"]
            or e.get("belt_inventory")
        ):
            return stop
        return room_action(obs, 1) or guarded_mine(
            e, obs["world_id"], "move empty pending mine corner behind the crossing"
        )
    repair["cleared"] = True
    _atomic_json(controller.path, controller.state)
