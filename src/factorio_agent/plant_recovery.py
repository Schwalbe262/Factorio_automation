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


def restore(ex, obs):
    """Called under the executor writer lock after defense and unresolved-action checks."""
    world, cat = obs["world_id"], ex.catalog.fingerprint
    root = ex.petroleum.path.parent
    path = root / "plant-recovery.json"
    refs = {c.path.name: c for c in (ex.petroleum, ex.gas_distribution, ex.chemicals)}
    oil = getattr(ex, "oil_gathering", None)
    if oil is not None:
        refs[oil.path.name] = oil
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
        for spec in state["plan"]["entities"]:
            kinds = (
                ("inserter", "long-handed-inserter")
                if controller is blue
                else ("pipe", "pipe-to-ground", "small-electric-pole")
            )
            if spec["name"] not in kinds:
                continue
            old = state["bindings"].get(_key(spec))
            e = live.get(_location(spec))
            if type(old) is not int or (e and e.get("unit_number") == old):
                continue
            if board is None:
                board = _read(root / "pcb-board.json")
            plan = board["blocks"].get(block, {})
            if (
                not _same_frame(board, world, cat)
                or plan.get("entities") != state["plan"]["entities"]
                or plan.get("clearance_world_id") != world
            ):
                return {"status": "blocked", "reason": "plant_recovery_plan_changed"}
            if not e:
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
        updates = {n: dict(before=_hash(docs[n]), after=_hash(d), value=d) for n, d in after.items() if d != docs[n]}
        intent = dict(world_id=world, catalog_fingerprint=cat, tick=obs["tick"], phase="publishing", updates=updates)
        _atomic_json(path, intent)
        _publish(path, refs, intent)
    if missing:
        missing.sort(key=lambda q: q["name"] != "small-electric-pole")
        action = ex.builder.ensure_plan(obs, dict(ok=True, entities=missing))
        if action.get("type") or action.get("status") == "waiting":
            return action
    return None
