"""eval-1575138435 at 257 game minutes: the iron growth job's rules (live evidence, read-only probes).

Iron 300/min blocked ``owned_ore_trunk_trace_failed`` at ``(47.5, -25.5)``: the proven iron banks were
the district trunk bank (180/min, port 41.5,-29.5), a bank with its own consumer connection and an
extra bank whose output belt ends on the patch (port 47.5,-25.5). The two first banks had no proof:
their quiet-start defense deferral had lapsed (native tier ``mid``) and no turret stood, so the job
counted 60/min and connected a third module to the first proven bank, the dead end.
"""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from factorio_agent.outposts import MiningOutposts


def bank(port, *, ready=True, area=((27.0, -33.0), (45.0, -26.0)), scope=None):
    drill = {"name": "electric-mining-drill", "position": {"x": port[0] - 3, "y": port[1] + 2}}
    return {
        "ready": ready,
        "plan": {
            "resource": "iron-ore",
            "ports": [{"position": {"x": port[0], "y": port[1]}, "facing": 4, "item": "iron-ore"}],
            "entities": [drill],
        },
        "mining_reserved_area": [list(area[0]), list(area[1])],
        "nominal_rate_per_minute": 60.0,
        **({"defense_scope_id": scope} if scope else {}),
    }


def outposts(banks):
    found = MiningOutposts.__new__(MiningOutposts)
    found.state = {"world_id": "w", "banks": banks}
    return found


OBS = {"world_id": "w", "tick": 1, "resources": {"iron-ore": {"position": {"x": 36, "y": -29}}}, "entities": []}


class TrunkPrimaryTests(unittest.TestCase):
    def test_a_new_module_feeds_the_patch_trunk_not_a_dead_end_bank(self):
        trunk = bank((41.5, -29.5))
        dead_end = bank((47.5, -25.5), area=((39, -29.0), (48.0, -21)))
        found = outposts([trunk, dead_end])
        calls = []

        def connected(obs, primary, count):
            calls.append(primary)
            if primary is dead_end:
                return {"ok": False, "reason": "owned_ore_trunk_trace_failed", "trace": {"position": [47.5, -25.5]}}
            return {"ok": True, "plan": {"resource": "iron-ore"}}

        with (
            patch.object(
                MiningOutposts,
                "prepare_extension",
                return_value={"ok": False, "reason": "paired_mining_reserved_columns_exhausted"},
            ),
            patch.object(MiningOutposts, "prepare_connected_bank", side_effect=connected),
        ):
            growth = found.plan_growth(OBS, "iron-ore", 300, 60, [dead_end])
        self.assertIs(calls[0], trunk)  # the patch's trunk bank first, though only the dead end proved
        self.assertTrue(growth["connected"]["ok"])

    def test_a_trunk_failure_after_the_trace_is_not_retried_on_another_bank(self):
        trunk, other = bank((41.5, -29.5)), bank((22.5, -21.5), area=((19, -33), (26, -18.0)))
        found = outposts([trunk, other])
        with (
            patch.object(MiningOutposts, "prepare_extension", return_value={"ok": False, "reason": "x"}),
            patch.object(
                MiningOutposts,
                "prepare_connected_bank",
                return_value={"ok": False, "reason": "no_clean_extra_bank_connection_to_owned_ore_trunk"},
            ) as connect,
        ):
            growth = found.plan_growth(OBS, "iron-ore", 300, 60, [trunk, other])
        self.assertEqual(connect.call_count, 1)  # the site search is expensive: once
        self.assertEqual(growth["failure"]["upstream_extension_failure"], "x")


class LapsedDefenseTests(unittest.TestCase):
    def test_an_unproven_bank_with_a_lapsed_deferral_is_armed_before_growth(self):
        armed = {"type": "take_full_magazines", "item": "firearm-magazine", "count": 10}
        found = outposts([bank((41.5, -29.5), scope="mining-9832b1cf645497eef02f")])
        found.path = SimpleNamespace(parent=None)
        found.builder = SimpleNamespace(catalog=None)
        obs = dict(OBS, technologies={"electric-mining-drill": True})
        with (
            patch.object(MiningOutposts, "publish_reservations", return_value=None),
            patch("factorio_agent.depleted_drill_retirement.effective_mining_plan", side_effect=lambda g, o, p: p),
            patch.object(MiningOutposts, "find", return_value={"name": "electric-mining-drill"}),
            patch.object(MiningOutposts, "bank_proof", return_value=None),
            patch.object(MiningOutposts, "bank_powered", return_value=True),
            patch.object(MiningOutposts, "_construction_coverage", return_value=armed) as cover,
            patch.object(MiningOutposts, "plan_growth") as growth,
        ):
            result = found.step(obs, {"resource": "iron-ore", "rate_per_minute": 300.0})
        self.assertEqual(result, armed)
        cover.assert_called_once()
        growth.assert_not_called()


def belt(x, y, direction, unit=0):
    return {"name": "transport-belt", "position": {"x": x, "y": y}, "direction": direction, "unit_number": unit}


class DeadEndBankTests(unittest.TestCase):
    """375 min: the extra iron bank (2 drills, port 47.5,-25.5 facing north) still fed nothing; its port
    belt was full of ore 4 tiles south of the trunk (41.5,-29.5 east, full belt at 47.5,-29.5) and the
    growth job blocked ``no_clean_extra_bank_connection_to_owned_ore_trunk`` looking for a far patch."""

    def setUp(self):
        import json, tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        trunk_port = {"position": {"x": 41.5, "y": -29.5}, "facing": 4, "item": "iron-ore", "direction": "output"}
        (root / "smelting-district.json").write_text(
            json.dumps({"world_id": "w", "source_ports": {"iron-ore": trunk_port}}), encoding="utf-8"
        )
        (root / "pcb-board.json").write_text(json.dumps({"connections": []}), encoding="utf-8")
        self.root = root
        self.trunk = bank((41.5, -29.5))
        self.dead = bank((47.5, -25.5), area=((39, -29.0), (48.0, -21)))
        self.found = outposts([self.trunk, self.dead])
        self.found.path = root / "mining-outposts.json"
        self.entities = [belt(41.5, -29.5, 4), belt(47.5, -29.5, 4, 1719), belt(47.5, -25.5, 0)]

    def tearDown(self):
        self.tmp.cleanup()

    def test_side_load_after_a_registered_live_tap_on_a_short_trunk(self):
        import json

        belts = [belt(x, -29.5, 4, i + 1) for i, x in enumerate((41.5, 42.5, 44.5))]
        tap = dict(belt(43.5, -29, 4, 99), name="splitter")
        (self.root / "smelting-district.json").write_text(json.dumps({"world_id": "w", "plan": {"entities": belts}}))

        def legal(body):
            payload, _ = json.JSONDecoder().raw_decode(body.split("helpers.json_to_table(", 1)[1])
            return {"ok": True, "indices": list(range(1, len(json.loads(payload)["targets"]) + 1))}

        self.found.game = SimpleNamespace(query=legal)
        with (
            patch("factorio_agent.mine_trunk.tap_passthrough", return_value={(43.5, -29.5): tap}),
            patch("factorio_agent.mine_trunk.lane_head", return_value=None),
            patch("factorio_agent.outposts.mining_reservations", return_value=[]),
        ):
            obs = {"world_id": "w", "entities": belts + [tap]}
            targets = self.found._trunk_targets(obs, self.trunk)["targets"]
            self.assertEqual([t["target"] for t in targets], [belts[1], belts[1], belts[-1], belts[-1]])
            self.assertEqual([t["bypassed_taps"] for t in targets], [0, 0, 1, 1])
            obs["entities"] = belts + [dict(tap, direction=8)]
            self.assertEqual(self.found._trunk_targets(obs, self.trunk)["targets"], [])
            obs["entities"] = belts
            self.assertEqual(self.found._trunk_targets(obs, self.trunk)["targets"], [])

    def test_a_ready_bank_whose_port_belt_runs_into_nothing_is_a_dead_end(self):
        obs = dict(OBS, entities=self.entities)
        self.assertEqual(self.found.dead_end_banks(obs, "iron-ore"), [self.dead])
        # The district's source port and a bank with a belt in front of its port are not.
        fed = dict(OBS, entities=self.entities + [belt(47.5, -26.5, 0)])
        self.assertEqual(self.found.dead_end_banks(fed, "iron-ore"), [])

    def test_capacity_excludes_isolated_bank_until_connection_is_commissioned(self):
        obs = dict(OBS, entities=self.entities)
        target = {"resource": "iron-ore", "rate_per_minute": 120}
        with patch.object(MiningOutposts, "bank_proof", return_value={"nominal_rate_per_minute": 60}):
            self.assertIsNone(self.found.proof(obs, target))
            self.dead["pending_extension"] = {"dead_end_connection": {"tick": 1}}
            obs["entities"] = self.entities + [belt(47.5, -26.5, 0)]
            self.assertIsNone(self.found.proof(obs, target))
            self.dead.pop("pending_extension")
            self.dead["consumer_connection"] = {"target": {"unit_number": 1719}}
            self.assertEqual(self.found.proof(obs, target)["nominal_rate_per_minute"], 120)

    def test_a_port_another_block_takes_is_not_a_dead_end(self):
        import json

        (self.root / "pcb-board.json").write_text(
            json.dumps({"connections": [{"source": {"x": 47.5, "y": -25.5}, "item": "iron-ore"}]}), encoding="utf-8"
        )
        self.assertEqual(self.found.dead_end_banks(dict(OBS, entities=self.entities), "iron-ore"), [])

    def test_background_connection_only_advances_its_own_verified_collector(self):
        self.found.builder = SimpleNamespace(catalog=SimpleNamespace(fingerprint="c"))
        self.found.state["catalog_fingerprint"] = "c"
        self.dead.update(world_id="w", catalog_fingerprint="c")
        drill = dict(self.dead["plan"]["entities"][0], unit_number=50, direction=0)
        self.dead["native_drill_bindings"] = [drill]
        obs = dict(OBS, entities=self.entities + [dict(drill, unit_number=51)])
        wired = dict(self.dead, ok=True, dead_end_connection=dict(tick=1))
        with (
            patch.object(MiningOutposts, "prepare_dead_end_connection", return_value=wired) as connect,
            patch.object(MiningOutposts, "_advance_extension", return_value=dict(type="build")) as advance,
        ):
            self.assertIsNone(self.found.connect_idle_bank(obs, "iron-ore"))
            connect.assert_not_called()
            obs["entities"][-1] = drill
            obs["tick"] += 3600
            self.assertEqual(self.found.connect_idle_bank(obs, "iron-ore")["type"], "build")
            self.assertTrue(self.found.path.exists())
            obs["tick"] += 180
            self.assertEqual(self.found.connect_idle_bank(obs, "iron-ore")["type"], "build")
            connect.assert_called_once()
            self.dead["pending_extension"] = dict(self.dead["pending_extension"], dead_end_connection=None)
            obs["tick"] += 180
            self.assertIsNone(self.found.connect_idle_bank(obs, "iron-ore"))
            self.assertEqual(advance.call_count, 2)

    def test_growth_connects_the_dead_end_bank_before_extending_or_adding_a_module(self):
        obs = dict(OBS, entities=self.entities)
        wired = dict(self.dead, consumer_connection={"target": {"unit_number": 1719}}, ok=True)
        with (
            patch.object(MiningOutposts, "prepare_dead_end_connection", return_value=wired) as connect,
            patch.object(MiningOutposts, "prepare_extension") as extend,
            patch.object(MiningOutposts, "prepare_connected_bank") as module,
        ):
            growth = self.found.plan_growth(obs, "iron-ore", 420, 270, [self.trunk, self.dead])
        self.assertIs(growth["bank"], self.dead)
        self.assertNotIn("ok", growth["extension"])
        self.assertEqual(connect.call_args.args[2][0], self.trunk)  # onto the patch trunk
        extend.assert_not_called()
        module.assert_not_called()

    def test_a_standing_bank_preflights_only_its_new_route_onto_the_nearest_trunk_target(self):
        route = [belt(47.5, -26.5, 0), belt(47.5, -27.5, 0), belt(47.5, -28.5, 0)]
        targets = [
            {
                "destination": {"position": {"x": x, "y": -28.5}, "facing": 0, "item": "iron-ore"},
                "target": belt(x, -29.5, 4, 1700 + int(x)),
            }
            for x in (44.5, 47.5, 53.5)
        ]
        self.dead["plan"]["entities"].append(belt(47.5, -25.5, 0))
        self.found.game = self.found.builder = None
        checked = []
        with (
            patch(
                "factorio_agent.outposts.belt_connection",
                return_value={"ok": True, "entities": route, "underground_pairs": [], "route_metrics": {"length": 3}},
            ) as connect,
            patch(
                "factorio_agent.outposts.preflight",
                side_effect=lambda g, b, o, es: checked.append(es) or {"ok": True, "clear_obstacles": []},
            ),
        ):
            routed, tried = self.found._route_to_trunk(
                dict(OBS, entities=self.entities), self.dead, targets, None, built=True
            )
        self.assertEqual(connect.call_args.args[4]["position"], {"x": 47.5, "y": -28.5})  # nearest first
        self.assertEqual(checked, [route])
        self.assertEqual(len(routed["plan"]["entities"]), 5)
        self.assertEqual(routed["consumer_connection"]["kind"], "same-item perpendicular side-load")
        self.assertEqual(tried["routes"], 1)


class WaypointRouteTests(unittest.TestCase):
    """steel_supply blocked 77 min: the coal route 52.5,34.5 -> 67.5,-126.5 (176 tiles across the base)
    had no corridor on every candidate; 52.5,34.5 -> 58.5,-60.5 and 58.5,-61.5 -> 67.5,-126.5 both fit."""

    SOURCE = {"item": "coal", "direction": "output", "position": {"x": 52.5, "y": 34.5}, "facing": 4}
    DESTINATION = {"item": "coal", "direction": "input", "position": {"x": 67.5, "y": -126.5}, "facing": 4}

    def test_waypoints_lie_beside_the_source_line_toward_the_destination(self):
        from factorio_agent.transport import waypoints

        found = waypoints(self.SOURCE, self.DESTINATION)
        self.assertEqual(found[0], (58.5, -45.5, 0))  # half way north, six tiles east of the source line
        self.assertTrue(all(f == 0 for _, _, f in found))
        near = dict(self.DESTINATION, position={"x": 60.5, "y": 0.5})
        self.assertEqual(waypoints(self.SOURCE, near), [])  # short routes never take legs

    def test_two_legs_join_straight_and_the_second_avoids_the_first(self):
        from factorio_agent import remedy, transport

        calls = []

        def leg(game, builder, obs, source, destination, reserved=(), **options):
            calls.append((source["position"], destination["position"], len(reserved)))
            if len(calls) == 1:
                return {"ok": False, "reason": "no_clean_trunk_corridor"}  # the direct route
            a, b = source["position"], destination["position"]
            belt = {"name": "transport-belt", "position": dict(a), "direction": source["facing"]}
            span = abs(a["x"] - b["x"]) + abs(a["y"] - b["y"])
            return {
                "ok": True,
                "entities": [belt, {"name": "transport-belt", "position": dict(b), "direction": 0}],
                "required_items": {"transport-belt": 2},
                "route_metrics": {"length": span, "turns": 1},
            }

        with patch.object(transport, "_plan_connection", side_effect=leg):
            plain = transport.plan_connection(None, None, {}, self.SOURCE, self.DESTINATION)
            calls.clear()
            with remedy.applied({"route_waypoints": True}):
                legs = transport.plan_connection(None, None, {}, self.SOURCE, self.DESTINATION)
        self.assertFalse(plain["ok"])
        self.assertTrue(legs["ok"])
        (_, w1, _), (w2, _, reserved) = calls[1], calls[2]
        self.assertEqual((w2["x"], w2["y"]), (w1["x"], w1["y"] - 1))  # the second leg starts one tile on
        self.assertEqual(reserved, 2)  # the first leg's belts are reserved for the second
        self.assertEqual(legs["required_items"], {"transport-belt": 4})
        self.assertEqual(legs["ports"], [self.SOURCE, self.DESTINATION])


class PowerGrowthTests(unittest.TestCase):
    """257 min: one pair (2 engines, 1.8 MW) "working" with energy 0, 29.5 % of the electric consumers
    low_power; the live receipt said demand 2139.5 kW, need 4140 kW, 2 pairs short."""

    CATALOG = {
        "entities": {
            "steam-engine": {"energy_production": 15000},
            "lab": {"energy_usage": 1000},
            "assembling-machine-1": {"energy_usage": 1250},
            "electric-mining-drill": {"energy_usage": 1500},
            "inserter": {"energy_usage": 245},
            "rocket-silo": {"energy_usage": 66500},
        }
    }

    def obs(self):
        engines = [
            {"name": "steam-engine", "status_name": "working", "energy": 0, "electric_network_id": 1} for _ in range(2)
        ]
        machines = [{"name": "lab", "status_name": "low_power", "electric_network_connected": True}] * 8
        machines += [
            {"name": "assembling-machine-1", "status_name": "low_power", "electric_network_connected": True}
        ] * 8
        machines += [
            {"name": "assembling-machine-1", "status_name": "full_output", "electric_network_connected": True}
        ] * 14
        machines += [
            {"name": "electric-mining-drill", "status_name": "working", "electric_network_connected": True}
        ] * 8
        return {"tick": 1, "entities": engines + machines}

    def test_a_browned_out_plant_is_short_and_the_next_stage_follows_the_first(self):
        from factorio_agent import power_growth as pg

        jobs = [{"capability": "steam_expansion", "parameters": {}, "status": "blocked"}]
        receipt = pg.power_receipt(self.obs(), self.CATALOG, jobs)
        self.assertEqual(receipt["capacity_kw"], 1800.0)  # engines at their limit still generate
        self.assertEqual(receipt["demand_kw"], 8 * 60 + 8 * 75 + 8 * 90)
        self.assertTrue(receipt["grow"])
        self.assertGreaterEqual(receipt["pairs_short"], 1)
        caps = {"steam_expansion": {"requires": []}}
        # The first pair is the roadmap's (blocked here: the ladder owns it); no stage 2 beside it.
        self.assertEqual(pg.power_growth_nodes(jobs, [], {"power_growth": receipt}, caps), [])
        done = [{"capability": "steam_expansion", "parameters": {}, "status": "succeeded"}]
        receipt = pg.power_receipt(self.obs(), self.CATALOG, done)
        (node,) = pg.power_growth_nodes(done, [], {"power_growth": receipt}, caps)
        self.assertEqual((node["capability"], node["parameters"]), ("steam_expansion", {"stage": 2}))
        queued = [dict(node, status="pending")]
        self.assertEqual(pg.power_growth_nodes(done, queued, {"power_growth": receipt}, caps), [])

    def test_plate_and_research_growth_request_steam_before_a_brownout(self):
        from factorio_agent import power_growth as pg

        engines = [dict(name="steam-engine", status_name="working")] * 4
        active = [dict(name="electric-mining-drill", status_name="working", electric_network_id=1)] * 32
        obs = dict(entities=engines + active)
        done = [dict(capability="steam_expansion", parameters={}, status="succeeded")]
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, done)["grow"])
        mining = dict(capability="mining_outpost", parameters=dict(resource="iron-ore", rate_per_minute=180))
        plate = dict(grow=True, stages=[mining], package=dict(pairs=1, furnace_slots=2))
        obs["throughput_growth"] = dict(plates=[plate, dict(plate, grow=False)])
        obs["science_growth"] = dict(grow=True, upcoming_entities={"lab": 2, "inserter": 2})
        result = pg.power_receipt(obs, self.CATALOG, done)
        self.assertEqual(result["upcoming_kw"], round(180 + 120 + 10 * 14.7 * pg.INSERTER_DUTY, 1))
        self.assertEqual(result["brownout_share"], 0)
        self.assertEqual(result["pairs_short"], 1)
        nodes = pg.power_growth_nodes(done, [], dict(power_growth=result), {"steam_expansion": {}})
        self.assertEqual(nodes[0]["parameters"], {"stage": 2})
        for status in ("blocked", "failed"):
            self.assertFalse(pg.power_receipt(obs, self.CATALOG, done + [dict(mining, status=status)])["grow"])

    def test_a_queued_rocket_silo_counts_as_an_upcoming_load(self):
        from factorio_agent import power_growth as pg

        quiet = {
            "tick": 1,
            "entities": [{"name": "steam-engine", "status_name": "working", "energy": 5, "electric_network_id": 1}] * 2,
        }
        idle = pg.power_receipt(quiet, self.CATALOG, [])
        self.assertFalse(idle["grow"])
        silo = pg.power_receipt(quiet, self.CATALOG, [], [{"capability": "rocket_silo", "status": "pending"}])
        self.assertEqual(silo["upcoming_kw"], 3990.0)
        self.assertTrue(silo["grow"])
        self.assertEqual(silo["pairs_short"], 2)  # 3990 x 1.15 = 4588.5 kW over 1800 kW
        headroom = pg.power_receipt(
            quiet,
            self.CATALOG,
            [{"capability": "rocket_silo_x", "status": "waiting", "reason": "rocket_silo_power_headroom_short"}],
        )
        self.assertTrue(headroom["grow"])

    def test_base_radar_shortfall_requests_a_fresh_stage_only_on_its_own_grid(self):
        from factorio_agent import power_growth as pg

        obs = dict(
            tick=100, entities=[dict(name="steam-engine", status_name="working", energy=5, electric_network_id=3)] * 6
        )
        power = dict(
            reason="radar_measured_power_headroom_insufficient",
            tick=98,
            network_id=3,
            headroom_watts=469587.4,
            reserve_watts=1080000,
            offered_watts=5400000,
        )
        job = dict(
            capability="radar_network",
            status="blocked",
            reason="no_safe_powered_base_radar_site",
            evidence=dict(power=power),
        )
        steam = dict(capability="steam_expansion", status="succeeded", last_tick=90)
        result = pg.power_receipt(obs, self.CATALOG, [job, steam])
        self.assertEqual((result["radar_required_kw"], result["pairs_short"]), (6164, 1))
        direct = dict(job, reason="radar_native_power_margin_changed", evidence=power)
        self.assertTrue(pg.power_receipt(obs, self.CATALOG, [direct, steam])["grow"])
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [job, dict(steam, last_tick=99)])["grow"])
        for change in (dict(network_id=1), dict(tick=101), dict(headroom_watts=1080000), dict(offered_watts=0)):
            altered = dict(job, evidence=dict(power=dict(power, **change)))
            self.assertFalse(pg.power_receipt(obs, self.CATALOG, [altered, steam])["grow"])
        self.assertFalse(pg.power_receipt(dict(obs, tick=4000), self.CATALOG, [job, steam])["grow"])

    def test_refinery_replan_can_request_one_fresh_power_stage(self):
        from factorio_agent import power_growth as pg

        obs = dict(
            tick=100, entities=[dict(name="steam-engine", status_name="working", energy=5, electric_network_id=1)] * 12
        )
        check = dict(fits=False, time=102, reason="radar_measured_power_headroom_insufficient")
        job = dict(
            capability="advanced_petroleum",
            status="blocked",
            reason="advanced_no_site_allocation",
            blocked_at_time=101,
            remedies_tried=[check],
        )
        steam = dict(capability="steam_expansion", status="succeeded", progress_at_time=100)
        self.assertEqual(pg.power_receipt(obs, self.CATALOG, [job, steam])["pairs_short"], 1)
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [job, dict(steam, progress_at_time=103)])["grow"])
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [dict(job, blocked_at_time=103)])["grow"])
        job["remedies_tried"].append(dict(time=104, fits=False, reason="no_site"))
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [job])["grow"])

    def test_silo_measured_shortfall_overrides_quiet_grid_until_next_pair(self):
        from factorio_agent import power_growth as pg

        obs = dict(
            tick=100, entities=[dict(name="steam-engine", status_name="working", energy=5, electric_network_id=1)] * 16
        )
        job = dict(
            capability="rocket_silo",
            status="waiting",
            reason="rocket_silo_power_headroom_short",
            evidence=dict(tick=98, short_watts=1208017),
        )
        self.assertEqual(pg.power_receipt(obs, self.CATALOG, [job])["pairs_short"], 1)
        job["evidence"]["short_watts"] = 1500000
        self.assertEqual(pg.power_receipt(obs, self.CATALOG, [job])["pairs_short"], 2)
        job.update(reason="execution_slice_complete")
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [job])["grow"])
        job["evidence"].update(ok=False, needed_watts=7230000, headroom_watts=5730000)
        self.assertEqual(pg.power_receipt(obs, self.CATALOG, [job])["pairs_short"], 2)
        job.update(status="running", reason="repair a known armed post")
        self.assertEqual(pg.power_receipt(obs, self.CATALOG, [job])["pairs_short"], 2)
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [dict(job, status="succeeded")])["grow"])
        self.assertFalse(pg.power_receipt(dict(obs, tick=97), self.CATALOG, [job])["grow"])
        done = dict(capability="steam_expansion", status="succeeded", last_tick=99, parameters={})
        self.assertFalse(pg.power_receipt(obs, self.CATALOG, [job, done])["grow"])
        self.assertFalse(pg.power_receipt(dict(obs, tick=5000), self.CATALOG, [job])["grow"])

    def test_stage_parameters(self):
        from factorio_agent.power_growth import stage_of

        self.assertEqual(stage_of({}), 1)
        self.assertEqual(stage_of({"stage": 3}), 3)
        for bad in ({"stage": 1}, {"stage": "2"}, {"stage": 2, "x": 1}, {"stage": 99}):
            with self.assertRaises(ValueError):
                stage_of(bad)


if __name__ == "__main__":
    unittest.main()
