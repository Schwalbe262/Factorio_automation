import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent import parallel_engines as pe
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder


def main(d):
    dx, dy = pe.VECTORS[d]

    def port(item, i, j):
        return dict(item=item, facing=d, position=dict(x=0.5 - dy * i - dx * j, y=0.5 + dx * i - dy * j))

    return dict(
        layout_policy="recipe-row-main-bus-v1",
        count=1,
        entities=[entity(pe.MACHINE, 0.5, 0.5, recipe=pe.ITEM)],
        ports=[port(pe.ITEM, 3, -2), port("steel-plate", -3, 2), port("pipe", -4, 2), port("iron-gear-wheel", -4, 2)],
    )


class EngineGrowth(unittest.TestCase):
    def test_rotated_pickups_and_output_belt(self):
        for d in pe.VECTORS:
            row = main(d)
            p = pe.layout(row)
            steel, mixed, output = p["entities"][2:5]
            for arm, reach, sign, receiver in (
                (steel, 1, 1, p["interfaces"][1]),
                (mixed, 2, 1, p["interfaces"][0]),
                (output, 1, -1, p["entities"][5]),
            ):
                x, y = pe.xy(arm)
                dx, dy = pe.VECTORS[arm["direction"]]
                self.assertEqual((x + sign * reach * dx, y + sign * reach * dy), pe.xy(receiver))
            row["ports"][2]["position"]["x"] += 1
            self.assertIsNone(pe.layout(row))

    @patch.object(pe, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_publish_before_build_and_require_live_inputs_and_real_output(self, check):
        with TemporaryDirectory() as td:
            root = Path(td)
            m = main(0)
            headers = m["entities"] + pe.layout(m)["interfaces"]
            row = dict(
                line=dict(main=m),
                plan=dict(entities=headers),
                item=pe.ITEM,
                key=pe.KEY,
                phase="verified",
                world_id="w",
                catalog_fingerprint="c",
            )
            board = dict(blocks={pe.OWNER: row["plan"]})
            builder = FactoryBuilder.__new__(FactoryBuilder)
            builder.ensure_plan = Mock(return_value=dict(type="take_many"))
            ex = SimpleNamespace(
                production_rows=SimpleNamespace(root=root, state=lambda k: row, _board=lambda obs: board),
                site=SimpleNamespace(parallel_engine=lambda *args: pe.prepare(None, *args)),
                builder=builder,
                catalog=SimpleNamespace(fingerprint="c"),
                blue=SimpleNamespace(state=row),
            )
            live = [
                dict(e, unit_number=i, electric_network_connected=True, products_finished=1)
                for i, e in enumerate(headers, 1)
            ]
            obs = dict(
                world_id="w",
                entities=live,
                tick=200,
                research="rocket-silo",
                research_progress=0.5,
                enabled_recipes={pe.MACHINE: True},
            )
            board["blocks"]["other"] = dict(reserved_area=[[-1, 3], [2, 6]])
            self.assertIsNone(pe.prepare(None, builder, obs, board, row))
            del board["blocks"]["other"]
            self.assertEqual(pe.grow(ex, obs)["type"], "take_many")
            p = json.loads((root / "pcb-board.json").read_text())["blocks"][pe.NAME]
            builder.ensure_plan.return_value = dict(type="craft")
            self.assertEqual(pe.finish_batch(ex, obs)["type"], "craft")
            self.assertEqual(ex.engine_collection_steps, 0)
            live.extend(
                dict(e, unit_number=i, electric_network_connected=True, products_finished=0)
                for i, e in enumerate(p["entities"], 20)
            )
            builder.ensure_plan.return_value = dict(status="succeeded")
            path = root / "parallel-engine.json"
            obs["tick"] += 500
            pe.grow(ex, obs)
            self.assertNotIn("verified_tick", json.loads(path.read_text()))
            live[5]["inventory"] = {"steel-plate": 2}
            machines = {pe._key(e): e for e in live if e.get("recipe")}
            self.assertEqual(pe.additional_consumer(ex, obs, row, machines), {"steel-plate": 2})
            self.assertIsNone(pe.additional_consumer(ex, dict(obs, world_id="other"), row, machines))
            live[5]["unit_number"] += 1
            self.assertIsNone(pe.additional_consumer(ex, obs, row, machines))
            live[5]["unit_number"] -= 1
            live[5]["products_finished"] = 1
            obs["tick"] += 500
            pe.grow(ex, obs)
            self.assertEqual(json.loads(path.read_text())["verified_tick"], obs["tick"])
            builder.ensure_plan.reset_mock()
            live[1]["unit_number"] += 100
            obs["tick"] += 4000
            pe.grow(ex, obs)
            builder.ensure_plan.assert_not_called()
