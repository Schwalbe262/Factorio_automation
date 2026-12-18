"""Retire the transient death listener before a vanilla multiplayer map transfer."""

import json

from .core.deterministic_state import _atomic_json


CHECK = """
local function fail(reason)return {ok=false,reason=reason}end
if not d or d.world_id~=x.world_id then return fail("sweep_cleanup_world_changed")end
if game.tick<x.tick then return fail(x.uncommitted_group and "sweep_cleanup_wait_for_deadline" or "sweep_cleanup_world_changed")end
local event=defines.events.on_entity_died
local handler=script.get_event_handler(event)
if not handler then return {ok=true,absent=true}end
if handler~=_G.__factorio_nest_death_handler then return fail("sweep_cleanup_foreign_handler")end
local op=d.nest_assaults and d.nest_assaults[x.operation_id]
if not op or op.world_id~=x.world_id or op.target_set_hash~=x.target_set_hash or not next(op.targets)then
 return fail("sweep_cleanup_identity_changed")end
for id,other in pairs(d.nest_assaults)do
 if id~=x.operation_id and other.deadline_tick>=game.tick then return fail("sweep_cleanup_other_operation")end
end
if x.uncommitted_group then
 if game.tick<=op.deadline_tick or op.deadline_tick~=x.tick or op.started_tick+10800~=x.tick
  or op.wave_group_id or op.wave_launch_count or next(op.posts) or next(op.deaths) or next(op.lost_posts)
  or (d.defense_deployment_groups and d.defense_deployment_groups[x.uncommitted_group]) then
  return fail("sweep_cleanup_uncommitted_expiry_unproven")end
else
for id,q in pairs(op.targets)do local death=op.deaths[id]
 if not death or not death.own_gun_projectile or death.unit_number~=q.unit_number or death.tick>x.tick then
  return fail("sweep_cleanup_missing_death")end
end
end
"""


def _intent(root):
    path = root / "nest-sweep.json"
    if not path.exists():
        return None
    state = json.loads(path.read_text(encoding="utf-8"))
    # The deadline handler changes deploy to stopped even if the group
    # never launched. CHECK still requires an expired, unpaid operation.
    if state.get("phase") in ("deploy", "stopped"):
        group = (state.get("wave") or {}).get("group_id")
        start, deadline = state.get("started_tick"), state.get("deadline_tick")
        if isinstance(group, str) and group and type(start) is int and deadline == start + 10800:
            return dict(
                type="retire_sweep_listener",
                world_id=state["world_id"],
                operation_id=state["id"],
                target_set_hash=state["target_set_hash"],
                tick=deadline,
                uncommitted_group=group,
            )
    if state.get("phase") != "verified":
        return None
    proof = state["verification"]
    if proof["target_set_hash"] != state["target_set_hash"] or proof["targets_cleared"] != len(state["targets"]):
        raise ValueError("sweep cleanup verification mismatch")
    return dict(
        type="retire_sweep_listener",
        world_id=state["world_id"],
        operation_id=state["id"],
        target_set_hash=state["target_set_hash"],
        tick=proof["tick"],
    )


def _body(action):
    return "local x=helpers.json_to_table(" + json.dumps(json.dumps(action)) + ");" + CHECK


def execute(game, root, action):
    if action != _intent(root) or action["world_id"] != game.expected_world:
        raise ValueError("only the bound sweep with matching cleanup intent can retire its own handler")
    return game.query(
        _body(action)
        + """script.on_event(event,nil);_G.__factorio_nest_death_handler=nil
return {ok=script.get_event_handler(event)==nil,absent=script.get_event_handler(event)==nil}"""
    )


def before_connect(root, game):
    """Called with writer.lock. An interrupted cleanup can only be observed, never replayed."""
    action = _intent(root)
    if not action:
        return
    path = root / "sweep-listener-cleanup.json"
    record = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    pending = record.get("pending_action")
    if pending and pending != action:
        raise ValueError("another sweep cleanup remains unresolved")
    status = game.query(_body(action) + "return {ok=true,absent=false}")
    if not status.get("ok"):
        raise ValueError(status.get("reason", "sweep cleanup inspection failed"))
    if not status.get("absent"):
        if pending:
            raise ValueError("sweep cleanup outcome unknown")
        _atomic_json(path, dict(pending_action=action))
        status = game.act(action)
        pending = action
    if not status.get("ok") or not status.get("absent"):
        raise ValueError("sweep cleanup not confirmed")
    if pending:
        _atomic_json(path, dict(completed_action=action, receipt=status))
