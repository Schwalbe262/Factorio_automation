from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from factorio_agent import acid_restore as ar
from factorio_agent.board import entity
from factorio_agent.core.deterministic_state import _atomic_json
from test_v2_rocket_stages import LuaRuntime, _one_line


class AcidRestore(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        ident = dict(world_id="w", catalog_fingerprint="c")
        stamp = dict(**ident, phase="verified", proof=dict(tick=5))
        pipes = [entity("pipe", i + 0.5, 0.5) for i in range(4)]
        self.live = [dict(e, unit_number=10 + i) for i, e in enumerate(pipes)]
        self.obs = dict(
            world_id="w",
            tick=20,
            technologies={"research-speed-5": True},
            entities=[self.live[0], self.live[3]],
            inventory={"pipe": 1},
        )

        def section(i):
            return dict(
                **stamp,
                plan=dict(entities=pipes[i : i + 2], ports=[], clearance_world_id="w"),
                bindings={ar._key(q): q["unit_number"] for q in self.live[i : i + 2]},
            )

        self.entry = dict(
            section(0),
            core=dict(output_port=pipes[1]),
            construction_authorized=True,
            product=ar.ACID,
            fluid_plans={ar.ACID: dict(nodes=pipes[:2])},
        )
        self.products = Mock(path=root / "fluid-products.json", state=dict(**ident, products={ar.ACID: self.entry}))
        token = "e" * 20
        self.link = "fluid-header:" + token
        self.header = NS(
            block_id="fluid_distribution_" + token,
            path=root / ("fluid-distribution-" + token + ".json"),
            sources_path=root / "fluid-sources.json",
        )
        h = dict(
            section(2),
            profile=dict(source_key=ar.ACID),
            original_source=self.live[1],
            nodes=[self.live[1], *pipes[2:]],
            edges=[dict(a=self.live[1], b=pipes[2])],
            first_neighbor=pipes[2],
        )
        handoff = dict(**ident, phase="bound", source=self.live[1], first_neighbor=self.live[2])
        _atomic_json(self.header.path, h)
        _atomic_json(
            self.header.sources_path,
            dict(**ident, sources={ar.ACID: self.live[1]}, handoffs={self.link: {ar.ACID: handoff}}),
        )
        self.board = dict(blocks={self.header.block_id: h["plan"], "fluid_product_" + ar.ACID: self.entry["plan"]})
        self.ex = NS(
            game=Mock(backend="assisted"),
            catalog=NS(fingerprint="c"),
            bootstrap=Mock(),
            builder=Mock(),
            production_rows=NS(_board=lambda obs: self.board),
            _fluid_products=lambda: self.products,
            _fluid_distribution=lambda profile: self.header,
        )
        self.ex.game.query.return_value = dict(ok=True, tick=21)

    @patch.object(ar, "preflight", return_value=dict(ok=True))
    def test_restore_handoff_after_restart_only_with_paid_receipts(self, check):
        q = ar.restore(self.ex, self.obs)
        self.assertEqual((q["type"], q["previous_unit"], q["acid_peers"]), ("build", 11, {"10": True}))
        self.obs["entities"].append(dict(self.live[1], unit_number=41))
        self.ex.game.query.return_value = dict(ok=False)
        self.assertIsNone(ar.restore(self.ex, self.obs))
        self.products._save.assert_not_called()
        self.ex.game.query.return_value = dict(ok=True, tick=22)
        q = ar.restore(self.ex, self.obs)
        self.assertEqual(q["acid_peers"], {"13": True, "41": True})
        self.assertEqual(q["previous_unit"], 12)
        self.obs["entities"].append(dict(self.live[2], unit_number=42))
        self.assertIsNone(ar.restore(self.ex, self.obs))
        h = ar._read(self.header.path)
        for ref in (h["nodes"][0], h["edges"][0]["a"], h["original_source"]):
            self.assertEqual(ref["unit_number"], 41)
        handoff = ar._read(self.header.sources_path)["handoffs"][self.link][ar.ACID]
        self.assertEqual((handoff["source"]["unit_number"], handoff["first_neighbor"]["unit_number"]), (41, 42))

    def test_reject_rollback_and_board_change_before_funding(self):
        self.obs["inventory"] = {}
        self.assertIsNone(ar.restore(self.ex, dict(self.obs, tick=4)))
        self.board["blocks"].pop(self.header.block_id)
        self.assertIsNone(ar.restore(self.ex, self.obs))
        self.ex.bootstrap.ensure_item.assert_not_called()

    @patch.object(ar, "preflight", return_value=dict(ok=True))
    def test_processor_gap_requires_both_acid_neighbors_and_bound_source(self, check):
        source, left, gap, right = self.live
        plan = dict(ok=True, clearance_world_id="w", entities=[left, gap, right])
        state = dict(
            world_id="w",
            catalog_fingerprint="c",
            phase="verified",
            bar_set=True,
            item="processing-unit",
            plan=plan,
            fluid_handoff=dict(source=source, fluid=ar.ACID, first_neighbor=left),
        )
        self.ex.production_rows.state = lambda item: state
        self.board["blocks"]["production_row_processing-unit"] = plan
        live = {ar._key(q): dict(q, fluids={ar.ACID: 1}) for q in (source, left, right)}

        def proposal():
            return ar._processor_gap(self.ex, self.obs, self.board, live)

        action = proposal()
        self.assertTrue(action["processor_gap"])
        self.assertEqual(action["acid_peers"], {"11": True, "13": True})
        self.assertNotIn("previous_unit", action)
        live[ar._key(source)]["unit_number"] = 77
        self.assertIsNone(proposal())
        live[ar._key(source)] = source
        live[ar._key(right)]["fluids"] = {"water": 20}
        self.assertIsNone(proposal())

    @skipUnless(LuaRuntime, "Lua runtime required")
    def test_native_guard_rejects_wrong_fluid_and_replayed_build(self):
        lua = LuaRuntime()
        lua.execute("""d={world_id="w"};f={};s={};target=function()end;table_size=function()return 1 end
        s.count_entities_filtered=function()return 0 end
        fluid="water"
        s.find_entities_filtered=function(q) if q.position[1]~=1 then return {} end
        return {{name="pipe",force=f,unit_number=2,prototype={fluidbox_prototypes={true}},
        get_fluid_contents=function()return {[fluid]=50}end}}end
        x={name="pipe",item="pipe",position={x=0,y=0},acid_peers={["2"]=true},previous_unit=8,
        acid_repair="sulfuric-acid",world_id="w"}""")
        check = _one_line(ar.CHECK + "return acid_site(x)")
        self.assertFalse(lua.execute(check))
        lua.execute('fluid="sulfuric-acid"')
        self.assertTrue(lua.execute(check))
        lua.execute('d.acid_replacements={["8"]=9}')
        self.assertFalse(lua.execute(check))
