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


def _bounds(boxes):
    bounds = {}
    for axis in ("x", "y"):
        bounds["min_" + axis] = math.floor(min(b["left_top"][axis] for b in boxes)) - 68 + 0.5
        bounds["max_" + axis] = math.ceil(max(b["right_bottom"][axis] for b in boxes)) + 68 - 0.5
    sizes = {k: int(bounds["max_" + k] - bounds["min_" + k] + 1) for k in ("x", "y")}
    if sizes["x"] * sizes["y"] <= pet.PIPE_SURVEY_MAX_CELLS:
        return bounds
    # Keep room to go around the ends of the district. Crop the shorter
    # dimension to the facing sides of the two networks plus equal margins.
    short, long = sorted(sizes, key=sizes.get)
    lo = math.floor(min(b["right_bottom"][short] for b in boxes))
    hi = math.ceil(max(b["left_top"][short] for b in boxes))
    width = pet.PIPE_SURVEY_MAX_CELLS // sizes[long]
    if width < max(0, hi - lo) + 6:
        return None
    left = (lo + hi - width) // 2
    bounds["min_" + short] = left + 0.5
    bounds["max_" + short] = left + width - 0.5
    return bounds


def _survey(game, obs, board, network):
    bounds = _bounds(network["boxes"])
    if bounds is None:
        return _fail("survey_budget")
    areas = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    zones = pet.mining_reservations(game, obs["world_id"])
    rows = dict(ok=True, bounds=bounds, hard=[], soft=[], taps=[], tunnels=[])
    for strip in pet._survey_strips(bounds):
        args = dict(
            bounds=strip, source={}, networks=network["networks"], reservations=areas, zones=zones, tunnel_pipes=True
        )
        part = game.query(pet.PIPE_SURVEY_LUA.replace("PAYLOAD", pet._payload(args)))
        if not part.get("ok"):
            return part
        for k in ("hard", "soft", "taps"):
            rows[k].extend(part[k])
        rows["tunnels"].extend(part.get("tunnels", []))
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


def _connect(rows, network, entities):
    """Try ordinary routes first. Only cross surveyed friendly pipes beneath their service margin."""
    direct = _route(rows, network, entities)
    if direct.get("ok") or not rows.get("tunnels"):
        return direct
    live = {xy(e): e.get("unit_number") for e in entities if e["name"] == "pipe"}
    tunnels = {
        xy(t): t["pipes"]
        for t in rows["tunnels"]
        if t["pipes"] and all(live.get(xy(q)) == q["unit"] for q in t["pipes"])
    }
    if not tunnels:
        return direct
    hard = [p for p in rows["hard"] if (p["x"], p["y"]) not in tunnels]
    soft = rows["soft"] + [dict(x=x, y=y) for x, y in tunnels]
    route = _route(dict(rows, hard=hard, soft=soft), network, entities)
    if not route.get("ok"):
        return direct
    buried = set()
    for pair in route["underground_pairs"]:
        buried.update(_step(tuple(pair["first"]), pair["direction"], i) for i in range(1, pair["span"]))
    used = {(p["x"], p["y"]) for p in route["full_path"]}.intersection(tunnels)
    if not used or not used <= buried:
        return direct
    refs = {q["unit"]: q for point in used for q in tunnels[point]}
    return dict(route, crossed_pipes=[refs[u] for u in sorted(refs)])


def _header_units(root, obs, catalog, board):
    units = set()
    for path in root.glob("fluid-distribution-*.json"):
        state = json.loads(path.read_text(encoding="utf-8"))
        if (
            not pet._identity(obs, state, catalog)
            or state.get("phase") != "verified"
            or state["original_source"]["item"] != "petroleum-gas"
            or board["blocks"].get("fluid_distribution_" + path.stem.split("-")[-1]) != state["plan"]
        ):
            continue
        protected = {xy(e) for e in [state["original_source"], *state["core"]["ports"]]}
        for node in state["nodes"]:
            if node["name"] == "pipe" and xy(node) not in protected:
                unit = state["bindings"].get(pet._key(node))
                if unit:
                    units.add(unit)
    return units


def connection_order(entities, taps):
    """Pump planning appends pumps after the route. Identify both ends by position."""
    if len(taps) != 2 or taps[0]["position"] == taps[1]["position"]:
        return None
    ends = []
    for tap in reversed(taps):
        matches = [e for e in entities if e["name"] == "pipe" and e["position"] == tap["position"]]
        if len(matches) != 1:
            return None
        ends.extend(matches)
    return [e for e in entities if e not in ends] + ends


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
    owners = [read("fluid-products"), read("chemical-production")]
    allowed = {}
    for owner, segment in zip(owners, network["networks"]):
        if owner and not pet._identity(obs, owner, catalog):
            return _fail("owner_changed")
        allowed[segment] = {
            u
            for entry in owner.get("products", {}).values()
            if entry.get("phase") == "verified"
            for k, u in entry["bindings"].items()
            if k.startswith("pipe:")
        }
    allowed[network["networks"][0]].update(_header_units(root, obs, catalog, board))
    if not all(allowed.values()):
        return _fail("no_verified_pipe_owner")
    rows = _survey(game, obs, board, network)
    if not rows.get("ok"):
        return rows
    rows["taps"] = [t for t in rows["taps"] if t["unit"] in allowed[t["id"]]]
    route = _connect(rows, network, obs["entities"])
    if not route.get("ok"):
        return route
    source, tail = network["boxes"]
    head = dict(extent=source, limit=network["limit"])
    core = dict(crude_pipes=[dict(position=p) for p in tail.values()])
    powered = pet.plan_pumps(game, builder, obs, route, core, head, [])
    if not powered.get("ok"):
        return powered
    # Connect the two live networks only after the trunk and pump power are in place.
    entities = connection_order(powered["pump_power"] + powered["entities"], route["taps"])
    if entities is None:
        return _fail("gas_link_invalid_taps")
    check = preflight(game, builder, obs, entities)
    if not check.get("ok"):
        return check
    return dict(
        ok=True,
        entities=entities,
        refs=refs,
        taps=route["taps"],
        crossed_pipes=route.get("crossed_pipes", []),
        pairs=route["underground_pairs"],
        span=network["span"],
        clear=check.get("clear_obstacles", []),
    )
