"""Melt locally crushed ice and bridge water to both sides of the freighter hub."""

from .freighter_chemistry import _CHECK
from .platform_install import INSTALL, proposal

_PLAN = (
    _CHECK
    + INSTALL
    + r"""
local function water_layout(h)
 local groups={{},{},{}}
 local function part(stage,n,x,y,dir)
  table.insert(groups[stage],{name=n,position={x=h.position.x+x,y=h.position.y+y},direction=dir or 0})
 end
 for x=-6,-9,-1 do for y=-4,-6,-1 do part(1,tile,x+.5,y+.5)end end
 for _,y in ipairs({-5.5,-4.5,-.5})do part(1,tile,-9.5,y)end
 for x=-6,-10,-1 do part(1,tile,x+.5,.5)end
 part(2,"chemical-plant",-7.5,-4.5,4)
 part(2,"pipe",-9.5,-5.5)
 part(2,"pipe-to-ground",-9.5,-4.5,0)
 part(2,"pipe-to-ground",-9.5,-.5,8)
 for x=-10,-6 do part(2,"pipe",x+.5,.5)end
 part(2,"pipe-to-ground",-4.5,.5,12)
 part(2,"pipe-to-ground",4.5,.5,4)
 part(3,"long-handed-inserter",-5.5,-3.5,4)
 return groups
end
local function water()
 local ticket=chem_delivery()
 if not ticket.ok or ticket.status~="succeeded" then return failure("chemistry_delivery_required")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_water
 if row and (row.hub~=ticket.hub or row.platform~=p.index)then return failure("water_destination_changed")end
 local q,built=inspect_rows(row,water_layout(h),h,s)
 if q then
  q.hub=h.unit_number
  q.platform=p.index
  return q
 end
 local plant,arm=built[2][1],built[3][1]
 if arm.pickup_target~=h or arm.drop_target~=plant then return failure("ice_arm_alignment")end
 local recipe=plant.get_recipe()
 if not row.complete then
  if recipe or not f.recipes["ice-melting"] or not f.recipes["ice-melting"].enabled then
   return failure("ice_setup_changed")
  end
  return success{status="ready",stage=4,index=0,hub=h.unit_number,platform=p.index},built
 end
 local filter=arm.get_filter(1)
 if not recipe or recipe.name~="ice-melting" or not arm.use_filters or not filter or filter.name~="ice" then
  return failure("ice_feed_changed")
 end
 local east=built[2][#built[2]].fluidbox[1]
 if east and east.name~="water" then return failure("water_header_contamination")end
 if plant.products_finished<=row.baseline or not east or east.amount<=0 then
  return success{status="waiting",reason="waiting_for_native_ice_melt_at_east_header"}
 end
 return success{status="succeeded",reason="freighter melted ice and supplied both wings",
  platform=p.index,hub=h.unit_number,crafts=plant.products_finished-row.baseline,water=east.amount}
end
"""
)
SURVEY = _PLAN + "return (water())"
BUILD = (
    _PLAN
    + r"""
local q,built=water()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.platform~=x.platform or q.hub~=x.hub
 or q.stage~=x.stage or q.index~=x.index then return failure("water_order_changed")end
local p=d.vulcanus_freighter.platform
local row=d.freighter_water or {hub=q.hub,platform=q.platform,orders={}}
if q.stage==4 then
 local plant,arm=built[2][1],built[3][1]
 row.baseline=plant.products_finished
 plant.set_recipe("ice-melting")
 arm.use_filters=true
 arm.set_filter(1,"ice")
 bind_rows(row,built)
else
 local result=order_rows(row,water_layout(p.hub)[q.stage],q,p.hub,p.surface)
 if not result.ok then return result end
 d.freighter_chemistry.received=d.freighter_chemistry.received or f.rockets_launched
 d.freighter_water=row
end
return success{status="running",reason="water_installation_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return proposal(ex, obs, SURVEY, "freighter_water", "melt ice and supply the propellant water header")
