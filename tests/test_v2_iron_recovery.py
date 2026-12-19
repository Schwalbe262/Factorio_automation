import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factorio_agent import iron_recovery as recovery
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder


class MineRecovery(unittest.TestCase):
    def setUp(self):
        ident = dict(world_id="w", catalog_fingerprint="c")
        self.belt = dict(entity(recovery.BELT, 1.5, 0.5, 4), mining_resource="iron-ore")
        self.drill = dict(entity(recovery.DRILL, 1.5, 2.5, 0), mining_resource="iron-ore")
        self.plan = dict(
            layout_policy="pcb-paired-mining-v1",
            resource="iron-ore",
            entities=[self.belt, self.drill],
            producer_rows=dict(right=[self.drill]),
            ports=[dict(position=self.belt["position"], direction="output", item="iron-ore", facing=4)],
        )
        self.bank = dict(
            ident,
            ready=True,
            plan=self.plan,
            defense_scope_id="mine",
            native_drill_bindings=[dict(self.drill, unit_number=20)],
        )
        self.obs = dict(world_id="w", tick=5, entities=[dict(self.belt, unit_number=10)])
        self.board = dict(blocks={"iron-ore_mining": self.plan})
        builder = FactoryBuilder.__new__(FactoryBuilder)
        builder.ensure_plan = Mock(return_value=dict(type="build"))
        builder._recover_ground_items = Mock(return_value=dict(type="take"))
        self.coverage = Mock(return_value=None)
        self.ex = SimpleNamespace(
            catalog=SimpleNamespace(fingerprint="c"),
            game=Mock(),
            builder=builder,
            outposts=SimpleNamespace(
                state=dict(ident, banks=[self.bank]), perimeter=SimpleNamespace(ensure_coverage=self.coverage)
            ),
            production_rows=SimpleNamespace(_board=lambda obs: self.board),
        )

    def step(self):
        self.obs["tick"] += 180
        return recovery.restore(self.ex, self.obs)

    def test_exhausted_missing_drill_does_not_veto_an_intact_feed(self):
        dry = dict(entity(recovery.DRILL, 5.5, 2.5, 0), mining_resource="iron-ore")
        pole = dict(entity(recovery.POLE, 7.5, 2.5, 0), mining_resource="iron-ore")
        shared = dict(entity(recovery.POLE, 3.5, 2.5, 0), mining_resource="iron-ore")
        strip = [self.belt, self.drill, shared, dry, pole]
        check = dict(reason="block_terrain_or_immovable_obstruction", entity=recovery.DRILL, position=dry["position"])
        query = self.ex.game.query
        for survey in (
            dict(ok=False),
            dict(ok=True, empty=[False]),
            dict(ok=True, empty=[False, False]),
            dict(ok=True, empty=[True, True]),
        ):
            query.return_value = survey
            self.assertIs(recovery._productive_strip(self.ex, self.obs, strip, check), strip)
        query.return_value = dict(ok=True, empty=[False, True])
        self.assertEqual(recovery._productive_strip(self.ex, self.obs, strip, check), strip[:3])

    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_partial_repair_requires_live_collector_and_its_own_defense(self, check):
        self.drill["mining_footprint"] = [[0, 0], [4, 4]]
        pole = dict(entity(recovery.POLE, 3.5, 2.5, 0), mining_resource="iron-ore")
        strip = [self.belt, pole, self.drill]
        self.coverage.return_value = {"status": "blocked"}
        self.assertIsNone(recovery._covered_pair(self.ex, self.obs, self.bank, strip))
        self.ex.builder.ensure_plan.assert_not_called()
        self.coverage.return_value = None
        self.assertEqual(recovery._covered_pair(self.ex, self.obs, self.bank, strip)["type"], "build")
        self.obs["entities"].clear()
        self.assertIsNone(recovery._covered_pair(self.ex, self.obs, self.bank, strip))

    def test_reserve_only_idle_surplus_and_only_for_shortfall(self):
        e = dict(
            name="assembling-machine-2",
            type="assembling-machine",
            unit_number=10,
            position=dict(x=2, y=6),
            recipe="inserter",
            inventory={"iron-plate": 10},
            status_name="working",
        )
        obs = dict(world_id="w", inventory={}, entities=[e])
        wait = dict(reason="waiting for drill-fed iron-plate production", evidence=dict(need=23))
        self.assertIsNone(recovery._reserve_iron(obs, wait))
        e["status_name"] = "full_output"
        self.assertEqual(recovery._reserve_iron(obs, wait)["count"], 7)
        obs["inventory"]["iron-plate"] = 21
        self.assertEqual(recovery._reserve_iron(obs, wait)["count"], 2)
        e["recipe"] = "firearm-magazine"
        self.assertIsNone(recovery._reserve_iron(obs, wait))
        e.update(type="furnace", name="stone-furnace", recipe="steel-plate", inventory={"iron-plate": 5})
        self.assertEqual(recovery._reserve_iron(obs, wait)["count"], 2)
        e["status_name"] = "item_ingredient_shortage"
        self.assertIsNone(recovery._reserve_iron(obs, wait))

    def test_require_live_output_and_original_published_bank(self):
        self.obs["entities"][0]["direction"] = 8
        self.assertIsNone(self.step())
        self.obs["entities"][0]["direction"] = 4
        self.bank["pending_extension"] = dict(plan=self.plan)
        self.assertIsNone(self.step())
        del self.bank["pending_extension"]
        self.bank["world_id"] = "other"
        self.assertIsNone(self.step())
        self.bank["world_id"] = "w"
        self.board["blocks"].clear()
        self.assertIsNone(self.step())
        self.coverage.assert_not_called()

    @patch.object(recovery, "effective_mining_plan")
    @patch.object(recovery, "preflight", return_value=dict(ok=True))
    def test_retirement_obstruction_defense_and_spill_before_rebuild(self, check, active):
        active.return_value = dict(entities=[self.belt])
        self.assertIsNone(self.step())
        check.assert_not_called()
        active.return_value = self.plan
        check.return_value = dict(ok=False, reason="block_terrain_or_immovable_obstruction")
        self.assertIsNone(self.step())
        self.coverage.assert_not_called()
        check.return_value = dict(ok=True)
        self.coverage.return_value = dict(type="take_full_magazines")
        self.assertEqual(self.step()["type"], "take_full_magazines")
        self.coverage.return_value = None
        check.side_effect = [
            dict(
                ok=False,
                entity="item-on-ground",
                reason="block_protected_entity_obstruction",
                position=self.belt["position"],
            ),
            dict(ok=True),
        ]
        self.assertEqual(self.step()["type"], "take")
        self.ex.builder.ensure_plan.assert_not_called()
        check.side_effect = None
        self.assertEqual(self.step()["type"], "build")
        self.obs["entities"].append(dict(self.drill, unit_number=31))
        self.assertIsNone(self.step())
