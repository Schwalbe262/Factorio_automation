"""Keep the paid science workshop supplied between research milestones."""

from .core.deterministic_cargo import _CARGO, _manifest
from .rocket_feed import launch_verified

_BOUND = r"""
local platform=d.first_rocket_launch and d.first_rocket_launch.platform
local z=d.orbital_science
local c=d.orbital_collection and d.orbital_collection.site
local b=d.orbital_crushing
if not platform or not platform.valid or not platform.hub or not platform.hub.valid or not z or not z.unit
 or not b or not c or z.platform~=platform.index or b.platform~=platform.index or c.platform_index~=platform.index
 or z.hub~=platform.hub.unit_number then return failure("cycle_platform_changed")end
local h=platform.hub
local s=h.surface
local science=s.find_entity(z.orders[1].name,z.orders[1].position)
local crusher=s.find_entity("crusher",d.orbital_crusher.site.position)
local collector=s.find_entity("asteroid-collector",d.orbital_collector.site.position)
local arm=s.find_entity("inserter",c.position)
if not science or science.unit_number~=z.unit or science.force~=f or h.force~=f
 or (science.get_recipe() or {}).name~="space-science-pack"
 or not crusher or crusher.unit_number~=b.unit or crusher.force~=f or (crusher.get_recipe() or {}).name~=b.recipe
 or not collector or collector.force~=f or collector.unit_number~=c.collector_unit
 or not arm or arm.direction~=c.direction or arm.force~=f or arm.inserter_filter_mode~="whitelist"
 then return failure("cycle_equipment_changed")end
local store=h.get_inventory(defines.inventory.hub_main)
local function stock(n)return store.get_item_count{name=n,quality="normal"}end
local side=crusher.position.x<h.position.x and -1 or 1
local feed=s.find_entity("inserter",{x=crusher.position.x-side*1.5,y=crusher.position.y-1})
if not feed or feed.force~=f or feed.direction~=(side<0 and 4 or 12) then return failure("cycle_feed_changed")end
local ice,carbon=stock("ice"),stock("carbon")
local oxide="oxide-asteroid-chunk"
local coal="carbonic-asteroid-chunk"
local raw=collector.get_inventory(defines.inventory.asteroid_collector_output)
local free=store.count_empty_stacks()
local current=b.recipe=="oxide-asteroid-crushing" and oxide or coal
local wanted=current
if ice<80 and carbon>=80 then wanted=oxide
elseif carbon<80 and ice>=80 then wanted=coal
elseif ice<20 and carbon>=20 then wanted=oxide
elseif carbon<20 and ice>=20 then wanted=coal end
local filter=arm.get_filter(1)
local selected=filter and filter.name
local function collected()return (collector.get_filter(1) or {}).name end
local recipe=wanted==oxide and "oxide-asteroid-crushing" or "carbonic-asteroid-crushing"
local intake=nil
if free>8 and (ice<80 or carbon<80) and stock(wanted)<4 then
 intake=wanted
 local other=wanted==oxide and coal or oxide
 if raw.count_empty_stacks()==0 and raw.get_item_count(wanted)==0 and raw.get_item_count(other)>0
  and stock(other)<4 then intake=other end
end
local operation=nil
if collected()~=wanted then operation="collector"
elseif not arm.use_filters or selected~=intake then operation="intake"
elseif recipe~=b.recipe and crusher.crafting_progress==0 and not feed.held_stack.valid_for_read
 and crusher.get_inventory(defines.inventory.crafter_input).is_empty()
 and crusher.get_inventory(defines.inventory.crafter_output).is_empty()
 and f.recipes[recipe] and f.recipes[recipe].enabled then operation="recipe" end
local previous=d.orbital_resupply
local trip=d.orbital_freight
local iron=stock("iron-plate")
local delivered=trip and trip.ordered and trip.platform_index==platform.index
 and f.rockets_launched>trip.baseline and science.products_finished>=trip.products+50
local initial=z.products and science.products_finished-z.products or 0
local active=previous and previous.ordered and previous.platform_index==platform.index
 and f.rockets_launched>previous.baseline and free>8 and stock("space-science-pack")<200
local prepare=active and iron<=50 and initial>=75 and (not trip or
 (trip.ordered and trip.platform_index==platform.index and f.rockets_launched>trip.baseline
 and science.products_finished>=trip.products+25))
local supply=active and iron<20 and (initial>=90 or f.technologies["productivity-module-2"].researched)
 and (not trip or not trip.ordered or delivered)
"""

SURVEY = (
    _BOUND
    + r"""
return success{platform_index=platform.index,operation=operation,wanted=wanted,intake=intake or "closed",
 supply=supply or false,prepare=prepare or false,loaded=trip and not trip.ordered or false,launches=f.rockets_launched,
 products=science.products_finished,ice=ice,carbon=carbon,iron=iron}
"""
)

ADJUST = (
    _BOUND
    + r"""
if x.platform_index~=platform.index or not operation or operation~=x.operation or wanted~=x.wanted
 or (intake or "closed")~=x.intake then return success{status="waiting",reason="cycle_demand_changed"}end
if operation=="collector" then
 collector.set_filter(1,wanted)
 if collected()~=wanted then return failure("cycle_collector_rejected")end
elseif operation=="intake" then
 arm.use_filters=true
 arm.set_filter(1,intake)
 if (arm.get_filter(1) or {}).name~=intake then return failure("cycle_intake_rejected")end
else
 crusher.set_recipe(recipe)
 if (crusher.get_recipe() or {}).name~=recipe then return failure("cycle_recipe_rejected")end
 b.recipe=recipe
end
return success{status="running",reason="cycle_"..operation,wanted=wanted}
"""
)

SEND = (
    _BOUND
    + r"""
if not supply or x.launches~=f.rockets_launched or x.platform_index~=platform.index
 then return success{status="waiting",reason="cycle_stock_changed"}end
"""
    + _CARGO.replace("local trip=d.PROJECT", "local trip=d.PROJECT if delivered then trip=nil end")
    .replace(
        "trip.baseline=f.rockets_launched", "trip.products=science.products_finished trip.baseline=f.rockets_launched"
    )
    .replace("PROJECT", "orbital_freight")
    .replace("MANIFEST", _manifest({"iron-plate": 100}))
)


def control(ex, obs):
    """Return an immediate filter action or a freight offer for this turn only."""
    tick = obs.get("tick")
    if not launch_verified(obs) or not isinstance(tick, int) or tick < getattr(ex, "next_orbital_turn", 0):
        return None, None
    ex.next_orbital_turn = tick + 300
    state = ex.game.query(SURVEY)
    if not state.get("ok") or state.get("platform_index") != obs["launch"].get("platform_index"):
        return None, None
    if state.get("operation"):
        return dict(
            type="orbital_cycle",
            platform_index=state["platform_index"],
            operation=state["operation"],
            wanted=state["wanted"],
            intake=state["intake"],
            reason="balance asteroid intake and crushing against hub stocks",
        ), None
    return None, state if state.get("supply") or state.get("prepare") else None


def freight(ex, obs, state):
    tick = obs["tick"]
    silo, _ = ex._rocket_silo().silo(obs)
    if not silo or silo.get("unit_number") != obs["launch"].get("silo_unit_number"):
        return None
    if silo.get("rocket_silo_status") != "rocket_ready":
        result = ex._rocket_parts().step(obs, {})
    elif not state.get("supply"):
        # Two plates per craft. Prepare with half a stack left, but leave
        # ground iron untouched until the separate launch threshold.
        return None
    elif not state["loaded"] and obs["inventory"].get("iron-plate", 0) < 100:
        result = ex._rocket_launch().supply.next(obs, "iron-plate", 100, stage="orbital_resupply", collect_top=True)
        # A bus pickup is limited to 50. Give the next pickup and silo load
        # consecutive turns before other production rows spend that stack.
        if result.get("type") in ("take", "take_many") and result.get("item") == "iron-plate":
            burst = getattr(ex, "orbital_pickups", 0)
            if burst < 2:
                ex.orbital_pickups = burst + 1
                ex.next_orbital_turn = tick
            else:
                ex.orbital_pickups = 0
    else:
        ex.orbital_pickups = 0
        return dict(
            type="orbital_freight",
            name="rocket-silo",
            position=silo["position"],
            platform_index=state["platform_index"],
            launches=state["launches"],
            reason="replenish iron for the commissioned space science assembler",
        )
    return result if result and result.get("type") else None
