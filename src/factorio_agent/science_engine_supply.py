"""Supplement a starved blue row from the separate commissioned engine stock row."""

from .industrial_targets import PURPLE_RESEARCH
from .construction_supply import COLLECT_BATCH, PLATE_BATCH

ENGINE = "engine-unit"
BLUE = "chemical-science-pack"


def uses_pack(ex, obs, pack=BLUE, *, requested=None):
    if isinstance(requested, str) and not obs.get("technologies", {}).get(requested) and _needs(ex, requested, pack):
        return True
    return _needs(ex, obs.get("research"), pack)


def _needs(ex, tech, pack):
    if tech == "rocket-silo":
        return pack in (BLUE, "automation-science-pack", "logistic-science-pack")
    technologies = getattr(getattr(ex, "catalog", None), "technologies", {}) or {}
    return bool(tech) and any(p["name"] == pack for p in technologies.get(tech, {}).get("ingredients", []))


def _circuit_surplus(ex, obs, e):
    """Keep the first remote mine funded while its long corridor is being cleared."""
    from .science_steel import IRON, _lane

    if (
        not obs.get("production_science_iron")
        or obs.get("research") not in PURPLE_RESEARCH
        or e.get("recipe") != "electronic-circuit"
        or obs["tick"] < getattr(ex, "next_circuit_surplus", 0)
    ):
        return {}
    board = ex.production_rows._board(obs) or {}
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return {}
    lane = _lane(obs, board)
    # Only borrow one haul from a backed-up acid feed with at least ten more in reserve.
    stock = {
        m["unit_number"]: (m.get("takeable_belt_inventory", m["belt_inventory"]) or {}).get(IRON, 0)
        for m in lane.values()
    }
    return stock if sum(stock.values()) >= 11 * PLATE_BATCH else {}


def batch_iron(ex, obs, e, reason):
    held = obs.get("inventory", {}).get("iron-plate", 0)
    if getattr(ex, "reserve_mine_iron", False) is True:
        sources = _circuit_surplus(ex, obs, e)
        if not sources:
            return None
        # Leave two complete construction hauls in hand. Re-observe each pickup,
        # including any iron the mine spent before this job's next turn.
        if held < 3 * PLATE_BATCH:
            if obs["tick"] < getattr(ex, "next_surplus_pickup", 0):
                return None
            collect = ex.bootstrap.ensure_item(obs, "iron-plate", held + PLATE_BATCH)
            if (
                collect
                and collect.get("type") == "take_many"
                and collect.get("count") == PLATE_BATCH
                and collect.get("item") == "iron-plate"
                and collect.get("sources")
            ):
                # Construction can offer a mixture of feed and unrelated belt tiles.
                eligible = {q["unit_number"]: q for q in collect["sources"] if q.get("unit_number") in sources}
                if sum(sources[unit] for unit in eligible) >= PLATE_BATCH:
                    ex.next_surplus_pickup = obs["tick"] + 300
                    return dict(collect, sources=list(eligible.values()))
            return None
        ex.next_circuit_surplus = obs["tick"] + 1200
    elif held < 20:
        collect = ex.bootstrap.ensure_item(obs, "iron-plate", 50)
        return collect if collect and collect.get("type") in ("take", "take_many") else None
    return dict(
        type="insert",
        name=e["name"],
        position=e["position"],
        inventory="crafter_input",
        item="iron-plate",
        count=min(held, PLATE_BATCH),
        reason=reason,
    )


def commission_red_iron(ex, obs, *, recheck=False):
    """Help a newly added red assembler finish its first cycle on the existing green line."""
    from .advanced_circuits import _key, OWNER

    s = ex.advanced_circuits.state
    if (
        ex.game.backend != "assisted"
        or s.get("phase") != ("verified" if recheck else "build")
        or s.get("world_id") != obs["world_id"]
        or s.get("catalog_fingerprint") != ex.catalog.fingerprint
        or len(s.get("core", {}).get("red_machines", [])) < 3
        or (ex.production_rows._board(obs) or {}).get("blocks", {}).get(OWNER) != s["plan"]
    ):
        return None
    machines = [
        m
        for m in obs["entities"]
        if m.get("recipe") in ("electronic-circuit", "advanced-circuit")
        and m.get("unit_number")
        and s["bindings"].get(_key(m)) == m["unit_number"]
        and m.get("electric_network_connected")
    ]
    red = [m for m in machines if m["recipe"] == "advanced-circuit"]
    if not any(m.get("products_finished") for m in red) or not any(
        m.get("status_name") == "item_ingredient_shortage" and m["inventory"].get("electronic-circuit", 0) < 2
        for m in red
    ):
        return None
    for m in machines:
        if (
            m["recipe"] == "electronic-circuit"
            and m.get("status_name") == "item_ingredient_shortage"
            and not m["inventory"].get("iron-plate")
            and m["inventory"].get("copper-cable", 0) >= 3
        ):
            action = batch_iron(ex, obs, m, "restart green circuits for expanded advanced circuit production")
            if action and action.get("type") == "insert":
                action.update(unit_number=m["unit_number"], world_id=obs["world_id"])
            return action
    return None


def restart_circuits(ex, obs, requested=None):
    """Reserve a bounded collection and delivery turn for stalled red rows."""
    tick = obs.get("tick", 0)
    if tick < getattr(ex, "next_circuit_restart", 0) or (obs.get("launch") or {}).get("rockets_launched"):
        return None
    ex.next_circuit_restart = tick + 180
    action = circuit_iron(ex, obs, launch=True, requested=requested, stalled=True)
    if action and action.get("type") == "insert":
        ex.next_circuit_restart = tick + 900
    elif action and not getattr(ex, "circuit_pickup_pending", False):
        ex.circuit_pickup_pending = True
        ex.next_circuit_restart = tick
        return action
    ex.circuit_pickup_pending = False
    return action


def circuit_iron(ex, obs, *, launch=False, requested=None, stalled=False):
    """Refill before the green assembler runs out during sustained silo or production research."""
    if not uses_pack(ex, obs, requested=requested) and not (launch and obs.get("technologies", {}).get("rocket-silo")):
        return None
    from .advanced_circuits import _key

    state = getattr(getattr(ex, "advanced_circuits", None), "state", {}) or {}
    if (
        state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    machines = [
        e
        for e in obs["entities"]
        if e.get("recipe") in ("electronic-circuit", "advanced-circuit", "copper-cable")
        and e.get("unit_number")
        and e.get("electric_network_connected")
        and state.get("bindings", {}).get(_key(e)) == e["unit_number"]
    ]
    waiting = [
        e["inventory"]
        for e in machines
        if e["recipe"] == "advanced-circuit"
        and e.get("status_name") == "item_ingredient_shortage"
        and e["inventory"].get("plastic-bar", 0) >= 2
    ]
    wire_needed = sum(inv.get("electronic-circuit", 0) >= 2 and inv.get("copper-cable", 0) < 4 for inv in waiting)
    if wire_needed:
        delivery = wire_copper(ex, obs, machines, red_waiting=wire_needed)
        if delivery:
            return delivery
    if stalled and sum(inv.get("electronic-circuit", 0) < 2 and inv.get("copper-cable", 0) >= 4 for inv in waiting) < 2:
        return None
    # At one green circuit per second, waiting until both inventories are
    # empty loses a full collection trip. Cover 20 seconds of travel while
    # two or more consumers are below the two circuits needed per craft.
    levels = [e["inventory"].get("electronic-circuit", 0) for e in machines if e["recipe"] == "advanced-circuit"]
    production = uses_pack(ex, obs, "production-science-pack", requested=requested)
    preload = (obs.get("research") == "rocket-silo" or production) and sum(n < 2 for n in levels) >= 2
    if not any(n < 2 for n in levels):
        return None
    action = wire_copper(ex, obs, machines)
    if action:
        return action
    for e in machines:
        inv = e["inventory"]
        if (
            e["recipe"] != "electronic-circuit"
            or inv.get("iron-plate", 0) > (20 if preload else 0)
            or inv.get("electronic-circuit")
            or inv.get("copper-cable", 0) < 3
        ):
            continue
        delivery = batch_iron(ex, obs, e, "batch iron for the bound advanced circuit supplier")
        if stalled and delivery and delivery["type"] == "insert":
            delivery.update(unit_number=e["unit_number"], world_id=obs["world_id"])
        return delivery
    return None


def wire_copper(ex, obs, machines, *, red_waiting=0):
    # Both direct red inputs and green inputs draw from the same wire pair.
    wire = [e for e in machines if e["recipe"] == "copper-cable"]
    empty = [e for e in wire if e.get("status_name") == "item_ingredient_shortage" and not e["inventory"]]
    short = [e for e in machines if e["recipe"] == "electronic-circuit" and e["inventory"].get("copper-cable", 0) < 3]
    green_waiting = sum(
        e["inventory"].get("iron-plate", 0) > 0 and e.get("status_name") == "item_ingredient_shortage" for e in short
    )
    # A single green assembler may supply an entire red row. Keep both
    # direct wire feeders running when two downstream machines lack greens.
    consumers = sum(
        e["recipe"] == "advanced-circuit"
        and e.get("status_name") == "item_ingredient_shortage"
        and e["inventory"].get("plastic-bar", 0) >= 2
        and e["inventory"].get("copper-cable", 0) >= 4
        and e["inventory"].get("electronic-circuit", 0) < 2
        for e in machines
    )
    if consumers >= 2 and any(
        e.get("status_name") in ("working", "item_ingredient_shortage") and e["inventory"].get("iron-plate", 0) > 0
        for e in short
    ):
        green_waiting = max(green_waiting, consumers)
    demand = red_waiting + green_waiting
    parallel = (
        demand >= 2
        and any(e.get("status_name") == "working" for e in wire)
        and not any(e.get("status_name") == "full_output" for e in wire)
    )
    restart = len(empty) == len(wire) and (demand >= 2 if red_waiting else bool(short))
    if empty and (restart or parallel):
        held = obs["inventory"].get("copper-plate", 0)
        if held < 20:
            action = ex.bootstrap.ensure_item(obs, "copper-plate", 50)
            if action.get("type") in ("take", "take_many"):
                # Tiny moving sources can preempt the launch payload on every turn.
                if obs.get("technologies", {}).get("rocket-silo") and action.get("count", 0) < 10:
                    if obs["tick"] < getattr(ex, "next_small_wire_haul", 0):
                        return None
                    ex.next_small_wire_haul = obs["tick"] + 300
                return action
        else:
            target = min(empty, key=lambda e: e.get("products_finished", 0))
            return dict(
                type="insert",
                name=target["name"],
                position=target["position"],
                unit_number=target["unit_number"],
                world_id=obs["world_id"],
                item="copper-plate",
                count=min(held, 50),
                inventory="crafter_input",
                reason="restart wire supply for bound circuit assemblers",
            )
    return None


def connect_science_copper(ex, obs):
    from .outposts import MiningOutposts

    mines = getattr(ex, "outposts", None)
    if not isinstance(mines, MiningOutposts) or not uses_pack(ex, obs):
        return None
    pending = any(
        b["plan"]["resource"] == "copper-ore" and (b.get("pending_extension") or {}).get("dead_end_connection")
        for b in (mines.state or {}).get("banks", [])
    )
    if pending or any(
        e.get("recipe") == "copper-cable"
        and e.get("status_name") == "item_ingredient_shortage"
        and not e.get("inventory", {}).get("copper-plate")
        for e in obs.get("entities", ())
    ):
        return mines.connect_idle_bank(obs, "copper-ore")
    return None


def native_science_turn(ex, obs, result):
    """Use waiting turns for early blue expansion and post-launch research supply."""
    from .rocket_feed import launch_verified

    if (
        not obs.get("research")
        or not isinstance(result, dict)
        or result.get("type")
        or result.get("status") != "waiting"
        or "tick" not in obs
        or obs["tick"] < getattr(ex, "next_native_science", 0)
    ):
        return result
    if not launch_verified(obs):
        if not uses_pack(ex, obs) or not getattr(ex, "production_rows", None) or not getattr(ex, "site", None):
            return result
        from .parallel_engines import finish_batch, grow as add_engine
        from .parallel_science import grow as add_blue

        ex.next_native_science = obs["tick"] + 300
        return finish_batch(ex, obs) or add_engine(ex, obs) or add_blue(ex, obs) or result
    ex.next_native_science = obs["tick"] + 300
    blue_active = uses_pack(ex, obs)
    if blue_active:
        from .circuit_split import share, surplus_for_science
        from .parallel_oil import grow
        from .parallel_engines import grow as grow_engine, recover_steel
        from .parallel_circuits import feed_green, grow as grow_red
        from .parallel_science import grow as grow_blue
        from .handlers.research import _engine_iron

        rows = getattr(ex, "production_rows", None)
        if rows:
            copper = connect_science_copper(ex, obs)
            if copper:
                return copper
            engine = grow_engine(ex, obs, outlet=True) or grow_engine(ex, obs, mirror=True)
            if engine:
                return engine
            circuits = (
                recover_steel(ex, obs)
                or _engine_iron(ex, obs)
                or grow_red(ex, obs, tail=True)
                or grow_blue(ex, obs, tail=True)
                or feed_green(ex, obs)
            )
            if circuits:
                return circuits
            split = share(rows, obs) or surplus_for_science(ex, obs)
            if split:
                return split
        oil = grow(ex, obs)
        if oil:
            return oil
    supply = science_gears(
        ex, obs, lambda machine: batch_iron(ex, obs, machine, "feed native research during a production wait")
    ) or supplement(ex, obs)
    if supply:
        return supply
    # Red circuits also feed processors while research consumes only red/green
    # packs. Use spare turns when the local green assembler loses its iron.
    if not blue_active and getattr(ex, "production_rows", None):
        from .parallel_circuits import RED, feed_green

        if any(
            e.get("recipe") == RED
            and e.get("status_name") == "item_ingredient_shortage"
            and (e.get("inventory") or {}).get("electronic-circuit", 0) < 2
            for e in obs["entities"]
        ):
            return feed_green(ex, obs) or result
    return result


def science_gears(ex, obs, feed):
    """Top up paid gear assemblers when red or green science is nearly exhausted."""
    from .transport import xy

    if getattr(ex, "reserve_mine_iron", False) is True:
        return None
    for attr, pack in (("science", "automation-science-pack"), ("green", "logistic-science-pack")):
        if not uses_pack(ex, obs, pack):
            continue
        state = getattr(getattr(ex, attr, None), "state", {}) or {}
        if (
            not state.get("ok")
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
            or (attr == "green" and state.get("phase") != "verified")
        ):
            continue
        stats = obs.get("production", {}).get(pack, {})
        if not stats.get("produced"):
            continue
        # Production statistics still count packs lost in raids. Use the
        # material actually available to labs whenever a live lab is visible.
        entities = obs["entities"]
        available = stats["produced"] - stats.get("consumed", 0)
        if any(e.get("name") == "lab" for e in entities):
            available = sum(
                (e.get("belt_inventory") or {}).get(pack, 0)
                + ((e.get("inventory") or {}).get(pack, 0) if e["name"] == "lab" else 0)
                for e in entities
            )
        # Expanded silo rows can drain the fixed starter buffer while the
        # courier restarts several component machines and the belts refill.
        # Allow ten minutes at two packs per powered lab per minute, bounded
        # by what the remaining research can actually use.
        reserve = 100
        if obs.get("research") == "rocket-silo":
            powered = sum(e["name"] == "lab" and bool(e.get("electric_network_connected")) for e in entities)
            recipe = getattr(ex.catalog, "technologies", {}).get("rocket-silo", {})
            count = recipe.get("unit_count")
            if count:
                remaining = count * (1 - obs.get("research_progress", 0))
                reserve = min(max(reserve, 20 * powered), remaining)
        if available >= reserve:
            continue
        costs = {"iron-gear-wheel": 2}
        if attr == "green":
            costs.update({"inserter": 1, "electronic-circuit": 1, "transport-belt": 1})
        machines = {(e["name"], xy(e), e["recipe"]) for e in state["plan"]["entities"] if e.get("recipe") in costs}
        for e in obs["entities"]:
            recipe = e.get("recipe")
            if (
                recipe in costs
                and (e["name"], xy(e), recipe) in machines
                and e.get("unit_number")
                and e.get("electric_network_connected")
                and e.get("products_finished")
                and e.get("status_name") == "item_ingredient_shortage"
                and e["inventory"].get("iron-plate", 0) < costs[recipe]
                and not e["inventory"].get(recipe)
            ):
                return feed(e)
    return None


def supplement(ex, obs):
    if not obs.get("research") or not getattr(ex, "production_rows", None):
        return None
    blue = getattr(getattr(ex.normal_research, "blue", None), "state", {}) or {}
    if blue.get("phase") != "verified":
        return None
    prefill = not uses_pack(ex, obs)
    if prefill:
        # A red/green technology can run for minutes with the engine chest full.
        # Count real stock, including packs already moving to the labs.
        stats = obs.get("production", {}).get(BLUE, {})
        if (
            not stats.get("produced")
            or sum(
                (e.get("inventory") or {}).get(BLUE, 0) + (e.get("belt_inventory") or {}).get(BLUE, 0)
                for e in obs["entities"]
            )
            + obs.get("inventory", {}).get(BLUE, 0)
            >= 100
        ):
            return None
    source = ex.production_rows.state(ENGINE)
    if any(
        state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        for state in (blue, source)
    ):
        return None
    chest = source.get("line", {}).get("tail", {}).get("chest")
    if not chest or source.get("item") != ENGINE:
        return None
    from .parallel_science import producing_units

    units = set(blue.get("commissioning_proof", {}).get("science_units", [])) | producing_units(ex, obs)
    targets = []
    available = 0
    for e in obs["entities"]:
        inv = e.get("inventory") or {}
        if e["name"] == chest["name"] and e["position"] == chest["position"]:
            available = inv.get(ENGINE, 0)
        if (
            e.get("recipe") == BLUE
            and e.get("unit_number") in units
            and e.get("electric_network_connected")
            and inv.get(ENGINE, 0) < 2
            and inv.get("sulfur", 0) >= 1
            and inv.get("advanced-circuit", 0) >= 3
            and not inv.get(BLUE)
        ):
            targets.append(e)
    reserve = (5 if prefill else 1) * COLLECT_BATCH
    if not targets or (prefill and available < reserve):
        return None
    held = obs.get("inventory", {}).get(ENGINE, 0)
    if held >= COLLECT_BATCH:
        target = min(targets, key=lambda e: (e.get("products_finished", 0), e["unit_number"]))
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            inventory="crafter_input",
            item=ENGINE,
            count=COLLECT_BATCH,
            reason="batch supply idle chemical science assemblers with produced engines",
        )
    # Keep a larger reserve when making packs ahead of demand.
    if available >= reserve + COLLECT_BATCH:
        batches = min(2, (available - reserve) // COLLECT_BATCH, len(targets))
        return dict(
            type="take",
            name=chest["name"],
            position=chest["position"],
            inventory="chest",
            item=ENGINE,
            count=batches * COLLECT_BATCH,
            reason="collect spare engines from the commissioned stock row for blue science",
        )
    if obs["research"] == "rocket-silo" and obs["inventory"].get("steel-plate", 0) >= 2 * COLLECT_BATCH:
        # When the stock row has gears and pipes but no steel, lend it a batch
        # only if the construction surplus can replace the same amount.
        for spec in source["line"].get("entities", []):
            if spec.get("recipe") != ENGINE:
                continue
            for machine in obs["entities"]:
                inv = machine.get("inventory") or {}
                if (
                    machine.get("recipe") == ENGINE
                    and machine["name"] == spec["name"]
                    and machine["position"] == spec["position"]
                    and machine.get("unit_number")
                    and machine.get("electric_network_connected")
                    and machine.get("products_finished")
                    and machine.get("status_name") == "item_ingredient_shortage"
                    and inv.get("pipe", 0) >= 2
                    and inv.get("iron-gear-wheel")
                    and not inv.get("steel-plate")
                    and not inv.get(ENGINE)
                ):
                    batch = 2 * COLLECT_BATCH
                    replace = ex.bootstrap._take_output(obs, "steel-plate", batch)
                    if not replace or replace.get("type") != "take_many" or replace["count"] != batch:
                        return None
                    return dict(
                        type="insert",
                        name=machine["name"],
                        position=machine["position"],
                        inventory="crafter_input",
                        item="steel-plate",
                        count=batch,
                        reason="restore steel at idle stock engines for chemical science",
                    )
    return None
