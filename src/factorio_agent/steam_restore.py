"""Rebuild paid steam extensions from surviving engine pairs and matching loss ghosts."""

import json
from pathlib import Path

from .core.deterministic_builder import _plan
from .planning import preflight
from .transport import xy

ORDER = ("transport-belt", "pipe", "boiler", "burner-inserter", "small-electric-pole")


def candidates(steam, obs, fingerprint, blocks, ghosts):
    engines = {e.get("unit_number") for e in obs["entities"] if e["name"] == "steam-engine"}
    published = [
        block.get("entities")
        for name, block in blocks.items()
        if name == "steam_expansion"
        or (name.startswith("steam_expansion_") and name.removeprefix("steam_expansion_").isdigit())
    ]
    for state in steam._stage_states():
        samples = state.get("samples") or []
        specs = state.get("plan", {}).get("entities")
        if (
            not state.get("ok")
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != fingerprint
            or not specs
            or specs not in published
            or len(samples) < 2
            or not samples[-1].get("ok")
            or samples[-1]["tick"] > obs["tick"]
            or samples[-1]["tick"] - samples[0]["tick"] < 1800
        ):
            continue
        pair = {e["unit_number"] for e in samples[-1]["engines"]}
        if len(pair) != 2 or not pair <= engines:
            continue
        for spec in specs:
            ghost = ghosts.get(xy(spec))
            if ghost and spec["name"] in ORDER and ghost.get("direction") == spec.get("direction", 0):
                yield spec, ghost["unit_number"]


def restore(ex, obs):
    steam = getattr(ex, "steam_expansion", None)
    if (
        not isinstance(getattr(steam, "path", None), Path)
        or obs.get("tick", 0) < getattr(ex, "steam_loss_check", 0)
        or ex.game.backend != "assisted"
    ):
        return None
    ex.steam_loss_check = obs["tick"] + 300
    ghosts = {xy(e): e for e in obs["entities"] if e["name"] == "entity-ghost" and e.get("unit_number")}
    if not ghosts:
        return None
    try:
        board = json.loads((steam.path.parent / "pcb-board.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    rows = candidates(steam, obs, ex.catalog.fingerprint, board["blocks"], ghosts)
    for spec, unit in sorted(rows, key=lambda row: ORDER.index(row[0]["name"])):
        probe = json.dumps(json.dumps(dict(position=spec["position"], name=spec["name"], unit=unit)))
        witness = ex.game.query(
            "local x=helpers.json_to_table("
            + probe
            + """)
for _,g in pairs(s.find_entities_filtered{position=x.position,type="entity-ghost",force=f}) do
 if g.unit_number==x.unit and g.ghost_name==x.name and g.quality.name=="normal" then
  return success{tick=game.tick,matched=true}
 end
end
return success{tick=game.tick,matched=false}
"""
        )
        if not witness.get("matched"):
            continue
        check = preflight(ex.game, ex.builder, obs, [spec], ignored_units=[unit])
        spill = (
            spec["name"] == "transport-belt"
            and check.get("reason") == "block_protected_entity_obstruction"
            and check.get("entity") == "item-on-ground"
        )
        if (not check.get("ok") and not spill) or check.get("clear_obstacles"):
            continue
        action = ex.builder.ensure_plan(obs, _plan([spec], []))
        ex.steam_loss_check = obs["tick"] + 60
        if action.get("type") == "build" and action["name"] == spec["name"] and xy(action) == xy(spec):
            return dict(action, steam_ghost=unit, world_id=obs["world_id"], reason="restore paid steam extension")
        if action.get("type") in ("craft", "take", "take_many"):
            return action
        if action.get("reason") == "waiting for drill-fed iron-plate production":
            take = ex.bootstrap._take_output(dict(obs, connecting_remote_iron=True), "iron-plate", 50)
            if take and take.get("type") == "take_many" and take["count"] == 50:
                return take
        return None
