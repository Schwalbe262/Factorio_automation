"""Reconnect a perpendicular mine input after a concrete tap replaced its receiver."""

from copy import deepcopy
import json
from pathlib import Path
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .planning import preflight
from .transport import xy, VECTORS

BELT = "transport-belt"
IRON = "iron-ore"


def prepare(game, builder, obs, board, bank, tap):
    link = bank.get("consumer_connection") or {}
    if link.get("kind") != "same-item perpendicular side-load" or link.get("item") != IRON:
        return None
    target = link["target"]
    if (
        tap.get("remove") != [target["position"]]
        or tap.get("remove_units") != [target.get("unit_number")]
        or not target.get("unit_number")
    ):
        return None
    tip = bank["plan"]["entities"][-1]
    facing = target["direction"]
    side = tip["direction"]
    if (
        tip["name"] != BELT
        or tip["position"] != link["entry_port"]["position"]
        or (side - facing) % 16 not in (4, 12)
        or tap["splitter"]["direction"] != facing
    ):
        return None
    x, y = xy(tip)
    dx, dy = VECTORS[facing]
    sx, sy = VECTORS[side]
    if (x + sx, y + sy) != xy(target):
        return None
    extension = entity(BELT, x + dx, y + dy, side)
    receiver = entity(BELT, x + dx + sx, y + dy + sy, facing)
    blocks = board["blocks"]
    names = [
        k for k, p in blocks.items() if k.startswith("iron-ore_mining") and p["entities"] == bank["plan"]["entities"]
    ]
    if len(names) != 1 or receiver not in blocks.get("smelting_district", {}).get("entities", []):
        return None
    for k, p in blocks.items():
        if xy(extension) in builder._occupied_by_plan(p.get("entities", [])):
            return None
        if not k.startswith("iron-ore_mining") and p.get("reserved_area"):
            (l, t), (r, b) = p["reserved_area"]
            if l <= x + dx < r and t <= y + dy < b:
                return None
    for reservation in board.get("shared_main_bus", {}).get("reservations", []):
        if reservation.get("area"):
            (l, t), (r, b) = reservation["area"]
            if l <= x + dx < r and t <= y + dy < b:
                return None
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    spec = tap["splitter"]
    units = []
    for e in (tip, spec, receiver):
        found = live.get((e["name"], xy(e)))
        if not found or found.get("direction") != e["direction"]:
            return None
        units.append(dict(name=e["name"], position=e["position"], direction=e["direction"], unit=found["unit_number"]))
    stock = live[BELT, (x, y)].get("belt_inventory") or {}
    if not stock.get(IRON) or set(stock) != {IRON} or (BELT, xy(extension)) in live:
        return None
    check = preflight(game, builder, obs, [extension])
    if not check.get("ok") or check["clear_obstacles"]:
        return None
    return dict(block=names[0], tip=units[0], splitter=units[1], receiver=units[2], extension=extension)


def step(ex, obs):
    if (
        obs.get("research") != "rocket-silo"
        or getattr(getattr(ex, "game", None), "backend", None) != "assisted"
        or obs["tick"] < getattr(ex, "next_ore_bypass", 0)
    ):
        return None
    ex.next_ore_bypass = obs["tick"] + 600
    rows = ex.production_rows
    mines = ex.outposts
    concrete = rows.state("concrete") or {}
    if concrete.get("phase") != "verified" or any(
        s.get("world_id") != obs["world_id"] or s.get("catalog_fingerprint") != ex.catalog.fingerprint
        for s in (mines.state, concrete)
    ):
        return None
    taps = [
        t
        for t in concrete.get("route_taps", [])
        if t.get("trunk") and t["item"] == IRON and t.get("built") and t.get("released")
    ]
    if not taps:
        return None
    board = rows._board(obs)
    if not board:
        return None
    for bank in mines.state["banks"]:
        if not bank.get("ready") or bank["plan"]["resource"] != IRON:
            continue
        patch = bank.get("ore_bypass")
        if not patch:
            for tap in taps:
                patch = ex.site.ore_bypass(ex.builder, obs, board, bank, tap)
                if patch:
                    break
            if not patch:
                continue
            bank["ore_bypass"] = patch
            _atomic_json(mines.path, mines.state)
        if not any(t["splitter"]["position"] == patch["splitter"]["position"] for t in taps):
            return None
        return _finish(ex, obs, board, bank, patch)
    return None


def _finish(ex, obs, board, bank, patch):
    live = {e["unit_number"]: e for e in obs["entities"] if e.get("unit_number")}
    tip, split, receiver = (patch[k] for k in ("tip", "splitter", "receiver"))
    for spec in (tip, split, receiver):
        e = live.get(spec["unit"])
        if (
            not e
            or e["name"] != spec["name"]
            or xy(e) != xy(spec)
            or (spec != tip and e["direction"] != spec["direction"])
        ):
            return None
    extension = patch["extension"]
    after = receiver["direction"]
    plan = bank["plan"]
    published = board["blocks"].get(patch["block"])
    if not published:
        return None
    if plan["entities"][-1] != extension:
        if (
            published["entities"] != plan["entities"]
            or xy(plan["entities"][-1]) != xy(tip)
            or live[tip["unit"]]["direction"] != tip["direction"]
        ):
            return None
        plan["entities"][-1]["direction"] = after
        plan["entities"].append(extension)
        plan["required_items"][BELT] += 1
        link = bank["consumer_connection"]
        link["entry_port"]["position"] = extension["position"]
        link["target"] = dict(entity(BELT, *xy(receiver), after), unit_number=receiver["unit"])
        _atomic_json(ex.outposts.path, ex.outposts.state)
    if published["entities"] != plan["entities"]:
        old = deepcopy(plan["entities"][:-1])
        old[-1]["direction"] = tip["direction"]
        if published["entities"] != old:
            return None
        published["entities"] = deepcopy(plan["entities"])
        published["required_items"] = deepcopy(plan["required_items"])
        _atomic_json(ex.production_rows.root / "pcb-board.json", board)
    if live[tip["unit"]]["direction"] != tip["direction"]:
        return None
    belt = next((e for e in live.values() if e["name"] == BELT and xy(e) == xy(extension)), None)
    if not belt:
        result = ex.builder.ensure_plan(obs, _plan([extension], []))
        return result if result.get("type") else None
    if belt["direction"] != extension["direction"] or set(belt.get("belt_inventory") or {}) - {IRON}:
        return None
    return dict(
        type="turn_mine_input",
        world=obs["world_id"],
        actor=obs["actor_unit_number"],
        tick=obs["tick"],
        catalog=ex.catalog.fingerprint,
        patch=patch,
        belt=belt["unit_number"],
        reason="feed ore beyond the concrete splitter",
    )


def turn(game, action):
    root = Path(game.cfg.runtime_dir)
    board, mines = (
        json.loads((root / file).read_text(encoding="utf-8")) for file in ("pcb-board.json", "mining-outposts.json")
    )
    patch = action["patch"]
    plan = board["blocks"].get(patch["block"], {})
    if (
        game.backend != "assisted"
        or not action["world"]
        or game.expected_world != action["world"]
        or any(
            s.get("world_id") != action["world"] or s.get("catalog_fingerprint") != action["catalog"]
            for s in (board, mines)
        )
        or plan.get("resource") != IRON
        or plan["entities"][-1] != patch["extension"]
        or plan["entities"][-2] != entity(BELT, *xy(patch["tip"]), patch["receiver"]["direction"])
        or not any(b.get("ore_bypass") == patch and b["plan"]["entities"] == plan["entities"] for b in mines["banks"])
    ):
        raise ValueError("published mine bypass required")
    return game.query("local x=helpers.json_to_table(" + json.dumps(json.dumps(action)) + ");" + TURN)


TURN = """
if not d or d.world_id~=x.world or game.tick<x.tick or not a or not a.valid or a.unit_number~=x.actor
 or a.force~=f or a.surface~=s then return failure("mine_actor_changed")end
local p=x.patch
local function match(q,u)
 local e=target(q.position,q.name)
 if e and e.valid and e.unit_number==u and e.force==f and e.surface==s and e.direction==q.direction
 and e.position.x==q.position.x and e.position.y==q.position.y then return e end
end
local tip=match(p.tip,p.tip.unit)
local belt=match(p.extension,x.belt)
if not tip or not belt or not match(p.receiver,p.receiver.unit) or not match(p.splitter,p.splitter.unit)
 then return failure("mine_route_changed")end
for _,e in ipairs({tip,belt}) do
 for i=1,2 do for _,v in pairs(e.get_transport_line(i).get_contents()) do
  if v.name~="iron-ore" then return failure("mine_contents_changed")end
 end end
end
local after=p.receiver.direction
if not tip.rotate{reverse=(after+4)%16==tip.direction} or tip.direction~=after then return failure("mine_turn_failed")end
return success{unit=tip.unit_number,tick=game.tick}
"""
