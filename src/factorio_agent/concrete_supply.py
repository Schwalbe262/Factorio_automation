"""Deliver small batches of mined ore when the smelter-priority splitter has no overflow."""

from .construction_supply import COLLECT_BATCH, MAX_SOURCES
from .transport import xy

ORE = "iron-ore"


def supplement(ex, obs, *, commissioning=False, silo_need=None):
    rows = getattr(ex, "production_rows", None)
    if not rows or getattr(getattr(rows, "game", None), "backend", None) != "assisted":
        return None
    state = rows.state("concrete")

    def current(s):
        return s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == rows.catalog.fingerprint

    phase = "build" if commissioning else "verified"
    if not state or state.get("phase") != phase or state.get("item") != "concrete" or not current(state):
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"]}

    def find(spec):
        return live.get((spec["name"], *xy(spec))) or {}

    chest = find(state["line"]["tail"]["chest"])
    if not chest or (chest.get("inventory") or {}).get("concrete", 0) >= (1000 if silo_need is None else silo_need):
        return None
    target = next((find(e) for e in state["plan"]["entities"] if e.get("recipe") == "concrete"), {})
    buffers = state["plan"].get("assisted_inputs")
    if buffers:
        return _buffered(ex, obs, state, find, target, buffers)
    if not commissioning and silo_need is None and not obs.get("research"):
        return None
    if not any(t.get("built") and t.get("item") == ORE for t in state.get("route_taps", [])):
        return None
    inv = target.get("inventory") or {}
    if commissioning and (
        target.get("products_finished") != 0 or target.get("status_name") != "item_ingredient_shortage"
    ):
        return None
    if (
        target.get("recipe") != "concrete"
        or not target.get("electric_network_connected")
        or inv.get(ORE)
        or inv.get("concrete")
        or inv.get("stone-brick", 0) < 5
        or (target.get("fluids") or {}).get("water", 0) < 100
    ):
        return None
    if obs.get("inventory", {}).get(ORE, 0) >= COLLECT_BATCH:
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            inventory="crafter_input",
            item=ORE,
            count=COLLECT_BATCH,
            reason="supply mined iron ore to an idle concrete assembler",
        )
    return _ore_batch(ex, obs, find, current)


def _ore_batch(ex, obs, find, current):
    mines = getattr(getattr(ex, "outposts", None), "state", {}) or {}
    if not current(mines):
        return None
    belts = {}
    for bank in mines.get("banks", []):
        if not bank.get("ready") or bank.get("material_supply_id") or bank["plan"]["resource"] != ORE:
            continue
        for spec in bank["plan"]["entities"]:
            if spec["name"] != "transport-belt":
                continue
            e = find(spec)
            stock = e.get("belt_inventory") or {}
            if e.get("unit_number") and set(stock) == {ORE} and e.get("direction", 0) == spec.get("direction", 0):
                belts[e["unit_number"]] = e
    chosen = sorted(belts.values(), key=lambda e: -e["belt_inventory"][ORE])[:MAX_SOURCES]
    if sum(e["belt_inventory"][ORE] for e in chosen) < 3 * COLLECT_BATCH:
        return None
    return dict(
        type="take_many",
        item=ORE,
        count=COLLECT_BATCH,
        world_id=obs["world_id"],
        sources=[
            dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt") for e in chosen
        ],
        reason="collect one ore batch from commissioned mines for concrete",
    )


def _buffered(ex, obs, state, find, target, buffers):
    rows = ex.production_rows
    brick = "stone-brick"
    if (
        set(buffers) != {brick, ORE}
        or target.get("recipe") != "concrete"
        or not target.get("electric_network_connected")
        or not target.get("unit_number")
        or (rows._board(obs) or {}).get("blocks", {}).get("production_row_concrete") != state["plan"]
    ):
        return None
    units = {"machine": target["unit_number"]}
    chests = {}
    for item, pair in buffers.items():
        chest, arm = find(pair["chest"]), find(pair["arm"])
        if (
            not chest.get("unit_number")
            or set(chest.get("inventory") or {}) - {item}
            or not arm.get("unit_number")
            or not arm.get("electric_network_connected")
            or arm.get("direction") != pair["arm"]["direction"]
        ):
            return None
        units[item] = [chest["unit_number"], arm["unit_number"]]
        chests[item] = chest
    if not state.get("buffer_units") and state["phase"] == "build":
        state["buffer_units"] = units
        rows.save("concrete", state)
    if state.get("buffer_units") != units:
        return None
    for item, limit in ((brick, 50), (ORE, COLLECT_BATCH)):
        chest = chests[item]
        if chest["inventory"].get(item, 0) >= limit // 2:
            continue
        held = obs["inventory"].get(item, 0)
        if held >= COLLECT_BATCH:
            return dict(
                type="insert",
                name=chest["name"],
                position=chest["position"],
                unit_number=chest["unit_number"],
                world_id=obs["world_id"],
                inventory="chest",
                item=item,
                count=min(held, limit),
                reason="deliver produced materials to the water-side concrete buffers",
            )
        if item == brick:
            action = ex.bootstrap.ensure_item(obs, brick, limit)
            if action.get("type") in ("take", "take_many") and action.get("item") == brick:
                return action
        else:
            return _ore_batch(
                ex,
                obs,
                find,
                lambda s: (
                    s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == rows.catalog.fingerprint
                ),
            )
    return None
