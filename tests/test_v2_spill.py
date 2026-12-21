from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from factorio_agent.core.deterministic_spill import PICKUP
from factorio_agent.power_layout import V2FactoryBuilder
from test_v2_rocket_stages import LuaRuntime, _one_line


class Spill(unittest.TestCase):
    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_mine_collector_accepts_only_its_ore_and_matching_ghost(self):
        from factorio_agent.core.deterministic_spill import CABLE_PICKUP

        lua = LuaRuntime()
        lua.execute("""
function failure(reason)return reason end
item="transport-belt"
d={world_id="w"}
x={name=item,world_id="w",position={x=0,y=0},mine_ghost=42,mine_cargo="iron-ore",mining_resource="iron-ore"}
rows={{type="resource",name="iron-ore"},{type="entity-ghost",unit_number=42}}
s={find_entities_filtered=function()return rows end}
""")
        self.assertIsNone(lua.execute(CABLE_PICKUP))
        lua.execute('rows[1].name="coal"')
        self.assertEqual(lua.execute(CABLE_PICKUP), "cable_site_obstructed")
        lua.execute('rows[1].name="iron-ore";rows[2].unit_number=43')
        self.assertEqual(lua.execute(CABLE_PICKUP), "cable_site_obstructed")

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_circuit_rebuild_validates_entire_mixed_spill_before_pickup(self):
        from factorio_agent.core.deterministic_spill import CIRCUIT_PICKUP

        lua = LuaRuntime()
        lua.execute("""
function failure(reason)return {ok=false,reason=reason}end
function success(q)q.ok=true;return q end
item="assembling-machine-1"
proto={type="assembling-machine"}
d={world_id="w"}
x={world_id="w",name=item,position={x=0,y=0}}
moved=0
function stack(name)
 return {type="item-entity",position={x=1,y=1},destroy=function()end,
 stack={name=name,count=1,quality={name="normal"},valid_for_read=true}}
end
rows={stack("copper-cable"),stack("coal")}
s={find_entities_filtered=function(q)return rows end}
inv={get_insertable_count=function()return 10 end,insert=function(st)moved=moved+st.count;return st.count end}
""")
        body = _one_line(CIRCUIT_PICKUP + "return success{}")
        self.assertFalse(lua.execute(body).ok)
        self.assertEqual(lua.eval("moved"), 0)
        lua.execute('rows[2]=stack("iron-plate")')
        self.assertTrue(lua.execute(body).ok)
        self.assertEqual(lua.eval("moved"), 2)

    @patch("factorio_agent.planning.preflight", return_value=dict(ok=True))
    def test_restore_only_verified_dry_plant_with_same_feed_and_world(self, check):
        from factorio_agent.power_layout import restore_starter_steam

        specs = [
            dict(name=n, position=dict(x=i + 0.5, y=0.5), direction=0)
            for i, n in enumerate(("burner-inserter", "steam-engine", "offshore-pump", "boiler", "pipe"))
        ]
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            power_verified_once=True,
            power_mode="belt_fed",
            power_plan=dict(entities=specs),
        )
        builder = SimpleNamespace(state=state, ensure_plan=Mock(return_value=dict(type="build")))
        ex = SimpleNamespace(builder=builder, catalog=SimpleNamespace(fingerprint="c"), game=Mock())
        live = [dict(m, unit_number=i + 1, status_name="no_input_fluid") for i, m in enumerate(specs[:3])]
        obs = dict(world_id="w", tick=20, entities=live)
        self.assertIsNone(restore_starter_steam(ex, dict(obs, world_id="another")))
        self.assertEqual(restore_starter_steam(ex, obs)["type"], "build")
        self.assertEqual(builder.ensure_plan.call_args.args[1]["entities"], [specs[-1]])
        live.append(dict(specs[-1], unit_number=4, fluids={"water": 50}))
        obs["tick"] += 300
        check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="item-on-ground")
        self.assertEqual(restore_starter_steam(ex, obs)["type"], "build")
        self.assertEqual(builder.ensure_plan.call_args.args[1]["entities"], [specs[-2]])
        obs["tick"] += 300
        live[-1]["fluids"] = {"crude-oil": 1}
        self.assertIsNone(restore_starter_steam(ex, obs))
        obs["tick"] += 300
        live.pop(0)
        self.assertIsNone(restore_starter_steam(ex, obs))

    def test_single_stack_and_paid_machine_required(self):
        builder = V2FactoryBuilder.__new__(V2FactoryBuilder)
        row = dict(name="item-on-ground", item="transport-belt", position=dict(x=3, y=4), count=1, quality="normal")
        builder.game = SimpleNamespace(backend="assisted", query=lambda body: dict(ok=True, world_id="w", ground=[row]))
        m = dict(name="assembling-machine-1", position=dict(x=3, y=5))
        obs = dict(world_id="w", inventory={})

        def choose():
            return builder._recover_resource_cell_obstruction(obs, {}, m)

        self.assertEqual(choose()["type"], "take")
        obs["inventory"][m["name"]] = 1
        self.assertEqual(choose()["pickup_spill"], row)
        pipe = dict(row, item="pipe", position=dict(x=4, y=4))
        builder.game.query = lambda body: dict(ok=True, world_id="w", ground=[pipe, row])
        self.assertEqual(choose()["additional_spills"], [pipe])
        row["quality"] = "rare"
        self.assertEqual(choose()["type"], "take")

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_cable_pickup_checks_whole_tile_before_any_transfer(self):
        from factorio_agent.core.deterministic_spill import CABLE_PICKUP

        lua = LuaRuntime()
        lua.execute("""
function failure(q)return {ok=false,reason=q}end
function success(q)q.ok=true;return q end
d={world_id="w"}
item="transport-belt"
x={world_id="w",position={x=-1.5,y=0.5},name=item}
held=0
function cable(px)
 local r={type="item-entity",position={x=px,y=0.5},stack={name="copper-cable",quality={name="normal"},count=2,valid_for_read=true}}
 r.destroy=function()r.removed=true end
 return r
end
rows={cable(-1.8),cable(-1.1),cable(-0.99)}
s={find_entities_filtered=function(q)return rows end}
inv={get_insertable_count=function()return 50 end,insert=function(st)held=held+st.count;return st.count end}
""")

        def run():
            return lua.execute(_one_line(CABLE_PICKUP + "return success{status='build'}"))

        lua.execute("rows[4]={type='resource'}")
        self.assertFalse(run().ok)
        lua.execute("rows[4]=nil;rows[2].stack.name='iron-plate'")
        self.assertFalse(run().ok)
        self.assertEqual(lua.eval("held"), 0)
        lua.execute("rows[2].stack.name='copper-cable'")
        self.assertEqual(run().status, "build")
        self.assertEqual(lua.eval("held"), 4)
        self.assertTrue(lua.eval("rows[1].removed and rows[2].removed and not rows[3].removed"))
        lua.execute("""
held=0;f={}
x.copper_peer={position={x=0.5,y=0.5},unit_number=99,span=2,direction=12}
item="underground-belt";x.name=item;x.direction=12;x.belt_to_ground_type="output"
peer={unit_number=99,force=f,position=x.copper_peer.position,direction=12,belt_to_ground_type="input",
 prototype={max_underground_distance=5},underground_belt_neighbour={}}
function target(p,n)return peer end
rows={cable(-1.8)}
""")
        self.assertFalse(run().ok)
        lua.execute("peer.underground_belt_neighbour=nil")
        self.assertFalse(run().ok)
        self.assertEqual(lua.eval("held"), 0)
        lua.execute("rows[1].stack.name='copper-plate'")
        self.assertEqual(run().status, "build")
        self.assertEqual(lua.eval("held"), 2)
        lua.execute("""
item="transport-belt";x.name=item;x.belt_to_ground_type=nil;x.copper_peer=nil
x.science_mix={{position=1,unit_number=5},{position=2,unit_number=6}}
function target(p,n)return {force=f,direction=12,unit_number=p+4} end
rows={cable(-1.8),cable(-1.2)}
rows[1].stack.name="copper-plate"
""")
        self.assertFalse(run().ok)
        self.assertEqual(lua.eval("held"), 2)
        lua.execute('rows[2].stack.name="iron-gear-wheel";x.science_mix[1].unit_number=3')
        self.assertFalse(run().ok)
        lua.execute("x.science_mix[1].unit_number=5")
        self.assertEqual(run().status, "build")
        self.assertEqual(lua.eval("held"), 6)
        lua.execute("""
x.science_mix=nil;x.steam_ghost=77
rows={cable(-1.8),{type="entity-ghost",unit_number=77}}
""")
        self.assertFalse(run().ok)
        lua.execute('rows[1].stack.name="coal";rows[2].unit_number=78')
        self.assertFalse(run().ok)
        self.assertEqual(lua.eval("held"), 6)
        lua.execute("rows[2].unit_number=77")
        self.assertEqual(run().status, "build")
        self.assertEqual(lua.eval("held"), 8)
        lua.execute("""
x.steam_ghost=nil;x.plastic_coal_gap={{position=1,unit_number=5},{position=2,unit_number=6}}
rows={cable(-1.8)}
""")
        self.assertFalse(run().ok)
        lua.execute('rows[1].stack.name="coal";x.plastic_coal_gap[2].unit_number=7')
        self.assertFalse(run().ok)
        self.assertEqual(lua.eval("held"), 8)
        lua.execute("x.plastic_coal_gap[2].unit_number=6")
        self.assertEqual(run().status, "build")
        self.assertEqual(lua.eval("held"), 10)
        lua.execute("rows={};x.direction=8;x.plastic_coal_gap[1].direction=12;x.plastic_coal_gap[2].direction=8")
        self.assertFalse(run().ok)
        lua.execute("function target(p,n)return {force=f,direction=p==1 and 12 or 8,unit_number=p+4} end")
        self.assertEqual(run().status, "build")

    @unittest.skipUnless(LuaRuntime, "Lua runtime required")
    def test_preserve_stack_until_pickup_and_stop_on_changed_site(self):
        lua = LuaRuntime()
        lua.execute("""
function failure(reason)return {ok=false,reason=reason}end
function success(q)q.ok=true;return q end
proto={type="assembling-machine",collision_box={left_top={x=-1,y=-1},right_bottom={x=1,y=1}}}
item="assembling-machine-1"
x={name=item,position={x=0,y=0},pickup_spill={name="item-on-ground",position={x=0,y=0},item="transport-belt",count=2,quality="normal"}}
row={type="item-entity",position=x.position,stack={quality={name="normal"},prototype={type="item"},name="transport-belt",valid_for_read=true,count=2}}
function row.destroy()removed=true end
rows={row}
s={find_entities_filtered=function(q)return rows end}
inv={get_insertable_count=function()return 10 end,insert=function(stack)return capacity end}
""")

        def act():
            return lua.execute(_one_line(PICKUP + "return success{status='build'}"))

        lua.execute("rows[2]={type='resource'}")
        self.assertFalse(act().ok)
        lua.execute("rows[2]=nil;capacity=1")
        self.assertEqual(act().status, "waiting")
        self.assertEqual(lua.eval("row.stack.count"), 1)
        self.assertFalse(act().ok)
        lua.execute("x.pickup_spill.count=1")
        lua.execute("""
second={type="item-entity",position={x=0,y=1},stack={quality={name="normal"},prototype={type="item"},
 name="pipe",valid_for_read=true,count=1},destroy=function()removed_pipe=true end}
rows={row,second}
x.additional_spills={{name="item-on-ground",position=second.position,item="pipe",count=2,quality="normal"}}
""")
        self.assertFalse(act().ok)
        self.assertFalse(lua.eval("removed"))
        lua.execute("x.additional_spills[1].count=1;rows={second,row}")
        self.assertEqual(act().status, "build")
        self.assertTrue(lua.eval("removed_pipe"))
        self.assertTrue(lua.eval("removed"))
        lua.execute("""
rows={row};x.additional_spills=nil
removed=false
proto.type="boiler"
proto.collision_box={left_top={x=-1.4,y=-.9},right_bottom={x=1.4,y=.9}}
x.name="boiler";item=x.name;x.direction=4
s.find_entities_filtered=function(q)assert(q.area[1][1]==-.9 and q.area[1][2]==-1.4);return rows end
""")
        self.assertFalse(act().ok)
        lua.execute('x.pickup_spill.item="wood";row.stack.name="wood"')
        self.assertEqual(act().status, "build")
        self.assertTrue(lua.eval("removed"))
