"""Deliver the collection and crushing equipment to the commissioned freighter."""

from .core.deterministic_cargo import _CARGO, _manifest
from .freighter_drive import _PLAN
from .freighter_guard import load_kit

KIT = {"asteroid-collector": 2, "crusher": 3, "fast-inserter": 6, "decider-combinator": 3, "solar-panel": 16}
_RECEIPT = r"""
local function RECEIPT()
 local drive=mount()
 if not drive.ok or drive.status~="succeeded" then return failure("freighter_drive_required")end
 local trip=d.PROJECT
 if trip and (trip.hub~=drive.hub or trip.platform_index~=drive.platform_index or trip.engine~=drive.unit)then
  return failure("freighter_equipment_destination_changed")
 end
 local status="cargo"
 if trip and trip.ordered then
  status="in_transit"
  if trip.received and trip.received>trip.baseline and trip.received<=f.rockets_launched then
   status="succeeded"
  elseif f.rockets_launched>trip.baseline then
   local hub=d.vulcanus_freighter.platform.hub.get_inventory(defines.inventory.hub_main)
   status="succeeded"
   for _,item in ipairs({MANIFEST})do
    if not trip.loaded[item.name] or hub.get_item_count{name=item.name,quality="normal"}<trip.before[item.name]+item.count then
     status="in_transit"
    end
   end
  end
 end
 return success{status=status,hub=drive.hub,platform_index=drive.platform_index,engine=drive.unit,
  launches=f.rockets_launched,loaded=trip and trip.loaded or {}}
end
"""


def shipment(frame, project, kit, receipt, *, legacy_foundations=None):
    manifest = "{" + _manifest(kit) + "}"
    if legacy_foundations:
        old = _manifest({"space-platform-foundation": legacy_foundations})
        manifest = (
            '(trip and trip.loaded["space-platform-foundation"] and not trip.loaded.pump and {'
            + old
            + "} or "
            + manifest
            + ")"
        )
    check = frame + _RECEIPT.replace("RECEIPT", receipt).replace("PROJECT", project).replace("{MANIFEST}", manifest)
    send = (
        check
        + r"""
local q=RECEIPT()
if not q.ok or q.status~="cargo" or x.world_id~=d.world_id or x.platform_index~=q.platform_index
 or x.hub~=q.hub or x.launches~=q.launches or x.engine~=q.engine then return failure("equipment_order_changed")end
""".replace("RECEIPT", receipt)
    )
    send += (
        _CARGO.replace("d.first_rocket_launch", "d.vulcanus_freighter")
        .replace("PROJECT", project)
        .replace("{MANIFEST}", manifest)
        .replace("trip or {loaded={}", "trip or {hub=x.hub,engine=x.engine,loaded={}")
    )
    return check, send


_CHECK, SEND = shipment(_PLAN, "freighter_resources", KIT, "equipment")
SURVEY = _CHECK + "return equipment()"


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    q = ex.game.query(SURVEY)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "equipment_survey_failed"))
    if q["status"] == "succeeded":
        return dict(status="succeeded", reason="freighter resource equipment delivered", evidence=q)
    if q["status"] != "cargo":
        return dict(status="waiting", reason="freighter equipment in transit")
    action = load_kit(ex, obs, q, KIT, "freighter_resources", "ship asteroid collectors, crushers and solar power")
    if action.get("type") == "freighter_resources":
        action["engine"] = q["engine"]
    if action.get("status") == "waiting" and not (q.get("loaded") or {}).get("crusher"):
        from .electric_engine_supply import supply
        from .handlers.research import _batch_iron

        def feed(machine):
            return _batch_iron(ex, obs, machine, "feed circuits for freighter motors")

        return supply(ex.production_rows, obs, orbital=True, feed_iron=feed) or action
    return action
