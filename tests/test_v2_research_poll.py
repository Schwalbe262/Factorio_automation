import unittest

from factorio_agent.core.deterministic_game import _expand_transport_rows
from factorio_agent.jobs import _production_poll_delay, _research_poll_delay


class ResearchPollTests(unittest.TestCase):
    def test_production_backoff_only_for_passive_pass(self):
        obs = dict(entities=[None] * 5000)
        jobs = [dict(capability="rocket_silo", status="waiting", reason="rocket_silo_waits_for_processing_unit")]
        self.assertEqual(_production_poll_delay(obs, jobs, False), 6)
        self.assertEqual(_production_poll_delay(obs, jobs, True), 0)
        self.assertEqual(_production_poll_delay(dict(obs, repair_pending=True), jobs, False), 0)
        self.assertEqual(_production_poll_delay({}, jobs, False), 0)
        jobs.append(
            dict(
                capability="steam_expansion",
                status="waiting",
                reason="sampling native generation from the new engine pair for thirty game seconds",
            )
        )
        self.assertEqual(_production_poll_delay(obs, jobs, False), 3)
        self.assertEqual(_production_poll_delay(obs, jobs[1:], False), 0)
        jobs.append(dict(capability="nest_sweep", status="waiting"))
        self.assertEqual(_production_poll_delay(obs, jobs, False), 0)

    def test_large_research_only_and_no_pending_repairs(self):
        obs = dict(research="rocket-silo", entities=[None] * 12591)
        jobs = [dict(capability="research"), dict(capability="starter_retirement")]
        self.assertEqual(_research_poll_delay(obs, jobs), 6)
        self.assertEqual(_research_poll_delay(obs, jobs + [dict(capability="nest_sweep")]), 0)
        self.assertEqual(_research_poll_delay(dict(obs, repair_pending=True), jobs), 0)
        self.assertEqual(_research_poll_delay(dict(obs, entities=[]), jobs), 0)

    def test_only_throttle_sweep_while_crafting_guns(self):
        obs = dict(research="rocket-silo", entities=[None] * 5000, crafting_queue=[dict(recipe="gun-turret")])
        jobs = [dict(capability="nest_sweep")]
        self.assertEqual(_research_poll_delay(obs, iter(jobs)), 3)
        self.assertEqual(_research_poll_delay(dict(obs, repair_pending=True), jobs), 0)
        self.assertEqual(_research_poll_delay(dict(obs, crafting_queue=None), jobs), 0)
        self.assertEqual(_research_poll_delay(obs, jobs + [dict(capability="power")]), 0)

    def test_packed_transport_rows_match_native_arrays_including_empty_pipe(self):
        packed = ["b|123|-2.5|3.5|4|150|1|working|iron-ore|7", "p|9|2.5|-4.5|0|100||||"]
        arrays = [
            ["transport-belt", 123, -2.5, 3.5, 4, 150, 150, 0, 1, "working", False, {"iron-ore": 7}],
            ["pipe", 9, 2.5, -4.5, 0, 100, 100, 0, False, False, False, {}],
        ]
        _expand_transport_rows(packed)
        _expand_transport_rows(arrays)
        self.assertEqual(packed, arrays)

    def test_expand_native_rows_preserves_order_status_and_contents(self):
        other = {"name": "lab"}
        rows = [
            ["pipe", 12, 1.5, 3.5, 0, 80, 100, 0, False, False, False, {"water": 20}],
            other,
            ["transport-belt", 13, 1.5, 2.5, 4, 150, 150, 0, 1, "working", False, {"coal": 2}],
        ]
        _expand_transport_rows(rows)
        self.assertIs(rows[1], other)
        self.assertNotIn("status", rows[0])
        self.assertEqual(rows[0]["fluids"], {"water": 20})
        self.assertEqual(rows[2]["status_name"], "working")
        self.assertEqual(rows[2]["belt_inventory"], {"coal": 2})
        self.assertFalse(rows[2]["electric_network_connected"])

    def test_grid_rows_keep_damage_energy_status_and_disconnected_network(self):
        rows = [
            ["small-electric-pole", 12, 1.5, 3.5, 0, 80, 100, 0, False, False, False, False],
            ["inserter", 13, 1.5, 2.5, 4, 150, 150, 12.25, 1, "working", True, 3],
        ]
        _expand_transport_rows(rows)
        pole, arm = rows
        self.assertEqual((pole["type"], pole["health"], pole["max_health"]), ("electric-pole", 80, 100))
        self.assertNotIn("electric_network_id", pole)
        self.assertNotIn("status_name", pole)
        self.assertEqual((arm["type"], arm["energy"], arm["electric_network_id"]), ("inserter", 12.25, 3))
        self.assertEqual(arm["status_name"], "working")
        self.assertTrue(arm["electric_network_connected"])
        self.assertEqual(arm["fluids"], {})
