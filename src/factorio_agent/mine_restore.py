"""Paid repairs to native ghosts on commissioned paired mines."""

import json

from .iron_recovery import BELT, DRILL, POLE, candidates, effective_mining_plan, _reserve_iron
from .planning import preflight
from .transport import xy

ORDER = (DRILL, BELT, POLE)


def _repair(ex, obs, q, unit, resource):
    payload = json.dumps(json.dumps(dict(q, unit=unit)))
    witness = ex.game.query(
        "local x=helpers.json_to_table("
        + payload
        + """)
for _,g in pairs(s.find_entities_filtered{position=x.position,type="entity-ghost",force=f}) do
 if g.unit_number==x.unit and g.ghost_name==x.name and g.quality.name=="normal"
 and g.position.x==x.position.x and g.position.y==x.position.y and g.direction==(x.direction or 0)
 then return success{matched=true} end
end
return success{matched=false}
"""
    )
    if not witness.get("ok") or not witness.get("matched"):
        return None
    check = preflight(ex.game, ex.builder, obs, [q], ignored_units=[unit])
    name = q["name"]
    spill = (
        name == BELT
        and check.get("reason") == "block_protected_entity_obstruction"
        and check.get("entity") == "item-on-ground"
    )
    if check.get("clear_obstacles") or not (check.get("ok") or spill):
        return None
    if not obs["inventory"].get(name):
        action = ex.bootstrap.ensure_item(obs, name, 10 if name == BELT else 1)
        if action.get("type") in ("take", "take_many", "craft"):
            return action
        return _reserve_iron(obs, action)
    return dict(
        q,
        type="build",
        item=name,
        world_id=obs["world_id"],
        mine_ghost=unit,
        mine_cargo=resource,
        reason=f"replace a destroyed {resource} mine component",
    )


def _coal_collector(outposts, obs):
    """A severed coal bank cannot wait for a new mining job to get a slot."""
    state = outposts.state or {}
    if not obs.get("world_id") or state.get("world_id") != obs["world_id"]:
        return None
    if obs.get("tick", 0) < getattr(outposts, "_collector_check", 0):
        return None
    outposts._collector_check = obs["tick"] + 600
    live = {(e["name"], *xy(e)) for e in obs["entities"]}
    for bank in state.get("banks", []):
        plan = bank["plan"]
        if (
            plan.get("resource") != "coal"
            or not bank.get("ready")
            or not bank.get("defense_scope_id")
            or bank.get("pending_extension")
            or bank.get("material_supply_id")
            or not any(q["name"] == BELT and (BELT, *xy(q)) not in live for q in plan["entities"])
        ):
            continue
        try:
            active = effective_mining_plan(
                outposts.game, obs, plan, catalog_fingerprint=outposts.builder.catalog.fingerprint
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
        missing = [q for q in active["entities"] if (q["name"], *xy(q)) not in live]
        if not any(q["name"] == BELT for q in missing):
            continue
        action = outposts._restore_power(obs, bank, missing)
        if action.get("type"):
            outposts._collector_check = obs["tick"] + 60
            return action
    return None


def restore(ex, obs):
    from .outposts import MiningOutposts

    if isinstance(getattr(ex, "outposts", None), MiningOutposts):
        repair = _coal_collector(ex.outposts, obs)
        if repair:
            return repair
    if (
        not (obs.get("launch") or {}).get("rockets_launched")
        or ex.game.backend != "assisted"
        or obs.get("tick", 0) < getattr(ex, "next_mine_ghost", 0)
    ):
        return None
    ex.next_mine_ghost = obs["tick"] + 300
    state = getattr(getattr(ex, "outposts", None), "state", None)
    if not isinstance(state, dict) or not obs.get("world_id"):
        return None
    ghosts = {xy(e): e for e in obs["entities"] if e["name"] == "entity-ghost" and e.get("unit_number")}
    if not ghosts:
        return None
    board = ex.production_rows._board(obs) or {}
    for current in (state, board):
        if current.get("world_id") != obs["world_id"] or current.get("catalog_fingerprint") != ex.catalog.fingerprint:
            return None
    for bank in state.get("banks", []):
        plan = bank.get("plan") or {}
        resource = plan.get("resource")
        if resource not in ("coal", "iron-ore", "copper-ore") or bank.get("material_supply_id"):
            continue
        strips = list(candidates(bank, board, obs, ex.catalog))
        if not strips:
            continue
        try:
            active = effective_mining_plan(ex.game, obs, plan, catalog_fingerprint=ex.catalog.fingerprint)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        specs = {xy(q): q for _, strip in strips for q in strip if xy(q) in ghosts}
        lost = [
            q
            for q in active["entities"]
            if q["name"] in ORDER
            and q.get("mining_resource", resource) == resource
            and (q["name"] != DRILL or q.get("mining_resource") == resource)
            and specs.get(xy(q)) == q
            and ghosts[xy(q)].get("direction", 0) == q.get("direction", 0)
        ]
        if not lost or ex.outposts._construction_coverage(obs, bank) is not None:
            continue
        # A broken collector can strand several still-working drills.
        order = ORDER if resource == "coal" else (BELT, POLE, DRILL)
        q = min(lost, key=lambda q: order.index(q["name"]))
        action = _repair(ex, obs, q, ghosts[xy(q)]["unit_number"], resource)
        if action:
            ex.next_mine_ghost = obs["tick"] + 60
            return action
    return None
