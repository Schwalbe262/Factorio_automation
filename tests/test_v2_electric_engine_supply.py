import unittest
from types import SimpleNamespace

from factorio_agent.electric_engine_supply import buffers, supply, CIRCUIT, ENGINE, PRODUCT
from factorio_agent.board import entity
from factorio_agent.construction_supply import validate_take_many


class ElectricSupply(unittest.TestCase):
    def setUp(self):
        ports = [
            dict(kind="item", item=item, facing=4, position=dict(x=3.5, y=i + 0.5))
            for i, item in enumerate((CIRCUIT, ENGINE))
        ]
        self.routed = buffers(dict(inputs=ports, entities=[]))
        self.feeds = self.routed["assisted_inputs"]
        self.assertEqual(self.feeds[ENGINE]["arm"]["direction"], 12)
        meta = dict(world_id="w", catalog_fingerprint="c", phase="verified")
        stock = entity("steel-chest", 12.5, 4.5)
        output = entity("steel-chest", 16.5, 4.5)
        belts = [entity("transport-belt", i + 0.5, 10.5) for i in range(10)]
        self.states = {
            ENGINE: dict(meta, item=ENGINE, line=dict(tail=dict(chest=stock))),
            CIRCUIT + "__belt": dict(meta, item=CIRCUIT, line=dict(entities=belts)),
            PRODUCT: dict(
                meta, item=PRODUCT, line=dict(tail=dict(chest=output)), plan=dict(assisted_inputs=self.feeds)
            ),
        }
        self.rows = SimpleNamespace(
            state=self.states.get, catalog=SimpleNamespace(fingerprint="c"), game=SimpleNamespace(backend="assisted")
        )
        self.obs = dict(
            world_id="w",
            inventory={},
            entities=[dict(e, electric_network_connected=True) for e in self.routed["entities"]]
            + [output, dict(stock, inventory={ENGINE: 60})]
            + [dict(e, unit_number=i + 1, belt_inventory={CIRCUIT: 4}) for i, e in enumerate(belts)],
        )

    def test_paid_batches_and_reserve(self):
        take = supply(self.rows, self.obs)
        self.assertEqual((take["type"], take["item"], take["count"]), ("take", ENGINE, 30))
        self.obs["inventory"][ENGINE] = 30
        action = supply(self.rows, self.obs)
        self.assertEqual(action["type"], "insert")
        self.assertEqual(action["position"], self.feeds[ENGINE]["chest"]["position"])
        next(e for e in self.obs["entities"] if e["position"] == action["position"])["inventory"] = {ENGINE: 30}
        take = supply(self.rows, self.obs)
        self.assertEqual((take["type"], take["item"], take["count"]), ("take_many", CIRCUIT, 30))
        validate_take_many(take)

    def test_world_and_power(self):
        self.obs["world_id"] = "other"
        self.assertIsNone(supply(self.rows, self.obs))
        self.obs["world_id"] = "w"
        for e in self.obs["entities"]:
            e["electric_network_connected"] = False
        self.assertIsNone(supply(self.rows, self.obs))
