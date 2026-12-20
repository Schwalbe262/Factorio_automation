"""Restore registered process lines and publish only builds with matching paid job receipts."""

from copy import deepcopy
import json

from .core.deterministic_state import _atomic_json
from .infrastructure_repair import _hash, _key, _read, _same_frame


def _location(e):
    return e["name"], e["position"]["x"], e["position"]["y"]


def paid_builds(root, world, tick, wanted):
    """Pair each build result with its original same-world job and exact child intent."""
    ledger = _read(root / "jobs.json")
    if ledger.get("world_id") != world or ledger["last_tick"] > tick:
        return {}
    keys = {k for k, j in ledger["jobs"].items() if j.get("world_id") == world}
    intents, paid = {}, {}
    path = root / "job-events.jsonl"
    with path.open("rb") as stream:
        start = max(0, path.stat().st_size - 16 * 1024 * 1024)
        stream.seek(start)
        if start:
            stream.readline()
        for raw in stream:
            if b"action_intent" not in raw and b"action_result" not in raw:
                continue
            row = json.loads(raw)
            key = row.get("key")
            if key not in keys or row.get("tick", tick + 1) > tick:
                continue
            if row.get("event") == "action_intent":
                intents[key] = row
            elif row.get("event") == "action_result":
                intent = intents.pop(key, None)
                if not intent or intent["tick"] != row["tick"]:
                    continue
                action, receipt = intent["action"], row["result"]
                if action.get("type") not in ("build", "build_many"):
                    continue
                for child, r in zip(action.get("actions", [action]), receipt.get("results", [receipt])):
                    unit = r.get("unit_number")
                    if unit not in wanted or child.get("type") != "build" or r.get("reused"):
                        continue
                    if (
                        r.get("ok") is True
                        and r.get("status") == "succeeded"
                        and _location(child) == _location(wanted[unit])
                    ):
                        paid[unit] = dict(job=key, tick=row["tick"], intent=_hash(intent), result=_hash(row))
    return paid


def _port_updates(value, replacements):
    """Update live fluid references only. Never rewrite a historical proof."""
    if isinstance(value, list):
        for child in value:
            _port_updates(child, replacements)
    if isinstance(value, dict):
        unit = value.get("unit_number")
        if unit in replacements and value.get("position"):
            spec, new = replacements[unit]
            if _location(value) != _location(spec):
                raise ValueError("plant replacement endpoint mismatch")
            value["unit_number"] = new
        for k, child in value.items():
            if k not in ("proof", "bindings", "defense_preview", "planning_evidence") and not k.endswith("history"):
                _port_updates(child, replacements)


def _publish(path, docs, intent):
    for name, edit in intent["updates"].items():
        if name not in docs or _hash(edit["value"]) != edit["after"]:
            raise ValueError("invalid plant repair publication")
        if _hash(_read(path.parent / name)) not in (edit["before"], edit["after"]):
            raise ValueError("plant repair owner changed")
    for name, edit in intent["updates"].items():
        _atomic_json(path.parent / name, edit["value"])
        if docs[name] is not None:
            docs[name].state = edit["value"]
    _atomic_json(
        path,
        dict(
            world_id=intent["world_id"],
            catalog_fingerprint=intent["catalog_fingerprint"],
            phase="published",
            tick=intent["tick"],
        ),
    )


def _published_rows(root, world, live, expected, published):
    """Allow only recorded belt releases whose exact replacement splitter stands."""
    if published == expected:
        return expected
    from .bus_lane import ROUTE_TAPS_FILE

    path = root / ROUTE_TAPS_FILE
    ledger = _read(path) if path.exists() else {}
    if ledger.get("world_id") != world:
        return None
    released = set()
    for tap in ledger.get("taps", {}).values():
        spec = tap["splitter"]
        actual = live.get(_location(spec))
        if actual and actual["direction"] == spec["direction"]:
            released.update(("transport-belt", p["x"], p["y"]) for p in tap["remove"])
    rows = [e for e in expected if _location(e) not in released]
    return rows if rows == published else None


def _finish_blue_tap(ex, obs, root, board, live, expected, published):
    """Only finish construction between paid belt removal and the splitter standing."""
    from .bus_lane import ROUTE_TAPS_FILE
    from .mine_trunk import cutover

    world = obs["world_id"]
    ledger = _read(root / ROUTE_TAPS_FILE) if (root / ROUTE_TAPS_FILE).exists() else {}
    if ledger.get("world_id") != world or not getattr(ex, "production_rows", None):
        return None
    for name, record in ledger.get("taps", {}).items():
        if record.get("tapped_block") != "chemical_science_production":
            continue
        owner = name.split(":", 1)[0]
        plan = board["blocks"].get(owner)
        if not plan or not owner.startswith("production_row_") or plan.get("clearance_world_id") != world:
            continue
        key = owner.removeprefix("production_row_")
        if not key or not key.replace("-", "").replace("_", "").isalnum():
            continue
        state = ex.production_rows.state(key)
        if (
            not _same_frame(state, world, ex.catalog.fingerprint)
            or state.get("key") != key
            or state.get("phase") != "build"
            or state.get("plan") != plan
        ):
            continue
        spec = record["splitter"]
        if _location(spec) in live or len(record["remove"]) != 1:
            continue
        pos = record["remove"][0]
        tile = ("transport-belt", pos["x"], pos["y"])
        if tile in live or not any(_location(e) == tile for e in expected):
            continue
        # Verify the exact board delta. This projection never changes a binding or proves a build.
        projected = {**live, _location(spec): spec}
        if _published_rows(root, world, projected, expected, published) is None:
            continue
        for tap in state.get("route_taps", []):
            if (
                tap.get("name") != name
                or not tap.get("released")
                or tap.get("built")
                or tap.get("remove") != record["remove"]
                or tap.get("tapped_block") != record["tapped_block"]
                or any(tap["splitter"].get(k) != v for k, v in spec.items())
                or tap["splitter"] not in tap["entities"]
                or not all(e in plan["entities"] for e in tap["entities"])
            ):
                continue
            action = cutover(ex.builder, obs, tap)
            if action and action.get("type") in ("build", "build_many"):
                return action
    return None


def _pipe_guard(ex, obs, pipe):
    """Guard an occupied break using the same paid perimeter as the well."""
    p = pipe["position"]
    x, y = p["x"], p["y"]
    scope = f"pipe-repair-{x:g}-{y:g}"
    area = [[x - 3.5, y - 3.5], [x + 3.5, y + 3.5]]
    action = ex.perimeter.ensure_coverage(obs, scope, [area])
    return action if action and action.get("type") else None


def restore(ex, obs):
    """Called under the executor writer lock after defense and unresolved-action checks."""
    world, cat = obs["world_id"], ex.catalog.fingerprint
    root = ex.petroleum.path.parent
    path = root / "plant-recovery.json"
    refs = {c.path.name: c for c in (ex.petroleum, ex.gas_distribution, ex.chemicals)}
    oil = getattr(ex, "oil_gathering", None)
    if oil is not None:
        refs[oil.path.name] = oil
        refs["parallel-oil.json"] = None
    refs["fluid-sources.json"] = None
    blue = getattr(ex, "blue", None)
    if blue is not None:
        refs[blue.path.name] = blue
    if path.exists():
        pending = _read(path)
        if not _same_frame(pending, world, cat) or pending["tick"] > obs["tick"]:
            return {"status": "blocked", "reason": "plant_recovery_world_changed"}
        if pending["phase"] == "publishing":
            _publish(path, refs, pending)
    live = {_location(e): e for e in obs["entities"]}
    occupied = {location[1:] for location in live}
    for (name, x, y), entity in live.items():
        if name == "splitter":
            dx, dy = (0.5, 0) if entity["direction"] in (0, 8) else (0, 0.5)
            occupied.update(((x - dx, y - dy), (x + dx, y + dy)))
    plants = [
        ("basic_petroleum", ex.petroleum, ex.petroleum.state),
        ("gas_distribution", ex.gas_distribution, ex.gas_distribution.state),
    ]
    if oil is not None:
        plants.append(("oil_gathering", oil, oil.state))
    plants.extend(("chemical_" + item, ex.chemicals, q) for item, q in ex.chemicals.state.get("products", {}).items())
    if blue is not None:
        plants.append(("chemical_science_production", blue, blue.state))
    missing, changes = [], []
    board = None
    for block, controller, state in plants:
        if state.get("phase") != "verified" or not _same_frame(state, world, cat):
            continue
        kinds = ("pipe", "pipe-to-ground", "small-electric-pole")
        if controller is oil:
            kinds += ("pumpjack",)
        if controller is blue:
            kinds = ("inserter", "long-handed-inserter", "transport-belt")
        elif block == "chemical_sulfur":
            kinds += ("chemical-plant", "fast-inserter", "transport-belt")
        published = None
        for spec in state["plan"]["entities"]:
            if spec["name"] not in kinds:
                continue
            old = state["bindings"].get(_key(spec))
            e = live.get(_location(spec))
            if type(old) is not int or (e and e.get("unit_number") == old):
                continue
            if board is None:
                board = _read(root / "pcb-board.json")
            plan = board["blocks"].get(block, {})
            if published is None:
                published = _published_rows(root, world, live, state["plan"]["entities"], plan.get("entities"))
            if not _same_frame(board, world, cat) or plan.get("clearance_world_id") != world:
                return {"status": "blocked", "reason": "plant_recovery_plan_changed"}
            if published is None:
                if controller is blue:
                    action = _finish_blue_tap(
                        ex, obs, root, board, live, state["plan"]["entities"], plan.get("entities")
                    )
                    if action:
                        return action
                return {"status": "blocked", "reason": "plant_recovery_plan_changed"}
            if spec not in published:
                continue
            if spec["name"] == "pumpjack":
                if spec.get("mining_resource") != "crude-oil" or not spec.get("mining_footprint"):
                    continue
                if not e:
                    from .planning import preflight

                    check = preflight(ex.game, ex.builder, obs, [spec])
                    if not check.get("ok") or check.get("clear_obstacles"):
                        continue
            if not e:
                if spec["name"] == "transport-belt" and _location(spec)[1:] in occupied:
                    continue  # A later crossing or splitter may own the belt tile.
                missing.append(spec)
            elif type(e.get("unit_number")) is int and (
                spec["name"] in ("pipe", "small-electric-pole") or e["direction"] == spec["direction"]
            ):
                changes.append((controller.path.name, state.get("product"), spec, old, e["unit_number"]))
    if changes:
        wanted = {new: spec for _, _, spec, _, new in changes}
        paid = paid_builds(root, world, obs["tick"], wanted)
        if set(paid) != set(wanted):
            return {"status": "blocked", "reason": "plant_replacement_paid_receipt_missing"}
        docs = {name: _read(root / name) for name in refs if (root / name).exists()}
        if any(not _same_frame(d, world, cat) or (refs[n] and refs[n].state != d) for n, d in docs.items()):
            return {"status": "blocked", "reason": "plant_replacement_owner_changed"}
        # Pay for the replacement first. Restore its recipe before accepting the new unit.
        for _, _, spec, _, _ in changes:
            if spec.get("recipe") and live[_location(spec)].get("recipe") != spec["recipe"]:
                return ex.builder.ensure_plan(obs, dict(ok=True, entities=[spec]))
        after = deepcopy(docs)
        replacements = {}
        for name, item, spec, old, new in changes:
            owner = after[name] if not item else after[name]["products"][item]
            owner["bindings"][_key(spec)] = new
            owner.setdefault("plant_repair_history", []).append(
                dict(key=_key(spec), old_unit=old, unit_number=new, **paid[new])
            )
            replacements[old] = (spec, new)
        for doc in after.values():
            _port_updates(doc, replacements)
        for tap in after.get("parallel-oil.json", {}).get("taps", []):
            pump = tap.get("pump")
            if tap.get("owner") != "oil_gathering" or not pump or pump["unit"] not in replacements:
                continue
            spec, new = replacements[pump["unit"]]
            if (spec["name"], spec["position"], spec["direction"]) != ("pumpjack", pump["position"], pump["direction"]):
                return {"status": "blocked", "reason": "plant_replacement_well_changed"}
            pump["unit"] = new
        updates = {n: dict(before=_hash(docs[n]), after=_hash(d), value=d) for n, d in after.items() if d != docs[n]}
        intent = dict(world_id=world, catalog_fingerprint=cat, tick=obs["tick"], phase="publishing", updates=updates)
        _atomic_json(path, intent)
        _publish(path, refs, intent)
    if missing:
        missing.sort(key=lambda q: q["name"] != "small-electric-pole")
        action = ex.builder.ensure_plan(obs, dict(ok=True, entities=missing))
        # A raid on a pipe corridor must not freeze repairs at a separate
        # defended well. Keep every skipped asset on the original ledger.
        if action.get("status") == "blocked" and action.get("reason") == "reserved block placement is obstructed":
            positions = json.dumps(json.dumps([e["position"] for e in missing]))
            survey = ex.game.query(
                """local positions=helpers.json_to_table("""
                + positions
                + """)
local clear={}
local occupied=nil
for i,p in ipairs(positions)do
 if s.count_entities_filtered{position=p,radius=12,force="enemy"}==0 then clear[#clear+1]=i
 elseif not occupied and s.count_entities_filtered{position=p,radius=2,force="enemy",type="unit"}>0
  and s.count_entities_filtered{position=p,radius=32,force="enemy",type={"unit-spawner","turret"}}==0 then
  occupied=i
 end
end
return success{clear=clear,occupied=occupied}"""
            )
            if survey.get("ok"):
                safe = [e for i, e in enumerate(missing, 1) if i in survey["clear"]]
                if safe and len(safe) < len(missing):
                    action = ex.builder.ensure_plan(obs, dict(ok=True, entities=safe))
                if action.get("status") == "blocked" and survey.get("occupied"):
                    target = missing[survey["occupied"] - 1]
                    if target["name"] in ("pipe", "pipe-to-ground"):
                        return _pipe_guard(ex, obs, target)
        if action.get("type") or action.get("status") == "waiting":
            return action
    return None
