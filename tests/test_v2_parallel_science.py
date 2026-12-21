import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factorio_agent import parallel_science as row
from factorio_agent.core.deterministic_builder import FactoryBuilder
from factorio_agent.transport import xy


class ParallelScienceTests(unittest.TestCase):
    def test_engine_extension_after_parallel_output_uses_free_slots_and_resumes(self):
        machine = dict(
            name=row.MACHINE,
            position=dict(x=1, y=2),
            recipe=row.PACK,
            unit_number=7,
            products_finished=1,
            electric_network_connected=True,
        )
        self.obs["entities"].append(machine)
        meta = dict(world_id="w", catalog_fingerprint="f")
        state = dict(
            meta,
            phase="verified",
            key="engine-unit",
            item="engine-unit",
            requested_rate=6,
            line=dict(main=dict(count=2, rated_per_minute=6, growth=dict(remaining_slots=2))),
        )
        rows = SimpleNamespace(root=self.root, state=lambda k: state, step=Mock(return_value=dict(type="build")))
        ex = SimpleNamespace(
            production_rows=rows, blue=SimpleNamespace(state=self.blue), catalog=SimpleNamespace(fingerprint="f")
        )
        ex.catalog.recipes = {row.PACK: dict(energy=24, ingredients=[dict(name="engine-unit", amount=2)])}
        ex.catalog.entities = {row.MACHINE: dict(crafting_speed=0.75), "assembling-machine-1": dict(crafting_speed=0.5)}
        self.assertIsNone(row.grow_engines(ex, self.obs))
        path = self.root / "parallel-science.json"
        path.write_text(json.dumps(dict(meta, bindings={row._key(machine): 7})))
        self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
        rows.step.assert_called_once_with(self.obs, dict(item="engine-unit", rate_per_minute=12))
        machine["unit_number"] = 8
        self.assertIsNone(row.grow_engines(ex, self.obs))
        machine["unit_number"] = 7
        state["line"]["main"]["growth"]["remaining_slots"] = 1
        self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
        self.assertEqual(rows.step.call_args.args[1]["rate_per_minute"], 9)
        state["line"]["main"]["growth"]["remaining_slots"] = 6
        self.blue["commissioning_proof"] = dict(science_units=[10, 11, 12, 13])
        originals = [dict(machine, name="assembling-machine-1", unit_number=i) for i in range(10, 14)]
        self.obs["entities"].extend(originals)
        machine["status_name"] = "full_output"
        self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
        self.assertEqual(rows.step.call_args.args[1]["rate_per_minute"], 12.5)
        for e in originals:
            e["name"] = row.MACHINE
        machine["status_name"] = "working"
        self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
        self.assertEqual(rows.step.call_args.args[1]["rate_per_minute"], 23.4375)
        state["line"]["main"].update(
            count=4, rated_per_minute=12, machine="assembling-machine-1", growth=dict(remaining_slots=0)
        )
        state.update(requested_rate=12, extended=2)
        rows.save = Mock()
        with patch("factorio_agent.row_refit.stock_engine_upgrade", return_value={"rate": 18}) as upgrade:
            self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
            upgrade.assert_called_once_with(rows, self.obs, state, 18.75)
            rows.save.assert_called_once_with("engine-unit", state)
        self.obs["research"] = None
        self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
        self.assertEqual(rows.step.call_args.args[1]["rate_per_minute"], 18)
        state.pop("refit")
        self.obs["research"] = None
        state.update(phase="build", extended=2, requested_rate=12)
        self.assertEqual(row.grow_engines(ex, self.obs)["type"], "build")
        state["phase"] = "verified"
        self.assertIsNone(row.grow_engines(ex, self.obs))
        self.obs["research"] = "blue"
        state["requested_rate"] = 24
        self.assertIsNone(row.grow_engines(ex, self.obs))
        state.update(phase="build", world_id="other")
        self.assertIsNone(row.grow_engines(ex, self.obs))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.geometry = FactoryBuilder.__new__(FactoryBuilder)
        self.x, self.y = -0.5, 25.5
        headers = {row._key(e): e for c in row._patterns() for e in row._interfaces(self.x, self.y, c)}
        self.obs = dict(
            world_id="w",
            tick=2000,
            research="blue",
            enabled_recipes={row.MACHINE: True},
            entities=[dict(e, unit_number=i) for i, e in enumerate(headers.values(), 1)],
        )
        self.blue = dict(
            world_id="w",
            phase="verified",
            catalog_fingerprint="f",
            core=dict(
                layout_policy="blue-science-three-item-headers-v1", anchor=dict(x=self.x, y=self.y), machines=[{}] * 4
            ),
            bindings={row._key(e): e["unit_number"] for e in self.obs["entities"]},
        )
        self.board = dict(blocks={row.OWNER: dict(entities=list(headers.values()))})

    def prepare(self):
        return row.prepare(None, self.geometry, self.obs, self.blue, self.board)

    @patch.object(row, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_end_machine_requires_all_three_live_headers_and_free_space(self, check):
        template = row.tail_layout(self.x, self.y)
        self.obs["entities"] = [dict(q, unit_number=i) for i, q in enumerate(template["interfaces"], 1)]
        self.board["blocks"][row.OWNER]["entities"] = template["interfaces"]
        self.blue["bindings"] = {row._key(q): q["unit_number"] for q in self.obs["entities"]}

        def locate():
            return row.prepare(None, self.geometry, self.obs, self.blue, self.board, tail=True)

        plan = locate()
        poles = [xy(e) for e in plan["entities"] if e["name"] == "small-electric-pole"]
        for e in plan["entities"]:
            if "inserter" in e["name"]:
                x, y = xy(e)
                self.assertTrue(any(max(abs(x - i), abs(y - j)) <= 2 for i, j in poles + [(self.x + 23, self.y + 8)]))
        self.assertEqual(plan["required_items"][row.MACHINE], 1)
        self.assertEqual(len(self.geometry._occupied_by_plan(plan["entities"])), len(plan["entities"]) + 8)
        self.obs["entities"].append(plan["entities"][0])
        self.assertIsNone(locate())
        self.obs["entities"].pop()
        self.obs["entities"][2]["unit_number"] += 100
        self.assertIsNone(locate())
        check.assert_called_once()

    @patch.object(row, "preflight")
    def test_reject_turret_slot_but_retain_all_original_feeds_and_exit(self, check):
        check.side_effect = [
            dict(ok=False, position=dict(x=self.x + 9, y=self.y - 1)),
            dict(ok=True, clear_obstacles=[]),
        ]
        plan = self.prepare()
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["required_items"][row.MACHINE], 4)
        self.assertEqual(plan["required_items"]["underground-belt"], 4)
        self.assertNotIn((self.x + 9, self.y - 1), [xy(e) for e in plan["entities"] if e["name"] == row.MACHINE])
        cells = self.geometry._occupied_by_plan(plan["entities"])
        self.assertEqual(len(cells), len(plan["entities"]) + 4 * 8)
        self.assertFalse(cells & {xy(e) for e in self.obs["entities"]})
        self.assertEqual(len(plan["interfaces"]), 9)
        self.assertEqual(xy(plan["interfaces"][0]), (self.x - 4, self.y + 9))

    @patch.object(row, "preflight")
    def test_no_claim_on_missing_or_replaced_outlet_or_sibling_reservation(self, check):
        outlet = self.obs["entities"][0]
        outlet["unit_number"] += 200
        self.assertIsNone(self.prepare())
        outlet["unit_number"] -= 200
        self.board["blocks"]["existing"] = dict(reserved_area=[[-6, 20], [25, 26]], entities=[])
        self.assertIsNone(self.prepare())
        check.assert_not_called()

    @patch.object(row, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_restart_uses_published_plan_and_fails_closed_on_changed_unit(self, check):
        plan = self.prepare()
        ex = SimpleNamespace(
            blue=SimpleNamespace(state=self.blue),
            site=Mock(),
            builder=Mock(),
            production_rows=Mock(root=self.root),
            catalog=SimpleNamespace(fingerprint="f", technologies={"blue": dict(ingredients=[dict(name=row.PACK)])}),
        )
        ex.site.parallel_science.return_value = plan
        ex.production_rows._board.return_value = self.board
        ex.builder.ensure_plan.return_value = dict(type="build_many")
        self.assertEqual(row.grow(ex, self.obs)["type"], "build_many")
        published = json.loads((self.root / "pcb-board.json").read_text())
        self.assertEqual(published["blocks"][row.NAME], plan)
        self.obs["entities"].append(dict(plan["entities"][0], unit_number=555))
        self.obs["tick"] += 600
        self.assertEqual(row.grow(ex, self.obs)["type"], "build_many")
        self.obs["entities"][-1]["unit_number"] = 556
        self.obs["tick"] += 600
        self.assertIsNone(row.grow(ex, self.obs))
        ex.site.parallel_science.assert_called_once()

    @patch.object(row, "grow", side_effect=[None, {"type": "build"}])
    def test_only_research_job_can_extend_a_constrained_blue_row(self, science):
        ex = SimpleNamespace()
        self.assertEqual(row.expand(ex, {}, feed_pipe=None), {"type": "build"})
        self.assertEqual(science.call_count, 2)
        self.assertEqual(science.call_args_list[0].kwargs, {})
        self.assertEqual(science.call_args_list[1].kwargs, {"tail": True})

    @patch("factorio_agent.gas_link_build.build", return_value={"type": "pipe"})
    @patch.object(row, "grow", return_value={"type": "science"})
    def test_alternate_while_leaving_refill_turn(self, science, pipe):
        ex = SimpleNamespace()
        self.assertEqual(
            [row.expand(ex, {}, feed_pipe=None) for _ in range(3)], [{"type": "science"}, {"type": "pipe"}, None]
        )
