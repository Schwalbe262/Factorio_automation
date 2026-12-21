"""Additional steel smelting on a backed-up, published sulfuric acid iron feed."""

from .industrial_targets import PURPLE_RESEARCH
from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .planning import preflight
from .transport import VECTORS, xy

OWNER = "science_steel"
SOURCE = "fluid_product_sulfuric-acid"
FURNACE = "steel-furnace"
IRON = "iron-plate"
STEEL = "steel-plate"
POLE = "small-electric-pole"
BELT = "transport-belt"
COUNT = 8


def _lane(obs, board):
    feed = board["blocks"].get(SOURCE) or {}
    if feed.get("clearance_world_id") != obs["world_id"]:
        return {}
    tiles = {xy(q): q["direction"] for q in feed["entities"] if q["name"] == BELT}
    return {
        xy(e): e
        for e in obs["entities"]
        if e["name"] == BELT
        and e.get("unit_number")
        and e.get("direction") in VECTORS
        and tiles.get(xy(e)) == e["direction"]
        and set(e.get("belt_inventory") or {}) == {IRON}
    }


def prepare(game, builder, obs, board):
    lane = _lane(obs, board)
    if sum(e["belt_inventory"][IRON] for e in lane.values()) < 400:
        return None
    poles = [e for e in obs["entities"] if e["name"] == POLE and e.get("unit_number") and e.get("electric_network_id")]
    blocked = {xy(e) for e in obs["entities"]}
    zones = []
    for b in board["blocks"].values():
        blocked.update(builder._occupied_by_plan(b.get("entities", [])))
        if b.get("reserved_area"):
            zones.append(b["reserved_area"])
    zones.extend(q["area"] for q in board.get("shared_main_bus", {}).get("reservations", []) if q.get("area"))
    for (x, y), first in sorted(lane.items()):
        direction = first["direction"]
        for sign in (1, -1):
            dx, dy = (sign * n for n in VECTORS[direction])
            run = [lane.get((x + i * dx, y + i * dy)) for i in range(3 * COUNT)]
            if not all(e and e["direction"] == direction for e in run):
                continue
            for side in ((direction + 4) % 16, (direction - 4) % 16):
                nx, ny = VECTORS[side]
                px, py = x + nx, y + ny
                anchor = next((p for p in poles if (xy(p)[0] - px) ** 2 + (xy(p)[1] - py) ** 2 <= 7**2), None)
                if not anchor:
                    continue
                rows = []
                witnesses = {_key(anchor): anchor["unit_number"]}
                for i in range(0, len(run), 3):
                    a, b = xy(run[i + 1])
                    witnesses[_key(run[i + 1])] = run[i + 1]["unit_number"]
                    rows.extend(
                        [
                            entity(POLE, a + nx - dx, b + ny - dy),
                            entity(FURNACE, int(a + 2.5 * nx + 0.5 * dx), int(b + 2.5 * ny + 0.5 * dy)),
                            entity("inserter", a + nx, b + ny, (side + 8) % 16),
                        ]
                    )
                cells = builder._occupied_by_plan(rows)
                if blocked & cells or any(l <= i < r and t <= j < b for (l, t), (r, b) in zones for i, j in cells):
                    continue
                check = preflight(game, builder, obs, rows)
                if check.get("ok"):
                    return _plan(
                        rows,
                        [],
                        layout_policy=OWNER,
                        interface_units=witnesses,
                        clearance_world_id=obs["world_id"],
                        clear_obstacles=check["clear_obstacles"],
                    )
    return None


def _brick_coal(obs, board):
    """Collect only excess pure coal from a fully stocked brick line."""
    from .construction_supply import FUEL_BATCH, MAX_ITEMS, MAX_SOURCES

    brick = board["blocks"].get("brick_production", {})
    if brick.get("clearance_world_id") != obs["world_id"]:
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    ovens = [live.get(_key(q), {}) for q in brick["entities"] if q["name"] == "stone-furnace"]
    if not ovens or any(
        e.get("recipe") != "stone-brick"
        or e.get("status_name") != "full_output"
        or not e.get("inventory", {}).get("coal")
        or not e["inventory"].get("stone-brick")
        for e in ovens
    ):
        return None
    tiles = {}
    for spec in brick["entities"]:
        if spec["name"] != BELT:
            continue
        e = live.get(_key(spec), {})
        stock = e.get("takeable_belt_inventory", e.get("belt_inventory")) or {}
        if set(stock) == {"coal"} and e.get("direction") == spec.get("direction") and 0 < stock["coal"] <= 8:
            tiles[e["unit_number"]] = (stock["coal"], e)
    # Keep the mixed ore lanes intact plus three fuel batches per furnace.
    reserve = len(ovens) * 3 * FUEL_BATCH
    remaining = sum(n for n, _ in tiles.values())
    sources = []
    available = 0
    for n, e in sorted(tiles.values(), key=lambda t: -t[0]):
        if remaining - n < reserve:
            continue
        sources.append(dict(kind="belt", name=BELT, position=e["position"], unit_number=e["unit_number"]))
        available += n
        remaining -= n
        if len(sources) >= MAX_SOURCES or available >= MAX_ITEMS:
            break
    count = min(MAX_ITEMS, available) // FUEL_BATCH * FUEL_BATCH
    if count >= 2 * FUEL_BATCH:
        return dict(
            type="take_many",
            item="coal",
            count=count,
            sources=sources,
            world_id=obs["world_id"],
            reason="collect surplus coal above the brick furnace reserve",
        )


def restart_iron(ex, obs, board):
    """Bridge a district coal outage while leaving fuel for the power system."""
    from .construction_supply import FUEL_BATCH, MAX_ITEMS

    district = board["blocks"].get("smelting_district", {})
    if (
        obs.get("research") not in PURPLE_RESEARCH
        or board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or district.get("clearance_world_id") != obs["world_id"]
        or obs["tick"] < getattr(ex, "next_iron_restart", 0)
    ):
        return None
    positions = {_key(q) for q in district["entities"] if q["name"] == "stone-furnace"}
    targets = [
        e
        for e in obs["entities"]
        if e.get("recipe") == IRON
        and e["name"] == "stone-furnace"
        and e.get("unit_number")
        and _key(e) in positions
        and e.get("status_name") == "no_fuel"
        and set(e.get("inventory") or {}) == {"iron-ore"}
    ]
    if len(targets) < 2:
        return None
    reserve = 2 * FUEL_BATCH
    width = min(MAX_ITEMS, obs["inventory"].get("coal", 0) - reserve) // FUEL_BATCH
    if width < 2:
        if obs["tick"] < getattr(ex, "next_brick_coal", 0):
            return None
        ex.next_brick_coal = obs["tick"] + 600
        return _brick_coal(obs, board)
    ex.next_iron_restart = obs["tick"] + 300
    return dict(
        type="science_round",
        world_id=obs["world_id"],
        district_fuel=True,
        moves=[
            dict(
                type="insert",
                name=e["name"],
                unit_number=e["unit_number"],
                position=e["position"],
                inventory="fuel",
                item="coal",
                count=FUEL_BATCH,
                world_id=obs["world_id"],
            )
            for e in targets[:width]
        ],
        reason="restart parallel iron smelters from carried coal",
    )


def foundation_surplus(ex, obs, *, refuel=False):
    """Keep half the bank in reserve and restart cold furnaces when needed."""
    from pathlib import Path
    from .construction_supply import MAX_ITEMS
    from .gas_link_build import _read

    root = getattr(ex.production_rows, "root", None)
    if not isinstance(root, Path):
        return None
    state = _read(root / "science-steel.json")
    plan = state.get("plan")
    if (
        not plan
        or state.get("world_id") != obs.get("world_id")
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not state.get("verified_tick")
        or state["verified_tick"] > obs["tick"]
        or (ex.production_rows._board(obs) or {}).get("blocks", {}).get(OWNER) != plan
    ):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    bindings = state["bindings"]
    if set(bindings) != {_key(e) for e in plan["entities"]} or any(
        live.get(k, {}).get("unit_number") != unit for k, unit in {**plan["interface_units"], **bindings}.items()
    ):
        return None
    furnaces = [live[_key(q)] for q in plan["entities"] if q["name"] == FURNACE]
    if len(furnaces) != COUNT:
        return None
    amounts = [(e.get("output_inventory") or {}).get(STEEL, 0) for e in furnaces]
    if sum(amounts) >= (COUNT + 1) * MAX_ITEMS:
        # A cold furnace can still hold a full stack. Use its paid output too.
        source = furnaces[amounts.index(max(amounts))]
        return dict(
            type="take_many",
            world_id=obs["world_id"],
            item=STEEL,
            count=MAX_ITEMS,
            sources=[dict(kind="output", name=FURNACE, position=source["position"], unit_number=source["unit_number"])],
            reason="draw a surplus steel batch for platform foundations",
        )
    if refuel:
        boilers = [e for e in obs["entities"] if e["name"] == "boiler"]
        if boilers and all(e.get("status_name") in ("working", "full_output") for e in boilers):
            cold = [e for e in furnaces if e.get("status_name") == "no_fuel" and e["inventory"].get(IRON, 0) >= 5]
            if cold:
                return _fuel_bank(ex, obs, cold)
    return None


def _fuel_bank(ex, obs, furnaces):
    from .construction_supply import FUEL_BATCH

    held = obs["inventory"]
    # A top-up at the head of the row must not keep a cold tail offline.
    for e in sorted(furnaces, key=lambda m: (m.get("status_name") != "no_fuel", m["inventory"].get("coal", 0))):
        # Surplus wood can occupy the single fuel stack. A coal insert
        # would move nothing and indefinitely hide later furnaces.
        stock = e["inventory"]
        if stock.get("coal", 0) > 1 or set(stock) - {IRON, STEEL, "coal"} or e.get("status_name") == "full_output":
            continue
        if held.get("coal", 0) < FUEL_BATCH:
            action = ex.bootstrap.ensure_item(obs, "coal", FUEL_BATCH * COUNT)
            if action.get("type") in ("take", "take_many"):
                return action
            if e.get("status_name") == "no_fuel" and obs["tick"] >= getattr(ex, "next_steel_overflow", 0):
                from .iron_recovery import _district_coal

                # Steam has priority on this reserve. Only bridge a real outage.
                boilers = [m for m in obs["entities"] if m["name"] == "boiler"]
                if boilers and all(m.get("status_name") in ("working", "full_output") for m in boilers):
                    ex.next_steel_overflow = obs["tick"] + 600
                    overflow = _district_coal(ex, obs)
                    if overflow:
                        return dict(overflow, reason="restart cold science steel furnaces from verified coal overflow")
            break
        return dict(
            type="insert",
            name=FURNACE,
            unit_number=e["unit_number"],
            position=e["position"],
            inventory="fuel",
            item="coal",
            count=FUEL_BATCH,
            world_id=obs["world_id"],
            science_steel=True,
            reason="fuel additional science steel furnace",
        )
    return None


def support(ex, obs, board):
    """Build during ongoing research. A lack of expansion space must not stall the lab bank."""
    from .construction_supply import MAX_ITEMS
    from .core.deterministic_state import _atomic_json
    from .gas_link_build import _read

    restart = restart_iron(ex, obs, board)
    if restart:
        return restart
    if not obs["enabled_recipes"].get(FURNACE) or obs["tick"] < getattr(ex, "next_science_steel", 0):
        return None
    root = ex.production_rows.root
    path = root / "science-steel.json"
    state = _read(path)
    published = board["blocks"].get(OWNER)
    if not state:
        ex.next_science_steel = obs["tick"] + 1800
        if published or not (plan := ex.site.science_steel(ex.builder, obs, board)):
            return None
        state = dict(
            world_id=obs["world_id"],
            catalog_fingerprint=ex.catalog.fingerprint,
            tick=obs["tick"],
            plan=plan,
            bindings={},
        )
        _atomic_json(path, state)
    plan = state["plan"]
    if (
        state["world_id"] != obs["world_id"]
        or state["catalog_fingerprint"] != ex.catalog.fingerprint
        or state["tick"] > obs["tick"]
        or (published is not None and published != plan)
    ):
        return None
    if published is None:
        if state["bindings"] or ex.site.science_steel(ex.builder, obs, board) != plan:
            return None
        board["blocks"][OWNER] = plan
        _atomic_json(root / "pcb-board.json", board)
    ex.next_science_steel = obs["tick"] + 120
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    if any(
        live.get(k, {}).get("unit_number") != v for k, v in {**plan["interface_units"], **state["bindings"]}.items()
    ):
        return None
    lane = _lane(obs, board)
    if sum(e["belt_inventory"][IRON] for e in lane.values()) < 200:
        return None
    built = [live[_key(q)] for q in plan["entities"] if _key(q) in live]
    if len(built) > len(state["bindings"]):
        state["bindings"] = {_key(e): e["unit_number"] for e in built}
        _atomic_json(path, state)
    if len(built) != len(plan["entities"]):
        result = ex.builder.ensure_plan(obs, plan)
        return result if result.get("type") else None
    if any(
        e["name"] == "inserter" and (e["direction"] != q["direction"] or not e.get("electric_network_connected"))
        for e, q in zip(built, plan["entities"])
    ):
        return None
    furnaces = [e for e in built if e["name"] == FURNACE]
    if not state.get("verified_tick") and all(e.get("products_finished", 0) > 0 for e in furnaces):
        state["verified_tick"] = obs["tick"]
        _atomic_json(path, state)
    held = obs["inventory"]
    if action := _fuel_bank(ex, obs, furnaces):
        return action
    ready = [e for e in furnaces if e.get("output_inventory", {}).get(STEEL)]
    # take_many drains in source order. Empty the fullest outputs first
    # so late furnaces do not sit at stack capacity between rail batches.
    ready.sort(key=lambda e: -e["output_inventory"][STEEL])
    total = sum(e["output_inventory"][STEEL] for e in ready)
    threshold = MAX_ITEMS if ready and ready[0]["output_inventory"][STEEL] >= MAX_ITEMS else 20
    if total >= 20 and held.get(STEEL, 0) < threshold:
        return dict(
            type="take_many",
            world_id=obs["world_id"],
            item=STEEL,
            count=min(MAX_ITEMS, total),
            sources=[
                dict(kind="output", name=FURNACE, unit_number=e["unit_number"], position=e["position"]) for e in ready
            ],
            reason="collect additional steel for rails and furnaces",
        )
    return None
