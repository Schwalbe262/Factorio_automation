from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from factorio_agent.board import entity
from factorio_agent.parallel_green import PACK, MACHINE, OWNER, NAME, feed, prepare, layout
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.transport import VECTORS, xy


class GreenExtension(TestCase):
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
