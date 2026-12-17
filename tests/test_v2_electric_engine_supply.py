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

    def test_starved_electric_engine_circuits_request_iron_only_after_surplus_runs_out(self):
        self.obs["research"] = "rocket-silo"
        for e in self.obs["entities"]:
            if e["position"] == self.feeds[ENGINE]["chest"]["position"]:
                e["inventory"] = {ENGINE: 30}
        src = self.states[CIRCUIT + "__belt"]
        src["key"] = CIRCUIT + "__belt"
        spec = dict(entity("assembling-machine-1", 20.5, 21.5), recipe=CIRCUIT)
        src["line"]["entities"].append(spec)
        machine = dict(
            spec,
            unit_number=17,
            electric_network_connected=True,
            status_name="item_ingredient_shortage",
            inventory={"copper-cable": 9},
            products_finished=1,
        )
        self.obs["entities"].append(machine)

        def decide():
            return supply(self.rows, self.obs, feed_iron=lambda e: e)

        self.assertEqual(decide()["type"], "take_many")
        for e in self.obs["entities"]:
            e.pop("belt_inventory", None)
        self.assertIs(decide(), machine)
        machine["inventory"]["iron-plate"] = 1
        self.assertIsNone(decide())
        del machine["inventory"]["iron-plate"]
        src["world_id"] = "different"
        self.assertIsNone(decide())

    def test_downstream_circuits_only_when_launch_processing_units_are_stocked(self):
        producer = self.states[CIRCUIT + "__belt"]["line"]
        belts, producer["entities"] = producer["entities"], []
        for e in self.obs["entities"]:
            if ENGINE in e.get("inventory", {}):
                e["inventory"].clear()
        chest = dict(entity("steel-chest", 20.5, 3.5), inventory={"processing-unit": 269})
        self.states["processing-unit"] = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            item="processing-unit",
            sources=[dict(item=CIRCUIT, block="production_row_electronic-circuit__belt", kind="board_port")],
            line=dict(tail=dict(chest=chest)),
            plan=dict(entities=belts),
        )
        self.obs["entities"].append(chest)
        self.assertIsNone(supply(self.rows, self.obs))
        chest["inventory"]["processing-unit"] = 300
        take = supply(self.rows, self.obs)
        validate_take_many(take)
        self.assertEqual((take["item"], take["count"]), (CIRCUIT, 30))
        self.states["processing-unit"]["sources"].clear()
        self.assertIsNone(supply(self.rows, self.obs))

    def test_world_and_power(self):
        self.obs["world_id"] = "other"
        self.assertIsNone(supply(self.rows, self.obs))
        self.obs["world_id"] = "w"
        for e in self.obs["entities"]:
            e["electric_network_connected"] = False
        self.assertIsNone(supply(self.rows, self.obs))
