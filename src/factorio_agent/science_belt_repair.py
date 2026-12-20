"""Repair gaps between live science and chemical feed belts."""

from .core.deterministic_builder import _plan
from .planned_tap import released_tiles
from .planning import preflight
from .transport import VECTORS, xy

BELT = "transport-belt"
MIX = {"copper-plate", "iron-gear-wheel"}


def _missing(specs, live, cargo=MIX):
    belts = {xy(q): q for q in specs if q["name"] == BELT}
    for p, q in belts.items():
        if p in live or q.get("direction") not in VECTORS:
            continue
        direction = q["direction"]
        dx, dy = VECTORS[direction]
        missing = []
        x, y = p
        while (x, y) not in live and belts.get((x, y), {}).get("direction") == direction:
            missing.append(belts[x, y])
            x, y = x + dx, y + dy
        ends = [(p[0] - dx, p[1] - dy), (x, y)]
        if not all(
            belts.get(t, {}).get("direction") == direction
            and live.get(t, {}).get("name") == BELT
            and live[t].get("direction") == direction
            and set(live[t].get("belt_inventory") or {}) <= cargo
            for t in ends
        ):
            continue
        if not any(set(live[t].get("belt_inventory") or {}) == cargo for t in ends):
            continue
        return missing, [dict(position=live[t]["position"], unit_number=live[t]["unit_number"]) for t in ends]
    return None


def _coal_gap(state, live):
    """Walk upstream from the plant port so the closest stranded coal flows first."""
    from collections import defaultdict, deque

    from .advanced_circuits import _key

    plan = state["plan"]
    belts = {xy(q): q for q in plan["entities"] if q["name"] == BELT and q.get("direction") in VECTORS}
    upstream = defaultdict(list)
    for (x, y), q in belts.items():
        dx, dy = VECTORS[q["direction"]]
        upstream[x + dx, y + dy].append((x, y))
    queue = deque(
        (xy(p), None, []) for p in plan.get("ports", []) if p.get("item") == "coal" and p.get("direction") == "input"
    )
    seen = set()
    bindings = state["bindings"]
    while queue:
        p, outlet, missing = queue.popleft()
        if p in seen or p not in belts:
            continue
        seen.add(p)
        q = belts[p]
        e = live.get(p)
        if e:
            cargo = e.get("belt_inventory") or {}
            if e["name"] != BELT or e.get("direction") != q["direction"] or set(cargo) - {"coal"}:
                continue
            if missing and cargo.get("coal") and bindings.get(_key(q)) == e["unit_number"]:
                return missing, [
                    dict(position=t["position"], unit_number=t["unit_number"], direction=t["direction"])
                    for t in (e, outlet)
                ]
            outlet, missing = e, []
        elif outlet and bindings.get(_key(q)):
            missing = [q, *missing]
        else:
            outlet, missing = None, []
        queue.extend((t, outlet, missing) for t in upstream[p])
    return None


def plastic_coal(ex, obs, blocks, state, plant):
    """Restore a commissioned coal feed one paid belt at a time."""
    if ex.game.backend != "assisted" or not plant.get("electric_network_connected"):
        return None
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    gap = _coal_gap(state, live)
    if not gap:
        return None
    missing, ends = gap
    cells = {xy(q) for q in missing}
    if cells.intersection(released_tiles(ex.production_rows.root, obs["world_id"], include_pending=True)):
        return None
    if any(
        cells.intersection(ex.builder._occupied_by_plan(b.get("entities", [])))
        for k, b in blocks.items()
        if k != "chemical_plastic-bar"
    ):
        return None
    q = missing[-1]
    check = preflight(ex.game, ex.builder, obs, [q])
    if check.get("clear_obstacles") or not (
        check.get("ok")
        or (check.get("reason") == "block_protected_entity_obstruction" and check.get("entity") == "item-on-ground")
    ):
        return None
    if not obs["inventory"].get(BELT):
        action = ex.bootstrap.ensure_item(obs, BELT, min(10, len(missing)))
        return action if action.get("type") else None
    return dict(
        type="build",
        name=BELT,
        item=BELT,
        position=q["position"],
        direction=q["direction"],
        world_id=obs["world_id"],
        plastic_coal_gap=ends,
        reason="restore coal delivery to the plastic plant",
    )


def _paired_exit(spec, belts, live, pairs, item):
    """Follow a saved plate crossing only to its original standing output."""
    start = xy(spec)
    direction = spec["direction"]
    if spec.get("belt_to_ground_type") != "input":
        return None
    dx, dy = VECTORS[direction]
    for pair in pairs:
        if tuple(pair["input"]) != start or pair["direction"] != direction:
            continue
        end = tuple(pair["output"])
        span = pair["span"]
        outlet = live.get(end, {})
        if (
            not 2 <= span <= outlet.get("max_underground_distance", 0)
            or end != (start[0] + dx * span, start[1] + dy * span)
            or belts.get(end, {}).get("name") != "underground-belt"
            or belts.get(end, {}).get("belt_to_ground_type") != "output"
            or outlet.get("name") != "underground-belt"
            or outlet.get("belt_to_ground_type") != "output"
            or outlet.get("direction") != direction
            or set(outlet.get("belt_inventory") or {}) - {item}
        ):
            return None
        if start in live:
            entry = live[start]
            if entry.get("belt_to_ground_type") != "input" or set(entry.get("belt_inventory") or {}) - {item}:
                return None
            if not entry.get("underground_pair_verified") or (entry.get("underground_neighbour") or {}).get(
                "unit_number"
            ) != outlet.get("unit_number"):
                return None
        elif outlet.get("underground_neighbour") or outlet.get("underground_pair_verified"):
            return None
        if any(
            live.get((start[0] + dx * i, start[1] + dy * i), {}).get("name") == "underground-belt"
            for i in range(1, span)
        ):
            return None
        return end
    return None


def _direct_row(state, built, live, published=()):
    """Recover the active direct-feed stage and its two published plate approaches."""
    core = state["science"]
    if core.get("form") != "direct":
        return []
    red = "automation-science-pack"
    if not any(
        q.get("recipe") == red
        and (e := live.get(xy(q)))
        and e["name"] == q["name"]
        and e.get("recipe") == red
        and e.get("products_finished", 0) > 0
        for q in core["entities"]
    ):
        return []
    row = [
        q
        for q in built
        if q in core["entities"] and q["name"] in (BELT, "assembling-machine-1", "inserter", "small-electric-pole")
    ]
    belts = {xy(q): q for q in built if q["name"] in (BELT, "underground-belt")}
    for c in state.get("connections", []):
        if c.get("owner") != "automation_science" or c.get("item") not in ("iron-plate", "copper-plate"):
            continue
        if not any(
            p.get("direction") == "input" and p.get("item") == c["item"] and p["position"] == c["destination"]
            for p in core["ports"]
        ):
            continue
        pos = xy(dict(position=c["source"]))
        source = live.get(pos)
        if not source or source["name"] != BELT or set(source.get("belt_inventory") or {}) != {c["item"]}:
            continue
        approach = []
        while pos in belts and len(approach) < len(belts):
            spec = belts[pos]
            if spec in approach or spec.get("direction") not in VECTORS:
                break
            if spec["position"] == c["destination"]:
                row.extend(reversed(approach[1:]))
                break
            if pos in live and (live[pos]["name"] != spec["name"] or live[pos].get("direction") != spec["direction"]):
                break
            approach.append(spec)
            if spec["name"] == "underground-belt":
                if c not in published:
                    break
                end = _paired_exit(spec, belts, live, state.get("plan", {}).get("underground_pairs", []), c["item"])
                if not end:
                    break
                spec = belts[end]
                if spec["direction"] != approach[-1]["direction"]:
                    break
                pos = end
            dx, dy = VECTORS[spec["direction"]]
            pos = pos[0] + dx, pos[1] + dy
    return [
        q
        for q in row
        if xy(q) not in live or (q.get("recipe") and live[xy(q)]["name"] == q["name"] and not live[xy(q)].get("recipe"))
    ]


def _restore_direct(ex, obs, live, built, blocks, published=()):
    s = ex.science
    missing = _direct_row(s.state, built, live, published)
    if not missing:
        return None
    occupied = set(released_tiles(s.path.parent, obs["world_id"], include_pending=True))
    for k, b in blocks.items():
        if k != "automation_science":
            occupied.update(s.builder._occupied_by_plan(b.get("entities", [])))
    safe = [q for q in missing if not s.builder._occupied_by_plan([q]).intersection(occupied)]
    if not safe:
        return None
    result = s.builder.ensure_plan(obs, _plan(safe, []))
    if result.get("type"):
        s.next_mix_repair = obs["tick"]
        return result


def _lab_repair(ex, obs, live):
    """Recover only the commissioned stage before blue binds the original lab identities."""
    from .science_growth import build_plan, built_labs

    science = ex.science
    state = science.state
    green = getattr(getattr(ex, "green", None), "state", None) or {}
    if (
        not green.get("commissioned_lab_units")
        or green.get("world_id") != obs["world_id"]
        or green.get("catalog_fingerprint") != ex.catalog.fingerprint
        or getattr(getattr(ex, "blue", None), "state", None)
    ):
        return None
    join = green["lab_join"]
    anchor = live.get(xy(join), {})
    if any(anchor.get(k) != join[k] for k in ("name", "unit_number", "direction")):
        return None
    labs = built_labs(state)
    units = green["commissioned_lab_units"]
    if len(labs) != len(units) or not any(
        live.get(xy(q), {}).get("name") == "lab" and live[xy(q)]["unit_number"] == unit for q, unit in zip(labs, units)
    ):
        return None
    missing = [q for q in state["labs"]["entities"] if xy(q) not in live and q["name"] in ("lab", "inserter", BELT)]
    if not missing:
        return None
    blocks = (ex.production_rows._board(obs) or {}).get("blocks", {})
    if blocks.get("laboratories") != state["labs"]:
        return None
    built = build_plan(state)["entities"]
    missing = [q for q in missing if q in built]
    if not missing:
        return None
    cells = science.builder._occupied_by_plan(missing)
    if cells.intersection(released_tiles(science.path.parent, obs["world_id"], include_pending=True)) or any(
        cells.intersection(science.builder._occupied_by_plan(b.get("entities", [])))
        for name, b in blocks.items()
        if name != "laboratories"
    ):
        return None
    check = preflight(science.game, science.builder, obs, missing)
    if check.get("clear_obstacles"):
        return None
    if check.get("ok"):
        result = science.builder.ensure_plan(obs, _plan(missing, []))
        return result if result.get("type") else None
    if check.get("reason") == "block_protected_entity_obstruction" and check.get("entity") == "item-on-ground":
        if check.get("position"):
            x, y = xy(check)
            missing.sort(key=lambda q: (xy(q)[0] - x) ** 2 + (xy(q)[1] - y) ** 2)
        for q in missing:
            pickup = science.builder._recover_ground_items(obs, q)
            if pickup and pickup.get("item") in ("automation-science-pack", "logistic-science-pack"):
                return pickup
    return None


def repair(ex, obs):
    from .science import AutomaticScience
    from .science_growth import build_plan

    s = getattr(ex, "science", None)
    if not isinstance(s, AutomaticScience) or s.game.backend != "assisted" or not s.state:
        return None
    state = s.state
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    if obs["tick"] < getattr(s, "next_mix_repair", 0):
        return None
    s.next_mix_repair = obs["tick"] + 600
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    lab = _lab_repair(ex, obs, live)
    if lab:
        s.next_mix_repair = obs["tick"]
        return lab
    specs = state.get("science", {}).get("entities", [])
    gap = _missing(specs, live)
    if not gap and state.get("science", {}).get("form") != "direct":
        return None
    board = ex.production_rows._board(obs) or {}
    blocks = board.get("blocks", {})
    if blocks.get("automation_science") != state["science"]:
        return None
    built = build_plan(state)["entities"]
    if not gap:
        return _restore_direct(ex, obs, live, built, blocks, board.get("connections", []))
    missing, ends = gap
    if any(q not in built for q in missing):
        return None
    cells = {xy(q) for q in missing}
    if cells.intersection(released_tiles(s.path.parent, obs["world_id"], include_pending=True)):
        return None
    if any(
        cells.intersection(s.builder._occupied_by_plan(b.get("entities", [])))
        for k, b in blocks.items()
        if k != "automation_science"
    ):
        return None
    q = missing[-1]
    check = preflight(s.game, s.builder, obs, [q])
    if check.get("clear_obstacles"):
        return None
    if check.get("ok"):
        result = s.builder.ensure_plan(obs, _plan([q], []))
    elif check.get("reason") == "block_protected_entity_obstruction" and check.get("entity") == "item-on-ground":
        if not obs["inventory"].get(BELT):
            result = s.builder.bootstrap.ensure_item(obs, BELT, len(missing))
        else:
            result = dict(
                type="build",
                name=BELT,
                item=BELT,
                position=q["position"],
                direction=q["direction"],
                world_id=obs["world_id"],
                science_mix=ends,
                reason="recover loose ingredients and repair the commissioned red science belt",
            )
    else:
        return None
    if result.get("type"):
        s.next_mix_repair = obs["tick"]
        return result
    return None
