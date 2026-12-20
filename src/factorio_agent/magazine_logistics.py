"""One-time retirement of legacy ammunition requests. All stock remains owned."""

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


def bus_step(ex, obs):
    from .production_rows import row_key

    if obs.get("tick", 0) < getattr(ex, "next_ammo_bus", 0):
        return None
    ex.next_ammo_bus = obs["tick"] + 90
    if not obs.get("enabled_recipes", {}).get(RED["item"]) or not ex._piercing_factory().commissioned:
        return None
    rows = ex.production_rows
    for params in (YELLOW, RED):
        state = rows.state(row_key(params))
        if state and state.get("phase") == "verified":
            continue
        if not state and not (rows._board(obs) or {}).get("shared_main_bus"):
            return None
        ex.builder._sync(obs)
        a = rows.step(obs, params)
        if a.get("type"):
            return a
        if a.get("status") == "blocked":
            ex.next_ammo_bus = obs["tick"] + 1800
        return None
    ex.next_ammo_bus = obs["tick"] + 3600
