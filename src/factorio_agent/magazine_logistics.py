"""Main belt ammunition supply and retirement of legacy requests."""

from pathlib import Path
from .gas_link_build import _read
from .transport import xy

RETIRE = r"""
local t=d.magazine_logistics
if not t or not t.ready or d.world_id~=x.world_id or #x.requests~=7 then return failure("ammo_network_changed") end
if t.retired then return success{status="succeeded",reason="ammo_requests_already_off"} end
local rows={}
local seen={}
for _,q in ipairs(x.requests) do
 local e=target(q.position,"requester-chest")
 if not e or e.force~=f or e.unit_number~=q.unit or seen[q.unit] then return failure("ammo_requester_changed") end
 seen[q.unit]=true
 local a=e.get_logistic_sections()
 if not a or a.sections_count~=1 then return failure("ammo_sections_changed") end
 local z=a.get_section(1)
 if z.filters_count>0 then
  local v=z.get_slot(1)
  if z.filters_count~=1 or not v or not v.value or v.value.name~=q.item or v.min~=q.count or v.value.quality~="normal" then return failure("ammo_request_changed") end
  rows[#rows+1]=z
 end
end
for _,z in ipairs(rows)do z.clear_slot(1) end
for _,z in ipairs(rows)do if z.filters_count~=0 then return failure("ammo_request_still_active") end end
t.retired=game.tick
return success{status="succeeded",reason="retired_ammo_requests",cleared=#rows}
"""


def retire(ex, obs):
    if getattr(ex, "ammo_requests_retired", False):
        return None
    state = _read(Path(ex.game.cfg.runtime_dir) / "magazine-logistics.json")
    if not state:
        ex.ammo_requests_retired = True
        return None
    if state.get("world_id") != obs.get("world_id") or state.get("catalog_fingerprint") != ex.catalog.fingerprint:
        return None
    board = ex.production_rows._board(obs)
    if not board or board["blocks"].get("magazine_logistics") != state["plan"]:
        return None
    status = ex.game.query(
        "local t=d.magazine_logistics return success{tick=game.tick,ready=t and t.ready,off=t and t.retired}"
    )
    if not status.get("ok"):
        return None
    if status.get("off") or not status.get("ready"):
        ex.ammo_requests_retired = True
        return None
    live = {xy(e): e for e in obs["entities"] if e["name"] == "requester-chest" and e.get("unit_number")}
    requests = []
    for q in state["plan"]["requests"]:
        chest = live.get(xy(q["chest"]))
        if not chest:
            return None
        requests.append(dict(position=chest["position"], unit=chest["unit_number"], item=q["item"], count=q["count"]))
    return dict(
        type="retire_ammo_requests",
        world_id=obs["world_id"],
        requests=requests,
        reason="stop robot supply for ammunition before main bus conversion",
    )


YELLOW = dict(item="firearm-magazine", output="belt", rate_per_minute=15.0)
RED = dict(item="piercing-rounds-magazine", rate_per_minute=15.0)


def local_steel(line, port, *, furnaces=1):
    """Each parallel electric furnace takes 37.5 iron/min for 7.5 steel/min."""
    from .routing import VECTORS

    x, y = xy(port)
    facing = port["facing"]
    dx, dy = VECTORS[facing]
    entities = []

    def point(across, back):
        return dict(x=x + across * dy - back * dx, y=y - across * dx - back * dy)

    def add(name, across, back, turn=0):
        direction = (facing + turn) % 16 if name in ("transport-belt", "fast-inserter") else 0
        entities.append(dict(name=name, position=point(across, back), direction=direction))

    for back in range(1, 9):
        add("transport-belt", 0, back)
    first = -2 - 4 * (furnaces - 1)
    for i in range(first, 0):
        add("transport-belt", i, 8, -4)
    for i in range(first, 1):
        add("transport-belt", i, 14, 4)
    for lane in range(first, 0, 4):
        add("electric-furnace", lane, 11)
        for back in (9, 13):
            add("fast-inserter", lane, back, 8)
            add("small-electric-pole", lane + 1, back)
    iron = dict(
        port, item="iron-plate", position=point(0, 14), facing=(facing + 4) % 16, demand_per_minute=37.5 * furnaces
    )
    inputs = [iron if p == port else p for p in line["inputs"]]
    return dict(line, inputs=inputs, entities=line["entities"] + entities), entities


def _probe_key(obs, board, params):
    from .production_sources import resolve

    items = ("copper-plate", "steel-plate", YELLOW["item"]) if params == RED else ("iron-plate",)
    feeds = []
    for item in items:
        feed = resolve(board, params["item"], item, owner="production_row_" + params["item"])
        source = feed.get("source") or {}
        feeds.append((feed.get("kind"), feed.get("block"), source.get("position"), source.get("facing")))
    return obs.get("world_id"), params["item"], bool(obs["enabled_recipes"].get("electric-furnace")), feeds


def commission_bus(ex, obs, factory):
    """New factories use the two production rows as their only provider."""
    board = ex.production_rows._board(obs)
    if not board or not board.get("shared_main_bus"):
        return dict(status="waiting", reason="piercing_requires_main_bus")
    if factory.state and not factory._identity(obs):
        return dict(status="blocked", reason="piercing_factory_world_or_catalog_changed")
    action = bus_step(ex, obs, commissioning=True)
    if action:
        return action
    proof = factory.bus_proof(obs)
    if not proof:
        return dict(status="waiting", reason="piercing_bus_rows_need_live_output")
    if not factory.state:
        factory.state = dict(
            world_id=obs["world_id"],
            catalog_fingerprint=factory.catalog.fingerprint,
            phase="verified",
            provider="main_bus",
            ammo_output_unit=proof["chest_unit"],
        )
        factory._save()
    return dict(status="succeeded", reason="piercing_main_bus_commissioned", evidence=proof)


def bus_step(ex, obs, *, commissioning=False):
    import time
    from . import remedy
    from .production_rows import row_key

    if obs.get("tick", 0) < getattr(ex, "next_ammo_bus", 0):
        return None
    ex.next_ammo_bus = obs["tick"] + 90
    if not obs.get("enabled_recipes", {}).get(RED["item"]) or (
        not commissioning and not ex._piercing_factory().commissioned
    ):
        return None
    rows = ex.production_rows
    for params in (YELLOW, RED):
        state = rows.state(row_key(params))
        if state and state.get("phase") == "verified":
            continue
        if not state:
            board = rows._board(obs) or {}
            if not board.get("shared_main_bus"):
                return None
            # A route search can outlast the entire executor slice. Preserve
            # the next candidate when the next slice creates a new executor.
            import json

            root = getattr(rows, "root", None)
            path = root / "ammo-search.json" if isinstance(root, Path) else None
            key = _probe_key(obs, board, params)
            identity = json.dumps(["feeder-sites-v2", board.get("catalog_fingerprint"), key], sort_keys=True)
            prior, index, until = getattr(ex, "ammo_probe", (None, 0, 0))
            if prior is None and path:
                saved = _read(path)
                if saved.get("identity") == identity and saved["tick"] <= obs["tick"]:
                    if obs["tick"] < saved["resume_tick"]:
                        return None
                    prior, index = key, saved["index"]
            if prior != key:
                index = 0
            elif time.monotonic() < until:
                return None
            if path:
                from .core.deterministic_state import _atomic_json

                # Only a planning cursor. A published row always takes precedence.
                _atomic_json(
                    path,
                    dict(identity=identity, index=index + 1, tick=obs["tick"], resume_tick=obs["tick"] + 90),
                )
        ex.builder._sync(obs)
        # Do not inherit the interrupted job's route or layout remedies.
        with remedy.applied({"ammo_layout_index": index} if not state else {}):
            a = rows.step(obs, params)
        if not state and a.get("status") == "blocked" and not rows.state(row_key(params)):
            # Measure from completion: a failed search can outlast a tick-based retry.
            following = a.get("next_ammo_layout", 0)
            delay = 30 if following else 300
            ex.ammo_probe = (key, following, time.monotonic() + delay)
            if path:
                _atomic_json(
                    path,
                    dict(identity=identity, index=following, tick=obs["tick"], resume_tick=obs["tick"] + 60 * delay),
                )
            return None
        ex.ammo_probe = None, 0, 0
        if a.get("type"):
            return a
        if a.get("status") == "blocked":
            ex.next_ammo_bus = obs["tick"] + 1800
        return None
    ex.next_ammo_bus = obs["tick"] + 3600
