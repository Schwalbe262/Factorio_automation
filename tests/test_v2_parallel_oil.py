import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from factorio_agent import parallel_oil as oil


class OilTests(unittest.TestCase):
    def test_repair_before_research_can_start_without_opening_a_new_site(self):
        ex = SimpleNamespace(game=SimpleNamespace(cfg=SimpleNamespace(runtime_dir=".")), site=Mock())
        with patch.object(oil, "_read", return_value={}) as read, patch.object(oil, "_restore_branch") as restore:
            self.assertIsNone(oil.grow(ex, dict(tick=1, research=None)))
            ex.site.parallel_oil.assert_not_called()
            read.return_value = dict(complete=True)
            obs = dict(tick=301, research=None)
            self.assertIs(oil.grow(ex, obs), restore.return_value)
            restore.assert_called_once_with(ex, obs, Path("parallel-oil.json"), read.return_value)

    def test_lost_well_needs_mining_annotation_and_paid_trunk_before_pump(self):
        ex = SimpleNamespace(
            game=Mock(), builder=Mock(), production_rows=Mock(), catalog=SimpleNamespace(fingerprint="c")
        )
        tap = dict(name="pipe", position=dict(x=0.5, y=0.5))
        pipe = dict(name="pipe", position=dict(x=1.5, y=0.5))
        pole = dict(name="small-electric-pole", position=dict(x=1.5, y=2.5))
        well = dict(name="pumpjack", position=dict(x=3.5, y=1.5), direction=12)
        plan = dict(entities=[pipe, pole, well])
        meta = dict(world_id="w", catalog_fingerprint="c")
        obs = dict(world_id="w", tick=33, entities=[dict(tap, unit_number=11)])
        state = dict(
            **meta,
            complete=True,
            plan=plan,
            taps=[dict(owner="oil_gathering", pipe=tap["position"], unit=11)],
            bindings={oil.pet._key(q): i for i, q in enumerate(plan["entities"], 20)},
        )
        owner = dict(**meta, phase="verified", bindings={oil.pet._key(tap): 11})
        ex.production_rows._board.return_value = dict(blocks={oil.NAME: plan, "oil_gathering": dict(entities=[tap])})
        ex.builder.ensure_plan.return_value = dict(type="build")

        def repair():
            return oil._restore_branch(ex, obs, Path("parallel-oil.json"), state)

        with (
            patch.object(oil, "_read", return_value=owner),
            patch.object(oil.pet, "_atomic_json") as save,
            patch.object(oil, "preflight", return_value=dict(ok=True)),
            patch("factorio_agent.plant_recovery.paid_builds", return_value={}) as paid,
        ):
            self.assertIsNone(repair())
            well.update(mining_resource=oil.OIL, mining_footprint=[[2, 0], [5, 3]])
            self.assertEqual(repair(), dict(type="build"))
            ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=[pipe, pole]))
            obs["entities"].extend([dict(pipe, unit_number=30), dict(pole, unit_number=31)])
            self.assertIsNone(repair())
            save.assert_not_called()
            paid.return_value = {i: dict(intent="a", result="b", tick=32) for i in (30, 31)}
            self.assertEqual(repair(), dict(type="build"))
            ex.builder.ensure_plan.assert_called_with(obs, dict(ok=True, entities=[well]))
            obs["entities"].append(dict(well, unit_number=32))
            paid.return_value = {32: dict(intent="c", result="d", tick=33)}
            self.assertIsNone(repair())
            self.assertEqual(state["bindings"][oil.pet._key(well)], 32)

    def test_reconnect_only_published_pipe_after_paid_tap_repair(self):
        ex = SimpleNamespace(
            game=Mock(), builder=Mock(), production_rows=Mock(), catalog=SimpleNamespace(fingerprint="c")
        )
        tap = dict(name="pipe", position=dict(x=0.5, y=0.5))
        pipe = dict(name="pipe", position=dict(x=1.5, y=0.5))
        plan = dict(entities=[pipe])
        meta = dict(world_id="w", catalog_fingerprint="c")
        obs = dict(world_id="w", tick=33, entities=[dict(tap, unit_number=11)])
        state = dict(
            **meta,
            complete=True,
            plan=plan,
            taps=[dict(owner="oil_gathering", pipe=tap["position"], unit=10)],
            bindings={oil.pet._key(pipe): 20},
        )
        owner = dict(**meta, phase="verified", bindings={oil.pet._key(tap): 11})
        ex.production_rows._board.return_value = dict(blocks={oil.NAME: plan, "oil_gathering": dict(entities=[tap])})
        ex.builder.ensure_plan.return_value = dict(type="build")
        path = Path("parallel-oil.json")
        with (
            patch.object(oil, "valid", return_value=True),
            patch.object(oil, "preflight", return_value={"ok": True}),
            patch.object(oil, "_read", return_value=owner),
        ):
            self.assertIsNone(oil._restore_branch(ex, obs, path, state))
            owner["plant_repair_history"] = [
                dict(key=oil.pet._key(tap), old_unit=10, unit_number=11, intent="x", result="r", tick=10)
            ]
            self.assertEqual(oil._restore_branch(ex, obs, path, state), dict(type="build"))
            ex.builder.ensure_plan.assert_called_once_with(obs, dict(ok=True, entities=[pipe]))
            self.assertEqual(state["taps"][0]["unit"], 10)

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

    def test_fuel_branch_keeps_prior_well_and_resumes_on_intermittent_shortage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ident = dict(world_id="w", catalog_fingerprint="c")
            board = root / "pcb-board.json"
            board.write_text(json.dumps(dict(ident, blocks={oil.NAME: {"prior": True}})))
            pipe = dict(name="pipe", position=dict(x=1.5, y=0.5))
            pump = dict(name="pumpjack", position=dict(x=3.5, y=1.5), direction=0)
            tap = dict(pipe=dict(x=0.5, y=0.5), unit=1, owner="oil_gathering")
            state = dict(ident, taps=[tap], plan=dict(entities=[pipe, pump]), bindings={})
            ex = SimpleNamespace(site=Mock(), game=Mock(), catalog=SimpleNamespace(fingerprint="c"), builder=Mock())
            ex.site.parallel_oil.return_value = state
            ex.game.cfg.runtime_dir = root
            ex.game.query.return_value = dict(ok=True)
            ex.builder.ensure_plan.return_value = dict(type="build")
            obs = dict(
                world_id="w",
                tick=1,
                enabled_recipes={"pumpjack": True},
                entities=[dict(name="pipe", position=tap["pipe"], unit_number=1)],
            )
            self.assertIsNone(oil.grow_fuel(ex, obs, shortage=False))
            ex.site.parallel_oil.assert_not_called()
            self.assertIsNone(oil.grow_fuel(ex, obs, shortage=True))
            tap["owner"] = "oil_gathering_advanced_crude"
            obs["tick"] += 3600
            self.assertEqual(oil.grow_fuel(ex, obs, shortage=True)["type"], "build")
            self.assertTrue(ex.site.parallel_oil.call_args.kwargs["fuel"])
            self.assertEqual(ex.builder.ensure_plan.call_args.args[1]["entities"], [pipe])
            blocks = json.loads(board.read_text())["blocks"]
            self.assertEqual(blocks[oil.NAME], {"prior": True})
            self.assertEqual(blocks[oil.FUEL], state["plan"])
            obs["entities"].append(dict(pipe, unit_number=2))
            obs["tick"] += 60
            self.assertEqual(oil.grow_fuel(ex, obs, shortage=False)["type"], "build")
            self.assertEqual(ex.builder.ensure_plan.call_args.args[1]["entities"], [pipe, pump])
            obs["entities"].append(dict(pump, unit_number=3))
            obs["tick"] += 60
            self.assertIsNone(oil.grow_fuel(ex, obs, shortage=False))
            self.assertTrue(json.loads((root / "fuel-oil.json").read_text())["complete"])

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
