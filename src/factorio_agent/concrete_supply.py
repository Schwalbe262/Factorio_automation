"""Deliver small batches of mined ore when the smelter-priority splitter has no overflow."""

from .construction_supply import COLLECT_BATCH, MAX_SOURCES
from .transport import xy

ORE = "iron-ore"


def supplement(ex, obs, *, commissioning=False):
    rows = getattr(ex, "production_rows", None)
    if (
        not rows
        or (not commissioning and not obs.get("research"))
        or getattr(getattr(rows, "game", None), "backend", None) != "assisted"
    ):
        return None
    state = rows.state("concrete")

    def current(s):
        return s.get("world_id") == obs["world_id"] and s.get("catalog_fingerprint") == rows.catalog.fingerprint

    phase = "build" if commissioning else "verified"
    if not state or state.get("phase") != phase or state.get("item") != "concrete" or not current(state):
        return None
    if not any(t.get("built") and t.get("item") == ORE for t in state.get("route_taps", [])):
        return None
    live = {(e["name"], *xy(e)): e for e in obs["entities"]}

    def find(spec):
        return live.get((spec["name"], *xy(spec))) or {}

    chest = find(state["line"]["tail"]["chest"])
    if not chest or (chest.get("inventory") or {}).get("concrete", 0) >= 1000:
        return None
    target = next((find(e) for e in state["plan"]["entities"] if e.get("recipe") == "concrete"), {})
    inv = target.get("inventory") or {}
    if commissioning and (
        target.get("products_finished") != 0 or target.get("status_name") != "item_ingredient_shortage"
    ):
        return None
    if (
        target.get("recipe") != "concrete"
        or not target.get("electric_network_connected")
        or inv.get(ORE)
        or inv.get("concrete")
        or inv.get("stone-brick", 0) < 5
        or (target.get("fluids") or {}).get("water", 0) < 100
    ):
        return None
    if obs.get("inventory", {}).get(ORE, 0) >= COLLECT_BATCH:
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            inventory="crafter_input",
            item=ORE,
            count=COLLECT_BATCH,
            reason="supply mined iron ore to an idle concrete assembler",
        )
    mines = getattr(getattr(ex, "outposts", None), "state", {}) or {}
    if not current(mines):
        return None
    belts = {}
    for bank in mines.get("banks", []):
        if not bank.get("ready") or bank.get("material_supply_id") or bank["plan"]["resource"] != ORE:
            continue
        for spec in bank["plan"]["entities"]:
            if spec["name"] != "transport-belt":
                continue
            e = find(spec)
            stock = e.get("belt_inventory") or {}
            if e.get("unit_number") and set(stock) == {ORE} and e.get("direction", 0) == spec.get("direction", 0):
                belts[e["unit_number"]] = e
    chosen = sorted(belts.values(), key=lambda e: -e["belt_inventory"][ORE])[:MAX_SOURCES]
    if sum(e["belt_inventory"][ORE] for e in chosen) < 3 * COLLECT_BATCH:
        return None
    return dict(
        type="take_many",
        item=ORE,
        count=COLLECT_BATCH,
        world_id=obs["world_id"],
        sources=[
            dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt") for e in chosen
        ],
        reason="collect one ore batch from commissioned mines for concrete",
    )
