"""A dedicated mining bank and belt for the patch served by the shuttle."""

from . import freight_terminals, freight_track as track, transport
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .freight_feed import _continuous
from .freight_fuel import station_layers
from .mining_layout_policy import validate_retained_units
from .transport import xy

CAPABILITY = "freight_loading"
BANK = "freight_mine"


def station_patch(master, pair):
    resource = pair["resource"]
    prefix = "rail:load:" + resource + ":"
    name = pair["load"]["zone"]
    rank = name.removeprefix(prefix)
    row = master.resource(resource)
    if not name.startswith(prefix) or not rank.isdigit() or not row or not 1 <= int(rank) <= len(row.others):
        return None
    patch = row.others[int(rank) - 1]
    return patch.to_dict() if patch.name == resource else None


def _prepare(ex, obs, board, patch, dest, route):
    keep, rail = station_layers(ex, obs, dest, "load")
    item = dest["item"]
    chosen = {}
    x0, y0, x1, y1 = patch["bbox"]

    def accept(bank):
        plan = bank["plan"]
        if bank.get("world_id") != obs["world_id"] or bank.get("catalog_fingerprint") != ex.catalog.fingerprint:
            return False
        drills = [xy(e) for e in plan["entities"] if e["name"] == "electric-mining-drill"]
        # A nearby patch can also be in the native survey window.
        if not drills or not all(x0 - 2 <= x < x1 + 2 and y0 - 2 <= y < y1 + 2 for x, y in drills):
            return False
        if len(drills) < count:
            return False
        source = plan["ports"][0]
        link = transport.plan_connection(
            ex.game, ex.builder, obs, source, dest, plan["entities"], keep_clear=keep, tunnel_under=rail
        )
        if not link.get("ok"):
            return False
        rows = list(reversed(link["entities"][1:]))
        if not rows or xy(rows[0]) != xy(dest):
            return False
        connector = _plan(
            rows,
            [source, dest],
            route=route,
            owner=CAPABILITY,
            underground_pairs=link["underground_pairs"],
            clear_obstacles=link["clear_obstacles"],
            clearance_world_id=obs["world_id"],
        )
        if not _continuous(connector, source) or track._conflict(ex, obs, board, connector):
            return False
        if ex.builder._occupied_by_plan(rows) & ex.builder._occupied_by_plan(plan["entities"]):
            return False
        check = track._survey(ex, obs, rows)
        if not check.get("ok"):
            return False
        connector["clear_obstacles"] = check["clear_obstacles"]
        chosen.update(connector)
        return True

    for count in (8, 6, 4, 2):
        bank = ex.outposts.prepare_on_patch(obs, item, count, patch, destination=dest["position"], accept=accept)
        if bank.get("ok") and chosen:
            return bank, chosen
    return None


def _run(ex, obs, params, verify):
    def blocked(reason):
        return dict(status="blocked", reason=reason)

    if not freight_terminals.proof(ex, obs, {}, params):
        return blocked("freight_loading_terminal_changed")
    ctx = track._context(ex, obs, params)
    if not ctx:
        return blocked("freight_loading_route_changed")
    path, board, line = ctx
    blocks = board["blocks"]
    master = ex.site.plan(obs["world_id"])
    pair = master.freight_stations()
    patch = station_patch(master, pair)
    if not patch:
        return blocked("freight_loading_patch_missing")
    item = line["resource"]
    dest = pair["load"]["ports"][0]
    route = params["route"]
    if BANK not in blocks and CAPABILITY not in blocks and not verify:
        selected = _prepare(ex, obs, board, patch, dest, route)
        if not selected:
            return blocked("freight_loading_no_connected_bank")
        bank, link = selected
        bank.update(defense_scope_id="mining-" + route[:20], defense_areas=[bank["reserved_area"]])
        blocks[BANK] = dict(bank["plan"], owner=CAPABILITY, mining_resource=item, reserved_area=bank["reserved_area"])
        blocks[CAPABILITY] = dict(link, bank=bank, patch=patch["bbox"])
        _atomic_json(path, board)
    link = blocks.get(CAPABILITY, {})
    bank = link.get("bank")
    if (
        not bank
        or bank.get("world_id") != obs["world_id"]
        or bank.get("catalog_fingerprint") != ex.catalog.fingerprint
        or bank["plan"].get("other_patch") != {"centroid": patch["centroid"], "bbox": patch["bbox"]}
        or link.get("route") != route
        or link.get("patch") != patch["bbox"]
        or blocks.get(BANK)
        != dict(bank["plan"], owner=CAPABILITY, mining_resource=item, reserved_area=bank["reserved_area"])
        or bank["plan"]["resource"] != item
        or link["ports"] != [bank["plan"]["ports"][0], dest]
        or not _continuous(link, link["ports"][0])
    ):
        return blocked("freight_loading_plan_changed")
    if not validate_retained_units(obs, bank)["ok"] or not transport.surface_pipe_proof(ex.game, obs, link)["ok"]:
        return blocked("freight_loading_hardware_changed")
    if not verify:
        action = ex.perimeter.ensure_coverage(obs, bank["defense_scope_id"], bank["defense_areas"])
        if action is not None:
            return action
        # Complete the receiver before starting the drills.
        for plan in (link, bank["plan"]):
            action = ex.builder.ensure_plan(obs, plan)
            if action.get("status") != "succeeded":
                return action
    live = {track._key(e): e for e in obs["entities"]}
    for row in link["entities"] + bank["plan"]["entities"]:
        e = live.get(track._key(row))
        if (
            not e
            or not e.get("unit_number")
            or e.get("direction", 0) != row.get("direction", 0)
            or set(e.get("belt_inventory") or {}) - {item}
        ):
            return blocked("freight_loading_hardware_changed")
    if not transport.underground_proof(obs, link):
        return blocked("freight_loading_tunnel_changed")
    proof = ex.outposts.bank_proof(obs, bank)
    if not proof or proof.get("inactive"):
        return dict(status="waiting", reason="freight_loading_mine_output_required")
    counts = []
    for row in pair["load"]["entities"]:
        if row["name"] == "iron-chest":
            contents = live[track._key(row)].get("inventory") or {}
            if set(contents) - {item}:
                return blocked("freight_loading_mixed_cargo")
            counts.append(contents.get(item, 0))
    if not sum(counts):
        return dict(status="waiting", reason="freight_loading_chests_empty")
    return dict(
        status="succeeded",
        reason="freight_loading_supplied",
        evidence=dict(
            tick=obs["tick"],
            route=route,
            resource=item,
            buffered=sum(counts),
            drills=len(proof["drill_units"]),
            nominal_per_minute=proof["nominal_rate_per_minute"],
        ),
    )


def step(ex, obs, params):
    return _run(ex, obs, params, False)


def proof(ex, obs, result, params):
    return _run(ex, obs, params, True).get("evidence")
