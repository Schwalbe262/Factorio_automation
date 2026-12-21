"""Restore commissioned steam stages from their published plans and native loss ghosts."""

import json
from pathlib import Path

from .core.deterministic_builder import _plan
from .planning import preflight
from .transport import xy

ORDER = (
    "underground-belt",
    "transport-belt",
    "pipe-to-ground",
    "pipe",
    "boiler",
    "burner-inserter",
    "small-electric-pole",
    "steam-engine",
)


def _aligned(spec, actual):
    direction = spec.get("direction", 0)
    if spec["name"] == "steam-engine":
        return direction % 8 == actual.get("direction", 0) % 8
    return direction == actual.get("direction", 0)


def _engine_sites(specs, obs, ghosts):
    sites = [q for q in specs if q["name"] == "steam-engine"]
    if len({xy(q) for q in sites}) != 2 or len(sites) != 2:
        return None
    live = {xy(e): e for e in obs["entities"] if e["name"] == "steam-engine" and e.get("position")}
    anchors = []
    for site in sites:
        pos = xy(site)
        actual = live.get(pos) or ghosts.get(pos)
        if not actual or not actual.get("unit_number") or not _aligned(site, actual):
            return None
        anchors.append(dict(position=site["position"], unit=actual["unit_number"], direction=site.get("direction", 0)))
    return anchors


def _commissioned(steam, obs, fingerprint, blocks):
    published = [
        block.get("entities")
        for name, block in blocks.items()
        if name == "steam_expansion"
        or (name.startswith("steam_expansion_") and name.removeprefix("steam_expansion_").isdigit())
    ]
    for state in steam._stage_states():
        samples = state.get("samples") or []
        specs = state.get("plan", {}).get("entities")
        if (
            not state.get("ok")
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != fingerprint
            or not specs
            or specs not in published
            or len(samples) < 2
            or not samples[-1].get("ok")
            or samples[-1]["tick"] > obs["tick"]
            or samples[-1]["tick"] - samples[0]["tick"] < 1800
        ):
            continue
        pair = {e["unit_number"] for e in samples[-1]["engines"]}
        if len(pair) != 2:
            continue
        yield specs, pair


def candidates(steam, obs, fingerprint, blocks, ghosts):
    engines = {e.get("unit_number") for e in obs["entities"] if e["name"] == "steam-engine"}
    for specs, pair in _commissioned(steam, obs, fingerprint, blocks):
        anchors = []
        if not pair <= engines:
            anchors = _engine_sites(specs, obs, ghosts)
            if not anchors:
                continue
        for spec in specs:
            ghost = ghosts.get(xy(spec))
            if ghost and spec["name"] == "small-electric-pole":
                # Rotated blocks retain a transform direction, poles have no facing.
                spec = dict(spec, direction=ghost.get("direction", 0))
            if spec["name"] == "underground-belt" and spec.get("belt_to_ground_type") not in ("input", "output"):
                continue
            if ghost and spec["name"] in ORDER and _aligned(spec, ghost):
                yield spec, ghost["unit_number"], anchors


def _half_lane_coal(ex, obs, board):
    """Fetch one load from a proven single-sided coal bank, leaving four full loads."""
    from .construction_supply import MAX_ITEMS, MAX_SOURCES

    state = getattr(getattr(ex, "outposts", None), "state", None)
    if not isinstance(state, dict):
        return None

    def current(s):
        return s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == ex.catalog.fingerprint

    if not current(state) or not current(board):
        return None
    published = [
        b.get("entities")
        for k, b in board["blocks"].items()
        if k == "coal_mining" or (k.startswith("coal_mining_") and k.removeprefix("coal_mining_").isdigit())
    ]
    for bank in state.get("banks", []):
        plan = bank.get("plan") or {}
        if (
            not current(bank)
            or not bank.get("ok")
            or not bank.get("ready")
            or bank.get("material_supply_id")
            or plan.get("resource") != "coal"
            or not plan.get("entities")
            or plan["entities"] not in published
        ):
            continue
        tiles = {xy(q): q.get("direction", 0) for q in plan["entities"] if q["name"] == "transport-belt"}
        sources = {}
        for e in obs["entities"]:
            if (
                e["name"] == "transport-belt"
                and e.get("unit_number")
                and e.get("belt_inventory") == {"coal": 4}
                and tiles.get(xy(e)) == e.get("direction", 0)
            ):
                sources[e["unit_number"]] = dict(
                    kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]
                )
        if len(sources) * 4 >= 5 * MAX_ITEMS:
            return dict(
                type="take_many",
                world_id=obs["world_id"],
                item="coal",
                count=MAX_ITEMS,
                sources=list(sources.values())[:MAX_SOURCES],
                reason="recover steam from single-sided mine overflow",
            )
    return None


def _bus_coal(ex, obs, board):
    """Use full tiles on the verified coal lane when the mine trunk has run dry."""
    from .construction_supply import MAX_ITEMS, MAX_SOURCES

    path = ex.steam_expansion.path.parent / "bus-lane-coal.json"
    if not path.exists():
        return None
    lane = json.loads(path.read_text(encoding="utf-8"))
    plan = board["blocks"].get("bus_lane:coal")
    if (
        not plan
        or not lane.get("ok")
        or lane.get("phase") != "verified"
        or lane.get("item") != "coal"
        or lane.get("world_id") != obs["world_id"]
        or lane.get("catalog_fingerprint") != ex.catalog.fingerprint
        or lane.get("plan") != plan
    ):
        return None
    tiles = {xy(q): q.get("direction", 0) for q in plan["entities"] if q["name"] == "transport-belt"}
    bus = board.get("shared_main_bus")
    if bus:
        from .planned_bus import publication

        state = ex.planned_bus.state
        if (
            state.get("phase") == "verified"
            and state.get("world_id") == obs["world_id"]
            and state.get("catalog_fingerprint") == ex.catalog.fingerprint
            and publication(state) == bus
        ):
            tiles.update(_coal_trunk(bus, lane))
    sources = {}
    for e in obs["entities"]:
        if (
            e["name"] == "transport-belt"
            and e.get("unit_number")
            and e.get("belt_inventory") == {"coal": 8}
            and tiles.get(xy(e)) == e.get("direction", 0)
        ):
            sources[e["unit_number"]] = dict(
                kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]
            )
    if len(sources) * 8 < 2 * MAX_ITEMS:
        return None
    return dict(
        type="take_many",
        world_id=obs["world_id"],
        item="coal",
        count=MAX_ITEMS,
        sources=list(sources.values())[:MAX_SOURCES],
        reason="restart wet boilers from backed-up bus coal",
    )


def _coal_trunk(bus, lane):
    """Follow only the commissioned coal lane, never a neighbouring material."""
    from .transport import VECTORS

    original = lane.get("trunk") or {}
    for trunk in bus["trunks"]:
        if trunk.get("item") != "coal" or any(trunk.get(k) != original.get(k) for k in ("head", "lane", "item")):
            continue
        x, y = trunk["head"]["x"], trunk["head"]["y"]
        length = trunk["length"]
        if not 1 < length <= len(bus["entities"]):
            continue
        for direction, (dx, dy) in VECTORS.items():
            if trunk["tail"] != dict(x=x + dx * (length - 1), y=y + dy * (length - 1)):
                continue
            path = {(x + i * dx, y + i * dy) for i in range(length)}
            return {
                xy(e): direction
                for e in bus["entities"]
                if e["name"] == "transport-belt" and xy(e) in path and e.get("direction", 0) == direction
            }
    return {}


def _water_bridge(ex, obs, specs):
    """Rejoin short gaps between surviving water pipes of the same proven stage."""
    pipes = {xy(q): q for q in specs if q["name"] == "pipe"}
    live = {xy(e): e for e in obs["entities"] if e["name"] == "pipe" and e.get("position")}
    missing = pipes.keys() - live.keys()

    def adjacent(p):
        x, y = p
        return {(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)}

    for pos in pipes:
        if pos not in missing:
            continue
        gap = {pos}
        missing.remove(pos)
        frontier = [pos]
        around = set()
        while frontier:
            neighbors = adjacent(frontier.pop())
            around.update(neighbors)
            for pt in neighbors & missing:
                missing.remove(pt)
                gap.add(pt)
                frontier.append(pt)
        ends = (around - gap) & pipes.keys() & live.keys()
        if (
            len(gap) > 8
            or len(ends) < 2
            or any(not live[p].get("unit_number") or set(live[p].get("fluids") or {}) != {"water"} for p in ends)
        ):
            continue
        wet = {p for p in ends if live[p]["fluids"]["water"] > 0}
        if not wet:
            continue
        target = next(p for p in pipes if p in gap and adjacent(p) & wet)
        probe = dict(
            ends=[dict(position=p, unit=live[p]["unit_number"]) for p in sorted(ends)],
            area=sorted(around | gap),
        )
        witness = ex.game.query(
            "local x=helpers.json_to_table("
            + json.dumps(json.dumps(probe))
            + """)
local allowed,wet={},false
local l,t,r,b=math.huge,math.huge,-math.huge,-math.huge
for _,v in ipairs(x.ends) do
 local e=s.find_entity("pipe",v.position)
 if not e or e.unit_number~=v.unit or e.force~=f or not e.has_fluid_segment(1) then return success{matched=false} end
 local fluids=e.get_fluid_contents()
 for name in pairs(fluids) do if name~="water" then return success{matched=false} end end
 if fluids.water==nil then return success{matched=false} end
 wet=wet or fluids.water>0
 allowed[v.unit]=true
 local box=e.get_fluid_segment_extent_bounding_box(1)
 l,t=math.min(l,box.left_top.x),math.min(t,box.left_top.y)
 r,b=math.max(r,box.right_bottom.x),math.max(b,box.right_bottom.y)
end
for _,p in ipairs(x.area) do
 local a,b=p[1],p[2]
 for _,e in pairs(s.find_entities_filtered{area={{a-.45,b-.45},{a+.45,b+.45}}}) do
  if not allowed[e.unit_number] and next(e.prototype.fluidbox_prototypes or {}) then return success{matched=false} end
 end
end
return success{matched=wet and math.max(r-l,b-t)<=prototypes.utility_constants.default_pipeline_extent}
"""
        )
        if not witness.get("ok") or not witness.get("matched"):
            continue
        plan = [pipes[target]]
        check = preflight(ex.game, ex.builder, obs, plan)
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        action = ex.builder.ensure_plan(obs, _plan(plan, []))
        if action and action.get("type") in ("take", "take_many", "craft", "build"):
            return action
    return None


def _steam_overflow(stages, obs):
    """Borrow one load from a running steam branch, leaving at least four loads."""
    from .construction_supply import MAX_ITEMS, MAX_SOURCES

    live = {xy(e): e for e in obs["entities"] if e.get("unit_number") and e.get("position")}
    for specs, _ in stages:
        boilers = [q for q in specs if q["name"] == "boiler"]
        if len(boilers) != 1:
            continue
        boiler = live.get(xy(boilers[0]), {})
        if (
            boiler.get("name") != "boiler"
            or not _aligned(boilers[0], boiler)
            or boiler.get("status_name") not in ("working", "full_output")
            or boiler.get("inventory", {}).get("coal", 0) < 4
        ):
            continue
        sites = _engine_sites(specs, obs, {})
        if not sites or not all(live.get(xy(q), {}).get("status_name") == "working" for q in sites):
            continue
        sources = {}
        stock = {}
        for spec in specs:
            if spec["name"] != "transport-belt":
                continue
            e = live.get(xy(spec), {})
            if (
                e.get("name") == "transport-belt"
                and _aligned(spec, e)
                and e.get("belt_inventory") in ({"coal": 4}, {"coal": 8})
            ):
                stock[e["unit_number"]] = e["belt_inventory"]["coal"]
                sources[e["unit_number"]] = dict(
                    kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]
                )
        if sum(stock.values()) >= 5 * MAX_ITEMS:
            return dict(
                type="take_many",
                world_id=obs["world_id"],
                item="coal",
                count=MAX_ITEMS,
                sources=list(sources.values())[:MAX_SOURCES],
                reason="share backed-up steam coal with dry boilers",
            )
    return None


def _tapped_stock(ex, obs):
    """Count backed-up coal only on the original, still aligned boiler feed."""
    tap = getattr(getattr(ex, "power_coal_tap", None), "state", None)
    builder = getattr(getattr(ex, "builder", None), "state", None)
    for state in (tap, builder):
        if (
            not isinstance(state, dict)
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            return None
    plan = builder.get("coal_plan") or {}
    if (
        not tap.get("ok")
        or tap.get("phase") != "done"
        or not tap.get("trunk")
        or plan.get("trunk") != tap["trunk"]
        or plan.get("clearance_world_id") != obs["world_id"]
        or not plan.get("replaced_feed")
    ):
        return None
    live = {
        xy(e): e
        for e in obs["entities"]
        if e.get("unit_number") and e.get("belt_inventory") in ({"coal": 8}, {"coal": 4})
    }
    sources = {}
    stock = {}
    for q in tap.get("kept", []):
        e = live.get(xy(q))
        if q["name"] == "transport-belt" and e and e["name"] == q["name"] and _aligned(q, e) and q in plan["entities"]:
            stock[e["unit_number"]] = e["belt_inventory"]["coal"]
            sources[e["unit_number"]] = dict(
                kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]
            )
    return sum(stock.values()), list(sources.values())


def steam_split_ready(ex, obs, *, opening):
    """A native split keeps feeding the first boiler while the second starts."""
    from .construction_supply import MAX_ITEMS

    stock = _tapped_stock(ex, obs)
    if not stock or not stock[0]:
        return False
    # The retained feed can be shorter than seven loads even when full.
    # Use its planned length so missing belts cannot lower the reserve.
    length = sum(e["name"] == "transport-belt" for e in ex.power_coal_tap.state["kept"])
    threshold = (
        max(2 * MAX_ITEMS, min(5 * MAX_ITEMS, 4 * length))
        if opening
        else max(MAX_ITEMS, min(4 * MAX_ITEMS, 3 * length))
    )
    return stock[0] >= threshold


def tapped_surplus(ex, obs, *, plastic=False):
    """Share a load from the adopted boiler feed while reserving more for power."""
    from .construction_supply import MAX_ITEMS, MAX_SOURCES

    stock = _tapped_stock(ex, obs)
    if not stock or stock[0] < (7 if plastic else 4) * MAX_ITEMS:
        return None
    return dict(
        type="take_many",
        world_id=obs["world_id"],
        item="coal",
        count=MAX_ITEMS,
        sources=stock[1][:MAX_SOURCES],
        reason="share surplus boiler feed with " + ("plastic production" if plastic else "dry boilers"),
    )


def _shared_intake(ex, obs, stages, idle, starved):
    """Restore an uninterrupted, previously paid water row up to a surviving idle bank."""
    base = getattr(ex.builder, "state", None)
    if not isinstance(base, dict) or not (
        base.get("world_id") == obs["world_id"]
        and base.get("catalog_fingerprint") == ex.catalog.fingerprint
        and base.get("power_verified_once") is True
        and base.get("power_mode") == "belt_fed"
        and base.get("last_tick", 0) <= obs["tick"]
    ):
        return None
    specs = base.get("power_plan", {}).get("entities", [])
    pumps = [q for q in specs if q["name"] == "offshore-pump"]
    if len(pumps) != 1:
        return None
    pump = pumps[0]
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("position") and e.get("unit_number")}
    intake = live.get(("offshore-pump", xy(pump)))
    if not intake or not _aligned(pump, intake) or set(intake.get("fluids") or {}) - {"water"}:
        return None
    x, y = xy(pump)
    row = {}
    targets = set()
    for plan, pair in [(specs, set()), *stages]:
        for q in plan:
            px, py = xy(q)
            if q["name"] == "pipe" and py == y:
                row[px] = q
            elif (
                q["name"] == "boiler" and q["direction"] in (0, 8) and py + (0.5 if q["direction"] == 0 else -0.5) == y
            ):
                for col in (px - 1, px, px + 1):
                    row[col] = q
                if pair and pair <= idle and xy(q) in starved:
                    targets.add(px)
    for end in sorted(targets, key=lambda col: abs(col - x)):
        missing = []
        sign = 1 if end > x else -1
        for offset in range(1, int(abs(end - x)) + 1):
            q = row.get(x + offset * sign)
            if not q:
                break
            found = live.get((q["name"], xy(q)))
            if found:
                if not _aligned(q, found) or set(found.get("fluids") or {}) - {"water", "steam"}:
                    break
            elif q not in missing:
                missing.append(q)
        else:
            if not missing:
                continue
            check = preflight(ex.game, ex.builder, obs, missing)
            spill = (
                check.get("reason") == "block_protected_entity_obstruction" and check.get("entity") == "item-on-ground"
            )
            if (not check.get("ok") and not spill) or check.get("clear_obstacles"):
                continue
            action = ex.builder.ensure_plan(obs, _plan(missing, []))
            if action and action.get("type") in ("take", "take_many", "craft", "build", "build_many"):
                return action
    return None


def _solid_restart(obs, boiler):
    """Split one surplus fuel batch across dry boilers while the coal drills restart."""
    fuel = "solid-fuel"
    carried = obs["inventory"].get(fuel, 0)
    if carried:
        return dict(
            type="insert",
            name="boiler",
            position=boiler["position"],
            unit_number=boiler["unit_number"],
            inventory="fuel",
            item=fuel,
            count=min(10, carried),
            world_id=obs["world_id"],
            steam_restart=True,
            reason="restart coal extraction with stored solid fuel",
        )
    for source in obs["entities"]:
        if (
            source["name"] == "chemical-plant"
            and source.get("unit_number")
            and (source.get("recipe") or "").startswith("solid-fuel-from-")
            and (source.get("output_inventory") or {}).get(fuel, 0) >= 50
        ):
            return dict(
                type="take",
                name=source["name"],
                position=source["position"],
                unit_number=source["unit_number"],
                item=fuel,
                count=40,
                world_id=obs["world_id"],
                expected_recipe=source["recipe"],
                steam_restart=True,
                reason="reserve ten solid fuel for rocket production and restart dry boilers",
            )
    return None


def restart(ex, obs):
    """Restart a dry expansion before waiting on an electrically powered defense line."""
    steam = getattr(ex, "steam_expansion", None)
    if not isinstance(getattr(steam, "path", None), Path) or ex.game.backend != "assisted":
        return None
    from .power_grid import share_steam

    if bridge := share_steam(ex, obs):
        return bridge
    dry = {
        xy(e): e
        for e in obs.get("entities", ())
        if e["name"] == "boiler"
        and e.get("unit_number")
        and e.get("status_name") == "no_fuel"
        and not e.get("inventory")
        and (e.get("fluids") or {}).get("water", 0) > 0
    }
    starved = {
        xy(e): e
        for e in obs.get("entities", ())
        if e["name"] == "boiler" and e.get("unit_number") and (e.get("fluids") or {}).get("water") == 0
    }
    if not dry and not starved:
        return None
    board = ex.production_rows._board(obs) or {}
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    engines = {e["unit_number"] for e in obs["entities"] if e["name"] == "steam-engine" and e.get("unit_number")}
    idle = {
        e.get("unit_number")
        for e in obs["entities"]
        if e["name"] == "steam-engine" and e.get("status_name") == "no_input_fluid"
    }
    stages = list(_commissioned(steam, obs, ex.catalog.fingerprint, board["blocks"]))
    if starved and idle:
        action = _shared_intake(ex, obs, stages, idle, starved)
        if action:
            return action
    if dry and any(pair <= idle for _, pair in stages):
        # The starter may have recovered on a separate island. Join the unpowered
        # production network before spending its last stock on another boiler.
        from .power_grid import reconnect_network, supplied_networks

        supplied = supplied_networks(obs) - {None}
        if supplied and obs.get("tick", 0) >= getattr(ex, "next_steam_join", 0):
            for machine in obs["entities"]:
                if (
                    machine.get("type") == "assembling-machine"
                    and machine.get("status_name") == "no_power"
                    and machine.get("electric_network_id")
                    and machine["electric_network_id"] not in supplied
                    and machine.get("unit_number")
                ):
                    ex.next_steam_join = obs["tick"] + 180
                    join = reconnect_network(ex.game, ex.builder, obs, machine["name"], unit=machine["unit_number"])
                    if join:
                        return join
                    break
    for specs, pair in stages:
        if not pair <= engines:
            # Rebuilt engines have new unit numbers. Require both live sites
            # on the commissioned plan, with the original orientation.
            sites = _engine_sites(specs, obs, {})
            if not sites:
                continue
            pair = {q["unit"] for q in sites}
        if pair <= idle and any(
            q["name"] == "boiler" and xy(q) in starved and _aligned(q, starved[xy(q)]) for q in specs
        ):
            action = _water_bridge(ex, obs, specs)
            if action:
                return action
        for spec in specs:
            if spec["name"] != "boiler":
                continue
            boiler = dry.get(xy(spec))
            if not boiler or not _aligned(spec, boiler):
                continue
            held = obs["inventory"].get("coal", 0)
            if held < 8:
                if len(dry) >= 2 and (backup := _solid_restart(obs, boiler)):
                    return backup
                if not held and (batch := _steam_overflow(stages, obs)):
                    return batch
                take = ex.bootstrap.ensure_item(obs, "coal", 50)
                if take and take.get("type") in ("take", "take_many"):
                    return take
                if not held:
                    return _bus_coal(ex, obs, board) or _half_lane_coal(ex, obs, board) or tapped_surplus(ex, obs)
            return dict(
                type="insert",
                name="boiler",
                position=boiler["position"],
                unit_number=boiler["unit_number"],
                world_id=obs["world_id"],
                inventory="fuel",
                item="coal",
                count=min(50, held),
                reason="restart water-filled steam expansion before defense production",
            )
    return None


def restore(ex, obs):
    steam = getattr(ex, "steam_expansion", None)
    if (
        not isinstance(getattr(steam, "path", None), Path)
        or obs.get("tick", 0) < getattr(ex, "steam_loss_check", 0)
        or ex.game.backend != "assisted"
    ):
        return None
    ex.steam_loss_check = obs["tick"] + 300
    ghosts = {xy(e): e for e in obs["entities"] if e["name"] == "entity-ghost" and e.get("unit_number")}
    if not ghosts:
        return None
    try:
        board = json.loads((steam.path.parent / "pcb-board.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    rows = candidates(steam, obs, ex.catalog.fingerprint, board["blocks"], ghosts)
    for spec, unit, anchors in sorted(rows, key=lambda row: (bool(row[2]), ORDER.index(row[0]["name"]))):
        probe = json.dumps(json.dumps(dict(spec, unit=unit, anchors=anchors)))
        witness = ex.game.query(
            "local x=helpers.json_to_table("
            + probe
            + """)
for _,site in ipairs(x.anchors) do
 local found=false
 for _,e in pairs(s.find_entities_filtered{position=site.position,force=f}) do
  if e.unit_number==site.unit and e.quality.name=="normal" and e.direction%8==site.direction%8
   and e.position.x==site.position.x and e.position.y==site.position.y and
   (e.name=="steam-engine" or (e.type=="entity-ghost" and e.ghost_name=="steam-engine")) then found=true end
 end
 if not found then return success{tick=game.tick,matched=false} end
end
for _,g in pairs(s.find_entities_filtered{position=x.position,type="entity-ghost",force=f}) do
 if g.unit_number==x.unit and g.ghost_name==x.name and g.quality.name=="normal"
  and (x.name~="underground-belt" or g.belt_to_ground_type==x.belt_to_ground_type) then
  return success{tick=game.tick,matched=true}
 end
end
return success{tick=game.tick,matched=false}
"""
        )
        if not witness.get("matched"):
            continue
        check = preflight(ex.game, ex.builder, obs, [spec], ignored_units=[unit])
        spill = (
            spec["name"] in ("transport-belt", "underground-belt")
            and check.get("reason") == "block_protected_entity_obstruction"
            and check.get("entity") == "item-on-ground"
        )
        if (not check.get("ok") and not spill) or check.get("clear_obstacles"):
            continue
        action = ex.builder.ensure_plan(obs, _plan([spec], []))
        ex.steam_loss_check = obs["tick"] + 60
        if action.get("type") == "build" and action["name"] == spec["name"] and xy(action) == xy(spec):
            if action.get("belt_to_ground_type") != spec.get("belt_to_ground_type") or not _aligned(spec, action):
                continue
            return dict(action, steam_ghost=unit, world_id=obs["world_id"], reason="restore paid steam extension")
        if action.get("type") in ("craft", "take", "take_many"):
            return action
        if action.get("reason") == "waiting for drill-fed iron-plate production":
            take = ex.bootstrap._take_output(dict(obs, connecting_remote_iron=True), "iron-plate", 50)
            if take and take.get("type") == "take_many" and take["count"] == 50:
                return take
        return None
