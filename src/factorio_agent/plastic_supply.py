"""Move excess plastic from a backed-up structure branch to starved red circuits."""

from .advanced_circuits import _key
from .construction_supply import COLLECT_BATCH, MAX_SOURCES
from .mine_trunk import tap_standing

PLASTIC = "plastic-bar"
LDS = "low-density-structure"
RED = "advanced-circuit"
RESERVE = 150  # thirty more structures after the output chest is emptied


def redistribute(ex, obs):
    red = getattr(getattr(ex, "advanced_circuits", None), "state", {}) or {}
    if red.get("phase") != "verified":
        return None
    row = ex.production_rows.state(LDS) or {}
    if row.get("key") != LDS or row.get("item") != LDS:
        return None
    for state in (red, row):
        if (
            state.get("phase") != "verified"
            or state.get("world_id") != obs["world_id"]
            or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        ):
            return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    target = next(
        (
            e
            for spec in red["core"]["red_machines"]
            if (e := live.get(_key(spec)))
            and red["bindings"].get(_key(spec)) == e["unit_number"]
            and e.get("recipe") == RED
            and e.get("electric_network_connected")
            and e.get("status_name") == "item_ingredient_shortage"
            and e["inventory"].get("electronic-circuit", 0) >= 2
            and e["inventory"].get("copper-cable", 0) >= 4
            and e["inventory"].get(PLASTIC, 0) < 2
        ),
        None,
    )
    if not target:
        return None
    held = obs["inventory"].get(PLASTIC, 0)
    if held >= COLLECT_BATCH:
        return dict(
            type="insert",
            name=target["name"],
            position=target["position"],
            inventory="crafter_input",
            item=PLASTIC,
            count=min(20, held),
            reason="restore plastic to the bound advanced circuit assembler",
        )
    chest = row["line"]["tail"].get("chest")
    if not chest or not live.get(_key(chest)):
        return None
    machines = [live.get(_key(spec), {}) for spec in row["line"]["entities"] if spec.get("recipe") == LDS]
    if not machines or any(e.get("recipe") != LDS for e in machines):
        return None
    reserve = RESERVE
    if not (
        live[_key(chest)].get("inventory", {}).get(LDS, 0) >= 50
        and all(e.get("status_name") == "full_output" for e in machines)
    ):
        # Only divert from a running branch with two recipes already loaded per machine.
        if not obs.get("research") or any(
            e.get("status_name") != "working" or e.get("inventory", {}).get(PLASTIC, 0) < 10 for e in machines
        ):
            return None
        reserve = 60 * len(machines)
    if not any(t.get("item") == PLASTIC and t.get("built") and tap_standing(obs, t) for t in row.get("route_taps", [])):
        return None
    belts = [
        e
        for spec in row["plan"]["entities"]
        if spec["name"] == "transport-belt"
        and (e := live.get(_key(spec)))
        and e["direction"] == spec["direction"]
        and set(e.get("belt_inventory") or {}) == {PLASTIC}
    ]

    def stock(e):
        return e["belt_inventory"][PLASTIC]

    chosen = sorted(belts, key=stock, reverse=True)[:MAX_SOURCES]
    count = min(40, sum(map(stock, belts)) - reserve, sum(map(stock, chosen)))
    if count < COLLECT_BATCH:
        return None
    return dict(
        type="take_many",
        item=PLASTIC,
        count=count,
        world_id=obs["world_id"],
        sources=[
            dict(kind="belt", name=e["name"], position=e["position"], unit_number=e["unit_number"]) for e in chosen
        ],
        reason="rebalance surplus plastic from the buffered structure line",
    )
