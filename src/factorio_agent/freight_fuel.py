"""Feed both locomotives from a trunk-priority coal split at the home station."""

import json

from . import freight_track as track, freight_terminals, mine_trunk, transport
from .board import surface_conflict
from .core.deterministic_builder import _plan, coal_fuel_value
from .core.deterministic_state import _atomic_json
from .freight_feed import _advance, _continuous
from .planning import preflight
from .site.freight import feeder_obstacles
from .site.geometry import plan_rect
from .steam_expansion import _tap_sides
from .transport import xy

CAPABILITY = "freight_fuel"
TAP = "freight:coal"
BLOCK = "freight_fuel_tap"


def station_layers(ex, obs, dest, end):
    master = ex.site.plan(obs["world_id"])
    stations, rail = feeder_obstacles(master)
    # The inlet can lie beyond both the cargo belt and the platform track.
    # Surface belts get normal crossing checks. Only straight track can be
    # added to the forced tunnel layer, never a stop, chest or inserter.
    rows = master.freight_stations()[end]["entities"]
    rail.update((x + 0.5, y + 0.5) for q in rows if q["name"] == "straight-rail" for x, y in plan_rect(q).tiles())
    cargo = {xy(e) for e in obs["entities"] if e["name"] == "transport-belt"}
    keep_clear = stations - rail - cargo - {_advance(xy(dest), dest["facing"], -i) for i in range(3)}
    return keep_clear, rail


def _prepare(ex, obs, root, board, bank, dest, route):
    key = mine_trunk.trunk_key(bank)
    keep_clear, rail = station_layers(ex, obs, dest, "unload")
    chosen = {}
    attempts = 0
    protected = {xy(q) for k, v in board["blocks"].items() if k.startswith("freight_") for q in v["entities"]}

    def connect(tap):
        nonlocal attempts
        if chosen or attempts >= 6 or any((p["x"], p["y"]) in protected for p in tap["remove"]):
            return False
        if surface_conflict(ex.builder, obs, board["blocks"], tap["entities"]):
            return False
        if not preflight(ex.game, ex.builder, obs, tap["entities"], ignored_units=tuple(tap["remove_units"])).get("ok"):
            return False
        attempts += 1
        link = transport.plan_connection(
            ex.game, ex.builder, obs, tap["port"], dest, tap["entities"], tunnel_under=rail, keep_clear=keep_clear
        )
        if not link.get("ok"):
            return False
        # The tap owns the first tile. The station already owns the last one.
        rows = list(reversed(link["entities"][1:]))
        if len(rows) < 2 or xy(rows[0]) != xy(dest):
            return False
        plan = _plan(
            rows,
            [tap["port"], dest],
            owner=CAPABILITY,
            route=route,
            tap=tap,
            underground_pairs=link["underground_pairs"],
        )
        if not _continuous(plan, tap["port"]) or track._conflict(ex, obs, board, plan):
            return False
        chosen.update(plan)
        return True

    # Budget both engines at full power, even though they face opposite ways.
    power = ex.catalog.entities.get("locomotive", {}).get("energy_usage") or 10_000
    candidates = []

    def collect(tap):
        candidates.append(tap)
        return False

    mine_trunk.plan_tap(
        bank,
        obs,
        owner=CAPABILITY,
        name=TAP,
        demand=2 * power * 3600 / coal_fuel_value(ex.catalog),
        serve="after",
        sides=_tap_sides(bank["plan"]["ports"][0], dest),
        stations=mine_trunk.stations(root, obs["world_id"], key),
        accept=collect,
    )

    def distance(tap):
        return sum(abs(a - b) for a, b in zip(xy(tap["port"]), xy(dest)))

    for candidate in sorted(candidates, key=distance):
        if connect(candidate) or attempts >= 6:
            break
    return chosen


def _switch(ex, obs, root, tap):
    # Release old ownership only when the guarded, fully stocked mine is ready.
    action = mine_trunk.cutover(ex.builder, obs, tap)
    if action and action.get("type") == "mine" and action.get("expected_entity_unit") in tap["remove_units"]:
        changed = mine_trunk.release_trunk_belts(root, obs["world_id"], tap)
        if "smelting_district" in changed:
            ex.smelting.state = json.loads((root / "smelting-district.json").read_text(encoding="utf-8"))
        if changed:
            ex.outposts.state = json.loads((root / "mining-outposts.json").read_text(encoding="utf-8"))
    if tap.get("built"):
        mine_trunk.record_tap(root, obs["world_id"], tap)
    return action


def _run(ex, obs, params, verify):
    def blocked(reason):
        return dict(status="blocked", reason=reason)

    ctx = track._context(ex, obs, params)
    if not ctx:
        return blocked("freight_fuel_route_changed")
    path, board, _ = ctx
    root, blocks = path.parent, board["blocks"]
    mining = mine_trunk._read(root / "mining-outposts.json")
    if mining.get("world_id") != obs["world_id"]:
        return blocked("freight_fuel_wrong_mining_world")
    plan = blocks.get(CAPABILITY)
    live = {xy(e): e for e in obs["entities"] if e["name"] in ("transport-belt", "underground-belt")}
    if plan:
        tap = plan["tap"]
        if (
            plan["route"] != params["route"]
            or blocks.get(BLOCK) != dict(mine_trunk.tap_plan(tap), owner=CAPABILITY)
            or tap["port"].get("item") != "coal"
            or not mine_trunk.find_bank(mining.get("banks"), tap["trunk"])
            or mine_trunk.priority_side(tap) != "trunk"
            or not _continuous(plan, tap["port"])
        ):
            return blocked("freight_fuel_plan_changed")
        # Finish an interrupted replacement even if the plant lost power.
        if (
            not verify
            and not mine_trunk.tap_standing(obs, tap)
            and any((p["x"], p["y"]) not in live for p in tap["remove"])
        ):
            return _switch(ex, obs, root, tap) or blocked("freight_fuel_tap_incomplete")
    if not freight_terminals.proof(ex, obs, {}, params):
        return blocked("freight_fuel_terminal_changed")
    dest = next(p for p in blocks["freight_unload"]["ports"] if p["direction"] == "input" and p["item"] == "coal")
    if plan is None:
        bank = mine_trunk.patch_bank(mining.get("banks"), "coal", mine_trunk.patch_seed(obs, "coal"))
        if verify or not bank or BLOCK in blocks:
            return blocked("freight_fuel_coal_bank_required")
        plan = _prepare(ex, obs, root, board, bank, dest, params["route"])
        if not plan:
            return blocked("freight_fuel_no_coal_route")
        tap = plan["tap"]
    bank = mine_trunk.find_bank(mining.get("banks"), tap["trunk"])
    if not bank or not bank.get("ready") or plan["ports"][1] != dest:
        return blocked("freight_fuel_endpoint_changed")
    if not transport.surface_pipe_proof(ex.game, obs, plan)["ok"]:
        return blocked("freight_fuel_pipe_changed")
    missing = []
    for row in plan["entities"] + tap["entities"]:
        if row["name"] == "splitter":
            continue
        e = live.get(xy(row))
        if not e:
            if row in plan["entities"]:
                missing.append(row)
        elif (
            not e.get("unit_number")
            or e["name"] != row["name"]
            or e["direction"] != row["direction"]
            or set(e.get("belt_inventory") or {}) - {"coal"}
        ):
            return blocked("freight_fuel_belt_changed")
    if missing:
        if verify:
            return blocked("freight_fuel_belt_incomplete")
        check = track._survey(ex, obs, missing)
        if not check.get("ok"):
            return check
        if CAPABILITY not in blocks:
            blocks[CAPABILITY] = plan
            blocks[BLOCK] = dict(mine_trunk.tap_plan(tap), owner=CAPABILITY)
            _atomic_json(path, board)
        mine_trunk.record_tap(root, obs["world_id"], tap)
        return ex.builder.ensure_plan(
            obs, _plan(missing, [], clear_obstacles=check["clear_obstacles"], clearance_world_id=obs["world_id"])
        )
    if not transport.underground_proof(obs, plan):
        return blocked("freight_fuel_tunnel_changed")
    if not verify:
        action = _switch(ex, obs, root, tap)
        if action:
            return action
    if not mine_trunk.tap_standing(obs, tap):
        return blocked("freight_fuel_priority_unverified")
    # Both pickups must actually hold coal, not merely have powered inserters.
    pickups = []
    for arm in blocks["freight_unload"]["entities"]:
        if arm["name"] == "inserter":
            belt = live.get(_advance(xy(arm), arm["direction"]), {})
            contents = belt.get("belt_inventory") or {}
            if set(contents) - {"coal"}:
                return blocked("freight_fuel_pickup_contaminated")
            pickups.append(contents.get("coal", 0))
    if len(pickups) != 2 or not all(pickups):
        return dict(status="waiting", reason="freight_fuel_awaiting_surplus_coal")
    return dict(
        status="succeeded",
        reason="freight_fuel_supplied",
        evidence=dict(route=params["route"], tick=obs["tick"], coal_at_pickups=pickups),
    )


def step(ex, obs, params):
    return _run(ex, obs, params, False)


def proof(ex, obs, result, params):
    return _run(ex, obs, params, True).get("evidence")
