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
MIRROR = "parallel_engine_mirror"
BLUE_OWNER = "chemical_science_production"
ITEM = "engine-unit"


def _planned_crafts(board, catalog):
    """Engine crafts/min on a published belt row with parallel extensions."""
    if not board.get("catalog_fingerprint") or board["catalog_fingerprint"] != getattr(catalog, "fingerprint", None):
        return 0.0
    blocks = board.get("blocks", {})
    base = [e for e in blocks.get(OWNER, {}).get("entities", ()) if e.get("recipe") == ITEM]
    if len(base) != 1:
        return 0.0
    machines = {xy(base[0]): base[0]["name"]}
    for key in (NAME, OUTLET, MIRROR):
        plan = blocks.get(key) or {}
        if (
            plan.get("layout_policy") != key
            or plan.get("clearance_world_id") != board.get("world_id")
            or plan.get("source") != base[0]
            or not plan.get("interface_units")
        ):
            continue
        for e in plan.get("entities", ()):
            if e.get("recipe") == ITEM and e["name"] == MACHINE:
                machines[xy(e)] = MACHINE
    if len(machines) < 2:
        return 0.0
    recipe = catalog.recipes[ITEM]
    speed = sum(catalog.entities[name]["crafting_speed"] for name in machines.values())
    return 60 * speed / recipe["energy"]


def planned_steel_draw(board, catalog):
    crafts = _planned_crafts(board, catalog)
    if not crafts:
        return 0.0
    return crafts * sum(i["amount"] for i in catalog.recipes[ITEM]["ingredients"] if i["name"] == "steel-plate")


def planned_iron_draw(board, catalog):
    """Only count the two local sub-rows. Steel has its own bus tap."""
    from .progression import raw_cost

    crafts = _planned_crafts(board, catalog)
    if not crafts:
        return 0.0
    parts = {
        i["name"]: i["amount"] * crafts
        for i in catalog.recipes[ITEM]["ingredients"]
        if i["name"] in ("pipe", "iron-gear-wheel")
    }
    return raw_cost(catalog, parts).get("iron-plate", 0.0)


def layout(main, *, outlet=False, mirror=False, legacy=False):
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
    if mirror:
        # Read the same lanes from the opposite side, then pass under the
        # outlet machine to merge behind the science belt's first turn.
        across = (facing + 4) % 16
        interfaces = [
            at("transport-belt", -4, -1, facing),
            at("transport-belt", -3, -2, facing),
            at("transport-belt", 3, -5, across),
        ]
        rows = [
            at(MACHINE, -7, -2, recipe=ITEM),
            at("long-handed-inserter", -5, -2, across),
            at("fast-inserter", -5, -1, across),
            at("fast-inserter", -7, -4, (facing + 8) % 16),
            at("small-electric-pole", -5, -4),
        ]
        # Leave the steel lane's discharge tile empty. A crossing on that
        # tile would side-load steel onto the engine lane.
        if legacy:
            rows.extend(at("transport-belt", i, -5, across) for i in range(-7, -2))
        else:
            rows.extend([at("transport-belt", -7, -5, across), at("transport-belt", -6, -5, facing)])
            rows.extend(at("transport-belt", i, -6, across) for i in range(-6, -2))
            rows.append(at("transport-belt", 3, -6, (facing + 8) % 16))
        rows.extend(
            dict(at("underground-belt", i, -5 if legacy else -6, across), belt_to_ground_type=role)
            for i, role in ((-2, "input"), (2, "output"))
        )
        pair = dict(input=list(xy(rows[-2])), output=list(xy(rows[-1])), direction=across)
        return _plan(rows, [], interfaces=interfaces, source=source, layout_policy=MIRROR, underground_pairs=[pair])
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
    if plan.get("layout_policy") in (OUTLET, MIRROR):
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
        if q["name"] == "small-electric-pole":
            network = source.get("electric_network_id")
            if not network or live[k].get("electric_network_id") != network:
                return None
        units[k] = live[k]["unit_number"]
    return units


def prepare(game, builder, obs, board, state, *, outlet=False, mirror=False):
    plan = layout(state["line"]["main"], outlet=outlet, mirror=mirror)
    if not plan:
        return None
    # The row may already own the exact pole at the inlet. Bind it like a
    # feed belt and charge only for the new hardware.
    if plan["layout_policy"] == NAME:
        pole = next(e for e in plan["entities"] if e["name"] == "small-electric-pole")
        if pole in board["blocks"].get(OWNER, {}).get("entities", []):
            plan = _plan(
                [e for e in plan["entities"] if e != pole],
                [],
                interfaces=[*plan["interfaces"], pole],
                source=plan["source"],
                layout_policy=NAME,
            )
    units = _interfaces(obs, plan, state, board)
    if not units:
        return None
    cells = builder._occupied_by_plan(plan["entities"])
    areas = []
    previous = board["blocks"].get(MIRROR) if mirror else None
    if previous and previous["entities"] != layout(state["line"]["main"], mirror=True, legacy=True)["entities"]:
        return None
    for name, block in board["blocks"].items():
        if previous and name == MIRROR:
            continue
        if cells & builder._occupied_by_plan(block.get("entities", [])):
            return None
        if name != OWNER and block.get("reserved_area"):
            areas.append(block["reserved_area"])
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    if previous:
        cells -= builder._occupied_by_plan(previous["entities"])
    if any(l <= x < r and t <= y < b for (l, t), (r, b) in areas for x, y in cells) or any(
        xy(e) in cells for e in obs["entities"]
    ):
        return None
    fresh = [q for q in plan["entities"] if xy(q) in cells]
    check = preflight(game, builder, obs, fresh)
    if check.get("ok"):
        return dict(
            plan, interface_units=units, clearance_world_id=obs["world_id"], clear_obstacles=check["clear_obstacles"]
        )
    return None


def grow(ex, obs, *, continuing=False, outlet=False, mirror=False):
    from .science_engine_supply import uses_pack

    if not obs.get("enabled_recipes", {}).get(MACHINE) or not uses_pack(ex, obs):
        return None
    if mirror:
        outlet = True
        if not getattr(getattr(ex, "site", None), "engine_mirror", None):
            return None
    locator = "engine_outlet" if outlet else "parallel_engine"
    if not getattr(getattr(ex, "site", None), locator, None):
        return None
    cooldown = "next_engine_mirror" if mirror else "next_engine_outlet" if outlet else "next_belt_engine"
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
    name = MIRROR if mirror else OUTLET if outlet else NAME
    plan = board["blocks"].get(name)
    if not plan:
        if continuing or obs.get("research_progress", 1) >= 0.95:
            return None
        locate = ex.site.engine_mirror if mirror else ex.site.engine_outlet if outlet else ex.site.parallel_engine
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
    path = root / (
        "parallel-engine-mirror.json" if mirror else "parallel-engine-outlet.json" if outlet else "parallel-engine.json"
    )
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state["world_id"] != obs["world_id"] or state["catalog_fingerprint"] != ex.catalog.fingerprint:
        return None
    if mirror:
        old = layout(row["line"]["main"], mirror=True, legacy=True)
        if old and plan["entities"] == old["entities"]:
            replacement = ex.site.engine_mirror(ex.builder, obs, board, row)
            if not replacement or not state.get("verified_tick"):
                return None
            retire = [q for q in old["entities"] if q not in replacement["entities"]]
            if any(not state["bindings"].get(_key(q)) for q in retire):
                return None
            replacement["retire"] = [dict(q, unit_number=state["bindings"][_key(q)]) for q in reversed(retire)]
            board["blocks"][name] = plan = replacement
            _atomic_json(root / "pcb-board.json", board)
        if plan.get("retire"):
            live = {_key(q): q for q in obs["entities"] if q.get("unit_number")}
            for q in sorted(plan["retire"], key=lambda t: t["name"] != "transport-belt"):
                unit = live.get(_key(q))
                if not unit:
                    continue
                if unit["unit_number"] != q["unit_number"] or unit["direction"] != q["direction"]:
                    return None
                return dict(
                    type="mine",
                    name=q["name"],
                    position=q["position"],
                    count=1,
                    expected_entity_unit=q["unit_number"],
                    expected_entity_world_id=obs["world_id"],
                    reason="disconnect steel spill from the engine return",
                )
            for q in plan.pop("retire"):
                state["bindings"].pop(_key(q), None)
            state.pop("verified_tick", None)
            _atomic_json(path, state)
            _atomic_json(root / "pcb-board.json", board)
    action = commission(ex, obs, plan, path, state, ITEM, 1, cooldown)
    if not outlet and not continuing and action and action.get("type") in ("take", "take_many"):
        ex.engine_collection_steps = 4
    return action


def recover_steel(ex, obs):
    from .construction_supply import MAX_SOURCES, MAX_ITEMS
    from .parallel_science import TAIL
    from .gas_link_build import _read

    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    steel = "steel-plate"
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt" and e.get("unit_number") and (e.get("belt_inventory") or {}).get(steel)
    ]
    if not belts:
        return None
    board = ex.production_rows._board(obs) or {}
    blocks = board.get("blocks", {})
    if MIRROR not in blocks or blocks[MIRROR].get("retire"):
        return None
    tail = _read(ex.production_rows.root / "parallel-science-tail.json")
    lane = {}
    for name, state in ((BLUE_OWNER, blue), (TAIL, tail)):
        if state.get("world_id") == obs["world_id"] and state.get("catalog_fingerprint") == ex.catalog.fingerprint:
            for e in blocks.get(name, {}).get("entities", []):
                if e["name"] == "transport-belt":
                    lane[_key(e)] = (e["direction"], state["bindings"].get(_key(e)))
    belts = [e for e in belts if lane.get(_key(e)) == (e["direction"], e["unit_number"])][:MAX_SOURCES]
    if belts:
        return dict(
            type="take_many",
            item=steel,
            count=min(MAX_ITEMS, sum(e["belt_inventory"][steel] for e in belts)),
            world_id=obs["world_id"],
            sources=[
                dict(kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]) for e in belts
            ],
            reason="recover misplaced steel from the bound science belts",
        )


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
