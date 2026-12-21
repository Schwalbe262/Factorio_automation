"""Reserve and build one surveyed bidirectional line before commissioning rolling stock."""

from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from .board import surface_conflict
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .core.placement import RAIL_COST, rail_bounds
from .planning import preflight
from .site.masterplan import MasterPlan
from .site.geometry import plan_rect

CAPABILITY = "freight_track"


def validate(params):
    if (
        not isinstance(params, dict)
        or set(params) != {"route"}
        or not isinstance(params["route"], str)
        or not re.fullmatch("[a-f0-9]{64}", params["route"])
    ):
        raise ValueError("freight_track requires a surveyed route fingerprint")


def compile_route(plan):
    pair = plan.freight_stations()
    if not pair:
        return None
    base, mine = pair["unload"]["entities"], pair["load"]["entities"]
    rails = (
        [q for q in reversed(base) if q["name"] in RAIL_COST]
        + pair["track"]
        + [q for q in mine if q["name"] in RAIL_COST]
    )
    stops = [q for q in base + mine if q["name"] == "train-stop"]
    if not rails or len(stops) != 2:
        return None
    rows = rails + stops
    key = hashlib.sha256(json.dumps([pair["resource"], rows], sort_keys=True).encode()).hexdigest()
    return _plan(rows, [], owner=CAPABILITY, route=key, resource=pair["resource"])


@lru_cache(maxsize=5)
def _published(path, stamp, size, world):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not world or data.get("world_id") != world:
        return None
    plan = compile_route(MasterPlan.from_dict(data["plan"]))
    return plan and plan["route"]


def _ready(obs):
    recipes = obs.get("enabled_recipes") or {}
    return all((recipes.get(k) if isinstance(recipes, dict) else k in recipes) for k in ("rail", "train-stop"))


def receipt(root, obs):
    if not _ready(obs):
        return None
    path = Path(root) / "site-plan.json"
    if not path.is_file():
        return None
    stat = path.stat()
    return _published(path, stat.st_mtime_ns, stat.st_size, obs.get("world_id"))


def freight_nodes(jobs, queue, obs, capabilities):
    from .progression import SCIENCE_GROWTH_PRIORITY

    key = obs.get(CAPABILITY)
    if not key or CAPABILITY not in capabilities or not _ready(obs):
        return []
    done = {j.get("capability") for j in jobs if j.get("status") == "succeeded"}
    name = "freight_terminals" if CAPABILITY in done else CAPABILITY
    if "freight_terminals" in done:
        name = "freight_feed"
    if "freight_feed" in done:
        # An empty coal branch need not stall construction at the mine.
        name = (
            "freight_loading" if any(j.get("capability") == "freight_fuel" for j in (*jobs, *queue)) else "freight_fuel"
        )
    if {"freight_loading", "freight_fuel"} <= done:
        name = "freight_train"
        recipes = obs.get("enabled_recipes") or {}
        if not all(
            (recipes.get(k) if isinstance(recipes, dict) else k in recipes) for k in ("locomotive", "cargo-wagon")
        ):
            return []
    if (
        name not in capabilities
        or not set(capabilities[name]["requires"]) <= done
        or any(j.get("capability") == name for j in (*jobs, *queue))
    ):
        return []
    if name != CAPABILITY:
        from .freight_terminals import ready

        matching = {
            j.get("capability")
            for j in jobs
            if j.get("status") == "succeeded" and j.get("parameters") == {"route": key}
        }
        if not ready(obs) or not {CAPABILITY, *capabilities[name]["requires"]} <= matching:
            return []
    return [
        dict(
            id="auto_" + name,
            capability=name,
            parameters=dict(route=key),
            priority=SCIENCE_GROWTH_PRIORITY - 2,
            depends_on=[],
            reason={
                CAPABILITY: "Build surveyed shuttle track and stops",
                "freight_terminals": "Power the loading, unloading and refuelling equipment",
                "freight_feed": "Side-load freight into the matching district feeder",
                "freight_fuel": "Connect both locomotive pickups to surplus coal",
                "freight_loading": "Build a dedicated mining bank and fill the station buffers",
                "freight_train": "Commission the paid shuttle and confirm unloading at home",
            }[name],
        )
    ]


def _key(row):
    return row["name"], row["position"]["x"], row["position"]["y"]


def _context(ex, obs, params):
    root = Path(ex.game.cfg.runtime_dir)
    path = root / "pcb-board.json"
    if not path.is_file() or not obs.get("world_id"):
        return None
    board = json.loads(path.read_text(encoding="utf-8"))
    if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    plan = compile_route(ex.site.plan(obs["world_id"]))
    if not plan or plan["route"] != params["route"]:
        return None
    published = board["blocks"].get(CAPABILITY)
    if published is not None and published != plan:
        return None
    return path, board, plan


def _conflict(ex, obs, board, plan):
    blocks = board["blocks"]
    rows = plan["entities"]
    for row in rows:
        if row["name"] in RAIL_COST:
            left, top, right, bottom = rail_bounds(row)
        else:
            rect = plan_rect(row)
            left, top, right, bottom = rect.x0, rect.y0, rect.x1, rect.y1
        for block in blocks.values():
            area = block.get("reserved_area")
            if area and left < area[1][0] and right > area[0][0] and top < area[1][1] and bottom > area[0][1]:
                return "freight_track_reserved_area_conflict"
    clash = surface_conflict(ex.builder, obs, blocks, rows)
    return clash and clash["reason"]


def _survey(ex, obs, rows):
    check = preflight(ex.game, ex.builder, obs, rows)
    if not check.get("ok"):
        return dict(status="blocked", reason=check.get("reason", "freight_track_preflight_failed"))
    return check


def step(ex, obs, params):
    ctx = _context(ex, obs, params)
    if not ctx or not _ready(obs):
        return dict(status="blocked", reason="freight_track_context_changed")
    path, board, plan = ctx
    live = {_key(e): e for e in obs.get("entities", []) if e.get("name") in RAIL_COST or e.get("name") == "train-stop"}
    missing = []
    for row in plan["entities"]:
        old = live.get(_key(row))
        if not old:
            missing.append(row)
        elif old.get("direction") != row["direction"] or not old.get("unit_number"):
            return dict(status="blocked", reason="freight_track_geometry_changed")
    rails = [q for q in missing if q["name"] in RAIL_COST]
    batch = (rails or missing)[:32]
    check = None
    if CAPABILITY not in board["blocks"]:
        conflict = _conflict(ex, obs, board, plan)
        if conflict:
            return dict(status="blocked", reason=conflict)
        # Detect a blocked far end before paying for the first stretch.
        for i in range(0, len(rails), 32):
            survey = _survey(ex, obs, rails[i : i + 32])
            if not survey.get("ok"):
                return survey
            if i == 0:
                check = survey
        board["blocks"][CAPABILITY] = plan
        _atomic_json(path, board)
    if not missing:
        return dict(status="succeeded", reason="freight_track_and_stops_present")
    # Stops need their supporting track in the world before placement is surveyed.
    check = check or _survey(ex, obs, batch)
    if not check.get("ok"):
        return check
    return ex.builder.ensure_plan(
        obs, _plan(batch, [], clear_obstacles=check["clear_obstacles"], clearance_world_id=obs["world_id"])
    )


def proof(ex, obs, result, params):
    ctx = _context(ex, obs, params)
    return track_evidence(ctx, obs)


def track_evidence(ctx, obs):
    if not ctx or CAPABILITY not in ctx[1]["blocks"]:
        return None
    plan = ctx[2]
    live = {_key(e): e for e in obs.get("entities", []) if e.get("name") in RAIL_COST or e.get("name") == "train-stop"}
    units = set()
    for row in plan["entities"]:
        e = live.get(_key(row))
        if not e or not e.get("unit_number") or e.get("direction") != row["direction"]:
            return None
        units.add(e["unit_number"])
    if len(units) != len(plan["entities"]):
        return None
    return dict(
        tick=obs["tick"], route=plan["route"], track_segments=len(units) - 2, stops=2, resource=plan["resource"]
    )
