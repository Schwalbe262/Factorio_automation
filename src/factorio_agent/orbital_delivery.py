"""Supply the first platform only after native starter pack delivery."""

from .core.deterministic_cargo import PAYLOAD, WORKSHOP
from .rocket_feed import launch_verified


def proof(obs, *, workshop=False):
    launch = obs.get("launch") or {}
    trip = launch.get("workshop" if workshop else "delivery") or {}
    payload = WORKSHOP if workshop else PAYLOAD
    if not (
        launch_verified(obs)
        and trip.get("ordered")
        and trip.get("platform_index") == launch.get("platform_index")
        and isinstance(trip.get("baseline"), int)
        and launch["baseline"] < trip["baseline"] < launch["rockets_launched"]
    ):
        return None
    if workshop:
        prior = launch.get("delivery") or {}
        if (
            not prior.get("ordered")
            or prior.get("platform_index") != launch["platform_index"]
            or not isinstance(prior.get("baseline"), int)
            or trip["baseline"] <= prior["baseline"]
        ):
            return None
    for item in payload:
        before = (trip.get("before") or {}).get(item)
        stock = (trip.get("stock") or {}).get(item, 0)
        if not (trip.get("loaded") or {}).get(item) or before is None or stock < before + payload[item]:
            return None
    return dict(tick=obs["tick"], rockets_launched=launch["rockets_launched"], **trip)


def step(ex, obs, *, workshop=False):
    launch = obs.get("launch") or {}
    if not launch_verified(obs) or not launch.get("platform_index"):
        return dict(status="blocked", reason="orbital_destination_missing")
    trip = launch.get("workshop" if workshop else "delivery") or {}
    payload = WORKSHOP if workshop else PAYLOAD
    stage = "orbital_workshop" if workshop else "orbital_delivery"
    if trip.get("ordered"):
        evidence = proof(obs, workshop=workshop)
        if evidence:
            return dict(
                status="succeeded",
                reason="platform received workshop supplies"
                if workshop
                else "platform received collector, crusher, solar panel and foundations",
                evidence=evidence,
            )
        if workshop and trip.get("spilled"):
            silo, _ = ex._rocket_silo().silo(obs)
            if silo and silo.get("unit_number") == launch.get("silo_unit_number"):
                return dict(
                    type=stage,
                    name="rocket-silo",
                    position=silo["position"],
                    platform_index=launch["platform_index"],
                    reason="recover spilled workshop cargo from the platform",
                )
        return dict(status="waiting", reason="orbital_in_transit")
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != launch.get("silo_unit_number"):
        return dict(status="blocked", reason="orbital_silo_changed")
    from .late_water import restore

    water = restore(ex, obs)
    if water:
        return water
    if silo.get("rocket_silo_status") != "rocket_ready":
        return ex._rocket_parts().step(obs, {})
    solar_ready = (obs.get("enabled_recipes") or {}).get("solar-panel")
    for item in payload:
        if item == "solar-panel" and not solar_ready:
            continue
        if (trip.get("loaded") or {}).get(item) or obs["inventory"].get(item, 0) >= payload[item]:
            continue
        if any(row.get("recipe") == item for row in obs.get("crafting_queue") or ()):
            return dict(status="waiting", reason="orbital_crafting_" + item)
        return ex._rocket_launch().supply.next(obs, item, payload[item], stage=stage, collect_top=True)
    if not solar_ready:
        return dict(status="waiting", reason="orbital_waiting_for_solar_energy")
    return dict(
        type=stage,
        name="rocket-silo",
        position=silo["position"],
        platform_index=launch["platform_index"],
        reason="send paid equipment to the first platform",
    )
