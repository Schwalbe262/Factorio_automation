import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from factorio_agent import orbital_cycle as cycle

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


@unittest.skipUnless(LuaRuntime, "requires Lua")
class OrbitalCycleTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime()
        self.lua.execute("""
function success(t)t.ok=true return t end
function failure(r)return {ok=false,reason=r} end
defines={inventory={hub_main=1,asteroid_collector_output=2,crafter_input=3,crafter_output=4,rocket_silo_rocket=5},
 rocket_silo_status={rocket_ready=1},cargo_destination={station=1}}
f={rockets_launched=4,technologies={["productivity-module-2"]={researched=true}},
 recipes={["oxide-asteroid-crushing"]={enabled=true},["carbonic-asteroid-crushing"]={enabled=true}}}
items={ice=23,carbon=178}
store={count_empty_stacks=function()return 30 end,get_item_count=function(v)return items[v.name] or 0 end}
raw={count_empty_stacks=function()return 0 end,get_item_count=function(n)return n=="carbonic-asteroid-chunk" and 19 or 0 end}
collector={unit_number=4,force=f,get_inventory=function()return raw end,
 get_filter=function()return gather end,set_filter=function(i,v)gather={name=v} end}
arm={direction=0,force=f,use_filters=true,inserter_filter_mode="whitelist",
 get_filter=function()if pick then return {name=pick} end end,set_filter=function(i,v)pick=v end}
feed={direction=4,force=f,held_stack={valid_for_read=false}}
machine={force=f,unit_number=2,products_finished=100,get_recipe=function()return {name="space-science-pack"}end}
recipe="carbonic-asteroid-crushing"
mill={force=f,unit_number=3,position={x=-6,y=0.5},crafting_progress=0,get_recipe=function()return {name=recipe}end,
 set_recipe=function(v)recipe=v end,get_inventory=function()return {is_empty=function()return true end}end}
surface={find_entity=function(n,q)
 if n=="inserter" then return q.x==0 and arm or feed end
 return ({crusher=mill,["asteroid-collector"]=collector,assembler=machine})[n] end}
hub={force=f,unit_number=1,valid=true,position={x=0},surface=surface,get_inventory=function()return store end}
d={first_rocket_launch={ordered=true,platform={valid=true,index=1,hub=hub},baseline=0,silo_unit_number=9},
 orbital_science={unit=2,hub=1,platform=1,orders={{name="assembler"}}},
 orbital_crushing={unit=3,platform=1,recipe=recipe},orbital_collection={site={position={x=0},
 direction=0,platform_index=1,collector_unit=4}},orbital_collector={site={}},orbital_crusher={site={}},
 orbital_resupply={ordered=true,baseline=3,platform_index=1}}
inv={get_item_count=function()return 100 end,remove=function(v)return v.count end}
cargo={valid=true,get_contents=function()return {} end,insert=function(v)return v.count end,get_item_count=function()return 100 end}
function target()return {unit_number=9,force=f,rocket_silo_status=1,get_inventory=function()return cargo end,
 launch_rocket=function()return true end}end
""")

    def survey(self):
        self.lua.globals().x = self.lua.execute(cycle.SURVEY)
        return self.lua.globals().x

    def test_switches_only_after_drain_and_stops_at_target(self):
        for op in ("collector", "intake"):
            self.assertEqual(self.survey().operation, op)
            self.assertTrue(self.lua.execute(cycle.ADJUST).ok)
        self.lua.execute("mill.crafting_progress=0.4")
        self.assertIsNone(self.survey().operation)
        self.lua.execute("mill.crafting_progress=0")
        self.assertEqual(self.survey().operation, "recipe")
        self.assertTrue(self.lua.execute(cycle.ADJUST).ok)
        self.assertEqual(self.lua.globals().recipe, "oxide-asteroid-crushing")
        self.lua.execute("items.ice=85")
        self.assertEqual(self.survey().intake, "closed")
        self.assertTrue(self.lua.execute(cycle.ADJUST).ok)
        self.assertIsNone(self.survey().operation)
        self.lua.execute("items.carbon=10")
        self.assertEqual(self.survey().wanted, "carbonic-asteroid-chunk")

    def test_revalidates_before_changes(self):
        self.survey()
        self.lua.execute("items.ice=120")
        self.assertEqual(self.lua.execute(cycle.ADJUST).reason, "cycle_demand_changed")
        self.assertIsNone(self.lua.globals().gather)
        self.lua.execute("collector.unit_number=12")
        self.assertFalse(self.survey().ok)

    def test_new_flight_waits_for_paid_output_and_space(self):
        for _ in range(2):
            self.assertTrue(self.survey().supply)
            self.assertEqual(self.lua.execute(cycle.SEND).reason, "orbital_item_loaded")
            self.assertTrue(self.survey().loaded)
            self.assertEqual(self.lua.execute(cycle.SEND).reason, "orbital_launch_ordered")
            self.assertFalse(self.survey().supply)
            self.lua.execute("f.rockets_launched=f.rockets_launched+1")
            self.assertFalse(self.survey().supply)
            self.lua.execute("machine.products_finished=machine.products_finished+50")
        self.lua.execute("store.count_empty_stacks=function()return 6 end")
        self.assertFalse(self.survey().supply)

    def test_verified_output_reopens_freight_while_ground_research_waits(self):
        self.lua.execute(
            'f.technologies["productivity-module-2"].researched=false; d.orbital_science.products=1; machine.products_finished=90'
        )
        self.assertFalse(self.survey().supply)
        self.lua.execute("machine.products_finished=91")
        self.assertTrue(self.survey().supply)
        self.lua.execute('items["space-science-pack"]=200')
        self.assertFalse(self.survey().supply)

    def test_prepare_parts_before_hub_drains_without_loading_or_reordering(self):
        self.lua.execute(
            'f.technologies["productivity-module-2"].researched=false; d.orbital_science.products=1; machine.products_finished=75; items["iron-plate"]=50'
        )
        self.assertFalse(self.survey().prepare)
        self.lua.execute("machine.products_finished=76")
        early = self.survey()
        self.assertTrue(early.prepare)
        self.assertFalse(early.supply)
        self.assertEqual(self.lua.execute(cycle.SEND).reason, "cycle_stock_changed")
        ex = SimpleNamespace(game=Mock(), _rocket_silo=Mock(), _rocket_parts=Mock(), _rocket_launch=Mock())
        silo = dict(unit_number=9, rocket_silo_status="building_rocket")
        ex._rocket_silo.return_value.silo.return_value = (silo, None)
        obs = dict(
            tick=600,
            launch=dict(
                status="succeeded",
                ordered=True,
                baseline=0,
                platform_hub_valid=True,
                platform_index=1,
                rockets_launched=4,
                silo_unit_number=9,
            ),
        )
        ex.game.query.return_value = dict(dict(early), operation=None)
        _, offer = cycle.control(ex, obs)
        ex._rocket_parts.return_value.step.return_value = dict(type="insert", item="rocket-fuel")
        self.assertEqual(cycle.freight(ex, obs, offer)["item"], "rocket-fuel")
        silo["rocket_silo_status"] = "rocket_ready"
        self.assertIsNone(cycle.freight(ex, obs, offer))
        ex._rocket_launch.assert_not_called()
        self.lua.execute('machine.products_finished=91; items["iron-plate"]=20')
        self.assertFalse(self.survey().supply)
        self.lua.execute('items["iron-plate"]=19')
        for reason in ("orbital_item_loaded", "orbital_launch_ordered"):
            self.assertTrue(self.survey().supply)
            self.assertEqual(self.lua.execute(cycle.SEND).reason, reason)
        self.lua.execute("machine.products_finished=116")
        self.assertFalse(self.survey().prepare)
        self.lua.execute("f.rockets_launched=5")
        self.assertTrue(self.survey().prepare)
        self.assertFalse(self.survey().supply)
        self.lua.execute("machine.products_finished=141")
        self.assertTrue(self.survey().supply)

    def test_repeated_demand_reversals_without_operator(self):
        for i in range(6):
            oxide = i % 2 == 0
            self.lua.execute("items.ice,items.carbon=" + ("10,120" if oxide else "120,10"))
            self.lua.execute("raw.count_empty_stacks=function()return 3 end")
            for _ in range(4):
                if not self.survey().operation:
                    break
                self.assertTrue(self.lua.execute(cycle.ADJUST).ok)
            self.assertIsNone(self.survey().operation)
            kind = "oxide" if oxide else "carbonic"
            self.assertEqual(self.lua.globals().recipe, kind + "-asteroid-crushing")
            self.assertEqual(self.lua.globals().pick, kind + "-asteroid-chunk")
            self.assertEqual(self.lua.globals().gather.name, self.lua.globals().pick)

    def test_action_and_throttle(self):
        ex = SimpleNamespace(game=Mock())
        ex.game.query.return_value = dict(self.survey())
        obs = dict(
            tick=1,
            launch=dict(
                status="succeeded",
                ordered=True,
                platform_hub_valid=True,
                baseline=0,
                rockets_launched=4,
                platform_index=1,
            ),
        )
        from factorio_agent.executors import StarterExecutors

        self.assertEqual(StarterExecutors.step(ex, "orbital_resupply", obs)["type"], "orbital_cycle")
        self.assertEqual(cycle.control(ex, obs), (None, None))
        ex.game.query.assert_called_once()

    def test_two_bus_batches_then_load_before_other_plate_consumers(self):
        ex = SimpleNamespace(game=Mock(), _rocket_silo=Mock(), _rocket_launch=Mock())
        ex.game.query.return_value = dict(ok=True, platform_index=1, supply=True, loaded=False, launches=4)
        ex._rocket_silo.return_value.silo.return_value = (
            dict(unit_number=9, rocket_silo_status="rocket_ready", position={}),
            None,
        )
        ex._rocket_launch.return_value.supply.next.return_value = dict(type="take_many", item="iron-plate", count=50)
        launch = dict(
            status="succeeded",
            ordered=True,
            platform_hub_valid=True,
            baseline=0,
            rockets_launched=4,
            platform_index=1,
            silo_unit_number=9,
        )
        for count, kind in [(0, "take_many"), (50, "take_many"), (100, "orbital_freight")]:
            obs = dict(tick=100 + count, launch=launch, inventory={"iron-plate": count})
            adjustment, offer = cycle.control(ex, obs)
            self.assertIsNone(adjustment)
            self.assertEqual(cycle.freight(ex, obs, offer)["type"], kind)
        self.assertEqual(cycle.control(ex, obs), (None, None))
