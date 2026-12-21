"""Share buffered coal with downstream steam banks and plastic production."""

from copy import deepcopy

from . import mine_trunk
from .advanced_circuits import _key
from .bus_lane import OWNER, _read, block_name
from .steam_restore import steam_split_ready, tapped_surplus
from .transport import xy


def _dry_plant(ex, obs):
    state = (ex.chemicals.state or {}).get("products", {}).get("plastic-bar", {})
    if (
        state.get("world_id") != obs["world_id"]
        or state.get("phase") != "verified"
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return False
    return any(
        e.get("recipe") == "plastic-bar"
        and e.get("unit_number")
        and state["bindings"].get(_key(e)) == e["unit_number"]
        and e.get("electric_network_connected")
        and e.get("status_name") == "item_ingredient_shortage"
        and (e.get("fluids") or {}).get("petroleum-gas", 0) >= 20
        and not e["inventory"].get("coal")
        for e in obs["entities"]
    )


def _variant(tap, serve):
    result = deepcopy(tap)
    result["serve"] = serve
    wanted = mine_trunk.tap_priorities(result)
    result["splitter"].update(wanted)
    for e in result["entities"]:
        if e["name"] == "splitter" and xy(e) == xy(result["splitter"]):
            e.update(wanted)
    return result


def _block(tap):
    area = mine_trunk.tap_area([e for e in tap["entities"] if e["name"] != "splitter"] or tap["entities"])
    return dict(mine_trunk.tap_plan(tap), reserved_area=area, owner=OWNER)


def _share_power(ex, obs):
    power = ex.power_coal_tap
    state = power.state
    tap = state.get("tap") or {}
    if (
        state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or tap.get("name") != "power:coal"
        or tap.get("owner") != "power"
        or not tap.get("built")
        or tap.get("serve") not in ("first", "balanced")
        or tap.get("trunk") != state.get("trunk")
    ):
        return None
    taps = mine_trunk.ledger(power.root, obs["world_id"])["trunks"].get(tap["trunk"], {}).get("taps", {})
    downstream = [(name, row) for name, row in taps.items() if row.get("built") and row.get("along", -1) > tap["along"]]
    first = min(downstream, key=lambda pair: pair[1]["along"], default=None)
    opening = tap["serve"] == "first"
    # Only an immediately downstream priority steam tap can use the lower
    # opening threshold. A materials branch must still wait for seven loads.
    steam = (
        first
        and first[0].startswith("steam:coal:")
        and first[1].get("owner") == "steam_expansion"
        and first[1].get("trunk") == tap["trunk"]
        and first[1].get("serve") == "first"
        and mine_trunk.tap_standing(obs, first[1])
    )
    share = power._boiler_fuelled(obs) and (
        steam_split_ready(ex, obs, opening=opening)
        if steam
        else any(
            (name.startswith("steam:coal:") or name in (block_name("coal"), "dedicated_materials:coal"))
            and mine_trunk.tap_standing(obs, row)
            for name, row in downstream
        )
        and tapped_surplus(ex, obs, plastic=opening)
    )
    desired = _variant(tap, "balanced" if share else "first")
    other = _variant(tap, "first" if share else "balanced")
    if not any(mine_trunk.tap_standing(obs, v) for v in (desired, other)):
        return None
    board = _read(power.root / "pcb-board.json")
    name, block = power._block(desired)
    recorded = taps.get(tap["name"])
    if (
        board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or board.get("blocks", {}).get(name) not in (block, power._block(other)[1])
        or recorded not in [{k: v for k, v in row.items() if k != "frame"} for row in (desired, other)]
    ):
        return None
    if (
        desired == tap
        and board["blocks"][name] == block
        and recorded == {k: v for k, v in desired.items() if k != "frame"}
    ):
        return mine_trunk.configure(ex.builder, obs, desired)
    if desired != tap:
        state["tap"] = desired
        power._save()
    if mine_trunk.record_tap(power.root, obs["world_id"], desired, block=(name, block)) is None:
        return mine_trunk.configure(ex.builder, obs, desired)
    return None


def _target(ex, obs, lane, tap):
    state = lane.state
    # Start sharing above seven full loads, restore trunk priority below four.
    target = tap["serve"]
    if any(e["name"] == "boiler" and e.get("status_name") == "no_fuel" for e in obs["entities"]):
        target = "after"
    elif target == "balanced":
        if not tapped_surplus(ex, obs):
            target = "after"
    elif state["phase"] == "build":
        # Proof must still witness real coal at the tail. Open the branch
        # when the complete lane is waiting only for that first delivery.
        lane.proof(obs)
        if (lane.last_proof_failure or {}).get("reason") == "bus_lane_tail_without_item" and tapped_surplus(
            ex, obs, plastic=True
        ):
            target = "balanced"
    elif _dry_plant(ex, obs) and tapped_surplus(ex, obs, plastic=True):
        target = "balanced"
    return target


def _materials(ex, obs, lane):
    """The lane may use the second port of the brick coal hub instead of its own tap."""
    supply = getattr(ex, "material_supply", None)
    state = getattr(supply, "state", None) or {}
    entry = state.get("supplies", {}).get("coal", {})
    tap = entry.get("tap") or {}
    world = obs["world_id"]
    if (
        not entry
        or entry.get("mode") != "trunk_tap"
        or entry.get("phase") != "verified"
        or any(
            q.get("world_id") != world or q.get("catalog_fingerprint") != ex.catalog.fingerprint for q in (state, entry)
        )
        or not supply._entry_valid(entry, world, "coal")
        or not entry.get("ports", {}).get("coal")
        or entry["ports"]["coal"] != lane.state["source"].get("port")
        or tap.get("name") != "dedicated_materials:coal"
        or tap.get("owner") != "dedicated_materials"
        or tap.get("trunk") != ex.power_coal_tap.state["trunk"]
        or not tap.get("built")
        or tap.get("serve") not in ("after", "balanced")
    ):
        return None
    units = {(q["name"], xy(q)): q["unit_number"] for q in entry["entity_units"]}
    live = {(e["name"], xy(e)): e.get("unit_number") for e in obs["entities"]}
    if any(
        not units.get(k) or units[k] != live.get(k) for k in ((q["name"], xy(q)) for q in supply._trunk_hardware(entry))
    ):
        return None
    desired = _variant(tap, _target(ex, obs, lane, tap))
    other = _variant(tap, "after" if desired["serve"] == "balanced" else "balanced")
    variants = (desired, other)
    name, block = supply._trunk_block(dict(entry, tap=desired))
    board = _read(lane.root / "pcb-board.json")
    blocks = board.get("blocks", {})
    recorded = mine_trunk.ledger(lane.root, world)["trunks"].get(tap["trunk"], {}).get("taps", {}).get(tap["name"])
    if (
        board.get("world_id") != world
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or blocks.get(block_name("coal")) != lane.state["plan"]
        or blocks.get(name) not in (block, supply._trunk_block(dict(entry, tap=other))[1])
        or recorded not in [{k: v for k, v in t.items() if k != "frame"} for t in variants]
        or not any(mine_trunk.tap_standing(obs, t) for t in variants)
    ):
        return None
    if desired != tap:
        entry["tap"] = desired
        supply._save()
    if mine_trunk.record_tap(lane.root, world, desired, block=(name, block)) is None:
        return mine_trunk.configure(ex.builder, obs, desired)
    return None


def balance(ex, obs):
    power = getattr(getattr(ex, "power_coal_tap", None), "state", None)
    if not isinstance(power, dict) or power.get("phase") != "done" or ex.game.backend != "assisted":
        return None
    if obs["tick"] < getattr(ex, "next_coal_split", 0):
        return None
    ex.next_coal_split = obs["tick"] + 300
    action = _share_power(ex, obs)
    if action is not None:
        return action
    lane = ex.bus_lane("coal")
    state = lane.state or {}
    source = state.get("source", {})
    tap = source.get("tap") or {}
    name = block_name("coal")
    if (
        state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or state.get("phase") not in ("build", "verified")
    ):
        return None
    if source.get("kind") == "board_port":
        return _materials(ex, obs, lane)
    if (
        source.get("kind") != "mine_trunk_tap"
        or tap.get("name") != name
        or tap.get("trunk") != power.get("trunk")
        or tap.get("serve") not in ("after", "balanced")
        or not tap.get("built")
    ):
        return None
    target = _target(ex, obs, lane, tap)
    if target == tap["serve"] and mine_trunk.tap_standing(obs, tap):
        return None
    desired = _variant(tap, target)
    # A restart can leave the lane, trunk ledger, board or native splitter one update behind.
    other = _variant(tap, "balanced" if target == "after" else "after")
    if not any(mine_trunk.tap_standing(obs, v) for v in (desired, other)):
        return None
    board = _read(lane.root / "pcb-board.json")
    blocks = board.get("blocks", {})
    ledger = mine_trunk.ledger(lane.root, obs["world_id"])
    recorded = ledger["trunks"].get(tap["trunk"], {}).get("taps", {}).get(name)
    if (
        board.get("world_id") != obs["world_id"]
        or board.get("catalog_fingerprint") != ex.catalog.fingerprint
        or blocks.get(name) != state["plan"]
        or blocks.get(name + ":tap") not in (_block(desired), _block(other))
        or recorded not in [{k: v for k, v in row.items() if k != "frame"} for row in (desired, other)]
    ):
        return None
    if desired != tap:
        source["tap"] = desired
        lane._save()
    if lane._publish(obs) is None:
        return mine_trunk.configure(ex.builder, obs, desired)
    return None
