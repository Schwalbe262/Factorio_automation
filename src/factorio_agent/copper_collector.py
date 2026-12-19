"""Recover a single broken internal mining belt on a commissioned copper bank."""

from .core.deterministic_builder import _plan
from .petroleum import _payload
from .planned_tap import released_tiles
from .planning import preflight
from .transport import VECTORS, xy

ORE = "copper-ore"
BELT = "transport-belt"
OWNER = ORE + "_mining"


def _gap(plan, live, published):
    specs = {
        xy(q): q
        for q in plan["entities"]
        if q["name"] == BELT and q.get("mining_resource") == ORE and q.get("mining_footprint")
    }
    for (x, y), q in specs.items():
        if (x, y) in live or q not in published or q["direction"] not in VECTORS:
            continue
        dx, dy = VECTORS[q["direction"]]
        before, after = (x - dx, y - dy), (x + dx, y + dy)
        if not all(
            p in specs
            and specs[p] in published
            and specs[p]["direction"] == q["direction"]
            and live.get(p, {}).get("name") == BELT
            and live[p].get("direction") == q["direction"]
            for p in (before, after)
        ):
            continue
        stock = live[before].get("belt_inventory") or {}
        if set(stock) == {ORE} and stock[ORE] >= 4 and not live[after].get("belt_inventory"):
            return q
    return None


def repair(ex, obs, requested):
    from .outposts import MiningOutposts
    from .science_engine_supply import uses_pack

    mines = getattr(ex, "outposts", None)
    if not isinstance(mines, MiningOutposts) or not uses_pack(ex, obs, requested=requested):
        return None
    state = mines.state or {}
    if (
        mines.game.backend != "assisted"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or obs["tick"] < getattr(mines, "next_copper_gap", 0)
    ):
        return None
    mines.next_copper_gap = obs["tick"] + 600
    if not any(
        e.get("recipe") == "copper-cable" and e.get("status_name") == "item_ingredient_shortage"
        for e in obs["entities"]
    ):
        return None
    rows = ex.production_rows
    blocks = (rows._board(obs) or {}).get("blocks", {})
    published = blocks.get(OWNER, {}).get("entities", [])
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number")}
    for b in state["banks"]:
        plan = b["plan"]
        if (
            not b.get("ready")
            or b.get("pending_extension")
            or b.get("material_supply_id")
            or b.get("world_id") != obs["world_id"]
            or b.get("catalog_fingerprint") != ex.catalog.fingerprint
            or plan.get("resource") != ORE
            or not plan.get("paired")
        ):
            continue
        q = _gap(plan, live, published)
        if not q or xy(q) in released_tiles(rows.root, obs["world_id"], include_pending=True):
            continue
        if any(
            xy(q) in mines.builder._occupied_by_plan(block.get("entities", []))
            for name, block in blocks.items()
            if name != OWNER
        ):
            continue
        check = preflight(mines.game, mines.builder, obs, [q])
        if check.get("ok") and not check.get("clear_obstacles"):
            result = mines.builder.ensure_plan(obs, _plan([q], []))
            if result.get("type"):
                mines.next_copper_gap = obs["tick"]
                return result
        if check.get("reason") != "block_protected_entity_obstruction" or check.get("entity") != "item-on-ground":
            continue
        p = check["position"]
        if abs(p["x"] - xy(q)[0]) >= 0.5 or abs(p["y"] - xy(q)[1]) >= 0.5:
            continue
        item = mines.game.query(
            """
local p=helpers.json_to_table(PAYLOAD)
local e=target(p,"item-on-ground")
if not e or e.type~="item-entity" or e.position.x~=p.x or e.position.y~=p.y then return failure("ore_spill_changed")end
local st=e.stack
if not st or not st.valid_for_read or st.name~="copper-ore" or st.quality.name~="normal"
 or a.get_main_inventory().get_insertable_count(st.name)<st.count then return failure("ore_pickup_unavailable")end
return success{count=st.count}
""".replace("PAYLOAD", _payload(p))
        )
        if item.get("ok") and item.get("count", 0) > 0:
            mines.next_copper_gap = obs["tick"]
            return dict(
                type="take",
                name="item-on-ground",
                position=p,
                item=ORE,
                count=item["count"],
                world_id=obs["world_id"],
                quality="normal",
                reason="clear loose copper from the registered mining belt",
            )
    return None
