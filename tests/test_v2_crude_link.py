import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from factorio_agent import crude_link as link


def pipe(x, unit):
    return dict(name="pipe", position=dict(x=x, y=0.5), unit_number=unit)


class CrudeLinkTests(unittest.TestCase):
    def test_route_avoids_plans_and_reservations_with_short_reach_only(self):
        start, end = (0.5, 0.5), (5.5, 0.5)
        self.assertEqual(len(link._route(start, end, set())), 4)
        route = link._route(start, end, {(1.5, 0.5)}, [((2, 0), (5, 2))])
        self.assertTrue(route)
        self.assertNotIn((1.5, 0.5), route)
        self.assertFalse(any(2 <= x < 5 and 0 <= y < 2 for x, y in route))
        self.assertFalse(link._route(start, (50.5, 0.5), set()))
        self.assertFalse(link._route(start, end, set(), [((2, -10), (4, 10))]))

    def test_build_resumes_trunk_first_and_needs_actual_merge(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            identity = dict(world_id="w", catalog_fingerprint="c")
            path = root / "pcb-board.json"
            path.write_text(json.dumps(dict(identity, blocks={})))
            ends = [pipe(0.5, 5), pipe(4.5, 6)]
            trunk, left, right = [pipe(i + 0.5, i) for i in (2, 1, 3)]
            state = dict(
                identity,
                bindings={},
                taps=[dict(pipe=e["position"], unit=e["unit_number"]) for e in ends],
                plan=dict(entities=[dict(name="pipe", position=e["position"]) for e in (trunk, left, right)]),
            )
            (root / "crude-link.json").write_text(json.dumps(state))
            obs = dict(world_id="w", tick=1, research="rocket-silo", entities=ends.copy())
            ex = SimpleNamespace(
                game=SimpleNamespace(
                    cfg=SimpleNamespace(runtime_dir=root), query=Mock(return_value=dict(ok=True, joined=False))
                ),
                site=SimpleNamespace(crude_link=Mock()),
                catalog=SimpleNamespace(fingerprint="c"),
                builder=Mock(),
            )
            ex.builder.ensure_plan.return_value = dict(type="build_many")

            def step():
                obs["tick"] += 300
                return link.build(ex, obs)

            self.assertEqual(step()["type"], "build_many")
            self.assertEqual(len(ex.builder.ensure_plan.call_args.args[1]["entities"]), 1)
            self.assertEqual(json.loads(path.read_text())["blocks"][link.NAME], state["plan"])
            obs["entities"].append(dict(trunk, fluids={"water": 1}))
            self.assertIsNone(step())
            obs["entities"][-1] = trunk
            self.assertEqual(step()["type"], "build_many")
            self.assertEqual(len(ex.builder.ensure_plan.call_args.args[1]["entities"]), 3)
            obs["entities"].extend([left, right])
            self.assertIsNone(step())
            self.assertFalse(json.loads((root / "crude-link.json").read_text())["complete"])
            ex.game.query.return_value = dict(ok=True, joined=True)
            self.assertIsNone(step())
            self.assertTrue(json.loads((root / "crude-link.json").read_text())["complete"])
            self.assertEqual(ex.builder.ensure_plan.call_count, 2)
