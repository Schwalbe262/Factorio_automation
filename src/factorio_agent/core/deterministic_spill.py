"""Pickup guard for paid assembler or boiler placement under a live inserter."""

CABLE_PICKUP = r"""
local copper=x.copper_peer
local cargo=copper and "copper-plate" or "copper-cable"
if x.acid_repair=="iron-plate" then cargo="iron-plate" end
local steam_end=x.steam_ghost and x.name=="underground-belt" and
 (x.belt_to_ground_type=="input" or x.belt_to_ground_type=="output")
if x.steam_ghost or x.mine_ghost then
 if copper or x.science_mix or (x.name~="transport-belt" and not steam_end) then return failure("invalid_steam_gap") end
 cargo=x.mine_ghost and (x.mine_cargo or "coal") or "coal"
end
if not d or x.world_id~=d.world_id or item~=x.name or
 (x.name~="transport-belt" and not steam_end and not (copper and x.name=="underground-belt" and x.belt_to_ground_type=="output"))
 then return failure("invalid_cable_site") end
if copper then
 local peer=target(copper.position,"underground-belt")
 if not peer or peer.force~=f or not copper.unit_number or peer.unit_number~=copper.unit_number
  or peer.belt_to_ground_type~="input" or peer.direction~=copper.direction or peer.underground_belt_neighbour
  then return failure("copper_inlet_changed") end
 if x.name=="underground-belt" then
  local dx=peer.direction==4 and 1 or peer.direction==12 and -1 or 0
  local dy=peer.direction==8 and 1 or peer.direction==0 and -1 or 0
  if peer.direction~=x.direction or copper.span<2 or copper.span>peer.prototype.max_underground_distance
   or peer.position.x+dx*copper.span~=x.position.x or peer.position.y+dy*copper.span~=x.position.y
   then return failure("copper_pair_changed") end
 end
end
local gap=x.science_mix or x.plastic_coal_gap
if gap then
 if copper or x.steam_ghost or (x.science_mix and x.plastic_coal_gap) or x.name~="transport-belt" or #gap~=2
  then return failure("invalid_science_gap") end
 if x.plastic_coal_gap then cargo="coal" end
 for _,spec in ipairs(gap) do
  local e=target(spec.position,x.name)
  local direction=x.plastic_coal_gap and spec.direction or x.direction
  if not e or not spec.unit_number or e.unit_number~=spec.unit_number or e.direction~=direction or e.force~=f
   then return failure("science_gap_changed") end
 end
end
local p=x.position
local ground={}
local counts={}
for _,row in pairs(s.find_entities_filtered{area={{p.x-.49,p.y-.49},{p.x+.49,p.y+.49}}})do
 if row.type=="item-entity" then
  if math.floor(row.position.x)==math.floor(p.x) and math.floor(row.position.y)==math.floor(p.y) then
   local st=row.stack
   if not st.valid_for_read or st.quality.name~="normal" or
    (x.science_mix and st.name~="copper-plate" and st.name~="iron-gear-wheel") or
    (not x.science_mix and st.name~=cargo) then return failure("unexpected_cable_spill") end
   counts[st.name]=(counts[st.name] or 0)+st.count
   ground[#ground+1]=row
  end
 elseif row.type=="resource" and x.mine_ghost and x.mining_resource==cargo and row.name==cargo then
 elseif row.type~="corpse" and not ((x.steam_ghost or x.mine_ghost) and row.type=="entity-ghost" and row.unit_number==(x.steam_ghost or x.mine_ghost))
  then return failure("cable_site_obstructed") end
end
"""

_COLLECT = r"""
for name,n in pairs(counts) do
 if inv.get_insertable_count(name)<n then return success{status="waiting",reason="spill_inventory_full"} end
end
for _,row in ipairs(ground) do
 local n=row.stack.count
 local moved=inv.insert(row.stack)
 if moved==n then row.destroy()
 else
  if moved>0 then row.stack.count=n-moved end
  return success{status="waiting",reason="spill_pickup_partial"}
 end
end
"""

CABLE_PICKUP += _COLLECT

CIRCUIT_PICKUP = (
    r"""
local allowed={["assembling-machine-1"]=true,["assembling-machine-2"]=true,
 ["transport-belt"]=true,["long-handed-inserter"]=true,["fast-inserter"]=true,["small-electric-pole"]=true}
if not d or d.world_id~=x.world_id or item~=x.name or not allowed[item] then return failure("invalid_circuit_site") end
local p=x.position
local r=proto.type=="assembling-machine" and 1.49 or .49
local ground,counts={},{}
local cargo={["electronic-circuit"]=true,["iron-plate"]=true,["copper-cable"]=true,["copper-plate"]=true}
for _,row in pairs(s.find_entities_filtered{area={{p.x-r,p.y-r},{p.x+r,p.y+r}}}) do
 if row.type=="item-entity" then
  if math.abs(row.position.x-p.x)<r+.01 and math.abs(row.position.y-p.y)<r+.01 then
   local st=row.stack
   if not st.valid_for_read or st.quality.name~="normal" or not cargo[st.name] then return failure("unexpected_circuit_spill") end
   counts[st.name]=(counts[st.name] or 0)+st.count
   ground[#ground+1]=row
  end
 elseif row.type~="corpse" then return failure("circuit_site_obstructed") end
end
"""
    + _COLLECT
)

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
local expected={spill}
for _,extra in ipairs(x.additional_spills or {})do
 if boiler or #expected>=8 or extra.name~="item-on-ground" or extra.quality~="normal"
 then return failure("invalid_assembler_spill")end
 expected[#expected+1]=extra
end
local found={}
for _,row in pairs(s.find_entities_filtered{area=area})do
 if row.type=="item-entity" then
  local stack=row.stack
  local match=nil
  if stack.valid_for_read and stack.prototype.type=="item" and stack.quality.name=="normal" then
   for i,want in ipairs(expected)do
    if stack.name==want.item and stack.count==want.count
     and row.position.x==want.position.x and row.position.y==want.position.y then match=i;break end
   end
  end
  if not match then return failure("assembler_spill_changed")end
  table.remove(expected,match)
  found[#found+1]=row
 elseif row.type~="corpse" then return failure("assembler_footprint_changed") end
end
for _,ground in ipairs(found)do
 local stack=ground.stack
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
