"""Extend a paid low-density structure feed beyond its original stock tail."""

import json

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .parallel_science import MACHINE, commission
from .planning import preflight
from .production_rows import BAR_LUA
from .transport import VECTORS, xy

ITEM = "low-density-structure"
OWNER = "production_row_" + ITEM
BLOCK = "parallel_density"
CHEST = "wooden-chest"
BELT = "transport-belt"


def layout(line, count, *, bridge=False):
    main = line["main"]["entities"]
    machines = [q for q in main if q.get("recipe") == ITEM]
    if len(machines) != 1 or count not in (1, 2, 3):
        return None
    machine = machines[0]
    x, y = xy(machine)
    by_pos = {xy(q): q for q in main}
    for along, (dx, dy) in VECTORS.items():
        for pickup, (px, py) in VECTORS.items():
            if dx * px + dy * py:
                continue

            def place(name, i, j, d=0, **extra):
                return entity(name, x + i * dx + j * px, y + i * dy + j * py, d, **extra)

            feeds = [place(BELT, 2, j, along) for j in (3, 4)]
            if not all(
                by_pos.get(xy(q), {}).get("name") == BELT and by_pos[xy(q)]["direction"] == along for q in feeds
            ):
                continue
            arms = [by_pos.get(xy(place("fast-inserter", i, 2)), {}) for i in (-1, 1)]
            if [q.get("name") for q in arms] != ["fast-inserter", "long-handed-inserter"] or any(
                q.get("direction") != pickup for q in arms
            ):
                continue
            offset = 4 if bridge else 0
            entities = [place("small-electric-pole", 3 + offset, 0)]
            pairs = []
            if bridge:
                for j in (3, 4):
                    entities.append(place(BELT, 3, j, along))
                    entities.append(dict(place("underground-belt", 4, j, along), belt_to_ground_type="input"))
                    entities.append(dict(place("underground-belt", 7, j, along), belt_to_ground_type="output"))
                    pairs.append(dict(input=list(xy(entities[-2])), output=list(xy(entities[-1])), direction=along))
            ports = []
            for slot in range(count):
                centre = 5 + slot * 4 + offset
                for i in range(centre - 2 + int(bridge and slot == 0), centre + 2):
                    entities.extend(place(BELT, i, j, along) for j in (3, 4))
                chest = place(CHEST, centre, -3)
                entities.extend(
                    [
                        place("small-electric-pole", centre + 2, 0),
                        place(MACHINE, centre, 0, recipe=ITEM),
                        chest,
                        place("fast-inserter", centre, -2, pickup),
                        place("fast-inserter", centre - 1, 2, pickup),
                        place("long-handed-inserter", centre + 1, 2, pickup),
                    ]
                )
                ports.append(dict(direction="output", item=ITEM, kind="item", name=CHEST, position=chest["position"]))
            return _plan(
                entities, ports, layout_policy=BLOCK, interfaces=[machine, *feeds], count=count, underground_pairs=pairs
            )
    return None


def _pins(plan, live):
    units = {}
    for q in plan["interfaces"]:
        e = live.get(_key(q))
        if not e or (q["name"] == BELT and e.get("direction") != q["direction"]):
            return None
        if q.get("recipe") and e.get("recipe") != q["recipe"]:
            return None
        units[_key(q)] = e["unit_number"]
    return units


def spare_plastic(ex, obs, blocks):
    """Share the plastic lane only after every extension chest has a full stack."""
    from .electric_engine_supply import _collect_surplus
    from .gas_link_build import _read

    plan = blocks.get(BLOCK) or {}
    if plan.get("layout_policy") != BLOCK or plan.get("clearance_world_id") != obs["world_id"]:
        return None
    state = _read(ex.production_rows.root / "parallel-density.json")
    if (
        not state.get("verified_tick")
        or state["verified_tick"] > obs["tick"]
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    if not plan.get("interface_units") or _pins(plan, live) != plan["interface_units"]:
        return None
    belts = []
    stocked = 0
    plastic = "plastic-bar"
    for spec in plan["entities"]:
        e = live.get(_key(spec))
        if not e or state["bindings"].get(_key(spec)) != e["unit_number"]:
            return None
        if spec.get("recipe") and e.get("recipe") != spec["recipe"]:
            return None
        if spec["name"] == CHEST and e["inventory"].get(ITEM, 0) >= 50:
            stocked += 1
        if spec["name"] == BELT and e.get("direction") == spec["direction"]:
            items = e.get("belt_inventory") or {}
            if items.get(plastic) and set(items) <= {plastic, "steel-plate"}:
                belts.append(e)
    if not stocked or stocked != plan["count"]:
        return None
    return _collect_surplus(
        obs, belts, plastic, 5 * stocked, "share spare plastic from stocked parallel structure cells"
    )


def prepare(game, builder, obs, board, row):
    plans = (layout(row["line"], n, bridge=b) for n in (3, 2, 1) for b in (False, True))
    return fit_extension(game, builder, obs, board, OWNER, plans)


def fit_extension(game, builder, obs, board, owner, plans):
    """Share an existing feed without encroaching on another block or bus reservation."""
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    areas = [b["reserved_area"] for name, b in board["blocks"].items() if name != owner and b.get("reserved_area")]
    areas.extend(q["area"] for q in board.get("shared_main_bus", {}).get("reservations", []) if q.get("area"))
    for plan in plans:
        if not plan:
            continue
        pins = _pins(plan, live)
        if not pins:
            continue
        cells = builder._occupied_by_plan(plan["entities"])
        if any(xy(e) in cells for e in obs["entities"]) or any(
            l <= x < r and t <= y < b for (l, t), (r, b) in areas for x, y in cells
        ):
            continue
        if any(cells & builder._occupied_by_plan(b.get("entities", [])) for b in board["blocks"].values()):
            continue
        check = preflight(game, builder, obs, plan["entities"])
        if check.get("ok"):
            return dict(
                plan, interface_units=pins, clearance_world_id=obs["world_id"], clear_obstacles=check["clear_obstacles"]
            )
    return None


def _cap(ex, obs, chest, slots):
    payload = json.dumps(json.dumps(dict(name=chest["name"], position=chest["position"])))
    report = ex.game.query(BAR_LUA.replace("PAYLOAD", payload))
    if report.get("ok") and report.get("slots") != slots:
        return dict(type="bar", name=chest["name"], position=chest["position"], slots=slots)


def _share_steel(ex, obs, row):
    """Release priority when buffered engines compete with density for the same trunk."""
    from .circuit_split import publish_split

    key = "engine-unit__belt"
    state = ex.production_rows.state(key)
    if (
        not isinstance(state, dict)
        or state.get("phase") != "verified"
        or state.get("key") != key
        or state.get("item") != "engine-unit"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or state.get("refit")
    ):
        return None

    def connection(s):
        taps = [
            t
            for t in s.get("route_taps", ())
            if t.get("kind") == "route_tap" and t.get("item") == "steel-plate" and t.get("built") and t.get("released")
        ]
        return taps[0] if len(taps) == 1 else {}

    tap = connection(state)
    if (
        tap.get("serve") not in ("first", "balanced")
        or not tap.get("tapped_connection")
        or tap["tapped_connection"] != connection(row).get("tapped_connection")
    ):
        return None
    if (
        tap["serve"] == "first"
        and sum((e.get("belt_inventory") or {}).get("engine-unit", 0) for e in obs["entities"]) < 200
    ):
        return None
    return publish_split(ex.production_rows, obs, state, tap, key=key, target="balanced", prior="first")


def supply_steel(ex, obs):
    """Serve the small steel input across a bus that separates the two feeder belts."""
    steel = "steel-plate"
    if (
        getattr(ex.game, "backend", None) != "assisted"
        or obs.get("crafting_queue")
        or not obs.get("technologies", {}).get("rocket-silo")
        or obs["tick"] < getattr(ex, "next_density_supply", 0)
    ):
        return None
    ex.next_density_supply = obs["tick"] + 180
    rows = ex.production_rows
    row = rows.state(ITEM)
    if (
        not row
        or row.get("phase") not in ("build", "verified")
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or row.get("item") != ITEM
    ):
        return None
    assisted = row.get("plan", {}).get("assisted_inputs")
    belt = (
        not assisted
        and row["phase"] == "verified"
        and dict(item=steel, block="steel_production", kind="route_tap") in row.get("sources", [])
    )
    if not belt and assisted != {steel: {"kind": "crafter_input"}}:
        return None
    board = rows._board(obs)
    if not board or board["blocks"].get(OWNER) != row["plan"]:
        return None
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    chest = row["line"]["tail"]["chest"]
    if (chest["name"], xy(chest)) not in live:
        return None
    specs = list(row["line"]["entities"])
    extension = board["blocks"].get(BLOCK, {})
    if extension.get("layout_policy") == BLOCK and extension.get("clearance_world_id") == obs["world_id"]:
        specs.extend(extension["entities"])
    for q in specs:
        if q.get("recipe") != ITEM:
            continue
        machine = live.get((q["name"], xy(q)), {})
        inv = machine.get("inventory", {})
        if (
            machine.get("recipe") != ITEM
            or not machine.get("electric_network_connected")
            or machine.get("status_name") != "item_ingredient_shortage"
            or inv.get(steel, 0) >= 2
            or inv.get("plastic-bar", 0) < 5
            or inv.get("copper-plate", 0) < 20
        ):
            continue
        if belt:
            # Keep the steel on its installed route. The furnace bank needs
            # iron when the other two ingredients are already at the machine.
            from .silo_steel_supply import supply

            return _share_steel(ex, obs, row) or supply(ex, obs, feed_only=True)
        held = obs["inventory"].get(steel, 0)
        if held < 20:
            action = ex.bootstrap._take_output(dict(obs, feeding_foundation=True), steel, 50)
            if action and action.get("type") == "take_many" and action["count"] == 50:
                return action
            return None
        return dict(
            type="insert",
            name=q["name"],
            position=q["position"],
            inventory="crafter_input",
            item=steel,
            count=20,
            reason="supply steel across the bus to the structure row",
        )
    return None


def _first_launch_stocked(catalog, row, live):
    """Start a parallel cell only with one launch in stock and a buffered original craft."""
    if row["plan"].get("assisted_inputs"):
        return False
    chest = row["line"]["tail"]["chest"]
    stock = live.get(_key(chest), {}).get("inventory", {}).get(ITEM, 0)
    parts = catalog.entities["rocket-silo"]["rocket_parts_required"]
    per_part = sum(q["amount"] for q in catalog.recipes["rocket-part"]["ingredients"] if q["name"] == ITEM)
    if not parts or not per_part or stock < parts * per_part:
        return False
    machines = [live.get(_key(q), {}) for q in row["line"]["main"]["entities"] if q.get("recipe") == ITEM]
    return bool(machines) and all(
        e.get("recipe") == ITEM
        and e.get("electric_network_connected")
        and e.get("products_finished", 0) > 0
        and all(e["inventory"].get(q["name"], 0) >= q["amount"] for q in catalog.recipes[ITEM]["ingredients"])
        for e in machines
    )


def _accelerate(ex, obs, row, plan, live):
    """Spend one module on a supplied parallel cell below one launch in stock."""
    from .oil_speed import MODULE, buy_module

    if not obs.get("enabled_recipes", {}).get(MODULE) or not obs.get("launch", {}).get("rockets_launched"):
        return None
    if any(e.get("status_name") == "low_power" for e in obs["entities"]):
        return None
    catalog = ex.catalog
    parts = catalog.entities["rocket-silo"]["rocket_parts_required"]
    per_part = sum(i["amount"] for i in catalog.recipes["rocket-part"]["ingredients"] if i["name"] == ITEM)
    outputs = [row["line"]["tail"]["chest"], *(q for q in plan["entities"] if q["name"] == CHEST)]
    if any(_key(q) not in live for q in outputs):
        return None
    stock = obs["inventory"].get(ITEM, 0) + sum(live[_key(q)].get("inventory", {}).get(ITEM, 0) for q in outputs)
    if stock >= parts * per_part:
        return None
    for spec in plan["entities"]:
        if spec["name"] != MACHINE:
            continue
        machine = live[_key(spec)]
        if (
            machine.get("status_name") != "working"
            or machine.get("free_speed_slots", 0) < 1
            or any(
                machine.get("inventory", {}).get(i["name"], 0) < i["amount"]
                for i in catalog.recipes[ITEM]["ingredients"]
            )
        ):
            continue
        if not obs["inventory"].get(MODULE):
            blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
            if (
                blue.get("phase") == "verified"
                and blue.get("world_id") == obs["world_id"]
                and blue.get("catalog_fingerprint") == catalog.fingerprint
            ):
                return buy_module(ex, obs, blue)
            return None
        return dict(
            type="insert",
            name=MACHINE,
            position=machine["position"],
            unit_number=machine["unit_number"],
            world_id=obs["world_id"],
            expected_recipe=ITEM,
            item=MODULE,
            count=1,
            inventory="crafter_modules",
            reason="accelerate supplied parallel low-density structures below one launch reserve",
        )
    return None


def grow(ex, obs):
    if not obs.get("enabled_recipes", {}).get(MACHINE) or obs["tick"] < getattr(ex, "next_density", 0):
        return None
    ex.next_density = obs["tick"] + 120
    rows = ex.production_rows
    row = rows.state(ITEM) or {}
    if (
        row.get("phase") != "verified"
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or row.get("refit")
    ):
        return None
    board = rows._board(obs)
    if not board or board["blocks"].get(OWNER) != row["plan"]:
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    plan = board["blocks"].get(BLOCK)
    if (
        not plan
        and not obs.get("launch", {}).get("rockets_launched")
        and not _first_launch_stocked(ex.catalog, row, live)
    ):
        return None
    original = rows._construction_plan(obs, row["plan"])
    actual = {(e["name"], xy(e)) for e in live.values()}
    if any((q["name"], xy(q)) not in actual for q in original["entities"]):
        result = ex.builder.ensure_plan(obs, original)
        if result.get("status") != "succeeded":
            return result if result.get("type") else None
    if action := rows._bar(obs, row):
        return action if action.get("type") else None
    if not plan:
        plan = ex.site.parallel_density(ex.builder, obs, board, row)
        if not plan:
            ex.next_density = obs["tick"] + 3600
            return None
        board["blocks"][BLOCK] = plan
        _atomic_json(rows.root / "pcb-board.json", board)
    if (
        plan.get("layout_policy") != BLOCK
        or plan.get("clearance_world_id") != obs["world_id"]
        or not plan.get("interface_units")
        or plan["interface_units"] != _pins(plan, live)
    ):
        return None
    path = rows.root / "parallel-density.json"
    state = (
        json.loads(path.read_text(encoding="utf8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    if "underground_pairs" not in plan:
        # Already published during commissioning. Require the exact original bridge geometry.
        expected = layout(row["line"], plan["count"], bridge=True)
        if not expected or expected["entities"] != plan["entities"]:
            return None
        plan = dict(plan, underground_pairs=expected["underground_pairs"])
    if any(live.get(k, {}).get("unit_number") != v for k, v in state["bindings"].items()):
        return None
    for q in plan["entities"]:
        if q["name"] == CHEST and _key(q) in live:
            if action := _cap(ex, obs, q, 1):
                return action

    def verified():
        action = _accelerate(ex, obs, row, plan, live)
        ex.next_density = obs["tick"] + (120 if action else 3600)
        return action

    return commission(ex, obs, plan, path, state, ITEM, plan["count"], "next_density", on_verified=verified)
