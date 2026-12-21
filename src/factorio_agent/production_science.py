"""Parallel paid production science workstations feeding the existing lab bank."""

from .advanced_circuits import _key
from .board import entity
from .core.deterministic_builder import _plan
from .core.deterministic_state import _atomic_json
from .gas_link_build import _read
from .industrial_targets import INDUSTRIAL, PURPLE_RESEARCH
from .industry import SCIENCE_COURIER_BATCH
from .orbital_research import _labs
from .parallel_science import MACHINE
from .planning import preflight
from .research_queue import queue_action
from .transport import xy

TECH = "research-speed-5"
PACK = "production-science-pack"
OWNER = "production_science"
MODULE = "productivity-module"
FURNACE = "electric-furnace"
STICK = "iron-stick"
RAIL = "rail"
# Two pack assemblers, backed by enough module machines for 12 packs/min.
BANK = (STICK, RAIL, FURNACE, MODULE, MODULE, PACK, PACK)
BATCH = {STICK: 25, RAIL: 50, FURNACE: 2, MODULE: 3, PACK: 2}
# One furnace assembler and two module assemblers supply four matched
# pack crafts for the same 40 advanced circuits as the normal load.
PAIRED_BATCH = {**BATCH, FURNACE: 4, MODULE: 2}


def paired_backlog(obs):
    if obs.get("research") == "research-speed-6":
        waiting = sum(
            max(0, lab["inventory"].get("utility-science-pack", 0) - lab["inventory"].get(PACK, 0))
            for lab in obs.get("entities", [])
            if lab.get("name") == "lab" and lab.get("electric_network_connected") and lab.get("inventory")
        )
        return waiting >= 2 * SCIENCE_COURIER_BATCH
    return False


def batch_sizes(obs):
    return PAIRED_BATCH if paired_backlog(obs) else BATCH


def prepare(game, builder, obs, board, *, bank=BANK, occupied=()):
    anchors = [
        e
        for e in obs["entities"]
        if e["name"] == "small-electric-pole" and e.get("unit_number") and e.get("electric_network_id")
    ]
    blocked = {xy(e) for e in obs["entities"]}
    blocked.update(occupied)
    zones = []
    for block in board["blocks"].values():
        blocked.update(builder._occupied_by_plan(block.get("entities", [])))
        if block.get("reserved_area"):
            zones.append(block["reserved_area"])
    zones.extend(r["area"] for r in board.get("shared_main_bus", {}).get("reservations", []) if r.get("area"))
    rows, witnesses, seen = [], {}, set()
    for pole in sorted(anchors, key=lambda e: e["unit_number"]):
        x, y = xy(pole)
        for dx, dy in ((2, 0), (-2, 0), (0, 2), (0, -2), (2, 2), (2, -2), (-2, 2), (-2, -2)):
            p = (x + dx, y + dy)
            if p in seen:
                continue
            seen.add(p)
            spec = entity(MACHINE, *p, recipe=bank[len(rows)])
            cells = builder._occupied_by_plan([spec])
            if blocked & cells or any(l <= i < r and t <= j < b for (l, t), (r, b) in zones for i, j in cells):
                continue
            check = preflight(game, builder, obs, [spec])
            if not check.get("ok"):
                continue
            rows.append(spec)
            witnesses[_key(pole)] = pole["unit_number"]
            blocked.update(cells)
            if len(rows) == len(bank):
                check = preflight(game, builder, obs, rows)
                if not check.get("ok"):
                    return None
                return _plan(
                    rows,
                    [],
                    layout_policy=OWNER,
                    interface_units=witnesses,
                    clearance_world_id=obs["world_id"],
                    clear_obstacles=check["clear_obstacles"],
                )
    return None


def _transfer(obs, machine, item, count, inventory):
    return dict(
        type="take" if inventory == "crafter_output" else "insert",
        name=machine["name"],
        position=machine["position"],
        unit_number=machine["unit_number"],
        world_id=obs["world_id"],
        expected_recipe=machine.get("recipe"),
        production_science=True,
        inventory=inventory,
        item=item,
        count=count,
        reason="transfer a batch for research speed 5",
    )


def _green_supply(ex, obs, *, refill_only=False):
    """Keep the commissioned circuit row supplied and collect a batch at its output."""
    from .electric_engine_supply import CIRCUIT, _collect_surplus, starved_circuit_machines
    from .science_engine_supply import batch_iron

    rows = ex.production_rows
    key = CIRCUIT + "__belt"
    row = rows.state(key) or {}
    if (
        row.get("phase") != "verified"
        or row.get("key") != key
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not row.get("plan")
        or (rows._board(obs) or {}).get("blocks", {}).get("production_row_" + key) != row["plan"]
    ):
        return None
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}

    def find(spec):
        return live.get(_key(spec), {})

    belts = [
        e
        for spec in row["line"]["entities"]
        if spec["name"] == "transport-belt"
        and (e := find(spec))
        and e.get("direction") == spec.get("direction")
        and set(e.get("belt_inventory") or {}) == {CIRCUIT}
    ]
    if not refill_only:
        action = _collect_surplus(obs, belts, CIRCUIT, 5, "collect circuits for productivity modules")
        if action:
            return action
    # One paid trip can restart all starved machines on the verified line.
    # Use the same eligibility checks as a single-machine refill.
    targets = {m["unit_number"]: m for m in starved_circuit_machines(row, find)}
    if not targets:
        return None
    first = next(iter(targets.values()))
    action = batch_iron(ex, obs, first, "supply iron for production science circuits")
    if not action or action["type"] != "insert" or len(targets) == 1:
        return action
    from .construction_supply import COLLECT_BATCH

    count = action["count"]
    width = min(len(targets), count // COLLECT_BATCH)
    if width < 2:
        return action
    share, extra = divmod(count, width)
    return dict(
        type="science_round",
        world_id=obs["world_id"],
        moves=[
            _transfer(obs, m, "iron-plate", share + (i < extra), "crafter_input")
            for i, m in enumerate(list(targets.values())[:width])
        ],
        reason="feed parallel electronic circuit assemblers for science",
    )


def _work_order(machines, held):
    """Match furnaces and modules one-for-one, counting material already staged in assemblers."""
    stock = {item: held.get(item, 0) + sum(m["inventory"].get(item, 0) for m in machines) for item in (FURNACE, MODULE)}
    for m in machines:
        if m["recipe"] in stock and m.get("status_name") == "working":
            stock[m["recipe"]] += 1

    def order(m):
        product = m["recipe"]
        return (
            0 if product == PACK else 1 if product in stock else 2,
            stock.get(product, 0),
            # Prefer a partly loaded station when the stock priority ties.
            -m["inventory"].get("advanced-circuit", 0) if product in stock else 0,
            m.get("products_finished", 0),
        )

    for m in sorted(machines, key=order):
        product = m["recipe"]
        if product in stock and stock[product] >= min(4, min(stock.values()) + 2):
            continue
        yield m


def _brick_stone_sources(ex, obs):
    """Use backed-up stone on the published approach, outside the furnace bank."""
    from .construction_supply import MAX_SOURCES, TRUNK_FUEL_TILE_MIN

    rows = ex.production_rows
    state = _read(rows.root / "planned-brick.json")
    plan = state.get("plan") or {}
    area = (state.get("bank") or {}).get("reserved_area")
    if (
        state.get("phase") != "verified"
        or state.get("owner") != "brick_production"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or plan.get("clearance_world_id") != obs["world_id"]
        or plan.get("raw") != "stone"
        or plan.get("product") != "stone-brick"
        or not area
        or (rows._board(obs) or {}).get("blocks", {}).get("brick_production") != plan
    ):
        return []
    (left, top), (right, bottom) = area
    tiles = {xy(e): e["direction"] for e in plan["entities"] if e["name"] == "transport-belt" and "direction" in e}
    sources = []
    for e in obs["entities"]:
        stock = e.get("belt_inventory") or {}
        if e["name"] != "transport-belt" or not e.get("unit_number") or set(stock) != {"stone"}:
            continue
        x, y = xy(e)
        if (left <= x < right and top <= y < bottom) or tiles.get((x, y)) != e.get("direction", 0):
            continue
        if stock["stone"] >= TRUNK_FUEL_TILE_MIN:
            source = dict(kind="belt", name=e["name"], unit_number=e["unit_number"], position=e["position"])
            sources.append((stock["stone"], source))
    sources.sort(key=lambda row: (-row[0], row[1]["unit_number"]))
    return sources[:MAX_SOURCES]


def _rail_stone(ex, obs, count):
    """Prefer the mining lane when it can supply the same number of batches."""
    from .construction_supply import MAX_ITEMS, COLLECT_BATCH

    sources = ex.bootstrap._trunk_fuel_sources(obs, "stone")
    available = sum(n for n, _ in sources) - 2 * COLLECT_BATCH
    if available < min(count, MAX_ITEMS) and count >= COLLECT_BATCH:
        approach = _brick_stone_sources(ex, obs)
        # Reserve ten bricks per electric furnace, with two stone per brick.
        surplus = sum(n for n, _ in approach) - 2 * 10 * batch_sizes(obs)[FURNACE]
        if surplus >= COLLECT_BATCH and surplus // COLLECT_BATCH > available // COLLECT_BATCH:
            sources, available = approach, surplus
    batch = min(count, available, MAX_ITEMS) // COLLECT_BATCH * COLLECT_BATCH
    if batch < COLLECT_BATCH:
        return None
    return dict(
        type="take_many",
        item="stone",
        count=batch,
        world_id=obs["world_id"],
        sources=[s for _, s in sources],
        reason="supply the production science rail assembler from verified stone belts",
    )


def _processor_surplus(ex, obs, *, green=False):
    """Keep the processor buffer covered by finished units and input circuits."""
    from .circuit_split import UNIT, RED, _commissioned_feed, processor_crafts_to_reserve
    from .electric_engine_supply import _collect_surplus
    from .production_rows import BLOCK_PREFIX
    from .rocket_feed import launch_verified

    if not launch_verified(obs):
        return None
    rows = ex.production_rows
    feed = _commissioned_feed(rows, obs)
    if not feed:
        return None
    plan = feed[0]["plan"]
    if (rows._board(obs) or {}).get("blocks", {}).get(BLOCK_PREFIX + UNIT) != plan:
        return None
    item, per_craft = ("electronic-circuit", 20) if green else (RED, 2)
    reserve = per_craft * processor_crafts_to_reserve(feed[0], obs)
    tiles = {xy(e): e.get("direction", 0) for e in plan["entities"] if e["name"] == "transport-belt"}
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and tiles.get(xy(e)) == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {item}
    ]
    if not any(e["belt_inventory"][item] >= 4 for e in belts):
        return None
    return _collect_surplus(obs, belts, item, reserve, "supply purple science from backed-up processor input")


def _finish_furnaces(ex, obs, machines):
    """Collect the last bulk input before surplus rail or circuit trips."""
    if obs.get("research") != "research-speed-6":
        return None
    held = obs["inventory"]
    if held.get(FURNACE) or held.get(PACK, 0) >= SCIENCE_COURIER_BATCH:
        return None
    if any(m.get("output_inventory", {}).get(m["recipe"]) for m in machines if m["recipe"] in (PACK, FURNACE)):
        return None
    furnaces = [m for m in machines if m["recipe"] == FURNACE]
    packs = [m for m in machines if m["recipe"] == PACK and not m["inventory"].get(FURNACE)]
    if len(furnaces) != 1 or not packs:
        return None
    inputs = ex.catalog.recipes[PACK]["ingredients"]
    if not any(
        all(i["name"] == FURNACE or m["inventory"].get(i["name"], 0) >= i["amount"] for i in inputs) for m in packs
    ):
        return None
    staged = furnaces[0]["inventory"]
    gaps = [
        (i["name"], int(i["amount"]))
        for i in ex.catalog.recipes[FURNACE]["ingredients"]
        if staged.get(i["name"], 0) < i["amount"]
    ]
    if len(gaps) != 1 or gaps[0][0] not in ("stone-brick", "steel-plate"):
        return None
    item, amount = gaps[0]
    have = staged.get(item, 0)
    if held.get(item, 0) >= amount - have:
        return None
    action = ex.bootstrap.ensure_item(obs, item, batch_sizes(obs)[FURNACE] * amount - have)
    if action and action.get("type") in ("take", "take_many") and action.get("item") == item:
        return action
    return None


def parallel_lab_batch(obs, labs, item, available):
    """One lab per pack, filling idle labs before assigning a second matched pack."""
    batch = SCIENCE_COURIER_BATCH
    purple_only = obs.get("research") in (TECH, *INDUSTRIAL) and item == PACK
    if (not purple_only and obs.get("research") != "research-speed-6") or available < batch:
        return []
    yellow = "utility-science-pack"
    other = yellow if item == PACK else PACK
    base = ("automation-science-pack", "logistic-science-pack", "chemical-science-pack")
    ready = {
        lab["unit_number"]: lab
        for lab in labs
        if lab.get("electric_network_connected")
        and lab.get("status_name") == "missing_science_packs"
        and not lab["inventory"].get(item)
        and all(lab["inventory"].get(k) for k in base)
    }
    if purple_only:
        return [ready[k] for k in sorted(ready)[:batch]] if len(ready) >= batch else []
    # Yellow opens a group, purple finishes it. Always prefer a queued counterpart.
    targets = sorted(ready.values(), key=lambda m: (not m["inventory"].get(other), m["unit_number"]))
    if item != PACK:
        return targets[:batch] if len(targets) >= batch else []
    slots = []
    for depth in range(batch):
        for lab in targets:
            if all(lab["inventory"].get(k, 0) > depth for k in (*base, other)):
                slots.append(lab)
                if len(slots) == batch:
                    return slots
    return []


def _bank_round(ex, obs, machines, labs, missing=None):
    """Plan one courier round against the same bound bank, debiting each stack once."""
    supply = _finish_furnaces(ex, obs, machines)
    if supply:
        return supply
    held = dict(obs["inventory"])
    moves = []

    def move(m, item, n, slot):
        moves.append(_transfer(obs, m, item, n, slot))
        held[item] = held.get(item, 0) + (n if slot == "crafter_output" else -n)

    for m in machines:
        item = m["recipe"]
        n = m.get("output_inventory", {}).get(item, 0)
        limit = 100 if item in (RAIL, STICK) else 10
        if (
            n
            and held.get(item, 0) < limit
            and (m.get("status_name") != "working" or n >= {RAIL: 10, STICK: 10}.get(item, 1))
        ):
            move(m, item, n, "crafter_output")

    group = parallel_lab_batch(obs, labs, PACK, held.get(PACK, 0))
    if group:
        for lab in {e["unit_number"]: e for e in group}.values():
            move(lab, PACK, group.count(lab), "lab_input")
    else:
        for lab in sorted(labs, key=lambda e: (e["inventory"].get(PACK, 0), e["unit_number"])):
            if held.get(PACK, 0) < SCIENCE_COURIER_BATCH or lab["inventory"].get(PACK, 0) >= SCIENCE_COURIER_BATCH:
                break
            move(lab, PACK, SCIENCE_COURIER_BATCH, "lab_input")

    # A staged furnace and module can wait indefinitely while their
    # replacements take the steel needed by the rail assembler.
    rail_wait = False
    if obs.get("research") == "research-speed-6" and any(m["recipe"] == RAIL for m in machines):
        for m in machines:
            if m["recipe"] != PACK:
                continue
            gaps = {
                i["name"]
                for i in ex.catalog.recipes[PACK]["ingredients"]
                if m["inventory"].get(i["name"], 0) + held.get(i["name"], 0) < i["amount"]
            }
            if gaps == {RAIL}:
                rail_wait = True
                break

    # Prefer a pack assembler that can finish with this load. Otherwise two
    # partially filled machines can each wait for the other's component.
    def priority(m):
        if m["recipe"] != PACK:
            return (1 if rail_wait and m["recipe"] == RAIL else 2, 0)
        gaps = [
            max(0, int(i["amount"]) - m["inventory"].get(i["name"], 0) - held.get(i["name"], 0))
            for i in ex.catalog.recipes[PACK]["ingredients"]
        ]
        return (0, sum(gap > 0 for gap in gaps))

    # A second module assembler must not take the reds left for a furnace.
    batches = batch_sizes(obs)
    # Keep the existing stock priority for the first of each recipe.
    ordered = []
    deferred = []
    first = set()
    for machine in sorted(_work_order(machines, held), key=priority):
        recipe = machine["recipe"]
        if recipe in (FURNACE, MODULE) and recipe in first:
            deferred.append(machine)
        else:
            first.add(recipe)
            ordered.append(machine)
    ordered.extend(deferred)
    rail_inputs = {}
    for index, m in enumerate(ordered):
        product = m["recipe"]
        if held.get(product, 0) >= (100 if product in (RAIL, STICK) else 10):
            continue
        reserve = {}
        if product == PACK:
            # Start both assemblers now if a complete craft fits in each.
            for peer in ordered[index + 1 :]:
                if peer["recipe"] != PACK:
                    continue
                for ingredient in ex.catalog.recipes[PACK]["ingredients"]:
                    key, per = ingredient["name"], int(ingredient["amount"])
                    need = max(0, per - m["inventory"].get(key, 0))
                    reserve[key] = max(0, per - peer["inventory"].get(key, 0))
                    if need + reserve[key] > held.get(key, 0):
                        reserve.clear()
                        break
                break
        for i in ex.catalog.recipes[product]["ingredients"]:
            item, amount = i["name"], int(i["amount"])
            staged = m["inventory"].get(item, 0)
            if staged < amount and held.get(item, 0) >= amount - staged:
                available = held[item] - reserve.get(item, 0)
                if item == "advanced-circuit" and product in (FURNACE, MODULE):
                    # Reserve one craft per remaining station in priority
                    # order before preloading any extra crafts here.
                    for peer in ordered[index + 1 :]:
                        if peer["recipe"] not in (MODULE, FURNACE):
                            continue
                        gap = max(0, amount - peer["inventory"].get(item, 0))
                        if available >= amount - staged + gap:
                            available -= gap
                move(m, item, min(available, amount * batches[product] - staged), "crafter_input")
            elif staged < amount and item not in BANK and missing is not None:
                deficit = amount * batches[product] - staged
                if rail_wait and product == RAIL:
                    rail_inputs[item] = deficit
                if item == "advanced-circuit" and product in (MODULE, FURNACE):
                    # A single trip can supply the whole commissioned bank.
                    missing[item] = missing.get(item, 0) + deficit
                else:
                    missing.setdefault(item, deficit)
    if len(moves) == 1:
        return moves[0]
    if moves:
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=moves,
            reason="collect and redistribute paid production science batches",
        )
    if "stone" in rail_inputs:
        action = _rail_stone(ex, obs, rail_inputs["stone"])
        if action:
            return action
    if "steel-plate" in rail_inputs:
        action = ex.bootstrap.ensure_item(obs, "steel-plate", rail_inputs["steel-plate"])
        if action and action.get("type") in ("take", "take_many") and action.get("item") == "steel-plate":
            return action


def _plastic_outlet(ex, obs, blocks, red):
    """Draw a batch from a backed-up chemical output still bound to the red row."""
    from .construction_supply import COLLECT_BATCH
    from .electric_engine_supply import _collect_surplus

    item = "plastic-bar"
    source = red.get("plastic_source") or {}
    chem = getattr(getattr(ex, "chemicals", None), "state", {}) or {}
    state = chem.get("products", {}).get(item) or {}
    plan = blocks.get("chemical_" + item)
    if (
        not plan
        or state.get("plan") != plan
        or state.get("phase") != "verified"
        or state.get("product") != item
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or source.get("item") != item
        or source.get("world_id") != obs["world_id"]
        or source.get("name") != "transport-belt"
        or source.get("direction") != "output"
        or not source.get("unit_number")
        or red["bindings"].get(_key(source)) != source["unit_number"]
        or not any(
            p.get("item") == item
            and p.get("direction") == "output"
            and xy(p) == xy(source)
            and p.get("facing") == source.get("facing")
            for p in plan.get("ports", [])
        )
    ):
        return None
    bindings = state.get("bindings", {})
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number") and bindings.get(_key(e)) == e["unit_number"]}
    for q in plan["entities"]:
        e = live.get(_key(q))
        if q.get("recipe") != item or not e or e.get("recipe") != item or not e.get("products_finished"):
            continue
        if e.get("status_name") == "item_ingredient_shortage" and not e.get("inventory", {}).get("coal"):
            from .science_belt_repair import plastic_coal

            repair = plastic_coal(ex, obs, blocks, state, e)
            if (
                repair
                or ex.game.backend != "assisted"
                or not e.get("electric_network_connected")
                or (e.get("fluids") or {}).get("petroleum-gas", 0) < 20
                or live.get(_key(source), {}).get("unit_number") != source["unit_number"]
                or any(b["name"] == "boiler" and b.get("status_name") == "no_fuel" for b in obs["entities"])
            ):
                return repair
            from .steam_restore import tapped_surplus

            held = obs["inventory"].get("coal", 0)
            if held < 50:
                return tapped_surplus(ex, obs, plastic=True)
            return dict(
                _transfer(obs, e, "coal", 50, "crafter_input"), reason="restart coal-starved plastic production"
            )
        if e.get("status_name") == "full_output":
            break
    else:
        return None
    belts = {
        _key(q): e
        for q in plan["entities"]
        if q["name"] == "transport-belt"
        and (e := live.get(_key(q)))
        and e.get("direction", 0) == q.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {item}
    }
    if belts.get(_key(source), {}).get("unit_number") != source["unit_number"]:
        return None
    return _collect_surplus(
        obs, list(belts.values()), item, COLLECT_BATCH, "feed the red row from its backed-up plastic outlet"
    )


def plastic_fuel(ex, obs):
    """Finish a full plastic delivery before steel draws its first eight coal."""
    from .construction_supply import MAX_ITEMS

    if obs["inventory"].get("coal", 0) < MAX_ITEMS and obs["tick"] < getattr(ex, "next_plastic_supply", 0):
        return None
    ex.next_plastic_supply = obs["tick"] + 600
    action = _plastic_surplus(ex, obs, fuel_only=True)
    if action and action.get("item") == "coal" and action.get("type") in ("insert", "take_many"):
        return action


def _plastic_surplus(ex, obs, *, fuel_only=False):
    """Use the bound plastic outlet or spare stock from a commissioned structure row."""
    from .construction_supply import COLLECT_BATCH
    from .electric_engine_supply import _collect_surplus

    state = getattr(getattr(ex, "advanced_circuits", None), "state", None) or {}
    if (
        state.get("phase") != "verified"
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
    ):
        return None
    rows = ex.production_rows
    blocks = (rows._board(obs) or {}).get("blocks", {})
    red = "advanced-circuit"
    plastic = "plastic-bar"
    if fuel_only:
        # A simultaneous shortage of green circuits must not suppress fuel
        # for the shared plant. The outlet validates both live bindings.
        return _plastic_outlet(ex, obs, blocks, state)
    specs = {
        _key(q) for q in blocks.get("advanced_circuit_production", {}).get("entities", []) if q.get("recipe") == red
    }
    targets = [
        e
        for e in obs["entities"]
        if e.get("recipe") == red
        and e.get("unit_number")
        and e.get("electric_network_connected")
        and e.get("status_name") == "item_ingredient_shortage"
        and _key(e) in specs
        and state["bindings"].get(_key(e)) == e["unit_number"]
        and e["inventory"].get(plastic, 0) < 2
        and e["inventory"].get("electronic-circuit", 0) >= 2
        and e["inventory"].get("copper-cable", 0) >= 4
    ]
    if len(targets) < 2:
        return None
    held = obs["inventory"].get(plastic, 0)
    if held >= COLLECT_BATCH:
        width = min(len(targets), held // 4)
        count = min(10, held // width // 2 * 2)
        return dict(
            type="science_round",
            world_id=obs["world_id"],
            moves=[_transfer(obs, m, plastic, count, "crafter_input") for m in targets[:width]],
            reason="share plastic across starved red circuit assemblers",
        )
    outlet = _plastic_outlet(ex, obs, blocks, state)
    if outlet:
        return outlet
    from .parallel_density import spare_plastic

    extra = spare_plastic(ex, obs, blocks)
    if extra:
        return extra
    product = "low-density-structure"
    row = rows.state(product) or {}
    plan = blocks.get("production_row_" + product)
    output = row.get("line", {}).get("output") or {}
    if (
        not plan
        or row.get("phase") != "verified"
        or row.get("world_id") != obs["world_id"]
        or row.get("catalog_fingerprint") != ex.catalog.fingerprint
        or row.get("plan") != plan
        or output.get("item") != product
        or output.get("direction") != "output"
        or output not in plan.get("ports", [])
    ):
        return None
    if not any(
        e.get("unit_number")
        and e["name"] == output["name"]
        and xy(e) == xy(output)
        and e.get("inventory", {}).get(product, 0) >= 50
        for e in obs["entities"]
    ):
        return None
    tiles = {xy(e): e.get("direction", 0) for e in plan["entities"] if e["name"] == "transport-belt"}
    belts = [
        e
        for e in obs["entities"]
        if e["name"] == "transport-belt"
        and e.get("unit_number")
        and tiles.get(xy(e)) == e.get("direction", 0)
        and set(e.get("belt_inventory") or {}) == {plastic}
    ]
    return _collect_surplus(obs, belts, plastic, 50, "retain ten structure crafts and share spare plastic")


def _reserve_blue_lane(ex, obs, blue):
    from .parallel_science import producing_units
    from .science_engine_supply import BLUE, uses_pack

    if not uses_pack(ex, obs):
        return False

    def stock(item):
        return obs["inventory"].get(item, 0) + sum(
            (e.get("inventory") or {}).get(item, 0) + (e.get("belt_inventory") or {}).get(item, 0)
            for e in obs["entities"]
        )

    # A long belt can hold several batches while the lab end is still empty.
    # Protect the feed only while receivers are dry, with a cap for blocked belts.
    packs = stock(BLUE)
    if uses_pack(ex, obs, PACK) and stock(PACK) <= packs:
        return False
    if packs >= SCIENCE_COURIER_BATCH:
        if not blue.get("commissioning_proof", {}).get("lab_units"):
            return False
        labs = _labs(ex, obs)
        if (
            packs >= SCIENCE_COURIER_BATCH * len(labs)
            or sum(lab.get("status_name") == "missing_science_packs" and not lab["inventory"].get(BLUE) for lab in labs)
            < 2
        ):
            return False
    units = set(blue.get("commissioning_proof", {}).get("science_units", [])) | producing_units(ex, obs)
    for e in obs["entities"]:
        inv = e.get("inventory") or {}
        if (
            e.get("recipe") == BLUE
            and e.get("unit_number") in units
            and e.get("electric_network_connected")
            and inv.get("engine-unit", 0) >= 2
            and inv.get("sulfur", 0)
            and inv.get("advanced-circuit", 0) < 3
            and not inv.get(BLUE)
        ):
            return True
    return False


def _restart_red_inputs(ex, obs):
    """Restart stalled red production with held inputs or buffered surplus."""
    from .construction_supply import COLLECT_BATCH, PLATE_BATCH
    from .parallel_circuits import feed_green
    from .science_engine_supply import circuit_iron

    if obs.get("research") != "research-speed-6" or ex.game.backend != "assisted":
        return None
    held = obs["inventory"]
    green = "electronic-circuit"
    stalled = {
        e["unit_number"]
        for e in obs["entities"]
        if e.get("recipe") == "advanced-circuit"
        and e.get("unit_number")
        and e.get("status_name") == "item_ingredient_shortage"
        and e["inventory"].get(green, 0) < 2
    }
    if not stalled:
        return None
    pickup = None
    if not getattr(ex, "reserve_mine_iron", False):
        action = circuit_iron(ex, dict(obs, production_science_iron=True), requested=obs["research"], stalled=True)
        if action and action.get("item") == "iron-plate":
            if action.get("type") == "insert":
                return action
            if action.get("type") == "take_many" and action.get("count") == PLATE_BATCH:
                pickup = action
    stock = dict(held)
    stock[green] = max(0, held.get(green, 0) - COLLECT_BATCH)
    if stock[green] < COLLECT_BATCH:
        if pickup or len(stalled) < 2:
            return pickup
        return feed_green(ex, dict(obs, inventory=stock), stalled_units=stalled)
    action = feed_green(ex, dict(obs, inventory=stock), replenish=lambda: None)
    if action and any(m.get("unit_number") in stalled for m in action.get("moves", [action])):
        return action
    return pickup


def paired_red_supply(ex, obs, missing):
    """Prefer processor surplus, then restart starved lines before small belt pickups."""
    from .oil_speed import collect_red

    spare = _processor_surplus(ex, obs)
    if spare:
        return spare
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        blue.get("phase") != "verified"
        or blue.get("world_id") != obs["world_id"]
        or blue.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not blue.get("bindings")
        or _reserve_blue_lane(ex, obs, blue)
    ):
        return None
    held = obs["inventory"].get("advanced-circuit", 0)
    # Include circuits still travelling from the commissioned producer.
    # Keep the extra pickup scope local to paired science and leave both
    # saved binding maps untouched.
    producer = getattr(getattr(ex, "advanced_circuits", None), "state", None) or {}
    if (
        producer.get("phase") == "verified"
        and producer.get("world_id") == obs["world_id"]
        and producer.get("catalog_fingerprint") == ex.catalog.fingerprint
        and producer.get("bindings")
    ):
        blue = dict(blue, bindings={**producer["bindings"], **blue["bindings"]})
    action = collect_red(obs, blue, missing - held, track_batch=True)
    if missing > held and (not action or action["count"] < 10):
        restart = _restart_red_inputs(ex, obs)
        if restart:
            return restart
    if action and action["count"] + held >= 5:
        return action


def feed(ex, obs, machines, labs):
    from .science_engine_supply import circuit_iron

    held = obs["inventory"]
    # The dedicated green line needs iron even while the pack machines are
    # busy with a previous batch. Cover the trip before the next red shortage.
    active = obs.get("research") in PURPLE_RESEARCH
    missing = {}
    paired = obs.get("research") == "research-speed-6"
    if active and not paired:
        # A finished batch can start five labs immediately, before another
        # upstream trip. The bank round collects outputs before distributing.
        available = held.get(PACK, 0) + sum(
            m.get("output_inventory", {}).get(PACK, 0) for m in machines if m.get("recipe") == PACK
        )
        if parallel_lab_batch(obs, labs, PACK, available):
            return _bank_round(ex, obs, machines, labs)
    # A shortage of stone in the rail cell does not describe blue science demand.
    blue = getattr(getattr(ex, "blue", None), "state", None) or {}
    if (
        not active
        and blue.get("phase") == "verified"
        and blue.get("world_id") == obs["world_id"]
        and blue.get("catalog_fingerprint") == ex.catalog.fingerprint
        and _reserve_blue_lane(ex, obs, blue)
    ):
        action = _plastic_surplus(ex, obs)
        if action:
            return action
    if paired:
        # A yellow-loaded lab is waiting for purple. Finish a possible craft
        # before sending its courier back upstream for more iron.
        action = _bank_round(ex, obs, machines, labs, missing)
        if action:
            return action
        if "advanced-circuit" in missing:
            action = paired_red_supply(ex, obs, missing["advanced-circuit"])
            if action:
                return action
            action = _plastic_surplus(ex, obs)
            if action:
                return action
    if active:
        # Steel furnaces can keep the iron feed below eight plates per tile.
        # Draw only a full batch above the acid reserve, on this job's view.
        obs = dict(obs, production_science_iron=True)
        action = circuit_iron(ex, obs, requested=obs["research"])
        if action:
            return action
        from .science_speed import accelerate

        action = accelerate(ex, obs, circuits_only=True)
        if action:
            return action
        # Refill the other green line before the module bank runs dry.
        # Limit this work to one trip per six seconds so the bank still
        # gets turns while the processor reserve is being replenished.
        if obs["tick"] >= getattr(ex, "next_parallel_green", 0):
            from .parallel_circuits import feed_green

            ex.next_parallel_green = obs["tick"] + 360
            action = feed_green(ex, obs, replenish=lambda: _green_supply(ex, obs, refill_only=True))
            if action:
                return action
    if not paired:
        action = _bank_round(ex, obs, machines, labs, missing)
        if action:
            return action
    if "stone" in missing:
        action = _rail_stone(ex, obs, missing["stone"])
        if action:
            return action
    if "advanced-circuit" in missing and not active:
        action = circuit_iron(ex, obs, requested=TECH)
        if action:
            return action
    if "electronic-circuit" in missing:
        action = _processor_surplus(ex, obs, green=True) or _green_supply(ex, obs)
        if action:
            return action
    for item, count in missing.items():
        if item == "advanced-circuit":
            from .oil_speed import collect_red
            from .parallel_circuits import feed_green

            blue = ex.blue.state or {}
            if (
                blue.get("world_id") == obs["world_id"]
                and blue.get("phase") == "verified"
                and blue.get("catalog_fingerprint") == ex.catalog.fingerprint
            ):
                # A backed-up processor branch can supply several complete
                # module/furnace pairs without chasing individual moving reds.
                surplus = _processor_surplus(ex, obs)
                if surplus:
                    return surplus
                reserved = _reserve_blue_lane(ex, obs, blue)
                red = None if reserved else collect_red(obs, blue, count - held.get(item, 0))
                # Use the wait for a full craft to keep parallel red assemblers supplied.
                if red and red["count"] + held.get(item, 0) >= 5:
                    return red
                if not paired:
                    plastic = _plastic_surplus(ex, obs)
                    if plastic:
                        return plastic
                action = feed_green(ex, obs, replenish=lambda: _green_supply(ex, obs, refill_only=True))
                if action:
                    return action
                if red:
                    return red
                if reserved:
                    continue
        result = ex.bootstrap.ensure_item(obs, item, count)
        if result.get("type") in ("take", "take_many"):
            return result
    return dict(status="waiting", reason="production_science_batch", evidence=dict(missing=missing))


SURVEY = """
local t=f.technologies["research-speed-5"]
if not t or not t.enabled then return failure("production_research_missing") end
local pending={}
local function ready(tech)
 for _,v in pairs(tech.prerequisites) do
  if not v.researched then
   if not v.enabled or not string.match(v.name,"^research%-speed%-[1-4]$") or not ready(v) then return false end
   pending[#pending+1]=v.name
  end
 end
 return true
end
if not ready(t) then return failure("production_research_locked") end
return success{tick=game.tick,done=t.researched,pending=pending,
 consumed=f.get_item_production_statistics(s).get_output_count("production-science-pack")}
"""


def proof(ex, obs, *, file="production-science.json", survey=SURVEY, tech=TECH, bank=BANK):
    state = _read(ex.production_rows.root / file)
    if (
        not state
        or state.get("world_id") != obs["world_id"]
        or state.get("catalog_fingerprint") != ex.catalog.fingerprint
        or not state.get("verified_tick")
    ):
        return None
    now = ex.game.query(survey)
    if now.get("ok") and now["done"] and now["tick"] >= state["verified_tick"] and now["consumed"] > state["consumed"]:
        return dict(technology=tech, consumed=now["consumed"] - state["consumed"], tick=now["tick"], machines=len(bank))
    return None


def step(ex, obs):
    return run_bank(ex, obs, OWNER, BANK, SURVEY, ex.site.production_science, operate)


def run_bank(ex, obs, owner, bank, survey, site, run):
    root = ex.production_rows.root
    path = root / (owner.replace("_", "-") + ".json")
    board = ex.production_rows._board(obs)
    if not board or ex.game.backend != "assisted" or not all(obs["enabled_recipes"].get(n) for n in (*bank, MACHINE)):
        return dict(status="blocked", reason="production_science_requirements_missing")
    state = _read(path)
    plan = board["blocks"].get(owner)
    if not state:
        now = ex.game.query(survey)
        if not now.get("ok") or now["done"] or plan:
            return dict(status="blocked", reason="production_science_baseline_missing")
        # Accept the native queue first. Reserve and build the bank while
        # those earlier lab-speed tiers consume ground science.
        if now.get("pending"):
            queue = queue_action(
                obs, now["pending"], reason="research earlier lab speed tiers during science construction"
            )
            if queue:
                return queue
        plan = site(ex.builder, obs, board)
        if not plan:
            return dict(status="blocked", reason="production_science_no_connected_site")
        state = dict(
            world_id=obs["world_id"],
            catalog_fingerprint=ex.catalog.fingerprint,
            bindings={},
            plan=plan,
            consumed=now["consumed"],
            tick=obs["tick"],
        )
        _atomic_json(path, state)
    if (
        state["world_id"] != obs["world_id"]
        or state["catalog_fingerprint"] != ex.catalog.fingerprint
        or state["tick"] > obs["tick"]
        or (plan and plan != state["plan"])
    ):
        return dict(status="blocked", reason="production_science_state_changed")
    if not plan:
        if state["bindings"] or site(ex.builder, obs, board) != state["plan"]:
            return dict(status="blocked", reason="production_science_reservation_changed")
        plan = state["plan"]
    if owner not in board["blocks"]:
        board["blocks"][owner] = plan
        _atomic_json(root / "pcb-board.json", board)
    # Long purple and yellow research jobs bypass shared_upkeep. Once the
    # bank is commissioned, let coverage follow newly published rows.
    if state.get("verified_tick") and getattr(ex, "radar_auto_enabled", False):
        turns = getattr(ex, "science_service_turns", 0)
        if turns:
            ex.science_service_turns = turns - 1
        else:
            ex.builder._sync(obs)
            background = ex._continue_background_construction(obs, owner)
            if background:
                # Leave a courier batch worth of turns between paid actions.
                # A radar power/scan wait must never become a research wait.
                ex.science_service_turns = SCIENCE_COURIER_BATCH
                if background.get("type"):
                    return background
    return service_bank(ex, obs, path, state, board, bank, run)


def service_bank(ex, obs, path, state, board, bank, run=None):
    """Maintain an already validated plan even after its original research job finishes."""
    plan = state["plan"]
    live = {_key(e): e for e in obs["entities"] if e.get("unit_number")}
    expected = {**plan["interface_units"], **state.get("replaced_poles", {}), **state["bindings"]}
    changed = {k: v for k, v in expected.items() if live.get(k, {}).get("unit_number") != v}
    if changed:
        from .science_restore import restore

        return restore(ex, obs, path, state, changed, live)
    machines = [live[_key(q)] for q in plan["entities"] if _key(q) in live]
    if len(machines) > len(state["bindings"]):
        state["bindings"] = {_key(e): e["unit_number"] for e in machines}
        _atomic_json(path, state)
    if len(machines) != len(bank) or tuple(e.get("recipe") for e in machines) != bank:
        result = ex.builder.ensure_plan(obs, plan)
        if result.get("status") == "succeeded":
            return dict(status="waiting", reason="production_science_refresh")
        return result
    if not all(e.get("electric_network_connected") for e in machines):
        if state.get("verified_tick") and state.get("replaced_poles"):
            repair = ex.site.science_power_gap(ex.builder, obs, machines)
            if repair:
                return repair
        return dict(status="waiting", reason="production_science_power")
    if not state.get("verified_tick") and all(e.get("products_finished", 0) > 0 for e in machines):
        state["verified_tick"] = obs["tick"]
        _atomic_json(path, state)
    return run(ex, obs, state, board, machines) if run else None


# Infinite technologies advance their level and never report researched.
INDUSTRIAL_SURVEY = (
    """
local pending={}
for _,name in ipairs({"""
    + ",".join(f'"{name}"' for name in INDUSTRIAL)
    + """})do
 local t=f.technologies[name]
 if not t or not t.enabled then return failure("industrial_technology_missing")end
 if not t.researched and t.level<=t.prototype.level then
  for _,p in pairs(t.prerequisites)do
   if not p.researched then return failure("industrial_prerequisite_missing")end
  end
  pending[#pending+1]=name
 end
end
return success{tick=game.tick,done=#pending==0,pending=pending,
 consumed=f.get_item_production_statistics(s).get_output_count("production-science-pack")}
"""
)


def industrial_evidence(ex, obs, result=None, parameters=None):
    return proof(ex, obs, survey=INDUSTRIAL_SURVEY, tech=INDUSTRIAL[-1])


def industrial_step(ex, obs, parameters):
    from .handlers.upkeep import defense_upkeep_while_waiting

    result = run_bank(ex, obs, OWNER, BANK, INDUSTRIAL_SURVEY, ex.site.production_science, industrial_turn)
    return defense_upkeep_while_waiting(ex, obs, result)


def industrial_turn(ex, obs, state, board, machines):
    from .science_steel import support

    now = ex.game.query(INDUSTRIAL_SURVEY)
    if not now.get("ok"):
        return dict(status="blocked", reason=now.get("reason", "industrial_survey_failed"))
    if now["done"]:
        evidence = industrial_evidence(ex, obs)
        if evidence:
            return dict(status="succeeded", reason="Nauvis industrial upgrades complete", evidence=evidence)
        return dict(status="blocked", reason="industrial_evidence_missing")
    queue = queue_action(obs, now["pending"], reason="increase Nauvis productivity and unlock faster equipment")
    if queue:
        return queue
    return plastic_fuel(ex, obs) or support(ex, obs, board) or feed(ex, obs, machines, _labs(ex, obs))


def operate(ex, obs, state, board, machines):
    labs = _labs(ex, obs)
    if state.get("verified_tick") and labs:
        evidence = proof(ex, obs)
        if evidence:
            return dict(
                status="succeeded", reason="research speed 5 completed with production science", evidence=evidence
            )
        if not obs.get("technologies", {}).get("research-speed-4"):
            now = ex.game.query(SURVEY)
            if not now.get("ok"):
                return dict(status="blocked", reason=now.get("reason", "production_research_locked"))
            if now.get("pending"):
                queue = queue_action(obs, now["pending"], reason="finish earlier lab speed tiers")
                if queue:
                    return queue
                # Start smelting for rails and furnaces before the first purple
                # research consumes the buffer. Keep unrelated research on feed.
                if obs.get("research") == "research-speed-4" and "research-speed-4" in now["pending"]:
                    from .science_steel import support

                    action = support(ex, obs, board)
                    if action:
                        return action
                return feed(ex, obs, machines, labs)
        queue = queue_action(obs, [TECH], reason="increase lab research speed with production science")
        if queue:
            return queue
    if state.get("verified_tick") and obs.get("research") == TECH:
        from .science_steel import support

        action = plastic_fuel(ex, obs) or support(ex, obs, board)
        if action:
            return action
    return feed(ex, obs, machines, labs)
