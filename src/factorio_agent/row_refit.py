"""Rebuild a stocked row one machine at a time without moving its ports."""

from collections import Counter

from .layout_variants import audit
from .production_layout import design_line, is_belt_output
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


def prepare(rows, obs, state, target, needs, options, *, filled_engine=False):
    line = state["line"]
    genome = line.get("genome")
    if filled_engine:
        # An extended row has consumed its original spare slots. Recreating
        # the original spare policy would move the output beyond the frame.
        genome = genome or (state.get("layout") or {}).get("genome")
        if not genome or genome.get("form") != "row" or genome.get("machine") != "assembling-machine-1":
            return None
        genome = dict(genome, spare="none")
    if (
        not genome
        or (is_belt_output(line) and state["item"] != "engine-unit")
        or state.get("sibling")
        or state.get("phase") != "verified"
        or state["plan"].get("assisted_inputs")
        or state.get("fluid_handoff")
        or target <= line["stock_rate_per_minute"]
    ):
        return None
    live = {(e["name"], xy(e)): e for e in obs["entities"]}
    belt = is_belt_output(line)
    if belt:
        if (rows.root / "chemical-science.json").exists() or line["main"]["count"] < 2:
            return None
        chest_name = line["spec"]["chest"]
        end = live.get(("transport-belt", xy(line["output"])), {})
        buffer = end.get("belt_inventory", {}).get(state["item"], 0)
    else:
        chest = line["tail"]["chest"]
        chest_name = chest["name"]
        buffer = live.get((chest_name, xy(chest)), {}).get("inventory", {}).get(state["item"], 0)
    if not buffer:
        return None
    inputs = {p["item"] for p in line["inputs"]}
    machines = ["assembling-machine-2"] if filled_engine else [genome["machine"], "assembling-machine-2"]
    for machine in dict.fromkeys(machines):
        if machine not in needs["enabled"]:
            continue
        try:
            args = dict(
                product=state["item"],
                rate=target,
                inserter=needs["inserter"],
                chest=chest_name,
                output="belt" if belt else "stock_chest",
                enabled=needs["enabled"],
                sourced=inputs.__contains__,
                genome=dict(genome, machine=machine),
            )
            design = dict(design_line(rows.catalog, **args), arguments=args)
            canonical = builder_for(rows.catalog, design)(*state["canonical"]["reserved_area"][0])
            if filled_engine:
                # Extending in stages can leave extra power poles. Keep
                # them in the published layout and audit their footprints.
                occupied = {xy(e) for e in canonical["entities"]}
                canonical["entities"].extend(
                    e
                    for e in state["canonical"]["entities"]
                    if e["name"] == "small-electric-pole" and xy(e) not in occupied
                )
            world = turned(state, canonical)
        except ValueError:
            continue
        if world["stock_rate_per_minute"] + 1e-6 < target or audit(rows.catalog, world):
            continue
        changes = _changes(line, world, live)
        if not changes or ((belt or filled_engine) and any(c["new"].get("recipe") != "engine-unit" for c in changes)):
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


def stock_engine_upgrade(rows, obs, state, demand):
    """Compare a buffered, in-place upgrade with ten minutes of projected science draw."""
    from .progression import raw_cost
    from .research_capacity import _evidence_from_supply, _fund
    from .row_growth import options
    from .throughput_growth import MAX_RATIO, MIN_SAVING_SECONDS

    line = state["line"]
    main = line["main"]
    if (
        state["item"] != "engine-unit"
        or is_belt_output(line)
        or main.get("machine") != "assembling-machine-1"
        or main["growth"]["remaining_slots"]
        or not state.get("canonical")
        or not state.get("extended")
    ):
        return None
    current = line["stock_rate_per_minute"]
    target = min(24, current * 1.5)
    if demand <= current or target <= current:
        return None
    needs = rows._requirements(obs, state["item"])
    if not needs["ok"] or "assembling-machine-2" not in needs["enabled"]:
        return None
    chest = line["tail"]["chest"]
    stock = next(
        (
            e.get("inventory", {}).get(state["item"], 0)
            for e in obs["entities"]
            if e["name"] == chest["name"] and xy(e) == xy(chest)
        ),
        0,
    )
    remaining = 10 * demand - stock
    if not stock or remaining <= 10 * current:
        return None
    change = prepare(rows, obs, state, target, needs, options(state, target), filled_engine=True)
    if not change:
        return None
    missing = Counter(change["materials"]) - Counter(obs.get("inventory", {}))
    funding = _fund(raw_cost(rows.catalog, missing), _evidence_from_supply(obs)) if missing else 0
    wait = remaining * 60 / current
    expand = max(600, funding + change["seconds"] + change["lost_output_seconds"] + remaining * 60 / target)
    if wait - expand < MIN_SAVING_SECONDS or expand > MAX_RATIO * wait:
        return None
    return dict(change, saved_seconds=round(wait - expand), funding_seconds=round(funding))


def engine_upgrade(rows, obs):
    """Price a two-machine retrofit before blue science binds the output port."""
    from .row_growth import options

    state = rows.state("engine-unit__belt")
    if (
        state.get("phase") != "verified"
        or state.get("world_id") != obs.get("world_id")
        or state.get("catalog_fingerprint") != rows.catalog.fingerprint
        or state.get("refit")
        or state.get("requested_rate", 0) >= 9
        or not is_belt_output(state["line"])
        or state["line"]["main"]["count"] != 2
        or (rows.root / "chemical-science.json").exists()
    ):
        return None
    needs = rows._requirements(obs, "engine-unit")
    if needs["ok"] and prepare(rows, obs, state, 9, needs, options(state, 9)):
        return 9
    return None


def belt_upgrade(rows, obs):
    """Compare finishing published belt runs at observed speed with a paid arm upgrade."""
    from .blocks.params import inserter_rate
    from .progression import COVER_MINUTES, _net_rate, raw_cost
    from .row_growth import options
    from .throughput_growth import MAX_RATIO, MIN_SAVING_SECONDS

    item = "transport-belt"
    bill = (obs.get("known_project_construction_budget") or {}).get("remaining_placement_items") or {}
    stats = obs.get("production_rate_measurement") or {}
    rate = ((stats.get("rates_per_game_minute") or {}).get(item) or {}).get("produced", 0)
    if stats.get("status") != "measured" or stats.get("window_game_seconds", 0) < 60 or rate <= 0:
        return None
    if bill.get(item, 0) <= rate * COVER_MINUTES:
        return None
    state = rows.state(item)
    if (
        not state
        or state.get("world_id") != obs.get("world_id")
        or state.get("catalog_fingerprint") != rows.catalog.fingerprint
        or state.get("phase") != "verified"
        or state.get("refit")
        or state.get("sibling")
    ):
        return None
    needs = rows._requirements(obs, item)
    if not needs.get("ok"):
        return None
    tail = state["line"]["tail"]
    chest = tail["chest"]
    stock = next(
        (
            e.get("inventory", {}).get(item, 0)
            for e in obs["entities"]
            if e["name"] == chest["name"] and xy(e) == xy(chest)
        ),
        0,
    )
    remaining = bill[item] - stock
    if stock <= 0 or remaining <= rate * COVER_MINUTES:
        return None
    target = min(inserter_rate(rows.catalog, needs["inserter"]), remaining / COVER_MINUTES)
    for plate, amount in raw_cost(rows.catalog, {item: 1}).items():
        net = _net_rate(obs, plate)
        if not net or net <= 0 or amount <= 0:
            return None
        target = min(target, rate + net / amount)
    target = int(target)
    limit = inserter_rate(rows.catalog, tail["arm"]["name"])
    if target <= max(rate, limit, state["requested_rate"]):
        return None
    change = prepare(rows, obs, state, target, needs, options(state, target, output_limit=limit))
    if not change:
        return None
    wait = remaining * 60 / rate
    expand = change["seconds"] + change["lost_output_seconds"] + remaining * 60 / target
    if wait - expand < MIN_SAVING_SECONDS or expand > MAX_RATIO * wait:
        return None
    return dict(rate=target, remaining=remaining, measured=round(rate, 2), saved_seconds=round(wait - expand))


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
        replacements = {(c["old"], xy(c["new"])): c["new"] for c in refit["changes"]}
        plan = state["plan"]
        entities = [replacements.get((e["name"], xy(e)), e) for e in plan["entities"]]
        if sum(a != b for a, b in zip(plan["entities"], entities)) != len(replacements):
            return {"status": "blocked", "reason": "production_row_refit_plan_changed"}
        blocked = rows._raise_input_claims(obs, state, world)
        if blocked is not None:
            return blocked
        state["plan"] = dict(plan, entities=entities, required_items=dict(Counter(e["name"] for e in entities)))
        state.update(line=refit.pop("world"), canonical=refit.pop("canonical"), phase="build")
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
