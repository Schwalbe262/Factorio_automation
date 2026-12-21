"""A second chemical science row across the installed sulfur and mixed belts."""

from itertools import combinations
import json

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .planning import preflight
from .transport import xy, underground_proof

PACK = "chemical-science-pack"
MACHINE = "assembling-machine-2"
OWNER = "chemical_science_production"
NAME = "chemical_science_parallel"
TAIL = "chemical_science_tail"


def _slot(x, y, c):
    return [
        entity(MACHINE, x + c, y - 1, recipe=PACK),
        entity("inserter", x + c, y + 1, 8),
        entity("long-handed-inserter", x + c - 1, y + 1, 8),
        entity("inserter", x + c + 2, y - 1, 12),
        entity("small-electric-pole", x + c - 2, y),
        entity("small-electric-pole", x + c + 2, y),
        entity("transport-belt", x + c + 3, y - 1, 0),
        entity("transport-belt", x + c + 3, y - 2, 0),
    ]


def _return(x, y, right):
    # Two short underground pairs cross the existing engine and circuit belts.
    rows = [entity("transport-belt", x + i, y - 3, 12) for i in range(-3, right + 4)]
    pairs = []
    for first, last in ((-1, 2), (4, 6)):
        pairs.append(dict(input=[x - 4, y + first], output=[x - 4, y + last], direction=8))
        for j, role in ((first, "input"), (last, "output")):
            rows.append(dict(entity("underground-belt", x - 4, y + j, 8), belt_to_ground_type=role))
    rows.extend(entity("transport-belt", x - 4, y + j, 8) for j in (-3, -2, 3, 7, 8))
    return rows, pairs


def _interfaces(x, y, centres):
    return [entity("transport-belt", x - 4, y + 9, 12)] + [
        e
        for c in centres
        for e in (entity("transport-belt", x + c, y + 2, 12), entity("transport-belt", x + c - 1, y + 3, 4))
    ]


def _connected(obs, blue, board, interfaces, owner=OWNER):
    planned = {_key(e): e for e in board["blocks"].get(owner, {}).get("entities", [])}
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number") and e["name"] == "transport-belt"}
    for spec in interfaces:
        k = _key(spec)
        e = live.get(k)
        if (
            not e
            or blue["bindings"].get(k) != e["unit_number"]
            or e.get("direction") != spec["direction"]
            or planned.get(k, {}).get("direction") != spec["direction"]
        ):
            return False
    return True


def _patterns():
    base = [3, 9, 15, 21]
    patterns = [c for c in combinations(range(3, 23), 4) if all(5 <= b - a <= 9 for a, b in zip(c, c[1:]))]
    return sorted(patterns, key=lambda c: sum(abs(v - w) for v, w in zip(c, base)))


def tail_layout(x, y):
    interfaces = [entity("transport-belt", x + i, y + j, d) for i, j, d in ((21, 3, 4), (23, 2, 12), (21, 9, 12))]
    rows = [
        entity(MACHINE, x + 24, y + 6, recipe=PACK),
        entity("inserter", x + 24, y + 4, 0),
        entity("long-handed-inserter", x + 23, y + 4, 0),
        entity("inserter", x + 24, y + 8, 0),
        entity("small-electric-pole", x + 26, y + 5),
    ]
    rows.extend(entity("transport-belt", x + i, y + j, d) for i in range(22, 25) for j, d in ((3, 4), (9, 12)))
    rows.append(entity("small-electric-pole", x + 22, y + 4))
    return _plan(rows, [], interfaces=interfaces, layout_policy=TAIL)


def prepare(game, builder, obs, blue, board, *, tail=False):
    core = blue["core"]
    if core.get("layout_policy") != "blue-science-three-item-headers-v1" or len(core["machines"]) != 4:
        return None
    x, y = xy(dict(position=core["anchor"]))
    areas = [b["reserved_area"] for k, b in board["blocks"].items() if k != OWNER and b.get("reserved_area")]
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    occupied = builder._occupied_by_plan([e for b in board["blocks"].values() for e in b.get("entities", [])])
    if tail:
        plan = tail_layout(x, y)
        fresh = plan["entities"]
        previous = board["blocks"].get(TAIL)
        if previous:
            if previous["entities"] != fresh[:-1] or previous.get("clearance_world_id") != obs["world_id"]:
                return None
            fresh = fresh[-1:]
        cells = builder._occupied_by_plan(fresh)
        if not _connected(obs, blue, board, plan["interfaces"]):
            return None
        if any(l <= px < r and t <= py < b for (l, t), (r, b) in areas for px, py in cells):
            return None
        if occupied.intersection(cells) or any(xy(e) in cells for e in obs["entities"]):
            return None
        check = preflight(game, builder, obs, fresh)
        if check.get("ok"):
            return dict(plan, clear_obstacles=check["clear_obstacles"], clearance_world_id=obs["world_id"])
        return None
    blocked = set()
    for centres in _patterns():
        if blocked.intersection(centres):
            continue
        path, pairs = _return(x, y, centres[-1])
        interfaces = _interfaces(x, y, centres)
        if not _connected(obs, blue, board, interfaces):
            continue
        slots = {c: _slot(x, y, c) for c in centres}
        rows = path + [e for group in slots.values() for e in group]
        cells = builder._occupied_by_plan(rows)
        if any(l <= px < r and t <= py < b for (l, t), (r, b) in areas for px, py in cells):
            continue
        if occupied.intersection(cells) or any(xy(e) in cells for e in obs["entities"]):
            continue
        check = preflight(game, builder, obs, rows)
        if check.get("ok"):
            return _plan(
                rows,
                [],
                underground_pairs=pairs,
                clear_obstacles=check["clear_obstacles"],
                clearance_world_id=obs["world_id"],
                interfaces=interfaces,
                layout_policy=NAME,
            )
        pos = check.get("position")
        rejected = {c for c, group in slots.items() if any(e["position"] == pos for e in group)}
        if not rejected:
            return None
        blocked.update(rejected)
    return None


def grow(ex, obs, *, tail=False):
    name = TAIL if tail else NAME
    cooldown = "next_science_tail" if tail else "next_parallel_science"
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        blue.get("phase") != "verified"
        or not obs.get("research")
        or not getattr(ex, "site", None)
        or not obs.get("enabled_recipes", {}).get(MACHINE)
        or obs["tick"] < getattr(ex, cooldown, 0)
    ):
        return None
    if (
        blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not any(p["name"] == PACK for p in ex.catalog.technologies.get(obs["research"], {}).get("ingredients", []))
    ):
        return None
    setattr(ex, cooldown, obs["tick"] + (180 if tail else 540))
    board = ex.production_rows._board(obs)
    if not board:
        return None
    plan = board["blocks"].get(name)
    root = ex.production_rows.root
    if tail and plan and plan["entities"] == tail_layout(**blue["core"]["anchor"])["entities"][:-1]:
        plan = None
    if not plan:
        locate = ex.site.science_tail if tail else ex.site.parallel_science
        plan = locate(ex.builder, obs, blue, board)
        if not plan:
            setattr(ex, cooldown, obs["tick"] + 18000)
            return None
        board["blocks"][name] = plan
        _atomic_json(root / "pcb-board.json", board)
    if plan.get("layout_policy") != name or not _connected(obs, blue, board, plan["interfaces"]):
        return None
    path = root / ("parallel-science-tail.json" if tail else "parallel-science.json")
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state["world_id"] != obs["world_id"] or state["catalog_fingerprint"] != ex.catalog.fingerprint:
        return None
    return commission(ex, obs, plan, path, state, PACK, 1 if tail else 4, cooldown)


def commission(ex, obs, plan, path, state, recipe, count, cooldown, *, on_verified=None):
    """Bind the added machines separately from the original block and require actual production."""
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    bound = {_key(q): live[_key(q)]["unit_number"] for q in plan["entities"] if _key(q) in live}
    if any(bound.get(k) != v for k, v in state["bindings"].items()):
        return None
    if bound != state["bindings"]:
        state["bindings"] = bound
        _atomic_json(path, state)
    result = ex.builder.ensure_plan(obs, plan)
    if result.get("type"):
        return result
    if result.get("status") == "succeeded" and underground_proof(obs, plan):
        machines = [live[_key(q)] for q in plan["entities"] if q["name"] == MACHINE]
        if len(machines) == count and all(
            e.get("recipe") == recipe and e.get("electric_network_connected") and e.get("products_finished", 0) > 0
            for e in machines
        ):
            if not state.get("verified_tick"):
                state["verified_tick"] = obs["tick"]
                _atomic_json(path, state)
            if on_verified:
                return on_verified()
            setattr(ex, cooldown, obs["tick"] + 3600)
    return None


def producing_units(ex, obs):
    return _units(ex, obs, "parallel-science.json") | _units(ex, obs, "parallel-science-tail.json")


def _units(ex, obs, file):
    root = getattr(ex.production_rows, "root", None)
    if not root or not (path := root / file).exists():
        return set()
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return set()
    return {
        e["unit_number"]
        for e in obs["entities"]
        if e.get("recipe") == PACK
        and e["name"] == MACHINE
        and e.get("unit_number")
        and e.get("products_finished", 0) > 0
        and e.get("electric_network_connected")
        and state["bindings"].get(_key(e)) == e["unit_number"]
    }


def grow_engines(ex, obs):
    """Fill free slots, then price a buffered upgrade for a saturated engine row."""
    from .planned_products import ENGINE_ROW

    rows = getattr(ex, "production_rows", None)
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if not rows or blue.get("phase") != "verified":
        return None
    item = ENGINE_ROW["item"]
    state = rows.state(item)
    if not state or state.get("key") != item or state.get("item") != item or state.get("sibling"):
        return None
    if any(
        s.get("world_id") != obs["world_id"] or s.get("catalog_fingerprint") != ex.catalog.fingerprint
        for s in (state, blue)
    ):
        return None
    base = ENGINE_ROW["rate_per_minute"]
    if state.get("refit"):
        target = state["refit"]["rate"]
    elif state["phase"] == "verified":
        if not obs.get("research"):
            return None
        main = state["line"]["main"]
        slots = main["growth"]["remaining_slots"]
        ceiling = min(4 * base, main["rated_per_minute"] * (main["count"] + slots) / main["count"])
        full = state["requested_rate"] >= ceiling
        if full and (
            slots
            or ceiling >= 4 * base
            or main.get("machine") != "assembling-machine-1"
            or not obs.get("enabled_recipes", {}).get(MACHINE)
            or obs["tick"] < getattr(ex, "next_stock_engine_upgrade", 0)
        ):
            return None
        parallel = producing_units(ex, obs)
        units = set(blue.get("commissioning_proof", {}).get("science_units", [])) | parallel
        active = {
            e["unit_number"]: e["name"]
            for e in obs["entities"]
            if e.get("recipe") == PACK
            and e.get("unit_number") in units
            and e.get("electric_network_connected")
            and e.get("status_name") != "full_output"
        }
        if not active:
            return None
        recipe = ex.catalog.recipes[PACK]
        engines = next(i["amount"] for i in recipe["ingredients"] if i["name"] == item)
        speed = sum(ex.catalog.entities[name]["crafting_speed"] for name in active.values())
        # Allow a quarter of the science draw for other consumers and delivery gaps.
        draw = speed * 60 * engines / recipe["energy"]
        demand = 1.25 * draw
        short = any(
            e.get("unit_number") in active
            and e.get("status_name") == "item_ingredient_shortage"
            and e["inventory"].get(item, 0) < engines
            and e["inventory"].get("advanced-circuit", 0) >= 3
            and e["inventory"].get("sulfur")
            for e in obs["entities"]
        )
        target = min(ceiling, max(2 * base if short or parallel.intersection(active) else base, demand))
        if full:
            from .row_refit import stock_engine_upgrade

            ex.next_stock_engine_upgrade = obs["tick"] + 600
            change = stock_engine_upgrade(rows, obs, state, draw)
            if not change:
                return None
            state["refit"] = change
            rows.save(item, state)
            target = change["rate"]
        elif target <= state["requested_rate"]:
            return None
    elif state["phase"] == "build" and state.get("extended") and base < state["requested_rate"] <= 4 * base:
        target = state["requested_rate"]
    else:
        return None
    result = rows.step(obs, dict(ENGINE_ROW, rate_per_minute=target))
    return result if result.get("type") else None


def expand(ex, obs, *, feed_pipe):
    """Reserve every third opportunity for feed work and ordinary research."""
    from .gas_link_build import build
    from .parallel_circuits import grow as grow_circuits
    from .parallel_labs import grow as grow_labs
    from .parallel_engines import grow as grow_belt_engine
    from .ore_bypass import step as bypass
    from .planned_tap import restore_science_iron

    turn = getattr(ex, "science_build_turn", 0)
    # A machine can need two plate batches plus copper. Interleaving iron
    # deliveries after each withdrawal can prevent the recipe ever starting.
    # Replan each step from the new observation and then yield the feed turn.
    remaining = getattr(ex, "circuit_collection_steps", 0)
    if remaining:
        ex.circuit_collection_steps = remaining - 1
        action = grow_circuits(ex, obs)
        if not action or action.get("type") not in ("take", "take_many"):
            ex.circuit_collection_steps = 0
        if action:
            return action
    ex.science_build_turn = (turn + 1) % 3
    if turn == 2:
        return None
    if turn == 0:
        repair = bypass(ex, obs)
        if repair:
            return repair
        red = getattr(getattr(ex, "advanced_circuits", None), "state", None) or {}
        if (
            red.get("phase") == "verified"
            and red.get("world_id") == obs["world_id"]
            and red.get("catalog_fingerprint") == ex.catalog.fingerprint
        ):
            action = restore_science_iron(ex.production_rows.root, ex.builder, obs, ex.catalog.fingerprint)
            if action:
                return action
        return (
            grow_belt_engine(ex, obs)
            or grow_belt_engine(ex, obs, outlet=True)
            or grow_labs(ex, obs)
            or grow_engines(ex, obs)
            or grow(ex, obs)
            # A research-only world has no other job to commission the end slot
            # when the full second row cannot clear neighbouring reservations.
            or grow(ex, obs, tail=True)
            or build(ex, obs, feed_pipe=feed_pipe)
        )
    action = build(ex, obs, feed_pipe=feed_pipe)
    if action:
        return action
    action = grow_circuits(ex, obs)
    if action and action.get("type") in ("take", "take_many"):
        ex.circuit_collection_steps = 4
    return action or grow(ex, obs)
