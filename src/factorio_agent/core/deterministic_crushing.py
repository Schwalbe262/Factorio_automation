"""Wire the paid crusher to its hub and verify native ice and carbon production."""

_SURVEY = r"""
local p=d.first_rocket_launch and d.first_rocket_launch.platform
local trip=d.orbital_workshop
local prior=d.orbital_crusher
if not p or not p.valid or not p.hub or not p.hub.valid or not trip or not trip.ordered
 or trip.platform_index~=p.index or f.rockets_launched<=trip.baseline
 or not prior or not prior.ordered or prior.site.platform_index~=p.index then return failure("crushing_delivery_missing")end
local h=p.hub
local s=h.surface
local m=s.find_entity("crusher",prior.site.position)
if not m or not m.valid or m.force~=f or h.force~=f or m.direction~=prior.site.direction
 then return failure("crushing_machine_changed")end
local inv=h.get_inventory(defines.inventory.hub_main)
local function stock(name)return inv.get_item_count{name=name,quality="normal"}end
local project=d.orbital_crushing
local side=m.position.x<h.position.x and -1 or 1
local function inside(b,q)
 return q.x>=b.left_top.x and q.x<b.right_bottom.x and q.y>=b.left_top.y and q.y<b.right_bottom.y
end
local function view()
 if project and (project.unit~=m.unit_number or project.platform~=p.index)then return failure("crushing_binding_changed")end
 for i=1,2 do
  local pos={x=m.position.x-side*1.5,y=m.position.y+i-2}
  local dir=(side<0 and i==1 or side>0 and i==2) and 4 or 12
  local arm=s.find_entity("inserter",pos)
  local q={position=pos,direction=dir,platform_index=p.index,unit=m.unit_number,slot=i}
  if not project or not project.arms[i]then
   if arm or stock("inserter")<1 or s.count_entities_filtered{position=pos,type="entity-ghost"}>0
    or not s.can_place_entity{name="inserter",position=pos,direction=dir,force=f}
    then return failure("crushing_arm_obstructed")end
   return success{status="ready",site=q}
  end
  if not arm then return success{status="waiting",reason="crushing_arm_pending"}end
  local src,dst=i==1 and h or m,i==1 and m or h
  if not arm.valid or arm.force~=f or arm.direction~=dir or stock("inserter")>=project.arms[i]
   or not inside(src.bounding_box,arm.pickup_position) or not inside(dst.bounding_box,arm.drop_position)
   then return failure("crushing_transfer_unproven")end
  if arm.energy<=0 then return success{status="waiting",reason="crushing_arm_power"}end
 end
 local current=m.get_recipe()
 if current and current.name~=project.recipe then return failure("crushing_recipe_changed")end
 local carbon=stock("carbon")-project.carbon
 local ice=stock("ice")-project.ice
 if carbon>0 and ice>0 and m.products_finished>project.products then
  return success{status="succeeded",tick=game.tick,unit=m.unit_number,carbon=carbon,ice=ice}
 end
 if inv.count_empty_stacks()==0 and stock("metallic-asteroid-chunk")>12 and not project.jettisoned then
  return success{status="ready",site={position=m.position,platform_index=p.index,unit=m.unit_number,slot=4}}
 end
 local wanted=nil
 if ice<=0 and stock("oxide-asteroid-chunk")>0 then wanted="oxide-asteroid-crushing"
 elseif carbon<=0 and stock("carbonic-asteroid-chunk")>0 then wanted="carbonic-asteroid-crushing" end
 if not wanted or current and current.name==wanted then return success{status="waiting",reason="crushing_products_pending"}end
 if current and (m.crafting_progress>0 or not m.get_inventory(defines.inventory.crafter_input).is_empty()
  or not m.get_inventory(defines.inventory.crafter_output).is_empty()
  or s.find_entity("inserter",{x=m.position.x-side*1.5,y=m.position.y-1}).held_stack.valid_for_read)
  then return success{status="waiting",reason="crushing_drain_previous_recipe"}end
 if not f.recipes[wanted] or not f.recipes[wanted].enabled then return failure("crushing_recipe_locked")end
 return success{status="ready",site={position=m.position,platform_index=p.index,unit=m.unit_number,slot=3,recipe=wanted}}
end
"""

OBSERVE = _SURVEY + "return view()"
BUILD = (
    _SURVEY
    + r"""
local q=view()
if not q.ok or q.status~="ready" then return q end
local a=q.site
if a.unit~=x.unit or a.platform_index~=x.platform_index or a.slot~=x.slot or a.direction~=x.direction
 or a.position.x~=x.position.x or a.position.y~=x.position.y or a.recipe~=x.recipe
 then return failure("crushing_site_changed")end
if a.slot==4 then
 local metal="metallic-asteroid-chunk"
 local count=inv.remove{name=metal,quality="normal",count=math.min(12,stock(metal)-12)}
 if count<=0 then return failure("crushing_buffer_unavailable")end
 project.jettisoned=count
 return success{status="running",reason="crushing_surplus_jettisoned",count=count}
end
if a.recipe then
 m.set_recipe(a.recipe)
 local chosen=m.get_recipe()
 if not chosen or chosen.name~=a.recipe then return failure("crushing_recipe_rejected")end
 project.recipe=a.recipe
 return success{status="running",reason="crushing_recipe_set"}
end
local before=stock("inserter")
local ghost=s.create_entity{name="entity-ghost",inner_name="inserter",position=a.position,direction=a.direction,force=f,expires=false}
if not ghost then return failure("crushing_ghost_rejected")end
project=project or {unit=m.unit_number,platform=p.index,arms={},carbon=stock("carbon"),ice=stock("ice"),products=m.products_finished}
project.arms[a.slot]=before
d.orbital_crushing=project
return success{status="running",reason="crushing_arm_ordered"}
"""
)
