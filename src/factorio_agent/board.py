"""PCB-style block reservation and bounded, whole-layout native preflight."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path

from factorio_agent.core.deterministic_builder import FactoryBuilder, _plan
from factorio_agent.core.deterministic_state import _atomic_json


def entity(name, x, y, direction=0, recipe=None):
    result = {"name": name, "position": {"x": x, "y": y}, "direction": direction}
    if recipe:
        result["recipe"] = recipe
    return result


MAX_STARTUP_SCIENCE_MACHINES = 2
# Labs the startup courier may feed: the starter lab plus up to three slots.
MAX_STARTUP_LABS = 4
# Lab slot centres and their extra poles, relative to the cell origin. The
# slots sit in the free east columns of the 16x16 reservation for both layouts.
LAB_SLOT_OFFSETS = ((4, -3), (4, 0), (4, 3))
LAB_SLOT_POLES = {1: ((2, -3),), MAX_STARTUP_SCIENCE_MACHINES: ()}
# The pole a grid chain connects to, per layout.
POWER_TARGET_OFFSETS = {1: (2, 1), MAX_STARTUP_SCIENCE_MACHINES: (2, 2)}


def startup_science_cell(x, y, *, science_machines=1):
    """A fixed-port, normally powered gear -> red-science machine cell.

    Three chest ports are finite bootstrap buffers, not automated raw supply.
    All transfers inside the cell use real powered inserters.

    ``science_machines=1`` is the original layout (unchanged). With two, a
    shared hub chest (the copper port) receives gears from the gear machine
    and copper from funding; one inserter feeds each science machine from it
    and both write into the one output chest (see ``_hub_science_cell``).
    """
    if science_machines == MAX_STARTUP_SCIENCE_MACHINES:
        return _hub_science_cell(x, y)
    if science_machines != 1:
        raise ValueError("startup science cell holds 1 or 2 science machines")
    entities = [
        entity("assembling-machine-1", x, y - 4, recipe="iron-gear-wheel"),
        entity("assembling-machine-1", x, y, recipe="automation-science-pack"),
        entity("wooden-chest", x - 3, y - 4),
        entity("wooden-chest", x - 3, y),
        entity("wooden-chest", x, y + 3),
        entity("inserter", x - 2, y - 4, 12),
        entity("inserter", x - 2, y, 12),
        entity("inserter", x, y - 2, 0),
        entity("inserter", x, y + 2, 0),
        entity("small-electric-pole", x - 2, y - 2),
        entity("small-electric-pole", x + 2, y + 1),
    ]
    ports = [
        {"item": "iron-plate", "kind": "item", "direction": "input", "position": {"x": x - 3, "y": y - 4}},
        {"item": "copper-plate", "kind": "item", "direction": "input", "position": {"x": x - 3, "y": y}},
        {"item": "automation-science-pack", "kind": "item", "direction": "output", "position": {"x": x, "y": y + 3}},
    ]
    return _plan(entities, ports, template="startup_science_cell", layout_policy="pcb-block-v1")


def _hub_science_cell(x, y):
    """Two science machines around one hub chest at ``(x, y)``.

    Geometry (offsets from the hub; inserter direction = pickup side,
    0 north, 4 east, 8 south, 12 west):

    - iron chest (-6, 0) -> inserter (-5, 0) dir 12 -> gear machine (-3, 0)
    - gear machine -> inserter (-1, 0) dir 12 -> hub chest (0, 0), which is
      also the copper port
    - hub -> inserter (0, -1) dir 8 -> science machine (0, -3)
    - hub -> inserter (0, 1) dir 0 -> science machine (0, 3)
    - science (0, -3) -> inserter (1, -1) dir 0 -> output chest (1, 0)
    - science (0, 3) -> inserter (1, 1) dir 8 -> output chest (1, 0)
    - poles (-5, -1), (-1, -1), (2, -2), (2, 2): every machine and inserter
      overlaps a 5x5 supply area; hops are at most 4.1 tiles.

    Wrong ingredients never move: an inserter only feeds what the recipe
    takes, so gears and copper share the hub safely. One gear machine makes
    60 gears/min, ten times what two science machines use.
    """
    red = "automation-science-pack"
    entities = [
        entity("assembling-machine-1", x - 3, y, recipe="iron-gear-wheel"),
        entity("assembling-machine-1", x, y - 3, recipe=red),
        entity("assembling-machine-1", x, y + 3, recipe=red),
        entity("wooden-chest", x - 6, y),
        entity("wooden-chest", x, y),
        entity("wooden-chest", x + 1, y),
        entity("inserter", x - 5, y, 12),
        entity("inserter", x - 1, y, 12),
        entity("inserter", x, y - 1, 8),
        entity("inserter", x, y + 1, 0),
        entity("inserter", x + 1, y - 1, 0),
        entity("inserter", x + 1, y + 1, 8),
        entity("small-electric-pole", x - 5, y - 1),
        entity("small-electric-pole", x - 1, y - 1),
        entity("small-electric-pole", x + 2, y - 2),
        entity("small-electric-pole", x + 2, y + 2),
    ]
    ports = [
        {"item": "iron-plate", "kind": "item", "direction": "input", "position": {"x": x - 6, "y": y}},
        {"item": "copper-plate", "kind": "item", "direction": "input", "position": {"x": x, "y": y}},
        {"item": red, "kind": "item", "direction": "output", "position": {"x": x + 1, "y": y}},
    ]
    return _plan(
        entities,
        ports,
        template="startup_science_cell",
        layout_policy="pcb-block-v1",
        science_machines=MAX_STARTUP_SCIENCE_MACHINES,
        cell_origin={"x": x, "y": y},
    )


def science_machine_count(plan):
    """Science machines of a saved cell; a cell without the field is the original one-machine cell."""
    count = plan.get("science_machines", 1)
    return count if type(count) is int and 1 <= count <= MAX_STARTUP_SCIENCE_MACHINES else None


# --- growing a built one-machine cell -------------------------------------------
#
# The two-machine hub layout moves the gear machine and the chests, so it is
# not a superset of the original cell. An already built one-machine cell grows
# with the "west" extension instead: every original entity stays where it is
# and a second science machine is added west of the copper port.
#
# Offsets from the original science machine A at (0, 0); inserter direction is
# the pickup side (0 north, 4 east, 8 south, 12 west):
#
#          x: -7 -6 -5 -4 -3 -2 -1  0  1
#   y=-4       B  B  B  .  F  i  g  g  g    F iron port, g gear machine (0,-4)
#   y=-3       B  B  B  <  R  <  g  g  g    R gear relay chest; < new inserters (dir 4)
#   y=-2       B  B  B  .  .  P  .  i  .    B new science machine (-6,-3)
#   y=-1       P  v  ^  .  .  .  A  A  A    v B -> O (dir 0); ^ C -> B (dir 8)
#   y= 0       .  O  C  <  K  i  A  A  A    K copper port; C copper relay chest
#   y= 1       .  .  .  .  .  .  A  A  A    O second output chest; A science machine
#
# Arrows show where the new inserters move items; i marks an original
# inserter, P a pole (new (-7,-1), original (-2,-2)).
# Inserters only feed what the machine's recipe takes, so the relay chests hold
# only gears (R) and copper (C). The extension needs no new input port: funding
# still fills the iron and copper ports; it adds one output port (O).
SCIENCE_EXTENSION_LAYOUT = "west-science-v1"
SCIENCE_EXTENSION_OFFSETS = (
    ("assembling-machine-1", -6, -3, 0, "automation-science-pack"),
    ("wooden-chest", -3, -3, 0, None),
    ("wooden-chest", -5, 0, 0, None),
    ("wooden-chest", -6, 0, 0, None),
    ("inserter", -2, -3, 4, None),
    ("inserter", -4, -3, 4, None),
    ("inserter", -4, 0, 4, None),
    ("inserter", -5, -1, 8, None),
    ("inserter", -6, -1, 0, None),
    ("small-electric-pole", -7, -1, 0, None),
)
SCIENCE_EXTENSION_OUTPUT = (-6, 0)
# Keys of a saved cell plan that are geometry, not metadata.
_PLAN_BODY_KEYS = ("ok", "reason", "entities", "ports", "required_items")


def plan_hash(plan):
    """The same canonical SHA-256 the bound batch states record as ``plan_hash``."""
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _cell_layout(plan):
    """1 for the original layout (also when extended), 2 for the hub layout, None if unknown."""
    if plan.get("science_extension") == SCIENCE_EXTENSION_LAYOUT:
        return 1
    if plan.get("science_extension") is not None:
        return None
    return science_machine_count(plan)


def science_extension_entities(plan):
    """Entities the west extension adds to ``plan`` (its origin), in build order."""
    origin = cell_origin(plan)
    if origin is None:
        return []
    x, y = origin["x"], origin["y"]
    return [
        entity(name, x + dx, y + dy, direction, recipe) for name, dx, dy, direction, recipe in SCIENCE_EXTENSION_OFFSETS
    ]


def _entity_key(e):
    return (e["name"], e["position"]["x"], e["position"]["y"], e.get("direction", 0), e.get("recipe"))


def science_extension_error(plan):
    """Why ``plan`` cannot grow to two science machines, or None when it can.

    Rules: only an original one-machine cell grows (not the hub layout and not
    an already extended cell); its eleven original entities must be at their
    original offsets; the extension must not overlap any planned entity
    (including the grid pole chain and the lab slots with their poles) except
    an identical pole, and must lie inside the reserved area. Placement in the
    world is still checked natively by the builder before anything is built.
    """
    if not isinstance(plan, dict) or plan.get("template") != "startup_science_cell":
        return "science_cell_extension_unknown_plan"
    if plan.get("science_extension") is not None or science_machine_count(plan) != 1:
        return "science_cell_extension_not_a_one_machine_cell"
    origin = cell_origin(plan)
    if origin is None:
        return "science_cell_extension_origin_missing"
    original = startup_science_cell(origin["x"], origin["y"])
    present = {_entity_key(e) for e in plan.get("entities", [])}
    if any(_entity_key(e) not in present for e in original["entities"]):
        return "science_cell_extension_original_layout_differs"
    if plan.get("ports") != original["ports"]:
        return "science_cell_extension_original_ports_differ"
    geometry = FactoryBuilder.__new__(FactoryBuilder)
    extension = science_extension_entities(plan)
    slots = lab_slot_entities(plan)
    others = list(plan.get("entities", []))
    others += list(slots[0]["poles"]) if slots else []
    others += [slot["lab"] for slot in slots]
    planned = {_entity_key(e) for e in others}
    taken = set()
    for other in others:
        taken |= geometry._occupied_by_plan([other])
    area = plan.get("reserved_area")
    for new in extension:
        tiles = geometry._occupied_by_plan([new])
        if new["name"] == "small-electric-pole" and _entity_key(new) in planned:
            continue
        if tiles & taken:
            return "science_cell_extension_layout_collides"
        if area and not all(_inside(area, tile) for tile in tiles):
            return "science_cell_extension_outside_reserved_area"
    return None


def extended_science_cell(plan):
    """The two-machine plan grown from a one-machine ``plan`` (a strict superset), or None.

    Every original entity and port is kept unchanged and in order; the
    extension entities and one output port are appended. Metadata (template,
    reserved area, layout policy) is copied, and ``science_machines``,
    ``cell_origin`` and ``science_extension`` mark the new layout.
    """
    if science_extension_error(plan):
        return None
    origin = deepcopy(cell_origin(plan))
    extra = {k: deepcopy(v) for k, v in plan.items() if k not in _PLAN_BODY_KEYS}
    extra.update(
        science_machines=MAX_STARTUP_SCIENCE_MACHINES,
        cell_origin=origin,
        science_extension=SCIENCE_EXTENSION_LAYOUT,
    )
    dx, dy = SCIENCE_EXTENSION_OUTPUT
    port = {
        "item": "automation-science-pack",
        "kind": "item",
        "direction": "output",
        "position": {"x": origin["x"] + dx, "y": origin["y"] + dy},
    }
    entities = deepcopy(plan["entities"]) + science_extension_entities(plan)
    return _plan(entities, deepcopy(plan["ports"]) + [port], **extra)


def is_cell_growth(old, new):
    """True when ``new`` keeps every entity and port of ``old`` unchanged (same origin, same area).

    Growth never removes or moves an entity: the old entity list is a prefix
    of the new one, the old ports a prefix of the new ports, and all
    metadata except the layout markers is identical.
    """
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    if cell_origin(old) != cell_origin(new):
        return False
    count = len(old.get("entities", []))
    if new.get("entities", [])[:count] != old.get("entities", []) or len(new.get("entities", [])) <= count:
        return False
    if new.get("ports", [])[: len(old.get("ports", []))] != old.get("ports", []):
        return False
    markers = ("science_machines", "cell_origin", "science_extension")
    keys = set(old) | set(new)
    return all(old.get(k) == new.get(k) for k in keys if k not in _PLAN_BODY_KEYS and k not in markers)


def cell_origin(plan):
    """The layout origin: saved for new cells, else the original cell's science machine."""
    origin = plan.get("cell_origin")
    if isinstance(origin, dict):
        return origin
    red = next(
        (e for e in plan.get("entities", []) if e.get("recipe") == "automation-science-pack"),
        None,
    )
    return red["position"] if red else None


def lab_slot_entities(plan):
    """Planned extra labs (and the poles that power them) for a cell, in slot order.

    Pure geometry: slots that collide with the cell's own entities (including
    its grid pole chain) or leave the reserved area are dropped. Placement is
    still checked natively by the builder before anything is built.
    """
    count = _cell_layout(plan)
    origin = cell_origin(plan)
    if count is None or origin is None:
        return []
    x, y = origin["x"], origin["y"]
    geometry = FactoryBuilder.__new__(FactoryBuilder)
    taken = set().union(*[geometry._occupied_by_plan([e]) for e in plan.get("entities", [])] or [set()])
    area = plan.get("reserved_area")
    slots = []
    poles = [entity("small-electric-pole", x + dx, y + dy) for dx, dy in LAB_SLOT_POLES[count]]
    for pole in poles:
        if geometry._occupied_by_plan([pole]) & taken:
            return []
    for dx, dy in LAB_SLOT_OFFSETS:
        lab = entity("lab", x + dx, y + dy)
        tiles = geometry._occupied_by_plan([lab])
        if tiles & taken:
            continue
        if area and not all(_inside(area, tile) for tile in tiles):
            continue
        slots.append(lab)
        taken |= tiles
    return [{"lab": lab, "poles": poles} for lab in slots]


def _inside(area, tile):
    """Tile centre ``tile`` lies wholly inside ``area`` ([[x0, y0], [x1, y1]])."""
    (x0, y0), (x1, y1) = area
    tx, ty = tile
    return x0 <= tx - 0.5 and tx + 0.5 <= x1 and y0 <= ty - 0.5 and ty + 0.5 <= y1


def lab_slot_plan(plan, count):
    """A builder plan for the first ``count`` lab slots of a cell, or None when there are none."""
    slots = lab_slot_entities(plan)[: max(0, count)]
    if not slots:
        return None
    entities = list(slots[0]["poles"]) + [slot["lab"] for slot in slots]
    return _plan(entities, [], template="startup_science_labs", layout_policy="pcb-block-v1")


def pole_chain(source, destination, *, horizontal_first=True):
    """Straight wire hops of at most five tiles; wire itself may cross machines."""
    x, y = source["x"], source["y"]
    result = []
    for axis in (0, 1) if horizontal_first else (1, 0):
        target = destination["x"] if axis == 0 else destination["y"]
        current = x if axis == 0 else y
        while abs(target - current) > 1e-6:
            current += max(-5, min(5, target - current))
            if axis == 0:
                x = current
            else:
                y = current
            result.append(entity("small-electric-pole", x, y))
    return result


def built_keys(obs):
    """``(name, x, y)`` of every observed entity with a native unit number (built hardware)."""
    return {
        (e["name"], e["position"]["x"], e["position"]["y"])
        for e in obs.get("entities", [])
        if type(e.get("unit_number")) is int and e["unit_number"] > 0
    }


def _inside_area(area, position):
    """True when ``position`` lies inside the ``[[x0, y0], [x1, y1]]`` area (False without an area)."""
    if not isinstance(area, list) or len(area) != 2:
        return False
    (x0, y0), (x1, y1) = area
    return x0 <= position["x"] <= x1 and y0 <= position["y"] <= y1


def external_hardware(blocks, *, exclude=()):
    """Planned entities of registered blocks that stand outside their own block's reserved area.

    Power bridges and routed belts leave a block's reserved area, so a site
    check that only compares reserved areas does not see them. A block
    without a reserved area contributes every entity. Blocks named in
    ``exclude`` are skipped. Each row is ``(block_name, entity)``.
    """
    rows = []
    for name, block in blocks.items():
        if name in exclude or not isinstance(block, dict):
            continue
        area = block.get("reserved_area")
        for e in block.get("entities", []):
            if isinstance(e, dict) and isinstance(e.get("position"), dict) and not _inside_area(area, e["position"]):
                rows.append((name, e))
    return rows


def reserved_growth_hardware(block):
    """Hardware a block reserves for its own later growth (not in ``entities``): its ``growth_entities``
    (furnace slots of a smelting bank) and, for a startup science cell, the lab slots with their poles
    and the west extension while the cell can still grow (:func:`science_extension_error`).

    Fleet aud-1114-0526 seed 1723389324: the supply cell's power link put a pole at (-11.5, 38.5), the
    tile of the science cell's second lab slot; since the cell starts with two labs
    (``industry.start_floor``) that lab was built 5000 ticks later and the supply cell blocked
    ``reserved block placement is obstructed`` for 30 minutes.
    """
    rows = [e for e in block.get("growth_entities", []) if isinstance(e, dict)]
    if block.get("template") == "startup_science_cell":
        try:
            slots = lab_slot_entities(block)
            rows += (list(slots[0]["poles"]) if slots else []) + [slot["lab"] for slot in slots]
            if science_extension_error(block) is None:
                rows += science_extension_entities(block)
        except (KeyError, TypeError, ValueError):
            pass
    return rows


def planned_unbuilt_hardware(builder, obs, blocks, *, exclude=()):
    """Tiles of planned-but-unbuilt entities of every registered block, ``{tile: owner row}``.

    Jobs run concurrently: one block may be planned while another chooses its
    site. A site chosen without this map can claim a tile that the first
    block still needs (on a live map the startup science cell put an inserter
    on a mining bank's planned bridge pole and the bank blocked for good).
    Unlike :func:`transport.unbuilt_external_keepouts` (belt routing only)
    this covers mining blocks too and every planned entity, inside or outside
    its block's reserved area. An entity counts as built when an observed
    entity of the same name stands on its exact position with a unit number.
    Blocks named in ``exclude`` (the caller's own) are skipped. Each value is
    ``{"block", "name", "position"}`` of the planned entity on that tile.
    A block's reserved growth (:func:`reserved_growth_hardware`) counts as
    planned hardware too.
    """
    built = built_keys(obs)
    tiles = {}
    for name, block in blocks.items():
        if name in exclude or not isinstance(block, dict):
            continue
        for e in list(block.get("entities", [])) + reserved_growth_hardware(block):
            if not isinstance(e, dict) or not isinstance(e.get("position"), dict):
                continue
            if (e["name"], e["position"]["x"], e["position"]["y"]) in built:
                continue
            for tile in builder._occupied_by_plan([e]):
                tiles.setdefault(tile, {"block": name, "name": e["name"], "position": dict(e["position"])})
    return tiles


def hardware_conflicts(builder, entities, planned):
    """Entities of a candidate whose footprint hits a tile in ``planned`` (see :func:`planned_unbuilt_hardware`).

    Two plans may share one small electric pole: the same pole on the same
    position is not a conflict. Returns ``[{"entity", "tile", "block"}]``.
    """
    conflicts = []
    for e in entities:
        for tile in sorted(builder._occupied_by_plan([e])):
            owner = planned.get(tile)
            if owner is None:
                continue
            if (
                e["name"] == "small-electric-pole"
                and owner["name"] == "small-electric-pole"
                and owner["position"] == e["position"]
            ):
                continue
            conflicts.append({"entity": e["name"], "tile": tile, "block": owner["block"]})
    return conflicts


class _Footprints:
    """``FactoryBuilder._occupied_by_plan`` without a builder (it reads only the entity rows)."""

    _occupied_by_plan = FactoryBuilder._occupied_by_plan


STARTER_CAPACITY_FILE = "starter-capacity.json"


def _read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def pending_starter_cells(root, obs) -> dict:
    """Board-shaped blocks of the starter capacity cells chosen but not fully built.

    ``mining.StarterCapacity`` saves its chosen cell (``pending[resource]``:
    receiver and drill) and builds the drill much later when materials are
    short (seed 2212603376: chest at tick 15183, drill at 26392). The feed
    planner chose that drill tile in between and blocked for good with
    ``existing entity direction differs from reserved plan``. Built parts drop
    out in :func:`planned_unbuilt_hardware`. Empty for another world.
    """
    state = _read_json(Path(root) / STARTER_CAPACITY_FILE) if root is not None else {}
    if state.get("world_id") != obs.get("world_id") or not isinstance(state.get("pending"), dict):
        return {}
    blocks = {}
    for resource, cell in sorted(state["pending"].items()):
        if not isinstance(cell, dict):
            continue
        parts = cell.get("loop") or [cell.get(k) for k in ("receiver", "drill")]
        parts = [p for p in parts if isinstance(p, dict) and isinstance(p.get("position"), dict) and p.get("name")]
        if parts:
            blocks["starter_capacity:" + str(resource)] = {"entities": parts}
    return blocks


# Plans saved by capabilities that build without a board block: (file, plan keys).
UNBOARDED_PLANS = (
    ("factory-builder.json", ("coal_plan", "power_plan")),
    ("electric-coal.json", ("power_plan",)),
)


def unboarded_plans(root, obs) -> dict:
    """Board-shaped blocks of the plans no board block holds: the builder's power / coal feed and
    electric coal's pole chain, plus the pending starter cells (:func:`pending_starter_cells`).

    Fleet all-1113-2155 seed 2064942095: ``electric_coal`` planned a pole at (-53.5, 49.5) in the
    same slice in which the smelting district routed its coal belt there; the pole was built, the
    district's build stopped on ``reserved block placement is obstructed`` and the run was dead.
    The pole chain lived only in ``electric-coal.json``. Built parts drop out in
    :func:`planned_unbuilt_hardware`. Empty for another world.
    """
    blocks = dict(pending_starter_cells(root, obs))
    if root is None:
        return blocks
    for name, keys in UNBOARDED_PLANS:
        state = _read_json(Path(root) / name)
        if state.get("world_id") != obs.get("world_id"):
            continue
        for key in keys:
            plan = state.get(key)
            entities = plan.get("entities") if isinstance(plan, dict) else None
            if isinstance(entities, list):
                rows = [
                    e for e in entities if isinstance(e, dict) and isinstance(e.get("position"), dict) and e.get("name")
                ]
                if rows:
                    blocks[name.split(".")[0] + ":" + key] = {"entities": rows}
    return blocks


def starter_keepouts(root, obs, *, exclude=()) -> dict:
    """What a site chosen from the live map must not cover: ``{"areas": [[x1, y1, x2, y2]], "tiles": ["x,y"]}``.

    The one reservation rule for planners that search free land near power:
    what is planned is on the board (or in the starter capacity state) and
    every such planner reads it here. Starter cells
    (``deterministic_bootstrap.discover_cell``, ``mining.StarterCapacity.choose_site``),
    the starter lab (``research.StarterResearch``) and the coal feed
    (``power_layout.V2FactoryBuilder._choose_coal_plan``) used to read only the
    live map. Areas are the ``reserved_area`` of every board block; tiles
    (``floor`` corner keys) are every planned-but-unbuilt entity
    (:func:`planned_unbuilt_hardware`) of the board blocks and of the pending
    starter capacity cells (:func:`pending_starter_cells`). Blocks named in
    ``exclude`` (the caller's own) are skipped. Without a board of this world
    only the pending starter cells count.
    """
    board = _read_json(Path(root) / "pcb-board.json") if root is not None else {}
    blocks = board.get("blocks") if board.get("world_id") == obs.get("world_id") else None
    blocks = {k: v for k, v in (blocks if isinstance(blocks, dict) else {}).items() if k not in exclude}
    areas = []
    for block in blocks.values():
        area = block.get("reserved_area") if isinstance(block, dict) else None
        if isinstance(area, list) and len(area) == 2 and all(isinstance(p, list) and len(p) == 2 for p in area):
            areas.append([area[0][0], area[0][1], area[1][0], area[1][1]])
    pending = {k: v for k, v in pending_starter_cells(root, obs).items() if k not in exclude}
    tiles = planned_unbuilt_hardware(_Footprints(), obs, dict(blocks, **pending))
    keys = {f"{math.floor(x)},{math.floor(y)}" for x, y in tiles}
    if "steam_expansion" not in exclude:
        keys |= {f"{x},{y}" for x, y in steam_slot_tiles(root, obs)}
    keys = sorted(keys)
    upgrade = coal_upgrade_area(root, obs) if "power_coal_feed" not in exclude else None
    if upgrade is not None:
        areas.append(upgrade)
    return {"areas": areas, "tiles": keys}


def steam_slot_tiles(root, obs) -> set:
    """Integer tiles of the first plant's next steam bank slot (``steam_layout.next_bank_tiles``), or empty.

    Read from the builder's saved ``power_plan`` until a steam expansion state exists (then the
    slot is built or decided). The adjacent bank failed on every map that tried it: one end
    held the offshore pump, the other the plant's own coal feed (s2-1114, ``steam_expansion``).
    """
    if root is None or (Path(root) / "steam-expansion.json").exists():
        return set()
    state = _read_json(Path(root) / "factory-builder.json")
    power = state.get("power_plan") if state.get("world_id") == obs.get("world_id") else None
    if not isinstance(power, dict):
        return set()
    from .steam_layout import next_bank_tiles

    try:
        return next_bank_tiles(power)
    except (KeyError, TypeError, ValueError):
        return set()


def coal_upgrade_area(root, obs):
    """``[x1, y1, x2, y2]`` of the 3 x 3 electric drill that will replace the power feed's burner drill, or None.

    Fleets all-1113-2155 seed 3910665204 and all-1113-2243 seed 2627250004: a starter coal cell's
    burner drill was placed beside the feed's burner drill, inside the electric replacement's
    footprint (``electric_mining.replacement_for``), and ``electric_coal`` blocked for good with
    ``electric_upgrade_footprint_obstructed`` by that burner drill.
    """
    state = _read_json(Path(root) / "factory-builder.json") if root is not None else {}
    if state.get("world_id") != obs.get("world_id"):
        return None
    drill = (state.get("coal_plan") or {}).get("drill")
    if (
        not isinstance(drill, dict)
        or drill.get("name") != "burner-mining-drill"
        or not isinstance(drill.get("position"), dict)
    ):
        return None
    from .electric_mining import replacement_for

    p = replacement_for(drill["position"])["position"]
    return [p["x"] - 1.5, p["y"] - 1.5, p["x"] + 1.5, p["y"] + 1.5]


def keepout_tiles(keepouts) -> set:
    """Tile centres ``(x + 0.5, y + 0.5)`` covered by :func:`starter_keepouts` (areas and tiles)."""
    cells = set()
    for x1, y1, x2, y2 in keepouts.get("areas") or ():
        for x in range(math.floor(x1 + 1e-6), math.ceil(x2 - 1e-6)):
            for y in range(math.floor(y1 + 1e-6), math.ceil(y2 - 1e-6)):
                cells.add((x + 0.5, y + 0.5))
    for key in keepouts.get("tiles") or ():
        x, y = key.split(",")
        cells.add((int(x) + 0.5, int(y) + 0.5))
    return cells


# Lua: ``keepout_hit(left, top, right, bottom)`` for a box against ``keepouts``
# (the JSON of :func:`starter_keepouts`, bound by the caller as ``keepouts``).
KEEPOUT_LUA = """
local keepout_tiles={};for _,k in ipairs(keepouts.tiles or {})do keepout_tiles[k]=true end
local function keepout_hit(l,t,r,b)
 for _,a in ipairs(keepouts.areas or {})do if l<a[3]-1e-6 and r>a[1]+1e-6 and t<a[4]-1e-6 and b>a[2]+1e-6 then return true end end
 for x=math.floor(l+1e-6),math.ceil(r-1e-6)-1 do for y=math.floor(t+1e-6),math.ceil(b-1e-6)-1 do
  if keepout_tiles[x..","..y] then return true end
 end end
 return false
end
"""


# Lua: ``link_closed(entities, zones)`` is true when a new small electric pole of ``entities`` would
# stand on a resource tile or inside a mining reservation (``zones`` from
# ``resource_policy.mining_reservations``). A same-force pole already standing on the exact position is
# adopted, not built, and annotated mining poles are the mining policy's own. Fixed pole chains
# (``pole_chain``) leave their block's reserved area, which is the only area a block survey checks for
# ore: fleet aud-1114-0526 seed 1032498969 planned the startup science cell's grid chain across iron
# ore at (33.5, 12.5) and (33.5, 10.5); the builder refused it (resource_policy) and research stopped.
LINK_POLE_LUA = """
local function link_closed(entities,zones)
 for _,e in ipairs(entities) do
  local q=e.position
  if e.name=="small-electric-pole" and not e.mining_resource then
   local old=target(q,e.name)
   if not (old and old.force==f and old.position.x==q.x and old.position.y==q.y) then
    if s.count_entities_filtered{area={{q.x-.49,q.y-.49},{q.x+.49,q.y+.49}},type="resource"}>0 then return true end
    for _,z in ipairs(zones or {}) do local b=z.area
     if q.x+.49>b[1][1] and q.x-.49<b[2][1] and q.y+.49>b[1][2] and q.y-.49<b[2][2] then return true end
    end
   end
  end
 end
 return false
end
"""


def _mining_zones(game, obs):
    """``resource_policy.mining_reservations`` for ``LINK_POLE_LUA``; an unreadable board gives none (the
    builder's resource policy still refuses at build time)."""
    from .resource_policy import mining_reservations

    try:
        return mining_reservations(game, obs.get("world_id", ""))
    except (OSError, ValueError, KeyError, TypeError):
        return []


def link_needs(reason, closed, candidates):
    """The ``plan_needs`` (kind ``power``) of a site search whose power links all met ore or a mine."""
    from .plan_needs import make

    return make(
        "power",
        reason,
        tried=int(candidates),
        rejected_by={"link_pole_on_resource_or_mining_reservation": int(closed)},
        change="a site whose power link stays off ore and mining reservations",
    )


CROSSABLE_BELTS = ("transport-belt", "underground-belt")
# Direction (16-way) -> unit tile vector of a belt's flow.
_FLOW = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}


def foreign_belts(obs, blocks, *, exclude=()):
    """Belts a straight belt line must cross underground: observed ones plus every block's planned-but-unbuilt ones.

    ``planned_bus.trunk_plan`` and the tap trunk extension used to pass only
    observed belts, so a consumer's planned route was "free" until built and a
    trunk was laid over it on the surface (seed 283895142: red science's
    northbound iron line and the copper trunk shared a tile and iron
    side-loaded onto the copper lane). Blocks named in ``exclude`` or owned
    (``owner``) by a name in it are the caller's own and skipped.
    """
    built = built_keys(obs)
    rows = [e for e in obs.get("entities", []) if e.get("name") in CROSSABLE_BELTS]
    seen = {(e["name"], e["position"]["x"], e["position"]["y"]) for e in rows}
    for name, block in (blocks or {}).items():
        if name in exclude or not isinstance(block, dict) or block.get("owner") in exclude:
            continue
        for e in block.get("entities", []):
            if not isinstance(e, dict) or e.get("name") not in CROSSABLE_BELTS:
                continue
            key = (e["name"], e["position"]["x"], e["position"]["y"])
            if key in built or key in seen:
                continue
            seen.add(key)
            rows.append(e)
    return rows


def blocks_without_bus(board):
    """``board["blocks"]`` without entities the published bus owns (consumers' tap hardware is bus hardware)."""
    bus = board.get("shared_main_bus") if isinstance(board, dict) else None
    shared = {
        (e["name"], e["position"]["x"], e["position"]["y"])
        for e in (bus or {}).get("entities", [])
        if isinstance(e, dict) and isinstance(e.get("position"), dict)
    }
    blocks = {}
    for name, block in (board.get("blocks", {}) if isinstance(board, dict) else {}).items():
        if not isinstance(block, dict):
            continue
        entities = [
            e
            for e in block.get("entities", [])
            if not (
                isinstance(e, dict)
                and isinstance(e.get("position"), dict)
                and (e.get("name"), e["position"].get("x"), e["position"].get("y")) in shared
            )
        ]
        blocks[name] = dict(block, entities=entities) if shared else block
    return blocks


def _downstream(e):
    vector = _FLOW.get(e.get("direction", 0))
    if vector is None:
        return None
    return (e["position"]["x"] + vector[0], e["position"]["y"] + vector[1])


def surface_conflict(builder, obs, blocks, entities, *, exclude=()):
    """Why ``entities`` (a trunk or tap line) would meet other blocks' planned-but-unbuilt hardware, or None.

    Rules: no entity footprint on a planned tile (``planned_unbuilt_hardware``;
    an identical pole is shared); no planned surface belt delivers onto one of
    ``entities``' surface belts (side-load) and no surface belt of ``entities``
    delivers onto a planned belt. Planned belts crossed underground leave no
    entity on their tile, so they pass.
    """
    # Footprints are pure geometry (``lab_slot_entities`` does the same); tests pass mock builders.
    builder = FactoryBuilder.__new__(FactoryBuilder)
    planned = planned_unbuilt_hardware(builder, obs, blocks, exclude=exclude)
    planned = {
        tile: row for tile, row in planned.items() if (blocks.get(row["block"]) or {}).get("owner") not in exclude
    }
    clash = hardware_conflicts(builder, entities, planned)
    if clash:
        return {"reason": "line_meets_planned_hardware", **clash[0]}
    ours = {
        (e["position"]["x"], e["position"]["y"]): e
        for e in entities
        if e["name"] in ("transport-belt", "splitter", "underground-belt")
    }
    belts = {}
    for tile, row in planned.items():
        if row["name"] == "transport-belt":
            block = blocks.get(row["block"]) or {}
            e = next(
                (
                    x
                    for x in block.get("entities", [])
                    if x.get("name") == "transport-belt" and x["position"] == row["position"]
                ),
                None,
            )
            if e is not None:
                belts[(e["position"]["x"], e["position"]["y"])] = (row["block"], e)
    for tile, (block, e) in belts.items():
        target = _downstream(e)
        if target in ours and tile not in ours:
            return {"reason": "planned_belt_would_side_load_line", "tile": tile, "block": block}
    for tile, e in ours.items():
        if e["name"] != "transport-belt":
            continue
        target = _downstream(e)
        if target in belts and target not in ours:
            return {"reason": "line_would_side_load_planned_belt", "tile": tile, "block": belts[target][0]}
    return None


STARTUP_SCIENCE_REACH = 3  # 16-tile cells searched each way around the powered pole


class Board:
    def __init__(self, game, builder, catalog):
        self.game, self.builder, self.catalog = game, builder, catalog
        self.path = Path(game.cfg.runtime_dir) / "pcb-board.json"
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self._stamp = self._file_stamp()

    def _file_stamp(self):
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def refresh(self, *, force=False):
        """Re-read the board when another writer changed the file since it was read.

        Long-lived controllers each hold a Board; without this a cell grown by
        one controller would stay invisible to another. An unchanged file keeps
        the in-memory state.
        """
        stamp = self._file_stamp()
        if not force and stamp == self._stamp:
            return
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if stamp is not None else {}
        self._stamp = stamp

    def startup_lineage(self):
        """Hashes of the earlier startup science plans the current cell grew from, oldest first."""
        rows = self.state.get("lineage", {}).get("startup_science", [])
        return [row for row in rows if isinstance(row, str)] if isinstance(rows, list) else []

    def extend_startup_science(self, obs, old, new):
        """Replace the saved cell ``old`` with its growth ``new`` and record ``old``'s hash in the lineage.

        Refused (nothing written) when the world or catalog changed, the saved
        block is no longer exactly ``old``, or ``new`` is not a strict
        superset of ``old`` (see ``is_cell_growth``). The block and lineage are
        written together in one atomic file replace.
        """
        self.refresh(force=True)
        if self.state.get("world_id") != obs["world_id"]:
            return {"ok": False, "reason": "board_world_changed"}
        if self.state.get("catalog_fingerprint") != self.catalog.fingerprint:
            return {"ok": False, "reason": "board_catalog_changed_requires_revalidation"}
        if self.state.get("blocks", {}).get("startup_science") != old:
            return {"ok": False, "reason": "board_science_cell_changed"}
        if not is_cell_growth(old, new):
            return {"ok": False, "reason": "board_science_cell_growth_not_a_superset"}
        state = deepcopy(self.state)
        lineage = state.setdefault("lineage", {}).setdefault("startup_science", [])
        lineage.append(plan_hash(old))
        state["blocks"]["startup_science"] = deepcopy(new)
        _atomic_json(self.path, state)
        self.state = state
        self._stamp = self._file_stamp()
        return {"ok": True, "plan": deepcopy(new), "lineage": list(lineage)}

    def reserve_startup_science(self, obs, *, science_machines=1):
        """Reserve the startup science cell once per world; later calls return the saved plan.

        ``science_machines`` (1 or 2) sizes a new cell only. Lab slots are
        surveyed with the cell; a site whose slots are all placeable wins,
        else the first legal site is used and blocked slots stay unbuilt.
        A candidate whose cell, power chain or reserved growth hits planned-but-unbuilt
        hardware of another registered block is refused before the survey
        (see :func:`planned_unbuilt_hardware`).
        """
        if self.state and self.state.get("world_id") != obs["world_id"]:
            return {"ok": False, "reason": "board_world_changed"}
        if not self.state:
            self.state = {
                "schema_version": 1,
                "world_id": obs["world_id"],
                "catalog_fingerprint": self.catalog.fingerprint,
                "blocks": {},
            }
        if self.state["catalog_fingerprint"] != self.catalog.fingerprint:
            return {"ok": False, "reason": "board_catalog_changed_requires_revalidation"}
        if "startup_science" in self.state["blocks"]:
            return deepcopy(self.state["blocks"]["startup_science"])
        from .power_grid import supplied_networks

        networks = supplied_networks(obs)
        poles = [
            e
            for e in obs["entities"]
            if e["name"] == "small-electric-pole" and e.get("electric_network_id") in networks
        ]
        if not poles:
            return {"ok": False, "reason": "no_energized_source_network"}
        reference = poles[0]["position"]
        bx = math.floor((reference["x"] - 8) / 8) * 8 + 0.5
        by = math.floor(reference["y"] / 8) * 8 + 0.5
        # Every 16-tile cell within three cells of the powered pole, nearest first.
        # A fixed list leaning one way put all ten candidates in a lake on seed 283895142.
        reach = range(-STARTUP_SCIENCE_REACH, STARTUP_SCIENCE_REACH + 1)
        offsets = sorted(((16 * i, 16 * j) for i in reach for j in reach), key=lambda o: (math.hypot(*o), o))
        planned = planned_unbuilt_hardware(self.builder, obs, self.state["blocks"])
        from .planning import overlap

        # The cell needs only free land near power: it never takes another
        # block's reserved area (a bank's growth columns and output access, the
        # coal feed's electric drill site) even where nothing is planned yet.
        others = [
            b["reserved_area"]
            for b in self.state["blocks"].values()
            if isinstance(b, dict) and isinstance(b.get("reserved_area"), list) and len(b["reserved_area"]) == 2
        ]
        candidates = []
        tx, ty = POWER_TARGET_OFFSETS[science_machines]
        for dx, dy in offsets:
            x, y = bx + dx, by + dy
            base = startup_science_cell(x, y, science_machines=science_machines)
            target = {"x": x + tx, "y": y + ty}
            source = min(
                poles, key=lambda e: abs(e["position"]["x"] - target["x"]) + abs(e["position"]["y"] - target["y"])
            )
            for horizontal_first in (True, False):
                plan = deepcopy(base)
                plan["entities"] += pole_chain(source["position"], target, horizontal_first=horizontal_first)
                unique = {(e["name"], e["position"]["x"], e["position"]["y"]): e for e in plan["entities"]}
                extra = {k: base[k] for k in ("science_machines", "cell_origin") if k in base}
                plan = _plan(
                    list(unique.values()),
                    plan["ports"],
                    template="startup_science_cell",
                    layout_policy="pcb-block-v1",
                    reserved_area=[[x - 8.5, y - 8.5], [x + 7.5, y + 7.5]],
                    **extra,
                )
                # Whole prospective footprint must not overlap itself.
                footprints = [self.builder._occupied_by_plan([e]) for e in plan["entities"]]
                if sum(map(len, footprints)) != len(set().union(*footprints)):
                    continue
                # Other blocks may be planned but not built yet (concurrent jobs).
                if hardware_conflicts(self.builder, plan["entities"], planned):
                    continue
                if any(overlap(plan["reserved_area"], area) for area in others):
                    continue
                # The native survey cannot see an unbuilt feed. Reserve the same
                # future lab and assembler footprints that other planners see.
                if planned and hardware_conflicts(self.builder, reserved_growth_hardware(plan), planned):
                    continue
                candidates.append(plan)
        surveys = []
        for plan in candidates:
            slots = lab_slot_entities(plan)
            slot_entities = (slots[0]["poles"] if slots else []) + [slot["lab"] for slot in slots]
            surveys.append(dict(plan, slots=slot_entities))
        # Trees and rocks are cleared, not avoided: a site is "clearable" when only nature is in the way.
        # The grid chain leaves the reserved area, so every new entity is also checked against ore and
        # mining reservations (resource_policy refuses them at build time; LINK_POLE_LUA).
        payload = json.dumps(json.dumps(surveys, separators=(",", ":")))
        zones = json.dumps(json.dumps(_mining_zones(self.game, obs), separators=(",", ":")))
        surveyed = self.game.query(
            """
local plans=helpers.json_to_table("""
            + payload
            + """);local zones=helpers.json_to_table("""
            + zones
            + """);local out={};local roomy={};local clearable={};local ore_links={}
"""
            + LINK_POLE_LUA
            + """
for i,p in ipairs(plans) do
 local legal=true
 if s.count_entities_filtered{area=p.reserved_area,type="resource"}>0 then legal=false end
 if legal then
  for _,e in pairs(s.find_entities_filtered{area=p.reserved_area,force=f}) do
   local q=e.position;local lo=p.reserved_area[1];local hi=p.reserved_area[2]
   if e.type~="character" and e.type~="electric-pole" and q.x>lo[1]+.5 and q.x<hi[1]-.5 and q.y>lo[2]+.5 and q.y<hi[2]-.5 then legal=false;break end
  end
 end
 if legal and link_closed(p.entities,zones) then legal=false;ore_links[#ore_links+1]=i end
 local natural=false
 if legal then for _,e in ipairs(p.entities) do
  local old=target(e.position,e.name)
  if not (old and old.force==f and old.type=="electric-pole")
   and not s.can_place_entity{name=e.name,position=e.position,direction=e.direction,force=f} then
   if s.can_place_entity{name=e.name,position=e.position,direction=e.direction,force=f,
    build_check_type=defines.build_check_type.manual_ghost,forced=true} then natural=true
   else legal=false;break end
  end
 end end
 if legal and natural then clearable[#clearable+1]=i
 elseif legal then
  out[#out+1]=i
  local free=true
  for _,e in ipairs(p.slots or {}) do
   if not s.can_place_entity{name=e.name,position=e.position,direction=e.direction,force=f} then free=false;break end
  end
  if free then roomy[#roomy+1]=i end
 end
end
return {ok=true,legal=out,roomy=roomy,clearable=clearable,ore_links=ore_links}
"""
        )
        if not surveyed.get("ok"):
            return {"ok": False, "reason": surveyed.get("reason", "block_survey_failed")}
        ore_links = surveyed.get("ore_links") or []
        indices = surveyed.get("legal") or []
        roomy = [i for i in surveyed.get("roomy") or [] if i in indices]
        plan = candidates[(roomy or indices)[0] - 1] if indices else None
        if plan is None:
            from .planning import preflight

            for index in surveyed.get("clearable") or []:
                candidate = candidates[index - 1]
                check = preflight(self.game, self.builder, obs, candidate["entities"])
                if check.get("ok"):
                    plan = dict(candidate, clear_obstacles=check["clear_obstacles"], clearance_world_id=obs["world_id"])
                    break
        if plan is None:
            failure = {"ok": False, "reason": "no_clear_reserved_science_slot", "candidates": len(candidates)}
            if ore_links:
                failure["plan_needs"] = link_needs(failure["reason"], len(ore_links), len(candidates))
            return failure
        self.state["blocks"]["startup_science"] = plan
        _atomic_json(self.path, self.state)
        self._stamp = self._file_stamp()
        return deepcopy(plan)
