"""One paid thruster and a combat reserve for the armed freighter at Nauvis."""

from .core.deterministic_cargo import _CARGO, _manifest
from .freighter_battery import _FRAME
from .freighter_guard import AMMO, RESERVE, load_kit

KIT = {"thruster": 1, AMMO: 40}

_CHECK = (
    _FRAME
    + r"""
local function inspect_drive()
 local defense=battery()
 if not defense.ok or defense.status~="succeeded" then return defense end
 local trip=d.freighter_thruster
 if trip and (trip.hub~=defense.hub or trip.platform_index~=defense.platform) then
  return failure("thruster_destination_changed")
 end
 local hub=d.vulcanus_freighter.platform.hub.get_inventory(defines.inventory.hub_main)
 local guns=0
 for _,n in ipairs(defense.ammo)do guns=guns+n end
 local status="cargo"
 if trip and trip.ordered then
  status="in_transit"
  local spare=hub.get_item_count{name="piercing-rounds-magazine",quality="normal"}
  local drive=hub.get_item_count{name="thruster",quality="normal"}
  local deck=d.freighter_deck
  if deck and deck.hub==defense.hub and deck.platform_index==defense.platform and deck.orders and deck.orders[21] then
   local engine=d.vulcanus_freighter.platform.surface.find_entity("thruster",deck.orders[21].position)
   if engine and engine.force==f and (not deck.unit or deck.unit==engine.unit_number) and drive<deck.orders[21].before then
    drive=drive+1
   end
  end
  if f.rockets_launched>trip.baseline and drive>=trip.before.thruster+1 and
   spare+guns>=trip.before["piercing-rounds-magazine"]+trip.guns+AMOUNT then status="succeeded" end
 end
 return success{status=status,platform_index=defense.platform,hub=defense.hub,guns=guns,
  launches=f.rockets_launched,loaded=trip and trip.loaded or {}}
end
""".replace("AMOUNT", str(KIT[AMMO]))
)
SURVEY = _CHECK + "return inspect_drive()"
SEND = (
    _CHECK
    + r"""
local offer=inspect_drive()
if not offer.ok or offer.status~="cargo" or x.world_id~=d.world_id or x.hub~=offer.hub
 or x.launches~=offer.launches then return failure("thruster_order_changed")end
if offer.loaded.thruster and not offer.loaded["piercing-rounds-magazine"] then
 local count=0
 for i=1,#inv do
  local st=inv[i]
  if st.valid_for_read and st.name=="piercing-rounds-magazine" and st.quality.name=="normal" then
   if st.ammo~=prototypes.item[st.name].magazine_size then return failure("thruster_partial_magazine")end
   count=count+st.count
  end
 end
 if count<REQUIRED then return failure("thruster_reserve_changed")end
end
""".replace("REQUIRED", str(KIT[AMMO] + RESERVE))
    + _CARGO.replace("d.first_rocket_launch", "d.vulcanus_freighter")
    .replace("PROJECT", "freighter_thruster")
    .replace("MANIFEST", _manifest(KIT))
    .replace("trip or {loaded={}", "trip or {hub=x.hub,loaded={}")
    .replace("trip.before={}", "trip.guns=offer.guns;trip.before={}")
)


def proof(ex, obs, result, parameters):
    state = ex.game.query(SURVEY)
    return state if state.get("ok") and state.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    state = ex.game.query(SURVEY)
    if not state.get("ok"):
        return dict(status="blocked", reason=state.get("reason", "thruster_survey_failed"))
    if state["status"] == "succeeded":
        return dict(status="succeeded", reason="freighter thruster and reserve delivered", evidence=state)
    if state["status"] != "cargo":
        return dict(status="waiting", reason="freighter_thruster_waiting_for_delivery_or_battery")
    return load_kit(ex, obs, state, KIT, "freighter_thruster", "deliver freighter thruster and spare magazines")
