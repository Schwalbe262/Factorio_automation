"""Unload a real asteroid collector into its platform hub using a paid ghost."""

_SURVEY = r"""
local p=d.first_rocket_launch and d.first_rocket_launch.platform
local c=d.orbital_collector
if not p or not p.valid or not p.hub or not p.hub.valid or not c or not c.ordered
 or c.site.platform_index~=p.index or not c.site.transfer then return failure("orbital_transfer_site_missing")end
local h=p.hub
local s=h.surface
local source=s.find_entity("asteroid-collector",c.site.position)
if not source or not source.valid or source.force~=f or source.direction~=c.site.direction or h.force~=f
 then return failure("orbital_collector_changed")end
local site={position=c.site.transfer,direction=c.site.direction,platform_index=p.index,collector_unit=source.unit_number}
local inv=h.get_inventory(defines.inventory.hub_main)
local function stock(name)return inv.get_item_count{name=name,quality="normal"}end
local function chunks()
 return stock("metallic-asteroid-chunk")+stock("carbonic-asteroid-chunk")+stock("oxide-asteroid-chunk")
end
local function matches(q)
 return q.platform_index==site.platform_index and q.collector_unit==site.collector_unit and q.direction==site.direction
 and q.position.x==site.position.x and q.position.y==site.position.y
end
local function view()
 local project=d.orbital_collection
 if project and not matches(project.site)then return failure("orbital_transfer_binding_changed")end
 local arm=s.find_entity("inserter",site.position)
 if not project then
  if arm or stock("inserter")<1 or s.count_entities_filtered{position=site.position,type="entity-ghost"}>0
   or not s.can_place_entity{name="inserter",position=site.position,direction=site.direction,force=f}
   then return failure("orbital_transfer_not_buildable")end
  return success{status="ready",site=site}
 end
 if not arm then return success{status="waiting",reason="orbital_transfer_pending"}end
 if not arm.valid or arm.force~=f or arm.direction~=site.direction or stock("inserter")>=project.before
  then return failure("orbital_transfer_payment_unproven")end
 local function inside(box,pos)
  return pos.x>=box.left_top.x and pos.x<box.right_bottom.x and pos.y>=box.left_top.y and pos.y<box.right_bottom.y
 end
 if not inside(source.bounding_box,arm.pickup_position) or not inside(h.bounding_box,arm.drop_position)
  then return failure("other_orbital_withdrawal_target")end
 local received=chunks()-project.chunks
 if received<=0 or arm.energy<=0 or source.energy<=0 then
  return success{status="waiting",reason="orbital_chunk_pending"}
 end
 return success{status="succeeded",site=site,received=received,unit=arm.unit_number,tick=game.tick}
end
"""

OBSERVE = _SURVEY + "return view()"
BUILD = (
    _SURVEY
    + r"""
local q=view()
if not q.ok or q.status~="ready" then return q end
if not matches(x)then return failure("orbital_transfer_site_changed")end
local project={site=site,before=stock("inserter"),chunks=chunks()}
local ghost=s.create_entity{name="entity-ghost",inner_name="inserter",position=site.position,
 direction=site.direction,force=f,expires=false}
if not ghost then return failure("orbital_transfer_ghost_rejected")end
d.orbital_collection=project
return success{status="running",reason="orbital_transfer_ordered"}
"""
)
