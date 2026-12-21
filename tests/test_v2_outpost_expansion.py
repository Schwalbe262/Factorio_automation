from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.core.deterministic_builder import FactoryBuilder, _plan
from factorio_agent.board import entity
from factorio_agent.outposts import MiningOutposts, mining_bank
from factorio_agent.paired_mining import mining_pair


class OutpostExpansionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.c = MiningOutposts.__new__(MiningOutposts)
        self.c.path = self.root / "mining-outposts.json"
        self.c.game = SimpleNamespace(query=Mock(return_value={"ok": True, "indices": [1, 2]}))
        geometry = FactoryBuilder.__new__(FactoryBuilder)
        self.c.builder = SimpleNamespace(
            _occupied_by_plan=geometry._occupied_by_plan,
            ensure_plan=Mock(return_value={"type": "build", "name": "electric-mining-drill"}),
        )
        self.c.perimeter = SimpleNamespace(
            ensure_coverage=Mock(return_value={"type": "craft", "recipe": "firearm-magazine"}),
            coverage_proof=Mock(return_value={"geometry": {"complete": True}}),
        )
        self.old = {"plan": mining_bank(0.5, 0.5, 1, "iron-ore"), "ready": True, "nominal_rate_per_minute": 30}
        self.new = {
            "ok": True,
            "plan": mining_pair(10.5, 10.5, 1, "iron-ore"),
            "ready": False,
            "nominal_rate_per_minute": 60,
            "reserved_area": [[9, 9], [13, 16]],
            "reserved_pair_slots": 1,
        }
        self.c.state = {"world_id": "w", "banks": [self.old, self.new]}
        self.c.publish_reservations = Mock(return_value=None)
        self.c.bank_proof = Mock(return_value={"nominal_rate_per_minute": 30})
        self.obs = {
            "world_id": "w",
            "tick": 1,
            "technologies": {"electric-mining-drill": True},
            "entities": [dict(e, unit_number=i + 1) for i, e in enumerate(self.old["plan"]["entities"])],
        }
        self.request = {"resource": "iron-ore", "rate_per_minute": 60}

    def _lost_pole(self):
        self.c.builder.catalog = SimpleNamespace(fingerprint="cat")
        self.old.update(world_id="w", catalog_fingerprint="cat")
        self.old["pending_extension"] = deepcopy(self.old)
        self.obs["entities"] = [e for e in self.obs["entities"] if e["name"] != "small-electric-pole"]
        return next(e for e in self.old["plan"]["entities"] if e["name"] == "small-electric-pole")

    def _lost_collector(self):
        from factorio_agent.outposts import _published_bank

        pole = self._lost_pole()
        self.old.pop("pending_extension")
        self.old.update(reserved_area=[[-2, -2], [4, 4]])
        board = dict(world_id="w", catalog_fingerprint="cat", blocks={"iron-ore_mining_1": _published_bank(self.old)})
        (self.root / "pcb-board.json").write_text(json.dumps(board))
        belts = [e for e in self.old["plan"]["entities"] if e["name"] == "transport-belt"]
        self.obs["entities"] = [e for e in self.obs["entities"] if e["name"] != "transport-belt"]
        self.c.perimeter.ensure_coverage.return_value = None
        return pole, belts

    @patch("factorio_agent.outposts.preflight", return_value={"ok": True})
    def test_coal_collector_upkeep_before_launch_without_mining_slot(self, check):
        from factorio_agent.mine_restore import restore
        from factorio_agent.outposts import _published_bank

        self.c.builder.catalog = SimpleNamespace(fingerprint="cat")
        self.old.update(
            plan=mining_bank(0.5, 0.5, 1, "coal"),
            world_id="w",
            catalog_fingerprint="cat",
            reserved_area=[[-2, -2], [4, 4]],
            defense_scope_id="scope",
        )
        board = dict(world_id="w", catalog_fingerprint="cat", blocks={"coal_mining": _published_bank(self.old)})
        (self.root / "pcb-board.json").write_text(json.dumps(board))
        self.c._construction_coverage = Mock(return_value=None)
        self.c.builder.ensure_plan.return_value = dict(type="build", name="transport-belt")
        ex = SimpleNamespace(outposts=self.c)
        self.assertIsNone(restore(ex, self.obs))
        self.obs["entities"] = [e for e in self.obs["entities"] if e["name"] != "transport-belt"]
        self.obs["tick"] += 600
        self.old["pending_extension"] = deepcopy(self.old)
        self.assertIsNone(restore(ex, self.obs))
        self.old.pop("pending_extension")
        self.obs["tick"] += 600
        self.assertEqual(restore(ex, self.obs)["name"], "transport-belt")
        self.assertIsNone(restore(ex, self.obs))
        check.assert_called_once()
        self.c.publish_reservations.assert_not_called()

    @patch("factorio_agent.outposts.preflight", return_value={"ok": True})
    def test_mixed_loss_restores_power_then_recovers_spilled_collector(self, check):
        pole, belts = self._lost_collector()
        self.c.builder.ensure_plan.return_value = dict(pole, type="build")
        self.assertEqual(self.c.step(self.obs, self.request)["name"], pole["name"])
        self.assertEqual(self.c.builder.ensure_plan.call_args.args[1]["entities"], [pole])
        self.obs["entities"].append(dict(pole, unit_number=124))
        check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground")
        self.c.builder._recover_ground_items = Mock(return_value=dict(type="take", item="iron-ore"))
        self.assertEqual(self.c.step(self.obs, self.request)["type"], "take")
        self.c.builder._recover_ground_items.assert_called_once_with(self.obs, belts[-1])
        check.return_value = dict(ok=True)
        self.c.builder.ensure_plan.return_value = dict(belts[-1], type="build")
        self.assertEqual(self.c.step(self.obs, self.request)["direction"], belts[-1]["direction"])
        self.assertEqual(self.c.builder.ensure_plan.call_args.args[1]["entities"], [belts[-1]])
        self.c.bank_proof.assert_not_called()

    @patch("factorio_agent.outposts.preflight")
    def test_collector_repair_respects_defense_ownership_and_live_obstructions(self, check):
        pole, belts = self._lost_collector()
        self.obs["entities"].append(dict(pole, unit_number=125))
        self.c.perimeter.ensure_coverage.return_value = dict(type="craft", recipe="gun-turret")
        self.assertEqual(self.c.step(self.obs, self.request)["recipe"], "gun-turret")
        check.assert_not_called()
        self.c.perimeter.ensure_coverage.return_value = None
        check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="pipe")
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "blocked")
        belts[-1]["direction"] = 8
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "blocked")
        check.assert_called_once()
        self.c.builder.ensure_plan.assert_not_called()

    @patch("factorio_agent.mine_restore.preflight", return_value={"ok": True})
    def test_collector_ghost_requires_exact_native_witness(self, check):
        pole, belts = self._lost_collector()
        self.obs["entities"].extend(
            [
                dict(pole, unit_number=125),
                dict(belts[-1], name="entity-ghost", unit_number=276),
            ]
        )
        self.obs["inventory"] = {"transport-belt": 1}
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "blocked")
        check.assert_not_called()
        self.c.game.query.return_value = dict(ok=True, matched=True)
        action = self.c.step(self.obs, self.request)
        self.assertEqual((action["mine_ghost"], action["mine_cargo"]), (276, "iron-ore"))
        self.assertEqual(action["position"], belts[-1]["position"])
        self.assertEqual(check.call_args.kwargs["ignored_units"], [276])

    @patch("factorio_agent.outposts.preflight", return_value={"ok": True})
    def test_lost_pole_restored_before_expansion_without_rebuilding_other_assets(self, check):
        pole = self._lost_pole()
        self.assertEqual(self.c.step(self.obs, self.request)["recipe"], "firearm-magazine")
        self.c.builder.ensure_plan.assert_not_called()
        self.c.perimeter.ensure_coverage.return_value = None
        self.c.builder.ensure_plan.return_value = {"type": "craft", "recipe": pole["name"]}
        self.assertEqual(self.c.step(self.obs, self.request)["recipe"], pole["name"])
        check.assert_called_with(self.c.game, self.c.builder, self.obs, [pole])
        self.assertEqual(self.c.builder.ensure_plan.call_args.args[1]["entities"], [pole])
        self.c.builder.ensure_plan.return_value = {"status": "succeeded"}
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "waiting")
        self.c.bank_proof.assert_not_called()

    @patch("factorio_agent.outposts.preflight", return_value={"ok": True})
    def test_lost_pole_ghost_requires_native_match_before_repair(self, check):
        pole = self._lost_pole()
        self.obs["entities"].append(dict(pole, name="entity-ghost", unit_number=75))
        self.c.perimeter.ensure_coverage.return_value = None
        self.c.game.query.return_value = dict(matched=False)
        self.assertEqual(self.c._restore_power(self.obs, self.old, [pole])["status"], "blocked")
        check.assert_not_called()
        self.c.game.query.return_value = dict(matched=True)
        self.c.builder.ensure_plan.return_value = dict(pole, type="build")
        self.assertEqual(self.c._restore_power(self.obs, self.old, [pole])["grid_ghost"], 75)
        self.assertEqual(check.call_args.kwargs["ignored_units"], [75])

    @patch("factorio_agent.outposts.preflight", return_value={"ok": False})
    def test_pole_repair_respects_retained_identity_current_design_and_site(self, check):
        pole = self._lost_pole()
        extension = self.old["pending_extension"]
        extension["retained_units"] = [dict(pole, unit_number=99)]
        self.assertEqual(self.c.step(self.obs, self.request)["reason"], "mining_retained_native_identity_changed")
        extension.pop("retained_units")
        extension["plan"]["entities"].remove(pole)
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "blocked")
        check.assert_not_called()
        extension["plan"]["entities"].append(pole)
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "blocked")
        check.assert_called_once()
        self.obs["entities"].pop()
        self.assertEqual(self.c.step(self.obs, self.request)["status"], "blocked")
        check.assert_called_once()
        self.c.builder.ensure_plan.assert_not_called()

    def test_pending_new_bank_waits_for_paid_coverage_and_reuses_durable_scope(self):
        old = deepcopy(self.old)
        action = self.c.step(self.obs, self.request)
        self.assertEqual(action["recipe"], "firearm-magazine")
        self.c.builder.ensure_plan.assert_not_called()
        scope = self.new["defense_scope_id"]
        self.c.perimeter.ensure_coverage.assert_called_with(self.obs, scope, [self.new["reserved_area"]])
        self.assertEqual(self.old, old)
        self.c.perimeter.ensure_coverage.return_value = None
        self.assertEqual(self.c.step(self.obs, self.request)["type"], "build")
        self.assertEqual(self.new["defense_scope_id"], scope)
        self.assertEqual(len(self.c.state["banks"]), 2)

    def test_all_new_solid_banks_use_the_policy_and_preserve_every_reservation(self):
        self.c.state["banks"] = [dict(self.old, reserved_area=[[1, 1], [4, 4]])]
        board = {
            "world_id": "w",
            "blocks": {"factory": {"reserved_area": [[20, 20], [30, 30]]}},
            "shared_main_bus": {"reservations": [{"area": [[-12, -120], [8, -10]]}]},
        }
        (self.root / "pcb-board.json").write_text(json.dumps(board))
        before = deepcopy(self.c.state)
        for resource in ("iron-ore", "copper-ore", "coal", "stone"):
            with patch("factorio_agent.paired_mining.prepare_new_bank", return_value={"ok": True}) as prepare:
                self.assertTrue(self.c.prepare(self.obs, resource, 2, extra_reservations=[[[40, 40], [44, 44]]])["ok"])
                self.assertEqual(prepare.call_args.args[3:5], (resource, 2))
                self.assertEqual(
                    prepare.call_args.args[5],
                    [
                        board["blocks"]["factory"]["reserved_area"],
                        board["shared_main_bus"]["reservations"][0]["area"],
                        [[1, 1], [4, 4]],
                        [[40, 40], [44, 44]],
                    ],
                )
        self.assertEqual(self.c.state, before)
        self.assertFalse(self.c.path.exists())
        board["world_id"] = "foreign"
        (self.root / "pcb-board.json").write_text(json.dumps(board))
        with patch("factorio_agent.paired_mining.prepare_new_bank") as prepare:
            self.assertEqual(self.c.prepare(self.obs, "coal", 2)["reason"], "mining_planning_board_world_changed")
            prepare.assert_not_called()

    def test_pending_extension_also_gates_before_first_new_producer(self):
        self.c.state["banks"] = [self.old]
        extension = deepcopy(self.new)
        self.old["pending_extension"] = extension
        self.assertEqual(self.c.step(self.obs, self.request)["type"], "craft")
        self.c.builder.ensure_plan.assert_not_called()
        self.assertIn("defense_scope_id", extension)

    def test_extension_can_craft_one_affordable_drill_without_changing_other_jobs(self):
        self.c.state["banks"] = [self.old]
        self.old.update(consumer_connection=True, pending_extension=deepcopy(self.new))
        self.c.perimeter.ensure_coverage.return_value = None
        self.assertEqual(self.c.step(self.obs, self.request)["type"], "build")
        self.assertTrue(self.c.builder.ensure_plan.call_args.args[0]["connecting_remote_iron"])
        self.assertNotIn("connecting_remote_iron", self.obs)

    def test_changed_retained_unit_blocks_before_even_new_defense_construction(self):
        self.c.state["banks"] = [self.old]
        extension = deepcopy(self.new)
        extension["retained_units"] = [
            {k: self.obs["entities"][0][k] for k in ("name", "position", "unit_number", "direction")}
        ]
        self.old["pending_extension"] = extension
        self.obs["entities"][0]["unit_number"] += 1000
        result = self.c.step(self.obs, self.request)
        self.assertEqual(result["reason"], "mining_retained_native_identity_changed")
        self.c.builder.ensure_plan.assert_not_called()
        self.c.perimeter.ensure_coverage.assert_not_called()

    def test_published_outer_bank_does_not_turn_clear_exit_into_an_ore_reservation(self):
        self.new["mining_reserved_area"] = [[9, 9], [13, 16]]
        self.new["reserved_area"] = [[9, 9], [23, 16]]
        self.new["layout_contract"] = {"fixed_output": "exact"}
        (self.root / "pcb-board.json").write_text(json.dumps({"world_id": "w", "blocks": {}}))
        self.assertIsNone(MiningOutposts.publish_reservations(self.c, self.obs))
        block = json.loads((self.root / "pcb-board.json").read_text())["blocks"]["iron-ore_mining"]
        self.assertEqual(block["reserved_area"], self.new["reserved_area"])
        self.assertEqual(block["mining_reserved_area"], [[9, 9], [13, 16]])
        self.assertEqual(block["layout_contract"], self.new["layout_contract"])

    def test_declared_coverage_geometry_change_blocks_without_retargeting(self):
        self.c.step(self.obs, self.request)
        scope = self.new["defense_scope_id"]
        self.new["reserved_area"][1][0] += 1
        self.assertEqual(self.c.step(self.obs, self.request)["reason"], "mining_defense_scope_geometry_changed")
        self.assertEqual(self.new["defense_scope_id"], scope)
        self.c.builder.ensure_plan.assert_not_called()

    def test_only_explicitly_scoped_new_bank_requires_current_coverage_in_proof(self):
        c = MiningOutposts.__new__(MiningOutposts)
        c.perimeter = self.c.perimeter
        bank = {"plan": self.old["plan"], "nominal_rate_per_minute": 30, "defense_scope_id": "mining-test"}
        obs = {
            **self.obs,
            "entities": [
                dict(e, unit_number=i + 1, energy=100, electric_network_connected=True, belt_inventory={"iron-ore": 3})
                for i, e in enumerate(bank["plan"]["entities"])
            ],
        }
        with patch("factorio_agent.outposts.underground_proof", return_value=True):
            self.assertIsNotNone(c.bank_proof(obs, bank)["defense_coverage"])
            c.perimeter.coverage_proof.return_value = None
            self.assertIsNone(c.bank_proof(obs, bank))
            bank.pop("defense_scope_id")
            self.assertIsNotNone(c.bank_proof(obs, bank))

    def connection_fixture(self):
        primary = {"plan": mining_bank(0.5, 0.5, 1, "iron-ore")}
        source = primary["plan"]["ports"][0]
        belts = [entity("transport-belt", source["position"]["x"] + i, source["position"]["y"], 4) for i in range(10)]
        self.obs["entities"] = [dict(e, unit_number=200 + i) for i, e in enumerate(belts)]
        plan = _plan(belts, [source])
        (self.root / "smelting-district.json").write_text(json.dumps({"world_id": "w", "plan": plan}))
        self.c.prepare = Mock(
            side_effect=[deepcopy(self.new), dict(deepcopy(self.new), reserved_area=[[19, 9], [23, 16]])]
        )
        return primary

    def test_early_steam_tap_keeps_upstream_inlets_ahead_of_nearer_downstream_merge(self):
        from factorio_agent.transport import xy

        primary = self.connection_fixture()
        x, y = xy(self.obs["entities"].pop(2))
        splitter = entity("splitter", x, y + 0.5, 4)
        self.obs["entities"].append(dict(splitter, unit_number=501))
        self.c.game.query.return_value = {"ok": True, "indices": [1, 2, 3, 4]}
        with patch("factorio_agent.mine_trunk.tap_passthrough", return_value={(x, y): splitter}):
            found = self.c._trunk_targets(self.obs, primary)
        targets = found["targets"]
        self.assertEqual([q["bypassed_taps"] for q in targets], [0, 0, 1, 1])
        self.assertEqual(targets[0]["target"]["unit_number"], 201)
        self.new["plan"]["ports"][0]["position"] = targets[-1]["destination"]["position"]
        with patch("factorio_agent.outposts.belt_connection", return_value={"ok": False, "reason": "sealed"}) as route:
            self.c._route_to_trunk(self.obs, self.new, targets, None)
        units = [
            next(q["target"]["unit_number"] for q in targets if q["destination"] == call.args[4])
            for call in route.call_args_list
        ]
        self.assertEqual(units[:2], [201, 201])
        self.assertIn(203, units[2:])

    def test_new_bank_probes_inside_the_far_end_when_extremes_and_middle_are_sealed(self):
        targets = [
            {"destination": entity("transport-belt", 100.5 + i, 0.5, 4), "target": {"unit_number": i}}
            for i in range(19)
        ]

        def route(game, builder, obs, source, destination, reserved):
            if destination != targets[16]["destination"]:
                return {"ok": False, "reason": "no_clean_trunk_corridor"}
            return {"ok": True, "entities": [], "underground_pairs": [], "route_metrics": {"length": 1}}

        with (
            patch("factorio_agent.outposts.belt_connection", side_effect=route),
            patch("factorio_agent.outposts.preflight", return_value={"ok": True, "clear_obstacles": []}),
        ):
            bank, tried = self.c._route_to_trunk(self.obs, self.new, targets, None)
        self.assertEqual(bank["consumer_connection"]["target"], targets[16]["target"])
        self.assertLessEqual(tried["routes"], 6)

    def test_bounded_alternate_site_reservations_are_local_and_prepare_is_readonly(self):
        primary = self.connection_fixture()
        before = deepcopy(self.c.state)
        route = {"ok": True, "entities": [], "underground_pairs": [], "route_metrics": {"length": 1, "turns": 0}}
        with (
            patch(
                "factorio_agent.outposts.belt_connection",
                side_effect=[{"ok": False, "reason": "no_safe_bounded_mining_exit"}, route],
            ),
            patch("factorio_agent.outposts.preflight", return_value={"ok": True, "clear_obstacles": []}),
        ):
            result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["planning_attempts"], {"sites": 2, "routes": 2})
        self.assertEqual(self.c.prepare.call_args.kwargs["extra_reservations"], [self.new["reserved_area"]])
        self.assertEqual(self.c.state, before)
        self.assertFalse(self.c.path.exists())

    def test_no_fit_is_bounded_to_six_sites_and_eighteen_routes(self):
        primary = self.connection_fixture()
        self.c.prepare.side_effect = lambda *a, **kw: deepcopy(self.new)
        with patch(
            "factorio_agent.outposts.belt_connection", return_value={"ok": False, "reason": "no_clean_trunk_corridor"}
        ) as route:
            result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertFalse(result["ok"])
        self.assertEqual(self.c.prepare.call_count, 6)
        self.assertLessEqual(route.call_count, 18)
        self.assertFalse(self.c.path.exists())

    def test_proven_trunk_tries_one_surveyed_remote_patch_after_six_failed_sites(self):
        primary = dict(self.connection_fixture(), ready=True)
        self.c.prepare.side_effect = lambda *a, **kw: deepcopy(self.new)
        self.c.prepare_on_patch = Mock(return_value=deepcopy(self.new))
        tried = {"routes": 3, "failures": ["no route"]}
        self.c._route_to_trunk = Mock(side_effect=[(None, tried)] * 6 + [({"ok": True}, dict(tried, routes=1))])
        patches = [{"distance": d} for d in (160, 400, 290, 235)]
        with patch("factorio_agent.outposts.other_patches", return_value=patches):
            result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["planning_attempts"], {"sites": 7, "routes": 19})
        self.c.prepare_on_patch.assert_called_once_with(self.obs, "iron-ore", 1, patches[-1])
        self.assertFalse(self.c.path.exists())

    @patch("factorio_agent.outposts.other_patches", return_value=[{"distance": 429}])
    def test_depleted_coal_shares_one_remote_search_across_trunks(self, patches):
        banks = [dict(plan=mining_bank(x, 0.5, 1, "coal"), ready=True, nominal_rate_per_minute=30) for x in (0.5, 20.5)]
        spent = [
            dict(e, status_name="no_minable_resources")
            for b in banks
            for e in b["plan"]["entities"]
            if e["name"] == "electric-mining-drill"
        ]
        self.obs["entities"] = [*spent, entity("transport-belt", 41.5, 10.5, 8)]

        def inlet(x, facing):
            return dict(destination=dict(position=dict(x=x, y=10.5), facing=facing))

        blocked, clear = inlet(42.5, 4), inlet(44.5, 12)
        self.c.dead_end_banks = Mock(return_value=[])
        self.c.prepare_extension = Mock(return_value=dict(ok=False, reason="paired_mining_reserved_columns_exhausted"))
        self.c._trunk_targets = Mock(
            side_effect=[dict(ok=True, targets=[blocked], head=None), dict(ok=True, targets=[clear, clear], head=None)]
        )
        remote = dict(ok=True, plan=mining_pair(250.5, 10.5, 1, "coal"))
        self.c.prepare_on_patch = Mock(return_value=remote)
        self.c._route_to_trunk = Mock(return_value=(dict(ok=True), dict(routes=1)))
        result = self.c.plan_growth(self.obs, "coal", 300, 30, banks)
        self.assertEqual(result["connected"]["planning_attempts"], dict(sites=1, routes=1))
        self.c.prepare_on_patch.assert_called_once()
        self.assertEqual(self.c._route_to_trunk.call_args.args[2], [clear])
        self.assertFalse(self.c.path.exists())
        self.obs["entities"] = []
        self.assertIsNone(self.c._depleted_connection(self.obs, banks, 4, "coal"))
        patches.assert_called_once()

    @patch("factorio_agent.outposts.other_patches", return_value=[{"distance": 289}])
    def test_depleted_iron_prefers_remote_bank_before_using_last_inlet(self, patches):
        resource = "iron-ore"
        bank = dict(plan=mining_bank(0.5, 0.5, 1, resource), ready=True, nominal_rate_per_minute=30)
        self.obs["entities"] = [
            dict(e, status_name="no_minable_resources")
            for e in bank["plan"]["entities"]
            if e["name"] == "electric-mining-drill"
        ]
        self.c.dead_end_banks = Mock(return_value=[])
        self.c.prepare_extension = Mock(return_value=dict(ok=False, reason="paired_mining_reserved_columns_exhausted"))
        inlet = dict(destination=dict(position=dict(x=45.5, y=10.5), facing=4))
        self.c._trunk_targets = Mock(return_value=dict(ok=True, targets=[inlet], head=None))
        self.c.prepare_on_patch = Mock(return_value=dict(ok=True, plan=mining_pair(250.5, 10.5, 1, resource)))
        self.c._route_to_trunk = Mock(return_value=(dict(ok=True), dict(routes=1)))
        self.c.prepare_connected_bank = Mock()
        result = self.c.plan_growth(self.obs, resource, 390, 150, [bank])
        self.assertTrue(result["connected"]["ok"])
        self.c.prepare_connected_bank.assert_not_called()
        self.c.prepare_on_patch.assert_called_once_with(self.obs, resource, 8, patches.return_value[0])

    def test_remote_patch_when_local_sites_run_out_early(self):
        from factorio_agent.outposts import NO_COMPLIANT_BANK

        primary = dict(self.connection_fixture(), ready=True)
        self.c.prepare.side_effect = [deepcopy(self.new), {"ok": False, "reason": NO_COMPLIANT_BANK}]
        self.c.prepare_on_patch = Mock(return_value=deepcopy(self.new))
        tried = {"routes": 1, "failures": []}
        self.c._route_to_trunk = Mock(side_effect=[(None, tried), ({"ok": True}, tried)])
        with patch("factorio_agent.outposts.other_patches", return_value=[{"distance": 250}]):
            self.assertTrue(self.c.prepare_connected_bank(self.obs, primary, 1)["ok"])

    def test_remote_patch_never_bypasses_a_planning_failure(self):
        primary = dict(self.connection_fixture(), ready=True)
        self.c.prepare.side_effect = [{"ok": False, "reason": "mining_planning_board_world_changed"}]
        with patch("factorio_agent.outposts.other_patches") as survey:
            self.assertFalse(self.c.prepare_connected_bank(self.obs, primary, 1)["ok"])
        survey.assert_not_called()

    def test_final_whole_plan_preflight_failure_never_publishes_connection(self):
        primary = self.connection_fixture()
        self.c.prepare.side_effect = lambda *a, **kw: deepcopy(self.new)
        route = {"ok": True, "entities": [], "underground_pairs": [], "route_metrics": {}}
        with (
            patch("factorio_agent.outposts.belt_connection", return_value=route),
            patch(
                "factorio_agent.outposts.preflight",
                return_value={"ok": False, "reason": "whole_block_prospective_overlap"},
            ),
        ):
            result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertFalse(result["ok"])
        self.assertIn("whole_block_prospective_overlap", result["candidates"])
        self.assertNotIn("consumer_connection", self.new)

    def traced_fixture(self):
        primary = self.connection_fixture()
        source = primary["plan"]["ports"][0]
        y = source["position"]["y"]
        x = source["position"]["x"]
        specs = [entity("transport-belt", x + i, y, 4) for i in range(41) if i not in (11, 12, 13)]
        for spec in specs:
            if spec["position"]["x"] in (x + 10, x + 14):
                spec.update(
                    name="underground-belt",
                    belt_to_ground_type="input" if spec["position"]["x"] == x + 10 else "output",
                )
        pair = {"input": [x + 10, y], "output": [x + 14, y], "direction": 4, "span": 4}
        plan = _plan(specs, [source], underground_pairs=[pair])
        destination = {"item": "iron-ore", "direction": "input", "facing": 4, "position": {"x": x + 40, "y": y}}
        (self.root / "smelting-district.json").write_text(
            json.dumps({"world_id": "w", "plan": plan, "banks": [{"resource": "iron-ore", "ports": [destination]}]})
        )
        self.obs["entities"] = [dict(e, unit_number=300 + i) for i, e in enumerate(specs)]
        mouths = [e for e in self.obs["entities"] if e["name"] == "underground-belt"]
        for mouth, other in zip(mouths, reversed(mouths)):
            mouth.update(underground_pair_verified=True, underground_neighbour={"unit_number": other["unit_number"]})

        def legal(script):
            raw = script.split("helpers.json_to_table(", 1)[1].split(");", 1)[0]
            payload = json.loads(json.loads(raw))
            return {"ok": True, "indices": list(range(1, len(payload["targets"]) + 1))}

        self.c.game.query.side_effect = legal
        return primary

    def test_saved_corridor_traces_underground_and_reaches_joins_beyond_first_thirty_tiles(self):
        primary = self.traced_fixture()
        self.c.prepare.side_effect = lambda *a, **kw: deepcopy(self.new)

        def route(game, builder, obs, source, destination, reserved):
            if destination["position"]["x"] < 35:
                return {"ok": False, "reason": "no_clean_trunk_corridor"}
            return {"ok": True, "entities": [], "underground_pairs": [], "route_metrics": {"length": 1}}

        with (
            patch("factorio_agent.outposts.belt_connection", side_effect=route),
            patch("factorio_agent.outposts.preflight", return_value={"ok": True, "clear_obstacles": []}),
        ):
            result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertTrue(result["ok"], result)
        self.assertGreater(result["consumer_connection"]["target"]["position"]["x"], 35)
        self.assertEqual(result["planning_attempts"]["sites"], 1)

    def test_changed_existing_underground_partner_blocks_before_choosing_new_bank(self):
        primary = self.traced_fixture()
        next(e for e in self.obs["entities"] if e["name"] == "underground-belt")["underground_neighbour"][
            "unit_number"
        ] = 999
        result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertEqual(result["reason"], "owned_ore_trunk_underground_pair_changed")
        self.c.prepare.assert_not_called()

    def test_changed_existing_trunk_direction_blocks_before_choosing_new_bank(self):
        primary = self.traced_fixture()
        self.obs["entities"][3]["direction"] = 0
        result = self.c.prepare_connected_bank(self.obs, primary, 1)
        self.assertEqual(result["reason"], "owned_ore_trunk_changed_before_expansion")
        self.c.prepare.assert_not_called()


if __name__ == "__main__":
    unittest.main()
