import unittest
from factorio_agent.science_belt_repair import _missing, MIX
from factorio_agent.board import entity
from factorio_agent.transport import xy


class ScienceRepair(unittest.TestCase):
    def test_only_mixed_ingredient_feed_with_same_live_ends(self):
        specs = [entity("transport-belt", 2.5, y + 0.5, 0) for y in reversed(range(8))]
        a, b = specs[0], specs[-1]
        live = {
            xy(a): dict(a, unit_number=14, belt_inventory=dict.fromkeys(MIX, 4)),
            xy(b): dict(b, unit_number=15, belt_inventory={}),
        }
        missing, ends = _missing(specs, live)
        self.assertEqual(missing, specs[1:-1])
        self.assertEqual([e["unit_number"] for e in ends], [14, 15])
        live[xy(b)]["direction"] = 4
        self.assertIsNone(_missing(specs, live))
        live[xy(b)]["direction"] = 0
        live[xy(b)]["belt_inventory"] = {"coal": 1}
        self.assertIsNone(_missing(specs, live))
        del live[xy(b)]
        self.assertIsNone(_missing(specs, live))

    def test_reverse_order_still_repairs_downstream_first(self):
        specs = [entity("transport-belt", x + 0.5, 2.5, 12) for x in range(4)]
        live = {
            xy(q): dict(q, unit_number=i + 1, belt_inventory=dict.fromkeys(MIX, 3))
            for i, q in enumerate([specs[0], specs[-1]])
        }
        self.assertEqual(_missing(specs, live)[0], list(reversed(specs[1:-1])))
