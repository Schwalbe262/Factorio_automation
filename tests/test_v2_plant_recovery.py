import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.plant_recovery import restore


class PlantRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        frame = dict(world_id="w", catalog_fingerprint="c")
        self.spec = dict(name="pipe", position=dict(x=0.5, y=4.5))
        plan = dict(clearance_world_id="w", entities=[self.spec])
        gas = dict(**frame, phase="verified", plan=plan, bindings={"pipe:0.5:4.5": 11})
        port = dict(self.spec, unit_number=11)
        chem = dict(**frame, products={"plastic-bar": dict(sources={"gas": port}, proof={"source": port})})

        def doc(name, data):
            path = self.root / name
            path.write_text(json.dumps(data))
            return SimpleNamespace(path=path, state=json.loads(path.read_text()))

        self.ex = SimpleNamespace(
            petroleum=doc("basic-petroleum.json", frame),
            gas_distribution=doc("gas-distribution.json", gas),
            chemicals=doc("chemical-production.json", chem),
            catalog=SimpleNamespace(fingerprint="c"),
            builder=Mock(),
        )
        doc("fluid-sources.json", dict(**frame, sources={"gas": port}))
        doc("pcb-board.json", dict(**frame, blocks={"gas_distribution": plan}))
        doc("jobs.json", dict(world_id="w", last_tick=55, jobs={"j": {"world_id": "w"}}))
        self.obs = dict(world_id="w", tick=56, entities=[dict(self.spec, unit_number=42)])

    def receipt(self, reused):
        rows = [
            dict(
                key="j",
                tick=55,
                event="action_intent",
                action=dict(type="build_many", actions=[dict(self.spec, type="build")]),
            ),
            dict(
                key="j",
                tick=55,
                event="action_result",
                result=dict(results=[dict(ok=True, status="succeeded", unit_number=42, reused=reused)]),
            ),
        ]
        (self.root / "job-events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_rebuilt_sulfur_plant_needs_paid_receipt_and_recipe_before_rebinding(self):
        self.spec = dict(name="chemical-plant", position=dict(x=2.5, y=4.5), direction=0, recipe="sulfur")
        belt = dict(name="transport-belt", position=dict(x=2.5, y=8.5), direction=8)
        plan = dict(clearance_world_id="w", entities=[self.spec, belt])
        key = "chemical-plant:2.5:4.5"
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            product="sulfur",
            plan=plan,
            bindings={key: 33, "transport-belt:2.5:8.5": 34},
        )
        chem = self.ex.chemicals
        chem.state["products"]["sulfur"] = state
        chem.path.write_text(json.dumps(chem.state))
        board = self.root / "pcb-board.json"
        data = json.loads(board.read_text())
        data["blocks"]["chemical_sulfur"] = plan
        board.write_text(json.dumps(data))
        self.obs["entities"][0]["unit_number"] = 11
        self.obs["entities"].append(dict(belt, name="underground-belt", unit_number=51))
        self.ex.builder.ensure_plan.return_value = {"type": "build"}
        self.assertEqual(restore(self.ex, self.obs), {"type": "build"})
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], [self.spec])
        self.obs["entities"][-1] = dict(name="splitter", direction=0, position=dict(x=3, y=8.5), unit_number=52)
        self.assertEqual(restore(self.ex, self.obs), {"type": "build"})
        self.assertEqual(self.ex.builder.ensure_plan.call_args.args[1]["entities"], [self.spec])
        self.obs["entities"].append(dict(self.spec, recipe=None, unit_number=42))
        self.receipt(True)
        self.assertEqual(restore(self.ex, self.obs)["status"], "blocked")
        self.receipt(False)
        self.ex.builder.ensure_plan.return_value = {"type": "recipe"}
        self.assertEqual(restore(self.ex, self.obs), {"type": "recipe"})
        self.assertEqual(chem.state["products"]["sulfur"]["bindings"][key], 33)
        self.obs["entities"][-1]["recipe"] = "sulfur"
        self.assertIsNone(restore(self.ex, self.obs))
        self.assertEqual(chem.state["products"]["sulfur"]["bindings"][key], 42)

    def test_only_a_live_recorded_splitter_explains_a_released_belt(self):
        from factorio_agent.plant_recovery import _published_rows
        from factorio_agent.bus_lane import ROUTE_TAPS_FILE

        pos = dict(x=1.5, y=4.5)
        belt = dict(name="transport-belt", position=pos)
        tap = dict(splitter=dict(name="splitter", direction=12, position=dict(x=1.5, y=5)), remove=[pos])
        (self.root / ROUTE_TAPS_FILE).write_text(json.dumps(dict(world_id="w", taps=dict(t=tap))))
        live = {("splitter", 1.5, 5): dict(direction=12)}
        rows = [belt, self.spec]
        self.assertEqual(_published_rows(self.root, "w", live, rows, [self.spec]), [self.spec])
        self.assertIsNone(_published_rows(self.root, "w", live, rows, []))
        self.assertIsNone(_published_rows(self.root, "w", {}, rows, [self.spec]))
        self.assertIsNone(_published_rows(self.root, "other", live, rows, [self.spec]))

    def test_only_released_matching_blue_tap_may_finish_its_build(self):
        from factorio_agent.bus_lane import ROUTE_TAPS_FILE
        from factorio_agent.plant_recovery import _finish_blue_tap
        from unittest.mock import patch

        name = "production_row_processing-unit:advanced-circuit"
        belt = dict(name="transport-belt", position=dict(x=1.5, y=4.5))
        splitter = dict(name="splitter", direction=12, position=dict(x=1.5, y=5))
        record = dict(splitter=splitter, remove=[belt["position"]], tapped_block="chemical_science_production")
        (self.root / ROUTE_TAPS_FILE).write_text(json.dumps(dict(world_id="w", taps={name: record})))
        plan = dict(clearance_world_id="w", entities=[splitter])
        board = dict(blocks={"production_row_processing-unit": plan})
        tap = dict(record, name=name, released=True, entities=[splitter])
        state = dict(
            world_id="w", catalog_fingerprint="c", phase="build", key="processing-unit", plan=plan, route_taps=[tap]
        )
        self.ex.production_rows = SimpleNamespace(state=lambda key: state)
        args = (self.ex, self.obs, self.root, board, {}, [belt, self.spec])
        with patch("factorio_agent.mine_trunk.cutover", return_value=dict(type="build", **splitter)) as cut:
            self.assertEqual(_finish_blue_tap(*args, [self.spec])["name"], "splitter")
            self.assertIsNone(_finish_blue_tap(*args, []))
            cut.return_value = dict(type="mine")
            self.assertIsNone(_finish_blue_tap(*args, [self.spec]))
            tap["released"] = False
            self.assertIsNone(_finish_blue_tap(*args, [self.spec]))
            tap["released"] = True
            state["world_id"] = "another"
            self.assertIsNone(_finish_blue_tap(*args, [self.spec]))
            self.assertEqual(cut.call_count, 2)

    def test_blue_arm_rebind_requires_exact_direction_and_paid_receipt(self):
        self.spec = dict(name="long-handed-inserter", position=dict(x=2.5, y=4.5), direction=8)
        plan = dict(clearance_world_id="w", entities=[self.spec])
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            plan=plan,
            bindings={"long-handed-inserter:2.5:4.5": 33},
        )
        path = self.root / "chemical-science.json"
        path.write_text(json.dumps(state))
        self.ex.blue = SimpleNamespace(path=path, state=state)
        board = self.root / "pcb-board.json"
        data = json.loads(board.read_text())
        data["blocks"]["chemical_science_production"] = plan
        board.write_text(json.dumps(data))
        self.obs["entities"][0]["unit_number"] = 11
        self.ex.builder.ensure_plan.return_value = {"type": "build"}
        self.assertEqual(restore(self.ex, self.obs), {"type": "build"})
        self.obs["entities"].append(dict(self.spec, unit_number=42, direction=0))
        self.receipt(False)
        self.assertIsNone(restore(self.ex, self.obs))
        self.assertEqual(self.ex.blue.state["bindings"]["long-handed-inserter:2.5:4.5"], 33)
        self.obs["entities"][-1]["direction"] = 8
        self.assertIsNone(restore(self.ex, self.obs))
        self.assertEqual(self.ex.blue.state["bindings"]["long-handed-inserter:2.5:4.5"], 42)

    def test_only_paid_exact_build_updates_live_ports_but_not_old_proofs(self):
        self.receipt(True)
        self.assertEqual(restore(self.ex, self.obs)["reason"], "plant_replacement_paid_receipt_missing")
        self.receipt(False)
        self.assertIsNone(restore(self.ex, self.obs))
        product = self.ex.chemicals.state["products"]["plastic-bar"]
        self.assertEqual(product["sources"]["gas"]["unit_number"], 42)
        self.assertEqual(product["proof"]["source"]["unit_number"], 11)
        registry = json.loads((self.root / "fluid-sources.json").read_text())
        self.assertEqual(registry["sources"]["gas"]["unit_number"], 42)
        self.assertIsNone(restore(self.ex, self.obs))
        self.assertEqual(len(self.ex.gas_distribution.state["plant_repair_history"]), 1)

    @patch("factorio_agent.planning.preflight")
    def test_oil_well_repair_requires_mining_clearance_and_rebinds_paid_peer(self, preflight):
        self.ex.game = Mock()
        self.obs["entities"][0]["unit_number"] = 11
        self.spec = dict(
            name="pumpjack",
            position=dict(x=6.5, y=2.5),
            direction=0,
            mining_resource="crude-oil",
            mining_footprint=[[5, 1], [8, 4]],
        )
        plan = dict(clearance_world_id="w", entities=[self.spec])
        frame = dict(world_id="w", catalog_fingerprint="c")
        state = dict(**frame, phase="verified", plan=plan, bindings={"pumpjack:6.5:2.5": 45})
        path = self.root / "oil.json"
        path.write_text(json.dumps(state))
        self.ex.oil_gathering = SimpleNamespace(path=path, state=state)
        board = self.root / "pcb-board.json"
        data = json.loads(board.read_text())
        data["blocks"]["oil_gathering"] = plan
        board.write_text(json.dumps(data))
        peer = self.root / "parallel-oil.json"
        pump = dict(position=self.spec["position"], direction=0, unit=45)
        peer.write_text(json.dumps(dict(**frame, taps=[dict(owner="oil_gathering", pump=pump)])))
        preflight.return_value = dict(ok=False)
        self.assertIsNone(restore(self.ex, self.obs))
        self.ex.builder.ensure_plan.assert_not_called()
        preflight.return_value = dict(ok=True)
        self.ex.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(restore(self.ex, self.obs), dict(type="build"))
        self.obs["entities"].append(dict(self.spec, unit_number=42))
        self.receipt(True)
        self.assertEqual(restore(self.ex, self.obs)["reason"], "plant_replacement_paid_receipt_missing")
        self.receipt(False)
        self.assertIsNone(restore(self.ex, self.obs))
        self.assertEqual(json.loads(peer.read_text())["taps"][0]["pump"]["unit"], 42)
        self.assertEqual(self.ex.oil_gathering.state["bindings"]["pumpjack:6.5:2.5"], 42)

    def test_verified_oil_pole_reuses_board_but_not_the_pumpjack(self):
        pole = dict(name="small-electric-pole", position=dict(x=1.5, y=2.5))
        pump = dict(name="pumpjack", position=dict(x=6.5, y=2.5))
        plan = dict(clearance_world_id="w", entities=[pump, pole])
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            plan=plan,
            bindings={"small-electric-pole:1.5:2.5": 44, "pumpjack:6.5:2.5": 45},
        )
        self.ex.oil_gathering = SimpleNamespace(path=self.root / "oil.json", state=state)
        self.obs["entities"][0]["unit_number"] = 11
        path = self.root / "pcb-board.json"
        board = json.loads(path.read_text())
        board["blocks"]["oil_gathering"] = plan
        path.write_text(json.dumps(board))
        self.ex.builder.ensure_plan.return_value = {"type": "build"}
        self.assertEqual(restore(self.ex, self.obs), {"type": "build"})
        self.ex.builder.ensure_plan.assert_called_once_with(self.obs, dict(ok=True, entities=[pole]))

    def test_repair_separate_quiet_pipes_while_one_section_is_occupied(self):
        self.obs["entities"] = []
        gas = self.ex.gas_distribution.state
        other = dict(self.spec, position=dict(x=38.5, y=4.5))
        gas["plan"]["entities"].append(other)
        gas["bindings"]["pipe:38.5:4.5"] = 12
        board_path = self.root / "pcb-board.json"
        board = json.loads(board_path.read_text())
        board["blocks"]["gas_distribution"] = gas["plan"]
        board_path.write_text(json.dumps(board))
        self.ex.game = Mock()
        self.ex.game.query.return_value = dict(ok=True, clear=[2])
        blocked = dict(status="blocked", reason="reserved block placement is obstructed")
        self.ex.builder.ensure_plan.side_effect = [blocked, dict(type="build"), blocked]
        self.assertEqual(restore(self.ex, self.obs), dict(type="build"))
        self.ex.builder.ensure_plan.assert_called_with(self.obs, dict(ok=True, entities=[other]))
        self.ex.game.query.return_value = dict(ok=True, clear=[])
        self.assertIsNone(restore(self.ex, self.obs))
        self.assertEqual(len(gas["bindings"]), 2)

    def test_idle_pack_blocking_last_pipe_requests_a_paid_guard(self):
        self.obs["entities"] = []
        self.ex.game = Mock()
        self.ex.perimeter = Mock()
        self.ex.builder.ensure_plan.return_value = dict(
            status="blocked", reason="reserved block placement is obstructed"
        )
        self.ex.game.query.return_value = dict(ok=True, clear=[], occupied=1)
        self.ex.perimeter.ensure_coverage.return_value = dict(type="take_full_magazines")
        self.assertEqual(restore(self.ex, self.obs)["type"], "take_full_magazines")
        self.ex.perimeter.ensure_coverage.assert_called_once_with(self.obs, "pipe-repair-0.5-4.5", [[[-3, 1], [4, 8]]])
        self.ex.game.query.return_value = dict(ok=True, clear=[])
        self.assertIsNone(restore(self.ex, self.obs))
        self.ex.perimeter.ensure_coverage.assert_called_once()

    def test_missing_pipe_returns_paid_builder_action_only_on_original_board(self):
        self.obs["entities"] = []
        self.ex.builder.ensure_plan.return_value = {"type": "build"}
        self.assertEqual(restore(self.ex, self.obs), {"type": "build"})
        self.ex.builder.ensure_plan.assert_called_once_with(self.obs, dict(ok=True, entities=[self.spec]))
        path = self.root / "pcb-board.json"
        board = json.loads(path.read_text())
        board["blocks"].clear()
        path.write_text(json.dumps(board))
        self.assertEqual(restore(self.ex, self.obs)["reason"], "plant_recovery_plan_changed")
