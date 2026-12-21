import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent import steam_bridge as sb
from factorio_agent.board import entity
from factorio_agent.transport import xy


class SteamBridge(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ident = dict(world_id="w", catalog_fingerprint="c")
        self.source = dict(entity(sb.BELT, 0.5, 0.5, 4), unit_number=1, belt_inventory={"coal": 2})
        self.target = dict(entity(sb.BELT, 2.5, 2.5, 0), unit_number=2, belt_inventory={})
        self.obs = dict(world_id="w", tick=2100, entities=[self.source, self.target])
        drills = [
            dict(
                entity("electric-mining-drill", 0.5, 10.5 + 4 * i, 4),
                unit_number=10 + i,
                status_name="working" if i else "no_minable_resources",
            )
            for i in range(4)
        ]
        self.obs["entities"].extend(drills)

        def mine(units, x, belts):
            plan = dict(resource="coal", ports=[dict(position=dict(x=x, y=5.5))], entities=units + belts)
            return dict(**self.ident, ready=True, plan=plan, native_drill_bindings=[dict(q) for q in units])

        old = mine(drills[:1], 0.5, [])
        new = mine(drills[1:], 10.5, [self.source])
        self.tap = dict(item="coal", owner="steam_expansion", trunk=sb.trunk_key(old), entities=[self.target])
        stage = dict(
            **self.ident,
            ok=True,
            tap=self.tap,
            plan=dict(entities=[self.target]),
            samples=[dict(tick=1), dict(tick=1900, ok=True, engines=[dict(unit_number=22), dict(unit_number=23)])],
        )
        self.board = dict(
            **self.ident,
            blocks=dict(steam_expansion=stage["plan"], steam_expansion_coal_tap=self.tap, coal_mining=new["plan"]),
        )
        self.builder = Mock()
        self.builder._occupied_by_plan.side_effect = lambda es: {xy(e) for e in es}
        self.ex = NS(
            game=NS(backend="assisted"),
            catalog=NS(fingerprint="c"),
            builder=self.builder,
            outposts=NS(state=dict(**self.ident, banks=[old, new])),
            production_rows=NS(root=self.root, _board=lambda obs: self.board),
            steam_expansion=NS(_stage_states=lambda: [stage]),
            site=NS(steam_coal_bridge=lambda *args: sb.prepare(None, *args)),
        )
        check = patch.object(sb, "preflight", return_value=dict(ok=True))
        self.check = check.start()
        self.addCleanup(check.stop)

    def step(self):
        self.obs["tick"] += 1800
        return sb.recover(self.ex, self.obs)

    def test_exhausted_bridge_kept_and_parallel_feed_uses_bound_survivors(self):
        old, new = self.ex.outposts.state["banks"]
        spare = dict(entity("electric-mining-drill", 20.5, 20.5, 4), unit_number=99)
        new["plan"]["entities"].append(spare)
        new["native_drill_bindings"].append(spare)
        old_feed = dict(entity(sb.BELT, -5.5, -5.5, 4), unit_number=40)
        old["plan"]["entities"].append(old_feed)
        self.obs["entities"].append(old_feed)
        self.obs["enabled_recipes"] = {"long-handed-inserter": True}
        legacy = dict(source_unit=40, entities=[])
        blocks = self.board["blocks"]
        blocks["steam_expansion_coal_bridge"] = legacy
        dest = dict(entity(sb.BELT, 0.5, 4.5, 12), unit_number=44)
        blocks["steam_expansion"]["entities"] = [dest]
        self.obs["entities"].append(dest)
        pole = entity("small-electric-pole", -0.5, 3.5, 0)
        self.builder.ensure_plan.return_value = dict(type="build")
        with patch("factorio_agent.power_grid.plan_connection", return_value=dict(ok=True, entities=[pole])):
            self.assertEqual(self.step()["type"], "build")
        self.assertIs(blocks["steam_expansion_coal_bridge"], legacy)
        plan = blocks["steam_expansion_coal_bridge_reserve"]
        self.assertEqual(plan["entities"], [pole, entity("long-handed-inserter", 0.5, 2.5, 0)])
        self.assertEqual((plan["source_unit"], plan["target_unit"]), (1, 44))
        self.obs["entities"][3]["unit_number"] += 100
        self.assertIsNone(self.step())
        self.builder.ensure_plan.assert_called_once()

    def test_unbound_drill_cannot_prove_exhausted_bank(self):
        bank = self.ex.outposts.state["banks"][0]
        missing = dict(entity("electric-mining-drill", 15.5, 15.5, 4), unit_number=98)
        bank["plan"]["entities"].append(missing)
        bank["native_drill_bindings"].append(missing)
        self.assertIsNone(self.step())
        self.builder.ensure_plan.assert_not_called()

    def test_publish_before_paid_action_then_revalidate_source(self):
        def build(obs, plan):
            saved = json.loads((self.root / "pcb-board.json").read_text())
            self.assertEqual(saved["blocks"]["steam_expansion_coal_bridge"], plan)
            self.assertEqual(
                [(xy(q), q["direction"]) for q in plan["entities"]], [((1.5, 2.5), 4), ((0.5, 2.5), 4), ((0.5, 1.5), 0)]
            )
            return dict(type="build")

        self.builder.ensure_plan.side_effect = build
        self.assertEqual(self.step()["type"], "build")
        self.source["unit_number"] = 9
        self.assertIsNone(self.step())
        self.builder.ensure_plan.assert_called_once()

    def test_no_bridge_for_unproven_depletion_or_mixed_feed(self):
        old = self.obs["entities"][2]
        old["status_name"] = "no_power"
        self.assertIsNone(self.step())
        old["status_name"] = "no_minable_resources"
        self.source["belt_inventory"]["stone"] = 1
        self.assertIsNone(self.step())
        self.source["belt_inventory"].pop("stone")
        self.target["belt_inventory"]["coal"] = 1
        self.assertIsNone(self.step())
        self.target["belt_inventory"].clear()
        self.obs["entities"][3]["unit_number"] = 123
        self.assertIsNone(self.step())
        self.builder.ensure_plan.assert_not_called()

    def test_partial_depletion_needs_commissioned_overload_and_stocked_donor(self):
        old = self.ex.outposts.state["banks"][0]
        extra = dict(entity("electric-mining-drill", 10.5, 12.5, 4), unit_number=18, status_name="working")
        old["native_drill_bindings"].append(dict(extra))
        old["plan"]["entities"].append(extra)
        old["nominal_rate_per_minute"] = 60
        self.obs["entities"].append(extra)
        self.tap["demand_per_minute"] = 27
        # The tap itself is too far away. The running boiler feed passes the donor.
        remote = dict(entity(sb.BELT, 20.5, 2.5, 0), unit_number=8)
        self.obs["entities"].append(remote)
        self.tap["entities"] = [remote]
        self.target["belt_inventory"]["coal"] = 1
        stage = self.ex.steam_expansion._stage_states()[0]
        peer = dict(stage, shared_coal_from=self.tap["owner"], coal_rate=27, plan=dict(entities=[remote]))
        self.ex.steam_expansion._stage_states = lambda: [stage, peer]
        self.source["belt_inventory"]["coal"] = 6
        self.assertIsNone(self.step())
        self.source["belt_inventory"]["coal"] = 2
        self.board["blocks"]["steam_expansion_2"] = peer["plan"]
        self.assertIsNone(self.step())
        self.source["belt_inventory"]["coal"] = 6
        self.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(self.step()["type"], "build")
        self.assertEqual(self.board["blocks"]["steam_expansion_coal_bridge"]["target_unit"], 2)
        self.target["unit_number"] = 77
        self.assertIsNone(self.step())
        self.builder.ensure_plan.assert_called_once()

    def test_first_fuel_bridge_matches_numbered_block_and_requires_live_water_and_engines(self):
        stage = self.ex.steam_expansion._stage_states()[0]
        stage["samples"] = []
        stage["tap"]["built"] = True
        boiler = dict(entity("boiler", 5.5, 8, 0), unit_number=40, status_name="no_fuel", fluids={})
        engines = [dict(entity("steam-engine", 5.5, y, 0), unit_number=n) for n, y in enumerate((4.5, -0.5), 41)]
        stage["plan"]["entities"].extend([boiler, *engines])
        blocks = self.board["blocks"]
        blocks["steam_expansion_6"] = blocks.pop("steam_expansion")
        blocks["steam_expansion_6_coal_tap"] = blocks.pop("steam_expansion_coal_tap")
        self.obs["entities"].extend([boiler, engines[0]])
        self.assertIsNone(self.step())
        self.obs["entities"].append(engines[1])
        self.assertIsNone(self.step())
        boiler["fluids"]["water"] = 100
        self.target["belt_inventory"]["coal"] = 1
        self.assertIsNone(self.step())
        self.target["belt_inventory"].clear()
        self.builder.ensure_plan.return_value = dict(type="build")
        self.assertEqual(self.step()["type"], "build")
        self.assertIn("steam_expansion_6_coal_bridge", blocks)
        self.assertNotIn("steam_expansion_coal_bridge", blocks)
        self.assertEqual(stage["samples"], [])

    def test_protect_incoming_lane_ore_and_bus_reservation(self):
        self.obs["entities"].append(entity(sb.BELT, -0.5, 2.5, 4))
        self.assertIsNone(self.step())
        self.obs["entities"].pop()
        self.board["shared_main_bus"] = dict(reservations=[dict(area=[[1, 2], [2, 3]])])
        self.assertIsNone(self.step())
        self.check.assert_not_called()
        self.board.pop("shared_main_bus")
        self.check.return_value = dict(ok=False, reason="ore")
        self.assertIsNone(self.step())
        self.check.assert_called_once()
        self.assertFalse((self.root / "pcb-board.json").exists())

    def test_parallel_arm_keeps_original_and_needs_same_flow_and_drop_belt(self):
        self.builder.ensure_plan.return_value = dict(status="succeeded")
        self.step()
        plan = self.board["blocks"]["steam_expansion_coal_bridge"]
        second = dict(self.source, position=dict(x=1.5, y=0.5), unit_number=24)

        def extend(p=plan):
            return sb.second_arm(None, self.builder, self.obs, self.board, p, [self.source, second])

        extra = extend()
        self.assertEqual(extra["entities"][:-1], plan["entities"])
        self.assertEqual(xy(extra["entities"][-1]), (1.5, 1.5))
        self.assertEqual(extra["second_unit"], 24)
        self.assertIsNone(extend(extra))
        self.assertIsNone(extend(dict(plan, entities=plan["entities"][1:])))
        second["direction"] = 8
        self.assertIsNone(extend())
        second["direction"] = 4
        self.board["blocks"]["other"] = dict(growth_entities=[extra["entities"][-1]])
        self.assertIsNone(extend())
