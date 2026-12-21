"""Offline mining checks using the planner's Lua and a surveyed Nauvis map."""

import unittest
import importlib.util
from unittest.mock import Mock
import json
import math
from types import SimpleNamespace

from factorio_agent.plan_sweep import OfflineGame, Sweep, _payload
from factorio_agent.site.geometry import Rect


class MiningGame(OfflineGame):
    """Evaluate only the game's fixed read-only exit and drill survey bodies in Lupa."""

    def __init__(self, root, world, builder, world_id):
        super().__init__(root, world, builder)
        from lupa import LuaRuntime

        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.world_id = world_id
        self.lua.globals().decode = lambda raw: self.lua.table_from(json.loads(raw), recursive=True)
        self.lua.globals().find = self.find
        self.lua.globals().blocked = lambda p: self.terrain_blocked(math.floor(p.x), math.floor(p.y))
        self.lua.globals().world_id = world_id
        self.lua.execute("""
d={world_id=world_id}; f={}; helpers={json_to_table=decode}
defines={build_check_type={manual_ghost=1}}
prototypes={entity={["transport-belt"]={collision_mask={layers={ground=true}}}}}
s={find_entities_filtered=find,
   can_place_entity=function(spec)return not blocked(spec.position)end,
   get_tile=function(p)return {collides_with=function()return blocked(p)end}end}
function target(p,name)return nil end
""")

    def find(self, spec):
        rows = []
        a, b = spec.area[1], spec.area[2]
        occupied = self.occupied()
        for x in range(math.floor(a[1]), math.ceil(b[1])):
            for y in range(math.floor(a[2]), math.ceil(b[2])):
                if not self.world.is_surveyed(x, y):
                    raise ValueError("mining query outside surveyed land")
                ore = self.world.resource_at(x, y)
                if ore:
                    rows.append(dict(name=ore[0], amount=ore[1], position=dict(x=x + 0.5, y=y + 0.5), type="resource"))
                if not spec.type and (x + 0.5, y + 0.5) in occupied:
                    rows.append(dict(type="occupied", prototype=dict(collision_mask={}), force=dict(name="player")))
        return self.lua.table_from(rows, recursive=True)

    def query(self, body):
        from factorio_agent.mining_layout_policy import PATCH_SURVEY_LUA, FORBIDDEN_SURVEY_LUA

        if body.endswith(PATCH_SURVEY_LUA):
            self.queries += 1
            args = _payload(body)
            rect = Rect(*args["area"][0], *args["area"][1])
            data = Sweep.snapshot(
                SimpleNamespace(world=self.world, catalog=self.builder.catalog), args["resource"], rect
            )
            data.update(world_id=self.world_id, surface_index=1, truncated=len(data["tiles"]) > args["maximum_tiles"])
            data["tiles"] = data["tiles"][: args["maximum_tiles"]]
            for tile in data["tiles"]:
                tile.update(world_id=self.world_id, surface_index=1)
            self.lua.globals().drill = self.lua.table_from(
                dict(mining_speed=data["native"]["mining_speed"], mining_drill_radius=data["native"]["mining_radius"])
            )
            self.lua.globals().resource = args["resource"]
            self.lua.execute(
                'prototypes.entity["electric-mining-drill"]=drill;prototypes.entity[resource]={mineable_properties={mining_time=1}}'
            )
            return data
        if body.endswith(FORBIDDEN_SURVEY_LUA):
            self.queries += 1
            args = _payload(body)
            return dict(
                ok=True,
                tiles=[
                    dict(x=x + 0.5, y=y + 0.5) for x, y in self._area_tiles(args["area"]) if self.terrain_blocked(x, y)
                ][: args["limit"]],
            )
        if "return select_mining_exit(x.source" in body or "paired_mining_insufficient_resource" in body:
            self.queries += 1
            result = dict(self.lua.execute(body))
            if result.get("exit_prefix"):
                result["exit_prefix"] = [
                    dict(p) for p in (result["exit_prefix"][i] for i in range(1, len(result["exit_prefix"]) + 1))
                ]
            return result
        return super().query(body)


@unittest.skipUnless(importlib.util.find_spec("lupa"), "optional Lua runtime")
class RemoteBankTests(unittest.TestCase):
    def test_real_drill_grid_and_outlet_reserve_future_columns_on_every_route(self):
        from factorio_agent.plan_sweep import _builder, load_catalog
        from factorio_agent.site.worldmap import WorldMap, Rect
        from factorio_agent.outposts import MiningOutposts
        from factorio_agent.board import entity
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as temp:
            world = WorldMap()
            world.mark_surveyed(Rect(-64, -128, 128, 64))
            for x in range(-12, 13):
                for y in range(-9, 10):
                    world.set_ore(x, y, "iron-ore", 1000)
            builder = _builder()
            builder.catalog = load_catalog()
            game = MiningGame(Path(temp), world, builder, "w")
            builder.can_place = game._can_place
            entities = [
                dict(entity("small-electric-pole", 30.5, 0.5), unit_number=1, electric_network_id=1),
                dict(entity("steam-engine", 35.5, 0.5), unit_number=2, energy=1, electric_network_id=1),
            ]
            obs = dict(world_id="w", tick=0, entities=entities)
            game.set_entities(entities)
            ctl = MiningOutposts(game, None, builder)
            bank = ctl.prepare_on_patch(
                obs, "iron-ore", 6, dict(centroid=[0.5, 0.5], bbox=[-12, -9, 13, 10]), destination=dict(x=50, y=0)
            )
            from factorio_agent import remote_smelting as rs

            self.assertTrue(bank["ok"], bank.get("reason"))
            ctl = rs.RemoteSmelting(game, builder, builder.catalog, site=None, outposts=ctl, resource="iron-ore")
            block = dict(rs.furnace_block(ctl.kind, 42, 2), site_transform="identity")
            feeds = [
                dict(
                    name="test",
                    entities=[],
                    remove_units=[3],
                    port=dict(item="iron-plate", position=dict(x=87.5, y=8.5), facing=4),
                )
            ]
            coal = [("board_port", dict(item="coal", position=dict(x=45.5, y=28.5), facing=0), None)]
            ctl.route = Mock(wraps=ctl.route)
            ctl.power = Mock(wraps=ctl.power)
            z = ctl._connect_remote(obs, bank, block, feeds, coal, {}, {}, 120)

            self.assertTrue(z["ok"], z.get("reason"))
            self.assertEqual(game.unsupported, {})
            self.assertEqual(sum(e["name"] == "electric-mining-drill" for e in bank["plan"]["entities"]), 6)
            self.assertGreater(bank["wire_hops"], 0)
            self.assertGreater(bank["remaining_resource_survey"], 0)
            contract = bank["layout_contract"]
            self.assertGreater(contract["reserved_pair_slots"], contract["pair_count"])
            future = builder._occupied_by_plan(contract["growth_entities"]) - builder._occupied_by_plan(
                bank["plan"]["entities"]
            )
            self.assertTrue(future)
            self.assertEqual(ctl.route.call_count, 3)
            self.assertEqual(ctl.power.call_count, 1)
            for call in ctl.route.call_args_list + ctl.power.call_args_list:
                self.assertTrue(future <= builder._occupied_by_plan(call.args[-1]))
            self.assertFalse(future & builder._occupied_by_plan(z["plan"]["entities"]))
            self.assertEqual(z["sources"]["raw"]["position"], contract["fixed_output_port"]["position"])
            self.assertFalse(any(e["name"] == rs.RESERVED_TILE for e in z["plan"]["entities"]))
