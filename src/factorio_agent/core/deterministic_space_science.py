"""A hub-fed assembler and a bank of solar panels, reserved before construction."""

PLAN = r"""
local p=d.first_rocket_launch and d.first_rocket_launch.platform
if not p or not p.valid or not p.hub or not p.hub.valid or p.hub.force~=f then return failure("space_hub_missing")end
local h=p.hub
local s=h.surface
local inv=h.get_inventory(defines.inventory.hub_main)
local tile="space-platform-foundation"
local machine="assembling-machine-2"
local pack="space-science-pack"
local function stock(name)return inv.get_item_count{name=name,quality="normal"}end
local function plan()
 local used,tiles,orders={},{},{}
 local function reserve(dx,dy,dir,shift,assembly)
  local b=h.bounding_box
  local function edge(lo,hi,v,mid)
   if v==0 then return math.floor(mid)+0.5+shift end
   local border=v<0 and math.floor(lo) or math.ceil(hi)
   return border+v*(assembly and 2.5 or 1.5)
  end
  local cx=edge(b.left_top.x,b.right_bottom.x,dx,h.position.x)
  local cy=edge(b.left_top.y,b.right_bottom.y,dy,h.position.y)
  local cells,missing={},{}
  local function at(i,j)return {x=cx-dy*i+dx*j,y=cy+dx*i+dy*j}end
  for j=assembly and -2 or -1,1 do
   for i=-1,1 do
    local pos=at(i,j)
    local key=pos.x..","..pos.y
    if used[key] or s.count_entities_filtered{position=pos}>0 then return false end
    local floor=s.get_tile(pos).name
    if floor=="empty-space" then table.insert(missing,pos)
    elseif floor~=tile then return false end
    table.insert(cells,key)
   end
  end
  if #missing+#tiles>stock(tile)then return false end
  for _,key in ipairs(cells)do used[key]=true end
  for _,pos in ipairs(missing)do table.insert(tiles,pos)end
  if assembly then
   table.insert(orders,{position=at(0,0),name=machine,direction=0})
   table.insert(orders,{position=at(0,-2),name="inserter",direction=(dir+8)%16})
   table.insert(orders,{position=at(1,-2),name="inserter",direction=dir})
  else
   table.insert(orders,{position=at(0,0),name="solar-panel",direction=0})
  end
  return true
 end
 local function slot(assembly)
  for _,shift in ipairs({0,-1,1,-2,2,-3,3})do
   for _,v in ipairs({{0,1,8},{1,0,4},{-1,0,12},{0,-1,0}})do
    if reserve(v[1],v[2],v[3],shift,assembly)then return true end
   end
  end
 end
 if not slot(true)then return nil end
 for i=1,5 do if not slot(false)then break end end
 if #orders<5 then return nil end
 return {tiles=tiles,orders=orders,platform=p.index,hub=h.unit_number,paid={},before=stock(pack),floor=stock(tile)}
end
"""

_SURVEY = (
    PLAN
    + r"""
local w=d.orbital_workshop
if not w or not w.ordered or w.platform_index~=p.index or f.rockets_launched<=w.baseline or not d.orbital_crushing
 or d.orbital_crushing.platform~=p.index or not f.recipes[pack] or not f.recipes[pack].enabled then
 return failure("space_science_inputs_unverified")end
local project=d.orbital_science or plan()
if not project or project.platform~=p.index or project.hub~=h.unit_number then return failure("space_science_site_missing")end
local function ready(name,pos,dir,slot)
 return success{status="ready",site={name=name,position=pos,direction=dir,slot=slot,platform_index=p.index,hub=h.unit_number}}
end
local function inside(b,q)
 return q.x>=b.left_top.x and q.x<b.right_bottom.x and q.y>=b.left_top.y and q.y<b.right_bottom.y
end
local function view()
 for i,pos in ipairs(project.tiles)do
  if s.get_tile(pos).name~=tile then
   if project.pending==i then return success{status="waiting",reason="science_floor_pending"}end
   if stock(tile)<1 then return failure("science_floor_stock_missing")end
   return ready(tile,pos,0,-i)
  end
 end
 if stock(tile)>project.floor-#project.tiles then return failure("science_floor_payment_missing")end
 local assembler
 for i,order in ipairs(project.orders)do
  local e=s.find_entity(order.name,order.position)
  if not project.paid[i] then
   if e or stock(order.name)<1 or not s.can_place_entity{name=order.name,position=order.position,direction=order.direction,force=f}
    then return failure("science_equipment_obstructed")end
   return ready(order.name,order.position,order.direction,i)
  end
  if not e then return success{status="waiting",reason="science_equipment_pending"}end
  if not e.valid or e.force~=f or stock(order.name)>=project.paid[i]then return failure("science_equipment_unpaid")end
  if i==1 then assembler=e
  elseif i<=3 then
   local src,dst=i==2 and h or assembler,i==2 and assembler or h
   if e.direction~=order.direction or not inside(src.bounding_box,e.pickup_position)
    or not inside(dst.bounding_box,e.drop_position)then return failure("science_arm_direction_changed")end
  end
 end
 local recipe=assembler.get_recipe()
 if not project.unit then
  if recipe then return failure("science_machine_already_configured")end
  return ready(pack,assembler.position,0,0)
 end
 if assembler.unit_number~=project.unit or not recipe or recipe.name~=pack then return failure("space_science_machine_changed")end
 local received=stock(pack)-project.before
 if received<=0 or assembler.products_finished<=project.products or assembler.energy<=0 then
  return success{status="waiting",reason="space_science_output_pending"}end
 return success{status="succeeded",received=received,unit=project.unit,tick=game.tick,panels=#project.orders-3}
end
"""
)

OBSERVE = _SURVEY + "return view()"
BUILD = (
    _SURVEY
    + r"""
local q=view()
if not q.ok or q.status~="ready" then return q end
local a=q.site
if x.name~=a.name or x.platform_index~=a.platform_index or x.hub~=a.hub or x.direction~=a.direction or x.slot~=a.slot
 or x.position.x~=a.position.x or x.position.y~=a.position.y then return failure("space_science_site_changed")end
if a.slot==0 then
 local e=s.find_entity(machine,a.position)
 project.products=e.products_finished
 e.set_recipe(pack)
 if not e.get_recipe() or e.get_recipe().name~=pack then return failure("space_science_recipe_rejected")end
 project.unit=e.unit_number
 return success{status="running",reason="space_science_started"}
end
local before=stock(a.name)
local ghost=s.create_entity{name=a.slot<0 and "tile-ghost" or "entity-ghost",inner_name=a.name,position=a.position,
 direction=a.direction,force=f,expires=false}
if not ghost then return failure("science_ghost_rejected")end
if a.slot<0 then project.pending=-a.slot else project.paid[a.slot]=before end
d.orbital_science=project
return success{status="running",reason="science_construction_ordered"}
"""
)
