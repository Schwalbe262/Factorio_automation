"""Add a rich neighbouring well to a gas-limited, defended crude header."""

from pathlib import Path

from . import petroleum as pet
from .board import entity
from .crude_link import OIL, _route
from .gas_link_build import _read, _bind, _publish, _isolated
from .oil_gathering import oil_core, power_connection, merge_entities
from .planning import preflight
from .transport import VECTORS, xy

NAME = "parallel_oil"
FUEL = "fuel_oil"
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
local span=0
for _,b in pairs(prototypes.entity["pipe-to-ground"].fluidbox_prototypes)do
 for _,c in pairs(b.pipe_connections)do if c.connection_type=="underground"then span=c.max_underground_distance end end end
return {ok=true,wells=v,span=span}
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
  if q.name=="pumpjack" and (e.direction~=q.direction or (not a.repower and not e.is_connected_to_electric_network()))then return {ok=false}end
  if q.name=="pipe-to-ground" and e.direction~=q.direction then return {ok=false}end
  if a.complete and q.name~="pumpjack" and (not e.has_fluid_segment(1) or e.get_fluid_segment_id(1)~=id)then return {ok=false}end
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
 if q.name=="pipe" or q.name=="pipe-to-ground" then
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


def valid(game, state, bound, *, repower=False):
    specs = state["plan"]["entities"]
    nodes = [dict(e, unit=bound.get(pet._key(e))) for e in specs if e["name"] in ("pipe", "pipe-to-ground", "pumpjack")]
    args = dict(nodes=nodes, tap=state["taps"][0], complete=len(specs) == len(bound))
    if repower and not args["complete"]:
        args["repower"] = True
    return game.query(VERIFY.replace("PAYLOAD", pet._payload(args))).get("ok")


def _crossings(start, end, blocked, areas, span):
    """Approach a header from either side with one straight underground pair."""
    for d, (dx, dy) in VECTORS.items():
        length = int((end[0] - start[0]) * dx + (end[1] - start[1]) * dy)
        if not 4 <= length <= span + 2:
            continue
        for sign in (-1, 1):
            last = (end[0] + sign * dy, end[1] - sign * dx)
            corner = (last[0] - length * dx, last[1] - length * dy)
            width = int(abs(corner[0] - start[0]) + abs(corner[1] - start[1]))
            if width > 12:
                continue
            run = [(corner[0] + i * dx, corner[1] + i * dy) for i in range(length + 1)]
            # Bury the middle of the straight run. Both turns stay on the surface.
            route = pet.compile_pipe_crossings(
                dict(ok=True, segments=[entity("pipe", *p, d) for p in run], metrics=dict(distance=length)),
                set(run[2:-2]),
                span,
            )
            if not route.get("ok"):
                continue
            lead = [
                entity(
                    "pipe", start[0] + i * (corner[0] - start[0]) / width, start[1] + i * (corner[1] - start[1]) / width
                )
                for i in range(width)
            ]
            pipes = lead + route["entities"]
            if any(
                xy(q) in blocked or any(a <= xy(q)[0] < c and b <= xy(q)[1] < h for (a, b), (c, h) in areas)
                for q in pipes
            ):
                continue
            yield pipes, route["underground_pairs"]


def prepare(game, builder, obs, catalog, root, *, fuel=False):
    block_name = FUEL if fuel else NAME
    board = _read(root / "pcb-board.json")
    if not pet._identity(obs, board, catalog) or block_name in board["blocks"]:
        return None
    owners = ["oil-gathering"]
    link = _read(root / "crude-link.json")
    shared = pet._identity(obs, link, catalog) and link.get("complete")
    refinery = _read(root / "advanced-petroleum.json")
    dedicated = None
    if pet._identity(obs, refinery, catalog) and refinery.get("phase") == "verified":
        dedicated = refinery.get("sources", {}).get("crude-oil", {}).get("unit_number")
    if fuel:
        if not dedicated:
            return None
        owners = ["oil-gathering-advanced-crude"]
    elif shared or dedicated:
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
            and (fuel or not shared)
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
                taps.append(dict(pipe=p["position"], unit=u, pump=anchor, owner=name.replace("-", "_")))
    if not taps:
        return None
    survey_lua = SURVEY.replace("radius=14", "radius=24") if fuel else SURVEY
    survey = game.query(survey_lua.replace("PAYLOAD", pet._payload([t["pipe"] for t in taps[::3]])))
    wells = survey.get("wells", [])
    span = survey.get("span", 0) if obs.get("enabled_recipes", {}).get("pipe-to-ground") else 0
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

    routes = []
    crossings = []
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
                owner = board["blocks"].get(tap["owner"], {})
                if span and any(q["name"] == "pipe" and xy(q) == end for q in owner.get("entities", [])):
                    # Enter the existing well's own clearance to tee into its published header.
                    owner_area = owner.get("reserved_area")
                    other_areas = [area for area in areas if area is not owner_area]
                    for pipes, pairs in _crossings(start, end, blocked | cells, other_areas, span):
                        crossings.append((well, pump, tap, pipes, pairs))
                if not points:
                    continue
                pipes = [entity("pipe", x, y) for x, y in [start] + points]
                routes.append((well, pump, tap, pipes, []))
    for well, pump, tap, pipes, pairs in routes + crossings:
        for dx, dy in VECTORS.values():
            x, y = xy(well)
            point = (x + 2 * dx, y + 2 * dy)
            if point in blocked or reserved(point) or point in {xy(p) for p in pipes}:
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
                layout_policy=block_name,
                underground_pairs=pairs,
            )
            state = dict(
                world_id=obs["world_id"],
                catalog_fingerprint=catalog.fingerprint,
                plan=plan,
                taps=[tap],
                bindings={},
                span=span,
            )
            if _isolated(obs, state) and valid(game, state, {}):
                return state
            break
    return None


def working_extension(ex, obs, *, fuel=False):
    """Only accelerate a complete, still connected well on the published oil branch."""
    rows = getattr(ex, "production_rows", None)
    if not rows or not isinstance(getattr(rows, "root", None), Path):
        return None
    state = _read(rows.root / ("fuel-oil.json" if fuel else "parallel-oil.json"))
    if not state.get("complete") or not pet._identity(obs, state, ex.catalog):
        return None
    if fuel and (len(state["taps"]) != 1 or state["taps"][0].get("owner") != "oil_gathering_advanced_crude"):
        return None
    plan = state["plan"]
    well = next((q for q in plan["entities"] if q["name"] == "pumpjack"), None)
    if not well:
        return None
    unit = state["bindings"].get(pet._key(well))
    machine = next((e for e in obs["entities"] if e.get("unit_number") == unit and e.get("name") == "pumpjack"), None)
    if not unit or not machine or machine.get("status_name") != "working" or machine.get("free_speed_slots", 0) <= 0:
        return None
    if (rows._board(obs) or {}).get("blocks", {}).get(FUEL if fuel else NAME) != plan:
        return None
    bound = _bind(obs, state, OIL)
    if not bound or len(bound) != len(plan["entities"]) or bound != state["bindings"]:
        return None
    if plan.get("underground_pairs") and not _isolated(obs, state):
        return None
    return machine if valid(ex.game, state, bound) else None


def _restore_branch(ex, obs, path, state):
    """Restore the published surface branch, with power and pipes before the well."""
    from .plant_recovery import paid_builds

    if not pet._identity(obs, state, ex.catalog) or len(state.get("taps", ())) != 1:
        return None
    specs = {pet._key(q): q for q in state["plan"]["entities"]}
    original = state["bindings"]
    if specs.keys() != original.keys():
        return None
    live = {pet._key(e): e for e in obs["entities"] if e.get("unit_number")}
    changes = {k for k, u in original.items() if live.get(k, {}).get("unit_number") != u}
    tap = dict(state["taps"][0])
    if not changes or tap.get("owner") != "oil_gathering":
        return None
    for k in changes:
        q = specs[k]
        if q["name"] == "pumpjack":
            if q.get("mining_resource") != OIL or not q.get("mining_footprint"):
                return None
        elif q["name"] not in ("pipe", "small-electric-pole"):
            return None
    board = ex.production_rows._board(obs) or {}
    if board.get("blocks", {}).get(NAME) != state["plan"]:
        return None
    owner = _read(path.parent / "oil-gathering.json")
    if not pet._identity(obs, owner, ex.catalog) or owner.get("phase") != "verified":
        return None
    key = pet._key(dict(name="pipe", position=tap["pipe"]))
    if not any(pet._key(e) == key for e in board["blocks"].get("oil_gathering", {}).get("entities", [])):
        return None
    for record in owner.get("plant_repair_history", []):
        if (
            record.get("key") == key
            and record.get("old_unit") == tap["unit"]
            and record.get("intent")
            and record.get("result")
            and record["tick"] <= obs["tick"]
        ):
            tap["unit"] = record["unit_number"]
    if owner["bindings"].get(key) != tap["unit"]:
        return None
    # A lost primary well must not prevent the secondary well feeding the
    # original outlet. Keep the original pump witness for its own proof.
    check_tap = dict(tap)
    if tap.get("pump") and pet._key(dict(name="pumpjack", position=tap["pump"]["position"])) not in live:
        check_tap.pop("pump")
    repower = any(specs[k]["name"] == "small-electric-pole" and k not in live for k in changes)
    check_state = dict(state, bindings={}, taps=[check_tap])
    bound = _bind(obs, check_state, OIL)
    if (
        bound is None
        or (state["plan"].get("underground_pairs") and not _isolated(obs, state))
        or not valid(ex.game, check_state, bound, repower=repower)
    ):
        return None
    replaced = {bound[k]: specs[k] for k in changes if k in bound}
    if replaced:
        paid = paid_builds(path.parent, obs["world_id"], obs["tick"], replaced)
        if paid.keys() != replaced.keys():
            return None
        for unit, spec in replaced.items():
            k = pet._key(spec)
            state.setdefault("plant_repair_history", []).append(
                dict(key=k, old_unit=original[k], unit_number=unit, **paid[unit])
            )
            original[k] = unit
        state["taps"] = [tap]
        pet._atomic_json(path, state)
    missing = [q for k, q in specs.items() if k not in bound]
    if not missing:
        return None
    check = preflight(ex.game, ex.builder, obs, missing)
    if not check.get("ok") or check.get("clear_obstacles"):
        return None
    trunk = [q for q in missing if q["name"] != "pumpjack"]
    action = ex.builder.ensure_plan(obs, dict(ok=True, entities=trunk or missing))
    return action if action.get("type") else None


def grow(ex, obs):
    if not getattr(getattr(ex, "site", None), "parallel_oil", None) or obs.get("tick", 0) < getattr(
        ex, "next_parallel_oil", 0
    ):
        return None
    ex.next_parallel_oil = obs["tick"] + 300
    root = Path(ex.game.cfg.runtime_dir)
    path = root / "parallel-oil.json"
    state = _read(path)
    if state.get("complete"):
        return _restore_branch(ex, obs, path, state)
    # The next technology may itself be waiting for this well's blue packs.
    if not obs.get("research"):
        return None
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
    return _build(ex, obs, root, path, state, NAME)


def grow_fuel(ex, obs, *, shortage):
    """Keep the fuel branch separate from the early plastic supply."""
    if not getattr(getattr(ex, "site", None), "parallel_oil", None):
        return None
    if obs.get("tick", 0) < getattr(ex, "next_fuel_oil", 0):
        return None
    root = Path(ex.game.cfg.runtime_dir)
    path = root / "fuel-oil.json"
    state = _read(path)
    if not state:
        if not shortage or not obs.get("enabled_recipes", {}).get("pumpjack"):
            return None
        ex.next_fuel_oil = obs["tick"] + 3600
        state = ex.site.parallel_oil(ex.builder, obs, ex.catalog, fuel=True)
    if not state or state.get("complete") or not pet._identity(obs, state, ex.catalog):
        return None
    if len(state["taps"]) != 1 or state["taps"][0].get("owner") != "oil_gathering_advanced_crude":
        return None
    ex.next_fuel_oil = obs["tick"] + 60
    return _build(ex, obs, root, path, state, FUEL)


def _build(ex, obs, root, path, state, block_name):
    bound = _bind(obs, state, OIL)
    if (
        bound is None
        or (state["plan"].get("underground_pairs") and not _isolated(obs, state))
        or not valid(ex.game, state, bound)
        or not _publish(root, obs, ex.catalog, state, block_name)
    ):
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
