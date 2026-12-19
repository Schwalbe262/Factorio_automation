"""Post-launch utility science."""

from .. import utility_science
from ..capability_registry import register
from .rocket import _no_parameters
from .upkeep import defense_upkeep_while_waiting


def step(ex, obs, parameters):
    return defense_upkeep_while_waiting(ex, obs, utility_science.step(ex, obs))


def proof(ex, obs, result, parameters):
    return utility_science.proof(ex, obs)


register("utility_science", step=step, proof=proof, validate=_no_parameters)
