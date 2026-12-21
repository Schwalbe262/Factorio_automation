"""Extend the straight fuel belt of a commissioned water-sharing steam row."""

import json

from . import mine_trunk
from .board import entity
from .core.deterministic_builder import boiler_coal_per_minute
from .core.deterministic_state import _atomic_json
from .planning import overlap
from .steam_layout import (
    PITCH,
    adjacent_layouts,
    bank_at,
    overlaps,
    plant_frame,
    reserved_area,
    variant,
    water_tiles,
    world_point,
    tiles,
)
from .steam_siting import known_rows
from .transport import underground_proof, xy


def bridge(core, found, side):
    """Join two identical inline stubs, following their actual direction."""
    entry = "west" if side == 1 else "east"
    if found["entry"] != entry or core["layout"]["coal_entry"] != entry:
        return []
    old = [e for e in core["entities"] if e["name"] == "transport-belt"]
    new = [e for e in found["entities"] if e["name"] == "transport-belt"]
    if not old or not new:
        return []
    direction = old[0].get("direction", 0)
    if any(e.get("direction", 0) != direction for e in old + new):
        return []
    dx, dy = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}[direction]

    def along(e):
        x, y = xy(e)
        return dx * x + dy * y

    x, y = xy(max(old, key=along))
    gap = PITCH - len(new)
    if xy(min(new, key=along)) != (x + (gap + 1) * dx, y + (gap + 1) * dy):
        return []
    return [entity("transport-belt", x + i * dx, y + i * dy, direction) for i in range(1, gap + 1)]


def available(trunk, tap, block, rate):
    source = trunk.get("taps", {}).get(tap["name"], {})
    if not source.get("built") or source.get("entities") != tap["entities"]:
        return False
    others = sum(
        v["rate"] for k, v in trunk.get("shared_boilers", {}).items() if k != block and v["tap"] == tap["name"]
    )
    return source["demand_per_minute"] + others + rate <= mine_trunk.belt_rate() / 2


def register(root, obs, tap, block, rate):
    """Reserve additional demand once, without recutting or replacing the source tap."""
    state = mine_trunk.ledger(root, obs["world_id"])
    trunk = state["trunks"].get(tap["trunk"], {})
    if not available(trunk, tap, block, rate) or not mine_trunk.tap_standing(obs, tap):
        return {"status": "blocked", "reason": "steam_shared_coal_source_changed"}
    rows = trunk.setdefault("shared_boilers", {})
    wanted = {"tap": tap["name"], "rate": rate}
    if rows.get(block) != wanted:
        rows[block] = wanted
        _atomic_json(root / mine_trunk.STATE_FILE, state)
    return None


def buried_bridge(found, existing):
    """Only replace an uninterrupted five-pipe link between adjacent boiler ports."""
    pipes = sorted(xy(e) for e in found["entities"] if e["name"] == "pipe")
    if len(pipes) != PITCH - 3:
        return None
    start, end = pipes[0], pipes[-1]
    dx, dy = int(end[0] > start[0]), int(end[1] > start[1])
    if dx + dy != 1 or pipes != [(start[0] + dx * i, start[1] + dy * i) for i in range(len(pipes))]:
        return None
    if any(e["name"] == "pipe-to-ground" and xy(e) in pipes for e in existing):
        return None
    direction = 4 if dx else 8
    pair = dict(first=list(start), last=list(end), direction=direction, span=len(pipes) - 1)
    rows = [e for e in found["entities"] if e["name"] != "pipe"]
    rows.extend([entity("pipe-to-ground", *start, (direction + 8) % 16), entity("pipe-to-ground", *end, direction)])
    return dict(found, entities=rows, fluid_underground_pairs=[pair])


def mirrored_bank(frame, core, existing, *, sibling=None, return_feed=None):
    """Face a second boiler across the paid fuel belt and cross under it with water."""
    entry = core["layout"].get("coal_entry")
    if entry not in ("east", "west"):
        return None

    def point(x, y):
        return world_point(frame, x, y)

    rotation = frame["rotation"]
    belt = next((e for e in core["entities"] if e["name"] == "transport-belt" and xy(e) == point(0, 3)), None)
    if not belt or belt.get("direction", 0) != (rotation + (4 if entry == "west" else 12)) % 16:
        return None
    offset = 0
    if return_feed is not None:
        # A hairpin trunk feed runs back beside the boiler belt. Pick up
        # from that owned leg and leave both lanes intact.
        reverse = (belt.get("direction", 0) + 8) % 16
        belt = next(
            (
                e
                for e in return_feed
                if e["name"] == "transport-belt" and xy(e) == point(0, 4) and e.get("direction", 0) == reverse
            ),
            None,
        )
        if not belt:
            return None
        offset = 1
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    x, y = point(0, 6 + offset)
    facing = dict(anchor=dict(x=x, y=y), rotation=(rotation + 8) % 16)
    bank = bank_at(facing, 0, "east" if entry == "west" else "west")
    if not bank.get("ok"):
        return None
    bank["coal_entry"] = "shared"
    bank["entities"] = [e for e in bank["entities"] if e["name"] not in ("pipe", "transport-belt")]
    bank["ports"] = [p for p in bank["ports"] if p["item"] == "electricity"]
    bank["ports"].append(
        dict(
            next(p for p in core["ports"] if p["item"] == "coal"),
            position=belt["position"],
            facing=belt.get("direction", 0),
        )
    )
    if sibling is not None:
        # The opposite row already has water. Feed the new boiler through
        # its neighbour instead of crossing the fuel belt a second time.
        if xy(sibling) != point(-4, 5.5 + offset) or sibling.get("direction", 0) != facing["rotation"]:
            return None
        poles = {xy(e) for e in existing if e["name"] == "small-electric-pole"}
        bank["entities"] = [e for e in bank["entities"] if e["name"] != "small-electric-pole" or xy(e) not in poles]
        found = variant(bank, [entity("pipe", *point(-2, 5 + offset))], sibling, existing)
        if not found:
            return None
        return dict(kind="mirrored_bank", rotation=facing["rotation"], old_boiler=sibling), found
    first, last = point(-2, 2), point(-2, 4 + offset)
    if any(
        e["name"] in ("pipe", "pipe-to-ground") and xy(e) in {point(-2, y) for y in range(2, 6 + offset)}
        for e in existing
    ):
        return None
    direction = facing["rotation"]
    pair = dict(first=list(first), last=list(last), direction=direction, span=2 + offset)
    crossing = [
        entity("pipe-to-ground", *first, rotation),
        entity("pipe-to-ground", *last, direction),
        entity("pipe", *point(-2, 5 + offset)),
    ]
    found = variant(bank, crossing, old, existing, [pair])
    if not found:
        return None
    layout = dict(kind="mirrored_bank", rotation=direction, old_boiler=old)
    return layout, dict(found, fluid_underground_pairs=[pair])


def compact_bank(frame, core, existing, *, shared_leg=None, reverse=False):
    """Alternate two engines sharing the previous pole line and a flush boiler with its own poles."""
    if reverse and shared_leg is None:
        return None
    entry = core["layout"].get("coal_entry")
    if shared_leg is not None:
        if entry != "shared":
            return None
        pickup = world_point(frame, 0, 3)
        belt = next((e for e in shared_leg if e["name"] == "transport-belt" and xy(e) == pickup), None)
        if not belt:
            return None
        entry = {4: "west", 12: "east"}.get((belt.get("direction", 0) - frame["rotation"]) % 16)
    if entry not in ("west", "east"):
        return None
    rotation = frame["rotation"]
    direction = (rotation + (4 if entry == "west" else 12)) % 16
    fuel_rows = core["entities"] if shared_leg is None else shared_leg
    feed = {xy(e) for e in fuel_rows if e["name"] == "transport-belt" and e.get("direction", 0) == direction}
    if world_point(frame, 0, 3) not in feed:
        return None
    poles = {xy(e) for e in core["entities"] if e["name"] == "small-electric-pole"}
    shared = not reverse and all(world_point(frame, 2, y) in poles for y in (0, -4, -8))
    sign = -1 if reverse else 1
    pitch = 4 if shared else 3
    x, y = world_point(frame, sign * pitch, 0)
    bank = bank_at(dict(anchor=dict(x=x, y=y), rotation=rotation), 0, entry)
    if not bank.get("ok"):
        return None
    bank["coal_entry"] = entry
    skip = {"pipe", "transport-belt"}
    if shared:
        skip.add("small-electric-pole")
    bank["entities"] = [e for e in bank["entities"] if e["name"] not in skip]
    belts = [entity("transport-belt", *world_point(frame, sign * i, 3), direction) for i in range(1, pitch + 1)]
    if reverse and direction == (rotation + 12) % 16:
        # The downstream pickup can use the elbow itself. The preceding
        # straight belt must still deliver coal into this exact tile.
        for e in fuel_rows:
            if (
                e["name"] == "transport-belt"
                and xy(e) == xy(belts[-1])
                and (e.get("direction", 0) - direction) % 16 in (4, 12)
            ):
                feed.add(xy(e))
                belts[-1] = e
                break
    if entry == "east" or shared_leg is not None:
        # The inlet already runs past the new arm. Keep the original belt and
        # its owner, and require a continuous feed back to the old boiler.
        if shared_leg is not None and pitch == 3 and xy(belts[-1]) not in feed:
            # A turn or underground exit can leave the straight run one tile
            # short. Feed the near edge of the three-wide boiler instead.
            belts.pop()
            arm = next(e for e in bank["entities"] if e["name"] == "burner-inserter")
            px, py = world_point(frame, sign * (pitch - 1), 2)
            arm["position"] = dict(x=px, y=py)
        if any(xy(e) not in feed for e in belts):
            return None
        bank["coal_entry"] = "shared"
    else:
        bank["entities"].extend(belts)
    power = next(p for p in bank["ports"] if p["item"] == "electricity")
    if reverse:
        # A flush pair has no aisle. Move the new poles to the outer edge,
        # preserving the feed and the original engines on the inside.
        for pole in bank["entities"]:
            if pole["name"] == "small-electric-pole":
                px, py = world_point(dict(anchor=pole["position"], rotation=rotation), -4, 0)
                pole["position"] = dict(x=px, y=py)
        px, py = world_point(frame, -pitch - 2, 0)
        power = dict(power, position=dict(x=px, y=py))
    if shared:
        px, py = world_point(frame, 2, 0)
        power = dict(power, position=dict(x=px, y=py))
        bank["entities"].append(entity("pipe", *world_point(frame, 2, 1)))
    fuel = next(p for p in bank["ports"] if p["item"] == "coal")
    pickup = belts[-1] if bank["coal_entry"] == "shared" else belts[0]
    bank["ports"] = [power, dict(fuel, position=pickup["position"], facing=pickup.get("direction", 0))]
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    found = variant(bank, [], old, existing)
    if not found:
        return None
    return dict(kind="compact_bank", rotation=rotation, old_boiler=old, pitch=pitch), found


def reverse_bank(frame, core, existing, shared_leg, live_poles):
    """Extend on the other side of the boiler using the same water and fuel."""
    if core["layout"].get("coal_entry") != "shared":
        return None
    rotation = frame["rotation"]
    feed = {xy(e): e for e in shared_leg if e["name"] == "transport-belt"}
    belt = feed.get(world_point(frame, 0, 3))
    if not belt or (belt.get("direction", 0) - rotation) % 16 not in (4, 12):
        return None
    d = belt.get("direction", 0)
    if any(
        (segment := feed.get(world_point(frame, i, 3))) is None or segment.get("direction", 0) != d
        for i in range(-4, 0)
    ):
        return None
    x, y = world_point(frame, -4, 0)
    bank = bank_at(dict(anchor=dict(x=x, y=y), rotation=rotation), 0, "east")
    if not bank.get("ok"):
        return None
    bank["coal_entry"] = "shared"
    poles = {xy(e) for e in existing if e["name"] == "small-electric-pole"}
    needed = {xy(e) for e in bank["entities"] if e["name"] == "small-electric-pole"}
    if (poles & needed) - live_poles:
        return None
    bank["entities"] = [
        e
        for e in bank["entities"]
        if e["name"] not in ("pipe", "transport-belt") and not (e["name"] == "small-electric-pole" and xy(e) in poles)
    ]
    bank["ports"] = [p for p in bank["ports"] if p["item"] != "water"]
    coal = next(p for p in bank["ports"] if p["item"] == "coal")
    coal.update(position=dict(feed[world_point(frame, -4, 3)]["position"]), facing=d)
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    found = variant(bank, [entity("pipe", *world_point(frame, -2, 1))], old, existing)
    if found:
        return dict(kind="compact_bank", rotation=rotation, old_boiler=old, pitch=4), found


def shared_feed_clear(rows, mirror):
    """Only a coal belt may cross empty space in the opposite bank's envelope."""
    if overlaps(rows, mirror["entities"]):
        return False
    (x0, y0), (x1, y1) = mirror["reserved_area"]
    inside = [e for e in rows if any(x0 <= x < x1 and y0 <= y < y1 for x, y in tiles([e]))]
    return bool(inside) and all(e["name"] == "transport-belt" for e in inside)


def corner_banks(core, feed, existing):
    """Cross under the feeder beside a water elbow and draw coal from the same belt."""
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    pipes = {xy(e) for e in core["entities"] if e["name"] == "pipe"}
    mouths = {xy(e) for e in existing if e["name"] == "pipe-to-ground"}
    for belt in feed:
        if belt["name"] != "transport-belt":
            continue
        d = belt.get("direction", 0)
        frame = dict(anchor=belt["position"], rotation=d)

        def point(x, y, frame=frame):
            return world_point(frame, x, y)

        for side in (3, 4, 5, 6, -3, -4, -5, -6):
            step = 1 if side > 0 else -1
            if point(-2, side - step) not in pipes or point(-1, side) in pipes:
                continue
            if any(point(i, side) in mouths for i in range(-1, 2)):
                continue
            x, y = point(3, 0)
            rotation = (d + 4) % 16
            bank = bank_at(dict(anchor=dict(x=x, y=y), rotation=rotation), 0, "east")
            if not bank.get("ok"):
                continue
            bank["entities"] = [e for e in bank["entities"] if e["name"] not in ("pipe", "transport-belt")]
            bank["coal_entry"] = "shared"
            bank["ports"] = [p for p in bank["ports"] if p["item"] != "water"]
            coal = next(p for p in bank["ports"] if p["item"] == "coal")
            coal.update(position=dict(belt["position"]), facing=d)
            first, last = point(-1, side), point(1, side)
            pair = dict(first=list(first), last=list(last), direction=rotation, span=2)
            link = [
                entity("pipe", *point(-2, side)),
                entity("pipe-to-ground", *first, (rotation + 8) % 16),
                entity("pipe-to-ground", *last, rotation),
            ]
            link.extend(entity("pipe", *point(2, i)) for i in range(side, step, -step))
            found = variant(bank, link, old, existing, [pair])
            if found:
                found["fluid_underground_pairs"] = [pair]
                yield dict(kind="feeder_bank", rotation=rotation, old_boiler=old), found


def _parallel_links(point, pipes, mouths, rotation):
    # Cross the belt from the opposite header, or tuck the bank into the gap
    # and run beside the engines before turning in to the boiler.
    for side in (-2, 2, -3, 3):
        inside = abs(side) == 3
        depths = range(-16, -22, -1) if inside else range(2, 13)
        depth = next((n for n in depths if point(side, n) in pipes), None)
        if depth is None:
            continue
        start, end = (-15, -5) if inside else (min(depth - 1, 9), -1)
        if any(point(side, y) in mouths for y in range(min(start, end), max(start, end) + 1)):
            continue
        direction = (rotation + 8) % 16 if inside else rotation
        first, last = point(side, start), point(side, end)
        pair = dict(first=list(first), last=list(last), direction=direction, span=abs(end - start))
        link = [entity("pipe", *point(side, j)) for j in range(min(start, depth) + 1, max(start, depth))]
        link += [
            entity("pipe-to-ground", *first, (direction + 8) % 16),
            entity("pipe-to-ground", *last, direction),
        ]
        if inside:
            link.extend(entity("pipe", *point(side, j)) for j in (-4, -3, -2))
        link.append(entity("pipe", *point(2 if side > 0 else -2, -2)))
        yield link, pair

    # A transverse header can supply the inlet directly under an existing bank.
    for sign in (-1, 1):
        depth = next((n for n in range(5, 14) if point(sign * n, -2) in pipes), None)
        if depth is None or any(point(sign * i, -2) in mouths for i in range(2, depth)):
            continue
        first, last = point(sign * (depth - 1), -2), point(sign * 2, -2)
        direction = (rotation - 4 * sign) % 16
        yield (
            [
                entity("pipe-to-ground", *first, (direction + 8) % 16),
                entity("pipe-to-ground", *last, direction),
            ],
            dict(first=list(first), last=list(last), direction=direction, span=depth - 3),
        )

    # A pole can occupy the straight inlet. Shift the crossing one tile
    # toward the belt and turn into the water port beyond the tunnel.
    for sign in (-1, 1):
        depth = next((n for n in range(14, 17) if point(sign * n, -1) in pipes), None)
        if depth is None or any(point(sign * i, -1) in mouths for i in range(2, depth)):
            continue
        end = depth - 11
        first, last = point(sign * (depth - 1), -1), point(sign * end, -1)
        direction = (rotation - 4 * sign) % 16
        link = [entity("pipe-to-ground", *first, (direction + 8) % 16), entity("pipe-to-ground", *last, direction)]
        link.extend(entity("pipe", *point(sign * i, -1)) for i in range(end - 1, 1, -1))
        link.append(entity("pipe", *point(sign * 2, -2)))
        yield link, dict(first=list(first), last=list(last), direction=direction, span=10)


def parallel_banks(core, feed, existing, *, live_poles=()):
    """Feed a bank from a parallel water header on either side of the coal belt."""
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    pipes = {xy(e) for e in core["entities"] if e["name"] == "pipe"}
    mouths = {xy(e) for e in existing if e["name"] == "pipe-to-ground"}
    shared_poles = {xy(e) for e in existing if e["name"] == "small-electric-pole"} & set(live_poles)
    for belt in feed:
        if belt["name"] != "transport-belt":
            continue
        d = belt.get("direction", 0)
        for rotation in ((d + 4) % 16, (d - 4) % 16):
            frame = dict(anchor=belt["position"], rotation=rotation)

            def point(x, y, frame=frame):
                return world_point(frame, x, y)

            for link, pair in _parallel_links(point, pipes, mouths, rotation):
                x, y = point(0, -3)
                bank = bank_at(dict(anchor=dict(x=x, y=y), rotation=rotation), 0, "east")
                if not bank.get("ok"):
                    continue
                bank["entities"] = [
                    e
                    for e in bank["entities"]
                    if e["name"] not in ("pipe", "transport-belt")
                    and not (e["name"] == "small-electric-pole" and xy(e) in shared_poles)
                ]
                bank["coal_entry"] = "shared"
                bank["ports"] = [p for p in bank["ports"] if p["item"] != "water"]
                coal = next(p for p in bank["ports"] if p["item"] == "coal")
                coal.update(position=dict(belt["position"]), facing=d)
                found = variant(bank, link, old, existing, [pair])
                if found:
                    found["fluid_underground_pairs"] = [pair]
                    yield dict(kind="feeder_bank", rotation=rotation, old_boiler=old), found


def outlet_banks(core, feed, existing):
    """Turn off the coal approach where a standard inlet reaches the parent boiler."""
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    outlets = {(x + 0.5, y + 0.5) for x, y in water_tiles(old)}
    for belt in feed:
        if belt["name"] != "transport-belt":
            continue
        d = belt.get("direction", 0)
        for rotation in ((d + 4) % 16, (d - 4) % 16):
            frame = dict(anchor=belt["position"], rotation=rotation)
            x, y = world_point(frame, 0, -3)
            inlet = dict(anchor=dict(x=x, y=y), rotation=rotation)
            reach = next((i for i in range(2, 5) if world_point(inlet, -i, 1) in outlets), None)
            if reach is None:
                continue
            bank = bank_at(inlet, 0, "east")
            if not bank.get("ok"):
                continue
            bank["entities"] = [e for e in bank["entities"] if e["name"] not in ("pipe", "transport-belt")]
            bank["ports"] = [p for p in bank["ports"] if p["item"] != "water"]
            link = [entity("pipe", *world_point(inlet, -i, 1)) for i in range(2, reach + 1)]
            bank["coal_entry"] = "shared"
            coal = next(p for p in bank["ports"] if p["item"] == "coal")
            coal.update(position=dict(belt["position"]), facing=d)
            found = variant(bank, link, old, existing)
            if found:
                yield dict(kind="feeder_bank", rotation=rotation, old_boiler=old), found


def feeder_banks(core, feed, existing, *, live_poles=()):
    """Reach past a congested row along its proven coal feeder, crossing pipes underground."""
    yield from outlet_banks(core, feed, existing)
    yield from corner_banks(core, feed, existing)
    old = next(e for e in core["entities"] if e["name"] == "boiler")
    pipes = {xy(e) for e in core["entities"] if e["name"] == "pipe"}
    mouths = {xy(e) for e in existing if e["name"] == "pipe-to-ground"}
    for belt in feed:
        if belt["name"] != "transport-belt":
            continue
        d = belt.get("direction", 0)
        frame = dict(anchor=belt["position"], rotation=d)

        def point(x, y, frame=frame):
            return world_point(frame, x, y)

        # Four approach pipes, a ten-tile crossing and a four-tile turn to the inlet.
        for side in range(5, 12):
            if point(side, -20) not in pipes or any(point(side, y) in mouths for y in range(-15, -4)):
                continue
            x, y = point(3, 0)
            rotation = (d + 4) % 16
            bank = bank_at(dict(anchor=dict(x=x, y=y), rotation=rotation), 0, "east")
            bank["entities"] = [e for e in bank["entities"] if e["name"] not in ("pipe", "transport-belt")]
            bank["coal_entry"] = "shared"
            bank["ports"] = [p for p in bank["ports"] if p["item"] != "water"]
            coal = next(p for p in bank["ports"] if p["item"] == "coal")
            coal.update(position=dict(belt["position"]), facing=d)
            first, last = point(side, -15), point(side, -5)
            back = (d + 8) % 16
            pair = dict(first=list(first), last=list(last), direction=back, span=10)
            link = [entity("pipe", *point(side, j)) for j in range(-19, -15)]
            link += [entity("pipe-to-ground", *first, d), entity("pipe-to-ground", *last, back)]
            link += [entity("pipe", *point(i, -4)) for i in range(2, side + 1)]
            link += [entity("pipe", *point(2, j)) for j in (-3, -2)]
            found = variant(bank, link, old, existing, [pair])
            if found:
                found["fluid_underground_pairs"] = [pair]
                yield dict(kind="feeder_bank", rotation=rotation, old_boiler=old), found
    yield from parallel_banks(core, feed, existing, live_poles=live_poles)


def candidates(stage, obs, board):
    root = stage.path.parent
    existing = known_rows(stage.builder, board)
    actual = {(e["name"], *xy(e)): e for e in obs["entities"]}
    mirrors = {}
    opposite = []
    proven_feeds = {}
    shared_rows = []
    feeders = []
    compact = []
    for number in range(stage.stage - 1, 0, -1):
        suffix = f"-{number}" if number > 1 else ""
        name = "steam_expansion" + suffix.replace("-", "_")
        path = root / f"steam-expansion{suffix}.json"
        if name not in board["blocks"] or not path.exists():
            continue
        source = json.loads(path.read_text(encoding="utf-8"))
        if (
            source.get("world_id") != obs["world_id"]
            or source.get("catalog_fingerprint") != stage.catalog.fingerprint
            or source.get("coal_source") != "trunk_tap"
            or not source.get("samples")
        ):
            continue
        core, tap, plan = source["core"], source["tap"], source["plan"]
        if board["blocks"][name].get("entities") != plan["entities"]:
            continue
        rate = boiler_coal_per_minute(stage.catalog)
        trunk = mine_trunk.ledger(root, obs["world_id"])["trunks"].get(tap["trunk"], {})
        if not available(trunk, tap, stage.block, rate) or not mine_trunk.tap_standing(obs, tap):
            continue
        if not underground_proof(obs, plan) or any(
            (live := actual.get((e["name"], *xy(e)))) is None
            or (
                e["name"] in ("transport-belt", "underground-belt", "burner-inserter", "boiler")
                and live.get("direction", 0) != e.get("direction", 0)
            )
            for e in plan["entities"]
        ):
            continue
        frame = plant_frame(core)
        if not frame:
            continue
        proven_feeds[(name, tap["trunk"], tap["name"])] = plan["entities"]
        if (
            core["layout"].get("kind") in ("feeder_bank", "compact_bank")
            and core["layout"].get("coal_entry") == "shared"
            and source.get("shared_coal_from")
        ):
            shared_rows.append((name, source["shared_coal_from"], frame, core, tap, rate))
        feeders.append((name, core, plan["entities"], tap, rate))
        option = mirrored_bank(frame, core, existing, return_feed=plan["entities"])
        if option:
            layout, found = option
            area = reserved_area(found["entities"])
            # The bounding box includes empty space between the pipe inlet
            # and the opposite boiler. Only a proven sibling on this tap
            # may occupy that corner, never with any new tile inside it.
            siblings = {
                n
                for n, parent, _, _, t, _ in compact
                if parent == name and (t["trunk"], t["name"]) == (tap["trunk"], tap["name"])
            }
            if not any(
                k != name
                and b.get("reserved_area")
                and overlap(area, b["reserved_area"])
                and not (
                    k in siblings
                    and all(not overlap(reserved_area([m]), b["reserved_area"]) for m in found["entities"])
                )
                for k, b in board["blocks"].items()
            ):
                yield layout, found, [], tap, name, rate, area
        # Newer stages are inspected first. Only remember live, proven sibling
        # banks attached to this exact parent and registered fuel tap.
        if core["layout"].get("kind") == "mirrored_bank" and source.get("shared_coal_from"):
            mirrors[name] = (source["shared_coal_from"], tap["trunk"], tap["name"])
            opposite.append((name, frame, core, tap, rate))
        if core["layout"].get("kind") == "compact_bank" and source.get("shared_coal_from"):
            compact.append((name, source["shared_coal_from"], frame, core, tap, rate))
        for design in (mirrored_bank, compact_bank):
            option = design(frame, core, existing)
            if not option:
                continue
            layout, found = option
            area = reserved_area(found["entities"])
            if not any(
                k != name
                and b.get("reserved_area")
                and overlap(area, b["reserved_area"])
                and not (
                    layout["kind"] == "compact_bank"
                    and mirrors.get(k) == (name, tap["trunk"], tap["name"])
                    and shared_feed_clear(found["entities"], b)
                )
                for k, b in board["blocks"].items()
            ):
                yield layout, found, [], tap, name, rate, area
        for layout in adjacent_layouts(frame, core, existing):
            for found in layout["variants"]:
                links = bridge(core, found, layout["side"])
                if not links or overlaps(links, existing + found["entities"]):
                    continue
                area = reserved_area(found["entities"] + links)
                if any(
                    k != name and b.get("reserved_area") and overlap(area, b["reserved_area"])
                    for k, b in board["blocks"].items()
                ):
                    continue
                yield layout, found, links, tap, name, rate, area
                buried = buried_bridge(found, existing + obs["entities"])
                if buried:
                    yield layout, buried, links, tap, name, rate, area
    for name, owner, frame, core, tap, rate in shared_rows:
        # The long inlet belongs to the original tap holder. Its boilers
        # can face either way along the leg. Keep the belt under that owner.
        leg = proven_feeds.get((owner, tap["trunk"], tap["name"]))
        if not leg:
            continue
        for design in ("compact", "reverse", "reverse_flush"):
            if design == "reverse":
                poles = {xy(e) for e in obs["entities"] if e["name"] == "small-electric-pole" and e.get("unit_number")}
                option = reverse_bank(frame, core, existing, leg, poles)
            else:
                option = compact_bank(frame, core, existing, shared_leg=leg, reverse=design == "reverse_flush")
            if not option:
                continue
            layout, found = option
            area = reserved_area(found["entities"])
            if not any(
                k != name and b.get("reserved_area") and overlap(area, b["reserved_area"])
                for k, b in board["blocks"].items()
            ):
                yield layout, found, [], tap, owner, rate, area
    for name, frame, core, tap, rate in opposite:
        identity = mirrors[name]
        if identity not in proven_feeds:
            continue
        option = compact_bank(frame, core, existing, shared_leg=proven_feeds[identity])
        if option:
            layout, found = option
            area = reserved_area(found["entities"])
            if not any(b.get("reserved_area") and overlap(area, b["reserved_area"]) for b in board["blocks"].values()):
                yield layout, found, [], tap, name, rate, area
    for name, parent, frame, core, tap, rate in compact:
        for other, identity in mirrors.items():
            if identity != (parent, tap["trunk"], tap["name"]):
                continue
            sibling = next(e for e in board["blocks"][other]["entities"] if e["name"] == "boiler")
            if any(
                e["name"] == "small-electric-pole"
                and xy(e) in {world_point(frame, -2, y) for y in (6, 10, 14)}
                and ("small-electric-pole", *xy(e)) not in actual
                for e in existing
            ):
                continue
            option = mirrored_bank(frame, core, existing, sibling=sibling)
            if not option and identity in proven_feeds:
                option = mirrored_bank(frame, core, existing, sibling=sibling, return_feed=proven_feeds[identity])
            if not option:
                continue
            layout, found = option
            area = reserved_area(found["entities"])
            if not any(b.get("reserved_area") and overlap(area, b["reserved_area"]) for b in board["blocks"].values()):
                yield layout, found, [], tap, name, rate, area
    live_poles = {xy(e) for e in obs["entities"] if e["name"] == "small-electric-pole" and e.get("unit_number")}
    for name, core, feed, tap, rate in feeders:
        for layout, found in feeder_banks(core, feed, existing, live_poles=live_poles):
            area = reserved_area(found["bank"]["entities"])
            if any(
                k != name
                and (box := block.get("reserved_area"))
                and (overlap(area, box) or any(overlap(reserved_area([row]), box) for row in found["entities"]))
                for k, block in board["blocks"].items()
            ):
                continue
            yield layout, found, [], tap, name, rate, area
