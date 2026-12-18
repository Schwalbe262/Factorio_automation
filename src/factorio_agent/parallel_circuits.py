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


def prepare(game, builder, obs, red, board):
    core = red["core"]
    if core.get("layout_policy") != "dedicated-advanced-circuit-subcells-v2" or len(core["red_machines"]) != 4:
        return None
    plan = layout(**core["anchor"])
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


def grow(ex, obs):
    red = getattr(getattr(ex, "advanced_circuits", None), "state", None) or {}
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if not obs.get("research") or not obs.get("enabled_recipes", {}).get(MACHINE) or not getattr(ex, "site", None):
        return None
    if obs["tick"] < getattr(ex, "next_parallel_circuits", 0) or any(
        s.get("phase") != "verified"
        or s.get("world_id") != obs["world_id"]
        or s.get("catalog_fingerprint") != ex.catalog.fingerprint
        for s in (red, blue)
    ):
        return None
    ex.next_parallel_circuits = obs["tick"] + 180
    board = ex.production_rows._board(obs)
    if not board:
        return None
    root = ex.production_rows.root
    plan = board["blocks"].get(NAME)
    if not plan:
        plan = ex.site.parallel_circuits(ex.builder, obs, red, board)
        if not plan:
            ex.next_parallel_circuits = obs["tick"] + 18000
            return None
        board["blocks"][NAME] = plan
        _atomic_json(root / "pcb-board.json", board)
    if plan.get("layout_policy") != NAME or not _connected(obs, red, board, plan["interfaces"], OWNER):
        return None
    path = root / "parallel-circuits.json"
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state["world_id"] != obs["world_id"] or state["catalog_fingerprint"] != ex.catalog.fingerprint:
        return None
    return commission(ex, obs, plan, path, state, RED, 2, "next_parallel_circuits")
