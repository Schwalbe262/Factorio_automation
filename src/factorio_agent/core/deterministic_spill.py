"""Pickup guard for paid assembler or boiler placement under a live inserter."""

PICKUP = r"""
local spill=x.pickup_spill
local boiler=proto.type=="boiler" and x.name=="boiler" and (spill.item=="coal" or spill.item=="wood")
if (proto.type~="assembling-machine" and not boiler) or x.name~=item or spill.name~="item-on-ground" or spill.quality~="normal"
 then return failure("invalid_assembler_spill")end
local box=proto.collision_box
local function rotate(p)
 local d=x.direction or 0
 if d==4 then return -p.y,p.x elseif d==8 then return -p.x,-p.y elseif d==12 then return p.y,-p.x end
 return p.x,p.y
end
local lx,ly=rotate(box.left_top)
local rx,ry=rotate(box.right_bottom)
local area={{x.position.x+math.min(lx,rx),x.position.y+math.min(ly,ry)},
 {x.position.x+math.max(lx,rx),x.position.y+math.max(ly,ry)}}
local ground=nil
for _,row in pairs(s.find_entities_filtered{area=area})do
 if row.type=="item-entity" and not ground then ground=row
 elseif row.type~="corpse" then return failure("assembler_footprint_changed") end
end
if ground then
 local stack=ground.stack
 if not stack.valid_for_read or stack.prototype.type~="item" or stack.name~=spill.item
  or stack.quality.name~="normal" or stack.count~=spill.count
  or ground.position.x~=spill.position.x or ground.position.y~=spill.position.y
  then return failure("assembler_spill_changed")end
 local count=stack.count
 if inv.get_insertable_count(stack.name)<count then return success{status="waiting",reason="spill_inventory_full"}end
 local moved=inv.insert(stack)
 if moved==count then ground.destroy()
 else
  if moved>0 then stack.count=count-moved end
  return success{status="waiting",reason="spill_pickup_partial",moved=moved}
 end
end
"""
