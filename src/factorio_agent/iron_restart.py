"""Bridge a depleted iron district with recovered burner drills on its live collector."""

import json

from .planning import preflight
from .site.worldmap import UnsurveyedError
from .transport import xy

ORE = "iron-ore"
BURNER = "burner-mining-drill"
EMPTY = {"no_minable_resources", "no_mineable_resources"}

_SURVEY = """
local a=helpers.json_to_table(PAYLOAD)
local proto=prototypes.entity["burner-mining-drill"]
local v=proto.vector_to_place_result
if d.world_id~=a.world or not v or proto.mining_drill_radius>1 then return failure("iron_relay_changed")end
local candidates={}
for i,q in ipairs(a.sites) do
 local b=s.find_entity("transport-belt",q.belt)
 local dx,dy=v[1],v[2]
 if q.direction==8 then dx,dy=-dx,-dy end
 local x,y=q.position.x,q.position.y
 if b and b.force==f and b.unit_number==q.unit and b.direction==q.facing and
    math.floor(x+dx)==math.floor(q.belt.x) and math.floor(y+dy)==math.floor(q.belt.y) then
  local clean=true
  for lane=1,2 do for _,st in pairs(b.get_transport_line(lane).get_contents())do
   if st.name~="iron-ore"then clean=false end
  end end
  local n=0
  for _,ore in pairs(s.find_entities_filtered{area={{x-.99,y-.99},{x+.99,y+.99}},type="resource"})do
   if ore.name~="iron-ore"then clean=false end
   n=n+ore.amount
  end
  local e=s.find_entity("burner-mining-drill",q.position)
  if clean and n>0 then
   if e and e.force==f and e.direction==q.direction and e.unit_number==q.drill and e.drop_position and
    math.floor(e.drop_position.x)==math.floor(q.belt.x) and math.floor(e.drop_position.y)==math.floor(q.belt.y) then
    candidates[#candidates+1]={index=i,amount=n,live=true}
   elseif not e and s.can_place_entity{name="burner-mining-drill",position=q.position,direction=q.direction,force=f} then
    candidates[#candidates+1]={index=i,amount=n}
   end
  end
 end
end
return success{sites=candidates}
"""


def _sites(world, area, belts, live):
    (left, top), (right, bottom) = area
    for belt in belts:
        x, y = xy(belt)
        for sign in (-1, 1):
            # North/south drill outlets are offset to opposite sides of their centre.
            px, py = x + sign * 0.5, y + sign * 1.5
            if not (left + 1 <= px <= right - 1 and top + 1 <= py <= bottom - 1):
                continue
            try:
                resources = [world.resource_at(int(px) + i, int(py) + j) for i in (-1, 0) for j in (-1, 0)]
            except UnsurveyedError:
                continue
            if not any(r and r[0] == ORE for r in resources):
                continue
            yield dict(
                position=dict(x=px, y=py),
                direction=0 if sign == 1 else 8,
                unit=belt["unit_number"],
                belt=belt["position"],
                facing=belt["direction"],
                drill=live.get((BURNER, (px, py)), {}).get("unit_number"),
            )


def _surplus(obs, blocks, live):
    """Leave at least twelve full tiles worth of plates on a belt-fed row."""
    from .construction_supply import MAX_SOURCES, PLATE_BATCH

    item = "iron-plate"
    for name, block in blocks.items():
        if not name.startswith("production_row_") or not name.endswith("__belt"):
            continue
        if not any(p.get("direction") == "input" and p.get("item") == item for p in block.get("ports", ())):
            continue
        stock = {}
        for spec in block["entities"]:
            if spec["name"] != "transport-belt":
                continue
            e = live.get((spec["name"], xy(spec)))
            if not e or e.get("direction") != spec["direction"]:
                continue
            contents = e.get("belt_inventory") or {}
            count = contents.get(item)
            if len(contents) == 1 and type(count) is int and 0 < count <= 8:
                stock[e["unit_number"]] = (
                    count,
                    dict(kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]),
                )
        ranked = sorted(stock.values(), key=lambda pair: -pair[0])
        # A single lane may never fill both sides. Reserve 96 plates even
        # when the row needs 24 half-full tiles to hold that much.
        reserve = start = 0
        for count, _ in ranked:
            start += 1
            reserve += count
            if reserve >= 12 * 8:
                break
        offered = []
        total = 0
        for count, source in ranked[start : start + MAX_SOURCES]:
            offered.append(source)
            total += count
            if total >= 64:
                break
        if total >= 64:
            return dict(
                type="take_many",
                world_id=obs["world_id"],
                item=item,
                count=PLATE_BATCH,
                sources=offered,
                reason="reopen exhausted iron mine from backed-up row",
            )
    return None


def recover_for_job(ex, obs, capability, parameters):
    if capability == "mining_outpost" and (parameters or {}).get("resource") == ORE:
        return recover(ex, obs)
    return None


def recover(ex, obs):
    state = getattr(getattr(ex, "outposts", None), "state", None)
    if (
        not isinstance(state, dict)
        or state.get("world_id") != obs.get("world_id")
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    if obs["inventory"].get("iron-plate", 0) >= 100 or obs["tick"] < getattr(ex, "next_iron_relay", 0):
        return None
    banks = [b for b in state.get("banks", []) if b.get("plan", {}).get("resource") == ORE]
    ready = [b for b in banks if b.get("ready")]
    if not ready or len(ready) == len(banks):
        return None
    ex.next_iron_relay = obs["tick"] + 120
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    board = ex.production_rows._board(obs) or {}
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    sites = []
    for bank in ready:
        specs = bank["plan"]["entities"]
        if not any(
            b.get("entities") == specs and b.get("reserved_area") == bank["reserved_area"]
            for b in board["blocks"].values()
        ):
            return None
        drills = [live.get((e["name"], xy(e))) for e in specs if e["name"] == "electric-mining-drill"]
        if not drills or any(not e or e.get("status_name") not in EMPTY for e in drills):
            return None
        belts = []
        for e in specs:
            if e["name"] not in ("transport-belt", "underground-belt"):
                continue
            actual = live.get((e["name"], xy(e)))
            if not actual or actual.get("direction") != e["direction"]:
                return None
            if e["name"] == "transport-belt":
                belts.append(actual)
        sites.extend(_sites(ex.production_rows.site.world(obs["world_id"]), bank["reserved_area"], belts, live))
    if not sites:
        return None
    payload = json.dumps(json.dumps(dict(world=obs["world_id"], sites=sites)))
    check = ex.game.query(_SURVEY.replace("PAYLOAD", payload))
    if not check.get("ok"):
        return None
    choices = sorted(check.get("sites") or [], key=lambda q: -q["amount"])
    active = 0
    for row in choices:
        if not row.get("live"):
            continue
        active += 1
        p = sites[row["index"] - 1]["position"]
        machine = live[BURNER, (p["x"], p["y"])]
        coal = obs["inventory"].get("coal", 0)
        if machine.get("status_name") == "no_fuel" and coal < 10:
            take = ex.bootstrap.ensure_item(obs, "coal", 50)
            if take and take.get("type") in ("take", "take_many"):
                return take
        if machine.get("status_name") == "no_fuel" and coal >= 10:
            return dict(
                type="insert",
                name=BURNER,
                position=p,
                item="coal",
                count=min(coal, 50),
                inventory="fuel",
                unit_number=machine["unit_number"],
                world_id=obs["world_id"],
                reason="fuel depleted district relief drill",
            )
    if active and obs["inventory"].get("iron-plate", 0) < 50:
        if action := _surplus(obs, board["blocks"], live):
            return action
    if active >= 4 or not obs["inventory"].get(BURNER):
        return None
    for row in choices:
        if row.get("live"):
            continue
        q = sites[row["index"] - 1]
        p = q["position"]
        x, y = p["x"], p["y"]
        spec = dict(
            name=BURNER,
            position=p,
            direction=q["direction"],
            mining_resource=ORE,
            mining_footprint=[[x - 1, y - 1], [x + 1, y + 1]],
        )
        clear = preflight(ex.game, ex.builder, obs, [spec])
        if clear.get("ok") and not clear.get("clear_obstacles"):
            return dict(type="build", **spec, reason="feed existing iron collector from remaining edge ore")
    return None
