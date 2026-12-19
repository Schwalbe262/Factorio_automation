"""Repair a commissioned science bank without adopting unrelated replacements."""

from .advanced_circuits import _key
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .planning import preflight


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
    witness = ex.game.query(
        'for _,g in pairs(s.find_entities_filtered{force=f,type="entity-ghost"}) do '
        f'if g.unit_number=={int(unit)} and g.ghost_name=="{spec["name"]}" and g.quality.name=="normal" '
        "then return success{tick=game.tick,matched=true} end end return success{tick=game.tick,matched=false}"
    )
    if not witness.get("matched"):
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
