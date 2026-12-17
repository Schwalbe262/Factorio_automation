def supply(ex, obs):
    """Keep a few established steel furnaces fed while the first rocket is researched."""
    from .construction_supply import PLATE_BATCH
    from .transport import xy

    industry = getattr(ex, "industrial_operations", None)
    if not industry or obs.get("research") != "rocket-silo":
        return None
    controller = industry.planned("steel", obs)
    state = getattr(controller, "state", {}) or {}
    if (
        state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or state.get("kind") != "steel"
        or not state.get("supply_verified")
    ):
        return None
    need = state["raw_per_craft"]
    sites = {(e["name"], xy(e)) for e in state["bank"]["entities"] if e["name"].endswith("-furnace")}
    furnaces = [
        e
        for e in obs["entities"]
        if e.get("type") == "furnace" and e.get("unit_number") and (e["name"], xy(e)) in sites
    ]
    if sum(e.get("status_name") == "working" or e["inventory"].get("iron-plate", 0) >= need for e in furnaces) >= 5:
        return None
    for e in furnaces:
        inv = e["inventory"]
        if (
            e.get("status_name") != "no_ingredients"
            or not e.get("products_finished")
            or not inv.get("coal")
            or set(inv) - {"coal", "iron-plate"}
            or inv.get("iron-plate", 0) >= need
        ):
            continue
        if obs["inventory"].get("iron-plate", 0) < PLATE_BATCH:
            # A full collection trip only. Do not request new manufacturing here.
            action = ex.bootstrap._take_output(obs, "iron-plate", PLATE_BATCH)
            if action and action.get("type") == "take_many" and action.get("count") == PLATE_BATCH:
                return action
            return None
        return dict(
            type="insert",
            name=e["name"],
            position=e["position"],
            inventory="crafter_input",
            item="iron-plate",
            count=PLATE_BATCH,
            reason="feed the commissioned steel furnaces for the first launch",
        )
    return None
