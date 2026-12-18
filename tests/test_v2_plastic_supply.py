from types import SimpleNamespace
import unittest
from unittest.mock import patch

from factorio_agent.advanced_circuits import _key
from factorio_agent.construction_supply import validate_take_many
from factorio_agent.plastic_supply import redistribute, PLASTIC, LDS, RED


def entity(unit, name, **fields):
    return dict(unit_number=unit, name=name, position=dict(x=unit + 0.5, y=0.5), direction=4, **fields)


class PlasticSupply(unittest.TestCase):
    def setUp(self):
        frame = dict(world_id="w", catalog_fingerprint="c", phase="verified")
        self.red = entity(
            1,
            "assembling-machine-1",
            recipe=RED,
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
            inventory={"copper-cable": 4, "electronic-circuit": 2},
        )
        self.lds = entity(2, "assembling-machine-2", recipe=LDS, status_name="full_output")
        self.chest = entity(3, "steel-chest", inventory={LDS: 100})
        belts = [entity(i, "transport-belt", belt_inventory={PLASTIC: 8}) for i in range(10, 34)]
        self.row = dict(
            frame,
            key=LDS,
            item=LDS,
            line=dict(entities=[self.lds], tail=dict(chest=self.chest)),
            plan=dict(entities=belts),
            route_taps=[dict(item=PLASTIC, built=True)],
        )
        red = dict(frame, core=dict(red_machines=[self.red]), bindings={_key(self.red): 1})
        self.ex = SimpleNamespace(
            catalog=SimpleNamespace(fingerprint="c"),
            advanced_circuits=SimpleNamespace(state=red),
            production_rows=SimpleNamespace(state=lambda key: self.row),
        )
        self.obs = dict(world_id="w", inventory={}, entities=[self.red, self.lds, self.chest] + belts)

    @patch("factorio_agent.plastic_supply.tap_standing", return_value=True)
    def test_reserve_and_construction_envelope(self, standing):
        action = redistribute(self.ex, self.obs)
        validate_take_many(action)
        self.assertEqual(action["count"], 40)
        self.assertEqual(len(action["sources"]), 16)
        with self.assertRaises(ValueError):
            validate_take_many(dict(action, count=1))
        with self.assertRaises(ValueError):
            validate_take_many(dict(action, sources=[dict(action["sources"][0], kind="chest", name="steel-chest")]))
        del self.obs["entities"][-4:]
        self.assertEqual(redistribute(self.ex, self.obs)["count"], 10)
        self.obs["entities"][-1]["belt_inventory"]["coal"] = 1
        self.assertIsNone(redistribute(self.ex, self.obs))

    @patch("factorio_agent.plastic_supply.tap_standing", return_value=True)
    def test_running_donor_keeps_twelve_recipes_and_loaded_inputs(self, standing):
        self.chest["inventory"][LDS] = 2
        self.obs["research"] = "rocket-silo"
        self.lds.update(status_name="working", inventory={PLASTIC: 10})
        del self.obs["entities"][-15:]
        self.assertEqual(redistribute(self.ex, self.obs)["count"], 12)
        self.lds["inventory"][PLASTIC] = 9
        self.assertIsNone(redistribute(self.ex, self.obs))

    def test_no_unverified_or_active_donor(self):
        with patch("factorio_agent.plastic_supply.tap_standing", return_value=False):
            self.assertIsNone(redistribute(self.ex, self.obs))
        self.lds["status_name"] = "working"
        self.assertIsNone(redistribute(self.ex, self.obs))
        self.obs["inventory"][PLASTIC] = 40
        self.assertEqual(redistribute(self.ex, self.obs)["count"], 20)
        self.red["unit_number"] = 777
        self.assertIsNone(redistribute(self.ex, self.obs))
        self.red["unit_number"] = 1
        self.row["world_id"] = "other"
        self.assertIsNone(redistribute(self.ex, self.obs))
