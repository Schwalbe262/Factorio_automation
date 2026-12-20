"""Retrofit commissioned oil and fuel lines at the stage limiting supply."""

from .construction_supply import MAX_RED_PROBES, MAX_SOURCES
from .oil_gathering import _key
from .transport import VECTORS, xy

MODULE = "speed-module"
RED = "advanced-circuit"


def gas_limited(obs):
    rows = obs.get("entities", ())
    return any(
        e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage" for e in rows
    ) and any(
        e.get("name") == "pumpjack" and e.get("free_speed_slots", 0) > 0 and e.get("status_name") == "working"
        for e in rows
    )


def upgrade(ex, obs):
    if not obs.get("enabled_recipes", {}).get(MODULE):
        return None
    refinery = getattr(getattr(ex, "petroleum", None), "state", {}) or {}
    machine = next(
        (
            e
            for e in obs.get("entities", ())
            if e.get("name") == "oil-refinery"
            and e.get("recipe") == "basic-oil-processing"
            and e.get("status_name") == "working"
            and e.get("free_speed_slots", 0) > 0
            and (e.get("fluids") or {}).get("crude-oil", 0) >= 200
            and e.get("unit_number")
            and refinery.get("bindings", {}).get(_key(e)) == e["unit_number"]
        ),
        None,
    )
    if machine and any(
        e.get("recipe") == "plastic-bar" and e.get("status_name") == "fluid_ingredient_shortage"
        for e in obs["entities"]
    ):
        return _upgrade(ex, obs, refinery, machine, "crafter_modules")
    if not gas_limited(obs):
        return None
    oil = getattr(getattr(ex, "oil_gathering", None), "state", {}) or {}
    primary = _upgrade(ex, obs, oil, oil.get("core", {}).get("pumpjack"), "mining_drill_modules")
    if primary:
        return primary
    return _extension(ex, obs)


def _extension(ex, obs, *, fuel=False):
    from .parallel_oil import working_extension

    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    well = working_extension(ex, obs, fuel=True) if fuel else working_extension(ex, obs)
    if well:
        return _module(ex, obs, blue, well, well["unit_number"], "mining_drill_modules")
    return None


def fuel_upgrade(ex, obs, result):
    """Spend a fuel wait on extraction, refining or downstream production."""
    from .parallel_oil import grow_fuel

    if result.get("status") != "waiting" or (result.get("evidence") or {}).get("item") != "rocket-fuel":
        return None
    rows = obs.get("entities", ())
    # The two machines can run out of fluid on different ticks. Detect an
    # incomplete next batch while they are still processing the current one.
    shortage = "fluid_ingredient_shortage"
    solid = {
        e.get("status_name")
        for e in rows
        if e.get("recipe") == "solid-fuel-from-petroleum-gas" and (e.get("fluids") or {}).get("petroleum-gas", 0) < 20
    }
    crude = {
        e.get("status_name")
        for e in rows
        if e.get("recipe") == "advanced-oil-processing"
        and (e.get("fluids") or {}).get("water", 0) >= 50
        and (e.get("fluids") or {}).get("crude-oil", 0) < 100
    }
    feeding = {"working", shortage}
    if solid & feeding and crude & feeding and obs.get("enabled_recipes", {}).get(MODULE):
        action = _extension(ex, obs, fuel=True)
        if action:
            if action.get("type") == "insert":
                return dict(action, reason="increase crude extraction on the parallel rocket fuel well")
            return action
    if obs.get("enabled_recipes", {}).get(MODULE) and (action := _fuel_line(ex, obs, gas_short=shortage in solid)):
        return action
    if shortage not in solid or shortage not in crude:
        return grow_fuel(ex, obs, shortage=False)
    if not obs.get("enabled_recipes", {}).get(MODULE):
        return grow_fuel(ex, obs, shortage=True)
    oil = ex._oil_source("advanced-crude").state or {}
    if oil.get("source_key") != "advanced-crude":
        return None
    action = _upgrade(ex, obs, oil, oil.get("core", {}).get("pumpjack"), "mining_drill_modules")
    if action and action.get("type") == "insert":
        return dict(action, reason="increase advanced crude supply for rocket fuel")
    return action or grow_fuel(ex, obs, shortage=True)


def _fuel_line(ex, obs, *, gas_short=False):
    """Spend on a working machine with a full next batch on a verified row."""
    rows = getattr(ex, "production_rows", None)
    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    if (
        not rows
        or blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or any(e.get("status_name") == "low_power" for e in obs["entities"])
    ):
        return None
    candidates = []
    for e in obs["entities"]:
        if (
            e.get("status_name") != "working"
            or not e.get("electric_network_connected")
            or not e.get("unit_number")
            or e.get("free_speed_slots", 0) < 1
        ):
            continue
        fluids = e.get("fluids") or {}
        if e.get("recipe") == "rocket-fuel" and e.get("name") == "assembling-machine-2":
            if fluids.get("light-oil", 0) >= 10 and (e.get("inventory") or {}).get("solid-fuel", 0) >= 10:
                candidates.append(("rocket-fuel", e))
        elif e.get("recipe") == "solid-fuel-from-petroleum-gas" and e.get("name") == "chemical-plant":
            if fluids.get("petroleum-gas", 0) >= 20:
                candidates.append(("solid-fuel__belt", e))
        elif gas_short and e.get("recipe") == "advanced-oil-processing" and e.get("name") == "oil-refinery":
            if fluids.get("crude-oil", 0) >= 200 and fluids.get("water", 0) >= 100:
                candidates.append(("advanced_petroleum", e))
    if not candidates:
        return None
    board = rows._board(obs) or {}
    for key, e in sorted(candidates, key=lambda pair: -pair[1]["free_speed_slots"]):
        if key == "advanced_petroleum":
            from .advanced_petroleum import _key as refinery_key

            state = ex._advanced_petroleum().state or {}
            if state.get("bindings", {}).get(refinery_key(e)) != e["unit_number"]:
                continue
            block = key
        else:
            state = rows.state(key) or {}
            block = "production_row_" + key
        plan = state.get("plan") or {}
        if (
            state.get("phase") != "verified"
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
            or board.get("blocks", {}).get(block) != plan
            or not any(
                all(spec.get(k) == e[k] for k in ("name", "position", "recipe", "direction"))
                for spec in plan.get("entities", ())
            )
        ):
            continue
        if not obs["inventory"].get(MODULE):
            return buy_module(ex, obs, blue)
        return dict(
            type="insert",
            name=e["name"],
            position=e["position"],
            unit_number=e["unit_number"],
            world_id=obs["world_id"],
            expected_recipe=e["recipe"],
            item=MODULE,
            count=1,
            inventory="crafter_modules",
            reason="accelerate supplied rocket fuel production",
        )
    return None


def _upgrade(ex, obs, oil, well, inventory):
    if not well:
        return None
    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    for state in (oil, blue):
        if (
            state.get("phase") != "verified"
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            return None
    unit = oil["bindings"].get(_key(well))
    if not unit or not any(
        e.get("unit_number") == unit
        and e.get("name") == well["name"]
        and e.get("position") == well["position"]
        and e.get("free_speed_slots", 0) > 0
        and e.get("status_name") == "working"
        for e in obs["entities"]
    ):
        return None
    return _module(ex, obs, blue, well, unit, inventory)


def _module(ex, obs, blue, well, unit, inventory):
    held = obs["inventory"]
    if held.get(MODULE):
        return dict(
            type="insert",
            name=well["name"],
            position=well["position"],
            unit_number=unit,
            item=MODULE,
            count=1,
            inventory=inventory,
            reason="raise petroleum supply for plastic and blue science",
        )
    return buy_module(ex, obs, blue)


def buy_module(ex, obs, blue):
    held = obs["inventory"]
    if obs.get("crafting_queue"):
        return None
    # Buy one upgrade at a time. Bound the diversion from blue to one recipe.
    cost = next(i["amount"] for i in ex.catalog.recipes[MODULE]["ingredients"] if i["name"] == RED)
    missing = cost - held.get(RED, 0)
    if missing > 0:
        return collect_red(obs, blue, missing)
    result = ex.bootstrap.ensure_item(obs, MODULE, 1)
    return result if result.get("type") else None


def collect_red(obs, blue, missing, *, track_batch=False):
    if missing <= 0:
        return None
    belts = [
        e
        for e in obs["entities"]
        if e.get("name") == "transport-belt"
        and e.get("unit_number")
        and set(e.get("belt_inventory") or {}) == {RED}
        and blue["bindings"].get(_key(e)) == e["unit_number"]
    ][:MAX_SOURCES]
    if not belts:
        return None
    count = min(missing, sum(e["belt_inventory"][RED] for e in belts))
    # The observed circuits keep travelling during a scheduling slice.
    lane = {
        xy(e): e
        for e in obs["entities"]
        if e.get("name") == "transport-belt"
        and e.get("unit_number")
        and blue["bindings"].get(_key(e)) == e["unit_number"]
    }
    candidates = {xy(e): e for e in belts}
    # Probe the downstream path in the same paid operation. Empty tiles
    # do not consume one of the sixteen actual withdrawals.
    limit = MAX_RED_PROBES if track_batch else MAX_SOURCES
    for _ in range(12 if track_batch else 5):
        size = len(candidates)
        for (x, y), e in list(candidates.items()):
            dx, dy = VECTORS.get(e.get("direction"), (0, 0))
            p = (x + dx, y + dy)
            if p in lane and len(candidates) < limit:
                if track_batch and set(lane[p].get("belt_inventory") or {}) - {RED}:
                    continue
                candidates[p] = lane[p]
        if len(candidates) == size or len(candidates) == limit:
            break
    return dict(
        type="take_many",
        item=RED,
        count=count,
        world_id=obs["world_id"],
        sources=[
            dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt")
            for e in candidates.values()
        ],
        reason="collect a batch from the commissioned red circuit feed",
    )
