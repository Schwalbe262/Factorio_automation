"""Paid, resumable surplus gas trunk. Connect the ends after commissioning pump power."""

import json
from pathlib import Path

from . import petroleum as pet
from .gas_link import NETWORKS, connection_order
from .transport import xy

NAME = "gas_link"
FILE = "gas-link.json"
GAS = "petroleum-gas"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def include_peer(root, obs, catalog, args):
    """Use the owner's native reciprocal and fluid checks on the registered interface."""
    nodes = args["groups"].get(GAS)
    if not nodes:
        return
    for owner, peer in bound_peers(root, obs, catalog, nodes):
        nodes.append(peer)
        args["edges"].append(dict(a=dict(owner, fluidbox_index=1), b=peer))
        args["source_units"].append(peer["unit_number"])


def bound_peers(root, obs, catalog, nodes):
    """Only the recorded pipe identity can authorize a new native neighbour."""
    state = _read(root / FILE)
    if not pet._identity(obs, state, catalog):
        return
    for tap in state["taps"]:
        owner = next((q for q in nodes if q["unit_number"] == tap["unit"] and q["position"] == tap["pipe"]), None)
        if not owner:
            continue
        peer = dict(name="pipe", position=tap["position"], fluidbox_index=1)
        unit = state["bindings"].get(pet._key(peer))
        if unit:
            yield owner, dict(peer, unit_number=unit)


def _publish(root, obs, catalog, state, name=NAME):
    path = root / "pcb-board.json"
    board = _read(path)
    if not pet._identity(obs, board, catalog):
        return False
    old = board["blocks"].get(name)
    if old is not None:
        return old == state["plan"]
    board["blocks"][name] = state["plan"]
    pet._atomic_json(path, board)
    return True


def _bind(obs, state, fluid=GAS):
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    for q in state["plan"].get("crossed_pipes", []):
        if live.get(("pipe", xy(q)), {}).get("unit_number") != q["unit"]:
            return None
    for t in state["taps"]:
        if live.get(("pipe", (t["pipe"]["x"], t["pipe"]["y"])), {}).get("unit_number") != t["unit"]:
            return None
    bound = {}
    for spec in state["plan"]["entities"]:
        k = pet._key(spec)
        e = live.get((spec["name"], xy(spec)))
        if not e:
            continue
        if spec["name"] in ("pump", "pipe-to-ground") and e.get("direction") != spec["direction"]:
            return None
        if any(name != fluid for name in (e.get("fluids") or {})):
            return None
        bound[k] = e["unit_number"]
    if any(bound.get(k) != v for k, v in state["bindings"].items()):
        return None
    return bound


def _isolated(obs, state):
    span = state["span"]
    plan = state["plan"]["entities"]
    planned = {xy(e) for e in plan if e["name"] == "pipe-to-ground"}
    for e in obs["entities"]:
        if e["name"] != "pipe-to-ground" or xy(e) in planned:
            continue
        x, y = xy(e)
        if any((x == u or y == v) and abs(x - u) + abs(y - v) <= span for u, v in planned):
            return False
    return True


def _ready(ex, state):
    refs = state["refs"] + [dict(name="pipe", position=t["pipe"], unit=t["unit"]) for t in state["taps"]]
    live = ex.game.query(NETWORKS.replace("PAYLOAD", pet._payload(refs)))
    return live.get("ok") and live["networks"][:2] == live["networks"][2:]


VERIFY = """
local a=helpers.json_to_table(PAYLOAD);local allowed={};local seen={};local queue={};local found=false
for _,q in ipairs(a.nodes)do
 local e=s.find_entity(q.name,q.position)
 if not e or e.force~=f or e.unit_number~=q.unit then return {ok=false,reason="gas_link_unit_changed"}end
 if e.name=="pump"and(e.energy<=0 or not e.is_connected_to_electric_network())then return {ok=false,reason="gas_link_no_power"}end
 for k,v in pairs(e.get_fluid_contents())do
  if k~="petroleum-gas"then return {ok=false,reason="gas_link_contamination"}end
  if v>0 then found=true end
 end
 allowed[e.unit_number]=e
end
local endpoints={}
for _,t in ipairs(a.taps)do endpoints[t.unit]=true end
queue[1]=allowed[a.taps[1].unit];seen[queue[1].unit_number]=true
for _,e in ipairs(queue)do
 for _,p in pairs(e.get_fluid_box_neighbours(1)or{})do
  local id=p.entity.unit_number
  if not allowed[id] and not endpoints[e.unit_number]then return {ok=false,reason="gas_link_foreign_peer"}end
  if allowed[id] and not seen[id]then seen[id]=true;queue[#queue+1]=p.entity end
 end
end
return {ok=found and #queue==#a.nodes,connected=#queue,total=#a.nodes,tick=game.tick}
"""


def _proof(game, state):
    nodes = [dict(name="pipe", position=t["pipe"], unit=t["unit"]) for t in state["taps"]]
    nodes.extend(
        dict(name=e["name"], position=e["position"], unit=state["bindings"][pet._key(e)])
        for e in state["plan"]["entities"]
        if e["name"] in ("pump", "pipe", "pipe-to-ground")
    )
    return game.query(VERIFY.replace("PAYLOAD", pet._payload(dict(nodes=nodes, taps=state["taps"]))))


def _start(ex, obs):
    if not obs.get("enabled_recipes", {}).get("pump"):
        return None
    if not any(
        e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage"
        for e in obs["entities"]
    ):
        return None
    if not any(e["name"] == "storage-tank" and (e.get("fluids") or {}).get(GAS, 0) >= 10000 for e in obs["entities"]):
        return None
    result = ex.site.gas_link(ex.builder, obs, ex.catalog)
    if not result.get("ok"):
        ex.gas_link_failure = result.get("reason")
        ex.next_gas_link = obs["tick"] + 3600 * 5
        return None
    plan = pet._plan(
        result["entities"],
        [],
        clearance_world_id=obs["world_id"],
        clear_obstacles=result["clear"],
        layout_policy="gas_link",
        underground_pairs=result["pairs"],
        crossed_pipes=result.get("crossed_pipes", []),
    )
    return dict(
        world_id=obs["world_id"],
        catalog_fingerprint=ex.catalog.fingerprint,
        plan=plan,
        bindings={},
        span=result["span"],
        refs=result["refs"],
        taps=result["taps"],
    )


def build(ex, obs, *, feed_pipe=None):
    if not getattr(ex, "site", None) or not obs.get("research") or obs["tick"] < getattr(ex, "next_gas_link", 0):
        return None
    ex.next_gas_link = obs["tick"] + 360
    root = Path(ex.game.cfg.runtime_dir)
    path = root / FILE
    state = _read(path)
    fresh = not state
    if fresh:
        state = _start(ex, obs)
    if not state or not pet._identity(obs, state, ex.catalog):
        return None
    if state.get("complete"):
        ex.next_gas_link = obs["tick"] + 3600
        return None
    # Older published plans can have a pump between the two taps. Keep their board intact.
    ordered = connection_order(state["plan"]["entities"], state["taps"])
    if ordered is None:
        ex.gas_link_failure = "gas_link_invalid_taps"
        return None
    bound = _bind(obs, state)
    if bound is None or not _isolated(obs, state) or not _ready(ex, state):
        ex.gas_link_failure = "gas_link_native_network_changed"
        return None
    if fresh or bound != state["bindings"]:
        state["bindings"] = bound
        pet._atomic_json(path, state)
    if not _publish(root, obs, ex.catalog, state):
        ex.gas_link_failure = "gas_link_board_changed"
        return None
    plan = state["plan"]
    # Keep both taps out of the builder's carried-item batch until the trunk stands.
    trunk = ordered[:-2]
    if not all(pet._key(e) in bound for e in trunk):
        plan = dict(plan, entities=trunk)
    else:
        powered = {
            e["unit_number"]
            for e in obs["entities"]
            if e.get("name") == "pump" and e.get("electric_network_connected") and e.get("energy", 0) > 0
        }
        if any(bound[pet._key(e)] not in powered for e in trunk if e["name"] == "pump"):
            ex.gas_link_failure = "gas_link_pump_unpowered"
            return None
    action = ex.builder.ensure_plan(obs, plan)
    if action.get("type"):
        return action
    if (
        feed_pipe
        and action.get("status") == "waiting"
        and any(e["name"] == "pipe" and pet._key(e) not in bound for e in plan["entities"])
    ):
        row = ex.production_rows.state("pipe")
        chest = row.get("line", {}).get("tail", {}).get("chest")
        if chest:
            return feed_pipe(ex, obs, requested_chest=chest)
    if action.get("status") == "succeeded" and len(bound) == len(plan["entities"]) and plan is state["plan"]:
        proof = _proof(ex.game, state)
        if proof.get("ok"):
            state.update(complete=True, proof=proof)
            pet._atomic_json(path, state)
        else:
            ex.gas_link_failure = proof.get("reason", "gas_link_incomplete")
    else:
        ex.gas_link_failure = action.get("reason")
    return None
