"""Repair a proven processor row from its current publication and native loss ghosts."""

import json

from .core.deterministic_builder import _plan
from .planning import preflight
from .transport import xy

ITEM = "processing-unit"
MACHINE = "assembling-machine-2"
ORDER = (
    "steel-chest",
    "small-electric-pole",
    "transport-belt",
    "fast-inserter",
    "long-handed-inserter",
    "pipe-to-ground",
    "pipe",
    MACHINE,
)


def grow_during_wait(ex, obs, result):
    """Spend a sustained rocket shortfall on the existing acid-connected row."""
    evidence = result.get("evidence") or {}
    need = evidence.get("need")
    if (
        result.get("status") != "waiting"
        or evidence.get("item") != ITEM
        or type(need) is not int
        or need < 10
        or not obs.get("technologies", {}).get("rocket-silo")
        or not obs.get("enabled_recipes", {}).get(ITEM)
        or getattr(getattr(ex, "game", None), "backend", None) != "assisted"
        or any(e.get("status_name") == "low_power" for e in obs["entities"])
    ):
        return None
    return grow(ex, obs, launch_demand=True)


def _accelerate(ex, obs, machine):
    from .oil_speed import MODULE, buy_module

    if (
        machine["name"] != MACHINE
        or machine.get("free_speed_slots", 0) < 1
        or not obs["technologies"].get(MODULE)
        or not obs["enabled_recipes"].get(MODULE)
    ):
        return None
    if not obs["inventory"].get(MODULE):
        blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
        if (
            blue.get("phase") == "verified"
            and blue.get("world_id") == obs["world_id"]
            and blue.get("catalog_fingerprint") == ex.catalog.fingerprint
        ):
            return buy_module(ex, obs, blue)
        return None
    return dict(
        type="insert",
        name=MACHINE,
        position=machine["position"],
        unit_number=machine["unit_number"],
        world_id=obs["world_id"],
        expected_recipe=ITEM,
        item=MODULE,
        count=1,
        inventory="crafter_modules",
        reason="accelerate a supplied processor without room for another assembler",
    )


def grow(ex, obs, *, launch_demand=False):
    """Fill a second slot or accelerate a full row with two minutes of input buffers."""
    timer = "next_launch_growth" if launch_demand else "next_processor_growth"
    if obs["tick"] < getattr(ex, timer, 0):
        return None
    setattr(ex, timer, obs["tick"] + 180)
    rows = ex.production_rows
    state = rows.state(ITEM) or {}
    if (
        state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or state.get("key") != ITEM
        or state.get("item") != ITEM
        or not state.get("bar_set")
        or state.get("refit")
        or (state.get("sibling") and not launch_demand)
    ):
        return None
    main = state["line"]["main"]
    if state["phase"] == "verified":
        compact = not main["growth"]["remaining_slots"]
        if main["count"] != 1 and not (compact and launch_demand and main["count"] > 1):
            return None
        if not launch_demand and (compact or obs.get("research") != "rocket-silo"):
            return None
        if state.get("sibling") and not compact:
            return None
        if (rows._board(obs) or {}).get("blocks", {}).get("production_row_" + ITEM) != state["plan"]:
            return None
        live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
        sites = {(e["name"], xy(e)) for e in main["entities"] if e.get("recipe") == ITEM}
        machines = [live.get(site) for site in sorted(sites)]
        if len(sites) != main["count"] or any(
            not machine
            or machine.get("recipe") != ITEM
            or machine.get("status_name") != "working"
            or not machine.get("products_finished")
            for machine in machines
        ):
            return None
        target = main["rated_per_minute"] * 2
        if launch_demand:
            chest = state["line"]["tail"]["chest"]
            if (chest["name"], xy(chest)) not in live:
                return None
            for ingredient in ex.catalog.recipes[ITEM]["ingredients"]:
                storage = "fluids" if ingredient["type"] == "fluid" else "inventory"
                if any((m.get(storage) or {}).get(ingredient["name"], 0) < ingredient["amount"] for m in machines):
                    return None
        if compact:
            if any(m["name"] != MACHINE for m in machines):
                return None
            machine = max(machines, key=lambda m: m.get("free_speed_slots", 0))
            if machine.get("free_speed_slots", 0) < 1:
                return None
            # Reserve for two normal speed modules (+20% each) in every AM2.
            rated = main["rated_per_minute"]
            if state["line"].get("stock_rate_per_minute", rated) < rated:
                return None
            target = rated * 1.4
        tiles = {xy(e): e["direction"] for e in state["plan"]["entities"] if e["name"] == "transport-belt"}
        belts = [
            e.get("belt_inventory") or {}
            for (name, p), e in live.items()
            if name == "transport-belt" and p in tiles and tiles[p] == e.get("direction")
        ]
        for ingredient in ex.catalog.recipes[ITEM]["ingredients"]:
            if (
                ingredient["type"] == "item"
                and sum(b.get(ingredient["name"], 0) for b in belts) < 2 * target * ingredient["amount"]
            ):
                return None
        if compact:
            return _accelerate(ex, obs, machine)
    elif not launch_demand and state["phase"] == "build" and state.get("extended") == 1 and main["count"] == 2:
        target = state["requested_rate"]
    else:
        return None
    result = rows.step(obs, dict(item=ITEM, rate_per_minute=target))
    return result if result.get("type") else None


def restore(ex, obs):
    if (
        not obs.get("technologies", {}).get("rocket-silo")
        or getattr(getattr(ex, "game", None), "backend", None) != "assisted"
        or obs.get("tick", 0) < getattr(ex, "next_processor_repair", 0)
    ):
        return None
    ex.next_processor_repair = obs["tick"] + 300
    ghosts = {xy(e): e for e in obs["entities"] if e["name"] == "entity-ghost" and e.get("unit_number")}
    if not ghosts:
        return None
    rows = ex.production_rows
    state = rows.state(ITEM) or {}
    plan = state.get("plan") or {}
    if (
        state.get("phase") != "verified"
        or not state.get("ok")
        or not state.get("bar_set")
        or state.get("item") != ITEM
        or state.get("key") != ITEM
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not plan.get("ok")
    ):
        return None
    missing = [q for q in plan["entities"] if q["name"] in ORDER and xy(q) in ghosts]
    if not missing:
        return None
    board = rows._board(obs) or {}
    if (
        board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or board["blocks"].get("production_row_" + ITEM) != plan
    ):
        return None
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    chest = state["line"]["tail"]["chest"]
    if (chest["name"], xy(chest)) not in live:
        # An attack may take the output chest and its power poles together.
        # Restore only the published tail before resuming any other repairs.
        if chest["name"] != "steel-chest" or state["line"].get("bar_slots") != 2:
            return None
        missing = [q for q in missing if q == chest]
    else:
        missing = [q for q in missing if q["name"] != "steel-chest"]
    for q in sorted(missing, key=lambda q: ORDER.index(q["name"])):
        name = q["name"]
        ghost = ghosts[xy(q)]
        if (name, xy(q)) in live or ghost.get("direction", 0) != q.get("direction", 0):
            continue
        if name == MACHINE and (q.get("recipe") != ITEM or not obs.get("enabled_recipes", {}).get(ITEM)):
            continue
        if name in ("pipe", "pipe-to-ground"):
            from .chemical_production import fluid_crossing_proof

            if not fluid_crossing_proof(ex.game, obs, plan).get("ok"):
                continue
        unit = ghost["unit_number"]
        payload = json.dumps(json.dumps(dict(q, unit=unit)))
        witness = ex.game.query(
            "local x=helpers.json_to_table("
            + payload
            + """)
for _,g in pairs(s.find_entities_filtered{position=x.position,type="entity-ghost",force=f}) do
 if g.unit_number==x.unit and g.ghost_name==x.name and g.quality.name=="normal"
 and g.position.x==x.position.x and g.position.y==x.position.y and g.direction==(x.direction or 0)
 and (not x.recipe or (g.get_recipe() or {}).name==x.recipe) then return success{matched=true} end
end
return success{matched=false}
"""
        )
        if not witness.get("ok") or not witness.get("matched"):
            continue
        check = preflight(ex.game, ex.builder, obs, [q], ignored_units=[unit])
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        action = ex.builder.ensure_plan(obs, _plan([q], []))
        if action.get("type") in ("craft", "take", "take_many"):
            ex.next_processor_repair = obs["tick"] + 30
            return action
        if (
            action.get("type") == "build"
            and action.get("name") == name
            and xy(action) == xy(q)
            and action.get("direction", 0) == q.get("direction", 0)
        ):
            ex.next_processor_repair = obs["tick"] + 30
            return dict(
                action, processor_ghost=unit, world_id=obs["world_id"], reason="restore the commissioned processor row"
            )
    return None
