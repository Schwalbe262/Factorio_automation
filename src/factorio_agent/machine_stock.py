"""Produced rows as construction stock sources (hook for ``V2Bootstrap.ensure_item``).

``MachineStock(rows)(observation, item)`` describes the machine source of
``item`` or returns None when there is none (no ``produce`` row for it):

* ``status`` "producing": the row is verified, its stock chest and every
  machine are on the map, and its machines finished at least one product
  within the last ``STALL_TICKS`` game ticks (or the chest holds stock);
* "building": a row exists but has not been verified yet (it may itself be
  waiting for this item, so it never justifies waiting);
* "stalled": verified, but no machine progress for ``STALL_TICKS`` and an
  empty chest (starved input, lost power): callers fall back to hand crafting;
* "broken": verified, but the chest or a machine is missing from the map.

A belt-output row (``produce`` with ``output: belt``) has no chest: None.

The chest is published on the PCB board as the row's ``output`` port, so the
ordinary batched ``take_many`` collection (``construction_supply``) is
allowed to take the product from it; no new transfer action is needed.
"""

from __future__ import annotations

from .transport import xy

STALL_TICKS = 3600  # one game minute without a finished product


def protect_belt_feed(ex, obs):
    """Use carried belts on the damaged source before spending them on a long extension."""
    from .construction_supply import COLLECT_BATCH

    item = "transport-belt"
    if not obs.get("inventory", {}).get(item) or not obs.get("launch"):
        return None
    stock = getattr(getattr(ex, "bootstrap", None), "machine_stock", None)
    if not callable(stock):
        return None
    source = stock(obs, item)
    if not isinstance(source, dict) or source.get("stock", COLLECT_BATCH) >= COLLECT_BATCH:
        return None
    ex.builder._sync(obs)
    return restore_belt_supply(ex.production_rows, obs, dict(evidence=dict(machine=source, missing=COLLECT_BATCH)))


def restore_belt_supply(rows, obs, result):
    """Repair a damaged belt source when its stock cannot fill a collection batch."""
    from .construction_supply import COLLECT_BATCH
    from .core.deterministic_builder import _plan
    from .planned_tap import released_tiles
    from .planning import preflight

    item = "transport-belt"
    evidence = result.get("evidence") or {}
    source = (evidence.get("machine") or {}).get("chest")
    if not source or rows.game.backend != "assisted":
        return None
    state = rows.state(item)
    plan = state.get("plan")
    if (
        not plan
        or state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != rows.catalog.fingerprint
        or state.get("item") != item
        or state.get("refit")
        or (rows._board(obs) or {}).get("blocks", {}).get("production_row_transport-belt") != plan
    ):
        return None
    chest = state["line"]["tail"]["chest"]
    live = {(e["name"], xy(e)): e for e in obs["entities"] if e.get("unit_number")}
    output = live.get((chest["name"], xy(chest)))
    if (
        not output
        or output.get("inventory", {}).get(item, 0) >= min(COLLECT_BATCH, evidence.get("missing", 1))
        or any(source.get(k) != chest[k] for k in ("name", "position"))
    ):
        return None
    if not any(
        q.get("recipe") == item and live.get((q["name"], xy(q)), {}).get("recipe") == item for q in plan["entities"]
    ):
        return None
    released = released_tiles(rows.root, obs["world_id"], include_pending=True)
    order = ("small-electric-pole", "fast-inserter", "inserter", "long-handed-inserter", item)
    missing = [q for q in plan["entities"] if q["name"] in order and (q["name"], xy(q)) not in live]
    for q in sorted(missing, key=lambda q: order.index(q["name"])):
        if xy(q) in released or ("entity-ghost", xy(q)) in live:
            continue
        check = preflight(rows.game, rows.builder, obs, [q])
        repair = _plan([q], [])
        if not check.get("ok"):
            if check.get("reason") == "block_protected_entity_obstruction" and check.get("entity") == "item-on-ground":
                pickup = rows.builder._recover_resource_cell_obstruction(obs, repair, q)
                if pickup and pickup.get("type") == "take":
                    return pickup
            continue
        if check.get("clear_obstacles"):
            continue
        action = rows.builder.ensure_plan(obs, repair)
        if action.get("type") in ("craft", "take", "take_many", "build", "build_many"):
            return action
    return None


class MachineStock:
    def __init__(self, rows):
        self.rows = rows
        self._progress: dict[str, tuple[float, int]] = {}

    def __call__(self, observation: dict, item: str) -> dict | None:
        if not self.rows.path(item).exists():
            return None
        state = self.rows.state(item)
        if state.get("world_id") != observation.get("world_id"):
            return None
        found = self._row(observation, state, item, item)
        sibling = (state.get("sibling") or {}).get("key")
        if found is None or sibling != item + "__row2" or not self.rows.path(sibling).exists():
            return found
        second = self.rows.state(sibling)
        if second.get("world_id") != observation["world_id"] or second.get("item") != item:
            return found
        other = self._row(observation, second, sibling, item)
        if (
            other
            and other["status"] == "producing"
            and (found["status"] != "producing" or other["stock"] > found["stock"])
        ):
            return other
        return found

    def _row(self, observation, state, key, item):
        if (state.get("line") or {}).get("tail", {}).get("mode") == "belt":
            return None  # a belt-output row feeds other rows; it holds no stock (production_layout.belt_tail)
        if state.get("phase") != "verified":
            return {"status": "building", "item": item}
        actual = {(e.get("name"), *xy(e)): e for e in observation.get("entities", []) if "position" in e}
        line = state["line"]
        chest_spec = line["tail"]["chest"]
        chest = actual.get((chest_spec["name"], *xy(chest_spec)))
        machines = [actual.get((e["name"], *xy(e))) for e in line["main"]["entities"] if e.get("recipe")]
        if chest is None or any(m is None for m in machines):
            return {"status": "broken", "item": item, "reason": "row chest or machine missing"}
        stock = int((chest.get("inventory") or {}).get(item, 0))
        finished = sum(int(m.get("products_finished") or 0) for m in machines)
        tick = int(observation.get("tick") or 0)
        seen = self._progress.get(key)
        if seen is None or finished > seen[0]:
            self._progress[key] = (finished, tick)
            seen = self._progress[key]
        idle = tick - seen[1]
        status = "producing" if stock > 0 or idle <= STALL_TICKS else "stalled"
        return {
            "status": status,
            "item": item,
            "chest": {"name": chest_spec["name"], "position": dict(chest_spec["position"])},
            "stock": stock,
            "products_finished": finished,
            "ticks_without_progress": idle,
        }
