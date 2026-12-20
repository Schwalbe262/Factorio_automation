"""The remedy ladder: what a blocked planning failure tries before it may stay blocked.

A spatial planner that finds no plan blocks its job with a ``needs`` record
(``plan_needs``). The supervisor (``Supervisor._remedy_ladder``) then walks this
ladder for the job, one rung per check, in a fixed order (rules, not a model):

``replan``  the same request again: neighbours, trees, the budget changed the answer;
``layout``  another layout candidate of the same block (other form, other port side);
``site``    another site / a longer connection (long-route fallback, detour);
``relax``   the planner's declared soft-constraint relaxations (growth, turn caps, margins);
``clear``   remove what is in the way when it is ours and cheap (paid, guarded): today the
            faulty part of a built block (``CLEAR_REBUILD``, ``built_block_repair``);
``shrink``  a smaller request now (fewer drills, a lower rate), growth later.

Every rung is a set of *options* the planner reads while it plans
(``option(name, default)``; set with ``applied(options)`` around the step by
``jobs._advance_job`` from ``job["remedy"]``). Before a rung is used the
supervisor re-plans read-only with those options (``what_if``: the post-mortem
dry run in a sandbox, nothing sent to the world, bounded planning budget) and
retries the job with the rung only when the dry run yields a plan, so retries
are not burned.

Bounds (``choose``): each rung at most once per distinct ``needs`` signature;
``replan`` again only when published facts changed or a recheck period passed
(the caller decides); a rung that spends more actor time than waiting for a
known unblock event (``needs["wait_seconds"]``) is skipped (wait-vs-spend), and
so is a rung that spends an item the critical path claims. Unknown action
outcomes are never touched: a job with ``pending_action`` or an unknown outcome
is not on the ladder (``eligible``). When every rung is spent the job stays
blocked with ``needs["change"]`` and ``next_remedy`` names the fact it waits for.

A planner declares its rungs in ``RELAXATIONS`` (docs/v2/ADDING_A_CAPABILITY.md).
"""

from __future__ import annotations

import contextlib
import contextvars
from dataclasses import dataclass, field
import json
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Mapping

from . import plan_needs

LADDER = ("replan", "layout", "site", "relax", "clear", "shrink")
WHAT_IF_SECONDS = 30.0  # planning budget of one what-if (postmortem uses 90 s for a full sweep)
# Hard maxima of the shared route relaxation (``route_relax`` option, transport.plan_connection).
ROUTE_RELAX = {
    0: {"long_route_distance": None, "long_route_turns": None, "max_detour_ratio": None},
    1: {"long_route_distance": 48, "long_route_turns": 12, "max_detour_ratio": 1.6},
    2: {"long_route_distance": 16, "long_route_turns": 14, "max_detour_ratio": 2.0},
}

_ACTIVE: contextvars.ContextVar[Mapping] = contextvars.ContextVar("remedy_options", default={})


@dataclass(frozen=True)
class Rung:
    """One remedy: ``options`` the planner reads, the needs kinds it addresses (empty: any)."""

    name: str
    kind: str
    options: Mapping = field(default_factory=dict)
    kinds: tuple = ()
    cost_seconds: float = 0.0  # actor seconds it spends beyond planning (clear: mining + rebuild)
    items: Mapping = field(default_factory=dict)  # items it spends (critical-path claims)
    note: str = ""

    def to_dict(self) -> dict:
        return {"rung": self.name, "kind": self.kind, "options": dict(self.options), "note": self.note}


REPLAN = Rung("replan", "replan", note="same request; facts changed")
ROUTE_RELAX_1 = Rung(
    "site:longer_connection",
    "site",
    {"route_relax": 1},
    kinds=("route", "site", "tap", "plan"),
    note="sites with a longer connection: long-route fallback from 48 tiles, 12 turns, detour 1.6",
)
ROUTE_RELAX_2 = Rung(
    "relax:route_turns_max",
    "relax",
    {"route_relax": 2},
    kinds=("route", "site", "tap", "plan"),
    note="turn/detour caps at their hard maximum: fallback from 16 tiles, 14 turns, detour 2.0",
)
ROUTE_WAYPOINTS = Rung(
    "relax:waypoint_route",
    "relax",
    {"route_relax": 2, "route_waypoints": True},
    kinds=("route", "site", "tap", "plan"),
    note="a cross-base route as two legs through a waypoint (transport.waypoint_connection)",
)
SITE_MORE_BLOCKS = Rung(
    "site:more_blocks",
    "site",
    {"block_site_candidates": 12},  # block_sites.CANDIDATES_MAX
    kinds=("site", "tap", "route", "preflight", "power", "plan"),
    note="probe up to twelve district blocks for a fixed production or science layout",
)

CLEAR_REBUILD = Rung(
    "clear:rebuild_faulty_part",
    "clear",
    {"repair_built_block": True},  # built_block_repair.OPTION
    kinds=("built",),
    cost_seconds=60.0,  # mining and rebuilding a short pipe or belt run
    note="mine the faulty part of a built block (guarded) and rebuild it from a republished plan",
)
# Capabilities whose built block can be diagnosed and repaired (built_block_repair). They have no
# pure planner: a ``built`` fault is found on the live block, so the what-if answers no_pure_planner
# and the rung is applied by retry (Supervisor._remedy_ladder admits them for ``built`` needs).
REPAIRABLE = frozenset({"power"})

# Declared per planner (ADDING_A_CAPABILITY.md: every new planner declares its relaxations).
RELAXATIONS: dict[str, tuple[Rung, ...]] = {
    "power": (CLEAR_REBUILD,),
    # electric_mining.ElectricCoal.plan; a dead plant after the cutover is a resumed step (replan):
    # its answer is the dead_plant_restart fill. The footprint is fixed (same drop belt), so the
    # site rung widens only the pole goal; the clear rung moves a pole of ours out of the footprint.
    "electric_coal": (
        Rung(
            "site:electric_coal_power_ring",
            "site",
            {"electric_coal_power_ring": True},  # electric_mining.POWER_RING_OPTION
            kinds=("power",),
            note="the legacy coal cell tries every pole goal around the electric footprint, not one",
        ),
        Rung(
            "clear:relocate_footprint_pole",
            "clear",
            {"electric_coal_relocate_pole": True},  # electric_mining.RELOCATE_POLE_OPTION
            kinds=("preflight",),
            cost_seconds=60.0,  # a short replacement pole chain, verified, then one guarded mine
            note="a pole of ours in the electric coal footprint relocated (pole_relocation) before the cutover",
        ),
    ),
    "logistic_science": (
        Rung("layout:next_form", "layout", {"layout_rotate": 1}, note="the other green form (cluster/split) first"),
        SITE_MORE_BLOCKS,
        ROUTE_RELAX_1,
        ROUTE_RELAX_2,
    ),
    "mining_outpost": (
        Rung(
            "shrink:half_drills",
            "shrink",
            {"count_scale": 0.5},
            kinds=("bank",),
            note="half the drills now, grow later",
        ),
        Rung("shrink:two_drills", "shrink", {"count_max": 2}, kinds=("bank",), note="one drill pair now, grow later"),
    ),
    "dedicated_materials": (ROUTE_RELAX_1,),
    # Pack block growth builds slots its frame reserved: no route or site to relax. A slot that meets
    # something (preflight) is re-planned once the blocker moved (replan); no slot left is the next unit
    # (pack_growth next_step), never a relaxation.
    "science_growth": (),
    "produce": (
        Rung("layout:next_variant", "layout", {"layout_rotate": 1}, note="the next ranked row layout first"),
        ROUTE_RELAX_1,
        ROUTE_RELAX_2,
    ),
    # planned_products: engines and magazines are produce rows on a planned world.
    "engine_production": (
        Rung("layout:next_variant", "layout", {"layout_rotate": 1}, note="the next ranked row layout first"),
        ROUTE_RELAX_1,
        ROUTE_RELAX_2,
    ),
    "ammo_production": (
        Rung("layout:next_variant", "layout", {"layout_rotate": 1}, note="the next ranked row layout first"),
        ROUTE_RELAX_1,
        ROUTE_RELAX_2,
    ),
    "steam_expansion": (
        Rung(
            "site:wider_steam_search",
            "site",
            {"steam_fallback_sites": 12, "steam_water_run_max": 64, "route_relax": 2},
            kinds=("site",),
            note="twelve free sites near the plant, water runs up to 64 tiles (steam_siting hard maxima)",
        ),
        ROUTE_RELAX_1,
        ROUTE_RELAX_2,
        ROUTE_WAYPOINTS,
    ),
    "trunk_return_feed": (
        Rung(
            "site:past_first_tap",
            "site",
            {"return_feed_past_taps": True},
            kinds=("site",),
            note="trunk runs past the first tapped run (returned items reach only the later taps)",
        ),
    ),
    "smelting_district": (ROUTE_RELAX_1,),
    # A built pole on a feed's forced end tile is relocated (pole_relocation) by the clear rung.
    "planned_main_bus": (ROUTE_RELAX_1, CLEAR_REBUILD),
    "brick_production": (ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    "steel_production": (ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    # The long coal and plate routes of a remote smelting block (remote_smelting.py).
    "remote_smelting": (ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    # The feed route from the item's patch trunk tap to the new lane's head (bus_lane.py).
    "bus_lane": (ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    "steel_supply": (ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    "supply_cell": (
        ROUTE_RELAX_1,
        Rung(
            "relax:supply_cell_late_zones",
            "relax",
            {"supply_cell_late_zones": True},  # supply_cell.LATE_ZONE_PREFIXES
            kinds=("site", "power", "plan"),
            note="the temporary cell may stand in district and rail zones, built long after it retires",
        ),
    ),
    "oil_gathering": (
        Rung(
            "site:wider_survey",
            "site",
            {"oil_survey_radius": 1024},  # oil_gathering.OIL_SURVEY_RADIUS_MAX (the planner clamps to it)
            kinds=("site",),
            cost_seconds=240.0,  # scouting walks into the wider ring before a field is known
            note="crude-oil survey rings widened from 512 to the hard maximum of 1024 tiles, scouting included",
        ),
    ),
    # rocket_stages.RocketSilo.prepare: hard maxima CANDIDATES_MAX and RING_MIN.
    "rocket_silo": (
        Rung(
            "site:more_silo_blocks",
            "site",
            {"rocket_silo_candidates": 12},
            kinds=("site", "power", "preflight"),
            note="twelve production blocks probed for the 13x13 silo block instead of four",
        ),
        Rung(
            "relax:narrow_silo_ring",
            "relax",
            {"rocket_silo_ring": 1},
            kinds=("site", "power", "preflight"),
            note="an 11x11 block: feed inserters inside, belt ports just outside the reservation",
        ),
    ),
    # rocket_feed.RocketParts.prepare_feed routes with transport.plan_connection (route_relax).
    "rocket_parts": (ROUTE_RELAX_1, ROUTE_RELAX_2),
    # petroleum.plan_crude_connection: the crude pipe reads route_relax and route_waypoints.
    "basic_petroleum": (SITE_MORE_BLOCKS, ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    # Late fluids: their typed pipe routes (chemical_production.plan_typed_fluid_connection) read route_relax.
    "advanced_petroleum": (SITE_MORE_BLOCKS, ROUTE_RELAX_1, ROUTE_RELAX_2),
    # The acid cell's iron belt from its planned-bus tap is a transport.plan_connection route (waypoints apply).
    "fluid_product": (SITE_MORE_BLOCKS, ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    "fluid_distribution": (ROUTE_RELAX_1, ROUTE_RELAX_2),
    # The gas header's inlet is a typed pipe route (plan_typed_fluid_connection reads route_relax).
    "gas_distribution": (ROUTE_RELAX_1, ROUTE_RELAX_2),
    # advanced_circuits: SiteService block, plastic belt and planned-bus tap routes (transport.plan_connection).
    "advanced_circuit_production": (SITE_MORE_BLOCKS, ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    # Plastic/sulfur cells: SiteService block, typed pipes (route_relax) and the plastic coal belt (waypoints).
    "chemical_production": (SITE_MORE_BLOCKS, ROUTE_RELAX_1, ROUTE_RELAX_2, ROUTE_WAYPOINTS),
    # Blue science: SiteService block and four belt routes (engine, red circuit, sulfur, lab).
    "chemical_science": (
        SITE_MORE_BLOCKS,
        Rung(
            "site:compact_blue",
            "site",
            {"compact_blue_site": True},
            note="try the four-slot blue block without reserving an opposite row",
        ),
        ROUTE_RELAX_1,
        ROUTE_RELAX_2,
        ROUTE_WAYPOINTS,
    ),
}


def ladder(capability: str) -> tuple[Rung, ...]:
    """The rungs of ``capability`` in ladder order (``replan`` first for every planner)."""
    rungs = (REPLAN,) + tuple(RELAXATIONS.get(capability, ()))
    return tuple(sorted(rungs, key=lambda r: LADDER.index(r.kind)))


# ----- options a planner reads --------------------------------------------------------------
def option(name: str, default: Any = None) -> Any:
    """The active remedy's option ``name`` (``default`` outside a remedy)."""
    return _ACTIVE.get().get(name, default)


def route_limits() -> dict:
    """``ROUTE_RELAX`` row of the active ``route_relax`` level (all None at level 0)."""
    level = option("route_relax", 0)
    return dict(ROUTE_RELAX.get(level if isinstance(level, int) else 0, ROUTE_RELAX[0]))


def scaled_count(count: int, minimum: int = 1) -> int:
    """A machine count under the active ``shrink`` rung (``count_scale``, ``count_max``)."""
    scale = option("count_scale")
    if isinstance(scale, (int, float)) and 0 < scale < 1:
        count = int(count * scale)
    cap = option("count_max")
    if isinstance(cap, int) and cap >= minimum:
        count = min(count, cap)
    return max(minimum, count)


@contextlib.contextmanager
def applied(options: Mapping | None):
    """Plan with ``options`` (a job's ``remedy["options"]``); nothing outside the block sees them."""
    token = _ACTIVE.set(dict(options or {}))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def merged(active: Mapping | None, rung: Rung) -> dict:
    """Options of ``rung`` on top of the job's active remedy (relaxations accumulate)."""
    return {**dict((active or {}).get("options") or {}), **dict(rung.options)}


# ----- resolver ------------------------------------------------------------------------------
def needs_of(job: Mapping) -> dict | None:
    """The job's needs, or derived from its reason and evidence (a job blocked before needs existed)."""
    if isinstance(job.get("needs"), Mapping) and job["needs"].get("kind"):
        return dict(job["needs"])
    evidence = job.get("evidence") if isinstance(job.get("evidence"), Mapping) else {}
    return plan_needs.from_result(
        str(job.get("capability")),
        {"status": "blocked", "reason": job.get("reason"), "evidence": evidence},
        job.get("parameters") if isinstance(job.get("parameters"), Mapping) else None,
    )


def eligible(job: Mapping) -> bool:
    """A blocked planning failure with needs; never an unknown outcome, a rollback or a deadline."""
    reason = str(job.get("reason") or "")
    return (
        job.get("status") == "blocked"
        and bool(needs_of(job))
        and not job.get("pending_action")
        and reason != "action_outcome_unknown_reconcile_required"
        and "rollback" not in reason
        and "deadline" not in reason
    )


def tried_for(tried, sig: str) -> set[str]:
    return {t.get("rung") for t in tried or () if isinstance(t, Mapping) and t.get("signature") == sig}


def choose(capability: str, needs: Mapping, tried=(), *, claimed: Mapping | None = None) -> tuple[Rung | None, list]:
    """The next rung for ``needs`` and the rungs skipped on the way (``[{rung, why}]``).

    ``tried``: rows ``{"rung", "signature", ...}`` already checked; a rung is used once per
    signature. ``claimed``: critical-path item claims (``critical_path.critical_claims``).
    """
    sig = plan_needs.signature(needs)
    done = tried_for(tried, sig)
    skipped = []
    wait = needs.get("wait_seconds") if isinstance(needs, Mapping) else None
    for rung in ladder(capability):
        if rung.name in done:
            continue
        if rung.kinds and needs.get("kind") not in rung.kinds:
            continue
        if isinstance(wait, (int, float)) and rung.cost_seconds > wait:
            skipped.append({"rung": rung.name, "why": f"waiting {wait:.0f}s is cheaper than {rung.cost_seconds:.0f}s"})
            continue
        hits = sorted(item for item in rung.items if claimed and item in claimed)
        if hits:
            skipped.append({"rung": rung.name, "why": "spends critical-path items: " + ", ".join(hits)})
            continue
        return rung, skipped
    return None, skipped


def next_remedy(capability: str, needs: Mapping, tried=(), *, claimed=None) -> dict:
    """Dashboard field: the rung the ladder tries next, or what the job waits for."""
    rung, _ = choose(capability, needs, tried, claimed=claimed)
    if rung is not None:
        return {"rung": rung.name, "kind": rung.kind}
    return {"rung": None, "wait_for": (needs or {}).get("change")}


# ----- what-if: read-only re-plan ------------------------------------------------------------
def dry_runs() -> dict:
    """Pure planners per capability (``postmortem.DRY_RUN``: adding one there puts it on the ladder)."""
    from . import postmortem

    return {c: spec.prepare for c, spec in postmortem.DRY_RUN.items()}


def fits(result) -> bool | None:
    """A pure prepare's answer: True (a plan), False (blocked), None (not a plan result)."""
    if not isinstance(result, Mapping):
        return None
    if result.get("ok") is True:
        return True
    if result.get("ok") is False or result.get("status") in ("blocked", "failed"):
        return False
    return None


def what_if(
    root,
    live,
    catalog,
    job: Mapping,
    options: Mapping | None,
    *,
    budget_seconds=WHAT_IF_SECONDS,
    executors_factory=None,
) -> dict:
    """Re-plan ``job`` read-only with ``options``: ``{"fits", "reason", "needs", "seconds"}``.

    The planner runs against ``postmortem.ReadOnlyGame`` on a sandbox copy of the
    run's state (a temporary folder outside the run, removed afterwards); its
    queries are world-bound reads, an action or a writing query is refused
    (``fits`` None). ``fits`` None also when the capability has no pure planner.
    """
    from . import postmortem
    from .routing import RouteBudgetExpired, route_deadline

    capability = str(job.get("capability"))
    planner = dry_runs().get(capability)
    started = time.perf_counter()
    if planner is None:
        return {"fits": None, "reason": "no_pure_planner", "seconds": 0.0}
    if (options or {}).get("repair_built_block"):  # built_block_repair.OPTION
        # A repair acts (plan, build, guarded mine): no read-only plan can show it, the retry applies it.
        return {"fits": None, "reason": "repair_applied_by_retry", "seconds": 0.0}
    spec = postmortem.DRY_RUN[capability]
    factory = executors_factory or postmortem._default_executors
    sandbox = Path(tempfile.mkdtemp(prefix="whatif-"))
    try:
        postmortem.make_sandbox(Path(root), sandbox)
        game = postmortem.ReadOnlyGame(live, sandbox)
        parameters = dict(job.get("parameters") or {})
        try:
            obs = game.observe()
            with (
                postmortem._planning_budget(budget_seconds),
                applied(options),
                route_deadline(started + budget_seconds),
            ):
                executors = factory(game, catalog)
                if spec.step is not None and spec.saved is not None:
                    try:
                        saved = spec.saved(executors, obs, parameters)
                    except (AttributeError, KeyError, TypeError):
                        saved = None
                    if postmortem.resumable(saved, obs):
                        # A retry continues the saved build (a retry never discards it): its
                        # next step is the answer, not a from-scratch plan that finds its own
                        # half-built block in the way (aud-1114-0614 seed 375147794: the bus
                        # re-planned to planned_bus_trunk_blocked 25 min while its saved plan
                        # would have continued).
                        return _resume_answer(capability, spec.step(executors, obs, parameters), started)
                if capability == "produce" and parameters.get("item") == "processing-unit":
                    # A missing outlet cannot be routed until the producer is rebuilt.
                    from .electric_engine_supply import restore_processor_feed

                    repair = restore_processor_feed(executors.production_rows, obs)
                    if repair and repair.get("type"):
                        return _resume_answer(capability, repair, started)
                result = planner(executors, obs, parameters)
        except RouteBudgetExpired:
            # None would authorize a live retry. Leave the original needs intact.
            return {"fits": False, "reason": "route_search_budget_exhausted", "seconds": _since(started)}
        except postmortem.ReadOnlyViolation as exc:
            return {"fits": None, "reason": f"read_only_violation: {exc}"[:200], "seconds": _since(started)}
        answer = fits(result)
        out = {"fits": answer, "reason": str((result or {}).get("reason") or ("plan" if answer else ""))[:200]}
        if answer is False:
            out["needs"] = plan_needs.from_result(capability, dict(result, status="blocked"))
        out["seconds"] = _since(started)
        return out
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


CONTINUES = ("succeeded", "waiting", "running", "progress")


def _resume_answer(capability: str, result, started) -> dict:
    """The read-only step of a saved build: an action or a live status continues (fits), a block does not."""
    if isinstance(result, Mapping) and result.get("type"):
        return {"fits": True, "reason": f"saved_state_continues:{result.get('type')}"[:200], "seconds": _since(started)}
    status = result.get("status") if isinstance(result, Mapping) else None
    if status in CONTINUES:
        reason = f"saved_state_{status}: {result.get('reason') or ''}"
        return {"fits": True, "reason": reason[:200], "seconds": _since(started)}
    if status in ("blocked", "failed"):
        out = {"fits": False, "reason": str(result.get("reason") or status)[:200], "resumed": True}
        out["needs"] = plan_needs.from_result(capability, dict(result, status="blocked"))
        out["seconds"] = _since(started)
        return out
    return {"fits": None, "reason": "saved_state_step_without_answer", "seconds": _since(started)}


def _since(started) -> float:
    return round(time.perf_counter() - started, 2)


def record(tried, rung: Rung, needs: Mapping, outcome: Mapping, now: float) -> list:
    """``tried`` plus one bounded row for this check (the last 24 rows are kept)."""
    row = {
        "rung": rung.name,
        "kind": rung.kind,
        "signature": plan_needs.signature(needs),
        "needs_kind": (needs or {}).get("kind"),
        "fits": outcome.get("fits"),
        "reason": str(outcome.get("reason") or "")[:120],
        "seconds": outcome.get("seconds"),
        "time": round(now, 1),
    }
    return (list(tried or ()) + [row])[-24:]


def dumps(options: Mapping | None) -> str:
    return json.dumps(dict(options or {}), sort_keys=True, separators=(",", ":"))
