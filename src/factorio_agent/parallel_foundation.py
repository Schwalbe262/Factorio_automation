"""Share a commissioned foundation cell's cable assembler and capped output chest."""

import json

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .parallel_science import MACHINE, commission
from .planning import preflight
from .transport import VECTORS, xy

ITEM = "space-platform-foundation"
OWNER = "production_row_" + ITEM
NAME = "parallel_foundation"


def steel_targets(row, extra, live, missing):
    """Count unfunded foundations and rank idle assemblers before active ones."""
    candidates = []
    staging = []
    for spec in row["line"]["entities"] + ([extra] if extra else []):
        if spec.get("recipe") != ITEM:
            continue
        machine = live.get((spec["name"], xy(spec)), {})
        inv = machine.get("inventory", {})
        if machine.get("recipe") != ITEM or not machine.get("electric_network_connected"):
            continue
        status = machine.get("status_name")
        if status not in ("item_ingredient_shortage", "working"):
            continue
        # Count both the craft in progress and buffered complete recipes.
        # Restart idle machines before staging steel for the next cycle.
        working = status == "working"
        plates, cable = inv.get("steel-plate", 0), inv.get("copper-cable", 0)
        missing -= int(working) + min(plates, cable) // 20
        if plates < 20 and cable >= 20:
            candidates.append((working, plates, machine))
        elif extra and plates < 20 and cable > 0 and machine.get("products_finished", 0) > 0:
            # Both assemblers may be waiting for their share of the same cable
            # output. Use that time to stage steel, after fully supplied cells.
            staging.append((working, plates, machine))
    return missing, candidates or (staging if missing >= 2 else [])


def steel_delivery(candidates, spare, missing):
    """Use a short remainder only when it finishes an idle, cable-fed recipe."""
    if spare >= 20:
        working, _, machine = min(candidates, key=lambda candidate: candidate[:2])
        return working, machine, min(spare, 50, missing * 20)
    ready = [
        (plates, machine)
        for working, plates, machine in candidates
        if not working and plates + spare >= 20 and machine["inventory"].get("copper-cable", 0) >= 20
    ]
    if not ready:
        return None
    plates, machine = max(ready, key=lambda pair: pair[0])
    return False, machine, 20 - plates


def layout(line):
    main = [m for m in line["entities"] if m.get("recipe") == ITEM]
    cables = [m for m in line["entities"] if m.get("recipe") == "copper-cable"]
    chest = line["tail"]["chest"]
    if len(main) != 1 or len(cables) != 1:
        return None
    x, y = xy(main[0])
    for outward, (dx, dy) in VECTORS.items():
        if xy(chest) != (x + 3 * dx, y + 3 * dy):
            continue
        for facing, (fx, fy) in VECTORS.items():
            if dx * fx + dy * fy or xy(cables[0]) != (x + 4 * fx, y + 4 * fy):
                continue

            def place(name, i, j, d=0, **kw):
                return entity(name, x + i * dx + j * fx, y + i * dy + j * fy, d, **kw)

            return _plan(
                [
                    place("small-electric-pole", 2, 3),
                    place(MACHINE, 4, 4, recipe=ITEM),
                    place("fast-inserter", 2, 4, (outward + 8) % 16),
                    place("long-handed-inserter", 3, 2, facing),
                ],
                [],
                interfaces=[main[0], cables[0], chest],
                layout_policy=NAME,
            )
    return None


def prepare(game, builder, obs, board, row):
    plan = layout(row["line"])
    if not plan:
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    for q in plan["interfaces"]:
        v = live.get(_key(q))
        if not v or (q.get("recipe") and (q["recipe"] != v.get("recipe") or not v.get("products_finished"))):
            return None
    cells = builder._occupied_by_plan(plan["entities"])
    for name, block in board["blocks"].items():
        if cells & builder._occupied_by_plan(block.get("entities", [])):
            return None
        if name != OWNER and block.get("reserved_area"):
            (l, t), (r, b) = block["reserved_area"]
            if any(l <= x < r and t <= y < b for x, y in cells):
                return None
    for reservation in board.get("shared_main_bus", {}).get("reservations", []):
        if reservation.get("area"):
            (l, t), (r, b) = reservation["area"]
            if any(l <= x < r and t <= y < b for x, y in cells):
                return None
    if any(xy(v) in cells for v in obs["entities"]):
        return None
    check = preflight(game, builder, obs, plan["entities"])
    if check.get("ok"):
        return dict(
            plan,
            interface_units={_key(q): live[_key(q)]["unit_number"] for q in plan["interfaces"]},
            clearance_world_id=obs["world_id"],
            clear_obstacles=check["clear_obstacles"],
        )
    return None


def _original_interfaces(ex, obs, row, live):
    """Require an operating original cell when no extension has recorded its interfaces."""
    if (
        row.get("key") != ITEM
        or row.get("item") != ITEM
        or not row.get("bar_set")
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or row["plan"].get("clearance_world_id") != obs["world_id"]
    ):
        return {}
    line = row["line"]
    specs = [q for q in line["entities"] if q.get("recipe") in (ITEM, "copper-cable")]
    if {q["recipe"] for q in specs} != {ITEM, "copper-cable"}:
        return {}
    units = {}
    for q in [*specs, line["tail"]["chest"]]:
        machine = live.get(_key(q))
        if not machine or q not in row["plan"]["entities"]:
            return {}
        if q.get("recipe") and (machine.get("recipe") != q["recipe"] or not machine.get("products_finished")):
            return {}
        units[_key(q)] = machine["unit_number"]
    return units


def cable_supply(ex, obs, row, missing):
    """Keep the shared wire machine running when copper backs up before the tap."""
    copper = "copper-plate"
    if missing <= 0 or row.get("phase") != "verified" or ex.game.backend != "assisted":
        return None
    blocks = (ex.production_rows._board(obs) or {}).get("blocks", {})
    plan = blocks.get(NAME) or {}
    if (NAME in blocks and plan.get("layout_policy") != NAME) or blocks.get(OWNER) != row.get("plan"):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    bindings = plan["interface_units"] if plan else _original_interfaces(ex, obs, row, live)
    if any(live.get(k, {}).get("unit_number") != unit for k, unit in bindings.items()):
        return None
    for spec in row["line"]["entities"]:
        if spec.get("recipe") != "copper-cable" or _key(spec) not in bindings:
            continue
        cable = live[_key(spec)]
        if (
            cable.get("recipe") != spec["recipe"]
            or not cable.get("electric_network_connected")
            or cable.get("status_name") != "item_ingredient_shortage"
            or cable["inventory"].get(copper)
        ):
            continue
        held = obs["inventory"].get(copper, 0)
        target = min(50, missing * 10)
        if held < 10:
            action = ex.bootstrap._take_output(obs, copper, target)
            if action and action.get("type") == "take_many" and action["count"] >= 10:
                return action
            return None
        return dict(
            type="insert",
            name=cable["name"],
            position=cable["position"],
            unit_number=cable["unit_number"],
            world_id=obs["world_id"],
            expected_recipe=spec["recipe"],
            inventory="crafter_input",
            item=copper,
            count=min(held, target),
            reason="feed shared foundation cable assembler",
        )
    return None


def steel_batch(ex, obs, *, refuel=False):
    from .science_steel import foundation_surplus

    if action := foundation_surplus(ex, obs, refuel=refuel):
        return action
    haul = ex.bootstrap._take_output(dict(obs, feeding_foundation=True), "steel-plate", 50)
    return haul if haul and haul.get("type") == "take_many" and haul.get("count") == 50 else None


def _extension_supply(ex, obs, row):
    """A belt-fed original can share its cable machine if a second steel batch is available."""
    steel = "steel-plate"
    if steel in row.get("plan", {}).get("assisted_inputs", {}):
        return True
    if dict(item=steel, block="steel_production", kind="route_tap") not in row.get("sources", []):
        return False
    main = next((q for q in row["line"]["entities"] if q.get("recipe") == ITEM), None)
    if not main or not any(
        e.get("unit_number")
        and e.get("recipe") == ITEM
        and _key(e) == _key(main)
        and e.get("electric_network_connected")
        and e.get("products_finished", 0) > 0
        and e.get("inventory", {}).get(steel, 0) >= 20
        for e in obs["entities"]
    ):
        return False
    haul = steel_batch(ex, obs)
    return bool(haul and haul.get("type") == "take_many" and haul.get("item") == steel and haul.get("count") == 50)


def extend(ex, obs, row, missing):
    """Return a construction action or a bound additional steel consumer."""
    # Restore the original first, even when there is too little demand for another cell.
    for machine in obs["entities"]:
        if (
            machine.get("recipe") == ITEM
            and machine.get("unit_number")
            and machine.get("status_name") == "no_power"
            and machine.get("electric_network_id")
            and any(q.get("recipe") == ITEM and _key(q) == _key(machine) for q in row["line"]["entities"])
            and row.get("plan")
            and (ex.production_rows._board(obs) or {}).get("blocks", {}).get(OWNER) == row["plan"]
        ):
            bridge = ex.site.reconnect_machine(ex.builder, obs, machine)
            if bridge:
                return bridge, None
    if (
        row.get("phase") != "verified"
        or not obs.get("enabled_recipes", {}).get(MACHINE)
        or getattr(ex.game, "backend", None) != "assisted"
    ):
        return None, None
    root = ex.production_rows.root
    board = ex.production_rows._board(obs)
    if not board or board["blocks"].get(OWNER) != row["plan"]:
        return None, None
    path = root / "parallel-foundation.json"
    plan = board["blocks"].get(NAME)
    if not plan:
        if path.exists() or missing < 12 or obs["tick"] < getattr(ex, "next_extra_foundation", 0):
            return None, None
        if not _extension_supply(ex, obs, row):
            return None, None
        plan = ex.site.parallel_foundation(ex.builder, obs, board, row)
        if not plan:
            ex.next_extra_foundation = obs["tick"] + 3600
            return None, None
        board["blocks"][NAME] = plan
        _atomic_json(root / "pcb-board.json", board)
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    if plan.get("layout_policy") != NAME or any(
        live.get(k, {}).get("unit_number") != u for k, u in plan["interface_units"].items()
    ):
        return None, None
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None, None
    action = commission(ex, obs, plan, path, state, ITEM, 1, "next_extra_foundation", on_verified=lambda: None)
    if action:
        return action, None
    for q in plan["entities"]:
        v = live.get(_key(q))
        if (
            not v
            or state["bindings"].get(_key(q)) != v["unit_number"]
            or v.get("direction", 0) != q.get("direction", 0)
        ):
            return None, None
    return None, next(q for q in plan["entities"] if q.get("recipe") == ITEM)
