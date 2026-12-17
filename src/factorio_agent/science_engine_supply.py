"""Supplement a starved blue row from the separate commissioned engine stock row."""

from .construction_supply import COLLECT_BATCH

ENGINE = "engine-unit"
BLUE = "chemical-science-pack"


def supplement(ex, obs):
    if not obs.get("research") or not getattr(ex, "production_rows", None):
        return None
    blue = getattr(getattr(ex.normal_research, "blue", None), "state", {}) or {}
    if blue.get("phase") != "verified":
        return None
    if not any(p["name"] == BLUE for p in ex.catalog.technologies.get(obs["research"], {}).get("ingredients", [])):
        return None
    source = ex.production_rows.state(ENGINE)
    if any(
        state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        for state in (blue, source)
    ):
        return None
    chest = source.get("line", {}).get("tail", {}).get("chest")
    if not chest or source.get("item") != ENGINE:
        return None
    units = set(blue.get("commissioning_proof", {}).get("science_units", []))
    targets = []
    available = 0
    for e in obs["entities"]:
        inv = e.get("inventory") or {}
        if e["name"] == chest["name"] and e["position"] == chest["position"]:
            available = inv.get(ENGINE, 0)
        if (
            e.get("recipe") == BLUE
            and e.get("unit_number") in units
            and e.get("electric_network_connected")
            and inv.get(ENGINE, 0) < 2
            and inv.get("sulfur", 0) >= 1
            and inv.get("advanced-circuit", 0) >= 3
            and not inv.get(BLUE)
        ):
            targets.append(e)
    if not targets:
        return None
    held = obs.get("inventory", {}).get(ENGINE, 0)
    if held >= COLLECT_BATCH:
        target = min(targets, key=lambda e: (e.get("products_finished", 0), e["unit_number"]))
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            inventory="crafter_input",
            item=ENGINE,
            count=COLLECT_BATCH,
            reason="batch supply idle chemical science assemblers with produced engines",
        )
    # Keep one collection batch for construction. Never request handcrafting.
    if available >= 2 * COLLECT_BATCH:
        batches = min(2, available // COLLECT_BATCH - 1, len(targets))
        return dict(
            type="take",
            name=chest["name"],
            position=chest["position"],
            inventory="chest",
            item=ENGINE,
            count=batches * COLLECT_BATCH,
            reason="collect spare engines from the commissioned stock row for blue science",
        )
    return None
