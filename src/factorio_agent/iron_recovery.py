"""Restore one intactly routed row of a previously producing, damaged paired mine."""

import hashlib

from .core.deterministic_builder import _plan
from .depleted_drill_retirement import effective_mining_plan
from .planning import preflight
from .transport import xy

DRILL = "electric-mining-drill"
BELT = "transport-belt"
POLE = "small-electric-pole"


def candidates(bank, board, obs, catalog):
    plan = bank.get("plan") or {}
    if (
        not bank.get("ready")
        or bank.get("pending_extension")
        or not bank.get("native_drill_bindings")
        or not bank.get("defense_scope_id")
        or bank.get("world_id") != obs.get("world_id")
        or bank.get("catalog_fingerprint") != catalog.fingerprint
        or plan.get("layout_policy") != "pcb-paired-mining-v1"
        or plan.get("resource") != "iron-ore"
        or not any(
            block.get("entities") == plan["entities"] and block.get("ports") == plan["ports"]
            for name, block in board["blocks"].items()
            if name.startswith("iron-ore_mining")
        )
    ):
        return
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    port = next((p for p in plan["ports"] if p["direction"] == "output" and p["item"] == "iron-ore"), None)
    if not port or live.get((BELT, xy(port)), {}).get("direction") != port["facing"]:
        return
    belts = [e for e in plan["entities"] if e["name"] == BELT]
    poles = [e for e in plan["entities"] if e["name"] == POLE]
    bindings = {(xy(q), q["direction"]) for q in bank["native_drill_bindings"]}
    for side, drills in sorted(plan.get("producer_rows", {}).items()):
        if not drills or any(d not in plan["entities"] or (xy(d), d["direction"]) not in bindings for d in drills):
            continue
        local = [
            p
            for p in poles
            if p.get("mining_resource") and any(max(abs(a - b) for a, b in zip(xy(p), xy(d))) <= 2 for d in drills)
        ]
        link = [p for p in poles if not p.get("mining_resource")]
        strip = belts + local + link + drills
        if not any((e["name"], xy(e)) not in live for e in strip):
            continue
        if any(
            live[(e["name"], xy(e))].get("direction") != e["direction"]
            for e in belts + drills
            if (e["name"], xy(e)) in live
        ):
            continue
        yield side, strip


def restore(ex, obs):
    outposts = getattr(ex, "outposts", None)
    state = getattr(outposts, "state", None)
    if (
        not isinstance(state, dict)
        or not obs.get("world_id")
        or obs.get("tick", 0) < getattr(ex, "next_iron_repair", 0)
    ):
        return None
    ex.next_iron_repair = obs["tick"] + 180
    if state.get("world_id") != obs["world_id"] or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    board = ex.production_rows._board(obs)
    if not board:
        return None
    for bank in state.get("banks", []):
        for side, strip in candidates(bank, board, obs, ex.catalog):
            try:
                active = effective_mining_plan(ex.game, obs, bank["plan"], catalog_fingerprint=ex.catalog.fingerprint)
            except (OSError, ValueError, KeyError, TypeError):
                return None
            if any(q not in active["entities"] for q in strip):
                continue
            check = preflight(ex.game, ex.builder, obs, strip)
            spill = (
                check.get("entity") == "item-on-ground" and check.get("reason") == "block_protected_entity_obstruction"
            )
            if (not check.get("ok") and not spill) or check.get("clear_obstacles"):
                continue
            if spill and not preflight(ex.game, ex.builder, obs, [q for q in strip if q["name"] == DRILL]).get("ok"):
                continue
            cells = ex.builder._occupied_by_plan([e for e in strip if e.get("mining_resource")])
            if not cells:
                continue
            area = [
                [min(x for x, y in cells) - 0.5, min(y for x, y in cells) - 0.5],
                [max(x for x, y in cells) + 0.5, max(y for x, y in cells) + 0.5],
            ]
            scope = (
                "mine-repair-" + hashlib.sha256(str([bank["defense_scope_id"], side, area]).encode()).hexdigest()[:20]
            )
            coverage = outposts.perimeter.ensure_coverage(obs, scope, [area])
            if coverage is not None:
                return coverage if coverage.get("type") else None
            if spill:
                point = xy(check)
                for q in strip:
                    if any(
                        max(abs(a - b) for a, b in zip(point, cell)) <= 0.5
                        for cell in ex.builder._occupied_by_plan([q])
                    ):
                        return ex.builder._recover_ground_items(obs, q)
                return None
            action = ex.builder.ensure_plan(obs, _plan(strip, []))
            return action if action.get("type") else None
    return None
