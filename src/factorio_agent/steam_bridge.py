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
    if obs.get("enabled_recipes", {}).get("long-handed-inserter"):
        direct = _long_arm(game, builder, obs, sources, targets, blocked, zones)
        if direct:
            return direct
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


def _long_arm(game, builder, obs, sources, targets, blocked, zones):
    """Bridge parallel coal belts directly, reserving power before building the arm."""
    from .power_grid import plan_connection

    attempts = 0
    for source in sources:
        x, y = xy(source)
        forward = source.get("direction", 0)
        for side in ((forward + 4) % 16, (forward - 4) % 16):
            sx, sy = VECTORS[side]
            target = targets.get((x + 4 * sx, y + 4 * sy))
            if not target or target.get("direction", 0) % 8 != forward % 8:
                continue
            a, b = x + 2 * sx, y + 2 * sy
            arm = entity("long-handed-inserter", a, b, (side + 8) % 16)
            if (a, b) in blocked or any(l <= a < r and t <= b < u for (l, t), (r, u) in zones):
                continue
            fx, fy = VECTORS[forward]
            for dx, dy in ((sx - fx, sy - fy), (sx + fx, sy + fy), (sx, sy), (-sx, -sy)):
                point = dict(x=a + dx, y=b + dy)
                if (point["x"], point["y"]) in blocked:
                    continue
                if attempts >= 6:
                    return None
                attempts += 1
                power = plan_connection(game, builder, obs, point, [arm], keep_out=zones)
                if not power.get("ok") or len(power["entities"]) > 3:
                    continue
                poles = power["entities"]
                if any(
                    xy(q) in blocked or any(l <= i < r and t <= j < u for (l, t), (r, u) in zones)
                    for q in poles
                    for i, j in [xy(q)]
                ):
                    continue
                specs = [*poles, arm]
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


def second_arm(game, builder, obs, board, plan, sources):
    """Share the existing drop belt. Only draw farther downstream on the same mine lane."""
    arms = [e for e in plan["entities"] if e["name"] == ARM]
    if len(arms) != 1:
        return None
    arm = arms[0]
    source = next((e for e in sources if e["unit_number"] == plan["source_unit"]), None)
    if not source:
        return None
    dx, dy = VECTORS[source.get("direction", 0)]
    x, y = xy(source)
    second = next(
        (e for e in sources if xy(e) == (x + dx, y + dy) and e.get("direction", 0) == source.get("direction", 0)), None
    )
    if not second:
        return None
    i, j = xy(arm)
    new = entity(ARM, i + dx, j + dy, arm["direction"])
    ax, ay = VECTORS[arm["direction"]]
    if (i + dx - ax, j + dy - ay) not in {xy(e) for e in plan["entities"] if e["name"] == BELT}:
        return None
    if any(
        xy(new) in builder._occupied_by_plan(block.get(field, []))
        for block in board["blocks"].values()
        for field in ("entities", "growth_entities")
    ):
        return None
    for reservation in (board.get("shared_main_bus") or {}).get("reservations", []):
        if reservation.get("area"):
            (l, t), (r, b) = reservation["area"]
            if l <= i + dx < r and t <= j + dy < b:
                return None
    check = preflight(game, builder, obs, [new])
    if not check.get("ok") or check.get("clear_obstacles"):
        return None
    return _plan(
        [*plan["entities"], new],
        [],
        layout_policy=plan["layout_policy"],
        source_unit=plan["source_unit"],
        target_unit=plan["target_unit"],
        second_unit=second["unit_number"],
        clearance_world_id=obs["world_id"],
        clear_obstacles=[],
    )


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
            # An unbound replacement cannot prove either depletion or output.
            result.append(None)
            continue
        result.append(e.get("status_name"))
    return result


def _dry_start(state, obs):
    """A finished, water-filled pair can be waiting for its very first coal."""
    if not state.get("ok") or not state.get("tap", {}).get("built"):
        return False
    live = {(e["name"], *xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    boilers = []
    engines = 0
    for spec in state["plan"]["entities"]:
        if spec["name"] not in ("steam-engine", "boiler"):
            continue
        actual = live.get((spec["name"], *xy(spec)))
        if not actual or actual.get("direction", 0) != spec.get("direction", 0):
            return False
        if spec["name"] == "boiler":
            boilers.append(actual)
        else:
            engines += 1
    return (
        engines == 2
        and len(boilers) == 1
        and boilers[0].get("status_name") == "no_fuel"
        and (boilers[0].get("fluids") or {}).get("water", 0) > 0
    )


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
    dead_belts = []
    reduced = {}
    active = []
    strong = {}
    for bank in mines.get("banks", []):
        plan = bank.get("plan") or {}
        if not current(bank) or not bank.get("ready") or plan.get("resource") != "coal" or not plan.get("ports"):
            continue
        statuses = _drills(bank, drills)
        if set(statuses) == {"no_minable_resources"}:
            dead.add(trunk_key(bank))
            dead_belts.extend(plan["entities"])
        else:
            exhausted = statuses.count("no_minable_resources")
            rate = bank.get("nominal_rate_per_minute", 0)
            if exhausted and rate > 0 and None not in statuses:
                reduced[trunk_key(bank)] = (
                    rate * (len(statuses) - exhausted) / len(statuses),
                    {xy(e) for e in plan["entities"] if e["name"] == BELT},
                )
            productive = sum(s in ("working", "waiting_for_space_in_destination") for s in statuses)
            if productive >= 3:
                active.extend(plan["entities"])
            if productive >= 4:
                strong.update({xy(e): trunk_key(bank) for e in plan["entities"] if e["name"] == BELT})
    if not (dead or reduced) or not active:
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
    donors = [e for e in _belts(active, live) if published.get(xy(e)) == e.get("direction", 0)]
    steam = ex.steam_expansion
    stages = list(_commissioned(steam, obs, ex.catalog.fingerprint, blocks))
    states = list(steam._stage_states())
    for state in states:
        tap = (state or {}).get("tap") or {}
        if not state or not current(state) or tap.get("item") != "coal" or state.get("shared_coal_from"):
            continue
        partial = tap.get("trunk") in reduced
        if not partial and tap.get("trunk") not in dead:
            continue
        specs = state["plan"]["entities"]
        # The registered owner is the same for every independent tap. Resolve
        # the numbered block by its published plan, never by the owner alone.
        names = [
            key
            for key, block in blocks.items()
            if (
                key == "steam_expansion"
                or (key.startswith("steam_expansion_") and key.removeprefix("steam_expansion_").isdigit())
            )
            and block.get("entities") == specs
        ]
        if len(names) != 1:
            continue
        name = names[0]
        starting = not any(row == specs for row, _ in stages)
        if starting and not _dry_start(state, obs):
            continue
        if blocks.get(name + "_coal_tap", {}).get("entities") != tap["entities"]:
            continue
        targets = {xy(e): e for e in _belts(tap["entities"], live)}
        sources = donors
        key = name + "_coal_bridge"
        plan = blocks.get(key)
        if plan and plan.get("source_unit") in {e["unit_number"] for e in _belts(dead_belts, live)}:
            # Keep the original link intact. Its mine ran out after commissioning.
            key += "_reserve"
            plan = blocks.get(key)
        if partial:
            # Later banks can join downstream of the steam splitter. Count only
            # proven shared consumers against the original bank's remaining rate.
            demand = tap.get("demand_per_minute", 0)
            for peer in states:
                if (
                    peer
                    and current(peer)
                    and peer.get("shared_coal_from") == name
                    and peer.get("tap") == tap
                    and any(row == peer.get("plan", {}).get("entities") for row, _ in stages)
                ):
                    demand += peer.get("coal_rate", 0)
            remaining, own = reduced[tap["trunk"]]
            if (demand <= remaining and not starting and not plan) or not targets:
                continue
            sources = [e for e in donors if xy(e) not in own]
        if not targets:
            continue
        targets.update({xy(e): e for e in _belts(specs, live)})
        if not plan:
            feed = [q for q in specs if q["name"] == BELT]
            if (
                not targets
                or not feed
                or len(list(_belts(feed, live))) != len(feed)
                or ((starting or not partial) and any(live[xy(e)].get("belt_inventory") for e in feed))
            ):
                continue
            stocked = [e for e in sources if e.get("belt_inventory", {}).get("coal", 0) >= (4 if partial else 1)]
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
            or ("second_unit" in plan and not any(e["unit_number"] == plan["second_unit"] for e in sources))
        ):
            continue
        check = preflight(ex.game, ex.builder, obs, plan["entities"])
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        action = ex.builder.ensure_plan(obs, plan)
        if action.get("type"):
            ex.next_steam_bridge = obs["tick"] + 90
            return action
        if action.get("status") != "succeeded" or "second_unit" in plan:
            continue
        donor = next((strong.get(xy(e)) for e in sources if e["unit_number"] == plan["source_unit"]), None)
        if not donor or not any(e.get("belt_inventory") for e in _belts(specs, live)):
            continue
        # Count commissioned boilers on the same feed, including chained extensions.
        served = {name}
        for peer in steam._stage_states():
            if not peer or not current(peer) or peer.get("shared_coal_from") not in served:
                continue
            assets = peer.get("plan", {}).get("entities")
            if any(row == assets for row, _ in stages):
                served.update(
                    k for k, b in blocks.items() if k.startswith("steam_expansion") and b.get("entities") == assets
                )
        if len(served) < 3:
            continue
        extra = ex.site.second_steam_arm(
            ex.builder, obs, board, plan, [e for e in sources if strong.get(xy(e)) == donor]
        )
        if extra:
            blocks[key] = extra
            _atomic_json(ex.production_rows.root / "pcb-board.json", board)
            ex.next_steam_bridge = obs["tick"] + 90
            build = ex.builder.ensure_plan(obs, extra)
            return build if build.get("type") else None
    return None
