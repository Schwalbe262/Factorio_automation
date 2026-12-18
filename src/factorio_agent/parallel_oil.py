"""Add a rich neighbouring well to a gas-limited, defended crude header."""

from pathlib import Path

from . import petroleum as pet
from .board import entity
from .crude_link import OIL, _route
from .gas_link_build import _read, _bind, _publish
from .oil_gathering import oil_core, power_connection, merge_entities
from .planning import preflight
from .transport import VECTORS, xy

NAME = "parallel_oil"
SURVEY = """
local a=helpers.json_to_table(PAYLOAD)
local v={}
for _,p in ipairs(a)do
 for _,r in pairs(s.find_entities_filtered{name="crude-oil",position=p,radius=14})do
  if r.amount>0 and s.count_entities_filtered{name="pumpjack",position=r.position,radius=.1}==0 and
   s.count_entities_filtered{name="gun-turret",position=r.position,radius=15,force=f}>0 then
   table.insert(v,{position=r.position,amount=r.amount})
  end
 end
end
return {ok=true,wells=v}
"""
VERIFY = """
local a=helpers.json_to_table(PAYLOAD)
local t=s.find_entity("pipe",a.tap.pipe)
if not t or t.unit_number~=a.tap.unit or t.force~=f or not t.has_fluid_segment(1)then return {ok=false}end
local id=t.get_fluid_segment_id(1)
local box=t.get_fluid_segment_extent_bounding_box(1)
local limit=prototypes.utility_constants.default_pipeline_extent
local allowed={[t.unit_number]=true}
if a.tap.pump then
 local pump=s.find_entity("pumpjack",a.tap.pump.position)
 if not pump or pump.force~=f or pump.unit_number~=a.tap.pump.unit or pump.direction~=a.tap.pump.direction then return {ok=false}end
 for _,peer in pairs(pump.get_fluid_box_neighbours(1)or{})do
  local pipe=peer.entity
  if pipe.name=="pipe" and pipe.force==f and peer.index==1 and pipe.has_fluid_segment(1) and pipe.get_fluid_segment_id(1)==id then
   allowed[pump.unit_number]=true
  end
 end
 if not allowed[pump.unit_number]then return {ok=false}end
end
for _,q in ipairs(a.nodes)do
 if q.unit then
  local e=s.find_entity(q.name,q.position)
  if not e or e.unit_number~=q.unit or e.force~=f then return {ok=false}end
  if q.name=="pumpjack" and (e.direction~=q.direction or not e.is_connected_to_electric_network())then return {ok=false}end
  if a.complete and q.name=="pipe" and (not e.has_fluid_segment(1) or e.get_fluid_segment_id(1)~=id)then return {ok=false}end
  if a.complete and q.name=="pumpjack" then
   local linked=false
   for _,peer in pairs(e.get_fluid_box_neighbours(1)or{})do
    if peer.entity.unit_number==a.nodes[1].unit and peer.index==1 then linked=true end
   end
   if not linked or e.energy<=0 then return {ok=false}end
  end
  allowed[q.unit]=true
 end
 for _,k in ipairs({"x","y"})do
  local r=q.name=="pumpjack" and 1.5 or .5
  box.left_top[k]=math.min(box.left_top[k],q.position[k]-r)
  box.right_bottom[k]=math.max(box.right_bottom[k],q.position[k]+r)
  if box.right_bottom[k]-box.left_top[k]>limit then return {ok=false}end
 end
end
for _,q in ipairs(a.nodes)do
 if q.name=="pipe" then
  local x,y=q.position.x,q.position.y
  for _,e in pairs(s.find_entities_filtered{area={{x-1.1,y-1.1},{x+1.1,y+1.1}}})do
   if next(e.prototype.fluidbox_prototypes or {}) and not allowed[e.unit_number] then
    if e.name~="pipe" or e.force~=f or not e.has_fluid_segment(1) or e.get_fluid_segment_id(1)~=id then return {ok=false}end
   end
  end
 end
end
for n in pairs(t.get_fluid_contents())do if n~="crude-oil"then return {ok=false}end end
return {ok=true}
"""


def valid(game, state, bound):
    specs = state["plan"]["entities"]
    nodes = [dict(e, unit=bound.get(pet._key(e))) for e in specs if e["name"] in ("pipe", "pumpjack")]
    args = dict(nodes=nodes, tap=state["taps"][0], complete=len(specs) == len(bound))
    return game.query(VERIFY.replace("PAYLOAD", pet._payload(args))).get("ok")


def prepare(game, builder, obs, catalog, root):
    board = _read(root / "pcb-board.json")
    if not pet._identity(obs, board, catalog) or NAME in board["blocks"]:
        return None
    owners = ["oil-gathering"]
    link = _read(root / "crude-link.json")
    shared = pet._identity(obs, link, catalog) and link.get("complete")
    refinery = _read(root / "advanced-petroleum.json")
    dedicated = None
    if pet._identity(obs, refinery, catalog) and refinery.get("phase") == "verified":
        dedicated = refinery.get("sources", {}).get("crude-oil", {}).get("unit_number")
    if shared or dedicated:
        owners.append("oil-gathering-advanced-crude")
    taps = []
    live = {e["unit_number"]: e for e in obs["entities"] if e.get("unit_number")}
    for name in owners:
        st = _read(root / (name + ".json"))
        if not pet._identity(obs, st, catalog) or st.get("phase") != "verified":
            continue
        core = st["core"]
        if (
            name != "oil-gathering"
            and not shared
            and dedicated not in {st["bindings"].get(pet._key(p)) for p in core["pipes"]}
        ):
            continue
        pump = live.get(st["bindings"].get(pet._key(core["pumpjack"])), {})
        if pump.get("status_name") != "working" or pump.get("position") != core["pumpjack"]["position"]:
            continue
        for p in core["pipes"]:
            u = st["bindings"].get(pet._key(p))
            if live.get(u, {}).get("position") == p["position"]:
                anchor = dict(
                    position=pump["position"], unit=pump["unit_number"], direction=core["pumpjack"]["direction"]
                )
                taps.append(dict(pipe=p["position"], unit=u, pump=anchor))
    if not taps:
        return None
    wells = game.query(SURVEY.replace("PAYLOAD", pet._payload([t["pipe"] for t in taps[::3]]))).get("wells", [])
    blocked = set()
    areas = []
    for b in board["blocks"].values():
        blocked.update(builder._occupied_by_plan(b.get("entities", [])))
        if b.get("reserved_area"):
            areas.append(b["reserved_area"])
    areas.extend(b["area"] for b in board.get("shared_main_bus", {}).get("reservations", []) if b.get("area"))
    blocked.update(builder._occupied_by_plan(list(live.values())))

    def reserved(p):
        return any(a <= p[0] < c and b <= p[1] < d for (a, b), (c, d) in areas)

    seen = set()
    attempts = 0
    for well in sorted(wells, key=lambda w: -w["amount"]):
        if xy(well) in seen:
            continue
        seen.add(xy(well))
        for direction in VECTORS:
            core = oil_core(catalog, well["position"], direction, pipe_count=1)
            pump = core["pumpjack"]
            start = xy(core["pipes"][0])
            cells = builder._occupied_by_plan([pump])
            if any(p in blocked or reserved(p) for p in cells | {start}):
                continue
            for tap in taps:
                end = xy(dict(position=tap["pipe"]))
                points = _route(start, end, blocked | cells, areas)
                if not points:
                    continue
                pipes = [entity("pipe", x, y) for x, y in [start] + points]
                for dx, dy in VECTORS.values():
                    x, y = xy(well)
                    point = (x + 2 * dx, y + 2 * dy)
                    if point in blocked or reserved(point) or point in [start] + points:
                        continue
                    attempts += 1
                    if attempts > 12:
                        return None
                    pole = entity("small-electric-pole", *point)
                    power = power_connection(game, builder, obs, pole["position"], pipes + [pump])
                    if not power.get("ok"):
                        continue
                    es = merge_entities(power["entities"], [pole] + pipes + [pump])
                    check = preflight(game, builder, obs, es)
                    if not check.get("ok"):
                        continue
                    plan = pet._plan(
                        es,
                        [],
                        clearance_world_id=obs["world_id"],
                        clear_obstacles=check.get("clear_obstacles", []),
                        layout_policy=NAME,
                    )
                    state = dict(
                        world_id=obs["world_id"],
                        catalog_fingerprint=catalog.fingerprint,
                        plan=plan,
                        taps=[tap],
                        bindings={},
                    )
                    if valid(game, state, {}):
                        return state
                    break
    return None


def grow(ex, obs):
    if (
        not obs.get("research")
        or not getattr(getattr(ex, "site", None), "parallel_oil", None)
        or obs.get("tick", 0) < getattr(ex, "next_parallel_oil", 0)
    ):
        return None
    ex.next_parallel_oil = obs["tick"] + 300
    root = Path(ex.game.cfg.runtime_dir)
    path = root / "parallel-oil.json"
    state = _read(path)
    if not state:
        gas_short = any(
            e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage"
            for e in obs["entities"]
        )
        crude_short = any(
            e.get("recipe") == "advanced-oil-processing"
            and e.get("status_name") == "fluid_ingredient_shortage"
            and (e.get("fluids") or {}).get("water", 0) >= 50
            and (e.get("fluids") or {}).get(OIL, 0) < 100
            for e in obs["entities"]
        )
        if not gas_short and not crude_short:
            return None
        state = ex.site.parallel_oil(ex.builder, obs, ex.catalog)
    if not state or state.get("complete") or not pet._identity(obs, state, ex.catalog):
        ex.next_parallel_oil = obs["tick"] + 3600
        return None
    bound = _bind(obs, state, OIL)
    if bound is None or not valid(ex.game, state, bound) or not _publish(root, obs, ex.catalog, state, NAME):
        return None
    plan = state["plan"]
    state["bindings"] = bound
    state["complete"] = len(bound) == len(plan["entities"])
    pet._atomic_json(path, state)
    if state["complete"]:
        return None
    trunk = [e for e in plan["entities"] if e["name"] != "pumpjack"]
    if any(pet._key(e) not in bound for e in trunk):
        plan = dict(plan, entities=trunk)
    action = ex.builder.ensure_plan(obs, plan)
    return action if action.get("type") else None
