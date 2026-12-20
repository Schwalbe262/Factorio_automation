"""Buy one speed module at a time for proven blue science supply lines."""

from .gas_link_build import _read
from .oil_speed import MODULE, RED, _key, buy_module

TARGETS = (
    ("parallel-circuits", RED),
    ("parallel-circuit-tail", RED),
    ("parallel-engine", "engine-unit"),
    ("parallel-engine-outlet", "engine-unit"),
    ("parallel-engine-mirror", "engine-unit"),
    ("parallel-science", "chemical-science-pack"),
    ("parallel-science-tail", "chemical-science-pack"),
)


def accelerate(ex, obs, *, circuits_only=False):
    if not obs.get("research") or not obs.get("enabled_recipes", {}).get(MODULE):
        return None
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or obs["tick"] < getattr(ex, "next_science_module", 0)
    ):
        return None
    ex.next_science_module = obs["tick"] + 180
    rows = [
        e
        for e in obs["entities"]
        if e.get("name") == "assembling-machine-2"
        and e.get("free_speed_slots", 0) > 0
        and e.get("status_name") == "working"
        and e.get("electric_network_connected")
        and e.get("unit_number")
    ]
    if not rows or any(e.get("status_name") == "low_power" for e in obs["entities"]):
        return None
    for file, recipe in TARGETS:
        if circuits_only and recipe != RED:
            continue
        state = _read(ex.production_rows.root / (file + ".json"))
        if (
            not 0 < state.get("verified_tick", 0) <= obs["tick"]
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            continue
        for e in rows:
            if e.get("recipe") != recipe or state["bindings"].get(_key(e)) != e["unit_number"]:
                continue
            if not obs["inventory"].get(MODULE):
                return buy_module(ex, obs, blue)
            return dict(
                type="insert",
                name=e["name"],
                position=e["position"],
                unit_number=e["unit_number"],
                world_id=obs["world_id"],
                expected_recipe=recipe,
                item=MODULE,
                count=1,
                inventory="crafter_modules",
                reason="accelerate commissioned blue science supply: " + recipe,
            )
    return None
