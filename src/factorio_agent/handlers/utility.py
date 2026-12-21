"""Utility science and subsequent orbital research."""

from functools import partial

from .. import (
    freighter,
    freighter_battery,
    freighter_chemistry,
    crusher_deck,
    freighter_drive,
    freighter_guard,
    freighter_intake,
    freighter_mills,
    freighter_payload,
    freighter_propellant,
    freighter_resources,
    freighter_route,
    vulcanus_drop,
    vulcanus_mining,
    vulcanus_receiver,
    vulcanus_supply,
    freighter_solar,
    freighter_thruster,
    freighter_water,
    freighter_wings,
    freighter_workshop,
    utility_science,
)
from ..capability_registry import register
from .rocket import _no_parameters
from .upkeep import defense_upkeep_while_waiting


def step(ex, obs, parameters):
    from ..acid_restore import restore
    from ..coal_split import balance

    repair = restore(ex, obs) or balance(ex, obs)
    if repair:
        return repair
    return defense_upkeep_while_waiting(ex, obs, utility_science.step(ex, obs))


def proof(ex, obs, result, parameters):
    return utility_science.proof(ex, obs)


def passive_defense_turn(ex, obs, capability):
    if capability == "utility_science" and obs.get("research") == "research-speed-6":
        return utility_science.ammo_wait_delivery(ex, obs)
    target = ORBITAL_TARGETS.get(capability)
    if target and obs.get("research") == target[0]:
        from .. import orbital_research

        action = orbital_research.step(ex, obs, tech=target[0], file=target[1])
        if action.get("type") == "balance_space_packs" or (
            action.get("type") in ("take", "insert") and action.get("item") == orbital_research.PACK
        ):
            return action
    return None


register("utility_science", step=step, proof=proof, validate=_no_parameters)


THRUSTER = "space-platform-thruster"
THRUSTER_FILE = "orbital-thruster-research.json"
VULCANUS = "planet-discovery-vulcanus"
VULCANUS_FILE = "vulcanus-discovery.json"
LOGISTICS = "logistic-system"
LOGISTICS_FILE = "orbital-logistics.json"
ORBITAL_TARGETS = {
    "orbital_logistics": (LOGISTICS, LOGISTICS_FILE),
    "orbital_thruster": (THRUSTER, THRUSTER_FILE),
    "discover_vulcanus": (VULCANUS, VULCANUS_FILE),
}


def thruster_step(ex, obs, parameters):
    from ..orbital_research import step

    result = step(ex, obs, tech=THRUSTER, file=THRUSTER_FILE)
    return defense_upkeep_while_waiting(ex, obs, result)


def thruster_proof(ex, obs, result, parameters):
    from ..orbital_research import proof

    return proof(ex, obs, tech=THRUSTER, file=THRUSTER_FILE)


register("orbital_thruster", step=thruster_step, proof=thruster_proof, validate=_no_parameters)


def vulcanus_step(ex, obs, parameters):
    from ..orbital_research import step

    result = step(ex, obs, tech=VULCANUS, file=VULCANUS_FILE)
    return defense_upkeep_while_waiting(ex, obs, result)


def vulcanus_proof(ex, obs, result, parameters):
    from ..orbital_research import proof

    return proof(ex, obs, tech=VULCANUS, file=VULCANUS_FILE)


register("discover_vulcanus", step=vulcanus_step, proof=vulcanus_proof, validate=_no_parameters)


def logistics_step(ex, obs, parameters):
    from ..orbital_intake import install

    wiring = install(ex, obs)
    if wiring:
        return wiring
    from ..orbital_research import step

    result = step(ex, obs, tech=LOGISTICS, file=LOGISTICS_FILE)
    return defense_upkeep_while_waiting(ex, obs, result)


def logistics_proof(ex, obs, result, parameters):
    from ..orbital_research import proof

    return proof(ex, obs, tech=LOGISTICS, file=LOGISTICS_FILE)


register("orbital_logistics", step=logistics_step, proof=logistics_proof, validate=_no_parameters)


def military_step(ex, obs, parameters):
    from ..military_science import step

    return defense_upkeep_while_waiting(ex, obs, step(ex, obs))


def military_proof(ex, obs, result, parameters):
    from ..military_science import proof

    return proof(ex, obs)


register("military_science", step=military_step, proof=military_proof, validate=_no_parameters)


def weapons_step(ex, obs, parameters):
    from ..military_science import step

    return defense_upkeep_while_waiting(ex, obs, step(ex, obs, flight=True))


def weapons_proof(ex, obs, result, parameters):
    from ..military_science import flight_proof

    return flight_proof(ex, obs)


register("freighter_weapons", step=weapons_step, proof=weapons_proof, validate=_no_parameters)

register("freighter_platform", step=freighter.step, proof=freighter.proof, validate=_no_parameters)
register("freighter_guard", step=freighter_guard.step, proof=freighter_guard.proof, validate=_no_parameters)
register("freighter_battery", step=freighter_battery.step, proof=freighter_battery.proof, validate=_no_parameters)
register("freighter_thruster", step=freighter_thruster.step, proof=freighter_thruster.proof, validate=_no_parameters)
register("freighter_drive", step=freighter_drive.step, proof=freighter_drive.proof, validate=_no_parameters)
register("freighter_resources", step=freighter_resources.step, proof=freighter_resources.proof, validate=_no_parameters)
register("freighter_intake", step=freighter_intake.step, proof=freighter_intake.proof, validate=_no_parameters)
register("crusher_deck", step=crusher_deck.step, proof=crusher_deck.proof, validate=_no_parameters)
register("freighter_mills", step=freighter_mills.step, proof=freighter_mills.proof, validate=_no_parameters)
register("freighter_chemistry", step=freighter_chemistry.step, proof=freighter_chemistry.proof, validate=_no_parameters)
register("freighter_water", step=freighter_water.step, proof=freighter_water.proof, validate=_no_parameters)
register("freighter_wings", step=freighter_wings.step, proof=freighter_wings.proof, validate=_no_parameters)
register("freighter_solar", step=freighter_solar.step, proof=freighter_solar.proof, validate=_no_parameters)
register("freighter_workshop", step=freighter_workshop.step, proof=freighter_workshop.proof, validate=_no_parameters)
register("freighter_payload", step=freighter_payload.step, proof=freighter_payload.proof, validate=_no_parameters)
register(
    "freighter_reserve", step=freighter_route.reserve_step, proof=freighter_route.reserve_proof, validate=_no_parameters
)
register("freighter_route", step=freighter_route.step, proof=freighter_route.proof, validate=_no_parameters)
register("vulcanus_drop", step=vulcanus_drop.step, proof=vulcanus_drop.proof, validate=_no_parameters)
register("vulcanus_receiver", step=vulcanus_receiver.step, proof=vulcanus_receiver.proof, validate=_no_parameters)
register("vulcanus_supply", step=vulcanus_supply.step, proof=vulcanus_supply.proof, validate=_no_parameters)
register("vulcanus_mining", step=vulcanus_mining.step, proof=vulcanus_mining.proof, validate=_no_parameters)
register(
    "vulcanus_expansion",
    step=partial(vulcanus_mining.step, expand=True),
    proof=partial(vulcanus_mining.proof, expand=True),
    validate=_no_parameters,
)
register(
    "freighter_repeat", step=freighter_route.repeat_step, proof=freighter_route.repeat_proof, validate=_no_parameters
)
register(
    "freighter_propellant", step=freighter_propellant.step, proof=freighter_propellant.proof, validate=_no_parameters
)
