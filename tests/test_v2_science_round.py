import unittest
from types import SimpleNamespace as NS

from factorio_agent import production_science as ps
from factorio_agent.core.deterministic_science import SCIENCE_ROUND
from test_v2_rocket_stages import LuaRuntime, _one_line


class ScienceRound(unittest.TestCase):
    def test_outputs_can_supply_same_round_without_double_spending(self):
        ex = NS(
            catalog=NS(
                recipes={
                    ps.PACK: dict(ingredients=[dict(name=ps.RAIL, amount=30)]),
                    ps.RAIL: dict(ingredients=[]),
                }
            )
        )
        obs = dict(inventory={ps.RAIL: 10, ps.PACK: 2}, world_id="w")
        rail = dict(
            name=ps.MACHINE,
            unit_number=1,
            position=dict(x=1, y=1),
            recipe=ps.RAIL,
            output_inventory={ps.RAIL: 20},
            inventory={ps.RAIL: 20},
        )
        pack = dict(rail, recipe=ps.PACK, unit_number=2, output_inventory={ps.PACK: 3}, inventory={ps.PACK: 3})
        other = dict(pack, unit_number=3, output_inventory={}, inventory={})
        lab = dict(name="lab", unit_number=4, position=dict(x=5, y=1), inventory={})
        action = ps._bank_round(ex, obs, [rail, pack, other], [lab])
        self.assertEqual(
            [(m["type"], m["item"], m["count"]) for m in action["moves"]],
            [("take", ps.RAIL, 20), ("take", ps.PACK, 3), ("insert", ps.PACK, 5), ("insert", ps.RAIL, 30)],
        )
        self.assertEqual(obs["inventory"], {ps.RAIL: 10, ps.PACK: 2})
        self.assertIsNone(ps._bank_round(ex, obs, [other], []))

    def test_complete_one_pack_before_opening_another(self):
        ex = NS(
            catalog=NS(
                recipes={ps.PACK: dict(ingredients=[dict(name=ps.MODULE, amount=1), dict(name=ps.FURNACE, amount=1)])}
            )
        )
        obs = dict(inventory={ps.MODULE: 1}, world_id="w")
        first = dict(name=ps.MACHINE, unit_number=1, position=dict(x=1, y=1), recipe=ps.PACK, inventory={})
        ready = dict(first, unit_number=2, inventory={ps.FURNACE: 1}, products_finished=15)
        self.assertEqual(ps._bank_round(ex, obs, [first, ready], [])["unit_number"], 2)

    def test_processor_surplus_requires_published_lane_and_preserves_reserve(self):
        from unittest.mock import patch
        from factorio_agent.construction_supply import validate_take_many

        belts = [
            dict(
                name="transport-belt",
                unit_number=i + 1,
                position=dict(x=i + 0.5, y=1.5),
                direction=4,
                belt_inventory={"advanced-circuit": 8},
            )
            for i in range(4)
        ]
        obs = dict(world_id="w", entities=belts)
        plan = dict(entities=belts)
        blocks = {"production_row_processing-unit": plan}
        ex = NS(production_rows=NS(_board=lambda o: dict(blocks=blocks)))
        with (
            patch("factorio_agent.rocket_feed.launch_verified", return_value=True),
            patch("factorio_agent.circuit_split._commissioned_feed", return_value=(dict(plan=plan), {})),
        ):
            action = ps._processor_surplus(ex, obs)
            validate_take_many(action)
            self.assertEqual(action["count"], 12)
            obs["entities"] = belts[:3]
            self.assertIsNone(ps._processor_surplus(ex, obs))
            obs["entities"] = belts
            belts.extend(
                dict(
                    belts[0],
                    unit_number=i + 1,
                    position=dict(x=i + 0.5, y=1.5),
                    belt_inventory={"electronic-circuit": 8},
                )
                for i in range(4, 31)
            )
            action = ps._processor_surplus(ex, obs, green=True)
            validate_take_many(action)
            self.assertEqual((action["item"], action["count"]), ("electronic-circuit", 16))
            belts.pop()
            self.assertIsNone(ps._processor_surplus(ex, obs, green=True))
            blocks.clear()
            self.assertIsNone(ps._processor_surplus(ex, obs))

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_checks_all_targets_before_payment_and_handles_partial_capacity(self):
        lua = LuaRuntime()
        lua.execute("""
function failure(r) return {ok=false,reason=r} end
function success(v) v.ok=true;return v end
function inventory(n,limit)
 local t={n=n}
 t.get_item_count=function(q)assert(q.quality=="normal");return t.n end
 t.remove=function(q)local m=math.min(q.count,t.n);t.n=t.n-m;return m end
 t.insert=function(q)local m=math.min(q.count,limit-t.n);t.n=t.n+m;return m end
 return t
end
d={world_id="w"}; f={};inv=inventory(0,100);src=inventory(5,10);dest=inventory(0,2)
defines={inventory={crafter_output=1,lab_input=2}}
function target(p,n)
 return {name=n,unit_number=p,force=f,is_connected_to_electric_network=function()return true end,
 get_recipe=function()return {name=recipe or "production-science-pack"} end,get_inventory=function(i)return i==1 and src or dest end}
end
x={world_id="w",moves={
 {world_id="w",name="assembling-machine-2",position=1,unit_number=1,type="take",inventory="crafter_output",
 expected_recipe="production-science-pack",item="production-science-pack",count=5},
 {world_id="w",name="lab",position=2,unit_number=3,type="insert",inventory="lab_input",item="production-science-pack",count=5}}}
""")

        def act():
            return lua.execute(_one_line(SCIENCE_ROUND))

        lua.execute("""
old_x=x;old_target=target;defines.inventory.fuel=3;defines.entity_status={no_fuel=9}
x={district_fuel=true,world_id="w",moves={}};inv.n=32;burners={inventory(0,8),inventory(0,8)}
for i=1,2 do
 x.moves[i]={world_id="w",unit_number=i,position=i,type="insert",name="stone-furnace",
 inventory="fuel",item="coal",count=8,expected_recipe="copper-plate"}
end
function target(p,n)
 return {name=n,unit_number=p,force=f,status=9,get_recipe=function()return {name=p==1 and "copper-plate" or "iron-plate"}end,
 get_inventory=function()return burners[p]end}
end
""")
        self.assertEqual(act().reason, "district_fuel_changed")
        self.assertEqual(lua.eval("inv.n"), 32)
        lua.execute('x.moves[2].expected_recipe="iron-plate"')
        self.assertEqual(act().moved, 16)
        self.assertEqual(act().reason, "district_fuel_reserve")
        lua.execute("x=old_x;target=old_target;inv.n=0")
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("src.n"), 5)
        lua.execute('x.moves[2].unit_number=2;x.moves[1].item="rail"')
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("src.n"), 5)
        lua.execute('x.moves[1].item="production-science-pack"')
        self.assertEqual(act().moved, 7)
        self.assertEqual(lua.execute("return src.n,inv.n,dest.n"), (0, 3, 2))
        self.assertEqual(act().status, "waiting")
        lua.execute("""recipe="utility-science-pack";src.n=5;dest.n=0
x.moves[1].expected_recipe=recipe;x.moves[1].item=recipe;x.moves[2].item=recipe""")
        self.assertEqual(act().moved, 7)
        lua.execute('''recipe="battery";src.n=4;dest.n=0;x.moves[1].name="chemical-plant"
x.moves[1].expected_recipe=recipe;x.moves[1].item=recipe;x.moves[2].item="battery"''')
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("src.n"), 4)
        lua.execute('x.moves[2].item="utility-science-pack";x.moves[1].item="iron-plate"')
        self.assertFalse(act().ok)
        lua.execute('x.moves[1].item="battery"')
        self.assertTrue(act().ok)
        lua.execute("""recipe="logistic-science-pack";inv.n=20;dest.n=0;defines.inventory.crafter_input=3
for _,m in ipairs(x.moves)do m.name="assembling-machine-1";m.type="insert";m.expected_recipe=recipe
m.inventory="crafter_input";m.item="transport-belt";m.count=10 end
x.moves[2].item="iron-plate" """)
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("inv.n"), 20)
        lua.execute('x.moves[2].item="inserter";x.moves[1].count=11')
        self.assertFalse(act().ok)
        lua.execute("x.moves[1].count=10")
        self.assertEqual(act().moved, 2)
        lua.execute("""recipe="advanced-circuit";inv.n=20;dest=inventory(0,20)
for _,m in ipairs(x.moves)do m.expected_recipe=recipe;m.item="electronic-circuit" end
x.moves[2].count=9""")
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("inv.n"), 20)
        lua.execute('x.moves[2].count=10;x.moves[2].item="iron-plate"')
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("inv.n"), 20)
        lua.execute('x.moves[2].item="electronic-circuit"')
        self.assertEqual(act().moved, 20)
        self.assertEqual(lua.execute("return inv.n,dest.n"), (0, 20))
        lua.execute("""recipe="battery";inv.n=40;dest=inventory(0,40)
for _,m in ipairs(x.moves)do m.name="chemical-plant";m.expected_recipe=recipe;m.item="iron-plate";m.count=20 end
x.moves[2].item="sulfuric-acid" """)
        self.assertFalse(act().ok)
        lua.execute('x.moves[2].item="copper-plate";x.moves[2].count=21')
        self.assertFalse(act().ok)
        self.assertEqual(lua.eval("inv.n"), 40)
        lua.execute("x.moves[2].count=20")
        self.assertEqual(act().moved, 40)
        self.assertEqual(lua.execute("return inv.n,dest.n"), (0, 40))
