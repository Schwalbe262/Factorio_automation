"""Plan on the live hub perimeter. Only construction ghosts are requested."""

_SURVEY = r"""
local first=d and d.first_rocket_launch
local p=first and first.platform
if not p or not p.valid or not p.hub or not p.hub.valid then return failure("platform_missing") end
local trip=d.orbital_delivery
if not trip or not trip.ordered or trip.platform_index~=p.index or f.rockets_launched<=trip.baseline then
 return failure("platform_delivery_not_ordered")
end
local h=p.hub
local surface=h.surface
local inventory=h.get_inventory(defines.inventory.hub_main)
local function count(name) return inventory.get_item_count{name=name,quality="normal"} end
local collector=crusher and "crusher" or solar and "solar-panel" or "asteroid-collector"
local key=crusher and "orbital_crusher" or solar and "orbital_solar" or "orbital_collector"
local built=nil
if solar then
 local prior=d.orbital_collector
 if not prior or not prior.ordered or prior.site.platform_index~=p.index then return failure("platform_collector_missing") end
 built=surface.find_entity("asteroid-collector",prior.site.position)
 if not built or not built.valid or built.force~=f then return failure("platform_collector_missing") end
end
if crusher then
 local prior=d.orbital_solar
 if not prior or not prior.ordered or prior.site.platform_index~=p.index then return failure("platform_panel_missing") end
 local panel=surface.find_entity("solar-panel",prior.site.position)
 if not panel or not panel.valid or panel.force~=f then return failure("platform_panel_missing") end
end
local tile="space-platform-foundation"
local function plan(dx,dy,dir,offset)
 local box=h.bounding_box
 local function edge(a,b,v,mid)
  if v<0 then return math.floor(a)-1.5 end
  if v>0 then return math.ceil(b)+1.5 end
  return math.floor(mid)+0.5+offset
 end
 local x=edge(box.left_top.x,box.right_bottom.x,dx,h.position.x)
 local y=edge(box.left_top.y,box.right_bottom.y,dy,h.position.y)
 local missing={}
 local transfer=nil
 if not solar then
  transfer={x=x-dx,y=y-dy}
  if surface.count_entities_filtered{position=transfer,force=f}>0 then return nil end
  local floor=surface.get_tile(transfer).name
  if floor=="empty-space" then table.insert(missing,transfer)
  elseif floor~=tile then return nil end
  x=x+dx;y=y+dy
 end
 for i=-1,1 do
  for j=-1,(solar and 1 or 4) do
   local pos={x=x+dx*j-dy*i,y=y+dy*j+dx*i}
   local t=surface.get_tile(pos).name
   if not solar and j>=1 then
    if t~="empty-space" then return nil end
   elseif t=="empty-space" and (not solar or j>=0) then
    table.insert(missing,pos)
   elseif t~=tile then return nil end
  end
 end
 local area={{x-1.4,y-1.4},{x+1.4,y+1.4}}
 if solar and surface.count_entities_filtered{area=area,force=f}>0 then return nil end
 if surface.count_entities_filtered{area=area,type={"resource","entity-ghost","tile-ghost"}}>0 then return nil end
 local pos={x=x,y=y}
 if #missing==0 and not surface.can_place_entity{name=collector,position=pos,direction=dir,force=f} then return nil end
 return {position=pos,direction=solar and 0 or dir,missing=missing,platform_index=p.index,transfer=transfer}
end
local function crushing_site()
 local box=h.bounding_box
 local best=nil
 for _,side in ipairs({-1,1}) do
  local edge=side<0 and math.floor(box.left_top.x) or math.ceil(box.right_bottom.x)
  for _,shift in ipairs({0,-1,1,-2,2}) do
   local y=math.floor(h.position.y)+0.5+shift
   local candidate={platform_index=p.index,position={x=edge+side*2,y=y},direction=0,missing={}}
   local valid=true
   for i=0,2 do
    for j=-1,1 do
     local pos={x=edge+side*(i+0.5),y=y+j}
     local t=surface.get_tile(pos).name
     if t=="empty-space" then table.insert(candidate.missing,pos)
     elseif t~=tile then valid=false end
    end
   end
   local cx=edge+side*1.5
   local area={{cx-1.4,y-1.4},{cx+1.4,y+1.4}}
   if valid and surface.count_entities_filtered{area=area}==0 and
    (#candidate.missing>0 or surface.can_place_entity{name=collector,position=candidate.position,direction=0,force=f}) and
    (not best or #candidate.missing<#best.missing) then best=candidate end
  end
 end
 return best
end
local function best()
 if crusher then return crushing_site() end
 local choice=nil
 for _,offset in ipairs({0,-1,1,-2,2}) do
  for _,v in ipairs({{0,-1,0},{1,0,4},{0,1,8},{-1,0,12}}) do
   local c=plan(v[1],v[2],v[3],offset)
   if c and (not choice or #choice.missing>#c.missing) then choice=c end
  end
 end
 return choice
end
local project=d[key]
local function view()
 if not project then
  local site=best()
  if not site then return failure("platform_no_collector_site") end
  if count(collector)<1 or count(tile)<#site.missing then return failure("platform_materials_missing") end
  return success{status="ready",site=site}
 end
 local site=project.site
 if site.platform_index~=p.index then return failure("platform_changed") end
 for _,pos in ipairs(site.missing) do
  if surface.get_tile(pos).name~=tile then
   if surface.count_entities_filtered{position=pos,name="tile-ghost",force=f}>0 then
    return success{status="waiting",reason="platform_foundation_pending"}
   end
   if count(tile)<1 then return failure("platform_foundation_missing") end
   return success{status="ready",site=site,foundation=pos}
  end
 end
 local e=surface.find_entity(collector,site.position)
 if e and e.valid and e.force==f and e.direction==site.direction then
  if not project.ordered or count(collector)>=project.before or count(tile)>project.tiles_before-#site.missing then
   return failure("platform_payment_unproven")
  end
  if not f.technologies["space-science-pack"].researched then
   return success{status="waiting",reason="platform_collector_trigger_pending"}
  end
  if crusher and not (e.energy>0) then return success{status="waiting",reason="crusher_power_pending"} end
  if solar and not (built.energy>0) then return success{status="waiting",reason="collector_power_pending"} end
  return success{status="succeeded",unit=e.unit_number,site=site,tick=game.tick,foundation_used=#site.missing,
    collector_energy=solar and built.energy or nil,crusher_energy=crusher and e.energy or nil}
 end
 if project.ordered then return success{status="waiting",reason="platform_collector_pending"} end
 return success{status="ready",site=site}
end
"""

_BUILD = r"""
local q=view()
if not q.ok or q.status~="ready" then return q end
local site=q.site
if site.platform_index~=x.platform_index or site.direction~=x.direction or
 site.position.x~=x.position.x or site.position.y~=x.position.y then return failure("platform_site_changed") end
if not project then
 project={site=site,before=count(collector),tiles_before=count(tile)}
 d[key]=project
 q=view()
 if not q.ok or q.status~="ready" then return q end
end
if q.foundation then
 local ghost=surface.create_entity{name="tile-ghost",inner_name=tile,position=q.foundation,force=f,expires=false}
 if not ghost then return failure("platform_tile_ghost_rejected") end
 return success{status="running",reason="platform_foundation_ordered"}
end
if count(collector)<1 or not surface.can_place_entity{name=collector,position=site.position,direction=site.direction,force=f}
 then return failure("platform_collector_site_blocked") end
local ghost=surface.create_entity{name="entity-ghost",inner_name=collector,position=site.position,direction=site.direction,force=f,expires=false}
if not ghost then return failure("platform_collector_ghost_rejected") end
project.ordered=true
return success{status="running",reason=crusher and "platform_crusher_ordered" or solar and "platform_panel_ordered" or "platform_collector_ordered"}
"""

SURVEY = "local crusher,solar=false,false;" + _SURVEY
OBSERVE = SURVEY + "return view()"
BUILD = SURVEY + _BUILD
OBSERVE_SOLAR = "local crusher,solar=false,true;" + _SURVEY + "return view()"
BUILD_SOLAR = "local crusher,solar=false,true;" + _SURVEY + _BUILD
OBSERVE_CRUSHER = "local crusher,solar=true,true;" + _SURVEY + "return view()"
BUILD_CRUSHER = "local crusher,solar=true,true;" + _SURVEY + _BUILD
