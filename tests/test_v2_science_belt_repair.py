import unittest
from factorio_agent.science_belt_repair import _missing, MIX
from factorio_agent.board import entity
from factorio_agent.transport import xy


class ScienceRepair(unittest.TestCase):
    def test_lab_repair_needs_original_join_survivor_and_free_published_stage(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock, patch
        from pathlib import Path
        from factorio_agent.science_belt_repair import _lab_repair

        lost = entity("lab", 0.5, 0.5)
        survivor = entity("lab", 4.5, 0.5)
        deferred = entity("lab", 8.5, 0.5)
        join = dict(entity("transport-belt", 6.5, -2.5, 12), unit_number=5)
        live = {xy(join): join, xy(survivor): dict(survivor, unit_number=12)}
        labs = dict(entities=[lost, survivor, deferred, join])
        board = {"laboratories": labs}
        state = dict(labs=labs, plan=labs)
        green = dict(world_id="w", catalog_fingerprint="c", lab_join=join, commissioned_lab_units=[11, 12])
        builder = Mock()
        builder._occupied_by_plan.side_effect = lambda rows: {xy(q) for q in rows}
        builder.ensure_plan.return_value = dict(type="build")
        science = NS(state=state, path=Path("science.json"), builder=builder, game=Mock())
        ex = NS(
            science=science,
            green=NS(state=green),
            blue=NS(state={}),
            catalog=NS(fingerprint="c"),
            production_rows=NS(_board=lambda obs: dict(blocks=board)),
        )
        obs = dict(world_id="w")
        with (
            patch("factorio_agent.science_growth.build_plan", return_value=dict(entities=[lost, survivor, join])),
            patch("factorio_agent.science_growth.built_labs", return_value=[lost, survivor]),
            patch("factorio_agent.science_belt_repair.released_tiles", return_value=set()) as released,
            patch("factorio_agent.science_belt_repair.preflight", return_value=dict(ok=True)) as check,
        ):
            self.assertEqual(_lab_repair(ex, obs, live), dict(type="build"))
            self.assertEqual(builder.ensure_plan.call_args.args[1]["entities"], [lost])
            check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground")
            builder._recover_ground_items.return_value = dict(type="take", item="automation-science-pack")
            self.assertEqual(_lab_repair(ex, obs, live)["type"], "take")
            self.assertIsNone(_lab_repair(ex, obs, {xy(join): join}))
            self.assertIsNone(_lab_repair(ex, obs, {**live, xy(join): dict(join, unit_number=6)}))
            board["other"] = dict(entities=[lost])
            self.assertIsNone(_lab_repair(ex, obs, live))
            del board["other"]
            released.return_value = {xy(lost)}
            self.assertIsNone(_lab_repair(ex, obs, live))
            released.return_value = set()
            ex.blue.state = {"phase": "verified"}
            self.assertIsNone(_lab_repair(ex, obs, live))
            builder.ensure_plan.assert_called_once()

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

    def test_direct_plate_rejoins_only_published_standing_exit(self):
        from factorio_agent.science_belt_repair import _direct_row

        plate = "iron-plate"
        belt = "transport-belt"
        start, gap, port = [entity(belt, x + 0.5, 0.5, 4) for x in (0, 1, 5)]
        entry, outlet = [
            dict(entity("underground-belt", x + 0.5, 0.5, 4), belt_to_ground_type=t)
            for x, t in ((2, "input"), (4, "output"))
        ]
        pair = dict(input=list(xy(entry)), output=list(xy(outlet)), direction=4, span=2)
        machine = entity("assembling-machine-1", 6.5, 3.5, recipe="automation-science-pack")
        core = dict(
            form="direct",
            entities=[port, machine],
            ports=[dict(position=port["position"], item=plate, direction="input")],
        )
        c = dict(owner="automation_science", source=start["position"], destination=port["position"], item=plate)
        state = dict(science=core, connections=[c], plan=dict(underground_pairs=[pair]))
        built = [start, gap, entry, outlet, port, machine]
        end = dict(outlet, unit_number=9, max_underground_distance=5)
        live = {
            xy(start): dict(start, belt_inventory={plate: 4}),
            xy(machine): dict(machine, products_finished=1),
            xy(port): port,
            xy(outlet): end,
            (3.5, 0.5): entity(belt, 3.5, 0.5, 8),
        }
        self.assertEqual(_direct_row(state, built, live), [])
        self.assertEqual(_direct_row(state, built, live, [c]), [entry, gap])
        for change in (
            dict(underground_neighbour=dict(unit_number=4)),
            dict(direction=8),
            dict(belt_inventory={"coal": 2}),
            dict(max_underground_distance=1),
        ):
            live[xy(outlet)] = dict(end, **change)
            self.assertEqual(_direct_row(state, built, live, [c]), [])
        live[xy(outlet)] = end
        live[(3.5, 0.5)] = entity("underground-belt", 3.5, 0.5, 4)
        self.assertEqual(_direct_row(state, built, live, [c]), [])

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
