"""Add an engine assembler at the inlet of an already commissioned belt row."""

import json

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .parallel_science import MACHINE, commission
from .planning import preflight
from .transport import VECTORS, xy

KEY = "engine-unit__belt"
OWNER = "production_row_" + KEY
NAME = "parallel_engine_belt"
OUTLET = "parallel_engine_outlet"
BLUE_OWNER = "chemical_science_production"
ITEM = "engine-unit"


def layout(main, *, outlet=False):
    if main.get("layout_policy") != "recipe-row-main-bus-v1" or main.get("count") != 1:
        return None
    source = next((e for e in main["entities"] if e.get("recipe") == ITEM), None)
    ports = {p["item"]: p for p in main["ports"]}
    if not source or set(ports) != {ITEM, "steel-plate", "iron-gear-wheel", "pipe"}:
        return None
    facing = ports[ITEM]["facing"]
    x, y = xy(source)
    dx, dy = VECTORS[facing]

    def at(name, across, back, d=0, **extra):
        return entity(name, x - dy * across - dx * back, y + dx * across - dy * back, d, **extra)

    # The two lanes of the mixed input have already merged beside the
    # old steel inlet. Output stays on the original machine's belt side.
    for item, offset in ((ITEM, 3), ("steel-plate", -3), ("iron-gear-wheel", -4), ("pipe", -4)):
        if ports[item]["facing"] != facing or xy(ports[item]) != xy(
            at("transport-belt", offset, -2 if item == ITEM else 2)
        ):
            return None
    direction = (facing + 12) % 16
    if outlet:
        # Beyond the input ends, the existing science belt carries the output.
        # Stop the mixed extension one tile early to clear the feed's pole.
        interfaces = [at("transport-belt", i, j, facing) for i, j in ((-4, -2), (-3, -2), (3, -3))]
        rows = [
            at("small-electric-pole", 0, -6),
            at("transport-belt", -4, -3, facing),
            at("transport-belt", -3, -3, facing),
            at("transport-belt", -3, -4, facing),
            at(MACHINE, 0, -4, recipe=ITEM),
            at("fast-inserter", -2, -4, direction),
            at("long-handed-inserter", -2, -3, direction),
            at("fast-inserter", 2, -3, direction),
        ]
        return _plan(rows, [], interfaces=interfaces, source=source, layout_policy=OUTLET)
    interfaces = [at("transport-belt", i, j, facing) for i, j in ((-4, 3), (-3, 5), (3, 2))]
    rows = [
        at("small-electric-pole", 0, 6),
        at(MACHINE, 0, 4, recipe=ITEM),
        at("fast-inserter", -2, 5, direction),
        at("long-handed-inserter", -2, 3, direction),
        at("fast-inserter", 2, 4, direction),
        at("transport-belt", 3, 4, facing),
        at("transport-belt", 3, 3, facing),
    ]
    return _plan(rows, [], interfaces=interfaces, source=source, layout_policy=NAME)


def _interfaces(obs, plan, state, board=None):
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    published = {_key(e): e for e in state["plan"]["entities"]}
    source = live.get(_key(plan["source"]), {})
    if (
        source.get("recipe") != ITEM
        or not source.get("products_finished")
        or not source.get("electric_network_connected")
    ):
        return None
    units = {_key(plan["source"]): source["unit_number"]}
    if plan.get("layout_policy") == OUTLET:
        receiver = plan["interfaces"][-1]
        science = (board or {}).get("blocks", {}).get(BLUE_OWNER, {})
        belts = {_key(e): e for e in science.get("entities", []) if e["name"] == "transport-belt"}
        if _key(receiver) not in belts:
            return None
        published[_key(receiver)] = belts[_key(receiver)]
    for q in plan["interfaces"]:
        k = _key(q)
        if any(index.get(k, {}).get("direction") != q["direction"] for index in (live, published)):
            return None
        units[k] = live[k]["unit_number"]
    return units


def prepare(game, builder, obs, board, state, *, outlet=False):
    plan = layout(state["line"]["main"], outlet=outlet)
    if not plan:
        return None
    units = _interfaces(obs, plan, state, board)
    if not units:
        return None
    cells = builder._occupied_by_plan(plan["entities"])
    areas = []
    for name, block in board["blocks"].items():
        if cells & builder._occupied_by_plan(block.get("entities", [])):
            return None
        if name != OWNER and block.get("reserved_area"):
            areas.append(block["reserved_area"])
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    if any(l <= x < r and t <= y < b for (l, t), (r, b) in areas for x, y in cells) or any(
        xy(e) in cells for e in obs["entities"]
    ):
        return None
    check = preflight(game, builder, obs, plan["entities"])
    if check.get("ok"):
        return dict(
            plan, interface_units=units, clearance_world_id=obs["world_id"], clear_obstacles=check["clear_obstacles"]
        )
    return None


def grow(ex, obs, *, continuing=False, outlet=False):
    if not obs.get("enabled_recipes", {}).get(MACHINE):
        return None
    if outlet:
        from .science_engine_supply import uses_pack

        if not uses_pack(ex, obs) or not getattr(getattr(ex, "site", None), "engine_outlet", None):
            return None
    elif obs.get("research") != "rocket-silo":
        return None
    cooldown = "next_engine_outlet" if outlet else "next_belt_engine"
    if not continuing and obs["tick"] < getattr(ex, cooldown, 0):
        return None
    setattr(ex, cooldown, obs["tick"] + 180)
    row = ex.production_rows.state(KEY) or {}
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        row.get("key") != KEY
        or row.get("item") != ITEM
        or any(
            s.get("phase") != "verified"
            or s.get("world_id") != obs["world_id"]
            or s.get("catalog_fingerprint") != ex.catalog.fingerprint
            for s in (blue, row)
        )
    ):
        return None
    root = ex.production_rows.root
    board = ex.production_rows._board(obs)
    if not board or board["blocks"].get(OWNER) != row["plan"]:
        return None
    name = OUTLET if outlet else NAME
    plan = board["blocks"].get(name)
    if not plan:
        if continuing or obs.get("research_progress", 1) >= 0.95:
            return None
        locate = ex.site.engine_outlet if outlet else ex.site.parallel_engine
        plan = locate(ex.builder, obs, board, row)
        if not plan:
            setattr(ex, cooldown, obs["tick"] + 18000)
            return None
        board["blocks"][name] = plan
        _atomic_json(root / "pcb-board.json", board)
    if (
        plan.get("layout_policy") != name
        or plan.get("clearance_world_id") != obs["world_id"]
        or not plan.get("interface_units")
        or plan["interface_units"] != _interfaces(obs, plan, row, board)
    ):
        return None
    path = root / ("parallel-engine-outlet.json" if outlet else "parallel-engine.json")
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state["world_id"] != obs["world_id"] or state["catalog_fingerprint"] != ex.catalog.fingerprint:
        return None
    action = commission(ex, obs, plan, path, state, ITEM, 1, cooldown)
    if not outlet and not continuing and action and action.get("type") in ("take", "take_many"):
        ex.engine_collection_steps = 4
    return action


def additional_consumer(ex, obs, row, live):
    """Include the new machine in component refills, even before its first craft."""
    main = row["line"].get("main") or {}
    plan = layout(main)
    if not plan:
        return None
    key = _key(next(e for e in plan["entities"] if e.get("recipe") == ITEM))
    machine = live.get(key)
    if not machine or machine.get("recipe") != ITEM or not machine.get("electric_network_connected"):
        return None
    path = ex.production_rows.root / "parallel-engine.json"
    if not path.exists():
        return None
    state = json.loads(path.read_text(encoding="utf-8"))
    unit = machine.get("unit_number")
    if (
        unit
        and state.get("world_id") == obs["world_id"]
        and state.get("catalog_fingerprint") == ex.catalog.fingerprint
        and state.get("bindings", {}).get(key) == unit
    ):
        return machine["inventory"]
    return None


def finish_batch(ex, obs):
    n = getattr(ex, "engine_collection_steps", 0)
    if type(n) is not int or n <= 0:
        return None
    ex.engine_collection_steps = n - 1
    action = grow(ex, obs, continuing=True)
    if not action or action.get("type") not in ("take", "take_many"):
        ex.engine_collection_steps = 0
    return action
