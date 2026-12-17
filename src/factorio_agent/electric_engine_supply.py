"""Batch delivery from existing production to a remote lubricant-side electric engine row."""

from .board import entity
from .construction_supply import COLLECT_BATCH, MAX_SOURCES
from .routing import VECTORS
from .transport import xy

PRODUCT = "electric-engine-unit"
ENGINE = "engine-unit"
CIRCUIT = "electronic-circuit"


def buffers(line):
    ports = {p["item"]: p for p in line["inputs"] if p.get("kind") == "item"}
    if set(ports) != {ENGINE, CIRCUIT}:
        return None
    direction = ports[CIRCUIT]["facing"]
    dx, dy = VECTORS[direction]
    x, y = xy(ports[CIRCUIT])
    a, b = xy(ports[ENGINE])
    if ports[ENGINE]["facing"] != direction or abs(a - x) + abs(b - y) != 1 or dx * (a - x) + dy * (b - y):
        return None
    added = [entity("small-electric-pole", 2 * x - a - dx, 2 * y - b - dy)]
    feeds = {}
    for item, port in ports.items():
        x, y = xy(port)
        arm = entity("inserter", x - dx, y - dy, (direction + 8) % 16)
        chest = entity("iron-chest", x - 2 * dx, y - 2 * dy)
        feeds[item] = dict(chest=chest, arm=arm)
        added.extend([arm, chest])
    return dict(
        ok=True,
        entities=line["entities"] + added,
        routes=[],
        connections=[],
        sources=[
            dict(
                item=item, kind="assisted_stock", block="production_row_" + item + ("__belt" if item == CIRCUIT else "")
            )
            for item in feeds
        ],
        taps=[],
        route_taps=[],
        ignored_units=[],
        assisted_inputs=feeds,
    )


def supply(rows, obs, state=None, *, feed_iron=None):
    if state is None:
        state = rows.state(PRODUCT)
        if state.get("phase") != "verified":
            return None
    feeds = state.get("plan", {}).get("assisted_inputs")
    if not feeds or rows.game.backend != "assisted" or state.get("item") != PRODUCT:
        return None

    def current(s):
        return s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == rows.catalog.fingerprint

    if not current(state):
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"]}

    def find(e):
        return live.get((e["name"], *xy(e))) or {}

    output = find(state["line"]["tail"]["chest"])
    if not output or output.get("inventory", {}).get(PRODUCT, 0) >= 200:
        return None
    for item in (ENGINE, CIRCUIT):
        chest = find(feeds[item]["chest"])
        arm = find(feeds[item]["arm"])
        if (
            not chest
            or not arm.get("electric_network_connected")
            or arm.get("direction") != feeds[item]["arm"]["direction"]
        ):
            continue
        stock = chest.get("inventory") or {}
        if set(stock) - {item} or stock.get(item, 0) >= COLLECT_BATCH:
            continue
        held = obs.get("inventory", {}).get(item, 0)
        batch = 30 if item == ENGINE else 50
        if held >= COLLECT_BATCH:
            return dict(
                type="insert",
                name=chest["name"],
                position=chest["position"],
                inventory="chest",
                item=item,
                count=min(held, batch),
                reason="supply remote electric engine input buffer from carried stock",
            )
        src = rows.state(ENGINE if item == ENGINE else CIRCUIT + "__belt")
        if not current(src) or src.get("phase") != "verified" or src.get("item") != item:
            continue
        if item == ENGINE:
            source = find(src["line"]["tail"]["chest"])
            count = min(batch, (source.get("inventory") or {}).get(item, 0) - COLLECT_BATCH)
            if count >= COLLECT_BATCH:
                return dict(
                    type="take",
                    name=source["name"],
                    position=source["position"],
                    inventory="chest",
                    item=item,
                    count=count,
                    reason="collect stock engines for the lubricant-side row",
                )
        else:
            belts = []
            seen = set()
            specs = list(src["line"]["entities"])
            # The same producer can have hundreds of circuits downstream when
            # silo, parts and starter pack processing units are already stocked.
            pu = rows.state("processing-unit") or {}
            if (
                current(pu)
                and pu.get("item") == "processing-unit"
                and pu.get("phase") == "verified"
                and {"item": CIRCUIT, "block": "production_row_electronic-circuit__belt", "kind": "board_port"}
                in pu.get("sources", [])
                and (find(pu["line"]["tail"]["chest"]).get("inventory") or {}).get("processing-unit", 0) >= 270
            ):
                specs.extend(pu["plan"]["entities"])
            for spec in specs:
                if spec["name"] != "transport-belt":
                    continue
                e = find(spec)
                if e.get("direction", 0) != spec.get("direction", 0) or set(e.get("belt_inventory") or {}) != {item}:
                    continue
                count = (e.get("belt_inventory") or {}).get(item, 0)
                if count and e.get("unit_number") and e["unit_number"] not in seen:
                    seen.add(e["unit_number"])
                    belts.append((count, e))
            chosen = sorted(belts, key=lambda q: -q[0])[:MAX_SOURCES]
            count = min(batch, sum(n for n, _ in chosen) - COLLECT_BATCH)
            if count >= COLLECT_BATCH:
                return dict(
                    type="take_many",
                    item=item,
                    count=count,
                    world_id=obs["world_id"],
                    sources=[
                        dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt")
                        for _, e in chosen
                    ],
                    reason="collect spare machine-produced circuits for the lubricant-side row",
                )
            if (
                feed_iron
                and obs.get("research") == "rocket-silo"
                and state.get("phase") == "verified"
                and src.get("key") == CIRCUIT + "__belt"
            ):
                # Only after no surplus circuit batch could be collected. Feed one
                # commissioned assembler with cable but no iron on this exact line.
                return feed_circuit_machine(src, find, feed_iron)
    return None


def feed_circuit_machine(src, find, feed_iron):
    for spec in src["line"]["entities"]:
        if spec.get("recipe") != CIRCUIT:
            continue
        machine = find(spec)
        inv = machine.get("inventory") or {}
        if (
            machine.get("recipe") == CIRCUIT
            and machine.get("unit_number")
            and machine.get("products_finished", 0) > 0
            and machine.get("electric_network_connected")
            and machine.get("status_name") == "item_ingredient_shortage"
            and set(inv) == {"copper-cable"}
            and inv["copper-cable"] >= 3
        ):
            return feed_iron(machine)
    return None


def processing_iron(ex, obs):
    """Supply the verified green circuit port if processing units run short for launch."""
    from .handlers.research import _batch_iron

    rows = getattr(ex, "production_rows", None)
    if not rows or getattr(ex, "reserve_mine_iron", False) is True:
        return None
    pu = rows.state("processing-unit") or {}
    src = rows.state(CIRCUIT + "__belt") or {}
    for row, item in ((pu, "processing-unit"), (src, CIRCUIT)):
        if (
            row.get("phase") != "verified"
            or row.get("item") != item
            or row.get("world_id") != obs["world_id"]
            or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            return None
    if dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port") not in pu["sources"]:
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"] if e.get("unit_number")}

    def find(spec):
        return live.get((spec["name"], *xy(spec)), {})

    chest = find(pu["line"]["tail"]["chest"])
    if not chest or chest["inventory"].get("processing-unit", 0) + obs["inventory"].get("processing-unit", 0) >= 270:
        return None
    if not any(
        (machine := find(spec)).get("recipe") == "processing-unit"
        and machine.get("status_name") == "item_ingredient_shortage"
        and machine["inventory"].get(CIRCUIT, 0) < 20
        for spec in pu["line"]["entities"]
        if spec.get("recipe") == "processing-unit"
    ):
        return None
    return feed_circuit_machine(src, find, lambda e: _batch_iron(ex, obs, e, "supply launch processing unit circuits"))
