"""Extend the straight fuel belt of a commissioned water-sharing steam row."""

import json

from . import mine_trunk
from .board import entity
from .core.deterministic_builder import boiler_coal_per_minute
from .core.deterministic_state import _atomic_json
from .planning import overlap
from .steam_layout import PITCH, adjacent_layouts, overlaps, plant_frame, reserved_area
from .steam_siting import known_rows
from .transport import underground_proof, xy


def bridge(core, found, side):
    """Join two identical inline stubs, following their actual direction."""
    entry = "west" if side == 1 else "east"
    if found["entry"] != entry or core["layout"]["coal_entry"] != entry:
        return []
    old = [e for e in core["entities"] if e["name"] == "transport-belt"]
    new = [e for e in found["entities"] if e["name"] == "transport-belt"]
    if not old or not new:
        return []
    direction = old[0].get("direction", 0)
    if any(e.get("direction", 0) != direction for e in old + new):
        return []
    dx, dy = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}[direction]

    def along(e):
        x, y = xy(e)
        return dx * x + dy * y

    x, y = xy(max(old, key=along))
    gap = PITCH - len(new)
    if xy(min(new, key=along)) != (x + (gap + 1) * dx, y + (gap + 1) * dy):
        return []
    return [entity("transport-belt", x + i * dx, y + i * dy, direction) for i in range(1, gap + 1)]


def available(trunk, tap, block, rate):
    source = trunk.get("taps", {}).get(tap["name"], {})
    if not source.get("built") or source.get("entities") != tap["entities"]:
        return False
    others = sum(
        v["rate"] for k, v in trunk.get("shared_boilers", {}).items() if k != block and v["tap"] == tap["name"]
    )
    return source["demand_per_minute"] + others + rate <= mine_trunk.belt_rate() / 2


def register(root, obs, tap, block, rate):
    """Reserve additional demand once, without recutting or replacing the source tap."""
    state = mine_trunk.ledger(root, obs["world_id"])
    trunk = state["trunks"].get(tap["trunk"], {})
    if not available(trunk, tap, block, rate) or not mine_trunk.tap_standing(obs, tap):
        return {"status": "blocked", "reason": "steam_shared_coal_source_changed"}
    rows = trunk.setdefault("shared_boilers", {})
    wanted = {"tap": tap["name"], "rate": rate}
    if rows.get(block) != wanted:
        rows[block] = wanted
        _atomic_json(root / mine_trunk.STATE_FILE, state)
    return None


def buried_bridge(found, existing):
    """Only replace an uninterrupted five-pipe link between adjacent boiler ports."""
    pipes = sorted(xy(e) for e in found["entities"] if e["name"] == "pipe")
    if len(pipes) != PITCH - 3:
        return None
    start, end = pipes[0], pipes[-1]
    dx, dy = int(end[0] > start[0]), int(end[1] > start[1])
    if dx + dy != 1 or pipes != [(start[0] + dx * i, start[1] + dy * i) for i in range(len(pipes))]:
        return None
    if any(e["name"] == "pipe-to-ground" and xy(e) in pipes for e in existing):
        return None
    direction = 4 if dx else 8
    pair = dict(first=list(start), last=list(end), direction=direction, span=len(pipes) - 1)
    rows = [e for e in found["entities"] if e["name"] != "pipe"]
    rows.extend([entity("pipe-to-ground", *start, (direction + 8) % 16), entity("pipe-to-ground", *end, direction)])
    return dict(found, entities=rows, fluid_underground_pairs=[pair])


def candidates(stage, obs, board):
    root = stage.path.parent
    existing = known_rows(stage.builder, board)
    actual = {(e["name"], *xy(e)): e for e in obs["entities"]}
    for number in range(stage.stage - 1, 0, -1):
        suffix = f"-{number}" if number > 1 else ""
        name = "steam_expansion" + suffix.replace("-", "_")
        path = root / f"steam-expansion{suffix}.json"
        if name not in board["blocks"] or not path.exists():
            continue
        source = json.loads(path.read_text(encoding="utf-8"))
        if (
            source.get("world_id") != obs["world_id"]
            or source.get("catalog_fingerprint") != stage.catalog.fingerprint
            or source.get("coal_source") != "trunk_tap"
            or not source.get("samples")
        ):
            continue
        core, tap, plan = source["core"], source["tap"], source["plan"]
        if board["blocks"][name].get("entities") != plan["entities"]:
            continue
        rate = boiler_coal_per_minute(stage.catalog)
        trunk = mine_trunk.ledger(root, obs["world_id"])["trunks"].get(tap["trunk"], {})
        if not available(trunk, tap, stage.block, rate) or not mine_trunk.tap_standing(obs, tap):
            continue
        if not underground_proof(obs, plan) or any(
            (live := actual.get((e["name"], *xy(e)))) is None
            or (
                e["name"] in ("transport-belt", "underground-belt", "burner-inserter", "boiler")
                and live.get("direction", 0) != e.get("direction", 0)
            )
            for e in plan["entities"]
        ):
            continue
        frame = plant_frame(core)
        if not frame:
            continue
        for layout in adjacent_layouts(frame, core, existing):
            for found in layout["variants"]:
                links = bridge(core, found, layout["side"])
                if not links or overlaps(links, existing + found["entities"]):
                    continue
                area = reserved_area(found["entities"] + links)
                if any(
                    k != name and b.get("reserved_area") and overlap(area, b["reserved_area"])
                    for k, b in board["blocks"].items()
                ):
                    continue
                yield layout, found, links, tap, name, rate, area
                buried = buried_bridge(found, existing + obs["entities"])
                if buried:
                    yield layout, buried, links, tap, name, rate, area
