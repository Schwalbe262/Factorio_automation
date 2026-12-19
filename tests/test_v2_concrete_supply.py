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

    def test_buffered_row_binds_both_inputs_before_delivering_mined_ore(self):
        from unittest.mock import Mock
        from factorio_agent.electric_engine_supply import paired_buffers

        ore, brick = "iron-ore", "stone-brick"
        line = dict(
            entities=[self.machine],
            inputs=[
                dict(kind="item", item=item, facing=4, position=dict(x=9.5, y=5.5 + i))
                for i, item in enumerate((ore, brick))
            ],
        )
        result = paired_buffers(line, {ore: "mine", brick: "kilns"})
        self.assertEqual({q["block"] for q in result["sources"]}, {"mine", "kilns"})
        feeds = result["assisted_inputs"]
        self.state.update(phase="build", route_taps=[])
        self.state["plan"].update(assisted_inputs=feeds, entities=result["entities"])
        self.machine["unit_number"] = 90
        for i, spec in enumerate(result["entities"][1:]):
            self.obs["entities"].append(dict(spec, unit_number=i + 100, inventory={}, electric_network_connected=True))
        rows = self.ex.production_rows
        rows.save = Mock()
        rows._board = lambda o: dict(blocks={"production_row_concrete": self.state["plan"]})
        self.obs["inventory"][brick] = 70
        first = supplement(self.ex, self.obs, commissioning=True)
        self.assertEqual((first["item"], first["count"]), (brick, 50))
        rows.save.assert_called_once()
        chest = next(q for q in self.obs["entities"] if q.get("unit_number") == first["unit_number"])
        chest["inventory"][brick] = 50
        self.state["phase"] = "verified"
        self.assertEqual(supplement(self.ex, self.obs)["type"], "take_many")
        self.obs["inventory"][ore] = 30
        self.assertEqual(supplement(self.ex, self.obs)["item"], ore)
        chest["unit_number"] += 1000
        self.assertIsNone(supplement(self.ex, self.obs))

    def test_commission_only_after_construction_before_first_craft(self):
        from factorio_agent.handlers.bus_and_industry import produce_step
        from unittest.mock import patch

        self.state["phase"] = "build"
        self.machine.update(products_finished=0, status_name="item_ingredient_shortage")
        self.assertIsNone(supplement(self.ex, self.obs))
        self.obs.pop("research")
        result = dict(status="waiting")
        self.ex.production_rows.step = lambda obs, params: result
        with patch("factorio_agent.handlers.bus_and_industry.growth_turn", return_value=True):
            step = lambda: produce_step(self.ex, self.obs, {"item": "concrete"})
            self.assertIs(step(), result)
            result["concrete_built"] = True
            self.assertEqual(step()["type"], "take_many")
            self.obs["inventory"]["iron-ore"] = 10
            self.assertEqual(step()["type"], "insert")
            self.machine["products_finished"] = 1
            self.assertIs(step(), result)

    def test_silo_after_unlock_feeds_concrete_without_active_research(self):
        from factorio_agent.handlers.rocket import _supply_wait

        self.obs.pop("research")
        wait = dict(status="waiting", reason="rocket_silo_waits_for_concrete", evidence=dict(item="concrete", need=100))

        def step():
            return _supply_wait(self.ex, self.obs, wait, "rocket_silo")

        self.assertIs(step(), wait)
        self.obs["technologies"] = {"rocket-silo": True}
        self.assertIsNone(supplement(self.ex, self.obs))
        self.assertEqual(step()["type"], "take_many")
        self.obs["inventory"].update({"iron-ore": 10, "concrete": 900})
        self.assertEqual(step()["item"], "iron-ore")
        self.chest["inventory"]["concrete"] = 100
        self.assertIs(step(), wait)
        self.chest["inventory"].clear()
        wait["evidence"]["item"] = "steel-plate"
        self.assertIs(step(), wait)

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
