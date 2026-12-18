"""Share the red circuit feed after both consumers are commissioned."""

from copy import deepcopy

from . import mine_trunk
from .bus_lane import route_tap_tiles
from .production_rows import BLOCK_PREFIX
from .production_sources import FEEDERS
from .transport import xy

UNIT = "processing-unit"
RED = "advanced-circuit"


def share(rows, obs):
    state = rows.state(UNIT) or {}
    if (
        state.get("phase") != "verified"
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
            return _balance(rows, obs, state, tap)
    return None


def _target(state, obs, tap, catalog=None):
    # Once the silo itself is funded, fill the lab branch first until the
    # research ends. Surplus can still reach the processor branch.
    output = state.get("line", {}).get("output") or {}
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
    # not reserve the entire red stream. Keep up to twelve processor crafts
    # against greens, in addition to the refill threshold below.
    committed = green // 10
    if obs.get("research") == "rocket-silo":
        committed = min(committed, 24)
    spare = red - committed
    if spare >= 40:
        return "after"
    if spare <= 12:
        return "balanced"
    return tap["serve"]


def _balance(rows, obs, state, tap):
    target = _target(state, obs, tap, rows.catalog)
    original = dict(tap, serve="after" if target == "balanced" else "balanced")
    if not mine_trunk.tap_standing(obs, original):
        return None
    spec = tap["splitter"]
    tiles = route_tap_tiles(rows.root, obs["world_id"], tapped_block=tap["tapped_block"])
    expected = {k: spec[k] for k in ("name", "position", "direction")}
    if not tap["remove"] or any(tiles.get((p["x"], p["y"])) != expected for p in tap["remove"]):
        return None
    board = rows._board(obs)
    if not board:
        return None
    published = board["blocks"].get(BLOCK_PREFIX + UNIT)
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
        rows.save(UNIT, state)
    if rows._publish(obs, state) is None:
        return mine_trunk.configure(rows.builder, obs, tap)
    return None
