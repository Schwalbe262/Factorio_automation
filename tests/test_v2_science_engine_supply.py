from types import SimpleNamespace
import unittest

from factorio_agent.science_engine_supply import supplement, ENGINE, BLUE


class EngineSupply(unittest.TestCase):
    def setUp(self):
        meta = dict(world_id="w", catalog_fingerprint="c", phase="verified")
        chest = dict(name="steel-chest", position=dict(x=1, y=1))
        self.source = dict(meta, item=ENGINE, line=dict(tail=dict(chest=chest)))
        blue = SimpleNamespace(state=dict(meta, commissioning_proof=dict(science_units=[1, 2])))
        self.ex = SimpleNamespace(
            normal_research=SimpleNamespace(blue=blue),
            production_rows=SimpleNamespace(state=lambda item: self.source),
            catalog=SimpleNamespace(fingerprint="c", technologies={"t": dict(ingredients=[dict(name=BLUE)])}),
        )
        self.obs = dict(world_id="w", research="t", inventory={}, entities=[dict(chest, inventory={ENGINE: 100})])
        for i in (1, 2, 3):
            self.obs["entities"].append(
                dict(
                    name="assembling-machine-1",
                    position=dict(x=i, y=2),
                    unit_number=i,
                    products_finished=3 - i,
                    recipe=BLUE,
                    electric_network_connected=True,
                    inventory={"sulfur": 2, "advanced-circuit": 5},
                )
            )

    def test_batches_and_commissioned_units_only(self):
        action = supplement(self.ex, self.obs)
        self.assertEqual((action["type"], action["count"]), ("take", 20))
        self.obs["inventory"][ENGINE] = 20
        action = supplement(self.ex, self.obs)
        self.assertEqual((action["type"], action["position"]["x"], action["count"]), ("insert", 2, 10))
        self.obs["entities"][2]["inventory"][ENGINE] = 2
        self.obs["entities"][1]["inventory"]["sulfur"] = 0
        self.assertIsNone(supplement(self.ex, self.obs))

    def test_hold_reserve_and_reject_foreign_stock(self):
        self.obs["entities"][0]["inventory"][ENGINE] = 19
        self.assertIsNone(supplement(self.ex, self.obs))
        self.obs["entities"][0]["inventory"][ENGINE] = 20
        self.assertEqual(supplement(self.ex, self.obs)["count"], 10)
        self.source["world_id"] = "other"
        self.assertIsNone(supplement(self.ex, self.obs))
