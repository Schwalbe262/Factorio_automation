"""The rocket tail: ``rocket_silo``, ``rocket_parts``, ``rocket_launch`` (``rocket_stages``, ``rocket_feed``)."""

from __future__ import annotations

from ..capability_registry import register
from ..silo_steel_supply import supply as steel_supply
from .upkeep import defense_upkeep_while_waiting, growth_turn, shared_upkeep


def _no_parameters(parameters):
    if not isinstance(parameters, dict) or parameters:
        raise ValueError("this capability accepts no parameters")


def _foundation_steel(ex, obs, *, orbital=False):
    """Use a backed-up steel feed to finish the paid launch payload."""
    from ..transport import xy

    item, steel = "space-platform-foundation", "steel-plate"
    if not obs.get("technologies", {}).get("rocket-silo") or obs.get("crafting_queue"):
        return None
    row = ex.production_rows.state(item) or {}
    if (
        not (
            row.get("phase") == "verified"
            or (row.get("phase") == "build" and steel in row.get("plan", {}).get("assisted_inputs", {}))
        )
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or row.get("item") != item
    ):
        return None
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    tail = row["line"]["tail"]["chest"]
    chest = live.get((tail["name"], xy(tail)))
    pack = "space-platform-starter-pack"
    if not chest:
        return None
    if isinstance(orbital, dict):
        needs = orbital
    elif orbital:
        from ..core.deterministic_cargo import PAYLOAD, WORKSHOP

        trip = obs["launch"].get("workshop" if orbital == "orbital_workshop" else "delivery") or {}
        if trip.get("ordered") or (trip.get("loaded") or {}).get(item):
            return None
        needs = WORKSHOP if orbital == "orbital_workshop" else PAYLOAD
    else:
        if obs["inventory"].get(pack):
            return None
        recipe = ex.catalog.recipe_for_product(pack) or {}
        needs = {i["name"]: int(i["amount"]) for i in recipe.get("ingredients", [])}
    missing = needs.get(item, 0) - chest["inventory"].get(item, 0) - obs["inventory"].get(item, 0)
    if missing <= 0:
        return None
    from ..parallel_foundation import cable_supply, extend, steel_targets

    action, extra = extend(ex, obs, row, missing)
    if action:
        return action
    missing, candidates = steel_targets(row, extra, live, missing)
    if missing <= 0:
        return None
    if candidates:
        working, _, machine = min(candidates, key=lambda candidate: candidate[:2])
        spare = obs["inventory"].get(steel, 0) - needs.get(steel, 0)
        if spare < 20:
            action = ex.bootstrap._take_output(dict(obs, feeding_foundation=True), steel, 50)
            if action and action.get("type") == "take_many" and action["count"] == 50:
                return action
            return steel_supply(ex, obs, foundation=True)
        return dict(
            type="insert",
            item=steel,
            count=min(spare, 50, missing * 20),
            name=machine["name"],
            position=machine["position"],
            world_id=obs["world_id"],
            unit_number=machine["unit_number"],
            expected_recipe=item,
            inventory="crafter_input",
            reason="stage steel for the next foundation cycle"
            if working
            else "supply steel for the launch foundation row",
        )
    return cable_supply(ex, obs, row, missing)


def _stage_step(ex, obs, parameters, capability, controller):
    # Urgent perimeter work and pending repair cleanup already ran in executors.
    if not growth_turn(ex, obs):
        early, _ = shared_upkeep(ex, obs, capability)
        if early is not None:
            return early
    launch = obs.get("launch") or {}
    if capability == "rocket_silo" and any(
        row.get("recipe") == "rocket-silo" for row in obs.get("crafting_queue") or ()
    ):
        # The first silo has already consumed its materials. Do not collect
        # another bill while the engine finishes the queued craft.
        return defense_upkeep_while_waiting(ex, obs, dict(status="waiting", reason="rocket_silo_crafting"))
    if (
        capability == "rocket_launch"
        and not launch.get("ordered")
        and any(row.get("recipe") == "space-platform-starter-pack" for row in obs.get("crafting_queue") or ())
    ):
        wait = dict(status="waiting", reason="rocket_launch_starter_pack_crafting")
        return defense_upkeep_while_waiting(ex, obs, wait)
    result = controller().step(obs, parameters or {})
    if capability == "rocket_launch" and launch.get("ordered"):
        return defense_upkeep_while_waiting(ex, obs, result)
    result = _supply_wait(ex, obs, result, capability)
    return defense_upkeep_while_waiting(ex, obs, result)


def _supply_wait(ex, obs, result, capability):
    """Keep the second rocket and its paid payload supplied during production waits."""
    orbital = capability in ("orbital_delivery", "orbital_workshop")
    if capability == "rocket_silo":
        from ..rocket_stages import silo_material

        if material := silo_material(ex, obs, result):
            return material
    key = "workshop" if capability == "orbital_workshop" else "delivery"
    if orbital and ((obs.get("launch") or {}).get(key) or {}).get("ordered"):
        return result
    if result.get("status") == "waiting" and (result.get("evidence") or {}).get("item") == "processing-unit":
        from ..circuit_split import share
        from ..electric_engine_supply import processing_iron, silo_motors
        from .research import _circuit_iron

        # Research no longer owns a turn after silo unlock. Release its
        # splitter priority before hauling material to a starved processor.
        unlocked = obs.get("technologies", {}).get("rocket-silo")
        action = share(ex.production_rows, obs) if unlocked else None
        if not action and capability == "rocket_silo" and unlocked:
            action = silo_motors(ex, obs)
        result = action or processing_iron(ex, obs) or _circuit_iron(ex, obs, launch=True) or result
    if (
        (orbital or capability == "rocket_silo")
        and result.get("status") == "waiting"
        and (result.get("evidence") or {}).get("item") == "electric-engine-unit"
    ):
        from ..electric_engine_supply import silo_motors, supply
        from .research import _batch_iron

        def feed(machine):
            return _batch_iron(ex, obs, machine, "feed motor circuits")

        if not orbital:
            return silo_motors(ex, obs, feed_iron=feed) or result
        result = supply(ex.production_rows, obs, orbital=True, feed_iron=feed) or result
    if capability != "rocket_silo" and result.get("status") == "waiting":
        from ..oil_speed import fuel_upgrade

        if upgrade := fuel_upgrade(ex, obs, result):
            return upgrade
        result = _foundation_steel(ex, obs, orbital=capability if orbital else False) or result
    return result


def rocket_silo_step(ex, obs, parameters):
    return _stage_step(ex, obs, parameters, "rocket_silo", ex._rocket_silo)


def rocket_silo_proof(ex, obs, result, parameters):
    return ex._rocket_silo().proof(obs, parameters or {})


def rocket_parts_step(ex, obs, parameters):
    return _stage_step(ex, obs, parameters, "rocket_parts", ex._rocket_parts)


def rocket_parts_proof(ex, obs, result, parameters):
    return ex._rocket_parts().proof(obs, parameters or {})


def rocket_launch_step(ex, obs, parameters):
    return _stage_step(ex, obs, parameters, "rocket_launch", ex._rocket_launch)


def rocket_launch_proof(ex, obs, result, parameters):
    return ex._rocket_launch().proof(obs, parameters or {})


def rocket_launch_record(ex, obs, action, receipt, parameters):
    ex._rocket_launch().record_action(obs, action, receipt)


def orbital_step(ex, obs, parameters, *, workshop=False):
    from ..orbital_delivery import step

    capability = "orbital_workshop" if workshop else "orbital_delivery"
    if not growth_turn(ex, obs):
        early, _ = shared_upkeep(ex, obs, capability)
        if early is not None:
            return early
    result = _supply_wait(ex, obs, step(ex, obs, workshop=workshop), capability)
    return defense_upkeep_while_waiting(ex, obs, result)


def orbital_proof(ex, obs, result, parameters):
    from ..orbital_delivery import proof

    return proof(obs)


def workshop_proof(ex, obs, result, parameters):
    from ..orbital_delivery import proof

    return proof(obs, workshop=True)


def workshop_step(ex, obs, parameters):
    return orbital_step(ex, obs, parameters, workshop=True)


def collector_step(ex, obs, parameters):
    result = ex.site.collector_site()
    solar = result.get("ok") and result.get("status") == "succeeded"
    if solar:
        result = ex.site.solar_site()
    if not result.get("ok"):
        return dict(status="blocked", reason=result.get("reason", "platform_survey_failed"))
    if result["status"] == "ready":
        site = result["site"]
        return dict(
            type="orbital_solar" if solar else "orbital_collector",
            position=site["position"],
            platform_index=site["platform_index"],
            direction=site["direction"],
            reason="request native platform construction from delivered stock",
        )
    if result["status"] == "succeeded":
        return dict(status="succeeded", reason="platform collector powered and space science unlocked", evidence=result)
    return defense_upkeep_while_waiting(ex, obs, result)


def collector_proof(ex, obs, result, parameters):
    current = ex.site.collector_site()
    if current.get("ok") and current.get("status") == "succeeded":
        panel = ex.site.solar_site()
        if panel.get("ok") and panel.get("status") == "succeeded" and panel.get("collector_energy", 0) > 0:
            return dict(current, solar=panel)
    return None


def crusher_step(ex, obs, parameters):
    result = ex.site.crusher_site()
    if not result.get("ok"):
        return dict(status="blocked", reason=result.get("reason", "platform_survey_failed"))
    if result["status"] == "ready":
        site = result["site"]
        return dict(
            type="orbital_crusher",
            position=site["position"],
            platform_index=site["platform_index"],
            direction=site["direction"],
            reason="build the delivered crusher beside a hub transfer lane",
        )
    if result["status"] == "succeeded":
        return dict(status="succeeded", reason="platform crusher has native power", evidence=result)
    return defense_upkeep_while_waiting(ex, obs, result)


def crusher_proof(ex, obs, result, parameters):
    live = ex.site.crusher_site()
    if live.get("ok") and live.get("status") == "succeeded" and live.get("crusher_energy", 0) > 0:
        return live
    return None


def collection_step(ex, obs, parameters):
    current = ex.site.collection_site()
    if not current.get("ok"):
        return dict(status="blocked", reason=current.get("reason", "collection_survey_failed"))
    if current["status"] == "ready":
        return dict(type="orbital_collection", **current["site"], reason="unload asteroid chunks into the platform hub")
    if current["status"] == "succeeded":
        return dict(status="succeeded", reason="asteroid chunks entered the hub", evidence=current)
    return defense_upkeep_while_waiting(ex, obs, current)


def collection_proof(ex, obs, result, parameters):
    current = ex.site.collection_site()
    if current.get("ok") and current.get("status") == "succeeded" and current.get("received", 0) > 0:
        return current
    return None


def crushing_step(ex, obs, parameters):
    current = ex.site.crushing_site()
    if not current.get("ok"):
        return dict(status="blocked", reason=current.get("reason", "crushing_survey_failed"))
    if current["status"] == "ready":
        return dict(type="orbital_crushing", **current["site"], reason="operate the paid platform crusher")
    if current["status"] == "succeeded":
        return dict(status="succeeded", reason="ice and carbon received by the platform hub", evidence=current)
    return defense_upkeep_while_waiting(ex, obs, current)


def crushing_proof(ex, obs, result, parameters):
    current = ex.site.crushing_site()
    if (
        current.get("ok")
        and current.get("status") == "succeeded"
        and min(current.get("ice", 0), current.get("carbon", 0)) > 0
    ):
        return current
    return None


def space_science_step(ex, obs, parameters):
    current = ex.site.orbital_science_site()
    if not current.get("ok"):
        return dict(status="blocked", reason=current.get("reason", "space_science_survey_failed"))
    if current["status"] == "ready":
        return dict(type="orbital_science", **current["site"], reason="build and run the platform science line")
    if current["status"] == "succeeded":
        return dict(status="succeeded", reason="space science received in the platform hub", evidence=current)
    return defense_upkeep_while_waiting(ex, obs, current)


def space_science_proof(ex, obs, result, parameters):
    current = ex.site.orbital_science_site()
    if current.get("ok") and current.get("status") == "succeeded" and current.get("received", 0) > 0:
        return current
    return None


def return_step(ex, obs, parameters):
    from ..orbital_return import step

    return step(ex, obs)


def return_proof(ex, obs, result, parameters):
    from ..orbital_return import proof

    return proof(ex, obs)


def orbital_research_step(ex, obs, parameters):
    from ..orbital_research import step
    from ..orbital_resupply import during_research

    return during_research(ex, obs, step(ex, obs))


def orbital_research_proof(ex, obs, result, parameters):
    from ..orbital_research import proof

    return proof(ex, obs)


def production_step(ex, obs, parameters):
    from ..production_science import step

    return defense_upkeep_while_waiting(ex, obs, step(ex, obs))


def production_proof(ex, obs, result, parameters):
    from ..production_science import proof

    return proof(ex, obs)


register("production_science", step=production_step, proof=production_proof, validate=_no_parameters)


def resupply_step(ex, obs, parameters):
    from ..orbital_resupply import step

    result = step(ex, obs)
    if result.get("status") == "waiting" and (result.get("evidence") or {}).get("item") == "processing-unit":
        result = _supply_wait(ex, obs, result, "orbital_resupply")
    return defense_upkeep_while_waiting(ex, obs, result)


def resupply_proof(ex, obs, result, parameters):
    from ..orbital_resupply import proof

    return proof(ex, obs)


register("orbital_resupply", step=resupply_step, proof=resupply_proof, validate=_no_parameters)
register("orbital_research", step=orbital_research_step, proof=orbital_research_proof, validate=_no_parameters)
register("orbital_return", step=return_step, proof=return_proof, validate=_no_parameters)
register("orbital_science", step=space_science_step, proof=space_science_proof, validate=_no_parameters)
register("orbital_crushing", step=crushing_step, proof=crushing_proof, validate=_no_parameters)
register("orbital_workshop", step=workshop_step, proof=workshop_proof, validate=_no_parameters)
register("orbital_collection", step=collection_step, proof=collection_proof, validate=_no_parameters)
register("orbital_crusher", step=crusher_step, proof=crusher_proof, validate=_no_parameters)
register("orbital_collector", step=collector_step, proof=collector_proof, validate=_no_parameters)
register("orbital_delivery", step=orbital_step, proof=orbital_proof, validate=_no_parameters)
register("rocket_silo", step=rocket_silo_step, proof=rocket_silo_proof, validate=_no_parameters)
register("rocket_parts", step=rocket_parts_step, proof=rocket_parts_proof, validate=_no_parameters)
register(
    "rocket_launch",
    step=rocket_launch_step,
    proof=rocket_launch_proof,
    validate=_no_parameters,
    record_action=rocket_launch_record,
)
