"""Recover internal water pipes on commissioned refinery and acid supply routes."""

from .petroleum import _identity, _key, _payload
from .planning import preflight
from .transport import xy


CHECK = """
local function water_site(spec)
 local p=spec.position
 if spec.world_id~=d.world_id or spec.name~="pipe" or not spec.previous_unit then return false end
 if d.water_replacements and d.water_replacements[tostring(spec.previous_unit)] then return false end
 if s.count_entities_filtered{position=p,type="resource"}>0 then return false end
 local found=0
 for _,e in pairs(s.find_entities_filtered{area={{p.x-1.49,p.y-1.49},{p.x+1.49,p.y+1.49}}})do
  if next(e.prototype.fluidbox_prototypes or {})then
   if e.name~="pipe" or e.force~=f or not spec.water_peers[tostring(e.unit_number)]
    or math.abs(e.position.x-p.x)+math.abs(e.position.y-p.y)~=1 then return false end
   for name in pairs(e.get_fluid_contents())do if name~="water" then return false end end
   found=found+1
  end
 end
 return found>0 and found==table_size(spec.water_peers)
end
"""


def _restore(ex, obs, owner, state, block, route, live):
    if not _identity(obs, state, ex.catalog) or state.get("phase") != "verified" or not route:
        return None
    bound = state["bindings"]
    changes = {k for k, u in bound.items() if live.get(k, {}).get("unit_number") != u}
    if not changes:
        return None
    board = ex.production_rows._board(obs) or {}
    if not _identity(obs, board, ex.catalog) or board["blocks"].get(block) != state["plan"]:
        return None
    # Never replace an interface shared with a source or a machine.
    pipes = {_key(q): q for q in route["entities"] if q["name"] == "pipe"}
    endpoints = {_key(route["first_neighbor"]), _key(route["entities"][-1])}
    if not changes <= pipes.keys() or changes & endpoints:
        return None
    replacements = {str(bound[k]): live[k]["unit_number"] for k in changes if k in live}
    if replacements:
        # A fresh observation may arrive after a restart. Only adopt units
        # recorded by the paid water build itself, never a matching footprint alone.
        result = ex.game.query(
            "local units=helpers.json_to_table("
            + _payload(replacements)
            + """)
for old,new in pairs(units)do
 if not d.water_replacements or d.water_replacements[old]~=new then return {ok=false} end
end
return {ok=true}"""
        )
        if not result.get("ok"):
            return None
        for k in changes & live.keys():
            bound[k] = live[k]["unit_number"]
        owner._save()
    missing = changes - live.keys()
    if not missing:
        return None
    for k, q in pipes.items():
        if k not in missing:
            continue
        x, y = xy(q)
        peers = {
            str(bound[key]): True
            for key, p in pipes.items()
            if key in live and key in bound and abs(x - xy(p)[0]) + abs(y - xy(p)[1]) == 1
        }
        if not peers:
            continue
        spec = dict(
            name="pipe", position=q["position"], world_id=obs["world_id"], previous_unit=bound[k], water_peers=peers
        )
        if not ex.game.query(CHECK + "return {ok=water_site(helpers.json_to_table(" + _payload(spec) + "))}").get("ok"):
            continue
        check = preflight(ex.game, ex.builder, obs, [q])
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        if not obs["inventory"].get("pipe"):
            action = ex.bootstrap.ensure_item(obs, "pipe", min(10, len(missing)))
            return action if action.get("type") in ("take", "take_many", "craft") else None
        return dict(
            spec,
            type="build",
            item="pipe",
            direction=0,
            reason="restore commissioned water supply for rocket production",
        )
    return None


def restore(ex, obs):
    if getattr(getattr(ex, "game", None), "backend", None) != "assisted" or not obs.get("launch"):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    refinery = ex._advanced_petroleum()
    st = refinery.state or {}
    action = _restore(ex, obs, refinery, st, "advanced_petroleum", st.get("routes", {}).get("water"), live)
    if action:
        return action
    products = ex._fluid_products()
    acid = products.state.get("products", {}).get("sulfuric-acid", {})
    route = acid.get("fluid_plans", {}).get("water", {}).get("route")
    return _restore(ex, obs, products, acid, "fluid_product_sulfuric-acid", route, live)
