"""Utility packs from an acid-side battery plant and parallel frame and pack assemblers."""

from . import production_science as purple
from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .gas_link_build import _read
from .orbital_research import _labs
from .planning import preflight
from .research_queue import queue_action
from .transport import VECTORS, xy

OWNER = "utility_science"
TECH = "research-speed-6"
PACK = "utility-science-pack"
FRAME = "flying-robot-frame"
CELL = "battery"
ACID = "sulfuric-acid"
BANK = (CELL, FRAME, FRAME, PACK, PACK)
STAGED_RUNS = 3
SURVEY = purple.SURVEY.replace(purple.TECH, TECH).replace(purple.PACK, PACK)


def prepare(game, builder, obs, board):
    # A long feed spreads its stock over hundreds of pipes. Reserve the site
    # when the connection alone can supply one battery craft.
    charge = sum(
        q["amount"] for q in builder.catalog.recipes[CELL]["ingredients"] if q["type"] == "fluid" and q["name"] == ACID
    )
    if charge <= 0:
        return None
    occupied = {xy(e) for e in obs["entities"]}
    zones = [q["area"] for q in board.get("shared_main_bus", {}).get("reservations", []) if q.get("area")]
    published = set()
    for name, block in board["blocks"].items():
        specs = block.get("entities", [])
        occupied.update(builder._occupied_by_plan(specs))
        if block.get("reserved_area"):
            zones.append(block["reserved_area"])
        if name.startswith("fluid_distribution_") or name in (
            "fluid_product_sulfuric-acid",
            "production_row_processing-unit",
        ):
            published.update(xy(q) for q in specs if q["name"] == "pipe")
    poles = [
        e
        for e in obs["entities"]
        if e["name"] == "small-electric-pole" and e.get("electric_network_id") and e.get("unit_number")
    ]
    pipes = [
        e
        for e in obs["entities"]
        if e["name"] == "pipe"
        and xy(e) in published
        and e.get("unit_number")
        and set(e.get("fluids") or {}) == {ACID}
        and e["fluids"][ACID] >= charge
    ]
    for pipe in sorted(pipes, key=lambda e: e["unit_number"]):
        x, y = xy(pipe)
        for d, (u, v) in VECTORS.items():
            # First chemical plant input is one tile left of centre when facing north.
            i, j = x - 2 * u - v, y - 2 * v + u
            pole = next((p for p in poles if max(abs(xy(p)[0] - i), abs(xy(p)[1] - j)) <= 3), None)
            if not pole:
                continue
            plant = entity("chemical-plant", i, j, d, recipe=CELL)
            cells = builder._occupied_by_plan([plant])
            if occupied & cells or any(
                l <= a < r and t <= b < bottom for (l, t), (r, bottom) in zones for a, b in cells
            ):
                continue
            if not preflight(game, builder, obs, [plant]).get("ok"):
                continue
            rest = purple.prepare(game, builder, obs, board, bank=BANK[1:], occupied=cells)
            if not rest:
                continue
            specs = [plant, *rest["entities"]]
            check = preflight(game, builder, obs, specs)
            if check.get("ok"):
                return _plan(
                    specs,
                    [],
                    layout_policy=OWNER,
                    clearance_world_id=obs["world_id"],
                    acid_unit=pipe["unit_number"],
                    clear_obstacles=check["clear_obstacles"],
                    interface_units={
                        **rest["interface_units"],
                        _key(pipe): pipe["unit_number"],
                        _key(pole): pole["unit_number"],
                    },
                )


def proof(ex, obs):
    return purple.proof(ex, obs, file="utility-science.json", survey=SURVEY, tech=TECH, bank=BANK)


def step(ex, obs):
    if not obs.get("technologies", {}).get(purple.TECH):
        return dict(status="waiting", reason="utility_science_needs_research_speed_5")
    if not obs["technologies"].get(PACK):
        return queue_action(obs, [PACK], reason="unlock utility science") or dict(
            status="waiting", reason="utility_science_unlock"
        )
    return purple.run_bank(ex, obs, OWNER, BANK, SURVEY, ex.site.utility_science, operate)


def transfer(obs, machine, item, n, slot):
    return dict(purple._transfer(obs, machine, item, n, slot), utility_science=True, reason="supply research speed 6")


def _lab_priority(lab):
    stock = lab["inventory"]
    return (-stock.get(purple.PACK, 0), stock.get(PACK, 0), lab["unit_number"])


def yellow_delivery(obs, labs):
    """Complete a matched lab load before filling an empty lab."""
    batch = purple.SCIENCE_COURIER_BATCH
    if obs["inventory"].get(PACK, 0) < batch:
        return None

    group = purple.parallel_lab_batch(obs, labs, PACK, obs["inventory"][PACK])
    if group:
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=[transfer(obs, lab, PACK, 1, "lab_input") for lab in group],
            reason="distribute a full utility batch across ready labs",
        )
    for lab in sorted(labs, key=_lab_priority):
        if lab["inventory"].get(PACK, 0) < batch:
            return transfer(obs, lab, PACK, batch, "lab_input")


def feed(ex, obs, machines, labs):
    held = obs["inventory"]
    batch = purple.SCIENCE_COURIER_BATCH
    delivery = yellow_delivery(obs, labs)
    if delivery:
        return delivery
    for m in machines:
        item = m["recipe"]
        count = m.get("output_inventory", {}).get(item, 0)
        if (
            count
            and held.get(item, 0) < (20 if item == CELL else 10)
            and (m.get("status_name") != "working" or count >= batch)
        ):
            return transfer(obs, m, item, count, "crafter_output")
    # A complete craft was unavailable. Stage the remaining paid inputs
    # together, respecting any circuit reserve already deducted by the caller.
    combine = (
        obs.get("research") == TECH and tuple(m["recipe"] for m in machines) == BANK and ex.game.backend == "assisted"
    )
    held = dict(held)
    moves = []
    missing = {}
    for m in sorted(machines, key=lambda q: (q["recipe"] != CELL, q.get("products_finished", 0))):
        product = m["recipe"]
        if held.get(product, 0) >= (20 if product == CELL else 10):
            continue
        for entry in ex.catalog.recipes[product]["ingredients"]:
            item = entry["name"]
            if entry.get("type") == "fluid":
                continue
            amount = int(entry["amount"])
            have = m["inventory"].get(item, 0)
            if have >= amount:
                continue
            target = amount * (20 if product == CELL else 5) - have
            if held.get(item, 0) >= amount - have:
                n = min(held[item], target)
                move = transfer(obs, m, item, n, "crafter_input")
                if not combine:
                    return move
                moves.append(move)
                held[item] -= n
                continue
            if item not in BANK:
                missing.setdefault(item, max(10, target))
    if len(moves) == 1:
        return moves[0]
    if moves:
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=moves,
            reason="stage available utility inputs across parallel assemblers",
        )
    for item, amount in missing.items():
        if item == "electronic-circuit":
            action = purple._processor_surplus(ex, obs, green=True) or purple._green_supply(ex, obs)
            if action:
                return action
        result = ex.bootstrap.ensure_item(obs, item, amount)
        if result.get("type") in ("take", "take_many"):
            return result
        if item == "electric-engine-unit":
            action = _motor_supply(ex, obs)
            if action:
                return action
    return dict(status="waiting", reason="utility_science_batch", evidence=dict(missing=missing))


def _motor_supply(ex, obs):
    from .construction_supply import COLLECT_BATCH
    from .electric_engine_supply import supply

    item = "electric-engine-unit"
    held = obs["inventory"]

    action = supply(ex.production_rows, obs)
    if action:
        return action
    # The silo and orbital couriers retire before frame production starts.
    # Refill circuits only for a verified, powered motor row short on greens.
    rows = ex.production_rows
    row = rows.state(item) or {}
    if (
        row.get("phase") == "verified"
        and row.get("item") == item
        and row.get("world_id") == obs["world_id"]
        and row.get("catalog_fingerprint") == ex.catalog.fingerprint
        and row.get("plan", {}).get("assisted_inputs")
        and held.get("electronic-circuit", 0) < COLLECT_BATCH
    ):
        motors = {_key(q) for q in row["plan"]["entities"] if q.get("recipe") == item}
        required = next(
            int(i["amount"]) for i in ex.catalog.recipes[item]["ingredients"] if i["name"] == "electronic-circuit"
        )
        if any(
            q.get("recipe") == item
            and _key(q) in motors
            and q.get("electric_network_connected")
            and q.get("status_name") == "item_ingredient_shortage"
            and q["inventory"].get("electronic-circuit", 0) < required
            for q in obs["entities"]
        ):
            action = purple._processor_surplus(ex, obs, green=True) or purple._green_supply(ex, obs)
            if action:
                return action
    return None


def _parallel_supply(ex, obs, machines, labs):
    """Keep utility inputs moving while labs wait on production science."""
    from .construction_supply import COLLECT_BATCH

    if tuple(m["recipe"] for m in machines) != BANK or ex.game.backend != "assisted":
        return None
    item = "electric-engine-unit"
    held = obs["inventory"]
    dry = not held.get(item) and all(not m["inventory"].get(item) for m in machines if m["recipe"] == FRAME)
    # Finish a paid circuit pickup before the next module round spends it.
    if dry and held.get("electronic-circuit", 0) >= 2 * COLLECT_BATCH:
        action = _motor_supply(ex, obs)
        if action and action.get("type") == "insert" and action.get("item") == "electronic-circuit":
            return dict(action, count=min(action["count"], held["electronic-circuit"] - COLLECT_BATCH))

    if obs["tick"] < getattr(ex, "next_utility_supply", 0):
        return None
    ex.next_utility_supply = obs["tick"] + 360
    # A yellow surplus should leave all turns to purple until it is consumed.
    if sum(l["inventory"].get(PACK, 0) for l in labs) >= 2 * purple.SCIENCE_COURIER_BATCH:
        return None
    if dry:
        action = ex.bootstrap.ensure_item(obs, item, 10)
        if action.get("type") in ("take", "take_many"):
            return action
        action = _motor_supply(ex, obs)
        if action:
            return action
    # Preserve the batch held for modules when staging incomplete frame inputs.
    stock = dict(held)
    stock["electronic-circuit"] = max(0, held.get("electronic-circuit", 0) - COLLECT_BATCH)
    action = feed(ex, dict(obs, inventory=stock), machines, labs)
    return action if action.get("type") else None


def ammo_wait_delivery(ex, obs):
    """Service labs during passive defense waits, keeping a batch of iron for defenses."""
    board = ex.production_rows._board(obs)
    if (
        not board
        or ex.game.backend != "assisted"
        or board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    labs = _labs(ex, obs)
    waiting = [e for e in labs if e["inventory"].get(PACK, 0) > e["inventory"].get(purple.PACK, 0)]
    if not labs:
        return None
    held = dict(obs["inventory"])
    held["iron-plate"] = max(0, held.get("iron-plate", 0) - 50)
    if getattr(ex, "reserve_mine_iron", False) is True:
        held["iron-plate"] = 0
    obs = dict(obs, inventory=held)
    if waiting:
        action = purple_feed(ex, obs, board, waiting, delivery_only=True)
        if action:
            return action
    delivery = yellow_delivery(obs, labs)
    if delivery:
        return delivery
    # An empty lab cannot ask for purple until the next yellow batch is made.
    state = _read(ex.production_rows.root / "utility-science.json")
    if (
        obs.get("research") != TECH
        or not state.get("verified_tick")
        or state["verified_tick"] > obs["tick"]
        or state["plan"] != board["blocks"].get(OWNER)
    ):
        return None
    # Reuse normal bank verification, paid repairs and parallel batch allocation.
    action = step(ex, obs)
    if action.get("type"):
        if getattr(ex, "reserve_mine_iron", False) is True and action.get("item") == "iron-plate":
            return None
        return action
    if not waiting:
        return purple_feed(ex, obs, board, labs, delivery_only=True)
    return None


def purple_feed(ex, obs, board, labs, *, delivery_only=False):
    path = ex.production_rows.root / "production-science.json"
    state = _read(path)
    if (
        not state.get("verified_tick")
        or state["world_id"] != obs["world_id"]
        or state["catalog_fingerprint"] != ex.catalog.fingerprint
        or state["verified_tick"] > obs["tick"]
        or state["plan"] != board["blocks"].get(purple.OWNER)
    ):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    machines = [live.get(_key(q), {}) for q in state["plan"]["entities"]]
    if any(
        not m
        or m.get("recipe") != recipe
        or not m.get("electric_network_connected")
        or state["bindings"].get(_key(m)) != m["unit_number"]
        for m, recipe in zip(machines, purple.BANK, strict=True)
    ):
        # A completed speed-5 job no longer receives turns to repair lost assemblers.
        # Keep passive ammunition waits delivery-only and require every original binding.
        plan = state["plan"]
        if (
            not delivery_only
            and ex.game.backend == "assisted"
            and obs.get("research") == TECH
            and state.get("tick", 0) <= obs["tick"]
            and "interface_units" in plan
            and tuple(q.get("recipe") for q in plan["entities"]) == purple.BANK
            and all(state["bindings"].get(_key(q)) for q in plan["entities"])
            and all(obs["enabled_recipes"].get(name) for name in (*purple.BANK, purple.MACHINE))
        ):
            repair = purple.service_bank(ex, obs, path, state, board, purple.BANK)
            if repair and repair.get("type"):
                return repair
        return None
    if delivery_only:
        missing = {}
        action = purple._bank_round(ex, obs, machines, labs, missing)
        if action:
            return action
        if "advanced-circuit" in missing:
            action = purple.paired_red_supply(ex, obs, missing["advanced-circuit"])
            if action:
                return action
        if "electronic-circuit" in missing:
            action = purple._green_supply(ex, dict(obs, production_science_iron=True))
            if action:
                return action
        for item in ("stone-brick", "stone", "steel-plate"):
            if item in missing:
                if item == "stone":
                    batch = purple._rail_stone(ex, obs, missing[item])
                    if batch:
                        return batch
                action = ex.bootstrap.ensure_item(obs, item, missing[item])
                if action and action.get("type") in ("take", "take_many"):
                    return action
        return None
    return purple.feed(ex, obs, machines, labs)


def _finish_staged_packs(ex, obs, machines, labs):
    """Collect one batch per ingredient for staged frames and those ready for delivery."""
    held = obs["inventory"]
    buffered = held.get(PACK, 0) + sum(lab["inventory"].get(PACK, 0) for lab in labs)
    if not labs or buffered >= 2 * purple.SCIENCE_COURIER_BATCH:
        return None
    packers = [m.get("inventory", {}) for m in machines if m["recipe"] == PACK]
    carried = held.get(FRAME, 0)
    if not packers or not (carried or any(stock.get(FRAME) for stock in packers)):
        return None
    recipe = {i["name"]: int(i["amount"]) for i in ex.catalog.recipes[PACK]["ingredients"]}
    # Mirror utility_round's first craft per packer before topping up either.
    # Project stock only. The paid round still checks and transfers each frame.
    packers = [dict(stock) for stock in packers]
    for runs in range(1, STAGED_RUNS + 1):

        def gap(stock):
            return sum(max(0, amount * runs - stock.get(item, 0)) for item, amount in recipe.items())

        for stock in sorted(packers, key=gap):
            missing = recipe[FRAME] * runs - stock.get(FRAME, 0)
            if 0 < missing <= carried:
                stock[FRAME] = stock.get(FRAME, 0) + missing
                carried -= missing
    for item, amount in recipe.items():
        if item == FRAME:
            continue
        needed = sum(
            max(0, amount * min(STAGED_RUNS, stock.get(FRAME, 0) // recipe[FRAME]) - stock.get(item, 0))
            for stock in packers
        )
        missing = needed - held.get(item, 0)
        if missing > 0:
            action = ex.bootstrap._take_output(obs, item, missing)
            if action and action.get("type") in ("take", "take_many"):
                return action
    return None


def utility_round(ex, obs, machines, labs):
    """Collect paid outputs and stage complete crafts across the bound parallel bank."""
    from .construction_supply import COLLECT_BATCH

    held = dict(obs["inventory"])
    moves = []
    batch = purple.SCIENCE_COURIER_BATCH
    for m in machines:
        item = m["recipe"]
        n = m.get("output_inventory", {}).get(item, 0)
        limit = 20 if item == CELL else 2 * batch
        if n and held.get(item, 0) < limit and (n >= batch or m.get("status_name") != "working"):
            moves.append(transfer(obs, m, item, n, "crafter_output"))
            held[item] = held.get(item, 0) + n

    group = purple.parallel_lab_batch(obs, labs, PACK, held.get(PACK, 0))
    if group:
        moves.extend(transfer(obs, lab, PACK, 1, "lab_input") for lab in group)
        held[PACK] -= batch
    else:
        for lab in sorted(labs, key=_lab_priority):
            # Reserve 14 of the native round's 32 slots for two frame and two pack recipes.
            if held.get(PACK, 0) < batch or len(moves) >= 18:
                break
            if lab["inventory"].get(PACK, 0) < batch:
                moves.append(transfer(obs, lab, PACK, batch, "lab_input"))
                held[PACK] -= batch

    if any(l["inventory"].get(PACK, 0) > l["inventory"].get(purple.PACK, 0) for l in labs):
        green = "electronic-circuit"
        held[green] = max(0, held.get(green, 0) - COLLECT_BATCH)
    # Allocate one craft per assembler before topping up either. Combine the
    # allocations so each input slot is visited at most once per trip.
    for product in (PACK, FRAME):
        if held.get(product, 0) >= 2 * batch:
            continue
        inputs = {i["name"]: int(i["amount"]) for i in ex.catalog.recipes[product]["ingredients"]}
        targets = [(m, {}) for m in machines if m["recipe"] == product]
        for runs in range(1, STAGED_RUNS + 1):

            def gaps(pair):
                m, allocated = pair
                return {k: max(0, n * runs - m["inventory"].get(k, 0) - allocated.get(k, 0)) for k, n in inputs.items()}

            for m, allocated in sorted(targets, key=lambda pair: sum(gaps(pair).values())):
                need = gaps((m, allocated))
                if all(held.get(k, 0) >= n for k, n in need.items()):
                    for k, n in need.items():
                        if n:
                            allocated[k] = allocated.get(k, 0) + n
                            held[k] -= n
        for m, allocated in targets:
            moves.extend(transfer(obs, m, k, n, "crafter_input") for k, n in allocated.items())
    if len(moves) == 1:
        return moves[0]
    if moves:
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=moves,
            reason="supply parallel utility science batches",
        )


def parallel_frames(ex, obs, machines):
    """Run the staged frame and pack assemblers during upstream purple supply trips."""
    from .construction_supply import COLLECT_BATCH

    held = obs["inventory"]
    if (
        held.get(PACK, 0) + sum(m.get("output_inventory", {}).get(PACK, 0) for m in machines)
        >= 2 * purple.SCIENCE_COURIER_BATCH
    ):
        return None
    for m in machines:
        if m["recipe"] != PACK or m["inventory"].get(FRAME):
            continue
        if held.get(FRAME):
            return transfer(obs, m, FRAME, min(held[FRAME], 5), "crafter_input")
        for src in machines:
            count = src.get("output_inventory", {}).get(FRAME, 0)
            if src["recipe"] == FRAME and count:
                return transfer(obs, src, FRAME, count, "crafter_output")
    green = "electronic-circuit"
    spare = held.get(green, 0) - COLLECT_BATCH
    if spare <= 0:
        return None
    for m in machines:
        if m["recipe"] != FRAME or m.get("status_name") != "item_ingredient_shortage":
            continue
        ingredients = ex.catalog.recipes[FRAME]["ingredients"]
        runs = min(m["inventory"].get(i["name"], 0) // int(i["amount"]) for i in ingredients if i["name"] != green)
        per = next(int(i["amount"]) for i in ingredients if i["name"] == green)
        staged = m["inventory"].get(green, 0)
        if runs and staged < per <= staged + spare:
            return transfer(obs, m, green, min(spare, per * min(3, runs) - staged), "crafter_input")


def operate(ex, obs, state, board, machines):
    from .science_steel import support

    labs = _labs(ex, obs)
    if state.get("verified_tick"):
        evidence = proof(ex, obs)
        if evidence:
            return dict(status="succeeded", reason="research speed 6 completed with utility science", evidence=evidence)
        if labs:
            queue = queue_action(obs, [TECH], reason="increase lab speed with utility science")
            if queue:
                return queue
    if obs.get("research") == TECH and ex.game.backend == "assisted" and tuple(m["recipe"] for m in machines) == BANK:
        action = utility_round(ex, obs, machines, labs)
        if action:
            return action
        # Give a backed-up lab bank up to three delivery turns, then let
        # upstream production run. Never divert a full plastic fuel pickup.
        if obs["inventory"].get("coal", 0) < 50:
            turns = getattr(ex, "purple_delivery_turns", 0)
            if turns < 3:
                queued = [lab for lab in labs if lab["inventory"].get(PACK, 0) > lab["inventory"].get(purple.PACK, 0)]
                # A final full batch can be split unevenly across fewer than five labs.
                # This is only a priority hint. purple_feed rechecks the bound machines.
                available = obs["inventory"].get(purple.PACK, 0) + sum(
                    e.get("output_inventory", {}).get(purple.PACK, 0)
                    for e in obs.get("entities", [])
                    if e.get("recipe") == purple.PACK
                )
                if queued and (
                    purple.paired_backlog(obs) or purple.parallel_lab_batch(obs, queued, purple.PACK, available)
                ):
                    action = purple_feed(ex, obs, board, queued, delivery_only=True)
                    if action:
                        ex.purple_delivery_turns = turns + 1
                        return action
        ex.purple_delivery_turns = 0
        if obs["inventory"].get("coal", 0) < 50:
            action = _finish_staged_packs(ex, obs, machines, labs)
            if action:
                return action
        # A long mine build can consume a whole plastic batch between courier turns.
        # Give the yellow bank one supply turn before repeating the coal trip.
        if getattr(ex, "utility_after_plastic", False) and obs["inventory"].get("coal", 0) < 50:
            ex.utility_after_plastic = False
            if labs and sum(lab["inventory"].get(PACK, 0) for lab in labs) < 2 * purple.SCIENCE_COURIER_BATCH:
                action = _parallel_supply(ex, obs, machines, labs)
                if action:
                    return action
        action = purple.plastic_fuel(ex, obs)
        if action:
            if action["type"] == "insert":
                ex.utility_after_plastic = True
            return action
    action = support(ex, obs, board)
    if action:
        return action
    if obs.get("research") == TECH:
        waiting = [e for e in labs if e["inventory"].get(PACK, 0) > e["inventory"].get(purple.PACK, 0)]
        delivery = yellow_delivery(obs, labs)
        if delivery:
            return delivery
        if waiting:
            action = _parallel_supply(ex, obs, machines, labs)
            if action:
                return action
            action = purple_feed(ex, obs, board, waiting)
            if not action or not action.get("type") or action.get("type") == "take_many":
                local = parallel_frames(ex, obs, machines)
                if local:
                    return local
            if action and action.get("type"):
                return action
    return feed(ex, obs, machines, labs)
