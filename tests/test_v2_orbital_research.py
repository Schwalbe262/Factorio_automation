import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock

from factorio_agent import orbital_research as science
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class OrbitalResearchTests(unittest.TestCase):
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
