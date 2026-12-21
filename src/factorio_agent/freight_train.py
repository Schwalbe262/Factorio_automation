"""Commission one paid, bidirectional ore train. Factorio runs all subsequent trips."""

import json

from . import freight_track as track

CAPABILITY = "freight_train"

CHECK = r"""
if not d or d.world_id~=x.world_id then return failure("freight_world_changed") end
local function stop(q)
 local e=target(q.position,"train-stop")
 if not e or e.force~=f or e.unit_number~=q.unit or e.direction~=q.direction or not e.connected_rail then return nil end
 return e
end
local home,mine=stop(x.home),stop(x.mine)
if not home or not mine or home==mine then return failure("freight_stop_changed") end
local names={"FA load "..mine.unit_number,"FA unload "..home.unit_number}
local spec={"locomotive","cargo-wagon","locomotive"}
local record=d.freight_shuttle
if record and (record.route~=x.route or record.home~=home or record.mine~=mine or record.item~=x.item) then
 return failure("freight_binding_changed")
end
local cars=record and record.cars or {}
local count=#cars
local train=nil
for i,e in ipairs(cars) do
 if not e.valid or e.name~=spec[i] or e.force~=f or e.surface~=s or not e.train or
    (train and train~=e.train) then return failure("freight_consist_changed") end
 train=e.train
end
if train and (#train.carriages~=count or (count==3 and train.carriages[2]~=cars[2])) then
 return failure("freight_foreign_carriage")
end
local running=record and record.started
local function schedule()
 return {current=1,records={
  {station=names[1],wait_conditions={{type="item_count",compare_type="or",
   condition={first_signal={type="item",name=x.item},comparator=">",constant=199}}}},
  {station=names[2],wait_conditions={{type="empty",compare_type="or"},{type="time",ticks=300,compare_type="and"}}}
 }}
end
if running then
 if count~=3 or train.manual_mode or home.backer_name~=names[2] or mine.backer_name~=names[1] then
  return failure("freight_automatic_mode_changed")
 end
 local rows=train.schedule and train.schedule.records
 if not rows or #rows~=2 or rows[1].station~=names[1] or rows[2].station~=names[2] then
  return failure("freight_schedule_changed")
 end
 local load,unload=rows[1].wait_conditions,rows[2].wait_conditions
 local c=load and load[1] and load[1].condition
 if not c or #load~=1 or load[1].type~="item_count" or not c.first_signal or c.first_signal.name~=x.item or
    c.constant~=199 or c.comparator~=">" or not unload or #unload~=2 or unload[1].type~="empty" or
    unload[2].type~="time" or unload[2].ticks~=300 or unload[2].compare_type~="and" then
  return failure("freight_wait_changed")
 end
 if train.state==defines.train_state.no_path or train.state==defines.train_state.no_schedule then
  return failure("freight_no_path")
 end
 if train.get_item_count()~=train.get_item_count(x.item) then return failure("freight_wrong_cargo") end
 return success{running=true,started=running,train_id=train.id,cargo=train.get_item_count(x.item),
  at_home=train.station==home,at_mine=train.station==mine}
end
local dir=home.direction
local vx,vy=0,0
if dir==0 then vy=-1 elseif dir==4 then vx=1 elseif dir==8 then vy=1 elseif dir==12 then vx=-1
else return failure("freight_bad_heading") end
local rail=home.connected_rail.position
local origin=cars[1] and cars[1].position or {x=rail.x-2*vx,y=rail.y-2*vy}
local function position(i) return {x=origin.x-(i-1)*7*vx,y=origin.y-(i-1)*7*vy} end
local function heading(i) return (dir+(i==3 and 8 or 0))%16 end
local function distance(p,q) return (p.x-q.x)^2+(p.y-q.y)^2 end
if train and (not train.manual_mode or train.speed~=0 or train.get_item_count()~=0) then
 return failure("freight_not_parked_empty")
end
for i,e in ipairs(cars) do
 if distance(e.position,position(i))>0.0625 or (i~=2 and math.abs(e.orientation-heading(i)/16)>0.001) then
  return failure("freight_alignment_changed")
 end
end
local fuel=count==3
if fuel then
 for _,i in ipairs({1,3}) do
  local bag=cars[i].get_fuel_inventory()
  if not bag or bag.get_item_count("coal")<1 then fuel=false end
 end
end
local p=position(count+1)
"""

OBSERVE = CHECK + "return success{running=false,count=count,position=p,fuel=fuel}"

ACT = (
    CHECK
    + r"""
if x.count_stage~=count then return failure("freight_stage_changed") end
if count<3 then
 if strict and distance(a.position,p)>a.build_distance^2 then return failure("out_of_reach") end
 local name=spec[count+1]
 local angle=heading(count+1)
 local cost=nil
 for _,q in pairs(prototypes.entity[name].items_to_place_this or {}) do
  if q.name==name then cost=q.count or 1 end
 end
 if cost~=1 then return failure("freight_price_changed") end
 for _,near in pairs(s.find_entities_filtered{position=p,radius=8,type={"locomotive","cargo-wagon","fluid-wagon","artillery-wagon"}}) do
  if not train or near.train~=train then return failure("freight_foreign_stock_nearby") end
 end
 if s.count_entities_filtered{area={{p.x-1-math.abs(vx)*2,p.y-1-math.abs(vy)*2},
  {p.x+1+math.abs(vx)*2,p.y+1+math.abs(vy)*2}},type="resource"}>0 then return failure("freight_over_resource") end
 if not s.can_place_entity{name=name,position=p,direction=angle,force=f} then return failure("freight_placement_blocked") end
 if inv.remove{name=name,count=1}~=1 then return failure("freight_missing_stock") end
 local ok,e=pcall(function() return s.create_entity{name=name,position=p,orientation=angle/16,direction=angle,
  force=f,player=a.player,auto_connect=true,snap_to_train_stop=count==0,raise_built=true} end)
 if not ok then error(e) end
 if not e then
  inv.insert{name=name,count=1}
  return failure("freight_creation_failed")
 end
 if not e.valid then return failure("freight_removed_during_placement") end
 cars[count+1]=e
 d.freight_shuttle={cars=cars,route=x.route,home=home,mine=mine,item=x.item}
 e.train.manual_mode=true
 return success{status="succeeded",unit=e.unit_number,paid=name}
end
if not fuel then return failure("freight_fuel_changed") end
for _,other in pairs(s.find_entities_filtered{type="train-stop",force=f}) do
 if other~=home and other~=mine and (other.backer_name==names[1] or other.backer_name==names[2]) then
  return failure("freight_stop_name_taken")
 end
end
mine.backer_name=names[1]
home.backer_name=names[2]
train.schedule=schedule()
train.manual_mode=false
record.started=game.tick
return success{status="succeeded",train_id=train.id}
"""
)


def _body(args):
    return (
        "local x=helpers.json_to_table(" + json.dumps(json.dumps(args, separators=(",", ":"), allow_nan=False)) + ");"
    )


def _run(ex, obs, params, verify):
    ctx = track._context(ex, obs, params)
    if not track.track_evidence(ctx, obs):
        return dict(status="blocked", reason="freight_train_track_changed")
    _, board, line = ctx
    blocks = board["blocks"]
    route = params["route"]
    if any(
        blocks.get(k, {}).get("route") != route
        for k in ("freight_loading", "freight_fuel", "freight_feed", "freight_unload", "freight_load")
    ):
        return dict(status="blocked", reason="freight_train_connections_changed")
    live = {track._key(e): e for e in obs["entities"]}
    stops = [live[track._key(q)] for q in line["entities"] if q["name"] == "train-stop"]

    def stop(e):
        return dict(position=e["position"], direction=e["direction"], unit=e["unit_number"])

    item = line["resource"]
    args = dict(world_id=obs["world_id"], route=route, item=item, home=stop(stops[0]), mine=stop(stops[1]))
    receipt = ex.game.query(_body(args) + OBSERVE)
    if not receipt.get("ok"):
        return dict(status="blocked", reason=receipt.get("reason", "freight_train_observation_failed"))
    for end in ("freight_load", "freight_unload"):
        for q in blocks[end]["entities"]:
            if q["name"] not in ("iron-chest", "inserter", "fast-inserter", "transport-belt"):
                continue
            current = live.get(track._key(q))
            if not current or current.get("direction", 0) != q["direction"]:
                return dict(status="blocked", reason="freight_train_terminal_changed")
            if q["name"] in ("inserter", "fast-inserter") and not current.get("electric_network_connected"):
                return dict(status="waiting", reason="freight_train_terminal_unpowered")
    delivered = 0
    for row in blocks["freight_unload"]["entities"]:
        if row["name"] not in ("iron-chest", "transport-belt"):
            continue
        e = live.get(track._key(row))
        if not e:
            return dict(status="blocked", reason="freight_train_receiver_missing")
        if row["name"] == "iron-chest":
            contents = e.get("inventory") or {}
        else:
            # Fuel runs in the direction opposite to the unloading belt.
            if row["direction"] != stops[0]["direction"]:
                continue
            contents = e.get("belt_inventory") or {}
        if set(contents) - {item}:
            return dict(status="blocked", reason="freight_train_receiver_mixed")
        delivered += contents.get(item, 0)
    if receipt.get("running"):
        if delivered and obs["tick"] > receipt["started"] and receipt["at_home"]:
            return dict(
                status="succeeded",
                reason="freight_return_observed",
                evidence=dict(
                    route=route, tick=obs["tick"], train=receipt["train_id"], resource=item, unloaded_buffer=delivered
                ),
            )
        return dict(status="waiting", reason="freight_train_in_service", cargo=receipt["cargo"])
    if verify or delivered:
        return dict(status="blocked", reason="freight_train_requires_empty_receiver")
    count = receipt["count"]
    if count < 3:
        for name, needed in (("locomotive", 2 if count == 0 else 1), ("cargo-wagon", int(count < 2))):
            if obs["inventory"].get(name, 0) < needed:
                return ex.bootstrap.ensure_item(obs, name, needed)
        move = ex.builder._move(obs, receipt["position"])
        if move:
            return move
    elif not receipt["fuel"]:
        return dict(status="waiting", reason="freight_both_locomotives_need_coal")
    else:
        cargo = [
            live.get(track._key(q), {}).get("inventory") or {}
            for q in blocks["freight_load"]["entities"]
            if q["name"] == "iron-chest"
        ]
        if len(cargo) != 4 or any(set(c) - {item} for c in cargo):
            return dict(status="blocked", reason="freight_loading_mixed_cargo")
        if sum(c.get(item, 0) for c in cargo) < 200:
            return dict(status="waiting", reason="freight_first_load_required")
    return dict(type="commission_freight", count_stage=count, **args)


def step(ex, obs, params):
    return _run(ex, obs, params, False)


def proof(ex, obs, result, params):
    return _run(ex, obs, params, True).get("evidence")
