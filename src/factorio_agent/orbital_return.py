"""Receive space science via the native landing pad request and verify both inventories."""

from pathlib import Path

from . import petroleum as pet
from .concrete_supply import supplement
from .gas_link_build import _read, _publish
from .planning import overlap, preflight
from .site.placement import settle

PAD = "cargo-landing-pad"
BLOCK = "orbital_return"
FILE = "orbital-return.json"
_COMMON = r"""
local first=d.first_rocket_launch
local p=first and first.platform
local science=d.orbital_science
if not p or not p.valid or not p.hub or not p.hub.valid or p.index~=x.platform_index
 or not science or science.platform~=p.index or not science.unit then return failure("return_platform_changed")end
local pad=s.find_entity("cargo-landing-pad",x.position)
if not pad or pad.force~=f or pad.unit_number~=x.unit then return failure("return_pad_changed")end
local pack={name="space-science-pack",quality="normal"}
local upper=p.hub.get_inventory(defines.inventory.hub_main).get_item_count(pack)
local lower=pad.get_inventory(defines.inventory.cargo_landing_pad_main).get_item_count(pack)
local record=d.orbital_return
if record and (record.unit~=pad.unit_number or record.platform~=p.index)then return failure("return_binding_changed")end
"""
REQUEST = (
    _COMMON
    + r"""
if x.target then
 local tech=f.technologies[x.technology]
 if not record or not tech or not tech.enabled or tech.researched then return failure("return_technology_changed")end
 local cost=0
 for _,i in pairs(tech.research_unit_ingredients)do if i.name==pack.name then cost=i.amount*tech.research_unit_count end end
 for _,t in pairs(tech.prerequisites)do if not t.researched then return failure("return_technology_locked")end end
 if x.target~=cost or cost<=0 then return failure("return_cost_changed")end
 local prior=record.requested or record.upper
 if cost<=prior or lower>=cost then return success{status="waiting",reason="return_request_pending"}end
 local sections=pad.get_logistic_sections()
 if not sections then return failure("return_sections_missing")end
 local found=nil
 for i=1,sections.sections_count do
  local z=sections.get_section(i)
  if z.is_manual and z.active then
   local slot=z.get_slot(1)
   if slot and slot.value and slot.value.name==pack.name and slot.value.quality=="normal" and slot.min==prior then
    if found or (record.section and record.section~=i)then return failure("return_section_changed")end
    found=z
   end
  end
 end
 if not found then return failure("return_section_changed")end
 found.set_slot(1,{value={type="item",name=pack.name,quality="normal",comparator="="},min=cost})
 local slot=found.get_slot(1)
 if not slot or not slot.value or slot.value.name~=pack.name or slot.min~=cost then return failure("return_slot_mismatch")end
 record.section=found.index;record.requested=cost
 return success{status="running",reason="return_request_raised",count=cost}
end
if record then return success{status="waiting",reason="return_request_pending"}end
if upper<1 or lower~=0 then return failure("return_stock_changed")end
local sections=pad.get_logistic_sections()
if not sections then return failure("return_sections_missing")end
local section=sections.add_section()
if not section then return failure("return_section_unavailable")end
local index=section.set_slot(1,{value={type="item",name=pack.name,quality="normal",comparator="="},min=upper})
local slot=section.get_slot(index or 1)
if not slot or not slot.value or slot.value.name~=pack.name or slot.min~=upper then
 sections.remove_section(section.index);return failure("return_slot_mismatch")
end
d.orbital_return={platform=p.index,unit=pad.unit_number,upper=upper,lower=lower,section=section.index}
return success{status="running",reason="return_requested",count=upper}
"""
)
OBSERVE = (
    _COMMON
    + r"""
if not record then return success{status="ready",available=upper,tick=game.tick}end
local received=math.min(lower-record.lower,record.upper-upper)
if received<=0 then return success{status="waiting",reason="return_in_transit",tick=game.tick}end
return success{status="succeeded",received=received,tick=game.tick,unit=record.unit,platform=record.platform}
"""
)


def prepare(ex, obs, root):
    board = _read(root / "pcb-board.json")
    if (
        not pet._identity(obs, board, ex.catalog)
        or BLOCK in board["blocks"]
        or any(m["name"] == PAD for m in obs["entities"])
    ):
        return None
    site = ex.site
    blocks = site.allocate_candidates(
        "production", 10, 10, name=BLOCK, count=8, returns_to_bus=False, world_id=obs["world_id"]
    )
    for block in blocks:
        x, y = block.rect.x0 + 5, block.rect.y0 + 5
        area = [[x - 4, y - 4], [x + 4, y + 4]]
        if any(overlap(area, b["reserved_area"]) for b in board["blocks"].values() if b.get("reserved_area")):
            continue
        q = dict(name=PAD, position=dict(x=x, y=y), direction=0)
        check = preflight(ex.game, ex.builder, obs, [q])
        if not check.get("ok") or not ex.builder.can_place([q]).get("ok"):
            continue
        plan = pet._plan(
            [q],
            [],
            reserved_area=area,
            layout_policy=BLOCK,
            clearance_world_id=obs["world_id"],
            clear_obstacles=check.get("clear_obstacles", []),
        )
        state = dict(
            plan=plan,
            world_id=obs["world_id"],
            catalog_fingerprint=ex.catalog.fingerprint,
            platform_index=obs["launch"]["platform_index"],
        )
        pet._atomic_json(root / FILE, state)
        settle(site, obs["world_id"], BLOCK, block.name)
        return state
    settle(site, obs["world_id"], BLOCK, None)
    return None


def inspect(ex, obs, state):
    if not pet._identity(obs, state, ex.catalog) or state["platform_index"] != (obs.get("launch") or {}).get(
        "platform_index"
    ):
        return dict(status="blocked", reason="return_checkpoint_changed")
    position = state["plan"]["entities"][0]["position"]
    pad = next((e for e in obs["entities"] if e["name"] == PAD and e["position"] == position), None)
    if not pad:
        return dict(status="build")
    action = dict(
        type=BLOCK,
        unit=pad["unit_number"],
        position=position,
        platform_index=state["platform_index"],
        reason="request the hub's space science at the paid landing pad",
    )
    result = ex.game.query("local x=helpers.json_to_table(" + pet._payload(action) + "); " + OBSERVE)
    if not result.get("ok"):
        return dict(status="blocked", reason=result.get("reason", "return_query_failed"))
    if result["status"] == "ready":
        return action if result["available"] else dict(status="waiting", reason="return_waits_for_space_science")
    if result["status"] == "succeeded":
        return dict(status="succeeded", reason="space science received on the ground", evidence=result)
    return dict(status="waiting", reason="return_in_transit")


def proof(ex, obs):
    state = _read(Path(ex.game.cfg.runtime_dir) / FILE)
    return inspect(ex, obs, state).get("evidence") if state else None


def _publish_pad(ex, obs, state, root):
    if _publish(root, obs, ex.catalog, state, BLOCK):
        return True
    board = _read(root / "pcb-board.json")
    if (
        not pet._identity(obs, board, ex.catalog)
        or not state.get("previous_plan")
        or board["blocks"].get(BLOCK) != state["previous_plan"]
    ):
        return False
    board["blocks"][BLOCK] = state["plan"]
    pet._atomic_json(root / "pcb-board.json", board)
    return True


def _refit(ex, obs, state, root):
    # The native collision check can reject a clear footprint near adjacent infrastructure.
    # Stay inside the original ten-tile allocation, before any pad is placed.
    if state.get("previous_plan") or any(e["name"] == PAD for e in obs["entities"]):
        return None
    board = _read(root / "pcb-board.json")
    old = state["plan"]
    p = old["entities"][0]["position"]
    for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (1, -1), (-1, 1), (1, 1)):
        x, y = p["x"] + dx, p["y"] + dy
        area = [[x - 4, y - 4], [x + 4, y + 4]]
        if any(
            overlap(area, b["reserved_area"])
            for n, b in board["blocks"].items()
            if n != BLOCK and b.get("reserved_area")
        ):
            continue
        q = dict(name=PAD, position=dict(x=x, y=y), direction=0)
        if not ex.builder.can_place([q]).get("ok") or not preflight(ex.game, ex.builder, obs, [q]).get("ok"):
            continue
        plan = dict(old, entities=[q], reserved_area=area, clear_obstacles=[])
        updated = dict(state, plan=plan, previous_plan=old)
        pet._atomic_json(root / FILE, updated)
        if _publish_pad(ex, obs, updated, root):
            return ex.builder.ensure_plan(obs, plan)
        break
    return None


def step(ex, obs):
    root = Path(ex.game.cfg.runtime_dir)
    state = _read(root / FILE)
    if not state:
        check = ex.site.orbital_science_site()
        if not check.get("ok") or check.get("status") != "succeeded":
            return dict(status="waiting", reason="return_waits_for_hub_science")
        state = prepare(ex, obs, root)
    if not state or not pet._identity(obs, state, ex.catalog) or not _publish_pad(ex, obs, state, root):
        return dict(status="blocked", reason="return_pad_reservation_unavailable")
    result = inspect(ex, obs, state)
    if result.get("status") != "build":
        return result
    if obs["inventory"].get(PAD, 0) < 1:
        if any(q.get("recipe") == PAD for q in obs.get("crafting_queue") or []):
            return dict(status="waiting", reason="landing_pad_crafting")
        for item, count in (("concrete", 200), ("processing-unit", 10), ("steel-plate", 25), (PAD, 1)):
            if obs["inventory"].get(item, 0) < count:
                action = ex.bootstrap.ensure_item(obs, item, count)
                if item == "concrete" and action.get("status") == "waiting":
                    return supplement(ex, obs) or action
                if item == "processing-unit" and action.get("status") == "waiting" and not action.get("type"):
                    from .electric_engine_supply import processing_iron

                    return processing_iron(ex, obs) or action
                return action
    action = ex.builder.ensure_plan(obs, state["plan"])
    if action.get("reason") == "reserved block placement is obstructed":
        return _refit(ex, obs, state, root) or action
    return action
