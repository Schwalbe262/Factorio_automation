"""Deliver another stack of iron to the paid workshop and use the returned packs."""

from . import orbital_research as research
from .core.deterministic_cargo import _CARGO, _manifest
from .rocket_feed import launch_verified

TECH = "productivity-module-2"
FILE = "orbital-productivity.json"
IRON = "iron-plate"
COUNT = 100

_BOUND = r"""
local w=d.orbital_workshop
local r=d.orbital_return
local platform=d.first_rocket_launch and d.first_rocket_launch.platform
if not platform or not platform.valid or not platform.hub or not platform.hub.valid
 or not w or not w.ordered or w.platform_index~=platform.index or f.rockets_launched<=w.baseline
 or not r or r.platform~=platform.index or not d.orbital_science or d.orbital_science.platform~=platform.index
 then return failure("resupply_workshop_changed")end
if not f.technologies["speed-module-2"].researched then
 local queued=false
 for _,tech in pairs(f.research_queue)do if tech.name=="speed-module-2" then queued=true end end
 if not queued or platform.hub.get_inventory(defines.inventory.hub_main).get_item_count{name="iron-plate",quality="normal"}>=20
  then return failure("resupply_workshop_changed")end
end
"""
SEND = _BOUND + _CARGO.replace("PROJECT", "orbital_resupply").replace("MANIFEST", _manifest({IRON: COUNT}))
SURVEY = (
    _BOUND
    + r"""
local t=d.orbital_resupply
if t and (t.platform_index~=platform.index or not t.loaded["iron-plate"]) then
 return failure("resupply_manifest_changed")end
local inventory=platform.hub.get_inventory(defines.inventory.hub_main)
return success{platform=platform.index,loaded=t~=nil,ordered=t and t.ordered or false,
 baseline=t and t.baseline,launches=f.rockets_launched,previous=w.baseline,
 iron=inventory.get_item_count{name="iron-plate",quality="normal"}}
"""
)


def _flight(ex, obs):
    launch = obs.get("launch") or {}
    if not launch_verified(obs):
        return None
    trip = ex.game.query(SURVEY)
    if not trip.get("ok") or trip["platform"] != launch.get("platform_index"):
        return None
    return trip


def _sent(trip):
    return (
        trip
        and trip["loaded"]
        and trip["ordered"]
        and isinstance(trip.get("baseline"), int)
        and trip["previous"] < trip["baseline"] < trip["launches"]
    )


def proof(ex, obs):
    trip = _flight(ex, obs)
    if not _sent(trip):
        return None
    evidence = research.proof(ex, obs, tech=TECH, file=FILE)
    if evidence:
        return dict(evidence, launch_baseline=trip["baseline"], iron_loaded=COUNT)


def lab_delivery(ex, obs, capability):
    """Use passive defense waits for existing lab stock, never another launch or research change."""
    if capability != "orbital_resupply" or obs.get("research") != TECH or not _sent(_flight(ex, obs)):
        return None
    action = research.step(ex, obs, tech=TECH, file=FILE)
    if action.get("type") == "balance_space_packs" or (
        action.get("type") in ("take", "insert") and action.get("item") == research.PACK
    ):
        return action
    return None


def during_research(ex, obs, result):
    """Use funded lab waits for the first iron flight, retaining the same manifest across jobs."""
    from .research_queue import native_queue

    if (
        result.get("reason") != "orbital_research_waiting_for_native_lab_progress"
        or result.get("status") != "waiting"
        or result.get("type")
        or research.TECH not in native_queue(obs)
    ):
        return result
    trip = _flight(ex, obs)
    if not trip or trip["ordered"] or trip["iron"] >= 20:
        return result
    action = _prepare_flight(ex, obs, trip)
    return action if action.get("type") else result


def step(ex, obs):
    trip = _flight(ex, obs)
    if not trip:
        return dict(status="blocked", reason="resupply_platform_changed")
    if trip["ordered"]:
        if not _sent(trip):
            return dict(status="waiting", reason="resupply_in_transit")
        return research.step(ex, obs, tech=TECH, file=FILE)
    return _prepare_flight(ex, obs, trip)


def _prepare_flight(ex, obs, trip):
    if not trip["loaded"] and trip["iron"] >= COUNT:
        return dict(status="waiting", reason="resupply_workshop_still_stocked")
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != obs["launch"].get("silo_unit_number"):
        return dict(status="blocked", reason="resupply_silo_changed")
    if silo.get("rocket_silo_status") != "rocket_ready":
        return ex._rocket_parts().step(obs, {})
    if not trip["loaded"] and obs["inventory"].get(IRON, 0) < COUNT:
        return ex._rocket_launch().supply.next(obs, IRON, COUNT, stage="orbital_resupply", collect_top=True)
    return dict(
        type="orbital_resupply",
        name="rocket-silo",
        position=silo["position"],
        platform_index=trip["platform"],
        reason="deliver iron to the commissioned orbital science workshop",
    )
