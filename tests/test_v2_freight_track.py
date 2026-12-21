"""Offline construction replay through the registered freight executor."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from factorio_agent import freight_track as ft
from factorio_agent import freight_terminals as terminals
from factorio_agent.capability_registry import handler_for
from factorio_agent.core.placement import placement_count
from factorio_agent.jobs import CAPABILITIES
from factorio_agent.power_layout import V2FactoryBuilder
from factorio_agent.site.masterplan import plan_site
from test_v2_site_rail import west_outpost_world


class FreightTrackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = plan_site(west_outpost_world())

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.board = self.root / "pcb-board.json"
        self.board.write_text(json.dumps(dict(world_id="w", catalog_fingerprint="c", blocks={})))
        (self.root / "site-plan.json").write_text(json.dumps(dict(world_id="w", plan=self.plan.to_dict())))
        game = SimpleNamespace(
            cfg=SimpleNamespace(runtime_dir=self.root), backend="assisted", query=Mock(return_value={"ok": True})
        )
        catalog = SimpleNamespace(fingerprint="c", entities={})
        self.ex = SimpleNamespace(
            game=game,
            catalog=catalog,
            builder=V2FactoryBuilder(game, Mock(), catalog),
            site=SimpleNamespace(plan=lambda _: self.plan),
        )
        self.route = ft.compile_route(self.plan)
        self.obs = dict(
            world_id="w",
            tick=100,
            entities=[],
            inventory=dict(self.route["required_items"]),
            enabled_recipes={"rail": True, "train-stop": True},
        )
        self.params = dict(route=ft.receipt(self.root, self.obs))

    def test_eligibility_and_duplicate_suppression(self):
        jobs = [dict(capability=c, status="succeeded") for c in ("defense_perimeter", "chemical_science")]
        self.assertIsNone(ft.receipt(self.root, dict(self.obs, world_id="other")))
        self.assertIsNone(ft.receipt(self.root, dict(self.obs, enabled_recipes={"rail": True})))
        self.obs[ft.CAPABILITY] = self.params["route"]
        nodes = ft.freight_nodes(jobs, [], self.obs, CAPABILITIES)
        self.assertEqual(nodes[0]["parameters"], self.params)
        handler_for(ft.CAPABILITY).validate(self.params)
        self.assertFalse(ft.freight_nodes(jobs, nodes, self.obs, CAPABILITIES))
        self.assertFalse(ft.freight_nodes(jobs[:1], [], self.obs, CAPABILITIES))

    @patch("factorio_agent.handlers.freight.shared_upkeep", return_value=(None, None))
    def test_paid_builder_resumes_and_requires_live_geometry(self, _):
        handler = handler_for(ft.CAPABILITY)
        for i, row in enumerate(self.route["entities"]):
            action = handler.step(self.ex, self.obs, self.params)
            self.assertEqual(action.get("type"), "build", action)
            self.assertEqual(ft._key(action), ft._key(row))
            if not i:
                self.assertEqual(json.loads(self.board.read_text())["blocks"][ft.CAPABILITY], self.route)
            self.obs["inventory"][action["item"]] -= placement_count(action)
            self.obs["entities"].append(dict(row, unit_number=i + 1))
            self.obs["tick"] += 1
            if i == 15:
                self.ex.builder = V2FactoryBuilder(self.ex.game, Mock(), self.ex.catalog)
        self.assertEqual(self.obs["inventory"], {"rail": 0, "train-stop": 0})
        result = handler.step(self.ex, self.obs, self.params)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(handler.proof(self.ex, self.obs, result, self.params)["stops"], 2)
        self.obs["entities"][5]["direction"] += 4
        self.assertIsNone(handler.proof(self.ex, self.obs, result, self.params))
        self.assertEqual(handler.step(self.ex, self.obs, self.params)["status"], "blocked")
        self.obs["entities"].pop(5)
        self.assertIsNone(handler.proof(self.ex, self.obs, result, self.params))

    def test_stale_route_and_occupied_land_do_not_publish(self):
        for params, obs in [(dict(route="0" * 64), self.obs), (self.params, dict(self.obs, world_id="other"))]:
            self.assertEqual(ft.step(self.ex, obs, params)["status"], "blocked")
        block = deepcopy(self.route["entities"][-1])
        x, y = block["position"].values()
        board = json.loads(self.board.read_text())
        board["blocks"]["steam"] = dict(reserved_area=[[x - 1, y - 1], [x + 1, y + 1]])
        self.board.write_text(json.dumps(board))
        self.assertEqual(ft.step(self.ex, self.obs, self.params)["reason"], "freight_track_reserved_area_conflict")
        self.assertEqual(json.loads(self.board.read_text()), board)

    def test_far_obstruction_prevents_starting(self):
        self.ex.game.query.side_effect = [{"ok": True}, {"ok": False, "reason": "far_obstruction"}]
        self.assertEqual(ft.step(self.ex, self.obs, self.params)["reason"], "far_obstruction")
        self.assertEqual(json.loads(self.board.read_text())["blocks"], {})

    def test_terminal_gate_needs_completed_matching_route_and_recipes(self):
        jobs = [dict(capability="freight_track", status="succeeded", parameters=self.params)]
        self.obs[ft.CAPABILITY] = self.params["route"]
        self.assertFalse(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES))
        self.obs["enabled_recipes"].update(dict.fromkeys(terminals.EQUIPMENT, True))
        nodes = ft.freight_nodes(jobs, [], self.obs, CAPABILITIES)
        self.assertEqual(nodes[0]["capability"], terminals.CAPABILITY)
        self.assertFalse(ft.freight_nodes(jobs, nodes, self.obs, CAPABILITIES))
        jobs[0]["parameters"] = {"route": "0" * 64}
        self.assertFalse(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES))

    def test_powered_terminals_replay(self):
        def query(lua):
            if ");local clear={}" not in lua or "args.points" not in lua:
                return {"ok": True}
            encoded = lua.split("helpers.json_to_table(", 1)[1].split(");local clear", 1)[0]
            points = json.loads(json.loads(encoded))["points"]
            return dict(ok=True, clear=list(range(1, len(points) + 1)))

        self.ex.game.query.side_effect = query
        board = json.loads(self.board.read_text())
        board["blocks"][ft.CAPABILITY] = self.route
        self.board.write_text(json.dumps(board))
        self.obs["enabled_recipes"].update(dict.fromkeys(terminals.EQUIPMENT, True))
        self.obs["inventory"].update(dict.fromkeys(terminals.EQUIPMENT, 200))

        def built(q, i):
            return dict(q, unit_number=i, electric_network_id=1, electric_network_connected=True, energy=100)

        entities = self.obs["entities"]
        entities.extend(built(q, i) for i, q in enumerate(self.route["entities"], 1))
        entities.append(built(dict(name="steam-engine", position=dict(x=1, y=1)), 1001))
        entities.append(built(dict(name="small-electric-pole", position=dict(x=3.5, y=3.5)), 1002))
        for i in range(300):
            result = terminals.step(self.ex, self.obs, self.params)
            if result.get("status") == "succeeded":
                break
            for action in result.get("actions", [result]):
                self.assertEqual(action.get("type"), "build", action)
                self.obs["inventory"][action["item"]] -= 1
                self.assertNotIn(ft._key(action), {ft._key(e) for e in entities})
                entities.append(built(action, 1100 + len(entities)))
        self.assertEqual(result.get("status"), "succeeded")

        def proof():
            return terminals.proof(self.ex, self.obs, result, self.params)

        self.assertEqual(proof()["powered_arms"], 18)
        poles = [e["position"] for e in entities if e["name"] == terminals.POLE]
        for e in entities:
            if e["name"] in terminals.ARMS | {"train-stop"}:
                radius = 3 if e["name"] == "train-stop" else 2
                self.assertTrue(any(max(abs(p[k] - e["position"][k]) for k in ("x", "y")) <= radius for p in poles), e)
        connected = [poles.pop(0)]
        for p in connected:
            for q in poles.copy():
                if sum((q[k] - p[k]) ** 2 for k in ("x", "y")) <= 7.5**2:
                    connected.append(q)
                    poles.remove(q)
        self.assertFalse(poles)
        for name in ("fast-inserter", "inserter", "train-stop", "steam-engine"):
            row = next(e for e in entities if e["name"] == name)
            row["energy"] = 0
            self.assertIsNone(proof())
            row["energy"] = 100
        belt = next(e for e in entities if e["name"] == "transport-belt")
        belt["direction"] = (belt["direction"] + 8) % 16
        self.assertIsNone(proof())
        self.assertEqual(terminals.step(self.ex, self.obs, self.params)["status"], "blocked")
