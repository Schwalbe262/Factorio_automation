"""Retrofit the commissioned basic crude well when plastic is short of gas."""

from .construction_supply import MAX_SOURCES
from .oil_gathering import _key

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
    if not obs.get("enabled_recipes", {}).get(MODULE) or not gas_limited(obs):
        return None
    oil = getattr(getattr(ex, "oil_gathering", None), "state", {}) or {}
    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    for state in (oil, blue):
        if (
            state.get("phase") != "verified"
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            return None
    well = oil["core"]["pumpjack"]
    unit = oil["bindings"].get(_key(well))
    if not unit or not any(
        e.get("unit_number") == unit
        and e.get("name") == "pumpjack"
        and e.get("position") == well["position"]
        and e.get("free_speed_slots", 0) > 0
        and e.get("status_name") == "working"
        for e in obs["entities"]
    ):
        return None
    held = obs["inventory"]
    if held.get(MODULE):
        return dict(
            type="insert",
            name="pumpjack",
            position=well["position"],
            unit_number=unit,
            item=MODULE,
            count=1,
            inventory="mining_drill_modules",
            reason="raise crude supply for plastic and blue science",
        )
    if obs.get("crafting_queue"):
        return None
    # Buy one upgrade at a time. Bound the diversion from blue to one recipe.
    cost = next(i["amount"] for i in ex.catalog.recipes[MODULE]["ingredients"] if i["name"] == RED)
    missing = cost - held.get(RED, 0)
    if missing > 0:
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
        return dict(
            type="take_many",
            item=RED,
            count=min(missing, sum(e["belt_inventory"][RED] for e in belts)),
            world_id=obs["world_id"],
            sources=[
                dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt") for e in belts
            ],
            reason="pay one pumpjack module from the commissioned red circuit feed",
        )
    result = ex.bootstrap.ensure_item(obs, MODULE, 1)
    return result if result.get("type") else None
