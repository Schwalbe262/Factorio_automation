import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase

from factorio_agent import coal_split as cs, mine_trunk
from factorio_agent.board import entity
from factorio_agent.bus_lane import BusLane
from factorio_agent.power_coal_tap import PowerCoalTap


class CoalSplit(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        meta = dict(world_id="w", catalog_fingerprint="c")
        game = NS(cfg=NS(runtime_dir=root), backend="assisted")
        kept = [entity("transport-belt", i + 0.5, 8.5, 4) for i in range(44)]
        power = dict(**meta, ok=True, phase="done", trunk="coal", kept=kept)
        plan = dict(clearance_world_id="w", trunk="coal", replaced_feed=True, entities=kept)
        builder = NS(state=dict(**meta, coal_plan=plan))
        catalog = NS(fingerprint="c")
        self.lane = BusLane(game, builder, catalog, outposts=None, item="coal")
        splitter = entity("splitter", 3.5, 2, 4)
        belt = entity("transport-belt", 4.5, 1.5, 4)
        tap = cs._variant(
            dict(
                name="bus_lane:coal",
                built=True,
                trunk="coal",
                splitter=splitter,
                entities=[splitter, belt],
                port=dict(position=belt["position"]),
            ),
            "after",
        )
        self.lane.state = dict(
            **meta,
            phase="verified",
            source=dict(kind="mine_trunk_tap", tap=tap),
            plan=dict(entities=[]),
            connection=dict(item="coal"),
        )
        self.lane._save()
        (root / "pcb-board.json").write_text(json.dumps(dict(**meta, blocks={})))
        self.splitter = dict(tap["splitter"], unit_number=12)
        self.plant = dict(
            entity("chemical-plant", 10.5, 13.5),
            unit_number=13,
            recipe="plastic-bar",
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
            fluids={"petroleum-gas": 80},
            inventory={},
        )
        chem = dict(**meta, phase="verified", bindings={cs._key(self.plant): 13})
        self.ex = NS(
            power_coal_tap=NS(state=power),
            game=game,
            builder=builder,
            catalog=catalog,
            bus_lane=lambda item: self.lane,
            chemicals=NS(state={"products": {"plastic-bar": chem}}),
        )
        self.obs = dict(
            tick=100,
            world_id="w",
            entities=[self.splitter, dict(belt, unit_number=14), self.plant]
            + [dict(e, unit_number=100 + i, belt_inventory={"coal": 8}) for i, e in enumerate(kept)],
        )
        self.lane._publish(self.obs)

    def step(self):
        self.obs["tick"] += 300
        return cs.balance(self.ex, self.obs)

    def power_branch(self, downstream="steam:coal:1", along=7):
        power = PowerCoalTap(self.ex.game, self.ex.builder, self.ex.catalog)
        power.state = self.ex.power_coal_tap.state
        self.ex.power_coal_tap = power
        branch = dict(self.lane.state["source"]["tap"], name=downstream, along=along)
        mine_trunk.record_tap(self.root, "w", branch)
        self.lane.state = {}
        splitter = entity("splitter", -1.5, 2, 4)
        belt = entity("transport-belt", -0.5, 1.5, 4)
        tap = cs._variant(
            dict(
                branch,
                name="power:coal",
                owner="power",
                along=2,
                splitter=splitter,
                entities=[splitter, belt],
                port=dict(position=belt["position"]),
            ),
            "first",
        )
        power.state.update(tap=tap, branch=dict(entities=[]))
        mine_trunk.record_tap(self.root, "w", tap, block=power._block())
        boiler = entity("boiler", 45, 8.5)
        self.ex.builder.state["power_plan"] = dict(entities=[boiler])
        live = dict(tap["splitter"], unit_number=23)
        self.obs["entities"].extend(
            [live, dict(belt, unit_number=24), dict(boiler, unit_number=25, inventory={"coal": 2})]
        )
        return live

    def test_share_with_built_coal_bus_before_first_delivery_and_stop_when_boiler_drains(self):
        live = self.power_branch("bus_lane:coal")
        self.assertEqual(self.step()["output_priority"], "none")
        live["splitter_output_priority"] = "none"
        self.obs["entities"][-1]["inventory"] = {}
        self.assertEqual(self.step()["output_priority"], "left")

    def test_upstream_bus_cannot_divert_primary_coal(self):
        self.power_branch("bus_lane:coal", along=1)
        self.assertIsNone(self.step())

    def test_brick_hub_port_shares_only_its_bound_splitter_and_restores_for_power(self):
        from factorio_agent.material_supply import DedicatedMaterials

        supply = self.ex.material_supply = DedicatedMaterials(self.ex.game, self.ex.builder, self.ex.catalog, None)
        tap = dict(self.lane.state["source"]["tap"], name="dedicated_materials:coal", owner="dedicated_materials")
        port = tap["port"]
        meta = dict(world_id="w", catalog_fingerprint="c")
        entry = dict(
            **meta,
            mode="trunk_tap",
            resource="coal",
            purpose=None,
            phase="verified",
            trunk="coal",
            material_supply_id=supply._supply_id("w", "coal"),
            tap=tap,
            ports={"coal": port},
            bank=dict(plan=dict(resource="coal")),
            reserved_area=[[0, 0], [6, 6]],
            entity_units=[],
        )
        supply.state = dict(**meta, supplies={"coal": entry})
        self.assertIsNone(supply._bind(self.obs, entry))
        tail = entity("transport-belt", 6.5, 1.5, 4)
        self.lane.state.update(
            source=dict(kind="board_port", port=port),
            phase="build",
            trunk=dict(tail=tail["position"], lane=3),
            plan=dict(entities=[tail]),
        )
        self.lane._publish(self.obs)
        mine_trunk.record_tap(self.root, "w", tap, block=supply._trunk_block(entry))
        self.assertIsNone(self.step())
        self.obs["entities"].append(dict(tail, unit_number=25, belt_inventory={}))
        self.splitter["unit_number"] = 99
        self.assertIsNone(self.step())
        self.splitter["unit_number"] = 12
        action = self.step()
        self.assertEqual((action["output_priority"], action["expected_splitter_unit"]), ("none", 12))
        self.assertEqual(self.step(), action)
        self.splitter["splitter_output_priority"] = "none"
        self.assertIsNone(self.step())
        self.assertIsNone(self.lane.proof(self.obs))
        self.obs["entities"].append(dict(name="boiler", status_name="no_fuel", position=dict(x=20, y=40)))
        self.assertEqual(self.step()["output_priority"], tap["splitter"]["splitter_output_priority"])

    def test_share_only_after_complete_lane_then_require_real_coal(self):
        tail = entity("transport-belt", 6.5, 1.5, 4)
        self.lane.state.update(phase="build", trunk=dict(tail=tail["position"], lane=3), plan=dict(entities=[tail]))
        self.lane._publish(self.obs)
        self.ex.chemicals.state = {}
        self.assertIsNone(self.step())
        self.obs["entities"].append(dict(tail, unit_number=24, belt_inventory={}))
        self.assertEqual(self.step()["output_priority"], "none")
        self.splitter["splitter_output_priority"] = "none"
        self.assertIsNone(self.lane.proof(self.obs))
        self.obs["entities"][-1]["belt_inventory"] = {"coal": 1}
        self.assertEqual(self.lane.proof(self.obs)["tail_items"], 1)

    def priority_steam(self):
        live = self.power_branch()
        row = mine_trunk.ledger(self.root, "w")["trunks"]["coal"]["taps"]["steam:coal:1"]
        branch = cs._variant(dict(row, owner="steam_expansion"), "first")
        mine_trunk.record_tap(self.root, "w", branch)
        self.splitter.update(branch["splitter"])
        return live

    def test_short_feed_starts_priority_steam_without_releasing_plastic_stock(self):
        live = self.priority_steam()
        for e in self.obs["entities"][3:47]:
            e["belt_inventory"] = {"coal": 4}
        self.assertIsNone(cs.tapped_surplus(self.ex, self.obs, plastic=True))
        self.assertIsNone(cs.tapped_surplus(self.ex, self.obs))
        self.assertEqual(self.step()["output_priority"], "none")
        live["splitter_output_priority"] = "none"
        del self.obs["entities"][3:14]
        self.assertIsNone(self.step())
        del self.obs["entities"][3]
        self.assertEqual(self.step()["output_priority"], "left")

    def test_long_feed_opens_at_five_loads_only_for_first_priority_steam(self):
        self.priority_steam()
        kept = self.ex.power_coal_tap.state["kept"]
        kept.extend(entity("transport-belt", i + 0.5, 8.5, 4) for i in range(44, 108))
        del self.obs["entities"][3:16]
        self.assertIsNone(self.step())  # 248 coal
        self.obs["entities"].append(dict(kept[-1], unit_number=400, belt_inventory={"coal": 4}))
        row = mine_trunk.ledger(self.root, "w")["trunks"]["coal"]["taps"]["steam:coal:1"]
        other = dict(row, name="dedicated_materials:coal", owner="dedicated_materials", along=4)
        mine_trunk.record_tap(self.root, "w", other)
        self.assertIsNone(self.step())
        mine_trunk.record_tap(self.root, "w", dict(other, along=10))
        self.assertEqual(self.step()["output_priority"], "none")

    def test_share_with_downstream_steam_and_restore_when_reserve_falls(self):
        live = self.power_branch()
        action = self.step()
        self.assertEqual((action["output_priority"], action["expected_splitter_unit"]), ("none", 23))
        self.assertEqual(self.step(), action)
        live["splitter_output_priority"] = "none"
        del self.obs["entities"][3:16]
        self.assertIsNone(self.step())
        del self.obs["entities"][3:16]
        self.assertEqual(self.step()["output_priority"], "left")

    def test_require_live_downstream_and_fuelled_primary_and_bound_board(self):
        self.power_branch()
        self.splitter["direction"] = 0
        self.assertIsNone(self.step())
        self.splitter["direction"] = 4
        self.obs["entities"][-1]["inventory"] = {}
        self.assertIsNone(self.step())
        self.obs["entities"][-1]["inventory"] = {"coal": 1}
        self.ex.power_coal_tap.state["branch"]["entities"] = [self.plant]
        self.assertIsNone(self.step())

    def test_share_and_restore_at_different_reserves_with_restart(self):
        action = self.step()
        self.assertEqual((action["output_priority"], action["expected_splitter_unit"]), ("none", 12))
        tap = mine_trunk.ledger(self.root, "w")["trunks"]["coal"]["taps"]["bus_lane:coal"]
        self.assertEqual(mine_trunk.priority_side(tap), "balanced")
        self.assertEqual(self.step(), action)
        self.splitter["splitter_output_priority"] = "none"
        del self.obs["entities"][30:]
        self.assertIsNone(self.step())
        del self.obs["entities"][25:]
        self.assertEqual(self.step()["output_priority"], "right")
        self.assertEqual(self.lane.state["source"]["tap"]["serve"], "after")

    def test_dry_boiler_restores_priority_even_with_full_reserve(self):
        self.step()
        self.splitter["splitter_output_priority"] = "none"
        self.obs["entities"].append(dict(name="boiler", position=dict(x=52, y=60), status_name="no_fuel"))
        self.assertEqual(self.step()["output_priority"], "right")

    def test_require_bound_plant_adequate_stock_and_original_lane(self):
        self.plant["unit_number"] = 99
        self.assertIsNone(self.step())
        self.plant["unit_number"] = 13
        self.obs["entities"][-1]["belt_inventory"] = {}
        self.assertIsNone(self.step())
        self.obs["entities"][-1]["belt_inventory"] = {"coal": 8}
        self.lane.state["plan"]["owner"] = "changed"
        self.assertIsNone(self.step())
