"""Side-load a dedicated district feeder without replacing its working belts."""

import json

from . import freight_terminals, freight_track, transport
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .routing import VECTORS
from .site.freight import feeder_obstacles
from .transport import xy

CAPABILITY = "freight_feed"


def _advance(pos, direction, distance=1):
    dx, dy = VECTORS[direction]
    return pos[0] + dx * distance, pos[1] + dy * distance


def _straight_taps(blocks, item, live):
    """Only cross a known single-resource trunk tap along the original lane."""
    lanes = set()
    for block in blocks.values():
        if block.get("layout_policy") != "pcb-mine-trunk-tap-v1" or {p.get("item") for p in block.get("ports", [])} != {
            item
        }:
            continue
        for row in block["entities"]:
            if row["name"] != "splitter":
                continue
            e = live.get(xy(row))
            direction = row["direction"]
            if not e or e["name"] != "splitter" or not e.get("unit_number") or e["direction"] != direction:
                continue
            for side in (-4, 4):
                lanes.add((_advance(xy(row), (direction + side) % 16, 0.5), direction))
    return lanes


def receivers(district, source, item, live, *, taps=()):
    """Follow the original single-item belt up to a mixer or unknown split."""
    if source.get("item") != item or source.get("direction") != "output":
        return
    rows = {xy(e): e for e in district["entities"] if e["name"] in ("transport-belt", "underground-belt")}
    tunnels = {tuple(p["input"]): tuple(p["output"]) for p in district.get("underground_pairs", [])}
    (x0, y0), (x1, y1) = district["reserved_area"]
    pos, heading = xy(source), source["facing"]
    seen = set()
    while pos not in seen:
        if x0 <= pos[0] < x1 and y0 <= pos[1] < y1:
            return
        if pos not in rows:
            if not seen or (pos, heading) not in taps:
                return
            seen.add(pos)
            pos = _advance(pos, heading)
            continue
        row, belt = rows[pos], live.get(pos)
        if (
            not belt
            or not belt.get("unit_number")
            or belt["name"] != row["name"]
            or belt["direction"] != row["direction"]
        ):
            return
        if set(belt.get("belt_inventory") or {}) - {item}:
            return
        direction = row["direction"]
        if seen and direction == heading and row["name"] == "transport-belt":
            for turn in (-4, 4):
                facing = (direction + turn) % 16
                x, y = _advance(pos, facing, -1)
                if (x, y) not in rows and not (x0 <= x < x1 and y0 <= y < y1):
                    yield dict(kind="item", item=item, position=dict(x=x, y=y), facing=facing, direction="input")
        seen.add(pos)
        heading = direction
        if pos in tunnels:
            peer = live.get(tunnels[pos])
            if (
                not peer
                or not belt.get("underground_pair_verified")
                or belt.get("underground_neighbour", {}).get("unit_number") != peer.get("unit_number")
            ):
                return
            pos = tunnels[pos]
        else:
            pos = _advance(pos, direction)


def _prepare(ex, obs, board, source, targets, route):
    master = ex.site.plan(obs["world_id"])
    stations, rail = feeder_obstacles(master)
    # Keep the coal inlet and its two approach tiles free for the fuel run.
    inlet = next(p for p in board["blocks"]["freight_unload"]["ports"] if p["direction"] == "input")
    fuel = {_advance(xy(inlet), inlet["facing"], -i) for i in (1, 2)}
    escape = {_advance(xy(source), source["facing"], i) for i in (1, 2)}
    keep_clear = (stations - escape - {xy(source)}) | fuel
    start = xy(source)

    def distance(port):
        return sum(abs(x - y) for x, y in zip(start, xy(port)))

    for dest in sorted(targets, key=distance)[:8]:
        link = transport.plan_connection(
            ex.game, ex.builder, obs, source, dest, tunnel_under=rail, keep_clear=keep_clear
        )
        if not link.get("ok"):
            continue
        # The first tile belongs to the station. Build back from the junction.
        rows = list(reversed(link["entities"][1:]))
        if not rows or xy(rows[0]) != xy(dest) or rows[0]["direction"] != dest["facing"]:
            continue
        plan = _plan(rows, [source, dest], owner=CAPABILITY, route=route, underground_pairs=link["underground_pairs"])
        if not freight_track._conflict(ex, obs, board, plan):
            return plan
    return None


def _continuous(plan, source):
    """Check the persisted, downstream-first order including buried spans."""
    pos = _advance(xy(source), source["facing"])
    pairs = {tuple(q["input"]): tuple(q["output"]) for q in plan["underground_pairs"]}
    rows = plan["entities"]
    for row in reversed(rows):
        if xy(row) != pos:
            return False
        pos = pairs.get(pos, _advance(pos, row["direction"]))
    junction = plan["ports"][1]
    return bool(rows) and xy(rows[0]) == xy(junction) and rows[0]["direction"] == junction["facing"]


def _run(ex, obs, params, verify):
    def blocked(reason):
        return dict(status="blocked", reason=reason)

    if not freight_terminals.proof(ex, obs, {}, params):
        return blocked("freight_terminals_not_powered")
    ctx = freight_track._context(ex, obs, params)
    if not ctx:
        return blocked("freight_route_changed")
    path, board, line = ctx
    blocks = board["blocks"]
    state = path.parent / "smelting-district.json"
    district = blocks.get("smelting_district")
    if not state.exists() or not district:
        return blocked("freight_district_required")
    data = json.loads(state.read_text(encoding="utf-8"))
    if data.get("world_id") != obs["world_id"] or data.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return blocked("freight_district_changed")
    item = line["resource"]
    source = next(p for p in blocks["freight_unload"]["ports"] if p["direction"] == "output")
    live = {xy(e): e for e in obs["entities"] if e["name"] in ("transport-belt", "underground-belt", "splitter")}
    if set(live[xy(source)].get("belt_inventory") or {}) - {item}:
        return blocked("freight_unload_contaminated")
    taps = _straight_taps(blocks, item, live)
    targets = list(receivers(district, data.get("source_ports", {}).get(item, {}), item, live, taps=taps))
    plan = blocks.get(CAPABILITY)
    if plan is None and not verify:
        plan = _prepare(ex, obs, board, source, [p for p in targets if xy(p) not in live], params["route"])
    if not plan:
        return blocked("freight_no_clean_district_merge")
    if (
        plan["route"] != params["route"]
        or plan["ports"][0] != source
        or plan["ports"][1] not in targets
        or not _continuous(plan, source)
    ):
        return blocked("freight_receiver_changed")
    if not transport.surface_pipe_proof(ex.game, obs, plan)["ok"]:
        return blocked("freight_pipe_crossing_changed")
    missing = []
    for row in plan["entities"]:
        e = live.get(xy(row))
        if not e:
            missing.append(row)
        elif (
            not e.get("unit_number")
            or e["name"] != row["name"]
            or e["direction"] != row["direction"]
            or set(e.get("belt_inventory") or {}) - {item}
        ):
            return blocked("freight_belt_changed")
    if missing:
        if verify:
            return blocked("freight_feed_incomplete")
        check = freight_track._survey(ex, obs, missing)
        if not check.get("ok"):
            return check
        if CAPABILITY not in blocks:
            blocks[CAPABILITY] = plan
            _atomic_json(path, board)
        return ex.builder.ensure_plan(
            obs, _plan(missing, [], clear_obstacles=check["clear_obstacles"], clearance_world_id=obs["world_id"])
        )
    if not transport.underground_proof(obs, plan):
        return blocked("freight_underground_changed")
    return dict(
        status="succeeded",
        reason="freight_feed_installed",
        evidence=dict(tick=obs["tick"], resource=item, route=params["route"], belts=len(plan["entities"])),
    )


def step(ex, obs, params):
    return _run(ex, obs, params, False)


def proof(ex, obs, result, params):
    return _run(ex, obs, params, True).get("evidence")
