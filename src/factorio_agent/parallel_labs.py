"""Extend commissioned lab rows across their mixed belt, one paid receiver at a time."""

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .planning import preflight
from .transport import xy, VECTORS

PREFIX = "parallel_lab_"
PACK = "chemical-science-pack"


def layout(source, direction, side):
    # The short input faces the belt. A neighbouring long arm reaches from
    # the lab centre line over that belt to the near edge of another lab.
    x, y = xy(source)
    dx, dy = VECTORS[direction]

    def at(name, distance, offset, facing=0):
        return entity(name, x + distance * dx + offset * dy, y + distance * dy - offset * dx, facing)

    return _plan(
        [
            at("small-electric-pole", 4, 2 * side),
            at("lab", 5, 0),
            at("long-handed-inserter", 2, side, (direction + 8) % 16),
        ],
        [],
        source=source["unit_number"],
        layout_policy=PREFIX,
    )


def prepare(game, builder, obs, board, sources):
    blocked = set()
    areas = []
    for name, block in board["blocks"].items():
        blocked.update(builder._occupied_by_plan(block.get("entities", [])))
        if name != "laboratories" and block.get("reserved_area"):
            areas.append(block["reserved_area"])
    areas.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    original = {_key(e): e for e in board["blocks"]["laboratories"]["entities"]}
    live = {_key(e): e for e in obs["entities"]}
    for source in sources:
        x, y = xy(source)
        for direction, (dx, dy) in VECTORS.items():
            key = _key(entity("inserter", x + 2 * dx, y + 2 * dy))
            if any(index.get(key, {}).get("direction") != direction for index in (original, live)):
                continue
            for side in (1, -1):
                plan = layout(source, direction, side)
                cells = builder._occupied_by_plan(plan["entities"])
                if blocked & cells or any(xy(e) in cells for e in obs["entities"]):
                    continue
                if any(l <= a < r and t <= b < d for (l, t), (r, d) in areas for a, b in cells):
                    continue
                check = preflight(game, builder, obs, plan["entities"])
                if check.get("ok"):
                    return dict(plan, clearance_world_id=obs["world_id"], clear_obstacles=check["clear_obstacles"])
    return None


def grow_red(ex, obs):
    """Use the reserved red line when commissioned labs outrun the original row."""
    from .orbital_research import _labs
    from .science_growth import RED_PACK, built_machines

    state = getattr(getattr(ex, "science", None), "state", None)
    if not isinstance(state, dict) or not state.get("stage") or not obs.get("research"):
        return None
    stage = state["stage"]
    target = min(stage["machine_slots"], stage.get("tap_machines", stage.get("machine_limit")) or 0)
    if (
        stage["machines"] >= target
        or state["world_id"] != obs["world_id"]
        or state["catalog_fingerprint"] != ex.catalog.fingerprint
        or obs["tick"] < getattr(ex, "next_red_growth", 0)
    ):
        return None
    board = ex.production_rows._board(obs) or {}
    blocks = board.get("blocks", {})
    if blocks.get("automation_science") != state["science"] or blocks.get("laboratories") != state["labs"]:
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    slots = [e for e in state["science"]["entities"] if e.get("recipe") == RED_PACK]
    # Finish a partly installed stage even if the extra output has already cleared the shortage.
    if not any(_key(e) in live for e in slots[stage["machines"] : target]):
        tech = ex.catalog.technologies.get(obs["research"]) or {}
        needed = {i["name"] for i in tech.get("ingredients", [])}
        if RED_PACK not in needed or PACK not in needed:
            return None
        for spec in built_machines(state):
            machine = live.get(_key(spec), {})
            if (
                machine.get("recipe") != RED_PACK
                or machine.get("status_name") != "working"
                or not machine.get("electric_network_connected")
                or not all(machine["inventory"].get(i) for i in ("copper-plate", "iron-gear-wheel"))
            ):
                return None
        short = sum(
            lab.get("status_name") == "missing_science_packs"
            and {i for i in needed if not lab["inventory"].get(i)} == {RED_PACK}
            for lab in _labs(ex, obs)
        )
        if short < 2:
            return None
    # Leave turns for normal supply and research, including when construction is blocked.
    ex.next_red_growth = obs["tick"] + 120
    result = ex.science.grow(obs, dict(labs=stage["labs"], machines=target))
    return result if result.get("type") else None


def finish_batch(ex, obs):
    """Don't let a furnace claim a lab's iron between collection and crafting."""
    remaining = getattr(ex, "lab_collection_steps", 0)
    if type(remaining) is not int or remaining <= 0:
        return None
    ex.lab_collection_steps = remaining - 1
    action = grow(ex, obs, continuing=True)
    if not action or action.get("type") not in ("take", "take_many"):
        ex.lab_collection_steps = 0
    return action


def grow(ex, obs, *, continuing=False):
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    units = set(blue.get("commissioning_proof", {}).get("lab_units", []))
    if (
        obs.get("research") != "rocket-silo"
        or len(units) != 8
        or blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or (not continuing and obs["tick"] < getattr(ex, "next_parallel_lab", 0))
    ):
        return None
    ex.next_parallel_lab = obs["tick"] + 360
    board = ex.production_rows._board(obs)
    if not board or "laboratories" not in board["blocks"]:
        return None
    original = {_key(e) for e in board["blocks"]["laboratories"]["entities"] if e["name"] == "lab"}
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    donors = {
        live[k]["unit_number"]: live[k] for k in original if k in live and live[k].get("electric_network_connected")
    }
    if set(donors) != units:
        return None
    path = ex.production_rows.root / "pcb-board.json"
    labs = list(donors.values())
    for name, plan in board["blocks"].items():
        if not name.startswith(PREFIX):
            continue
        source = plan.get("source")
        if (
            source not in donors
            or plan.get("layout_policy") != PREFIX
            or plan.get("clearance_world_id") != obs["world_id"]
        ):
            return None
        donors.pop(source)
        bound = {_key(e): live[_key(e)]["unit_number"] for e in plan["entities"] if _key(e) in live}
        if any(bound.get(k) != v for k, v in plan.get("bindings", {}).items()):
            return None
        if plan.get("bindings") != bound:
            plan["bindings"] = bound
            _atomic_json(path, board)
        if len(bound) != len(plan["entities"]):
            return _build(ex, obs, plan, continuing=continuing)
        pole, lab, arm = (live[_key(e)] for e in plan["entities"])
        if arm["direction"] != plan["entities"][-1]["direction"] or not lab.get("electric_network_connected"):
            return None
        if not plan.get("verified_tick"):
            if lab.get("status_name") != "working" or not arm.get("electric_network_connected"):
                return None
            plan["verified_tick"] = obs["tick"]
            _atomic_json(path, board)
        labs.append(lab)
    # Build ahead by at most two idle labs. Don't spend the last minute of
    # research on new equipment, or starve an already underfed row.
    if (
        continuing
        or not donors
        or obs.get("research_progress", 1) >= 0.97
        or sum(e.get("status_name") == "working" for e in labs) < len(labs) - 2
    ):
        return None
    ready = [
        e for e in donors.values() if e.get("status_name") == "working" and e.get("inventory", {}).get(PACK, 0) >= 2
    ]
    if not ready:
        return None
    plan = ex.site.parallel_lab(ex.builder, obs, board, sorted(ready, key=lambda e: e["unit_number"]))
    if not plan:
        ex.next_parallel_lab = obs["tick"] + 3600
        return None
    board["blocks"][PREFIX + str(plan["source"])] = plan
    _atomic_json(path, board)
    return _build(ex, obs, plan)


def _build(ex, obs, plan, *, continuing=False):
    result = ex.builder.ensure_plan(obs, plan)
    if not continuing and result.get("type") in ("take", "take_many"):
        ex.lab_collection_steps = 3
    return result if result.get("type") else None
