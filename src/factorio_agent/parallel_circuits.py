"""Two opposing red circuit assemblers sharing the commissioned component headers."""

import json

from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .parallel_science import MACHINE, _connected, commission
from .planning import preflight
from .transport import xy

OWNER = "advanced_circuit_production"
NAME = "advanced_circuit_parallel"
RED = "advanced-circuit"
WIRE = "advanced_circuit_wire"
TAIL = "advanced_circuit_tail"


def layout(x, y):
    # Drop both outputs into the gap directly above an existing southbound pickup.
    interfaces = [entity("transport-belt", x + 18, y + 12, 8)]
    rows = [entity("transport-belt", x + 18, y + 5, 8)]
    for j, role in ((6, "input"), (11, "output")):
        rows.append(dict(entity("underground-belt", x + 18, y + j, 8), belt_to_ground_type=role))
    for c, side in ((15, 1), (21, -1)):
        interfaces.extend([entity("transport-belt", x + c, y + 8, 12), entity("transport-belt", x + c - 1, y + 9, 4)])
        rows.extend(
            [
                entity("small-electric-pole", x + c - 2, y + 6),
                entity("small-electric-pole", x + c + 2, y + 6),
                entity(MACHINE, x + c, y + 5, recipe=RED),
                entity("inserter", x + c, y + 7, 8),
                entity("long-handed-inserter", x + c - 1, y + 7, 8),
                entity("inserter", x + c + 2 * side, y + 5, 12 if side == 1 else 4),
            ]
        )
    pair = dict(input=[x + 18, y + 6], output=[x + 18, y + 11], direction=8)
    return _plan(rows, [], underground_pairs=[pair], interfaces=interfaces, layout_policy=NAME)


def wire_layout(x, y):
    # Feed the direct cable lane from its tail so both original machines
    # can spend more of their output on the centre green assembler.
    interfaces = [entity("transport-belt", x + 11, y + j, d) for j, d in ((0, 4), (6, 12))]
    rows = [entity("transport-belt", x + i, y, 4) for i in range(12, 17)]
    rows.extend(
        [
            entity("small-electric-pole", x + 14, y - 1),
            entity(MACHINE, x + 16, y - 3, recipe="copper-cable"),
            entity("fast-inserter", x + 16, y - 1, 8),
            entity("fast-inserter", x + 14, y - 3, 4),
            entity("transport-belt", x + 13, y - 3, 8),
            entity("transport-belt", x + 13, y + 5, 12),
            entity("transport-belt", x + 12, y + 5, 8),
            entity("transport-belt", x + 12, y + 6, 12),
        ]
    )
    rows.extend(entity("transport-belt", x + 13, y + j, 8) for j in range(2, 5))
    for j, role in ((-2, "input"), (1, "output")):
        rows.append(dict(entity("underground-belt", x + 13, y + j, 8), belt_to_ground_type=role))
    pair = dict(input=[x + 13, y - 2], output=[x + 13, y + 1], direction=8)
    return _plan(rows, [], underground_pairs=[pair], interfaces=interfaces, layout_policy=WIRE)


def tail_layout(x, y):
    interfaces = [entity("transport-belt", x + i, y + j, d) for i, j, d in ((21, 9, 4), (25, 8, 12), (26, 18, 4))]
    rows = [entity("transport-belt", x + i, y + 9, 4) for i in range(22, 27)]
    rows.extend(
        [
            entity("small-electric-pole", x + 24, y + 10),
            entity(MACHINE, x + 26, y + 12, recipe=RED),
            entity("inserter", x + 26, y + 10, 0),
            entity("long-handed-inserter", x + 25, y + 10, 0),
            entity("inserter", x + 26, y + 14, 0),
            entity("small-electric-pole", x + 25, y + 14),
        ]
    )
    rows.extend(entity("transport-belt", x + 26, y + j, 8) for j in range(15, 18))
    return _plan(rows, [], interfaces=interfaces, layout_policy=TAIL)


def north_tail_layout(x, y):
    """Return the seventh machine's output above the opposing row to its underground pickup."""
    interfaces = [entity("transport-belt", x + i, y + j, d) for i, j, d in ((21, 9, 4), (25, 8, 12), (18, 12, 8))]
    rows = [entity("transport-belt", x + i, y + 9, 4) for i in range(22, 25)]
    rows.extend(
        [
            entity("small-electric-pole", x + 23, y + 3),
            entity(MACHINE, x + 25, y + 5, recipe=RED),
            entity("inserter", x + 25, y + 7, 8),
            entity("long-handed-inserter", x + 24, y + 7, 8),
            entity("inserter", x + 25, y + 3, 8),
        ]
    )
    rows.extend(entity("transport-belt", x + i, y + 2, 12) for i in range(25, 18, -1))
    rows.extend(entity("transport-belt", x + 18, y + j, 8) for j in range(2, 5))
    return _plan(rows, [], interfaces=interfaces, layout_policy=TAIL, shared_return=True)


def _return_ready(root, obs, red, board):
    from .advanced_circuits import _key
    from .gas_link_build import _read
    from .transport import underground_proof

    expected = layout(**red["core"]["anchor"])
    installed = board["blocks"].get(NAME) or {}
    state = _read(root / "parallel-circuits.json")
    if (
        not state.get("verified_tick")
        or state["verified_tick"] > obs["tick"]
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != red["catalog_fingerprint"]
        or installed.get("clearance_world_id") != obs["world_id"]
        or installed.get("entities") != expected["entities"]
        or installed.get("underground_pairs") != expected["underground_pairs"]
        or not underground_proof(obs, expected)
    ):
        return False
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    for q in expected["entities"]:
        if q["name"] not in ("transport-belt", "underground-belt", "small-electric-pole"):
            continue
        e = live.get(_key(q))
        if not e or e["unit_number"] != state["bindings"].get(_key(q)):
            return False
        if q["name"] != "small-electric-pole" and e.get("direction") != q["direction"]:
            return False
    return True


def prepare(game, builder, obs, red, board, *, wire=False, tail=False):
    core = red["core"]
    if core.get("layout_policy") != "dedicated-advanced-circuit-subcells-v2" or len(core["red_machines"]) != 4:
        return None
    for pattern in (tail_layout, north_tail_layout) if tail else (wire_layout if wire else layout,):
        plan = pattern(**core["anchor"])
        if plan.get("shared_return") and board["blocks"].get(NAME, {}).get("clearance_world_id") != obs["world_id"]:
            continue
        candidate = _fit(game, builder, obs, red, board, plan)
        if candidate:
            return candidate
    return None


def _fit(game, builder, obs, red, board, plan):
    if not _connected(obs, red, board, plan["interfaces"], OWNER):
        return None
    cells = builder._occupied_by_plan(plan["entities"])
    for name, block in board["blocks"].items():
        if cells.intersection(builder._occupied_by_plan(block.get("entities", []))):
            return None
        if name != OWNER and block.get("reserved_area"):
            (l, t), (r, b) = block["reserved_area"]
            if any(l <= px < r and t <= py < b for px, py in cells):
                return None
    for reservation in board.get("shared_main_bus", {}).get("reservations", []):
        if reservation.get("area"):
            (l, t), (r, b) = reservation["area"]
            if any(l <= px < r and t <= py < b for px, py in cells):
                return None
    if any(xy(e) in cells for e in obs["entities"]):
        return None
    check = preflight(game, builder, obs, plan["entities"])
    if check.get("ok"):
        return dict(plan, clearance_world_id=obs["world_id"], clear_obstacles=check["clear_obstacles"])
    return None


def grow(ex, obs, *, wire=False, tail=False):
    red = getattr(getattr(ex, "advanced_circuits", None), "state", None) or {}
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if not obs.get("research") or not obs.get("enabled_recipes", {}).get(MACHINE) or not getattr(ex, "site", None):
        return None
    cooldown = "next_circuit_tail" if tail else "next_parallel_wire" if wire else "next_parallel_circuits"
    if obs["tick"] < getattr(ex, cooldown, 0) or any(
        s.get("phase") != "verified"
        or s.get("world_id") != obs["world_id"]
        or s.get("catalog_fingerprint") != ex.catalog.fingerprint
        for s in (red, blue)
    ):
        return None
    setattr(ex, cooldown, obs["tick"] + 180)
    board = ex.production_rows._board(obs)
    if not board:
        return None
    root = ex.production_rows.root
    name = TAIL if tail else WIRE if wire else NAME
    plan = board["blocks"].get(name)
    published = bool(plan)
    if not plan:
        plan = ex.site.parallel_circuits(ex.builder, obs, red, board, wire=wire, tail=tail)
        if not plan:
            setattr(ex, cooldown, obs["tick"] + 18000)
            return None
    if plan.get("layout_policy") != name or not _connected(obs, red, board, plan["interfaces"], OWNER):
        return None
    if plan.get("shared_return") and not _return_ready(root, obs, red, board):
        return None
    if not published:
        board["blocks"][name] = plan
        _atomic_json(root / "pcb-board.json", board)
    path = root / ("parallel-circuit-tail.json" if tail else "parallel-wire.json" if wire else "parallel-circuits.json")
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state["world_id"] != obs["world_id"] or state["catalog_fingerprint"] != ex.catalog.fingerprint:
        return None
    if tail:
        return commission(ex, obs, plan, path, state, RED, 1, cooldown)
    if wire:
        return commission(ex, obs, plan, path, state, "copper-cable", 1, cooldown)
    return commission(ex, obs, plan, path, state, RED, 2, cooldown, on_verified=lambda: grow(ex, obs, wire=True))


def _backed_up_feed(rows, obs, blocks, processor):
    """Share only the producer's own output while the processor belt is under construction."""
    from .advanced_circuits import _key
    from .production_rows import BLOCK_PREFIX

    green = "electronic-circuit"
    key = green + "__belt"
    row = rows.state(key) or {}
    if (
        obs.get("research") != "rocket-silo"
        or processor.get("phase") != "build"
        or processor.get("bar_set")
        or row.get("phase") != "verified"
        or dict(item=green, block=BLOCK_PREFIX + key, kind="board_port") not in processor.get("sources", [])
    ):
        return None
    for state, name in ((row, key), (processor, "processing-unit")):
        if (
            state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != rows.catalog.fingerprint
            or state.get("key") != name
            or state.get("refit")
            or not state.get("plan")
            or blocks.get(BLOCK_PREFIX + name) != state["plan"]
        ):
            return None
    line = row["line"]
    if line["output"] not in row["plan"]["ports"] or line["output"].get("item") != green:
        return None
    if any(q not in row["plan"]["entities"] for q in line["entities"]):
        return None
    machines = {_key(q) for q in line["entities"] if q.get("recipe") == green}
    if not any(
        e.get("recipe") == green
        and e.get("unit_number")
        and _key(e) in machines
        and e.get("electric_network_connected")
        and e.get("status_name") == "full_output"
        for e in obs["entities"]
    ):
        return None
    return line


def _silo_reserve(rows, obs, blocks, processor):
    """Fund the remaining silo motors and two minutes of processor production."""
    from math import ceil
    from .circuit_split import processor_rate
    from .production_rows import BLOCK_PREFIX

    motor = "electric-engine-unit"
    row = rows.state(motor) or {}
    output = row.get("line", {}).get("output") or {}
    if (
        processor.get("phase") != "verified"
        or not processor.get("bar_set")
        or row.get("phase") != "verified"
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != rows.catalog.fingerprint
        or not row.get("plan")
        or blocks.get(BLOCK_PREFIX + motor) != row["plan"]
        or output.get("item") != motor
        or output.get("direction") != "output"
        or output not in row["plan"].get("ports", [])
    ):
        return None
    chest = next(
        (e for e in obs["entities"] if e.get("unit_number") and e["name"] == output["name"] and xy(e) == xy(output)),
        None,
    )
    if not chest:
        return None

    def cost(recipe, item):
        return sum(i["amount"] for i in rows.catalog.recipes[recipe]["ingredients"] if i["name"] == item)

    rate = processor_rate(processor, obs)
    motors = cost("rocket-silo", motor)
    per_motor = cost(motor, "electronic-circuit")
    per_unit = cost("processing-unit", "electronic-circuit")
    if min(rate, motors, per_motor, per_unit) <= 0:
        return None
    missing = max(0, motors - chest["inventory"].get(motor, 0))
    return ceil(2 * rate) * per_unit + missing * per_motor


def feed_green(ex, obs, *, replenish=None, building=None, silo=False, stalled_units=None):
    """Use buffered processor inputs to exceed the dedicated green assembler's rate."""
    from .circuit_split import UNIT, _commissioned_feed, processor_crafts_to_reserve
    from .construction_supply import COLLECT_BATCH, MAX_SOURCES
    from .gas_link_build import _read
    from .production_rows import BLOCK_PREFIX
    from .rocket_feed import launch_verified
    from .advanced_circuits import _key

    if silo:
        if (
            building is not None
            or (obs.get("launch") or {}).get("rockets_launched") != 0
            or not (obs.get("research") == "rocket-silo" or obs.get("technologies", {}).get("rocket-silo"))
        ):
            return None
    elif not obs.get("research") or (building is None and not launch_verified(obs)):
        return None
    green = "electronic-circuit"
    rows = ex.production_rows
    if building is None:
        feed = _commissioned_feed(rows, obs)
        if not feed:
            return None
    blocks = (rows._board(obs) or {}).get("blocks", {})
    if building is not None:
        plan = _backed_up_feed(rows, obs, blocks, building)
        if not plan:
            return None
    else:
        plan = feed[0]["plan"]
        if blocks.get(BLOCK_PREFIX + UNIT) != plan:
            return None
    targets = []
    for name, file in ((NAME, "parallel-circuits.json"), (TAIL, "parallel-circuit-tail.json")):
        block = blocks.get(name) or {}
        if block.get("clearance_world_id") != obs["world_id"]:
            continue
        state = _read(rows.root / file)
        if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
            continue
        machines = {_key(e) for e in block["entities"] if e.get("recipe") == RED}
        for e in obs["entities"]:
            inv = e.get("inventory") or {}
            if (
                e.get("recipe") == RED
                and e.get("unit_number")
                and e.get("electric_network_connected")
                and _key(e) in machines
                and state["bindings"].get(_key(e)) == e["unit_number"]
                and inv.get(green, 0) < (6 if replenish else 2)
                and inv.get("plastic-bar", 0) >= 2
                and inv.get("copper-cable", 0) >= 4
            ):
                targets.append(e)
    if stalled_units is not None:
        targets = [e for e in targets if e["unit_number"] in stalled_units]
        if len(targets) < 2:
            return None
    if not targets:
        return None
    held = obs["inventory"].get(green, 0)
    tiles = {xy(e): e.get("direction", 0) for e in plan["entities"] if e["name"] == "transport-belt"}
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and tiles.get(xy(e)) == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {green}
    ]
    if building is not None or silo:
        from .electric_engine_supply import _collect_surplus

        reserve = (
            _silo_reserve(rows, obs, blocks, feed[0])
            if silo
            else sum(i["amount"] for i in rows.catalog.recipes[UNIT]["ingredients"] if i["name"] == green)
        )
        if not reserve or reserve <= 0 or sum(e["belt_inventory"][green] for e in belts) < reserve:
            return None
        if held < COLLECT_BATCH:
            return _collect_surplus(
                obs,
                belts,
                green,
                reserve,
                "share processor surplus above silo motor reserve"
                if silo
                else "share backed-up circuits during processor construction",
            )
    if held >= COLLECT_BATCH:
        targets.sort(key=lambda e: (e["inventory"].get(green, 0), e["unit_number"]))
        if replenish and not silo and building is None and ex.game.backend == "assisted":
            from .production_science import _transfer

            width = min(len(targets), held // COLLECT_BATCH, 3)
            if width >= 2:
                return dict(
                    type="science_round",
                    world_id=obs["world_id"],
                    moves=[_transfer(obs, e, green, COLLECT_BATCH, "crafter_input") for e in targets[:width]],
                    reason="distribute green circuits to parallel red assemblers",
                )
        target = targets[0]
        batches = 3 if building is not None or silo else 2 if replenish else 1
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            unit_number=target["unit_number"],
            world_id=obs["world_id"],
            inventory="crafter_input",
            item=green,
            count=min(held, batches * COLLECT_BATCH),
            reason="feed parallel red assemblers past the dedicated green capacity",
        )
    count = 3 * COLLECT_BATCH - held
    belts.sort(key=lambda e: -e["belt_inventory"][green])
    reserve = 20 * processor_crafts_to_reserve(feed[0], obs)
    if sum(e["belt_inventory"][green] for e in belts) < reserve + count:
        return replenish() if replenish else None
    if sum(e["belt_inventory"][green] for e in belts[:MAX_SOURCES]) < count:
        return None
    return dict(
        type="take_many",
        item=green,
        count=count,
        world_id=obs["world_id"],
        sources=[
            dict(kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"])
            for e in belts[:MAX_SOURCES]
        ],
        reason="share green circuits above the processor reserve",
    )
