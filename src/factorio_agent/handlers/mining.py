"""Mining and coal: electric coal, outposts, paired mining, dedicated materials, steam coal, coal recovery."""

from __future__ import annotations

from ..capability_registry import register
from .upkeep import defense_upkeep_while_waiting, shared_upkeep


def electric_coal_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "electric_coal")
    if early is not None:
        return early
    # During cutover the old source may be absent for one observed
    # action. Do not run ensure_power here and rebuild that old drill.
    result = ex.electric_coal.step(obs)
    from ..power_coal_feed import publish_planned_feed  # drops the feed's upgrade site once the drill is electric

    return publish_planned_feed(ex, obs) or result


def electric_coal_proof(ex, obs, result, parameters):
    return ex.electric_coal.proof(obs)


def power_coal_tap_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "power_coal_tap")
    if early is not None:
        return early
    return ex.power_coal_tap.step(obs)


def power_coal_tap_proof(ex, obs, result, parameters):
    return ex.power_coal_tap.proof(obs)


def mine_trunk_lane_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "mine_trunk_lane")
    if early is not None:
        return early
    return ex.trunk_lane.step(obs, parameters or {})


def mine_trunk_lane_proof(ex, obs, result, parameters):
    return ex.trunk_lane.proof(obs, parameters or {})


def validate_mine_trunk_lane(parameters):
    from ..trunk_lane import validate_parameters

    validate_parameters(parameters)


def trunk_return_feed_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "trunk_return_feed")
    if early is not None:
        return early
    return ex.trunk_return_feed.step(obs, parameters or {})


def trunk_return_feed_proof(ex, obs, result, parameters):
    return ex.trunk_return_feed.proof(obs, parameters or {})


def validate_trunk_return_feed(parameters):
    from ..trunk_return_feed import validate_parameters

    validate_parameters(parameters)


def mining_outpost_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "mining_outpost")
    if early is not None:
        return early
    result = ex.builder.ensure_power(obs)
    if result.get("status") != "succeeded":
        return result
    return ex.outposts.step(obs, parameters or {})


def mining_outpost_proof(ex, obs, result, parameters):
    return ex.outposts.proof(obs, parameters or {})


def remote_smelting_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "remote_smelting")
    if early is not None:
        return early
    result = ex.builder.ensure_power(obs)
    if result.get("status") != "succeeded":
        return result
    return ex.remote_smelting(parameters["resource"]).step(obs, parameters)


def remote_smelting_proof(ex, obs, result, parameters):
    return ex.remote_smelting(parameters["resource"]).proof(obs, parameters)


def validate_remote_smelting(parameters):
    from ..remote_smelting import validate_parameters

    validate_parameters(parameters)


def bus_lane_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "bus_lane")
    if early is not None:
        return early
    return ex.bus_lane(parameters["item"]).step(obs, parameters)


def bus_lane_proof(ex, obs, result, parameters):
    return ex.bus_lane(parameters["item"]).proof(obs, parameters)


def validate_bus_lane(parameters):
    from ..bus_lane import validate_parameters

    validate_parameters(parameters)


def validate_mining_outpost(parameters):
    from ..outposts import validate_parameters

    validate_parameters(parameters)


def paired_mining_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "paired_mining")
    if early is not None:
        return early
    return ex.paired_mining.step(obs)


def paired_mining_proof(ex, obs, result, parameters):
    return ex.paired_mining.proof(obs)


def dedicated_materials_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "dedicated_materials")
    if early is not None:
        return early
    return ex.material_supply.step(obs, parameters or {})


def dedicated_materials_proof(ex, obs, result, parameters):
    return ex.material_supply.proof(obs, parameters or {})


def validate_dedicated_materials(parameters):
    from ..material_supply import validate_material

    validate_material(parameters)


def chemical_coal_supply_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "chemical_coal_supply")
    if early is not None:
        return early
    return ex.chemical_coal.step(obs, {"resource": "coal"})


def chemical_coal_supply_proof(ex, obs, result, parameters):
    return ex.chemical_coal.proof(obs, {"resource": "coal"})


def steam_expansion_step(ex, obs, parameters):
    # Executor already handled pending repairs, urgent perimeter work and restoration.
    # Allow one expansion step between rounds of quiet repairs and mall maintenance.
    tick = obs.get("tick", 0)
    if (parameters or {}).get("stage", 1) > 1 and tick >= getattr(ex, "next_steam_turn", 0):
        ex.next_steam_turn = tick + 180
        ex.builder._sync(obs)
        return ex._steam_stage(parameters).step(obs)
    early, _ = shared_upkeep(ex, obs, "steam_expansion")
    if early is not None:
        return early
    return ex._steam_stage(parameters).step(obs)


def steam_expansion_proof(ex, obs, result, parameters):
    return ex._steam_stage(parameters).proof(obs)


def validate_steam_expansion(parameters):
    from ..power_growth import stage_of

    if not isinstance(parameters, dict):
        raise ValueError("steam_expansion parameters must be an object")
    stage_of(parameters)


def steam_coal_reroute_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "steam_coal_reroute")
    if early is not None:
        return early
    return ex.steam_coal_reroute.step(obs, parameters or {})


def steam_coal_reroute_proof(ex, obs, result, parameters):
    return ex.steam_coal_reroute.proof(obs)


def legacy_coal_cleanup_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "legacy_coal_cleanup")
    if early is not None:
        return early
    return ex.legacy_coal_cleanup.step(obs, parameters or {})


def legacy_coal_cleanup_proof(ex, obs, result, parameters):
    return ex.legacy_coal_cleanup.proof(obs)


def ore_transport_reroute_step(ex, obs, parameters):
    early, _ = shared_upkeep(ex, obs, "ore_transport_reroute")
    if early is not None:
        return early
    return ex.ore_transport_reroute.step(obs, parameters or {})


def ore_transport_reroute_proof(ex, obs, result, parameters):
    return ex.ore_transport_reroute.proof(obs)


def base_coal_recovery_step(ex, obs, parameters):
    # Runs without starter upkeep; only perimeter upkeep may act while it waits.
    ex.builder._sync(obs)
    result = ex._coal_recovery().step(obs)
    return defense_upkeep_while_waiting(ex, obs, result, bastion=False)


def base_coal_recovery_proof(ex, obs, result, parameters):
    return ex.base_coal_recovery.proof(obs) if ex.base_coal_recovery is not None else None


register("electric_coal", step=electric_coal_step, proof=electric_coal_proof)
register("power_coal_tap", step=power_coal_tap_step, proof=power_coal_tap_proof)
register("mine_trunk_lane", step=mine_trunk_lane_step, proof=mine_trunk_lane_proof, validate=validate_mine_trunk_lane)
register(
    "trunk_return_feed",
    step=trunk_return_feed_step,
    proof=trunk_return_feed_proof,
    validate=validate_trunk_return_feed,
)
register("mining_outpost", step=mining_outpost_step, proof=mining_outpost_proof, validate=validate_mining_outpost)
register("remote_smelting", step=remote_smelting_step, proof=remote_smelting_proof, validate=validate_remote_smelting)
register("bus_lane", step=bus_lane_step, proof=bus_lane_proof, validate=validate_bus_lane)
register("paired_mining", step=paired_mining_step, proof=paired_mining_proof)
register(
    "dedicated_materials",
    step=dedicated_materials_step,
    proof=dedicated_materials_proof,
    validate=validate_dedicated_materials,
)
register("chemical_coal_supply", step=chemical_coal_supply_step, proof=chemical_coal_supply_proof)
register("steam_expansion", step=steam_expansion_step, proof=steam_expansion_proof, validate=validate_steam_expansion)
register("steam_coal_reroute", step=steam_coal_reroute_step, proof=steam_coal_reroute_proof)
register("legacy_coal_cleanup", step=legacy_coal_cleanup_step, proof=legacy_coal_cleanup_proof)
register("ore_transport_reroute", step=ore_transport_reroute_step, proof=ore_transport_reroute_proof)
register("base_coal_recovery", step=base_coal_recovery_step, proof=base_coal_recovery_proof)
