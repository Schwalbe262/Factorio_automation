from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.board import entity
from factorio_agent.parallel_green import PACK, MACHINE, OWNER, NAME, feed, prepare, layout
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.transport import VECTORS, xy


class GreenExtension(TestCase):
    def test_research_uses_buffered_parts_even_when_the_green_gate_reports_plate_starvation(self):
        from factorio_agent.handlers import research

        ex = SimpleNamespace(normal_research=Mock(), production_rows=None)
        obs = dict(tick=190, entities=[])
        wait = dict(
            status="waiting",
            evidence=dict(pack=PACK, gate="plates_wait", proof_failure=dict(reason="labs_without_green_packs")),
        )
        ex.normal_research.step.return_value = wait
        with (
            patch.object(research, "shared_upkeep", return_value=(None, None)),
            patch("factorio_agent.parallel_green.grow") as grow,
        ):
            self.assertIs(research.research_step(ex, obs, {}), grow.return_value)
            grow.assert_called_once_with(ex, obs, start=True)
            wait["evidence"]["proof_failure"]["reason"] = "changed_unit"
            self.assertIs(research.research_step(ex, obs, {}), wait)
            grow.assert_called_once()

    def setUp(self):
        self.machine = entity("assembling-machine-1", 0.5, 0.5, recipe=PACK)
        self.arm = entity("inserter", 2.5, 0.5, 12)
        self.belt = entity("transport-belt", 3.5, 0.5, 0)
        self.specs = [self.machine, self.arm, self.belt]
        self.obs = dict(world_id="w", entities=[dict(m, unit_number=i + 1) for i, m in enumerate(self.specs)])
        self.board = dict(blocks={OWNER: dict(entities=self.specs, reserved_area=[[-5, -5], [5, 12]])})
        self.builder = FactoryBuilder.__new__(FactoryBuilder)

    def test_two_machines_discharge_onto_original_belt_in_each_orientation(self):
        for d, (x, y) in VECTORS.items():
            arm = entity("inserter", 0.5 - 2 * x, 0.5 - 2 * y, d)
            for flow in ((d + 4) % 16, (d + 12) % 16):
                belt = entity("transport-belt", 0.5 - 3 * x, 0.5 - 3 * y, flow)
                rows = layout(self.machine, arm, belt)
                self.assertEqual(len([e for e in rows if e.get("recipe") == PACK]), 2)
                fx, fy = VECTORS[flow]
                prev = belt
                for m in rows[:8]:
                    self.assertEqual((xy(m)[0] + fx, xy(m)[1] + fy), xy(prev))
                    prev = m

    @patch("factorio_agent.parallel_green.preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_stays_in_frame_and_preserves_other_reservations(self, check):
        def plan():
            return prepare(None, self.builder, self.obs, self.board)

        self.assertEqual(plan()["required_items"][MACHINE], 2)
        self.board["blocks"]["other"] = dict(reserved_area=[[0, 3], [2, 5]])
        self.assertIsNone(plan())
        del self.board["blocks"]["other"]
        self.board["blocks"][OWNER]["reserved_area"][1][1] = 8
        self.assertIsNone(plan())
        check.assert_called_once()

    @patch("factorio_agent.parallel_green.preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_one_more_slot_preserves_commissioned_entities_and_checks_only_new_tiles(self, check):
        base = prepare(None, self.builder, self.obs, self.board)
        self.board["blocks"][NAME] = base
        self.assertIsNone(prepare(None, self.builder, self.obs, self.board))
        self.board["blocks"][OWNER]["reserved_area"][1][1] = 15
        extended = prepare(None, self.builder, self.obs, self.board)
        self.assertEqual(extended["required_items"][MACHINE], 3)
        self.assertEqual(extended["entities"][: len(base["entities"])], base["entities"])
        self.assertEqual(len(check.call_args.args[-1]), 7)
        self.board["blocks"][NAME] = extended
        self.assertIsNone(prepare(None, self.builder, self.obs, self.board))

    def test_existing_row_balances_one_paid_batch_only_across_ready_machines(self):
        from factorio_agent.parallel_green import grow
        from pathlib import Path

        specs = [dict(self.machine, position=dict(x=4 * i + 0.5, y=1.5)) for i in range(4)]
        self.board["blocks"][OWNER]["entities"] = specs
        green = dict(
            phase="verified",
            catalog_fingerprint="c",
            world_id="w",
            plan=self.board["blocks"][OWNER],
            commissioned_lab_units=[7],
        )
        machines = [
            dict(
                m,
                unit_number=10 + i,
                status_name="item_ingredient_shortage",
                inventory={"inserter": 2},
                electric_network_connected=True,
                products_finished=i + 1,
            )
            for i, m in enumerate(specs)
        ]
        lab = dict(entity("lab", 0.5, 5.5), unit_number=7, inventory={})
        self.obs.update(entities=machines + [lab], inventory={}, tick=1, enabled_recipes={MACHINE: True})
        ex = SimpleNamespace(
            green=SimpleNamespace(state=green),
            game=SimpleNamespace(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c"),
            production_rows=SimpleNamespace(root=Path("."), _board=lambda obs: self.board),
            bootstrap=Mock(),
        )

        def step():
            self.obs["tick"] += 100
            return grow(ex, self.obs, start=True)

        take = dict(type="take_many", item="transport-belt", count=30, sources=[dict(kind="belt")])
        ex.bootstrap._take_output.return_value = take
        self.assertIsNone(step())
        take["sources"][0]["kind"] = "chest"
        self.assertEqual(step(), take)
        from factorio_agent.parallel_green import refill_existing

        self.obs["tick"] += 100
        ex.catalog.technologies = {"test": dict(ingredients=[dict(name=PACK)])}
        self.assertIsNone(refill_existing(ex, self.obs))
        self.obs["research"] = "test"
        self.assertEqual(refill_existing(ex, self.obs), take)
        self.obs["inventory"]["transport-belt"] = 30
        machines[-1]["inventory"] = {}
        action = refill_existing(ex, self.obs)
        self.assertIsNone(refill_existing(ex, self.obs))
        self.assertEqual([(m["unit_number"], m["count"]) for m in action["moves"]], [(10, 10), (11, 10), (12, 10)])
        self.obs["inventory"]["transport-belt"] = 10
        self.assertEqual([m["count"] for m in step()["moves"]], [5, 5])
        lab["inventory"][PACK] = 1
        self.assertIsNone(step())
        lab["inventory"].clear()
        machines[1]["recipe"] = "inserter"
        self.assertIsNone(step())

    def test_orbital_supply_uses_only_verified_extension_and_keeps_original_plan(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from factorio_agent.parallel_green import _key, refill_existing, _atomic_json

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        ident = dict(world_id="w", catalog_fingerprint="c")
        green = dict(**ident, phase="verified", plan=self.board["blocks"][OWNER], commissioned_lab_units=[7])
        specs = [entity(MACHINE, 8.5 + 4 * i, 1.5, recipe=PACK) for i in range(2)]
        self.board["blocks"][NAME] = dict(
            layout_policy=NAME, interfaces={}, entities=specs, required_items={MACHINE: 2}
        )
        machines = [
            dict(
                q,
                unit_number=i + 10,
                status_name="item_ingredient_shortage",
                inventory={item: 15},
                electric_network_connected=True,
                products_finished=7,
            )
            for i, (q, item) in enumerate(zip(specs, ("inserter", "transport-belt")))
        ]
        self.obs["entities"].extend([*machines, dict(entity("lab", 1.5, 7.5), unit_number=7, inventory={})])
        self.obs.update(tick=100, research="orbital", enabled_recipes={MACHINE: True}, inventory={"transport-belt": 20})
        ex = SimpleNamespace(
            green=SimpleNamespace(state=green),
            game=SimpleNamespace(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="c", technologies={"orbital": dict(ingredients=[dict(name=PACK)])}),
            production_rows=SimpleNamespace(root=root, _board=lambda obs: self.board),
        )
        state = dict(**ident, bindings={_key(m): m["unit_number"] for m in machines})

        def step():
            self.obs["tick"] += 1000
            _atomic_json(root / "parallel-green.json", state)
            return refill_existing(ex, self.obs)

        self.assertIsNone(step())
        state["verified_tick"] = 1
        move = step()
        self.assertEqual((move["type"], move["expected_recipe"], move["production_science"]), ("insert", PACK, True))
        self.assertEqual((move["item"], move["count"], move["unit_number"]), ("transport-belt", 10, 10))
        machines[1]["unit_number"] = 99
        self.assertIsNone(step())

    def test_feed_only_machine_stocks_and_keep_batches(self):
        ex = SimpleNamespace(bootstrap=Mock())
        action = dict(type="take_many", count=30, sources=[dict(kind="belt")])
        ex.bootstrap._take_output.return_value = action
        obs = dict(inventory={})
        machines = [dict(self.machine, inventory={})]
        self.assertIsNone(feed(ex, obs, machines))
        action["sources"][0]["kind"] = "chest"
        self.assertEqual(feed(ex, obs, machines), action)
        obs["inventory"]["inserter"] = 60
        self.assertEqual(feed(ex, obs, machines)["count"], 25)
        machines[0]["status_name"] = "full_output"
        self.assertIsNone(feed(ex, obs, machines))
