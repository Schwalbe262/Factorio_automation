"""Commission a second platform without repurposing the science station."""

from .core.deterministic_launch import LAUNCH_PAYLOAD
from .rocket_feed import launch_verified

SURVEY = """
local t=d.vulcanus_freighter
if not t then return success{tick=game.tick} end
local p=t.platform
if p and not p.valid then return failure("freighter_lost") end
local hub=p and p.hub
return success{tick=game.tick,platform=p and p.index,hub=hub and hub.valid and hub.unit_number,
 location=p and p.space_location and p.space_location.name,baseline=t.baseline,ordered=t.ordered,
 launches=f.rockets_launched,silo=t.silo_unit_number,ordered_tick=t.ordered_tick}
"""


def _evidence(obs, trip):
    launch = obs["launch"]
    if (
        trip.get("ok")
        and trip.get("ordered")
        and trip.get("platform")
        and trip["platform"] != launch["platform_index"]
        and trip.get("hub")
        and trip.get("location") == "nauvis"
        and trip.get("silo") == launch["silo_unit_number"]
        and trip["launches"] > trip["baseline"]
    ):
        return dict(trip, station=launch["platform_index"])
    return None


def proof(ex, obs, result, parameters):
    return _evidence(obs, ex.game.query(SURVEY)) if launch_verified(obs) else None


def step(ex, obs, parameters):
    if not launch_verified(obs) or not obs.get("technologies", {}).get("planet-discovery-vulcanus"):
        return dict(status="blocked", reason="freighter_needs_station_and_discovery")
    trip = ex.game.query(SURVEY)
    if not trip.get("ok"):
        return dict(status="blocked", reason=trip.get("reason", "freighter_survey_failed"))
    launch = obs["launch"]
    if trip.get("ordered"):
        evidence = _evidence(obs, trip)
        if evidence:
            return dict(status="succeeded", reason="freighter hub commissioned in Nauvis orbit", evidence=evidence)
        return dict(status="waiting", reason="freighter_starter_in_transit")
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != launch["silo_unit_number"]:
        return dict(status="blocked", reason="freighter_silo_changed")
    from .handlers.rocket import _foundation_steel, _supply_wait

    if any(row.get("recipe") == LAUNCH_PAYLOAD for row in obs.get("crafting_queue") or ()):
        return dict(status="waiting", reason="freighter_starter_pack_crafting")
    if silo.get("rocket_silo_status") != "rocket_ready":
        return _supply_wait(ex, obs, ex._rocket_parts().step(obs, {}), "rocket_parts")
    if "baseline" not in trip and not obs["inventory"].get(LAUNCH_PAYLOAD):
        # Restock both cells before collecting isolated single tiles from the chest.
        feed = _foundation_steel(ex, obs)
        if feed:
            return feed
        result = ex._rocket_launch().supply.next(obs, LAUNCH_PAYLOAD, 1, stage="rocket_launch")
        return _supply_wait(ex, obs, result, "rocket_launch")
    return dict(
        type="freighter_launch",
        name="rocket-silo",
        position=silo["position"],
        world_id=obs["world_id"],
        silo=silo["unit_number"],
        station=launch["platform_index"],
        reason="launch Vulcanus freighter starter",
    )
