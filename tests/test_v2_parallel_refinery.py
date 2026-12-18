import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

from factorio_agent import parallel_refinery as growth
from factorio_agent import petroleum as pet
from test_v2_petroleum import catalog


class RefineryGrowth(unittest.TestCase):
    def test_add_only_new_fittings_preserve_headers_and_reservation(self):
        c = catalog()
        for n in (1, 2):
            old = pet.refinery_core(c, 20.5, -41.5, n)
            core, extra = growth.extension(dict(core=old), c)
            self.assertEqual(core["ports"], old["ports"])
            self.assertEqual(core["reserved_area"], old["reserved_area"])
            self.assertEqual(len(extra), 6)
            self.assertEqual(len(core["machines"]), n + 1)
            old["ports"] = []
            self.assertIsNone(growth.extension(dict(core=old), c))
        self.assertIsNone(growth.extension(dict(core=core), c))

    def test_resume_and_require_native_production_before_replacing_verified_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            c = catalog()
            old = pet.refinery_core(c, 20.5, -41.5, 1)
            core, extra = growth.extension(dict(core=old), c)
            ident = dict(world_id="w", catalog_fingerprint=c.fingerprint)
            state = dict(ident, core=old, phase="verified", plan=old, bindings={}, defense_scope_id="area")
            state["extension"] = dict(core=core, plan=core, extra=extra, fluid_edges=[], fluid_nodes=[], bindings={})
            board = root / "pcb-board.json"
            board.write_text(json.dumps(dict(ident, blocks={"basic_petroleum": dict(old, defense_scope_id="area")})))
            ctrl = NS(state=state, path=root / "oil.json", _save=Mock(), proof=Mock(return_value=None))
            ex = NS(petroleum=ctrl, catalog=c, site=Mock(), builder=Mock())
            ex.builder.ensure_plan.return_value = dict(type="build")
            obs = dict(world_id="w", tick=1, research="rocket-silo", entities=[])
            self.assertEqual(growth.grow(ex, obs)["type"], "build")
            self.assertEqual(json.loads(board.read_text())["blocks"]["basic_petroleum"]["machines"], core["machines"])
            obs.update(tick=301, entities=[dict(e, unit_number=i + 1) for i, e in enumerate(extra)])
            growth.grow(ex, obs)
            self.assertIn("extension", ctrl.state)
            ctrl.proof.return_value = dict(ok=True)
            obs["tick"] += 300
            growth.grow(ex, obs)
            self.assertNotIn("extension", ctrl.state)
            self.assertEqual(ctrl.state["core"], core)
            self.assertEqual(len(ctrl.state["bindings"]), 6)
