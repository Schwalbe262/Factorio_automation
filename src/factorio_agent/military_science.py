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
THIRD = "physical-projectile-damage-3"
TECH = "physical-projectile-damage-4"
SURVEY = """
local a=f.technologies["physical-projectile-damage-3"]
local b=f.technologies["physical-projectile-damage-4"]
if not a or not b or not a.enabled or not b.enabled then return failure("damage_locked")end
return success{tick=game.tick,third=a.researched,done=b.researched,
 consumed=f.get_item_production_statistics(s).get_output_count("military-science-pack")}
"""


def proof(ex, obs):
    return bank.proof(ex, obs, file="military-science.json", survey=SURVEY, tech=TECH, bank=BANK)


def move(obs, m, item, count, slot):
    return dict(
        bank._transfer(obs, m, item, count, slot), military_science=True, reason="supply projectile damage research"
    )


def feed(ex, obs, machines, labs):
    held = obs["inventory"]
    batch = SCIENCE_COURIER_BATCH
    if held.get(PACK, 0) >= batch:
        for lab in sorted(labs, key=lambda e: e["inventory"].get(PACK, 0)):
            if lab["inventory"].get(PACK, 0) < batch and all(
                lab["inventory"].get(i) for i in ("automation-science-pack", "logistic-science-pack")
            ):
                return move(obs, lab, PACK, batch, "lab_input")
    for m in machines:
        item = m["recipe"]
        n = (m.get("output_inventory") or {}).get(item, 0)
        if n and held.get(item, 0) < 50 and (n >= batch or m.get("status_name") != "working"):
            return move(obs, m, item, n, "crafter_output")
    needs = {}
    for m in sorted(machines, key=lambda m: (m["recipe"] != PACK, m.get("products_finished", 0))):
        product = m["recipe"]
        for i in ex.catalog.recipes[product]["ingredients"]:
            item = i["name"]
            target = int(i["amount"]) * (10 if product == WALL else 5)
            stock = m["inventory"].get(item, 0)
            if stock >= target:
                continue
            available = held.get(item, 0)
            if available:
                return move(obs, m, item, min(target - stock, available), "crafter_input")
            needs[item] = target
    for item in ("coal", "stone-brick", "iron-plate"):
        if item in needs:
            a = ex.bootstrap.ensure_item(obs, item, 50)
            if a.get("type") in ("take", "take_many"):
                return a
    if AMMO in needs:
        plant = ex._piercing_factory()
        evidence = plant.proof(obs, perimeter_refill=True)
        if evidence and evidence["native"]["output_full_magazines"] >= 110:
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


def step(ex, obs):
    return bank.run_bank(ex, obs, OWNER, BANK, SURVEY, ex.site.military_science, operate)
