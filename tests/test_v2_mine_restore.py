from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent import mine_restore as mr


class MineRestore(TestCase):
    def setUp(self):
        self.ex = ex = Mock(next_mine_ghost=0)
        ex.catalog.fingerprint = "fp"
        ex.game.backend = "assisted"
        ex.game.query.return_value = dict(ok=True, matched=True)
        ex.outposts._construction_coverage.return_value = None
        self.drill = dict(name=mr.DRILL, position=dict(x=2.5, y=3.5), direction=4, mining_resource="coal")
        self.belt = dict(name=mr.BELT, position=dict(x=4.5, y=3.5), direction=4)
        plan = dict(resource="coal", entities=[self.belt, self.drill])
        meta = dict(world_id="w", catalog_fingerprint="fp")
        ex.outposts.state = dict(**meta, banks=[dict(plan=plan)])
        ex.production_rows._board.return_value = dict(**meta, blocks={})
        self.obs = dict(
            world_id="w",
            tick=100,
            launch=dict(rockets_launched=1),
            inventory={mr.DRILL: 1, mr.BELT: 2},
            entities=[dict(q, name="entity-ghost", unit_number=i + 12) for i, q in enumerate(plan["entities"])],
        )
        for name, result in (
            ("candidates", [("side", plan["entities"])]),
            ("effective_mining_plan", plan),
            ("preflight", dict(ok=True)),
        ):
            p = patch.object(mr, name, return_value=result)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def test_paid_drill_before_belt_and_throttle(self):
        action = mr.restore(self.ex, self.obs)
        self.assertEqual((action["type"], action["item"], action["mine_ghost"]), ("build", mr.DRILL, 13))
        self.assertEqual(self.preflight.call_args.kwargs["ignored_units"], [13])
        self.assertIsNone(mr.restore(self.ex, self.obs))
        self.obs["tick"] += 60
        self.obs["entities"].pop()
        self.preflight.return_value = dict(
            ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground"
        )
        self.assertEqual(mr.restore(self.ex, self.obs)["mine_ghost"], 12)

    def test_restore_ore_collector_before_drill_and_reject_wrong_resource(self):
        plan = self.ex.outposts.state["banks"][0]["plan"]
        for ore in ("iron-ore", "copper-ore"):
            plan["resource"] = ore
            self.belt["mining_resource"] = ore
            self.obs["tick"] = self.ex.next_mine_ghost + 300
            action = mr.restore(self.ex, self.obs)
            self.assertEqual((action["mine_cargo"], action["item"], action["mine_ghost"]), (ore, mr.BELT, 12))
            self.obs["tick"] += 300
            with patch.dict(self.obs, entities=self.obs["entities"][1:]):
                self.assertIsNone(mr.restore(self.ex, self.obs))
                self.obs["tick"] += 300
                with patch.dict(self.drill, mining_resource=ore):
                    self.assertEqual(mr.restore(self.ex, self.obs)["mine_ghost"], 13)

    def test_supply_and_rejections(self):
        self.obs["inventory"].clear()
        self.ex.bootstrap.ensure_item.return_value = dict(type="craft", item=mr.DRILL)
        self.assertEqual(mr.restore(self.ex, self.obs)["type"], "craft")
        for target, field, value in (
            (self.ex.outposts.state, "world_id", "other"),
            (self.ex.game.query.return_value, "matched", False),
            (self.preflight.return_value, "ok", False),
            (self.effective_mining_plan.return_value, "entities", []),
        ):
            self.obs["tick"] += 300
            with patch.dict(target, {field: value}):
                self.assertIsNone(mr.restore(self.ex, self.obs))
        self.obs["tick"] += 300
        self.ex.outposts._construction_coverage.return_value = dict(status="blocked")
        self.assertIsNone(mr.restore(self.ex, self.obs))
