"""Remote smelting block: plates made at another ore patch when the home patch can grow no more.

When the plate's ore cannot grow at home (the home patch has no bank site left, or a new
module's ore cannot be routed to the district) the factory grows by itself at the next
patch: one mining block on that patch, a furnace block beside it, and the plates onto the
planned bus (owner rules: plate supply short -> the factory grows; build the permanent
factory; one mining block per patch; trees never move a site).

Pieces (each reuses the shared planner; nothing has fixed coordinates):

* **Patch** (:func:`choose_patches`): the site plan's other patches of the ore, nearest the
  plan start first, each judged by its ore against the block's planned draw: a patch whose
  ore lasts less than ``MIN_LIFE_MINUTES`` at the planned rate, or farther than
  ``MAX_PATCH_DISTANCE``, is refused with that reason (receipt ``patches``).
* **Bank**: ``outposts.MiningOutposts.prepare_on_patch`` (the policy bank, every side of the
  patch, its own power bridge); its output port feeds the furnace block's raw port.
* **Furnace block**: ``planned_furnaces.furnace_block`` (paired bank, reserved growth slots,
  flow-model feed head) on a free site of the site service's surveyed map near the bank's
  port (``site.candidates.free_sites``, trees allowed), turned with ``site.fit.orientations``
  so the raw port faces the bank port, the coal port the coal source and the product port
  the bus feed.
* **Plates**: a *feed* on the built bus trunk of the plate (``planned_tap.feed_layout``),
  nearest the bus head first so every tap of the lane is downstream; the product route
  ends at the feed's port outside the band. The feed is recorded in the bus state with its
  ``supply_per_minute`` and cut over last (``planned_tap.cutover``).
* **Coal**: a splitter tap on a coal patch bank's output trunk (``mine_trunk.plan_tap``,
  demand recorded in ``mine-trunks.json`` so the coal bank grows for it), else a free board
  coal port.
* **Power**: the bank's own bridge; the block's inserter pole by ``power_grid.plan_connection``.

Phases (state ``remote-smelting-<ore>.json``): planned (saved before anything is built and
published on the board), bank, block (furnaces, routes, power), coal tap, bus feed, verified
(the ``planned_furnaces`` production proof plus both cut-overs standing).
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from factorio_agent.core.deterministic_builder import _plan
from factorio_agent.core.deterministic_state import _atomic_json

from . import mine_trunk, pipe_bridge, planned_tap, remedy
from .board import blocks_without_bus, hardware_conflicts, planned_unbuilt_hardware, surface_conflict
from .planned_furnaces import (
    GEOMETRY,
    LAYOUT_POLICY as FURNACE_POLICY,
    SLOTS,
    LENGTH,
    Kind,
    PlannedFurnaces,
    furnace_block,
    head_bandwidth,
    head_choice,
    _connection,
    _route_failure,
)
from .planning import overlap
from .power_grid import branch_connection
from .production_sources import free_board_ports
from .smelting import BANK_DEPTH, RESERVED_TILE, growth_keepouts, merge_entities
from .steel_production import smelting_rates
from .transport import VECTORS, underground_proof, xy

PLATES = {"iron-ore": "iron-plate", "copper-ore": "copper-plate"}
CAPABILITY = "remote_smelting"
OWNER_PREFIX = "remote_smelting:"
LAYOUT_POLICY = "remote-smelting-block-v1"
MIN_LIFE_MINUTES = 240  # a patch whose ore feeds the planned bank for less is refused
MAX_PATCH_DISTANCE = 400  # tiles from the plan start (the plan surveys about this far)
MAX_PATCHES = 2  # accepted patches tried per prepare
MAX_DRILLS = 8
BANK_COUNTS_TRIED = 3  # drill counts asked per patch (pairs, down from the ask)
SITES = 3  # free furnace sites tried per orientation size
ALLOCATIONS = 3  # district blocks along the bus tried
FEED_ROWS = 4  # bus feed rows planned per side
ORIENTATIONS = 2  # best turns tried per site
FEEDS = 2  # bus feed rows routed per placement (nearest the block's product port first)
COAL_SOURCES = 2
SITE_STEP = 2
DRILL_RATE_LUA = (
    'return {rate=prototypes.entity["electric-mining-drill"].mining_speed*60/prototypes.entity[%s]'
    ".mineable_properties.mining_time}"
)
# Wait-vs-spend: actor seconds per planned entity and per tile of travel (throughput_growth's scale).
SECONDS_PER_ENTITY = 1.5

FEED_WITNESS = r"""
local function remote_delivery(x)
 local split=s.find_entity("splitter",x.position)
 local branch=s.find_entity("transport-belt",x.branch)
 if not split or not branch or split.force~=f or branch.force~=f or split.unit_number~=x.unit
  or branch.unit_number~=x.branch_unit or branch.direction~=x.direction or split.direction~=x.direction
  or split.splitter_input_priority~="none" or split.splitter_output_priority~=x.priority or split.splitter_filter then
  return failure("remote_splitter_changed")
 end
 local outputs=split.belt_neighbours.outputs
 local trunk=outputs[1]
 if #outputs~=1 or not trunk or trunk.force~=f or math.abs(trunk.position.x-x.out.x)>0.51
  or math.abs(trunk.position.y-x.out.y)>0.51 then return failure("remote_trunk_disconnected")end
 local function count(line)
  local n=0
  for _,stack in pairs(line.get_contents())do
   if stack.name~=x.product then return -1 end
   n=n+stack.count
  end
  return n
 end
 local received=0
 for i=1,2 do
  local inlet=branch.get_transport_line(i)
  local lines=inlet.output_lines
  if #lines~=1 or lines[1].owner~=split then return failure("remote_branch_disconnected")end
  local n=count(lines[1])
  if n<0 or count(inlet)<0 then return failure("remote_branch_contaminated")end
  received=received+n
 end
 local on_trunk=0
 for i=1,2 do
  local n=count(trunk.get_transport_line(i))
  if n<0 then return failure("remote_trunk_contaminated")end
  on_trunk=on_trunk+n
 end
 return success{tick=game.tick,unit=x.unit,branch=x.branch_unit,trunk=trunk.unit_number,
  product=x.product,received=received,on_trunk=on_trunk}
end
"""


def feed_witness(game, obs, feed, product):
    """Inspect only the splitter lines fed from the remote side of the junction."""
    splitter = feed["splitter"]
    direction = splitter["direction"]
    dx, dy = VECTORS[direction]
    x, y = xy(splitter)
    trunk = feed["remove"][0]
    branch = (2 * x - trunk["x"] - dx, 2 * y - trunk["y"] - dy)
    live = {(e["name"], *xy(e)): e.get("unit_number") for e in obs["entities"] if e.get("position")}
    unit = live.get(("splitter", x, y))
    arm = live.get(("transport-belt", *branch))
    if not unit or not arm or not underground_proof(obs, feed):
        return dict(ok=False, reason="remote_feed_identity_or_crossing_missing")
    args = dict(
        position=splitter["position"],
        direction=direction,
        unit=unit,
        priority=splitter["splitter_output_priority"],
        product=product,
        branch=dict(x=branch[0], y=branch[1]),
        branch_unit=arm,
        out=dict(x=trunk["x"] + dx, y=trunk["y"] + dy),
    )
    payload = json.dumps(json.dumps(args, separators=(",", ":")))
    return game.query(FEED_WITNESS + "return remote_delivery(helpers.json_to_table(" + payload + "))")


def owner(resource: str) -> str:
    return OWNER_PREFIX + resource


def bank_block(resource: str) -> str:
    return OWNER_PREFIX + resource + ":bank"


def state_file(resource: str) -> str:
    return "remote-smelting-%s.json" % resource


def validate_parameters(parameters) -> None:
    if not isinstance(parameters, dict) or set(parameters) - {"resource", "rate_per_minute", "retrofit"}:
        raise ValueError("remote_smelting takes resource, rate_per_minute and optional retrofit")
    if "retrofit" in parameters and parameters["retrofit"] is not True:
        raise ValueError("remote furnace retrofit must be true")
    if parameters.get("resource") not in PLATES:
        raise ValueError("remote_smelting resource must be one of " + ", ".join(sorted(PLATES)))
    rate = parameters.get("rate_per_minute")
    if type(rate) not in (int, float) or not math.isfinite(rate) or not 0 < rate <= 960:
        raise ValueError("remote_smelting rate_per_minute must be in (0, 960]")


# ----- patch rule (pure) ----------------------------------------------------------------
def choose_patches(patches, rate_per_minute: float, *, min_life=MIN_LIFE_MINUTES, max_distance=MAX_PATCH_DISTANCE):
    """``(accepted, rows)``: patches whose ore lasts and that lie within reach, nearest first.

    ``patches`` are ``mining_site.other_patches`` rows (``amount``, ``distance``). Life is the
    patch's ore over the block's planned ore draw; the nearest acceptable patch wins (its
    belts, poles and walking are the cheapest), a larger amount breaks ties. ``rows`` is the
    receipt: every patch with its life, distance and verdict.
    """
    rows, accepted = [], []
    for p in sorted(patches, key=lambda p: (p.get("distance", math.inf), -(p.get("amount") or 0))):
        amount = p.get("amount")
        life = (amount / rate_per_minute) if isinstance(amount, (int, float)) and rate_per_minute > 0 else None
        row = {
            "centroid": [round(c, 1) for c in p["centroid"]],
            "distance": round(p.get("distance", math.inf), 1),
            "amount": amount,
            "life_minutes": None if life is None else round(life),
        }
        if p.get("distance", math.inf) > max_distance:
            row["verdict"] = "beyond_reach"
        elif life is None or life < min_life:
            row["verdict"] = "ore_too_short_lived"
        else:
            row["verdict"] = "accepted"
            accepted.append(p)
        rows.append(row)
    return accepted, rows


def wait_vs_spend(plan_entities: int, route_tiles: int, *, distance: float) -> dict:
    """Receipt: the block's one-off actor cost against the wait it replaces (no home growth: unbounded)."""
    seconds = plan_entities * SECONDS_PER_ENTITY + 2 * distance / 8.9  # build + a round trip at running speed
    return {
        "wait_seconds": None,
        "wait_reason": "home patch has no growth: without this block the plate deficit stays",
        "spend_seconds": round(seconds),
        "entities": plan_entities,
        "route_tiles": route_tiles,
        "rule": "spend when the wait is unbounded",
    }


def failure_needs(failures, resource: str, product: str) -> dict:
    """``plan_needs`` of a prepare that found no block: the stage that failed most precisely.

    A feed blocked by standing hardware names that hardware (``preflight``: the change is to bridge
    or move it); a route failure names the item (``route``); else no site fitted (``site``)."""
    from . import plan_needs

    reasons = Counter(str(f.get("reason")) for f in failures)
    feed = next((f for f in failures if f.get("reason") == "no_bus_feed_row_for_remote_plates"), None)
    if feed is not None:
        rows = feed.get("feeds") or {}
        top = max(rows, key=lambda k: rows[k].get("count", 0)) if rows else "no_feed_row_on_the_bank_side"
        blockers = (rows.get(top) or {}).get("blockers") or []
        names = ", ".join(sorted({b["entity"] for b in blockers})) or "planned hardware"
        return plan_needs.make(
            "preflight",
            top,
            item=product,
            blockers=blockers,
            rejected_by={k: v.get("count", 0) for k, v in rows.items()},
            change="the %s feed rows on the %s side of the bus are covered by %s: bridge it "
            "(a pipe under a pipe-to-ground pair) or free one feed row" % (product, feed.get("side"), names),
        )
    routed = [f for f in failures if f.get("item")]
    if routed:
        item = Counter(f["item"] for f in routed).most_common(1)[0][0]
        return plan_needs.make(
            "route",
            "remote_smelting_%s_route_failed" % item.replace("-", "_"),
            item=item,
            rejected_by=dict(reasons),
            tried=len(failures),
            change="a %s corridor between the remote %s block and its %s"
            % (item, resource, "bus feed" if item == product else "source"),
        )
    return plan_needs.make(
        "site",
        "no_remote_smelting_block_with_complete_connections",
        item=product,
        rejected_by=dict(reasons),
        tried=len(failures),
        change="a free furnace site beside a remote %s bank with routes to coal and the bus" % resource,
    )


def _feed_hardware(feed) -> list:
    """The feed's entities plus its pipe bridge's pair (built at cut-over, not by the block plan)."""
    return list(feed["entities"]) + list((feed.get("pipe_bridge") or {}).get("add", []))


def _feed_units(feed) -> tuple:
    """Units the feed replaces: the trunk belts, and the bridged pipes."""
    return tuple(feed["remove_units"]) + tuple(
        e["unit_number"] for e in (feed.get("pipe_bridge") or {}).get("remove", [])
    )


def _rect_area(rect) -> list:
    return [[rect.x0, rect.y0], [rect.x1, rect.y1]]


def _point(port) -> tuple:
    p = port["position"] if "position" in port else port
    return (p["x"], p["y"])


def _distance(a, b) -> float:
    a, b = _point(a), _point(b)
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _bus_side(view, point) -> str:
    """``right`` or ``left``: the side of the bus band ``point`` lies on (bus-local lateral)."""
    lateral = view.bus.local_tile(math.floor(_point(point)[0]), math.floor(_point(point)[1]))[1]
    return "right" if lateral >= 0 else "left"


def rank_patch_feeds(bus, patches, feeds, stations, product, target):
    """Prefer the nearest patch whose side can relieve the requested downstream load."""
    from .throughput_growth import continuous_tap, routed_feed_supply

    view = planned_tap.BusView(bus)
    current = routed_feed_supply(stations, product)
    best = {}
    scored = []
    for row in feeds:
        proposed = dict(row, kind="planned_feed", built=True, supply_per_minute=target)
        gain = round(max(0, routed_feed_supply([*stations, proposed], product) - current), 3)
        best[row["side"]] = max(best.get(row["side"], 0), gain)
        scored.append(dict(row, downstream_per_minute=gain))

    def priority(patch):
        x, y = patch["centroid"]
        return -best.get(_bus_side(view, dict(x=x, y=y)), 0)

    if any(continuous_tap(s, product) and (s.get("demand_per_minute") or 0) > 0 for s in stations):
        scored = [row for row in scored if row["downstream_per_minute"] > 0]
    return sorted(patches, key=priority), scored


def feed_capacity(rates, ore_rate):
    output = float(rates["product_per_minute"])
    return round(min(output, ore_rate * output / rates["raw_per_minute"]), 3)


def remote_furnace_rates(catalog, kind, ore_rate, obs):
    """Size paired rows to installed mining. Spend steel only for additional output or stocked furnaces."""

    def sized(name):
        pair = smelting_rates(catalog, kind.raw, kind.product, 2, name)
        rows = max(1, min(SLOTS, math.ceil(ore_rate / pair["raw_per_minute"] - 1e-9)))
        return dict(smelting_rates(catalog, kind.raw, kind.product, 2 * rows, name), furnace_name=name)

    stone = sized("stone-furnace")
    name = "steel-furnace"
    if not (obs.get("enabled_recipes") or {}).get(name):
        return stone
    try:
        steel = sized(name)
        inventory = obs.get("inventory") or {}
        missing = max(0, steel["furnace_count"] - inventory.get(name, 0))
        if missing:
            if feed_capacity(steel, ore_rate) <= feed_capacity(stone, ore_rate):
                return stone
            ingredients = catalog.recipes[name]["ingredients"]
            if not ingredients or any(
                i.get("type", "item") != "item" or inventory.get(i["name"], 0) < missing * i["amount"]
                for i in ingredients
            ):
                return stone
        return steel
    except (KeyError, TypeError, ValueError):
        return stone


def remote_connection(game, builder, obs, source, destination, reserved, **options):
    """Route around deep bus districts or split oversized fuel surveys across the diagonal."""
    from .routing import LONG_ROUTE_DISTANCE, LONG_ROUTE_TURNS
    from .transport import plan_connection, waypoint_connection

    direct = plan_connection(game, builder, obs, source, destination, reserved, **options)
    if (
        direct.get("reason") == "no_clean_trunk_corridor"
        and source.get("item") in PLATES.values()
        and options.get("guide") is None
        and options.get("max_detour_ratio") is None
    ):
        # A production district can extend well beyond the usual 16-tile
        # margin. Spend at most half the direct distance on the round trip
        # out from the inlet, on its approach side only.
        x, y = xy(destination)
        sx, sy = xy(source)
        vx, vy = VECTORS[destination["facing"]]
        distance = abs(x - sx) + abs(y - sy)
        reach = math.floor(distance / 4)
        approach = max(0, (x - sx) * vx + (y - sy) * vy)
        if distance >= LONG_ROUTE_DISTANCE and reach > 16 + approach:
            gx, gy = math.floor(x - reach * vx), math.floor(y - reach * vy)
            widened = dict(options, guide=(gx, gy, gx + 1, gy + 1), max_detour_ratio=1.5)
            bypass = plan_connection(game, builder, obs, source, destination, reserved, **widened)
            if bypass.get("ok") and bypass["route_metrics"]["detour_ratio"] <= 1.5:
                return bypass
            return direct
    if direct.get("reason") != "belt_corridor_survey_budget_exceeded" or source.get("item") != "coal":
        return direct
    x, y = xy(source)
    dx, dy = xy(destination)[0] - x, xy(destination)[1] - y
    # Move most of the way across the destination's approach axis first.
    # The two narrow rectangles then cover much less than a diagonal box.
    via = []
    vertical = destination["facing"] in (0, 8)
    for north_south in (vertical, not vertical):
        if not (dy if north_south else dx):
            continue
        fx, fy = (0.75, 0.25) if north_south else (0.25, 0.75)
        facing = (8 if dy > 0 else 0) if north_south else (4 if dx > 0 else 12)
        via.append((math.floor(x + fx * dx) + 0.5, math.floor(y + fy * dy) + 0.5, facing))
    for point in via:
        route = waypoint_connection(game, builder, obs, source, destination, reserved, via=[point], **options)
        if route.get("ok"):
            metrics = route["route_metrics"]
            if metrics["turns"] <= LONG_ROUTE_TURNS and metrics["detour_ratio"] <= 1.35:
                return route
    return dict(direct, waypoints_tried=len(via))


class RemoteSmelting(PlannedFurnaces):
    """One remote smelting block of ``resource``'s plate (module doc)."""

    def __init__(self, game, builder, catalog, *, site, outposts, resource, route=None, power=None, check=None):
        product = PLATES[resource]
        kind = Kind("remote-" + product, owner(resource), resource, product, None, "coal", state_file(resource))
        self.game, self.builder, self.catalog, self.site = game, builder, catalog, site
        self.outposts, self.resource = outposts, resource
        self.kind = kind
        self.root = Path(game.cfg.runtime_dir)
        self.path = self.root / kind.state_file
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        from .power_grid import plan_connection as power_connection
        from .planning import preflight

        self.route = route or remote_connection
        self.power = power or power_connection
        self.check = check or preflight
        self.last_proof_failure = None

    # ----- planning -----------------------------------------------------------------
    def _drill_rate(self) -> float | None:
        reply = self.game.query(DRILL_RATE_LUA % json.dumps(self.resource))
        rate = reply.get("rate") if isinstance(reply, dict) else None
        return float(rate) if isinstance(rate, (int, float)) and rate > 0 else None

    def prepare(self, obs, parameters=None) -> dict:
        """Read-only plan of the whole block (module doc): a state dict or a failure with ``needs``."""
        from .mining_site import other_patches

        parameters = parameters or {}
        target = float(parameters.get("rate_per_minute", 0)) or 1.0
        kind = self.kind
        if self.site is None:
            return self._fail("remote_smelting_requires_site_service")
        board = self._board(obs)
        if board is None:
            return self._fail("remote_smelting_board_identity_changed")
        bus = planned_tap.published(board, obs["world_id"])
        if bus is None or not planned_tap.carries(bus, kind.product):
            return self._fail("remote_smelting_requires_a_built_bus_trunk", item=kind.product)
        span = planned_tap.max_span(self.game)
        if span is None:
            return self._fail("planned_bus_underground_span_unknown")
        per_drill = self._drill_rate()
        if per_drill is None:
            return self._fail("mining_rate_query_failed")
        drills = remedy.scaled_count(min(MAX_DRILLS, max(2, math.ceil(target / per_drill))))
        drills += drills % 2
        patches = other_patches(self.site, obs["world_id"], self.resource)
        accepted, patch_rows = choose_patches(patches, drills * per_drill)
        if not accepted:
            return self._fail(
                "no_remote_patch_with_lasting_ore_within_reach",
                patches=patch_rows,
                plan_needs={
                    "kind": "site",
                    "reason": "no_remote_patch_with_lasting_ore_within_reach",
                    "item": self.resource,
                    "change": "a surveyed patch of %s with %d+ minutes of ore within %d tiles"
                    % (self.resource, MIN_LIFE_MINUTES, MAX_PATCH_DISTANCE),
                },
            )
        from .diagnostics import plate_stations

        blocked = {}
        feeds = self._feeds(obs, bus, span, blocked)
        accepted, useful = rank_patch_feeds(
            bus, accepted, feeds, plate_stations(self.root, board, self.catalog), kind.product, target
        )
        if feeds and not useful:
            from . import plan_needs

            reason = "remote_feed_beyond_plate_consumers"
            return self._fail(
                reason,
                patches=patch_rows,
                plan_needs=plan_needs.make(
                    "route",
                    reason,
                    item=kind.product,
                    change="open a feed on the same lane before the continuous plate consumers",
                ),
            )
        feeds = useful
        failures = []
        for patch in accepted[:MAX_PATCHES]:
            for bank in self._banks_on(obs, patch, drills):
                if not bank.get("ok"):
                    failures.append({"patch": [round(c, 1) for c in patch["centroid"]], "reason": bank.get("reason")})
                    continue
                planned = self._block_for_bank(obs, board, bus, bank, per_drill, feeds, blocked, patch, failures)
                if planned is not None:
                    planned["patches"] = patch_rows
                    return planned
        distinct = [f for i, f in enumerate(failures) if f not in failures[:i]][:8]
        return self._fail(
            "no_remote_smelting_block_with_complete_connections",
            patches=patch_rows,
            failures=distinct,
            plan_needs=failure_needs(failures, self.resource, kind.product),
        )

    def _banks_on(self, obs, patch, drills: int):
        """Prefer installed drills, then expansion room. Try at most two complete routings per patch."""
        candidates = []
        failure = None
        attempts = 0
        count = drills + drills % 2

        def consider(bank):
            built = sum(e["name"] == "electric-mining-drill" for e in bank["plan"]["entities"])
            slots = bank.get("reserved_pair_slots", built // 2)
            if not any(row[2]["plan"] == bank["plan"] for row in candidates):
                candidates.append((built, slots, bank))
            # A policy fallback on the first face can fit just one pair even
            # when another face fits the entire request (3371980627).
            return built >= count and slots >= max(MAX_DRILLS // 2, count // 2 + 1)

        for _ in range(BANK_COUNTS_TRIED):
            result = self.outposts.prepare_on_patch(obs, self.resource, count, patch, accept=consider)
            if failure is None and not result.get("ok"):
                failure = result
            candidates.sort(key=lambda row: row[:2], reverse=True)
            while candidates and candidates[0][0] >= count:
                yield candidates.pop(0)[2]
                attempts += 1
                if attempts == 2:
                    return
            count -= 2
            if count < 2:
                break
        if candidates:
            yield candidates[0][2]
        elif not attempts:
            yield failure

    def _sites(self, obs, port, avoid):
        """Free rects for the block in both turns, nearest ``port`` first, off every reserved area."""
        from .site.candidates import free_sites

        try:
            world = self.site.world(obs["world_id"])
        except Exception:  # noqa: BLE001 - no surveyed map: no site
            return []
        point = (port["position"]["x"], port["position"]["y"])
        found = []
        for size in ((LENGTH, BANK_DEPTH), (BANK_DEPTH, LENGTH)):
            rects = free_sites(world, [point], *size, step=SITE_STEP, limit=4 * SITES, margin=1)
            kept = [r for r in rects if not any(overlap(_rect_area(r), area) for area in avoid)]
            found += kept[:SITES]
        return sorted(found, key=lambda r: abs(r.x0 + r.width / 2 - point[0]) + abs(r.y0 + r.height / 2 - point[1]))

    def _avoid(self, board, bus, bank) -> list:
        from .mining_site import plan_zone_areas

        areas = [bank["reserved_area"]] + list(bank.get("reserved_rects") or [])
        areas += [
            b["reserved_area"]
            for b in board.get("blocks", {}).values()
            if isinstance(b, dict) and b.get("reserved_area")
        ]
        areas += [r["area"] for r in bus.get("reservations", []) if r.get("area")]
        areas += [area for _, area in plan_zone_areas(self.site, board.get("world_id"))]
        return [a for a in areas if isinstance(a, (list, tuple)) and len(a) == 2]

    def _feeds(self, obs, bus, span, blocked=None, sides=("right", "left")):
        """Feed rows of the plate on both sides whose tiles are free (only the trunk belts they replace).

        ``blocked`` (a dict) collects ``reason -> {count, blockers}`` of the refused rows: a feed whose
        port or branch meets standing hardware (eval-1575138435: the crude pipeline along the east
        edge of the bus sat on every east port tile) names that hardware."""
        view = planned_tap.BusView(bus)
        live = {(e["name"], *xy(e)): e for e in obs["entities"]}
        tiles = {}
        for e in obs["entities"]:
            for tile in GEOMETRY._occupied_by_plan([e]):
                tiles[tile] = e
        blocks = planned_tap._board_blocks(self.game, obs)
        name = planned_tap.tap_name(self.kind.owner, self.kind.product)
        blocked = {} if blocked is None else blocked
        rows = []

        def refuse(reason, blocker=None):
            row = blocked.setdefault(reason, {"count": 0, "blockers": []})
            row["count"] += 1
            if blocker is not None and len(row["blockers"]) < 4:
                row["blockers"].append({"entity": blocker["name"], "position": dict(blocker["position"])})
            return False

        axis = VECTORS[view.facing]
        underground = [e for e in obs["entities"] if e["name"] == "underground-belt"]

        def accept_with(bridging):
            def accept(row):
                units = [
                    live.get(("transport-belt", *xy({"position": p})), {}).get("unit_number") for p in row["remove"]
                ]
                if not all(type(u) is int for u in units):
                    return refuse("feed_trunk_belt_not_observed")
                # A crossing one tile before the port cannot surface on the
                # incoming route. Extend the feed and own both mouths instead.
                port = row["port"]
                x, y = xy(port)
                dx, dy = VECTORS[port["facing"]]
                edge = tiles.get((x - dx, y - dy))
                if edge and edge["name"] == "transport-belt" and not bridging:
                    extended = planned_tap.feed_layout(
                        view,
                        self.kind.product,
                        row["side"],
                        row["along"],
                        span=span,
                        reach=4,
                        edge_belts=[edge, *underground],
                    )
                    if not extended.get("ok"):
                        return refuse("feed_edge_crossing_unavailable", edge)
                    row.update(extended)
                removed = {tuple(xy({"position": p})) for p in row["remove"]}
                hits = {}
                for e in row["entities"]:
                    for tile in GEOMETRY._occupied_by_plan([e]):
                        other = tiles.get(tile)
                        if other is not None and tuple(xy(other)) not in removed:
                            hits[tuple(xy(other))] = other
                bridge = None
                if hits:
                    if not bridging or len(hits) != 1 or next(iter(hits.values()))["name"] != pipe_bridge.PIPE:
                        return refuse("feed_meets_standing_hardware", next(iter(hits.values())))
                    bridge = pipe_bridge.plan(obs, next(iter(hits)), axis)
                    if not bridge.get("ok"):
                        return refuse(bridge["reason"], next(iter(hits.values())))
                extra = bridge["add"] if bridge else []
                if surface_conflict(self.builder, obs, blocks, row["entities"] + extra, exclude=(self.kind.owner,)):
                    return refuse("feed_meets_planned_hardware")
                row["remove_units"] = units
                if bridge is not None:
                    row["pipe_bridge"] = bridge
                return True

            return accept

        for side in sides:
            # A port beyond a pipe beside the band is reached once the pipe is bridged (``pipe_bridge``).
            for reach, bridging in ((0, False), (1, True)):
                found, _ = planned_tap.feed_candidates(
                    view, self.kind.product, side, span=span, limit=FEED_ROWS, accept=accept_with(bridging), reach=reach
                )
                rows += [dict(row, name=name, owner=self.kind.owner, demand_per_minute=0, built=False) for row in found]
                if found:
                    break
        return rows

    def _coal_sources(self, obs, board, demand):
        """Coal trunk taps (patch banks of coal) first, then free board coal ports: ``[(kind, source, tap)]``."""
        sources = []
        mining = self.outposts.state if self.outposts.state.get("world_id") == obs["world_id"] else {}
        bank = mine_trunk.patch_bank(mining.get("banks"), "coal", mine_trunk.patch_seed(obs, "coal"))
        name = "%s:coal" % self.kind.owner
        if bank is not None:
            key = mine_trunk.trunk_key(bank)
            blocks = blocks_without_bus(board)

            def accept(tap):
                if surface_conflict(self.builder, obs, blocks, tap["entities"]) is not None:
                    return False
                check = self.check(
                    self.game, self.builder, obs, tap["entities"], ignored_units=tuple(tap["remove_units"])
                )
                return bool(check.get("ok"))

            planned = mine_trunk.plan_tap(
                bank,
                obs,
                owner=self.kind.owner,
                name=name,
                demand=demand,
                serve="after",
                stations=mine_trunk.stations(self.root, obs["world_id"], key, exclude=name),
                accept=accept,
            )
            for tap in (planned.get("taps") or [])[:COAL_SOURCES]:
                sources.append(("mine_trunk_tap", dict(tap["port"], name=name), tap))
        for row in free_board_ports(board, "coal", exclude=(self.kind.owner,))[:COAL_SOURCES]:
            sources.append(("board_port", row["port"], None))
        return sources

    def _block_for_bank(self, obs, board, bus, bank, per_drill, available, blocked, patch, failures):
        kind = self.kind
        drills = sum(e["name"] == "electric-mining-drill" for e in bank["plan"]["entities"])
        ore_rate = drills * per_drill
        try:
            rates = remote_furnace_rates(self.catalog, kind, ore_rate, obs)
        except (KeyError, TypeError, ValueError) as exc:
            return self._fail_row(failures, "remote_smelting_recipe_unsupported", detail=str(exc)[:200])
        per_row = rates["furnace_count"] // 2
        choice = head_choice(kind, rates)
        source = bank["plan"]["ports"][0]
        # No belt crosses the bus band: the block, its feed and the bank share one side of it.
        side = _bus_side(planned_tap.BusView(bus), source)
        feeds = [row for row in available if row["side"] == side]
        if not feeds:
            return self._fail_row(
                failures, "no_bus_feed_row_for_remote_plates", item=kind.product, side=side, feeds=blocked
            )
        coal_rate = float(rates.get("coal_per_minute_at_max_catalog_usage") or 0)
        coal = self._coal_sources(obs, board, coal_rate)
        if not coal:
            return self._fail_row(failures, "no_coal_source_for_remote_furnaces")
        sites = self._candidate_sites(obs, board, bus, bank, feeds)
        if not sites:
            return self._fail_row(failures, "no_free_remote_furnace_site", port=source["position"])
        others = blocks_without_bus(board)
        unbuilt = planned_unbuilt_hardware(GEOMETRY, obs, others, exclude=(kind.owner, bank_block(self.resource)))
        coal_point = _point(coal[0][1])
        bank_point = _point(source)

        def build(x0, y0):
            return furnace_block(kind, x0, y0, per_row, head=choice["head"], furnace_name=rates["furnace_name"])

        from .site.fit import orientations

        for rect, allocation, feed_rows in sites:
            feed_point = _point(feed_rows[0]["port"])

            def wants(plan, feed_point=feed_point):
                raw_port, coal_port, out_port = plan["ports"]
                return [(raw_port, bank_point, "in"), (coal_port, coal_point, "in"), (out_port, feed_point, "out")]

            for placement in orientations(build, (LENGTH, BANK_DEPTH), rect, wants)[:ORIENTATIONS]:
                block = dict(placement.plan, site_transform=placement.transform.to_dict())
                out = block["ports"][2]
                ranked = sorted(
                    feed_rows, key=lambda row: (-row["downstream_per_minute"], _distance(row["port"], out))
                )[:FEEDS]
                result = self._connect_remote(
                    obs, bank, block, ranked, coal, others, unbuilt, feed_capacity(rates, ore_rate)
                )
                if not result["ok"]:
                    failures.append(
                        {
                            "site": [rect.x0, rect.y0],
                            "allocation": allocation,
                            **{k: result.get(k) for k in ("reason", "item") if result.get(k)},
                        }
                    )
                    continue
                if self.site is not None:
                    from .site.placement import settle

                    settle(self.site, obs["world_id"], kind.owner, allocation)
                plan_entities = len(result["plan"]["entities"]) + len(bank["plan"]["entities"])
                return {
                    "allocation": allocation,
                    **result,
                    "ok": True,
                    "world_id": obs["world_id"],
                    "catalog_fingerprint": self.catalog.fingerprint,
                    "kind": kind.name,
                    "owner": kind.owner,
                    "resource": self.resource,
                    "target_per_minute": round(drills * per_drill, 3),
                    "patch": {k: patch.get(k) for k in ("centroid", "bbox", "distance", "amount", "tile_count")},
                    "mining_bank": bank,
                    "ore_per_minute": round(ore_rate, 3),
                    "transform": placement.transform.to_dict(),
                    "bank": block,
                    "rated": rates,
                    "raw_per_craft": next(
                        i["amount"] for i in self.catalog.recipes[kind.product]["ingredients"] if i["name"] == kind.raw
                    ),
                    "per_row": per_row,
                    "bandwidth": {
                        **choice,
                        "findings": head_bandwidth(kind, rates, choice["head"])["findings"],
                        "scope": "canonical block at full reserved growth through belt_flow",
                    },
                    "wait_vs_spend": wait_vs_spend(
                        plan_entities, result["route_tiles"], distance=float(patch.get("distance") or 0)
                    ),
                    "phase": "planned",
                }
        if self.site is not None and any(allocation for _, allocation, _ in sites):
            from .site.placement import settle

            settle(self.site, obs["world_id"], kind.owner, None)
        return None

    def _candidate_sites(self, obs, board, bus, bank, feeds):
        """``[(rect, allocation name or None, feed rows on the block's side)]``, shortest belts first.

        Two sources, both from the site service: district blocks along the bus (``allocate_candidates``,
        short plate belts, a long ore belt) and free land beside the bank's port (``free_sites`` on the
        surveyed map, a short ore belt), on the bank's side of the bus band only (no belt crosses it).
        Ranked by ore plus plate belt length (Manhattan)."""
        source = bank["plan"]["ports"][0]
        view = planned_tap.BusView(bus)
        side = _bus_side(view, source)
        rows = []
        try:
            blocks = self.site.allocate_candidates(
                "production",
                LENGTH,
                BANK_DEPTH,
                name=self.kind.owner,
                count=ALLOCATIONS,
                returns_to_bus=True,
                world_id=obs["world_id"],
            )
        except Exception:  # noqa: BLE001 - the allocator reports, never crashes the job
            blocks = []
        candidates = [(b.rect, b.name) for b in blocks]
        candidates += [(r, None) for r in self._sites(obs, source, self._avoid(board, bus, bank))]
        for rect, name in candidates:
            centre = {"x": rect.x0 + rect.width / 2, "y": rect.y0 + rect.height / 2}
            if _bus_side(view, centre) != side:
                continue
            mine = [row for row in feeds if row["side"] == side]
            if not mine:
                continue
            belts = _distance(centre, source["position"]) + min(
                _distance(centre, row["port"]["position"]) for row in mine
            )
            rows.append((belts, rect, name, mine))
        rows.sort(key=lambda row: row[0])
        return [(rect, name, mine) for _, rect, name, mine in rows[: SITES + ALLOCATIONS]]

    def _fail_row(self, failures, reason, **extra):
        failures.append({"reason": reason, **extra})
        return None

    def _connect_remote(self, obs, bank, block, feeds, coal, others, unbuilt, supply) -> dict:
        """Raw route, coal tap/route, bus feed route, power and preflight for one turned block."""
        kind = self.kind
        growth = block["growth_entities"]
        bank_entities = list(bank["plan"]["entities"])
        if hardware_conflicts(GEOMETRY, block["entities"] + growth, unbuilt):
            return {"ok": False, "reason": "furnace_block_meets_planned_hardware"}
        if overlap(block["reserved_area"], bank["reserved_area"]) or any(
            overlap(block["reserved_area"], b["reserved_area"])
            for name, b in others.items()
            if isinstance(b, dict) and b.get("reserved_area") and name not in (kind.owner, bank_block(self.resource))
        ):
            return {"ok": False, "reason": "board_reservation_overlap"}
        # The mine is published only after routing. Its empty drill columns
        # are still invisible to the board's belt and pole keepouts here.
        contract = bank.get("layout_contract") or bank["plan"].get("layout_contract") or {}
        mine = dict(entities=bank_entities, growth_area=contract.get("growth_area"))
        keepouts = growth_keepouts(GEOMETRY, [block, mine])
        reserved_growth = {xy(e) for e in keepouts}
        raw_port, coal_port, out_port = block["ports"]
        entities = list(block["entities"])
        routes, connections = [], []
        source = bank["plan"]["ports"][0]
        raw_route = self.route(self.game, self.builder, obs, source, raw_port, entities + keepouts + bank_entities)
        if not raw_route.get("ok"):
            return _route_failure(raw_route, kind.raw)
        entities = merge_entities(entities, raw_route["entities"])
        routes.append(raw_route)
        connections.append(_connection(kind.raw, source, raw_port, kind.owner))
        # A reachable plate inlet may seal the only coal approach. Keep the ore
        # route fixed and commit neither leg until both have a corridor.
        ore_tiles = GEOMETRY._occupied_by_plan(raw_route["entities"])
        last_output = last_coal = None
        for feed in feeds:
            reserved = entities + keepouts + bank_entities + _feed_hardware(feed)
            ignored = _feed_units(feed)
            out_route = self.route(
                self.game, self.builder, obs, out_port, feed["port"], reserved, ignored_units=ignored
            )
            if not out_route.get("ok"):
                last_output = out_route
                continue
            plate_tiles = GEOMETRY._occupied_by_plan(out_route["entities"] + _feed_hardware(feed))
            if plate_tiles & ore_tiles:
                last_output = {"reason": "remote_plate_overlaps_ore"}
                continue
            occupied = ore_tiles | plate_tiles
            for source_kind, coal_from, coal_tap in coal:
                tap = coal_tap or {}
                # The router allows shared port endpoints. A fuel source may
                # never share a belt tile with either of the other two items.
                if xy(coal_from) in occupied or occupied & GEOMETRY._occupied_by_plan(tap.get("entities", [])):
                    last_coal = {"reason": "remote_coal_source_overlaps_route"}
                    continue
                coal_route = self.route(
                    self.game,
                    self.builder,
                    obs,
                    coal_from,
                    coal_port,
                    reserved + out_route["entities"] + list(tap.get("entities", [])),
                    ignored_units=ignored + tuple(tap.get("remove_units", [])),
                )
                if not coal_route.get("ok"):
                    last_coal = coal_route
                    continue
                if occupied & GEOMETRY._occupied_by_plan(coal_route["entities"]):
                    last_coal = {"reason": "remote_coal_overlaps_route"}
                    continue
                break
            else:
                continue
            break
        else:
            if last_coal is not None:
                return _route_failure(last_coal, "coal")
            return _route_failure(last_output or {}, kind.product)
        entities = merge_entities(entities, out_route["entities"], coal_route["entities"])
        routes.extend([out_route, coal_route])
        connections.append(_connection(kind.product, out_port, feed["port"], kind.owner))
        connections.append(_connection("coal", coal_from, coal_port, kind.owner))
        if coal_tap:
            ignored += tuple(coal_tap["remove_units"])
        pole = next(e for e in block["entities"] if e["name"] == "small-electric-pole")
        cut = _feed_hardware(feed) + (list(coal_tap["entities"]) if coal_tap else [])
        power = branch_connection(
            self.game,
            self.builder,
            obs,
            pole["position"],
            [e for e in entities if e["name"] != "small-electric-pole"] + keepouts + cut,
            bank_entities,
            self.power,
        )
        if not power.get("ok"):
            return {"ok": False, "reason": power.get("reason", "power_failed")}
        entities = merge_entities(entities, [e for e in power["entities"] if e["name"] != RESERVED_TILE])
        try:  # a route's end belt is the feed's (or the coal tap's) port belt: the same entity once
            whole = merge_entities(entities, cut)
        except ValueError:
            return {"ok": False, "reason": "whole_prospective_plan_overlaps"}
        boxes = [GEOMETRY._occupied_by_plan([e]) for e in whole]
        if sum(map(len, boxes)) != len(set().union(*boxes)):
            return {"ok": False, "reason": "whole_prospective_plan_overlaps"}
        if set().union(*boxes) & reserved_growth:
            return {"ok": False, "reason": "plan_entity_in_reserved_growth_slot"}
        check = self.check(self.game, self.builder, obs, whole, ignored_units=tuple(ignored))
        if not check.get("ok"):
            return {"ok": False, "reason": check.get("reason", "preflight_failed")}
        obstacles = {
            (e["name"], *xy(e)): e
            for r in routes + [check]
            for e in r.get("clear_obstacles", [])
            if isinstance(e, dict)
        }
        pairs = [p for r in routes for p in r.get("underground_pairs", [])]
        plan = _plan(
            entities,
            [raw_port, coal_port, out_port],
            reserved_area=block["reserved_area"],
            underground_pairs=pairs + list(block.get("underground_pairs", [])),
            layout_policy=FURNACE_POLICY,
            recipe=kind.product,
            product=kind.product,
            raw=kind.raw,
            growth_area=block["growth_area"],
            growth_entities=growth,
            site_transform=block["site_transform"],
            clear_obstacles=list(obstacles.values()),
            clearance_world_id=obs["world_id"],
        )
        feed = dict(feed, supply_per_minute=supply, awaiting_delivery=True)
        return {
            "ok": True,
            "plan": plan,
            "taps": [feed],
            "coal": {"kind": source_kind, "source": coal_from, "tap": coal_tap},
            "connections": connections,
            "sources": {
                "raw": {"item": kind.raw, "kind": "remote_bank", "position": dict(source["position"])},
                "coal": {"item": "coal", "kind": source_kind, "position": dict(coal_from["position"])},
            },
            "route_metrics": [r.get("route_metrics") for r in routes],
            "route_tiles": sum(len(r.get("entities", [])) for r in routes),
        }

    # ----- execution ----------------------------------------------------------------
    def _ensure(self, obs, parameters) -> dict | None:
        """Plan once per world (saved before anything is built); a blocked status or None."""
        if not self.state:
            prepared = self.prepare(obs, parameters)
            if not prepared.get("ok"):
                return {"status": "blocked", **prepared}
            self.state = prepared
            self._save()
        if not self._current(obs):
            return {"status": "blocked", "reason": "remote_smelting_world_or_catalog_changed", "kind": self.kind.name}
        return None

    def _coal_block(self) -> tuple[str, dict] | None:
        tap = (self.state.get("coal") or {}).get("tap")
        if not tap:
            return None
        plan = mine_trunk.tap_plan(tap)
        return self.kind.owner + ":coal_tap", dict(
            plan, reserved_area=mine_trunk.tap_area([e for e in tap["entities"] if e is not tap["splitter"]])
        )

    def _publish(self, obs) -> dict | None:
        """Board blocks (furnace block, bank), connections, the coal tap and the bus feed (idempotent)."""
        path = self.root / "pcb-board.json"
        board = self._board(obs)
        if board is None:
            return {"status": "blocked", "reason": "remote_smelting_board_identity_changed"}
        bank = self.state["mining_bank"]
        wanted = {
            self.kind.owner: dict(self.state["plan"], owner=CAPABILITY),
            bank_block(self.resource): dict(
                bank["plan"], reserved_area=bank["reserved_area"], owner=CAPABILITY, mining_resource=self.resource
            ),
        }
        changed = False
        for name, plan in wanted.items():
            if board["blocks"].get(name) != plan:
                board["blocks"][name] = plan
                changed = True
        for connection in self.state["connections"]:
            if connection not in board.setdefault("connections", []):
                board["connections"].append(connection)
                changed = True
        if changed:
            _atomic_json(path, board)
        tap = (self.state.get("coal") or {}).get("tap")
        if tap:
            blocked = mine_trunk.record_tap(self.root, obs["world_id"], tap, block=self._coal_block())
            if blocked is not None:
                return blocked
        return planned_tap.publish(self.root, obs["world_id"], self.state["taps"])

    def step(self, obs, parameters=None) -> dict:
        """Plan, publish, then build: bank, block, coal tap, pipe bridge, bus feed; then the proof."""
        parameters = parameters or {}
        if not (obs.get("enabled_recipes") or {}).get(self.kind.product):
            return {"status": "blocked", "reason": "native_furnace_recipe_locked", "recipe": self.kind.product}
        if parameters.get("retrofit") and not self.state:
            return dict(status="blocked", reason="remote_upgrade_missing_bank")
        blocked = self._ensure(obs, parameters)
        if blocked is None and (parameters.get("retrofit") or self.state.get("remote_replacement")):
            from .remote_upgrade import RemoteReplacement

            blocked = RemoteReplacement(self).step(obs)
        if blocked is None:
            blocked = self._publish(obs)
        if blocked is not None:
            return blocked
        bank = self.state["mining_bank"]
        for plan in (bank["plan"], self.state["plan"]):
            result = self.builder.ensure_plan(obs, plan)
            if result.get("status") != "succeeded":
                return result
        tap = (self.state.get("coal") or {}).get("tap")
        if tap and not tap.get("built"):
            mine_trunk.release_trunk_belts(self.root, obs["world_id"], tap)
            action = mine_trunk.cutover(self.builder, obs, tap)
            if tap.get("built"):
                mine_trunk.record_tap(self.root, obs["world_id"], tap)
                self._save()
            if action is not None:
                return action
        feed = self.state["taps"][0]
        bridge = feed.get("pipe_bridge")
        if bridge and not feed.get("built"):
            blocked = pipe_bridge.release(self.root, obs["world_id"], bridge)
            if blocked is not None:
                return blocked
            action = pipe_bridge.step(self.builder, obs, bridge)
            if action is not None:
                return action
            pipe_bridge.bind(self.root, obs["world_id"], bridge, obs)
        was_built = bool(feed.get("built"))
        action = planned_tap.cutover(self.root, self.builder, obs, self.state["taps"])
        if feed.get("built") and not was_built:
            self._save()
        if action is not None:
            return action
        evidence = self.proof(obs)
        if evidence is None:
            return {
                "status": "waiting",
                "reason": f"waiting for remote {self.kind.product} on the bus feed",
                "detail": self.last_proof_failure,
            }
        if feed.get("awaiting_delivery"):
            blocked = planned_tap.publish(self.root, obs["world_id"], [feed], confirm_feed=True)
            if blocked:
                return blocked
            feed.pop("awaiting_delivery")
        if self.state.get("phase") != "verified":
            self.state["phase"] = "verified"
            self._save()
        return {
            "status": "succeeded",
            "reason": f"remote smelting block feeds {self.kind.product} onto the planned bus",
            "evidence": evidence,
        }

    def proof(self, obs, parameters=None) -> dict | None:
        """Verify local production and receipt at the remote side of the bus splitter."""
        if (parameters or {}).get("retrofit") and not self.state.get("remote_upgrade_receipt"):
            return None
        prior = getattr(self, "_delivery_sample", None)
        self._delivery_sample = None
        evidence = super().proof(obs, port_sample=getattr(self, "_port_sample", None))
        self._port_sample = None
        if evidence is None:
            return None
        if evidence["product_on_port_belt"] > 0:
            port = self._live(obs).get(("transport-belt", *xy({"position": evidence["product_port"]})), {})
            if port.get("unit_number"):
                self._port_sample = (port["unit_number"], evidence)
        bank = self.state["mining_bank"]
        if not self.outposts.bank_powered(obs, bank["plan"]):
            self.last_proof_failure = {"reason": "remote_bank_not_powered"}
            return None
        tap = (self.state.get("coal") or {}).get("tap")
        if tap and not mine_trunk.tap_standing(obs, tap):
            self.last_proof_failure = {"reason": "remote_coal_tap_not_standing"}
            return None
        if not planned_tap._present(obs, self.state["taps"]):
            self.last_proof_failure = {"reason": "remote_bus_feed_not_standing"}
            return None
        feed = self.state["taps"][0]
        sample = feed_witness(self.game, obs, feed, self.kind.product)
        if not sample.get("ok"):
            self.last_proof_failure = sample
            return None
        if sample["received"] > 0:
            prior = sample
        if (
            not prior
            or not 0 <= sample["tick"] - prior["tick"] <= 120
            or any(sample[k] != prior[k] for k in ("unit", "branch", "trunk", "product"))
        ):
            self.last_proof_failure = dict(reason="remote_splitter_awaits_branch_plates", sample=sample)
            return None
        self._delivery_sample = prior
        if sample["on_trunk"] <= 0:
            self.last_proof_failure = dict(reason="remote_trunk_awaits_plates", sample=sample)
            return None
        return dict(
            evidence,
            splitter_receipt=prior,
            trunk_receipt=sample,
            resource=self.resource,
            bus_feed={"name": feed["name"], "along": feed["along"], "supply_per_minute": feed.get("supply_per_minute")},
            ore_per_minute=self.state.get("ore_per_minute"),
            remote_upgrade_receipt=self.state.get("remote_upgrade_receipt"),
            scope="remote furnace block commissioning onto the planned bus; nameplate is not a measured rate",
        )


# ----- planner: when the home patch cannot grow -------------------------------------------
NODE_PREFIX = "auto_remote_smelting_"
NODE_PRIORITY = -52  # throughput_growth.CRITICAL_PRIORITY: it replaces the plate package that cannot land
HOME_EXHAUSTED = frozenset(
    {
        "no_clean_extra_bank_connection_to_owned_ore_trunk",
        "paired_mining_reserved_columns_exhausted",
        "no_policy_compliant_paired_bank_with_growth_and_power",
    }
)
MIN_RATE, MAX_RATE = 60.0, 240.0
OPEN = frozenset({"pending", "ready", "running", "waiting"})


def remote_smelting_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """One remote feed per ore when a full bank cannot supply its taps or home mining is blocked.

    Size the feed for the larger of the sustained deficit and a blocked mine's
    missing draw. The saved remote plan is keyed by ore, so a completed job
    already owns the same site even when a later request has a higher rate."""
    if CAPABILITY not in capabilities:
        return []
    jobs = list(jobs)
    succeeded = {j.get("capability") for j in jobs if j.get("status") == "succeeded"}
    if not set(capabilities[CAPABILITY].get("requires", ())) <= succeeded:
        return []  # no planned bus or mine yet: the remote block has nowhere to put its plates
    nodes = []
    growth = observation.get("throughput_growth") or {}
    plates = growth.get("plates") if isinstance(growth, dict) else None
    for resource in sorted(PLATES):
        forecast = max(
            (
                row["remote_rate_per_minute"]
                for row in (plates if isinstance(plates, list) else ())
                if isinstance(row, dict)
                and row.get("resource") == resource
                and row.get("plate") == PLATES[resource]
                and row.get("next_unit") == "another_bank"
                and row.get("bottleneck") == "furnaces"
                and type(row.get("remote_rate_per_minute")) in (int, float)
                and math.isfinite(row["remote_rate_per_minute"])
            ),
            default=0,
        )
        blocked = [
            j
            for j in jobs
            if j.get("capability") == "mining_outpost"
            and (j.get("parameters") or {}).get("resource") == resource
            and j.get("status") == "blocked"
            and (
                j.get("reason") in HOME_EXHAUSTED
                or (j.get("evidence") or {}).get("upstream_extension_failure") in HOME_EXHAUSTED
            )
        ]

        def mine(row, resource=resource):
            return row.get("capability") == CAPABILITY and (row.get("parameters") or {}).get("resource") == resource

        if any(mine(n) and n.get("status", "pending") in OPEN for n in queue_nodes):
            continue
        owned = [j for j in jobs if mine(j)]
        if owned:
            prior = owned[-1]
            proof = prior.get("evidence") or {}
            supply = (proof.get("bus_feed") or {}).get("supply_per_minute") or 0
            ore = proof.get("ore_per_minute") or 0
            key = f"{NODE_PREFIX}{resource}_steel"
            enabled = observation.get("enabled_recipes") or ()
            unlocked = enabled.get("steel-furnace") if isinstance(enabled, dict) else "steel-furnace" in enabled
            if (
                prior.get("status") == "succeeded"
                and 0 < supply < ore <= MAX_RATE
                and not proof.get("remote_upgrade_receipt")
                and (proof.get("rated") or {}).get("furnace_name", "stone-furnace") == "stone-furnace"
                and not any((j.get("parameters") or {}).get("retrofit") for j in owned)
                and not any(n.get("id") == key for n in queue_nodes)
                and unlocked
            ):
                nodes.append(
                    dict(
                        id=key,
                        capability=CAPABILITY,
                        parameters=dict(resource=resource, rate_per_minute=ore, retrofit=True),
                        priority=NODE_PRIORITY,
                        depends_on=[],
                        reason="replace one saturated remote furnace with paid steel",
                    )
                )
            continue
        if not blocked and forecast <= 0:
            continue
        need = forecast
        reason = (
            f"full {resource} furnace bank: continuous taps need a remote feed of {forecast:g}/min including margin"
        )
        if blocked:
            job = max(blocked, key=lambda j: float((j.get("parameters") or {}).get("rate_per_minute", 0)))
            target = float(job["parameters"].get("rate_per_minute", 0))
            proven = float((job.get("evidence") or {}).get("dry_run_active_rate") or 0) or target / 2
            if target - proven >= need or forecast <= 0:
                need = target - proven
                reason = f"{resource} cannot grow at home ({job.get('reason')}): smelt at the next patch"
        rate = math.ceil(min(MAX_RATE, max(MIN_RATE, need)))
        node_id = f"{NODE_PREFIX}{resource}_{rate}"
        if any(n.get("id") == node_id for n in queue_nodes):
            continue
        nodes.append(
            {
                "id": node_id,
                "capability": CAPABILITY,
                "parameters": {"resource": resource, "rate_per_minute": rate},
                "priority": NODE_PRIORITY,
                "depends_on": [],
                "reason": reason,
            }
        )
    return nodes
