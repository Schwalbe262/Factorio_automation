import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from factorio_agent import parallel_oil as oil


class OilTests(unittest.TestCase):
    def test_underground_well_crossing_rotates_and_keeps_both_turns_clear(self):
        start = (0.5, 0.5)
        for dx, dy in oil.VECTORS.values():
            end = (start[0] + 11 * dx, start[1] + 11 * dy)
            barrier = {(start[0] + 5 * dx + k * dy, start[1] + 5 * dy + k * dx) for k in range(-3, 4)}
            self.assertFalse(list(oil._crossings(start, end, barrier, [], 8)))
            options = list(oil._crossings(start, end, barrier, [], 9))
            self.assertEqual(len(options), 2)
            for pipes, pairs in options:
                self.assertEqual(oil.xy(pipes[0]), start)
                self.assertEqual(pipes[-1]["name"], "pipe")
                self.assertEqual([pair["span"] for pair in pairs], [9])
                self.assertFalse(barrier.intersection(map(oil.xy, pipes)))
                self.assertEqual(sum(p["name"] == "pipe-to-ground" for p in pipes), 2)
            mouths = {tuple(p[0]["first"]) for _, p in options}
            self.assertFalse(list(oil._crossings(start, end, barrier | mouths, [], 9)))
            self.assertFalse(list(oil._crossings(start, end, barrier, [[[-1, -1], [1, 1]]], 9)))

    def test_both_mouths_must_pass_native_verification(self):
        pipes, pairs = next(oil._crossings((0.5, 0.5), (1.5, 9.5), set(), [], 10))
        state = dict(
            plan=dict(entities=pipes, underground_pairs=pairs), taps=[dict(pipe=dict(x=1.5, y=9.5), unit=22)], span=10
        )
        game = Mock()
        game.query.return_value = dict(ok=False)
        bound = {oil.pet._key(q): i + 1 for i, q in enumerate(pipes)}
        self.assertFalse(oil.valid(game, state, bound))
        self.assertIn(
            oil.pet._payload(
                dict(nodes=[dict(q, unit=bound[oil.pet._key(q)]) for q in pipes], tap=state["taps"][0], complete=True)
            ),
            game.query.call_args.args[0],
        )
        foreign = dict(pipes[1], position=dict(x=2.5, y=pairs[0]["first"][1]))
        self.assertFalse(oil._isolated(dict(entities=[foreign]), state))

    def test_native_blue_wait_can_request_another_well_but_not_for_missing_water(self):
        from factorio_agent.science_engine_supply import native_science_turn

        with tempfile.TemporaryDirectory() as td:
            ex = SimpleNamespace(site=Mock(), game=Mock(), builder=Mock(), catalog=SimpleNamespace())
            ex.game.cfg.runtime_dir = Path(td)
            ex.site.parallel_oil.return_value = None
            refinery = dict(
                name="oil-refinery", recipe="advanced-oil-processing", status_name="fluid_ingredient_shortage"
            )
            obs = dict(
                tick=600,
                research="rocket-silo",
                entities=[refinery],
                launch=dict(status="succeeded", baseline=0, ordered=True, platform_hub_valid=True, rockets_launched=1),
            )
            wait = dict(status="waiting")
            self.assertIs(native_science_turn(ex, obs, wait), wait)
            ex.site.parallel_oil.assert_not_called()
            refinery["fluids"] = {"water": 200, "crude-oil": 60}
            obs["tick"] += 300
            busy = dict(type="build")
            self.assertIs(native_science_turn(ex, obs, busy), busy)
            ex.site.parallel_oil.assert_not_called()
            self.assertIs(native_science_turn(ex, obs, wait), wait)
            ex.site.parallel_oil.assert_called_once()

    def test_shortage_only_paid_trunk_before_pump_and_live_proof(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ident = dict(world_id="w", catalog_fingerprint="c")
            board = root / "pcb-board.json"
            board.write_text(json.dumps(dict(ident, blocks={})))
            pipe = dict(name="pipe", position=dict(x=1.5, y=0.5))
            pump = dict(name="pumpjack", position=dict(x=3.5, y=1.5), direction=0)
            tap = dict(pipe=dict(x=0.5, y=0.5), unit=1)
            state = dict(ident, taps=[tap], plan=dict(entities=[pipe, pump]), bindings={})
            ex = SimpleNamespace(site=Mock(), game=Mock(), catalog=SimpleNamespace(fingerprint="c"), builder=Mock())
            ex.site.parallel_oil.return_value = state
            ex.game.cfg.runtime_dir = root
            ex.game.query.return_value = dict(ok=True)
            ex.builder.ensure_plan.return_value = dict(type="build")
            obs = dict(
                world_id="w",
                tick=1,
                research="rocket-silo",
                entities=[dict(name="pipe", position=tap["pipe"], unit_number=1)],
            )

            def step():
                obs["tick"] += 300
                return oil.grow(ex, obs)

            self.assertIsNone(step())
            ex.site.parallel_oil.assert_not_called()
            obs["entities"].append(
                dict(name="chemical-plant", recipe="plastic-bar", status_name="fluid_ingredient_shortage")
            )
            self.assertEqual(step()["type"], "build")
            self.assertEqual(ex.builder.ensure_plan.call_args.args[1]["entities"], [pipe])
            self.assertEqual(json.loads(board.read_text())["blocks"][oil.NAME], state["plan"])
            obs["entities"].append(dict(pipe, unit_number=2, fluids={"water": 1}))
            self.assertIsNone(step())
            obs["entities"][-1]["fluids"] = {}
            self.assertEqual(step()["type"], "build")
            self.assertEqual(ex.builder.ensure_plan.call_args.args[1]["entities"], [pipe, pump])
            obs["entities"].append(dict(pump, unit_number=3))
            path = root / "parallel-oil.json"
            ex.game.query.return_value = dict(ok=False)
            self.assertIsNone(step())
            self.assertFalse(json.loads(path.read_text())["complete"])
            ex.game.query.return_value = dict(ok=True)
            self.assertIsNone(step())
            self.assertTrue(json.loads(path.read_text())["complete"])
