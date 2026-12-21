"""Pumped branch geometry, staged resumption and strict refinery ownership."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from factorio_agent import pumped_well as pw
from factorio_agent.board import entity


class WellTests(TestCase):
    def test_bend_around_reserved_blocks_with_straight_pump_outlet(self):
        for d, (dx, dy) in pw.VECTORS.items():
            tap = entity("pipe", 12 * dx, 12 * dy)
            blocked = {(4 * dx, 4 * dy), pw.xy(tap)}
            area = [[7 * dx - 1, 7 * dy - 1], [7 * dx + 1, 7 * dy + 1]]
            _, pipes, pump, _ = next(pw._routes((0, 0), [tap], blocked, [area], d))
            path = [pw.xy(q) for q in pipes]
            self.assertFalse(set(path) & blocked)
            self.assertFalse(any(area[0][0] <= x < area[1][0] and area[0][1] <= y < area[1][1] for x, y in path))
            self.assertEqual(path[0], (0, 0))
            self.assertTrue(all(abs(x - a) + abs(y - b) == 1 for (x, y), (a, b) in zip(path, path[1:])))
            u, v = pw.VECTORS[pump["direction"]]
            self.assertEqual(path[-1], (12 * dx - 3 * u, 12 * dy - 3 * v))
            self.assertEqual(pw.xy(pump), (12 * dx - 1.5 * u, 12 * dy - 1.5 * v))
        self.assertFalse(list(pw._routes((0, 0), [entity("pipe", 37, 0)], set(), [], 4)))

    def test_crude_shortage_can_expand_before_silo_research(self):
        self.obs["technologies"] = {}
        self.obs["entities"].extend(
            [
                dict(recipe="basic-oil-processing", fluids={}),
                dict(recipe="plastic-bar", status_name="fluid_ingredient_shortage"),
            ]
        )
        pw.pet._atomic_json(self.root / "parallel-oil.json", dict(world_id="w", catalog_fingerprint="c", complete=True))
        (self.root / pw.FILE).unlink()
        self.ex.site.pumped_well.return_value = self.state
        self.assertEqual(self.step(), {"type": "place"})
        self.ex.site.pumped_well.assert_called_once()

    def test_direction_and_extent(self):
        for d, (dx, dy) in pw.VECTORS.items():
            pipes, pump, _ = pw._branch((0, 0), (11 * dx, 11 * dy), d)
            self.assertEqual(len(pipes), 9)
            self.assertEqual(pw.xy(pump), (9.5 * dx, 9.5 * dy))
            self.assertEqual(pump["direction"], d)
            for end in [(11 * dx + dy, 11 * dy + dx), (-10 * dx, -10 * dy), (3 * dx, 3 * dy), (25 * dx, 25 * dy)]:
                self.assertIsNone(pw._branch((0, 0), end, d))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        tag = dict(world_id="w", catalog_fingerprint="c")
        tap = entity("pipe", 0.5, 0.5)
        self.obs = dict(
            tag,
            tick=10,
            technologies={"rocket-silo": True},
            enabled_recipes={"pump": True},
            entities=[dict(tap, unit_number=5)],
        )
        self.ex = Mock(next_pumped_well=0, catalog=SimpleNamespace(fingerprint="c"))
        self.ex.game.cfg.runtime_dir = self.root
        self.ex.game.query.return_value = {"ok": True}
        self.ex.builder.ensure_plan.return_value = {"type": "place"}
        self.nodes = [entity("pumpjack", 5.5, 1.5), entity("pipe", 3.5, 0.5), entity("pump", 2, 0.5)]
        self.state = dict(tag, plan=dict(entities=self.nodes), bindings={}, taps=[dict(pipe=tap["position"], unit=5)])
        pw.pet._atomic_json(self.root / pw.FILE, self.state)
        pw.pet._atomic_json(
            self.root / "basic-petroleum.json",
            dict(
                tag,
                phase="verified",
                plan={},
                defense_scope_id="d",
                route=dict(entities=[tap]),
                bindings={pw.pet._key(tap): 5},
            ),
        )
        pw.pet._atomic_json(
            self.root / "pcb-board.json", dict(tag, blocks=dict(basic_petroleum=dict(defense_scope_id="d")))
        )

    def step(self):
        self.obs["tick"] += 300
        return pw.grow(self.ex, self.obs)

    def test_resume_and_witness(self):
        for i in (1, 0, 2):
            self.assertEqual(self.step(), {"type": "place"})
            stage = self.ex.builder.ensure_plan.call_args.args[1]["entities"]
            self.assertIn(self.nodes[i], stage)
            if i != 2:
                self.assertNotIn(self.nodes[2], stage)
            self.obs["entities"].append(dict(self.nodes[i], unit_number=10 + i))
        self.assertIsNone(self.step())
        args = dict(nodes=self.obs["entities"][:1], edges=[])
        pw.include_peer(self.ex.game, self.root, self.obs, self.ex.catalog, args)
        self.assertEqual(args["well_pump"]["unit_number"], 12)
        self.assertEqual(len(args["edges"]), 1)
        self.obs["entities"][-1]["unit_number"] = 99
        pw.include_peer(self.ex.game, self.root, self.obs, self.ex.catalog, args)
        self.assertEqual(len(args["edges"]), 1)

    def test_tap_and_native_failure(self):
        self.ex.game.query.return_value = {"ok": False}
        self.assertIsNone(self.step())
        self.ex.game.query.return_value = {"ok": True}
        self.obs["entities"][0]["unit_number"] = 44
        self.assertIsNone(self.step())
        self.ex.builder.ensure_plan.assert_not_called()
        self.assertNotIn(pw.NAME, pw._read(self.root / "pcb-board.json")["blocks"])
