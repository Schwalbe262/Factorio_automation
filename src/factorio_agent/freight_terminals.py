"""Build both station aprons and their bridges from a generating steam network."""

from . import freight_track as track
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .core.placement import rail_bounds
from .power_grid import plan_connection, supplied_networks
from .site.freight import terminal_clearance

CAPABILITY = "freight_terminals"
POLE = "small-electric-pole"
ARMS = {"fast-inserter", "inserter"}
EQUIPMENT = ARMS | {POLE, "iron-chest", "transport-belt"}


def ready(obs):
    recipes = obs.get("enabled_recipes") or {}
    return all((recipes.get(k) if isinstance(recipes, dict) else k in recipes) for k in EQUIPMENT)


def _equipment(pair, end):
    return [q for q in pair[end]["entities"] if q["name"] in EQUIPMENT]


def _prepare(ex, obs, board, pair, end, route):
    rows = _equipment(pair, end)
    goal = next(q for q in rows if q["name"] == POLE)
    # Keep both aprons free, including the other station's future belt mouths.
    # Published blocks already protect their footprints. Their live poles must
    # remain eligible as sources for the second connection.
    reserved = [
        q
        for side in ("unload", "load")
        if "freight_" + side not in board["blocks"]
        for q in _equipment(pair, side)
        if q != goal
    ]
    keep_out = [[[x - 0.5, y - 0.5], [x + 0.5, y + 0.5]] for x, y in terminal_clearance(pair)]
    for q in board["blocks"][track.CAPABILITY]["entities"]:
        x0, y0, x1, y1 = rail_bounds(q)
        keep_out.append([[x0, y0], [x1, y1]])
    bridge = plan_connection(ex.game, ex.builder, obs, goal["position"], reserved, keep_out=keep_out)
    if not bridge.get("ok"):
        return bridge
    # Install the power feed and buffers before the arms start moving items.
    ordered = sorted(rows, key=lambda q: q["name"] in ARMS)
    plan = _plan(
        bridge["entities"] + ordered,
        pair[end]["ports"],
        owner="freight_" + end,
        route=route,
        source_unit_number=bridge["source_unit_number"],
    )
    conflict = track._conflict(ex, obs, board, plan)
    if conflict:
        return dict(ok=False, reason=conflict)
    return plan


def _matches(plan, pair, end, route):
    if plan.get("route") != route or plan.get("ports") != pair[end]["ports"]:
        return False
    expected = {track._key(q): q for q in _equipment(pair, end)}
    rows = plan["entities"]
    return all(q in rows for q in expected.values()) and all(
        q["name"] == POLE or expected.get(track._key(q)) == q for q in rows
    )


def _inspect(plan, live, nets):
    missing = []
    unpowered = []
    for row in plan["entities"]:
        e = live.get(track._key(row))
        if not e:
            missing.append(row)
            continue
        if not e.get("unit_number") or (
            row["name"] in ARMS | {"transport-belt"} and e.get("direction") != row["direction"]
        ):
            return "freight_terminal_geometry_changed", []
        if row["name"] == POLE and e.get("electric_network_id") not in nets:
            unpowered.append(row)
        if row["name"] in ARMS and (not e.get("electric_network_connected") or e.get("energy", 0) <= 0):
            unpowered.append(row)
    if missing:
        return None, missing
    return ("freight_terminal_needs_power" if unpowered else None), []


def _run(ex, obs, params, *, verify):
    ctx = track._context(ex, obs, params)
    if not track.track_evidence(ctx, obs):
        return dict(status="blocked", reason="freight_terminal_track_changed")
    path, board, line = ctx
    pair = ex.site.plan(obs["world_id"]).freight_stations()
    live = {track._key(e): e for e in obs["entities"] if e["name"] in EQUIPMENT}
    nets = supplied_networks(obs) - {None}
    for end in ("unload", "load"):
        name = "freight_" + end
        plan = board["blocks"].get(name)
        if plan is None:
            if verify or not ready(obs):
                return dict(status="blocked", reason="freight_terminal_not_prepared")
            plan = _prepare(ex, obs, board, pair, end, params["route"])
            if not plan.get("ok"):
                return dict(status="blocked", reason=plan.get("reason", "freight_terminal_power_route_failed"))
        if not _matches(plan, pair, end, params["route"]):
            return dict(status="blocked", reason="freight_terminal_plan_changed")
        reason, missing = _inspect(plan, live, nets)
        if reason:
            return dict(status="waiting" if reason == "freight_terminal_needs_power" else "blocked", reason=reason)
        if verify and missing:
            return dict(status="blocked", reason="freight_terminal_incomplete")
        if missing:
            check = track._survey(ex, obs, missing)
            if not check.get("ok"):
                return check
        if name not in board["blocks"]:
            board["blocks"][name] = plan
            _atomic_json(path, board)
        if missing:
            return ex.builder.ensure_plan(
                obs, _plan(missing, [], clear_obstacles=check["clear_obstacles"], clearance_world_id=obs["world_id"])
            )
    stops = {
        track._key(e)
        for e in obs["entities"]
        if e["name"] == "train-stop" and e.get("electric_network_connected") and e.get("energy", 0) > 0
    }
    if any(track._key(q) not in stops for q in line["entities"] if q["name"] == "train-stop"):
        return dict(status="waiting", reason="freight_stop_needs_power")
    return dict(
        status="succeeded",
        reason="freight_terminal_equipment_powered",
        evidence=dict(
            tick=obs["tick"],
            route=params["route"],
            resource=pair["resource"],
            powered_arms=sum(q["name"] in ARMS for end in ("load", "unload") for q in _equipment(pair, end)),
        ),
    )


def step(ex, obs, params):
    return _run(ex, obs, params, verify=False)


def proof(ex, obs, result, params):
    return _run(ex, obs, params, verify=True).get("evidence")
