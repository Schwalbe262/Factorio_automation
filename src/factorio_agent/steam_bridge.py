"""Side-feed an exhausted steam tap from a nearby live coal conveyor."""

from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .mine_trunk import trunk_key
from .planning import preflight
from .routing import VECTORS
from .steam_restore import _commissioned
from .transport import xy

BELT = "transport-belt"
ARM = "burner-inserter"


def prepare(game, builder, obs, board, sources, targets):
    """Drop across a parallel lane, then sideload the tap without cutting either belt."""
    blocked = {xy(e) for e in obs["entities"]}
    # An unconnected belt pointing at the proposed run would merge its
    # contents into the fuel stream, even when its tile is currently empty.
    for e in obs["entities"]:
        if e["name"] in (BELT, "fast-transport-belt", "express-transport-belt", "underground-belt"):
            x, y = xy(e)
            dx, dy = VECTORS[e.get("direction", 0)]
            blocked.add((x + dx, y + dy))
    bus = board.get("shared_main_bus") or {}
    zones = [r["area"] for r in bus.get("reservations", []) if r.get("area")]
    for block in board["blocks"].values():
        for field in ("entities", "growth_entities"):
            blocked.update(builder._occupied_by_plan(block.get(field, [])))
    for source in sources:
        x, y = xy(source)
        forward = source.get("direction", 0)
        dx, dy = VECTORS[forward]
        for side in ((forward + 4) % 16, (forward - 4) % 16):
            sx, sy = VECTORS[side]
            for distance in (1, 2, 3):
                dest = (x + 2 * sx + distance * dx, y + 2 * sy + distance * dy)
                target = targets.get(dest)
                if not target or target.get("direction", 0) not in (side, (side + 8) % 16):
                    continue
                specs = [
                    entity(BELT, x + 2 * sx + i * dx, y + 2 * sy + i * dy, forward) for i in reversed(range(distance))
                ]
                specs.append(entity(ARM, x + sx, y + sy, (side + 8) % 16))
                if any(xy(q) in blocked for q in specs):
                    continue
                if any(l <= i < r and t <= j < b for (l, t), (r, b) in zones for i, j in map(xy, specs)):
                    continue
                check = preflight(game, builder, obs, specs)
                if check.get("ok") and not check.get("clear_obstacles"):
                    return _plan(
                        specs,
                        [],
                        clearance_world_id=obs["world_id"],
                        clear_obstacles=[],
                        source_unit=source["unit_number"],
                        target_unit=target["unit_number"],
                        layout_policy="steam_coal_bridge",
                    )
    return None


def _belts(specs, live):
    for spec in specs:
        if spec["name"] == BELT:
            e = live.get(xy(spec))
            if (
                e
                and e.get("direction", 0) == spec.get("direction", 0)
                and not set(e.get("belt_inventory") or {}) - {"coal"}
            ):
                yield e


def _drills(bank, live):
    bound = bank.get("native_drill_bindings") or []
    if not bound or len(bound) != sum(e["name"] == "electric-mining-drill" for e in bank["plan"]["entities"]):
        return []
    result = []
    for q in bound:
        e = live.get(xy(q))
        if not e or e["unit_number"] != q["unit_number"] or e.get("direction", 0) != q.get("direction", 0):
            return []
        result.append(e.get("status_name"))
    return result


def recover(ex, obs):
    mines = getattr(getattr(ex, "outposts", None), "state", None)
    if not isinstance(mines, dict) or not obs.get("world_id") or ex.game.backend != "assisted":
        return None
    if obs["tick"] < getattr(ex, "next_steam_bridge", 0):
        return None
    ex.next_steam_bridge = obs["tick"] + 1800

    def current(s):
        return s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == ex.catalog.fingerprint

    if not current(mines):
        return None
    drills = {xy(e): e for e in obs["entities"] if e["name"] == "electric-mining-drill" and e.get("unit_number")}
    dead = set()
    active = []
    for bank in mines.get("banks", []):
        plan = bank.get("plan") or {}
        if not current(bank) or not bank.get("ready") or plan.get("resource") != "coal" or not plan.get("ports"):
            continue
        statuses = _drills(bank, drills)
        if set(statuses) == {"no_minable_resources"}:
            dead.add(trunk_key(bank))
        elif sum(s in ("working", "waiting_for_space_in_destination") for s in statuses) >= 3:
            active.extend(plan["entities"])
    if not dead or not active:
        return None
    board = ex.production_rows._board(obs)
    if not board or not current(board):
        return None
    blocks = board["blocks"]
    live = {xy(e): e for e in obs["entities"] if e["name"] == BELT and e.get("unit_number")}
    published = {
        xy(e): e.get("direction", 0)
        for b in blocks.values()
        if b.get("resource") == "coal"
        for e in b["entities"]
        if e["name"] == BELT
    }
    sources = [e for e in _belts(active, live) if published.get(xy(e)) == e.get("direction", 0)]
    steam = ex.steam_expansion
    stages = list(_commissioned(steam, obs, ex.catalog.fingerprint, blocks))
    for state in steam._stage_states():
        tap = (state or {}).get("tap") or {}
        if not state or not current(state) or tap.get("trunk") not in dead or tap.get("item") != "coal":
            continue
        specs = state["plan"]["entities"]
        if not any(row == specs for row, _ in stages):
            continue
        name = tap["owner"]
        if blocks.get(name + "_coal_tap", {}).get("entities") != tap["entities"]:
            continue
        targets = {xy(e): e for e in _belts(tap["entities"], live)}
        key = name + "_coal_bridge"
        plan = blocks.get(key)
        if not plan:
            feed = [q for q in specs if q["name"] == BELT]
            if (
                not targets
                or not feed
                or len(list(_belts(feed, live))) != len(feed)
                or any(live[xy(e)].get("belt_inventory") for e in feed)
            ):
                continue
            stocked = [e for e in sources if e.get("belt_inventory", {}).get("coal", 0) > 0]
            plan = ex.site.steam_coal_bridge(ex.builder, obs, board, stocked, targets)
            if not plan:
                continue
            blocks[key] = plan
            _atomic_json(ex.production_rows.root / "pcb-board.json", board)
        if (
            plan.get("clearance_world_id") != obs["world_id"]
            or plan.get("layout_policy") != "steam_coal_bridge"
            or not any(e["unit_number"] == plan.get("source_unit") for e in sources)
            or not any(e["unit_number"] == plan.get("target_unit") for e in targets.values())
        ):
            continue
        check = preflight(ex.game, ex.builder, obs, plan["entities"])
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        action = ex.builder.ensure_plan(obs, plan)
        if action.get("type"):
            ex.next_steam_bridge = obs["tick"] + 90
            return action
    return None
