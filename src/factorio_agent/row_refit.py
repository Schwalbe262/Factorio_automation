"""Rebuild a stocked row one machine at a time without moving its ports."""

from collections import Counter

from . import planned_tap
from .layout_variants import audit
from .production_layout import design_line, input_demand, is_belt_output
from .production_site import builder_for, turned
from .throughput_growth import SECONDS_PER_ENTITY, TRIP_SECONDS
from .transport import xy


def _ports(line):
    return [(p["item"], xy(p), p.get("facing")) for p in [*line["inputs"], line["output"]]]


def _changes(old, new, live):
    by_tile = {xy(e): e for e in new["entities"]}
    if len(by_tile) != len(new["entities"]) or len(old["entities"]) != len(by_tile) or _ports(old) != _ports(new):
        return []
    swaps = []
    for spec in old["entities"]:
        dest = by_tile.get(xy(spec))
        if not dest or any(spec.get(k) != dest.get(k) for k in ("direction", "recipe", "belt_to_ground_type")):
            return []
        if spec["name"] == dest["name"]:
            continue
        if (spec["name"], dest["name"]) not in (
            ("assembling-machine-1", "assembling-machine-2"),
            ("inserter", "fast-inserter"),
        ):
            return []
        found = live.get((spec["name"], xy(spec)))
        if not found or not found.get("unit_number") or found.get("recipe") != spec.get("recipe"):
            return []
        swaps.append(dict(old=spec["name"], unit=found["unit_number"], new=dest))
    return swaps


def prepare(rows, obs, state, target, needs, options):
    line = state["line"]
    genome = line.get("genome")
    if (
        not genome
        or is_belt_output(line)
        or state.get("sibling")
        or state.get("phase") != "verified"
        or state["plan"].get("assisted_inputs")
        or state.get("fluid_handoff")
        or target <= line["stock_rate_per_minute"]
    ):
        return None
    live = {(e["name"], xy(e)): e for e in obs["entities"]}
    chest = line["tail"]["chest"]
    buffer = live.get((chest["name"], xy(chest)), {}).get("inventory", {}).get(state["item"], 0)
    if not buffer:
        return None
    inputs = {p["item"] for p in line["inputs"]}
    for machine in dict.fromkeys([genome["machine"], "assembling-machine-2"]):
        if machine not in needs["enabled"]:
            continue
        try:
            args = dict(
                product=state["item"],
                rate=target,
                inserter=needs["inserter"],
                chest=chest["name"],
                enabled=needs["enabled"],
                sourced=inputs.__contains__,
                genome=dict(genome, machine=machine),
            )
            design = dict(design_line(rows.catalog, **args), arguments=args)
            canonical = builder_for(rows.catalog, design)(*state["canonical"]["reserved_area"][0])
            world = turned(state, canonical)
        except ValueError:
            continue
        if world["stock_rate_per_minute"] + 1e-6 < target or audit(rows.catalog, world):
            continue
        changes = _changes(line, world, live)
        if not changes:
            continue
        seconds = 2 * len(changes) * SECONDS_PER_ENTITY + TRIP_SECONDS
        lost = max(0.0, seconds - buffer * 60 / target)
        if any(o["feasible"] and o["seconds"] <= seconds + lost for o in options):
            continue
        return dict(
            changes=changes,
            canonical=canonical,
            world=world,
            seconds=seconds,
            lost_output_seconds=lost,
            materials=dict(Counter(c["new"]["name"] for c in changes)),
            alternatives=options,
            rate=target,
        )
    return None


def _stock_action(action):
    if action and action.get("status") != "succeeded":
        return action
    return {"status": "waiting", "reason": "production_row_refit_waits_for_stock"}


def advance(rows, obs, state):
    """Publish before mining. A missing old unit after interruption means build, never mine twice."""
    refit = state["refit"]
    key = state.get("key", state["item"])
    if not refit.get("published"):
        for name, count in refit["materials"].items():
            if obs["inventory"].get(name, 0) < count:
                action = rows.builder.bootstrap.ensure_item(obs, name, count)
                return _stock_action(action)
        world = refit["world"]
        taps = [
            dict(t, demand_per_minute=max(t.get("demand_per_minute", 0), input_demand(rows.catalog, world, t["item"])))
            for t in state.get("taps", [])
        ]
        if taps:
            blocked = planned_tap.redeclare(rows.root, obs["world_id"], taps)
            if blocked:
                return blocked
        replacements = {(c["old"], xy(c["new"])): c["new"] for c in refit["changes"]}
        plan = state["plan"]
        entities = [replacements.get((e["name"], xy(e)), e) for e in plan["entities"]]
        if sum(a != b for a, b in zip(plan["entities"], entities)) != len(replacements):
            return {"status": "blocked", "reason": "production_row_refit_plan_changed"}
        state["plan"] = dict(plan, entities=entities, required_items=dict(Counter(e["name"] for e in entities)))
        state.update(line=refit.pop("world"), canonical=refit.pop("canonical"), taps=taps, phase="build")
        refit["published"] = True
        rows.save(key, state)
    blocked = rows._publish(obs, state)
    if blocked:
        return blocked
    live = {(e["name"], xy(e)): e for e in obs["entities"]}
    for change in refit["changes"]:
        new = change["new"]
        old = live.get((change["old"], xy(new)))
        ready = live.get((new["name"], xy(new)))
        if old and (ready or old.get("unit_number") != change["unit"] or old.get("recipe") != new.get("recipe")):
            return {"status": "blocked", "reason": "production_row_refit_identity_changed"}
        if not old:
            if ready and ready.get("recipe") == new.get("recipe"):
                continue
            one = dict(state["plan"], entities=[new], required_items={new["name"]: 1})
            result = rows.builder.ensure_plan(obs, one)
            if result.get("status") == "succeeded":
                return {"status": "waiting", "reason": "production_row_refit_waits_for_hardware"}
            return result
        if not obs["inventory"].get(new["name"]):
            action = rows.builder.bootstrap.ensure_item(obs, new["name"], 1)
            return _stock_action(action)
        return dict(
            type="mine",
            name=change["old"],
            position=new["position"],
            count=1,
            expected_entity_unit=change["unit"],
            expected_entity_world_id=obs["world_id"],
            row_replacement=new["name"],
            reason="recover the owned machine after stocking and publishing its higher capacity replacement",
        )
    state["requested_rate"] = state["rate"] = refit["rate"]
    state.setdefault("refit_history", []).append(dict(state.pop("refit"), tick=obs["tick"]))
    rows.save(key, state)
    return None
