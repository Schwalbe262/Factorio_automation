import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock
from factorio_agent.magazine_logistics import RETIRE, YELLOW, RED, bus_step


class NetworkTests(unittest.TestCase):
    def test_no_robots_and_yellow_belt_before_piercing(self):
        obs = dict(tick=100, enabled_recipes={RED["item"]: True})
        rows = Mock()
        rows._board.return_value = {"shared_main_bus": {"frame": True}}
        rows.state.return_value = {}
        rows.step.return_value = {"type": "build"}
        ex = NS(production_rows=rows, builder=Mock(), _piercing_factory=lambda: NS(commissioned=True))
        self.assertEqual(bus_step(ex, obs)["type"], "build")
        rows.step.assert_called_once_with(obs, YELLOW)
        self.assertEqual(YELLOW["output"], "belt")
        rows.state.side_effect = [{"phase": "verified"}, {}]
        obs["tick"] += 100
        bus_step(ex, obs)
        rows.step.assert_called_with(obs, RED)

    def test_request_retirement(self):
        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("requires Lua")
        LuaRuntime().compile(RETIRE)

    def test_only_verified_bus_chest_bound_to_this_world_can_supply_defense(self):
        import tempfile, json
        from pathlib import Path
        from factorio_agent.factory_ammo_transfer import bus_stock, ITEM

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chest = dict(name="steel-chest", position=dict(x=1.5, y=0.5))
            plan = dict(entities=[chest])
            bound = dict(world_id="w", catalog_fingerprint="c")
            row = dict(
                **bound, item=ITEM, phase="verified", ammo_output_unit=45, line=dict(tail=dict(chest=chest)), plan=plan
            )
            (root / ("production-row-" + ITEM + ".json")).write_text(json.dumps(row))
            (root / "pcb-board.json").write_text(json.dumps(dict(**bound, blocks={"production_row_" + ITEM: plan})))
            factory = NS(path=root / "piercing-ammo.json", catalog=NS(fingerprint="c"))
            obs = dict(world_id="w", entities=[dict(chest, unit_number=45, inventory={ITEM: 150})])
            self.assertEqual(bus_stock(factory, obs), 150)
            self.assertEqual(bus_stock(factory, dict(obs, world_id="other")), 0)
            obs["entities"][0]["unit_number"] = 46
            self.assertEqual(bus_stock(factory, obs), 0)
