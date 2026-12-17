from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent.rocket_stock import expand, quantities


class LaunchStock(unittest.TestCase):
    def test_count_part_and_payload_cost_once(self):
        spec = dict(
            parts_required=50,
            item="silo",
            silo_ingredients={"chip": 200},
            part_ingredients={"chip": 1, "fuel": 1},
            payload="kit",
            payload_recipe="kit",
        )
        catalog = SimpleNamespace(recipes={"kit": dict(ingredients=[dict(name="chip", amount=20)])})
        with patch("factorio_agent.rocket_stock.silo_spec", return_value=spec):
            self.assertEqual(quantities(catalog), {"chip": 270, "fuel": 50})

    @patch("factorio_agent.rocket_stock.quantities", return_value={"concrete": 1000})
    def test_enlarge_only_matching_commissioned_chest(self, _):
        state = dict(
            phase="verified",
            world_id="w",
            catalog_fingerprint="c",
            plan={"ok": True},
            line=dict(tail=dict(chest=dict(name="steel-chest", position=dict(x=2, y=3)))),
        )
        rows = Mock()
        rows.state.return_value = state
        rows._board.return_value = {"blocks": {"production_row_concrete": state["plan"]}}
        ex = SimpleNamespace(
            production_rows=rows,
            game=Mock(),
            catalog=SimpleNamespace(fingerprint="c", items={"concrete": {"stack_size": 100}}),
        )
        obs = dict(technologies={"advanced-material-processing-2": True}, world_id="w", entities=[], tick=12)
        ex.game.query.return_value = dict(ok=True, size=48, slots=2)
        self.assertEqual(expand(ex, obs)["slots"], 10)
        self.assertIsNone(expand(ex, obs))
        ex.game.query.return_value["slots"] = 14
        self.assertIsNone(expand(ex, dict(obs, tick=2000)))
        state["world_id"] = "other"
        ex.game.query.return_value["slots"] = 2
        self.assertIsNone(expand(ex, dict(obs, tick=4000)))
