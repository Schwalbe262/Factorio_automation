"""Finish a paid second steam engine when a single shoreline tile clips its footprint."""

import json

SURVEY = r"""
local function inspect()
 if x.actor~=a.unit_number or not f.recipes.landfill or not f.recipes.landfill.enabled then return nil end
 local p=x.position
 local first=s.find_entity("steam-engine",x.first)
 if not first or first.unit_number~=x.unit or first.force~=f or first.direction~=x.direction then return nil end
 local dx,dy=0,0
 if x.direction==0 then dy=-1 elseif x.direction==4 then dx=1
 elseif x.direction==8 then dy=1 elseif x.direction==12 then dx=-1 else return nil end
 if p.x~=first.position.x+5*dx or p.y~=first.position.y+5*dy then return nil end
 local w,h=1.4+math.abs(dx),1.4+math.abs(dy)
 local area={{p.x-w,p.y-h},{p.x+w,p.y+h}}
 if s.count_entities_filtered{area=area}>0 then return nil end
 local wet=s.find_tiles_filtered{area=area,collision_mask="water_tile"}
 if #wet~=1 or wet[1].name~="water" then return nil end
 local q=wet[1].position
 if s.count_entities_filtered{type="offshore-pump",area={{q.x-.75,q.y-.75},{q.x+1.75,q.y+1.75}}}>0 then return nil end
 return q
end
local tile=inspect()
"""

BUILD = (
    SURVEY
    + r"""
if not tile or tile.x~=x.tile.x or tile.y~=x.tile.y then return failure("steam_shore_changed")end
local stack={name="landfill",quality="normal",count=1}
if inv.remove(stack)~=1 then return failure("steam_landfill_missing")end
s.set_tiles({{name="landfill",position=tile}},false,false,false,false)
if s.get_tile(tile).name~="landfill" then
 inv.insert(stack)
 return failure("steam_landfill_rejected")
end
return success{reason="steam_shore_filled",tile=tile}
"""
)


def repair(stage, obs, board, result):
    if (
        result.get("reason") != "reserved block placement is obstructed"
        or getattr(stage.game, "backend", None) != "assisted"
        or not obs.get("enabled_recipes", {}).get("landfill")
        or not obs.get("actor_unit_number")
    ):
        return None
    target = (result.get("evidence") or {}).get("entity") or {}
    if target.get("name") != "steam-engine":
        return None
    plan = stage.state["plan"]["entities"]
    block = board["blocks"].get(stage.block, {})
    engines = [e for e in plan if e["name"] == "steam-engine"]
    if len(engines) != 2 or engines[1] != target or block.get("entities") != plan:
        return None
    first = next(
        (e for e in obs["entities"] if e["name"] == "steam-engine" and e["position"] == engines[0]["position"]), None
    )
    if not first or not first.get("unit_number") or first.get("direction") != target["direction"]:
        return None
    action = dict(
        type="steam_landfill",
        position=target["position"],
        direction=target["direction"],
        first=first["position"],
        unit=first["unit_number"],
        actor=obs["actor_unit_number"],
        reason="pay for one shoreline tile under the second reserved steam engine",
    )
    query = (
        "local x=helpers.json_to_table("
        + json.dumps(json.dumps(action))
        + "); "
        + SURVEY
        + "return {ok=true,tick=game.tick,tile=tile}"
    )
    check = stage.game.query(query)
    if not check.get("ok") or not check.get("tile"):
        return None
    tile = check["tile"]
    (x0, y0), (x1, y1) = block["reserved_area"]
    if not (x0 <= tile["x"] < x1 and y0 <= tile["y"] < y1):
        return None
    if obs["inventory"].get("landfill", 0) < 1:
        return stage.builder.bootstrap.ensure_item(obs, "landfill", 1)
    return dict(action, tile=tile)
