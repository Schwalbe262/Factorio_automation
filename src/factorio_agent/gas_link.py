"""Read-only siting for sharing gas between independently supplied refinery blocks."""

import heapq
import json
import math

from . import petroleum as pet
from .planning import preflight
from .transport import xy

NETWORKS = """
local a=helpers.json_to_table(PAYLOAD);local ids={};local boxes={};local span=nil
for i,v in ipairs(a)do
 local e=s.find_entity(v.name,v.position)
 if not e or e.force~=f or not v.unit or e.unit_number~=v.unit or not e.has_fluid_segment(1)then
  return {ok=false,reason="gas_link_binding_changed"}end
 for name in pairs(e.get_fluid_contents())do if name~="petroleum-gas"then return {ok=false,reason="gas_link_wrong_fluid"}end end
 ids[i]=e.get_fluid_segment_id(1);boxes[i]=e.get_fluid_segment_extent_bounding_box(1)
end
if #a==2 and ids[1]==ids[2]then return {ok=false,reason="gas_link_already_shared"}end
for _,b in pairs(prototypes.entity["pipe-to-ground"].fluidbox_prototypes)do
 for _,c in pairs(b.pipe_connections)do if c.connection_type=="underground"then span=c.max_underground_distance end end end
return {ok=true,networks=ids,boxes=boxes,span=span,limit=prototypes.utility_constants.default_pipeline_extent}
"""


def _fail(reason):
    return dict(ok=False, reason="gas_link_" + reason)


def _survey(game, obs, board, network):
    boxes = network["boxes"]
    bounds = {}
    for axis in ("x", "y"):
        bounds["min_" + axis] = math.floor(min(b["left_top"][axis] for b in boxes)) - 68 + 0.5
        bounds["max_" + axis] = math.ceil(max(b["right_bottom"][axis] for b in boxes)) + 68 - 0.5
    if math.prod(bounds["max_" + k] - bounds["min_" + k] + 1 for k in ("x", "y")) > pet.PIPE_SURVEY_MAX_CELLS:
        return _fail("survey_budget")
    areas = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    zones = pet.mining_reservations(game, obs["world_id"])
    rows = dict(ok=True, bounds=bounds, hard=[], soft=[], taps=[])
    for strip in pet._survey_strips(bounds):
        args = dict(bounds=strip, source={}, networks=network["networks"], reservations=areas, zones=zones)
        part = game.query(pet.PIPE_SURVEY_LUA.replace("PAYLOAD", pet._payload(args)))
        if not part.get("ok"):
            return part
        for k in ("hard", "soft", "taps"):
            rows[k].extend(part[k])
    return rows


def _step(p, d, n=1):
    dx, dy = pet.VECTORS[d]
    return p[0] + n * dx, p[1] + n * dy


def _advance(p, d, hard, soft, banned, span):
    # One clear tile on both sides of a buried crossing, no bends at mouths.
    first = _step(p, d)
    if first in hard or first in soft:
        return 0
    if _step(p, d, 2) not in soft:
        return 1
    if first in banned:
        return 0
    for j in range(3, span + 2):
        end = _step(p, d, j)
        if end in hard:
            return 0
        if end in soft:
            continue
        after = _step(p, d, j + 1)
        if end in banned or after in hard or after in soft:
            return 0
        return j + 1
    return 0


def _route(rows, network, entities):
    span = network["span"]
    hard, soft = ({(p["x"], p["y"]) for p in rows[k]} for k in ("hard", "soft"))
    banned = {
        _step(xy(e), d, i)
        for e in entities
        if e["name"] == "pipe-to-ground"
        for d in pet.VECTORS
        for i in range(1, span + 1)
    }
    ends = [{}, {}]
    for tap in rows["taps"]:
        x, y = xy(tap)
        p = (2 * x - tap["pipe"]["x"], 2 * y - tap["pipe"]["y"])
        if p not in hard and p not in soft:
            ends[network["networks"].index(tap["id"])][p] = tap
    starts, goals = ends
    b = rows["bounds"]

    def inside(p):
        return b["min_x"] <= p[0] <= b["max_x"] and b["min_y"] <= p[1] <= b["max_y"]

    queue = [(0, p, -1) for p in starts if inside(p)]
    heapq.heapify(queue)
    cost = {p: 0 for p in starts}
    back = {}
    while queue and goals:
        c, p, d = heapq.heappop(queue)
        if c != cost[p]:
            continue
        if p in goals:
            break
        for k in pet.VECTORS:
            n = _advance(p, k, hard, soft, banned, span)
            if not n:
                continue
            q = _step(p, k, n)
            v = c + n + 6 * (d != -1 and d != k)
            if inside(q) and v < cost.get(q, math.inf):
                back[q] = (p, k, n)
                cost[q] = v
                heapq.heappush(queue, (v, q, k))
    else:
        return _fail("no_corridor")
    target = goals[p]
    path = [xy(target)]
    while p in back:
        p, k, n = back[p]
        path.extend(_step(p, k, i) for i in range(n, 0, -1))
    path.extend([p, xy(starts[p])])
    path.reverse()
    directions = {v: k for k, v in pet.VECTORS.items()}
    segments = [pet.entity("pipe", *a, directions[(b[0] - a[0], b[1] - a[1])]) for a, b in zip(path, path[1:])]
    segments.append(pet.entity("pipe", *path[-1], segments[-1]["direction"]))
    route = pet.compile_pipe_crossings(dict(ok=True, segments=segments, metrics=dict(distance=len(path))), soft, span)
    return dict(route, taps=[starts[p], target])


def prepare(game, builder, obs, catalog, root):
    def read(name):
        path = root / (name + ".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    a, b, board = map(read, ("advanced-petroleum", "basic-petroleum", "pcb-board"))
    if not all(pet._identity(obs, s, catalog) for s in (a, b, board)) or any(
        s.get("phase") != "verified" for s in (a, b)
    ):
        return _fail("refineries_unverified")
    specs = [a["core"]["tanks"]["petroleum-gas"], b["core"]["gas_pipes"][0]]
    refs = [dict(e, unit=s["bindings"].get(pet._key(e))) for s, e in zip((a, b), specs)]
    network = game.query(NETWORKS.replace("PAYLOAD", pet._payload(refs)))
    if not network.get("ok") or not network.get("span"):
        return _fail(network.get("reason", "span_missing"))
    rows = _survey(game, obs, board, network)
    if not rows.get("ok"):
        return rows
    owners = [read("fluid-products"), read("chemical-production")]
    allowed = {}
    for owner, segment in zip(owners, network["networks"]):
        if not pet._identity(obs, owner, catalog):
            return _fail("owner_changed")
        allowed[segment] = {
            u
            for entry in owner["products"].values()
            if entry.get("phase") == "verified"
            for k, u in entry["bindings"].items()
            if k.startswith("pipe:")
        }
    rows["taps"] = [t for t in rows["taps"] if t["unit"] in allowed[t["id"]]]
    route = _route(rows, network, obs["entities"])
    if not route.get("ok"):
        return route
    source, tail = network["boxes"]
    head = dict(extent=source, limit=network["limit"])
    core = dict(crude_pipes=[dict(position=p) for p in tail.values()])
    powered = pet.plan_pumps(game, builder, obs, route, core, head, [])
    if not powered.get("ok"):
        return powered
    # Connect the two live networks only after the trunk and pump power are in place.
    trunk = powered["entities"]
    entities = powered["pump_power"] + trunk[1:-1] + [trunk[-1], trunk[0]]
    check = preflight(game, builder, obs, entities)
    if not check.get("ok"):
        return check
    return dict(
        ok=True,
        entities=entities,
        refs=refs,
        taps=route["taps"],
        pairs=route["underground_pairs"],
        span=network["span"],
        clear=check.get("clear_obstacles", []),
    )
