"""Second launch to the existing hub, using the silo and ordinary actor stock."""

PAYLOAD = {"asteroid-collector": 1, "crusher": 1, "solar-panel": 1, "space-platform-foundation": 27, "inserter": 1}
_MANIFEST = ",".join(f'{{name="{name}",count={count}}}' for name, count in PAYLOAD.items())

CARGO_LUA = r"""
local first=d.first_rocket_launch
local p=first and first.platform
if not first or not first.ordered or not p or not p.valid or p.index~=x.platform_index or
 not p.hub or not p.hub.valid or f.rockets_launched<=first.baseline then return failure("orbital_destination_changed") end
local silo=target(x.position,"rocket-silo")
if not silo or silo.force~=f or silo.unit_number~=first.silo_unit_number then return failure("orbital_silo_changed") end
local trip=d.orbital_delivery
if trip and trip.ordered then return success{status="waiting",reason="orbital_in_transit"} end
if silo.rocket_silo_status~=defines.rocket_silo_status.rocket_ready then
 return success{status="waiting",reason="orbital_rocket_not_ready"}
end
local hub=p.hub.get_inventory(defines.inventory.hub_main)
local cargo=nil
for _,name in ipairs({"rocket_silo_rocket","rocket_silo_attached_cargo_unit"}) do
 local index=defines.inventory[name]
 if index then local ok,v=pcall(function() return silo.get_inventory(index) end);if ok and v then cargo=v;break end end
end
if not hub or not cargo or not cargo.valid then return failure("orbital_inventory_missing") end
local items={MANIFEST}
local amounts={}
for _,item in ipairs(items) do amounts[item.name]=item.count end
if trip and trip.platform_index~=p.index then return failure("orbital_destination_changed") end
trip=trip or {loaded={},platform_index=p.index}
for _,v in pairs(cargo.get_contents()) do
 if not trip.loaded[v.name] or v.count~=amounts[v.name] or v.quality~="normal" then return failure("orbital_cargo_conflict") end
end
for _,item in ipairs(items) do
 local name,n=item.name,item.count
 local stack={name=name,count=n,quality="normal"}
 if trip.loaded[name] then
  if cargo.get_item_count{name=name,quality="normal"}~=n then return failure("orbital_cargo_changed") end
 else
  if inv.get_item_count{name=name,quality="normal"}<n then return failure("orbital_item_missing") end
  local inserted=cargo.insert(stack)
  if inserted~=n then
   if inserted>0 then cargo.remove{name=name,count=inserted,quality="normal"} end
   return failure("orbital_insert_failed")
  end
  if inv.remove(stack)~=n then cargo.remove(stack);return failure("orbital_payment_failed") end
  trip.loaded[name]=true
  d.orbital_delivery=trip
  return success{status="running",reason="orbital_item_loaded",item=name}
 end
end
trip.before={}
for _,item in ipairs(items) do trip.before[item.name]=hub.get_item_count{name=item.name,quality="normal"} end
trip.baseline=f.rockets_launched
if not silo.launch_rocket({type=defines.cargo_destination.space_platform,space_platform=p}) then
 return success{status="waiting",reason="orbital_launch_not_ready"}
end
trip.ordered=true
return success{status="running",reason="orbital_launch_ordered"}
""".replace("MANIFEST", _MANIFEST)

OBSERVE_CARGO_LUA = r"""
local trip=d.orbital_delivery
if not trip then return nil end
local stock={}
if hub and hub.valid and platform.index==trip.platform_index then
 local inventory=hub.get_inventory(defines.inventory.hub_main)
 if inventory then
  for name in pairs(trip.loaded) do stock[name]=inventory.get_item_count{name=name,quality="normal"} end
 end
end
return {platform_index=trip.platform_index,loaded=trip.loaded,ordered=trip.ordered or false,
 baseline=trip.baseline,before=trip.before,stock=stock}
"""
