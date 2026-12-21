"""Exercise the flattened action and observation against a simulated rail API."""

import json
import unittest

from factorio_agent import freight_train
from factorio_agent.core.deterministic_game import DeterministicGame

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


FIXTURE = """
f={}
s={}
d={world_id="w"}
game={tick=44}
defines={train_state={no_path=1,no_schedule=2}}
home={force=f,unit_number=10,direction=4,connected_rail={position={x=11,y=1}}}
mine={force=f,unit_number=20,direction=12,connected_rail={position={x=-51,y=1}}}
function target(p,name) if p.x==11 then return home else return mine end end
function success(r) r.ok=true return r end
function failure(r) return {ok=false,reason=r} end
stock={locomotive=2,["cargo-wagon"]=1}
inv={remove=function(q) if stock[q.name]<1 then return 0 end stock[q.name]=stock[q.name]-1 return 1 end,
 insert=function(q) stock[q.name]=stock[q.name]+1 end}
a={valid=true,get_main_inventory=function() return inv end}
prototypes={entity={}}
for n,_ in pairs(stock) do prototypes.entity[n]={items_to_place_this={{name=n,count=1}}} end
train={manual_mode=true,id=1,carriages={},speed=0,state=0,get_item_count=function() return 0 end}
coal=0
function s.can_place_entity(q) return true end
function s.find_entities_filtered(q) return nearby or {} end
function s.count_entities_filtered(q) return ore or 0 end
function s.create_entity(q)
 if failed then return nil end
 if uncertain then error("lost") end
 local e={valid=true,force=f,surface=s,unit_number=80+#train.carriages,name=q.name,
 train=train,position=q.position,orientation=q.orientation,get_fuel_inventory=function()
 return {get_item_count=function() return coal end} end}
 table.insert(train.carriages,e)
 return e
end
"""


@unittest.skipIf(LuaRuntime is None, "requires lupa")
class TrainActionTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime()
        self.lua.execute(FIXTURE)
        self.lua.globals().helpers = self.lua.table(
            json_to_table=lambda v: self.lua.table_from(json.loads(v), recursive=True)
        )
        self.args = dict(
            type="commission_freight",
            world_id="w",
            route="a" * 64,
            item="iron-ore",
            home=dict(position=dict(x=11, y=3), unit=10, direction=4),
            mine=dict(position=dict(x=-51, y=-1), unit=20, direction=12),
        )
        self.game = DeterministicGame.__new__(DeterministicGame)
        self.game.backend = "assisted"
        self.game.query = lambda body: dict(self.lua.execute(" ".join(body.splitlines())))
        self.game._record_action = lambda action, result: result

    def act(self, i):
        return self.game.act(dict(self.args, count_stage=i))

    def observe(self):
        return self.game.query(freight_train._body(self.args) + freight_train.OBSERVE)

    def test_pay_once_couple_reverse_and_run(self):
        for i, name in enumerate(("locomotive", "cargo-wagon", "locomotive")):
            self.assertEqual(self.observe()["count"], i)
            self.assertEqual(self.act(i)["paid"], name)
            self.assertFalse(self.act(i)["ok"])
        self.assertEqual(dict(self.lua.globals().stock), {"locomotive": 0, "cargo-wagon": 0})
        self.assertEqual(self.lua.eval("train.carriages[3].orientation"), 0.75)
        self.assertEqual(self.lua.eval("train.carriages[3].position.x"), -5)
        self.assertFalse(self.act(3)["ok"])
        self.lua.execute("coal=4")
        self.assertTrue(self.act(3)["ok"])
        self.assertTrue(self.observe()["running"])
        self.lua.execute("train.station=home")
        self.assertTrue(self.observe()["at_home"])
        self.lua.execute("train.schedule.records[2].wait_conditions[2].ticks=0")
        self.assertEqual(self.observe()["reason"], "freight_wait_changed")

    def test_world_stop_ore_and_payment_guards(self):
        for setup in (
            "d.world_id='other'",
            "d.world_id='w' home.unit_number=5",
            "home.unit_number=10 ore=1",
            "ore=0 failed=true",
        ):
            self.lua.execute(setup)
            self.assertFalse(self.act(0)["ok"])
            self.assertEqual(self.lua.eval("stock.locomotive"), 2)
        self.lua.execute("failed=false uncertain=true")
        self.assertEqual(self.act(0)["reason"], "freight_outcome_unknown")

    def test_foreign_carriage_blocks_another_purchase(self):
        self.lua.execute("nearby={{train={}}}")
        self.assertEqual(self.act(0)["reason"], "freight_foreign_stock_nearby")
        self.lua.execute("nearby=nil")
        self.assertTrue(self.act(0)["ok"])
        self.lua.execute("table.insert(train.carriages,{})")
        self.assertEqual(self.act(1)["reason"], "freight_foreign_carriage")
        self.assertEqual(self.lua.eval("stock['cargo-wagon']"), 1)
