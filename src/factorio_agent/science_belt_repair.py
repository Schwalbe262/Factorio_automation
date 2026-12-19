"""Rebuild a broken red science ingredient belt between two live, mixed tiles."""

from .core.deterministic_builder import _plan
from .planned_tap import released_tiles
from .planning import preflight
from .transport import VECTORS, xy

BELT = "transport-belt"
MIX = {"copper-plate", "iron-gear-wheel"}


def _missing(specs, live):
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
            and set(live[t].get("belt_inventory") or {}) <= MIX
            for t in ends
        ):
            continue
        if not any(set(live[t].get("belt_inventory") or {}) == MIX for t in ends):
            continue
        return missing, [dict(position=live[t]["position"], unit_number=live[t]["unit_number"]) for t in ends]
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
    specs = state.get("science", {}).get("entities", [])
    gap = _missing(specs, live)
    if not gap:
        return None
    missing, ends = gap
    blocks = (ex.production_rows._board(obs) or {}).get("blocks", {})
    if blocks.get("automation_science") != state["science"]:
        return None
    built = build_plan(state)["entities"]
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
