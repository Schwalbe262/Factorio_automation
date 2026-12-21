"""First paid defense shipment to the dedicated freighter, while still at Nauvis."""

from .core.deterministic_cargo import _CARGO, _manifest
from .freighter import proof as platform_proof

AMMO = "piercing-rounds-magazine"
KIT = {"space-platform-foundation": 25, "gun-turret": 4, "fast-inserter": 4, "solar-panel": 1, AMMO: 16}
RESERVE = 10

_CHECK = r"""
local function inspect()
 local starter=d.vulcanus_freighter
 local p=starter and starter.platform
 local science=d.first_rocket_launch and d.first_rocket_launch.platform
 if not starter or not starter.ordered or not p or not p.valid or not science or not science.valid or
  p.index==science.index or not p.space_location or p.space_location.name~="nauvis" or not p.hub or not p.hub.valid or
  p.hub.force~=f or f.rockets_launched<=starter.baseline then return failure("guard_destination_changed") end
 local trip=d.freighter_guard_kit
 local hub=p.hub.get_inventory(defines.inventory.hub_main)
 if not hub or not hub.valid or (trip and (trip.platform_index~=p.index or trip.hub~=p.hub.unit_number)) then
  return failure("guard_hub_changed")
 end
 local status="cargo"
 if trip and trip.ordered then
  status="succeeded"
  local used=d.freighter_battery
  if used and used.hub==p.hub.unit_number and used.platform==p.index and #used.orders>0 and f.rockets_launched>trip.baseline then
   return success{status=status,platform_index=p.index,hub=p.hub.unit_number,launches=f.rockets_launched,commissioning=true}
  end
  for _,q in ipairs({MANIFEST})do
   if not trip.loaded[q.name] or not trip.before[q.name] then return failure("guard_manifest_changed")end
   if f.rockets_launched<=trip.baseline or hub.get_item_count{name=q.name,quality="normal"}<trip.before[q.name]+q.count then
    status="in_transit"
   end
  end
 end
 return success{status=status,platform_index=p.index,hub=p.hub.unit_number,launches=f.rockets_launched,
  loaded=trip and trip.loaded or {}}
end
""".replace("MANIFEST", _manifest(KIT))
SURVEY = _CHECK + "return inspect()"
SEND = (
    _CHECK
    + r"""
local offer=inspect()
if not offer.ok or offer.status~="cargo" or d.world_id~=x.world_id or x.hub~=offer.hub or x.launches~=offer.launches then
 return failure("guard_order_changed")
end
if offer.loaded["solar-panel"] and not offer.loaded["piercing-rounds-magazine"] then
 local count=0
 for i=1,#inv do
  local v=inv[i]
  if v.valid_for_read and v.name=="piercing-rounds-magazine" and v.quality.name=="normal" then
   if v.ammo~=prototypes.item[v.name].magazine_size then return failure("guard_partial_magazine")end
   count=count+v.count
  end
 end
 if count<REQUIRED then return failure("guard_reserve_changed")end
end
""".replace("REQUIRED", str(KIT[AMMO] + RESERVE))
    + _CARGO.replace("d.first_rocket_launch", "d.vulcanus_freighter")
    .replace("PROJECT", "freighter_guard_kit")
    .replace("MANIFEST", _manifest(KIT))
    .replace("trip or {loaded={}", "trip or {hub=x.hub,loaded={}")
)


def proof(ex, obs, result, parameters):
    if platform_proof(ex, obs, result, parameters):
        state = ex.game.query(SURVEY)
        if state.get("ok") and state.get("status") == "succeeded":
            return state
    return None


def step(ex, obs, parameters):
    state = ex.game.query(SURVEY)
    if not state.get("ok"):
        return dict(status="blocked", reason=state.get("reason", "guard_survey_failed"))
    if state["status"] == "succeeded":
        return dict(status="succeeded", reason="freighter defense kit delivered", evidence=state)
    if state["status"] != "cargo":
        return dict(status="waiting", reason="guard_in_transit")
    return load_kit(ex, obs, state, KIT, "freighter_guard_kit", "supply freighter defenses")


def stage_repair_deck(ex, obs, *, outstanding=0):
    """Prebuild repair tiles while retaining the first pad and any unshipped infill."""
    from .freighter_route import SPARES
    from .handlers.rocket import _foundation_steel
    from .orbital_return import PAD

    if obs.get("crafting_queue"):
        return None
    target = dict(SPARES)
    target["space-platform-foundation"] += outstanding
    steel = "steel-plate"
    target[steel] = 0
    if not obs["inventory"].get(PAD):
        recipe = ex.catalog.recipe_for_product(PAD)
        if not recipe:
            return None
        target[steel] = sum(i["amount"] for i in recipe["ingredients"] if i["name"] == steel)
    return _foundation_steel(ex, obs, orbital=target)


def _processor_supply(ex, obs, silo, action):
    """Cover the remaining rocket bill and at most one following freight launch."""
    from .electric_engine_supply import processing_iron
    from .rocket_feed import launch_verified
    from .rocket_stages import silo_spec

    if (
        not launch_verified(obs)
        or obs.get("crafting_queue")
        or silo.get("rocket_silo_status") != "building_rocket"
        or obs["tick"] < getattr(ex, "next_freight_processor", 0)
    ):
        return None
    spec = silo_spec(ex.catalog)
    parts = spec["parts_required"]
    item = "processing-unit"
    cost = spec["part_ingredients"].get(item, 0)
    remaining = max(0, (parts - silo["rocket_parts"]) * cost - silo["inventory"].get(item, 0))
    target = remaining + (0 if action == "freighter_spares" else parts * cost)
    if not target:
        return None
    ex.next_freight_processor = obs["tick"] + 180
    turn = processing_iron(ex, obs, stock_target=target)
    if turn and turn.get("type"):
        return turn
    return None


def load_kit(ex, obs, state, kit, action, reason):
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != obs["launch"]["silo_unit_number"]:
        return dict(status="blocked", reason="freighter_silo_changed")
    loaded = state.get("loaded") or {}
    if silo.get("rocket_silo_status") != "rocket_ready":
        result = ex._rocket_parts().step(obs, {})
        if not loaded:
            from .oil_speed import fuel_upgrade

            if upgrade := fuel_upgrade(ex, obs, result):
                return upgrade
        if result.get("status") == "waiting" and not loaded and not result.get("type"):
            from .handlers.rocket import _foundation_steel

            if turn := _processor_supply(ex, obs, silo, action):
                return turn
            item = "space-platform-foundation"
            if item in kit and (feed := _foundation_steel(ex, obs, orbital=kit)):
                return feed
            if action in ("solar_fill", "freighter_payload"):
                return stage_repair_deck(ex, obs, outstanding=kit.get(item, 0)) or result
        return result
    for item, n in kit.items():
        if loaded.get(item):
            continue
        held = obs["inventory"].get(item, 0)
        if item == AMMO:
            if held < n + RESERVE:
                from .factory_ammo_transfer import bus_stock, factory_magazine_action

                need = n + RESERVE - held
                if bus_stock(ex._piercing_factory(), obs) < 100 + need:
                    return dict(status="waiting", reason="guard_preserving_ground_ammo")
                return factory_magazine_action(ex.game, obs, need, [1, 2], bus=True)
        elif held < n:
            if item == "space-platform-foundation":
                # A batch can finish while the actor is crafting. Collect the
                # outstanding balance without cancelling any paid queue.
                output = ex.bootstrap._take_output(obs, item, n - held)
                if output and output.get("count") == n - held:
                    return output
            if any(q.get("recipe") == item for q in obs.get("crafting_queue") or ()):
                return dict(status="waiting", reason="guard_equipment_crafting")
            if item == "space-platform-foundation":
                from .handlers.rocket import _foundation_steel

                if feed := _foundation_steel(ex, obs, orbital=kit):
                    return feed
            result = ex._rocket_launch().supply.next(obs, item, n, stage="freighter_guard", collect_top=True)
            if (
                item == "electric-furnace"
                and result.get("status") == "waiting"
                and (result.get("evidence") or {}).get("item") in ("plastic-bar", "advanced-circuit")
            ):
                if pickup := _furnace_circuits(ex, obs):
                    return pickup
            if (
                item == "space-platform-foundation"
                and result.get("type") == "craft"
                and result.get("recipe") == item
                and any(e.get("recipe") == item and e.get("status_name") == "working" for e in obs["entities"])
            ):
                # Keep the actor free to feed steel and collect parallel output.
                return dict(status="waiting", reason="foundation_assemblers_producing_payload")
            return result
        break
    return dict(
        type=action,
        name="rocket-silo",
        position=silo["position"],
        world_id=obs["world_id"],
        platform_index=state["platform_index"],
        hub=state["hub"],
        launches=state["launches"],
        reason=reason,
    )


def _furnace_circuits(ex, obs):
    """Cover one furnace recipe from the commissioned red belt without taking science reserves."""
    from .oil_speed import RED, collect_red
    from .production_science import _reserve_blue_lane

    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not blue.get("bindings")
        or _reserve_blue_lane(ex, obs, blue)
    ):
        return None
    recipe = ex.catalog.recipe_for_product("electric-furnace") or {}
    cost = next((int(i["amount"]) for i in recipe.get("ingredients", ()) if i["name"] == RED), 0)
    return collect_red(obs, blue, cost - obs["inventory"].get(RED, 0), track_batch=True)
