"""Repair a commissioned science bank without adopting unrelated replacements."""

from math import dist

from .advanced_circuits import _key
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .planning import preflight
from .transport import xy


def _witness(game, unit, name):
    return game.query(
        'for _,g in pairs(s.find_entities_filtered{force=f,type="entity-ghost"}) do '
        f'if g.unit_number=={int(unit)} and g.ghost_name=="{name}" and g.quality.name=="normal" '
        "then return success{tick=game.tick,matched=true} end end return success{tick=game.tick,matched=false}"
    ).get("matched")


def power_gap(game, builder, obs, machines):
    """Recover a lost pole that can reconnect both halves of a commissioned bank."""
    nets = {True: set(), False: set()}
    for e in machines:
        if e.get("electric_network_id"):
            nets[bool(e.get("electric_network_connected"))].add(e["electric_network_id"])
    return bridge_networks(game, builder, obs, nets[True], nets[False])


def bridge_networks(game, builder, obs, supplied, dark):
    """Use a paid replacement when a destroyed pole spans both live networks."""
    if not supplied or not dark or supplied & dark:
        return None
    pole = "small-electric-pole"
    poles = [
        (xy(e), e.get("electric_network_id")) for e in obs["entities"] if e["name"] == pole and e.get("unit_number")
    ]
    targets = [p for p, n in poles if n in dark]
    sources = [p for p, n in poles if n in supplied]
    for ghost in obs["entities"]:
        if ghost["name"] != "entity-ghost" or not ghost.get("unit_number"):
            continue
        position = xy(ghost)
        if not all(any(dist(p, position) <= 7.5 for p in group) for group in (targets, sources)):
            continue
        unit = ghost["unit_number"]
        if not _witness(game, unit, pole):
            continue
        spec = dict(name=pole, position=ghost["position"], direction=ghost.get("direction", 0))
        check = preflight(game, builder, obs, [spec], ignored_units=[unit])
        if not check.get("ok") or check.get("clear_obstacles"):
            continue
        action = builder.ensure_plan(obs, _plan([spec], []))
        if action.get("type") in ("take", "take_many", "craft"):
            return action
        if action.get("type") == "build" and _key(action) == _key(spec):
            return dict(
                action, grid_ghost=unit, world_id=obs["world_id"], reason="reconnect isolated grid at a lost pole"
            )
    return None


def restore(ex, obs, path, state, changed, live):
    blocked = dict(status="blocked", reason="production_science_unit_changed")
    if not state.get("verified_tick") or state["verified_tick"] > obs["tick"]:
        return blocked
    pole, machine = "small-electric-pole", "assembling-machine-2"
    allowed = {_key(e) for e in state["plan"]["entities"] if e["name"] == machine}
    ghosts = {}
    for g in obs["entities"]:
        if g["name"] == "entity-ghost" and g.get("unit_number"):
            for name in (pole, machine):
                spec = dict(name=name, position=g["position"], direction=g.get("direction", 0))
                ghosts[_key(spec)] = (spec, g["unit_number"])
    for key in changed:
        if key not in allowed and not (key.startswith(pole + ":") and key in state["plan"]["interface_units"]):
            return blocked
        if key not in live and key not in ghosts:
            return blocked
    for key, old in changed.items():
        if key not in live:
            continue
        current = live[key]["unit_number"]
        proof = ex.game.query(
            f"local u=(d.science_replacements or {{}})[tostring({int(old)})];return success{{tick=game.tick,unit=u}}"
        )
        if not proof.get("ok") or proof.get("unit") != current or proof.get("tick", 0) < state["verified_tick"]:
            return blocked
        target = state["bindings"] if key in allowed else state.setdefault("replaced_poles", {})
        target[key] = current
        _atomic_json(path, state)
        return dict(status="waiting", reason="production_science_refresh")

    key = min(changed, key=lambda k: k in allowed)
    spec, unit = ghosts[key]
    if not _witness(ex.game, unit, spec["name"]):
        return blocked
    check = preflight(ex.game, ex.builder, obs, [spec], ignored_units=[unit])
    if not check.get("ok") or check.get("clear_obstacles"):
        return blocked
    action = ex.builder.ensure_plan(obs, _plan([spec], []))
    if action.get("type") in ("take", "take_many", "craft"):
        return action
    if action.get("type") == "build" and _key(action) == key and action.get("direction", 0) == spec["direction"]:
        return dict(
            action,
            science_ghost=unit,
            previous_unit=changed[key],
            world_id=obs["world_id"],
            reason="rebuild lost science equipment",
        )
    return dict(status="waiting", reason="science_rebuild_materials")
