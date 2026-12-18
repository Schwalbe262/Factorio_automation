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


def prepare(game, builder, obs, red, board, *, wire=False):
    core = red["core"]
    if core.get("layout_policy") != "dedicated-advanced-circuit-subcells-v2" or len(core["red_machines"]) != 4:
        return None
    plan = (wire_layout if wire else layout)(**core["anchor"])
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


def grow(ex, obs, *, wire=False):
    red = getattr(getattr(ex, "advanced_circuits", None), "state", None) or {}
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if not obs.get("research") or not obs.get("enabled_recipes", {}).get(MACHINE) or not getattr(ex, "site", None):
        return None
    cooldown = "next_parallel_wire" if wire else "next_parallel_circuits"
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
    name = WIRE if wire else NAME
    plan = board["blocks"].get(name)
    if not plan:
        plan = ex.site.parallel_circuits(ex.builder, obs, red, board, wire=wire)
        if not plan:
            setattr(ex, cooldown, obs["tick"] + 18000)
            return None
        board["blocks"][name] = plan
        _atomic_json(root / "pcb-board.json", board)
    if plan.get("layout_policy") != name or not _connected(obs, red, board, plan["interfaces"], OWNER):
        return None
    path = root / ("parallel-wire.json" if wire else "parallel-circuits.json")
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state["world_id"] != obs["world_id"] or state["catalog_fingerprint"] != ex.catalog.fingerprint:
        return None
    if wire:
        return commission(ex, obs, plan, path, state, "copper-cable", 1, cooldown)
    return commission(ex, obs, plan, path, state, RED, 2, cooldown, on_verified=lambda: grow(ex, obs, wire=True))
