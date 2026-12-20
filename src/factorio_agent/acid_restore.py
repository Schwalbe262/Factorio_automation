"""Restore paid ordinary pipes and iron belts in a commissioned acid plant and header."""

import re

from .core.deterministic_state import _atomic_json
from .fluid_products import _key, _payload
from .gas_link_build import _read
from .petroleum import _identity
from .planning import preflight
from .routing import VECTORS
from .transport import xy

ACID = "sulfuric-acid"
BELT = "transport-belt"

CHECK = """
local function acid_site(x)
 if not d or d.world_id~=x.world_id or x.item~=x.name or
  (d.acid_replacements and d.acid_replacements[tostring(x.previous_unit)]) then return false end
 if x.processor_gap then
  if x.previous_unit or x.acid_repair~="sulfuric-acid" or table_size(x.acid_peers)~=2 then return false end
 elseif not x.previous_unit then return false end
 local p=x.position
 if s.count_entities_filtered{position=p,type="resource"}>0 or target(p,x.name) then return false end
 if x.acid_repair=="iron-plate" then
  local peer=x.acid_peer
  local e=peer and target(peer.position,"transport-belt")
  return x.name=="transport-belt" and e and e.force==f and e.unit_number==peer.unit_number
    and e.direction==x.direction and math.abs(e.position.x-p.x)+math.abs(e.position.y-p.y)==1
 end
 if x.name~="pipe" or (x.acid_repair~="water" and x.acid_repair~="petroleum-gas"
  and x.acid_repair~="sulfuric-acid") then return false end
 local n=0
 for _,v in ipairs({{1,0},{-1,0},{0,1},{0,-1}})do
  for _,e in pairs(s.find_entities_filtered{position={p.x+v[1],p.y+v[2]}})do
   if next(e.prototype.fluidbox_prototypes or {})then
    if (e.name~="pipe" and e.name~="pipe-to-ground") or e.force~=f
     or not x.acid_peers[tostring(e.unit_number)] then return false end
    local contents=e.get_fluid_contents()
    if x.processor_gap and (e.name~="pipe" or not contents[x.acid_repair]) then return false end
    for name in pairs(contents)do if name~=x.acid_repair then return false end end
    n=n+1
   end
  end
 end
 return n>0 and n==table_size(x.acid_peers)
end
"""


def _adopt(ex, obs, products, entry, header, registry, handoff, replacements):
    # A replay after interruption may find the registry or header already
    # advanced. Write the binding owning each replacement last.
    pairs = {str(old): new for _, _, old, new in replacements}
    proof = ex.game.query(
        "local pairs_to_check=helpers.json_to_table("
        + _payload(pairs)
        + """)
for old,new in pairs(pairs_to_check)do
 if not d.acid_replacements or d.acid_replacements[old]~=new then return {ok=false} end
end
return {ok=true,tick=game.tick}"""
    )
    if not proof.get("ok") or proof.get("tick", 0) < obs["tick"]:
        return False
    h = header.state
    updates = []
    for owner, key, old, new in replacements:
        refs = []
        if key == _key(entry["core"]["output_port"]):
            refs = [registry["sources"][ACID], handoff["source"], h["original_source"]]
            refs.extend(q for q in h["nodes"] if _key(q) == key)
            refs.extend(q for edge in h["edges"] for q in (edge["a"], edge["b"]) if _key(q) == key)
        elif key == _key(h["first_neighbor"]):
            refs = [handoff["first_neighbor"]]
        if any(_key(q) != key or q.get("unit_number") not in (old, new) for q in refs):
            return False
        updates.extend((q, new) for q in refs)
    for ref, new in updates:
        ref["unit_number"] = new
    for owner, key, old, new in replacements:
        owner["bindings"][key] = new
    if updates:
        _atomic_json(header.sources_path, registry)
    _atomic_json(header.path, h)
    products._save()
    return True


def _proposal(ex, obs, spec, old, fluid, adjacent):
    name = spec["name"]
    action = dict(
        type="build",
        name=name,
        item=name,
        position=spec["position"],
        direction=spec.get("direction", 0),
        world_id=obs["world_id"],
        acid_repair=fluid,
        reason="restore commissioned acid supply",
    )
    if old is None:
        action["processor_gap"] = True
    else:
        action["previous_unit"] = old
    if name == BELT:
        dx, dy = VECTORS[action["direction"]]
        x, y = xy(spec)
        peer = next(
            (
                e
                for e in adjacent
                if xy(e) in ((x + dx, y + dy), (x - dx, y - dy))
                and e.get("direction", 0) == action["direction"]
                and not set(e.get("belt_inventory") or {}) - {"iron-plate"}
            ),
            None,
        )
        if not peer:
            return None
        action["acid_peer"] = dict(position=peer["position"], unit_number=peer["unit_number"])
    else:
        action["acid_peers"] = {str(q["unit_number"]): True for q in adjacent}
        if not action["acid_peers"]:
            return None
    check = preflight(ex.game, ex.builder, obs, [spec])
    spill = (
        name == BELT
        and check.get("reason") == "block_protected_entity_obstruction"
        and check.get("entity") == "item-on-ground"
    )
    if (not check.get("ok") and not spill) or check.get("clear_obstacles"):
        return None
    if not ex.game.query(CHECK + "return {ok=acid_site(helpers.json_to_table(" + _payload(action) + "))}").get("ok"):
        return None
    return action


def _processor_gap(ex, obs, board, live):
    rows = ex.production_rows
    state = rows.state("processing-unit") or {}
    plan = state.get("plan", {})
    link = state.get("fluid_handoff", {})
    if (
        not _identity(obs, state, ex.catalog)
        or state.get("phase") != "verified"
        or not state.get("bar_set")
        or state.get("item") != "processing-unit"
        or not plan.get("ok")
        or plan.get("clearance_world_id") != obs["world_id"]
        or plan != board["blocks"].get("production_row_processing-unit")
        or link.get("fluid") != ACID
    ):
        return None
    source = link["source"]
    if not source.get("unit_number") or live.get(_key(source), {}).get("unit_number") != source.get("unit_number"):
        return None
    pipes = [q for q in plan["entities"] if q["name"] == "pipe"]
    gaps = [q for q in pipes if _key(q) not in live]
    if len(gaps) != 1 or xy(gaps[0]) == xy(link["first_neighbor"]):
        return None
    gap = gaps[0]
    x, y = xy(gap)
    peers = [live[_key(q)] for q in pipes if abs(xy(q)[0] - x) + abs(xy(q)[1] - y) == 1]
    if len(peers) != 2 or not all(e.get("fluids", {}).get(ACID) for e in peers):
        return None
    if not obs["inventory"].get("pipe"):
        take = ex.bootstrap.ensure_item(obs, "pipe", 1)
        return take if take and take.get("type") in ("take", "take_many", "craft") else None
    return _proposal(ex, obs, gap, None, ACID, peers)


def restore(ex, obs):
    if not obs.get("technologies", {}).get("research-speed-5") or ex.game.backend != "assisted":
        return None
    if obs["tick"] < getattr(ex, "next_acid_survey", 0):
        return None
    products = ex._fluid_products()
    doc = products.state
    entry = doc.get("products", {}).get(ACID, {})
    if (
        not _identity(obs, doc, ex.catalog)
        or not _identity(obs, entry, ex.catalog)
        or entry.get("phase") != "verified"
        or entry.get("product") != ACID
        or not entry.get("construction_authorized")
    ):
        return None
    registry = _read(products.path.parent / "fluid-sources.json")
    if not _identity(obs, registry, ex.catalog):
        return None
    source = registry.get("sources", {}).get(ACID)
    links = [k for k, v in registry.get("handoffs", {}).items() if source and v.get(ACID, {}).get("source") == source]
    if len(links) != 1 or not re.fullmatch("fluid-header:[0-9a-f]{20}", links[0]):
        return None
    token = links[0].split(":")[1]
    path = products.path.parent / ("fluid-distribution-" + token + ".json")
    h = _read(path)
    handoff = registry["handoffs"][links[0]][ACID]
    if not all(_identity(obs, q, ex.catalog) for q in (h, handoff)) or handoff.get("phase") != "bound":
        return None
    header = ex._fluid_distribution(h["profile"])
    if header.path != path or h.get("phase") != "verified" or h["profile"].get("source_key") != ACID:
        return None
    header.state = h
    board = ex.production_rows._board(obs)
    if not board:
        return None
    fluids = {_key(q): fluid for fluid, net in entry["fluid_plans"].items() for q in net["nodes"]}
    fluids.update({_key(q): ACID for q in h["nodes"]})
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    replacements = []
    missing = []
    peers = {}
    for owner, block in ((entry, "fluid_product_" + ACID), (h, header.block_id)):
        if (
            owner["plan"] != board["blocks"].get(block)
            or owner["plan"].get("clearance_world_id") != obs["world_id"]
            or not 0 < owner.get("proof", {}).get("tick", 0) <= obs["tick"]
        ):
            return None
        for q in owner["plan"]["entities"]:
            key = _key(q)
            old = owner["bindings"].get(key)
            e = live.get(key)
            if not old or (
                e
                and q["name"] not in ("pipe", "small-electric-pole")
                and e.get("direction", 0) != q.get("direction", 0)
            ):
                return None
            fluid = fluids.get(key)
            if q["name"] == BELT and owner is entry and entry.get("iron_supply") == "planned_bus_tap":
                fluid = "iron-plate"
            if e and e["unit_number"] == old:
                if fluid:
                    peers[xy(q)] = (fluid, e)
                continue
            if (
                not fluid
                or q["name"] not in ("pipe", BELT)
                or (owner is h and xy(q) in {xy(p) for p in h["plan"]["ports"]})
            ):
                return None
            if e:
                replacements.append((owner, key, old, e["unit_number"]))
                peers[xy(q)] = (fluid, e)
            else:
                missing.append((q, old, fluid))
    if replacements and not _adopt(ex, obs, products, entry, header, registry, handoff, replacements):
        return None
    if not missing:
        if "production_row_processing-unit" in board["blocks"]:
            repair = _processor_gap(ex, obs, board, live)
            if repair:
                return repair
        ex.next_acid_survey = obs["tick"] + 900
        return None
    for q, old, fluid in sorted(missing, key=lambda row: row[0]["name"] == BELT):
        adjacent = [
            e
            for pos, (item, e) in peers.items()
            if item == fluid and abs(pos[0] - xy(q)[0]) + abs(pos[1] - xy(q)[1]) == 1
        ]
        if not adjacent:
            continue
        if not obs["inventory"].get(q["name"]):
            count = sum(s["name"] == q["name"] for s, _, _ in missing)
            take = ex.bootstrap.ensure_item(obs, q["name"], min(count, 20))
            if take and take.get("type") in ("take", "take_many", "craft"):
                return take
            continue
        action = _proposal(ex, obs, q, old, fluid, adjacent)
        if action:
            return action
    return None
