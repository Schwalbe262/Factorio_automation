"""``supply_cell``: a temporary, hand-fed assembler cell for bulk construction items and their intermediates.

Why: before the smelting district and the bus exist, every belt and inserter
was hand crafted (668 belts, 112 poles, 64 inserters in the first 50 minutes on
seed 283895142) and jobs queued behind "crafting queue is busy". A player puts
down a small chest-fed factory as soon as power and automation exist, and keeps
gears and circuits in stock so a drill or a lab is only a final assembly. This
module is that cell, modelled on the startup science cell
(``board.startup_science_cell``): not connected to any belt or the bus, plates
go in by hand in batches, machines make the products, products are collected
from chests.

Lifecycle (rules in code, see ``docs/v2/PLANNERS.md``, "Supply cell"):

1. Propose (``supply_cell_nodes``): after ``power`` succeeded and
   assembling-machine-1 is enabled, once per map, for the products that
   ``choose_products`` picks from the upcoming demand
   (``supply_demand.item_demand``: the hardware of the next
   ``DEMAND_HORIZON`` roadmap steps, measured from saved plans where a job
   already planned, and every intermediate inside it). Ingredients are priced
   first; a product whose ingredients the cell already stocks is priced with
   only its own machine (shared machines) and its residual hand time.
2. Build (``SupplyCell.step``): design the cell (``layout``), survey a site
   near the powered grid (never on ore, never in a site-plan zone or another
   block), register board block ``supply_cell``, build it, cap each product
   chest with a bar, feed a first batch, prove machine output in the chests.
3. Use: ``ensure_item`` collects products from their chests and stops hand
   crafting above ``HANDCRAFT_LIMIT`` (``stock`` hook, time rule); before a
   hand craft it collects the stocked direct ingredients (``intermediate_take``)
   so the craft queue only does the final assembly. Shared upkeep and the idle
   lane top up the input chests, sized from the whole upcoming demand
   (pre-production), but only from the steps in flight for a plate that a
   job is waiting for (``contested_plates``).
4. Retire (``supply_cell_nodes`` with ``{"retire": true}``): when every
   product's remaining demand is at most ``HANDCRAFT_LIMIT`` or a ``produce``
   row for it succeeded, or when the build job stayed blocked for
   ``ABANDON_TICKS``. Feeding stops at once; the job waits while any job still
   waits for its products and (at most ``DRAIN_TICKS``) while input chests
   still hold plates, then mines the machines, inserters and chests (paid
   ``mine``, contents return to the inventory), removes the board block and
   records ``phase: retired`` (never proposed again). Poles stay: other blocks'
   pole chains may hang on them.
5. Retire one product (``{"retire_product": item}``, before the whole cell):
   once a ``produce`` row for it is producing, it is recorded in
   ``retired_products`` (no stock hook, no own feed), and the machines,
   inserters and chests that serve only retired products no remaining product
   takes (``dismantled_products``, ``owned_entities`` from the node graph) are
   mined and dropped from the board block. A shared machine (the gear machine
   of a remaining belt or inserter machine) stays and is still fed.

Cell geometry for ``[gear, circuit, belt, inserter]`` (``render(layout(...))``
on the real catalog). Every product has one product chest (``H``, bar 2
stacks); a machine whose ingredient is another product takes it from that
chest through its own inserter, so the one gear machine feeds the gear chest,
the belt machine and the inserter machine (arrows: where an inserter drops;
``c`` hand-fed input chest; letters: machines; ``P`` poles)::

    .............P..P...
    .........DDD...EEE..     D circuit machine, E cable machine (chained off D's input chest)
    .......H<DDD<c<EEE<c     H circuit chest
    .......vPDDD...EEE..
    ......AAA...........     A inserter machine: circuits from the north chest,
    ....c>AAA>H.........       gears from the south chest, iron from c, product H east
    P.....AAA...........
    ...CCCP^.BBB........     C gear machine, B belt machine
    .c>CCC>H>BBB>H......     H in the middle: the gear chest (C -> H -> A and B)
    ...CCC...BBB........
    ..........^P........
    ..........c.........

(printed again by ``tests/test_v2_supply_cell.py`` ``SharedLayoutTests``).

Placement (``_Grid``): products with the most stocked ingredients first; a
machine stands at inserter distance (3 tiles) from every product chest it
touches, its own chest, its stocked ingredients' chests and one input chest
take one side each (4 sides at most); a machine that touches no placed chest
goes below the cell. Non-stocked intermediates (cable inside a circuit when
cable is not a product) are chained off the input chest as before
(``_place``). Raw ingredients (``progression.RAW_ITEMS``) are hand-fed ports on
input chests. Inserters only take what a recipe needs, so a chest may hold
plates and an intermediate at once.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from itertools import permutations
import json
import math
from pathlib import Path

from . import obsolete
from .blocks.params import pole_radius, pole_reach
from .blocks.stock_tail import STOCK_STACKS
from .board import (
    LINK_POLE_LUA,
    Board,
    _mining_zones,
    entity,
    hardware_conflicts,
    planned_unbuilt_hardware,
    pole_chain,
)
from .plan_needs import make as make_needs
from .construction_supply import COLLECT_BATCH, HANDCRAFT_LIMIT, SMALL_TRANSFER
from .construction_supply import PLATES as PLATE_ITEMS
from .core.deterministic_builder import FactoryBuilder, _plan
from .core.deterministic_state import _atomic_json
from .machine_stock import STALL_TICKS
from .power_grid import plan_connection, supplied_networks
from .routing import VECTORS

# ----- constants (tuning = change here and the pinning test) -----------------
CAPABILITY = "supply_cell"
STATE_FILE = "supply-cell.json"
BLOCK = "supply_cell"
TEMPLATE = "supply_cell_v1"
MACHINE = "assembling-machine-1"
INSERTER = "inserter"
POLE = "small-electric-pole"
CHESTS = ("wooden-chest", "iron-chest")  # cheapest enabled first
DEMAND_HORIZON = 8  # roadmap steps whose builds count as upcoming demand
MAX_PRODUCTS = 6  # product chests one cell keeps (validate_parameters)
# Chest <-> machine basic inserter, hand size 1: about 0.83 swings/s.
CHEST_INSERTER_PER_MINUTE = 50.0
HAND_CRAFT_SPEED = 1.0  # the character crafts at speed 1
# A waiting job leaves the character to the other active jobs (jobs.MAX_ACTIVE_JOBS = 4).
WAIT_FACTOR = 3.0
# Machine-made stock counts only as far as the cell makes it within this window: the steps of
# DEMAND_HORIZON took about 50 minutes on seed 283895142, later stock would come too late.
PRODUCTION_WINDOW_SECONDS = 1800.0
MAX_CHILDREN = 3  # intermediate ingredients one machine's input chest can take (west, north, south)
MAX_DEPTH = 4
MACHINE_SIDES = 4  # chests one machine touches: its product, stocked ingredients, one input chest
FEED_CAP = 100  # items of one kind per input chest (one plate stack)
FEED_BATCH = 3 * COLLECT_BATCH  # one feed trip fills a third of an input chest
FEED_RESERVE = 50  # plates a job's own upkeep feed leaves in the character's hands
PROOF_UNITS = 2  # first batch: enough for two products of each kind
OUTPUT_STACKS = STOCK_STACKS
SITE_PITCH = 8  # candidate origins on an 8-tile grid around the powered pole
# ... up to 80 tiles each way, nearest first. Origins whose cell meets water, cliffs or ore on the site
# map are dropped before the native survey, so the far ring costs no survey slot (seed 4058652641:
# 48 tiles around a lakeside power pole held 31 origins off the plan zones, all of them in the lake).
SITE_REACH = 10
MAX_SITE_CANDIDATES = 40
# Site-plan zones the relaxed cell may use: built long after the cell retires (owner name prefixes).
LATE_ZONE_PREFIXES = ("districts", "rail")
# A pole-hop link (power_grid.plan_connection, which already prices zone poles) may cross every zone but
# the dense belt land: the smelting zone, the bus band and the belt corridors.
HOP_LINK_HARD_ZONES = ("smelting", "bus", "corridor")
HOP_LINK_BELOW = 6  # fewer straight-linked candidates than this: route some links by pole hops
HOP_LINK_SITES = 4  # ... for at most this many nearest sites (one native survey each)
PROGRESS_WRITE_TICKS = 600  # at most one progress write per 10 game seconds
DRAIN_TICKS = 3600  # retiring waits at most one game minute for machines to use the plates inside
ABANDON_TICKS = 36000  # a build blocked this long (10 game minutes, auto-retry had its chances) is retired
BELOW_TRIES = 16  # rows tried below the cell for a machine that touches no placed chest
BUILD_PRIORITY = -52  # just below produce rows (-51)
RETIRE_PRIORITY = obsolete.RETIRE_PRIORITY  # demolition is never on the critical path
NODE_ID = "auto_supply_cell"
RETIRE_NODE_ID = "auto_supply_cell_retire"
ACTIVE = ("running", "waiting", "pending")
# Side preference of a machine's chests: product east, input west, stocked ingredients north, then south.
SIDES = ((1, 0), (-1, 0), (0, -1), (0, 1))
_GEOMETRY = FactoryBuilder.__new__(FactoryBuilder)


def _raw_items():
    from .progression import RAW_ITEMS

    return RAW_ITEMS


def _out_amount(recipe, item):
    from .progression import _product_amount

    return _product_amount(recipe, item)


# ----- recipe tree ---------------------------------------------------------
def recipe_tree(catalog, item, units=1.0, *, enabled=None, depth=0, stocked=frozenset()):
    """``{item, recipe, energy, crafts, raw, hubs, children}`` per product unit, from catalog recipes only.

    ``crafts`` is crafts of the recipe per product unit, ``raw`` the hand-fed
    items this machine's input chest needs per product unit, ``hubs`` (root
    only) the units of ``stocked`` ingredients taken from their own product
    chest instead of a sub-tree. Raises ValueError when the tree does not fit
    the cell (fluid, no recipe, a category assembling-machine-1 cannot craft,
    too deep or too wide, locked recipe when ``enabled`` is given).
    """
    if depth > MAX_DEPTH:
        raise ValueError(f"supply cell recipe tree too deep at {item}")
    recipe = catalog.recipe_for_product(item)
    if not recipe:
        raise ValueError(f"no recipe for {item}")
    categories = set((catalog.entities.get(MACHINE) or {}).get("crafting_categories") or ())
    if not set(recipe.get("categories") or [recipe.get("category")]) & categories:
        raise ValueError(f"{MACHINE} cannot craft {recipe['name']}")
    if enabled is not None and recipe["name"] not in enabled:
        raise ValueError(f"recipe {recipe['name']} is locked")
    crafts = units / _out_amount(recipe, item)
    raw, hubs, children = {}, {}, []
    for row in recipe.get("ingredients") or ():
        if row.get("type", "item") != "item":
            raise ValueError(f"{recipe['name']} needs a fluid")
        need = row["amount"] * crafts
        if row["name"] in _raw_items():
            raw[row["name"]] = raw.get(row["name"], 0.0) + need
        elif depth == 0 and row["name"] in stocked and row["name"] != item:
            hubs[row["name"]] = hubs.get(row["name"], 0.0) + need
        else:
            children.append(recipe_tree(catalog, row["name"], need, enabled=enabled, depth=depth + 1))
    if len(children) > MAX_CHILDREN:
        raise ValueError(f"{recipe['name']} has more than {MAX_CHILDREN} intermediate ingredients")
    if 1 + len(hubs) + bool(raw or children) > MACHINE_SIDES:
        raise ValueError(f"{recipe['name']} touches more than {MACHINE_SIDES} chests")
    return {
        "item": item,
        "recipe": recipe["name"],
        "energy": float(recipe.get("energy") or 0.5),
        "units": units,
        "crafts": crafts,
        "raw": raw,
        "hubs": hubs,
        "children": children,
    }


def _nodes(tree):
    yield tree
    for child in tree["children"]:
        yield from _nodes(child)


def _fed(node):
    """A node has a hand-fed input chest when it needs raw items or builds sub-trees."""
    return bool(node["raw"] or node["children"])


def hand_seconds(catalog, item, count=1.0, stocked=frozenset()):
    """Character crafting time for ``count`` items; intermediates are included unless ``stocked`` (taken from the cell)."""
    if item in _raw_items():
        return 0.0
    recipe = catalog.recipe_for_product(item)
    if not recipe:
        return 0.0
    crafts = count / _out_amount(recipe, item)
    total = crafts * float(recipe.get("energy") or 0.5) / HAND_CRAFT_SPEED
    for row in recipe.get("ingredients") or ():
        if row.get("type", "item") == "item" and row["name"] not in stocked:
            total += hand_seconds(catalog, row["name"], row["amount"] * crafts, stocked)
    return total


def recipe_depth(catalog, item, depth=0):
    """0 for a recipe of raw items only, else 1 + the deepest ingredient (ingredients are priced first)."""
    recipe = catalog.recipe_for_product(item) if item not in _raw_items() else None
    if not recipe or depth > MAX_DEPTH * 4:
        return 0
    deeper = [
        1 + recipe_depth(catalog, row["name"], depth + 1)
        for row in recipe.get("ingredients") or ()
        if row.get("type", "item") == "item" and row["name"] not in _raw_items()
    ]
    return max(deeper, default=0)


def units_per_minute(catalog, tree, hub_rates=None):
    """Product units/min: the slowest machine, chest inserter or stocked-ingredient supply of the tree."""
    speed = float((catalog.entities.get(MACHINE) or {}).get("crafting_speed") or 0.5)
    rates = []
    for node in _nodes(tree):
        rates.append(60.0 * speed / node["energy"] / node["crafts"])
        moved_in = sum(node["raw"].values()) + sum(child["units"] for child in node["children"])
        if moved_in:
            rates.append(CHEST_INSERTER_PER_MINUTE / moved_in)
        rates.append(CHEST_INSERTER_PER_MINUTE / node["units"])
        for hub, units in node.get("hubs", {}).items():
            rates.append(CHEST_INSERTER_PER_MINUTE / units)
            if hub_rates and hub in hub_rates:
                rates.append(hub_rates[hub] / units)
    return min(rates)


def hardware(tree):
    """Items the tree places: one machine per node, an inserter per chest it touches, its input chests, one product chest."""
    nodes = list(_nodes(tree))
    return {
        MACHINE: len(nodes),
        INSERTER: sum(1 + _fed(n) + len(n.get("hubs", {})) for n in nodes),
        "chest": sum(_fed(n) for n in nodes) + 1,
    }


def evaluate(catalog, item, count, *, enabled=None, chest="wooden-chest", stocked=frozenset(), hub_rates=None):
    """Whether making ``count`` items in the cell pays, with ``stocked`` products already in the cell."""
    row = {"item": item, "count": count, "qualifies": False}
    stocked = frozenset(stocked) - {item}
    try:
        tree = recipe_tree(catalog, item, enabled=enabled, stocked=stocked)
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        return dict(row, reason=str(exc)[:120])
    hand = hand_seconds(catalog, item, count, stocked)
    rate = units_per_minute(catalog, tree, hub_rates)
    made = min(count, rate * PRODUCTION_WINDOW_SECONDS / 60.0)
    saved = hand_seconds(catalog, item, made, stocked)
    # The cell is hand crafted before it holds any stock: its hardware is priced at full hand time.
    build = sum(hand_seconds(catalog, name if name != "chest" else chest, n) for name, n in hardware(tree).items())
    row.update(
        hand_seconds=round(hand, 1),
        machine_seconds=round(60.0 * count / rate, 1),
        saved_hand_seconds=round(saved, 1),
        build_hand_seconds=round(build, 1),
        units_per_minute=round(rate, 2),
        stocked_inputs=sorted(tree["hubs"]),
    )
    if count <= HANDCRAFT_LIMIT:
        return dict(row, reason="demand within the hand-craft limit")
    if hand < build:
        return dict(row, reason="hand crafting the demand is cheaper than hand crafting the cell")
    if saved < build:
        return dict(row, reason="the cell makes too little within the production window to pay for itself")
    return dict(row, qualifies=True, reason="cell pays for itself")


def choose_products(catalog, demand, *, enabled=None, chest=CHESTS[0]):
    """``(products, rows)``: greedy over ``demand`` (``{item: count}``), largest hand time first.

    Each item is priced with the products chosen before it stocked
    (``evaluate``: a machine that takes a stocked ingredient saves only the
    residual hand time) and kept only when the cell layout still fits.
    """
    order = sorted(demand, key=lambda i: (-hand_seconds(catalog, i, demand[i]), i))
    chosen, rates, rows = [], {}, {}
    for item in order:
        row = evaluate(catalog, item, demand[item], enabled=enabled, chest=chest, stocked=chosen, hub_rates=rates)
        if row["qualifies"] and len(chosen) >= MAX_PRODUCTS:
            row = dict(row, qualifies=False, reason=f"the cell already holds {MAX_PRODUCTS} products")
        if row["qualifies"]:
            try:
                layout(catalog, chosen + [item], chest=chest, enabled=enabled)
            except ValueError as exc:
                row = dict(row, qualifies=False, reason=f"no room in the cell layout: {exc}"[:120])
        if row["qualifies"]:
            chosen.append(item)
            rates[item] = row["units_per_minute"]
        rows[item] = row
    return chosen, rows


def candidates(catalog, jobs, observation, *, root=None):
    """Receipt field ``supply_cell_candidates``: per-item demand rows and the chosen products (in choice order)."""
    from .supply_demand import item_demand

    rows = item_demand(catalog, jobs, observation, horizon=DEMAND_HORIZON, root=root)
    demand = {item: row["count"] for item, row in rows.items() if row["direct_use"]}
    enabled = _enabled(observation)
    chest = choose_chest(enabled) or CHESTS[0]
    products, evaluated = choose_products(catalog, demand, enabled=enabled, chest=chest)
    return {
        "demand": demand,
        "current": {item: row["current"] for item, row in rows.items() if row["direct_use"]},
        "products": products,
        "rows": evaluated,
    }


def _enabled(observation):
    value = (observation or {}).get("enabled_recipes") or {}
    if isinstance(value, dict):
        return {name for name, on in value.items() if on}
    return set(value)


def choose_chest(enabled):
    return next((name for name in CHESTS if name in enabled), None)


# ----- layout --------------------------------------------------------------
def _xy(e):
    return (e["position"]["x"], e["position"]["y"])


def _direction(vector):
    return next(d for d, v in VECTORS.items() if v == tuple(vector))


def _add(p, v, k=1):
    return (p[0] + k * v[0], p[1] + k * v[1])


def _point(p):
    return {"x": p[0], "y": p[1]}


def _place(tree, chest_at, d, chest, rows):
    """Machine of ``tree`` at ``chest_at`` + 3 ``d`` feeding that chest, its input chest beyond, then its children."""
    facing = _direction(d)
    machine_at, input_at = _add(chest_at, d, 3), _add(chest_at, d, 6)
    rows["entities"] += [
        entity(INSERTER, *_add(chest_at, d, 1), facing),
        entity(MACHINE, *machine_at, recipe=tree["recipe"]),
        entity(INSERTER, *_add(chest_at, d, 5), facing),
        entity(chest, *input_at),
    ]
    rows["nodes"].append(
        {"item": tree["item"], "machine": _point(machine_at), "chest": _point(input_at), "raw": dict(tree["raw"])}
    )
    side = (d[1], -d[0])
    for child, way in zip(tree["children"], (d, side, (-side[0], -side[1]))):
        _place(child, input_at, way, chest, rows)


def _tiles(entities):
    return set().union(*[_GEOMETRY._occupied_by_plan([e]) for e in entities]) if entities else set()


class _Grid:
    """The cell under construction: entities, taken tiles, each product's chest and its machines."""

    def __init__(self, chest, origin):
        self.chest, self.origin = chest, origin
        self.entities, self.taken = [], set()
        self.chests = {}  # product -> its product chest position (a hub for machines that use it)
        self.nodes = {}  # product -> node rows of its machines (root first)

    def place(self, tree):
        for center in self._centers(tree):
            for sides in self._side_choices(tree, center):
                placed = self._try(tree, center, sides)
                if placed is not None:
                    return
        raise ValueError(f"supply cell has no free place for {tree['item']}")

    def _links(self, tree):
        """The chests the root machine touches besides its input chest: its product, then stocked ingredients."""
        return [tree["item"]] + sorted(tree["hubs"])

    def _centers(self, tree):
        fixed = [self.chests[i] for i in self._links(tree) if i in self.chests]
        if fixed:
            around = [_add(fixed[0], s, 3) for s in SIDES]
            return [c for c in around if all(any(_add(c, s, 3) == f for s in SIDES) for f in fixed)]
        if not self.entities:
            return [_add(self.origin, (-3, 0))]  # product chest at the origin, machine west of it
        bottom = max(t[1] for t in self.taken)
        return [(self.origin[0] - 3, bottom + 3 + k) for k in range(BELOW_TRIES)]

    def _side_choices(self, tree, center):
        """``{role: side}`` per arrangement; a role whose chest exists already must face it."""
        roles = [("product", tree["item"])] + ([("input", None)] if _fed(tree) else [])
        roles += [("stocked", item) for item in sorted(tree["hubs"])]
        forced = {}
        for role in roles:
            if role[1] in self.chests and role[0] != "input":
                side = next((s for s in SIDES if _add(center, s, 3) == self.chests[role[1]]), None)
                if side is None:
                    return
                forced[role] = side
        free_roles = [r for r in roles if r not in forced]
        free_sides = [s for s in SIDES if s not in forced.values()]
        for chosen in permutations(free_sides, len(free_roles)):
            yield {**forced, **dict(zip(free_roles, chosen))}

    def _try(self, tree, center, sides):
        new = [entity(MACHINE, *center, recipe=tree["recipe"])]
        chests, input_at = {}, None
        for (kind, item), side in sides.items():
            pick = (-side[0], -side[1]) if kind == "product" else side  # the product inserter picks from the machine
            new.append(entity(INSERTER, *_add(center, side, 2), _direction(pick)))
            at = _add(center, side, 3)
            if kind == "input":
                input_at = at
                new.append(entity(self.chest, *at))
            elif item not in self.chests:
                chests[item] = at
                new.append(entity(self.chest, *at))
        nodes = [
            {
                "item": tree["item"],
                "machine": _point(center),
                "chest": _point(input_at) if input_at else None,
                "raw": dict(tree["raw"]),
            }
        ]
        if input_at is not None:
            rows = {"entities": [], "nodes": []}
            way = sides[("input", None)]
            side = (way[1], -way[0])
            for child, d in zip(tree["children"], (way, side, (-side[0], -side[1]))):
                _place(child, input_at, d, self.chest, rows)
            new += rows["entities"]
            nodes += rows["nodes"]
        tiles = [_GEOMETRY._occupied_by_plan([e]) for e in new]
        union = set().union(*tiles)
        if sum(map(len, tiles)) != len(union) or union & self.taken:
            return None
        self.entities += new
        self.taken |= union
        self.chests.update(chests)
        self.nodes[tree["item"]] = nodes
        return nodes


def _covers(catalog, pole, e):
    reach = pole_radius(catalog, POLE) - 0.5
    px, py = pole
    return any(abs(tx - px) <= reach + 1e-6 and abs(ty - py) <= reach + 1e-6 for tx, ty in _tiles([e]))


def place_poles(catalog, entities):
    """Greedy poles: most uncovered machines/inserters first, every new pole within wire reach of one before."""
    needy = [e for e in entities if e["name"] in (MACHINE, INSERTER)]
    taken = _tiles(entities)
    xs = [t[0] for t in taken]
    ys = [t[1] for t in taken]
    free = [
        (x + 0.5, y + 0.5)
        for x in range(math.floor(min(xs)) - 1, math.floor(max(xs)) + 2)
        for y in range(math.floor(min(ys)) - 1, math.floor(max(ys)) + 2)
        if (x + 0.5, y + 0.5) not in taken
    ]
    wire = pole_reach(catalog, POLE)
    poles, uncovered = [], list(needy)
    while uncovered:
        near = [t for t in free if not poles or any(math.dist(t, p) <= wire for p in poles)]
        scored = sorted(near, key=lambda t: (-sum(_covers(catalog, t, e) for e in uncovered), t))
        if not scored:
            raise ValueError("supply cell poles cannot reach every machine")
        best = scored[0]
        if not any(_covers(catalog, best, e) for e in uncovered):
            # A relay towards the nearest uncovered entity keeps the chain connected.
            goal = min((_xy(e) for e in uncovered), key=lambda g: min(math.dist(g, p) for p in poles))
            best = min(near, key=lambda t: (math.dist(t, goal), t))
        poles.append(best)
        free.remove(best)
        uncovered = [e for e in uncovered if not _covers(catalog, best, e)]
        if len(poles) > len(needy) + 8:
            raise ValueError("supply cell pole placement does not converge")
    return [entity(POLE, x, y) for x, y in poles]


def _rates(catalog, trees):
    """Units/min per product; a product's stocked ingredients limit it by their own rate."""
    rates = {}

    def rate(item):
        if item not in rates:
            hubs = {h: rate(h) for h in trees[item]["hubs"]}
            rates[item] = units_per_minute(catalog, trees[item], hubs)
        return rates[item]

    for item in trees:
        rate(item)
    return rates


def layout(catalog, products, *, chest, enabled=None, origin=(0.5, 0.5)):
    """The cell plan for ``products``: entities, ports, per-product rows (product chest, machines, rates)."""
    stocked = frozenset(products)
    trees = {p: recipe_tree(catalog, p, enabled=enabled, stocked=stocked - {p}) for p in products}
    grid = _Grid(chest, origin)
    for item in sorted(products, key=lambda p: (-len(trees[p]["hubs"]), products.index(p))):
        grid.place(trees[item])
    rates = _rates(catalog, trees)
    ports, rows = [], []
    for item in products:
        output = _point(grid.chests[item])
        ports.append({"item": item, "kind": "item", "direction": "output", "position": dict(output)})
        for node in grid.nodes[item]:
            for raw in node["raw"]:
                ports.append({"item": raw, "kind": "item", "direction": "input", "position": dict(node["chest"])})
        rows.append(
            {
                "item": item,
                "output": output,
                "nodes": grid.nodes[item],
                "stocked_inputs": sorted(trees[item]["hubs"]),
                "units_per_minute": round(rates[item], 3),
                "hand_seconds_per_unit": round(hand_seconds(catalog, item, 1.0, stocked - {item}), 4),
            }
        )
    entities = grid.entities + place_poles(catalog, grid.entities)
    return {"entities": entities, "ports": ports, "products": rows, "chest": chest}


ARROWS = {(1, 0): ">", (-1, 0): "<", (0, -1): "^", (0, 1): "v"}


def render(design):
    """ASCII picture of a design: machine letters (legend), ``H`` product chest, ``c`` input chest, drop arrows, ``P``."""
    outputs = {(r["output"]["x"], r["output"]["y"]) for r in design["products"]}
    letters, cells = {}, {}
    for e in design["entities"]:
        if e["name"] == MACHINE:
            mark = letters.setdefault(e["recipe"], chr(ord("A") + len(letters)))
        elif e["name"] == INSERTER:
            vx, vy = VECTORS[e["direction"]]
            mark = ARROWS[(-vx, -vy)]
        elif e["name"] == POLE:
            mark = "P"
        else:
            mark = "H" if _xy(e) in outputs else "c"
        for tile in _GEOMETRY._occupied_by_plan([e]):
            cells[tile] = mark
    xs = [t[0] for t in cells]
    ys = [t[1] for t in cells]
    lines = []
    for y in range(math.floor(min(ys)), math.floor(max(ys)) + 1):
        lines.append(
            "".join(cells.get((x + 0.5, y + 0.5), ".") for x in range(math.floor(min(xs)), math.floor(max(xs)) + 1))
        )
    legend = ", ".join(f"{mark} {recipe}" for recipe, mark in letters.items())
    return "\n".join(lines + [legend])


def _area(entities, margin=1):
    tiles = _tiles(entities)
    xs = [t[0] for t in tiles]
    ys = [t[1] for t in tiles]
    return [[min(xs) - 0.5 - margin, min(ys) - 0.5 - margin], [max(xs) + 0.5 + margin, max(ys) + 0.5 + margin]]


def _shift(design, dx, dy):
    moved = deepcopy(design)

    def go(p):
        if p is not None:
            p["x"] += dx
            p["y"] += dy

    for e in moved["entities"]:
        go(e["position"])
    for port in moved["ports"]:
        go(port["position"])
    for row in moved["products"]:
        go(row["output"])
        for node in row["nodes"]:
            go(node["machine"])
            go(node["chest"])
    return moved


def _overlaps(a, b):
    return a[0][0] < b[1][0] and b[0][0] < a[1][0] and a[0][1] < b[1][1] and b[0][1] < a[1][1]


def _linked(design, chain, target):
    """The cell's entities plus its power link (the cell pole ``target`` is not repeated)."""
    return design["entities"] + [e for e in chain if e["position"] != target["position"]]


class SiteLand:
    """Static site-map facts (terrain, solid ore) for a cheap filter before the native survey.

    The filter only drops what ``SURVEY_LUA`` refuses anyway: ore inside the reserved area or under a
    link pole, an entity on water or unbuildable terrain. Unsurveyed tiles pass (the survey decides).
    Without a site map nothing is filtered.
    """

    def __init__(self, world=None):
        from .site.worldmap import LAND

        self.world, self.land = world, LAND
        self.ore = world.ore_tiles() if world is not None else {}

    def _terrain_blocked(self, tile):
        terrain = self.world.peek_terrain(math.floor(tile[0]), math.floor(tile[1]))
        return terrain is not None and terrain != self.land

    def design_error(self, builder, entities, area):
        if self.world is None:
            return None
        (x0, y0), (x1, y1) = area
        for x in range(math.floor(x0), math.ceil(x1)):
            for y in range(math.floor(y0), math.ceil(y1)):
                if (x, y) in self.ore:
                    return "ore_in_area"
        for e in entities:
            if any(self._terrain_blocked(t) for t in builder._occupied_by_plan([e])):
                return "water_or_unbuildable"
        return None

    def link_error(self, chain):
        if self.world is None:
            return False
        for e in chain:
            tile = (math.floor(e["position"]["x"]), math.floor(e["position"]["y"]))
            if tile in self.ore or self._terrain_blocked(tile):
                return True
        return False


SURVEY_LUA = (
    """local plans=helpers.json_to_table(PAYLOAD);local legal={};local clearable={};local zones=helpers.json_to_table(ZONES)
"""
    + LINK_POLE_LUA
    + """
for i,p in ipairs(plans) do
 local ok=s.count_entities_filtered{area=p.reserved_area,type="resource"}==0
 if ok and link_closed(p.entities,zones) then ok=false end
 if ok then for _,e in pairs(s.find_entities_filtered{area=p.reserved_area,force=f}) do
  if e.type~="character" and e.type~="electric-pole" then ok=false;break end end end
 local natural=false
 if ok then for _,e in ipairs(p.entities) do
  local q=e.position
  if s.count_entities_filtered{area={{q.x-.5,q.y-.5},{q.x+.5,q.y+.5}},type="resource"}>0 then ok=false;break end
  local old=target(q,e.name)
  if not (old and old.force==f and old.type=="electric-pole")
   and not s.can_place_entity{name=e.name,position=q,direction=e.direction,force=f} then
   if s.can_place_entity{name=e.name,position=q,direction=e.direction,force=f,
    build_check_type=defines.build_check_type.manual_ghost,forced=true} then natural=true else ok=false;break end
  end
 end end
 if ok and natural then clearable[#clearable+1]=i elseif ok then legal[#legal+1]=i end
end
return {ok=true,legal=legal,clearable=clearable}"""
)


def _indices(value):
    return list(value.values()) if isinstance(value, dict) else list(value or [])


# ----- per-product retirement (node graph) -----------------------------------
def retired_products(state):
    """Products retired one by one (``retire_product``): no stock hook, no own feed, never re-proposed."""
    return set(state.get("retired_products") or {})


def _closure(state, items):
    """``items`` and, transitively, the stocked ingredients their machines take from other product chests."""
    rows = {r["item"]: r for r in state.get("products", [])}
    seen, todo = set(), [i for i in items if i in rows]
    while todo:
        item = todo.pop()
        if item not in seen:
            seen.add(item)
            todo += [h for h in rows[item].get("stocked_inputs") or () if h in rows]
    return seen


def kept_products(state):
    """Products whose machines stay: not retired, or a stocked ingredient of one that is not (shared machines)."""
    retired = retired_products(state)
    return _closure(state, [r["item"] for r in state.get("products", []) if r["item"] not in retired])


def dismantled_products(state):
    """Retired products no remaining product needs: their machines, inserters and chests are mined."""
    return retired_products(state) - kept_products(state)


def owned_entities(state, item):
    """Plan entities that serve only ``item``: its machines, their inserters, its input chests and product chest.

    From the node graph, not from names: a machine is one of the product's
    nodes; an inserter belongs to the machine it touches (2 tiles from the
    machine centre on one axis, the chest beyond); a chest belongs to the
    product whose output or input chest it is. A stocked ingredient's chest
    (the shared gear chest) belongs to that ingredient, not to its takers.
    """
    row = next((r for r in state.get("products", []) if r["item"] == item), None)
    if row is None:
        return []
    machines = {(n["machine"]["x"], n["machine"]["y"]) for n in row["nodes"]}
    chests = {(n["chest"]["x"], n["chest"]["y"]) for n in row["nodes"] if n.get("chest")}
    chests.add((row["output"]["x"], row["output"]["y"]))
    owned = []
    for e in state["plan"]["entities"]:
        x, y = _xy(e)
        if e["name"] == MACHINE and (x, y) in machines:
            owned.append(e)
        elif e["name"] in CHESTS and (x, y) in chests:
            owned.append(e)
        elif e["name"] == INSERTER and any(sorted((abs(x - mx), abs(y - my))) == [0, 2] for mx, my in machines):
            owned.append(e)
    return owned


def waits_on_cell(job, item):
    """An active job waits for ``item`` from the cell's chest (not from a permanent row's chest)."""
    if job.get("status") not in ACTIVE or f"machine-made {item}" not in str(job.get("reason", "")):
        return False
    machine = (job.get("evidence") or {}).get("machine")
    if not isinstance(machine, dict):
        return True  # source unknown: assume the cell
    return machine.get("source") == CAPABILITY or "wait_factor" in machine


# ----- controller ------------------------------------------------------------
class SupplyCell:
    """One cell per map; state ``supply-cell.json``, board block ``supply_cell``."""

    def __init__(self, game, bootstrap, builder, catalog, *, site=None, rows_stock=None):
        self.game, self.bootstrap, self.builder, self.catalog = game, bootstrap, builder, catalog
        self.site = site
        self.rows_stock = rows_stock  # produce rows hook: a producing row is the permanent source
        self.root = Path(game.cfg.runtime_dir)
        self.path = self.root / STATE_FILE

    # state
    def state(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def _save(self, state):
        _atomic_json(self.path, state)

    def _live(self, obs):
        """The saved state when it belongs to this world and catalog, else {}."""
        state = self.state()
        if state.get("world_id") != obs.get("world_id") or state.get("catalog_fingerprint") != self.catalog.fingerprint:
            return {}
        return state

    def _jobs(self, obs):
        path = self.root / "jobs.json"
        if not path.exists():
            return []
        ledger = json.loads(path.read_text(encoding="utf-8"))
        if ledger.get("world_id") != obs.get("world_id"):
            return []
        return [job for job in ledger.get("jobs", {}).values() if job.get("world_id") == obs.get("world_id")]

    def _demand_rows(self, obs):
        from .supply_demand import item_demand

        return item_demand(self.catalog, self._jobs(obs), obs, horizon=DEMAND_HORIZON, root=self.root)

    def demand(self, obs):
        """Units of each item in the hardware of the next DEMAND_HORIZON steps (pre-production target)."""
        return {item: row["count"] for item, row in self._demand_rows(obs).items()}

    def current_demand(self, obs):
        """Units of each item in the hardware of the steps whose jobs are in flight."""
        return {item: row["current"] for item, row in self._demand_rows(obs).items()}

    def contested_plates(self, obs):
        """Raw items another active job is waiting for (its reason or evidence names the item)."""
        from .early_start import contested_plates  # one rule for the supply cell and early starts

        return contested_plates(self._jobs(obs), exclude=(CAPABILITY,))

    def research_plates(self, obs):
        """Raw items a research job is waiting for: the cell takes none of them, not even for its own proof.

        Research is the critical path. With a higher job priority the cell
        swallowed every plate while the science machines stood empty for
        minutes (seed 2644599892: "waiting for drill-fed iron-plate", have 0).
        """
        from .early_start import contested_plates
        from .jobs import RESEARCH_CAPABILITIES

        jobs = [job for job in self._jobs(obs) if job.get("capability") in RESEARCH_CAPABILITIES]
        return contested_plates(jobs)

    # site
    def prepare(self, obs, products):
        enabled = _enabled(obs)
        chest = choose_chest(enabled)
        if chest is None:
            return {"ok": False, "reason": "supply_cell_chest_recipe_locked"}
        try:
            canonical = layout(self.catalog, products, chest=chest, enabled=enabled)
        except ValueError as exc:
            return {"ok": False, "reason": "supply_cell_design_unsupported", "detail": str(exc)[:200]}
        networks = supplied_networks(obs)
        poles = [
            e for e in obs.get("entities", []) if e.get("name") == POLE and e.get("electric_network_id") in networks
        ]
        if not poles:
            return {"ok": False, "reason": "no_energized_source_network"}
        board = Board(self.game, self.builder, self.catalog)
        if board.state and board.state.get("world_id") != obs["world_id"]:
            return {"ok": False, "reason": "board_world_changed"}
        blocks = board.state.get("blocks", {})
        planned = planned_unbuilt_hardware(self.builder, obs, blocks)
        zones = self._zones(obs)
        if isinstance(zones, dict):
            return zones
        land = self._site_land(obs)
        rejected = Counter()
        reference = poles[0]["position"]
        bx, by = math.floor(reference["x"]) + 0.5, math.floor(reference["y"]) + 0.5
        reach = range(-SITE_REACH, SITE_REACH + 1)
        offsets = sorted(
            ((SITE_PITCH * i, SITE_PITCH * j) for i in reach for j in reach), key=lambda o: (math.hypot(*o), o)
        )
        found, link_only = [], []
        for dx, dy in offsets:
            design = _shift(canonical, bx + dx - 0.5, by + dy - 0.5)
            area = _area(design["entities"])
            if any(_overlaps(area, b["reserved_area"]) for b in blocks.values() if b.get("reserved_area")):
                continue
            if any(_overlaps(area, z) for z in zones):
                rejected["plan_zone"] += 1
                continue
            why = land.design_error(self.builder, design["entities"], area)
            if why:
                rejected[why] += 1
                continue
            cell_poles = [e for e in design["entities"] if e["name"] == POLE]
            target = min(cell_poles, key=lambda e: min(math.dist(_xy(e), _xy(p)) for p in poles))
            source = min(poles, key=lambda p: math.dist(_xy(p), _xy(target)))
            # Both chain shapes are candidates: the survey takes the first legal one, so a chain that
            # meets ore or a mine (LINK_POLE_LUA) leaves the other shape (seed 1032498969).
            shapes = 0
            for horizontal_first in (True, False):
                chain = pole_chain(source["position"], target["position"], horizontal_first=horizontal_first)
                why = self._link_error(design, area, chain, target, zones, land, planned)
                if why:
                    rejected[why] += 1
                    continue
                found.append(dict(design, entities=_linked(design, chain, target), reserved_area=area))
                shapes += 1
            if not shapes:
                link_only.append((design, area, target))
            if len(found) >= MAX_SITE_CANDIDATES:
                break
        if len(found) < HOP_LINK_BELOW:
            # Straight chains cross plan zones or ore around a lakeside plant (seed 4058652641: 105 chain
            # shapes in a plan zone, 2 sites left): the nearest such sites get a pole-hop route that keeps
            # off ore, mines and other blocks (power_grid.plan_connection) instead.
            hop_zones = self._zones(obs, hop_link=True)
            for design, area, target in link_only[:HOP_LINK_SITES]:
                others = [e for e in design["entities"] if e is not target]
                hop = plan_connection(
                    self.game, self.builder, obs, target["position"], reserved=others, keep_out=hop_zones
                )
                if not hop.get("ok"):
                    rejected["hop_link_" + str(hop.get("reason"))[:40]] += 1
                    continue
                why = self._link_error(design, area, hop["entities"], target, hop_zones, land, planned)
                if why:
                    rejected["hop_" + why] += 1
                    continue
                found.append(dict(design, entities=_linked(design, hop["entities"], target), reserved_area=area))
        if not found:
            return {
                "ok": False,
                "reason": "no_supply_cell_site_off_ore_and_plan_zones",
                "rejected_by": dict(rejected),
                "plan_needs": make_needs(
                    "site",
                    "no_supply_cell_site_off_ore_and_plan_zones",
                    block=BLOCK,
                    rejected_by=dict(rejected),
                ),
            }
        payload = json.dumps(json.dumps(found, separators=(",", ":")))
        mines = json.dumps(json.dumps(_mining_zones(self.game, obs), separators=(",", ":")))
        surveyed = self.game.query(SURVEY_LUA.replace("ZONES", mines).replace("PAYLOAD", payload))
        if not isinstance(surveyed, dict) or not surveyed.get("ok"):
            return {"ok": False, "reason": (surveyed or {}).get("reason", "supply_cell_site_survey_failed")}
        chosen, clear = None, None
        legal = _indices(surveyed.get("legal"))
        if legal:
            chosen = found[legal[0] - 1]
        else:
            from .planning import preflight

            for index in _indices(surveyed.get("clearable")):
                check = preflight(self.game, self.builder, obs, found[index - 1]["entities"])
                if check.get("ok"):
                    chosen, clear = found[index - 1], check["clear_obstacles"]
                    break
        if chosen is None:
            return {
                "ok": False,
                "reason": "no_clear_supply_cell_site",
                "candidates": len(found),
                "rejected_by": dict(rejected),
            }
        extra = {"clear_obstacles": clear, "clearance_world_id": obs["world_id"]} if clear else {}
        plan = _plan(
            chosen["entities"],
            chosen["ports"],
            template=TEMPLATE,
            layout_policy="pcb-block-v1",
            reserved_area=chosen["reserved_area"],
            **extra,
        )
        return {
            "ok": True,
            "schema_version": 1,
            "world_id": obs["world_id"],
            "catalog_fingerprint": self.catalog.fingerprint,
            "products": chosen["products"],
            "plan": plan,
            "phase": "build",
        }

    def _link_error(self, design, area, chain, target, zones, land, planned):
        """Why the power link ``chain`` (poles to the cell pole ``target``) cannot serve ``design``, or None."""
        entities = _linked(design, chain, target)
        tiles = [self.builder._occupied_by_plan([e]) for e in entities]
        if sum(map(len, tiles)) != len(set().union(*tiles)):
            return "link_overlap"
        if any(_overlaps(_area([e], 0), z) for e in chain for z in zones):
            return "link_in_plan_zone"
        if land.link_error(chain):
            return "link_on_site_map_ore_or_water"
        if hardware_conflicts(self.builder, entities, planned):
            return "planned_hardware"
        return None

    def _site_land(self, obs):
        """:class:`SiteLand` of this world's site map (no filter without a site service or map)."""
        if self.site is None:
            return SiteLand()
        from .site.planmodel import SiteError

        try:
            return SiteLand(self.site.world(obs["world_id"]))
        except (SiteError, OSError, ValueError, KeyError, AttributeError):
            return SiteLand()

    def _zones(self, obs, *, hop_link=False):
        """Site-plan zone rects (bus band, mining, smelting, corridors, allocations) as areas.

        ``hop_link``: only the zones a pole-hop power link must keep out of (``HOP_LINK_HARD_ZONES``).
        """
        if self.site is None:
            return []
        from .site.planmodel import SiteError

        try:
            world = self.site.world(obs["world_id"])
        except SiteError as exc:
            return {"ok": False, "reason": "supply_cell_site_plan_unavailable", "detail": str(exc)[:200]}
        from .remedy import option

        # Declared relaxation (remedy rung ``relax:supply_cell_late_zones``): the temporary cell may stand
        # in zones that are built long after it retires (district rows, rail).
        skip = LATE_ZONE_PREFIXES if option("supply_cell_late_zones") else ()
        keep = HOP_LINK_HARD_ZONES if hop_link else None
        return [
            [[r.x0, r.y0], [r.x1, r.y1]]
            for owner, r in world.zones()
            if not (skip and str(owner).startswith(skip)) and (keep is None or str(owner).startswith(keep))
        ]

    def _publish(self, obs, state):
        board = Board(self.game, self.builder, self.catalog)
        board.refresh(force=True)
        if not board.state:
            board.state = {
                "schema_version": 1,
                "world_id": obs["world_id"],
                "catalog_fingerprint": self.catalog.fingerprint,
                "blocks": {},
            }
        if (
            board.state.get("world_id") != obs["world_id"]
            or board.state.get("catalog_fingerprint") != self.catalog.fingerprint
        ):
            return {"status": "blocked", "reason": "supply_cell_board_identity_changed"}
        if board.state["blocks"].get(BLOCK) != state["plan"]:
            board.state["blocks"][BLOCK] = state["plan"]
            _atomic_json(board.path, board.state)
        return None

    # execution
    def step(self, obs, parameters):
        validate_parameters(parameters)
        if parameters.get("retire"):
            return self._retire(obs)
        if "retire_product" in parameters:
            return self._retire_product(obs, parameters["retire_product"])
        state = self.state()
        if not state:
            prepared = self.prepare(obs, parameters["products"])
            if not prepared.get("ok"):
                return {"status": "blocked", **prepared}
            prepared.pop("ok")
            state = prepared
            self._save(state)
        if not self._live(obs):
            return {"status": "blocked", "reason": "supply_cell_world_or_catalog_changed"}
        if state.get("phase") in ("retiring", "retired"):
            return {"status": "blocked", "reason": "supply_cell_retired"}
        locked = sorted(self._recipes(state) - _enabled(obs))
        if locked:
            return {"status": "blocked", "reason": "supply_cell_recipes_locked", "missing": locked}
        published = self._publish(obs, state)
        if published:
            return published
        result = self.builder.ensure_plan(obs, state["plan"])
        if result.get("status") != "succeeded":
            return result
        bar = self._bar(obs, state)
        if bar is not None:
            return bar
        observed = dict(state.get("output_observations", {}))
        evidence = self._output_proof(obs, state, observed)
        changed = observed != state.get("output_observations", {})
        if changed:
            state["output_observations"] = observed
        if evidence is not None:
            state["phase"] = "verified"
            self._save(state)
            return {
                "status": "succeeded",
                "reason": "hand-fed supply cell stocks machine-made items",
                "evidence": evidence,
            }
        if changed:
            self._save(state)
        feed = self.feed_action(obs, reserve=0, acquire=True, minimum=PROOF_UNITS)
        if feed is not None:
            return feed
        return {"status": "waiting", "reason": "waiting for machine-made products in the supply cell"}

    def _recipes(self, state):
        return {e["recipe"] for e in state["plan"]["entities"] if e.get("recipe")}

    def _bar(self, obs, state):
        from .production_rows import BAR_LUA

        from .blocks.stock_tail import BAR_RECHECK_TICKS, adaptive_stacks

        # The bar follows the upcoming demand of each product; it is looked at
        # again every BAR_RECHECK_TICKS, not set once.
        checked = state.get("bars_tick")
        tick = obs.get("tick", 0)
        if isinstance(checked, (int, float)) and 0 <= tick - checked < BAR_RECHECK_TICKS:
            return None
        demand = self.demand(obs)
        done = set()
        gone = dismantled_products(state)
        for row in state["products"]:
            if row["item"] in gone:
                continue
            key = f"{row['output']['x']},{row['output']['y']}"
            name = self._chest_name(state)
            payload = json.dumps(json.dumps({"name": name, "position": row["output"]}))
            native = self.game.query(BAR_LUA.replace("PAYLOAD", payload))
            if not isinstance(native, dict) or not native.get("ok"):
                return {"status": "blocked", **(native if isinstance(native, dict) else {"reason": "bar_query_failed"})}
            stack = (self.catalog.items.get(row["item"]) or {}).get("stack_size")
            wanted = adaptive_stacks(demand.get(row["item"]), stack, native.get("size"))
            if native.get("slots") != wanted:
                return {"type": "bar", "name": name, "position": dict(row["output"]), "slots": wanted}
            done.add(key)
        state["bars"] = sorted(done)
        state["bars_tick"] = tick
        self._save(state)
        return None

    def _chest_name(self, state):
        # Every chest of the cell has the same name; a dismantled product's chest is no longer in the plan.
        outputs = [r["output"] for r in state["products"]]
        found = [e["name"] for e in state["plan"]["entities"] if e["position"] in outputs]
        return found[0] if found else state.get("chest_name", CHESTS[0])

    def _find(self, obs, name, position):
        return next(
            (e for e in obs.get("entities", []) if e.get("name") == name and e.get("position") == position), None
        )

    def proof(self, obs):
        state = self._live(obs)
        if not state or state.get("phase") == "retired":
            return None
        return self._output_proof(obs, state, dict(state.get("output_observations", {})))

    def _output_proof(self, obs, state, observed):
        """Shared outputs can be consumed by their neighbours between observations."""
        chest = self._chest_name(state)
        rows = []
        complete = True
        legacy = state.get("phase") == "verified" and "output_observations" not in state
        gone = dismantled_products(state)
        for row in state["products"]:
            if row["item"] in gone:
                continue
            machines = [self._find(obs, MACHINE, node["machine"]) for node in row["nodes"]]
            if any(m is None or m.get("products_finished", 0) < 1 for m in machines):
                observed.pop(row["item"], None)
                complete = False
                continue
            if any(m.get("recipe") != node_recipe for m, node_recipe in zip(machines, self._node_recipes(state, row))):
                return None
            box = self._find(obs, chest, row["output"])
            if not box:
                return None
            item = row["item"]
            stock = int((box.get("inventory") or {}).get(item, 0))
            units = [box.get("unit_number"), *(m.get("unit_number") for m in machines)]
            counts = [m["products_finished"] for m in machines]
            prior = observed.get(item)
            if prior and (
                prior["units"] != units
                or prior["tick"] > obs["tick"]
                or any(now < before for now, before in zip(counts, prior["counts"]))
            ):
                del observed[item]
                prior = None
            if not legacy and not prior and stock > 0 and all(units):
                prior = observed[item] = dict(units=units, counts=counts, tick=obs["tick"], stock=stock)
            # Legacy verified cells predate per-output observations.
            if not legacy and not prior:
                complete = False
            rows.append(
                {
                    "item": row["item"],
                    "chest_unit": box.get("unit_number"),
                    "chest_stock": stock,
                    "observed_stock": prior and prior["stock"],
                    "observed_tick": prior and prior["tick"],
                    "machine_products_finished": counts,
                }
            )
        if not complete:
            return None
        return {
            "tick": obs.get("tick"),
            "products": rows,
            "scope": "machine output observed in each capped chest during commissioning",
        }

    def _node_recipes(self, state, row):
        by_position = {(e["position"]["x"], e["position"]["y"]): e.get("recipe") for e in state["plan"]["entities"]}
        return [by_position.get((n["machine"]["x"], n["machine"]["y"])) for n in row["nodes"]]

    # feeding
    def _active_products(self, obs, state):
        """Products still fed: not retired and no producing permanent row, plus the stocked ingredients they take."""
        retired = retired_products(state)
        own = []
        for row in state["products"]:
            if row["item"] in retired:
                continue
            permanent = self.rows_stock(obs, row["item"]) if self.rows_stock is not None else None
            if permanent is None or permanent.get("status") != "producing":
                own.append(row["item"])
        fed = _closure(state, own)  # a shared gear machine is fed while a fed belt machine takes its gears
        return [row for row in state["products"] if row["item"] in fed]

    def feed_targets(self, obs, state, *, minimum=0, demand=None, contested=frozenset()):
        """``[(deficit, item, chest position)]`` from the demand of each fed product, largest first.

        need = max(minimum, demand - product stock - carried) product units,
        demand = the whole upcoming demand (pre-production), or only the steps
        in flight for a ``contested`` plate; target = min(FEED_CAP, ceil(need x
        raw per unit)) per input chest and item.
        """
        only = None if demand is None else set(demand)  # an explicit demand feeds only its products
        upcoming = self.demand(obs) if demand is None else demand
        current = self.current_demand(obs) if demand is None and contested else upcoming
        # Stop feeding a proof batch once it was seen, unless another
        # unproven product still needs it as an intermediate.
        pending = None
        if minimum and demand is None and state.get("output_observations"):
            missing = [r["item"] for r in state["products"] if r["item"] not in state["output_observations"]]
            pending = _closure(state, missing)
        chest = self._chest_name(state)
        carried = obs.get("inventory") or {}
        rows = []
        for row in self._active_products(obs, state):
            if only is not None and row["item"] not in only:
                continue
            box = self._find(obs, chest, row["output"])
            stock = int(((box or {}).get("inventory") or {}).get(row["item"], 0)) + int(carried.get(row["item"], 0))
            for node in row["nodes"]:
                if not node.get("chest"):
                    continue
                inside = (self._find(obs, chest, node["chest"]) or {}).get("inventory") or {}
                for item, per_unit in node["raw"].items():
                    wanted = (current if item in contested else upcoming).get(row["item"], 0)
                    floor = minimum if pending is None or row["item"] in pending else 0
                    need = max(floor, wanted - stock)
                    target = min(FEED_CAP, math.ceil(need * per_unit - 1e-9))
                    deficit = target - int(inside.get(item, 0))
                    if deficit > 0 and deficit >= min(FEED_BATCH, target):
                        rows.append((deficit, item, node["chest"]))
        return sorted(rows, key=lambda r: (-r[0], r[1], r[2]["x"], r[2]["y"]))

    def feed_action(self, obs, *, reserve, acquire=False, collect=False, minimum=0, demand=None):
        """One insert into the hungriest input chest, or the collection that precedes it, or None."""
        state = self._live(obs)
        if not state or state.get("phase") in ("retiring", "retired"):
            return None
        chest = self._chest_name(state)
        contested = self.contested_plates(obs) if demand is None or collect else set()
        research = self.research_plates(obs)
        for deficit, item, position in self.feed_targets(
            obs, state, minimum=minimum, demand=demand, contested=contested if demand is None else set()
        ):
            if item in research:
                continue
            held = int((obs.get("inventory") or {}).get(item, 0)) - reserve
            if held >= min(deficit, FEED_BATCH):
                count = min(deficit, held)
                if count <= SMALL_TRANSFER and item not in contested:
                    # A tiny feed carries the hands' surplus too (up to one feed batch), so the
                    # next increments of demand need no visit (aud-1114-0930: 286 of 305 wood
                    # feeds were 1-2 wood; 1-plate feeds ran 91 times in a row). Never plates a
                    # waiting job needs (contested), and plates only beyond FEED_RESERVE in the
                    # hands: the construction stock stays with the actor.
                    spare = held
                    if item in PLATE_ITEMS:
                        spare = min(held, held + reserve - max(reserve, FEED_RESERVE))
                    inside = int(((self._find(obs, chest, position) or {}).get("inventory") or {}).get(item, 0))
                    count = max(count, min(spare, FEED_BATCH, FEED_CAP - inside))
                return {
                    "type": "insert",
                    "name": chest,
                    "position": dict(position),
                    "inventory": "chest",
                    "item": item,
                    "count": count,
                    "reason": f"feed the supply cell {item}",
                }
            if acquire:
                return self.bootstrap.ensure_item(obs, item, reserve + deficit)
            if collect and item not in contested:  # never collect plates a waiting job needs
                taken = self.bootstrap._take_output(obs, item, deficit)
                if taken is not None:
                    return taken
        return None

    def upkeep(self, obs):
        """Shared-upkeep feed: only plates beyond FEED_RESERVE in the character's hands."""
        state = self._live(obs)
        if state.get("phase") != "verified":
            return None
        return self.feed_action(obs, reserve=FEED_RESERVE)

    def idle_feed(self, obs):
        """Idle lane: may also collect furnace plates (batched) to feed the cell, for the bill in flight only.

        The cell is the transitional layer: an idle pass feeds it only for the
        hardware of the steps whose jobs are active (``current_demand``, a named
        shortfall of the build bill), never for the DEMAND_HORIZON pre-production.
        On eval-4177156614 the idle lane made 75 feeds and 36 plate collections in
        the 18 minutes the bus waited for plates (taken off its trunk).
        """
        state = self._live(obs)
        if state.get("phase") != "verified":
            return None
        current = {item: count for item, count in self.current_demand(obs).items() if count > 0}
        if not current:
            return None
        return self.feed_action(obs, reserve=0, collect=True, demand=current)

    # construction stock hook
    def stock(self, obs, item):
        """``machine_stock`` hook result for ``item`` (see ``machine_stock``), or None when the cell does not make it.

        producing: collect, wait above HANDCRAFT_LIMIT. starved (+ ``feed``): no
        plates inside and no recent progress. slow: the time rule prefers
        hand crafting. stalled/broken: hand crafting resumes.
        """
        state = self._live(obs)
        row = next((r for r in state.get("products", []) if r["item"] == item), None)
        if row is None or state.get("phase") == "retired" or item in retired_products(state):
            return None
        if state.get("phase") not in ("verified", "retiring"):
            return {"status": "building", "item": item}
        chest = self._chest_name(state)
        box = self._find(obs, chest, row["output"])
        machines = [self._find(obs, MACHINE, node["machine"]) for node in row["nodes"]]
        if box is None or any(m is None for m in machines):
            return {"status": "broken", "item": item, "reason": "supply cell chest or machine missing"}
        stock = int((box.get("inventory") or {}).get(item, 0))
        finished = sum(int(m.get("products_finished") or 0) for m in machines)
        idle = self._idle_ticks(obs, state, finished)
        result = {
            "item": item,
            "stock": stock,
            "chest": {"name": chest, "position": dict(row["output"])},
            # time rule inputs for ensure_item (construction_supply._waiting_pays)
            "wait_seconds_per_unit": round(60.0 / row["units_per_minute"], 4),
            "hand_seconds_per_unit": row["hand_seconds_per_unit"],
            "wait_factor": WAIT_FACTOR,
            "source": CAPABILITY,  # a waiting job's evidence names the cell (waits_on_cell)
        }
        if stock > 0:
            return dict(result, status="producing")
        if state.get("phase") == "retiring":
            return dict(result, status="stalled")
        fed = all(
            int(((self._find(obs, chest, node["chest"]) or {}).get("inventory") or {}).get(raw, 0)) >= math.ceil(per)
            for node in row["nodes"]
            if node.get("chest")
            for raw, per in node["raw"].items()
        )
        if not fed and idle > PROGRESS_WRITE_TICKS:
            missing = max(PROOF_UNITS, HANDCRAFT_LIMIT + 1)
            feed = self.feed_action(obs, reserve=0, demand={item: missing}, minimum=missing)
            return dict(result, status="starved", **({"feed": feed} if feed else {}))
        if idle > STALL_TICKS:
            return dict(result, status="stalled", ticks_without_progress=idle)
        return dict(result, status="producing", ticks_without_progress=idle)

    def intermediate_take(self, obs, item, missing):
        """Before hand crafting ``missing`` ``item``: a batched collection of a direct ingredient the cell stocks, or None.

        Only the ingredients the craft still lacks are taken (recipe amount x
        runs - carried), through ``_take_output`` (batch rule, owned input
        chests excluded), so the craft queue only does the final assembly.
        """
        state = self._live(obs)
        if state.get("phase") not in ("verified", "retiring") or missing < 1:
            return None
        recipe = self.catalog.recipe_for_product(item)
        if not recipe:
            return None
        runs = math.ceil(missing / _out_amount(recipe, item))
        retired = retired_products(state)
        stocked = {row["item"]: row for row in state["products"] if row["item"] not in retired}
        carried = obs.get("inventory") or {}
        chest = self._chest_name(state)
        for row in recipe.get("ingredients") or ():
            name = row.get("name")
            if row.get("type", "item") != "item" or name == item or name not in stocked:
                continue
            lacking = math.ceil(row["amount"] * runs) - int(carried.get(name, 0))
            box = self._find(obs, chest, stocked[name]["output"])
            if lacking < 1 or int(((box or {}).get("inventory") or {}).get(name, 0)) < 1:
                continue
            taken = self.bootstrap._take_output(obs, name, lacking)
            if taken is not None:
                return taken
        return None

    def _idle_ticks(self, obs, state, finished):
        tick = int(obs.get("tick") or 0)
        seen = state.get("progress") or {}
        key = ",".join(r["item"] for r in state["products"])
        last = seen.get(key)
        if last is None or finished > last["finished"]:
            if last is None or tick - last.get("written", -PROGRESS_WRITE_TICKS) >= PROGRESS_WRITE_TICKS:
                state.setdefault("progress", {})[key] = {"finished": finished, "tick": tick, "written": tick}
                self._save(state)
            return 0
        return max(0, tick - last["tick"])

    # retirement
    def _retire(self, obs):
        state = self.state()
        if not state:
            return {"status": "succeeded", "reason": "no supply cell to retire", "evidence": {"tick": obs.get("tick")}}
        if not self._live(obs):
            return {"status": "blocked", "reason": "supply_cell_world_or_catalog_changed"}
        if state.get("phase") != "retired":
            if state.get("phase") != "retiring":
                state["phase"] = "retiring"  # feeding stops now
                state["retiring_tick"] = obs.get("tick")
                self._save(state)
            products = {r["item"] for r in state["products"]} - retired_products(state)
            markers = [f"machine-made {p}" for p in sorted(products)]
            dependent = obsolete.active_jobs(self._jobs(obs), exclude=(CAPABILITY,), reason_markers=markers)
            if dependent and markers:  # no markers would match every active job
                return {
                    "status": "waiting",
                    "reason": "supply_cell_retire_waits_for_dependent_jobs",
                    "evidence": {"jobs": dependent},
                }
            draining = self._plates_inside(obs, state)
            waited = int(obs.get("tick") or 0) - int(state.get("retiring_tick") or obs.get("tick") or 0)
            if draining and waited < DRAIN_TICKS:
                return {
                    "status": "waiting",
                    "reason": "supply_cell_retire_drains_input_chests",
                    "evidence": {"plates": draining, "ticks_left": DRAIN_TICKS - waited},
                }
            for e in self._demolition_order(state):
                live = self._find(obs, e["name"], e["position"])
                action = obsolete.guarded_mine(
                    live and dict(live, position=e["position"]),
                    obs["world_id"],
                    "demolish the retired temporary supply cell",
                )
                if action is not None:
                    return action
            obsolete.release_block(Path(self.game.cfg.runtime_dir) / "pcb-board.json", obs["world_id"], BLOCK)
            obsolete.mark_retired(state, obs.get("tick"))
            self._save(state)
        evidence = self.retire_proof(obs)
        if evidence is None:
            return {"status": "waiting", "reason": "supply_cell_demolition_not_observed_yet"}
        return {
            "status": "succeeded",
            "reason": "temporary supply cell demolished and its block released",
            "evidence": evidence,
        }

    def _retire_product(self, obs, item):
        """Retire one product whose permanent ``produce`` row is producing (obsolete-block rule, one product).

        Record it retired (stock hook and own feed stop), then mine the machines,
        inserters and chests that serve only the products no remaining product
        needs (``dismantled_products``; the chest contents return to the
        inventory), and drop them from the board block so their tiles are free.
        A shared machine (gears for a remaining belt machine) stays.
        """
        state = self.state()
        products = [r["item"] for r in state.get("products", [])]
        if not state or item not in products:
            return {"status": "succeeded", "reason": "not a supply cell product", "evidence": {"tick": obs.get("tick")}}
        if not self._live(obs):
            return {"status": "blocked", "reason": "supply_cell_world_or_catalog_changed"}
        if state.get("phase") in ("retiring", "retired"):
            return {
                "status": "succeeded",
                "reason": "the whole supply cell retires",
                "evidence": self.retire_product_proof(obs, item),
            }
        if state.get("phase") != "verified":
            return {"status": "blocked", "reason": "supply_cell_not_verified"}
        if item not in retired_products(state):
            permanent = self.rows_stock(obs, item) if self.rows_stock is not None else None
            if not isinstance(permanent, dict) or permanent.get("status") != "producing":
                return {
                    "status": "blocked",
                    "reason": "supply_cell_product_has_no_producing_row",
                    "evidence": {"item": item, "row": (permanent or {}).get("status")},
                }
            waiting = [
                j.get("key") for j in self._jobs(obs) if j.get("capability") != CAPABILITY and waits_on_cell(j, item)
            ]
            if waiting:
                return {
                    "status": "waiting",
                    "reason": "supply_cell_retire_waits_for_dependent_jobs",
                    "evidence": {"item": item, "jobs": waiting},
                }
            state.setdefault("retired_products", {})[item] = obs.get("tick")  # feeding and the stock hook stop now
            state["chest_name"] = self._chest_name(state)
            self._save(state)
        remove = [e for p in sorted(dismantled_products(state)) for e in owned_entities(state, p)]
        live = [(e, self._find(obs, e["name"], e["position"])) for e in remove]
        room = obsolete.room_action(obs, obsolete.slots_needed(self.catalog, [x for _, x in live if x]))
        if room is not None:
            return room
        rank = {INSERTER: 0, MACHINE: 1}
        for e, found in sorted(live, key=lambda pair: rank.get(pair[0]["name"], 2)):
            action = obsolete.guarded_mine(
                found and dict(found, position=e["position"]),
                obs["world_id"],
                f"demolish the supply cell machines that only made the retired {item}",
            )
            if action is not None:
                return action
        if remove:
            self._release_entities(state, remove)
            self._save(state)
            published = self._publish(obs, state)
            if published:
                return published
        evidence = self.retire_product_proof(obs, item)
        if evidence is None:
            return {"status": "waiting", "reason": "supply_cell_product_demolition_not_observed_yet"}
        return {
            "status": "succeeded",
            "reason": f"supply cell no longer makes {item}: a permanent row does",
            "evidence": evidence,
        }

    @staticmethod
    def _release_entities(state, removed):
        """Drop mined entities from the plan (board block), its ports, item counts and reserved area."""
        from collections import Counter

        plan = state["plan"]
        gone = {(e["name"], *_xy(e)) for e in removed}
        spots = {_xy(e) for e in removed}
        plan["entities"] = [e for e in plan["entities"] if (e["name"], *_xy(e)) not in gone]
        plan["ports"] = [p for p in plan.get("ports") or () if (p["position"]["x"], p["position"]["y"]) not in spots]
        plan["required_items"] = dict(Counter(e.get("item") or e["name"] for e in plan["entities"]))
        old = plan.get("reserved_area")
        inside = [
            e
            for e in plan["entities"]
            if not old
            or (old[0][0] <= e["position"]["x"] <= old[1][0] and old[0][1] <= e["position"]["y"] <= old[1][1])
        ]
        if inside:
            plan["reserved_area"] = _area(inside)
        state.setdefault("dismantled", []).extend({"name": e["name"], "position": dict(e["position"])} for e in removed)

    def retire_product_proof(self, obs, item):
        """The product is retired, nothing dismantled for it stands, and the board block no longer holds it."""
        state = self.state()
        if not state or item not in [r["item"] for r in state.get("products", [])]:
            return {"tick": obs.get("tick"), "retired": "not a supply cell product"}
        if state.get("world_id") != obs.get("world_id"):
            return None
        if state.get("phase") in ("retiring", "retired"):
            return {"tick": obs.get("tick"), "item": item, "whole_cell": state["phase"]}
        if item not in retired_products(state):
            return None
        mined = state.get("dismantled") or []
        if any(self._find(obs, e["name"], e["position"]) for e in mined):
            return None
        block = Board(self.game, self.builder, self.catalog).state.get("blocks", {}).get(BLOCK) or {}
        spots = {(e["name"], *_xy(e)) for e in mined}
        if any((e["name"], *_xy(e)) in spots for e in block.get("entities") or ()):
            return None
        return {
            "tick": obs.get("tick"),
            "item": item,
            "retired_tick": state["retired_products"][item],
            "dismantled_products": sorted(dismantled_products(state)),
            "machines_kept": item in kept_products(state),  # a remaining product still takes its stock
            "entities_mined": len(mined),
        }

    def _plates_inside(self, obs, state):
        """Raw items still in the input chests of machines that may use them (verified cells only)."""
        if not state.get("bars"):
            return {}
        chest = self._chest_name(state)
        left = {}
        for row in state["products"]:
            for node in row["nodes"]:
                if not node.get("chest"):
                    continue
                inside = (self._find(obs, chest, node["chest"]) or {}).get("inventory") or {}
                for raw in node["raw"]:
                    if int(inside.get(raw, 0)) > 0:
                        left[raw] = left.get(raw, 0) + int(inside[raw])
        return left

    @staticmethod
    def _demolition_order(state):
        rank = {INSERTER: 0, MACHINE: 1}
        inside = [e for e in state["plan"]["entities"] if e["name"] != POLE]
        return sorted(inside, key=lambda e: rank.get(e["name"], 2))

    def retire_proof(self, obs):
        state = self.state()
        if not state:
            return {"tick": obs.get("tick"), "retired": "never built"}
        if state.get("phase") != "retired" or state.get("world_id") != obs.get("world_id"):
            return None
        left = [e["name"] for e in self._demolition_order(state) if self._find(obs, e["name"], e["position"])]
        board = Board(self.game, self.builder, self.catalog)
        if left or BLOCK in board.state.get("blocks", {}):
            return None
        return {
            "tick": obs.get("tick"),
            "retired_tick": state.get("retired_tick"),
            "products": [r["item"] for r in state["products"]],
        }


def chain_stock(rows_hook, cell_hook):
    """The ``machine_stock`` hook: a producing ``produce`` row wins, else the supply cell, else the row answer."""

    def hook(observation, item):
        row = rows_hook(observation, item) if rows_hook is not None else None
        if row is not None and row.get("status") == "producing":
            return row
        cell = cell_hook(observation, item)
        return cell if cell is not None else row

    return hook


def validate_parameters(parameters):
    """``{"products": [1..6 distinct item names]}`` to build, ``{"retire": true}`` to demolish,
    ``{"retire_product": item}`` to retire one product of the cell."""
    if parameters == {"retire": True}:
        return
    if isinstance(parameters, dict) and set(parameters) == {"retire_product"}:
        item = parameters["retire_product"]
        if not isinstance(item, str) or not 0 < len(item) <= 64:
            raise ValueError("supply_cell retire_product must be an item name")
        return
    if not isinstance(parameters, dict) or set(parameters) != {"products"}:
        raise ValueError("supply_cell takes products (list of items) or retire: true")
    products = parameters["products"]
    if (
        not isinstance(products, list)
        or not 1 <= len(products) <= MAX_PRODUCTS
        or len(set(products)) != len(products)
        or not all(isinstance(p, str) and 0 < len(p) <= 64 for p in products)
    ):
        raise ValueError("supply_cell products must be 1..6 distinct item names")


# ----- planner -------------------------------------------------------------
def _rows(jobs, queue_nodes):
    return [r for r in list(jobs) + list(queue_nodes) if r.get("capability") == CAPABILITY]


def _abandoned(job, tick):
    """A build job that ended blocked or failed and was not retried for ABANDON_TICKS."""
    if job.get("status") not in ("blocked", "failed"):
        return False
    since = job.get("blocked_at_tick", job.get("last_tick"))
    return isinstance(since, (int, float)) and isinstance(tick, (int, float)) and tick - since >= ABANDON_TICKS


def _retire_node(reason):
    return obsolete.retire_node(RETIRE_NODE_ID, CAPABILITY, {"retire": True}, reason, RETIRE_PRIORITY)


def supply_cell_nodes(jobs, queue_nodes, observation, capabilities):
    """Build once when products qualify; retire once when demand ended, a produce row took over or the build was abandoned."""
    if CAPABILITY not in capabilities:
        return []
    jobs = list(jobs)
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[CAPABILITY].get("requires", [])) <= succeeded:
        return []
    found = observation.get("supply_cell_candidates")
    if not isinstance(found, dict):
        return []
    mine = _rows(jobs, queue_nodes)
    if not mine:
        if MACHINE not in _enabled(observation) or not found.get("products"):
            return []
        products = list(found["products"])[:MAX_PRODUCTS]
        rows = found.get("rows") or {}
        note = ", ".join(f"{p} {rows.get(p, {}).get('count', '?')}" for p in products)
        return [
            {
                "id": NODE_ID,
                "capability": CAPABILITY,
                "parameters": {"products": products},
                "priority": BUILD_PRIORITY,
                "depends_on": [],
                "reason": f"temporary hand-fed supply cell for upcoming hand crafts: {note}"[:300],
            }
        ]
    if any((r.get("parameters") or {}).get("retire") for r in mine):
        return []
    builds = [j for j in jobs if j.get("capability") == CAPABILITY and "products" in (j.get("parameters") or {})]
    built = [j for j in builds if j.get("status") == "succeeded"]
    if not built:
        if builds and all(_abandoned(j, observation.get("tick")) for j in builds):
            return [_retire_node("supply cell build stayed blocked: demolish what stands and release the block")]
        return []
    products = (built[0].get("parameters") or {}).get("products") or []
    demand = found.get("demand") or {}
    permanent = {
        (j.get("parameters") or {}).get("item")
        for j in jobs
        if j.get("capability") == "produce" and j.get("status") == "succeeded"
    }
    if all(demand.get(p, 0) <= HANDCRAFT_LIMIT or p in permanent for p in products):
        return [_retire_node("supply cell products have a permanent source or no remaining demand: drain and demolish")]
    # One product at a time: a product with a permanent produce row retires alone (its machines are
    # mined unless a remaining product takes its stock); never while a job waits for its cell stock.
    taken = {(r.get("parameters") or {}).get("retire_product") for r in mine}
    for item in products:
        if item not in permanent or item in taken:
            continue
        if any(waits_on_cell(j, item) for j in jobs if j.get("capability") != CAPABILITY):
            continue
        return [
            obsolete.retire_node(
                f"{RETIRE_NODE_ID}_{item}",
                CAPABILITY,
                {"retire_product": item},
                f"{item} has a permanent produce row: stop feeding it and mine the cell machines that only make it",
                RETIRE_PRIORITY,
            )
        ]
    return []
