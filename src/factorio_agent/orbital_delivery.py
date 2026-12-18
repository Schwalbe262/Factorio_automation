"""Supply the first platform only after native starter pack delivery."""

from .core.deterministic_cargo import PAYLOAD
from .rocket_feed import launch_verified


def proof(obs):
    launch = obs.get("launch") or {}
    trip = launch.get("delivery") or {}
    if not (
        launch_verified(obs)
        and trip.get("ordered")
        and trip.get("platform_index") == launch.get("platform_index")
        and isinstance(trip.get("baseline"), int)
        and launch["baseline"] < trip["baseline"] < launch["rockets_launched"]
    ):
        return None
    for item in PAYLOAD:
        before = (trip.get("before") or {}).get(item)
        stock = (trip.get("stock") or {}).get(item, 0)
        if not (trip.get("loaded") or {}).get(item) or before is None or stock < before + PAYLOAD[item]:
            return None
    return dict(tick=obs["tick"], rockets_launched=launch["rockets_launched"], **trip)


def step(ex, obs):
    launch = obs.get("launch") or {}
    if not launch_verified(obs) or not launch.get("platform_index"):
        return dict(status="blocked", reason="orbital_destination_missing")
    trip = launch.get("delivery") or {}
    if trip.get("ordered"):
        evidence = proof(obs)
        if evidence:
            return dict(
                status="succeeded",
                reason="platform received collector, crusher, solar panel and foundations",
                evidence=evidence,
            )
        return dict(status="waiting", reason="orbital_in_transit")
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != launch.get("silo_unit_number"):
        return dict(status="blocked", reason="orbital_silo_changed")
    if silo.get("rocket_silo_status") != "rocket_ready":
        return ex._rocket_parts().step(obs, {})
    solar_ready = (obs.get("enabled_recipes") or {}).get("solar-panel")
    for item in PAYLOAD:
        if item == "solar-panel" and not solar_ready:
            continue
        if (trip.get("loaded") or {}).get(item) or obs["inventory"].get(item, 0) >= PAYLOAD[item]:
            continue
        if any(row.get("recipe") == item for row in obs.get("crafting_queue") or ()):
            return dict(status="waiting", reason="orbital_crafting_" + item)
        return ex._rocket_launch().supply.next(obs, item, PAYLOAD[item], stage="orbital_delivery", collect_top=True)
    if not solar_ready:
        return dict(status="waiting", reason="orbital_waiting_for_solar_energy")
    return dict(
        type="orbital_delivery",
        name="rocket-silo",
        position=silo["position"],
        platform_index=launch["platform_index"],
        reason="send paid equipment to the first platform",
    )
