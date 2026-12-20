"""Paid open-rear walls around a surveyed support gun under repeated attacks."""

import json

from .defense_hardening import SERVICE_ACCESS_LUA, _box, wall_bastion
from .planning import overlap


def reinforcement(perimeter, obs, post):
    p = post["position"]
    x, y = p["x"], p["y"]
    reserved = perimeter._coverage_reservations(obs, [])
    bounds = [[x - 6, y - 6], [x + 6, y + 6]]
    nearby = [r for r in reserved if overlap(r, bounds)]
    query = perimeter.game.query(
        "local p=helpers.json_to_table("
        + json.dumps(json.dumps(p))
        + ");"
        + """
local best=nil
local distance=math.huge
for _,u in pairs(s.find_entities_filtered{position=p,radius=48,force="enemy",type={"unit","unit-spawner"}})do
 local dx,dy=u.position.x-p.x,u.position.y-p.y
 local d2=dx*dx+dy*dy
 if d2<distance then distance=d2;best=math.abs(dx)>math.abs(dy) and (dx>0 and 4 or 12) or (dy>0 and 8 or 0) end
end
return success{facing=best}
"""
    )
    facing = query.get("facing")
    if not query.get("ok") or facing is None:
        return {}
    plan = wall_bastion(p, facing)
    if any(overlap(_box(q), r) for r in nearby for q in plan["entities"][1:]):
        return {}
    payload = dict(bounds=bounds, reserved=nearby, hotspot=p, bastions=[plan], entities=plan["entities"])
    access = perimeter.game.query(
        "local x=helpers.json_to_table(" + json.dumps(json.dumps(payload)) + ");" + SERVICE_ACCESS_LUA
    )
    if not access.get("ok"):
        return {}
    held = obs["inventory"].get("stone-wall", 0)
    if held < 8 and obs["tick"] >= getattr(perimeter, "wall_supply_due", 0):
        supply = perimeter.bootstrap.ensure_item(obs, "stone-wall", 8)
        if supply and supply.get("type"):
            perimeter.wall_supply_due = obs["tick"] + 120
            return supply
    return dict(wall_facing=facing) if held else {}


def paid_walls(action):
    if action.get("name") != "gun-turret" or action.get("load_replacement") is not True:
        raise ValueError("support walls require an armed turret")
    walls = wall_bastion(action["position"], action["wall_facing"])["entities"][1:]
    return (
        "local walls=helpers.json_to_table("
        + json.dumps(json.dumps(walls))
        + ");"
        + """
local placed={}
for _,q in ipairs(walls)do
 local p=q.position
 local area={{p.x-.5,p.y-.5},{p.x+.5,p.y+.5}}
 if s.count_entities_filtered{area=area,type="resource"}==0 and
    s.can_place_entity{name="stone-wall",position=p,force=f} then
  local cost={name="stone-wall",quality="normal",count=1}
  if inv.remove(cost)~=1 then break end
  local wall=s.create_entity{name="stone-wall",position=p,force=f,raise_built=true,player=a.player}
  if wall then placed[#placed+1]=wall.unit_number else inv.insert(cost) end
 end
end
return success{status="succeeded",unit_number=e.unit_number,loaded_magazines=loaded,paid_walls=placed}
"""
    )
