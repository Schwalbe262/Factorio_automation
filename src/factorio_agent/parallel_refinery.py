"""Fill the next reserved basic refinery bay without changing either live header."""

from . import petroleum as pet
from .gas_link_build import _read
from .planning import preflight
from .transport import xy

BLOCK = "basic_petroleum"


def extension(state, catalog):
    old = state["core"]
    count = len(old["machines"])
    if count not in (1, 2):
        return None
    x, y = xy(old["machines"][0])
    core = pet.refinery_core(catalog, x, y, count + 1)
    if any(core[k] != old[k] for k in ("reserved_area", "ports")) or any(
        e not in core["entities"] for e in old["entities"]
    ):
        return None
    extra = [e for e in core["entities"] if e not in old["entities"]]
    return core, extra


def prepare(controller, obs):
    state = controller.state
    result = extension(state, controller.catalog)
    if not result:
        return None
    core, extra = result
    if not controller.proof(obs):
        return None
    if any(pet._key(e) in state["bindings"] for e in extra):
        return None
    check = preflight(controller.game, controller.builder, obs, extra)
    if not check.get("ok") or not controller.builder.can_place(extra).get("ok"):
        return None
    old = state["plan"]
    plan = pet._plan(
        old["entities"] + extra,
        old["ports"],
        reserved_area=old["reserved_area"],
        layout_policy=old["layout_policy"],
        clearance_world_id=obs["world_id"],
        clear_obstacles=old.get("clear_obstacles", []),
    )
    route = state["route"]
    nodes = state["fluid_nodes"] + [e for e in extra if e["name"] == "pipe"]
    edges = pet._fluid_edges(nodes, route["underground_pairs"], core, state["source"], route.get("pumps", []))
    return dict(core=core, plan=plan, extra=extra, fluid_edges=edges, fluid_nodes=nodes, bindings={})


def demand(obs, state):
    if not any(
        e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage"
        for e in obs["entities"]
    ):
        return False
    live = {e["unit_number"]: e for e in obs["entities"] if e.get("unit_number")}
    machines = state["core"]["machines"]
    if not 1 <= len(machines) < 3:
        return False
    for spec in machines:
        e = live.get(state["bindings"].get(pet._key(spec)), {})
        if (
            e.get("recipe") != "basic-oil-processing"
            or e.get("status_name") != "working"
            or (e.get("fluids") or {}).get("crude-oil", 0) < 200
        ):
            return False
    return True


def grow(ex, obs):
    if (
        not obs.get("research")
        or not getattr(getattr(ex, "site", None), "refinery_extension", None)
        or obs.get("tick", 0) < getattr(ex, "next_refinery", 0)
    ):
        return None
    ctrl = getattr(ex, "petroleum", None)
    state = getattr(ctrl, "state", None) or {}
    if state.get("phase") != "verified" or not pet._identity(obs, state, ex.catalog):
        return None
    ex.next_refinery = obs["tick"] + 180
    pending = state.get("extension")
    if not pending and not demand(obs, state):
        return None
    path = ctrl.path.parent / "pcb-board.json"
    board = _read(path)
    if not pet._identity(obs, board, ex.catalog):
        return None
    current = board["blocks"].get(BLOCK)

    def published(plan):
        return dict(plan, defense_scope_id=state["defense_scope_id"])

    if not pending:
        if current != published(state["plan"]):
            return None
        pending = ex.site.refinery_extension(ctrl, obs)
        if not pending:
            ex.next_refinery = obs["tick"] + 1800
            return None
        state["extension"] = pending
        ctrl._save()
    target = published(pending["plan"])
    if current != target:
        if current != published(state["plan"]):
            return None
        board["blocks"][BLOCK] = target
        pet._atomic_json(path, board)
    live = {pet._key(e): e for e in obs["entities"] if e.get("unit_number")}
    if any(live.get(k, {}).get("unit_number") != u for k, u in state["bindings"].items()):
        return None
    bound = pending["bindings"]
    for spec in pending["extra"]:
        key = pet._key(spec)
        e = live.get(key, {})
        if key in bound and e.get("unit_number") != bound[key]:
            return None
        if e and key not in bound:
            bound[key] = e["unit_number"]
            ctrl._save()
    if len(bound) == len(pending["extra"]):
        previous = ctrl.state
        ctrl.state = dict(
            state,
            **{k: pending[k] for k in ("core", "plan", "fluid_nodes", "fluid_edges")},
            bindings={**state["bindings"], **bound},
        )
        try:
            proof = ctrl.proof(obs)
        finally:
            updated = ctrl.state
            ctrl.state = previous
        if proof:
            updated.pop("extension")
            updated["proof"] = proof
            ctrl.state = updated
            ctrl._save()
            return None
    action = ex.builder.ensure_plan(obs, pet._plan(pending["extra"], []))
    return action if action.get("type") else None
