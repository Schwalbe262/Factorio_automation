"""Batch delivery from existing production to a remote lubricant-side electric engine row."""

from .board import entity
from .construction_supply import COLLECT_BATCH, MAX_SOURCES
from .routing import VECTORS
from .transport import xy

PRODUCT = "electric-engine-unit"
ENGINE = "engine-unit"
CIRCUIT = "electronic-circuit"


def buffers(line):
    return paired_buffers(line, {ENGINE: "production_row_" + ENGINE, CIRCUIT: "production_row_" + CIRCUIT + "__belt"})


def paired_buffers(line, sources):
    """Two adjacent inputs each get a dedicated chest and powered inserter."""
    inner, outer = sources
    ports = {p["item"]: p for p in line["inputs"] if p.get("kind") == "item"}
    if set(ports) != set(sources):
        return None
    direction = ports[outer]["facing"]
    dx, dy = VECTORS[direction]
    x, y = xy(ports[outer])
    a, b = xy(ports[inner])
    if ports[inner]["facing"] != direction or abs(a - x) + abs(b - y) != 1 or dx * (a - x) + dy * (b - y):
        return None
    added = [entity("small-electric-pole", 2 * x - a - dx, 2 * y - b - dy)]
    feeds = {}
    for item, port in ports.items():
        x, y = xy(port)
        arm = entity("inserter", x - dx, y - dy, (direction + 8) % 16)
        chest = entity("iron-chest", x - 2 * dx, y - 2 * dy)
        feeds[item] = dict(chest=chest, arm=arm)
        added.extend([arm, chest])
    return dict(
        ok=True,
        entities=line["entities"] + added,
        routes=[],
        connections=[],
        sources=[dict(item=item, kind="assisted_stock", block=sources[item]) for item in feeds],
        taps=[],
        route_taps=[],
        ignored_units=[],
        assisted_inputs=feeds,
    )


def _running_processor_extension(rows, obs, pu, find):
    """An unfinished extension can still have an operating original processor."""
    if pu.get("phase") != "build" or not pu.get("extended") or pu.get("key") != "processing-unit":
        return False
    board = rows._board(obs)
    if not board or board["blocks"].get("production_row_processing-unit") != pu.get("plan"):
        return False
    return any(
        spec.get("recipe") == "processing-unit"
        and (machine := find(spec)).get("recipe") == "processing-unit"
        and machine.get("unit_number")
        and machine.get("electric_network_connected")
        and machine.get("products_finished", 0) > 0
        for spec in pu["line"]["entities"]
    )


def _copper_inlet(src, live, owner):
    """Follow only the published copper connection downstream from a loaded, orphaned input."""
    link = next(
        (v for v in src.get("connections", []) if v.get("item") == "copper-plate" and v.get("owner") == owner), None
    )
    if not link:
        return None
    start, end = (xy({"position": link[k]}) for k in ("source", "destination"))
    plan = src["plan"]
    route = {xy(q): q for q in plan["entities"] if q["name"] in ("transport-belt", "underground-belt")}
    for pair in plan.get("underground_pairs", []):
        direction = pair["direction"]
        dx, dy = VECTORS[direction]
        i, j = tuple(pair["input"]), tuple(pair["output"])
        if (j[0] + dx, j[1] + dy) != start:
            continue
        peer = live.get(i, {})
        if (
            j in live
            or peer.get("name") != "underground-belt"
            or peer.get("belt_to_ground_type") != "input"
            or peer.get("direction") != direction
            or peer.get("underground_neighbour")
            or peer.get("underground_pair_verified") is not False
            or set(peer.get("belt_inventory") or {}) != {"copper-plate"}
            or (i[0] + dx * pair["span"], i[1] + dy * pair["span"]) != j
            or not 2 <= pair["span"] <= peer.get("max_underground_distance", 0)
        ):
            return None
        for p, role in ((i, "input"), (j, "output")):
            q = route.get(p, {})
            if (
                q.get("name") != "underground-belt"
                or q.get("belt_to_ground_type") != role
                or q.get("direction") != direction
            ):
                return None
        path = []
        seen = set()
        pos = start
        while pos != end:
            q = route.get(pos, {})
            if pos in seen or q.get("name") != "transport-belt" or q.get("direction") not in VECTORS:
                return None
            seen.add(pos)
            e = live.get(pos)
            if not e:
                path.append(q)
            elif (
                e["name"] != "transport-belt"
                or e.get("direction") != q["direction"]
                or set(e.get("belt_inventory") or {}) - {"copper-plate"}
            ):
                return None
            vx, vy = VECTORS[q["direction"]]
            pos = (pos[0] + vx, pos[1] + vy)
        if live.get(end, {}).get("name") != "transport-belt" or live[end].get("direction") != route.get(end, {}).get(
            "direction"
        ):
            return None
        # Close the downstream gaps before reconnecting the pressurized underground segment.
        return list(reversed(path)) + [route[j]], dict(
            position=peer["position"], unit_number=peer["unit_number"], direction=direction, span=pair["span"]
        )
    return None


def processor_prerequisite(ex, obs):
    """Reopen the circuit outlet and the water route beside it before siting processors."""
    from .late_water import restore

    repair = restore_processor_feed(ex.production_rows, obs)
    if repair or ex.production_rows.state("processing-unit"):
        return repair
    return restore(ex, obs)


def restore_processor_feed(rows, obs):
    """Repair a verified green row before planning a route from its missing outlet."""
    from .core.deterministic_builder import _plan
    from .planned_tap import released_tiles
    from .planning import preflight

    if rows.game.backend != "assisted" or rows.state("processing-unit"):
        return None
    key = CIRCUIT + "__belt"
    src = rows.state(key) or {}
    if (
        src.get("phase") != "verified"
        or src.get("key") != key
        or src.get("item") != CIRCUIT
        or src.get("world_id") != obs["world_id"]
        or src.get("catalog_fingerprint") != rows.catalog.fingerprint
        or not src.get("plan")
        or not src.get("line", {}).get("reserved_area")
    ):
        return None
    owner = "production_row_" + key
    blocks = (rows._board(obs) or {}).get("blocks", {})
    if blocks.get(owner) != src["plan"]:
        return None
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    (left, top), (right, bottom) = src["line"]["reserved_area"]
    missing = []
    for q in src["line"]["entities"]:
        x, y = xy(q)
        if not (left <= x < right and top <= y < bottom) or q not in src["plan"]["entities"]:
            continue
        if q["name"] not in (
            "transport-belt",
            "fast-inserter",
            "long-handed-inserter",
            "small-electric-pole",
            "assembling-machine-1",
            "assembling-machine-2",
        ):
            continue
        e = live.get((x, y))
        if e:
            if e["name"] != q["name"]:
                return None
            if q.get("recipe") and not e.get("recipe"):
                return rows.builder.ensure_plan(obs, _plan([q], []))
        else:
            missing.append(q)
    if not missing:
        return None
    cells = set(rows.builder._occupied_by_plan(missing))
    if cells.intersection(released_tiles(rows.root, obs["world_id"], include_pending=True)):
        return None
    if any(
        cells.intersection(rows.builder._occupied_by_plan(b.get("entities", [])))
        for k, b in blocks.items()
        if k != owner
    ):
        return None
    q = missing[0]
    check = preflight(rows.game, rows.builder, obs, [q])
    if check.get("clear_obstacles"):
        return None
    if check.get("ok"):
        return rows.builder.ensure_plan(obs, _plan([q], []))
    if check.get("reason") != "block_protected_entity_obstruction" or check.get("entity") != "item-on-ground":
        return None
    name = q["name"]
    if not obs["inventory"].get(name):
        return rows.builder.bootstrap.ensure_item(obs, name, sum(m["name"] == name for m in missing))
    return dict(
        type="build",
        name=name,
        item=name,
        position=q["position"],
        direction=q.get("direction", 0),
        world_id=obs["world_id"],
        circuit_spill=True,
        reason="restore published processor circuit feed",
    )


def restore_circuit_line(rows, obs, src):
    """Restore internal belts or a witnessed copper inlet, excluding released cells."""
    from .core.deterministic_builder import _plan
    from .petroleum import _payload
    from .planned_tap import released_tiles
    from .planning import preflight

    key = CIRCUIT + "__belt"
    if (
        src.get("key") != key
        or src.get("phase") != "verified"
        or src.get("item") != CIRCUIT
        or src.get("world_id") != obs["world_id"]
        or src.get("catalog_fingerprint") != rows.catalog.fingerprint
        or not src.get("plan")
        or not src.get("line", {}).get("reserved_area")
    ):
        return None
    owner = "production_row_" + key
    board = rows._board(obs) or {}
    if board.get("blocks", {}).get(owner) != src["plan"]:
        return None
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    (left, top), (right, bottom) = src["line"]["reserved_area"]
    missing = []
    for q in src["line"]["entities"]:
        x, y = xy(q)
        if q["name"] not in ("fast-inserter", "transport-belt") or not (left <= x < right and top <= y < bottom):
            continue
        e = live.get((x, y))
        if e:
            if e["name"] != q["name"] or e.get("direction") != q.get("direction"):
                return None
        elif q in src["plan"]["entities"]:
            missing.append(q)
    inlet = None
    if not missing:
        inlet = _copper_inlet(src, live, owner)
        if not inlet:
            return None
        missing = inlet[0]
    cells = {xy(q) for q in missing}
    if cells.intersection(released_tiles(rows.root, obs["world_id"], include_pending=True)):
        return None
    for name, block in board["blocks"].items():
        if name != owner and cells.intersection(rows.builder._occupied_by_plan(block.get("entities", []))):
            return None
    if inlet:
        q = missing[0]
        check = preflight(rows.game, rows.builder, obs, [q])
        if check.get("clear_obstacles") or not (
            check.get("ok")
            or (check.get("reason") == "block_protected_entity_obstruction" and check.get("entity") == "item-on-ground")
        ):
            return None
        item = q["name"]
        if not obs["inventory"].get(item):
            result = rows.builder.bootstrap.ensure_item(obs, item, sum(v["name"] == item for v in missing))
            return result if result.get("type") else None
        from .core.deterministic_underground import underground_fields

        return dict(
            type="build",
            name=item,
            item=item,
            position=q["position"],
            direction=q["direction"],
            **underground_fields(q),
            world_id=obs["world_id"],
            cable_spill=True,
            copper_peer=inlet[1],
            reason="restore copper feed downstream before reconnecting the underground input",
        )
    check = preflight(rows.game, rows.builder, obs, missing)
    if check.get("ok") and not check.get("clear_obstacles"):
        action = rows.builder.ensure_plan(obs, _plan(missing, []))
        return action if action.get("type") else None
    if check.get("reason") != "block_protected_entity_obstruction" or check.get("entity") != "item-on-ground":
        return None
    p = check["position"]
    if not any(abs(x - p["x"]) <= 0.5 and abs(y - p["y"]) <= 0.5 for x, y in cells):
        return None
    result = rows.game.query(
        """
local p=helpers.json_to_table(PAYLOAD)
local e=target(p,"item-on-ground")
if not e or e.type~="item-entity" or e.position.x~=p.x or e.position.y~=p.y then return failure("cable_debris_changed")end
local st=e.stack
if not st or not st.valid_for_read or st.name~="copper-cable" or st.quality.name~="normal" then return failure("cable_debris_unexpected")end
return success{count=st.count}
""".replace("PAYLOAD", _payload(p))
    )
    if result.get("ok") and result.get("count", 0) > 0:
        target = next((q for q in missing if abs(xy(q)[0] - p["x"]) < 0.5 and abs(xy(q)[1] - p["y"]) < 0.5), None)
        if not target or target["name"] != "transport-belt":
            return None
        if not obs["inventory"].get("transport-belt"):
            return rows.builder.bootstrap.ensure_item(
                obs, "transport-belt", sum(q["name"] == "transport-belt" for q in missing)
            )
        return dict(
            type="build",
            name=target["name"],
            item=target["name"],
            direction=target["direction"],
            position=target["position"],
            world_id=obs["world_id"],
            cable_spill=True,
            reason="recover loose cable and restore the belt before the inserter drops again",
        )
    return None


def silo_motors(ex, obs, *, feed_iron=None):
    action = supply(ex.production_rows, obs, silo=True, feed_iron=feed_iron)
    # Sparse belts may move before execution. Throttle pickups only,
    # so a collected batch reaches the motor buffer on the next pass.
    if action and action.get("type") == "take_many" and action.get("item") == CIRCUIT:
        if obs.get("tick", 0) < getattr(ex, "next_motor_pickup", 0):
            return None
        ex.next_motor_pickup = obs.get("tick", 0) + 480
    return action


def _moving_circuits(action, specs, find, upstream):
    """Follow sparse moving stock across adjacent verified belt tiles, within the source cap."""
    route = {xy(q): q for q in specs if q["name"] == "transport-belt" and xy(q) not in upstream}
    sources = {}
    for source in action["sources"]:
        pos = xy(source)
        for _ in range(4):
            spec = route.get(pos)
            if not spec or len(sources) >= MAX_SOURCES:
                break
            belt = find(spec)
            direction = spec.get("direction", 0)
            if (
                not belt.get("unit_number")
                or direction not in VECTORS
                or belt.get("direction", 0) != direction
                or set(belt.get("belt_inventory") or {}) - {action["item"]}
            ):
                break
            sources[pos] = dict(
                name=belt["name"], position=belt["position"], unit_number=belt["unit_number"], kind="belt"
            )
            dx, dy = VECTORS[direction]
            pos = pos[0] + dx, pos[1] + dy
    return dict(action, sources=list(sources.values())) if sources else action


def supply(rows, obs, state=None, *, feed_iron=None, orbital=False, silo=False):
    if state is None:
        state = rows.state(PRODUCT)
        if state.get("phase") != "verified":
            return None
    elif (
        state.get("phase") == "build"
        and state.get("bar_set")
        and obs.get("technologies", {}).get("rocket-silo")
        and not (obs.get("launch") or {}).get("rockets_launched")
        and not orbital
    ):
        # The row builder has already verified placement and the chest bar.
        # Without a first motor it cannot reach the normal silo supply turn.
        silo = True
    feeds = state.get("plan", {}).get("assisted_inputs")
    if not feeds or rows.game.backend != "assisted" or state.get("item") != PRODUCT:
        return None

    def current(s):
        return s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == rows.catalog.fingerprint

    if not current(state):
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"]}

    def find(e):
        return live.get((e["name"], *xy(e))) or {}

    output = find(state["line"]["tail"]["chest"])
    if not output or output.get("inventory", {}).get(PRODUCT, 0) >= 200:
        return None
    motors = (output.get("inventory") or {}).get(PRODUCT, 0) + obs.get("inventory", {}).get(PRODUCT, 0)
    if silo and motors >= 200:
        return None
    for item in (ENGINE, CIRCUIT):
        chest = find(feeds[item]["chest"])
        arm = find(feeds[item]["arm"])
        if (
            not chest
            or not arm.get("electric_network_connected")
            or arm.get("direction") != feeds[item]["arm"]["direction"]
        ):
            continue
        stock = chest.get("inventory") or {}
        if set(stock) - {item} or stock.get(item, 0) >= COLLECT_BATCH:
            continue
        held = obs.get("inventory", {}).get(item, 0)
        batch = 30 if item == ENGINE else 50
        if held >= COLLECT_BATCH:
            return dict(
                type="insert",
                name=chest["name"],
                position=chest["position"],
                inventory="chest",
                item=item,
                count=min(held, batch),
                reason="supply remote electric engine input buffer from carried stock",
            )
        src = rows.state(ENGINE if item == ENGINE else CIRCUIT + "__belt")
        if not current(src) or src.get("phase") != "verified" or src.get("item") != item:
            continue
        if item == ENGINE:
            source = find(src["line"]["tail"]["chest"])
            count = min(batch, (source.get("inventory") or {}).get(item, 0) - COLLECT_BATCH)
            if count >= COLLECT_BATCH:
                return dict(
                    type="take",
                    name=source["name"],
                    position=source["position"],
                    inventory="chest",
                    item=item,
                    count=count,
                    reason="collect stock engines for the lubricant-side row",
                )
        else:
            repair = restore_circuit_line(rows, obs, src)
            if repair:
                return repair
            belts = []
            seen = set()
            specs = list(src["line"]["entities"])
            # Normally keep the entire remaining launch bill on the processor branch.
            # A long belt can cover that bill even before all units are crafted.
            pu = rows.state("processing-unit") or {}
            reserve = 0
            parallel_reserve = 0
            if (
                current(pu)
                and pu.get("item") == "processing-unit"
                and (
                    pu.get("phase") == "verified"
                    or ((orbital or silo) and _running_processor_extension(rows, obs, pu, find))
                )
                and {"item": CIRCUIT, "block": "production_row_electronic-circuit__belt", "kind": "board_port"}
                in pu.get("sources", [])
            ):
                stored = (find(pu["line"]["tail"]["chest"]).get("inventory") or {}).get("processing-unit", 0)
                if silo:
                    stored += obs.get("inventory", {}).get("processing-unit", 0)
                recipe = getattr(rows.catalog, "recipes", {}).get("processing-unit", {})
                per_unit = sum(i["amount"] for i in recipe.get("ingredients", []) if i["name"] == CIRCUIT)
                if orbital and per_unit > 0:
                    # Only called for missing equipment motors once rocket two
                    # is ready. Leave the collector's processor bill intact.
                    from .core.deterministic_cargo import PAYLOAD

                    units = sum(
                        n * i["amount"]
                        for name, n in PAYLOAD.items()
                        for i in rows.catalog.recipes.get(name, {}).get("ingredients", [])
                        if i["name"] == "processing-unit"
                    )
                    if units > 0:
                        carried = obs.get("inventory", {}).get("processing-unit", 0)
                        reserve = max(0, units - stored - carried) * per_unit
                        specs.extend(pu["plan"]["entities"])
                elif silo and per_unit > 0 and (stored >= 200 or stored >= motors + 15):
                    # Both silo ingredients are made concurrently. Keep one
                    # processor craft on its route while motors trail by a batch.
                    parallel_reserve = per_unit
                    specs.extend(pu["plan"]["entities"])
                elif stored >= 270:
                    specs.extend(pu["plan"]["entities"])
                elif (
                    (obs.get("research") == "rocket-silo" or obs.get("technologies", {}).get("rocket-silo"))
                    and stored >= 200
                    and per_unit > 0
                ):
                    reserve = (270 - stored) * per_unit
                    specs.extend(pu["plan"]["entities"])
            for spec in specs:
                if spec["name"] != "transport-belt":
                    continue
                e = find(spec)
                if e.get("direction", 0) != spec.get("direction", 0) or set(e.get("belt_inventory") or {}) != {item}:
                    continue
                count = (e.get("belt_inventory") or {}).get(item, 0)
                if count and e.get("unit_number") and e["unit_number"] not in seen:
                    seen.add(e["unit_number"])
                    belts.append((count, e))
            if parallel_reserve:
                upstream = {xy(e) for e in src["line"]["entities"] if e["name"] == "transport-belt"}
                spare = _collect_surplus(
                    obs,
                    [e for _, e in belts if xy(e) not in upstream],
                    item,
                    parallel_reserve,
                    "share the processor circuit feed with lagging silo motors",
                )
                if spare:
                    if all(n == 1 for n, _ in belts):
                        return _moving_circuits(spare, specs, find, upstream)
                    return spare
                belts = [(n, e) for n, e in belts if xy(e) in upstream]
            if reserve:
                upstream = {xy(e) for e in src["line"]["entities"] if e["name"] == "transport-belt"}
                if sum(n for n, e in belts if xy(e) not in upstream) < reserve + batch + COLLECT_BATCH:
                    belts = [(n, e) for n, e in belts if xy(e) in upstream]
            chosen = sorted(belts, key=lambda q: -q[0])[:MAX_SOURCES]
            count = min(batch, sum(n for n, _ in chosen) - COLLECT_BATCH)
            if count >= COLLECT_BATCH:
                return dict(
                    type="take_many",
                    item=item,
                    count=count,
                    world_id=obs["world_id"],
                    sources=[
                        dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt")
                        for _, e in chosen
                    ],
                    reason="collect spare machine-produced circuits for the lubricant-side row",
                )
            if (
                feed_iron
                and (silo or orbital or obs.get("research") == "rocket-silo")
                and state.get("phase") == "verified"
                and src.get("key") == CIRCUIT + "__belt"
            ):
                # Only after no surplus circuit batch could be collected. Feed one
                # commissioned assembler with cable but no iron on this exact line.
                return feed_circuit_machine(src, find, feed_iron)
    return None


def starved_circuit_machines(src, find):
    for spec in src["line"]["entities"]:
        if spec.get("recipe") != CIRCUIT:
            continue
        machine = find(spec)
        inv = machine.get("inventory") or {}
        if (
            machine.get("recipe") == CIRCUIT
            and machine.get("unit_number")
            and machine.get("products_finished", 0) > 0
            and machine.get("electric_network_connected")
            and machine.get("status_name") == "item_ingredient_shortage"
            and set(inv) == {"copper-cable"}
            and inv["copper-cable"] >= 3
        ):
            yield machine


def feed_circuit_machine(src, find, feed_iron):
    machine = next(starved_circuit_machines(src, find), None)
    return feed_iron(machine) if machine else None


def processing_iron(ex, obs, *, stock_target=270):
    """Supply the verified green circuit port if processing units run short for launch."""
    from math import ceil
    from .circuit_split import processor_rate
    from .handlers.research import _batch_iron, _circuit_iron

    rows = getattr(ex, "production_rows", None)
    if not rows or getattr(ex, "reserve_mine_iron", False) is True:
        return None
    pu = rows.state("processing-unit") or {}
    src = rows.state(CIRCUIT + "__belt") or {}
    for row, item in ((pu, "processing-unit"), (src, CIRCUIT)):
        if (
            row.get("item") != item
            or row.get("world_id") != obs["world_id"]
            or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            return None
    if dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port") not in pu["sources"]:
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"] if e.get("unit_number")}

    def find(spec):
        return live.get((spec["name"], *xy(spec)), {})

    if src.get("phase") != "verified" or (
        pu.get("phase") != "verified" and not _running_processor_extension(rows, obs, pu, find)
    ):
        return None
    chest = find(pu["line"]["tail"]["chest"])
    if (
        not chest
        or chest["inventory"].get("processing-unit", 0) + obs["inventory"].get("processing-unit", 0) >= stock_target
    ):
        return None
    machines = [
        machine
        for spec in pu["line"]["entities"]
        if spec.get("recipe") == "processing-unit"
        and (machine := find(spec)).get("recipe") == "processing-unit"
        and machine.get("status_name") in ("working", "item_ingredient_shortage")
    ]
    if not machines:
        return None
    if (
        len(machines) >= 2
        and rows.game.backend == "assisted"
        and all(m.get("products_finished") and m["inventory"].get(CIRCUIT, 0) >= 20 for m in machines)
    ):
        from .parallel_circuits import feed_green

        if action := feed_green(ex, obs, silo=True):
            return action
    if any(
        m.get("status_name") == "item_ingredient_shortage" and m["inventory"].get(CIRCUIT, 0) < 20 for m in machines
    ):
        repair = restore_circuit_line(rows, obs, src)
        if repair:
            return repair
        if (
            src.get("plan")
            and (rows._board(obs) or {}).get("blocks", {}).get("production_row_" + CIRCUIT + "__belt") == src["plan"]
        ):
            from .science_engine_supply import wire_copper

            bound = [
                e
                for q in src["line"]["entities"]
                if q.get("recipe") in (CIRCUIT, "copper-cable")
                and q in src["plan"]["entities"]
                and (e := find(q)).get("recipe") == q["recipe"]
                and e.get("electric_network_connected")
                and e.get("products_finished", 0) > 0
            ]
            copper = wire_copper(ex, obs, bound)
            if copper:
                return copper
    main = pu["line"].get("main", {})
    reserve = 20 * ceil(2 * processor_rate(pu, obs))
    for machine in machines:
        if (
            obs.get("technologies", {}).get("rocket-silo")
            and machine.get("products_finished", 0) > 0
            and machine.get("electric_network_connected")
            and machine.get("status_name") == "item_ingredient_shortage"
            and machine["inventory"].get(CIRCUIT, 0) < 20
            and machine["inventory"].get("advanced-circuit", 0) >= 2
        ):
            held = obs["inventory"].get(CIRCUIT, 0)
            if held >= COLLECT_BATCH:
                return dict(
                    type="insert",
                    item=CIRCUIT,
                    count=min(held, 30),
                    name=machine["name"],
                    position=machine["position"],
                    inventory="crafter_input",
                    reason="batch circuits to the operating launch processor",
                )
            # A long feed can hold hundreds while its pickup tile is empty.
            # Keep two crafts on the original belt for the next assembler.
            belts = [
                e
                for spec in pu.get("plan", {}).get("entities", [])
                if spec["name"] == "transport-belt"
                and (e := find(spec))
                and e.get("direction", 0) == spec.get("direction", 0)
                and set(e.get("belt_inventory") or {}) == {CIRCUIT}
            ]
            # If the feed is below two minutes of stock, restart parallel
            # producers before spending a trip moving their output by hand.
            if (
                src.get("plan")
                and rows.game.backend == "assisted"
                and sum(e["belt_inventory"][CIRCUIT] for e in belts) < reserve
                and sum(1 for _ in starved_circuit_machines(src, find)) >= 2
            ):
                from .production_science import _green_supply

                if refill := _green_supply(ex, obs, refill_only=True):
                    return refill
            action = _collect_surplus(obs, belts, CIRCUIT, 40, "shorten the processor circuit delivery trip")
            if action:
                return action
        if machine["inventory"].get("advanced-circuit", 0) < 2 and machine["inventory"].get(CIRCUIT, 0) >= 20:
            action = _red_surplus(ex, obs, pu, machine)
            if not action and obs.get("technologies", {}).get("rocket-silo"):
                action = _circuit_iron(ex, obs, launch=True)
            if action:
                return action
    # Refill before a long belt empties. Two minutes of input at the verified
    # row rate includes the material already travelling to the assemblers.
    in_transit = sum(
        (find(spec).get("belt_inventory") or {}).get(CIRCUIT, 0)
        for spec in pu.get("plan", {}).get("entities", ())
        if spec["name"] == "transport-belt"
    )
    if (
        obs.get("research") == "rocket-silo"
        and main.get("count") == 1
        and main.get("growth", {}).get("remaining_slots")
    ):
        # Stock both slots before expansion. Allow for consumption during the next delivery.
        reserve = reserve * 2 + COLLECT_BATCH
    if in_transit >= reserve:
        return None
    if src.get("plan") and rows.game.backend == "assisted":
        from .production_science import _green_supply

        return _green_supply(ex, obs, refill_only=True)
    return feed_circuit_machine(src, find, lambda e: _batch_iron(ex, obs, e, "supply launch processing unit circuits"))


def science_circuits(ex, obs):
    """Buy a batch for starved red assemblers only above both launch bills."""
    from .advanced_circuits import _key

    rows = getattr(ex, "production_rows", None)
    if obs.get("research") != "rocket-silo" or getattr(getattr(rows, "game", None), "backend", None) != "assisted":
        return None
    red = getattr(getattr(ex, "advanced_circuits", None), "state", {}) or {}
    pu = rows.state("processing-unit") or {}
    if pu.get("phase") == "build" and not pu.get("bar_set"):
        from .parallel_circuits import feed_green

        return feed_green(ex, obs, building=pu)
    motor = rows.state(PRODUCT) or {}
    for state in (red, pu, motor):
        if (
            state.get("phase") != "verified"
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != rows.catalog.fingerprint
        ):
            return None
    if dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port") not in pu.get(
        "sources", []
    ):
        return None
    targets = [
        e
        for e in obs["entities"]
        if e.get("recipe") == "advanced-circuit"
        and e.get("unit_number")
        and red.get("bindings", {}).get(_key(e)) == e["unit_number"]
        and e.get("electric_network_connected")
        and e.get("status_name") in ("working", "item_ingredient_shortage")
        and e["inventory"].get(CIRCUIT, 0) < 2
        and e["inventory"].get("plastic-bar", 0) >= 2
        and e["inventory"].get("copper-cable", 0) >= 4
    ]
    if not targets:
        return None
    held = obs["inventory"].get(CIRCUIT, 0)
    if held < COLLECT_BATCH and len(targets) < 2:
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    reserve = COLLECT_BATCH
    for row, item, needed in ((pu, "processing-unit", 270), (motor, PRODUCT, 200)):
        if row.get("item") != item:
            return None
        chest = row["line"]["tail"]["chest"]
        output = live.get((chest["name"], *xy(chest)))
        if not output:
            return None
        cost = sum(i["amount"] for i in rows.catalog.recipes[item]["ingredients"] if i["name"] == CIRCUIT)
        if cost <= 0:
            return None
        reserve += cost * max(0, needed - output["inventory"].get(item, 0))
    tiles = {xy(e): e.get("direction", 0) for e in pu["plan"]["entities"] if e["name"] == "transport-belt"}
    belts = [
        e
        for (name, x, y), e in live.items()
        if name == "transport-belt"
        and tiles.get((x, y)) == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {CIRCUIT}
    ]
    if held >= COLLECT_BATCH:
        if sum(e["belt_inventory"][CIRCUIT] for e in belts) < reserve:
            return None
        e = min(targets, key=lambda m: m["inventory"].get(CIRCUIT, 0))
        return dict(
            type="insert",
            name=e["name"],
            position=e["position"],
            inventory="crafter_input",
            item=CIRCUIT,
            count=min(held, 30),
            reason="feed the science circuit row",
        )
    return _collect_surplus(obs, belts, CIRCUIT, reserve, "collect spare circuits above both launch reserves")


def commission_processor(ex, obs):
    """Bridge a dry circuit tap only until the first native craft on the published stock row."""
    rows = ex.production_rows
    item = "processing-unit"
    pu = rows.state(item) or {}
    if (
        pu.get("phase") != "build"
        or pu.get("key") != item
        or pu.get("item") != item
        or pu.get("world_id") != obs["world_id"]
        or pu.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not pu.get("plan")
        or (rows._board(obs) or {}).get("blocks", {}).get("production_row_" + item) != pu["plan"]
    ):
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    for spec in pu["line"]["entities"]:
        if spec.get("recipe") != item:
            continue
        machine = live.get((spec["name"], *xy(spec)), {})
        if (
            machine.get("recipe") == item
            and machine.get("products_finished") == 0
            and machine.get("status_name") == "item_ingredient_shortage"
            and machine.get("fluids", {}).get("sulfuric-acid", 0) >= 5
            and machine["inventory"].get(CIRCUIT, 0) >= 20
            and machine["inventory"].get("advanced-circuit", 0) < 2
        ):
            delivery = _red_surplus(ex, obs, pu, machine)
            if delivery or not pu.get("bar_set") or not machine.get("electric_network_connected"):
                return delivery
            if pu.get("extended") and obs.get("technologies", {}).get("rocket-silo"):
                local = _start_extension(ex, obs, pu, live, spec)
                if local:
                    return local
            # A busy science row may never back up enough to start this row.
            # Only the completed build waiting on the first red input may
            # share the registered splitter before its first output proof.
            from .circuit_split import share

            return share(rows, obs, first_craft=True)
    return None


def _start_extension(ex, obs, pu, live, target):
    """Move one batch along the processor row when the first assembler takes every red."""
    from .advanced_circuits import _key

    item = "advanced-circuit"
    plan = pu["plan"].get("entities", [])
    if (
        target not in plan
        or dict(item=item, block="advanced_circuit_production", kind="route_tap") not in pu["sources"]
    ):
        return None
    if not any(
        q.get("recipe") == "processing-unit"
        and q in plan
        and (e := live.get((q["name"], *xy(q))))
        and e.get("recipe") == "processing-unit"
        and e.get("electric_network_connected")
        and e.get("products_finished", 0) > 0
        for q in pu["line"]["entities"]
    ):
        return None
    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or item not in blue.get("sources", {})
        or not blue.get("bindings")
    ):
        return None
    route = {
        xy(q): e
        for q in plan
        if q["name"] == "transport-belt"
        and (e := live.get((q["name"], *xy(q))))
        and e.get("direction", 0) == q.get("direction", 0)
        and _key(e) not in blue["bindings"]
        and not set(e.get("belt_inventory") or {}) - {item}
    }
    belts = [e for e in route.values() if e.get("belt_inventory")]
    take = _collect_surplus(
        obs, belts, item, COLLECT_BATCH, "commission the extra processor from its own red circuit feed"
    )
    if take:
        take["count"] = COLLECT_BATCH
        if all(e["belt_inventory"][item] == 1 for e in belts):
            return _moving_circuits(take, route.values(), lambda q: q, set())
    return take


def _red_surplus(ex, obs, pu, machine):
    from .advanced_circuits import _key

    item = "advanced-circuit"
    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or item not in blue.get("sources", {})
        or dict(item=item, block="advanced_circuit_production", kind="route_tap") not in pu["sources"]
        or not machine.get("electric_network_connected")
    ):
        return None
    held = obs["inventory"].get(item, 0)
    if held >= COLLECT_BATCH:
        return dict(
            type="insert",
            item=item,
            count=min(held, 30),
            name=machine["name"],
            position=machine["position"],
            inventory="crafter_input",
            reason="carry surplus red circuits to the processing row",
        )
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and set(e.get("belt_inventory") or {}) == {item}
        and blue["bindings"].get(_key(e)) == e["unit_number"]
    ]
    # After silo research leave two delivery loads on the science feed.
    reserve = 60 if obs.get("technologies", {}).get("rocket-silo") else 150
    return _collect_surplus(obs, belts, item, reserve, "collect surplus advanced circuits above the science reserve")


def _collect_surplus(obs, belts, item, reserve, reason):
    total = sum(e["belt_inventory"][item] for e in belts)
    chosen = sorted(belts, key=lambda e: -e["belt_inventory"][item])[:MAX_SOURCES]
    count = min(30, total - reserve, sum(e["belt_inventory"][item] for e in chosen))
    if count < COLLECT_BATCH:
        return None
    return dict(
        type="take_many",
        item=item,
        count=count,
        world_id=obs["world_id"],
        sources=[
            dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt") for e in chosen
        ],
        reason=reason,
    )
