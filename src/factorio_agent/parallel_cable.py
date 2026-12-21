"""Supply the far end of a green circuit line from the end of its copper belt."""

import json

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .parallel_density import BELT, _pins, fit_extension
from .parallel_science import MACHINE, commission
from .transport import VECTORS, xy

KEY = "electronic-circuit__belt"
OWNER = "production_row_" + KEY
BLOCK = "parallel_circuit_cable"
WIRE = "copper-cable"
GREEN = "electronic-circuit"
POLE = "small-electric-pole"


def layout(line, count):
    """Follow the two parallel belts from the last original cable assembler."""
    sub = line.get("sub") or {}
    main = line["main"]
    direction = (sub.get("growth") or {}).get("direction")
    if direction not in VECTORS or (main.get("growth") or {}).get("direction") != direction:
        return None
    dx, dy = VECTORS[direction]
    wire = [q for q in sub["entities"] if q.get("recipe") == WIRE]
    circuits = [q for q in main["entities"] if q.get("recipe") == GREEN]
    if len(wire) != 2 or len(circuits) != 4 or count not in (1, 2):
        return None
    end = max(wire, key=lambda q: xy(q)[0] * dx + xy(q)[1] * dy)
    x, y = xy(end)
    specs = {xy(q): q for q in sub["entities"] + main["entities"]}
    for pickup, (px, py) in VECTORS.items():
        if dx * px + dy * py:
            continue

        def place(name, i, j, d=0, **kw):
            return entity(name, x + i * dx + j * px, y + i * dy + j * py, d, **kw)

        def spec(i, j):
            return specs.get(xy(place(BELT, i, j)), {})

        copper = spec(2, 3)
        pole = spec(2, 0)
        if copper.get("name") != BELT or copper["direction"] != direction or pole.get("name") != POLE:
            continue
        if spec(0, -2).get("direction") != pickup or spec(0, -2).get("name") != "fast-inserter":
            continue
        centres = [13, 17] if count == 2 else [13]
        if any(spec(i, -7) not in circuits for i in centres):
            continue
        outputs = [spec(i + j, -3) for i in centres for j in (0, -1)]
        if any(q.get("name") != BELT or q.get("direction") != direction for q in outputs):
            continue
        start = spec(-6, 3)
        if start.get("name") != BELT or not any(
            p.get("item") == "copper-plate" and xy(p) == xy(start) for p in sub.get("ports", [])
        ):
            continue
        entities = [place(POLE, 7, 0), place(POLE, 11, 0)]
        entities.extend(place(BELT, i, 3, direction) for i in range(3, centres[-1] + 1))
        for i in centres:
            entities.extend(
                [
                    place(POLE, i + 2, 0),
                    place(MACHINE, i, 0, recipe=WIRE),
                    place("fast-inserter", i, 2, pickup),
                    place("fast-inserter", i, -2, pickup),
                    place("fast-inserter", i - 1, -2, pickup),
                ]
            )
        return _plan(
            entities,
            [],
            layout_policy=BLOCK,
            count=count,
            interfaces=[end, copper, pole, *outputs, *(spec(i, -7) for i in centres)],
        )
    return None


def prepare(game, builder, obs, board, row):
    return fit_extension(game, builder, obs, board, OWNER, (layout(row["line"], n) for n in (2, 1)))


def _needs_wire(rows, obs, board, line, live):
    """Act on an observed shortage or the published processor row's upcoming draw."""
    from .throughput_growth import COVER_MARGIN

    demand = [live.get(_key(q), {}) for q in line["main"]["entities"] if q.get("recipe") == GREEN]
    if any(
        e.get("recipe") == GREEN
        and e.get("status_name") == "item_ingredient_shortage"
        and e.get("inventory", {}).get("iron-plate")
        and e["inventory"].get(WIRE, 0) < 3
        for e in demand
    ):
        return True
    sub = line.get("sub") or {}
    capacity = sub.get("rated_per_minute", 0)
    if capacity <= 0 or not any(e.get("recipe") == GREEN and e.get("status_name") == "working" for e in demand):
        return False
    unit = "processing-unit"
    processor = rows.state(unit) or {}
    if (
        processor.get("phase") not in ("build", "verified")
        or processor.get("refit")
        or processor.get("world_id") != obs["world_id"]
        or processor.get("catalog_fingerprint") != rows.catalog.fingerprint
        or not processor.get("plan")
        or board["blocks"].get("production_row_" + unit) != processor["plan"]
        or dict(item=GREEN, block=OWNER, kind="board_port") not in processor.get("sources", [])
    ):
        return False
    rate = processor.get("requested_rate") or processor.get("rate") or 0
    for recipe, item in ((unit, GREEN), (GREEN, WIRE)):
        rate *= sum(i["amount"] for i in rows.catalog.recipes[recipe]["ingredients"] if i["name"] == item)
    if rate * COVER_MARGIN <= capacity or (obs.get("power_growth") or {}).get("grow"):
        return False
    wire = [live.get(_key(q), {}) for q in sub["entities"] if q.get("recipe") == WIRE]
    return bool(wire) and all(
        e.get("recipe") == WIRE and e.get("status_name") == "working" and e.get("products_finished") for e in wire
    )


def grow(ex, obs):
    if not obs.get("enabled_recipes", {}).get(MACHINE) or obs["tick"] < getattr(ex, "next_parallel_cable", 0):
        return None
    ex.next_parallel_cable = obs["tick"] + 180
    rows = ex.production_rows
    row = rows.state(KEY) or {}
    if (
        row.get("phase") != "verified"
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or row.get("refit")
    ):
        return None
    board = rows._board(obs)
    if not board or board["blocks"].get(OWNER) != row["plan"]:
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    plan = board["blocks"].get(BLOCK)
    if not plan:
        if not _needs_wire(rows, obs, board, row["line"], live):
            return None
        plan = ex.site.parallel_cable(ex.builder, obs, board, row)
        if not plan:
            ex.next_parallel_cable = obs["tick"] + 3600
            return None
        board["blocks"][BLOCK] = plan
        _atomic_json(rows.root / "pcb-board.json", board)
    if (
        plan.get("layout_policy") != BLOCK
        or plan.get("clearance_world_id") != obs["world_id"]
        or not plan.get("interface_units")
        or plan["interface_units"] != _pins(plan, live)
    ):
        return None
    path = rows.root / "parallel-circuit-cable.json"
    state = (
        json.loads(path.read_text(encoding="utf8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    action = commission(ex, obs, plan, path, state, WIRE, plan["count"], "next_parallel_cable")
    if action:
        return action
    ex.next_parallel_cable = obs["tick"] + 180
    return feed(ex, obs, plan, state, live)


def feed(ex, obs, plan, state, live):
    """The long copper belt may feed only the original row while the far end runs dry."""
    from .science_engine_supply import wire_copper

    if any(
        live.get(_key(q), {}).get("unit_number") != state["bindings"].get(_key(q)) or _key(q) not in live
        for q in plan["entities"]
    ):
        return None
    bound = []
    for q in plan["interfaces"] + plan["entities"]:
        if q.get("recipe") not in (GREEN, WIRE):
            continue
        if q.get("recipe") == WIRE and q in plan["interfaces"]:
            continue
        e = live[_key(q)]
        if e.get("recipe") != q["recipe"] or not e.get("electric_network_connected"):
            return None
        bound.append(e)
    return wire_copper(ex, obs, bound)
