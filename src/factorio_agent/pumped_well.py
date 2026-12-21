"""Supply a long basic crude line through a separate, pumped well branch."""

from collections import deque
from pathlib import Path

from . import petroleum as pet
from .crude_link import OIL
from .gas_link_build import _bind, _publish, _read
from .oil_gathering import oil_core, power_connection, merge_entities
from .parallel_oil import SURVEY
from .planning import preflight
from .transport import VECTORS, xy
from .board import entity

NAME = "pumped_well"
FILE = "pumped-well.json"

CHECK = """
local a=helpers.json_to_table(PAYLOAD)
local t=target(a.tap.pipe,"pipe")
if not t or t.unit_number~=a.tap.unit or t.force~=f or not t.has_fluid_segment(1) then return {ok=false} end
local id=t.get_fluid_segment_id(1)
local b=t.get_fluid_segment_extent_bounding_box(1)
local limit=prototypes.utility_constants.default_pipeline_extent
for _,k in ipairs({"x","y"}) do
 local x=a.nodes[#a.nodes].position[k]
 if math.max(b.right_bottom[k],x+1)-math.min(b.left_top[k],x-1)>limit then return {ok=false}end
end
for n in pairs(t.get_fluid_contents())do if n~="crude-oil" then return {ok=false} end end
local allowed={[t.unit_number]=true}
local function linked(e,peer)
 for _,p in pairs(e.get_fluid_box_neighbours(1)) do if p.entity==peer then return true end end
end
local prior=nil
for i,q in ipairs(a.nodes)do
 if q.unit then
  local e=target(q.position,q.name)
  if not e or e.force~=f or e.unit_number~=q.unit or e.direction~=q.direction then return {ok=false}end
  for name in pairs(e.get_fluid_contents())do if name~="crude-oil"then return {ok=false}end end
  if q.name~="pipe" and (not e.is_connected_to_electric_network() or e.energy<=0)then return {ok=false}end
  if a.complete then
   if prior and (not linked(e,prior) or not linked(prior,e))then return {ok=false}end
   if q.name=="pump" and (not linked(e,t) or not linked(t,e))then return {ok=false}end
   if q.name=="pipe" and (not e.has_fluid_segment(1) or e.get_fluid_segment_id(1)==id)then return {ok=false}end
   prior=e
  end
  allowed[e.unit_number]=true
 end
end
for _,q in ipairs(a.nodes)do
 local x,y=q.position.x,q.position.y
 if q.name=="pipe" then
  for _,e in pairs(s.find_entities_filtered{area={{x-1.1,y-1.1},{x+1.1,y+1.1}}})do
   if next(e.prototype.fluidbox_prototypes or {}) and not allowed[e.unit_number] then return {ok=false}end
  end
 end
end
return {ok=true}
"""


def valid(game, state, bound):
    nodes = [
        dict(e, unit=bound.get(pet._key(e)))
        for e in state["plan"]["entities"]
        if e["name"] in ("pumpjack", "pipe", "pump")
    ]
    args = dict(nodes=nodes, tap=state["taps"][0], complete=len(bound) == len(state["plan"]["entities"]))
    return game.query(CHECK.replace("PAYLOAD", pet._payload(args))).get("ok")


def _branch(start, end, facing):
    dx, dy = VECTORS[facing]
    distance = int((end[0] - start[0]) * dx + (end[1] - start[1]) * dy)
    if not 4 <= distance <= 24 or (start[0] + distance * dx, start[1] + distance * dy) != end:
        return None
    path = [(start[0] + i * dx, start[1] + i * dy) for i in range(distance + 1)]
    pumps, _, poles = pet.pump_entities(path, [distance - 2])
    return [entity("pipe", *p) for p in path[:-3]], pumps[0], poles[0]


def _routes(start, taps, blocked, areas, facing):
    """Search once from the well outlet. Reserve the last straight for the pump."""

    def free(p):
        x, y = p
        return p not in blocked and not any(a <= x < c and b <= y < d for (a, b), (c, d) in areas)

    if not free(start):
        return
    ends = {}
    for tap in taps:
        x, y = xy(tap)
        if abs(x - start[0]) + abs(y - start[1]) > 36:
            continue
        direct = _branch(start, (x, y), facing)
        if direct:
            dx, dy = VECTORS[facing]
            if all(free(xy(e)) for e in direct[0]) and free((x - dx, y - dy)) and free((x - 2 * dx, y - 2 * dy)):
                yield tap, *direct
                continue
        for direction, (dx, dy) in VECTORS.items():
            last = (x - 3 * dx, y - 3 * dy)
            if free((x - dx, y - dy)) and free((x - 2 * dx, y - 2 * dy)):
                ends.setdefault(last, []).append((tap, direction))
    if not ends:
        return
    seen = {start}
    queue = deque([[start]])
    while queue:
        path = queue.popleft()
        x, y = path[-1]
        for tap, direction in ends.get((x, y), []):
            dx, dy = VECTORS[direction]
            if (x + dx, y + dy) in path or (x + 2 * dx, y + 2 * dy) in path:
                continue
            full = path + [(x + dx, y + dy), (x + 2 * dx, y + 2 * dy), xy(tap)]
            pumps, _, poles = pet.pump_entities(full, [len(path)])
            yield tap, [entity("pipe", *p) for p in path], pumps[0], poles[0]
        if len(path) >= 34:
            continue
        for dx, dy in VECTORS.values():
            p = (x + dx, y + dy)
            if p not in seen and free(p):
                seen.add(p)
                queue.append(path + [p])


def _owner(root, obs, catalog):
    board = _read(root / "pcb-board.json")
    basic = _read(root / "basic-petroleum.json")
    if not all(pet._identity(obs, st, catalog) for st in (board, basic)) or basic.get("phase") != "verified":
        return None
    if board["blocks"].get("basic_petroleum") != dict(basic["plan"], defense_scope_id=basic["defense_scope_id"]):
        return None
    return board, basic


def prepare(game, builder, obs, catalog, root):
    owner = _owner(root, obs, catalog)
    if not owner:
        return None
    board, basic = owner
    if NAME in board["blocks"]:
        return None
    source = basic["source"]["position"]
    survey = game.query(SURVEY.replace("radius=14", "radius=32").replace("PAYLOAD", pet._payload([source])))
    blocked = set()
    areas = []
    for block in board["blocks"].values():
        blocked.update(builder._occupied_by_plan(block.get("entities", [])))
        if block.get("reserved_area"):
            areas.append(block["reserved_area"])
    areas.extend(q["area"] for q in board.get("shared_main_bus", {}).get("reservations", []) if q.get("area"))
    taps = [e for e in basic["route"]["entities"] if e["name"] == "pipe"]
    blocked.update(builder._occupied_by_plan([e for e in obs["entities"] if e.get("unit_number")]))
    attempts = checks = 0
    for well in sorted(survey.get("wells", []), key=lambda w: -w["amount"]):
        for direction in VECTORS:
            core = oil_core(catalog, well["position"], direction, pipe_count=1)
            start = xy(core["pipes"][0])
            if not _clear(builder, [core["pumpjack"]], blocked, areas):
                continue
            avoid = blocked | builder._occupied_by_plan([core["pumpjack"]])
            for tap, pipes, pump, choices in _routes(start, taps, avoid, areas, direction):
                specs = [core["pumpjack"], *pipes, pump]
                checks += 1
                if checks > 24:
                    return None
                if not preflight(game, builder, obs, specs).get("ok"):
                    continue
                x, y = xy(well)
                for pole in choices:
                    attempts += 1
                    if attempts > 8:
                        return None
                    power = power_connection(game, builder, obs, pole, specs)
                    if not power.get("ok"):
                        continue
                    for dx, dy in VECTORS.values():
                        tail = power_connection(game, builder, obs, dict(x=x + 2 * dx, y=y + 2 * dy), specs)
                        if not tail.get("ok"):
                            continue
                        es = merge_entities(power["entities"], tail["entities"], specs)
                        if not _clear(builder, es, blocked, areas):
                            continue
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
                            bindings={},
                            taps=[dict(pipe=tap["position"], unit=basic["bindings"][pet._key(tap)])],
                        )
                        if _bind(obs, state, OIL) == {} and valid(game, state, {}):
                            return state
    return None


def _clear(builder, specs, blocked, areas):
    cells = builder._occupied_by_plan(specs)
    return not cells & blocked and not any(a <= x < c and b <= y < d for x, y in cells for (a, b), (c, d) in areas)


def _registered(root, obs, catalog, state):
    if not pet._identity(obs, state, catalog):
        return False
    owner = _owner(root, obs, catalog)
    if not owner:
        return False
    _, basic = owner
    tap = state["taps"][0]
    return any(
        e["name"] == "pipe" and e["position"] == tap["pipe"] and basic["bindings"].get(pet._key(e)) == tap["unit"]
        for e in basic["route"]["entities"]
    )


def include_peer(game, root, obs, catalog, args):
    state = _read(root / FILE)
    if not state.get("complete") or not _registered(root, obs, catalog, state):
        return
    if _read(root / "pcb-board.json")["blocks"].get(NAME) != state["plan"]:
        return
    bound = _bind(obs, state, OIL)
    if not bound or bound != state["bindings"] or not valid(game, state, bound):
        return
    tap = state["taps"][0]
    pump = state["plan"]["entities"][-1]
    if pump["name"] != "pump":
        return
    for node in args["nodes"]:
        if node["name"] == "pipe" and node["unit_number"] == tap["unit"] and node["position"] == tap["pipe"]:
            peer = dict(pump, unit_number=bound[pet._key(pump)], fluidbox_index=1)
            args["well_pump"] = peer
            args["edges"] = [*args["edges"], dict(a=dict(node, fluidbox_index=1), b=peer)]
            return


def grow(ex, obs):
    if (
        not getattr(getattr(ex, "site", None), "pumped_well", None)
        or not obs.get("enabled_recipes", {}).get("pump")
        or obs.get("tick", 0) < getattr(ex, "next_pumped_well", 0)
    ):
        return None
    ex.next_pumped_well = obs["tick"] + 180
    root = Path(ex.game.cfg.runtime_dir)
    path = root / FILE
    state = _read(path)
    if not state:
        prior = _read(root / "parallel-oil.json")
        if not prior.get("complete") or not pet._identity(obs, prior, ex.catalog):
            return None
        if not any(
            e.get("recipe") == "basic-oil-processing" and (e.get("fluids") or {}).get(OIL, 0) < 100
            for e in obs["entities"]
        ):
            return None
        if not any(
            e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage"
            for e in obs["entities"]
        ):
            return None
        state = ex.site.pumped_well(ex.builder, obs, ex.catalog)
    if not state or state.get("complete"):
        ex.next_pumped_well = obs["tick"] + 3600
        return None
    if not _registered(root, obs, ex.catalog, state):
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
    for skip in (("pumpjack", "pump"), ("pump",), ()):
        stage = [e for e in plan["entities"] if e["name"] not in skip]
        if any(pet._key(e) not in bound for e in stage):
            action = ex.builder.ensure_plan(obs, dict(plan, entities=stage))
            if action.get("type"):
                ex.next_pumped_well = obs["tick"] + 60
                return action
            break
    return None
