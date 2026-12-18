"""Share a stranded second well with the basic refinery before advanced refining starts."""

from collections import deque
from pathlib import Path

from . import petroleum as pet
from .gas_link_build import _bind, _publish, _read
from .planning import preflight
from .transport import xy

NAME = "crude_link"
OIL = "crude-oil"
OWNERS = ("oil_gathering", "oil_gathering_advanced_crude")
CHECK = """
local a=helpers.json_to_table(PAYLOAD)
local allowed={};local ids={};local boxes={}
for i,t in ipairs(a.taps)do
 local e=s.find_entity("pipe",t.pipe)
 if not e or e.force~=f or e.unit_number~=t.unit or not e.has_fluid_segment(1)then return {ok=false}end
 for n in pairs(e.get_fluid_contents())do if n~="crude-oil"then return {ok=false}end end
 allowed[t.unit]=true
 ids[i]=e.get_fluid_segment_id(1)
 boxes[i]=e.get_fluid_segment_extent_bounding_box(1)
end
local limit=prototypes.utility_constants.default_pipeline_extent
for _,k in ipairs({"x","y"})do
 local lo=math.min(boxes[1].left_top[k],boxes[2].left_top[k])
 local hi=math.max(boxes[1].right_bottom[k],boxes[2].right_bottom[k])
 for _,q in ipairs(a.path)do lo=math.min(lo,q.position[k]-.5);hi=math.max(hi,q.position[k]+.5)end
 if hi-lo>limit then return {ok=false}end
end
for _,q in ipairs(a.path)do
 if q.unit then
  local e=s.find_entity("pipe",q.position)
  if not e or e.force~=f or e.unit_number~=q.unit then return {ok=false}end
  for n in pairs(e.get_fluid_contents())do if n~="crude-oil"then return {ok=false}end end
  allowed[q.unit]=true
 end
end
for _,q in ipairs(a.path)do
 local x,y=q.position.x,q.position.y
 for _,e in pairs(s.find_entities_filtered{area={{x-1.1,y-1.1},{x+1.1,y+1.1}},
  type={"pipe","pipe-to-ground","pump","storage-tank","assembling-machine","mining-drill","offshore-pump","boiler","generator","valve"}})do
  if not allowed[e.unit_number] and (e.name~="pipe" or math.abs(e.position.x-x)+math.abs(e.position.y-y)<=1)then return {ok=false}end
 end
end
return {ok=true,joined=ids[1]==ids[2]}
"""


def _valid(game, state, bound):
    path = [dict(position=e["position"], unit=bound.get(pet._key(e))) for e in state["plan"]["entities"]]
    check = game.query(CHECK.replace("PAYLOAD", pet._payload(dict(taps=state["taps"], path=path))))
    return check.get("ok") and check.get("joined") == (len(bound) == len(path))


def _route(start, end, blocked, areas=()):
    if not 3 <= abs(start[0] - end[0]) + abs(start[1] - end[1]) <= 40:
        return []
    queue = deque([(start, [])])
    seen = {start}
    while queue:
        p, path = queue.popleft()
        for dx, dy in pet.VECTORS.values():
            q = (p[0] + dx, p[1] + dy)
            if q == end:
                return path
            if q in seen or q in blocked or len(path) >= 48:
                continue
            if any(a <= q[0] < c and b <= q[1] < d for (a, b), (c, d) in areas):
                continue
            if any(not min(a, b) - 4 <= v <= max(a, b) + 4 for a, b, v in zip(start, end, q)):
                continue
            seen.add(q)
            queue.append((q, path + [q]))
    return []


def prepare(game, builder, obs, catalog, root):
    board = _read(root / "pcb-board.json")
    if not pet._identity(obs, board, catalog) or NAME in board["blocks"] or "advanced_petroleum" in board["blocks"]:
        return None
    taps = []
    for name, file in zip(OWNERS, ("oil-gathering.json", "oil-gathering-advanced-crude.json")):
        owner = _read(root / file)
        if not pet._identity(obs, owner, catalog) or owner.get("phase") != "verified":
            return None
        ports = owner["plan"]["ports"]
        if len(ports) != 1 or ports[0].get("item") != OIL or board["blocks"].get(name, {}).get("ports") != ports:
            return None
        port = ports[0]
        unit = owner["bindings"].get(pet._key(port))
        well = owner["bindings"].get(pet._key(owner["core"]["pumpjack"]))
        machine = next((e for e in obs["entities"] if e.get("unit_number") == well and e["name"] == "pumpjack"), None)
        if not unit or not well or not machine or not machine.get("electric_network_connected"):
            return None
        if taps and machine.get("status_name") != "waiting_for_space_in_destination":
            return None
        taps.append(dict(pipe=port["position"], unit=unit))
    blocked = set()
    for b in board["blocks"].values():
        blocked.update(builder._occupied_by_plan(b.get("entities", [])))
    for e in obs["entities"]:
        if e.get("unit_number") in {t["unit"] for t in taps}:
            continue
        p = xy(e)
        blocked.add(p)
        if e["name"] in ("pipe", "pipe-to-ground", "pumpjack", "pump", "storage-tank"):
            blocked.update((p[0] + dx, p[1] + dy) for dx, dy in pet.VECTORS.values())
    areas = [b["reserved_area"] for n, b in board["blocks"].items() if n not in OWNERS and b.get("reserved_area")]
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    start, end = [(t["pipe"]["x"], t["pipe"]["y"]) for t in taps]
    points = _route(start, end, blocked, areas)
    if not points:
        return None
    entities = [
        dict(name="pipe", position=dict(x=x, y=y), direction=0) for x, y in points[1:-1] + [points[0], points[-1]]
    ]
    check = preflight(game, builder, obs, entities)
    if not check.get("ok"):
        return None
    plan = pet._plan(
        entities,
        [],
        clearance_world_id=obs["world_id"],
        clear_obstacles=check.get("clear_obstacles", []),
        layout_policy=NAME,
    )
    return dict(world_id=obs["world_id"], catalog_fingerprint=catalog.fingerprint, plan=plan, taps=taps, bindings={})


def build(ex, obs):
    if (
        not obs.get("research")
        or not getattr(getattr(ex, "site", None), "crude_link", None)
        or obs.get("tick", 0) < getattr(ex, "next_crude_link", 0)
    ):
        return None
    ex.next_crude_link = obs["tick"] + 300
    root = Path(ex.game.cfg.runtime_dir)
    path = root / "crude-link.json"
    state = _read(path)
    if not state:
        if not any(
            e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage"
            for e in obs["entities"]
        ):
            return None
        state = ex.site.crude_link(ex.builder, obs, ex.catalog)
    if not state or state.get("complete") or not pet._identity(obs, state, ex.catalog):
        ex.next_crude_link = obs["tick"] + 1800
        return None
    bound = _bind(obs, state, OIL)
    if bound is None or not _valid(ex.game, state, bound):
        return None
    if "advanced_petroleum" in _read(root / "pcb-board.json").get("blocks", {}):
        return None
    if not _publish(root, obs, ex.catalog, state, NAME):
        return None
    state["bindings"] = bound
    plan = state["plan"]
    state["complete"] = len(bound) == len(plan["entities"])
    pet._atomic_json(path, state)
    if state["complete"]:
        return None
    trunk = plan["entities"][:-2]
    if not all(pet._key(e) in bound for e in trunk):
        plan = dict(plan, entities=trunk)
    action = ex.builder.ensure_plan(obs, plan)
    return action if action.get("type") else None
