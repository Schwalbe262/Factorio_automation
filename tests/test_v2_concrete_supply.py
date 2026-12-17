from types import SimpleNamespace
from unittest import TestCase

from factorio_agent.concrete_supply import supplement
from factorio_agent.construction_supply import validate_take_many


class ConcreteSupplyTests(TestCase):
    def setUp(self):
        ids = dict(world_id="w", catalog_fingerprint="f")
        self.machine = dict(
            name="assembling-machine-2",
            recipe="concrete",
            position=dict(x=1, y=2),
            electric_network_connected=True,
            inventory={"stone-brick": 5},
            fluids={"water": 100},
        )
        self.chest = dict(name="steel-chest", position=dict(x=4, y=2), inventory={})
        self.state = dict(
            **ids,
            phase="verified",
            item="concrete",
            route_taps=[dict(built=True, item="iron-ore")],
            line=dict(tail=dict(chest=self.chest)),
            plan=dict(entities=[self.machine]),
        )
        belts = [
            dict(name="transport-belt", unit_number=i, position=dict(x=i, y=8), belt_inventory={"iron-ore": 6})
            for i in range(1, 6)
        ]
        self.bank = dict(ready=True, plan=dict(resource="iron-ore", entities=belts))
        self.obs = dict(world_id="w", research="rocket-silo", entities=[self.chest, self.machine, *belts], inventory={})
        rows = SimpleNamespace(
            game=SimpleNamespace(backend="assisted"),
            catalog=SimpleNamespace(fingerprint="f"),
            state=lambda item: self.state,
        )
        self.ex = SimpleNamespace(production_rows=rows, outposts=SimpleNamespace(state=dict(**ids, banks=[self.bank])))

    def test_collection_reserves_two_batches_and_excludes_dedicated_mines(self):
        action = supplement(self.ex, self.obs)
        self.assertEqual((action["type"], action["count"], len(action["sources"])), ("take_many", 10, 5))
        validate_take_many(action)
        with self.assertRaises(ValueError):
            validate_take_many(dict(action, count=11))
        with self.assertRaises(ValueError):
            validate_take_many(dict(action, sources=[dict(action["sources"][0], name="steel-chest", kind="chest")]))
        self.bank["material_supply_id"] = "other"
        self.assertIsNone(supplement(self.ex, self.obs))
        self.bank.pop("material_supply_id")
        self.obs["entities"].pop()
        self.assertIsNone(supplement(self.ex, self.obs))

    def test_only_fund_starved_current_row_below_silo_stock(self):
        self.obs["inventory"]["iron-ore"] = 27
        action = supplement(self.ex, self.obs)
        self.assertEqual((action["type"], action["count"], action["inventory"]), ("insert", 10, "crafter_input"))
        self.machine["inventory"]["iron-ore"] = 1
        self.assertIsNone(supplement(self.ex, self.obs))
        self.machine["inventory"].pop("iron-ore")
        self.chest["inventory"]["concrete"] = 1000
        self.assertIsNone(supplement(self.ex, self.obs))
        self.chest["inventory"].clear()
        self.state["world_id"] = "other"
        self.assertIsNone(supplement(self.ex, self.obs))
