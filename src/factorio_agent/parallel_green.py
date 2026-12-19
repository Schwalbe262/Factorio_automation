"""Extend a single green cell upstream on its own pack belt."""

import json

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .parallel_science import MACHINE, commission
from .planning import preflight
from .transport import VECTORS, xy

PACK = "logistic-science-pack"
OWNER = "logistic_science"
NAME = "logistic_science_parallel"


def layout(machine, arm, belt, count=2):
    d = arm["direction"]
    flow = belt["direction"]
    if flow % 8 == d % 8:
        return []
    dx, dy = VECTORS[d]
    fx, fy = VECTORS[flow]
    x, y = xy(machine)

    def point(i, j):
        return x - i * fx - j * dx, y - i * fy - j * dy

    if xy(arm) != point(0, 2) or xy(belt) != point(0, 3):
        return []
    rows = [entity("transport-belt", *point(i, 3), flow) for i in range(1, 4 * count + 1)]
    for i in range(4, 4 * count + 1, 4):
        rows.extend(
            [
                entity(MACHINE, *point(i, 0), recipe=PACK),
                entity("inserter", *point(i, 2), d),
                entity("small-electric-pole", *point(i + 1, 2)),
            ]
        )
    return rows


def prepare(game, builder, obs, board):
    block = board["blocks"][OWNER]
    (left, top), (right, bottom) = block["reserved_area"]
    specs = block["entities"]
    machines = [e for e in specs if e.get("recipe") == PACK]
    if len(machines) != 1:
        return None
    belts = {xy(e): e for e in specs if e["name"] == "transport-belt"}
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    for arm in specs:
        if arm["name"] != "inserter":
            continue
        dx, dy = VECTORS[arm["direction"]]
        x, y = xy(arm)
        belt = belts.get((x - dx, y - dy))
        if not belt or not (rows := layout(machines[0], arm, belt)):
            continue
        interfaces = [machines[0], arm, belt]
        if any(_key(m) not in live or live[_key(m)].get("direction", 0) != m.get("direction", 0) for m in interfaces):
            continue
        prior = board["blocks"].get(NAME)
        if prior:
            # Only extend the exact two-machine row. Keep all commissioned
            # identities and audit just the additional slot and its belt.
            if prior.get("layout_policy") != NAME or prior.get("entities") != rows:
                continue
            old = {_key(m) for m in rows}
            rows = [m for m in layout(machines[0], arm, belt, 3) if _key(m) not in old]
        cells = builder._occupied_by_plan(rows)
        if any(not (left <= x < right and top <= y < bottom) for x, y in cells):
            continue
        if any(cells.intersection(builder._occupied_by_plan(b.get("entities", []))) for b in board["blocks"].values()):
            continue
        areas = [b["reserved_area"] for k, b in board["blocks"].items() if k != OWNER and b.get("reserved_area")]
        areas.extend(b["area"] for b in board.get("shared_main_bus", {}).get("reservations", []) if b.get("area"))
        if any(l <= x < r and t <= y < b for (l, t), (r, b) in areas for x, y in cells):
            continue
        if any(xy(m) in cells for m in obs["entities"]):
            continue
        # No unplanned side-loading into the pack extension.
        if any(
            m["name"] == "transport-belt"
            and (xy(m)[0] + VECTORS[m["direction"]][0], xy(m)[1] + VECTORS[m["direction"]][1]) in cells
            for m in obs["entities"]
        ):
            continue
        check = preflight(game, builder, obs, rows)
        if check.get("ok"):
            return _plan(
                (prior["entities"] if prior else []) + rows,
                [],
                layout_policy=NAME,
                clearance_world_id=obs["world_id"],
                clear_obstacles=check["clear_obstacles"],
                interfaces={_key(m): live[_key(m)]["unit_number"] for m in interfaces},
            )
    return None


def feed(ex, obs, machines):
    for m in sorted(machines, key=lambda v: v.get("products_finished", 0)):
        if m.get("status_name") == "full_output":
            continue
        for item in ("inserter", "transport-belt"):
            if m["inventory"].get(item, 0) >= 3:
                continue
            held = obs["inventory"].get(item, 0)
            if held >= 10:
                return dict(
                    type="insert",
                    name=MACHINE,
                    position=m["position"],
                    inventory="crafter_input",
                    item=item,
                    count=min(held, 25),
                    reason="supply extra green science assemblers",
                )
            action = ex.bootstrap._take_output(obs, item, 30)
            if (
                action
                and action.get("type") == "take_many"
                and action["count"] >= 10
                and all(s["kind"] == "chest" for s in action["sources"])
            ):
                return action
    return None


def _refill_row(ex, obs, green, specs, *, minimum=2):
    """Share chest stock between stalled parallel assemblers before adding more."""
    from .production_science import _transfer

    labs = set(green.get("commissioned_lab_units", ()))
    present = {e["unit_number"]: e for e in obs["entities"] if e.get("name") == "lab" and e.get("unit_number") in labs}
    if not labs or labs != present.keys() or all(e["inventory"].get(PACK) for e in present.values()):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    idle = []
    for spec in specs:
        m = live.get(_key(spec))
        if (
            not m
            or m.get("recipe") != PACK
            or not m.get("electric_network_connected")
            or not m.get("products_finished")
        ):
            return None
        if m.get("status_name") == "item_ingredient_shortage":
            idle.append(m)
    for item, other in (("transport-belt", "inserter"), ("inserter", "transport-belt")):
        targets = [m for m in idle if m["inventory"].get(other) and not m["inventory"].get(item)]
        if len(targets) < minimum:
            continue
        held = obs["inventory"].get(item, 0)
        if held < 10:
            action = ex.bootstrap._take_output(obs, item, 30)
            if (
                action
                and action.get("type") == "take_many"
                and action.get("count", 0) >= 10
                and action.get("sources")
                and all(s["kind"] == "chest" for s in action["sources"])
            ):
                return action
            continue
        targets.sort(key=lambda m: m["products_finished"])
        if minimum == 1:
            # The extension uses assembler 2. Its guarded single transfer is
            # separate from the original multi-machine assembler 1 round.
            return dict(
                _transfer(obs, targets[0], item, 10, "crafter_input"),
                reason="refill a verified green science extension",
            )
        targets = targets[: min(held // 5, 32)]
        count = min(10, held // len(targets))
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=[_transfer(obs, m, item, count, "crafter_input") for m in targets],
            reason="balance missing inputs across green science assemblers",
        )
    return None


def refill_existing(ex, obs):
    """Serve an installed row even when research never reaches the lab wait handler."""
    from .science_engine_supply import uses_pack

    tick = obs.get("tick", 0)
    if tick < getattr(ex, "next_green_delivery", 0) or not uses_pack(ex, obs, PACK):
        return None
    ex.next_green_delivery = tick + 180
    action = grow(ex, obs, refill_only=True)
    if action and action["type"] in ("science_round", "insert"):
        ex.next_green_delivery = tick + 900
    elif action and not getattr(ex, "green_pickup_pending", False):
        ex.green_pickup_pending = True
        ex.next_green_delivery = tick
        return action
    ex.green_pickup_pending = False
    return action


def grow(ex, obs, *, start=False, refill_only=False):
    green = getattr(getattr(ex, "green", None), "state", None) or {}
    if (
        green.get("phase") != "verified"
        or green.get("world_id") != obs.get("world_id")
        or green.get("catalog_fingerprint") != ex.catalog.fingerprint
        or getattr(ex.game, "backend", None) != "assisted"
        or not obs.get("enabled_recipes", {}).get(MACHINE)
        or obs["tick"] < getattr(ex, "next_green_cell", 0)
    ):
        return None
    root = ex.production_rows.root
    path = root / "parallel-green.json"
    if not (start or refill_only) and not path.exists():
        return None
    if not refill_only:
        ex.next_green_cell = obs["tick"] + 90
    board = ex.production_rows._board(obs)
    if not board or board["blocks"].get(OWNER) != green.get("plan"):
        return None
    if start or refill_only:
        specs = [
            v for v in green["plan"]["entities"] if v.get("recipe") == PACK and v["name"] == "assembling-machine-1"
        ]
        if len(specs) >= 2:
            return _refill_row(ex, obs, green, specs)
        if refill_only and not path.exists():
            return None
    plan = board["blocks"].get(NAME)
    if not plan:
        if not start or path.exists():
            return None
        plan = ex.site.parallel_green(ex.builder, obs, board)
        if not plan:
            ex.next_green_cell = obs["tick"] + 3600
            return None
        board["blocks"][NAME] = plan
        _atomic_json(root / "pcb-board.json", board)
    live = {_key(m): m for m in obs["entities"] if m.get("unit_number")}
    if plan.get("layout_policy") != NAME or any(
        live.get(k, {}).get("unit_number") != v for k, v in plan["interfaces"].items()
    ):
        return None
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, bindings={})
    )
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    if refill_only:
        if not 0 < state.get("verified_tick", 0) <= obs["tick"] or any(
            not state["bindings"].get(_key(q)) or state["bindings"][_key(q)] != live.get(_key(q), {}).get("unit_number")
            for q in plan["entities"]
        ):
            return None
        extra = [q for q in plan["entities"] if q["name"] == MACHINE and q.get("recipe") == PACK]
        if len(extra) != plan["required_items"][MACHINE]:
            return None
        return _refill_row(ex, obs, green, extra, minimum=1)
    if not path.exists():
        _atomic_json(path, state)
    count = plan["required_items"][MACHINE]
    result = commission(ex, obs, plan, path, state, PACK, count, "next_green_cell", on_verified=lambda: None)
    if result:
        return result
    if any(
        not state["bindings"].get(_key(q)) or state["bindings"][_key(q)] != live.get(_key(q), {}).get("unit_number")
        for q in plan["entities"]
    ):
        return None
    machines = [live[_key(q)] for q in plan["entities"] if q["name"] == MACHINE]
    if len(machines) == count and all(
        m.get("recipe") == PACK and m.get("electric_network_connected") for m in machines
    ):
        if (
            start
            and count == 2
            and state.get("verified_tick")
            and obs["tick"] >= max(state["verified_tick"] + 7200, getattr(ex, "next_green_extension", 0))
            and all(m.get("products_finished", 0) > 0 and m.get("status_name") == "working" for m in machines)
        ):
            ex.next_green_extension = obs["tick"] + 3600
            extended = ex.site.parallel_green(ex.builder, obs, board)
            if extended:
                state.pop("verified_tick", None)
                _atomic_json(path, state)
                board["blocks"][NAME] = extended
                _atomic_json(root / "pcb-board.json", board)
        return feed(ex, obs, machines)
