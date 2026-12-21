"""Place a canonical produced line on the master plan and connect it (planning only).

``place_line`` asks the shared ``SiteService`` for district blocks of the
line's footprint (``returns_to_bus=False``: a stock line ends in a chest;
``returns_to_bus=True`` is accepted for later bus products), turns the line
so its external input ports face the block's bus-adjacent tap band
(``site.fit.orientations``, rotations only: a mirrored row would swap belt
lanes the row audit was written for), re-audits the turned line, routes
every input port from its source (``transport.plan_connection``), bridges
power (``manufacturing.connect_power_groups``) and finishes with
``planning.preflight``. The first block that passes everything is kept
(``site.placement.settle``); every other candidate is released.

With ``design["candidates"]`` (``layout_variants.candidates``) the line is chosen
first (``_choose``): each candidate (at most ``layout_selection.PROBE_LIMIT``) is
probed on its own first allocation and best orientation, scored by
``layout_selection.score`` (intrinsic terms + the orientation's port cost),
optionally explored, and then placed in that order with the code above; the
result carries the ``layout`` record (chosen genome, scores, runner-ups).
"""

from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from typing import Any

from factorio_agent.core.deterministic_builder import _plan

from .manufacturing import connect_power_groups
from .planning import overlap, preflight
from . import planned_tap, remedy, row_growth
from .production_layout import adapter_intrusions, audit_line, design_line, input_demand, rows
from .production_sources import FEEDERS, ROUTE_TAP, resolve, route_tap_sites
from .site.fit import orientations
from .site.placement import block_wants, settle
from .site.transform import apply as apply_transform
from .smelting import merge_entities
from .transport import plan_connection, xy

CANDIDATES = 4
PIERCING = "piercing-rounds-magazine"
LAYOUT_POLICY = "production-row-v1"


def _ammo_stride(product):
    # Two surveyed feeder sites plus every normal district slot.
    return CANDIDATES + 2 if product == PIERCING else CANDIDATES


def footprint_size(line: dict) -> tuple[int, int]:
    (x0, y0), (x1, y1) = line["reserved_area"]
    return int(x1 - x0), int(y1 - y0)


def builder_for(catalog: Any, design: dict):
    """``build(x0, y0)``: the canonical line with its reserved area's corner at (x0, y0)."""
    (cx0, cy0), _ = design["reserved_area"]

    def build(x0: int, y0: int) -> dict:
        origin = (0.5 + x0 - cx0, 0.5 + y0 - cy0)
        return design_line(catalog, origin=origin, **design["arguments"])

    return build


def _output_facing(line: dict) -> dict:
    """The chest port with the main row's flow as its facing (for orientation scoring)."""
    belt_out = next(p for p in line["main"]["ports"] if p["direction"] == "output")
    return dict(line["output"], facing=belt_out["facing"])


def foreign_keepouts(builder, obs, board, owner) -> list[dict]:
    """1x1 pole keepouts on every other block's planned-but-unbuilt tile (``board.planned_unbuilt_hardware``).

    The planned bus (``board["shared_main_bus"]``) counts as a block here.
    Belt routing already avoids other blocks' unbuilt routes; the pole bridge
    did not, and a row's bridge pole was planned on the trunk of a bus still
    being built: the bus belt went down first and the row blocked for good on
    "reserved block placement is obstructed" (fleets auto-1113-1708 seed
    3707974081, auto-1113-1758 seed 4101796979).
    """
    from .board import entity, planned_unbuilt_hardware
    from .smelting import RESERVED_TILE

    blocks = dict(board.get("blocks") or {})
    if isinstance(board.get("shared_main_bus"), dict):
        # The planned bus is published beside the blocks, not among them.
        blocks.setdefault("shared_main_bus", board["shared_main_bus"])
    tiles = planned_unbuilt_hardware(builder, obs, blocks, exclude=(owner,))
    return [entity(RESERVED_TILE, x, y) for x, y in sorted(tiles)]


def _taps(game, builder, obs, board, line, owner, block, ports, catalog):
    """Planned-bus taps and routes for ``ports`` (``planned_tap.connect_inputs``)."""
    if not ports:
        return {
            "ok": True,
            "entities": list(line["entities"]),
            "routes": [],
            "taps": [],
            "ignored_units": [],
            "sources": {},
        }
    span = planned_tap.max_span(game)
    if span is None:
        return {"ok": False, "reason": "planned_bus_underground_span_unknown"}
    demand = {p["item"]: input_demand(catalog, line, p["item"]) for p in ports}
    bus = planned_tap.published(board, obs["world_id"])
    if bus is None:
        return {"ok": False, "reason": "planned_bus_world_changed"}
    return planned_tap.connect_inputs(
        game,
        builder,
        obs,
        bus,
        owner=owner,
        allocation=block,
        inputs=ports,
        entities=list(line["entities"]),
        demand=demand,
        span=span,
        route=plan_connection,
    )


def _concrete_tap(game, builder, obs, owner, port, entities, catalog, line, board):
    """Peel off the outside of the mine trunk and bypass the smelting district."""
    import json
    from pathlib import Path

    from . import mine_trunk
    from .transport import waypoint_connection

    root = Path(game.cfg.runtime_dir)
    path = root / "mining-outposts.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    district = board["blocks"]["smelting_district"]["reserved_area"]
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != catalog.fingerprint:
        return {"ok": False, "reason": "concrete_mine_identity_changed"}
    item = port["item"]
    bank = mine_trunk.patch_bank(state["banks"], item, mine_trunk.patch_seed(obs, item))
    if not bank:
        return {"ok": False, "reason": "concrete_missing_iron_bank"}
    name = f"{owner}:{item}"
    demand = round(input_demand(catalog, line, item), 3)
    west, north = district[0]
    east = district[1][0]
    south = xy(port)[1] > district[1][1] and board.get("shared_main_bus", {}).get("flow_direction") == 4
    planned = mine_trunk.plan_tap(
        bank,
        obs,
        owner=owner,
        name=name,
        demand=demand,
        stations=mine_trunk.stations(root, obs["world_id"], mine_trunk.trunk_key(bank), exclude=name),
        accept=lambda t: (
            t["port"]["facing"] == 8 and xy(t["port"])[1] > district[1][1]
            if south
            else (t["port"]["facing"] == 4 and xy(t["port"])[0] >= east and xy(t["port"])[1] < north + 8)
            or (t["port"]["facing"] == 12 and xy(t["port"])[0] < west)
        ),
        extended_attempts=36,
    )
    if not planned["ok"]:
        return planned
    for tap in sorted(planned["taps"], key=lambda t: xy(t["port"])[1])[:3]:
        # A routable exit can still put the splitter's other tile on a pole.
        if not preflight(game, builder, obs, tap["entities"], ignored_units=tap["remove_units"]).get("ok"):
            continue
        with remedy.applied({"route_relax": 2}):
            # A westward trunk already clears the furnaces. Send it directly
            # to the west-side row instead of doubling back through the bypass.
            direct = south or tap["port"]["facing"] == 12
            connect = plan_connection if direct else waypoint_connection
            route = connect(
                game,
                builder,
                obs,
                tap["port"],
                port,
                list(entities) + tap["entities"],
                ignored_units=tap["remove_units"],
                **({} if direct else dict(via=[(west - 5.5, north - 18.5, 12)], max_detour_ratio=3)),
            )
        if route.get("ok"):
            connection = dict(
                item=item,
                owner=owner,
                source=tap["port"]["position"],
                destination=port["position"],
                demand_per_minute=demand,
            )
            return dict(ok=True, tap=tap, route=route, connection=connection)
    return {"ok": False, "reason": "concrete_ore_bypass_unavailable", "item": item}


def _routes(game, builder, obs, board, line, owner, product, block=None, catalog=None):
    approach = getattr(block, "processor_approach", None) if product == "processing-unit" else None
    belt_ports = [port for port in line["inputs"] if port.get("kind") != "fluid"]
    found_by_port = [(port, resolve(board, product, port["item"], owner=owner)) for port in belt_ports]
    # Reserve the shared red circuit branch before routing the long independent belt.
    if product == "processing-unit":
        found_by_port.sort(key=lambda pair: pair[0]["item"] != "advanced-circuit")
    for _, found in found_by_port:
        if not found["ok"]:
            return {"ok": False, **found}
    tapped = [port for port, found in found_by_port if found["kind"] == "planned_bus_tap"]
    taps = _taps(game, builder, obs, board, line, owner, block, tapped, catalog)
    if not taps["ok"]:
        return taps
    entities = taps["entities"]
    routes = list(taps["routes"])
    connections = [
        {
            "item": p["item"],
            "source": taps["sources"][p["item"]]["position"],
            "destination": p["position"],
            "owner": owner,
        }
        for p in tapped
    ]
    sources = [{"item": p["item"], "kind": "planned_bus_tap", "block": "shared_main_bus"} for p in tapped]
    extra = {"ignored_units": tuple(taps["ignored_units"])} if taps["ignored_units"] else {}
    ignored = list(taps["ignored_units"])
    route_taps = []
    assisted = {}
    district = board.get("blocks", {}).get("smelting_district", {}).get("reserved_area")
    ore = next((p for p in belt_ports if p["item"] == "iron-ore"), None)
    bypass = (
        product == "concrete"
        and district
        and ore
        and ((xy(ore)[0] < district[0][0] and ore["facing"] == 12) or getattr(block, "south_concrete", False))
        and all(f["kind"] == "board_port" for _, f in found_by_port)
    )
    for port, found in found_by_port:
        if found["kind"] == "planned_bus_tap":
            continue
        if found["kind"] == ROUTE_TAP or (bypass and port is ore):
            if bypass:
                tapped = _concrete_tap(game, builder, obs, owner, port, entities, catalog, line, board)
            else:
                tapped = _route_tap(
                    game, builder, obs, owner, found, port, entities, catalog, line, board, approach=approach
                )
            if not tapped["ok"]:
                if (
                    (
                        product == "space-platform-foundation"
                        or (product == "low-density-structure" and getattr(block, "split_feeds", False))
                    )
                    and port["item"] == "steel-plate"
                    and getattr(game, "backend", None) == "assisted"
                    and obs.get("technologies", {}).get("rocket-silo")
                    and tapped.get("all_corridors_blocked")
                    and any(p["item"] == "copper-plate" and p["kind"] == "planned_bus_tap" for p in sources)
                ):
                    # Keep the copper bus and other belt feeds. Carry only the
                    # inaccessible steel from the backed-up production belt.
                    assisted[port["item"]] = {"kind": "crafter_input"}
                    sources.append({"item": port["item"], "kind": "assisted_stock", "block": found["block"]})
                    continue
                return tapped
            routes.append(tapped["route"])
            entities = merge_entities(entities, tapped["tap"]["entities"] + tapped["route"]["entities"])
            route_taps.append(tapped["tap"])
            ignored += tapped["tap"]["remove_units"]
            sources.append({"item": port["item"], "kind": ROUTE_TAP, "block": found["block"]})
            connections.append(tapped["connection"])
            continue
        if bypass:
            x, y = xy(ore)
            with remedy.applied({"route_relax": 2}):
                route = plan_connection(
                    game, builder, obs, found["source"], port, entities, keep_clear=[(x + i, y) for i in range(1, 6)]
                )
        elif approach and port["item"] == "electronic-circuit":
            legs = dict(extra)
            if hasattr(approach, "green_exit"):
                via = [approach.green_exit]
                legs["then_via"] = [approach.green_north]
            else:
                y = xy(found["source"])[1]
                via = [(approach.south_x - i, y + 40 + i, 4) for i in (0, 8)]
            route = _processor_leg(game, builder, obs, found["source"], port, entities, via, **legs)
        else:
            route = _feed_connection(game, builder, obs, found["source"], port, entities, **extra)
        if not route.get("ok"):
            return {"ok": False, "reason": route.get("reason", "route_failed"), "item": port["item"]}
        routes.append(route)
        entities = merge_entities(entities, route["entities"])
        sources.append({"item": port["item"], "kind": found["kind"], "block": found["block"]})
        connection = {
            "item": port["item"],
            "source": found["source"]["position"],
            "destination": port["position"],
            "owner": owner,
        }
        if catalog is not None:
            # Declared claim on the source port (planned_furnaces.furnace_block_claims reads it).
            connection["demand_per_minute"] = round(input_demand(catalog, line, port["item"]), 3)
        connections.append(connection)
    return {
        "ok": True,
        "entities": entities,
        "routes": routes,
        "connections": connections,
        "sources": sources,
        "taps": taps["taps"],
        "route_taps": route_taps,
        **({"assisted_inputs": assisted} if assisted else {}),
        "ignored_units": ignored,
    }


def _feed_connection(game, builder, obs, source, port, entities, **extra):
    """Route a remote circuit supply around the bus end, keeping both legs outside the band."""
    if source.get("item") == "electronic-circuit":
        from .transport import bus_band, waypoint_connection

        band = bus_band(getattr(getattr(game, "cfg", None), "runtime_dir", None), obs["world_id"])
        if band and xy(source)[0] < band[0] and xy(port)[0] >= band[2]:
            mid = (band[0] + band[2]) // 2 + 0.5
            end = min((band[1] - 2.5, band[3] + 2.5), key=lambda y: abs(xy(source)[1] - y) + abs(xy(port)[1] - y))
            via = [(mid, end, 4)]
            if xy(port)[1] < band[1] and xy(source)[1] >= band[1]:
                # Clear the west-side smelting district before crossing north of the bus.
                via.insert(0, (band[0] - 45.5, band[1] - 5.5, 4))
            with remedy.applied({"route_relax": 2}):
                # Each leg already has its own waypoint escape. Skip combinatorial
                # jog enumeration and keep the checked fewest-turn fallback.
                return waypoint_connection(
                    game, builder, obs, source, port, entities, via=via, max_detour_ratio=3, skeleton_turns=3, **extra
                )
    return plan_connection(game, builder, obs, source, port, entities, **extra)


def _circuit_sites(obs, board, source, port, name):
    from .mine_trunk import tap_priorities
    from .production_sources import ROUTE_TAP_SITES

    item = port["item"]
    receiver = FEEDERS[item][1]
    block = board["blocks"][receiver]
    area = block["reserved_area"]
    belts = {xy(e): e["direction"] for e in block["entities"] if e["name"] == "transport-belt"}

    def outside(p):
        return not (area[0][0] <= p["x"] < area[1][0] and area[0][1] <= p["y"] < area[1][1])

    sites = []
    for tap in route_tap_sites(obs, source, item=item, name=name, limit=256):
        p = tap["remove"][0]
        splitter = tap["splitter"]
        other = {k: 2 * splitter["position"][k] - p[k] for k in ("x", "y")}
        if belts.get((p["x"], p["y"])) != splitter["direction"] or not all(
            map(outside, (p, other, tap["port"]["position"]))
        ):
            continue
        tap.update(serve="after", tapped_block=receiver)
        splitter.update(tap_priorities(tap))
        sites.append(tap)
    x, y = xy(port)
    facing = 8 if item == "advanced-circuit" and y >= area[1][1] else port["facing"]
    if item == "plastic-bar":
        # A branch facing back into the chemical plant cannot escape its
        # reservation. Exclude these before applying the candidate limit.
        from .routing import VECTORS

        areas = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]

        def clear(t):
            a, b = xy(t["port"])
            dx, dy = VECTORS[t["port"]["facing"]]
            return not any(
                left <= a + i * dx < right and top <= b + i * dy < bottom
                for (left, top), (right, bottom) in areas
                for i in (0, 1)
            )

        sites = [t for t in sites if clear(t)]
    ranked = sorted(
        sites,
        key=lambda t: (t["port"]["facing"] != facing, abs(x - xy(t["port"])[0]) + abs(y - xy(t["port"])[1])),
    )[:ROUTE_TAP_SITES]
    if item == "advanced-circuit":
        return sorted(ranked, key=lambda t: (abs(y - xy(t["port"])[1]), xy(t["port"])[0]))[:2]
    return ranked


def _tap_guide(source, destination):
    """Allow a long feed to skirt other rows across its narrow axis."""
    x, y = xy(source)
    u, v = xy(destination)
    dx, dy = abs(x - u), abs(y - v)
    # The default 1.35 detour permits a lateral excursion of 17.5% each way.
    # The transport planner drops a guide exceeding the native survey cap.
    margin = int((dx + dy) * 0.175)
    if margin <= 16:
        return None
    mx, my = (margin, 0) if dy > dx else (0, margin)
    return (min(x, u) - mx - 0.5, min(y, v) - my - 0.5, max(x, u) + mx + 0.5, max(y, v) + my + 0.5)


def _processor_leg(game, builder, obs, source, port, entities, via, **extra):
    from .transport import waypoint_connection

    with remedy.applied({"route_relax": 2}):
        return waypoint_connection(
            game, builder, obs, source, port, entities, via=via, max_detour_ratio=3, skeleton_turns=3, **extra
        )


def _steel_sites(obs, board, source, port, name):
    """Prefer a branch that can leave the existing steel run toward its consumer."""
    from .production_sources import ROUTE_TAP_SITES
    from .routing import VECTORS

    sites = route_tap_sites(obs, source, item="steel-plate", name=name, limit=512)
    areas = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]
    x, y = xy(port)

    def rank(tap):
        a, b = xy(tap["port"])
        dx, dy = VECTORS[tap["port"]["facing"]]
        blocked = any(
            left <= a + i * dx < right and top <= b + i * dy < bottom
            for (left, top), (right, bottom) in areas
            for i in range(4)
        )
        toward = (x - a) * dx + (y - b) * dy
        return blocked, toward <= 0, abs(x - a) + abs(y - b)

    return sorted(sites, key=rank)[:ROUTE_TAP_SITES]


def _route_tap(game, builder, obs, owner, found, port, entities, catalog, line, board=None, *, approach=None) -> dict:
    """A splitter tap on the taken port's route and the belt from its branch to ``port``.

    ``{"ok", "tap", "route", "connection"}`` or a failure naming the sites tried. Sites come from
    the observed route (``production_sources.route_tap_sites``); a site whose tiles meet this
    plan's entities is skipped; the first site with a clean route wins.
    """
    item = port["item"]
    if board and item in FEEDERS and found["tapped_connection"]["owner"] == FEEDERS[item][1]:
        target = port
        if approach and item == "advanced-circuit":
            # Rank by the northbound escape, not the distant receiver south of the bus.
            target = dict(port, position=approach.escape, facing=4)
        sites = _circuit_sites(obs, board, found["source"], target, f"{owner}:{item}")
    elif board and item == "steel-plate" and line["spec"]["product"] == PIERCING:
        sites = _steel_sites(obs, board, found["source"], port, f"{owner}:{item}")
    else:
        sites = route_tap_sites(obs, found["source"], item=item, name=f"{owner}:{item}")
    occupied = {xy(e) for e in entities}
    failures = []
    for tap in sites:
        if any(xy(p) in occupied for p in [tap["port"]] + [{"position": tap["splitter"]["position"]}]):
            failures.append("route_tap_site_meets_the_row")
            continue
        remote = item == "advanced-circuit" and xy(port)[1] < xy(tap["port"])[1] - 96
        if approach and item == "advanced-circuit":
            via = [approach.north]
            turns = {}
            if hasattr(approach, "red_exit_x"):
                turns["then_via"] = via
                via = [(approach.red_exit_x, xy(tap["port"])[1] - 10, 0)]
            route = _processor_leg(
                game,
                builder,
                obs,
                tap["port"],
                port,
                list(entities) + tap["entities"],
                via,
                ignored_units=tap["remove_units"],
                **turns,
            )
        else:
            with remedy.applied({"route_relax": 2}) if remote else nullcontext():
                route = plan_connection(
                    game,
                    builder,
                    obs,
                    tap["port"],
                    port,
                    list(entities) + tap["entities"],
                    ignored_units=tap["remove_units"],
                    **({"max_detour_ratio": 2.8} if remote else {}),
                    guide=_tap_guide(tap["port"], port),
                )
        if not route.get("ok"):
            failures.append(route.get("reason", "route_failed"))
            continue
        connection = {
            "item": item,
            "source": dict(tap["port"]["position"]),
            "destination": port["position"],
            "owner": owner,
            "tapped_connection": {k: found["tapped_connection"].get(k) for k in ("owner", "source", "destination")},
        }
        if catalog is not None:
            connection["demand_per_minute"] = round(input_demand(catalog, line, item), 3)
        tap["tapped_connection"] = connection["tapped_connection"]
        return {"ok": True, "tap": tap, "route": route, "connection": connection}
    return {
        "ok": False,
        "reason": "production_row_route_tap_unavailable",
        "item": item,
        "tapped_port": found["source"].get("position"),
        "sites": len(sites),
        "all_corridors_blocked": set(failures) == {"no_clean_trunk_corridor"},
        "failures": failures[-6:],
    }


def _candidate_design(design: dict, candidate: dict) -> dict:
    line = candidate["line"]
    out = dict(line, arguments=dict(design["arguments"], genome=candidate["genome"].to_dict()))
    if design.get("fluid_source"):
        out["fluid_source"] = design["fluid_source"]
    return out


def _no_mirror(t) -> bool:
    return t.mirror is None


def _foundation_furnaces(spec):
    """Size a single bank for 20 steel per foundation, up to eight furnaces."""
    import math

    if spec["product"] != "space-platform-foundation":
        return 0
    count = math.ceil(spec["rate_per_minute"] * 20 / 7.5)
    return count if 0 < count <= 8 else 0


def _choose(
    obs, catalog, site, design: dict, owner: str, returns_to_bus: bool, *, board=None, game=None
) -> tuple[list[dict], dict]:
    """Feasible options best first (probe: one allocation, best orientation) and the exploration choice."""
    from . import layout_selection as selection

    demand = design.get("demand") or selection.demand_for(design["spec"]["rate_per_minute"])
    config = design.get("layout_settings") or selection.Settings()
    options, infeasible = [], []
    for candidate in design["candidates"][: selection.PROBE_LIMIT]:
        size = footprint_size(candidate["line"])
        try:
            blocks = site.allocate_candidates(
                "production",
                size[0],
                size[1],
                name=owner,
                count=1,
                returns_to_bus=returns_to_bus,
                world_id=obs["world_id"],
            )
        except Exception:  # noqa: BLE001 - a candidate without a block is just infeasible
            blocks = []
        # A full production strip does not rule out a surveyed site beside a
        # dedicated feeder. Probe the same alternatives used by _place_one.
        product = design["spec"]["product"]
        if board and product == PIERCING:
            blocks = _magazine_blocks(site, obs, board, owner, size) or blocks
        if not blocks and board and game is not None and design.get("fluid_source"):
            blocks = _fluid_blocks(
                game,
                obs,
                catalog,
                site,
                _candidate_design(design, candidate),
                board=board,
                owner=owner,
                strip_full=True,
            )
        if (
            not blocks
            and board
            and not returns_to_bus
            and product in ("low-density-structure", "space-platform-foundation")
        ):
            blocks = _structure_blocks(
                site,
                obs,
                board,
                owner,
                size,
                [],
                assisted=getattr(game, "backend", None) == "assisted",
                product=product,
                steel_furnaces=_foundation_furnaces(candidate["line"]["spec"]),
            )
        if not blocks and board and returns_to_bus and product == "electronic-circuit":
            blocks = _circuit_blocks(site, obs, board, owner, size)
        if not blocks:
            infeasible.append({"variant": candidate["descriptor"]["id"], "reason": "no_allocation"})
            continue
        block = blocks[0]
        wants = block_wants(block, lambda plan: plan["inputs"], lambda plan: [_output_facing(plan)])
        build = builder_for(catalog, _candidate_design(design, candidate))
        placed = orientations(build, size, block.rect, wants, allowed=_no_mirror)
        if not placed:
            infeasible.append({"variant": candidate["descriptor"]["id"], "reason": "no_orientation"})
            continue
        options.append(selection.option(candidate, demand, placed[0].score))
    settle(site, obs["world_id"], owner, None)
    options = selection.ranked(options)
    seed = design.get("layout_seed", 0)
    index, pool = selection.choose([o["score"] for o in options], config, seed) if options else (0, 0)
    return options, {"index": index, "pool": pool, "config": config, "infeasible": infeasible}


def place_line(game, builder, obs, catalog, site, board, design: dict, *, owner: str, returns_to_bus: bool = False):
    """Allocate, orient, route, power and preflight one line; a state dict or a failure."""
    if site is None:
        return {"ok": False, "reason": "production_row_requires_site_service"}
    if not design.get("candidates"):
        return _place_one(game, builder, obs, catalog, site, board, design, owner=owner, returns_to_bus=returns_to_bus)
    from . import layout_selection as selection

    options, choice = _choose(obs, catalog, site, design, owner, returns_to_bus, board=board, game=game)
    if not options:
        return {"ok": False, "reason": "no_layout_candidate_fits_a_site", "infeasible": choice["infeasible"][-6:]}
    product = design.get("spec", {}).get("product")
    if product == "engine-unit" or (
        design.get("fluid_source") and product in ("electric-engine-unit", "processing-unit")
    ):
        if not owner.endswith(row_growth.SIBLING_SUFFIX) and choice["pool"] <= 1:
            options = _growth_at_rate(options, product)
    if (
        design.get("fluid_source") == "concrete-water"
        and getattr(game, "backend", None) == "assisted"
        and choice["pool"] <= 1
    ):
        from pathlib import Path

        if _brick_intake_failed(Path(game.cfg.runtime_dir), obs):
            # Leave approach space at the remaining shore without dropping the selected rate.
            options = _compact_at_rate(options)
    # Remedy ladder rung "layout:next_variant" (remedy.RELAXATIONS): start with the next ranked candidate.
    chosen = options[(choice["index"] + int(remedy.option("layout_rotate", 0) or 0)) % len(options)]
    order = [chosen] + [o for o in options if o is not chosen]
    processor = design.get("processor_probe")
    if processor is not None:
        variant, offset = processor
        variant %= len(order)
        order = [order[variant]]
    probe = remedy.option("ammo_layout_index")
    if probe is not None:
        # A background ammunition probe must yield to its foreground job.
        stride = _ammo_stride(product)
        index = (probe // stride) % len(order)
        order = [order[index]]
    tried = []
    result = None
    for option in order:
        candidate = _candidate_design(design, option["candidate"])
        if processor is not None:
            candidate = dict(candidate, processor_offset=offset)
        result = _place_one(
            game,
            builder,
            obs,
            catalog,
            site,
            board,
            candidate,
            owner=owner,
            returns_to_bus=returns_to_bus,
        )
        if result["ok"]:
            result["layout"] = selection.record(
                options,
                option,
                config=choice["config"],
                pool_size=choice["pool"],
                tick=obs.get("tick"),
                fallback_from=tried or None,
                library=design.get("layout_library"),
                library_skipped=design.get("layout_skipped") or None,
                infeasible=choice["infeasible"] or None,
            )
            return result
        tried.append({"variant": option["id"], "reason": result.get("reason")})
    if processor is not None:
        if result.pop("more_processor_sites", False):
            result["next_processor_probe"] = (variant, offset + 1)
        elif variant + 1 < len(options):
            result["next_processor_probe"] = (variant + 1, 0)
    if probe is not None:
        following = probe + 1 if result.pop("more_ammo_sites", False) else (index + 1) * stride
        result = dict(result, next_ammo_layout=following % (len(options) * stride))
    return dict(result, layout_failures=tried[-6:])


def _processor_approach(blue, header, band, limit):
    """Keep acid in reach and take the circuit feed around the end of a separating bus."""
    from types import SimpleNamespace

    x, y = header
    if (
        band
        and x < band[0] < band[2] <= blue[0][0]
        and band[1] <= y < band[3]
        and x + limit < blue[1][0]
        and y - band[1] < limit - 32
        and band[0] - x > 96
    ):
        # Keep acid west of the bus. Send the two circuit belts around the
        # north end on nested paths, leaving two chunks for head obstructions.
        return SimpleNamespace(
            origin=(x + 48, band[1] + 1.5),
            escape=dict(x=x, y=band[1] - 12.5),
            red_exit_x=blue[1][0] + 14.5,
            green_exit=(blue[1][0] + 6.5, blue[0][1] - 2.5, 4),
            north=(band[0] - 48.5, band[1] - 64.5, 12),
            green_north=(band[0] - 48.5, band[1] - 56.5, 12),
        )
    if band and x < band[0] and y > band[3] and blue[0][0] >= band[2] and y - (blue[1][1] + 2.5) > limit:
        # Leave room for the manifold, site survey offsets and the assembler header.
        # Red circuits clear the north end before turning south on the acid side.
        return SimpleNamespace(
            origin=(x - 20, y - limit + 42),
            escape=dict(x=x, y=band[1] - 12.5),
            north=(band[0] - 20.5, band[1] - 16.5, 12),
            south_x=x,
        )
    if not band or not (blue[1][1] < band[1] and y > band[3] and x > band[2] + 60 and x - (blue[0][0] - 1.5) > limit):
        return None
    return SimpleNamespace(
        origin=(x - 30, y + 32),
        escape=dict(x=x, y=blue[1][1] + 18.5),
        north=(x - 20, blue[1][1] - 5.5, 4),
        south_x=x - 60,
    )


def _east_processor(blue, header, band, facing, size):
    """Give the east-facing header a short approach outside the science district."""
    x, y = header
    w, h = size
    if band and facing == 4 and band[2] <= blue[0][0] and band[1] <= y < blue[0][1] and x - blue[1][0] >= 4 * w:
        return x + w + 6, y + 2 * h + 2
    return None


def _processing_origin(blue, header, band, limit):
    """Keep the consumer on the acid side when the blue row is beyond pipe reach."""
    near_blue = (blue[0][0] - 1.5, blue[1][1] + 2.5)
    x, y = header
    if band and y < band[1] and near_blue[1] - y > limit:
        # Keep a chunk clear of the bus head and leave room for the header escape.
        return (x + 21, min(band[1] - 31.5, y + limit // 2))
    return near_blue


def _growth_at_rate(options, product):
    """Keep the next expansion on the original feeds when space permits."""
    positions = {"engine-unit": 8, "electric-engine-unit": 4, "processing-unit": 2}[product]

    def priority(option):
        main = option["candidate"]["line"]["main"]
        slots = main["count"] + main.get("growth", {}).get("remaining_slots", 0)
        return -min(positions, slots)

    return _rank_at_rate(options, priority)


def _rank_at_rate(options, priority):
    options = list(options)
    rate = options[0]["candidate"]["line"]["rated_per_minute"]
    slots = [i for i, v in enumerate(options) if v["candidate"]["line"]["rated_per_minute"] == rate]
    ranked = sorted((options[i] for i in slots), key=priority)
    for i, option in zip(slots, ranked):
        options[i] = option
    return options


def _compact_at_rate(options):
    def area(option):
        width, height = footprint_size(option["candidate"]["line"])
        return width * height

    return _rank_at_rate(options, area)


def _brick_intake_failed(root, obs):
    """Try the existing intake after the secondary shore survey has failed in this world."""
    from .jobs import Ledger

    ledger = Ledger(root).data
    world = obs.get("world_id")
    return bool(
        world
        and ledger.get("world_id") == world
        and any(
            job.get("world_id") == world
            and job.get("capability") == "water_gathering"
            and job.get("parameters") == {"source_key": "brick-water"}
            and job.get("status") == "blocked"
            and job.get("reason") == "no_independent_resource_free_defended_water_intake"
            for job in ledger["jobs"].values()
        )
    )


def _fluid_blocks(game, obs, catalog, site, design, *, board=None, owner=None, strip_full=False):
    """Site a pipe-fed row near its outlet or a nearby dedicated belt. Bus taps need a district."""
    from pathlib import Path
    from types import SimpleNamespace

    from . import production_fluids
    from .block_sites import fluid_sites
    from .site.geometry import Rect

    inputs = design.get("inputs", [])
    fluids = [p for p in inputs if p.get("kind") == "fluid"]
    if not design.get("fluid_source") or len(fluids) != 1:
        return []
    product = design["spec"]["product"]
    found = production_fluids.source(
        Path(game.cfg.runtime_dir), obs, catalog, design["fluid_source"], fluids[0]["item"], product
    )
    if not found["ok"]:
        return []
    x, y = xy(found["source"])
    w, h = footprint_size(design)
    anchor = (x, y)
    preferred = (x + 6, y - h // 2)
    oil_approach = None
    if len(inputs) == 2:
        if not board:
            return []
        belt = next(p for p in inputs if p.get("kind") != "fluid")
        feed = resolve(board, product, belt["item"], owner=owner)
        if feed.get("kind") != "board_port":
            return []
        bx, by = xy(feed["source"])
        distance = abs(bx - x) + abs(by - y)
        if distance > 128:
            return []
        anchor = (bx, by)
        preferred = (bx + 6, by - h // 2)
        if product == "rocket-fuel" and x < bx and y + h < by and distance <= 64:
            # Keep a straight oil approach above the row and the solid fuel belt below.
            oil_approach = (preferred[0], y + 1)
        if distance > 64:
            # Keep the longer pipe on its own side of the dedicated belt.
            # Leave turning space for the belt before it enters the row.
            preferred = (bx - 2 * w if x < bx else bx + w, by - 3 * h if y < by else by + 2 * h)

    def probe(i, j):
        return {"reserved_area": [[i - 0.5, j - 0.5], [i + w - 0.5, j + h - 0.5]]}

    assisted = False
    approach = None
    south_concrete = False
    if (
        product == "concrete"
        and board
        and design.get("fluid_source") == "concrete-water"
        and (
            shore := production_fluids.source(Path(game.cfg.runtime_dir), obs, catalog, "brick-water", "water", product)
        ).get("ok")
    ):
        feed = resolve(board, product, "stone-brick", owner=owner)
        if feed.get("kind") != "board_port":
            return []
        bx, by = xy(feed["source"])
        # Balance the water and mine survey rectangles on a distant west shore.
        preferred = (bx - 55, by - 40) if bx - xy(shore["source"])[0] > 224 else (bx - 11, by - 68)
        # On an eastbound bus with the brick intake far beyond the kilns,
        # stay on the same side as the dedicated water and the mine's south exit.
        if board.get("shared_main_bus", {}).get("flow_direction") == 4 and x < bx < xy(shore["source"])[0] and y > by:
            preferred = (bx + 8, by + 54)
            south_concrete = True
        ore = resolve(board, product, "iron-ore", owner=owner)
        if (
            not south_concrete
            and getattr(game, "backend", None) == "assisted"
            and obs.get("technologies", {}).get("rocket-silo")
            and ore.get("kind") == "board_port"
            and all(abs(px - bx) > 192 for px in (x, xy(shore["source"])[0], xy(ore["source"])[0]))
        ):
            # Both intakes and the mine are remote, even on opposite sides of the kilns. Keep the
            # pipe short and deliver bulk materials to separate buffers.
            preferred = (x + 6, y - h // 2)
            south_concrete = True
            assisted = {"iron-ore": ore["block"], "stone-brick": feed["block"]}
    elif (
        product == "concrete"
        and board
        and design.get("fluid_source") == "concrete-water"
        and getattr(game, "backend", None) == "assisted"
        and _brick_intake_failed(Path(game.cfg.runtime_dir), obs)
    ):
        # The original water source was checked above. Keep its short pipe
        # and use the same paid paired deliveries as the remote kiln layout.
        assisted = {}
        for item in ("stone-brick", "iron-ore"):
            feed = resolve(board, product, item, owner=owner)
            if feed.get("kind") != "board_port" or not feed.get("block"):
                return []
            assisted[item] = feed["block"]
        south_concrete = True
    elif product == "electric-engine-unit" and board and getattr(game, "backend", None) == "assisted":
        if not all(
            k in board["blocks"] for k in ("production_row_engine-unit", "production_row_electronic-circuit__belt")
        ):
            return []
        engine = resolve(board, product, "engine-unit", owner=owner).get("source")
        if not engine:
            return []
        distance = sum(abs(v - t) for v, t in zip(xy(engine), anchor))
        if distance <= 320:
            from .transport import bus_band

            band = bus_band(game.cfg.runtime_dir, obs["world_id"])
            if not band or (distance <= 256 and not strip_full):
                return []
            ex, ey = xy(engine)
            x0, y0, x1, y1 = band
            if y1 - y0 > x1 - x0 and (x < x0 <= x1 <= ex or ex < x0 <= x1 <= x):
                preferred = (x + (-2 if x < x0 else 2) * w, y + 2 * h)
            elif strip_full and x1 - x0 >= y1 - y0 and (y < y0 <= y1 <= ey or ey < y0 <= y1 <= y):
                preferred = (x + 2 * w, y + (-2 if y < y0 else 2) * h)
            else:
                return []
            # Keep the cell on the lubricant side and survey beyond the old
            # district boundary, away from the bus and the refinery apron.
            left, top = int(preferred[0] - 0.5), int(preferred[1] - 0.5)
            site.refresh(Rect(left - 8, top - 6, left + w + 8, top + h + 8), obs["world_id"])
        assisted = True
    elif len(inputs) > 2:
        blue = (board or {}).get("blocks", {}).get("chemical_science_production", {}).get("reserved_area")
        if (
            product != "processing-unit"
            or not blue
            or any(
                resolve(board, product, p["item"], owner=owner).get("kind") not in ("board_port", ROUTE_TAP)
                for p in inputs
                if p.get("kind") != "fluid"
            )
        ):
            return []
        from .transport import bus_band

        band = bus_band(game.cfg.runtime_dir, obs["world_id"])
        limit = game.query("return {ok=true,limit=prototypes.utility_constants.default_pipeline_extent}")
        if not limit.get("ok"):
            return []
        approach = _processor_approach(blue, anchor, band, limit["limit"])
        preferred = approach.origin if approach else _processing_origin(blue, anchor, band, limit["limit"])
        if hasattr(approach, "green_exit"):
            from .block_sites import survey_fluid_window

            survey_fluid_window(site, obs, probe, preferred)
    blocks = []
    reserved = [
        block["reserved_area"]
        for block in (board or {}).get("blocks", {}).values()
        if isinstance(block, dict) and block.get("reserved_area")
    ]
    sites = list(fluid_sites(site, obs, probe, preferred, reserved=reserved))
    if product == "processing-unit" and len(inputs) > 2 and not approach:
        east = _east_processor(blue, anchor, band, found["source"].get("facing"), (w, h))
        if east:
            first = next(iter(fluid_sites(site, obs, probe, east, reserved=reserved)), None)
            if first is not None and first not in sites:
                sites.insert(0, first)
    if oil_approach and sites:
        first = min(sites, key=lambda p: abs(p[0] - oil_approach[0]) + abs(p[1] - oil_approach[1]))
        sites.insert(0, sites.pop(sites.index(first)))
    for i, j in sites:
        left, top = int(i - 0.5), int(j - 0.5)
        blocks.append(
            SimpleNamespace(
                name=None,
                rect=Rect(left, top, left + w, top + h),
                tap_rect=Rect(int(x - 0.5), int(y - 0.5), int(x + 0.5), int(y + 0.5)),
                input_side="",
                output_side="",
                output_point=(x + 2 * w, y),
                assisted_inputs=assisted,
                processor_approach=approach,
                south_concrete=south_concrete,
            )
        )
    return blocks


def _structure_blocks(
    site, obs, board, owner, size, blocks, *, assisted=False, product="low-density-structure", steel_furnaces=0
):
    """Site structures and platform foundations near their dedicated feeders."""
    import math

    foundation = product == "space-platform-foundation"
    bus = planned_tap.published(board, obs["world_id"])
    if (
        not bus
        or not hasattr(site, "world")
        or resolve(board, product, "copper-plate", owner=owner).get("kind") != "planned_bus_tap"
    ):
        return blocks
    view = planned_tap.BusView(bus)
    sources = []
    feeds = ("steel-plate",) if foundation else ("steel-plate", "plastic-bar")
    for item in feeds:
        feed = resolve(board, product, item, owner=owner)
        if feed.get("kind") != ROUTE_TAP:
            return blocks
        x, y = xy(feed["source"])
        sources.append(view.bus.local_tile(math.floor(x), math.floor(y)))
    split = (
        assisted
        and obs.get("technologies", {}).get("rocket-silo")
        and (min(v for _, v in sources) < -view.bus.half and max(v for _, v in sources) >= view.bus.half)
    )
    if split:
        # Plastic demand exceeds steel demand. Keep the higher-volume feeds on belts.
        sources = sources[1:]
    if all(offset < -view.bus.half for _, offset in sources):
        side, sign = "left", -1
    elif all(offset >= view.bus.half for _, offset in sources):
        side, sign = "right", 1
    else:
        return blocks
    if not foundation and not split and any(b.side == side for b in blocks):
        return sorted(blocks, key=lambda b: b.side != side)
    if (
        foundation
        and steel_furnaces
        and obs.get("enabled_recipes", {}).get("electric-furnace")
        and resolve(board, product, "iron-plate", owner=owner).get("kind") == "planned_bus_tap"
    ):
        # A splitter inside the existing engine row cannot export a new port.
        # When every branch is reserved, source iron and copper together instead.
        areas = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]
        taps = route_tap_sites(obs, feed["source"], item="steel-plate", name=f"{owner}:steel-plate")
        if all(
            any(a[0][0] <= x < a[1][0] and a[0][1] <= y < a[1][1] for a in areas)
            for x, y in (xy(t["port"]) for t in taps)
        ):
            length = size[1] if view.facing in (0, 8) else size[0]
            anchor = view.bus.length // 2 + length // 2
            local = _nearby_blocks(site, obs, board, size, view, side, sign, anchor, False)
            for block in local:
                block.local_steel = steel_furnaces
            if local:
                return local
    nearby = _nearby_blocks(site, obs, board, size, view, side, sign, sources[0][0], split)
    # An existing district slot can be on the same side but beyond the
    # reachable steel branch. Retain it after the short foundation routes.
    return nearby + list(blocks) if foundation else nearby or blocks


def _magazine_blocks(site, obs, board, owner, size):
    """Keep the dedicated magazine belt on its own side of the copper bus."""
    import math

    bus = planned_tap.published(board, obs["world_id"])
    if not bus or not hasattr(site, "world"):
        return []
    feed = resolve(board, PIERCING, "firearm-magazine", owner=owner)
    if feed.get("kind") not in ("board_port", ROUTE_TAP):
        return []
    view = planned_tap.BusView(bus)
    x, y = xy(feed["source"])
    anchor, offset = view.bus.local_tile(math.floor(x), math.floor(y))
    if offset < -view.bus.half:
        side, sign = "left", -1
    elif offset >= view.bus.half:
        side, sign = "right", 1
    else:
        return []
    return _nearby_blocks(site, obs, board, size, view, side, sign, anchor, False)


def _circuit_blocks(site, obs, board, owner, size):
    """When the district is full, look outside it for a two-tap circuit line."""
    if not hasattr(site, "world"):
        return []
    bus = planned_tap.published(board, obs["world_id"])
    if not bus or any(
        resolve(board, "electronic-circuit", item, owner=owner).get("kind") != "planned_bus_tap"
        for item in ("iron-plate", "copper-plate")
    ):
        return []
    view = planned_tap.BusView(bus)
    return [
        block
        for side, sign in (("left", -1), ("right", 1))
        for block in _nearby_blocks(site, obs, board, size, view, side, sign, view.bus.length // 2, False)
    ]


def _nearby_blocks(site, obs, board, size, view, side, sign, anchor, split):
    """Probe beyond the production strip. _place_one checks routes, power and native placement."""
    import math
    from types import SimpleNamespace

    from .site.geometry import Rect
    from .site.worldmap import UnsurveyedError

    world = site.world(obs["world_id"])
    occupied = {xy(m) for m in obs["entities"]}
    areas = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]
    w, h = size
    length, depth = (h, w) if view.facing in (0, 8) else (w, h)
    center = anchor - length // 2
    edge = view.bus.half if sign > 0 else -view.bus.half - 1
    step = max(2, depth // 4)
    candidates = sorted(
        (abs(row - center) + dist, row, dist)
        for row in range(0, view.bus.length - length + 1, 4)
        if abs(row - center) <= 64
        for dist in range(step, 81, step)
    )
    nearby = []
    for _, row, dist in candidates:
        near = edge + sign * dist
        corners = [view.world(row, near), view.world(row + length - 1, near + sign * (depth - 1))]
        x, y = (math.floor(min(c[k] for c in corners)) for k in ("x", "y"))
        if any(overlap([[x, y], [x + w, y + h]], area) for area in areas):
            continue
        if any((i + 0.5, j + 0.5) in occupied for i in range(x, x + w) for j in range(y, y + h)):
            continue
        try:
            free = world.free_rect(x, y, x + w, y + h)
        except UnsurveyedError:
            continue
        if not free.free or free.resources:
            continue
        tap = view.world(row + length // 2, edge)
        u, v = math.floor(tap["x"]), math.floor(tap["y"])
        nearby.append(
            SimpleNamespace(
                name=None,
                side=side,
                split_feeds=bool(split),
                along0=row,
                along1=row + length,
                rect=Rect(x, y, x + w, y + h),
                tap_rect=Rect(u, v, u + 1, v + 1),
                input_side="",
                output_side="",
                output_point=(x + w, y + h),
            )
        )
        if len(nearby) >= 2:
            break
    return nearby


def _place_one(game, builder, obs, catalog, site, board, design: dict, *, owner: str, returns_to_bus: bool = False):
    """``place_line`` for one canonical line (module doc)."""
    product = design["spec"]["product"]
    size = footprint_size(design)
    try:
        blocks = _fluid_blocks(game, obs, catalog, site, design, board=board, owner=owner) or site.allocate_candidates(
            "production",
            size[0],
            size[1],
            name=owner,
            count=CANDIDATES,
            returns_to_bus=returns_to_bus,
            world_id=obs["world_id"],
        )
    except Exception as exc:  # noqa: BLE001 - the allocator reports, never crashes the job
        return {"ok": False, "reason": "production_row_site_allocation_failed", "detail": str(exc)[:200]}
    if product == PIERCING:
        blocks = _magazine_blocks(site, obs, board, owner, size) + list(blocks)
    if not blocks and product == "electric-engine-unit":
        blocks = _fluid_blocks(game, obs, catalog, site, design, board=board, owner=owner, strip_full=True)
    if not blocks and product == "electronic-circuit" and returns_to_bus:
        blocks = _circuit_blocks(site, obs, board, owner, size)
    if product in ("low-density-structure", "space-platform-foundation") and not returns_to_bus:
        blocks = _structure_blocks(
            site,
            obs,
            board,
            owner,
            size,
            blocks,
            assisted=getattr(game, "backend", None) == "assisted",
            product=product,
            steel_furnaces=_foundation_furnaces(design["spec"]),
        )
    build = builder_for(catalog, design)
    failures = []
    keepouts = foreign_keepouts(builder, obs, board, owner)
    probe = remedy.option("ammo_layout_index")
    more_sites = False
    more_processors = False
    if "processor_offset" in design:
        offset = design["processor_offset"]
        more_processors = offset + 1 < len(blocks)
        blocks = blocks[offset : offset + 1]
    if probe is not None:
        offset = probe % _ammo_stride(product)
        more_sites = offset + 1 < len(blocks)
        blocks = blocks[offset : offset + 1]
    for block in blocks:
        wants = block_wants(block, lambda plan: plan["inputs"], lambda plan: [_output_facing(plan)])
        placements = orientations(build, size, block.rect, wants, allowed=lambda t: t.mirror is None)[:2]
        if product == PIERCING and block.name is None:
            view = planned_tap.BusView(board["shared_main_bus"])
            outward = planned_tap._outward(view.bus, 1 if block.side == "right" else -1)
            placements = sorted(placements, key=lambda p: sum(q["facing"] != outward for q in p.plan["inputs"]))
        if product == "processing-unit":
            placements = sorted(
                placements,
                key=lambda p: (
                    not any(port["item"] == "advanced-circuit" and port["facing"] == 12 for port in p.plan["inputs"])
                ),
            )
        for placement in placements:
            line = placement.plan
            findings = audit_line(catalog, line)
            if findings:
                failures.append({"allocation": block.name, "reason": "turned_line_audit_failed", "audit": findings})
                continue
            if any(
                overlap(line["reserved_area"], b["reserved_area"])
                for b in board.get("blocks", {}).values()
                if isinstance(b, dict) and "reserved_area" in b
            ):
                failures.append({"allocation": block.name, "reason": "board_reservation_overlap"})
                continue
            feeder = []
            external = line
            if getattr(block, "assisted_inputs", False):
                from .electric_engine_supply import buffers, paired_buffers

                routed = paired_buffers(line, block.assisted_inputs) if product == "concrete" else buffers(line)
                if not routed:
                    continue
                area = [list(q) for q in line["reserved_area"]]
                for feed in routed["assisted_inputs"].values():
                    for axis, value in enumerate(xy(feed["chest"])):
                        area[0][axis] = min(area[0][axis], value - 0.5)
                        area[1][axis] = max(area[1][axis], value + 0.5)
                if any(overlap(area, b["reserved_area"]) for b in board["blocks"].values() if b.get("reserved_area")):
                    continue
            else:
                area = line["reserved_area"]
                if (
                    (product == "piercing-rounds-magazine" or getattr(block, "local_steel", False))
                    and obs.get("enabled_recipes", {}).get("electric-furnace")
                    and line["spec"]["rate_per_minute"] <= 15
                    and resolve(board, product, "steel-plate", owner=owner).get("kind") == ROUTE_TAP
                ):
                    from .magazine_logistics import local_steel

                    steel = next((p for p in line["inputs"] if p["item"] == "steel-plate"), None)
                    if steel:
                        external, feeder = local_steel(line, steel, furnaces=getattr(block, "local_steel", 1))
                        tiles = builder._occupied_by_plan(feeder)
                        area = [list(q) for q in area]
                        for tile in tiles:
                            for axis, value in enumerate(tile):
                                area[0][axis] = min(area[0][axis], value - 0.5)
                                area[1][axis] = max(area[1][axis], value + 0.5)
                        if any(
                            overlap(area, b["reserved_area"])
                            for b in board["blocks"].values()
                            if b.get("reserved_area")
                        ):
                            continue
                routed = _routes(game, builder, obs, board, external, owner, product, block, catalog)
            if not routed["ok"]:
                failures.append({"allocation": block.name, **routed})
                continue
            fluid = _fluid_route(
                game,
                builder,
                obs,
                catalog,
                line,
                routed["entities"],
                design,
                product,
                dedicated=getattr(block, "south_concrete", False),
            )
            if not fluid["ok"]:
                failures.append({"allocation": block.name, **fluid})
                continue
            routed["entities"] = merge_entities(routed["entities"], fluid.get("entities", []))
            intrusions = adapter_intrusions(catalog, line, routed["entities"])
            if intrusions:
                failures.append({"allocation": block.name, "reason": "lane_merge_fed_by_route", "audit": intrusions})
                continue
            groups = rows(line)
            if feeder:
                groups = groups + [{"entities": feeder}]
            power = connect_power_groups(game, builder, obs, groups, routed["entities"] + keepouts)
            if not power.get("ok"):
                failures.append({"allocation": block.name, "reason": power.get("reason", "power_failed")})
                continue
            entities = merge_entities(routed["entities"], power["entities"])
            check = preflight(game, builder, obs, entities, ignored_units=routed["ignored_units"])
            if not check.get("ok"):
                failures.append({"allocation": block.name, "reason": check.get("reason", "preflight_failed")})
                continue
            obstacles = {(e["name"], *xy(e)): e for r in routed["routes"] + [check] for e in r["clear_obstacles"]}
            plan = _plan(
                entities,
                external["inputs"] + [line["output"]],
                reserved_area=area,
                underground_pairs=[pair for r in routed["routes"] for pair in r.get("underground_pairs", [])]
                + planned_tap.tap_pairs(routed["taps"]),
                fluid_underground_pairs=deepcopy(fluid.get("underground_pairs", [])),
                preserved_fluid_crossings=deepcopy(fluid.get("preserved_fluid_crossings", [])),
                owned_fluid_crossings=deepcopy(fluid.get("owned_fluid_crossings", [])),
                clear_obstacles=list(obstacles.values()),
                clearance_world_id=obs["world_id"],
                layout_policy=LAYOUT_POLICY,
                recipe=design["spec"]["recipe"],
                product=product,
            )
            if routed.get("assisted_inputs"):
                plan["assisted_inputs"] = routed["assisted_inputs"]
            if getattr(block, "local_steel", 0):
                plan["local_steel_per_minute"] = block.local_steel * 7.5
            settle(site, obs["world_id"], owner, block.name)
            return {
                "ok": True,
                "allocation": block.name,
                "transform": placement.transform.to_dict(),
                "line": line,
                "canonical": apply_transform(placement.transform.inverse(), line),
                "plan": plan,
                "connections": routed["connections"],
                "sources": routed["sources"],
                "taps": routed["taps"],
                "route_taps": routed.get("route_taps", []),
                "route_metrics": [r.get("route_metrics") for r in routed["routes"]],
                "fluid_handoff": fluid.get("handoff"),
            }
    settle(site, obs["world_id"], owner, None)
    return {
        "ok": False,
        "reason": "no_production_row_site_with_complete_connections",
        "candidates": len(blocks),
        "failures": failures[-6:],
        **({"more_ammo_sites": True} if more_sites else {}),
        **({"more_processor_sites": True} if more_processors else {}),
    }


def _fluid_route(game, builder, obs, catalog, line, entities, design, product, *, dedicated=False) -> dict:
    """The typed pipe route of a fluid row's header port (``production_fluids``); ``{"ok": True}`` without one."""
    from pathlib import Path

    from . import production_fluids

    ports = [p for p in line["inputs"] if p.get("kind") == "fluid"]
    if not ports:
        return {"ok": True}
    root = Path(game.cfg.runtime_dir)
    found = production_fluids.source(root, obs, catalog, design.get("fluid_source"), ports[0]["item"], product)
    if product == "concrete" and design.get("fluid_source") == "concrete-water" and not dedicated:
        local = production_fluids.source(root, obs, catalog, "brick-water", ports[0]["item"], product)
        if local["ok"]:
            found = local
    if not found["ok"]:
        return found
    if product == "processing-unit" or dedicated:
        with remedy.applied({"route_relax": 2}):
            return production_fluids.route(game, builder, obs, line, entities, ports[0], found["source"])
    return production_fluids.route(game, builder, obs, line, entities, ports[0], found["source"])


def turned(state: dict, canonical: dict) -> dict:
    """``canonical`` (an extended canonical line) turned like the placed line."""
    from .site.transform import Transform

    return apply_transform(Transform.from_dict(state["transform"]), canonical)
