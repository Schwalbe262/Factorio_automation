"""One assisted courier round. All identities are checked before the first transfer."""

SCIENCE_ROUND = """
if not d or x.world_id~=d.world_id or not inv or #x.moves<2 or #x.moves>32 then
 return failure("science_round_changed") end
local recipes={
 grenade={coal=true,["iron-plate"]=true},
 ["stone-wall"]={["stone-brick"]=true},
 ["military-science-pack"]={grenade=true,["stone-wall"]=true,["piercing-rounds-magazine"]=true},
 ["flying-robot-frame"]={["steel-plate"]=true,battery=true,["electronic-circuit"]=true,["electric-engine-unit"]=true},
 ["utility-science-pack"]={["processing-unit"]=true,["flying-robot-frame"]=true,["low-density-structure"]=true},
 ["iron-stick"]={["iron-plate"]=true},
 rail={["iron-stick"]=true,["steel-plate"]=true,stone=true},
 ["electric-furnace"]={["steel-plate"]=true,["stone-brick"]=true,["advanced-circuit"]=true},
 ["productivity-module"]={["electronic-circuit"]=true,["advanced-circuit"]=true},
 ["production-science-pack"]={rail=true,["electric-furnace"]=true,["productivity-module"]=true}}
local routes={}
if x.district_fuel and (#x.moves>6 or inv.get_item_count({name="coal",quality="normal"})<16+8*#x.moves) then
 return success{status="waiting",reason="district_fuel_reserve"} end
for i,v in ipairs(x.moves) do
 local e=target(v.position,v.name)
 if not e or not v.unit_number or e.unit_number~=v.unit_number or e.force~=f or v.world_id~=x.world_id
  or (not x.district_fuel and not e.is_connected_to_electric_network()) or type(v.count)~="number" or v.count<1 or v.count>200
  or v.count%1~=0 then return failure("science_round_target_changed") end
 local take=v.type=="take"
 if x.district_fuel then
  local r=e.name=="stone-furnace" and e.get_recipe()
  local expected=v.expected_recipe or "iron-plate"
  if not r or (expected~="iron-plate" and expected~="copper-plate") or r.name~=expected
   or e.status~=defines.entity_status.no_fuel or v.type~="insert"
   or v.inventory~="fuel" or v.item~="coal" or v.count~=8 then
   return success{status="waiting",reason="district_fuel_changed"} end
 elseif e.name=="lab" then
  if v.type~="insert" or v.inventory~="lab_input" or (v.item~="production-science-pack" and v.item~="utility-science-pack" and v.item~="military-science-pack") then
   return failure("science_round_lab_changed") end
 elseif e.name=="chemical-plant" then
  local r=e.get_recipe()
  if not r or r.name~="battery" or v.expected_recipe~=r.name or not (
   (take and v.inventory=="crafter_output" and v.item==r.name) or
   (v.type=="insert" and v.inventory=="crafter_input" and v.count<=20 and
    (v.item=="iron-plate" or v.item=="copper-plate"))) then
   return failure("science_round_recipe_changed") end
 else
  local r=(e.name=="assembling-machine-2" or e.name=="assembling-machine-1") and e.get_recipe()
  if not r or r.name~=v.expected_recipe then return failure("science_round_recipe_changed") end
  if r.name=="logistic-science-pack" then
   if e.name~="assembling-machine-1" or v.type~="insert" or v.inventory~="crafter_input"
    or (v.item~="inserter" and v.item~="transport-belt") or v.count>10 then
    return failure("science_round_green_changed") end
  elseif r.name=="advanced-circuit" then
   if v.type~="insert" or v.inventory~="crafter_input" or v.count>10
    or (v.item~="plastic-bar" and (v.item~="electronic-circuit" or v.count~=10)) then
    return failure("science_round_red_input_changed") end
  elseif r.name=="electronic-circuit" then
   if v.type~="insert" or v.inventory~="crafter_input" or v.item~="iron-plate" then
    return failure("science_round_circuit_changed") end
  elseif e.name~="assembling-machine-2" or not recipes[r.name] or
   not ((take and v.inventory=="crafter_output" and r.name==v.item) or
   (v.type=="insert" and v.inventory=="crafter_input" and recipes[r.name][v.item])) then
   return failure("science_round_recipe_changed") end
 end
 local slot=e.get_inventory(defines.inventory[v.inventory])
 if not slot then return failure("science_round_slot_changed") end
 routes[i]={src=take and slot or inv,dest=take and inv or slot}
end
local moved=0
local counts={}
for i,v in ipairs(x.moves) do
 local r=routes[i]
 local n=math.min(v.count,r.src.get_item_count({name=v.item,quality="normal"}))
 local k=n>0 and r.dest.insert{name=v.item,quality="normal",count=n} or 0
 if k>0 then
  local paid=r.src.remove{name=v.item,quality="normal",count=k}
  if paid<k then r.dest.remove{name=v.item,quality="normal",count=k-paid} end
  k=paid
 end
 counts[i]=k
 moved=moved+k
end
return success{status=moved>0 and "succeeded" or "waiting",moved=moved,counts=counts}
"""
