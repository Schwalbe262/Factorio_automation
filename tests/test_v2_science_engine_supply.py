from types import SimpleNamespace
import unittest

from factorio_agent.science_engine_supply import supplement, ENGINE, BLUE


class EngineSupply(unittest.TestCase):
    def test_prelaunch_blue_uses_waits_for_engine_then_pack_expansion(self):
        from unittest.mock import patch
        from factorio_agent.science_engine_supply import native_science_turn

        self.obs.update(tick=300, launch={"rockets_launched": 0})
        self.ex.site = object()
        wait = {"status": "waiting"}
        engine = {"type": "build", "item": "assembling-machine-2"}
        blue = {"type": "take_many", "item": "inserter"}
        with (
            patch("factorio_agent.parallel_engines.grow", side_effect=[engine, None]) as grow,
            patch("factorio_agent.parallel_science.grow", return_value=blue) as packs,
        ):
            for busy in ({"type": "build"}, {"status": "blocked"}, {"status": "succeeded"}):
                self.assertIs(native_science_turn(self.ex, self.obs, busy), busy)
            self.assertIs(native_science_turn(self.ex, dict(self.obs, research="green"), wait), wait)
            grow.assert_not_called()
            self.assertIs(native_science_turn(self.ex, self.obs, wait), engine)
            self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)
            packs.assert_not_called()
            self.obs["tick"] += 300
            self.assertIs(native_science_turn(self.ex, self.obs, wait), blue)

    def test_native_blue_research_refills_engine_inputs_before_expansion(self):
        from unittest.mock import patch
        from factorio_agent.science_engine_supply import native_science_turn

        self.obs.update(
            tick=600,
            launch=dict(status="succeeded", baseline=0, ordered=True, platform_hub_valid=True, rockets_launched=3),
        )
        iron = dict(type="insert", item="iron-plate", count=50)
        with patch("factorio_agent.handlers.research._engine_iron", return_value=iron) as refill:
            self.assertIs(native_science_turn(self.ex, self.obs, dict(status="waiting")), iron)
            refill.assert_called_once_with(self.ex, self.obs)

    def test_postlaunch_nonblue_waits_share_spare_greens_with_starved_red_line(self):
        from unittest.mock import patch
        from factorio_agent.science_engine_supply import native_science_turn

        self.obs.update(
            tick=600,
            research="green",
            launch=dict(status="succeeded", baseline=0, ordered=True, platform_hub_valid=True, rockets_launched=3),
        )
        wait = dict(status="waiting")
        red = dict(
            recipe="advanced-circuit", status_name="item_ingredient_shortage", inventory={"electronic-circuit": 2}
        )
        self.obs["entities"].append(red)
        take = dict(type="take_many", item="electronic-circuit", count=30)
        with patch("factorio_agent.parallel_circuits.feed_green", side_effect=[take, None]) as share:
            self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)
            share.assert_not_called()
            red["inventory"].clear()
            self.obs["tick"] += 300
            self.assertIs(native_science_turn(self.ex, self.obs, wait), take)
            self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)
            share.assert_called_once_with(self.ex, self.obs)
            self.obs["tick"] += 300
            self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)
            self.assertEqual(share.call_count, 2)

    def test_native_green_research_gets_iron_only_on_free_postlaunch_turns(self):
        from factorio_agent.science_engine_supply import native_science_turn

        pack = "logistic-science-pack"
        self.ex.catalog.technologies["green"] = dict(ingredients=[dict(name=pack)])
        arm = dict(
            self.obs["entities"][1],
            recipe="inserter",
            inventory={"iron-gear-wheel": 3, "electronic-circuit": 3},
            status_name="item_ingredient_shortage",
        )
        self.ex.green = SimpleNamespace(
            state=dict(ok=True, world_id="w", catalog_fingerprint="c", phase="verified", plan=dict(entities=[arm]))
        )
        self.obs["entities"].append(arm)
        self.obs.update(tick=600, research="green", inventory={"iron-plate": 60}, production={pack: dict(produced=10)})
        wait = dict(status="waiting")
        self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)
        self.obs["launch"] = dict(
            status="succeeded", baseline=0, ordered=True, platform_hub_valid=True, rockets_launched=1
        )
        for busy in (dict(type="build"), dict(status="blocked"), dict(status="succeeded")):
            self.assertIs(native_science_turn(self.ex, self.obs, busy), busy)
        action = native_science_turn(self.ex, self.obs, wait)
        self.assertEqual((action["type"], action["item"], action["count"]), ("insert", "iron-plate", 50))
        self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)

    def test_gear_topup_only_for_starved_registered_current_line(self):
        from factorio_agent.science_engine_supply import science_gears

        gear = dict(
            self.obs["entities"][1],
            recipe="iron-gear-wheel",
            inventory={"iron-plate": 1},
            status_name="item_ingredient_shortage",
        )
        self.ex.science = SimpleNamespace(
            state=dict(
                ok=True,
                world_id="w",
                catalog_fingerprint="c",
                plan=dict(entities=[gear]),
            )
        )
        stats = dict(produced=200, consumed=160)
        self.obs.update(research="rocket-silo", production={"automation-science-pack": stats})
        self.obs["entities"].append(gear)
        self.assertIs(science_gears(self.ex, self.obs, lambda e: e), gear)
        stats["consumed"] = 100
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))
        self.obs["entities"].extend(
            [
                dict(name="lab", inventory={"automation-science-pack": 2}),
                dict(name="transport-belt", belt_inventory={"automation-science-pack": 2}),
            ]
        )
        self.assertIs(science_gears(self.ex, self.obs, lambda e: e), gear)
        self.obs["entities"].extend(
            dict(name="transport-belt", belt_inventory={"automation-science-pack": 8}) for _ in range(12)
        )
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))
        del self.obs["entities"][-14:]
        stats["consumed"] = 160
        self.ex.science.state["world_id"] = "other"
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))

    def test_silo_buffer_tracks_powered_labs_and_remaining_units(self):
        from factorio_agent.science_engine_supply import science_gears

        arm = dict(
            self.obs["entities"][1],
            recipe="inserter",
            inventory={"electronic-circuit": 3},
            status_name="item_ingredient_shortage",
        )
        self.ex.green = SimpleNamespace(
            state=dict(ok=True, world_id="w", catalog_fingerprint="c", phase="verified", plan=dict(entities=[arm]))
        )
        self.ex.catalog.technologies["rocket-silo"] = dict(unit_count=1000)
        pack = "logistic-science-pack"
        labs = [dict(name="lab", electric_network_connected=True) for _ in range(10)]
        self.obs.update(research="rocket-silo", research_progress=0.5, production={pack: dict(produced=500)})
        self.obs["entities"].extend([arm, *labs, dict(name="transport-belt", belt_inventory={pack: 190})])
        self.assertIs(science_gears(self.ex, self.obs, lambda e: e), arm)
        labs[-1]["electric_network_connected"] = False
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))
        labs[-1]["electric_network_connected"] = True
        self.obs["research_progress"] = 0.9
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))

    def test_logistic_science_can_feed_inserter_after_gears_recover(self):
        from factorio_agent.science_engine_supply import science_gears

        arm = dict(
            self.obs["entities"][1],
            recipe="inserter",
            inventory={"iron-gear-wheel": 3},
            status_name="item_ingredient_shortage",
        )
        self.ex.green = SimpleNamespace(
            state=dict(ok=True, world_id="w", catalog_fingerprint="c", phase="verified", plan=dict(entities=[arm]))
        )
        self.obs.update(research="rocket-silo", production={"logistic-science-pack": dict(produced=14)})
        self.obs["entities"].append(arm)
        self.assertIs(science_gears(self.ex, self.obs, lambda e: e), arm)
        self.obs["research"] = "t"
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))
        self.ex.catalog.technologies["t"]["ingredients"].append(dict(name="logistic-science-pack"))
        self.assertIs(science_gears(self.ex, self.obs, lambda e: e), arm)
        arm["inventory"]["iron-plate"] = 1
        self.assertIsNone(science_gears(self.ex, self.obs, lambda e: e))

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

    def test_prefill_during_other_research_only_from_surplus_and_below_buffer(self):
        self.obs.update(research="logistics-2", production={BLUE: dict(produced=200)})
        self.ex.catalog.technologies["logistics-2"] = dict(ingredients=[dict(name="logistic-science-pack")])
        chest = self.obs["entities"][0]["inventory"]
        chest[ENGINE] = 60
        self.assertEqual(supplement(self.ex, self.obs)["count"], 10)
        chest[ENGINE] = 50
        self.assertIsNone(supplement(self.ex, self.obs))
        self.obs["inventory"][ENGINE] = 10
        self.assertEqual(supplement(self.ex, self.obs)["type"], "insert")
        self.obs["entities"].append(dict(name="transport-belt", belt_inventory={BLUE: 90}))
        self.obs["inventory"][BLUE] = 10
        self.assertIsNone(supplement(self.ex, self.obs))
        self.obs["inventory"].clear()
        chest[ENGINE] = 100
        self.assertEqual(supplement(self.ex, self.obs)["count"], 20)
        self.obs["research"] = None
        self.assertIsNone(supplement(self.ex, self.obs))

    def test_native_blue_research_uses_spare_stock_between_platform_actions(self):
        from factorio_agent.science_engine_supply import native_science_turn

        self.obs.update(
            tick=600,
            launch=dict(status="succeeded", baseline=0, ordered=True, platform_hub_valid=True, rockets_launched=3),
        )
        busy = dict(type="orbital_science")
        wait = dict(status="waiting", reason="science_floor_pending")
        self.assertIs(native_science_turn(self.ex, self.obs, busy), busy)
        action = native_science_turn(self.ex, self.obs, wait)
        self.assertEqual((action["type"], action["item"], action["count"]), ("take", ENGINE, 20))
        self.obs["inventory"][ENGINE] = 20
        self.assertIs(native_science_turn(self.ex, self.obs, wait), wait)
        self.obs["tick"] += 300
        action = native_science_turn(self.ex, self.obs, wait)
        self.assertEqual((action["type"], action["item"], action["count"]), ("insert", ENGINE, 10))

    def test_batches_and_commissioned_units_only(self):
        action = supplement(self.ex, self.obs)
        self.assertEqual((action["type"], action["count"]), ("take", 20))
        self.obs["inventory"][ENGINE] = 20
        action = supplement(self.ex, self.obs)
        self.assertEqual((action["type"], action["position"]["x"], action["count"]), ("insert", 2, 10))
        self.obs["entities"][2]["inventory"][ENGINE] = 2
        self.obs["entities"][1]["inventory"]["sulfur"] = 0
        self.assertIsNone(supplement(self.ex, self.obs))

    def test_silo_science_restarts_only_registered_starved_engines_with_replaceable_steel(self):
        self.ex.catalog.technologies["rocket-silo"] = self.ex.catalog.technologies["t"]
        self.obs.update(research="rocket-silo", inventory={"steel-plate": 1000})
        self.obs["entities"][0]["inventory"][ENGINE] = 11
        machine = dict(
            self.obs["entities"][-1],
            recipe=ENGINE,
            inventory={"pipe": 2, "iron-gear-wheel": 1},
            products_finished=4,
            status_name="item_ingredient_shortage",
        )
        self.source["line"]["entities"] = [machine]
        self.obs["entities"].append(machine)
        self.ex.bootstrap = SimpleNamespace(_take_output=lambda *a: None)
        self.assertIsNone(supplement(self.ex, self.obs))
        self.ex.bootstrap._take_output = lambda *a: dict(type="take_many", count=20)
        offer = supplement(self.ex, self.obs)
        self.assertEqual((offer["item"], offer["count"]), ("steel-plate", 20))
        self.source["line"]["entities"] = []
        self.assertIsNone(supplement(self.ex, self.obs))

    def test_hold_reserve_and_reject_foreign_stock(self):
        self.obs["entities"][0]["inventory"][ENGINE] = 19
        self.assertIsNone(supplement(self.ex, self.obs))
        self.obs["entities"][0]["inventory"][ENGINE] = 20
        self.assertEqual(supplement(self.ex, self.obs)["count"], 10)
        self.source["world_id"] = "other"
        self.assertIsNone(supplement(self.ex, self.obs))
