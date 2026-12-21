"""Rail construction uses the same upkeep and action journal as other builders."""

from ..capability_registry import register
from ..freight_track import CAPABILITY, proof, step, validate
from .upkeep import shared_upkeep


def freight_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, CAPABILITY)
    if early is not None:
        return early
    return step(ex, obs, parameters)


register(CAPABILITY, step=freight_step, proof=proof, validate=validate)
