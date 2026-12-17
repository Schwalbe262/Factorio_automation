"""The rocket tail: ``rocket_silo``, ``rocket_parts``, ``rocket_launch`` (``rocket_stages``, ``rocket_feed``)."""

from __future__ import annotations

from ..capability_registry import register
from .upkeep import defense_upkeep_while_waiting, growth_turn, shared_upkeep


def _no_parameters(parameters):
    if not isinstance(parameters, dict) or parameters:
        raise ValueError("this capability accepts no parameters")


def _stage_step(ex, obs, parameters, capability, controller):
    # Urgent perimeter work and pending repair cleanup already ran in executors.
    if not growth_turn(ex, obs):
        early, _ = shared_upkeep(ex, obs, capability)
        if early is not None:
            return early
    result = controller().step(obs, parameters or {})
    if result.get("status") == "waiting" and (result.get("evidence") or {}).get("item") == "processing-unit":
        from ..electric_engine_supply import processing_iron
        from .research import _circuit_iron

        result = processing_iron(ex, obs) or _circuit_iron(ex, obs, launch=True) or result
    return defense_upkeep_while_waiting(ex, obs, result)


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


register("rocket_silo", step=rocket_silo_step, proof=rocket_silo_proof, validate=_no_parameters)
register("rocket_parts", step=rocket_parts_step, proof=rocket_parts_proof, validate=_no_parameters)
register(
    "rocket_launch",
    step=rocket_launch_step,
    proof=rocket_launch_proof,
    validate=_no_parameters,
    record_action=rocket_launch_record,
)
