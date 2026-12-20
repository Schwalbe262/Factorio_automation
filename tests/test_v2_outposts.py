import unittest
from unittest.mock import Mock, patch

from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.outposts import MiningOutposts, mining_bank, validate_parameters


class AlignedMiningBankTests(unittest.TestCase):
    @patch("factorio_agent.outpost_crossing._published")
    @patch("factorio_agent.outpost_crossing.preflight", return_value={"ok": True})
    def test_pending_mine_tunnels_only_under_registered_radar_with_empty_approaches(self, check, published):
        from factorio_agent.outpost_crossing import detour
        from factorio_agent.board import entity

        mine = Mock()
        mine.game.query.return_value = dict(span=5)
        specs = [entity("transport-belt", x + 0.5, 0.5, 4) for x in range(7)]
        bank = dict(consumer_connection=True, plan=dict(entities=specs, ports=[], underground_pairs=[]))
        radar = dict(entity("radar", 3.5, 0.5), _width=3, _height=3)
        obs = dict(entities=[dict(specs[i], unit_number=i + 1) for i in (0, 1, 5, 6)] + [dict(radar, unit_number=9)])
        published.return_value = []
        self.assertIsNone(detour(mine, obs, bank, specs[2]))
        published.return_value = [dict(entities=[radar])]
        result, old = detour(mine, obs, bank, specs[2])
        self.assertEqual([q["unit_number"] for q in old], [2, 6])
        self.assertEqual(result["underground_pairs"], [dict(input=[1.5, 0.5], output=[5.5, 0.5], direction=4, span=4)])
        self.assertEqual(len(bank["plan"]["entities"]), 7)
        obs["entities"][1]["belt_inventory"] = {"iron-ore": 1}
        self.assertIsNone(detour(mine, obs, bank, specs[2]))
        check.assert_called_once()

    @patch("factorio_agent.outpost_crossing.preflight", return_value={"ok": True})
    def test_pending_corner_moves_only_after_publication_and_never_mines_foreign_belts(self, check):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from factorio_agent.outpost_crossing import detour, replace_corner
        from factorio_agent.board import entity
        from factorio_agent.core.deterministic_state import _atomic_json

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        mine = MiningOutposts.__new__(MiningOutposts)
        mine.path = root / "mining-outposts.json"
        mine.game = Mock()
        mine.game.query.return_value = {"span": 5}
        mine.builder = Mock()

        def belt(x, y, d):
            return entity("transport-belt", x + 0.5, y + 0.5, d)

        mouth = dict(entity("underground-belt", 0.5, 0.5, 8), belt_to_ground_type="input")
        outlet = dict(entity("underground-belt", 0.5, 2.5, 8), belt_to_ground_type="output")
        specs = [belt(2, -1, 12), belt(1, -1, 12), belt(0, -1, 8), mouth, outlet, belt(0, 3, 12)]
        pair = dict(input=[0.5, 0.5], output=[0.5, 2.5], direction=8, span=2)
        plan = dict(entities=specs, ports=[], underground_pairs=[pair], resource="iron-ore", paired=True)
        bank = dict(
            world_id="w", plan=plan, consumer_connection=dict(item="iron-ore"), reserved_area=[[40, 40], [44, 44]]
        )
        mine.state = dict(world_id="w", banks=[bank])
        crossing = [belt(0, 0, 4), belt(0, 1, 12)]
        board = dict(world_id="w", blocks=dict(coal_mining=dict(entities=crossing)))
        _atomic_json(root / "pcb-board.json", board)
        obs = dict(
            world_id="w",
            entities=[dict(q, unit_number=i + 1, belt_inventory={}) for i, q in enumerate(specs[:3] + crossing)],
        )
        self.assertIsNone(mine.publish_reservations(obs))
        self.assertIsNone(detour(mine, obs, dict(bank, ready=True), mouth))
        obs["entities"][1]["belt_inventory"] = {"iron-ore": 1}
        self.assertIsNone(detour(mine, obs, bank, mouth))
        obs["entities"][1]["belt_inventory"] = {}
        revised, old = detour(mine, obs, bank, mouth)
        self.assertEqual(check.call_args.kwargs["ignored_units"], [2, 3])
        self.assertEqual(revised["underground_pairs"][0]["span"], 3)
        self.assertEqual(revised["required_items"]["transport-belt"], 5)
        self.assertEqual(plan["underground_pairs"][0]["span"], 2)
        bank.update(plan=revised, crossing_repair=dict(old=old))
        self.assertEqual(replace_corner(mine, obs, bank)["status"], "blocked")
        self.assertIsNone(mine.publish_reservations(obs))
        obs["entities"][1]["unit_number"] = 91
        self.assertEqual(replace_corner(mine, obs, bank)["status"], "blocked")
        obs["entities"][1]["unit_number"] = 2
        for unit in (2, 3):
            action = replace_corner(mine, obs, bank)
            self.assertEqual(
                (action["type"], action["expected_entity_unit"], action["expected_entity_world_id"]),
                ("mine", unit, "w"),
            )
            obs["entities"].pop(1)
        self.assertIsNone(replace_corner(mine, obs, bank))
        self.assertTrue(bank["crossing_repair"]["cleared"])
        self.assertEqual([q["unit_number"] for q in obs["entities"]], [1, 4, 5])

    @patch("factorio_agent.outposts._atomic_json")
    def test_construction_defense_shares_remote_iron_only_while_building(self, save):
        mine = MiningOutposts.__new__(MiningOutposts)
        mine.path = mine.state = mine.perimeter = Mock()
        bank = dict(
            plan=dict(resource="iron-ore", ports=[], other_patch=True),
            reserved_area=[[0, 0], [8, 8]],
            consumer_connection={"item": "iron-ore"},
        )
        obs = {"world_id": "w"}
        mine._construction_coverage(obs, bank)
        self.assertTrue(mine.perimeter.ensure_coverage.call_args.args[0]["connecting_remote_iron"])
        self.assertNotIn("connecting_remote_iron", obs)
        bank["ready"] = True
        mine._construction_coverage(obs, bank)
        self.assertNotIn("connecting_remote_iron", mine.perimeter.ensure_coverage.call_args.args[0])

    def test_diagonal_trunk_survey_splits_only_after_survey_budget_failure(self):
        from factorio_agent.outposts import _elbows

        start = dict(position=dict(x=250.5, y=-350.5), item="iron-ore")
        end = dict(position=dict(x=0.5, y=60.5))
        via = _elbows(start, end)
        self.assertEqual(via[:2], [(238.5, 53.5, 12), (12.5, -343.5, 8)])
        self.assertFalse(_elbows(start, dict(position=dict(x=250.5, y=60.5))))
        mine = MiningOutposts.__new__(MiningOutposts)
        mine.game = mine.builder = Mock()
        extra = dict(plan=dict(resource="iron-ore", ports=[start], entities=[]))
        target = dict(target={}, destination=end)
        route = dict(ok=True, entities=[], underground_pairs=[], route_metrics=dict(length=662))
        with (
            patch("factorio_agent.outposts.belt_connection") as direct,
            patch("factorio_agent.transport.waypoint_connection", return_value=route) as legs,
            patch("factorio_agent.outposts.preflight") as check,
        ):
            direct.return_value = dict(ok=False, reason="no_safe_bounded_mining_exit")
            self.assertIsNone(mine._route_to_trunk({"world_id": "w"}, extra, [], target)[0])
            legs.assert_not_called()
            direct.return_value = dict(ok=False, reason="belt_corridor_survey_budget_exceeded")
            check.return_value = dict(ok=False, reason="foreign_asset")
            self.assertIsNone(mine._route_to_trunk({"world_id": "w"}, extra, [], target)[0])
            self.assertEqual(legs.call_args.kwargs["via"], via)
            check.return_value = dict(ok=True, clear_obstacles=[])
            result, _ = mine._route_to_trunk({"world_id": "w"}, extra, [], target)
            self.assertEqual(result["consumer_connection"]["route_metrics"]["length"], 662)

    def test_collector_is_outside_drill_footprints_and_power_poles_do_not_overlap(self):
        geometry = FactoryBuilder.__new__(FactoryBuilder)
        for count in (1, 2, 8):
            p = mining_bank(0.5, 0.5, count, "iron-ore")
            footprints = [geometry._occupied_by_plan([e]) for e in p["entities"]]
            self.assertEqual(sum(map(len, footprints)), len(set().union(*footprints)))
            self.assertEqual(p["required_items"]["electric-mining-drill"], count)
            self.assertEqual(p["ports"][0]["facing"], 4)

    def test_bad_resource_and_nonfinite_rate_rejected_before_game_access(self):
        for p in (
            {"resource": "uranium-ore", "rate_per_minute": 30},
            {"resource": "iron-ore", "rate_per_minute": float("nan")},
            {"resource": "iron-ore", "rate_per_minute": 0},
        ):
            with self.assertRaises(ValueError):
                validate_parameters(p)

    def test_upstream_extension_preserves_existing_entities_and_fixed_output_port(self):
        old = mining_bank(12.5, -64.5, 2, "iron-ore")
        extended = mining_bank(8.5, -64.5, 3, "iron-ore")
        self.assertEqual(old["ports"], extended["ports"])
        for entity in old["entities"]:
            self.assertIn(entity, extended["entities"])

    def test_power_loss_does_not_trigger_duplicate_mining_bank(self):
        outpost = MiningOutposts.__new__(MiningOutposts)
        plan = mining_bank(0.5, 0.5, 1, "iron-ore")
        outpost.state = {"world_id": "w", "banks": [{"plan": plan, "ready": True, "nominal_rate_per_minute": 30}]}
        obs = {
            "world_id": "w",
            "tick": 400,
            "technologies": {"electric-mining-drill": True},
            "entities": [
                dict(e, unit_number=i + 1, energy=0, electric_network_connected=False)
                for i, e in enumerate(plan["entities"])
            ],
        }
        result = outpost.step(obs, {"resource": "iron-ore", "rate_per_minute": 60})
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(len(outpost.state["banks"]), 1)

    def test_depleted_drill_preserves_bank_health_but_reduces_available_capacity(self):
        outpost = MiningOutposts.__new__(MiningOutposts)
        plan = mining_bank(0.5, 0.5, 2, "iron-ore")
        bank = {"plan": plan, "nominal_rate_per_minute": 60}
        obs = {
            "world_id": "w",
            "tick": 400,
            "entities": [
                dict(e, unit_number=i + 1, energy=100, electric_network_connected=True, belt_inventory={"iron-ore": 4})
                for i, e in enumerate(plan["entities"])
            ],
        }
        drills = [e for e in obs["entities"] if e["name"] == "electric-mining-drill"]
        drills[0]["status_name"] = "no_minable_resources"
        with patch("factorio_agent.outposts.underground_proof", return_value=True):
            proof = outpost.bank_proof(obs, bank)
            self.assertEqual(proof["nominal_rate_per_minute"], 30)
            self.assertEqual(proof["installed_nominal_rate_per_minute"], 60)
            self.assertEqual(proof["exhausted_drill_units"], [drills[0]["unit_number"]])
            self.assertEqual(bank["nominal_rate_per_minute"], 60)
            drills[1]["status_name"] = "no_mineable_resources"
            self.assertEqual(outpost.bank_proof(obs, bank)["nominal_rate_per_minute"], 0)
            drills[0]["electric_network_connected"] = False
            self.assertIsNone(outpost.bank_proof(obs, bank))

    def test_capacity_goal_uses_remaining_rate_and_requests_expansion_after_depletion(self):
        outpost = MiningOutposts.__new__(MiningOutposts)
        plan = mining_bank(0.5, 0.5, 2, "iron-ore")
        bank = {"ready": True, "plan": plan, "nominal_rate_per_minute": 60}
        outpost.state = {"world_id": "w", "banks": [bank]}
        outpost.publish_reservations = Mock(return_value=None)
        outpost.bank_proof = Mock(return_value={"nominal_rate_per_minute": 30, "installed_nominal_rate_per_minute": 60})
        outpost.prepare_extension = Mock(return_value={"ok": False, "reason": "local ore exhausted"})
        outpost.prepare_connected_bank = Mock(return_value={"ok": False, "reason": "no safe additional bank"})
        obs = {
            "world_id": "w",
            "technologies": {"electric-mining-drill": True},
            "entities": [dict(e, unit_number=i + 1) for i, e in enumerate(plan["entities"])],
        }
        result = outpost.step(obs, {"resource": "iron-ore", "rate_per_minute": 60})
        self.assertEqual(result["status"], "blocked")
        outpost.prepare_extension.assert_called_once_with(obs, bank, 1)
        outpost.prepare_connected_bank.assert_called_once_with(obs, bank, 1)
        self.assertEqual(len(outpost.state["banks"]), 1)

    def test_a_connected_extra_module_with_free_pairs_grows_before_a_new_module(self):
        # Fleet all-1113-2332 seeds 677884616 / 3862808667: bank 1 had all 3 reserved pairs built,
        # the connected extra module 1 of 3; only bank 1 was tried, then a third module's trunk
        # connection failed (no_clean_extra_bank_connection_to_owned_ore_trunk).
        outpost = MiningOutposts.__new__(MiningOutposts)
        outpost.path = Mock()
        first = {"ready": True, "plan": mining_bank(0.5, 0.5, 6, "iron-ore"), "nominal_rate_per_minute": 180}
        extra = {"ready": True, "plan": mining_bank(40.5, 0.5, 2, "iron-ore"), "nominal_rate_per_minute": 60}
        outpost.state = {"world_id": "w", "banks": [first, extra]}
        outpost.publish_reservations = Mock(return_value=None)
        outpost.bank_proof = Mock(side_effect=lambda obs, b: {"nominal_rate_per_minute": b["nominal_rate_per_minute"]})
        grown = {"ok": True, "plan": mining_bank(36.5, 0.5, 4, "iron-ore")}
        outpost.prepare_extension = Mock(
            side_effect=lambda obs, b, n: (
                grown if b is extra else {"ok": False, "reason": "paired_mining_reserved_columns_exhausted"}
            )
        )
        outpost.prepare_connected_bank = Mock(return_value={"ok": False, "reason": "no safe additional bank"})
        outpost.builder = Mock()
        outpost.builder.ensure_plan = Mock(return_value={"type": "build"})
        outpost._construction_coverage = Mock(return_value=None)
        entities = [
            dict(e, unit_number=i + 1) for i, e in enumerate(first["plan"]["entities"] + extra["plan"]["entities"])
        ]
        obs = {"world_id": "w", "technologies": {"electric-mining-drill": True}, "entities": entities}
        with (
            patch("factorio_agent.outposts._atomic_json"),
            patch("factorio_agent.mining_layout_policy.validate_retained_units", return_value={"ok": True}),
        ):
            result = outpost.step(obs, {"resource": "iron-ore", "rate_per_minute": 300})
        self.assertEqual(result, {"type": "build"})
        outpost.prepare_connected_bank.assert_not_called()
        self.assertIs(extra["pending_extension"], grown)
        self.assertNotIn("pending_extension", first)


if __name__ == "__main__":
    unittest.main()
