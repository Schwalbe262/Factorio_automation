"""Make room in verified stock chests for the first silo, its parts and payload."""

import json
import math
from collections import Counter

from .blocks.stock_tail import BAR_RECHECK_TICKS
from .production_rows import BAR_LUA
from .rocket_stages import silo_spec, stage_items


def quantities(catalog):
    spec = silo_spec(catalog)
    result = Counter(spec["silo_ingredients"])
    result.update(stage_items(spec)["rocket_parts"])
    payload = catalog.recipes.get(spec.get("payload_recipe"), {})
    for ingredient in payload.get("ingredients", []):
        if ingredient.get("type", "item") == "item":
            result[ingredient["name"]] += ingredient["amount"]
    return result


def expand(ex, obs):
    if not obs.get("technologies", {}).get("advanced-material-processing-2"):
        return None
    rows = getattr(ex, "production_rows", None)
    if not rows or obs["tick"] < getattr(ex, "next_launch_stock", 0):
        return None
    ex.next_launch_stock = obs["tick"] + BAR_RECHECK_TICKS
    if any(e.get("name") == "rocket-silo" for e in obs["entities"]):
        return None
    board = rows._board(obs)
    if not board:
        return None
    for item, amount in quantities(ex.catalog).items():
        stack = ex.catalog.items.get(item, {}).get("stack_size")
        if not stack or amount <= stack * 2:
            continue
        state = rows.state(item)
        if (
            state.get("phase") != "verified"
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
            or board["blocks"].get("production_row_" + item) != state["plan"]
        ):
            continue
        chest = state["line"]["tail"].get("chest")
        if not chest:
            continue
        payload = json.dumps(json.dumps({"name": chest["name"], "position": chest["position"]}))
        native = ex.game.query(BAR_LUA.replace("PAYLOAD", payload))
        if not native.get("ok"):
            continue
        slots = min(native["size"], math.ceil(amount / stack))
        if native["slots"] < slots:
            ex.next_launch_stock = obs["tick"] + 60
            return dict(
                type="bar",
                name=chest["name"],
                position=chest["position"],
                slots=slots,
                reason="reserve stock chest space for first launch materials",
            )
    return None
