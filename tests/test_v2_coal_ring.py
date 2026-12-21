"""Coal burner circuits from the native drill survey to guarded collection."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from factorio_agent.board import pending_starter_cells
from factorio_agent.coal_ring import DRILL, layout, mark_rings, harvest
from factorio_agent.construction_supply import V2Bootstrap
from factorio_agent.core.deterministic_game import DeterministicGame
from factorio_agent.mining import StarterCapacity
from factorio_agent.starter_retirement import StarterRetirement


def sample(size=6):
    obs = dict(entities=[], inventory={}, world_id="w", tick=42)
    cells = []
    for i, (x, y, d) in enumerate(layout(size), 1):
        drill = dict(name=DRILL, position=dict(x=x, y=y), direction=d)
        dx, dy = {0: (-0.35, -1.3), 4: (1.3, -0.35), 8: (0.35, 1.3), 12: (-1.3, 0.35)}[d]
        cells.append(dict(drill=drill, drop_position=dict(x=x + dx, y=y + dy), remaining=400, fuel=30))
        obs["entities"].append(dict(drill, unit_number=i, status_name="working", inventory=dict(coal=30)))
    return obs, cells


def runtime():
    try:
        from lupa import LuaRuntime
    except ImportError:
        raise unittest.SkipTest("Lua runtime unavailable")
    lua = LuaRuntime()
    lua.globals().decode = lambda data: lua.table_from(json.loads(data), recursive=True)
    return lua


class RingTests(unittest.TestCase):
    def test_only_live_closed_pure_coal_circuits_supply_batches(self):
        for size in (2, 4, 6):
            obs, cells = sample(size)
            mark_rings(cells)
            self.assertTrue(all(len(c["coal_ring"]) == size for c in cells))
            self.assertEqual(harvest(obs, cells, 8)["count"], 24)
            for e in obs["entities"]:
                e["inventory"]["coal"] = 13
            self.assertIsNone(harvest(obs, cells, 8))
            for change in (dict(remaining=0), dict(direct_belt=True), dict(receiver={"name": "wooden-chest"})):
                obs, cells = sample(size)
                cells[1].update(change)
                self.assertIsNone(harvest(obs, mark_rings(cells), 8))

    def test_native_take_rechecks_loop_and_never_empties_a_burner(self):
        obs, cells = sample()
        action = harvest(obs, mark_rings(cells), 8)
        game = DeterministicGame(None)
        game.query = lambda body: body
        game._record_action = lambda action, result: result
        lua = runtime()
        for e, c in zip(obs["entities"], cells):
            e["drop_position"] = c["drop_position"]
        lua.globals().peers = lua.table_from(obs["entities"], recursive=True)
        setup = """
local d={world_id="w"}
local f={}
local helpers={json_to_table=decode}
local inv={get_insertable_count=function()return 50 end,insert=function(q)return q.count end}
local a={valid=true,get_main_inventory=function()return inv end}
local fuel={get_item_count=function()return stock end,remove=function(q)stock=stock-q.count return q.count end}
local s={find_entities_filtered=function(q)return {{name=ore}} end}
local function target(p,name)
 for i,row in ipairs(peers) do
  if row.position.x==p.x and row.position.y==p.y then
   row.force=f;row.get_fuel_inventory=function()return fuel end
   return row
  end
 end
end
local function failure(reason)return reason end
local function success(r)return r.moved end
local function run()
"""
        run = lua.eval("function(stock,ore) " + setup + game.act(action) + " end return run(),stock end")
        self.assertEqual(run(20, "coal"), (14, 6))
        self.assertEqual(run(5, "coal"), (0, 5))
        self.assertEqual(run(20, "stone"), ("coal_ring_mixed", 20))
        lua.execute("peers[3].drop_position.x=100")
        self.assertEqual(run(20, "coal"), ("coal_ring_open", 20))
        lua.execute("peers[2].unit_number=123")
        self.assertEqual(run(20, "coal"), ("coal_ring_drill_changed", 20))

    def test_full_survey_and_resume_after_paid_build(self):
        lua = runtime()
        setup = """
local helpers={json_to_table=decode}
local s={can_place_entity=function()return true end,find_entities_filtered=function(q)
 if q.radius then return {{position={x=.5,y=.5}}} end
 local coal={name="coal",amount=100}
 return {coal,coal,coal,coal}
end}
"""
        with tempfile.TemporaryDirectory() as root:
            game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=root), query=lambda body: lua.execute(setup + body))
            bootstrap = Mock()
            bootstrap.maintain_fuel.return_value = None
            anchor = dict(
                receiver=dict(name="wooden-chest", position=dict(x=-5.5, y=-1.5)),
                remaining=100,
                drill=dict(name=DRILL, position=dict(x=-5, y=0)),
                fuel=4,
            )
            bootstrap._existing_cells.return_value = dict(ok=True, cells=[anchor])
            builder = StarterCapacity(game, bootstrap)
            obs, cells = sample()
            result = builder.choose_site("coal", obs, cells=[anchor], remaining=6)
            self.assertEqual(len(result.loop), 6)
            builder.choose_site = Mock(return_value=dict(ok=True, loop=[c["drill"] for c in cells]))
            params = dict(resource="coal", cells=7)
            live = obs["entities"]
            obs["entities"] = [dict(anchor["receiver"], inventory=dict(coal=5))]
            obs["inventory"] = {"burner-mining-drill": 6}
            for i, e in enumerate(live):
                if i:
                    builder = StarterCapacity(game, bootstrap)
                action = builder.step(obs, params)
                self.assertEqual(
                    (action["type"], action["position"], action["direction"]), ("build", e["position"], e["direction"])
                )
                self.assertEqual(len(pending_starter_cells(Path(root), obs)["starter_capacity:coal"]["entities"]), 6)
                obs["entities"].append(e)
                obs["inventory"][DRILL] -= 1
            bootstrap._existing_cells.return_value = dict(ok=True, cells=[anchor, *mark_rings(cells)])
            self.assertEqual(builder.step(obs, params)["status"], "succeeded")
            self.assertFalse(pending_starter_cells(Path(root), obs))
            live[2]["status_name"] = "no_fuel"
            self.assertIsNone(builder.proof(obs, params))

    def test_maintenance_and_retirement(self):
        obs, cells = sample()
        game = Mock(backend="assisted", expected_world="w")
        bootstrap = V2Bootstrap(game)
        bootstrap._existing_cells = Mock(return_value=dict(ok=True, cells=mark_rings(cells)))
        obs["entities"][2]["inventory"] = {}
        self.assertIsNone(bootstrap.maintain_fuel(obs))
        obs["entities"].append(dict(name="stone-furnace", position=dict(x=15, y=10), inventory={}))
        self.assertEqual(bootstrap.maintain_fuel(obs)["count"], 24)
        with tempfile.TemporaryDirectory() as root:
            game.cfg.runtime_dir = root
            retirement = StarterRetirement(game, bootstrap)
            retirement.resources = lambda _: {"coal"}
            retirement._inputs = lambda _: ([], {})
            retirement._linked = lambda _: set()
            obs["inventory_empty_slots"] = 3
            params = dict(resource="coal")
            for _ in range(6):
                action = retirement.step(obs, params)
                self.assertEqual(action["type"], "mine")
                obs["entities"] = [e for e in obs["entities"] if e.get("unit_number") != action["expected_entity_unit"]]
            self.assertEqual(retirement.step(obs, params)["status"], "succeeded")
