"""Offline construction replay through the registered freight executor."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from factorio_agent import freight_track as ft
from factorio_agent import freight_feed as feed
from factorio_agent import freight_fuel as fuel
from factorio_agent import freight_loading as loading
from factorio_agent import freight_train as train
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
        cls.world = west_outpost_world()
        cls.plan = plan_site(cls.world)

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
        jobs.append(dict(capability="freight_terminals", status="succeeded", parameters=self.params))
        self.assertEqual(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES)[0]["capability"], feed.CAPABILITY)
        jobs.append(dict(capability="freight_feed", status="succeeded", parameters=self.params))
        self.assertEqual(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES)[0]["capability"], fuel.CAPABILITY)
        jobs.append(dict(capability="freight_fuel", status="waiting", parameters=self.params))
        self.assertEqual(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES)[0]["capability"], loading.CAPABILITY)
        jobs[-1]["status"] = "succeeded"
        jobs.append(dict(capability=loading.CAPABILITY, status="succeeded", parameters=self.params))
        self.assertFalse(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES))
        self.obs["enabled_recipes"].update({"cargo-wagon": True, "locomotive": True})
        self.assertEqual(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES)[0]["capability"], train.CAPABILITY)
        jobs[0]["parameters"] = {"route": "0" * 64}
        self.assertFalse(ft.freight_nodes(jobs, [], self.obs, CAPABILITIES))

    def _powered(self):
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
        return result

    def test_powered_terminals_replay(self):
        result = self._powered()
        entities = self.obs["entities"]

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

    def test_only_cross_verified_same_item_trunk_tap(self):
        rows = [dict(name="transport-belt", position=dict(x=x + 0.5, y=1.5), direction=4) for x in (0, 2, 3)]
        splitter = dict(name="splitter", position=dict(x=1.5, y=1), direction=4)
        block = dict(layout_policy="pcb-mine-trunk-tap-v1", ports=[dict(item="coal")], entities=[splitter])
        district = dict(entities=rows, reserved_area=[[3, 0], [6, 3]])
        source = dict(position=rows[0]["position"], direction="output", facing=4, item="coal")
        live = {feed.xy(e): dict(e, unit_number=i) for i, e in enumerate(rows + [splitter], 1)}

        def targets():
            taps = feed._straight_taps({"tap": block}, "coal", live)
            return list(feed.receivers(district, source, "coal", live, taps=taps))

        self.assertEqual(len(targets()), 2)
        block["ports"][0]["item"] = "stone"
        self.assertFalse(targets())
        block["ports"][0]["item"] = "coal"
        live[(1.5, 1)]["direction"] = 12
        self.assertFalse(targets())
        del live[(1.5, 1)]
        self.assertFalse(targets())

    def test_fuel_build_before_cut_and_require_both_pickups(self):
        from test_v2_mine_trunk import patch_bank, trunk_belts

        self._powered()
        self.ex.game.query.side_effect = lambda _: dict(ok=True, blocked=[], max_span=5)
        bank = patch_bank()
        (self.root / "mining-outposts.json").write_text(json.dumps(dict(world_id="w", banks=[bank])))
        live = self.obs["entities"]
        trunk = trunk_belts(bank, 5000)
        live.extend(trunk)
        self.obs["inventory"].update({"splitter": 1, "transport-belt": 300, "underground-belt": 100})
        cut = False
        for _ in range(100):
            result = fuel.step(self.ex, self.obs, self.params)
            if result.get("status") == "waiting":
                break
            if result.get("type") == "mine":
                self.assertFalse(cut)
                plan = json.loads(self.board.read_text())["blocks"][fuel.CAPABILITY]
                self.assertTrue(all(ft._key(q) in {ft._key(e) for e in live} for q in plan["entities"]))
                old = next(e for e in trunk if e["unit_number"] == result["expected_entity_unit"])
                old["unit_number"] += 500
                self.assertEqual(
                    fuel.step(self.ex, self.obs, self.params)["reason"], "mine_trunk_tap_trunk_identity_changed"
                )
                old["unit_number"] -= 500
                live.remove(old)
                cut = True
                continue
            if result.get("type") == "configure_splitter":
                e = next(e for e in live if e["name"] == "splitter")
                e.update(fuel.mine_trunk.tap_priorities(plan["tap"]))
                continue
            for action in result.get("actions", [result]):
                self.assertEqual(action.get("type"), "build", action)
                self.obs["inventory"][action["item"]] -= 1
                live.append(dict(action, unit_number=6000 + len(live)))
        self.assertTrue(cut)
        self.assertEqual(result.get("reason"), "freight_fuel_awaiting_surplus_coal")
        self.assertEqual(fuel.mine_trunk.priority_side(plan["tap"]), "trunk")
        for arm in [e for e in live if e["name"] == "inserter"]:
            self.assertIsNone(fuel.proof(self.ex, self.obs, result, self.params))
            pickup = feed._advance(feed.xy(arm), arm["direction"])
            next(e for e in live if feed.xy(e) == pickup)["belt_inventory"] = {"coal": 2}
        self.assertEqual(fuel.proof(self.ex, self.obs, result, self.params)["coal_at_pickups"], [2, 2])
        last = next(e for e in live if feed.xy(e) == pickup)
        last["belt_inventory"]["stone"] = 1
        self.assertIsNone(fuel.proof(self.ex, self.obs, result, self.params))
        del last["belt_inventory"]["stone"]
        next(e for e in live if e["name"] == "splitter")["splitter_output_priority"] = "none"
        self.assertIsNone(fuel.proof(self.ex, self.obs, result, self.params))

    def test_loading_patch_and_buffers(self):
        from factorio_agent.outposts import MiningOutposts
        from test_v2_mining_layout_policy import catalog, snapshot

        self._powered()
        pair = self.plan.freight_stations()
        item = pair["resource"]
        target = loading.station_patch(self.plan, pair)
        self.assertIsNone(
            loading.station_patch(self.plan, dict(pair, load=dict(zone="rail:load:" + item + ":primary")))
        )
        x0, y0, x1, y1 = target["bbox"]
        snap = snapshot()
        snap.update(
            resource=item,
            area=[[x0, y0], [x1, y1]],
            tiles=[
                dict(name=item, position=dict(x=x + 0.5, y=y + 0.5), amount=ore[1], world_id="w", surface_index=1)
                for x in range(x0, x1)
                for y in range(y0, y1)
                if (ore := self.world.resource_at(x, y)) and ore[0] == item
            ],
        )

        def query(lua):
            if "return select_mining_exit(x.source" in lua:
                args = json.loads(json.loads(lua.split("helpers.json_to_table(", 1)[1].split(");", 1)[0]))
                source = args["source"]
                path = [dict(zip(("x", "y"), feed._advance(feed.xy(source), source["facing"], i))) for i in range(5)]
                return dict(ok=True, exit_length=3, exit_prefix=path)
            return dict(ok=True, blocked=[], max_span=5)

        ex = self.ex
        ex.game.query.side_effect = query
        ex.builder.catalog = catalog()
        ex.perimeter = Mock()
        ex.perimeter.ensure_coverage.return_value = None
        ex.outposts = MiningOutposts(ex.game, Mock(), ex.builder, site=ex.site, perimeter=ex.perimeter)
        self.obs["inventory"].update({"electric-mining-drill": 8, "transport-belt": 300, "underground-belt": 100})
        live = self.obs["entities"]
        with (
            patch("factorio_agent.mining_layout_policy.survey_patch", return_value=snap),
            patch(
                "factorio_agent.mining_layout_policy.resource_survey",
                return_value=dict(ok=True, rate_per_drill=30, unique_remaining_resource=50000),
            ),
            patch(
                "factorio_agent.mining_layout_policy.power_connection",
                return_value=dict(ok=True, entities=[], wire_hops=1),
            ),
            patch("factorio_agent.paired_mining.lane_evidence", return_value=dict(ok=True)),
        ):
            for _ in range(100):
                result = loading.step(ex, self.obs, self.params)
                if result.get("status") == "waiting":
                    break
                for action in result.get("actions", [result]):
                    self.assertEqual(action.get("type"), "build", action)
                    self.obs["inventory"][action["item"]] -= 1
                    live.append(
                        dict(
                            action,
                            unit_number=8000 + len(live),
                            electric_network_connected=True,
                            energy=100,
                            belt_inventory={item: 1} if action["name"] == "transport-belt" else {},
                        )
                    )
                mouths = {feed.xy(e): e for e in live if e["name"] == "underground-belt"}
                connector = json.loads(self.board.read_text())["blocks"][loading.CAPABILITY]
                for span in connector["underground_pairs"]:
                    first, last = (mouths.get(tuple(span[k])) for k in ("input", "output"))
                    if first and last:
                        for here, other in ((first, last), (last, first)):
                            here.update(
                                underground_pair_verified=True,
                                underground_neighbour={"unit_number": other["unit_number"]},
                            )
            self.assertEqual(result.get("reason"), "freight_loading_chests_empty")
            chest = next(
                e
                for e in live
                if ft._key(e) == ft._key(next(q for q in pair["load"]["entities"] if q["name"] == "iron-chest"))
            )
            chest["inventory"] = {item: 30}
            proof = loading.proof(ex, self.obs, result, self.params)
            self.assertEqual(proof["buffered"], 30)
            self.assertEqual(proof["drills"], 8)
            saved = self.board.read_text()
            stale = json.loads(saved)
            stale["blocks"][loading.CAPABILITY]["bank"]["world_id"] = "another"
            self.board.write_text(json.dumps(stale))
            self.assertIsNone(loading.proof(ex, self.obs, result, self.params))
            self.board.write_text(saved)
            ex.perimeter.coverage_proof.return_value = None
            self.assertIsNone(loading.proof(ex, self.obs, result, self.params))
            ex.perimeter.coverage_proof.return_value = {"ok": True}
            chest["inventory"]["wood"] = 1
            self.assertIsNone(loading.proof(ex, self.obs, result, self.params))
            del chest["inventory"]["wood"]
            drill = next(q for q in connector["bank"]["plan"]["entities"] if q["name"] == "electric-mining-drill")
            next(e for e in live if ft._key(e) == ft._key(drill))["energy"] = 0
            self.assertIsNone(loading.proof(ex, self.obs, result, self.params))

    def test_train_requires_returned_cargo_and_automatic_service(self):
        self._powered()
        board = json.loads(self.board.read_text())
        for name in (loading.CAPABILITY, feed.CAPABILITY, fuel.CAPABILITY):
            board["blocks"][name] = self.params
        self.board.write_text(json.dumps(board))
        query = self.ex.game.query
        query.side_effect = None
        self.ex.bootstrap = Mock()
        query.return_value = dict(ok=True, running=False, count=0, position=dict(x=0, y=0))
        train.step(self.ex, self.obs, self.params)
        self.ex.bootstrap.ensure_item.assert_called_once_with(self.obs, "locomotive", 2)
        self.obs["inventory"].update({"locomotive": 2, "cargo-wagon": 1})
        for count in range(3):
            query.return_value["count"] = count
            action = train.step(self.ex, self.obs, self.params)
            self.assertEqual(action["type"], "commission_freight")
            self.assertEqual(action["count_stage"], count)
        query.return_value.update(count=3, fuel=False)
        self.assertEqual(train.step(self.ex, self.obs, self.params)["status"], "waiting")
        query.return_value["fuel"] = True
        self.assertEqual(train.step(self.ex, self.obs, self.params)["status"], "waiting")

        def buffer(end):
            row = next(q for q in board["blocks"]["freight_" + end]["entities"] if q["name"] == "iron-chest")
            return next(e for e in self.obs["entities"] if ft._key(e) == ft._key(row))

        item = self.route["resource"]
        buffer("load")["inventory"] = {item: 200}
        self.assertEqual(train.step(self.ex, self.obs, self.params)["count_stage"], 3)
        query.return_value = dict(ok=True, running=True, started=99, train_id=11, cargo=0, at_home=True)
        self.assertIsNone(train.proof(self.ex, self.obs, {}, self.params))
        buffer("unload")["inventory"] = {item: 5}
        self.assertEqual(train.proof(self.ex, self.obs, {}, self.params)["unloaded_buffer"], 5)
        query.return_value["at_home"] = False
        self.assertIsNone(train.proof(self.ex, self.obs, {}, self.params))

    def test_unload_route_protects_future_fuel_inlet(self):
        self._powered()
        board = json.loads(self.board.read_text())
        source, inlet = board["blocks"]["freight_unload"]["ports"]
        with patch.object(feed.transport, "plan_connection", return_value={"ok": False}) as attempt:
            feed._prepare(self.ex, self.obs, board, source, [inlet], self.params["route"])
        protected = attempt.call_args.kwargs["keep_clear"]
        for step in (1, 2):
            self.assertIn(feed._advance(feed.xy(inlet), inlet["facing"], -step), protected)
            self.assertNotIn(feed._advance(feed.xy(source), source["facing"], step), protected)

    def test_freight_district_merge(self):
        self._powered()
        self.ex.game.query.side_effect = lambda _: dict(ok=True, blocked=[], max_span=5)
        board = json.loads(self.board.read_text())
        item = self.route["resource"]
        rows = [dict(name="transport-belt", position=dict(x=16.5, y=y + 0.5), direction=8) for y in range(-10, -2)]
        board["blocks"]["smelting_district"] = dict(entities=rows, reserved_area=[[15, -4], [20, 0]])
        self.board.write_text(json.dumps(board))
        source = dict(position=rows[0]["position"], direction="output", facing=8, item=item)
        state = dict(world_id="w", catalog_fingerprint="c", source_ports={item: source})
        (self.root / "smelting-district.json").write_text(json.dumps(state))
        live = self.obs["entities"]
        original = [dict(e, unit_number=i + 3000) for i, e in enumerate(rows)]
        live.extend(original)
        for i in range(20):
            result = feed.step(self.ex, self.obs, self.params)
            if result.get("status") == "succeeded":
                break
            self.assertIsNone(feed.proof(self.ex, self.obs, result, self.params))
            for action in result.get("actions", [result]):
                self.assertEqual(action.get("type"), "build", action)
                self.assertLess(action["position"]["x"], 16.5)
                self.obs["inventory"][action["item"]] -= 1
                live.append(dict(action, unit_number=len(live) + 4000))
        self.assertEqual(result.get("status"), "succeeded")
        self.assertEqual(feed.proof(self.ex, self.obs, result, self.params)["belts"], 14)
        saved = self.board.read_text()
        changed = json.loads(saved)
        changed["blocks"][feed.CAPABILITY]["entities"].pop(3)
        self.board.write_text(json.dumps(changed))
        self.assertIsNone(feed.proof(self.ex, self.obs, result, self.params))
        self.board.write_text(saved)
        original[1]["belt_inventory"] = {"stone": 1}
        self.assertIsNone(feed.proof(self.ex, self.obs, result, self.params))
        original[1].pop("belt_inventory")
        live[-1]["direction"] = 12
        self.assertIsNone(feed.proof(self.ex, self.obs, result, self.params))
