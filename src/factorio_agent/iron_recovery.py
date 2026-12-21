"""Restore a previously producing paired mine against a verified ore outlet."""

import hashlib
import json

from .core.deterministic_builder import _plan
from .depleted_drill_retirement import effective_mining_plan
from .planning import preflight
from .routing import VECTORS
from .transport import xy

DRILL = "electric-mining-drill"
BELT = "transport-belt"
POLE = "small-electric-pole"


def _smelter_join(bank, board, port, live):
    """A vanished secondary outlet can be rebuilt up to an intact district belt."""
    join = bank.get("consumer_connection") or {}
    target = join.get("target") or {}
    entry = join.get("entry_port") or {}
    facing = port.get("facing")
    if (
        join.get("kind") != "same-item perpendicular side-load"
        or join.get("item") != "iron-ore"
        or entry.get("item") != "iron-ore"
        or entry.get("direction") != "input"
        or entry.get("facing") != facing
        or facing not in VECTORS
        or target.get("name") != BELT
        or target.get("direction") not in ((facing + 4) % 16, (facing - 4) % 16)
        or not target.get("position")
        or not entry.get("position")
    ):
        return False
    at = xy(target)
    trunk = live.get((BELT, at))
    district = board["blocks"].get("smelting_district", {})
    if (
        not trunk
        or trunk.get("direction") != target["direction"]
        or set(trunk.get("belt_inventory", {})) != {"iron-ore"}
        or not any(
            e["name"] == BELT and xy(e) == at and e.get("direction") == target["direction"]
            for e in district.get("entities", [])
        )
    ):
        return False
    # Follow the published branch, never replace the live receiving belt.
    belts = {xy(e): e["direction"] for e in bank["plan"]["entities"] if e["name"] == BELT}
    point = xy(port)
    if belts.get(point) != facing or at in belts:
        return False
    while point in belts:
        direction = belts.pop(point)
        if direction not in VECTORS:
            return False
        dx, dy = VECTORS[direction]
        following = (point[0] + dx, point[1] + dy)
        if point == xy(entry):
            return following == at and direction == facing
        point = following
    return False


def _district_join(bank, board, port, live):
    """Trace the original branch through its typed tunnels to the exact district belt."""
    join = bank.get("consumer_connection") or {}
    target = join.get("target") or {}
    entry = join.get("entry_port") or {}
    facing = entry.get("facing")
    resource = port.get("item")
    if (
        resource not in ("coal", "copper-ore")
        or join.get("kind") != "same-item perpendicular side-load"
        or join.get("item") != resource
        or entry.get("item") != resource
        or entry.get("direction") != "input"
        or facing not in VECTORS
        or target.get("name") != BELT
        or not target.get("unit_number")
        or not target.get("position")
        or not entry.get("position")
        or target.get("direction") not in ((facing + 4) % 16, (facing - 4) % 16)
    ):
        return False
    at = xy(target)
    receiver = live.get((BELT, at), {})
    if (
        receiver.get("unit_number") != target["unit_number"]
        or receiver.get("direction") != target["direction"]
        or set(receiver.get("belt_inventory") or {}) - {resource}
        or not any(
            q["name"] == BELT and xy(q) == at and q.get("direction") == target["direction"]
            for q in board["blocks"].get("smelting_district", {}).get("entities", [])
        )
    ):
        return False
    plan = bank["plan"]
    path = {xy(q): q for q in plan["entities"] if q["name"] in (BELT, "underground-belt")}
    tunnels = {tuple(p["input"]): p for p in plan.get("underground_pairs", [])}
    pos = xy(port)
    if path.get(pos, {}).get("direction") != port["facing"] or at in path:
        return False
    while pos in path:
        q = path.pop(pos)
        d = q["direction"]
        if d not in VECTORS:
            return False
        dx, dy = VECTORS[d]
        if q["name"] == "underground-belt":
            pair = tunnels.get(pos)
            if not pair or pair["direction"] != d or q.get("belt_to_ground_type") != "input":
                return False
            span = pair["span"]
            pos = (pos[0] + span * dx, pos[1] + span * dy)
            end = path.pop(pos, {})
            if (
                span <= 0
                or tuple(pair["output"]) != pos
                or end.get("name") != "underground-belt"
                or end.get("direction") != d
                or end.get("belt_to_ground_type") != "output"
            ):
                return False
        following = (pos[0] + dx, pos[1] + dy)
        if pos == xy(entry):
            return following == at and d == facing
        pos = following
    return False


def candidates(bank, board, obs, catalog):
    plan = bank.get("plan") or {}
    ore = plan.get("resource")
    if (
        not bank.get("ready")
        or bank.get("pending_extension")
        or not bank.get("native_drill_bindings")
        or not bank.get("defense_scope_id")
        or bank.get("world_id") != obs.get("world_id")
        or bank.get("catalog_fingerprint") != catalog.fingerprint
        or plan.get("layout_policy") != "pcb-paired-mining-v1"
        or ore not in ("iron-ore", "copper-ore", "coal")
        or not any(
            block.get("entities") == plan["entities"] and block.get("ports") == plan["ports"]
            for name, block in board["blocks"].items()
            if name.startswith(ore + "_mining")
        )
    ):
        return
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    port = next((p for p in plan["ports"] if p["direction"] == "output" and p["item"] == ore), None)
    if not port:
        return
    outlet = live.get((BELT, xy(port)))
    if outlet and outlet.get("direction") != port["facing"]:
        return
    if outlet and set(outlet.get("belt_inventory") or {}) - {ore}:
        return
    if (ore == "coal" and (not outlet or bank.get("consumer_connection"))) or (ore == "copper-ore" and not outlet):
        from .transport import underground_proof

        if ore == "copper-ore" and not underground_proof(obs, plan):
            return
        if not _district_join(bank, board, port, live) or not any(
            k.startswith(ore + "_mining")
            and all(q.get(field) == plan.get(field) for field in ("entities", "ports", "underground_pairs"))
            for k, q in board["blocks"].items()
        ):
            return
    elif not outlet and (ore != "iron-ore" or not _smelter_join(bank, board, port, live)):
        return
    belts = [e for e in plan["entities"] if e["name"] == BELT]
    poles = [e for e in plan["entities"] if e["name"] == POLE]
    bindings = {(xy(q), q["direction"]) for q in bank["native_drill_bindings"]}
    for side, drills in sorted(plan.get("producer_rows", {}).items()):
        if not drills or any(
            d.get("mining_resource") != ore or d not in plan["entities"] or (xy(d), d["direction"]) not in bindings
            for d in drills
        ):
            continue
        local = [
            p
            for p in poles
            if p.get("mining_resource") and any(max(abs(a - b) for a, b in zip(xy(p), xy(d))) <= 2 for d in drills)
        ]
        link = [p for p in poles if not p.get("mining_resource")]
        strip = belts + local + link + drills
        if not any((e["name"], xy(e)) not in live for e in strip):
            continue
        if any(
            live[(e["name"], xy(e))].get("direction") != e["direction"]
            for e in belts + drills
            if (e["name"], xy(e)) in live
        ):
            continue
        yield side, strip


def _productive_strip(ex, obs, strip, check):
    """Skip only missing, exhausted drill sites. Keep the published route intact."""
    if check.get("reason") != "block_terrain_or_immovable_obstruction" or check.get("entity") != DRILL:
        return strip
    installed = {xy(e) for e in obs["entities"] if e["name"] == DRILL}
    lost = [q for q in strip if q["name"] == DRILL and xy(q) not in installed]
    if not any(q["position"] == check.get("position") for q in lost):
        return strip
    positions = json.dumps([q["position"] for q in lost], separators=(",", ":"))
    survey = ex.game.query(
        "local spots=helpers.json_to_table(" + json.dumps(positions) + ") "
        "local empty={} for i,p in ipairs(spots) do "
        "empty[i]=s.count_entities_filtered{type='resource',area={{p.x-2.5,p.y-2.5},{p.x+2.5,p.y+2.5}}}==0 "
        "end return {ok=true,empty=empty}"
    )
    empty = survey.get("empty")
    if not survey.get("ok") or not isinstance(empty, list) or len(empty) != len(lost):
        return strip
    skip = [q for q, exhausted in zip(lost, empty) if exhausted is True]
    drills = [q for q in strip if q["name"] == DRILL and q not in skip]
    if not skip or not any(q in lost for q in drills):
        return strip
    return [
        q
        for q in strip
        if q not in skip
        and (
            q["name"] != POLE
            or not q.get("mining_resource")
            or any(max(abs(a - b) for a, b in zip(xy(q), xy(d))) <= 2 for d in drills)
        )
    ]


def _reserve_iron(obs, wait):
    if wait.get("reason") != "waiting for drill-fed iron-plate production":
        return None
    need = min(23, (wait.get("evidence") or {}).get("need", 0)) - obs["inventory"].get("iron-plate", 0)
    if need <= 0:
        return None
    for e in sorted(obs["entities"], key=lambda q: -(q.get("inventory") or {}).get("iron-plate", 0)):
        assembly = (
            e.get("type") == "assembling-machine"
            and e.get("status_name") in ("full_output", "item_ingredient_shortage")
            and e.get("recipe") in ("inserter", "transport-belt", "electronic-circuit")
        )
        steel = (
            e.get("type") == "furnace" and e.get("recipe") == "steel-plate" and e.get("status_name") == "full_output"
        )
        if not e.get("unit_number") or not (assembly or steel):
            continue
        spare = (e.get("inventory") or {}).get("iron-plate", 0) - 3
        if spare > 0:
            return dict(
                type="take",
                name=e["name"],
                position=e["position"],
                unit_number=e["unit_number"],
                world_id=obs["world_id"],
                inventory="crafter_input",
                item="iron-plate",
                count=min(spare, need),
                mine_repair_source=e["recipe"],
                reason="reserve spare input plates for a destroyed iron drill",
            )
    return None


def _covered_pair(ex, obs, bank, strip):
    """Recover a drill and its local pole only on a fully intact collector route."""
    live = {(e["name"], xy(e)) for e in obs["entities"] if e.get("unit_number")}
    missing = [q for q in strip if (q["name"], xy(q)) not in live]
    if any(q["name"] == BELT or not q.get("mining_resource") for q in missing):
        return None
    for drill in missing:
        if drill["name"] != DRILL or not drill.get("mining_footprint"):
            continue
        (x1, y1), (x2, y2) = drill["mining_footprint"]
        pair = [
            p
            for p in strip
            if p["name"] == POLE
            and x1 <= xy(p)[0] < x2
            and y1 <= xy(p)[1] < y2
            and max(abs(a - b) for a, b in zip(xy(p), xy(drill))) <= 2
        ] + [drill]
        if len(pair) != 2:
            continue
        cells = ex.builder._occupied_by_plan(pair)
        if not cells:
            continue
        area = [
            [min(x for x, y in cells) - 0.5, min(y for x, y in cells) - 0.5],
            [max(x for x, y in cells) + 0.5, max(y for x, y in cells) + 0.5],
        ]
        scope = "mine-repair-" + hashlib.sha256(str([bank["defense_scope_id"], area]).encode()).hexdigest()[:20]
        check = preflight(ex.game, ex.builder, obs, pair)
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        coverage = ex.outposts.perimeter.ensure_coverage(obs, scope, [area])
        if coverage is None:
            return ex.builder.ensure_plan(obs, _plan(pair, []))
        if coverage.get("type"):
            return coverage
    return None


def _verified_district(ex, obs):
    bus = getattr(getattr(ex, "planned_bus", None), "state", None)
    district = getattr(getattr(ex, "smelting", None), "state", None)
    if (
        not obs.get("world_id")
        or not isinstance(bus, dict)
        or not isinstance(district, dict)
        or bus.get("phase") != "verified"
        or not district.get("automatic_feed_baseline")
        or any(
            s.get("world_id") != obs["world_id"] or s.get("catalog_fingerprint") != ex.catalog.fingerprint
            for s in (bus, district)
        )
    ):
        return None
    return district


def _paired_gaps(ex, obs, plan, published, live):
    from .planned_tap import max_span
    from .transport import surface_pipe_proof

    kind = "underground-belt"
    ends = {xy(q): q for q in plan["entities"] if q["name"] == kind}
    if not ends or all((kind, p) in live for p in ends):
        return
    reach = max_span(ex.game)
    if not reach:
        return
    for pair in plan.get("underground_pairs", []):
        if pair not in published.get("underground_pairs", []):
            continue
        start, end = tuple(pair["input"]), tuple(pair["output"])
        d, span = pair["direction"], pair["span"]
        if d not in VECTORS or not 1 <= span <= reach:
            continue
        dx, dy = VECTORS[d]
        x, y = start
        if end != (x + dx * span, y + dy * span):
            continue
        missing = []
        for p, role in ((start, "input"), (end, "output")):
            q = ends.get(p)
            if not q or q.get("belt_to_ground_type") != role or q.get("direction") != d:
                break
            actual = live.get((kind, p))
            if not actual:
                missing.append(q)
            elif actual.get("belt_to_ground_type") != role or actual.get("underground_neighbour"):
                break
        else:
            # Even a temporary connection to a third mouth can divert live ore.
            if not missing or any(
                (kind, (x + i * dx, y + i * dy)) in live for i in range(-reach, span + reach + 1) if i not in (0, span)
            ):
                continue
            if surface_pipe_proof(ex.game, obs, {"underground_pairs": [pair]}).get("ok"):
                yield missing


def repair_feed(ex, obs):
    """Restore transport still owned by the published district."""
    tick = obs.get("tick", 0)
    if tick < getattr(ex, "next_feed_check", 0):
        return None
    district = _verified_district(ex, obs)
    if not district or not district.get("plan", {}).get("ok"):
        return None
    ex.next_feed_check = tick + 180
    entities = district["plan"]["entities"]
    kinds = (BELT, "splitter", "underground-belt")
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number") and e["name"] in kinds}
    missing = []
    for q in entities:
        if q["name"] not in kinds:
            continue
        belt = live.get((q["name"], xy(q)))
        if not belt:
            missing.append(q)
        elif belt.get("direction", 0) != q.get("direction", 0):
            return None
    if not missing:
        return None
    board = ex.planned_bus._board()
    published = board.get("blocks", {}).get("smelting_district", {})
    if (
        board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not published.get("ok")
        or published.get("entities") != entities
    ):
        return None
    # An attack on one route must not veto repairs across the district.
    remaining = {xy(q): q for q in missing if q["name"] == BELT}
    while remaining:
        todo = [next(iter(remaining))]
        gap = []
        while todo:
            x, y = todo.pop()
            q = remaining.pop((x, y), None)
            if q:
                gap.append(q)
                todo.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
        action = _repair_gap(ex, obs, gap)
        if action and action.get("type"):
            ex.next_feed_check = tick + 30
            return action
    for q in missing:
        if q["name"] == "splitter" and not any(k.startswith("splitter_") for k in q):
            action = _repair_gap(ex, obs, [q])
            if action and action.get("type"):
                ex.next_feed_check = tick + 30
                return action
    for gap in _paired_gaps(ex, obs, district["plan"], published, live):
        action = _repair_gap(ex, obs, gap)
        if action and action.get("type"):
            ex.next_feed_check = tick + 30
            return action
    return None


def _repair_gap(ex, obs, missing):
    check = preflight(ex.game, ex.builder, obs, missing)
    if check.get("clear_obstacles"):
        return None
    if check.get("ok"):
        action = ex.builder.ensure_plan(obs, _plan(missing, []))
        if (
            action
            and not action.get("type")
            and all(q["name"] in (BELT, "splitter", "underground-belt") for q in missing)
        ):
            reserve = _reserve_iron(obs, action)
            if reserve:
                return dict(reserve, reason="reserve spare input plates for the broken ore feed")
        return action
    if check.get("entity") == "item-on-ground" and check.get("reason") == "block_protected_entity_obstruction":
        point = xy(check)
        # A loose stack can overlap the build box with its centre outside
        # the tile. The builder rechecks the actual rotated collision box.
        for q in missing:
            dx, dy = (abs(a - b) for a, b in zip(xy(q), point))
            w, h = (1, 0.5) if q["name"] == "splitter" else (0.5, 0.5)
            if q.get("direction", 0) in (4, 12):
                w, h = h, w
            if dx <= w + 0.125 and dy <= h + 0.125:
                pickup = ex.builder._recover_ground_items(obs, q)
                if pickup:
                    return pickup
    return None


def refuel(ex, obs):
    """Bridge a starved iron bank from surplus stock after automatic feed proof."""
    from .carried_surplus import allowance
    from .construction_supply import FUEL_BATCH, FUEL_FETCH

    tick = obs.get("tick", 0)
    district = _verified_district(ex, obs)
    if not district or tick < getattr(ex, "next_iron_fuel", 0):
        return None
    ex.next_iron_fuel = tick + 180
    positions = {
        xy(q)
        for bank in district.get("banks", [])
        if bank.get("resource") == "iron-ore"
        for row in bank.get("producer_rows", {}).values()
        for q in row
        if q["name"] in ("stone-furnace", "steel-furnace")
    }
    cold = [
        e
        for e in obs.get("entities", [])
        if e.get("name") in ("stone-furnace", "steel-furnace")
        and e.get("unit_number")
        and e.get("status_name") == "no_fuel"
        and e.get("recipe") == "iron-plate"
        and e.get("inventory", {}).get("iron-ore")
        and xy(e) in positions
    ]
    if len(cold) < 2:
        return None
    spare = obs.get("inventory", {}).get("coal", 0) - allowance("coal", ex.catalog)
    if spare >= FUEL_BATCH:
        batch = min(2, spare // FUEL_BATCH) * FUEL_BATCH
        # An attack can leave ore in a furnace after removing its inserters.
        # Prefer complete pairs so the first batch also delivers plates.
        arms = {
            xy(e): e.get("direction", 0)
            for e in obs["entities"]
            if e["name"] == "inserter" and e.get("unit_number") and e.get("electric_network_connected")
        }

        def connected(machine):
            x, y = xy(machine)
            return sum(
                arms.get(xy(q)) == q.get("direction", 0)
                for q in district.get("plan", {}).get("entities", ())
                if q["name"] == "inserter"
                and (abs(xy(q)[0] - x), abs(xy(q)[1] - y))
                == ((0.5, 1.5) if q.get("direction", 0) in (0, 8) else (1.5, 0.5))
            )

        target = max(cold, key=connected)
        ex.next_iron_fuel = tick + 60
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            item="coal",
            inventory="fuel",
            count=batch,
            reason="restart ore-loaded iron bank from surplus coal",
        )
    stock = ex.bootstrap._unreserved_stock_observation(obs, "coal")
    # Leave a full fetch in every starter chest for boiler and burner upkeep.
    chests = [e for e in stock["entities"] if e.get("inventory", {}).get("coal", 0) >= 2 * FUEL_FETCH]
    action = ex.bootstrap.chest_fuel(dict(stock, entities=chests), "coal", FUEL_FETCH)
    if not action:
        # Starter chests eventually empty. The registered mining belts are
        # visible only in the original observation. Leave a full fetch there
        # in addition to the boiler reserve carried by the actor.
        boilers = [e for e in obs["entities"] if e.get("name") == "boiler"]
        if (
            boilers
            and all(e.get("status_name") != "no_fuel" for e in boilers)
            and ex.bootstrap.trunk_coal(obs) >= 2 * FUEL_FETCH
        ):
            action = ex.bootstrap.trunk_fuel(obs, "coal", FUEL_FETCH)
        # A dry starter boiler can outlive its lane. Only borrow verified
        # bus overflow while another fueled boiler is actually running.
        if not action and any(
            e.get("status_name") == "working" and (e.get("inventory") or {}).get("coal") for e in boilers
        ):
            action = _district_coal(ex, obs)
    if action:
        ex.next_iron_fuel = tick + 60
    return action


def _district_coal(ex, obs):
    from .steam_restore import _bus_coal, _half_lane_coal

    if getattr(getattr(ex, "game", None), "backend", None) != "assisted":
        return None
    board = ex.planned_bus._board() or {}
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    take = _bus_coal(ex, obs, board) or _half_lane_coal(ex, obs, board)
    if take:
        return dict(take, reason="restart ore-loaded iron furnaces from verified coal overflow")
    return None


def emergency_coal(ex, obs, capability):
    """Recover a destroyed coal supply while research is running on the last boilers."""
    if capability != "research" or obs.get("tick", 0) < getattr(ex, "next_coal_repair", 0):
        return None
    if sum(e.get("name") == "boiler" and e.get("status_name") == "no_fuel" for e in obs.get("entities", ())) < 2:
        return None
    return restore(ex, obs, coal_only=True)


def _coal_guard(perimeter, obs, bank, area, scope):
    """Use the original commissioned guards when the entire strip lies inside their footprint."""
    original = bank["defense_scope_id"]
    prior = getattr(perimeter, "state", {}).get("coverage_scopes", {}).get(original)
    (x1, y1), (x2, y2) = area
    if (
        prior
        and prior.get("commissioned")
        and any(a <= x1 and b <= y1 and c >= x2 and d >= y2 for (a, b), (c, d) in prior["areas"])
    ):
        if perimeter.ammunition_source_coverage(obs, original):
            return None
        required = set(prior["covering_posts"]) | set(prior["new_posts"])
        if required:
            return perimeter.step(obs, required_posts=required)
    return perimeter.ensure_coverage(obs, scope, [area])


def post_launch_coal(ex, obs, capability):
    """Recover the boiler feed before ammo waits can stall resupply."""
    if capability in ("orbital_resupply", "production_science", "utility_science", "industrial_research") and (
        obs.get("launch") or {}
    ).get("rockets_launched"):
        return restore(ex, obs, coal_only=True)
    return None


def restore_collector(ex, obs, capability):
    """Repair broken collectors before the next expansion or boiler starvation."""
    if (
        capability in ("nest_sweep", "defense_perimeter")
        or (obs.get("launch") or {}).get("rockets_launched")
        or obs.get("tick", 0) < getattr(ex, "next_collector_check", 0)
    ):
        return None
    state = getattr(getattr(ex, "outposts", None), "state", None)
    if not isinstance(state, dict) or not obs.get("world_id") or state.get("world_id") != obs["world_id"]:
        return None
    ex.next_collector_check = obs["tick"] + 300
    parts = (BELT, POLE, DRILL)
    live = {(e["name"], xy(e)) for e in obs.get("entities", ()) if e.get("name") in parts and e.get("unit_number")}
    for bank in state.get("banks", ()):
        if not bank.get("ready") or bank.get("material_supply_id") or bank.get("pending_extension"):
            continue
        plan = bank.get("plan") or {}
        resource = plan.get("resource")
        if resource not in ("coal", "iron-ore", "copper-ore"):
            continue
        if not any(q["name"] in parts and (q["name"], xy(q)) not in live for q in plan.get("entities", ())):
            continue
        action = restore(ex, obs, coal_only=resource == "coal", target=bank)
        if action:
            ex.next_collector_check = obs["tick"] + 60
            return action
    return None


def restore(ex, obs, *, coal_only=False, target=None):
    outposts = getattr(ex, "outposts", None)
    state = getattr(outposts, "state", None)
    timer = "next_coal_repair" if coal_only else "next_iron_repair"
    if target is not None:
        timer = "next_collector_" + str(target.get("defense_scope_id"))
    if not isinstance(state, dict) or not obs.get("world_id") or obs.get("tick", 0) < getattr(ex, timer, 0):
        return None
    setattr(ex, timer, obs["tick"] + 180)
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    board = ex.production_rows._board(obs)
    if not board:
        return None
    for bank in state.get("banks", []):
        if target is not None and bank is not target:
            continue
        if (bank.get("plan", {}).get("resource") == "coal") != coal_only:
            continue
        for side, strip in candidates(bank, board, obs, ex.catalog):
            try:
                active = effective_mining_plan(ex.game, obs, bank["plan"], catalog_fingerprint=ex.catalog.fingerprint)
            except (OSError, ValueError, KeyError, TypeError):
                return None
            if any(q not in active["entities"] for q in strip):
                continue
            check = preflight(ex.game, ex.builder, obs, strip)
            reduced = _productive_strip(ex, obs, strip, check)
            if reduced is not strip:
                strip = reduced
                check = preflight(ex.game, ex.builder, obs, strip)
            spill = (
                check.get("entity") == "item-on-ground" and check.get("reason") == "block_protected_entity_obstruction"
            )
            if (not check.get("ok") and not spill) or check.get("clear_obstacles"):
                continue
            if spill and not preflight(ex.game, ex.builder, obs, [q for q in strip if q["name"] == DRILL]).get("ok"):
                continue
            cells = ex.builder._occupied_by_plan([e for e in strip if e.get("mining_resource")])
            if not cells:
                continue
            area = [
                [min(x for x, y in cells) - 0.5, min(y for x, y in cells) - 0.5],
                [max(x for x, y in cells) + 0.5, max(y for x, y in cells) + 0.5],
            ]
            scope = (
                "mine-repair-" + hashlib.sha256(str([bank["defense_scope_id"], side, area]).encode()).hexdigest()[:20]
            )
            coverage = (
                _coal_guard(outposts.perimeter, obs, bank, area, scope)
                if coal_only
                else outposts.perimeter.ensure_coverage(obs, scope, [area])
            )
            if coverage is not None:
                if spill or coverage.get("reason") != "no_clear_accessible_complete_defense_coverage":
                    if coverage.get("type"):
                        setattr(ex, timer, obs["tick"] + 60)
                    return coverage if coverage.get("type") else None
                action = _covered_pair(ex, obs, bank, strip)
                if not action:
                    setattr(ex, timer, obs["tick"] + 1800)
                    continue
            elif spill:
                point = xy(check)
                for q in strip:
                    if any(
                        max(abs(a - b) for a, b in zip(point, cell)) <= 0.625
                        for cell in ex.builder._occupied_by_plan([q])
                    ):
                        pickup = ex.builder._recover_ground_items(obs, q)
                        if pickup:
                            setattr(ex, timer, obs["tick"] + 60)
                            return pickup
                return None
            else:
                if coal_only and bank["plan"].get("underground_pairs"):
                    from .transport import underground_proof

                    plan = bank["plan"]
                    if not underground_proof(obs, plan):
                        live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
                        for gap in _paired_gaps(ex, obs, plan, plan, live):
                            if all(q in active["entities"] for q in gap):
                                action = _repair_gap(ex, obs, gap)
                                if action and action.get("type"):
                                    return action
                        continue
                # The emergency reserve funds one drill. A second drill in the
                # same craft request would leave those plates free for other jobs.
                live = {(e["name"], xy(e)) for e in obs["entities"] if e.get("unit_number")}
                missing = [q for q in strip if (q["name"], xy(q)) not in live]
                if missing and all(q["name"] == DRILL for q in missing):
                    strip = missing[:1]
                action = ex.builder.ensure_plan(obs, _plan(strip, []))
            if not action.get("type"):
                reserve = _reserve_iron(obs, action)
                if reserve:
                    setattr(ex, timer, obs["tick"])
                    return reserve
            if action.get("type"):
                # A productive bank must not inherit another bank's defense backoff.
                setattr(ex, timer, obs["tick"] + 60)
                return action
            return None
    return None
