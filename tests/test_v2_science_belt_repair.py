import unittest
from factorio_agent.science_belt_repair import _missing, MIX
from factorio_agent.board import entity
from factorio_agent.transport import xy


class ScienceRepair(unittest.TestCase):
    def test_direct_row_recovers_paid_stage_and_turn_from_live_plate_source(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock, patch
        from pathlib import Path
        from factorio_agent.science_belt_repair import _direct_row, _restore_direct

        belt = "transport-belt"
        pack = "automation-science-pack"
        plate = "iron-plate"
        start, turn, port = [entity(belt, x, y, d) for x, y, d in ((0.5, 0.5, 4), (1.5, 0.5, 8), (1.5, 1.5, 4))]
        machine = entity("assembling-machine-1", 6.5, 3.5, recipe=pack)
        deferred = entity("assembling-machine-1", 10.5, 3.5, recipe=pack)
        arm = entity("inserter", 6.5, 1.5, 0)
        core = dict(
            form="direct",
            entities=[port, machine, arm, deferred],
            ports=[dict(position=port["position"], item=plate, direction="input")],
        )
        c = dict(owner="automation_science", source=start["position"], destination=port["position"], item=plate)
        state = dict(science=core, connections=[c])
        built = [port, machine, arm, start, turn]
        live = {xy(start): dict(start, belt_inventory={plate: 3}), xy(machine): dict(machine, products_finished=2)}
        self.assertEqual(_direct_row(state, built, live), [port, arm, turn])
        live[xy(start)]["belt_inventory"] = {"coal": 4}
        self.assertEqual(_direct_row(state, built, live), [port, arm])
        live[xy(start)]["belt_inventory"] = {plate: 4}
        builder = Mock()
        builder._occupied_by_plan.side_effect = lambda rows: {xy(q) for q in rows}
        builder.ensure_plan.return_value = dict(type="build")
        ex = NS(science=NS(state=state, builder=builder, path=Path("red.json")))
        obs = dict(world_id="w", tick=400)
        with patch("factorio_agent.science_belt_repair.released_tiles", return_value={xy(arm)}):
            action = _restore_direct(ex, obs, live, built, {"other": dict(entities=[turn])})
        self.assertEqual(action["type"], "build")
        self.assertEqual(builder.ensure_plan.call_args.args[1]["entities"], [port])
        live[xy(machine)]["products_finished"] = 0
        self.assertEqual(_direct_row(state, built, live), [])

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
