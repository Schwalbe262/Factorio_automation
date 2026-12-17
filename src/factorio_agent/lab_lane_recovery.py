"""Collect stray chemical packs from the commissioned red/green lab feed only."""

import json
from pathlib import Path

ITEM = "chemical-science-pack"
ACTION = "recover_mixed_lab_packs"


def supply(ex, obs):
    """Return carried blue packs to empty commissioned labs during actual blue research."""
    from .industry import SCIENCE_COURIER_BATCH

    held = obs.get("inventory", {}).get(ITEM, 0)
    if not held or not obs.get("research"):
        return None
    state = getattr(getattr(ex.normal_research, "blue", None), "state", {}) or {}
    if (
        state.get("phase") != "verified"
        or state.get("world_id") != obs.get("world_id")
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    tech = ex.catalog.technologies.get(obs["research"], {})
    if not any(i["name"] == ITEM for i in tech.get("ingredients", [])):
        return None
    units = set(state["commissioning_proof"]["lab_units"])
    empty = [
        e
        for e in obs["entities"]
        if e["name"] == "lab" and e.get("unit_number") in units and not e.get("inventory", {}).get(ITEM)
    ]
    if not empty:
        return None
    return dict(
        type="insert",
        name="lab",
        position=empty[0]["position"],
        inventory="lab_input",
        item=ITEM,
        count=min(held, SCIENCE_COURIER_BATCH),
        reason="return carried chemical packs to a commissioned empty lab",
    )


def proposal(ex, obs):
    failure = getattr(getattr(ex, "green", None), "last_proof_failure", None) or {}
    if failure.get("reason") != "lab_lane_mixed" or failure.get("items") != [ITEM]:
        return None
    if getattr(ex.game, "backend", None) != "assisted":
        return None
    return dict(
        type=ACTION,
        world=obs["world_id"],
        actor=obs["actor_unit_number"],
        catalog=ex.catalog.fingerprint,
        tick=obs["tick"],
        reason="collect misplaced chemical packs from the original lab belt",
    )


def execute(game, action):
    if (
        game.backend != "assisted"
        or game.expected_world != action["world"]
        or not action["world"]
        or action["type"] != ACTION
        or type(action["actor"]) is not int
        or type(action["tick"]) is not int
    ):
        raise ValueError("bound assisted lab recovery required")
    states = []
    for name in ("automation", "logistic", "chemical"):
        path = Path(game.cfg.runtime_dir) / f"{name}-science.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        if (
            state.get("world_id") != action["world"]
            or state.get("catalog_fingerprint") != action["catalog"]
            or (states and state.get("phase") != "verified")
        ):
            raise ValueError("commissioned science identity changed")
        states.append(state)
    red, green, blue = states
    belts = [e for e in red["labs"]["entities"] if e["name"] == "transport-belt"]
    if not 1 <= len(belts) <= 128 or not blue["lab_interface"].get("ok") or not green.get("published"):
        raise ValueError("bounded original lab row required")
    data = dict(action, belts=belts, join=green["lab_join"])
    return game.query(
        "local x=helpers.json_to_table(" + json.dumps(json.dumps(data, separators=(",", ":"))) + ");" + BODY
    )


BODY = """
if not d or d.world_id~=x.world or game.tick<x.tick or not a or not a.valid or a.unit_number~=x.actor
 or a.force~=f or a.surface~=s then return failure("lab_recovery_identity_changed") end
local j=target(x.join.position,x.join.name)
if not j or j.unit_number~=x.join.unit_number or j.direction~=x.join.direction then return failure("lab_join_changed") end
local item="chemical-science-pack";local total=0;local lines={}
for _,b in ipairs(x.belts)do
 local e=target(b.position,"transport-belt")
 if not e or e.force~=f or e.direction~=b.direction then return failure("lab_feed_changed")end
 for i=1,2 do
  local line=e.get_transport_line(i)
  for _,v in pairs(line.get_contents())do
   if v.name==item then
    if v.quality~="normal" then return failure("unsupported_lab_pack_quality")end
    total=total+v.count;lines[#lines+1]={line=line,count=v.count}
   elseif v.name~="automation-science-pack" and v.name~="logistic-science-pack" then return failure("unknown_lab_item")end
  end
 end
end
local inv=a.get_main_inventory()
if not inv or total>200 or inv.get_insertable_count{name=item,quality="normal"}<total then return failure("lab_pack_capacity")end
if d.lab_recovery and (d.lab_recovery.pending or d.lab_recovery.tick>=x.tick) then return failure("lab_recovery_reconcile_required")end
local marker={tick=x.tick,pending=true,moved=0};d.lab_recovery=marker
for _,q in ipairs(lines)do
 local n=q.line.remove_item{name=item,quality="normal",count=q.count}
 if n<=0 or inv.insert{name=item,quality="normal",count=n}~=n or n~=q.count then return failure("lab_recovery_transfer_changed")end
 marker.moved=marker.moved+n
end
marker.pending=false
return {ok=true,tick=game.tick,moved=marker.moved}
"""
