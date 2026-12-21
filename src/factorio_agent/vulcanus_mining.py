"""Build four daylight calcite miners, then expand on confirmed native replenishment."""

from .vulcanus_supply import _SUPPLY

_MINING = (
    _SUPPLY
    + r"""
local function parts(c)
 local function part(name,n)
  return {name=name,position={x=c.px+n*c.dx,y=c.py+n*c.dy},force=f,direction=n==0 and c.direction or 0}
 end
 return {part("steel-chest",2),part("small-electric-pole",3),part("solar-panel",5),part("electric-mining-drill",0)}
end
local function clean(s,c)
 local x,y=c.px,c.py
 local a,b=x+5*c.dx,y+5*c.dy
 local area={{math.min(x,a)-1.49,math.min(y,b)-1.49},{math.max(x,a)+1.49,math.max(y,b)+1.49}}
 if s.count_entities_filtered{type="resource",area=area,limit=1}>0 then return false end
 local found=false
 for _,r in pairs(s.find_entities_filtered{type="resource",area={{x-2.49,y-2.49},{x+2.49,y+2.49}}})do
  if r.name~="calcite" then return false end
  found=true
 end
 return found
end
local function choose(s,origin)
 local ores=s.find_entities_filtered{name="calcite"}
 local occupied={}
 local function key(x,y)return x..":"..y end
 local function distance(p)return (p.x-origin.x)^2+(p.y-origin.y)^2 end
 local points={}
 for _,r in pairs(ores)do
  local p=r.position
  occupied[key(p.x,p.y)]=true
  points[#points+1]={x=p.x,y=p.y,dist=distance(p)}
 end
 table.sort(points,function(a,b)
  if a.dist~=b.dist then return a.dist<b.dist end
  if a.x~=b.x then return a.x<b.x end
  return a.y<b.y
 end)
 for _,p in ipairs(points)do
  for _,v in ipairs{{0,-1,0},{1,0,4},{0,1,8},{-1,0,12}}do
   local dx,dy=v[1],v[2]
   if not occupied[key(p.x+dx,p.y+dy)] then
    local c={px=p.x+2*dx,py=p.y+2*dy,dx=dx,dy=dy,direction=v[3],built={}}
    if clean(s,c) then
     local fits=true
     for _,spec in ipairs(parts(c))do if not s.can_place_entity(spec) then fits=false;break end end
     if fits then return c end
    end
   end
  end
 end
end
local function mining(expand)
 local q=supply()
 local m=d.vulcanus_mining
 if not q.ok then return q end
 if q.status~="succeeded" and not (m and q.reason=="supply_pad_in_transit") then
  return failure("mining_delivery_unconfirmed")
 end
 local station=d.vulcanus_pad_drop.receiver.entity
 local s=station.surface
 local inv=station.get_inventory(defines.inventory.cargo_landing_pad_main)
 if not m then
  if expand then return failure("mining_first_bank_missing")end
  m={unit=q.unit,surface=s.index,cells={},section=d.vulcanus_supply.section,stock={}}
  local hub=d.vulcanus_freighter.platform.hub.get_inventory(defines.inventory.hub_main)
  for _,item in ipairs(kit)do
   local id={name=item.name,quality="normal"}
   local held=hub.get_item_count(id)
   if held~=d.vulcanus_supply.before[item.name]+item.count or inv.get_item_count(id)~=item.count then
    return failure("mining_initial_stock_changed")
   end
   m.stock[item.name]=held
  end
 end
 if m.unit~=q.unit or m.surface~=s.index or m.section~=d.vulcanus_supply.section then
  return failure("mining_receiver_changed")
 end
 local total,producing=0,0
 local function check(c)
  local specs=parts(c)
  for i,b in ipairs(c.built)do
   local e=b.entity
   local p=specs[i].position
   if not e.valid or e.unit_number~=b.unit or e.force~=f or e.surface~=s or e.name~=specs[i].name
    or e.position.x~=p.x or e.position.y~=p.y then return false end
  end
  return true
 end
 for _,c in ipairs(m.cells)do
  if not check(c) then return failure("mining_binding_changed")end
  local drill=c.built[4].entity
  local box=c.built[1].entity
  local drop=drill.drop_position
  if drill.direction~=c.direction or math.abs(drop.x-box.position.x)>=0.5 or math.abs(drop.y-box.position.y)>=0.5 then
   return failure("mining_drop_changed")
  end
  local n=box.get_inventory(defines.inventory.chest).get_item_count{name="calcite",quality="normal"}
  if n>0 and drill.is_connected_to_electric_network() then producing=producing+1 end
  total=total+n
 end
 local result={unit=m.unit,surface=m.surface,cells=#m.cells,calcite=total,producing=producing,assisted=true}
 if expand then
  if not m.stock then return failure("mining_missing_stock_baseline")end
  if not m.refilled then
   if m.pending or #m.cells==0 then return failure("mining_incomplete_first_bank")end
   result.status="waiting"
   result.reason="mining_first_output"
   if producing~=#m.cells then return success(result)end
   local hub=d.vulcanus_freighter.platform.hub.get_inventory(defines.inventory.hub_main)
   for _,item in ipairs(kit)do
    local id={name=item.name,quality="normal"}
    local sent=m.stock[item.name]-hub.get_item_count(id)
    local received=inv.get_item_count(id)-item.count+#m.cells
    if sent<0 or sent>#m.cells or received<0 or received>#m.cells then
     return failure("mining_refill_stock_changed")
    end
    if sent~=#m.cells or received~=#m.cells then
     result.reason="mining_refill_in_transit";result.item=item.name
     return success(result)
    end
   end
  end
  result.refilled=m.refilled or #m.cells
 end
 local c=m.pending
 if c and (not check(c) or not clean(s,c)) then return failure("mining_partial_changed")end
 local limit=4+(result.refilled or 0)
 if not c and #m.cells<limit then c=choose(s,station.position)end
 if not c then
  if #m.cells==0 then return failure("mining_no_clean_calcite_edge")end
  result.site_limited=#m.cells<limit
  result.status=producing==#m.cells and "succeeded" or "waiting"
  result.reason=result.status=="succeeded" and "calcite in every Vulcanus mining chest" or "mining_first_output"
  return success(result)
 end
 for i,spec in ipairs(parts(c))do
  if i>#c.built then
   local price=nil
   for _,v in pairs(prototypes.entity[spec.name].items_to_place_this or {})do
    if v.name==spec.name then price=v.count end
   end
   if price~=1 then return failure("mining_price_changed")end
   if inv.get_item_count{name=spec.name,quality="normal"}<1 then return failure("mining_missing_material")end
   if not s.can_place_entity(spec) then return failure("mining_site_changed")end
  end
 end
 result.status="ready";result.px=c.px;result.py=c.py;result.direction=c.direction;result.offset=#c.built
 return success(result),m,c,inv,s
end
"""
)

SURVEY = _MINING + "local q=mining(false) return q"
EXPANSION = _MINING + "local q=mining(true) return q"
BUILD = (
    _MINING
    + r"""
local q,m,c,inv,s=mining(x.type=="vulcanus_expansion")
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.surface~=x.surface or q.unit~=x.unit
 or q.cells~=x.cells or q.px~=x.px or q.py~=x.py or q.direction~=x.direction or q.offset~=x.offset then
 return failure("mining_order_changed")
end
d.vulcanus_mining=m;m.pending=c
if q.refilled then m.refilled=q.refilled end
for i,spec in ipairs(parts(c))do
 if i>#c.built then
  local cost={name=spec.name,count=1,quality="normal"}
  if inv.remove(cost)~=1 then return failure("mining_charge_failed")end
  spec.raise_built=true
  local e=s.create_entity(spec)
  if not e then
   if inv.insert(cost)~=1 then s.spill_item_stack{position=spec.position,stack=cost,force=f,allow_belts=false} end
   return failure("mining_build_failed")
  end
  c.built[i]={entity=e,unit=e.unit_number}
 end
end
m.cells[#m.cells+1]=c;m.pending=nil
return success{reason="mining_cell_built",cells=#m.cells}
"""
)


def step(ex, obs, parameters, *, expand=False):
    if ex.game.backend != "assisted":
        return dict(status="blocked", reason="mining_requires_local_builder")
    q = ex.site.vulcanus_mining(expand=expand)
    if not q.get("ok"):
        return dict(status="blocked", reason=q["reason"])
    if q["status"] != "ready":
        return dict(status=q["status"], reason=q["reason"], evidence=q)
    keys = ("unit", "surface", "cells", "px", "py", "direction", "offset")
    return dict(
        type="vulcanus_expansion" if expand else "vulcanus_mining",
        world_id=obs["world_id"],
        reason="build a paid calcite cell",
        **{k: q[k] for k in keys},
    )


def proof(ex, obs, result, parameters, *, expand=False):
    q = ex.site.vulcanus_mining(expand=expand)
    return q if q.get("ok") and q.get("status") == "succeeded" else None
