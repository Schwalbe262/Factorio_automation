"""Permanent typed plastic/sulfur cells with native guarded fluid handoffs."""

from __future__ import annotations

from copy import copy, deepcopy
import json
import math
from pathlib import Path
import time

from factorio_agent.core.deterministic_builder import _plan
from factorio_agent.core.deterministic_state import _atomic_json
from factorio_agent.core.world_catalog import _yield
from .board import entity
from . import plan_needs
from .manufacturing import connect_power_groups
from .petroleum import compile_pipe_crossings, pipeline_extent, basic_petroleum_rates
from .planning import overlap, preflight, survey_slots
from .resource_policy import mining_reservations
from .routing import VECTORS, route_trunks
from .smelting import merge_entities, port
from .transport import (
    plan_connection as belt_connection,
    surface_pipe_proof,
    underground_proof,
    unbuilt_external_keepouts,
    xy,
)


PRODUCTS = {"plastic-bar": "plastics", "sulfur": "sulfur-processing"}
SOURCE_KEYS = {"petroleum-gas": "petroleum-gas", "water": "water", "coal": "plastic-coal"}
FLUID_CROSSING_TYPES = {"transport-belt", "underground-belt", "electric-pole", "inserter"}
BUS_TAP = "planned_bus_tap"  # a belt input taken from a built lane of the planned bus
# Needs reason of a belt input whose only sources lie across the bus band (``bus_lane`` proposes the lane).
ACROSS_BAND = "item_source_across_bus_band"


def _coal_bypass(board, source, destination):
    """Route long dedicated feeds around the districts between coal and plastic."""
    blocks = board["blocks"]
    if source.get("facing") in (4, 12):
        furnaces = blocks.get("smelting_district", {}).get("reserved_area")
        green = blocks.get("logistic_science", {}).get("reserved_area")
        if not furnaces or not green:
            return None
        sx, sy = xy(source)
        dx, dy = xy(destination)
        # Approach outside the smelters, then turn along the far edge of green science.
        if sx < furnaces[0][0] and dx > max(furnaces[1][0], green[1][0]):
            x, facing = math.floor(furnaces[0][0]) - 3.5, 4
        elif sx > furnaces[1][0] and dx < min(furnaces[0][0], green[0][0]):
            x, facing = math.ceil(furnaces[1][0]) + 3.5, 12
        else:
            return None
        if sy < green[0][1] and dy > green[1][1] + 8:
            return x, math.ceil(green[1][1]) + 7.5, facing
        if sy > green[1][1] and dy < green[0][1] - 8:
            return x, math.floor(green[0][1]) - 7.5, facing
        return None
    labs = blocks.get("laboratories", {}).get("reserved_area")
    if not labs or source.get("facing") not in (0, 8):
        return None
    sx, sy = xy(source)
    dx, dy = xy(destination)
    north = source["facing"] == 0
    low, high = (dy, sy) if north else (sy, dy)
    if not low + 4 < labs[0][1] < labs[1][1] < high - 4:
        return None
    east = dx >= labs[1][0]
    if not east and dx >= labs[0][0]:
        return None
    plants = [
        area
        for name, block in blocks.items()
        if name.startswith("steam_expansion")
        and (area := block.get("reserved_area"))
        and low < area[1][1]
        and area[0][1] < high
    ]
    if not plants:
        return None
    if east:
        x = math.ceil(max(a[1][0] for a in plants)) + 2.5
        if x <= max(sx, dx):
            return None
    else:
        x = math.floor(min(a[0][0] for a in plants)) - 2.5
        if x >= min(sx, dx):
            return None
    y = math.floor(labs[0][1]) - 3.5 if north else math.ceil(labs[1][1]) + 3.5
    return x, y, source["facing"]


def _bus_carries(root, obs, item) -> bool:
    """The published planned bus of this world has a built trunk of ``item``."""
    from . import block_sites, planned_tap

    return planned_tap.carries(block_sites.planned_bus(root, obs), item)


def _payload(v):
    return json.dumps(json.dumps(v, separators=(",", ":")))


def _key(e):
    return e["name"] + ":" + str(e["position"]["x"]) + ":" + str(e["position"]["y"])


def _identity(obs, value, catalog):
    return (
        obs.get("ok", True)
        and isinstance(obs.get("world_id"), str)
        and bool(obs["world_id"])
        and value.get("world_id") == obs["world_id"]
        and value.get("catalog_fingerprint") == catalog.fingerprint
    )


def candidate_failure(candidate, stage, result, *, item=None, source=None, destination=None):
    """Bounded diagnostic receipt; never persist entire route paths or query logs."""
    row = {"candidate": deepcopy(candidate), "stage": stage, "reason": result.get("reason") or stage + "_failed"}
    if item is not None:
        row["item"] = item
    for name, port_ in (("source", source), ("destination", destination)):
        if port_ is not None:
            row[name] = {
                k: deepcopy(port_[k])
                for k in ("kind", "item", "name", "position", "facing", "unit_number")
                if k in port_
            }
    for key in ("visited", "native_reason", "entity", "position", "route_metrics", "width", "height", "native_limit"):
        if key in result:
            row[key] = deepcopy(result[key])
    for key in ("preflight", "power"):
        nested = result.get(key)
        if isinstance(nested, dict):
            row[key] = {
                k: deepcopy(nested[k]) for k in ("reason", "native_reason", "entity", "position") if k in nested
            }
    blocked = result.get("blocked")
    if isinstance(blocked, list):
        row["blocked_count"] = len(blocked)
        if blocked:
            row["first_blocked"] = {
                k: deepcopy(blocked[0][k]) for k in ("reason", "name", "position") if k in blocked[0]
            }
    return row


def validate_chemical(parameters):
    if (
        not isinstance(parameters, dict)
        or set(parameters) != {"product"}
        or not isinstance(parameters["product"], str)
        or parameters["product"] not in PRODUCTS
    ):
        raise ValueError("chemical_production requires product plastic-bar or sulfur")


def chemical_rates(catalog, product):
    if product not in PRODUCTS:
        raise ValueError("supported permanent chemical product required")
    recipe = catalog.recipes[product]
    machine = catalog.entities["chemical-plant"]
    if (
        recipe.get("category") not in machine["crafting_categories"]
        or len(recipe["products"]) != 1
        or recipe["products"][0]["name"] != product
        or recipe["products"][0].get("type", "item") != "item"
        or recipe["products"][0].get("probability", 1) != 1
        or recipe["products"][0].get("independent_probability", 1) != 1
        or type(recipe["energy"]) not in (int, float)
        or recipe["energy"] <= 0
    ):
        raise ValueError("one ordinary solid chemistry output required")
    crafts = 60 * machine["crafting_speed"] / recipe["energy"]
    yield_ = _yield(recipe["products"][0])
    if any(not math.isfinite(v) or v <= 0 for v in (crafts, yield_)):
        raise ValueError("positive deterministic chemistry rates required")
    return {
        "product": product,
        "items_per_minute": crafts * yield_,
        "inputs_per_minute": {p["name"]: crafts * p["amount"] for p in recipe["ingredients"]},
        "scope": "installed machine/recipe nameplate, independently limited by actual shared feed capacity",
    }


def blue_chemistry_demand(catalog, science_per_minute=20):
    if type(science_per_minute) not in (int, float) or not math.isfinite(science_per_minute) or science_per_minute <= 0:
        raise ValueError("finite positive science rate required")
    wanted = {"plastic-bar": 0.0, "sulfur": 0.0}

    def visit(item, count, stack=()):
        if item in wanted:
            wanted[item] += count
            return
        if item in ("iron-plate", "copper-plate", "steel-plate", "coal", "stone"):
            return
        if item in stack:
            raise ValueError("cyclic science recipe dependency")
        recipe = catalog.recipe_for_product(item)
        if not recipe:
            raise ValueError("science dependency recipe missing: " + item)
        amount = sum(_yield(p) for p in recipe["products"] if p["name"] == item)
        for ingredient in recipe["ingredients"]:
            if ingredient.get("type", "item") != "item":
                raise ValueError("unexpected fluid before chemical demand boundary")
            visit(ingredient["name"], count / amount * ingredient["amount"], stack + (item,))

    visit("chemical-science-pack", science_per_minute)
    inputs = {}
    for product, amount in wanted.items():
        recipe = catalog.recipes[product]
        yield_ = _yield(recipe["products"][0])
        for ingredient in recipe["ingredients"]:
            inputs[ingredient["name"]] = inputs.get(ingredient["name"], 0) + amount / yield_ * ingredient["amount"]
    per_refinery = basic_petroleum_rates(catalog)["petroleum_per_minute"]
    return {
        "science_per_minute": science_per_minute,
        "products_per_minute": wanted,
        "inputs_per_minute": inputs,
        "basic_refineries_required_at_nameplate": math.ceil(inputs.get("petroleum-gas", 0) / per_refinery),
        "scope": "recipe-derived consumption demand, not a throughput or source-capacity promise",
    }


def chemical_fluid_ports(catalog, product):
    recipe = catalog.recipes[product]
    boxes = sorted(
        (b for b in catalog.entities["chemical-plant"]["fluidbox_prototypes"] if b.get("production_type") == "input"),
        key=lambda b: b["index"],
    )
    ports = {}
    ordinal = 0
    for ingredient in recipe["ingredients"]:
        if ingredient.get("type") != "fluid":
            continue
        ordinal += 1
        slot = ingredient.get("fluidbox_index", ordinal)
        if type(slot) is not int or not 1 <= slot <= len(boxes):
            raise ValueError("supported recipe-relative chemistry fluid index required")
        box = boxes[slot - 1]
        connections = [c for c in box["pipe_connections"] if c.get("connection_type", "normal") == "normal"]
        if len(connections) != 1 or len(connections[0].get("positions", [])) != 4:
            raise ValueError("one native chemistry port with four rotations required")
        c = connections[0]
        p = c["positions"][0]
        dx, dy = VECTORS[c["direction"]]
        ports[ingredient["name"]] = {"fluidbox_index": box["index"], "offset": {"x": p["x"] + dx, "y": p["y"] + dy}}
    return ports


def chemical_core(catalog, product, x, y):
    rates = chemical_rates(catalog, product)
    bindings = chemical_fluid_ports(catalog, product)
    if any(type(v) not in (int, float) or not math.isfinite(v) or v % 1 != 0.5 for v in (x, y)):
        raise ValueError("half-tile chemical plant centers required")
    expected = (
        {"petroleum-gas": {"x": -1, "y": -2}}
        if product == "plastic-bar"
        else {"water": {"x": -1, "y": -2}, "petroleum-gas": {"x": 1, "y": -2}}
    )
    if {name: p["offset"] for name, p in bindings.items()} != expected:
        raise ValueError("installed chemistry physical input mapping changed")
    machine = entity("chemical-plant", x, y, recipe=product)
    groups = {}
    fluid_ports = {}
    for fluid, binding in bindings.items():
        dx = binding["offset"]["x"]
        row = -6 if product == "sulfur" and fluid == "petroleum-gas" else -4
        groups[fluid] = [entity("pipe", x + i, y + row) for i in range(-6, dx + 1)]
        groups[fluid] += [entity("pipe", x + dx, y + i) for i in range(row + 1, -1)]
        fluid_ports[fluid] = {
            "kind": "fluid",
            "item": fluid,
            "direction": "input",
            "facing": 4,
            "name": "pipe",
            "position": {"x": x - 6, "y": y + row},
            "fluidbox_index": 1,
            "machine_fluidbox_index": binding["fluidbox_index"],
        }
    output_arm = entity("fast-inserter", x, y + 2, 0)
    es = merge_entities(*(groups.values())) + [entity("small-electric-pole", x - 2, y + 1)]
    coal_port = None
    input_arm = None
    if product == "plastic-bar":
        input_arm = entity("fast-inserter", x - 2, y, 12)
        es += [input_arm]
        es += [entity("transport-belt", x + i, y, 4) for i in range(-6, -2)]
        coal_port = port("coal", x - 6, y, 4)
    es += [entity("transport-belt", x + i, y + 3, 4) for i in range(10)] + [output_arm, machine]
    output = port(product, x + 9, y + 3, 4, "output")
    access = [entity("transport-belt", x + i, y + 3, 4) for i in (10, 11)]
    return _plan(
        es,
        list(fluid_ports.values()) + ([coal_port] if coal_port else []) + [output],
        product=product,
        machine=machine,
        fluid_groups=groups,
        fluid_ports=fluid_ports,
        fluidbox_bindings=bindings,
        coal_port=coal_port,
        input_arm=input_arm,
        output_arm=output_arm,
        output_port=output,
        output_access=access,
        rated=rates,
        reserved_area=[[x - 6.5, y - 6.5], [x + 11.5, y + 4.5]],
        anchor={"x": x, "y": y},
        expansion_slots=[{"position": {"x": x + 6, "y": y}, "built": False}],
        expansion_keepouts=[entity("chemical-plant", x + 6, y)],
        layout_policy="fixed-typed-chemistry-cell-v1",
    )


def typed_fluid_edges(nodes, pairs, machine, fluidbox, stub):
    by = {xy(e): e for e in nodes}
    edges = []
    seen = set()

    def add(a, ai, b, bi):
        key = tuple(sorted(((_key(a), ai), (_key(b), bi))))
        if key not in seen:
            seen.add(key)
            edges.append({"a": dict(a, fluidbox_index=ai), "b": dict(b, fluidbox_index=bi)})

    def surface(e, d):
        return e["name"] != "pipe-to-ground" or e["direction"] == d

    for p, e in by.items():
        for d, (dx, dy) in VECTORS.items():
            other = by.get((p[0] + dx, p[1] + dy))
            if other and surface(e, d) and surface(other, (d + 8) % 16):
                add(e, 1, other, 1)
    for pair in pairs:
        add(by[tuple(pair["first"])], 1, by[tuple(pair["last"])], 1)
    add(machine, fluidbox, by[xy(stub)], 1)
    return edges


def fluid_source_blocks(root, board, source):
    """Read the missing scope of a legacy refinery only from its matching commissioning proof."""
    blocks = [b for b in board["blocks"].values() if b.get("reserved_area")]
    plan = board["blocks"].get("advanced_petroleum")
    scope = source.get("defense_scope_id")
    if not plan or "defense_scope_id" in plan or not scope or not board.get("catalog_fingerprint"):
        return blocks
    if not source.get("world_id") or source["world_id"] != board.get("world_id"):
        return blocks
    try:
        state = json.loads((Path(root) / "advanced-petroleum.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return blocks
    if (
        state.get("phase") == "verified"
        and state.get("world_id") == board["world_id"]
        and state.get("catalog_fingerprint") == board["catalog_fingerprint"]
        and state.get("plan") == plan
        and state.get("defense_scope_id") == scope
        and state.get("proof", {}).get("sources", {}).get(source.get("item")) == source
        and type(source.get("unit_number")) is int
        and state.get("bindings", {}).get(_key(source)) == source["unit_number"]
    ):
        return [dict(b, defense_scope_id=scope) if b is plan else b for b in blocks]
    return blocks


def distribution_apron(builder, source, blocks, root, board, obs):
    """A commissioned acid producer may have its own iron belt across the outlet."""
    result = source_owned_apron(builder, source, blocks)
    if (
        source.get("item") != "sulfuric-acid"
        or result.get("reason") != "chemical_source_apron_prospective_producer_obstruction"
    ):
        return result
    try:
        state = json.loads((Path(root) / "fluid-products.json").read_text(encoding="utf-8"))["products"][
            "sulfuric-acid"
        ]
    except (OSError, ValueError, KeyError):
        return result
    plan = board["blocks"].get("fluid_product_sulfuric-acid")
    if (
        not plan
        or state.get("phase") != "verified"
        or board.get("world_id") != obs["world_id"]
        or state.get("world_id") != obs["world_id"]
        or not board.get("catalog_fingerprint")
        or state.get("catalog_fingerprint") != board["catalog_fingerprint"]
        or state.get("plan") != plan
        or state.get("proof", {}).get("source") != source
    ):
        return result
    x, y = xy(source)
    dx, dy = VECTORS[source["facing"]]
    eligible = {(x + dx * n, y + dy * n) for n in range(2, 5)}
    belts = [e for e in plan["entities"] if e["name"] == "transport-belt" and xy(e) in eligible]
    for belt in belts:
        unit = state.get("bindings", {}).get(_key(belt))
        if (
            type(unit) is not int
            or unit <= 0
            or not any(
                e.get("unit_number") == unit
                and e.get("type") == "transport-belt"
                and e.get("direction") == belt["direction"]
                and _key(e) == _key(belt)
                for e in obs["entities"]
            )
        ):
            continue
        # Re-run every ownership and reservation check with just this one surface tile crossed.
        view = dict(plan, entities=[e for e in plan["entities"] if e is not belt])
        exit_path = source_owned_apron(builder, source, [view if b is plan else b for b in blocks])
        if exit_path.get("ok") and belt["position"] in exit_path["path"][2:]:
            return dict(exit_path, required_belt_unit=unit)
    return result


def _water_corner(source, apron, entities, destination=None):
    """Turn toward the consumer before the intake would touch another pipe."""
    path = apron.get("path", [])
    facing = source.get("facing")
    if source.get("item") != "water" or facing not in VECTORS or len(path) != 4 or not apron.get("owner_index"):
        return None
    if destination is None and facing != 12:
        return None
    dx, dy = VECTORS[facing]
    x, y = xy(source)
    if path != [dict(x=x + dx * i, y=y + dy * i) for i in range(4)]:
        return None
    if not any(e["name"] == "pipe" and xy(e) == (x + 4 * dx, y + 4 * dy) for e in entities):
        return None
    tx, ty = dy, -dx
    if destination and (destination["x"] - x) * tx + (destination["y"] - y) * ty < 0:
        tx, ty = -tx, -ty
    return dict(x=x + 2 * dx + tx, y=y + 2 * dy + ty)


def _header_exit(source, apron, hard):
    """Carry the straight header clearance through the fewest-turn search."""
    if source.get("item") != "water":
        return
    dx, dy = VECTORS[source["facing"]]
    if source.get("prospective_unbuilt") and not apron["path"]:
        from .water_distribution import OUTLET_CLEARANCE

        x, y = xy(source)
        apron["path"] = [dict(x=x + i * dx, y=y + i * dy) for i in range(OUTLET_CLEARANCE + 1)]
    for p in apron["path"][1:-1]:
        for sign in (-1, 1):
            hard.add((p["x"] + dy * sign, p["y"] + dx * sign))


def source_owned_apron(builder, source, blocks, maximum_steps=4):
    """Producer-approved straight exit, never a wholesale reservation exemption."""
    if type(maximum_steps) is not int or not 1 <= maximum_steps <= 4:
        raise ValueError("source-owned apron is bounded to four outward cells")

    def overlaps_cell(p, area):
        return (
            p["x"] + 0.49 > area[0][0]
            and p["x"] - 0.49 < area[1][0]
            and p["y"] + 0.49 > area[0][1]
            and p["y"] - 0.49 < area[1][1]
        )

    owners = [
        (index, block)
        for index, block in enumerate(blocks)
        if block.get("reserved_area") and overlaps_cell(source["position"], block["reserved_area"])
    ]
    if not owners:
        return {"ok": True, "owner_index": None, "path": []}
    if len(owners) != 1:
        return {"ok": False, "reason": "chemical_source_overlapping_owner_reservations"}
    index, block = owners[0]
    matching = [
        p
        for p in block.get("ports", [])
        if all(
            p.get(k) == source.get(k)
            for k in ("kind", "item", "direction", "facing", "name", "position", "fluidbox_index")
        )
    ]
    if (
        len(matching) != 1
        or not source.get("defense_scope_id")
        or block.get("defense_scope_id") != source["defense_scope_id"]
        or source.get("facing") not in VECTORS
    ):
        return {"ok": False, "reason": "chemical_source_apron_owner_or_typed_port_unverified"}
    occupied = builder._occupied_by_plan(block["entities"])
    dx, dy = VECTORS[source["facing"]]
    path = [deepcopy(source["position"])]
    for step in range(1, maximum_steps + 1):
        p = {"x": source["position"]["x"] + step * dx, "y": source["position"]["y"] + step * dy}
        if (p["x"], p["y"]) in occupied:
            return {"ok": False, "reason": "chemical_source_apron_prospective_producer_obstruction"}
        if any(
            i != index and overlaps_cell(p, b["reserved_area"]) for i, b in enumerate(blocks) if b.get("reserved_area")
        ):
            return {"ok": False, "reason": "chemical_source_apron_hits_foreign_reservation"}
        path.append(p)
        if not overlaps_cell(p, block["reserved_area"]):
            return {"ok": True, "owner_index": index + 1, "path": path}
    return {"ok": False, "reason": "chemical_source_apron_has_no_exit_within_four_steps"}


CHEMICAL_CROSSING_WITNESS_LUA = r"""
local crossing_types={["transport-belt"]=true,["underground-belt"]=true,["electric-pole"]=true,inserter=true}
local function registered_pipe(e,fluid)
 fluid=fluid or "crude-oil"
 if fluid~="crude-oil" and fluid~="water" and fluid~="heavy-oil" and fluid~="petroleum-gas" then return false end
 if not e or not e.valid or e.name~="pipe" or e.type~="pipe" or e.force~=f or e.surface~=s
  or not e.unit_number or e.quality.name~="normal" then return false end
 for name in pairs(e.get_fluid_contents())do if name~=fluid then return false end end
 return true
end
local function crossing_obstacle(e)
 local rock=e.type=="simple-entity"and(e.name=="big-rock"or e.name=="huge-rock"or e.name=="big-sand-rock")
 local natural=e.force.name=="neutral"and e.minable and(e.type=="tree"or rock)
 return e~=a and e.type~="resource"and e.type~="corpse"and not natural
end
local function crossing_witness(e,fluid)
 if not e or not e.valid or not(crossing_types[e.type] or registered_pipe(e,fluid))or e.force~=f or e.surface~=s or not e.unit_number then return nil end
 return{name=e.name,type=e.type,position=pos(e.position),unit_number=e.unit_number,world_id=args.world_id,
  force_index=f.index,direction=e.direction,fluid=fluid}
end
"""


CHEMICAL_PIPE_SURVEY_LUA = (
    r"""
local args=helpers.json_to_table(PAYLOAD)
if not d or d.world_id~=args.world_id then return {ok=false,reason="chemical_fluid_crossing_world_changed"}end
"""
    + CHEMICAL_CROSSING_WITNESS_LUA
    + r"""
local b=args.bounds;local hard={};local soft={};local crossings={};local apron={}
local oil={}
for _,q in ipairs(args.crude_pipes or {})do oil[q.unit_number]=q end
local function same(p,q)return p.x==q.x and p.y==q.y end
local function preserved(e)
 local q=e.unit_number and oil[e.unit_number]
 return q and same(q.position,e.position) and registered_pipe(e,q.fluid)
end
local function key(p)return p.x..":"..p.y end
for _,p in ipairs(args.apron_path)do apron[key(p)]=true end
for y=b.min_y,b.max_y do for x=b.min_x,b.max_x do local p={x=x,y=y};local area={{x-.49,y-.49},{x+.49,y+.49}};local blocked=false;local assets={}
 for _,zone in ipairs(args.zones)do local z=zone.area;if x+.49>z[1][1]and x-.49<z[2][1]and y+.49>z[1][2]and y-.49<z[2][2]then blocked=true;break end end
 for index,z in ipairs(args.reservations)do
  if x+.49>z[1][1]and x-.49<z[2][1]and y+.49>z[1][2]and y-.49<z[2][2]
   and not(index==args.owner_index and apron[key(p)])then blocked=true;break end
 end
 if s.count_entities_filtered{area=area,type="resource"}>0 then blocked=true end
 for _,tile in pairs(s.find_tiles_filtered{area=area})do for layer in pairs(prototypes.entity.pipe.collision_mask.layers)do if tile.collides_with(layer)then blocked=true;break end end end
 for _,e in pairs(s.find_entities_filtered{area=area})do
  if crossing_obstacle(e)then local q=oil[e.unit_number];local witness=crossing_witness(e,q and q.fluid)
   if witness then assets[#assets+1]=witness else blocked=true end
  end
 end
 for _,e in pairs(s.find_entities_filtered{area={{x-1.49,y-1.49},{x+1.49,y+1.49}}})do
  local diagonal=e.name=="pipe" and math.abs(x-e.position.x)==1 and math.abs(y-e.position.y)==1
  if not diagonal and not preserved(e) and not(e.unit_number==args.source.unit_number and same(e.position,args.source.position))then
   for _ in pairs(e.prototype.fluidbox_prototypes or{})do blocked=true;break end
  end
 end
 if same(p,args.source.position)then blocked=false;assets={}end
 if blocked then hard[#hard+1]=p elseif #assets>0 then soft[#soft+1]=p;crossings[#crossings+1]={position=p,assets=assets}end
end end;return {ok=true,hard=hard,soft=soft,crossings=crossings}
"""
)


def _valid_fluid_crossing(witness, world):
    if (
        not isinstance(witness, dict)
        or witness.get("world_id") != world
        or not isinstance(witness.get("name"), str)
        or not witness["name"]
        or not isinstance(witness.get("type"), str)
        or (witness["type"] not in FLUID_CROSSING_TYPES and not witness["type"] == witness["name"] == "pipe")
        or type(witness.get("unit_number")) is not int
        or witness["unit_number"] < 1
        or type(witness.get("force_index")) is not int
        or witness["force_index"] < 1
        or type(witness.get("direction")) is not int
        or witness["direction"] not in VECTORS
    ):
        return False
    p = witness.get("position")
    return (
        isinstance(p, dict)
        and set(p) == {"x", "y"}
        and all(type(v) in (int, float) and math.isfinite(v) for v in p.values())
    )


def _observed_fluid_crossing(obs, witness):
    return any(
        all(e.get(k) == witness[k] for k in ("name", "type", "unit_number", "position", "direction"))
        for e in obs.get("entities", [])
    )


def _fluid_buried_cells(pairs):
    cells = set()
    for pair in pairs:
        first, last = pair["first"], pair["last"]
        dx, dy = VECTORS[pair["direction"]]
        span = pair["span"]
        if (
            type(span) is not int
            or not 2 <= span <= 32
            or len(first) != 2
            or len(last) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in first + last)
            or tuple(last) != (first[0] + dx * span, first[1] + dy * span)
        ):
            raise ValueError("bounded straight fluid pair required")
        cells.update((first[0] + dx * i, first[1] + dy * i) for i in range(1, span))
    return cells


CHEMICAL_CROSSING_PROOF_LUA = (
    r"""
local args=helpers.json_to_table(PAYLOAD)
if not d or d.world_id~=args.world_id then return {ok=false,reason="chemical_fluid_crossing_world_changed"}end
"""
    + CHEMICAL_CROSSING_WITNESS_LUA
    + r"""
local expected={};local seen={};local spans={};local owned={}
for _,box in pairs(prototypes.entity["pipe-to-ground"].fluidbox_prototypes)do for _,c in pairs(box.pipe_connections)do
 if c.connection_type=="underground"then spans[#spans+1]=c.max_underground_distance end
end end
if #spans~=1 then return {ok=false,reason="chemical_fluid_crossing_native_span_unavailable"}end
for _,pair in ipairs(args.pairs)do if pair.span>spans[1]then return {ok=false,reason="chemical_fluid_crossing_native_span_changed"}end end
for _,q in ipairs(args.owned_targets or{})do local e=target(q.position,"pipe")
 if q.unit_number then
  if not e or e.force~=f or e.surface~=s or e.unit_number~=q.unit_number or e.quality.name~="normal"
   or e.position.x~=q.position.x or e.position.y~=q.position.y then return {ok=false,reason="chemical_owned_crossing_unit_changed"}end
  for name in pairs(e.get_fluid_contents())do if name~=q.fluid then return {ok=false,reason="chemical_owned_crossing_fluid_changed"}end end
  owned[e.unit_number]=true
 elseif e then return {ok=false,reason="chemical_unbound_owned_crossing_present"}end
end
for _,q in ipairs(args.owned_belts or{})do
 local e=target(q.position,"transport-belt")
 if not e or not e.valid or e.force~=f or e.surface~=s or e.quality.name~="normal"
  or e.unit_number~=q.unit_number or e.direction~=q.direction or e.position.x~=q.position.x or e.position.y~=q.position.y then
  return {ok=false,reason="chemical_owned_belt_crossing_changed"}
 end
 owned[e.unit_number]=true
end
for _,q in ipairs(args.assets)do
 local e=target(q.position,q.name);local fresh=crossing_witness(e,q.fluid)
 if not fresh or q.force_index~=f.index or fresh.unit_number~=q.unit_number or fresh.type~=q.type or fresh.direction~=q.direction
  or fresh.position.x~=q.position.x or fresh.position.y~=q.position.y then
  return {ok=false,reason="chemical_preserved_fluid_crossing_missing_or_changed",unit_number=q.unit_number}
 end
 expected[q.unit_number]=q
end
for _,p in ipairs(args.cells)do local area={{p.x-.49,p.y-.49},{p.x+.49,p.y+.49}}
 if s.count_entities_filtered{area=area,type="resource"}>0 then return {ok=false,reason="chemical_fluid_crossing_resource_changed",position=p}end
 for _,zone in ipairs(args.zones)do local z=zone.area
  if p.x+.49>z[1][1]and p.x-.49<z[2][1]and p.y+.49>z[1][2]and p.y-.49<z[2][2]then
   return {ok=false,reason="chemical_fluid_crossing_mining_reservation_changed",position=p}
  end
 end
 for _,tile in pairs(s.find_tiles_filtered{area=area})do for layer in pairs(prototypes.entity.pipe.collision_mask.layers)do
  if tile.collides_with(layer)then return {ok=false,reason="chemical_fluid_crossing_terrain_changed",position=p}end
 end end
 for _,e in pairs(s.find_entities_filtered{area=area})do if crossing_obstacle(e)then
  local q=expected[e.unit_number]
  if not owned[e.unit_number]and(not q or not crossing_witness(e,q.fluid))then
   return {ok=false,reason="chemical_fluid_crossing_unrecorded_asset",position=p}
  end
  seen[e.unit_number]=true
 end end
end
for unit in pairs(expected)do if not seen[unit]then return {ok=false,reason="chemical_fluid_crossing_witness_outside_tunnel",unit_number=unit}end end
return {ok=true,preserved_assets=#args.assets,fluid_pairs=#args.pairs}
"""
)


def _commissioned_row_crossings(game, obs, plan, cells, actual):
    """An external surface feed may have been built after the sulfur water tunnel."""
    if plan.get("layout_policy") != "permanent-typed-chemistry-v1":
        return []
    preserved = {xy(q) for q in plan.get("preserved_fluid_crossings", [])}
    pending = {p: actual[("transport-belt", *p)] for p in cells - preserved if ("transport-belt", *p) in actual}
    if not pending:
        return []
    from .production_rows import BLOCK_PREFIX, STATE_PREFIX

    root = Path(game.cfg.runtime_dir)
    board = json.loads((root / "pcb-board.json").read_text(encoding="utf-8"))
    if board["world_id"] != obs["world_id"] or board["blocks"].get("chemical_sulfur") != plan:
        return []
    accepted = []
    for name, block in board["blocks"].items():
        blue = name == "chemical_science_production"
        if not blue and not name.startswith(BLOCK_PREFIX):
            continue
        matches = [e for e in block.get("entities", []) if e["name"] == "transport-belt" and xy(e) in pending]
        if not matches:
            continue
        if blue:
            # Blue commissioning itself requires a fresh sulfur proof. Its
            # authorized build already records each installed belt's unit.
            from .advanced_circuits import _hash

            row = json.loads((root / "chemical-science.json").read_text(encoding="utf-8"))
            if (
                row.get("phase") not in ("build", "verified")
                or row.get("construction_authorized") is not True
                or type(row.get("prepared_tick")) is not int
                or not 0 <= row["prepared_tick"] <= obs["tick"]
                or block.get("clearance_world_id") != obs["world_id"]
                or row.get("source_plan_revisions", {}).get("sulfur") != _hash(plan)
            ):
                continue
        else:
            key = name[len(BLOCK_PREFIX) :]
            if not key or not all(c.isalnum() or c in "-_" for c in key):
                continue
            row = json.loads((root / f"{STATE_PREFIX}{key}.json").read_text(encoding="utf-8"))
            if row.get("key") != key or row.get("phase") != "verified":
                continue
        if (
            row.get("world_id") != obs["world_id"]
            or row.get("catalog_fingerprint") != board["catalog_fingerprint"]
            or row.get("plan") != block
        ):
            continue
        for spec in matches:
            live = pending[xy(spec)]
            unit = live.get("unit_number")
            if blue and row.get("bindings", {}).get(_key(spec)) != unit:
                continue
            if type(unit) is int and unit > 0 and live.get("direction") == spec["direction"]:
                accepted.append(dict(position=spec["position"], direction=spec["direction"], unit_number=unit))
    return accepted


def fluid_crossing_proof(game, obs, plan, *, owned_bindings=None):
    """Fresh immutable crossings; legacy plans make no new preservation claim."""
    pairs = plan.get("fluid_underground_pairs", [])
    assets = plan.get("preserved_fluid_crossings", [])
    if not isinstance(pairs, list) or not isinstance(assets, list):
        return {"ok": False, "reason": "chemical_fluid_crossing_witness_invalid"}
    if not pairs and not assets:
        return (
            {"ok": False, "reason": "chemical_owned_crossing_contract_invalid"}
            if plan.get("owned_fluid_crossings")
            else {"ok": True, "preserved_assets": 0, "fluid_pairs": 0}
        )
    if not obs.get("ok", True) or not isinstance(obs.get("world_id"), str) or not obs["world_id"]:
        return {"ok": False, "reason": "chemical_fluid_crossing_observation_invalid"}
    try:
        cells = _fluid_buried_cells(pairs)
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "reason": "chemical_fluid_crossing_pairs_invalid"}
    owned = []
    owned_belts = []
    actual = {(e["name"], *xy(e)): e for e in obs.get("entities", [])}
    try:
        # The cell's own iron belt is routed after its pipes. Only an exact
        # paid binding over the interior of a tunnel may stand at proof time.
        if plan.get("layout_policy") == "fixed-paid-fluid-product-cell-v1":
            for spec in plan["entities"]:
                if spec["name"] != "transport-belt" or xy(spec) not in cells:
                    continue
                unit = (owned_bindings or {}).get(_key(spec))
                live = actual.get(("transport-belt", *xy(spec)))
                if unit is None and not live:
                    continue
                if (
                    type(unit) is not int
                    or unit <= 0
                    or not live
                    or live["unit_number"] != unit
                    or live.get("direction") != spec["direction"]
                ):
                    return {"ok": False, "reason": "chemical_owned_belt_crossing_changed"}
                owned_belts.append(dict(position=spec["position"], direction=spec["direction"], unit_number=unit))
        for row in plan.get("owned_fluid_crossings", []):
            q = row["pipe"]
            p = xy(q)
            if (
                row.get("schema") != "same-consumer-fluid-v1"
                or q.get("name") != "pipe"
                or q.get("direction", 0) != 0
                or q.get("fluid") not in ("water", "petroleum-gas")
                or row.get("pair") not in pairs
                or p not in _fluid_buried_cells([row["pair"]])
                or not any(e["name"] == "pipe" and xy(e) == p for e in plan["entities"])
                or not isinstance(q.get("owner_revision"), str)
                or len(q["owner_revision"]) != 64
            ):
                return {"ok": False, "reason": "chemical_owned_crossing_contract_invalid"}
            unit = (owned_bindings or {}).get(_key(q))
            live = actual.get(("pipe", *p))
            if live and (type(unit) is not int or live.get("unit_number") != unit):
                return {"ok": False, "reason": "chemical_owned_crossing_unit_changed"}
            owned.append(dict(name="pipe", position=q["position"], fluid=q["fluid"], unit_number=unit))
    except (KeyError, ValueError, TypeError):
        return {"ok": False, "reason": "chemical_owned_crossing_contract_invalid"}
    seen = set()
    for q in assets:
        if not _valid_fluid_crossing(q, obs["world_id"]) or q["unit_number"] in seen:
            return {"ok": False, "reason": "chemical_fluid_crossing_witness_invalid"}
        seen.add(q["unit_number"])
        if not _observed_fluid_crossing(obs, q):
            return {"ok": False, "reason": "chemical_preserved_fluid_crossing_missing_or_changed", "asset": q}
    if not cells:
        return {"ok": False, "reason": "chemical_fluid_crossing_witness_outside_tunnel"}
    try:
        owned_belts.extend(_commissioned_row_crossings(game, obs, plan, cells, actual))
    except (AttributeError, OSError, KeyError, TypeError, ValueError):
        return {"ok": False, "reason": "chemical_crossing_row_authority_unavailable"}
    try:
        zones = mining_reservations(game, obs["world_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"ok": False, "reason": "chemical_fluid_crossing_resource_scope_invalid"}
    args = {
        "world_id": obs["world_id"],
        "assets": assets,
        "pairs": pairs,
        "cells": [{"x": x, "y": y} for x, y in sorted(cells)],
        "zones": zones,
        "owned_targets": owned,
        "owned_belts": owned_belts,
    }
    return game.query(CHEMICAL_CROSSING_PROOF_LUA.replace("PAYLOAD", _payload(args)))


PIPE_TURNS = 6  # typed pipe route caps without a remedy rung
PIPE_DETOUR = 1.35


def _remote_sulfur_header(sources):
    """Apply the same routing policy to a preview and its commissioned outlet."""
    water = sources["water"]
    if not (water.get("prospective_unbuilt") or water.get("defense_scope_id") == "water-distribution:sulfur"):
        return False
    x, y = xy(water)
    u, v = xy(sources["petroleum-gas"])
    return max(abs(x - u), abs(y - v)) > 160


def _plastic_crossings(obs, board, plastic, source, bounds):
    """Only the bound gas line of the published plastic plant may be crossed."""
    if (
        not plastic
        or plastic.get("phase") != "verified"
        or plastic.get("product") != "plastic-bar"
        or plastic.get("world_id") != obs["world_id"]
        or plastic.get("catalog_fingerprint") != board.get("catalog_fingerprint")
        or not plastic.get("plan")
        or plastic["plan"] != board["blocks"].get("chemical_plastic-bar")
    ):
        return []
    return _bound_gas_pipes(obs, plastic, source, bounds)


def _gas_link_crossings(obs, board, link, source, bounds):
    """Route light oil underground across a commissioned, published gas trunk."""
    if (
        source.get("item") != "light-oil"
        or not link.get("complete")
        or not link.get("proof", {}).get("ok")
        or link.get("world_id") != obs["world_id"]
        or not link.get("catalog_fingerprint")
        or link["catalog_fingerprint"] != board.get("catalog_fingerprint")
        or not link.get("plan")
        or link["plan"] != board["blocks"].get("gas_link")
    ):
        return []
    return _bound_gas_pipes(obs, link, source, bounds)


def _bound_gas_pipes(obs, state, source, bounds):
    planned = {_key(e) for e in state["plan"]["entities"] if e["name"] == "pipe"}
    sx, sy = xy(source)
    result = []
    for e in obs["entities"]:
        if e["name"] != "pipe" or _key(e) not in planned or not e.get("unit_number"):
            continue
        x, y = xy(e)
        if (
            state.get("bindings", {}).get(_key(e)) == e["unit_number"]
            and (e.get("fluids") or {}).get("petroleum-gas", 0) > 0
            and max(abs(x - sx), abs(y - sy)) > 2
            and bounds["min_x"] < x < bounds["max_x"]
            and bounds["min_y"] < y < bounds["max_y"]
        ):
            result.append(dict(position=e["position"], unit_number=e["unit_number"], fluid="petroleum-gas"))
    return result


def _turn_across_pipe(a, b, facing, apron, hard, soft, bounds, maximum, accepts, end_direction):
    """Step away from the crossing before turning into a straight underground mouth."""
    from .routing import _segments, metrics

    dx, dy = VECTORS[facing]
    reach = len(apron["path"]) - 1
    if reach < 1:
        return None
    for side in (-1, 1):

        def point(i, j):
            return a["x"] + i * dx - side * j * dy, a["y"] + i * dy + side * j * dx

        if not all(point(reach + 1, j) in soft for j in (1, 2, 3)):
            continue
        head = [point(i, 0) for i in range(reach + 1)]
        head.extend((point(reach, -1), point(reach + 1, -1)))
        head.extend(point(reach + 1, j) for j in range(6))
        if any(
            p in hard or not (bounds["min_x"] <= p[0] <= bounds["max_x"] and bounds["min_y"] <= p[1] <= bounds["max_y"])
            for p in head
        ):
            continue
        prefix = _segments(head, facing, None)[:-1]

        def validate(row):
            return accepts(dict(row, segments=prefix + row["segments"]))

        route = route_trunks(
            dict(x=head[-1][0], y=head[-1][1]),
            b,
            occupied=hard | set(head[:-1]),
            bounds=bounds,
            end_direction=end_direction,
            max_nodes=200000,
            max_turns=PIPE_TURNS,
            max_detour_ratio=PIPE_DETOUR,
            candidate_validator=validate,
            long_route_turns=20,
            crossing=(soft, maximum),
        )
        if route.get("ok"):
            segments = prefix + route["segments"]
            path = [xy(e) for e in segments]
            return dict(route, segments=segments, path=path, metrics=metrics(path))
    return None


def _acid_bus_bounds(bounds, a, b, band):
    """Survey room for a parallel pipe beyond the nearer end of a separating bus."""
    if not band or not (min(a["x"], b["x"]) < band[0] and max(a["x"], b["x"]) >= band[2]):
        return bounds
    low, high = sorted((a["y"], b["y"]))
    if high < band[1] or low >= band[3]:
        return bounds
    width = bounds["max_x"] - bounds["min_x"] + 1
    spare = int(40000 // width) - int(bounds["max_y"] - bounds["min_y"] + 1)
    extra = min(36, spare)
    if extra <= 0:
        return bounds
    if low - band[1] < band[3] - high:
        return dict(bounds, min_y=bounds["min_y"] - extra)
    return dict(bounds, max_y=bounds["max_y"] + extra)


def plan_typed_fluid_connection(
    game,
    builder,
    obs,
    source,
    destination,
    core,
    prior_groups=(),
    *,
    owned_prior=None,
    remote_acid=False,
    iron_approach=5,
    refinery_outlet=False,
    refinery_feed=False,
    lubricant_crossing=False,
    acid_feed=False,
    remote_water=False,
    shore_detour=False,
    corner_water=False,
    plastic=None,
):
    """Bounded ordinary pipe route. Source and all other fluid networks stay fixed."""
    if (
        source.get("item") != destination.get("item")
        or source.get("kind") != "fluid"
        or source.get("name") != "pipe"
        or source.get("facing") not in VECTORS
        or type(source.get("unit_number")) is not int
    ):
        return {"ok": False, "reason": "exact_matching_typed_fluid_source_required"}
    a, b = source["position"], destination["position"]
    distance = abs(a["x"] - b["x"]) + abs(a["y"] - b["y"])
    # Remedy ladder (remedy.ROUTE_RELAX, rungs of the late fluid planners): more turns and detour, hard maxima.
    from . import remedy

    relax = remedy.route_limits()
    turns = max(PIPE_TURNS, relax["long_route_turns"] or PIPE_TURNS)
    detour = max(PIPE_DETOUR, relax["max_detour_ratio"] or PIPE_DETOUR)
    # Leaving the endpoint rectangle by n tiles costs at least 2*n extra steps.
    margin = max(12, math.floor(((detour - 1) * distance + 4) / 2))
    # A distant fluid header can fit the survey with the same narrow corridor
    # used for remote intakes even when its full detour envelope cannot.
    width = abs(a["x"] - b["x"]) + 1
    height = abs(a["y"] - b["y"]) + 1
    narrow_supply = (
        source["item"] in ("water", "petroleum-gas") and (width + 2 * margin) * (height + 2 * margin) > 40000
    )
    # A remote sulfur plant may need both a shore detour and a witnessed
    # buried crossing of the refinery feed. Use the same survey for a
    # prospective intake and its commissioned replacement.
    if (
        source["item"] == "water"
        and distance > 160
        and "petroleum-gas" in core.get("fluid_groups", {})
        and not core.get("inputs")
    ):
        remote_water = shore_detour = True
    if remote_acid or acid_feed or remote_water or narrow_supply:
        margin = 12
    if remote_water and (source["item"] == "crude-oil" or (shore_detour and source["item"] == "water")):
        # Distant refinery inputs can have a lake or an oil field in the way.
        if (width + 80) * (height + 80) <= 40000:
            margin = 40
    bounds = {
        "min_x": min(a["x"], b["x"]) - margin,
        "max_x": max(a["x"], b["x"]) + (40 if acid_feed else margin),
        "min_y": min(a["y"], b["y"]) - margin,
        "max_y": max(a["y"], b["y"]) + margin,
    }
    if acid_feed:
        from .transport import bus_band

        bounds = _acid_bus_bounds(bounds, a, b, bus_band(game.cfg.runtime_dir, obs["world_id"]))
    if (bounds["max_x"] - bounds["min_x"] + 1) * (bounds["max_y"] - bounds["min_y"] + 1) > 40000:
        return {"ok": False, "reason": "chemical_pipe_survey_budget_exceeded"}
    span = game.query("""local spans={};for _,b in pairs(prototypes.entity["pipe-to-ground"].fluidbox_prototypes)do
for _,c in pairs(b.pipe_connections)do if c.connection_type=="underground"then spans[#spans+1]=c.max_underground_distance end end end;return {ok=true,spans=spans}""")
    if (
        not span.get("ok")
        or len(span.get("spans", [])) != 1
        or type(span["spans"][0]) is not int
        or span["spans"][0] < 2
    ):
        return {"ok": False, "reason": "native_pipe_span_unavailable"}
    board = json.loads((Path(game.cfg.runtime_dir) / "pcb-board.json").read_text(encoding="utf-8"))
    if board.get("world_id") != obs["world_id"]:
        return {"ok": False, "reason": "chemical_pipe_board_world_changed"}
    blocks = fluid_source_blocks(game.cfg.runtime_dir, board, source)
    blocks += [
        {"reserved_area": r["area"]} for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area")
    ]
    apron = distribution_apron(builder, source, blocks, game.cfg.runtime_dir, board, obs)
    if not apron.get("ok"):
        return apron
    corner = (
        _water_corner(source, apron, obs["entities"], b if corner_water == "toward_header" else None)
        if corner_water
        else None
    )
    if corner:
        owner = blocks[apron["owner_index"] - 1]
        if (corner["x"], corner["y"]) in builder._occupied_by_plan(owner["entities"]):
            return {"ok": False, "reason": "chemical_source_apron_prospective_producer_obstruction"}
        apron = dict(apron, path=apron["path"][:-1] + [corner])
    apron_crossing = None
    if apron["path"]:
        clear = preflight(game, builder, obs, [entity("pipe", p["x"], p["y"]) for p in apron["path"][1:]])
        if not clear.get("ok"):
            p = clear.get("position")
            eligible = apron["path"][2:]
            matches = [
                e
                for e in obs.get("entities", [])
                if e.get("name") == "transport-belt"
                and e.get("type") == "transport-belt"
                and e.get("position") == p
                and type(e.get("unit_number")) is int
                and e["unit_number"] > 0
                and e.get("direction") in VECTORS
            ]
            if (
                clear.get("reason") != "block_terrain_or_immovable_obstruction"
                or clear.get("entity") != "pipe"
                or p not in eligible
                or len(matches) != 1
            ):
                return {"ok": False, "reason": "chemical_source_apron_native_obstruction", "preflight": clear}
            apron_crossing = matches[0]
    reservations = [p["reserved_area"] for p in blocks]
    oil = _plastic_crossings(obs, board, plastic, source, bounds) if source["item"] == "petroleum-gas" else []
    if source["item"] == "light-oil" and not refinery_outlet and "gas_link" in board["blocks"]:
        from .gas_link_build import FILE

        path = Path(game.cfg.runtime_dir) / FILE
        if path.exists():
            oil.extend(_gas_link_crossings(obs, board, json.loads(path.read_text(encoding="utf-8")), source, bounds))
    outlet = refinery_outlet and source["item"] == "light-oil"
    if remote_acid or outlet or (remote_water and source["item"] == "water"):
        planned = {xy(e) for e in board["blocks"].get("basic_petroleum", {}).get("entities", []) if e["name"] == "pipe"}
        oil = [
            dict(position=e["position"], unit_number=e["unit_number"])
            for e in obs["entities"]
            if e["name"] == "pipe"
            and xy(e) in planned
            and (e.get("fluids") or {}).get("crude-oil", 0) > 0
            and type(e.get("unit_number")) is int
            and bounds["min_x"] + 1 <= xy(e)[0] <= bounds["max_x"] - 1
            and bounds["min_y"] + 1 <= xy(e)[1] <= bounds["max_y"] - 1
        ]
        if outlet:
            for pipe in oil:
                pipe["fluid"] = "crude-oil"
    refinery_water = remote_water and source["item"] == "water" and "crude-oil" in core.get("inputs", {})
    if refinery_water:
        # A sulfur feed can enclose the intake. Keep it on its own network,
        # requiring a native crossing witness and a buried clearance halo.
        sulfur = board["blocks"].get("chemical_sulfur", {})
        water_pipes = {xy(e) for e in sulfur.get("entities", []) if e["name"] == "pipe"}
        for e in obs["entities"]:
            if e["name"] != "pipe" or xy(e) not in water_pipes or type(e.get("unit_number")) is not int:
                continue
            x, y = xy(e)
            if (
                bounds["min_x"] < x < bounds["max_x"]
                and bounds["min_y"] < y < bounds["max_y"]
                and max(abs(x - a["x"]), abs(y - a["y"])) > 2
                and (e.get("fluids") or {}).get("water", 0) > 0
            ):
                oil.append(dict(position=e["position"], unit_number=e["unit_number"], fluid="water"))
    lubricant_crossing = lubricant_crossing and source["item"] == "lubricant"
    if (
        remote_acid
        or lubricant_crossing
        or (refinery_feed and source["item"] in ("heavy-oil", "light-oil"))
        or (acid_feed and source["item"] == "sulfuric-acid")
    ):
        producers = {"advanced_petroleum"}
        if acid_feed or lubricant_crossing:
            producers.update(
                ("fluid_product_sulfuric-acid", "basic_petroleum", "water_distribution", "chemical_sulfur")
            )
        planned = {
            xy(e)
            for name, block in board["blocks"].items()
            if name in producers or name.startswith("fluid_distribution_")
            for e in block.get("entities", [])
            if e["name"] == "pipe"
        }
        for e in obs["entities"]:
            if e["name"] != "pipe" or xy(e) not in planned or type(e.get("unit_number")) is not int:
                continue
            x, y = xy(e)
            if not (
                bounds["min_x"] + 1 <= x <= bounds["max_x"] - 1 and bounds["min_y"] + 1 <= y <= bounds["max_y"] - 1
            ):
                continue
            if max(abs(x - a["x"]), abs(y - a["y"])) <= (1 if lubricant_crossing else 2):
                continue
            for fluid in ("water", "crude-oil", "heavy-oil"):
                if (e.get("fluids") or {}).get(fluid, 0) > 0:
                    oil.append(dict(position=e["position"], unit_number=e["unit_number"], fluid=fluid))
    survey = game.query(
        CHEMICAL_PIPE_SURVEY_LUA.replace(
            "PAYLOAD",
            _payload(
                {
                    "world_id": obs["world_id"],
                    "bounds": bounds,
                    "source": source,
                    "reservations": reservations,
                    "owner_index": apron["owner_index"],
                    "apron_path": apron["path"],
                    "crude_pipes": oil,
                    "zones": mining_reservations(game, obs["world_id"]),
                }
            ),
        )
    )
    if not survey.get("ok"):
        return survey
    hard = {(p["x"], p["y"]) for p in survey.get("hard", [])}
    hard.update(builder._occupied_by_plan(core["entities"] + core["output_access"]))
    future_belts = [] if source["item"] == "water" else None
    future_hard = unbuilt_external_keepouts(builder, obs, board["blocks"], crossable_belts=future_belts)
    if xy(source) in future_hard or xy(destination) in future_hard:
        return {"ok": False, "reason": "chemical_fluid_endpoint_conflicts_with_unbuilt_external_plan"}
    hard.update(future_hard)
    area = core["reserved_area"]
    for ix in range(int(area[1][0] - area[0][0])):
        for iy in range(int(area[1][1] - area[0][1])):
            p = (area[0][0] + 0.5 + ix, area[0][1] + 0.5 + iy)
            if not (p[1] == b["y"] and p[0] <= b["x"]):
                hard.add(p)
    own = source["item"]
    if acid_feed or remote_water:
        hard.update(xy(e) for e in core["fluid_groups"][own])
    other = [e for name, es in core["fluid_groups"].items() if name != own for e in es]
    for e in other:
        p = xy(e)
        hard.add(p)
        hard.update((p[0] + dx, p[1] + dy) for dx, dy in VECTORS.values())
    if remote_acid:
        # Keep the west-facing iron approach free of either input pipe.
        px, py = xy(core["iron_port"])
        hard.update((px - i, py) for i in range(1, iron_approach + 1))
    if refinery_water and not prior_groups:
        # Leave the west-facing crude port and its approach clear for the second route.
        px, py = xy(core["inputs"]["crude-oil"])
        hard.update((px - i, py + j) for i in range(9) for j in (-1, 0, 1))
    independent_hard = set(hard)
    from .joint_fluid_routing import crossing_permission, validate_underpasses

    try:
        permitted, owners = crossing_permission(
            owned_prior,
            obs["world_id"],
            core,
            prior_groups,
            independent_hard,
            {(e["name"], *xy(e)) for e in obs.get("entities", [])},
        )
    except ValueError as exc:
        return {"ok": False, "reason": "chemical_owned_prior_changed", "detail": str(exc)}
    for e in prior_groups:
        p = xy(e)
        hard.add(p)
        hard.update((p[0] + dx, p[1] + dy) for dx, dy in VECTORS.values())
    hard.difference_update(permitted)
    hard -= {(a["x"], a["y"]), (b["x"], b["y"])}
    soft = {(p["x"], p["y"]) for p in survey.get("soft", [])}
    crossings = {}
    for row in survey.get("crossings", []):
        point_ = xy(row)
        assets = row.get("assets")
        if (
            point_ in crossings
            or not isinstance(assets, list)
            or not assets
            or any(
                not _valid_fluid_crossing(q, obs["world_id"]) or not _observed_fluid_crossing(obs, q) for q in assets
            )
        ):
            hard.add(point_)
            soft.discard(point_)
            continue
        crossings[point_] = assets
    # A bare "soft" cell is not permission to bury an unidentified native asset.
    hard.update(soft - crossings.keys())
    soft.intersection_update(crossings)
    # Surface belts without a live unit need no native witness yet. Reserve
    # their tiles exclusively for the interior of a buried water crossing.
    soft.update(xy(e) for e in future_belts or ())
    # Force the whole clearance halo underground. The live pipe itself still needs
    # a native witness and must remain in the buried cells through commissioning.
    for q in oil:
        x, y = xy(q)
        halo = {(x + i, y + j) for i in (-1, 0, 1) for j in (-1, 0, 1)}
        if any(e["unit_number"] == q["unit_number"] for e in crossings.get((x, y), [])):
            soft.update(halo)
        else:
            hard.update(halo)
    if apron_crossing and not any(
        all(q.get(k) == apron_crossing.get(k) for k in ("name", "type", "unit_number", "position", "direction"))
        for q in crossings.get(xy(apron_crossing), [])
        if xy(apron_crossing) in soft and xy(apron_crossing) not in hard
    ):
        return {"ok": False, "reason": "chemical_source_apron_native_obstruction", "preflight": clear}
    maximum = span["spans"][0]
    soft.update(permitted)
    # An existing crude line can run two tiles ahead of a refinery outlet.
    # Only a backwards-facing underground mouth can safely occupy the first tile.
    mouth = None
    if outlet and len(apron["path"]) >= 3:
        first, second = ((p["x"], p["y"]) for p in apron["path"][1:3])
        if first not in crossings and any(q.get("fluid") == "crude-oil" for q in crossings.get(second, [])):
            mouth = first
            soft.discard(first)

    def accepts(row):
        prefix = apron["path"]
        segments = row.get("segments", [])
        if prefix and (
            len(segments) < len(prefix)
            or any(
                xy(segments[i]) != (p["x"], p["y"])
                or (i < len(prefix) - (2 if corner else 1) and segments[i]["direction"] != source["facing"])
                for i, p in enumerate(prefix)
            )
        ):
            return False
        compiled = compile_pipe_crossings(row, soft, maximum)
        if not compiled.get("ok"):
            return False
        if not validate_underpasses(compiled, permitted, owners).get("ok"):
            return False
        by = {xy(e): e for e in compiled["entities"]}
        if mouth:
            inlet = by.get(mouth, {})
            return inlet.get("name") == "pipe-to-ground" and inlet.get("direction") == (source["facing"] + 8) % 16
        normal = prefix[:2] if apron_crossing else prefix
        return all(by.get((p["x"], p["y"]), {}).get("name") == "pipe" for p in normal)

    minimum_start_run = (apron["path"].index(apron_crossing["position"]) + 2) if apron_crossing else None
    if remote_water and "petroleum-gas" in core.get("fluid_groups", {}):
        _header_exit(source, dict(apron, path=apron["path"][:-1]) if corner else apron, hard)
    route = route_trunks(
        a,
        b,
        occupied=hard,
        bounds=bounds,
        start_direction=source["facing"],
        end_direction=destination["facing"],
        max_nodes=200000,
        max_turns=turns,
        max_detour_ratio=detour,
        candidate_validator=accepts,
        minimum_start_run=minimum_start_run,
        **(
            {"long_route_turns": 20, "crossing": (soft, maximum)}
            if acid_feed or remote_water or narrow_supply
            else {"long_route_turns": 12}
            if remote_acid
            else {}
        ),
    )
    if lubricant_crossing and not route.get("ok"):
        route = (
            _turn_across_pipe(
                a, b, source["facing"], apron, hard, soft, bounds, maximum, accepts, destination["facing"]
            )
            or route
        )
    result = compile_pipe_crossings(route, soft, maximum)
    if not result.get("ok"):
        return result
    owned = validate_underpasses(result, permitted, owners)
    if not owned.get("ok"):
        return owned
    result["owned_fluid_crossings"] = owned["crossings"]
    halo = set()
    for e in result["entities"]:
        p = xy(e)
        halo.add(p)
        halo.update((p[0] + dx, p[1] + dy) for dx, dy in VECTORS.values())
    result["independent_clear_cells"] = [list(p) for p in sorted(halo - independent_hard)]
    result["entities"] = [e for e in result["entities"] if xy(e) != xy(source)]
    result["maximum_underground_span"] = maximum
    first = (a["x"] + VECTORS[source["facing"]][0], a["y"] + VECTORS[source["facing"]][1])
    neighbor = next((e for e in result["entities"] if xy(e) == first), None)
    if not neighbor:
        return {"ok": False, "reason": "chemical_source_fixed_first_neighbor_missing"}
    result["first_neighbor"] = dict(neighbor, fluidbox_index=1)
    result["source_apron_exit"] = apron
    preserved = {}
    for point_ in _fluid_buried_cells(result["underground_pairs"]):
        for q in crossings.get(point_, []):
            old = preserved.get(q["unit_number"])
            if old and old != q:
                return {"ok": False, "reason": "chemical_fluid_crossing_witness_conflict"}
            preserved[q["unit_number"]] = q
    if "required_belt_unit" in apron and apron["required_belt_unit"] not in preserved:
        return {"ok": False, "reason": "chemical_source_apron_native_obstruction"}
    result["preserved_fluid_crossings"] = [deepcopy(preserved[u]) for u in sorted(preserved)]
    return result


def chemical_plan_isolation(game, fluid_plans, core):
    """No prospective mixed network, incidental live peer or stolen buried pair."""
    groups = {name: plan["nodes"] for name, plan in fluid_plans.items()}
    for first, a in groups.items():
        for second, b in groups.items():
            if first >= second:
                continue
            for e in a:
                for other in b:
                    x, y = xy(e)
                    qx, qy = xy(other)
                    if (x, y) == (qx, qy):
                        return {"ok": False, "reason": "chemical_fluid_networks_overlap"}
                    for direction, (dx, dy) in VECTORS.items():
                        if (
                            (qx, qy) == (x + dx, y + dy)
                            and (e["name"] != "pipe-to-ground" or e["direction"] == direction)
                            and (other["name"] != "pipe-to-ground" or other["direction"] == (direction + 8) % 16)
                        ):
                            return {"ok": False, "reason": "chemical_different_fluid_networks_touch"}
    mouths = [
        (name, e, plan["route"]["maximum_underground_span"])
        for name, plan in fluid_plans.items()
        for e in plan["nodes"]
        if e["name"] == "pipe-to-ground"
    ]
    expected = {}
    for name, plan in fluid_plans.items():
        for pair in plan["route"]["underground_pairs"]:
            first, last = tuple(pair["first"]), tuple(pair["last"])
            expected[(name, first)] = last
            expected[(name, last)] = first
    for name, e, span in mouths:
        x, y = xy(e)
        dx, dy = VECTORS[e["direction"]]
        candidates = []
        for other_name, other, _ in mouths:
            qx, qy = xy(other)
            distance = abs(qx - x) + abs(qy - y)
            if (
                other.get("direction") == (e["direction"] + 8) % 16
                and 0 < distance <= span
                and (qx, qy) == (x - dx * distance, y - dy * distance)
            ):
                candidates.append((distance, other_name, (qx, qy)))
        nearest = min(candidates) if candidates else None
        if not nearest or nearest[1:] != (name, expected.get((name, (x, y)))):
            return {"ok": False, "reason": "chemical_prospective_buried_pair_changed", "position": e["position"]}
    sources = [plan["source"]["unit_number"] for plan in fluid_plans.values()]
    nodes = merge_entities(*(groups.values()), [core["machine"]])
    maximum = max(p["route"]["maximum_underground_span"] for p in fluid_plans.values())
    return game.query(
        """local args=helpers.json_to_table("""
        + _payload({"nodes": nodes, "sources": sources, "span": maximum})
        + """);local allowed={}
for _,unit in ipairs(args.sources)do allowed[unit]=true end
for _,q in ipairs(args.nodes)do if not(q.unit_number and allowed[q.unit_number])then
 local p=q.position;local radius=q.name=="chemical-plant"and 2.49 or 1.49
 for _,e in pairs(s.find_entities_filtered{area={{p.x-radius,p.y-radius},{p.x+radius,p.y+radius}}})do
  local diagonal=q.name=="pipe" and e.name=="pipe" and math.abs(p.x-e.position.x)==1 and math.abs(p.y-e.position.y)==1
  if not diagonal and not allowed[e.unit_number]then for _ in pairs(e.prototype.fluidbox_prototypes or{})do return {ok=false,reason="chemical_prospective_foreign_fluid_peer",position=p,foreign_unit=e.unit_number}end end
 end
 if q.name=="pipe-to-ground"then for _,e in pairs(s.find_entities_filtered{area={{p.x-args.span,p.y-args.span},{p.x+args.span,p.y+args.span}},name="pipe-to-ground"})do
  local aligned=(q.direction%8==0 and p.x==e.position.x)or(q.direction%8==4 and p.y==e.position.y)
  if aligned and math.abs(p.x-e.position.x)+math.abs(p.y-e.position.y)<=args.span then return {ok=false,reason="chemical_existing_buried_peer_conflict",position=p}end
 end end
end end;return {ok=true}"""
    )


def _handoff(game, catalog, obs, consumer_id, fluid, source, neighbor, *, bind=False):
    from .fluid_handoffs import declare_handoff, bind_handoff

    try:
        return (bind_handoff if bind else declare_handoff)(game, catalog, obs, consumer_id, fluid, source, neighbor)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return {"ok": False, "reason": "chemical_fluid_handoff_context_invalid", "detail": str(exc)}


class ChemicalProduction:
    def __init__(
        self, game, builder, catalog, perimeter, *, gas_source=None, coal_source=None, water_source=None, site=None
    ):
        self.game, self.builder, self.catalog, self.perimeter = game, builder, catalog, perimeter
        self.site = site  # planned world: cell anchors from the master plan (block_sites)
        self.overrides = {"petroleum-gas": gas_source, "coal": coal_source, "water": water_source}
        self.path = Path(game.cfg.runtime_dir) / "chemical-production.json"
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.last_proof_failure = None

    def _save(self):
        _atomic_json(self.path, self.state)

    @staticmethod
    def owner(product) -> str:
        """Site allocation owner of one product's cell (``block_sites``)."""
        return "chemical_production_" + product

    def _dedicated_coal_preview(self, obs, parameters):
        """If no bus tap fits, try the existing published plastic belt with full source checks."""
        path = self.path.parent / "material-sources.json"
        if not path.exists():
            return {"ok": False}
        registry = json.loads(path.read_text(encoding="utf-8"))
        source = registry.get("sources", {}).get(SOURCE_KEYS["coal"])
        if not source or source.get("kind") == BUS_TAP:
            return {"ok": False}
        planner = copy(self)
        planner.overrides = dict(self.overrides, coal=source)
        return planner.prepare(obs, parameters)

    def _sources(self, obs, product):
        result = {}
        wanted = ["petroleum-gas"] + (["coal"] if product == "plastic-bar" else ["water"])
        for item in wanted:
            fluid = item != "coal"
            path = self.path.parent / ("fluid-sources.json" if fluid else "material-sources.json")
            registry = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not _identity(obs, registry, self.catalog):
                return {"ok": False, "reason": "chemical_source_registry_missing_or_changed", "item": item}
            saved = self.state.get("products", {}).get(product, {}).get("sources", {}).get(item)
            if saved and self.overrides[item] is not None and self.overrides[item] != saved:
                return {"ok": False, "reason": "chemical_bound_source_override_changed", "item": item}
            if not fluid and self.overrides[item] is None and (saved or {}).get("kind", BUS_TAP) == BUS_TAP:
                # A block beside the planned bus takes its belt input from the bus lane (owner layout
                # rule): the tap is planned with the site (``block_sites.bus_taps``).
                if saved or _bus_carries(self.path.parent, obs, item):
                    result[item] = {"kind": BUS_TAP, "item": item}
                    continue
            source_key = SOURCE_KEYS[item]
            if item == "water" and product == "sulfur" and "sulfur-water" in registry.get("sources", {}):
                source_key = "sulfur-water"
            elif item == "water" and product == "sulfur" and "sulfur-intake" in registry.get("sources", {}):
                source_key = "sulfur-intake"
            if item == "petroleum-gas":
                preferred = "plastic-gas" if product == "plastic-bar" else "sulfur-gas"
                if preferred in registry.get("sources", {}):
                    source_key = preferred
            source = saved or self.overrides[item] or registry.get("sources", {}).get(source_key)
            if not source:
                return {
                    "ok": False,
                    "reason": "explicit_usable_chemical_source_missing",
                    "item": item,
                    "registry_key": source_key,
                }
            if not isinstance(source, dict) or source not in registry.get("sources", {}).values():
                return {"ok": False, "reason": "chemical_source_not_exactly_published", "item": item}
            if fluid:
                for owner, rows in registry.get("handoffs", {}).items():
                    used = rows.get(item)
                    if (
                        owner != "chemical:" + product
                        and used
                        and used.get("source", {}).get("unit_number") == source.get("unit_number")
                    ):
                        return {
                            "ok": False,
                            "reason": "chemical_fluid_source_requires_independent_authorized_branch",
                            "item": item,
                            "existing_consumer": owner,
                        }
            if (
                source.get("kind") != ("fluid" if fluid else "item")
                or source.get("item") != item
                or source.get("direction") != "output"
                or source.get("world_id") != obs["world_id"]
                or type(source.get("unit_number")) is not int
                or source["unit_number"] < 1
                or source.get("name") != ("pipe" if fluid else "transport-belt")
                or type(source.get("facing")) is not int
                or source.get("facing") not in VECTORS
                or not isinstance(source.get("position"), dict)
                or set(source["position"]) != {"x", "y"}
                or any(
                    type(v) not in (int, float) or not math.isfinite(v) or v % 1 != 0.5
                    for v in source["position"].values()
                )
                or (fluid and (type(source.get("fluidbox_index")) is not int or source.get("fluidbox_index") != 1))
            ):
                return {"ok": False, "reason": "chemical_exact_typed_source_required", "item": item}
            result[item] = deepcopy(source)
        native = self.game.query(
            """local sources=helpers.json_to_table("""
            + _payload({k: v for k, v in result.items() if v.get("kind") != BUS_TAP})
            + """);local snapshots={}
for item,q in pairs(sources)do local e=target(q.position,q.name)
 if not e or e.force~=f or e.surface~=s or e.unit_number~=q.unit_number or e.position.x~=q.position.x or e.position.y~=q.position.y then return {ok=false,reason="chemical_source_identity_changed",item=item}end
 if q.kind=="fluid"then local fluids=e.get_fluid_contents();for name in pairs(fluids)do if name~=item then return {ok=false,reason="chemical_source_fluid_contaminated",item=item}end end
  if not e.has_fluid_segment(1)then return {ok=false,reason="chemical_source_pipeline_missing",item=item}end
  snapshots[item]={amount=fluids[item]or 0,extent=e.get_fluid_segment_extent_bounding_box(1),limit=prototypes.utility_constants.default_pipeline_extent}
 else if e.direction~=q.facing then return {ok=false,reason="chemical_coal_source_rotated"}end
  for i=1,2 do for _,stack in pairs(e.get_transport_line(i).get_contents())do if stack.name~=item then return {ok=false,reason="chemical_coal_source_contaminated"}end end end
 end
end;return {ok=true,snapshots=snapshots}"""
        )
        return dict(native, sources=result)

    def prepare(self, obs, parameters, *, _prospective_water=None, _preview_site=None):
        validate_chemical(parameters)
        product = parameters["product"]
        if not obs.get("technologies", {}).get(PRODUCTS[product]) or not all(
            obs.get("enabled_recipes", {}).get(r) for r in (product, "chemical-plant", "fast-inserter")
        ):
            return {
                "ok": False,
                "reason": "natural_chemical_technology_and_recipes_required",
                "technology": PRODUCTS[product],
            }
        if self.state and not _identity(obs, self.state, self.catalog):
            return {"ok": False, "reason": "chemical_world_or_catalog_changed"}
        ready = self._sources(obs, product)
        if not ready.get("ok"):
            return ready
        if _prospective_water is not None:
            from .joint_fluid_routing import ProspectiveWaterSource

            p = _prospective_water
            if (
                not isinstance(p, ProspectiveWaterSource)
                or product != "sulfur"
                or p.world_id != obs["world_id"]
                or p.catalog_fingerprint != self.catalog.fingerprint
                or p.old_source != ready["sources"]["water"]
                or p.port.get("item") != "water"
                or p.port.get("facing") not in VECTORS
            ):
                return {"ok": False, "reason": "chemical_prospective_water_context_invalid"}
            producer = json.loads((self.path.parent / "water-gathering.json").read_text(encoding="utf-8"))
            from .joint_fluid_routing import revision

            frame = revision(
                {
                    k: producer.get(k)
                    for k in ("world_id", "catalog_fingerprint", "core", "plan", "bindings", "defense_scope_id")
                }
            )
            from .water_distribution import valid_header_port

            if (
                frame != p.producer_revision
                or not valid_header_port(producer["core"]["pipes"], p.port)
                or producer.get("phase") != "verified"
            ):
                return {"ok": False, "reason": "chemical_prospective_water_producer_changed"}
            ready["sources"]["water"] = dict(p.port, unit_number=0, prospective_unbuilt=True)
        existing = self.state.get("products", {}).get(product)
        if existing:
            return (
                deepcopy(existing)
                if existing["sources"] == ready["sources"]
                else {"ok": False, "reason": "prepared_chemical_source_changed"}
            )
        board = json.loads((self.path.parent / "pcb-board.json").read_text(encoding="utf-8"))
        if not _identity(obs, board, self.catalog):
            return {"ok": False, "reason": "chemical_board_identity_changed"}
        source = ready["sources"]["petroleum-gas"]
        sx, sy = xy(source)
        remote_header = product == "sulfur" and _remote_sulfur_header(ready["sources"])
        anchors = [
            (sx + 10 + dx, sy + 4 + dy)
            for dx, dy in (
                (0, 0),
                (0, 14),
                (22, 0),
                (22, 14),
                (0, -14),
                (22, -14),
                (0, -28),
                (22, -28),
                (0, -42),
                (22, -42),
            )
        ]
        from . import block_sites

        # Planned world: anchors from the master plan; the source-relative ones only without a site service.
        found = block_sites.blocks(
            self.site, obs, self.owner(product), lambda ax, ay: chemical_core(self.catalog, product, ax, ay)
        )
        sited = None if found is None else [(anchor, block.name) for anchor, block in found]
        blocks_at = dict(found or ())  # anchor -> allocation (side and along range of a bus tap)
        allocations = dict(sited or ())
        reservations = [b["reserved_area"] for b in board["blocks"].values() if b.get("reserved_area")]
        reservations += [r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area")]
        bus = block_sites.planned_bus(self.path.parent, obs)
        coal_rate = chemical_rates(self.catalog, product)["inputs_per_minute"].get("coal", 0)
        gas_first = []
        if sited is not None:
            preferred = anchors[0]
            anchors = list(allocations)
            if product == "plastic-bar" and self.overrides["coal"] and ready["sources"]["coal"].get("kind") != BUS_TAP:
                # A dedicated belt needs no bus tap allocation. Keep the same
                # land, belt, pipe, expansion and defense checks as district sites.
                local = block_sites.fluid_sites(
                    self.site, obs, lambda ax, ay: chemical_core(self.catalog, product, ax, ay), preferred
                )
                anchors = list(dict.fromkeys(local + anchors))
            if product == "sulfur" and _prospective_water is None:
                header = self.path.parent / "water-distribution.json"
                water = json.loads(header.read_text(encoding="utf-8")) if header.exists() else {}
                preview = water.get("consumer_preview", {})
                anchor = preview.get("core", {}).get("anchor")
                if (
                    anchor
                    and water.get("phase") == "verified"
                    and _identity(obs, water, self.catalog)
                    and preview.get("product") == product
                    and xy(preview["sources"]["water"]) == xy(ready["sources"]["water"])
                    and preview["sources"]["petroleum-gas"] == source
                ):
                    local = block_sites.fluid_sites(
                        self.site,
                        obs,
                        lambda ax, ay: chemical_core(self.catalog, product, ax, ay),
                        (anchor["x"], anchor["y"]),
                    )
                    if hasattr(self.site, "sulfur_preview_anchor"):
                        prior = self.site.sulfur_preview_anchor(obs, preview)
                        if prior:
                            local = [prior] + local
                    anchors = list(dict.fromkeys(local + anchors))
                elif hasattr(self.site, "world"):
                    # With no commissioned branch, try the original water outlet.
                    # Run most of the long axis beside water, leaving the last
                    # quarter to approach the more crowded refinery header.
                    wx, wy = xy(ready["sources"]["water"])
                    dx, dy = sx - wx, sy - wy
                    if max(abs(dx), abs(dy)) > 160:
                        bend = (
                            (wx + round(dx * 0.75), wy + max(-6, min(6, dy)))
                            if abs(dx) >= abs(dy)
                            else (wx + max(-6, min(6, dx)), wy + round(dy * 0.75))
                        )
                        local = block_sites.fluid_sites(
                            self.site,
                            obs,
                            lambda ax, ay: chemical_core(self.catalog, product, ax, ay),
                            bend,
                            reserved=reservations,
                        )
                        anchors = list(dict.fromkeys(anchors + local))
                        if (
                            dy > 160
                            and 0 < dx < dy
                            and source.get("facing") == ready["sources"]["water"].get("facing") == 8
                        ):
                            # Both outlets point south. Leave room east of gas to
                            # turn north into the upper inlet before routing water.
                            def build(ax, ay):
                                return chemical_core(self.catalog, product, ax, ay)

                            _, height, _, _ = block_sites.footprint(build)
                            near = (sx + 2 * height, sy - round(dy / 5))
                            block_sites.survey_fluid_window(self.site, obs, build, near)
                            gas_first = block_sites.fluid_sites(self.site, obs, build, near, reserved=reservations)[:2]
            if not anchors and not gas_first:
                return {
                    "ok": False,
                    "reason": "chemical_no_site_allocation",
                    "product": product,
                    "candidate_failures": [],
                }
        if product == "sulfur" and _prospective_water is not None and _preview_site is not None:
            # With widely separated sources, place the bend at the plant so each
            # pipe survey stays narrow. Do not claim a district during preview.
            wx, wy = xy(ready["sources"]["water"])
            if max(abs(sx - wx), abs(sy - wy)) > 160:
                preferred = (
                    (wx + (48 if sx > wx else -48), sy + (11 if sy > wy else -11))
                    if abs(sx - wx) >= abs(sy - wy)
                    else (sx + (11 if sx > wx else -11), wy + (48 if sy > wy else -48))
                )
                local = block_sites.fluid_sites(
                    _preview_site,
                    obs,
                    lambda ax, ay: chemical_core(self.catalog, product, ax, ay),
                    preferred,
                    reserved=reservations,
                )
                anchors = local + anchors
        future_hard = unbuilt_external_keepouts(self.builder, obs, board["blocks"])
        failures = []
        started = time.monotonic()
        deadline = started + 20
        attempts = 0
        legal_sites = 0
        bypass_tried = False
        for x, y in gas_first + anchors:
            if time.monotonic() > deadline:
                break
            attempts += 1
            candidate = {"x": x, "y": y}
            core = chemical_core(self.catalog, product, x, y)
            if any(overlap(core["reserved_area"], r) for r in reservations):
                failures.append(
                    candidate_failure(candidate, "core_reservation", {"reason": "candidate_reserved_area_conflict"})
                )
                continue
            a, b = core["reserved_area"]
            if any(
                a[0] < px + 0.49 and px - 0.49 < b[0] and a[1] < py + 0.49 and py - 0.49 < b[1]
                for px, py in future_hard
            ):
                failures.append(
                    candidate_failure(
                        candidate, "core_reservation", {"reason": "candidate_overlaps_unbuilt_external_plan"}
                    )
                )
                continue
            land = survey_slots(self.game, [[core["reserved_area"]]])
            if not land.get("ok") or 1 not in land.get("legal", []):
                failures.append(
                    candidate_failure(
                        candidate,
                        "core_land",
                        {"reason": land.get("reason") or "candidate_not_land_and_resource_clear"},
                    )
                )
                continue
            legal_sites += 1
            es = core["entities"][:]
            coal_route = None
            taps, tap_entities, ignored = [], [], ()
            from_bus = bool(core["coal_port"]) and ready["sources"]["coal"].get("kind") == BUS_TAP
            pipe_core = core
            if from_bus:
                # The coal tap and its short belt first: the pipes then keep off them (a pipe is no
                # belt crossing; eval-1575138435: the gas pipe walled the tap port's one-tile approach).
                tapped = block_sites.bus_taps(
                    self.game,
                    self.builder,
                    obs,
                    bus,
                    blocks_at.get((x, y)),
                    owner=self.owner(product),
                    ports=[core["coal_port"]],
                    entities=es,
                    demand={"coal": coal_rate},
                )
                if not tapped.get("ok"):
                    failures.append(
                        dict(
                            candidate_failure(candidate, "coal_tap", tapped, item="coal"),
                            rows_rejected=tapped.get("rows_rejected") or {},
                            tap_failures=[
                                {k: f.get(k) for k in ("reason", "along")} for f in (tapped.get("failures") or [])[-3:]
                            ],
                        )
                    )
                    continue
                taps, ignored = tapped["taps"], tuple(tapped["ignored_units"])
                tap_entities = merge_entities(*(t["entities"] for t in taps)) if taps else []
                es = block_sites.own_entities(tapped["entities"], taps)
                coal_route = {
                    "underground_pairs": [p for r in tapped["routes"] for p in r.get("underground_pairs", [])]
                }
                pipe_core = dict(core, entities=merge_entities(es, tap_entities))
            fluid_plans = {}
            handoffs = {}
            prior = []
            ports = core["fluid_ports"]
            # Gas enters above water. From below, it needs the approach
            # before the water line reserves the adjacent turn.
            gas_below = remote_header and sy > xy(ports["water"])[1]
            order = (
                sorted(ports, key=lambda name: name != "petroleum-gas")
                if attempts <= len(gas_first) or gas_below
                else ports
            )
            for item in order:
                destination = ports[item]
                kwargs = {}
                if remote_header and item == "water":
                    kwargs.update(remote_water=True, shore_detour=True)
                if (
                    product == "sulfur"
                    and item == "petroleum-gas"
                    and self.state.get("products", {}).get("plastic-bar")
                ):
                    kwargs["plastic"] = self.state["products"]["plastic-bar"]
                if prior and all("independent_clear_cells" in p["route"] for p in fluid_plans.values()):
                    from .joint_fluid_routing import trusted_prior

                    kwargs["owned_prior"] = trusted_prior(obs["world_id"], core, fluid_plans)
                route = plan_typed_fluid_connection(
                    self.game, self.builder, obs, ready["sources"][item], destination, pipe_core, prior, **kwargs
                )
                if not route.get("ok"):
                    failures.append(
                        candidate_failure(
                            candidate,
                            "fluid_route",
                            route,
                            item=item,
                            source=ready["sources"][item],
                            destination=destination,
                        )
                    )
                    break
                nodes = merge_entities([ready["sources"][item]], route["entities"], core["fluid_groups"][item])
                extent_nodes = nodes + [
                    entity("pipe", px, py) for px, py in self.builder._occupied_by_plan([core["machine"]])
                ]
                extent = pipeline_extent(
                    ready["snapshots"][item]["extent"], extent_nodes, ready["snapshots"][item]["limit"]
                )
                if not extent.get("ok"):
                    failures.append(
                        candidate_failure(
                            candidate,
                            "pipeline_extent",
                            extent,
                            item=item,
                            source=ready["sources"][item],
                            destination=destination,
                        )
                    )
                    break
                stub = next(
                    e
                    for e in core["fluid_groups"][item]
                    if xy(e) == (x + core["fluidbox_bindings"][item]["offset"]["x"], y - 2)
                )
                fluid_plans[item] = {
                    "source": ready["sources"][item],
                    "nodes": nodes,
                    "route": route,
                    "extent": extent,
                    "edges": typed_fluid_edges(
                        nodes,
                        route["underground_pairs"],
                        core["machine"],
                        core["fluidbox_bindings"][item]["fluidbox_index"],
                        stub,
                    ),
                }
                handoffs[item] = {
                    "consumer_id": "chemical:" + product,
                    "source": ready["sources"][item],
                    "first_neighbor": route["first_neighbor"],
                }
                prior += route["entities"]
                es = merge_entities(es, route["entities"])
            if len(fluid_plans) != len(core["fluid_ports"]):
                continue
            if core["coal_port"] and not from_bus:
                coal_route = belt_connection(
                    self.game, self.builder, obs, ready["sources"]["coal"], core["coal_port"], es
                )
                if not bypass_tried and coal_route.get("reason") in (
                    "no_clean_trunk_corridor",
                    "belt_corridor_survey_budget_exceeded",
                ):
                    from .transport import waypoint_connection

                    coal = ready["sources"]["coal"]
                    via = _coal_bypass(board, coal, core["coal_port"])
                    if via and time.monotonic() < deadline:
                        bypass_tried = True
                        coal_route = waypoint_connection(
                            self.game,
                            self.builder,
                            obs,
                            coal,
                            core["coal_port"],
                            es,
                            via=[via],
                            short_legs=True,
                            max_detour_ratio=5,
                        )
                if not coal_route.get("ok"):
                    failures.append(
                        candidate_failure(
                            candidate,
                            "coal_route",
                            coal_route,
                            item="coal",
                            source=ready["sources"]["coal"],
                            destination=core["coal_port"],
                        )
                    )
                    continue
                es = merge_entities(es, coal_route["entities"])
            power = connect_power_groups(
                self.game,
                self.builder,
                obs,
                [core],
                es + tap_entities + core["output_access"] + core["expansion_keepouts"],
            )
            if not power.get("ok"):
                failures.append(candidate_failure(candidate, "power", power))
                continue
            es = merge_entities(es, power["entities"])
            check = preflight(
                self.game,
                self.builder,
                obs,
                merge_entities(es, tap_entities) + core["output_access"] + core["expansion_keepouts"],
                **({"ignored_units": ignored} if ignored else {}),
            )
            if not check.get("ok"):
                failures.append(candidate_failure(candidate, "whole_preflight", check))
                continue
            isolation = chemical_plan_isolation(self.game, fluid_plans, core)
            if not isolation.get("ok"):
                failures.append(candidate_failure(candidate, "fluid_isolation", isolation))
                continue
            scope = "chemical:" + product
            defense = self.perimeter.prepare_coverage(obs, scope, [core["reserved_area"]])
            if not defense.get("ok"):
                failure = candidate_failure(candidate, "defense", defense)
                return {
                    "ok": False,
                    "reason": "chemical_defense_preflight_failed",
                    "defense": defense,
                    "evidence": failure,
                }
            starts = [h["first_neighbor"] for h in handoffs.values()]
            es = merge_entities([{k: v for k, v in e.items() if k != "fluidbox_index"} for e in starts], es)
            plan = _plan(
                es,
                core["ports"],
                reserved_area=core["reserved_area"],
                underground_pairs=coal_route["underground_pairs"] if coal_route else [],
                fluid_underground_pairs=[
                    deepcopy(pair) for p in fluid_plans.values() for pair in p["route"]["underground_pairs"]
                ],
                preserved_fluid_crossings=list(
                    {
                        q["unit_number"]: deepcopy(q)
                        for p in fluid_plans.values()
                        for q in p["route"].get("preserved_fluid_crossings", [])
                    }.values()
                ),
                owned_fluid_crossings=[
                    deepcopy(q) for p in fluid_plans.values() for q in p["route"].get("owned_fluid_crossings", [])
                ],
                clear_obstacles=check["clear_obstacles"],
                clearance_world_id=obs["world_id"],
                defense_scope_id=scope,
                layout_policy="permanent-typed-chemistry-v1",
            )
            return {
                "ok": True,
                "prospective_only": _prospective_water is not None,
                "world_id": obs["world_id"],
                "catalog_fingerprint": self.catalog.fingerprint,
                "product": product,
                "phase": "build",
                "core": core,
                "plan": plan,
                "sources": ready["sources"],
                "taps": taps,
                "fluid_plans": fluid_plans,
                "fluid_handoffs": handoffs,
                "bindings": {},
                "defense_scope_id": scope,
                "defense_preview": defense,
                "blue_demand": blue_chemistry_demand(self.catalog),
                "rated": core["rated"],
                "site_allocation": allocations.get((x, y)),
                "planning_evidence": {
                    "candidate": candidate,
                    "attempted_candidates": attempts,
                    "legal_sites": legal_sites,
                    "previous_failures": failures[-6:],
                    "planning_seconds": round(time.monotonic() - started, 3),
                },
            }
        now = time.monotonic()
        evidence = {
            "product": product,
            "attempted_candidates": attempts,
            "legal_sites": legal_sites,
            "candidate_count": len(gas_first) + len(anchors),
            "planning_seconds": round(now - started, 3),
            "planning_budget_seconds": 20,
            "budget_exhausted": now > deadline,
            "candidate_failures": failures[-6:],
        }
        block_sites.keep(self.site, obs, self.owner(product), None)
        out = {
            "ok": False,
            "reason": "no_permanent_chemical_site_with_complete_typed_inputs",
            "failures": failures[-6:],
            "evidence": evidence,
        }
        coal_failed = [f for f in failures if f.get("stage") in ("coal_route", "coal_tap")]
        # A dedicated belt also frees the plant to move near the gas port
        # when no allocated bus site can connect its pipes.
        fluid_failed = any(f.get("stage") == "fluid_route" for f in failures)
        if (
            (coal_failed or (sited is not None and (not legal_sites or fluid_failed)))
            and product == "plastic-bar"
            and ready["sources"]["coal"].get("kind") == BUS_TAP
            and not self.state.get("products", {}).get(product)
            and self.overrides["coal"] is None
        ):
            alternative = self._dedicated_coal_preview(obs, parameters)
            if alternative.get("ok"):
                return alternative
        if coal_failed and blocks_at and bus is not None:
            if ready["sources"]["coal"].get("kind") != BUS_TAP:
                # Sites beside the bus, a coal belt that finds no way to them: the bus band lies between
                # (routes never cross it, ``transport.bus_band``): a coal lane on the bus serves them.
                out["plan_needs"] = plan_needs.make(
                    "route",
                    ACROSS_BAND,
                    block="chemical_production",
                    item="coal",
                    side=next((getattr(b, "side", None) for b in blocks_at.values() if getattr(b, "side", None)), None),
                    tried=len(coal_failed),
                    change="a built bus lane of coal (bus_lane) beside the chemical sites",
                )
            else:
                out["plan_needs"] = block_sites.tap_needs(self.owner(product), coal_failed[-1])
        return out

    def _bind(self, obs, entry):
        actual = {(e["name"], *xy(e)): e for e in obs["entities"]}
        changed = False
        for spec in entry["plan"]["entities"]:
            live = actual.get((spec["name"], *xy(spec)))
            old = entry["bindings"].get(_key(spec))
            retiring = entry.get("retiring_input_arm")
            if retiring and old == retiring and spec == entry["core"].get("input_arm") and not live:
                del entry["bindings"][_key(spec)]
                del entry["retiring_input_arm"]
                changed = True
                continue
            if old and (not live or live.get("unit_number") != old):
                return {"status": "blocked", "reason": "chemical_owned_asset_missing_or_replaced", "entity": spec}
            if live:
                if type(live.get("unit_number")) is not int:
                    return {"status": "blocked", "reason": "chemical_native_unit_missing"}
                if old is None:
                    entry["bindings"][_key(spec)] = live["unit_number"]
                    changed = True
        if changed:
            self._save()
        return None

    def step(self, obs, parameters):
        validate_chemical(parameters)
        product = parameters["product"]
        if self.state and not _identity(obs, self.state, self.catalog):
            return {"status": "blocked", "reason": "chemical_world_or_catalog_changed"}
        entry = self.state.get("products", {}).get(product)
        if entry and entry.get("prospective_only"):
            return {"status": "blocked", "reason": "chemical_prospective_preview_is_not_executable"}
        if not entry:
            entry = self.prepare(obs, parameters)
            if not entry.get("ok"):
                evidence = entry.get("evidence") or {
                    k: deepcopy(v) for k, v in entry.items() if k not in ("ok", "status")
                }
                return {"status": "blocked", **entry, "evidence": evidence}
            if not self.state:
                self.state = {
                    "world_id": obs["world_id"],
                    "catalog_fingerprint": self.catalog.fingerprint,
                    "products": {},
                }
            self.state["products"][product] = entry
            self._save()
            from . import block_sites

            block_sites.keep(self.site, obs, self.owner(product), entry.get("site_allocation"))
        sources = self._sources(obs, product)
        if not sources.get("ok") or sources.get("sources") != entry["sources"]:
            return {
                "status": "blocked",
                "reason": "prepared_chemical_source_changed_or_unavailable",
                "evidence": sources,
            }
        result = self._bind(obs, entry)
        if result:
            return result
        path = self.path.parent / "pcb-board.json"
        board = json.loads(path.read_text(encoding="utf-8"))
        name = "chemical_" + product
        if not _identity(obs, board, self.catalog):
            return {"status": "blocked", "reason": "chemical_board_identity_changed"}
        old = board["blocks"].get(name)
        if old and old != entry["plan"]:
            return {"status": "blocked", "reason": "chemical_registered_plan_changed"}
        if any(
            k != name and overlap(entry["core"]["reserved_area"], b["reserved_area"])
            for k, b in board["blocks"].items()
            if b.get("reserved_area")
        ):
            return {"status": "blocked", "reason": "chemical_reserved_area_conflict"}
        if not old:
            board["blocks"][name] = entry["plan"]
            _atomic_json(path, board)
        result = self.perimeter.ensure_coverage(obs, entry["defense_scope_id"], [entry["core"]["reserved_area"]])
        if result is not None:
            return result
        pipe_guard = surface_pipe_proof(self.game, obs, entry["plan"])
        if not pipe_guard.get("ok"):
            return {"status": "blocked", "reason": "chemical_preserved_surface_pipe_changed", "evidence": pipe_guard}
        crossing_guard = fluid_crossing_proof(self.game, obs, entry["plan"], owned_bindings=entry["bindings"])
        if not crossing_guard.get("ok"):
            return {
                "status": "blocked",
                "reason": "chemical_preserved_fluid_crossing_changed",
                "evidence": crossing_guard,
            }
        for fluid, h in entry["fluid_handoffs"].items():
            planned = {k: v for k, v in h["first_neighbor"].items() if k != "unit_number"}
            declared = _handoff(self.game, self.catalog, obs, h["consumer_id"], fluid, h["source"], planned)
            if not declared.get("ok"):
                return {"status": "blocked", "reason": "chemical_fluid_handoff_not_authorized", "evidence": declared}
            unit = entry["bindings"].get(_key(h["first_neighbor"]))
            if unit:
                neighbor = dict(planned, unit_number=unit)
                bound = _handoff(
                    self.game, self.catalog, obs, h["consumer_id"], fluid, h["source"], neighbor, bind=True
                )
                if not bound.get("ok"):
                    return {"status": "blocked", "reason": "chemical_fluid_handoff_not_bound", "evidence": bound}
                if h["first_neighbor"] != neighbor:
                    h["first_neighbor"] = neighbor
                    self._save()
        if not entry.get("construction_authorized"):
            check = preflight(
                self.game,
                self.builder,
                obs,
                entry["plan"]["entities"] + entry["core"]["output_access"] + entry["core"]["expansion_keepouts"],
            )
            if not check.get("ok"):
                return {"status": "blocked", "reason": "chemical_post_defense_preflight_failed", "preflight": check}
            entry["construction_authorized"] = True
            self._save()
        taps = entry.get("taps") or []
        if taps:
            # The coal tap on the bus lane: published with the bus, built first (planned_tap.cutover).
            from . import planned_tap

            blocked = planned_tap.publish(self.path.parent, obs["world_id"], taps)
            if blocked:
                return blocked
            before = [t.get("built") for t in taps]
            cut = planned_tap.cutover(
                self.path.parent, self.builder, obs, taps, clear_obstacles=entry["plan"].get("clear_obstacles", [])
            )
            if [t.get("built") for t in taps] != before:
                self._save()
            if cut is not None:
                return cut
        # Build-ahead can place an affordable inserter while the chemical plant is
        # still being crafted. An energized arm then refills the cleared footprint.
        arm = entry["core"].get("input_arm")
        machine = entry["core"]["machine"]
        if arm and not entry["bindings"].get(_key(machine)):
            unit = entry["bindings"].get(_key(arm))
            if unit:
                if not entry.get("retiring_input_arm"):
                    entry["retiring_input_arm"] = unit
                    self._save()
                return dict(
                    type="mine",
                    name=arm["name"],
                    position=arm["position"],
                    count=1,
                    expected_entity_world_id=obs["world_id"],
                    expected_entity_unit=unit,
                    reason="recover the coal arm until its chemical plant can receive the fuel",
                )
            partial = dict(entry["plan"], entities=[e for e in entry["plan"]["entities"] if e != arm])
            action = self.builder.ensure_plan(obs, partial)
            if action.get("status") == "succeeded":
                return {"status": "waiting", "reason": "chemical_receiver_observation_pending"}
            return action
        result = self.builder.ensure_plan(obs, entry["plan"])
        if result.get("status") != "succeeded":
            return result
        proof = self.proof(obs, parameters)
        if not proof:
            return {
                "status": "waiting",
                "reason": "waiting for exact powered chemical recipe, native typed fluid peers and real solid output",
                "evidence": self.last_proof_failure,
            }
        entry.update(phase="verified", proof=proof)
        self._save()
        return {
            "status": "succeeded",
            "reason": "permanent normally supplied chemical product commissioned",
            "evidence": proof,
        }

    def proof(self, obs, parameters, *, downstream=()):
        validate_chemical(parameters)
        self.last_proof_failure = None
        if not self.state or not _identity(obs, self.state, self.catalog):
            return None
        entry = self.state["products"].get(parameters["product"])
        if not entry:
            return None
        if entry.get("prospective_only"):
            return None
        actual = {(e["name"], *xy(e)): e for e in obs["entities"]}
        for spec in entry["plan"]["entities"]:
            live = actual.get((spec["name"], *xy(spec)))
            unit = entry["bindings"].get(_key(spec))
            if (
                not unit
                or not live
                or live.get("unit_number") != unit
                or (
                    spec["name"] not in ("small-electric-pole", "pipe")
                    and live.get("direction", 0) != spec.get("direction", 0)
                )
            ):
                return None
        if not underground_proof(obs, entry["plan"]):
            return None
        pipe_guard = surface_pipe_proof(self.game, obs, entry["plan"])
        if not pipe_guard.get("ok"):
            self.last_proof_failure = pipe_guard
            return None
        crossing_guard = fluid_crossing_proof(self.game, obs, entry["plan"], owned_bindings=entry["bindings"])
        if not crossing_guard.get("ok"):
            self.last_proof_failure = crossing_guard
            return None
        defense = self.perimeter.coverage_proof(obs, entry["defense_scope_id"])
        if not defense:
            return None
        sources = self._sources(obs, entry["product"])
        if not sources.get("ok") or sources.get("sources") != entry["sources"]:
            return None
        registry = json.loads((self.path.parent / "fluid-sources.json").read_text(encoding="utf-8"))
        for fluid, h in entry["fluid_handoffs"].items():
            row = registry.get("handoffs", {}).get(h["consumer_id"], {}).get(fluid, {})
            neighbor = dict(h["first_neighbor"], unit_number=entry["bindings"].get(_key(h["first_neighbor"])))
            if (
                not _identity(obs, row, self.catalog)
                or row.get("phase") != "bound"
                or row.get("source") != h["source"]
                or row.get("first_neighbor") != neighbor
            ):
                return None
        bindings = dict(entry["bindings"])
        groups = {}
        edges = []
        for fluid, p in entry["fluid_plans"].items():
            bindings[_key(p["source"])] = p["source"]["unit_number"]
            groups[fluid] = [dict(e, unit_number=bindings[_key(e)]) for e in p["nodes"]]
            edges += p["edges"]
        core = entry["core"]
        machine = dict(core["machine"], unit_number=bindings[_key(core["machine"])])
        prior = (entry.get("proof") or {}).get("native") or {}
        commissioned = entry.get("phase") == "verified" and prior.get("machine_unit") == machine["unit_number"]
        arms = [core["output_arm"]] + ([core["input_arm"]] if core["input_arm"] else [])
        args = {
            "downstream": list(downstream) if commissioned else [],
            "commissioned_count": prior.get("products_finished") if commissioned else None,
            "output_run": [
                dict(e, unit_number=bindings[_key(e)])
                for e in core["entities"]
                if e["name"] == "transport-belt"
                and xy(e)[1] == xy(core["output_port"])[1]
                and xy(e) != xy(core["output_port"])
            ],
            "product": entry["product"],
            "groups": groups,
            "edges": edges,
            "bindings": bindings,
            "machine": machine,
            "prototype_box_count": len(self.catalog.entities["chemical-plant"]["fluidbox_prototypes"]),
            "source_units": [
                source["unit_number"] for source in entry["sources"].values() if source["kind"] == "fluid"
            ],
            "physical_boxes": {str(p["fluidbox_index"]): name for name, p in core["fluidbox_bindings"].items()},
            "arms": [dict(e, unit_number=bindings[_key(e)]) for e in arms],
            "output": dict(
                core["output_port"],
                name="transport-belt",
                unit_number=bindings[_key(dict(core["output_port"], name="transport-belt"))],
            ),
        }
        from .gas_link_build import include_peer

        include_peer(self.path.parent, obs, self.catalog, args)
        native = self.game.query(CHEMICAL_PROOF_LUA.replace("PAYLOAD", _payload(args)))
        if not native.get("ok"):
            self.last_proof_failure = native
            return None
        return {
            "tick": native["tick"],
            "product": entry["product"],
            "source": dict(
                core["output_port"],
                name="transport-belt",
                unit_number=native["output_unit"],
                world_id=obs["world_id"],
                defense_scope_id=entry["defense_scope_id"],
            ),
            "native": native,
            "rated": entry["rated"],
            "blue_demand": entry["blue_demand"],
            "defense_coverage": defense,
            "scope": "actual normally fed chemistry and exact native fluid peers; nameplate is not sustained-throughput proof",
        }


CHEMICAL_PROOF_LUA = r"""
local args=helpers.json_to_table(PAYLOAD);local live={};local expected={};local fluid_amounts={};local limit=prototypes.utility_constants.default_pipeline_extent
local function key(q)return q.name..":"..q.position.x..":"..q.position.y end
local function id(q,index)return key(q).."@"..index end
local function exact(q)local e=target(q.position,q.name)
 if not e or e.force~=f or e.surface~=s or e.unit_number~=q.unit_number or e.position.x~=q.position.x or e.position.y~=q.position.y then return nil end;return e end
for fluid,nodes in pairs(args.groups)do local amount=0;for _,q in ipairs(nodes)do local e=exact(q)
 if not e or(q.name=="pipe-to-ground"and e.direction~=q.direction)then return {ok=false,reason="chemical_fluid_unit_or_direction_changed"}end
 for name,count in pairs(e.get_fluid_contents())do if name~=fluid then return {ok=false,reason="chemical_typed_fluid_contaminated"}end;amount=amount+count end
 if not e.has_fluid_segment(1)then return {ok=false,reason="chemical_pipeline_segment_missing"}end
 local extent=e.get_fluid_segment_extent_bounding_box(1)
 if extent.right_bottom.x-extent.left_top.x>limit or extent.right_bottom.y-extent.left_top.y>limit then return {ok=false,reason="chemical_pipeline_extent_exceeded"}end
 live[key(q)]=e
end;fluid_amounts[fluid]=amount end
local machine=exact(args.machine);if not machine or machine.direction~=0 or not machine.is_connected_to_electric_network()or machine.energy<=0 then return {ok=false,reason="chemical_machine_missing_or_unpowered"}end
local recipe=machine.get_recipe();if not recipe or recipe.name~=args.product or machine.products_finished<=0 then return {ok=false,reason="native_chemical_product_required"}end
local runtime_indices={};local physical_to_runtime={};local active_boxes={};local machine_inputs={}
for index=1,args.prototype_box_count do local good,prototype=pcall(function()return machine.get_fluid_box_prototype(index)end)
 if good and prototype then local allowed=nil;local indices={};local prototypes=prototype.index and{prototype}or prototype
  for _,p in pairs(prototypes)do
   if type(p.index)~="number"or p.index<1 or p.index>args.prototype_box_count or p.index%1~=0 or physical_to_runtime[tostring(p.index)]then return {ok=false,reason="chemical_active_fluidbox_prototype_invalid"}end
   physical_to_runtime[tostring(p.index)]=index;indices[#indices+1]=p.index
   local fluid=args.physical_boxes[tostring(p.index)]
   if fluid then if allowed and allowed~=fluid then return {ok=false,reason="chemical_different_fluids_merged_into_storage"}end;allowed=fluid end
  end
  if #indices==0 then return {ok=false,reason="chemical_empty_active_fluidbox_prototype"}end
  local fluid=machine.get_fluid(index)
  if fluid and fluid.amount>0 and fluid.name~=allowed then return {ok=false,reason="chemical_wrong_physical_fluidbox",index=index}end
  if fluid and fluid.amount>0 then machine_inputs[allowed]=(machine_inputs[allowed]or 0)+fluid.amount end
  runtime_indices[#runtime_indices+1]=index;active_boxes[#active_boxes+1]={runtime_index=index,prototype_indices=indices,fluid=allowed}
 end
end
for physical in pairs(args.physical_boxes)do if not physical_to_runtime[physical]then return {ok=false,reason="chemical_required_physical_fluidbox_inactive",prototype_index=physical}end end
for fluid,amount in pairs(fluid_amounts)do
 if amount<=0 then
  if type(args.commissioned_count)~="number" or args.commissioned_count<1 or machine.products_finished<=args.commissioned_count
   or (machine_inputs[fluid]or 0)<=0 then return {ok=false,reason="chemical_actual_input_fluid_required",fluid=fluid} end
 end
end
live[key(args.machine)]=machine
local function actual_index(q,index)if key(q)==key(args.machine)then return physical_to_runtime[tostring(index)]end;return index end
for _,edge in ipairs(args.edges)do local a=live[key(edge.a)];local b=live[key(edge.b)];local ai=actual_index(edge.a,edge.a.fluidbox_index);local bi=actual_index(edge.b,edge.b.fluidbox_index)
 if not a or not b then return {ok=false,reason="chemical_edge_entity_missing"}end
 local forward=false;local reverse=false
 for _,peer in pairs(a.get_fluid_box_neighbours(ai)or{})do if peer.entity==b and peer.index==bi then forward=true end end
 for _,peer in pairs(b.get_fluid_box_neighbours(bi)or{})do if peer.entity==a and peer.index==ai then reverse=true end end
 if not forward or not reverse then return {ok=false,reason="chemical_reciprocal_typed_peer_missing"}end
 expected[id(edge.a,ai)]=expected[id(edge.a,ai)]or{};expected[id(edge.a,ai)][b.unit_number..":"..bi]=true
 expected[id(edge.b,bi)]=expected[id(edge.b,bi)]or{};expected[id(edge.b,bi)][a.unit_number..":"..ai]=true
end
local upstream={};for _,unit in ipairs(args.source_units)do upstream[unit]=true end
for _,nodes in pairs(args.groups)do for _,q in ipairs(nodes)do if not upstream[q.unit_number]then
 local e=live[key(q)];for _,peer in pairs(e.get_fluid_box_neighbours(1)or{})do
  if not(expected[id(q,1)]or{})[peer.entity.unit_number..":"..peer.index]then return {ok=false,reason="chemical_unexpected_foreign_fluid_peer"}end
 end
end end end
for _,index in ipairs(runtime_indices)do for _,peer in pairs(machine.get_fluid_box_neighbours(index)or{})do
 if not(expected[id(args.machine,index)]or{})[peer.entity.unit_number..":"..peer.index]then return {ok=false,reason="chemical_unexpected_machine_fluid_peer"}end
end end
for _,q in ipairs(args.arms)do local e=exact(q)
 if not e or e.direction~=q.direction or not e.is_connected_to_electric_network()or e.energy<=0 then return {ok=false,reason="chemical_native_inserter_unpowered_or_changed"}end
 if q.direction==12 then
  local feed=target({x=math.floor(e.pickup_position.x)+.5,y=math.floor(e.pickup_position.y)+.5},"transport-belt")
  if not feed or feed.direction~=4 or math.abs(e.drop_position.x-machine.position.x)>1.5 or math.abs(e.drop_position.y-machine.position.y)>1.5 then return {ok=false,reason="chemical_native_coal_feed_missing"}end
  for i=1,2 do for _,item in pairs(feed.get_transport_line(i).get_contents())do if item.name~="coal"then return {ok=false,reason="chemical_native_coal_feed_contaminated"}end end end
 else
  local belt=target({x=math.floor(e.drop_position.x)+.5,y=math.floor(e.drop_position.y)+.5},"transport-belt")
  if not belt or belt.direction~=4 or math.abs(e.pickup_position.x-machine.position.x)>1.5 or math.abs(e.pickup_position.y-machine.position.y)>1.5 then return {ok=false,reason="chemical_native_solid_output_feed_missing"}end
 end
end
local outlet=exact(args.output);if not outlet or outlet.direction~=4 then return {ok=false,reason="chemical_fixed_output_changed"}end
local amount=0;for index=1,2 do for _,item in pairs(outlet.get_transport_line(index).get_contents())do
 if item.name~=args.product then return {ok=false,reason="chemical_solid_output_contaminated"}end;amount=amount+item.count
end end
local moving=0
if type(args.commissioned_count)=="number" and args.commissioned_count>0 and machine.products_finished>args.commissioned_count then
 for _,q in ipairs(args.output_run or {})do
  local belt=exact(q)
  if not belt or belt.direction~=4 then return {ok=false,reason="chemical_output_run_changed"}end
  for i=1,2 do for _,item in pairs(belt.get_transport_line(i).get_contents())do
   if item.name~=args.product then return {ok=false,reason="chemical_solid_output_contaminated"}end
   moving=moving+item.count
  end end
 end
 if amount+moving==0 and args.product=="plastic-bar" and #(args.downstream or {})>0 then
  local allowed={}
  for _,unit in ipairs(args.downstream)do allowed[unit]=true end
  local current=outlet
  for step=1,32 do
   local outputs=current.belt_neighbours.outputs
   if #outputs~=1 then break end
   local next_belt=outputs[1]
   if next_belt.name~="transport-belt" or next_belt.force~=f or next_belt.surface~=s or not allowed[next_belt.unit_number] then break end
   local inputs=next_belt.belt_neighbours.inputs
   if #inputs~=1 or inputs[1].unit_number~=current.unit_number then break end
   allowed[next_belt.unit_number]=nil
   for i=1,2 do for _,item in pairs(next_belt.get_transport_line(i).get_contents())do
    if item.name~=args.product then return {ok=false,reason="chemical_solid_output_contaminated"}end
    moving=moving+item.count
   end end
   current=next_belt
  end
 end
end
if amount+moving<=0 then return {ok=false,reason="chemical_actual_solid_output_required"}end
return {ok=true,tick=game.tick,output_unit=outlet.unit_number,count=amount,on_route=moving,machine_unit=machine.unit_number,products_finished=machine.products_finished,reciprocal_edges=#args.edges,fluid_amounts=fluid_amounts,machine_inputs=machine_inputs,active_machine_fluidboxes=active_boxes}
"""
