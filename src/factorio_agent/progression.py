"""Default roadmap toward a rocket launch, and the autopilot that proposes it.

``ROADMAP`` is data: the capability order proven on earlier live runs. The
functions below are pure (no IO) and only read job dicts, queue node dicts
and an observe receipt, so the factory keeps progressing while the planner
is quiet and finished stages are skipped quickly on a replayed map.

Rules:
- A step is *satisfied* when a job with the same capability and parameters
  succeeded, or, for a step naming a ``technology``, when that technology
  is already researched.
- A step is *represented* when a queue node or a non-terminal job already
  carries the same capability and parameters (or the queue already holds
  the step's node id).
- A step is *ready* when every capability its capability ``requires`` has a
  succeeded job, every ``after`` step is satisfied, its native recipes are
  enabled, and (for ``research`` steps, when the receipt lists available
  research) its technology is researchable now.
- A step whose matching job is ``blocked`` or ``failed`` is left to the
  planner; later independent steps are still proposed.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .capacity_planning import plan_capacity
from .jobs import RESEARCH_CAPABILITIES

TERMINAL_STATUSES = frozenset({"succeeded", "blocked", "failed"})
STALLED_STATUSES = frozenset({"blocked", "failed"})
OPEN_NODE_STATUSES = frozenset({"pending", "ready", "running", "waiting"})
RESEARCH_CAPABILITY = "research"
CAPACITY_CAPABILITY = "starter_capacity"
NODE_PREFIX = "auto_"
# Autopilot nodes rank below the planner's usual non-negative priorities, so
# an explicit planner decision always runs first; earlier steps rank higher.
TOP_PRIORITY = -100
# Need-driven capacity outranks every roadmap step.
CAPACITY_PRIORITY = TOP_PRIORITY + 50
# Raw terminals of the lookahead bill of materials (plates count as raw).
RAW_ITEMS = frozenset({"iron-plate", "copper-plate", "coal", "stone", "wood"})
# Machine-made construction stock (``produce``), see ``produce_nodes``.
PRODUCE_CAPABILITY = "produce"
# Just below capacity: plates first, then the rows that turn them into stock.
PRODUCE_PRIORITY = CAPACITY_PRIORITY - 1
# Finished items the next steps place before a row pays for itself.
BULK_THRESHOLD = 20
# A proposed row covers the upcoming need in about this many minutes.
COVER_MINUTES = 5.0
PRODUCE_MAX_RATE = 600.0
PRODUCE_MIN_RATE = 1.0
BLUE_PACKS_PER_MINUTE = 10
# Growth of the staged red science block (``science_growth_nodes``).
SCIENCE_GROWTH_CAPABILITY = "science_growth"
# Default for speculative growth. Science admission can move a confirmed bottleneck forward.
SCIENCE_GROWTH_PRIORITY = TOP_PRIORITY - 500
# Threat-sized defense posts (``defense_growth_nodes``): a free slot, never the critical path.
DEFENSE_GROWTH_CAPABILITY = "defense_growth"
DEFENSE_GROWTH_PRIORITY = SCIENCE_GROWTH_PRIORITY - 1
# A target is re-proposed at most once per this many ticks (10 game minutes).
DEFENSE_GROWTH_PERIOD_TICKS = 36000


@dataclass(frozen=True)
class Step:
    """One roadmap entry: run ``capability`` with ``parameters`` once ``after`` steps are satisfied."""

    id: str
    capability: str
    parameters: dict[str, Any] = field(default_factory=dict)
    after: tuple[str, ...] = ()
    # Main hardware the step places: item name -> count. Raw items (plates,
    # coal, stone) may appear directly, e.g. a fuel seed. Only early steps are
    # filled; a step without ``builds`` contributes no lookahead demand, so
    # later stages are under-estimated.
    builds: Mapping[str, float] | None = None
    # Optional extra readiness rule (``gate_ready``) and a fixed priority that
    # replaces ``TOP_PRIORITY - index`` (a step kept off the critical path).
    gate: str | None = None
    priority: int | None = None


def _research(technology: str, after: tuple[str, ...] = ()) -> Step:
    """A normal lab research step; its id is derived from the technology name."""
    return Step("research_" + technology.replace("-", "_"), RESEARCH_CAPABILITY, {"technology": technology}, after)


# ``builds`` of the early steps, counted from the executors. "estimate" marks
# a routed part whose length depends on the map.
# power (phase 1, hand-fed boiler): FactoryBuilder._choose_power_plan (pump,
# steam bank, pipe route), core/factory_templates.py steam bank (1 boiler,
# 2 engines, pipes, the 5-belt coal stub under the boiler inserter, 1 burner
# inserter, 3 poles); coal = the first boiler fill (power_coal_feed.boiler_sizing
# "target": one stack).
POWER_BUILDS = {
    "boiler": 1,
    "steam-engine": 2,
    "offshore-pump": 1,
    "pipe": 8,  # 3 fixed + about 5 routed (estimate; saved plans 6 and 11)
    "transport-belt": 5,
    "burner-inserter": 1,
    "small-electric-pole": 3,
    "coal": 50,
}
# power_coal_feed (phase 2): the dedicated feed of the saved coal_plan
# (V2FactoryBuilder._choose_coal_plan: burner drill, fuel arm, routed belt to the
# boiler; saved plans on two maps had 95 and 141 belts) plus its 8-coal drill seed.
POWER_COAL_FEED_BUILDS = {
    "burner-mining-drill": 1,
    "burner-inserter": 1,
    "transport-belt": 100,  # estimate; saved plans 95 and 141
    "coal": 8,
}
# starter_research: one lab next to power (research.py:56-63); packs come from unit_count.
STARTER_RESEARCH_BUILDS = {"lab": 1}
# bootstrap_logistics: startup science cell, board.py:27-38, plus a pole chain to the grid (board.py:48-62).
BOOTSTRAP_LOGISTICS_BUILDS = {
    "assembling-machine-1": 2,
    "wooden-chest": 3,
    "inserter": 4,
    "small-electric-pole": 5,  # 2 in the cell + about 3 links (estimate)
}
# electric_coal: one electric drill replaces the burner coal drill (electric_mining.py:38, 146-150),
# grid link poles (electric_mining.py:77-78, 115); the output belt is reused.
ELECTRIC_COAL_BUILDS = {"electric-mining-drill": 1, "small-electric-pole": 3}  # poles: estimate
# mining_outpost at 30 or 60/min: ceil(rate / 30) drills rounded up to one opposing
# pair (outposts.py:593-600, mining_layout_policy.py:680, paired_mining.py:23-29).
MINING_OUTPOST_BUILDS = {
    "electric-mining-drill": 2,
    "small-electric-pole": 13,  # 2 fixed + bridge poles; saved plans on two maps: 4..20, mean 13
    "transport-belt": 10,  # 4 collector + about 6 exit belts (estimate; plans: 6..13)
}
# smelting_district: two paired banks (smelting.paired_furnace_bank), 2+2 iron and
# 2+2 copper furnaces, 2 inserters and 1 pole per furnace, 181 fixed belts (full
# output belts, split feed heads, coal branches), 5 splitters and 4 head undergrounds
# (smelting_site.district_candidate with the split feed head, feed_head.split_feed_head).
SMELTING_DISTRICT_BUILDS = {
    "stone-furnace": 8,
    "inserter": 16,
    "small-electric-pole": 24,  # 8 fixed + estimated grid links
    "transport-belt": 361,  # 181 fixed + estimated routes
    "splitter": 5,
    "underground-belt": 12,  # 4 in the heads + crossings; saved plans: 8 and 6 crossings
}
# automation_science: science machines plus the lab block and their routes
# (saved plans automation-science.json on two maps: 6 machines, 21 inserters,
# 8 labs, 51/50 poles, 249/234 belts). Without it the step counted nothing.
AUTOMATION_SCIENCE_BUILDS = {
    "assembling-machine-1": 6,
    "inserter": 21,
    "lab": 8,
    "small-electric-pole": 50,
    "transport-belt": 240,
    "underground-belt": 2,
}

# planned_main_bus: two trunks of planned_bus.TRUNK_TILES (64) belts, two feed
# routes from the district (about 30 belts each, estimate) and 5 branch belts
# per feed, one splitter per feed, underground pairs where belts cross (estimate).
PLANNED_BUS_BUILDS = {"transport-belt": 200, "splitter": 2, "underground-belt": 8}

ROADMAP: tuple[Step, ...] = (
    Step("starter", "starter", {}),
    # Starter capacity is not a fixed step: ``autopilot_nodes`` sizes it from
    # measured supply, the current bill and ``lookahead_demand``.
    Step("power", "power", {}, builds=POWER_BUILDS),
    Step(
        "starter_research_automation",
        "starter_research",
        {"technology": "automation"},
        builds=STARTER_RESEARCH_BUILDS,
    ),
    # Machine-built science from here on: once automation is researched the
    # 25 packs come from the startup science cell, not from hand crafting.
    # (The id keeps its old name so queues written earlier still match.)
    Step(
        "starter_research_electric_mining_drill",
        "bootstrap_research",
        {"technology": "electric-mining-drill"},
        after=("starter_research_automation",),
        builds=BOOTSTRAP_LOGISTICS_BUILDS,
    ),
    # Phase 2 of starter power: the dedicated coal drill and belt replace hand
    # fuelling of the boiler once belts are machine-made (power_coal_feed.py).
    # Listed here so its belts count in the lookahead and supply cell demand;
    # its low fixed priority keeps it off the research and outpost path.
    Step(
        "power_coal_feed",
        "power_coal_feed",
        {},
        builds=POWER_COAL_FEED_BUILDS,
        gate="machine_made_belts",
        priority=TOP_PRIORITY - 400,
    ),
    Step(
        "electric_coal",
        "electric_coal",
        {},
        after=("starter_research_electric_mining_drill", "power_coal_feed"),
        builds=ELECTRIC_COAL_BUILDS,
    ),
    Step(
        "bootstrap_logistics",
        "bootstrap_logistics",
        {},
        after=("starter_research_automation",),
    ),
    Step(
        "mining_outpost_iron",
        "mining_outpost",
        {"resource": "iron-ore", "rate_per_minute": 60},
        builds=MINING_OUTPOST_BUILDS,
    ),
    Step(
        "mining_outpost_copper",
        "mining_outpost",
        {"resource": "copper-ore", "rate_per_minute": 60},
        builds=MINING_OUTPOST_BUILDS,
    ),
    Step(
        "mining_outpost_coal",
        "mining_outpost",
        {"resource": "coal", "rate_per_minute": 30},
        builds=MINING_OUTPOST_BUILDS,
    ),
    Step(
        "smelting_district",
        "smelting_district",
        {},
        after=("mining_outpost_iron", "mining_outpost_copper", "mining_outpost_coal"),
        builds=SMELTING_DISTRICT_BUILDS,
    ),
    # paired_smelting / paired_mining are migrations of the old development
    # map and are not roadmap steps: fresh districts publish plate ports and
    # fresh mining banks are already paired (outposts.py, pcb-paired-mining-v1).
    # The fresh-map bus comes right after the district: trunks from the site
    # plan, fed beside the district ports (planned_bus.py); every consumer
    # beside it then takes plates from bus taps (planned_tap.py), never from
    # its own line out of the district. bus_factory's main_bus_factory is the
    # old development-map migration and is only run on explicit request.
    Step("main_bus", "planned_main_bus", {}, builds=PLANNED_BUS_BUILDS),
    Step(
        "automation_science",
        "automation_science",
        {"rate_per_minute": 30},
        after=("main_bus",),
        builds=AUTOMATION_SCIENCE_BUILDS,
    ),
    _research("logistic-science-pack"),
    _research("steel-processing"),
    _research("fast-inserter"),
    Step("logistic_science", "logistic_science", {"rate_per_minute": 30}),
    # No ``after``: the first extra steam pair needs electric_coal (its capability ``requires``) and
    # nothing of green science (steam_expansion.py); its index keeps it below the steps above.
    Step("steam_expansion", "steam_expansion", {}),
    _research("gun-turret"),
    Step("defense_perimeter", "defense_perimeter", {}, after=("research_gun_turret", "steam_expansion")),
    # Engine rows use assembler 1. Build them while labs unlock pumpjacks,
    # then research steel furnaces during the well and pipeline build.
    _research("engine"),
    _research("automation-2"),
    _research("fluid-handling"),
    _research("oil-gathering"),
    _research("advanced-material-processing"),
    # The hand-served starter coal cells stand on the best coal sites; the
    # dedicated bank found its only site obstructed by them (seed 4176033748),
    # so it waits until they are retired.
    Step(
        "dedicated_materials_coal",
        "dedicated_materials",
        {"resource": "coal"},
        after=("main_bus",),
        gate="starter_coal_retired",
    ),
    Step("dedicated_materials_stone", "dedicated_materials", {"resource": "stone"}, after=("main_bus",)),
    # On a planned world steel and bricks are site-planned furnace blocks
    # (planned_furnaces.py): the steel block routes the dedicated "coal"
    # outlet and taps bus iron, the brick block routes "stone" and "brick-coal".
    Step("steel_supply", "steel_supply", {}, after=("dedicated_materials_coal",)),
    Step(
        "steel_production",
        "steel_production",
        {},
        after=("research_steel_processing", "dedicated_materials_coal"),
    ),
    Step(
        "brick_production",
        "brick_production",
        {},
        after=("dedicated_materials_stone", "dedicated_materials_coal"),
    ),
    _research("electric-energy-distribution-1"),
    Step("steel_coal_supply", "steel_coal_supply", {}),
    Step("oil_gathering", "oil_gathering", {}, after=("research_oil_gathering",)),
    Step("ammo_production", "ammo_production", {}),
    _research("plastics", after=("oil_gathering",)),
    Step("basic_petroleum", "basic_petroleum", {}),
    Step("engine_production", "engine_production", {}, after=("research_engine",)),
    Step("chemical_coal_supply", "chemical_coal_supply", {}, after=("basic_petroleum",)),
    # The shared gas header comes before its first consumer: it refuses an original gas outlet a
    # chemical plan already owns (gas_distribution._registry "original_gas_already_owned_by_chemical_plan"),
    # and the plastic cell then takes the published "plastic-gas" edge (chemical_production._sources).
    # Plastic first left sulfur without gas on the GUI map (live deadlock).
    Step("gas_distribution", "gas_distribution", {}),
    Step(
        "chemical_production_plastic",
        "chemical_production",
        {"product": "plastic-bar"},
        after=("research_plastics", "chemical_coal_supply", "gas_distribution"),
    ),
    Step("water_gathering", "water_gathering", {}, after=("basic_petroleum",)),
    _research("sulfur-processing"),
    _research("advanced-circuit"),
    _research("chemical-science-pack"),
    # Four blue assemblers consume three advanced circuits per two packs.
    Step(
        "advanced_circuit_production",
        "advanced_circuit_production",
        {"rate_per_minute": BLUE_PACKS_PER_MINUTE * 3 // 2},
        after=("research_advanced_circuit",),
    ),
    Step("water_distribution", "water_distribution", {}, after=("research_sulfur_processing",)),
    Step(
        "chemical_production_sulfur",
        "chemical_production",
        {"product": "sulfur"},
        after=("research_sulfur_processing", "gas_distribution", "water_distribution"),
    ),
    # Use the whole reserved row unless the research receipt recommends less.
    Step(
        "chemical_science",
        "chemical_science",
        {"rate_per_minute": BLUE_PACKS_PER_MINUTE},
        after=("research_chemical_science_pack", "chemical_production_sulfur"),
    ),
)


def _names(value) -> set[str]:
    """Names from a ``name -> bool`` mapping (truthy only) or from a list of names."""
    if isinstance(value, Mapping):
        return {name for name, flag in value.items() if flag}
    if isinstance(value, Iterable) and not isinstance(value, str):
        return {name for name in value if isinstance(name, str)}
    return set()


# Science stages whose ``rate_per_minute`` the autopilot takes from the observe
# receipt's ``research_capacity.recommended_rates`` (capability -> pack). A job
# or node matches such a step whatever rate it was given.
RATE_SIZED_CAPABILITIES = {
    "automation_science": "automation-science-pack",
    "logistic_science": "logistic-science-pack",
    "chemical_science": "chemical-science-pack",
}


def _same(row: Mapping, step: Step) -> bool:
    if row.get("capability") != step.capability:
        return False
    parameters = row.get("parameters", {})
    if (step.capability in RATE_SIZED_CAPABILITIES or step.capability == "advanced_circuit_production") and isinstance(
        parameters, Mapping
    ):
        return _without_rate(parameters) == _without_rate(step.parameters)
    if step.capability == PRODUCE_CAPABILITY and isinstance(parameters, Mapping):
        # One row per item: any produce job or node for the item is this step's row
        # (a higher rate fills the row's reserved slots in place, production_rows).
        # A belt-output row of the same item is its own row (production_rows.row_key).
        return parameters.get("item") == step.parameters.get("item") and parameters.get(
            "output", "stock_chest"
        ) == step.parameters.get("output", "stock_chest")
    return parameters == step.parameters


def _rate_covers(row: Mapping, step: Step) -> bool:
    """A produce row's rate reaches the step's; other capabilities have no rate rule here."""
    if step.capability != PRODUCE_CAPABILITY:
        return True
    rate, wanted = (row.get("parameters") or {}).get("rate_per_minute"), step.parameters.get("rate_per_minute")
    if not isinstance(wanted, (int, float)):
        return True
    return isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate >= wanted


def _without_rate(parameters: Mapping) -> dict:
    return {key: value for key, value in parameters.items() if key != "rate_per_minute"}


def _sized_parameters(step: Step, observation: Mapping) -> tuple[dict, str]:
    """The step's parameters, with a science rate from the receipt when it recommends one.

    The recommendation (``research_capacity.recommended_science_rate``) is used
    only when it is a number in ``(0, step default]``; otherwise the default
    stays. Returns the parameters and a note for the node reason.
    """
    parameters = dict(step.parameters)
    pack = RATE_SIZED_CAPABILITIES.get(step.capability)
    default = parameters.get("rate_per_minute")
    # The silo bill averages demand across the run. The dedicated blue feed needs
    # one engine per pack while labs run. Size at admission so old proofs still match.
    if (
        step.capability == PRODUCE_CAPABILITY
        and parameters.get("item") == "engine-unit"
        and parameters.get("output") == "belt"
        and type(default) in (int, float)
        and 0 < default < BLUE_PACKS_PER_MINUTE
    ):
        parameters["rate_per_minute"] = BLUE_PACKS_PER_MINUTE
        return parameters, f"; engine feed for {BLUE_PACKS_PER_MINUTE} chemical science packs/min"
    receipt = observation.get("research_capacity")
    if pack is None or not isinstance(default, (int, float)) or not isinstance(receipt, Mapping):
        return parameters, ""
    rates = receipt.get("recommended_rates")
    row = rates.get(pack) if isinstance(rates, Mapping) else None
    rate = row.get("rate_per_minute") if isinstance(row, Mapping) else None
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 < rate <= default:
        return parameters, ""
    parameters["rate_per_minute"] = rate
    return parameters, f"; rate {rate}/min from research_capacity ({row.get('reason', '')})"[:300]


@dataclass(frozen=True)
class _Progress:
    """What the ledger and the receipt say is already done."""

    jobs: tuple[Mapping, ...]
    researched: frozenset[str]

    @property
    def succeeded_capabilities(self) -> set[str]:
        return {job.get("capability") for job in self.jobs if job.get("status") == "succeeded"}

    def satisfied(self, step: Step) -> bool:
        """A matching job succeeded, or the step's technology is already researched."""
        if step.parameters.get("technology") in self.researched:
            return True
        return any(
            _same(job, step) and job.get("status") == "succeeded" and _rate_covers(job, step) for job in self.jobs
        )

    def stalled(self, step: Step) -> bool:
        """A matching job is blocked or failed; the planner owns that blocker."""
        return any(_same(job, step) and job.get("status") in STALLED_STATUSES for job in self.jobs)

    def in_flight(self, step: Step) -> bool:
        """A matching job exists that has not reached a terminal status."""
        return any(_same(job, step) and job.get("status") not in TERMINAL_STATUSES for job in self.jobs)


def _by_id(steps: Iterable[Step] = ROADMAP) -> dict[str, Step]:
    return {step.id: step for step in steps}


# Generated tail rows a receipt may carry (``rocket_plan.tail``): plain ids and JSON parameters.
_TAIL_ID = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def tail_steps(observation: Mapping) -> tuple[Step, ...]:
    """Steps after ``ROADMAP`` from the receipt's ``rocket_plan["tail"]`` (``rocket_plan.receipt``).

    The tail is generated from the catalog (the rocket silo technology closure,
    the silo, part and payload bills, the producer of every item), so the roadmap
    reaches a launch without a hand-written step per item. Malformed rows and ids
    that clash with ``ROADMAP`` are dropped; ``after`` keeps only ids the
    combined roadmap has (an unknown id would never be satisfied).
    """
    plan = observation.get("rocket_plan") if isinstance(observation, Mapping) else None
    rows = plan.get("tail") if isinstance(plan, Mapping) else None
    if not isinstance(rows, list):
        return ()
    known = {step.id for step in ROADMAP}
    steps: list[Step] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        sid, capability, parameters = row.get("id"), row.get("capability"), row.get("parameters")
        after = row.get("after")
        if (
            not isinstance(sid, str)
            or not sid
            or len(NODE_PREFIX + sid) > 64
            or not set(sid) <= _TAIL_ID
            or sid in known
            or not isinstance(capability, str)
            or not isinstance(parameters, Mapping)
            or not isinstance(after, list)
        ):
            continue
        steps.append(Step(sid, capability, dict(parameters), tuple(a for a in after if a in known)))
        known.add(sid)
    return tuple(steps)


def roadmap_for(observation: Mapping) -> tuple[Step, ...]:
    """``ROADMAP`` plus the generated rocket tail (``tail_steps``)."""
    return ROADMAP + tail_steps(observation or {})


def _recipes_ready(step: Step, capabilities: Mapping, observation: Mapping) -> bool:
    """Native recipe locks from the receipt's gates, else from its enabled recipes; unknown means ready."""
    gates = observation.get("native_capability_gates")
    if isinstance(gates, Mapping) and isinstance(gates.get(step.capability), Mapping):
        return gates[step.capability].get("native_recipes_ready") is not False
    required = capabilities[step.capability].get("native_recipes") or ()
    if not required or "enabled_recipes" not in observation:
        return True
    return set(required) <= _names(observation["enabled_recipes"])


def gate_ready(step: Step, jobs, observation: Mapping) -> bool:
    """A step's ``gate`` rule; a step without one is ready.

    ``machine_made_belts``: ``power_coal_feed.feed_step_ready`` (belts come
    from a supply cell or produce row, the fallback time passed, or the power
    job of an old map already built the feed).
    ``starter_coal_retired``: see ``_starter_coal_retired``.
    """
    if step.gate == "machine_made_belts":
        from .power_coal_feed import feed_step_ready

        return feed_step_ready(jobs, observation)
    if step.gate == "starter_coal_retired":
        return _starter_coal_retired(jobs, observation)
    return step.gate is None


# Game ticks after the main bus before the dedicated coal bank stops waiting
# for the starter coal cells (30 min): a map where they are never retired
# must still get its coal bank attempt.
STARTER_COAL_WAIT_TICKS = 108000


def _starter_coal_retired(jobs, observation: Mapping) -> bool:
    """The starter coal cells are gone (their retirement job succeeded), or the wait ran out."""
    bus_tick = None
    for job in jobs:
        if job.get("status") != "succeeded":
            continue
        if job.get("capability") == "starter_retirement" and job.get("parameters", {}).get("resource") == "coal":
            return True
        if job.get("capability") == "planned_main_bus":
            bus_tick = job.get("last_tick")
    tick = observation.get("tick")
    if isinstance(bus_tick, (int, float)) and isinstance(tick, (int, float)):
        return tick - bus_tick >= STARTER_COAL_WAIT_TICKS
    return bus_tick is None


def _research_ready(step: Step, observation: Mapping) -> bool:
    """A research step waits until the receipt lists its technology as researchable now."""
    if step.capability != RESEARCH_CAPABILITY:
        return True
    available = observation.get("available_research")
    if not isinstance(available, Mapping) or not isinstance(available.get("technologies"), list):
        return True
    listed = {row.get("technology") for row in available["technologies"] if isinstance(row, Mapping)}
    return step.parameters["technology"] in listed


def _packs_unsupplied(step: Step, observation: Mapping, succeeded: set[str]) -> list[str]:
    """Science packs of a research step whose producer block has no succeeded job (sorted).

    Packs come from the receipt's ``available_research`` row of the technology;
    a pack's producer is ``normal_research.PACK_PRODUCERS``. Such a step is not
    proposed: its job could only wait (``waiting_for_science_pack_supply``) and
    hold the research lane, while the producer is its own roadmap step.
    """
    if step.capability != RESEARCH_CAPABILITY:
        return []
    from .normal_research import PACK_PRODUCERS

    available = observation.get("available_research")
    rows = available.get("technologies") if isinstance(available, Mapping) else None
    row = next(
        (r for r in rows or () if isinstance(r, Mapping) and r.get("technology") == step.parameters["technology"]),
        None,
    )
    packs = {i.get("name") for i in (row or {}).get("science_ingredients") or () if isinstance(i, Mapping)}
    # Red science has its own bootstrap path (startup science, finite batches): only
    # later packs hold a research step back.
    packs.discard("automation-science-pack")
    return sorted(p for p in packs if p in PACK_PRODUCERS and PACK_PRODUCERS[p] not in succeeded)


def _rocket_inputs_ready(step: Step, observation: Mapping) -> bool:
    """A rocket stage waits until the ``rocket_stages`` receipt finds every input produced somewhere.

    ``rocket_stages.receipt``: each hand-craft leaf of the silo, of one rocket's parts or of the
    payload is carried or published by a block's output port. Without the receipt (or a row for
    the stage) the stage is proposed and its job names what it waits for.
    """
    stages = observation.get("rocket_stages")
    row = stages.get(step.capability) if isinstance(stages, Mapping) else None
    return not (isinstance(row, Mapping) and row.get("ready") is False)


def _natively_queued(step: Step, observation: Mapping) -> bool:
    """Skip native queue entries unless the running research needs a supply owner.

    The queue researches it; the step is satisfied once it is researched, so
    roadmap research steps no longer wait behind each other as separate jobs.
    """
    if step.capability != RESEARCH_CAPABILITY:
        return False
    # During the long silo research, the research handler grows pack lines,
    # supplies engines and stages silo materials. Future queue entries still
    # wait their turn. Normal admission enforces one research owner.
    # A native queue cannot replenish an empty science line on its own.
    current = observation.get("research")
    if (
        current
        and current == step.parameters.get("technology")
        and (current == "rocket-silo" or observation.get("labs_missing_packs") is True)
    ):
        return False
    queue = observation.get("research_queue")
    names = set(queue) if isinstance(queue, list) else set()
    if isinstance(observation.get("research"), str):
        names.add(observation["research"])
    return step.parameters.get("technology") in names


def _capacity_taken(resource: str, cells: int, jobs, queue_nodes) -> bool:
    """A starter capacity node or job for ``resource`` is open, or this exact target already stalled.

    Open means a queue node that is pending, ready, running or waiting (or has
    no status yet), or a job that has not reached a terminal status. A blocked
    or failed job with the same target belongs to the planner.
    """
    for node in queue_nodes:
        if node.get("capability") != CAPACITY_CAPABILITY:
            continue
        if (
            node.get("parameters", {}).get("resource") == resource
            and node.get("status", "pending") in OPEN_NODE_STATUSES
        ):
            return True
    for job in jobs:
        if job.get("capability") != CAPACITY_CAPABILITY:
            continue
        parameters = job.get("parameters", {})
        if parameters.get("resource") != resource:
            continue
        if job.get("status") not in TERMINAL_STATUSES:
            return True
        if job.get("status") in STALLED_STATUSES and parameters.get("cells") == cells:
            return True
    return False


def district_started(jobs) -> bool:
    """A smelting_district job is active (not blocked, failed or paused) or has succeeded."""
    for job in jobs:
        if job.get("capability") != DISTRICT_STEP_ID:
            continue
        status = job.get("status")
        if status == "succeeded" or status not in TERMINAL_STATUSES | {"paused"}:
            return True
    return False


QUEUED_NODE_STATUSES = frozenset({"pending", "ready"})


def district_waits_for_slot(jobs, queue_nodes, capabilities) -> bool:
    """A queued smelting_district node waits only for a job slot (``jobs._admission_error``).

    Queued: a node of the capability is pending or ready (proposed, not yet a job; early start
    included). Only a slot: every strict ``requires`` it lacks has an active job or waits only
    for the research lane (``early_start.requirements_covered``), so the early
    start rule (``EARLY_FREE_SLOTS``) no longer refuses it. aud-1114-0841: the district was
    proposed early at ~11.9 min, but new iron/copper starter capacity nodes
    (``CAPACITY_PRIORITY``, above every roadmap step) took each job slot that freed up, so the
    district was admitted only when the last outpost ended (17.6-20.9 min in runs 1341437772,
    2257487917, 257467717; 16.4 in 2801362153 where no capacity job ran).
    """
    if not any(
        node.get("capability") == DISTRICT_STEP_ID
        and node.get("status", "pending") in QUEUED_NODE_STATUSES
        and not node.get("paused")
        for node in queue_nodes
    ):
        return False
    from .early_start import requirements_covered

    succeeded = {j.get("capability") for j in jobs if j.get("status") == "succeeded"}
    active = {j.get("capability") for j in jobs if j.get("status") not in TERMINAL_STATUSES | {"paused"}}
    missing = set((capabilities.get(DISTRICT_STEP_ID) or {}).get("requires", [])) - succeeded
    # bootstrap_logistics behind the drill research owns research: covered (early_start.requirements_covered).
    return requirements_covered(missing, active, RESEARCH_CAPABILITIES)


def _without_plate_capacity(nodes) -> list[dict]:
    from .mining import BULK_RESOURCES

    return [
        n
        for n in nodes
        if not (
            n.get("capability") == CAPACITY_CAPABILITY and (n.get("parameters") or {}).get("resource") in BULK_RESOURCES
        )
    ]


def capacity_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """Queue nodes for need-driven starter capacity (see ``capacity_planning``).

    Only in the burner starter phase: once a ``mining_outpost`` job for a
    resource succeeded, electric outposts replace its starter cells and the
    item is skipped (outposts then grow by ``throughput_growth``). Requires
    the capability's ``requires`` (``starter``) to have succeeded jobs.
    """
    if CAPACITY_CAPABILITY not in capabilities:
        return []
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[CAPACITY_CAPABILITY].get("requires", [])) <= succeeded:
        return []
    outposts = {
        job.get("parameters", {}).get("resource")
        for job in jobs
        if job.get("capability") == "mining_outpost" and job.get("status") == "succeeded"
    }
    from .starter_retirement import retired_by_jobs  # a permanent source replaced the starter cells

    outposts |= retired_by_jobs(jobs)
    from .mining import UNLOCK_TECHNOLOGY, _researched

    if _researched(observation.get("technologies"), UNLOCK_TECHNOLOGY):
        # The permanent replacement is planned and buildable: its job is active and the drill is
        # researched. A new starter cell would compete with it for the same plates and actor
        # time and be retired soon after (owner rule: the transitional layer does not grow;
        # eval-4177156614 added 5 coal cells at 23.6 min, 0.2 min before the coal outpost).
        outposts |= {
            (job.get("parameters") or {}).get("resource")
            for job in jobs
            if job.get("capability") == "mining_outpost" and job.get("status") not in TERMINAL_STATUSES | {"paused"}
        }
    from .power_coal_feed import hand_fed_coal_per_minute  # the hand-fed boiler burns starter coal too
    from .capacity_planning import SMELTED_ITEMS, demand_driven
    from .mining import BULK_RESOURCES, CELLS_AFTER_UNLOCK, UNLOCK_TECHNOLOGY, closed_by_unlock

    demand = dict(observation.get("roadmap_material_demand") or {})
    gate = None
    district_items = district_gate = None
    by_demand = demand_driven()
    if by_demand:
        # Plate cells serve the bill up to their retirement (district + bus), not the 8-step
        # lookahead; an outpost alone does not replace them (its ore waits for the district's
        # first bank), only the retirement does (capacity_planning.PLATE_CELL_POLICY).
        outposts = (outposts - BULK_RESOURCES) | retired_by_jobs(jobs)
        if district_started(jobs) or district_waits_for_slot(jobs, queue_nodes, capabilities):
            # Critical path first: once the district job builds (or has built), its plates and the
            # actor's time go to the district; a new burner cell would finish around the
            # district's own completion and retire with it (aud-1114-0703: iron 8 -> 12 cells
            # from 19-22 min to 25-28 min while the district job ran from 15-17 min). A queued
            # district that waits only for a job slot counts too: a capacity job would take it.
            outposts |= BULK_RESOURCES
        retire = observation.get("retirement_demand")
        items = retire.get("items") if isinstance(retire, Mapping) else None
        if isinstance(items, Mapping):
            for item in SMELTED_ITEMS:
                demand[item] = items.get(item, 0.0)
            gate = retire.get("gate_seconds")
            district = retire.get("district")
            if isinstance(district, Mapping) and isinstance(district.get("items"), Mapping):
                district_items = {item: district["items"].get(item, 0.0) for item in SMELTED_ITEMS}
                district_gate = district.get("gate_seconds")
    try:
        decisions = plan_capacity(
            observation.get("resource_supply_options") or {},
            demand,
            hand_fed_coal_per_minute=hand_fed_coal_per_minute(jobs, observation),
            gate_seconds=gate,
            retire_demand=district_items,
            retire_gate_seconds=district_gate,
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return []

    technologies = observation.get("technologies")
    # The drill research running now (cap policy): a new plate cell would finish around the unlock
    # and be closed by it; the outposts already wait for that research (early_start), so none is proposed.
    unlocking = not by_demand and observation.get("research") == UNLOCK_TECHNOLOGY
    queued_ids = {node.get("id") for node in queue_nodes}
    nodes = []
    for decision in decisions:
        target = decision.target_cells
        if closed_by_unlock(decision.resource, target, technologies):
            target = CELLS_AFTER_UNLOCK  # the capability refuses more (StarterCapacity.step)
        elif unlocking and decision.resource in BULK_RESOURCES:
            continue
        node_id = f"{NODE_PREFIX}capacity_{decision.resource}_{target}"
        if decision.resource in outposts or node_id in queued_ids:
            continue
        if target <= decision.current_cells:
            continue
        if _capacity_taken(decision.resource, target, jobs, queue_nodes):
            continue
        nodes.append(
            {
                "id": node_id,
                "capability": CAPACITY_CAPABILITY,
                "parameters": {"resource": decision.resource, "cells": target},
                "priority": CAPACITY_PRIORITY,
                "depends_on": [],
                "reason": decision.reason,
            }
        )
    return nodes


def autopilot_nodes(jobs, queue_nodes, observation, capabilities, *, limit=3) -> list[dict]:
    """Up to ``limit`` new queue nodes: need-driven capacity first, then roadmap steps.

    Capacity nodes (``capacity_nodes``) rank at ``CAPACITY_PRIORITY``, above
    every roadmap step, because jobs advance in priority order and the
    capacity job must get scarce plates first; they count toward ``limit``.
    ``produce`` nodes (``produce_nodes``) follow at ``PRODUCE_PRIORITY``.
    Roadmap node ids are ``"auto_" + step.id``. ``depends_on`` is always
    empty: a step is only proposed once every ``after`` step is satisfied,
    and satisfied dependencies are dropped. Priorities descend along the
    roadmap from ``TOP_PRIORITY``.
    """
    jobs = tuple(jobs)
    progress = _Progress(jobs, frozenset(_names(observation.get("technologies"))))
    succeeded = progress.succeeded_capabilities
    roadmap = roadmap_for(observation)
    steps = _by_id(roadmap)
    queued_ids = {node.get("id") for node in queue_nodes}
    proposed: list[dict] = capacity_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit)]
    if (
        len(proposed) < limit
        and "furnace_upgrade" in capabilities
        and "smelting_district" in succeeded
        and "advanced-material-processing" in _names(observation.get("technologies"))
        and "steel-furnace" in _names(observation.get("enabled_recipes"))
    ):
        for bank in (observation.get("smelting_throughput_bounds") or {}).get("banks", []):
            rate = bank.get("steel_upgrade_rate")
            if not rate:
                continue
            resource = bank["resource"]
            # An unsubmitted expansion awaiting another ore supply owns no
            # district revision. Active writers still share one admission lane.
            if any(
                q.get("capability") in ("smelting_capacity", "furnace_upgrade", "paired_smelting")
                and q.get("status") in ("pending", "ready", "waiting", "running", "blocked")
                and not (
                    q.get("capability") == "smelting_capacity"
                    and q.get("status") == "pending"
                    and not q.get("submitted")
                    and q.get("missing_dependencies")
                    and (q.get("parameters") or {}).get("resource") in {"iron-ore", "copper-ore"} - {resource}
                )
                for q in (*jobs, *queue_nodes)
            ):
                continue
            key = f"auto_upgrade_{resource}_{round(rate * 100)}"
            if key not in queued_ids:
                proposed.append(
                    dict(
                        id=key,
                        capability="furnace_upgrade",
                        parameters=dict(resource=resource, rate_per_minute=rate),
                        priority=20,
                        depends_on=[],
                        reason="upgrade a loaded stone furnace within proven ore supply",
                    )
                )
                break
    if (
        len(proposed) < limit
        and "piercing_ammo" in capabilities
        and {"ammo_production", "defense_perimeter"} <= succeeded
        and "circuit-network" in _names(observation.get("technologies"))
        and {"piercing-rounds-magazine", "fast-inserter"} <= _names(observation.get("enabled_recipes"))
        and not any(j.get("capability") == "piercing_ammo" for j in (*jobs, *queue_nodes))
    ):
        proposed.append(
            dict(
                id="auto_piercing_ammo",
                capability="piercing_ammo",
                parameters={},
                priority=84,
                depends_on=[],
                reason="commission batch piercing rounds before pollution sweeps need them",
            )
        )
    if (
        len(proposed) < limit
        and "defense_hardening" in capabilities
        and "defense_perimeter" in succeeded
        and (
            (observation.get("defense_growth") or {}).get("repeated_losses", 0) >= 2
            or (observation.get("defense_growth") or {}).get("critical_repair_units")
        )
        and {"gun-turret", "stone-wall", "firearm-magazine"} <= _names(observation.get("enabled_recipes"))
        and not any(j.get("capability") == "defense_hardening" for j in (*jobs, *queue_nodes))
    ):
        proposed.append(
            dict(
                id="auto_defense_hardening",
                capability="defense_hardening",
                parameters={},
                priority=86,
                depends_on=[],
                reason="protect critically damaged or repeatedly lost posts with mutually covering guns and open-rear walls",
            )
        )
    sweep = observation.get("pollution_sweep")
    if (
        sweep
        and "nest_sweep" in capabilities
        and len(proposed) < limit
        and {"piercing_ammo", "defense_perimeter"} <= succeeded
        and sweep.get("id") not in queued_ids
        and not any(j.get("capability") == "nest_sweep" and j.get("status") != "succeeded" for j in jobs)
        and not any(
            q.get("capability") == "nest_sweep" and q.get("status") in ("pending", "running", "waiting")
            for q in queue_nodes
        )
    ):
        proposed.append(sweep)
    proposed += produce_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    proposed += smelting_capacity_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    proposed += steel_capacity_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    proposed += radar_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    proposed += refinery_intake_nodes(jobs, queue_nodes, capabilities)[: max(0, limit - len(proposed))]
    proposed += sulfur_intake_nodes(jobs, queue_nodes, capabilities)[: max(0, limit - len(proposed))]
    proposed += acid_intake_nodes(jobs, queue_nodes, capabilities)[: max(0, limit - len(proposed))]
    proposed += brick_intake_nodes(jobs, queue_nodes, capabilities)[: max(0, limit - len(proposed))]
    from .early_start import early_ready
    from .supply_cell import supply_cell_nodes  # temporary hand-fed cell: build once, retire once

    proposed += supply_cell_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .throughput_growth import throughput_growth_nodes  # plate growth: critical class before the roadmap

    seen = list(queue_nodes) + proposed
    proposed += throughput_growth_nodes(jobs, seen, observation, capabilities, critical=True)[
        : max(0, limit - len(proposed))
    ]
    from .remote_smelting import remote_smelting_nodes  # a plate ore that cannot grow at home: the next patch

    proposed += remote_smelting_nodes(jobs, list(queue_nodes) + proposed, observation, capabilities)[
        : max(0, limit - len(proposed))
    ]
    from .bus_lane import bus_lane_nodes  # an item a consumer cannot get across the bus band: its bus lane

    proposed += bus_lane_nodes(jobs, list(queue_nodes) + proposed, observation, capabilities)[
        : max(0, limit - len(proposed))
    ]
    from .mine_trunk import mine_trunk_nodes  # patch bank grows in place when its trunk's taps outgrow it

    proposed += mine_trunk_nodes(jobs, list(queue_nodes) + proposed, observation, capabilities)[
        : max(0, limit - len(proposed))
    ]
    from .power_coal_tap import power_coal_tap_nodes  # boiler coal moves onto the coal trunk once

    proposed += power_coal_tap_nodes(jobs, list(queue_nodes) + proposed, observation, capabilities)[
        : max(0, limit - len(proposed))
    ]
    from .power_growth import power_growth_nodes  # one more steam stage while demand + known loads exceed it

    proposed += power_growth_nodes(jobs, list(queue_nodes) + proposed, observation, capabilities)[
        : max(0, limit - len(proposed))
    ]
    urgent = defense_urgency_nodes(jobs, queue_nodes, observation, capabilities, steps=steps)[
        : max(0, limit - len(proposed))
    ]
    proposed += urgent  # an expected attack pulls gun-turret research and the perimeter forward
    queued_ids |= {node["id"] for node in urgent}
    # Earlier saves commissioned two red assemblers. Extend only before
    # the blue block binds its inputs to the producer's published revision.
    red = "advanced_circuit_production"
    if (
        len(proposed) < limit
        and red in succeeded
        and red in capabilities
        and red in steps
        and not any(q.get("capability") == "chemical_science" for q in (*jobs, *queue_nodes))
        and all(
            q.get("status") in ("completed", "succeeded") and not q.get("parameters")
            for q in (*jobs, *queue_nodes)
            if q.get("capability") == red
        )
    ):
        proposed.append(
            dict(
                id="auto_grow_advanced_for_blue",
                capability=red,
                parameters=dict(steps[red].parameters),
                priority=20,
                depends_on=[],
                reason="extend the existing circuit row for four chemical science assemblers",
            )
        )
    engine_id = "auto_refit_blue_engines"
    if (
        observation.get("engine_upgrade") == 9
        and len(proposed) < limit
        and PRODUCE_CAPABILITY in capabilities
        and engine_id not in queued_ids
        # A failed source check has no bound layout. The offer independently
        # requires an absent chemical-science plan and a stocked engine outlet.
        and not any(
            q.get("capability") == "chemical_science" and q.get("status") != "blocked" for q in (*jobs, *queue_nodes)
        )
    ):
        proposed.append(
            dict(
                id=engine_id,
                capability=PRODUCE_CAPABILITY,
                parameters=dict(item="engine-unit", output="belt", rate_per_minute=9),
                priority=20,
                depends_on=[],
                reason="upgrade two buffered engine assemblers in place before blue science connects",
            )
        )
    for index, step in enumerate(roadmap):
        if len(proposed) >= limit:
            break
        node_id = NODE_PREFIX + step.id
        if step.capability == "chemical_science" and any(
            q.get("id") in ("auto_grow_advanced_for_blue", engine_id)
            and q.get("status") not in ("completed", "blocked", "failed")
            for q in (*queue_nodes, *proposed)
        ):
            continue
        if step.capability not in capabilities or progress.satisfied(step):
            continue
        if node_id in queued_ids or any(_same(node, step) for node in queue_nodes):
            continue
        if progress.in_flight(step) or progress.stalled(step):
            continue
        early = ""
        if (
            not set(capabilities[step.capability].get("requires", [])) <= succeeded
            or not all(
                progress.satisfied(steps[name])
                or (
                    step.id == "chemical_production_sulfur" and name == "water_distribution" and sulfur_feed_ready(jobs)
                )
                for name in step.after
            )
            or not _recipes_ready(step, capabilities, observation)
        ):
            # Early start (early_start.py): inputs planned, prerequisites in flight.
            early = early_ready(step, progress, steps, capabilities, observation, jobs)
            if early is None:
                continue
        if not _research_ready(step, observation) or _packs_unsupplied(step, observation, succeeded):
            continue
        if _natively_queued(step, observation) or not gate_ready(step, jobs, observation):
            continue
        if not _rocket_inputs_ready(step, observation):
            continue
        parameters, note = _sized_parameters(step, observation)
        note += early
        proposed.append(
            {
                "id": node_id,
                "capability": step.capability,
                "parameters": parameters,
                "priority": step.priority if step.priority is not None else TOP_PRIORITY - index,
                "depends_on": [],
                "reason": f"autopilot roadmap step {index + 1}/{len(roadmap)}: {step.id}{note}"[:300],
            }
        )
    proposed += throughput_growth_nodes(jobs, list(queue_nodes) + proposed, observation, capabilities, critical=False)[
        : max(0, limit - len(proposed))
    ]
    proposed += science_growth_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    proposed += defense_growth_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .freight_track import freight_nodes

    proposed += freight_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .starter_retirement import starter_retirement_nodes  # mine starter cells a permanent source replaced

    proposed += starter_retirement_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .wood_burner_feed import wood_burner_feed_nodes  # wood into the belt-fed boilers, once

    proposed += wood_burner_feed_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .trunk_return_feed import trunk_return_feed_nodes  # surplus back onto its patch trunk, once per trunk

    proposed += trunk_return_feed_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .head_rework import feed_head_rework_nodes  # a district bank head that limits growth, once per bank

    proposed += feed_head_rework_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .science_retirement import science_retirement_nodes  # obsolete startup science cell

    proposed += science_retirement_nodes(jobs, queue_nodes, observation, capabilities)[: max(0, limit - len(proposed))]
    from .capacity_planning import demand_driven

    if demand_driven() and district_waits_for_slot(jobs, [dict(n, status="ready") for n in proposed], capabilities):
        # The district proposed in this same pass: no plate capacity beside it (capacity_nodes).
        proposed = _without_plate_capacity(proposed)
    return proposed


def science_admission_priority(node, observation):
    """Rank a ready expansion again at dispatch, without persisting a transient shortage."""
    priority = node["priority"]
    if (
        priority != SCIENCE_GROWTH_PRIORITY
        or node["capability"] != SCIENCE_GROWTH_CAPABILITY
        or not node["id"].startswith(NODE_PREFIX + "science_growth_")
        or not observation.get("research")
    ):
        return priority
    params = node["parameters"]
    pack = params.get("pack")
    row = (observation.get("pack_growth") or {}).get(pack) if pack else observation.get("science_growth")
    if not row or not row.get("grow") or row.get("target_machines") != params.get("machines"):
        return priority
    if not pack and row.get("target_labs") != params.get("labs"):
        return priority
    evidence = row.get("evidence") or {}
    machines = evidence.get("machine_status") or []
    labs = evidence.get("lab_status") or []
    # jobs.summary sends entity counts to the supervisor. The power receipt
    # measures shortages before the detailed entity rows are discarded.
    power = observation.get("power_growth") or {}
    if not labs or not machines or power.get("brownout_share") != 0:
        return priority
    if params["machines"] > row.get("machines", params["machines"]):
        if "missing_science_packs" in labs and all(s == "working" for s in machines):
            return URGENT_DEFENSE_PRIORITY - 1
    elif not pack and params["labs"] > row.get("labs", params["labs"]) and all(s == "working" for s in labs):
        return URGENT_DEFENSE_PRIORITY - 1
    return priority


def science_growth_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """One ``science_growth`` node when a growth receipt grows a staged science block.

    The red block (receipt ``science_growth``, ``science_growth.growth_decision``:
    ``{labs, machines}``) first, then every other pack block (receipt ``pack_growth``,
    ``pack_growth.growth_decision``: ``{pack, machines}``). The decisions hold the
    evidence rule; here only: the capability exists, its ``requires`` succeeded, no
    growth node or job is open, and the same target has not stalled (blocked/failed).
    """
    if SCIENCE_GROWTH_CAPABILITY not in capabilities:
        return []
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[SCIENCE_GROWTH_CAPABILITY].get("requires", [])) <= succeeded:
        return []
    # The red block (labs and red machines) first, then every other pack block (pack_growth receipt).
    wanted = []
    row = observation.get("science_growth")
    if isinstance(row, Mapping) and row.get("grow"):
        labs, machines = row.get("target_labs"), row.get("target_machines")
        if type(labs) is int and type(machines) is int:
            wanted.append(({"labs": labs, "machines": machines}, f"{labs}_{machines}", row))
    packs = observation.get("pack_growth")
    for pack, pack_row in sorted(packs.items()) if isinstance(packs, Mapping) else ():
        machines = (pack_row or {}).get("target_machines")
        if isinstance(pack_row, Mapping) and pack_row.get("grow") and type(machines) is int:
            wanted.append(({"pack": pack, "machines": machines}, f"{pack}_{machines}", pack_row))
    for node in queue_nodes:
        if node.get("capability") == SCIENCE_GROWTH_CAPABILITY and node.get("status", "pending") in OPEN_NODE_STATUSES:
            return []
    for job in jobs:
        if job.get("capability") == SCIENCE_GROWTH_CAPABILITY and job.get("status") not in TERMINAL_STATUSES:
            return []
    for parameters, suffix, row in wanted:
        node = _science_growth_node(jobs, queue_nodes, parameters, suffix, row)
        if node is not None:
            return [node]
    return []


def _science_growth_node(jobs, queue_nodes, parameters, suffix, row) -> dict | None:
    """The node for one growth target, unless the same target stalled before or is queued."""
    target = (
        f"{parameters['labs']} labs, {parameters['machines']} machines"
        if "labs" in parameters
        else f"{parameters['machines']} {parameters['pack']} machines"
    )
    for job in jobs:
        if (
            job.get("capability") == SCIENCE_GROWTH_CAPABILITY
            and job.get("status") in STALLED_STATUSES
            and job.get("parameters") == parameters
        ):
            return None
    node_id = f"{NODE_PREFIX}science_growth_{suffix}"
    if node_id in {node.get("id") for node in queue_nodes}:
        return None
    return {
        "id": node_id,
        "capability": SCIENCE_GROWTH_CAPABILITY,
        "parameters": parameters,
        "priority": SCIENCE_GROWTH_PRIORITY,
        "depends_on": [],
        "reason": f"science growth to {target}: {row.get('reason', '')}"[:300],
    }


def sulfur_feed_ready(jobs):
    """Only the sulfur step can substitute an independently proved water outlet."""
    if any(
        j.get("capability") == "water_gathering"
        and j.get("status") == "succeeded"
        and j.get("parameters") == {"source_key": "sulfur-intake"}
        for j in jobs
    ):
        return True
    # A prospective branch may fail where the existing outlet can feed the
    # cell directly. ChemicalProduction still proves the complete live route.
    return any(
        j.get("capability") == "water_distribution"
        and j.get("status") == "blocked"
        and j.get("reason") == "water_header_complete_sulfur_preview_required"
        for j in jobs
    ) and any(
        j.get("capability") == "water_gathering" and j.get("status") == "succeeded" and not j.get("parameters")
        for j in jobs
    )


def brick_intake_nodes(jobs, queue_nodes, capabilities):
    """Only buy an independent intake after a real concrete placement failure."""
    if "water_gathering" not in capabilities or not any(
        j.get("capability") == "produce"
        and j.get("status") == "blocked"
        and (j.get("parameters") or {}).get("item") == "concrete"
        and (j.get("parameters") or {}).get("fluid_source") == "concrete-water"
        and j.get("reason") == "no_production_row_site_with_complete_connections"
        for j in jobs
    ):
        return []
    params = {"source_key": "brick-water"}
    if any(j.get("capability") == "water_gathering" and j.get("parameters") == params for j in (*jobs, *queue_nodes)):
        return []
    done = {j["capability"] for j in jobs if j.get("status") == "succeeded"}
    if not {"power", "brick_production", "water_gathering"} <= done:
        return []
    return [
        dict(
            id=NODE_PREFIX + "brick_intake",
            capability="water_gathering",
            parameters=params,
            priority=PRODUCE_PRIORITY,
            depends_on=[],
            reason="Find a shore on the brick side for the concrete line",
        )
    ]


def acid_intake_nodes(jobs, queue_nodes, capabilities):
    if "water_gathering" not in capabilities or not any(
        j.get("capability") == "fluid_product"
        and j.get("parameters") == {"product": "sulfuric-acid"}
        and j.get("status") == "blocked"
        and j.get("reason") in ("no_complete_resource_clear_fluid_product_site", "fluid_product_no_site_allocation")
        for j in jobs
    ):
        return []
    intakes = [j for j in (*jobs, *queue_nodes) if j.get("capability") == "water_gathering"]
    params = {"source_key": "acid-intake"}
    if any(j.get("parameters") == params for j in intakes) or not any(
        j.get("status") == "succeeded"
        and j.get("parameters") in ({"source_key": "refinery-water"}, {"source_key": "acid-water"})
        for j in intakes
    ):
        return []
    return [
        dict(
            id=NODE_PREFIX + "acid_intake",
            capability="water_gathering",
            parameters=params,
            priority=PRODUCE_PRIORITY,
            depends_on=[],
            reason="Supply remote sulfuric acid from a separate shore near refining",
        )
    ]


def sulfur_intake_nodes(jobs, queue_nodes, capabilities):
    if "water_gathering" not in capabilities or not any(
        j.get("capability") == "water_distribution"
        and j.get("status") == "blocked"
        and j.get("reason") == "water_header_terrain_obstruction"
        for j in jobs
    ):
        return []
    done = {j.get("capability") for j in jobs if j.get("status") == "succeeded"}
    if not {"gas_distribution", "power", "water_gathering"} <= done or "water_distribution" in done:
        return []
    params = {"source_key": "sulfur-intake"}
    if any(j.get("capability") == "water_gathering" and j.get("parameters") == params for j in (*jobs, *queue_nodes)):
        return []
    return [
        dict(
            id=NODE_PREFIX + "sulfur_intake",
            capability="water_gathering",
            parameters=params,
            priority=PRODUCE_PRIORITY,
            depends_on=[],
            reason="Find a separate shore near the sulfur gas outlet",
        )
    ]


def refinery_intake_nodes(jobs, queue_nodes, capabilities):
    """Try a separate intake near the remote crude field after ordinary siting fails."""
    if "water_gathering" not in capabilities or not any(
        j.get("capability") == "advanced_petroleum"
        and j.get("status") == "blocked"
        and j.get("reason")
        in (
            "advanced_no_clear_production_reservation",
            "advanced_no_whole_native_refinery_site",
            "advanced_no_site_allocation",
        )
        for j in jobs
    ):
        return []
    done = {
        (j.get("capability"), (j.get("parameters") or {}).get("source_key"))
        for j in jobs
        if j.get("status") == "succeeded"
    }
    if not {("oil_gathering", "advanced-crude"), ("water_gathering", "advanced-water"), ("power", None)} <= done:
        return []
    if any(c == "advanced_petroleum" for c, _ in done):
        return []
    params = {"source_key": "refinery-water"}
    if any(j.get("capability") == "water_gathering" and j.get("parameters") == params for j in (*jobs, *queue_nodes)):
        return []
    return [
        dict(
            id=NODE_PREFIX + "refinery_water",
            capability="water_gathering",
            parameters=params,
            priority=PRODUCE_PRIORITY,
            depends_on=[],
            reason="Shorten the refinery water route at the advanced crude field",
        )
    ]


def radar_nodes(jobs, queue_nodes, observation, capabilities):
    """Commission scanning once the defended base has steam expansion, then cover its footprint."""
    done = {j.get("capability") for j in jobs if j.get("status") == "succeeded"}
    if "steam_expansion" not in done or "radar" not in _names(observation.get("enabled_recipes")):
        return []
    for name in ("radar_network", "radar_coverage"):
        if name in done:
            continue
        if name not in capabilities or not set(capabilities[name]["requires"]) <= done:
            return []
        if any(row.get("capability") == name for row in (*jobs, *queue_nodes)):
            return []
        return [
            dict(
                id=NODE_PREFIX + name,
                capability=name,
                parameters={},
                priority=PRODUCE_PRIORITY,
                depends_on=[],
                reason="Commission powered radar visibility for the factory",
            )
        ]
    return []


def defense_growth_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """One ``defense_growth`` node when the observe receipt ``defense_growth`` wants more posts.

    The receipt (``defense_perimeter.growth_receipt``) compares the current
    risk's post target with the posts the policy holds. Here only: the
    capability exists, ``defense_perimeter`` succeeded, no growth node or job
    is open, the same target has not stalled. The node id carries a
    ``DEFENSE_GROWTH_PERIOD_TICKS`` bucket, so a target is re-evaluated
    periodically instead of once per map.
    """
    if DEFENSE_GROWTH_CAPABILITY not in capabilities:
        return []
    row = observation.get("defense_growth")
    if not isinstance(row, Mapping) or not row.get("grow"):
        return []
    posts = row.get("target_posts")
    tick = observation.get("tick")
    if type(posts) is not int or not 1 <= posts <= 16 or type(tick) is not int:
        return []
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[DEFENSE_GROWTH_CAPABILITY].get("requires", [])) <= succeeded:
        return []
    parameters = {"posts": posts}
    for node in queue_nodes:
        if node.get("capability") == DEFENSE_GROWTH_CAPABILITY and node.get("status", "pending") in OPEN_NODE_STATUSES:
            return []
    for job in jobs:
        if job.get("capability") != DEFENSE_GROWTH_CAPABILITY:
            continue
        if job.get("status") not in TERMINAL_STATUSES:
            return []
        if job.get("status") in STALLED_STATUSES and job.get("parameters") == parameters:
            return []
    node_id = f"{NODE_PREFIX}defense_growth_{posts}_{tick // DEFENSE_GROWTH_PERIOD_TICKS}"
    if node_id in {node.get("id") for node in queue_nodes}:
        return []
    return [
        {
            "id": node_id,
            "capability": DEFENSE_GROWTH_CAPABILITY,
            "parameters": parameters,
            "priority": DEFENSE_GROWTH_PRIORITY,
            "depends_on": [],
            "reason": f"defense growth to {posts} posts: {row.get('reason', '')}"[:300],
        }
    ]


# Roadmap steps an expected attack pulls forward (``defense_urgency_nodes``), and their priority:
# above every roadmap step, below need-driven capacity and produce rows.
URGENT_DEFENSE_STEPS = ("research_gun_turret", "defense_perimeter")
URGENT_DEFENSE_PRIORITY = TOP_PRIORITY + 10
URGENT_DEFENSE_LEVEL = 1
# A job stopped because its site needs turret coverage it cannot craft yet
# (``defense_perimeter.ensure_coverage``): the gun-turret research is due now.
TURRET_RECIPE_BLOCKS = frozenset({"native_gun_turret_and_normal_magazine_recipes_required"})
TURRET_DEMAND_STATUSES = frozenset({"blocked", "waiting", "running", "paused"})


def turret_demand(jobs) -> list[str]:
    """Capabilities of the jobs that stopped on missing turret recipes (``TURRET_RECIPE_BLOCKS``)."""
    return sorted(
        {
            str(job.get("capability"))
            for job in jobs
            if job.get("status") in TURRET_DEMAND_STATUSES and str(job.get("reason") or "") in TURRET_RECIPE_BLOCKS
        }
    )


def defense_urgency_nodes(jobs, queue_nodes, observation, capabilities, *, steps=None) -> list[dict]:
    """The gun-turret research, then ``defense_perimeter``, ahead of their roadmap ``after`` steps.

    Rule: the observe-time risk (``adaptive_defense_risk``, ``defense_policy.assess_risk``)
    is at least ``URGENT_DEFENSE_LEVEL``: enemies near a producer, a recently damaged
    producer, a charted nest inside the pollution cloud or a moving enemy group
    (``attack_sources``). Without that the roadmap order stands (the steps wait for
    logistic science and steam expansion). One node at a time, the same node ids
    as the roadmap's, so the roadmap never proposes them twice.

    A job stopped on missing turret recipes (``turret_demand``: a growth outpost whose site has
    enemies within the quiet radius) pulls only the gun-turret research forward, without a risk
    level: fleets aud-1114-0752/0841 left such outposts and material banks blocked from ~24 min
    while the research waited for its roadmap place (queued at 42.8 min).
    """
    jobs = list(jobs)
    risk = observation.get("adaptive_defense_risk")
    level = risk.get("level") if isinstance(risk, Mapping) else None
    urgent_steps = URGENT_DEFENSE_STEPS
    if type(level) is not int or level < URGENT_DEFENSE_LEVEL:
        demand = turret_demand(jobs)
        if not demand:
            return []
        urgent_steps = URGENT_DEFENSE_STEPS[:1]
        risk = {"risk": "turret demand", "sizing": "jobs need turret coverage: " + ", ".join(demand)}
    progress = _Progress(tuple(jobs), frozenset(_names(observation.get("technologies"))))
    succeeded = progress.succeeded_capabilities
    queued_ids = {node.get("id") for node in queue_nodes}
    steps = steps if steps is not None else _by_id(roadmap_for(observation))
    for step_id in urgent_steps:
        step = steps.get(step_id)
        if step is None or step.capability not in capabilities:
            return []
        if progress.satisfied(step):
            continue
        node_id = NODE_PREFIX + step.id
        if node_id in queued_ids or any(_same(node, step) for node in queue_nodes):
            return []
        if progress.in_flight(step) or progress.stalled(step) or _natively_queued(step, observation):
            return []
        if not set(capabilities[step.capability].get("requires", [])) <= succeeded:
            return []
        if not _research_ready(step, observation) or not _recipes_ready(step, capabilities, observation):
            return []
        return [
            {
                "id": node_id,
                "capability": step.capability,
                "parameters": dict(step.parameters),
                "priority": URGENT_DEFENSE_PRIORITY,
                "depends_on": [],
                "reason": f"defense urgency ({risk.get('risk')}): {str(risk.get('sizing', ''))[:200]}"[:300],
            }
        ]
    return []


def _upcoming(jobs, researched: Iterable[str], horizon: int) -> list[Step]:
    """The next ``horizon`` roadmap steps that are not satisfied yet."""
    progress = _Progress(tuple(jobs), frozenset(researched))
    return [step for step in ROADMAP if not progress.satisfied(step)][:horizon]


def _product_amount(recipe: Mapping, item: str) -> float:
    """Items of ``item`` one craft of ``recipe`` yields (expected amount, default 1)."""
    for product in recipe.get("products") or ():
        if not isinstance(product, Mapping) or product.get("name") != item:
            continue
        amount = product.get("amount")
        if not isinstance(amount, (int, float)):
            low, high = product.get("amount_min"), product.get("amount_max")
            amount = (low + high) / 2 if isinstance(low, (int, float)) and isinstance(high, (int, float)) else 1
        probability = product.get("probability", 1)
        probability = probability if isinstance(probability, (int, float)) else 1
        if amount * probability > 0:
            return float(amount * probability)
    return 1.0


def raw_cost(catalog, items: Mapping[str, float]) -> dict[str, float]:
    """Raw plates/coal/stone/wood for ``items`` by recursive expansion of catalog recipes.

    Fractional crafts are kept (an estimate, not a crafting plan); fluids and
    items with no recipe are dropped; a dependency cycle stops at depth 24.
    """
    cost: dict[str, float] = {}

    def expand(item: str, count: float, depth: int) -> None:
        if count <= 0:
            return
        if item in RAW_ITEMS:
            cost[item] = cost.get(item, 0.0) + count
            return
        if depth > 24:
            return
        recipe = catalog.recipe_for_product(item)
        if not recipe:
            return
        crafts = count / _product_amount(recipe, item)
        for ingredient in recipe.get("ingredients") or ():
            if not isinstance(ingredient, Mapping) or ingredient.get("type", "item") != "item":
                continue
            amount = ingredient.get("amount")
            if isinstance(amount, (int, float)) and not isinstance(amount, bool):
                expand(ingredient["name"], amount * crafts, depth + 1)

    for name, count in items.items():
        if isinstance(count, (int, float)) and not isinstance(count, bool):
            expand(name, float(count), 0)
    return cost


def _research_items(catalog, step: Step) -> dict[str, float]:
    """Science packs of a research step: ``unit_count`` x each ingredient amount."""
    if step.capability not in RESEARCH_CAPABILITIES or "technology" not in step.parameters:
        return {}
    technology = (getattr(catalog, "technologies", None) or {}).get(step.parameters["technology"])
    if not isinstance(technology, Mapping):
        return {}
    units = technology.get("unit_count")
    if not isinstance(units, (int, float)) or isinstance(units, bool):
        return {}
    packs: dict[str, float] = {}
    for ingredient in technology.get("ingredients") or ():
        if isinstance(ingredient, Mapping) and isinstance(ingredient.get("amount"), (int, float)):
            name = ingredient.get("name")
            packs[name] = packs.get(name, 0.0) + units * ingredient["amount"]
    return packs


# Roadmap steps whose material bill counts as upcoming demand for capacity
# decisions. With 4, the first steps (power, two researches, electric coal)
# hid the outposts and the smelting district (hundreds of belts) until they
# were next, so plate capacity grew too late (user rule: think 3-4 steps
# beyond the current one; the heavy steps are 6-9 at the start).
LOOKAHEAD_STEPS = 8


def lookahead_demand(catalog, jobs, observation, *, horizon=LOOKAHEAD_STEPS) -> dict[str, float]:
    """Raw items the next ``horizon`` unsatisfied roadmap steps will need.

    Research steps add ``unit_count`` x pack raw cost; steps with ``builds``
    add the raw cost of that hardware, steps without them the bill their
    capability's plan fixes (``step_bill``, ``PLAN_BILLS``). Stock is not
    subtracted (the supply ``shortfall`` covers the current bill). Other steps
    add nothing, so stages past the early game are under-estimated. Steps already
    in flight are included and may overlap their saved construction bill.
    """
    researched = _names((observation or {}).get("technologies"))
    items: dict[str, float] = {}
    for step in _upcoming(jobs, researched, horizon):
        for name, count in _research_items(catalog, step).items():
            items[name] = items.get(name, 0.0) + count
        for name, count in step_bill(catalog, step).items():
            items[name] = items.get(name, 0.0) + count
    return {name: round(amount, 3) for name, amount in raw_cost(catalog, items).items()}


# The roadmap step whose success retires the starter plate cells: iron-ore and copper-ore
# need smelting_district AND planned_main_bus (starter_retirement.PERMANENT_SOURCES).
RETIREMENT_STEP_ID = "main_bus"
# The step that ends a new starter plate cell's useful life: once the district smelts the
# outposts' ore the burner cells' plates are no longer the bottleneck (aud-1114-0703: the
# last iron cell finished at a median 19.5 min, in 5/12 runs after 25 min, around the
# district's own completion). A new plate cell's payback horizon ends here.
DISTRICT_STEP_ID = "smelting_district"


def _technology_seconds(catalog, technology: str) -> float:
    """Lab seconds of ``technology`` on one lab at speed 1 (``unit_count`` x ``unit_energy`` ticks / 60)."""
    row = (getattr(catalog, "technologies", None) or {}).get(technology)
    if not isinstance(row, Mapping):
        return 0.0
    units, energy = row.get("unit_count"), row.get("unit_energy")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (units, energy)):
        return 0.0
    return max(0.0, float(units) * float(energy) / 60.0)


def retirement_demand(catalog, jobs, observation) -> dict:
    """What the starter plate cells still deliver before they retire, and the research gate.

    ``items``: raw cost of every unsatisfied on-path roadmap step up to and including
    ``RETIREMENT_STEP_ID`` (fixed-priority steps are off the path, e.g. ``power_coal_feed``,
    held until the district and bus exist). Not limited by ``LOOKAHEAD_STEPS``: the
    starter cells serve exactly this bill, and with 8 steps the bus (and at 10 min the
    district's hundreds of belts) fell outside the lookahead, so 6 cells looked like
    enough (aud-1114-0436: lookahead 534 iron at 9.9 min, on-path bill ~1935). A step
    with an open job is left out: its published plan is in the construction bill
    (``shortfall``). Research steps add their packs, the running one only its
    remaining share (``research_progress``).
    ``gate_seconds``: lab-time lower bound of that research on the built labs (at least
    one): the bill cannot complete before it however many plates there are.
    ``district``: the same two numbers (``items``, ``gate_seconds``) for the steps up to
    and including ``DISTRICT_STEP_ID``, the horizon of a new plate cell's payback
    (``capacity_planning._payback``); absent once the district step is satisfied.
    """
    observation = observation or {}
    researched = _names(observation.get("technologies"))
    progress = _Progress(tuple(jobs), frozenset(researched))
    current = observation.get("research")
    done = observation.get("research_progress")
    done = float(done) if isinstance(done, (int, float)) and not isinstance(done, bool) else 0.0
    entities = observation.get("entities") or ()
    if isinstance(entities, Mapping):  # the job summary counts entities by name
        labs = entities.get("lab") if isinstance(entities.get("lab"), int) else 0
    else:
        labs = sum(1 for e in entities if isinstance(e, Mapping) and e.get("name") == "lab")
    items: dict[str, float] = {}
    lab_seconds = 0.0
    steps: list[str] = []
    district = None
    for step in ROADMAP:
        if not progress.satisfied(step) and step.priority is None:
            technology = step.parameters.get("technology") or STEP_TECHNOLOGY.get(step.capability)
            if technology and technology not in researched:
                share = max(0.0, 1.0 - done) if technology == current else 1.0
                lab_seconds += share * _technology_seconds(catalog, technology)
                row = (getattr(catalog, "technologies", None) or {}).get(technology)
                units = row.get("unit_count") if isinstance(row, Mapping) else None
                if isinstance(units, (int, float)) and not isinstance(units, bool):
                    for ingredient in row.get("ingredients") or ():
                        if isinstance(ingredient, Mapping) and isinstance(ingredient.get("amount"), (int, float)):
                            name = ingredient.get("name")
                            items[name] = items.get(name, 0.0) + share * units * ingredient["amount"]
            if not progress.in_flight(step):
                for name, count in step_bill(catalog, step).items():
                    items[name] = items.get(name, 0.0) + count
            steps.append(step.id)
            if step.id == DISTRICT_STEP_ID:
                district = {
                    "items": {name: round(amount, 3) for name, amount in raw_cost(catalog, items).items()},
                    "gate_seconds": round(lab_seconds / max(1, labs), 1),
                    "steps": list(steps),
                }
        if step.id == RETIREMENT_STEP_ID:
            break
    result = {
        "items": {name: round(amount, 3) for name, amount in raw_cost(catalog, items).items()},
        "gate_seconds": round(lab_seconds / max(1, labs), 1),
        "labs": labs,
        "steps": steps,
    }
    if district is not None:
        result["district"] = district
    return result


def _green_cluster_bill(catalog) -> dict[str, float]:
    """The logistic science unit ``green_science.green_cluster`` places (its taps and lab route are map-dependent)."""
    from .green_science import green_cluster

    return dict(Counter(e["name"] for e in green_cluster(catalog, (0.5, 0.5))["entities"]))


def _steam_pair_bill(catalog) -> dict[str, float]:
    """The next ``steam_bank`` pair (boiler, two engines, stub, poles) plus its own paired coal bank."""
    from .core.factory_templates import build_template

    bill = Counter(e["name"] for e in build_template("steam_bank")["entities"])
    bill.update(MINING_OUTPOST_BUILDS)
    return dict(bill)


# Steps without ``builds`` whose main hardware is fixed by the capability's own plan
# template (computed from the catalog, so it follows the template). Not derived (the
# plan depends on the map or the threat): defense_perimeter, dedicated_materials,
# steel/brick blocks, oil, chemical and later steps.
PLAN_BILLS = {"logistic_science": _green_cluster_bill, "steam_expansion": _steam_pair_bill}


def step_bill(catalog, step: Step) -> Mapping[str, float]:
    """``step.builds``, else the bill ``PLAN_BILLS`` derives from the capability's plan, else nothing."""
    if step.builds:
        return step.builds
    derive = PLAN_BILLS.get(step.capability)
    if derive is None:
        return {}
    try:
        return derive(catalog)
    except Exception:  # a demand estimate never breaks the lookahead (a test catalog lacks the recipe tree)
        return {}


def roadmap_wanted_recipes(jobs, capabilities, *, horizon=6) -> list[str]:
    """``native_recipes`` of the next ``horizon`` unsatisfied steps, in roadmap order, without repeats."""
    recipes: list[str] = []
    for step in _upcoming(jobs, (), horizon):
        recipes.extend(capabilities.get(step.capability, {}).get("native_recipes", []))
    return list(dict.fromkeys(recipes))


# Research a step performs without naming it in its parameters. Without this
# the research-capacity decision saw only the current technology and judged a
# second lab or science machine "not worth it" although logistics came next.
STEP_TECHNOLOGY = {"bootstrap_logistics": "logistics"}


def roadmap_wanted_technologies(jobs, technologies_researched, *, horizon=6) -> list[str]:
    """Technologies named by the next ``horizon`` unsatisfied steps, in roadmap order."""
    steps = _upcoming(jobs, _names(technologies_researched), horizon)
    names = [step.parameters.get("technology") or STEP_TECHNOLOGY.get(step.capability) for step in steps]
    return [name for name in names if name]


def bulk_item_demand(catalog, jobs, observation, *, horizon=4) -> dict[str, dict]:
    """Finished construction items the next ``horizon`` unsatisfied steps place.

    ``{item: {"count": n, "raw_per_item": {plate: amount}}}`` from
    ``Step.builds``; raw items (plates, coal, stone, wood) are left out, and
    so is an item without a catalog recipe. ``raw_per_item`` is the
    recursive raw cost of one item (``raw_cost``). Steps without ``builds``
    add nothing, so later stages are under-estimated.
    """
    researched = _names((observation or {}).get("technologies"))
    counts: dict[str, float] = {}
    for step in _upcoming(jobs, researched, horizon):
        for name, count in (step.builds or {}).items():
            if name in RAW_ITEMS or isinstance(count, bool) or not isinstance(count, (int, float)):
                continue
            counts[name] = counts.get(name, 0.0) + float(count)
    demand = {}
    for name, count in counts.items():
        if not catalog.recipe_for_product(name):
            continue
        raw = raw_cost(catalog, {name: 1})
        demand[name] = {"count": round(count, 3), "raw_per_item": {k: round(v, 4) for k, v in raw.items()}}
    return demand


SMELTING_CAPACITY = "smelting_capacity"
SMELTING_CAPACITY_PRIORITY = PRODUCE_PRIORITY - 1
# Grow a district bank once bus taps claim this share of its nominal plates,
# to the claims times SMELTING_HEADROOM (capped by the bank's reserved slots
# and the connected ore).
SMELTING_GROW_AT = 0.8
SMELTING_HEADROOM = 1.25


def smelting_capacity_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """``smelting_capacity`` nodes when bus taps claim most of a district bank's plates.

    Reads the receipt's ``smelting_throughput_bounds`` rows (``diagnostics``):
    ``nominal_capacity_per_minute``, ``full_bank_capacity_per_minute`` (all
    reserved slots built), ``claimed_bus_demand_per_minute`` (declared tap
    demand) and ``connected_nominal_ore_supply``. One open or stalled
    ``smelting_capacity`` row per resource at a time; a full bank proposes
    nothing (the next step is another bank, see ``smelting_site``).
    """
    if SMELTING_CAPACITY not in capabilities:
        return []
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[SMELTING_CAPACITY].get("requires", [])) <= succeeded:
        return []
    bounds = observation.get("smelting_throughput_bounds")
    rows = bounds.get("banks") if isinstance(bounds, Mapping) else None
    nodes = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        resource = row.get("resource")
        values = [
            row.get(k)
            for k in (
                "nominal_capacity_per_minute",
                "full_bank_capacity_per_minute",
                "claimed_bus_demand_per_minute",
                "connected_nominal_ore_supply",
            )
        ]
        if resource not in ("iron-ore", "copper-ore") or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) for v in values
        ):
            continue
        nominal, full, claimed, ore = (float(v) for v in values)
        if nominal <= 0 or claimed < nominal * SMELTING_GROW_AT or nominal >= full:
            continue
        target = round(min(full, ore, claimed * SMELTING_HEADROOM, 450.0), 1)
        if target <= nominal:
            continue

        def covers(r):
            parameters = r.get("parameters")
            if r.get("capability") != SMELTING_CAPACITY or not isinstance(parameters, Mapping):
                return False
            if parameters.get("resource") != resource:
                return False
            rate = parameters.get("rate_per_minute")
            done = isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate >= target
            return r.get("status") not in ("succeeded", "completed") or done

        busy = any(covers(r) for r in list(jobs) + list(queue_nodes))
        if busy:
            continue
        nodes.append(
            {
                "id": f"{NODE_PREFIX}smelting_capacity_{resource}_{int(target)}",
                "capability": SMELTING_CAPACITY,
                "parameters": {"resource": resource, "rate_per_minute": target},
                "priority": SMELTING_CAPACITY_PRIORITY,
                "depends_on": [],
                "reason": (
                    f"bus taps claim {claimed:g}/min of {row.get('product')}, bank nominal {nominal:g}/min; "
                    f"grow in reserved slots to {target:g}/min (bank full at {full:g})"
                )[:300],
            }
        )
    return nodes


STEEL_CAPACITY = "steel_capacity"


def steel_capacity_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """``steel_capacity`` nodes when consumers claim most of the planned steel block's output.

    Same trigger as ``smelting_capacity_nodes``: reads the receipt's
    ``furnace_block_claims`` (``planned_furnaces.furnace_block_claims``: built
    and full nameplate, declared demand on the product port); grows when the
    claims reach ``SMELTING_GROW_AT`` of the built rate, to the claims times
    ``SMELTING_HEADROOM`` capped by the reserved slots. One open or stalled
    row at a time; a full block proposes nothing.
    """
    if STEEL_CAPACITY not in capabilities:
        return []
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[STEEL_CAPACITY].get("requires", [])) <= succeeded:
        return []
    claims = observation.get("furnace_block_claims")
    rows = claims.get("blocks") if isinstance(claims, Mapping) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping) or row.get("kind") != "steel":
            continue
        values = [
            row.get(k)
            for k in ("nominal_capacity_per_minute", "full_block_capacity_per_minute", "claimed_port_demand_per_minute")
        ]
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
            continue
        nominal, full, claimed = (float(v) for v in values)
        if nominal <= 0 or nominal >= full:
            continue
        # Declared port claims miss downstream starvation. Allow one step after a
        # full fresh observation window at capacity, even with low declared demand.
        planned = row.get("planned_port_demand_per_minute")
        demand = max(claimed, planned) if type(planned) in (int, float) and math.isfinite(planned) else claimed
        audit = observation.get("bottlenecks")
        for b in (audit.get("bottlenecks") or ()) if isinstance(audit, Mapping) else ():
            if (b.get("block"), b.get("item"), b.get("kind")) != ("steel_production", "steel-plate", "at_capacity"):
                continue
            evidence = b.get("evidence") or {}
            seconds = evidence.get("window_seconds", 0)
            if not b.get("consumers") or seconds < 60 or evidence.get("samples", 0) < 3:
                continue
            if any(
                j.get("capability") == STEEL_CAPACITY
                and observation.get("tick", 0) - j.get("last_tick", 0) < 60 * seconds
                for j in jobs
            ):
                continue
            demand = max(demand, nominal)
        if demand < nominal * SMELTING_GROW_AT:
            continue
        target = round(min(full, demand * SMELTING_HEADROOM), 1)
        if target <= nominal:
            continue

        def covers(r):
            parameters = r.get("parameters")
            if r.get("capability") != STEEL_CAPACITY or not isinstance(parameters, Mapping):
                return False
            rate = parameters.get("rate_per_minute")
            done = isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate >= target
            return r.get("status") not in ("succeeded", "completed") or done

        if any(covers(r) for r in list(jobs) + list(queue_nodes)):
            continue
        return [
            {
                "id": f"{NODE_PREFIX}steel_capacity_{int(target)}",
                "capability": STEEL_CAPACITY,
                "parameters": {"rate_per_minute": target},
                "priority": SMELTING_CAPACITY_PRIORITY,
                "depends_on": [],
                "reason": (
                    f"steel demand {demand:g}/min (claimed {claimed:g}), block nominal {nominal:g}/min; "
                    f"grow in reserved slots to {target:g}/min (block full at {full:g})"
                )[:300],
            }
        ]
    return []


def _net_rate(observation: Mapping, item: str) -> float | None:
    supply = observation.get("resource_supply_options")
    row = supply.get(item) if isinstance(supply, Mapping) else None
    evidence = row.get("evidence") if isinstance(row, Mapping) else None
    value = evidence.get("net_per_minute") if isinstance(evidence, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _produce_taken(item: str, jobs, queue_nodes) -> bool:
    """Any produce node or job for ``item`` exists (open, done, or stalled for the planner)."""
    for row in list(jobs) + list(queue_nodes):
        if row.get("capability") != PRODUCE_CAPABILITY:
            continue
        parameters = row.get("parameters")
        if isinstance(parameters, Mapping) and parameters.get("item") == item:
            return True
    return False


def _belt_upgrade_node(jobs, queue_nodes, observation):
    offer = observation.get("belt_upgrade")
    if not offer:
        return []
    item = "transport-belt"
    rate = offer["rate"]
    completed = False
    for row in [*jobs, *queue_nodes]:
        params = row.get("parameters") or {}
        if row.get("capability") != PRODUCE_CAPABILITY or params.get("item") != item or params.get("output") == "belt":
            continue
        if row.get("status") not in ("succeeded", "completed") or params.get("rate_per_minute", 0) >= rate:
            return []
        completed = True
    if not completed:
        return []
    return [
        dict(
            id=f"{NODE_PREFIX}produce_transport-belt_{rate}",
            capability=PRODUCE_CAPABILITY,
            parameters=dict(item=item, rate_per_minute=rate),
            priority=PRODUCE_PRIORITY,
            depends_on=[],
            reason=f"{offer['remaining']} belts left, {offer['measured']}/min measured, refit saves {offer['saved_seconds']}s",
        )
    ]


def produce_nodes(jobs, queue_nodes, observation, capabilities) -> list[dict]:
    """Queue nodes for machine-made construction stock (``produce``).

    Reads the receipt's ``bulk_item_demand`` (``bulk_item_demand``) and the
    plate ``net_per_minute`` of ``resource_supply_options`` (the evidence
    ``capacity_planning`` uses). An item is proposed when the next steps place
    more than ``BULK_THRESHOLD`` of it, ``produce`` prerequisites succeeded and
    no produce job or node for it exists. Rate: the need over
    ``COVER_MINUTES``, capped so each plate's per-item cost stays within that
    plate's measured net production (unmeasured or non-positive net: no node,
    a row would only starve), and within ``(PRODUCE_MIN_RATE, PRODUCE_MAX_RATE]``.
    Largest need first.
    """
    if PRODUCE_CAPABILITY not in capabilities:
        return []
    succeeded = {job.get("capability") for job in jobs if job.get("status") == "succeeded"}
    if not set(capabilities[PRODUCE_CAPABILITY].get("requires", [])) <= succeeded:
        return []
    demand = observation.get("bulk_item_demand")
    if not isinstance(demand, Mapping):
        return []
    nodes = _belt_upgrade_node(jobs, queue_nodes, observation)
    ranked = sorted(demand.items(), key=lambda row: (-float((row[1] or {}).get("count", 0) or 0), row[0]))
    for item, row in ranked:
        count = row.get("count") if isinstance(row, Mapping) else None
        raw = row.get("raw_per_item") if isinstance(row, Mapping) else None
        if isinstance(count, bool) or not isinstance(count, (int, float)) or count <= BULK_THRESHOLD:
            continue
        if not isinstance(raw, Mapping) or not raw or _produce_taken(item, jobs, queue_nodes):
            continue
        # A row whose plate has no belt source yet (no published bus lane, no free board
        # port) would only block production_row_input_source_missing; it is proposed once a
        # source exists (all-1113-2107: 6 rows in 3 runs blocked for the rest of the run).
        sources = observation.get("produce_plate_sources")
        if isinstance(sources, Mapping) and any(sources.get(plate) is False for plate in raw):
            continue
        rate = count / COVER_MINUTES
        caps = []
        for plate, per_item in raw.items():
            net = _net_rate(observation, plate)
            if net is None or net <= 0 or not isinstance(per_item, (int, float)) or per_item <= 0:
                caps = None
                break
            caps.append(net / per_item)
        if caps is None:
            continue
        rate = round(min([rate, PRODUCE_MAX_RATE] + caps), 1)
        if rate < PRODUCE_MIN_RATE:
            continue
        nodes.append(
            {
                "id": f"{NODE_PREFIX}produce_{item}",
                "capability": PRODUCE_CAPABILITY,
                "parameters": {"item": item, "rate_per_minute": rate},
                "priority": PRODUCE_PRIORITY,
                "depends_on": [],
                "reason": (
                    f"next steps place {count:g} {item}; machine stock at {rate}/min covers it in "
                    f"{count / rate:.1f} min within measured plate net production"
                )[:300],
            }
        )
    return nodes
