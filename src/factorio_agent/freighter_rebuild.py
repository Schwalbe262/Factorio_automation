"""Repeat the paid commissioning steps after a stranded first voyage."""

from importlib import import_module

STAGES = (
    "freighter",
    "freighter_guard",
    "freighter_battery",
    "freighter_thruster",
    "freighter_drive",
    "freighter_resources",
    "freighter_intake",
    "crusher_deck",
    "freighter_mills",
    "freighter_chemistry",
    "freighter_water",
    "freighter_wings",
    "freighter_propellant",
    "freighter_solar",
    "freighter_workshop",
    "freighter_payload",
)

ARCHIVE = """
local old={}
for _,key in ipairs({"vulcanus_freighter","freighter_guard_kit","freighter_battery","freighter_thruster",
 "freighter_deck","freighter_resources","freighter_intake","crusher_deck","freighter_mills",
 "freighter_chemistry","freighter_water","water_bridge","water_rim","water_bypass","water_inner","water_inner_row","water_rim_row",
 "freighter_wings","freighter_propellant","solar_cargo","solar_fill","freighter_solar","freighter_workshop",
 "freighter_payload","freighter_spares","freighter_route"})do
 old[key]=d[key]
 d[key]=nil
end
d.freight_rebuild={old=old,started=game.tick,prior=q.platform,stage=1}
"""


def module(stage):
    if type(stage) is not int or not 1 <= stage <= len(STAGES):
        raise ValueError("invalid freighter construction stage")
    return import_module("." + STAGES[stage - 1], __package__)


def advance(stage):
    """The writer repeats the native survey, even after the handler's proof."""
    check = module(stage).SURVEY
    return (
        """
local b=d.freight_rebuild
local t=d.vulcanus_freighter
local first=d.first_rocket_launch
local p=t and t.platform
if d.world_id~=x.world_id or not b or b.complete or b.stage~=x.stage or b.prior~=x.prior
 or not p or not p.valid or p.index~=x.platform or p.index==b.prior or not p.hub or not p.hub.valid
 or p.hub.force~=f or p.hub.unit_number~=x.hub or not p.space_location or p.space_location.name~="nauvis"
 or not first or not first.platform or not first.platform.valid or first.platform==p
 or not t.ordered or t.silo_unit_number~=first.silo_unit_number or f.rockets_launched<=t.baseline
 or (b.hub and (b.hub~=x.hub or b.platform~=x.platform)) then return failure("replacement_identity_changed")end
local function inspect_stage()
"""
        + check
        + """
end
local proof=inspect_stage()
if not proof or not proof.ok or (x.stage>1 and proof.status~="succeeded")then
 return failure("replacement_proof_changed")
end
b.platform=x.platform
b.hub=x.hub
b.stage=b.stage+1
b.complete=b.stage>STAGE_COUNT
return success{status="running",reason="replacement_stage_verified",stage=x.stage}
""".replace("STAGE_COUNT", str(len(STAGES)))
    )


def _next_deck(ex, obs, stage, result):
    """Use transit and assembly waits to stock the next known foundation shipment."""
    if result.get("type") or result.get("status") != "waiting" or obs.get("crafting_queue"):
        return None
    item = "space-platform-foundation"

    def shipment(index):
        handler = module(index)
        return getattr(handler, "KIT", None) or getattr(handler, "BRIDGE_KIT", {})

    current = shipment(stage)
    # Do not count an outstanding shipment a second time or redirect its supplies.
    if current.get(item) and not result.get("cargo_in_transit"):
        return None
    for following in range(stage + 1, len(STAGES) + 1):
        kit = shipment(following)
        if kit.get(item):
            break
    else:
        # The repair shipment belongs to the route, outside the rebuild stages.
        # Preserve pad materials while its own supply job is still loading.
        if STAGES[stage - 1] == "freighter_payload" and not result.get("cargo_in_transit"):
            return None
        from .freighter_route import SPARES

        kit = SPARES
    from .handlers.rocket import _foundation_steel

    target = dict(kit)
    steel = "steel-plate"
    target[steel] = current.get(steel, 0) + kit.get(steel, 0)
    if STAGES[stage - 1] in ("freighter_solar", "freighter_workshop"):
        from .orbital_return import PAD

        if not obs["inventory"].get(PAD):
            recipe = ex.catalog.recipe_for_product(PAD)
            if not recipe:
                return None
            target[steel] += sum(i["amount"] for i in recipe["ingredients"] if i["name"] == steel)
    return _foundation_steel(ex, obs, orbital=target)


def step(ex, obs, progress):
    stage = progress["stage"]
    handler = module(stage)
    result = handler.step(ex, obs, {})
    if result.get("status") != "succeeded":
        return _next_deck(ex, obs, stage, result) or result
    if not handler.proof(ex, obs, result, {}) or not progress.get("hub"):
        return dict(status="waiting", reason="replacement_awaiting_fresh_proof")
    return dict(
        type="freighter_advance",
        world_id=obs["world_id"],
        stage=stage,
        prior=progress["prior"],
        platform=progress["platform"],
        hub=progress["hub"],
        reason="verify replacement " + STAGES[stage - 1],
    )
