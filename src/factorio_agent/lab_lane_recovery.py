"""Collect stray chemical packs from the commissioned red/green lab feed only."""

import json
from pathlib import Path

ITEM = "chemical-science-pack"
ACTION = "recover_mixed_lab_packs"


def recover_wait(ex, obs, result):
    evidence = result.get("evidence") or {}
    if (
        result.get("status") == "waiting"
        and evidence.get("pack") == "logistic-science-pack"
        and (evidence.get("proof_failure") or {}).get("reason")
        in ("labs_without_green_packs", "no_green_on_the_lab_lane")
    ):
        from .parallel_green import grow

        return grow(ex, obs, start=True) or result
    if result.get("status") == "waiting" and str(result.get("reason", "")).endswith(": lab_lane_mixed"):
        if obs["tick"] >= getattr(ex, "next_lab_recovery", 0):
            recovery = proposal(ex, obs)
            if recovery:
                ex.next_lab_recovery = obs["tick"] + 600
                return recovery
    return result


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


def _published_plan(controller, obs, board):
    """Accept only registered live splitter replacements outside the production core."""
    from .advanced_circuits import _key
    from .bus_lane import route_tap_tiles, tapped_belt_stands
    from .transport import xy

    state = controller.state
    name = "chemical_science_production"
    plan = state["plan"]
    published = board["blocks"].get(name)
    if published == plan:
        return plan
    if state.get("phase") != "verified" or not published:
        return None
    taps = route_tap_tiles(controller.path.parent, obs["world_id"], tapped_block=name)
    actual = {(e["name"], *xy(e)): e for e in obs["entities"]}
    (x0, y0), (x1, y1) = state["core"]["reserved_area"]
    retained = []
    for e in plan["entities"]:
        x, y = xy(e)
        if (
            (e["name"], x, y) not in actual
            and type(state["bindings"].get(_key(e))) is int
            and not (x0 <= x < x1 and y0 <= y < y1)
            and tapped_belt_stands(actual, taps, e)
            and e["direction"] == taps[x, y]["direction"]
        ):
            continue
        retained.append(e)
    projected = dict(plan, entities=retained)
    return projected if projected == published else None


def _approach(green, tip):
    """Only the green approach within eight tiles of the repaired blue pickup."""
    from .advanced_circuits import _key
    from .transport import xy

    x, y = xy(tip)
    return {
        _key(e): e
        for e in green["plan"]["entities"]
        if e["name"] in ("transport-belt", "underground-belt") and abs(xy(e)[0] - x) + abs(xy(e)[1] - y) <= 8
    }


def _spill(ex, obs, tip):
    from .advanced_circuits import _key

    green = getattr(getattr(ex, "green", None), "state", {}) or {}
    if (
        green.get("phase") != "verified"
        or not green.get("published")
        or green.get("world_id") != obs["world_id"]
        or green.get("catalog_fingerprint") != ex.catalog.fingerprint
        or getattr(ex.game, "backend", None) != "assisted"
        or not any(e.get("unit_number") == tip["unit"] and e.get("direction") == tip["after"] for e in obs["entities"])
    ):
        return None
    approach = _approach(green, tip)
    units = {
        _key(e): e["unit_number"]
        for e in obs["entities"]
        if (e.get("belt_inventory") or {}).get(ITEM)
        and e.get("unit_number")
        and _key(e) in approach
        and e["direction"] == approach[_key(e)]["direction"]
    }
    if units:
        return dict(
            type=ACTION,
            world=obs["world_id"],
            actor=obs["actor_unit_number"],
            catalog=ex.catalog.fingerprint,
            tick=obs["tick"],
            approach=units,
            reason="recover blue packs trapped behind the green lab join",
        )
    return None


def retrofit(ex, obs):
    controller = getattr(ex, "blue", None)
    state = getattr(controller, "state", {}) or {}
    if (
        state.get("phase") != "verified"
        or not state.get("construction_authorized")
        or not state.get("lab_interface", {}).get("labs")
        or state.get("world_id") != obs.get("world_id")
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or obs["tick"] < getattr(ex, "next_tip_check", 0)
    ):
        return None
    ex.next_tip_check = obs["tick"] + 3600
    if state.get("isolated_tip"):
        return _spill(ex, obs, state["isolated_tip"])
    action = isolate_end(controller, obs)
    return action if action and action.get("type") else None


def isolate_end(controller, obs):
    """Retrofit only the bound final blue pickup that spills onto another belt."""
    from .advanced_circuits import _key
    from .core.deterministic_state import _atomic_json

    state = controller.state
    interface = state["lab_interface"]
    if interface.get("layout_policy") == "owned-eight-lab-vertical-blue-v1":
        return None
    if not interface.get("labs") or getattr(controller.game, "backend", None) != "assisted":
        return None
    north = interface.get("layout_policy") == "owned-eight-lab-north-blue-v1"
    step = -1 if north else 1
    lab = sorted(interface["labs"], key=lambda e: e["position"]["x"])[0 if north else -1]["position"]
    x, y = lab["x"], lab["y"] + 4 * step
    old, new = (12, 8) if north else (4, 0)

    def at(row):
        return row["name"] == "transport-belt" and row["position"] == dict(x=x, y=y)

    specs = [e for doc in (interface, state["plan"]) for e in doc["entities"] if at(e)]
    if len(specs) != 2 or any(e["direction"] != old for e in specs):
        return None
    live = next((e for e in obs["entities"] if at(e)), None)
    if not live or live.get("unit_number") != state["bindings"].get(_key(specs[0])) or live["direction"] != old:
        return None
    if not any(e["name"] == "transport-belt" and e["position"] == dict(x=x + step, y=y) for e in obs["entities"]):
        return None
    if any(
        e["name"] in ("transport-belt", "underground-belt", "splitter") and e["position"] == dict(x=x, y=y - step)
        for e in obs["entities"]
    ):
        return dict(status="blocked", reason="blue_terminal_turn_obstructed")
    path = controller.path.parent / "pcb-board.json"
    board = json.loads(path.read_text(encoding="utf-8"))
    plan = _published_plan(controller, obs, board) if controller._identity(obs, board) else None
    if not plan:
        return dict(status="blocked", reason="blue_registered_plan_changed")
    tip = dict(position=dict(x=x, y=y), unit=live["unit_number"], before=old, after=new)
    for e in specs:
        e["direction"] = new
    state["plan"] = plan
    state["isolated_tip"] = tip
    board["blocks"]["chemical_science_production"] = state["plan"]
    _atomic_json(path, board)
    controller._save()
    return dict(
        type="turn_blue_lab_tip",
        world=obs["world_id"],
        actor=obs["actor_unit_number"],
        tick=obs["tick"],
        catalog=controller.catalog.fingerprint,
        tip=tip,
        reason="isolate the final blue pickup from the green approach",
    )


def turn(game, action):
    from .advanced_circuits import _key

    root = Path(game.cfg.runtime_dir)
    blue = json.loads((root / "chemical-science.json").read_text(encoding="utf-8"))
    board = json.loads((root / "pcb-board.json").read_text(encoding="utf-8"))
    tip = action["tip"]
    key = _key(dict(name="transport-belt", position=tip["position"]))
    if (
        game.backend != "assisted"
        or game.expected_world != action["world"]
        or not action["world"]
        or any(
            d.get("world_id") != action["world"] or d.get("catalog_fingerprint") != action["catalog"]
            for d in (blue, board)
        )
        or board["blocks"].get("chemical_science_production") != blue["plan"]
        or blue.get("phase") not in ("build", "verified")
        or blue.get("isolated_tip") != tip
        or blue["bindings"].get(key) != tip["unit"]
        or (tip["before"], tip["after"]) not in ((12, 8), (4, 0))
        or not all(
            any(_key(e) == key and e["direction"] == tip["after"] for e in doc["entities"])
            for doc in (blue["plan"], blue["lab_interface"])
        )
    ):
        raise ValueError("published blue terminal binding required")
    return game.query("local x=helpers.json_to_table(" + json.dumps(json.dumps(action)) + ");" + TURN_BODY)


TURN_BODY = """
if not d or d.world_id~=x.world or game.tick<x.tick or not a or not a.valid or a.unit_number~=x.actor
 or a.force~=f or a.surface~=s then return failure("blue_turn_actor_changed")end
local p=x.tip.position;local e=target(p,"transport-belt")
if not e or e.unit_number~=x.tip.unit or e.force~=f or e.surface~=s or e.direction~=x.tip.before
 or e.position.x~=p.x or e.position.y~=p.y then return failure("blue_turn_binding_changed")end
local dest={x=p.x,y=p.y+(x.tip.after==8 and 1 or -1)}
if s.count_entities_filtered{position=dest,type={"transport-belt","underground-belt","splitter"}}>0 then return failure("blue_turn_exit_changed")end
if not e.rotate{reverse=true} or e.direction~=x.tip.after then return failure("blue_turn_failed")end
return {ok=true,tick=game.tick,unit=e.unit_number}
"""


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
            or (
                states
                and state.get("phase") != "verified"
                and not (
                    name == "chemical"
                    and state.get("phase") == "build"
                    and state.get("isolated_tip")
                    and state.get("construction_authorized")
                    and len(state.get("bindings", {})) == len(state["plan"]["entities"])
                )
            )
        ):
            raise ValueError("commissioned science identity changed")
        states.append(state)
    red, green, blue = states
    if blue.get("phase") == "build":
        from .advanced_circuits import _key

        if any(type(blue["bindings"].get(_key(e))) is not int for e in blue["plan"]["entities"]):
            raise ValueError("all paid blue assets required before lab cleanup")
    belts = [e for e in red["labs"]["entities"] if e["name"] == "transport-belt"]
    if not 1 <= len(belts) <= 128 or not blue["lab_interface"].get("ok") or not green.get("published"):
        raise ValueError("bounded original lab row required")
    if "approach" in action:
        if blue.get("phase") != "verified" or not blue.get("isolated_tip"):
            raise ValueError("isolated blue terminal required")
        allowed = _approach(green, blue["isolated_tip"])
        units = action["approach"]
        if not 1 <= len(units) <= 32 or any(k not in allowed or type(v) is not int or v <= 0 for k, v in units.items()):
            raise ValueError("bound green approach required")
        belts = [dict(allowed[k], unit_number=v) for k, v in units.items()]
    data = dict(action, belts=belts, join=green["lab_join"], tip=blue.get("isolated_tip"))
    return game.query(
        "local x=helpers.json_to_table(" + json.dumps(json.dumps(data, separators=(",", ":"))) + ");" + BODY
    )


BODY = """
if not d or d.world_id~=x.world or game.tick<x.tick or not a or not a.valid or a.unit_number~=x.actor
 or a.force~=f or a.surface~=s then return failure("lab_recovery_identity_changed") end
local j=target(x.join.position,x.join.name)
if x.tip then
 local e=target(x.tip.position,"transport-belt")
 if not e or e.unit_number~=x.tip.unit or e.direction~=x.tip.after or e.force~=f then return failure("blue_tip_not_isolated")end
end
if not j or j.unit_number~=x.join.unit_number or j.direction~=x.join.direction then return failure("lab_join_changed") end
local item="chemical-science-pack";local total=0;local lines={}
for _,b in ipairs(x.belts)do
 local e=target(b.position,b.name or "transport-belt")
 if not e or e.force~=f or e.direction~=b.direction or (b.unit_number and b.unit_number~=e.unit_number)then return failure("lab_feed_changed")end
 local limit=b.name=="underground-belt" and e.get_max_transport_line_index() or 2
 for i=1,limit do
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
