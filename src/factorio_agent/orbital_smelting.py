"""Build an orbital smelter fed from metallic asteroid chunks by native circuits."""

from .core.deterministic_cargo import _CARGO, _manifest
from .orbital_cycle import _BOUND

KIT = {"electric-furnace": 1, "decider-combinator": 2, "space-platform-foundation": 12, "inserter": 2}

_FRAME = (
    _BOUND
    + r"""
if not project or not project.wired then return failure("circuit_not_ready") end
local devices={}
for i,pos in ipairs(project.orders) do
 local e=s.find_entity(name,pos)
 if not e or e.unit_number~=project.units[i] or e.force~=f then return failure("circuit_replaced")end
 devices[i]=e
end
local function plan_iron()
 local used,orders,tiles={},{},{}
 local function free(x,y)
  local pos={x=x,y=y}
  local t=s.get_tile(pos).name
  return not used[x..":"..y] and (t=="empty-space" or t=="space-platform-foundation") and s.count_entities_filtered{position=pos}==0
 end
 local function reserve(x,y)
  used[x..":"..y]=true
  if s.get_tile({x,y}).name=="empty-space"then tiles[#tiles+1]={x=x,y=y} end
 end
 local side=crusher.position.x<h.position.x and -1 or 1
 local function furnace(shift)
  local x=h.position.x+side*6.5
  local y=h.position.y+shift
  for j=-1,1 do for k=-2,1 do if not free(x+k*side,y+j)then return false end end end
  local armY=shift>0 and -1 or 1
  for j=-1,1 do for k=-2,1 do reserve(x+k*side,y+j)end end
  orders[1]={name="electric-furnace",position={x=x,y=y},direction=0}
  orders[2]={name="inserter",position={x=x-2*side,y=y},direction=side<0 and 4 or 12}
  orders[3]={name="inserter",position={x=x-2*side,y=y+armY},direction=side<0 and 12 or 4}
  return true
 end
 local placed=false
 for _,shift in ipairs({2.5,3.5,-2.5,-3.5,1.5,-1.5})do if furnace(shift)then placed=true break end end
 if not placed then return nil end
 for i=1,2 do
  local anchor=project.orders[i==1 and 1 or 3]
  local best,score
  for dx=-5,5 do for dy=-5,5 do
   local x,y=anchor.x+dx,anchor.y+dy
   if free(x,y-.5)and free(x,y+.5)then
    local dist=(x-h.position.x)^2+(y-h.position.y)^2
    if not score or dist<score then score=dist best={x=x,y=y}end
   end
  end end
  if not best then return nil end
  reserve(best.x,best.y+.5) reserve(best.x,best.y-.5)
  orders[3+i]={name="decider-combinator",position=best,direction=0}
 end
 return {tiles=tiles,orders=orders,paid={},units={},hub=h.unit_number,platform=platform.index}
end
local shipment=d.orbital_smelter_kit
local row=d.orbital_smelter
local function inspect()
 if row and row.wired then
  local e=s.find_entity("electric-furnace",row.orders[1].position)
  if not e or e.unit_number~=row.units[1] or e.force~=f then return failure("smelter_replaced")end
  return success{status=e.products_finished>row.baseline and "succeeded" or "commissioning",platform_index=platform.index,plates=e.products_finished-row.baseline}
 end
 row=row or plan_iron()
 if not row or row.platform~=platform.index or row.hub~=h.unit_number then return failure("smelter_site_missing")end
 if not shipment or not shipment.ordered then
  if #row.tiles>12+stock(tile)or store.count_empty_stacks()<5 then return failure("smelter_floor_or_space")end
  return success{status="cargo",smelting=true,platform_index=platform.index,loaded=shipment and shipment.loaded or {},launches=f.rockets_launched}
 end
 if shipment.platform_index~=platform.index or f.rockets_launched<=shipment.baseline then return failure("smelter_transit")end
 if not row.floor then
  for _,v in ipairs({MANIFEST})do if stock(v.name)<shipment.before[v.name]+v.count then return failure("smelter_delivery_pending")end end
 end
 local function ready(slot,pos)
  return success{status="ready",smelting=true,platform_index=platform.index,hub=h.unit_number,slot=slot,position=pos}
 end
 local gaps=false
 for i,pos in ipairs(row.tiles)do
  if s.get_tile(pos).name~=tile then
   if row.pending==i or stock(tile)<1 then return failure("smelter_floor_pending")end
   gaps=true
   for _,v in ipairs({{1,0},{-1,0},{0,1},{0,-1}})do
    if s.get_tile({pos.x+v[1],pos.y+v[2]}).name==tile then return ready(-i,pos)end
   end
  end
 end
 if gaps or (row.floor and stock(tile)>row.floor-#row.tiles)then return failure("smelter_floor_changed")end
 for i,q in ipairs(row.orders)do
  local e=s.find_entity(q.name,q.position)
  if not row.paid[i]then
   if e or stock(q.name)<1 or not s.can_place_entity{name=q.name,position=q.position,direction=q.direction,force=f}then return failure("smelter_site_changed")end
   return ready(i,q.position)
  end
  if not e or e.force~=f or stock(q.name)>=row.paid[i] or (q.name~="electric-furnace" and e.direction~=q.direction) then return failure("smelter_equipment_pending")end
  if row.units[i] and row.units[i]~=e.unit_number then return failure("smelter_identity_changed")end
 end
 return ready(0,h.position)
end
""".replace("MANIFEST", _manifest(KIT))
)

SURVEY = _FRAME + "return inspect()"
SEND = (
    _FRAME
    + """
local offer=inspect()
if not offer.ok or offer.status~="cargo"or x.launches~=f.rockets_launched then return failure("smelter_changed")end
"""
    + _CARGO.replace("PROJECT", "orbital_smelter_kit").replace("MANIFEST", _manifest(KIT))
)

BUILD = (
    _FRAME
    + r"""
local q=inspect()
if not q.ok or q.status~="ready" or q.slot~=x.slot or q.hub~=x.hub or q.platform_index~=x.platform_index
 or q.position.x~=x.position.x or q.position.y~=x.position.y then return failure("smelter_plan_changed")end
local built={}
for i,v in ipairs(row.orders)do if row.paid[i]then
 built[i]=s.find_entity(v.name,v.position)
 row.units[i]=built[i].unit_number
end end
if q.slot~=0 then
 local part=q.slot<0 and tile or row.orders[q.slot].name
 local before=stock(part)
 row.floor=row.floor or stock(tile)
 local ghost=s.create_entity{name=q.slot<0 and "tile-ghost" or "entity-ghost",inner_name=part,position=q.position,
 direction=q.slot<0 and 0 or row.orders[q.slot].direction,force=f,expires=false}
 if not ghost then return failure("smelter_ghost_rejected")end
 if q.slot<0 then row.pending=-q.slot else row.paid[q.slot]=before end
 d.orbital_smelter=row
 return success{status="running",reason="smelter_ordered"}
end
local ids=defines.wire_connector_id
local links={}
local function add(a,id,b,peer)
 local u,v=a.get_wire_connector(id,true),b.get_wire_connector(peer,true)
 if not u or not v or not u.can_wire_reach(v) or #u.connections>0 then return false end
 links[#links+1]={u,v}
 return true
end
for i=1,2 do
 local other=devices[i==1 and 1 or 3]
 if not add(built[i+3],ids.combinator_input_red,other,ids.combinator_input_red)
 or not add(built[i+3],ids.combinator_output_green,other,ids.combinator_output_green)
 then return failure("smelter_wire_range")end
end
local function item(n)return {type="item",name=n,quality="normal"}end
local function below(n,value)return {first_signal=item(n),comparator="<",constant=value,compare_type="and"}end
local function output(i,conditions,signal)
 built[i].get_or_create_control_behavior().parameters={conditions=conditions,outputs={{signal=signal,constant=1,copy_count_from_input=false}}}
end
output(4,{below("iron-ore",40),below("metallic-asteroid-chunk",4)},item("metallic-asteroid-chunk"))
output(5,{below("iron-ore",40),{first_signal=item("ice"),comparator="≥",constant=100,compare_type="and"},{first_signal=item("carbon"),comparator="≥",constant=100,compare_type="and"},{first_signal=item("metallic-asteroid-chunk"),comparator=">",constant=0,compare_type="and"}},{type="recipe",name="metallic-asteroid-crushing",quality="normal"})
if not add(built[2],ids.circuit_red,h,ids.circuit_red)then return failure("smelter_input_range")end
for _,pair in ipairs(links)do
 if not pair[1].connect_to(pair[2],false,defines.wire_origin.player)then
  for _,p in ipairs(links)do if p[1].is_connected_to(p[2])then p[1].disconnect_from(p[2])end end
  return failure("smelter_wire_rejected")
 end
end
local cb=built[2].get_or_create_control_behavior()
cb.circuit_condition={first_signal=item("iron-plate"),comparator="<",constant=100}
cb.circuit_enable_disable=true
built[2].use_filters=true
built[2].set_filter(1,"iron-ore")
arm.set_filter(3,"metallic-asteroid-chunk")
row.baseline=built[1].products_finished
row.wired=game.tick
d.orbital_smelter=row
return success{status="running",reason="native_smelter_wired"}
"""
)
