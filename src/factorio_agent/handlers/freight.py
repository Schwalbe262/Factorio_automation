"""Rail construction uses the same upkeep and action journal as other builders."""

from ..capability_registry import register
from .. import freight_feed, freight_fuel, freight_loading, freight_terminals, freight_train
from ..freight_track import CAPABILITY, proof, step, validate
from .upkeep import shared_upkeep


def freight_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, CAPABILITY)
    if early is not None:
        return early
    return step(ex, obs, parameters)


register(CAPABILITY, step=freight_step, proof=proof, validate=validate)


def terminal_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, freight_terminals.CAPABILITY)
    if early is not None:
        return early
    return freight_terminals.step(ex, obs, parameters)


register(freight_terminals.CAPABILITY, step=terminal_step, proof=freight_terminals.proof, validate=validate)


def feed_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, freight_feed.CAPABILITY)
    if early is not None:
        return early
    return freight_feed.step(ex, obs, parameters)


register(freight_feed.CAPABILITY, step=feed_step, proof=freight_feed.proof, validate=validate)


def fuel_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, freight_fuel.CAPABILITY)
    if early is not None:
        return early
    return freight_fuel.step(ex, obs, parameters)


register(freight_fuel.CAPABILITY, step=fuel_step, proof=freight_fuel.proof, validate=validate)


def loading_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, freight_loading.CAPABILITY)
    if early is not None:
        return early
    return freight_loading.step(ex, obs, parameters)


register(freight_loading.CAPABILITY, step=loading_step, proof=freight_loading.proof, validate=validate)


def train_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, freight_train.CAPABILITY)
    if early is not None:
        return early
    return freight_train.step(ex, obs, parameters)


register(freight_train.CAPABILITY, step=train_step, proof=freight_train.proof, validate=validate)
