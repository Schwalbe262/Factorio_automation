"""Hub stock drives both collectors and their transfer arms through native wires."""

from .freighter_resources import _CHECK

_FRAME = (
    _CHECK
    + r"""
local tile="space-platform-foundation"
local collector,arm,logic="asteroid-collector","fast-inserter","decider-combinator"
local chunks={"metallic-asteroid-chunk","carbonic-asteroid-chunk","oxide-asteroid-chunk"}
local function layout(h)
 local floor,devices,arms={},{},{}
 local function part(group,name,x,y,dir)
  group[#group+1]={name=name,position={x=h.position.x+x,y=h.position.y+y},direction=dir or 0}
 end
 for _,sign in ipairs({-1,1})do
  local dir=sign<0 and 12 or 4
  -- Keep the outermost column and the collector's sweep clear.
  for x=5,6 do for y=-3,-1 do part(floor,tile,sign*(x+.5),y+.5)end end
  part(devices,collector,sign*6.5,-1.5,dir)
  part(arms,arm,sign*4.5,-1.5,dir)
 end
 for _,xy in ipairs({{-.5,-6},{.5,-6},{-.5,-8}})do
  part(floor,tile,xy[1],xy[2]+.5)
  part(floor,tile,xy[1],xy[2]-.5)
  part(devices,logic,xy[1],xy[2])
 end
 for _,sign in ipairs({-1,1})do
  for y=5,7 do for x=2,4 do part(floor,tile,sign*(x+.5),y+.5)end end
  part(devices,"solar-panel",sign*3.5,6.5)
 end
 for y=5,7 do part(floor,tile,-1.5,y+.5)end
 return {floor,devices,arms}
end
local function circuit(h,units,write)
 local id=defines.wire_connector_id
 local links={}
 local function link(e,a,f,b)
  local u,v=e.get_wire_connector(a,write),f.get_wire_connector(b,write)
  if not u or not v then return false end
  if not write then return u.is_connected_to(v) end
  if #u.connections>0 or #v.connections>0 or not u.can_wire_reach(v) then return false end
  links[#links+1]={u,v}
  return true
 end
 local output=id.combinator_output_green
 for i=3,5 do
  if not link(h,id.circuit_red,units[i],id.combinator_input_red)then return false end
 end
 for i=1,2 do
  if not link(units[i+2],output,units[i],id.circuit_green) or
   not link(units[i+2],output,units[5],output)then return false end
 end
 if write then
  for _,edge in ipairs(links)do
   if not edge[1].connect_to(edge[2],false,defines.wire_origin.player)then
    for _,pair in ipairs(links)do if pair[1].is_connected_to(pair[2])then pair[1].disconnect_from(pair[2])end end
    return false
   end
  end
  h.get_or_create_control_behavior().read_contents=true
  for i,n in ipairs(chunks)do
   local signal={type="item",name=n,quality="normal"}
   units[i+2].get_or_create_control_behavior().parameters={
    conditions={{first_signal=signal,comparator="<",constant=6}},
    outputs={{signal=signal,copy_count_from_input=false,constant=1}}}
  end
  for i=1,2 do
   local cb=units[i].get_or_create_control_behavior()
   cb.read_content=false
   cb.set_filter=true
  end
  return true
 end
 if not h.get_control_behavior() or not h.get_control_behavior().read_contents then return false end
 for i,n in ipairs(chunks)do
  local cb=units[i+2].get_control_behavior()
  local params=cb and cb.parameters
  local c=params and params.conditions[1]
  local out=params and params.outputs[1]
  if not c or not c.first_signal or c.first_signal.name~=n or c.comparator~="<" or c.constant~=6
   or not out or not out.signal or out.signal.name~=n or out.copy_count_from_input or (out.constant or 1)~=1 then return false end
 end
 for i=1,2 do
  local cb=units[i].get_control_behavior()
  if not cb or not cb.set_filter or cb.read_content then return false end
 end
 return true
end
local function intake(consuming)
 local offer=equipment()
 if not offer.ok or offer.status~="succeeded" then return failure("intake_shipment_required")end
 local p=d.vulcanus_freighter.platform
 local h,s=p.hub,p.surface
 local row=d.freighter_intake
 if row and (row.hub~=offer.hub or row.platform~=p.index)then return failure("intake_hub_changed")end
 local inv=h.get_inventory(defines.inventory.hub_main)
 local function stock(n)return inv.get_item_count{name=n,quality="normal"}end
 local function ready(stage,index)
  return success{status="ready",stage=stage,index=index,hub=h.unit_number,platform=p.index}
 end
 local units={}
 for stage,parts in ipairs(layout(h))do
  if stage==3 then
   if not row.wired then return ready(0,0),units end
   if not circuit(h,units,false)then return failure("intake_wires_changed")end
  end
  local batch=row and row.orders[stage]
  local pending=false
  for i,q in ipairs(parts)do
   local order=batch and batch[i]
   local ground=s.get_tile(q.position).name
   local e=stage~=1 and s.find_entity(q.name,q.position)
   local expected=row and row.wired and row.devices[i]
   if q.name=="solar-panel" and expected then e,expected=panel_duty(h,s,e,expected)end
   if not order then
    if pending and (stage~=1 or i<=#parts-3)then break end
    if stock(q.name)<1 then return failure("intake_stock_missing")end
    return ready(stage,i)
   end
   if order.name~=q.name or order.x~=q.position.x or order.y~=q.position.y then return failure("intake_plan_changed")end
   if (stage==1 and ground~=tile) or (stage~=1 and not e) then
    if row.complete or row.orders[stage+1] or (stage==2 and row.wired) then return failure("intake_lost")end
    pending=true
   elseif stage~=1 then
    if e.force~=f or e.direction~=q.direction or e.quality.name~="normal" then return failure("intake_changed")end
    if stage==2 then
     if row.wired and expected~=e.unit_number then return failure("intake_device_replaced")end
     units[i]=e
    else
     if row.complete and row.arms[i]~=e.unit_number then return failure("intake_arm_replaced")end
     if e.pickup_target~=units[i] or e.drop_target~=h then return failure("intake_arm_misaligned")end
     units[7+i]=e
    end
   end
   if not row.complete and not row.orders[stage+1] and (stage~=2 or not row.wired) and stock(q.name)>=order.before then
    pending=true
   end
  end
  if pending then return success{status="waiting",reason="intake_construction_pending"}end
 end
 if not row.complete then return ready(4,0),units end
 for i=1,2 do
  local cb=units[7+i].get_control_behavior()
  local input=units[7+i].get_wire_connector(defines.wire_connector_id.circuit_green,false)
  if not cb or not cb.circuit_set_filters or not units[7+i].use_filters or not input or
   not input.is_connected_to(
     units[i].get_wire_connector(defines.wire_connector_id.circuit_green,false))then return failure("intake_filter_changed")end
  if units[i].energy<=0 or units[7+i].energy<=0 then return success{status="waiting",reason="intake_power"}end
 end
 for _,n in ipairs(chunks)do
  if not consuming and stock(n)<=row.initial[n] then return success{status="waiting",reason="intake_needs_"..n}end
 end
 return success{status="succeeded",reason="native collectors received all three chunk types",platform=p.index,hub=h.unit_number}
end
"""
)

SURVEY = _FRAME + "return (intake())"
BUILD = (
    _FRAME
    + r"""
local q,units=intake()
if not q.ok or q.status~="ready" or x.world_id~=d.world_id or q.platform~=x.platform or q.hub~=x.hub
 or q.stage~=x.stage or q.index~=x.index then return failure("intake_order_changed")end
local p=d.vulcanus_freighter.platform
local h,s=p.hub,p.surface
local inv=h.get_inventory(defines.inventory.hub_main)
local row=d.freighter_intake or {hub=q.hub,platform=q.platform,orders={}}
if q.stage==0 then
 if not circuit(h,units,true)then return failure("intake_wiring_unavailable")end
 row.devices={}
 for i,e in ipairs(units)do row.devices[i]=e.unit_number end
 row.wired=true
 row.initial={}
 for _,n in ipairs(chunks)do row.initial[n]=inv.get_item_count{name=n,quality="normal"}end
elseif q.stage==4 then
 local wire=defines.wire_connector_id.circuit_green
 local pairs={}
 for i=1,2 do
  local a=units[7+i].get_wire_connector(wire,true)
  local b=units[i].get_wire_connector(wire,false)
  if not a or not b or #a.connections>0 or not a.can_wire_reach(b)then return failure("intake_arm_wire_changed")end
  pairs[i]={a,b}
 end
 for i,edge in ipairs(pairs)do
  if not edge[1].connect_to(edge[2],false,defines.wire_origin.player) then
   if i==2 then pairs[1][1].disconnect_from(pairs[1][2])end
   return failure("intake_arm_wire_rejected")
  end
 end
 row.arms={}
 for i=1,2 do
  local e=units[7+i]
  local cb=e.get_or_create_control_behavior()
  cb.circuit_read_hand_contents=false
  cb.circuit_set_filters=true
  e.use_filters=true
  row.arms[i]=e.unit_number
 end
 row.complete=true
else
 local parts=layout(h)[q.stage]
 local stock={}
 for i=q.index,#parts do
  local part=parts[i]
  local n=part.name
  local before=stock[n] or inv.get_item_count{name=n,quality="normal"}
  if before<1 then return failure("intake_stock_short")end
  stock[n]=before-1
  if n==tile then
   if s.get_tile(part.position).name~="empty-space" then return failure("intake_floor_changed")end
  elseif not s.can_place_entity{name=n,position=part.position,direction=part.direction,force=f}then
   return failure("intake_site_changed_"..n)
  end
 end
 local batch=row.orders[q.stage] or {}
 local remaining={}
 for i=q.index,#parts do
  local part=parts[i]
  local n=part.name
  local before=remaining[n] or inv.get_item_count{name=n,quality="normal"}
  local ghost=s.create_entity{name=n==tile and "tile-ghost" or "entity-ghost",inner_name=n,
   position=part.position,direction=part.direction,force=f,expires=false}
  if not ghost then
   if i==q.index then return failure("intake_ghost_rejected")end
   break
  end
  batch[i]={name=n,x=part.position.x,y=part.position.y,before=before}
  remaining[n]=before-1
 end
 row.orders[q.stage]=batch
 d.freighter_resources.received=d.freighter_resources.received or f.rockets_launched
 d.freighter_intake=row
end
return success{status="running",reason="intake_order_recorded"}
"""
)


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    q = ex.game.query(SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "intake_survey_failed"))
    if q["status"] == "ready":
        return dict(
            type="freighter_intake",
            world_id=obs["world_id"],
            stage=q["stage"],
            index=q["index"],
            platform=q["platform"],
            hub=q["hub"],
            reason="build native stock-limited asteroid intake",
        )
    return dict(status=q["status"], reason=q["reason"], evidence=q)
