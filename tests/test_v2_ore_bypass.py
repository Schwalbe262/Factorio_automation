import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from factorio_agent import ore_bypass as ob
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder

try:
    from lupa import LuaRuntime
except ImportError:
    LuaRuntime = None


class OreBypass(unittest.TestCase):
    @patch.object(ob, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_receiver_after_registered_cutover_and_restart(self, check):
        with TemporaryDirectory() as td:
            root = Path(td)
            builder = FactoryBuilder.__new__(FactoryBuilder)
            builder.ensure_plan = Mock(return_value=dict(type="build"))
            tip = entity(ob.BELT, 2.5, 1.5, 12)
            split = entity("splitter", 1, 1.5, 8)
            receiver = entity(ob.BELT, 1.5, 2.5, 8)
            target = dict(entity(ob.BELT, 1.5, 1.5, 8), unit_number=100)
            tap = dict(remove=[target["position"]], remove_units=[100], splitter=split)
            link = dict(
                kind="same-item perpendicular side-load",
                item=ob.IRON,
                target=target,
                entry_port=dict(position=tip["position"]),
            )
            plan = dict(resource=ob.IRON, entities=[tip], required_items={ob.BELT: 1})
            bank = dict(plan=plan, consumer_connection=link)
            meta = dict(world_id="w", catalog_fingerprint="c")
            board = dict(meta, blocks=dict(iron_ore=deepcopy(plan), smelting_district=dict(entities=[receiver])))
            board["blocks"]["iron-ore_mining"] = board["blocks"].pop("iron_ore")
            obs = dict(
                world_id="w",
                actor_unit_number=6,
                tick=10,
                entities=[dict(deepcopy(e), unit_number=i) for i, e in enumerate((tip, split, receiver), 1)],
            )
            obs["entities"][0]["belt_inventory"] = {ob.IRON: 8}
            self.assertIsNone(ob.prepare(None, builder, obs, board, bank, dict(tap, remove_units=[300])))
            q = ob.prepare(None, builder, obs, board, bank, tap)
            self.assertEqual(q["extension"], entity(ob.BELT, 2.5, 2.5, 12))
            bank["ore_bypass"] = q
            mines = SimpleNamespace(path=root / "mining-outposts.json", state=dict(meta, banks=[bank]))
            ex = SimpleNamespace(
                outposts=mines,
                builder=builder,
                production_rows=SimpleNamespace(root=root),
                catalog=SimpleNamespace(fingerprint="c"),
            )
            old = deepcopy(board)
            self.assertEqual(ob._finish(ex, obs, board, bank, q)["type"], "build")
            self.assertEqual(board["blocks"]["iron-ore_mining"]["entities"], plan["entities"])
            obs["entities"].append(dict(q["extension"], unit_number=4))
            action = ob._finish(ex, obs, old, bank, q)
            self.assertEqual(action["type"], "turn_mine_input")
            game = SimpleNamespace(
                backend="assisted", expected_world="w", cfg=SimpleNamespace(runtime_dir=root), query=Mock()
            )
            ob.turn(game, action)
            game.query.assert_called_once()
            obs["entities"][0]["direction"] = 8
            self.assertIsNone(ob._finish(ex, obs, board, bank, q))
            obs["entities"][0]["direction"] = 12
            obs["entities"][2]["unit_number"] = 123
            self.assertIsNone(ob._finish(ex, obs, board, bank, q))
            if LuaRuntime:
                lua = LuaRuntime()
                lua.globals().x = lua.table_from(json.loads(json.dumps(action)), recursive=True)
                lua.execute("""
                d={world_id="w"};game={tick=11};s={};f={};a={valid=true,unit_number=6,surface=s,force=f}
                function success(t) t.ok=true;return t end
                function failure(r) return {ok=false,reason=r} end
                function target(p,n)
                 for _,q in pairs(x.patch) do if type(q)=="table" and q.position==p then
                  return {valid=true,unit_number=q.unit or x.belt,force=f,surface=s,direction=q.direction,
                   position=p,get_transport_line=function()return {get_contents=function()return {{name=item}}end}end,
                   rotate=function()error("wrong rotation")end}
                 end end
                end
                item="coal"
                """)
                self.assertEqual(lua.execute(ob.TURN).reason, "mine_contents_changed")
