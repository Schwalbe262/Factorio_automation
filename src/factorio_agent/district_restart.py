"""Bridge a district coal outage up to the initial paired smelting capacity."""

from .construction_supply import FUEL_BATCH
from .iron_recovery import _district_coal, _verified_district
from .transport import xy


def _cold(bank, live, arms):
    ore = bank["resource"]
    plate = ore.removesuffix("-ore") + "-plate"
    result = {}
    productive = set()
    for row in bank["producer_rows"].values():
        for q in row:
            e = live.get(xy(q), {})
            if q["name"] != "stone-furnace" or e.get("name") != q["name"] or e.get("recipe") != plate:
                continue
            if e.get("status_name") in ("working", "full_output"):
                productive.add(e["unit_number"])
                continue
            if e.get("status_name") != "no_fuel" or set(e.get("inventory") or {}) != {ore}:
                continue
            x, y = xy(e)
            if (
                sum(
                    (abs(a - x), abs(b - y)) == ((0.5, 1.5) if d in (0, 8) else (1.5, 0.5))
                    for (a, b), d in arms.items()
                )
                == 2
            ):
                result[e["unit_number"]] = e
    # Cover a paired drill feed (60 ore/min) without draining the power
    # reserve to fill every expansion row during a prolonged fuel outage.
    return list(result.values())[: max(0, 4 - len(productive))]


def restart(ex, obs):
    tick = obs.get("tick", 0)
    if getattr(getattr(ex, "game", None), "backend", None) != "assisted" or tick < getattr(
        ex, "next_copper_restart", 0
    ):
        return None
    district = _verified_district(ex, obs)
    if not district:
        return None
    ex.next_copper_restart = tick + 300
    boilers = [e for e in obs["entities"] if e["name"] == "boiler"]
    if (
        not boilers
        or any(e.get("status_name") == "no_fuel" for e in boilers)
        or not any(e.get("status_name") == "working" and e.get("inventory", {}).get("coal") for e in boilers)
    ):
        return None
    if not any(e.get("recipe") == "copper-plate" and e.get("status_name") == "no_fuel" for e in obs["entities"]):
        return None
    board = ex.planned_bus._board() or {}
    plan = district.get("plan")
    if (
        not plan
        or board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or board.get("blocks", {}).get("smelting_district") != plan
    ):
        return None
    live = {xy(e): e for e in obs["entities"] if e.get("unit_number") and e.get("position")}
    arms = {
        xy(q): q.get("direction", 0)
        for q in plan["entities"]
        if q["name"] == "inserter"
        and (e := live.get(xy(q)))
        and e["name"] == "inserter"
        and e.get("electric_network_connected")
        and e.get("direction", 0) == q.get("direction", 0)
    }
    banks = {b["resource"]: _cold(b, live, arms) for b in district["banks"] if b.get("producer_rows")}
    copper = banks.get("copper-ore", [])
    if len(copper) < 2:
        return None
    iron = banks.get("iron-ore", [])
    targets = copper[:2] + iron[:2] + copper[2:] + iron[2:]
    width = min(6, (obs["inventory"].get("coal", 0) - 2 * FUEL_BATCH) // FUEL_BATCH)
    if width < 2:
        action = _district_coal(ex, obs)
        if action:
            ex.next_copper_restart = tick + 30
            return dict(action, reason="collect verified overflow for stalled copper smelting")
        return None
    return dict(
        type="science_round",
        district_fuel=True,
        world_id=obs["world_id"],
        moves=[
            dict(
                type="insert",
                world_id=obs["world_id"],
                name=e["name"],
                position=e["position"],
                unit_number=e["unit_number"],
                item="coal",
                inventory="fuel",
                count=FUEL_BATCH,
                expected_recipe=e["recipe"],
            )
            for e in targets[:width]
        ],
        reason="restart ore-loaded copper and iron furnaces together",
    )
