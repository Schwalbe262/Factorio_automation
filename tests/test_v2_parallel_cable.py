import unittest
from unittest.mock import Mock, patch

from factorio_agent import parallel_cable as pc
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.parallel_density import _pins
from factorio_agent.transport import xy


class CableTests(unittest.TestCase):
    def setUp(self):
        self.sub = [entity(pc.MACHINE, 0.5, y, recipe=pc.WIRE) for y in (4.5, 0.5)] + [
            entity(pc.POLE, 0.5, -1.5),
            entity("fast-inserter", 2.5, 0.5, 12),
            *(entity(pc.BELT, -2.5, 0.5 - i, 0) for i in range(-6, 3)),
        ]
        self.main = [entity("assembling-machine-1", 7.5, 0.5 - i, recipe=pc.GREEN) for i in (5, 9, 13, 17)]
        self.main.extend(entity(pc.BELT, 3.5, 0.5 - i, 0) for i in range(3, 20))
        port = dict(item="copper-plate", position=self.sub[4]["position"])
        self.line = dict(
            sub=dict(entities=self.sub, growth=dict(direction=0), ports=[port]),
            main=dict(entities=self.main, growth=dict(direction=0)),
        )
        self.builder = FactoryBuilder.__new__(FactoryBuilder)
        self.obs = dict(world_id="w", entities=[dict(q, unit_number=i + 1) for i, q in enumerate(self.sub + self.main)])

    def test_rotation_and_both_feed_endpoints(self):
        for _ in range(4):
            plan = pc.layout(self.line, 2)
            self.assertEqual(plan["required_items"][pc.MACHINE], 2)
            self.assertEqual(plan["required_items"]["fast-inserter"], 6)
            self.assertEqual(len(self.builder._occupied_by_plan(plan["entities"])), len(plan["entities"]) + 16)
            old = {xy(q) for q in self.sub + self.main if q["name"] == pc.BELT}
            new = {xy(q) for q in plan["entities"] if q["name"] == pc.BELT}
            for q in plan["entities"]:
                if q["name"] != "fast-inserter":
                    continue
                x, y = xy(q)
                dx, dy = pc.VECTORS[q["direction"]]
                self.assertTrue((x + dx, y + dy) in new or (x - dx, y - dy) in old)
            for q in self.sub + self.main:
                x, y = xy(q)
                q["position"].update(x=-y, y=x)
                q["direction"] = (q["direction"] + 4) % 16
            for section in self.line.values():
                section["growth"]["direction"] = (section["growth"]["direction"] + 4) % 16

    @patch("factorio_agent.parallel_density.preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_reservation_reduces_count_and_missing_feed_blocks(self, check):
        board = dict(
            blocks={
                pc.OWNER: dict(entities=self.main + self.sub),
                "reserved": dict(reserved_area=[[-2, -19], [2, -16]]),
            }
        )

        def prepare():
            return pc.prepare(None, self.builder, self.obs, board, dict(line=self.line))

        plan = prepare()
        self.assertEqual(plan["count"], 1)
        live = {pc._key(e): e for e in self.obs["entities"]}
        self.assertEqual(_pins(plan, live), plan["interface_units"])
        live[pc._key(plan["interfaces"][0])]["unit_number"] = 500
        self.assertNotEqual(_pins(plan, live), plan["interface_units"])
        self.obs["entities"][len(self.sub) - 1]["direction"] = 8
        self.assertIsNone(prepare())

    def test_build_ahead_for_the_connected_processor_without_waiting_for_starvation(self):
        unit = "processing-unit"
        self.line["sub"]["rated_per_minute"] = 360
        plan = dict(entities=[entity(pc.MACHINE, 40.5, 0.5, recipe=unit)])
        board = dict(blocks={"production_row_" + unit: plan})
        processor = dict(
            world_id="w",
            catalog_fingerprint="c",
            plan=plan,
            phase="build",
            requested_rate=6,
            sources=[dict(item=pc.GREEN, kind="board_port", block=pc.OWNER)],
        )
        rows = Mock()
        rows.state.return_value = processor
        rows.catalog.fingerprint = "c"
        rows.catalog.recipes = {
            unit: dict(ingredients=[dict(name=pc.GREEN, amount=20)]),
            pc.GREEN: dict(ingredients=[dict(name=pc.WIRE, amount=3)]),
        }
        live = {pc._key(e): dict(e, status_name="working", products_finished=1) for e in self.obs["entities"]}

        def needed():
            return pc._needs_wire(rows, self.obs, board, self.line, live)

        self.assertTrue(needed())
        for target, changes in (
            (processor, dict(requested_rate=4.5)),
            (processor, dict(world_id="old")),
            (processor, dict(catalog_fingerprint="other")),
            (processor, dict(refit=True)),
            (processor, dict(sources=[])),
            (board, dict(blocks={})),
            (self.obs, dict(power_growth=dict(grow=True))),
            (live[pc._key(self.sub[1])], dict(status_name="item_ingredient_shortage")),
        ):
            with self.subTest(changes=changes), patch.dict(target, changes):
                self.assertFalse(needed())
        processor.clear()
        machine = live[pc._key(self.main[0])]
        machine.update(status_name="item_ingredient_shortage", inventory={"iron-plate": 1})
        self.assertTrue(needed())
        machine["recipe"] = "engine-unit"
        self.assertFalse(needed())

    def test_rejects_non_copper_input(self):
        first = self.sub.pop(4)
        self.assertIsNone(pc.layout(self.line, 2))
        self.sub.insert(4, first)
        self.line["sub"]["ports"][0]["item"] = "iron-plate"
        self.assertIsNone(pc.layout(self.line, 2))

    def test_new_wire_machines_receive_paid_copper_even_with_busy_original(self):
        plan = pc.layout(self.line, 2)
        live = {
            pc._key(q): dict(
                q,
                unit_number=i + 1,
                electric_network_connected=True,
                status_name="item_ingredient_shortage",
                inventory={"iron-plate": 10} if q.get("recipe") == pc.GREEN else {},
            )
            for i, q in enumerate(plan["entities"] + plan["interfaces"])
        }
        original = live[pc._key(plan["interfaces"][0])]
        original.update(status_name="full_output", inventory={"copper-cable": 12})
        state = dict(bindings={k: v["unit_number"] for k, v in live.items()})
        obs = dict(world_id="w", inventory={"copper-plate": 70})
        action = pc.feed(None, obs, plan, state, live)
        self.assertEqual((action["type"], action["item"], action["count"]), ("insert", "copper-plate", 50))
        self.assertNotEqual(action["unit_number"], original["unit_number"])
        live[pc._key(plan["entities"][0])]["unit_number"] = 999
        self.assertIsNone(pc.feed(None, obs, plan, state, live))
