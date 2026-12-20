"""Extend the commissioned magazine plant using dedicated native logistics."""

from pathlib import Path
from .gas_link_build import _read, _publish
from .core.deterministic_state import _atomic_json
from .piercing_ammo import _key
from .transport import xy, VECTORS
from .piercing_ammo import entity
from .planning import preflight
from .core.deterministic_builder import _plan


def drops(core):
    arms = []
    requests = {}
    index = 0
    for buff in core["input_buffers"]:
        target = buff["chest"]
        x, y = xy(target)
        if "iron-plate" in buff["caps"]:
            paths = [(0, -1, 0, "iron-plate")]
        else:
            paths = [(-1, 0, 12, "copper-plate"), (1, 0, 4, "steel-plate")]
            if index % 2:
                paths = [(-1, 0, 12, "steel-plate"), (1, 0, 4, "copper-plate")]
            index += 1
        for dx, dy, d, item in paths:
            source = entity("requester-chest", x + dx * 2, y + dy * 2)
            if xy(source) in requests and requests[xy(source)]["item"] != item:
                raise ValueError("conflicting requester layout")
            requests[xy(source)] = dict(chest=source, item=item, count=buff["caps"][item])
            arms.append(
                dict(
                    arm=entity("inserter", x + dx, y + dy, d),
                    item=item,
                    limit=buff["caps"][item],
                    chest=target,
                    source=source,
                )
            )
    return arms, list(requests.values())


def dist(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def prepare(game, builder, obs, board, core):
    arms, requests = drops(core)
    end = [q["chest"] for q in requests] + [q["arm"] for q in arms]
    check = preflight(game, builder, obs, end)
    if not check.get("ok"):
        return None
    poles = [xy(e) for e in obs["entities"] if e["name"] == "small-electric-pole" and e.get("electric_network_id")]
    power = {(x + i, y + j) for x, y in poles for i in range(-2, 3) for j in range(-2, 3)}

    reserved = set()
    for b in board["blocks"].values():
        reserved.update(builder._occupied_by_plan(b.get("entities", []) + b.get("growth_entities", [])))
    if reserved.intersection(map(xy, end)):
        return None
    occupied = reserved | builder._occupied_by_plan(obs["entities"]) | set(map(xy, end))
    for arm in arms:
        x, y = xy(arm["arm"])
        if (x, y) in power:
            continue
        for i, j in ((0, 1), (0, -1), (-1, 1), (1, 1), (-1, -1), (1, -1)):
            p = x + i, y + j
            if p in occupied or min(dist(p, t) for t in poles) > 5:
                continue
            spec = entity("small-electric-pole", *p)
            if not preflight(game, builder, obs, [spec]).get("ok"):
                continue
            end.insert(0, spec)
            occupied.add(p)
            break
        else:
            return None
    anchor = xy(requests[0]["chest"])
    taps = {}
    for e in obs["entities"]:
        if e["name"] != "transport-belt" or len(e.get("belt_inventory") or {}) != 1:
            continue
        item = next(iter(e["belt_inventory"]))
        if item not in ("steel-plate", "iron-plate", "copper-plate"):
            continue
        x, y = xy(e)
        for d, (dx, dy) in VECTORS.items():
            p = x - dx, y - dy
            q = x - dx * 2, y - dy * 2
            if p not in power or p in occupied or q in occupied:
                continue
            taps.setdefault(item, []).append(
                (
                    dist(q, anchor),
                    dict(
                        item=item,
                        arm=entity("inserter", *p, d),
                        chest=entity("passive-provider-chest", *q),
                        belt=e["unit_number"],
                        source=e["position"],
                    ),
                )
            )
    sources = []
    for item in ("steel-plate", "iron-plate", "copper-plate"):
        options = sorted(taps.get(item, []), key=lambda q: q[0])
        for _, q in options[:24]:
            if any(xy(q[key]) in occupied for key in ("arm", "chest")):
                continue
            if preflight(game, builder, obs, [q["chest"], q["arm"]]).get("ok"):
                sources.append(q)
                occupied.update([xy(q["arm"]), xy(q["chest"])])
                break
        else:
            return None
    targets = [xy(q["chest"]) for q in sources + requests]

    def footprint(p):
        return {(p[0] + i + 0.5, p[1] + j + 0.5) for i in range(-2, 2) for j in range(-2, 2)}

    candidates = set()
    for x, y in poles:
        if min(dist((x, y), p) for p in targets) > 90:
            continue
        for dx, dy in ((3, 0), (-3, 0), (0, 3), (0, -3), (3, 3), (-3, 3), (3, -3), (-3, -3)):
            p = int(x + dx), int(y + dy)
            if max(abs(x - p[0]), abs(y - p[1])) > 3.5:
                continue
            if not footprint(p) & occupied:
                candidates.add(p)
    ports = []
    todo = set(targets)
    while todo and len(ports) < 10:
        goal = min(todo, key=lambda p: (min((dist(p, t) for t in ports), default=dist(anchor, p)), p))
        eligible = [
            p
            for p in candidates
            if (not ports and dist(p, anchor) < 25 or any(dist(p, t) <= 48 for t in ports))
            and not footprint(p) & occupied
        ]
        for p in sorted(eligible, key=lambda p: (dist(p, goal), -sum(dist(p, q) < 25 for q in todo), p))[:24]:
            if ports and dist(p, goal) >= min(dist(q, goal) for q in ports):
                return None
            if not preflight(game, builder, obs, [entity("roboport", *p)]).get("ok"):
                candidates.discard(p)
                continue
            ports.append(p)
            occupied.update(footprint(p))
            todo = {t for t in todo if dist(t, p) >= 25}
            break
        else:
            return None
    if todo:
        return None
    es = [entity("roboport", *p) for p in ports] + end + [q["chest"] for q in sources] + [q["arm"] for q in sources]
    check = preflight(game, builder, obs, es)
    if not check.get("ok"):
        return None
    return _plan(
        es,
        [],
        clearance_world_id=obs["world_id"],
        clear_obstacles=check["clear_obstacles"],
        sources=sources,
        requests=requests,
        arms=arms,
        ports_logistic=[list(t) for t in ports],
    )


OWNER = "magazine_logistics"
FILE = "magazine-logistics.json"

CONFIG = r"""
local function reject(r)return failure("ammo_logistics_"..r)end
local function read(q)
 local e=target(q.position,q.name)
 if not e or e.force~=f or e.unit_number~=q.unit then return nil end
 return e
end
if d.world_id~=x.world_id or not f.technologies["logistic-system"].researched then return reject("world")end
if d.magazine_logistics then return reject("already_connected")end
local net
for _,q in ipairs(x.ports)do
 local p=read(q)
 if not p or p.energy<=0 or not p.logistic_network or (net and p.logistic_network~=net)then return reject("network")end
 net=p.logistic_network
end
local inputs,providers,receivers={},{},{}
for _,q in ipairs(x.requests)do
 local e=read(q.chest)
 if not e or s.find_logistic_network_by_position(e.position,f)~=net then return reject("requester")end
 local sections=e.get_logistic_sections()
 if not sections or sections.sections_count>1 or (sections.sections_count==1 and sections.get_section(1).filters_count>0)then return reject("requests_changed")end
 receivers[#receivers+1]={sections=sections,item=q.item,count=q.count}
end
local function aims(p,q)return math.abs(p.x-q.x)<0.5 and math.abs(p.y-q.y)<0.5 end
for _,q in ipairs(x.sources)do
 local e=read(q.chest)
 local arm=read(q.arm)
 local belt=target(q.source,"transport-belt")
 if not e or not arm or arm.energy<=0 or not belt or belt.unit_number~=q.belt or belt.force~=f
 or not aims(arm.pickup_position,belt.position) or not aims(arm.drop_position,e.position)
 or s.find_logistic_network_by_position(e.position,f)~=net then return reject("provider")end
 providers[#providers+1]={arm=arm,chest=e,item=q.item}
end
local wire=defines.wire_connector_id.circuit_green
for _,q in ipairs(x.arms)do
 local arm=read(q.arm)
 local chest=read(q.chest)
 local src=read(q.source)
 if not arm or arm.energy<=0 or not chest or not src or not aims(arm.pickup_position,src.position) or not aims(arm.drop_position,chest.position)then return reject("transfer")end
 local ac=arm.get_wire_connector(wire,true)
 local cc=chest.get_wire_connector(wire,true)
 if not ac or not cc or #ac.connections>0 or not ac.can_wire_reach(cc)then return reject("wire")end
 inputs[#inputs+1]={arm=arm,chest=chest,ac=ac,cc=cc,item=q.item,limit=q.limit}
end
local connections={}
for _,q in ipairs(inputs)do
 if not q.ac.connect_to(q.cc,false,defines.wire_origin.player)then
  for _,v in ipairs(inputs)do if v.ac.is_connected_to(v.cc)then v.ac.disconnect_from(v.cc)end end
  return reject("connection")
 end
 connections[q.arm.unit_number]=q.chest.unit_number
end
d.magazine_logistics={connections=connections,tick=game.tick}
for _,q in ipairs(inputs)do
 local cb=q.arm.get_or_create_control_behavior()
 cb.circuit_condition={first_signal={type="item",name=q.item,quality="normal"},comparator="<",constant=q.limit}
 cb.circuit_enable_disable=true
 q.arm.inserter_stack_size_override=1
 q.arm.use_filters=true
 q.arm.set_filter(1,q.item)
end
for _,q in ipairs(providers)do
 q.chest.get_inventory(defines.inventory.chest).set_bar(2)
 q.arm.use_filters=true
 q.arm.set_filter(1,q.item)
end
for _,q in ipairs(receivers)do
 local z=q.sections.sections_count>0 and q.sections.get_section(1) or q.sections.add_section()
 z.set_slot(1,{value={type="item",name=q.item,quality="normal",comparator="="},min=q.count})
end
d.magazine_logistics.ready=true
return success{status="succeeded",reason="native_magazine_network_connected"}
"""

DEPLOY = r"""
local p=target(x.position,"roboport")
local t=d.magazine_logistics
if not t or not t.ready or not p or p.force~=f or p.unit_number~=x.unit or d.world_id~=x.world_id then return failure("ammo_port_changed")end
local count=t.paid or (t.deployed and 4 or 0)
if count~=x.expected_paid or count>=16 or not p.logistic_network or p.logistic_network.all_logistic_robots>12 then return failure("ammo_robot_count_changed")end
local stack={name="logistic-robot",quality="normal",count=4}
local dest=p.get_inventory(defines.inventory.roboport_robot)
if not dest.can_insert(stack) or inv.get_item_count{name=stack.name,quality="normal"}<4 then return failure("robot_stock_missing")end
if inv.remove(stack)~=4 then return failure("robot_payment")end
local n=dest.insert(stack)
if n<4 then inv.insert{name=stack.name,count=4-n} return failure("robot_delivery")end
t.deployed=t.deployed or game.tick
t.paid=count+4
return success{status="succeeded",reason="four_paid_logistic_robots_deployed"}
"""


def spare_circuits(ex, obs, count):
    from .advanced_circuits import _key as belt_key
    from .electric_engine_supply import _collect_surplus

    item = "advanced-circuit"
    if obs["inventory"].get(item, 0) >= count:
        return None
    blue = ex.blue.state
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and set(e.get("belt_inventory") or {}) == {item}
        and blue["bindings"].get(belt_key(e)) == e["unit_number"]
    ]
    return _collect_surplus(obs, belts, item, 60, "use spare red circuits for paid logistics construction")


def frame_supply(ex, obs, live):
    from .utility_science import FRAME, CELL, feed
    from .advanced_circuits import _key as machine_key

    state = _read(Path(ex.game.cfg.runtime_dir) / "utility-science.json")
    if (
        not state.get("verified_tick")
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    machines = [
        e
        for e in live.values()
        if e.get("recipe") in (CELL, FRAME)
        and e.get("electric_network_connected")
        and state["bindings"].get(machine_key(e)) == e["unit_number"]
    ]
    if sorted(m["recipe"] for m in machines) != sorted((CELL, FRAME, FRAME)):
        return None
    action = feed(ex, obs, machines, [])
    if action.get("type"):
        return dict(action, reason="stage paid frame components for ammunition logistics")


def robot_demand(paid, plan, live):
    if paid >= 16:
        return False
    if not paid:
        return True
    return any(
        (live[(q["chest"]["name"], xy(q["chest"]))].get("inventory") or {}).get(q["item"], 0) < q["count"] // 2
        for q in plan["requests"]
    )


def grow(ex, obs):
    if obs.get("tick", 0) < getattr(ex, "next_ammo_network", 0) or not obs.get("enabled_recipes", {}).get("roboport"):
        return None
    ex.next_ammo_network = obs["tick"] + 180
    factory = ex._piercing_factory()
    if not factory.commissioned or not factory._identity(obs):
        return None
    root = Path(ex.game.cfg.runtime_dir)
    path = root / FILE
    state = _read(path)
    if not state:
        board = ex.production_rows._board(obs)
        if not board or board["blocks"].get("piercing_ammo") != factory.state["plan"]:
            return None
        plan = ex.site.magazine_logistics(ex.builder, obs, board, factory.state["core"])
        if not plan:
            ex.next_ammo_network = obs["tick"] + 3600
            return None
        state = dict(world_id=obs["world_id"], catalog_fingerprint=ex.catalog.fingerprint, plan=plan)
        _atomic_json(path, state)
    if (
        state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not _publish(root, obs, ex.catalog, state, OWNER)
    ):
        return None
    plan = state["plan"]
    live = {(q["name"], xy(q)): q for q in obs["entities"] if q.get("unit_number")}

    def bound(e):
        return dict(e, unit=live[(e["name"], xy(e))]["unit_number"])

    unlocked = obs["enabled_recipes"].get("requester-chest")
    for e in plan["entities"]:
        if e["name"] == "requester-chest" and not unlocked:
            continue
        if e["name"] == "inserter" and not unlocked:
            continue
        if (e["name"], xy(e)) in live:
            continue
        item = e["name"]
        if obs["inventory"].get(item, 0) < 1:
            if obs.get("crafting_queue"):
                return None
            need = sum(
                int(i["amount"]) for i in ex.catalog.recipes[item]["ingredients"] if i["name"] == "advanced-circuit"
            )
            a = spare_circuits(ex, obs, need) or ex._rocket_launch().supply.next(
                obs, item, 1, stage=OWNER, collect_top=True
            )
        else:
            build = dict(plan, entities=[e])
            if item == "roboport":
                check = preflight(ex.game, ex.builder, obs, [e])
                if not check.get("ok"):
                    return None
                build["clear_obstacles"] = check["clear_obstacles"]
            a = ex.builder.ensure_plan(obs, build)
        return a if a.get("type") else None
    if not unlocked:
        return None
    status = ex.game.query(
        "local t=d.magazine_logistics return success{tick=game.tick,ready=t and t.ready,done=t and t.deployed,paid=t and (t.paid or (t.deployed and 4 or 0)),started=t and t.tick}"
    )
    if not status.get("ok"):
        return None
    ports = [bound(e) for e in plan["entities"] if e["name"] == "roboport"]
    if status.get("done"):
        if not state.get("deployed"):
            state.update(
                deployed=status["done"],
                baseline={
                    str(e["unit_number"]): e["products_finished"]
                    for e in live.values()
                    if e.get("recipe") == "piercing-rounds-magazine"
                },
            )
            _atomic_json(path, state)
        if not robot_demand(status["paid"], plan, live):
            ex.next_ammo_network = obs["tick"] + 3600
            return None
        ex.next_ammo_network = obs["tick"] + 480
    if status.get("ready"):
        if obs["inventory"].get("logistic-robot", 0) < 4:
            if obs.get("crafting_queue"):
                return None
            from .utility_science import FRAME, transfer

            missing = 4 - obs["inventory"].get("logistic-robot", 0) - obs["inventory"].get(FRAME, 0)
            if missing > 0:
                for machine in live.values():
                    stock = (machine.get("output_inventory") or {}).get(FRAME, 0)
                    if machine.get("recipe") == FRAME and stock:
                        return dict(
                            transfer(obs, machine, FRAME, min(missing, stock), "crafter_output"),
                            reason="collect finished frames for logistics",
                        )
                action = frame_supply(ex, obs, live)
                if action:
                    return action
            from .production_science import _processor_surplus

            if obs["inventory"].get("electronic-circuit", 0) < 8:
                action = _processor_surplus(ex, obs, green=True)
                if action:
                    return action
            a = ex._rocket_launch().supply.next(obs, "logistic-robot", 4, stage=OWNER, collect_top=True)
            return a if a.get("type") else None
        return dict(
            type="deploy_ammo_robots",
            expected_paid=status["paid"],
            world_id=obs["world_id"],
            position=ports[0]["position"],
            unit=ports[0]["unit"],
            reason="deploy paid logistic robots for magazine ingredients",
        )
    if status.get("started"):
        return None
    if any(
        (q["chest"]["name"], xy(q["chest"])) not in live
        or bound(q["chest"])["unit"] != factory.state["bindings"].get(_key(q["chest"]))
        for q in plan["arms"]
    ):
        return None
    return dict(
        type="configure_ammo_network",
        world_id=obs["world_id"],
        ports=ports,
        requests=[dict(q, chest=bound(q["chest"])) for q in plan["requests"]],
        sources=[dict(q, chest=bound(q["chest"]), arm=bound(q["arm"])) for q in plan["sources"]],
        arms=[dict(q, chest=bound(q["chest"]), arm=bound(q["arm"]), source=bound(q["source"])) for q in plan["arms"]],
        reason="commission limited circuit feeds and native requests for ammunition",
    )
