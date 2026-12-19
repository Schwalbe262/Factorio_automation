from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.processor_restore import restore, ITEM, MACHINE


class ProcessorRepair(TestCase):
    def setUp(self):
        ident = dict(world_id="w", catalog_fingerprint="c")
        chest = dict(name="steel-chest", position=dict(x=9.5, y=1.5))
        self.machine = dict(name=MACHINE, position=dict(x=1.5, y=1.5), direction=8, recipe=ITEM)
        plan = dict(ok=True, entities=[self.machine, chest])
        self.state = dict(
            **ident,
            ok=True,
            phase="verified",
            key=ITEM,
            item=ITEM,
            bar_set=True,
            plan=plan,
            line=dict(tail=dict(chest=chest)),
        )
        self.board = dict(**ident, blocks={"production_row_processing-unit": plan})
        self.ghost = dict(name="entity-ghost", unit_number=77, position=self.machine["position"], direction=8)
        self.obs = dict(
            world_id="w",
            tick=500,
            technologies={"rocket-silo": True},
            enabled_recipes={ITEM: True},
            entities=[dict(chest, unit_number=3), self.ghost],
        )
        self.ex = SimpleNamespace(
            game=Mock(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c"),
            builder=Mock(),
            production_rows=Mock(),
        )
        self.ex.game.query.return_value = dict(ok=True, matched=True)
        self.ex.production_rows.state.return_value = self.state
        self.ex.production_rows._board.return_value = self.board
        self.ex.builder.ensure_plan.return_value = dict(
            type="build", name=MACHINE, item=MACHINE, direction=8, position=self.machine["position"]
        )
        pre = patch("factorio_agent.processor_restore.preflight", return_value=dict(ok=True))
        self.check = pre.start()
        self.addCleanup(pre.stop)

    def step(self):
        self.obs["tick"] += 301
        return restore(self.ex, self.obs)

    def test_identity_preflight_and_recheck(self):
        action = self.step()
        self.assertEqual((action["processor_ghost"], action["world_id"]), (77, "w"))
        self.assertEqual(self.check.call_args.kwargs["ignored_units"], [77])
        self.assertIsNone(restore(self.ex, self.obs))
        self.ex.builder.ensure_plan.return_value = dict(type="craft", recipe=MACHINE)
        self.assertEqual(self.step()["type"], "craft")
        self.ex.builder.ensure_plan.return_value = dict(type="mine")
        self.assertIsNone(self.step())
        self.ex.builder.ensure_plan.return_value = action
        self.ex.game.query.return_value = dict(ok=True, matched=False)
        self.assertIsNone(self.step())
        self.ex.game.query.return_value = dict(ok=True, matched=True)
        self.check.return_value = dict(ok=True, clear_obstacles=[1])
        self.assertIsNone(self.step())

    def test_unpublished_locked_changed_and_unverified_rows_are_left_alone(self):
        for target, key, value in [
            (self.state, "world_id", "elsewhere"),
            (self.board, "catalog_fingerprint", "other"),
            (self.state, "phase", "build"),
            (self.obs["enabled_recipes"], ITEM, False),
            (self.ghost, "direction", 4),
            (self.board, "blocks", {}),
        ]:
            with patch.dict(target, {key: value}):
                self.assertIsNone(self.step())
        self.obs["entities"].pop(0)
        self.assertIsNone(self.step())
        self.ex.game.query.assert_not_called()

    def test_power_before_machine_and_no_substituted_build(self):
        pole = dict(name="small-electric-pole", position=dict(x=5.5, y=1.5), direction=0)
        self.state["plan"]["entities"].append(pole)
        self.obs["entities"].append(dict(pole, name="entity-ghost", unit_number=88))
        self.ex.builder.ensure_plan.return_value = dict(pole, type="build")
        self.assertEqual(self.step()["processor_ghost"], 88)
        self.ex.builder.ensure_plan.return_value = dict(pole, type="build", direction=4)
        self.assertIsNone(self.step())
