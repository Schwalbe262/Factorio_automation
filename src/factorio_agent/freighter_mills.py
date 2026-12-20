"""Three fixed crusher recipes exchange directly with the hub via paired long arms."""

from .crusher_deck import _CHECK

_PLAN = (
    _CHECK
    + r"""
local function mill_layout(h)
 local groups={{},{},{}}
 local function add(i,name,x,y,dir)
  table.insert(groups[i],{name=name,position={x=h.position.x+x,y=h.position.y+y},direction=dir or 0})
 end
 local function pad(x,y,w,b)
  for j=0,b-1 do for i=0,w-1 do add(1,tile,x+i+.5,y-j+.5)end end
 end
 for _,side in ipairs({-1,1})do
  pad(side*4-1,-6,2,4)
  pad(side<0 and -6 or 3,-10,3,3)
  add(2,"crusher",side*4,-7.5)
 end
 pad(5,-4,3,3)
 add(2,"crusher",7,-4.5)
 for _,side in ipairs({-1,1})do
  add(2,"solar-panel",side*4.5,-10.5)
  add(3,"long-handed-inserter",side*3.5,-4.5,8)
  add(3,"long-handed-inserter",side*3.5,-5.5,0)
 end
 add(3,"long-handed-inserter",4.5,-3.5,12)
 add(3,"long-handed-inserter",5.5,-3.5,4)
 return groups
end
local products={"iron-ore","carbon","ice"}
local recipes={"metallic-asteroid-crushing","carbonic-asteroid-crushing","oxide-asteroid-crushing"}
local limits={100,60,50}
local function mills(consuming)
 local ticket=deck_delivery()
 if not ticket.ok or ticket.status~="succeeded" then return failure("crusher_deck_required")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_mills
 if row and (row.hub~=ticket.hub or row.platform~=p.index)then return failure("crusher_destination_changed")end
 local inv=h.get_inventory(defines.inventory.hub_main)
 local function stock(n)return inv.get_item_count{name=n,quality="normal"}end
 local function ready(stage,index)
  return success{status="ready",stage=stage,index=index,hub=h.unit_number,platform=p.index}
 end
 local units={{},{},{}}
 for stage,parts in ipairs(mill_layout(h))do
  local batch=row and row.orders[stage]
  for i,q in ipairs(parts)do
   local order=batch and batch[i]
   if not order then return ready(stage,i)end
   if order.name~=q.name or order.x~=q.position.x or order.y~=q.position.y then return failure("crusher_plan_changed")end
   local e=stage~=1 and s.find_entity(q.name,q.position)
   if (stage==1 and s.get_tile(q.position).name~=tile) or (stage~=1 and not e)then
    if row.complete or row.orders[stage+1] then return failure("crusher_lost")end
    return success{status="waiting",reason="crusher_construction_pending"}
   end
   if not row.complete and stock(q.name)>=order.before then return failure("crusher_payment_unverified")end
   if stage~=1 then
    if e.force~=f or e.direction~=q.direction or e.quality.name~="normal" then return failure("crusher_changed")end
    if row.complete and row.ids[stage][i]~=e.unit_number then return failure("crusher_replaced")end
    units[stage][i]=e
   end
  end
 end
 local id=defines.wire_connector_id.circuit_red
 local waiting
 for i,n in ipairs(products)do
  local machine,a,b=units[2][i],units[3][2*i-1],units[3][2*i]
  if a.pickup_target~=h or a.drop_target~=machine or b.pickup_target~=machine or b.drop_target~=h then
   return failure("crusher_transfer_alignment")
  end
  if row.complete then
   local recipe=machine.get_recipe()
   local cb=a.get_control_behavior()
   local c=cb and cb.circuit_condition
   c=c and (c.condition or c)
   local wire=a.get_wire_connector(id,false)
   local filter=a.get_filter(1)
   if not recipe or recipe.name~=recipes[i] or not a.use_filters or not filter or filter.name~=chunks[i]
    or not cb or not cb.circuit_enable_disable or not c or not c.first_signal or c.first_signal.name~=n
    or c.comparator~="<" or c.constant~=limits[i] or not wire or not wire.is_connected_to(h.get_wire_connector(id,false))
    then return failure("crusher_control_changed")end
   if machine.products_finished<=row.baseline[i] or (not consuming and stock(n)<=row.stock[i]) then waiting="crusher_needs_"..n end
  end
 end
 if not row.complete then return ready(4,0),units end
 if waiting then return success{status="waiting",reason=waiting}end
 return success{status="succeeded",reason="native parallel crushers returned iron ore, carbon and ice",
  platform=p.index,hub=h.unit_number,iron=stock(products[1]),carbon=stock(products[2]),ice=stock(products[3])}
end
"""
)

SURVEY = _PLAN + "return (mills())"
BUILD = (
    _PLAN
    + r"""
local q,units=mills()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.platform~=x.platform or q.hub~=x.hub
 or q.stage~=x.stage or q.index~=x.index then return failure("crusher_order_changed")end
local p=d.vulcanus_freighter.platform
local h,s=p.hub,p.surface
local inv=h.get_inventory(defines.inventory.hub_main)
local row=d.freighter_mills or {hub=q.hub,platform=q.platform,orders={}}
if q.stage==4 then
 local id=defines.wire_connector_id.circuit_red
 local hub=h.get_wire_connector(id,false)
 local links={}
 for i=1,3 do
  local a=units[3][2*i-1]
  local wire=a.get_wire_connector(id,true)
  if not wire or #wire.connections>0 or not hub or not wire.can_wire_reach(hub) or units[2][i].get_recipe()
   or not f.recipes[recipes[i]] or not f.recipes[recipes[i]].enabled then return failure("crusher_setup_changed")end
  links[i]=wire
 end
 for i,wire in ipairs(links)do
  if not wire.connect_to(hub,false,defines.wire_origin.player)then
   for j=1,i-1 do links[j].disconnect_from(hub)end
   return failure("crusher_wire_rejected")
  end
 end
 row.baseline,row.stock,row.ids={},{},{{},{},{}}
 for i,n in ipairs(products)do
  local machine,a=units[2][i],units[3][2*i-1]
  row.baseline[i]=machine.products_finished
  row.stock[i]=inv.get_item_count{name=n,quality="normal"}
  machine.set_recipe(recipes[i])
  a.use_filters=true
  a.set_filter(1,chunks[i])
  local cb=a.get_or_create_control_behavior()
  cb.circuit_condition={first_signal={type="item",name=n,quality="normal"},comparator="<",constant=limits[i]}
  cb.circuit_enable_disable=true
 end
 for stage,group in ipairs(units)do for i,e in ipairs(group)do row.ids[stage][i]=e.unit_number end end
 row.complete=true
else
 local parts=mill_layout(h)[q.stage]
 local left={}
 for i=q.index,#parts do
  local v=parts[i]
  local n=v.name
  left[n]=(left[n] or inv.get_item_count{name=n,quality="normal"})-1
  if left[n]<0 then return failure("crusher_stock_short")end
  if n==tile then
   if s.get_tile(v.position).name~="empty-space" then return failure("crusher_floor_changed")end
  elseif not s.can_place_entity{name=n,position=v.position,direction=v.direction,force=f}then
   return failure("crusher_site_changed_"..n)
  end
 end
 local batch=row.orders[q.stage] or {}
 local remaining={}
 for i=q.index,#parts do
  local v=parts[i]
  local n=v.name
  local before=remaining[n] or inv.get_item_count{name=n,quality="normal"}
  local ghost=s.create_entity{name=n==tile and "tile-ghost" or "entity-ghost",inner_name=n,
   position=v.position,direction=v.direction,force=f,expires=false}
  if not ghost then
   if i==q.index then return failure("crusher_ghost_rejected")end
   break
  end
  batch[i]={name=n,x=v.position.x,y=v.position.y,before=before}
  remaining[n]=before-1
 end
 row.orders[q.stage]=batch
 d.crusher_deck.received=d.crusher_deck.received or f.rockets_launched
 d.freighter_mills=row
end
return success{status="running",reason="crusher_order_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    q = ex.game.query(SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "crusher_survey_failed"))
    if q["status"] == "ready":
        return dict(
            type="freighter_mills",
            world_id=obs["world_id"],
            stage=q["stage"],
            index=q["index"],
            hub=q["hub"],
            platform=q["platform"],
            reason="build paired hub-fed crushers",
        )
    return dict(status=q["status"], reason=q["reason"], evidence=q)
