"""Paid military science batches for the first two black-pack damage upgrades."""

from . import production_science as bank
from .orbital_research import _labs
from .research_queue import queue_action
from .industry import SCIENCE_COURIER_BATCH

OWNER = "military_science"
PACK = "military-science-pack"
WALL = "stone-wall"
AMMO = "piercing-rounds-magazine"
BANK = ("grenade", "grenade", WALL, PACK, PACK)
EXPANSION = (WALL, PACK, PACK, PACK, PACK)
THIRD = "physical-projectile-damage-3"
TECH = "physical-projectile-damage-4"
SURVEY = """
local a=f.technologies["physical-projectile-damage-3"]
local b=f.technologies["physical-projectile-damage-4"]
if not a or not b or not a.enabled or not b.enabled then return failure("damage_locked")end
return success{tick=game.tick,third=a.researched,done=b.researched,
 consumed=f.get_item_production_statistics(s).get_output_count("military-science-pack")}
"""


FLIGHT_SURVEY = """
local pending={}
for _,name in ipairs({"physical-projectile-damage-5","weapon-shooting-speed-3","weapon-shooting-speed-4"})do
 local tech=f.technologies[name]
 if not tech or not tech.enabled then return failure("freighter_weapon_locked")end
 if not tech.researched then pending[#pending+1]=name end
end
return success{tick=game.tick,done=#pending==0,remaining=pending,
 consumed=f.get_item_production_statistics(s).get_output_count("military-science-pack")}
"""


def flight_proof(ex, obs, result=None, parameters=None):
    return bank.proof(
        ex, obs, file="military-science.json", survey=FLIGHT_SURVEY, tech="physical-projectile-damage-5", bank=BANK
    )


def flight_operate(ex, obs, state, board, machines):
    now = ex.game.query(FLIGHT_SURVEY)
    if not now.get("ok"):
        return dict(status="blocked", reason="freighter_weapon_survey_failed")
    if now["done"]:
        evidence = flight_proof(ex, obs)
        if evidence:
            return dict(
                status="succeeded", reason="projectile damage 5 and shooting speed 4 researched", evidence=evidence
            )
        return dict(status="blocked", reason="freighter_weapon_proof_missing")
    action = queue_action(
        obs, now["remaining"], reason="improve asteroid interception during ship construction", require_room=False
    )
    if action:
        return action
    labs = _labs(ex, obs)

    def together(ex, obs, extra, board, added):
        return feed(ex, obs, [*machines, *added], labs)

    # Keep the original bank supplied between construction turns. A crowded
    # site or a missing ingredient must not stall the commissioned machines.
    if obs["tick"] >= getattr(ex, "next_military_expansion", 0):
        result = bank.run_bank(
            ex, obs, "military_capacity", EXPANSION, FLIGHT_SURVEY, ex.site.military_capacity, together
        )
        if result.get("reason") == "production_science_no_connected_site":
            ex.next_military_expansion = obs["tick"] + 3600
        if result.get("type"):
            if result["type"] not in ("science_round", "insert", "take", "take_many"):
                ex.next_military_expansion = obs["tick"] + 180
            return result
    return feed(ex, obs, machines, labs)


def proof(ex, obs):
    return bank.proof(ex, obs, file="military-science.json", survey=SURVEY, tech=TECH, bank=BANK)


def move(obs, m, item, count, slot):
    return dict(
        bank._transfer(obs, m, item, count, slot), military_science=True, reason="supply projectile damage research"
    )


def wall_bricks(ex, obs):
    """Drain the dedicated brick outlet, then fill one reserved pair at a time."""
    from . import planned_furnaces as pf
    from .electric_engine_supply import _collect_surplus

    industry = getattr(ex, "industrial_operations", None)
    h = industry.planned("brick", obs) if industry else None
    if not h or not h._current(obs):
        return None
    state = h.state
    growing = state.get("phase") == "growing" and bool(state.get("capacity_target"))
    if not growing and state.get("phase") != "verified":
        return None
    published = (h._board(obs) or {}).get("blocks", {}).get(h.kind.owner) == state["plan"]
    if not published and not growing:
        return None
    action = None
    if published:
        live = h._live(obs)
        belts = [
            e
            for q in state["bank"]["entities"]
            if q["name"] == "transport-belt"
            and (e := live.get(("transport-belt", *pf.xy(q))))
            and e.get("direction") == q.get("direction")
            and e.get("unit_number")
            and set(e.get("belt_inventory") or {}) == {"stone-brick"}
        ]
        action = _collect_surplus(obs, belts, "stone-brick", 3, "supply military walls from the dedicated brick bank")
    if growing:
        target = state["capacity_target"]
        # Alternate collection with construction. The original output belt
        # still supplies walls during clearing, crafting and proof retries.
        if action and getattr(ex, "collect_during_brick_growth", True):
            ex.collect_during_brick_growth = False
            return action
    else:
        if action:
            return action
        growth = pf.growth_evidence(state, obs)
        if not growth["grow"]:
            shortage = growth.get("reason") in (
                "a_built_furnace_waits_for_raw",
                "raw_supply_not_backed_up",
                "every_reserved_slot_built",
            )
            if shortage and obs["tick"] >= getattr(ex, "next_stone_growth", 0):
                # The saved rating covers the initial pair even after growth.
                # Both rows draw from the same dedicated mine.
                raw_per_furnace, _, _ = pf.rated_per_furnace(state)
                demand = raw_per_furnace * 2 * state["bank"]["per_side_count"]
                ex.next_stone_growth = obs["tick"] + 1800
                result = ex.material_supply.replenish_stone(obs, demand_per_minute=demand)
                if result and result.get("type"):
                    ex.next_stone_check = 0
                    return result
            return None
        target = 2 * growth["per_row"] * pf.furnace_rate(state)
    if obs["tick"] < getattr(ex, "next_brick_growth", 0):
        return action
    result = h.capacity_step(obs, target)
    ex.collect_during_brick_growth = True
    ex.next_brick_growth = obs["tick"] + (1800 if result.get("status") == "blocked" else 180)
    return result if result.get("type") else action


def feed(ex, obs, machines, labs):
    held = dict(obs["inventory"])
    batch = SCIENCE_COURIER_BATCH
    moves = []
    for m in machines:
        item = m["recipe"]
        n = (m.get("output_inventory") or {}).get(item, 0)
        if n and held.get(item, 0) < 50 and (n >= batch or m.get("status_name") != "working"):
            moves.append(move(obs, m, item, n, "crafter_output"))
            held[item] = held.get(item, 0) + n
    for lab in sorted(labs, key=lambda e: e["inventory"].get(PACK, 0)):
        if held.get(PACK, 0) < batch:
            break
        if lab["inventory"].get(PACK, 0) < batch and all(
            lab["inventory"].get(i) for i in ("automation-science-pack", "logistic-science-pack")
        ):
            moves.append(move(obs, lab, PACK, batch, "lab_input"))
            held[PACK] -= batch

    # Give each parallel assembler one craft before staging a second.
    needs = {}
    for product in dict.fromkeys(BANK):
        group = sorted((m for m in machines if m["recipe"] == product), key=lambda m: m.get("products_finished", 0))
        if not group:
            continue
        for i in ex.catalog.recipes[product]["ingredients"]:
            item = i["name"]
            cost = int(i["amount"])
            allocations = [0] * len(group)
            target = 20 if product == WALL else 5
            for runs in range(1, target + 1):
                for j, m in enumerate(group):
                    gap = cost * runs - m["inventory"].get(item, 0) - allocations[j]
                    if gap <= 0:
                        continue
                    n = min(gap, held.get(item, 0))
                    if n:
                        allocations[j] += n
                        held[item] -= n
                    if n < gap:
                        needs.setdefault(item, runs)
            for m, n in zip(group, allocations, strict=True):
                if n:
                    moves.append(move(obs, m, item, n, "crafter_input"))
    if len(moves) == 1:
        return moves[0]
    if moves:
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=moves[:32],
            reason="collect and distribute parallel military science batches",
        )
    for item in sorted(needs, key=needs.get):
        if item == "stone-brick" and (bricks := wall_bricks(ex, obs)):
            return bricks
        if item in ("coal", "stone-brick", "iron-plate"):
            a = ex.bootstrap.ensure_item(obs, item, 100 if item != "iron-plate" else 50)
            if a.get("type") in ("take", "take_many"):
                return a
        elif item == AMMO:
            plant = ex._piercing_factory()
            evidence = plant.proof(obs, perimeter_refill=True)
            from .factory_ammo_transfer import bus_stock

            if evidence and evidence["native"]["output_full_magazines"] + bus_stock(plant, obs) >= 110:
                a = plant.ensure_full_magazines(obs, 30, perimeter_refill=True)
                if a and a.get("type"):
                    return a
    return dict(status="waiting", reason="military_science_batch", evidence=dict(needs=needs))


def operate(ex, obs, state, board, machines):
    now = ex.game.query(SURVEY)
    if not now.get("ok"):
        return dict(status="blocked", reason="damage_survey_failed")
    if now["done"]:
        evidence = proof(ex, obs)
        if evidence:
            return dict(status="succeeded", reason="projectile damage 4 researched", evidence=evidence)
        return dict(status="blocked", reason="damage_proof_missing")
    action = queue_action(obs, [TECH if now["third"] else THIRD], reason="increase bullet and gun turret damage")
    return action or feed(ex, obs, machines, _labs(ex, obs))


def step(ex, obs, *, flight=False):
    if obs["tick"] >= getattr(ex, "next_stone_check", 0):
        recovery = ex.material_supply.replenish_stone(obs)
        if recovery and recovery.get("type"):
            return recovery
        # Keep servicing labs and defenses during mining proof or a failed survey.
        ex.next_stone_check = obs["tick"] + (120 if recovery and recovery.get("status") == "waiting" else 1800)
    return bank.run_bank(
        ex,
        obs,
        OWNER,
        BANK,
        FLIGHT_SURVEY if flight else SURVEY,
        ex.site.military_science,
        flight_operate if flight else operate,
    )
