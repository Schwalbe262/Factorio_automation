"""Use returned space science in native research, retaining the current technology."""

from pathlib import Path

from .advanced_circuits import _key
from .core.deterministic_state import _atomic_json
from .gas_link_build import _read
from .industry import SCIENCE_COURIER_BATCH
from .orbital_return import FILE, PAD
from .petroleum import _identity, _payload
from .research_queue import queue_action

TECH = "speed-module-2"
PACK = "space-science-pack"
STATE = "orbital-research.json"

BALANCE = r"""
local t=f.current_research
if not d or d.world_id~=x.world_id or not d.orbital_return or d.orbital_return.unit~=x.pad
 or not t or t.name~=x.technology or x.count~=BATCH then return failure("orbital_lab_context_changed")end
local function lab(q)
 local e=target(q.position,"lab")
 if not e or e.unit_number~=q.unit_number or e.force~=f or not e.is_connected_to_electric_network()
  or e.status~=defines.entity_status.missing_science_packs then return nil end
 return e.get_inventory(defines.inventory.lab_input)
end
local src=lab(x.source)
local dst=lab(x.destination)
if not src or not dst or src==dst then return success{status="waiting",reason="orbital_lab_changed"}end
local pack="space-science-pack"
local needs=false
local short=false
for _,i in pairs(t.research_unit_ingredients)do
 local item={name=i.name,quality="normal"}
 if i.name==pack then
  needs=true
  if dst.get_item_count(item)>0 or src.get_item_count(item)<=x.count then
   return success{status="waiting",reason="orbital_lab_stock_changed"}end
 else
  if dst.get_item_count(item)<i.amount then return success{status="waiting",reason="orbital_lab_stock_changed"}end
  if src.get_item_count(item)<i.amount then short=true end
 end
end
if not needs or not short then return success{status="waiting",reason="orbital_lab_stock_changed"}end
for i=1,#src do
 local stack=src[i]
 if stack.valid_for_read and stack.name==pack and stack.quality.name=="normal" and stack.count>x.count then
  for j=1,#dst do
   local before=stack.count
   dst[j].transfer_stack(stack,x.count)
   if stack.count<before then return success{status="succeeded",moved=before-stack.count}end
  end
 end
end
return success{status="waiting",reason="orbital_lab_transfer_unavailable"}
""".replace("BATCH", str(SCIENCE_COURIER_BATCH))

SURVEY = """
local x=helpers.json_to_table(PAYLOAD)
local pad=s.find_entity("cargo-landing-pad",x.position)
local r=d.orbital_return
local t=f.technologies[x.tech]
if not r or not pad or pad.force~=f or pad.unit_number~=r.unit or r.platform~=x.platform
 or not t or not t.enabled then return failure("orbital_research_binding_changed")end
local needed=0
for _,i in pairs(t.research_unit_ingredients)do if i.name==x.pack then needed=i.amount*t.research_unit_count end end
if needed<=0 then return failure("orbital_research_recipe_changed")end
local ready=true
for _,p in pairs(t.prerequisites)do if not p.researched then ready=false end end
local stock=pad.get_inventory(defines.inventory.cargo_landing_pad_main).get_item_count{name=x.pack,quality="normal"}
return success{unit=r.unit,stock=stock,requested=r.requested or r.upper,ready=ready,needed=needed,done=t.researched,tick=game.tick,
 consumed=f.get_item_production_statistics(s).get_output_count(x.pack)}
"""


def _survey(ex, obs, root, tech=TECH):
    pad = _read(root / FILE)
    platform = (obs.get("launch") or {}).get("platform_index")
    if not platform or not _identity(obs, pad, ex.catalog) or pad.get("platform_index") != platform:
        return None
    position = pad["plan"]["entities"][0]["position"]
    args = dict(position=position, platform=platform, tech=tech, pack=PACK)
    result = ex.game.query(SURVEY.replace("PAYLOAD", _payload(args)))
    if not result.get("ok"):
        return None
    return dict(result, position=position, platform=platform)


def _evidence(ex, obs, state, now, tech=TECH):
    if not now or not _identity(obs, state, ex.catalog) or state.get("tech") != tech:
        return None
    if any(state[k] != now[k] for k in ("unit", "position", "platform", "needed")) or now["tick"] < state["tick"]:
        return None
    used = now["consumed"] - state["consumed"]
    if now["done"] and used > 0:
        return dict(technology=tech, consumed=used, unit=now["unit"], platform=now["platform"], tick=now["tick"])
    return None


def proof(ex, obs, *, tech=TECH, file=STATE):
    root = Path(ex.game.cfg.runtime_dir)
    return _evidence(ex, obs, _read(root / file), _survey(ex, obs, root, tech), tech)


def _labs(ex, obs):
    blue = ex.blue.state or {}
    if not _identity(obs, blue, ex.catalog) or blue.get("phase") != "verified":
        return []
    units = set(blue["commissioning_proof"]["lab_units"])
    board = ex.production_rows._board(obs) or {}
    for name, plan in board.get("blocks", {}).items():
        if (
            name.startswith("parallel_lab_")
            and plan.get("verified_tick")
            and plan.get("clearance_world_id") == obs["world_id"]
        ):
            for q in plan["entities"]:
                if q["name"] == "lab":
                    units.add(plan["bindings"].get(_key(q)))
    return [
        e
        for e in obs["entities"]
        if e["name"] == "lab"
        and e.get("unit_number")
        and e["unit_number"] in units
        and e.get("electric_network_connected")
    ]


def step(ex, obs, *, tech=TECH, file=STATE):
    root = Path(ex.game.cfg.runtime_dir)
    now = _survey(ex, obs, root, tech)
    if not now:
        return dict(status="blocked", reason="orbital_research_pad_or_technology_changed")
    state = _read(root / file)
    if not state:
        # Packs from the prior orbital technology can already be in bound labs.
        # Leave the pad count untouched for later withdrawals.
        available = now["stock"]
        if now["ready"] and not now["done"] and available < now["needed"]:
            staged = {lab["unit_number"]: lab["inventory"].get(PACK, 0) for lab in _labs(ex, obs)}
            available += sum(staged.values())
        if (
            now["ready"]
            and not now["done"]
            and available < now["needed"]
            and 0 < now.get("requested", 0) < now["needed"]
        ):
            return dict(
                type="orbital_return",
                unit=now["unit"],
                position=now["position"],
                platform_index=now["platform"],
                technology=tech,
                target=now["needed"],
                reason="raise the existing landing pad request to the native research cost",
            )
        if now["done"] or not now["ready"] or available < now["needed"]:
            return dict(status="waiting", reason="orbital_research_requires_funded_technology")
        state = dict(now, tech=tech, world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint)
        _atomic_json(root / file, state)
    if (
        not _identity(obs, state, ex.catalog)
        or state.get("tech") != tech
        or now["tick"] < state["tick"]
        or now["consumed"] < state["consumed"]
        or any(state[k] != now[k] for k in ("unit", "position", "platform", "needed"))
    ):
        return dict(status="blocked", reason="orbital_research_checkpoint_changed")
    evidence = _evidence(ex, obs, state, now, tech)
    if evidence:
        return dict(
            status="succeeded", reason="native research completed with returned space science", evidence=evidence
        )
    if now["done"] or not now["ready"]:
        return dict(status="waiting", reason="orbital_research_waiting_for_native_evidence")
    labs = _labs(ex, obs)
    if not labs:
        return dict(status="waiting", reason="orbital_research_waiting_for_powered_labs")
    queue = queue_action(obs, [tech], reason="research " + tech + " with returned space science")
    if queue:
        return queue

    def stock(e):
        return e.get("inventory", {}).get(PACK, 0)

    ingredients = (getattr(ex.catalog, "technologies", {}) or {}).get(tech, {}).get("ingredients", [])

    def ready(e):
        return all(e["inventory"].get(i["name"], 0) >= i.get("amount", 1) for i in ingredients if i["name"] != PACK)

    hungry = [e for e in labs if stock(e) < SCIENCE_COURIER_BATCH]
    lab = min(hungry or labs, key=lambda e: (not ready(e), stock(e), e["unit_number"]))
    if stock(lab) < SCIENCE_COURIER_BATCH:
        held = obs.get("inventory", {}).get(PACK, 0)
        if held >= SCIENCE_COURIER_BATCH:
            return dict(
                type="insert",
                name="lab",
                inventory="lab_input",
                position=lab["position"],
                unit_number=lab["unit_number"],
                world_id=obs["world_id"],
                item=PACK,
                count=SCIENCE_COURIER_BATCH,
                reason="feed returned space science to a commissioned lab",
            )
        batches = min(10, sum(stock(e) < SCIENCE_COURIER_BATCH for e in labs), now["stock"] // SCIENCE_COURIER_BATCH)
        if batches:
            return dict(
                type="take",
                name=PAD,
                inventory="cargo_landing_pad_main",
                position=now["position"],
                unit_number=now["unit"],
                world_id=obs["world_id"],
                item=PACK,
                count=batches * SCIENCE_COURIER_BATCH,
                reason="collect returned space science from the landing pad",
            )
        if (
            getattr(ex.game, "backend", None) == "assisted"
            and obs.get("research") == tech
            and not stock(lab)
            and ready(lab)
            and lab.get("status_name") == "missing_science_packs"
        ):
            donor = max(
                (e for e in labs if e.get("status_name") == "missing_science_packs" and not ready(e)),
                key=stock,
                default=None,
            )
            if donor and stock(donor) > SCIENCE_COURIER_BATCH:
                return dict(
                    type="balance_space_packs",
                    source=dict(position=donor["position"], unit_number=donor["unit_number"]),
                    destination=dict(position=lab["position"], unit_number=lab["unit_number"]),
                    world_id=obs["world_id"],
                    pad=now["unit"],
                    technology=tech,
                    count=SCIENCE_COURIER_BATCH,
                    reason="move returned space packs to a lab with the other ingredients",
                )
    from .science_speed import accelerate

    return accelerate(ex, obs) or dict(status="waiting", reason="orbital_research_waiting_for_native_lab_progress")
