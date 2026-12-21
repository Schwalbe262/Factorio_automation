"""Share the red circuit feed during processor commissioning and production."""

from copy import deepcopy
from math import ceil

from .industrial_targets import PURPLE_RESEARCH
from . import mine_trunk
from .bus_lane import route_tap_tiles
from .production_rows import BLOCK_PREFIX
from .production_sources import FEEDERS
from .transport import xy

UNIT = "processing-unit"
RED = "advanced-circuit"


def _commissioned_feed(rows, obs, *, first_craft=False):
    state = rows.state(UNIT) or {}
    # Adding a slot reopens the row while its original input tap stays live.
    ready = state.get("phase") == "build" and (state.get("extended") or first_craft) and state.get("bar_set")
    if (
        (state.get("phase") != "verified" and not ready)
        or state.get("refit")
        or state.get("item") != UNIT
        or state.get("key") != UNIT
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != rows.catalog.fingerprint
    ):
        return None
    for tap in state.get("route_taps") or []:
        if (
            tap.get("kind") == "route_tap"
            and tap.get("item") == RED
            and tap.get("tapped_block") == FEEDERS[RED][1]
            and tap.get("serve") in ("after", "balanced")
            and tap.get("released")
            and tap.get("built")
        ):
            return state, tap
    return None


def processor_rate(state, obs):
    """Estimate row throughput from its base rate and installed normal speed modules."""
    main = state.get("line", {}).get("main") or {}
    base = main.get("rated_per_minute", state.get("rate", 4.5))
    sites = {
        xy(e) for e in main.get("entities", ()) if e.get("recipe") == UNIT and e.get("name") == "assembling-machine-2"
    }
    if (
        not sites
        or len(sites) != main.get("count")
        or not state.get("world_id")
        or state["world_id"] != obs.get("world_id")
    ):
        return base
    # Observation aggregates all machine inventories. Speed modules are neither
    # ingredients nor outputs of this recipe, so only the module slots hold them.
    modules = {
        xy(e): min(2, (e.get("inventory") or {}).get("speed-module", 0))
        for e in obs["entities"]
        if e.get("recipe") == UNIT
        and e.get("name") == "assembling-machine-2"
        and e.get("unit_number")
        and xy(e) in sites
    }
    return round(base * (1 + 0.2 * sum(modules.values()) / len(sites)), 6)


def processor_crafts_to_reserve(state, obs):
    """Protect at least ten crafts or one minute, crediting stock during purple science."""
    buffer = max(10, ceil(processor_rate(state, obs)))
    if obs.get("research") not in PURPLE_RESEARCH:
        return buffer
    output = state.get("line", {}).get("output") or {}
    if (
        output.get("item") != UNIT
        or output.get("direction") != "output"
        or output.get("name") not in ("wooden-chest", "iron-chest", "steel-chest")
        or output not in state["plan"].get("ports", [])
    ):
        return buffer
    for e in obs["entities"]:
        if e["name"] == output["name"] and e.get("unit_number") and e["position"] == output["position"]:
            return max(1, buffer - e.get("inventory", {}).get(UNIT, 0))
    return buffer


def share(rows, obs, *, first_craft=False):
    feed = _commissioned_feed(rows, obs, first_craft=first_craft)
    return _balance(rows, obs, *feed) if feed else None


def surplus_for_science(ex, obs):
    """Reclaim stranded processor stock after the splitter has switched to labs."""
    from .construction_supply import COLLECT_BATCH, MAX_SOURCES
    from .parallel_science import producing_units, PACK

    rows = ex.production_rows
    blue = getattr(getattr(ex, "blue", None), "state", {}) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != rows.catalog.fingerprint
    ):
        return None
    feed = _commissioned_feed(rows, obs)
    if not feed:
        return None
    state, tap = feed
    if tap["serve"] != "after" or not mine_trunk.tap_standing(obs, tap):
        return None
    units = set(blue.get("commissioning_proof", {}).get("science_units", [])) | producing_units(ex, obs)
    targets = [
        e
        for e in obs["entities"]
        if e.get("recipe") == PACK
        and e.get("unit_number") in units
        and e.get("electric_network_connected")
        and e.get("status_name") == "item_ingredient_shortage"
        and e["inventory"].get(RED, 0) < 3
        and e["inventory"].get("engine-unit", 0) >= 2
        and e["inventory"].get("sulfur")
        and not e["inventory"].get(PACK)
    ]
    if not targets or (rows._board(obs) or {}).get("blocks", {}).get(BLOCK_PREFIX + UNIT) != state["plan"]:
        return None
    held = obs.get("inventory", {}).get(RED, 0)
    if held >= COLLECT_BATCH:
        target = min(targets, key=lambda e: (e["inventory"].get(RED, 0), e["unit_number"]))
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            unit_number=target["unit_number"],
            inventory="crafter_input",
            item=RED,
            count=COLLECT_BATCH,
            reason="supply blue science with spare red circuits",
        )
    tiles = {xy(e): e.get("direction", 0) for e in state["plan"]["entities"] if e["name"] == "transport-belt"}
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and tiles.get(xy(e)) == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {RED}
    ]
    count = min(3, len(targets)) * COLLECT_BATCH
    belts.sort(key=lambda e: -e["belt_inventory"][RED])
    # Leave at least 50 processor crafts. Do not borrow against incoming greens.
    stock = sum(e["belt_inventory"][RED] for e in belts)
    greens = sum(
        (e.get("belt_inventory") or {}).get("electronic-circuit", 0)
        for e in obs["entities"]
        if e["name"] == "transport-belt" and xy(e) in tiles
    )
    if stock - count < 100 + greens // 10 or sum(e["belt_inventory"][RED] for e in belts[:MAX_SOURCES]) < count:
        return None
    return dict(
        type="take_many",
        item=RED,
        count=count,
        world_id=obs["world_id"],
        sources=[
            dict(kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"])
            for e in belts[:MAX_SOURCES]
        ],
        reason="recover surplus red circuits from the processor branch",
    )


def _target(state, obs, tap, catalog=None):
    from .rocket_feed import launch_verified

    # Once the silo itself is funded, fill the lab branch first until the
    # research ends. Surplus can still reach the processor branch.
    output = state.get("line", {}).get("output") or {}
    if (
        catalog
        and launch_verified(obs)
        and output.get("item") == UNIT
        and output.get("direction") == "output"
        and output in state["plan"].get("ports", [])
        and output.get("name") in ("wooden-chest", "iron-chest", "steel-chest")
    ):
        tech = catalog.technologies.get(obs.get("research")) or {}
        if any(i["name"] == "chemical-science-pack" for i in tech.get("ingredients", [])):
            # Let the science line take reds first once two more launches
            # are funded. Restore sharing at one launch to avoid oscillation.
            parts = catalog.entities.get("rocket-silo", {}).get("rocket_parts_required", 0)
            cost = sum(
                i["amount"] for i in catalog.recipes.get("rocket-part", {}).get("ingredients", []) if i["name"] == UNIT
            )
            stock = next(
                (
                    e["inventory"].get(UNIT, 0)
                    for e in obs["entities"]
                    if e["name"] == output["name"]
                    and e.get("unit_number")
                    and e["position"] == output["position"]
                    and e.get("inventory")
                ),
                0,
            )
            if (
                parts > 0
                and cost > 0
                and (stock >= 2 * parts * cost or (tap["serve"] == "after" and stock > parts * cost))
            ):
                return "after"
    if obs.get("research") == "rocket-silo" and output.get("item") == UNIT and catalog:
        recipe = catalog.recipes.get("rocket-silo", {})
        needed = sum(i["amount"] for i in recipe.get("ingredients", []) if i["name"] == UNIT)
        if needed > 0 and any(
            e["name"] == output["name"] and xy(e) == xy(output) and e.get("inventory", {}).get(UNIT, 0) >= needed
            for e in obs["entities"]
        ):
            return "after"
    # Budget ten green circuits per red. A blocked processor can otherwise
    # fill hundreds of belt tiles with the labs' only circuit supply.
    tiles = {xy(e) for e in state["plan"]["entities"] if e["name"] == "transport-belt"}
    red = green = 0
    for e in obs["entities"]:
        stock = e.get("belt_inventory")
        if stock and e["name"] == "transport-belt" and xy(e) in tiles:
            red += stock.get(RED, 0)
            green += stock.get("electronic-circuit", 0)
    # During the thousand-pack silo research, a long belt of greens should
    # not reserve the entire red stream. The refill threshold contributes
    # six crafts toward two minutes at the upgraded row rate.
    committed = green // 10
    if obs.get("research") == "rocket-silo":
        committed = min(committed, max(24, 2 * ceil(2 * processor_rate(state, obs)) - 12))
    spare = red - committed
    if spare >= 40:
        return "after"
    if spare <= 12:
        return "balanced"
    return tap["serve"]


def _balance(rows, obs, state, tap):
    target = _target(state, obs, tap, rows.catalog)
    return publish_split(
        rows, obs, state, tap, key=UNIT, target=target, prior="after" if target == "balanced" else "balanced"
    )


def publish_split(rows, obs, state, tap, *, key, target, prior):
    """Publish a verified route priority before requesting its native change."""
    original = dict(tap, serve=prior)
    if not mine_trunk.tap_standing(obs, original):
        return None
    spec = tap["splitter"]
    tiles = route_tap_tiles(rows.root, obs["world_id"], tapped_block=tap.get("tapped_block"))
    expected = {k: spec[k] for k in ("name", "position", "direction")}
    if not tap["remove"] or any(tiles.get((p["x"], p["y"])) != expected for p in tap["remove"]):
        return None
    board = rows._board(obs)
    if not board:
        return None
    published = board["blocks"].get(BLOCK_PREFIX + key)
    previous = deepcopy(state["plan"])
    matches = [e for e in previous["entities"] if e["name"] == "splitter" and xy(e) == xy(spec)]
    if len(matches) != 1 or matches[0].get("direction") != spec["direction"]:
        return None
    matches[0].update(mine_trunk.tap_priorities(original))
    # A restart between state and board publication may leave the old priority.
    if published != previous and published != state["plan"]:
        return None
    changed = tap["serve"] != target
    tap["serve"] = target
    wanted = mine_trunk.tap_priorities(tap)
    spec.update(wanted)
    for e in tap["entities"] + state["plan"]["entities"]:
        if e["name"] == "splitter" and xy(e) == xy(spec):
            e.update(wanted)
    if changed:
        rows.save(key, state)
    if rows._publish(obs, state) is None:
        return mine_trunk.configure(rows.builder, obs, tap)
    return None
