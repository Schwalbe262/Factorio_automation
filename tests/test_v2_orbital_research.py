import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from factorio_agent import orbital_research as science
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class OrbitalResearchTests(unittest.TestCase):
    def test_funded_lab_wait_starts_only_one_low_iron_flight(self):
        from factorio_agent import orbital_resupply as rr
        from factorio_agent.handlers.rocket import orbital_research_step

        self.obs["launch"].update(
            status="succeeded",
            ordered=True,
            platform_hub_valid=True,
            baseline=0,
            rockets_launched=3,
            silo_unit_number=8,
        )
        self.obs["inventory"] = {}
        trip = dict(ok=True, platform=1, loaded=False, ordered=False, iron=19, previous=2, launches=3)
        self.ex.game.query.side_effect = lambda body: trip if body == rr.SURVEY else self.now
        silo = dict(unit_number=8, rocket_silo_status="building_rocket", position=dict(x=4, y=5))
        self.ex._rocket_silo = Mock()
        self.ex._rocket_silo.return_value.silo.return_value = (silo, None)
        self.ex._rocket_parts = Mock()
        parts = self.ex._rocket_parts.return_value.step
        parts.return_value = dict(type="insert", item="rocket-fuel")

        def run():
            return orbital_research_step(self.ex, self.obs, {})

        self.assertEqual(run()["type"], "research_queue")
        self.obs["research_queue"].append(science.TECH)
        self.assertEqual(run()["type"], "take")
        for lab in self.obs["entities"]:
            lab["inventory"][science.PACK] = 10
        trip["iron"] = 20
        self.assertEqual(run()["status"], "waiting")
        parts.assert_not_called()
        trip["iron"] = 19
        self.assertEqual(run()["item"], "rocket-fuel")
        silo["rocket_silo_status"] = "rocket_ready"
        self.obs["inventory"]["iron-plate"] = 100
        self.assertEqual(run()["type"], "orbital_resupply")
        trip.update(loaded=True, ordered=True, baseline=3)
        self.assertEqual(run()["status"], "waiting")
        trip["launches"] = 4
        self.assertEqual(run()["status"], "waiting")
        self.assertIsNone(rr.proof(self.ex, self.obs))

    def test_native_early_resupply_requires_queue_and_low_stock(self):
        from test_v2_rocket_stages import LuaRuntime, _one_line
        from factorio_agent import orbital_resupply as rr

        if not LuaRuntime:
            self.skipTest("Lua runtime required")
        lua = LuaRuntime()
        lua.execute("""
function success(q) q.ok=true;return q end
function failure(reason)return {ok=false,reason=reason}end
defines={inventory={hub_main=1}}
iron=19
tech={name="speed-module-2",researched=false}
f={rockets_launched=3,research_queue={},technologies={[tech.name]=tech}}
hub={valid=true,get_inventory=function()return {get_item_count=function()return iron end}end}
d={first_rocket_launch={platform={index=1,valid=true,hub=hub}},orbital_return={platform=1},
 orbital_workshop={platform_index=1,ordered=true,baseline=2},orbital_science={platform=1}}
""")
        survey = _one_line(rr.SURVEY)
        self.assertFalse(lua.execute(survey).ok)
        lua.execute("f.research_queue={tech}")
        self.assertTrue(lua.execute(survey).ok)
        lua.execute("iron=20")
        self.assertFalse(lua.execute(survey).ok)
        lua.execute("tech.researched=true; f.research_queue={}")
        self.assertTrue(lua.execute(survey).ok)

    def test_ammo_wait_only_allows_delivery_for_current_funded_owner(self):
        from unittest.mock import patch
        from factorio_agent import orbital_resupply as rr

        trip = dict(loaded=True, ordered=True, baseline=3, previous=2, launches=4)
        self.obs["research"] = rr.TECH
        owner = "orbital_resupply"
        with patch.object(rr, "_flight", return_value=trip), patch.object(science, "step") as step:
            step.return_value = dict(type="take", item=science.PACK)
            self.assertIsNone(rr.lab_delivery(self.ex, self.obs, "mining_outpost"))
            self.assertIs(rr.lab_delivery(self.ex, self.obs, owner), step.return_value)
            step.return_value = dict(type="research_queue")
            self.assertIsNone(rr.lab_delivery(self.ex, self.obs, owner))
            step.return_value = dict(type="insert", item=science.PACK)
            trip["launches"] = 3
            self.assertIsNone(rr.lab_delivery(self.ex, self.obs, owner))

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

    def test_logistics_research_uses_its_own_orbital_consumption(self):
        from factorio_agent.handlers.utility import logistics_step, logistics_proof
        from factorio_agent.orbital_intake import BUILD, SURVEY

        self.assertIn("orbital_logistics", RESEARCH_CAPABILITIES)
        self.assertIn("circuit_set_filters=true", BUILD)
        self.assertIn("row.intake", SURVEY)
        self.now.update(stock=500, needed=500, requested=1000)
        with patch("factorio_agent.orbital_intake.install", return_value=None):
            self.assertEqual(logistics_step(self.ex, self.obs, {})["technologies"], ["logistic-system"])
        self.now.update(done=True, tick=30, consumed=503)
        self.assertEqual(logistics_proof(self.ex, self.obs, {}, {})["consumed"], 500)

    def test_discovery_raises_pad_request_and_requires_separate_native_consumption(self):
        from factorio_agent.handlers.utility import VULCANUS, thruster_proof, vulcanus_proof, vulcanus_step

        self.assertIn("discover_vulcanus", RESEARCH_CAPABILITIES)
        self.now.update(stock=500, needed=1000, requested=500)
        request = vulcanus_step(self.ex, self.obs, {})
        self.assertEqual(
            (request["type"], request["technology"], request["target"]), ("orbital_return", VULCANUS, 1000)
        )
        self.now.update(stock=1000, requested=1000)
        self.assertEqual(vulcanus_step(self.ex, self.obs, {})["technologies"], [VULCANUS])
        self.now.update(done=True, tick=30)
        self.assertIsNone(vulcanus_proof(self.ex, self.obs, {}, {}))
        self.now.update(consumed=1003)
        self.assertEqual(vulcanus_proof(self.ex, self.obs, {}, {})["consumed"], 1000)
        self.assertIsNone(thruster_proof(self.ex, self.obs, {}, {}))

    def test_thruster_requires_its_own_funded_checkpoint_and_native_completion(self):
        from factorio_agent.handlers.utility import thruster_step, thruster_proof, THRUSTER

        self.assertIn("orbital_thruster", RESEARCH_CAPABILITIES)
        self.now.update(stock=250, needed=500, requested=250)
        request = thruster_step(self.ex, self.obs, {})
        self.assertEqual((request["type"], request["technology"], request["target"]), ("orbital_return", THRUSTER, 500))
        self.now.update(requested=500, stock=500)
        self.assertEqual(thruster_step(self.ex, self.obs, {})["technologies"], [THRUSTER])
        self.now.update(tick=20, done=True)
        self.assertIsNone(thruster_proof(self.ex, self.obs, {}, {}))
        self.now.update(consumed=503)
        self.assertEqual(thruster_proof(self.ex, self.obs, {}, {})["consumed"], 500)
        self.assertIsNone(science.proof(self.ex, self.obs))
        self.now.update(unit=8)
        self.assertIsNone(thruster_proof(self.ex, self.obs, {}, {}))

    def test_staged_packs_fund_thruster_once_per_powered_bound_lab(self):
        from factorio_agent.handlers.utility import THRUSTER_FILE, THRUSTER

        def step():
            return science.step(self.ex, self.obs, tech=THRUSTER, file=THRUSTER_FILE)

        self.now.update(stock=490, needed=500, requested=500)
        foreign, first, last = self.obs["entities"]
        foreign["inventory"][science.PACK] = 100
        first["inventory"][science.PACK] = 5
        last["inventory"][science.PACK] = 5
        last["electric_network_connected"] = False
        self.obs["entities"].append(dict(first))
        self.assertEqual(step()["status"], "waiting")
        last["electric_network_connected"] = True
        self.assertEqual(step()["technologies"], [THRUSTER])
        self.assertEqual(self.now["stock"], 490)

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

    def test_space_packs_go_to_ready_lab_and_can_move_when_pad_runs_out(self):
        self.ex.game.backend = "assisted"
        self.ex.catalog.technologies = {
            science.TECH: dict(ingredients=[dict(name="chemical-science-pack"), dict(name=science.PACK)])
        }
        self.obs.update(research=science.TECH, research_queue=[science.TECH], inventory={science.PACK: 5})
        _, donor, receiver = self.obs["entities"]
        receiver["inventory"]["chemical-science-pack"] = 2
        donor["status_name"] = receiver["status_name"] = "missing_science_packs"
        self.assertEqual(science.step(self.ex, self.obs)["unit_number"], 5)
        self.obs["inventory"].clear()
        self.now["stock"] = 0
        donor["inventory"][science.PACK] = 8
        action = science.step(self.ex, self.obs)
        self.assertEqual(action["type"], "balance_space_packs")
        self.assertEqual((action["source"]["unit_number"], action["destination"]["unit_number"]), (4, 5))
        donor["inventory"][science.PACK] = 5
        self.assertEqual(science.step(self.ex, self.obs)["status"], "waiting")

    def test_native_transfer_rechecks_lab_before_moving_a_stack(self):
        from test_v2_rocket_stages import LuaRuntime, _one_line

        if not LuaRuntime:
            self.skipTest("Lua runtime required")
        lua = LuaRuntime()
        lua.execute("""
function success(q)return q end
function failure(reason)return {reason=reason} end
d={world_id="w",orbital_return={unit=7}}
x={world_id="w",pad=7,technology="t",count=5,source={position=1,unit_number=1},destination={position=2,unit_number=2}}
defines={inventory={lab_input=1},entity_status={missing_science_packs=2}}
f={current_research={name="t",research_unit_ingredients={{name="space-science-pack",amount=1},{name="blue",amount=1}}}}
stack={name="space-science-pack",valid_for_read=true,quality={name="normal"},count=8}
src={stack,get_item_count=function(i)if i.name=="blue" then return 0 end return stack.count end}
blue=0
dst={{transfer_stack=function(s,n)s.count=s.count-n end},
 get_item_count=function(i)if i.name=="blue" then return blue end return 0 end}
function target(p,n)return {unit_number=p,force=f,status=2,is_connected_to_electric_network=function()return true end,
 get_inventory=function()if p==1 then return src else return dst end end} end
""")
        self.assertEqual(lua.execute(_one_line(science.BALANCE)).status, "waiting")
        self.assertEqual(lua.eval("stack.count"), 8)
        lua.execute("blue=1")
        self.assertEqual(lua.execute(_one_line(science.BALANCE)).moved, 5)
        self.assertEqual(lua.eval("stack.count"), 3)
        self.assertEqual(lua.execute(_one_line(science.BALANCE)).status, "waiting")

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
