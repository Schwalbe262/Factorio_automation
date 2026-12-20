"""Commission paid platform ghosts in order and retain the native device identities."""

INSTALL = r"""
local function inspect_rows(row,groups,h,s)
 local inv=h.get_inventory(defines.inventory.hub_main)
 local built={}
 for stage,parts in ipairs(groups)do
  built[stage]={}
  local batch=row and row.orders[stage]
  for i,v in ipairs(parts)do
   local order=batch and batch[i]
   if not order then return success{status="ready",stage=stage,index=i}end
   if order.name~=v.name or order.x~=v.position.x or order.y~=v.position.y or order.dir~=v.direction then
    return failure("platform_order_changed")
   end
   local floor=v.name==tile
   local e=not floor and s.find_entity(v.name,v.position)
   if (floor and s.get_tile(v.position).name~=tile) or (not floor and not e)then
    if row.complete or row.orders[stage+1]then return failure("platform_equipment_lost")end
    return success{status="waiting",reason="platform_ghost_pending"}
   end
   if not row.complete and inv.get_item_count{name=v.name,quality="normal"}>=order.before then
    return failure("platform_payment_unverified")
   end
   if not floor then
    if e.force~=f or e.quality.name~="normal" or (v.name~="pipe" and e.direction~=v.direction)
     or (row.complete and order.unit~=e.unit_number) then return failure("platform_device_changed")end
    built[stage][i]=e
   end
  end
 end
 return nil,built
end
local function order_rows(row,parts,q,h,s)
 local inv=h.get_inventory(defines.inventory.hub_main)
 local left={}
 for i=q.index,#parts do
  local v=parts[i]
  local name=v.name
  left[name]=(left[name] or inv.get_item_count{name=name,quality="normal"})-1
  if left[name]<0 then return failure("platform_stock_short_"..name)end
  if name==tile then
   if s.get_tile(v.position).name~="empty-space" then return failure("platform_deck_changed")end
  elseif not s.can_place_entity{name=name,position=v.position,direction=v.direction,force=f}then
   return failure("platform_site_changed_"..name)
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
   if i==q.index then return failure("platform_ghost_rejected")end
   break
  end
  batch[i]={name=n,x=v.position.x,y=v.position.y,dir=v.direction,before=before}
  remaining[n]=before-1
 end
 row.orders[q.stage]=batch
 return success{status="running",reason="platform_batch_ordered"}
end
local function bind_rows(row,built)
 for stage,group in ipairs(built)do
  for i,e in pairs(group)do row.orders[stage][i].unit=e.unit_number end
 end
 row.complete=true
end
"""


def proposal(ex, obs, survey, action, reason):
    q = ex.game.query(survey)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "platform_survey_failed"))
    if q["status"] == "ready":
        action = dict(
            type=action,
            world_id=obs["world_id"],
            stage=q["stage"],
            index=q["index"],
            platform=q["platform"],
            hub=q["hub"],
            reason=reason,
        )
        if "engine" in q:
            action["engine"] = q["engine"]
        if "ghost" in q:
            action["ghost"] = q["ghost"]
        return action
    return dict(status=q["status"], reason=q["reason"], evidence=q)
