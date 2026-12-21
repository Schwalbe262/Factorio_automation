def supply(ex, obs, *, foundation=False, feed_only=False):
    """Keep the paid steel bank producing during silo research and platform construction."""
    from .construction_supply import PLATE_BATCH
    from .transport import xy

    industry = getattr(ex, "industrial_operations", None)
    if not industry or not (
        obs.get("technologies", {}).get("rocket-silo")
        if foundation or feed_only
        else obs.get("research") == "rocket-silo"
    ):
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
    if foundation or feed_only:
        if (
            not state.get("plan")
            or (ex.production_rows._board(obs) or {}).get("blocks", {}).get("steel_production") != state["plan"]
        ):
            return None
    if foundation and not feed_only:
        recovery = _recover(ex, obs, state, furnaces)
        if recovery:
            return recovery
        surplus = _engine_surplus(ex, obs)
        if surplus:
            return surplus
    limit = 8 if foundation or feed_only else 5
    if sum(e.get("status_name") == "working" or e["inventory"].get("iron-plate", 0) >= need for e in furnaces) >= limit:
        return None
    for e in furnaces:
        inv = e["inventory"]
        if (
            e.get("status_name") != "no_ingredients"
            or not e.get("products_finished")
            or not inv.get("coal")
            or set(inv) - ({"coal", "iron-plate", "steel-plate"} if foundation else {"coal", "iron-plate"})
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
            reason="feed iron to the structure steel line"
            if feed_only
            else "feed the commissioned steel furnaces for the first launch",
        )
    return None


def _engine_surplus(ex, obs):
    """Reserve 50 steel for engines, split across both feeds when engines back up."""
    from .electric_engine_supply import _collect_surplus
    from .transport import xy

    engine, steel = "engine-unit", "steel-plate"
    row = ex.production_rows.state(engine) or {}
    if (
        row.get("phase") != "verified"
        or row.get("key") != engine
        or row.get("item") != engine
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not row.get("bar_set")
    ):
        return None
    board = ex.production_rows._board(obs) or {}
    published = board.get("blocks", {}).get("production_row_" + engine) or {}
    plan = row["plan"]
    chest = row["line"]["tail"]["chest"]
    # Route taps may update release metadata. Require identical published hardware.
    if (
        plan.get("clearance_world_id") != obs["world_id"]
        or published.get("entities") != plan["entities"]
        or not any(q["name"] == chest["name"] and xy(q) == xy(chest) for q in plan["entities"])
        or not any(
            e.get("unit_number")
            and e["name"] == chest["name"]
            and xy(e) == xy(chest)
            and e.get("inventory", {}).get(engine, 0) >= 100
            for e in obs["entities"]
        )
    ):
        return None
    lane = {xy(q): q.get("direction", 0) for q in plan["entities"] if q["name"] == "transport-belt"}
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and xy(e) in lane
        and lane[xy(e)] == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {steel}
    ]
    reason = "feed platform construction from surplus engine steel"
    action = _collect_surplus(obs, belts, steel, 50, reason)
    if action or sum((e.get("belt_inventory") or {}).get(engine, 0) for e in obs["entities"]) < 200:
        return action
    key = engine + "__belt"
    other = ex.production_rows.state(key) or {}
    if (
        other.get("phase") != "verified"
        or other.get("key") != key
        or other.get("item") != engine
        or other.get("world_id") != obs["world_id"]
        or other.get("catalog_fingerprint") != ex.catalog.fingerprint
        or other.get("line", {}).get("tail", {}).get("mode") != "belt"
        or other.get("plan", {}).get("clearance_world_id") != obs["world_id"]
        or board["blocks"].get("production_row_" + key) != other["plan"]
        or dict(block="steel_production", item=steel, kind="route_tap") not in other.get("sources", [])
    ):
        return None
    secondary = {
        xy(q): q.get("direction", 0)
        for q in other["plan"]["entities"]
        if q["name"] == "transport-belt" and xy(q) not in lane
    }
    extra = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and xy(e) in secondary
        and secondary[xy(e)] == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {steel}
    ]
    # Draw from one branch only. Do not count a shared tile twice.
    branches = sorted((belts, extra), key=lambda group: sum(e["belt_inventory"][steel] for e in group))
    if sum(e["belt_inventory"][steel] for e in branches[0]) < 25:
        return None
    return _collect_surplus(obs, branches[1], steel, 25, reason)


def _recover(ex, obs, state, furnaces):
    from .construction_supply import MAX_SOURCES, MAX_ITEMS
    from .transport import xy

    steel = "steel-plate"
    ready = [e for e in furnaces if (e.get("output_inventory") or {}).get(steel)][:MAX_SOURCES]
    count = sum(e["output_inventory"][steel] for e in ready)
    if count >= 20:
        return dict(
            type="take_many",
            item=steel,
            count=min(MAX_ITEMS, count),
            world_id=obs["world_id"],
            sources=[
                dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="output") for e in ready
            ],
            reason="collect a full foundation craft from the steel bank",
        )
    # A powered inserter row can feed all furnaces at once.
    arms = {xy(q): q.get("direction", 0) for q in state["bank"]["entities"] if q["name"] == "inserter"}
    for e in obs["entities"]:
        if (
            e["name"] == "inserter"
            and e.get("unit_number")
            and e.get("status_name") == "no_power"
            and e.get("electric_network_id")
            and xy(e) in arms
            and arms[xy(e)] == e.get("direction")
        ):
            return ex.site.reconnect_machine(ex.builder, obs, e)
    # The output belt can be severed beyond the furnaces. Draw only from the
    # published steel bank, never a mixed input or another consumer's branch.
    lane = {xy(q): q.get("direction", 0) for q in state["bank"]["entities"] if q["name"] == "transport-belt"}
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and xy(e) in lane
        and lane[xy(e)] == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {steel}
    ]
    belts = sorted(belts, key=lambda e: -e["belt_inventory"][steel])[:MAX_SOURCES]
    total = sum(e["belt_inventory"][steel] for e in belts)
    if total >= 40:
        return dict(
            type="take_many",
            item=steel,
            count=min(MAX_ITEMS, total - 20),
            world_id=obs["world_id"],
            sources=[
                dict(name=e["name"], position=e["position"], unit_number=e["unit_number"], kind="belt") for e in belts
            ],
            reason="share steel backed up at the furnaces with platform construction",
        )
    return None
