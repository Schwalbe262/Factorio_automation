import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock

from factorio_agent import orbital_research as science
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class OrbitalResearchTests(unittest.TestCase):
    def test_resupply_buys_one_stack_and_never_reorders_in_transit(self):
        from factorio_agent import orbital_resupply as rr

        self.assertIn("orbital_resupply", RESEARCH_CAPABILITIES)
        self.obs["launch"].update(
            status="succeeded",
            ordered=True,
            platform_hub_valid=True,
            baseline=0,
            rockets_launched=3,
            silo_unit_number=8,
        )
        trip = dict(ok=True, platform=1, loaded=False, ordered=False, iron=0, previous=2, launches=3)
        self.ex.game.query.side_effect = lambda body: trip if body == rr.SURVEY else self.now
        silo = dict(unit_number=8, rocket_silo_status="rocket_ready", position=dict(x=4, y=5))
        self.ex._rocket_silo = Mock()
        self.ex._rocket_silo.return_value.silo.return_value = (silo, None)
        self.ex._rocket_launch = Mock()
        supply = self.ex._rocket_launch.return_value.supply.next
        self.obs["inventory"] = {}
        self.assertIs(rr.step(self.ex, self.obs), supply.return_value)
        self.assertEqual(supply.call_args.args[1:], ("iron-plate", 100))
        trip.update(loaded=True)
        self.assertEqual(rr.step(self.ex, self.obs)["type"], "orbital_resupply")
        trip.update(ordered=True, baseline=3)
        self.assertEqual(rr.step(self.ex, self.obs)["reason"], "resupply_in_transit")
        self.assertIsNone(rr.proof(self.ex, self.obs))
        trip.update(launches=4)
        self.now.update(stock=199)
        self.assertEqual(rr.step(self.ex, self.obs)["reason"], "orbital_research_requires_funded_technology")
        self.now.update(stock=200)
        self.assertEqual(rr.step(self.ex, self.obs)["technologies"], ["productivity-module-2"])
        self.now.update(done=True, consumed=203, tick=12)
        self.assertEqual(rr.proof(self.ex, self.obs)["iron_loaded"], 100)
        self.assertIsNone(science.proof(self.ex, self.obs))
        trip.update(platform=2)
        self.assertEqual(rr.step(self.ex, self.obs)["status"], "blocked")

    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        ident = dict(world_id="w", catalog_fingerprint="c")
        self.now = dict(ok=True, ready=True, done=False, tick=10, unit=7, consumed=3, stock=250, needed=200)
        game = NS(cfg=NS(runtime_dir=td.name), query=Mock(return_value=self.now))
        science._atomic_json(
            science.Path(td.name) / science.FILE,
            dict(ident, platform_index=1, plan=dict(entities=[dict(position=dict(x=0, y=0))])),
        )
        self.ex = NS(
            game=game,
            catalog=NS(fingerprint="c"),
            production_rows=NS(_board=lambda obs: {}),
            blue=NS(state=dict(ident, phase="verified", commissioning_proof=dict(lab_units=[4, 5]))),
        )
        self.obs = dict(
            world_id="w",
            launch=dict(platform_index=1),
            research="research-speed-4",
            research_queue=["research-speed-4"],
            entities=[
                dict(name="lab", position=dict(x=i, y=2), unit_number=i, electric_network_connected=True, inventory={})
                for i in (3, 4, 5)
            ],
        )

    def test_raise_undersized_landing_request_without_starting_unfunded_research(self):
        self.now.update(stock=170, requested=170)
        action = science.step(self.ex, self.obs)
        self.assertEqual((action["type"], action["target"], action["unit"]), ("orbital_return", 200, 7))
        self.now.update(requested=200)
        self.assertEqual(science.step(self.ex, self.obs)["status"], "waiting")
        self.now.update(requested=170, ready=False)
        self.assertEqual(science.step(self.ex, self.obs)["status"], "waiting")

    def test_queue_funded_technology_then_feed_bound_labs_in_batches(self):
        self.assertIn("orbital_research", RESEARCH_CAPABILITIES)
        self.now["stock"] = 199
        self.assertEqual(science.step(self.ex, self.obs)["status"], "waiting")
        self.now["stock"] = 250
        action = science.step(self.ex, self.obs)
        self.assertEqual(action["technologies"], ["speed-module-2"])
        self.obs["research_queue"] += action["technologies"]
        take = science.step(self.ex, self.obs)
        self.assertEqual((take["type"], take["unit_number"], take["count"]), ("take", 7, 10))
        self.obs["inventory"] = {science.PACK: 10}
        put = science.step(self.ex, self.obs)
        self.assertEqual((put["type"], put["unit_number"], put["count"]), ("insert", 4, 5))
        self.obs["entities"][1]["inventory"][science.PACK] = 5
        self.assertEqual(science.step(self.ex, self.obs)["unit_number"], 5)
        self.now["unit"] = 8
        self.assertEqual(science.step(self.ex, self.obs)["status"], "blocked")
        self.now.update(unit=7, tick=9)
        self.assertEqual(science.step(self.ex, self.obs)["status"], "blocked")

    def test_real_consumption_and_completed_technology_are_both_required(self):
        science.step(self.ex, self.obs)
        self.now.update(done=True, tick=11)
        self.assertIsNone(science.proof(self.ex, self.obs))
        self.now.update(consumed=203, done=False)
        self.assertIsNone(science.proof(self.ex, self.obs))
        self.now["done"] = True
        self.assertEqual(science.proof(self.ex, self.obs)["consumed"], 200)
        self.assertEqual(science.step(self.ex, self.obs)["status"], "succeeded")
        self.obs["launch"]["platform_index"] = 2
        self.assertIsNone(science.proof(self.ex, self.obs))
        self.assertEqual(science.step(self.ex, self.obs)["status"], "blocked")
