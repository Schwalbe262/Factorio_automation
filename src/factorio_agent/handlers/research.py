"""Capabilities that own the single research slot (``jobs.RESEARCH_CAPABILITIES``).

``StarterExecutors.step`` handles two research special cases before these
handlers run: an already researched ``starter_research`` technology goes
straight to ``ex.research.step``, and ``bootstrap_research`` maintains an
armed perimeter (and skips it entirely for ``gun-turret``).
"""

from __future__ import annotations

from ..capability_registry import register
from ..science_engine_supply import batch_iron as _batch_iron, circuit_iron as _circuit_iron, uses_pack
from .upkeep import shared_upkeep


def starter_research_step(ex, obs, parameters):
    batch = ex._existing_startup_batch(parameters or {})
    if batch is not None:
        ex.builder._sync(obs)
        return ex._science_wait_action(obs, batch, batch.step(obs))
    early, _ = shared_upkeep(ex, obs, "starter_research")
    if early is not None:
        return early
    result = ex.builder.ensure_power(obs)
    if result.get("status") != "succeeded":
        return result
    return prebuild_science_cell(ex, obs, parameters, ex.research.step(obs, parameters or {}))


def prebuild_science_cell(ex, obs, parameters, result):
    """While the starter research only waits, build the next bootstrap batch's science cell (early start)."""
    from ..industry import CELL_UNLOCK_TECHNOLOGY

    if result.get("type") or result.get("status") != "waiting":
        return result
    if (parameters or {}).get("technology") != CELL_UNLOCK_TECHNOLOGY:
        return result
    try:
        target = ex._next_bootstrap_target(obs)
        action = target.prebuild(obs) if target is not None else None
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        return result
    return action or result


def starter_research_proof(ex, obs, result, parameters):
    if obs.get("technologies", {}).get((parameters or {}).get("technology")):
        return ex.research.proof(obs, parameters or {})
    batch = ex._existing_startup_batch(parameters or {})
    if batch is not None:
        return batch.proof(obs)
    return ex.research.proof(obs, parameters or {})


def starter_research_record_action(ex, obs, action, receipt, parameters):
    batch = ex._existing_startup_batch(parameters or {})
    if batch is not None:
        batch.record_action(action, receipt)


def validate_starter_research(parameters):
    from ..research import validate_parameters

    validate_parameters(parameters)


def bootstrap_research_step(ex, obs, parameters):
    # Early defense research must not first rebuild remote damaged
    # starter/coal assets. The controller checks its own live power.
    ex.builder._sync(obs)
    batch = ex._bootstrap_research(parameters or {})
    return ex._science_wait_action(obs, batch, batch.step(obs))


def bootstrap_research_proof(ex, obs, result, parameters):
    return ex._bootstrap_research(parameters or {}).proof(obs)


def bootstrap_research_record_action(ex, obs, action, receipt, parameters):
    ex._bootstrap_research(parameters or {}).record_action(action, receipt)


def validate_bootstrap_research(parameters):
    from ..industry import validate_bootstrap_research

    validate_bootstrap_research(parameters)


def bootstrap_logistics_step(ex, obs, parameters):
    batch = ex._funded_startup_owner(obs)
    if batch is not None:
        ex.builder._sync(obs)
        result = ex._science_wait_action(obs, batch, batch.step(obs))
        # Shared machines must finish their paid current owner before
        # a second science target can use them. Its proof does not
        # complete this logistics job.
        if result.get("status") == "succeeded":
            return {"status": "waiting", "reason": "funded_science_prerequisite_finished", "evidence": result}
        return result
    if obs.get("technologies", {}).get("logistics") or ex.industry.local_power_ready(obs):
        ex.builder._sync(obs)
        # Back to back: a funded logistics batch funds the next bootstrap batch while it waits.
        return ex._science_wait_action(obs, ex.industry, ex.industry.step(obs))
    early, _ = shared_upkeep(ex, obs, "bootstrap_logistics")
    if early is not None:
        return early
    result = ex.builder.ensure_power(obs)
    if result.get("status") != "succeeded":
        return result
    return ex.industry.step(obs)


def bootstrap_logistics_proof(ex, obs, result, parameters):
    return ex.industry.proof(obs)


def bootstrap_logistics_record_action(ex, obs, action, receipt, parameters):
    batch = ex._funded_startup_owner(obs)
    if batch is not None:
        batch.record_action(action, receipt)
    else:
        ex.industry.record_action(action, receipt)


def _engine_iron(ex, obs, *, requested=None):
    """Keep engine lines supplied while labs consume chemical science."""
    if not getattr(ex, "production_rows", None):
        return None
    if not uses_pack(ex, obs, requested=requested):
        return None
    from ..advanced_circuits import _key

    live = {
        _key(e): e
        for e in obs["entities"]
        if e.get("unit_number") and e.get("recipe") and e.get("electric_network_connected")
    }
    for key in ("engine-unit__belt", "engine-unit"):
        state = ex.production_rows.state(key)
        extending = state.get("phase") == "build" and state.get("extended", 0) > 0
        if (
            (state.get("phase") != "verified" and not extending)
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
            or state.get("item") != "engine-unit"
            or state.get("key") != key
        ):
            continue
        machines = [
            live[_key(spec)]
            for spec in state["line"]["entities"]
            if spec.get("recipe") and live.get(_key(spec), {}).get("recipe") == spec["recipe"]
        ]
        if extending:
            # A new machine needs its first product before the row can verify again.
            # Require every planned recipe and prior production on this same line.
            if len(machines) != sum(bool(e.get("recipe")) for e in state["line"]["entities"]):
                continue
            if not any(e["recipe"] == "engine-unit" and e.get("products_finished", 0) > 0 for e in machines):
                continue
        engines = [e["inventory"] for e in machines if e["recipe"] == "engine-unit"]
        if key == "engine-unit__belt" and not extending:
            from ..parallel_engines import additional_consumer

            extra = additional_consumer(ex, obs, state, live)
            if extra:
                engines.append(extra)
        for part, needed in (("pipe", 2), ("iron-gear-wheel", 1)):
            if not any(
                inv.get("steel-plate") and inv.get(part, 0) < needed and not inv.get("engine-unit") for inv in engines
            ):
                continue
            for e in machines:
                if (
                    e["recipe"] == part
                    and not e["inventory"].get(part)
                    and e["inventory"].get("iron-plate", 0) < (2 if part == "iron-gear-wheel" else 1)
                ):
                    return _batch_iron(ex, obs, e, "batch iron for engine component " + part)
    return None


def _stock_pipe_iron(ex, obs, *, requested_chest=None):
    """Restore the stock pipe supply shared by steam repairs and silo construction."""
    rows = getattr(ex, "production_rows", None)
    if not rows or (requested_chest is None and obs.get("research") != "rocket-silo"):
        return None
    state = rows.state("pipe")
    if (
        state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or state.get("item") != "pipe"
        or state.get("key") != "pipe"
    ):
        return None
    from ..advanced_circuits import _key

    chest = state["line"]["tail"].get("chest")
    if not chest or (
        requested_chest is not None and any(chest[k] != requested_chest.get(k) for k in ("name", "position"))
    ):
        return None
    live = {
        _key(e): e
        for e in obs["entities"]
        if e.get("unit_number") and (e["name"] == chest["name"] or e.get("recipe") == "pipe")
    }
    output = live.get(_key(chest))
    if not output or output["inventory"].get("pipe", 0) + obs["inventory"].get("pipe", 0) >= 100:
        return None
    for spec in state["line"]["entities"]:
        if spec.get("recipe") != "pipe":
            continue
        e = live.get(_key(spec))
        if e and e.get("recipe") == "pipe" and e.get("electric_network_connected") and not e["inventory"]:
            return _batch_iron(ex, obs, e, "supply the commissioned construction pipe row")
    return None


def _stage_silo_steel(ex, obs):
    """Precollect surplus steel without asking for smelting or a hand craft."""
    from ..construction_supply import PLATE_BATCH

    if (
        obs.get("research") != "rocket-silo"
        or obs.get("inventory_empty_slots", 0) < 20
        or obs.get("tick", 0) < getattr(ex, "next_silo_steel_tick", 0)
    ):
        return None
    recipe = ex.catalog.recipe_for_product("rocket-silo") or {}
    target = sum(int(i["amount"]) for i in recipe.get("ingredients", []) if i["name"] == "steel-plate")
    missing = target - obs["inventory"].get("steel-plate", 0)
    if missing < PLATE_BATCH:
        return None
    ex.next_silo_steel_tick = obs["tick"] + 900
    action = ex.bootstrap._take_output(obs, "steel-plate", PLATE_BATCH)
    if not action or action.get("type") != "take_many":
        return None
    stock = {e["unit_number"]: e for e in obs["entities"] if e.get("unit_number")}
    packed = [
        source
        for source in action["sources"]
        if source["kind"] == "belt"
        and (stock[source["unit_number"]].get("belt_inventory") or {}).get("steel-plate") == 8
    ]
    if len(packed) < 7:
        return None
    return dict(action, sources=packed[:7], reason="stage surplus steel for the rocket silo")


def silo_supply_turn(ex, obs):
    """Reserve two turns for collection and delivery before optional refills."""
    from ..parallel_engines import finish_batch as finish_engine

    if obs.get("research") != "rocket-silo":
        return finish_engine(ex, obs)
    from ..electric_engine_supply import processing_iron
    from ..science_engine_supply import science_gears
    from ..silo_steel_supply import supply as steel_feed
    from ..parallel_labs import finish_batch

    construction = finish_batch(ex, obs) or finish_engine(ex, obs)
    if construction:
        return construction

    turn = getattr(ex, "silo_courier_turn", 0)
    ex.silo_courier_turn = (turn + 1) % 9
    if turn % 3 < 2:
        # Keep pickup and delivery together. Repeated lab and engine refills
        # must leave turns for both circuit lines as processor demand rises.
        first = (None, _circuit_iron, processing_iron)[turn // 3]
        return (
            (first(ex, obs) if first else None)
            or science_gears(ex, obs, lambda e: _batch_iron(ex, obs, e, "restart iron inputs for the lab science feed"))
            or _stock_pipe_iron(ex, obs)
            or _engine_iron(ex, obs)
            or (None if first is _circuit_iron else _circuit_iron(ex, obs))
            or _stage_silo_steel(ex, obs)
            or (None if first is processing_iron else processing_iron(ex, obs))
            or (None if getattr(ex, "reserve_mine_iron", False) is True else steel_feed(ex, obs))
        )
    return None


def research_step(ex, obs, parameters):
    from ..copper_collector import repair as repair_copper
    from ..science_belt_repair import repair as repair_science
    from ..crude_link import build as link_crude
    from ..parallel_oil import grow as grow_oil
    from ..pumped_well import grow as grow_well
    from ..parallel_refinery import grow as grow_refinery
    from ..lab_lane_recovery import recover_wait, retrofit, supply
    from ..oil_speed import upgrade
    from ..science_speed import accelerate
    from ..science_engine_supply import connect_science_copper, science_gears, supplement

    carried = (
        retrofit(ex, obs)
        or supply(ex, obs)
        or repair_copper(ex, obs, (parameters or {}).get("technology"))
        or repair_science(ex, obs)
        or connect_science_copper(ex, obs)
        or link_crude(ex, obs)
        or grow_oil(ex, obs)
        or grow_well(ex, obs)
        or grow_refinery(ex, obs)
        or supplement(ex, obs)
        or upgrade(ex, obs)
        or accelerate(ex, obs)
    )
    if carried:
        return carried
    if getattr(ex, "production_rows", None) and obs.get("tick", 0) >= getattr(ex, "next_electric_engine_supply", 0):
        from ..circuit_split import share
        from ..parallel_science import expand
        from ..parallel_green import grow as grow_green
        from ..concrete_supply import supplement as concrete_supply
        from ..plastic_supply import redistribute
        from ..electric_engine_supply import processing_iron, science_circuits, supply as engine_supply

        ex.next_electric_engine_supply = obs["tick"] + 180
        if obs.get("research") != "rocket-silo":
            refill = science_gears(ex, obs, lambda e: _batch_iron(ex, obs, e, "restore low science pack supply"))
            if refill:
                return refill
        # A queued low-tier technology can be running while our job waits for blue.
        requested = (parameters or {}).get("technology")
        delivery = (
            share(ex.production_rows, obs)
            or grow_green(ex, obs)
            or expand(ex, obs, feed_pipe=_stock_pipe_iron)
            # Give stocked electric-engine deliveries a turn before the
            # recurring component refills. Keep iron requests below them.
            or (engine_supply(ex.production_rows, obs) if obs.get("research") == "rocket-silo" else None)
            or _engine_iron(ex, obs, requested=requested)
            or _circuit_iron(ex, obs, requested=requested)
            or science_circuits(ex, obs)
            or redistribute(ex, obs)
            or processing_iron(ex, obs)
            or engine_supply(
                ex.production_rows,
                obs,
                feed_iron=lambda e: _batch_iron(ex, obs, e, "feed the electric engine circuit supplier"),
            )
            or concrete_supply(ex, obs)
        )
        if delivery:
            return delivery
    early, _ = shared_upkeep(ex, obs, "research")
    if early is not None:
        return early
    parameters = parameters or {}
    plan = None
    if hasattr(ex, "research_queue_plan") and isinstance(parameters.get("technology"), str):
        plan = ex.research_queue_plan(obs, first=parameters["technology"])
        # The roadmap target may be waiting for blue while a different
        # technology runs. Red/green oil upgrades can still unblock blue.
        if parameters["technology"] == obs.get("research") or (plan and plan[1:2] in (["modules"], ["speed-module"])):
            from ..research_queue import refinery_queue_action

            priority = refinery_queue_action(obs, plan)
            if priority:
                return priority
    result = ex.normal_research.step(obs, parameters, plan=plan)
    return recover_wait(ex, obs, result)


def research_proof(ex, obs, result, parameters):
    return ex.normal_research.proof(obs, parameters or {})


def validate_research(parameters):
    from ..normal_research import validate_parameters

    validate_parameters(parameters)


register(
    "starter_research",
    step=starter_research_step,
    proof=starter_research_proof,
    record_action=starter_research_record_action,
    validate=validate_starter_research,
)
register(
    "bootstrap_research",
    step=bootstrap_research_step,
    proof=bootstrap_research_proof,
    record_action=bootstrap_research_record_action,
    validate=validate_bootstrap_research,
)
register(
    "bootstrap_logistics",
    step=bootstrap_logistics_step,
    proof=bootstrap_logistics_proof,
    record_action=bootstrap_logistics_record_action,
)
register("research", step=research_step, proof=research_proof, validate=validate_research)
