"""eval-1575138435 at ~440 game minutes: plastics research waited for good on the green proof.

Labs held green packs and stood ``no_research_in_progress`` while the job waited "for commissioned
green supply and powered labs to recover". The green proof failed on a bus trunk belt of the green
block's own lane extension (82.5,-119.5) that the steel block's later tap (splitter 82.0,-119.5)
had replaced. A read-only probe with the fix: the green proof passes and the step queues plastics.
"""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from factorio_agent import planned_tap
from factorio_agent.green_science import LogisticScience, starved_inputs
from factorio_agent.normal_research import NormalResearch

SPLITTER = {"name": "splitter", "position": {"x": 82.0, "y": -119.5}, "direction": 0}
TRUNK_BELT = {"name": "transport-belt", "position": {"x": 82.5, "y": -119.5}, "direction": 0}


def bus_state(built=True):
    return {
        "world_id": "w",
        "taps": [
            {
                "name": "steel_production:iron-plate",
                "owner": "steel_production",
                "built": built,
                "splitter": dict(SPLITTER, splitter_output_priority="left"),
                "remove": [{"x": 82.5, "y": -119.5}],
            }
        ],
    }


class ReleasedTileTests(unittest.TestCase):
    def test_growth_requires_commissioned_live_crossing_and_intact_pair(self):
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            green = LogisticScience.__new__(LogisticScience)
            green.path = root / "logistic-science.json"
            green.builder = Mock()
            green.builder.ensure_plan.return_value = dict(status="succeeded")
            row = dict(
                name="logistic_science:copper-plate",
                owner="logistic_science",
                built=True,
                extension={"2": 20},
                entities=[TRUNK_BELT],
            )
            plan = dict(entities=[TRUNK_BELT])
            green.state = dict(world_id="w", taps=[row], plan=plan, growth=dict(machines=5, plan=plan))
            (root / "pcb-board.json").write_text(json.dumps(dict(world_id="w", blocks={"logistic_science": plan})))
            bus = bus_state(False)
            tap = bus["taps"][0]
            bus["taps"].insert(0, row)
            mouth = dict(TRUNK_BELT, name="underground-belt")
            exit_belt = dict(mouth, position=dict(x=82.5, y=-121.5))
            tap.update(
                entities=[SPLITTER, mouth, exit_belt],
                underground_pairs=[dict(input=[82.5, -119.5], output=[82.5, -121.5], direction=0, span=2)],
            )
            obs = dict(
                world_id="w",
                entities=[
                    SPLITTER,
                    dict(
                        mouth, unit_number=5, underground_pair_verified=True, underground_neighbour=dict(unit_number=6)
                    ),
                    dict(exit_belt, unit_number=6, underground_pair_verified=True),
                ],
            )
            path = root / planned_tap.STATE_FILE
            path.write_text(json.dumps(bus))
            self.assertEqual(green.grow(obs, dict(machines=5))["status"], "waiting")
            self.assertEqual(green.builder.ensure_plan.call_args.args[1]["entities"], [])
            self.assertIn("growth", green.state)
            tap["built"] = True
            path.write_text(json.dumps(bus))
            self.assertTrue(green._growth_stands(obs, plan))
            self.assertFalse(green._growth_stands(dict(obs, entities=obs["entities"][1:]), plan))
            obs["entities"][1]["underground_neighbour"]["unit_number"] = 7
            self.assertFalse(green._growth_stands(obs, plan))
            self.assertEqual(plan["entities"], [TRUNK_BELT])

    def test_restarted_green_leaves_later_steel_cutover_alone_but_repairs_other_belts(self):
        from unittest.mock import Mock, patch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            other = dict(TRUNK_BELT, position=dict(x=82.5, y=-120.5))
            row = dict(
                name="logistic_science:copper-plate",
                owner="logistic_science",
                built=False,
                extension={"2": 107},
                entities=[TRUNK_BELT, other],
            )
            bus = bus_state(False)
            bus["taps"].insert(0, dict(row, built=True))
            (root / planned_tap.STATE_FILE).write_text(json.dumps(bus))
            (root / "pcb-board.json").write_text(json.dumps(dict(world_id="w")))
            green = LogisticScience.__new__(LogisticScience)
            green.path = root / "logistic-science.json"
            green.catalog = SimpleNamespace(fingerprint="c")
            green.builder = Mock()
            green.builder.ensure_plan.return_value = dict(type="build", position=other["position"])
            green.state = dict(
                world_id="w",
                catalog_fingerprint="c",
                published=True,
                phase="build",
                requested_rate=25,
                taps=[row],
                plan=dict(entities=[TRUNK_BELT, other]),
            )
            obs = dict(world_id="w", entities=[])
            with (
                patch.object(green, "repair_lab_join", return_value=None),
                patch.object(planned_tap, "publish", return_value=None),
                patch.object(planned_tap, "cutover", return_value=None) as cut,
            ):
                for built in (False, True):
                    bus["taps"][1]["built"] = built
                    (root / planned_tap.STATE_FILE).write_text(json.dumps(bus))
                    self.assertEqual(green.step(obs, dict(rate_per_minute=25))["position"], other["position"])
                    self.assertEqual(cut.call_args.args[3][0]["entities"], [other])
                    self.assertEqual(green.builder.ensure_plan.call_args.args[1]["entities"], [other])
            self.assertEqual(green.state["plan"]["entities"], [TRUNK_BELT, other])
            self.assertEqual(row["entities"], [TRUNK_BELT, other])
            for wrong, commissioned in (("other", True), ("w", False)):
                bus["world_id"] = wrong
                bus["taps"][0]["built"] = commissioned
                (root / planned_tap.STATE_FILE).write_text(json.dumps(bus))
                self.assertIs(
                    planned_tap.extension_build_view(root, obs, [row], green.state["plan"])[1], green.state["plan"]
                )

    def test_a_built_tap_releases_the_trunk_belt_it_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / planned_tap.STATE_FILE).write_text(json.dumps(bus_state()), encoding="utf-8")
            released = planned_tap.released_tiles(folder, "w")
            self.assertEqual(released, {(82.5, -119.5): SPLITTER})
            actual = {("splitter", 82.0, -119.5): dict(SPLITTER)}
            self.assertTrue(planned_tap.released_belt_stands(actual, released, TRUNK_BELT))
            self.assertFalse(planned_tap.released_belt_stands({}, released, TRUNK_BELT))
            self.assertEqual(planned_tap.released_tiles(folder, "other"), {})

    def test_powered_lab_append_preserves_consumed_prefix_only_after_lane_proof(self):
        with tempfile.TemporaryDirectory() as folder:
            green = LogisticScience.__new__(LogisticScience)
            green.path = Path(folder) / "logistic-science.json"
            join = dict(name="transport-belt", position=dict(x=1.5, y=2.5), direction=12, unit_number=100)
            labs = [
                dict(
                    name="lab",
                    position=dict(x=i * 4 + 0.5, y=0.5),
                    unit_number=i,
                    electric_network_connected=True,
                    energy=10,
                    inventory={},
                )
                for i in range(1, 7)
            ]
            green.state = dict(
                world_id="w",
                plan=dict(entities=[]),
                lab_join=join,
                commissioned_lab_units=[1, 2, 3, 4],
                requested_rate=10,
                nominal_machine_rate=10,
                rated_demand=dict(raw_items_per_minute={}),
            )
            green.science = SimpleNamespace(state=dict(stage=dict(labs=6), labs=dict(entities=labs)))
            lane = dict(ok=True, tick=500, left={"logistic-science-pack": 1}, right={})
            green.game = SimpleNamespace(query=lambda _: lane)
            obs = dict(world_id="w", tick=500, entities=[join, *labs])
            labs[-1]["inventory"] = {"logistic-science-pack": 1}
            self.assertIsNone(green.proof(obs))
            labs[-2]["inventory"] = labs[-1]["inventory"]
            labs[0]["unit_number"] = 70
            self.assertIsNone(green.proof(obs))
            labs[0]["unit_number"] = 1
            lane["left"] = {"iron-plate": 1}
            self.assertIsNone(green.proof(obs))
            self.assertEqual(green.state["commissioned_lab_units"], [1, 2, 3, 4])
            lane["left"] = {"logistic-science-pack": 1}
            self.assertEqual(green.proof(obs)["lab_units"], [1, 2, 3, 4, 5, 6])
            self.assertEqual(json.loads(green.path.read_text())["commissioned_lab_units"], [1, 2, 3, 4, 5, 6])

    def test_an_unbuilt_tap_releases_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / planned_tap.STATE_FILE).write_text(json.dumps(bus_state(False)), encoding="utf-8")
            self.assertEqual(planned_tap.released_tiles(folder, "w"), {})

    def test_the_green_proof_passes_a_trunk_belt_a_later_tap_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / planned_tap.STATE_FILE).write_text(json.dumps(bus_state()), encoding="utf-8")
            green = LogisticScience.__new__(LogisticScience)
            green.path = root / "logistic-science.json"
            green.state = {
                "world_id": "w",
                "plan": {"entities": [TRUNK_BELT]},
                "lab_join": {
                    "name": "transport-belt",
                    "position": {"x": 144.5, "y": -74.5},
                    "direction": 12,
                    "unit_number": 2394,
                },
            }
            obs = {"world_id": "w", "entities": [dict(SPLITTER, unit_number=7000)]}
            self.assertIsNone(green.proof(obs))
            # Past the plan check: the next check (the lab join, absent here) names the failure.
            self.assertEqual(green.last_proof_failure["reason"], "green_lab_join_changed")
            (root / planned_tap.STATE_FILE).write_text(json.dumps(bus_state(False)), encoding="utf-8")
            self.assertIsNone(green.proof(obs))
            self.assertEqual(green.last_proof_failure["reason"], "green_planned_entity_missing")


CATALOG = SimpleNamespace(
    recipes={
        "logistic-science-pack": {"ingredients": [{"name": "inserter"}, {"name": "transport-belt"}]},
        "inserter": {
            "ingredients": [{"name": "electronic-circuit"}, {"name": "iron-gear-wheel"}, {"name": "iron-plate"}]
        },
        "iron-gear-wheel": {"ingredients": [{"name": "iron-plate"}]},
    },
    recipe_for_product=lambda item: {
        "transport-belt": {"ingredients": [{"name": "iron-gear-wheel"}, {"name": "iron-plate"}]},
        "iron-gear-wheel": {"ingredients": [{"name": "iron-plate"}]},
        "electronic-circuit": {"ingredients": [{"name": "copper-cable"}, {"name": "iron-plate"}]},
    }.get(item),
)


def research():
    found = NormalResearch.__new__(NormalResearch)
    found.catalog = CATALOG
    return found


class SupplyGateTests(unittest.TestCase):
    def test_starved_green_machines_name_the_plate_gate(self):
        machines = [
            {"recipe": "inserter", "status_name": "item_ingredient_shortage"},
            {"recipe": "logistic-science-pack", "status_name": "working"},
        ]
        failure = {"reason": "no_green_on_the_lab_lane", **starved_inputs(machines)}
        wait = research()._supply_wait("green", "logistic-science-pack", failure)
        self.assertEqual(wait["status"], "waiting")
        self.assertEqual(wait["evidence"]["gate"], "plates_wait")
        self.assertEqual(wait["evidence"]["plates"], ["iron-plate"])
        # tools/waste_report.py counts "waiting for .*-plate" reasons as plate-bound.
        self.assertRegex(wait["reason"], r"waiting for .*-plate")

    def test_a_broken_green_block_names_the_failed_check(self):
        wait = research()._supply_wait("green", "logistic-science-pack", {"reason": "green_planned_entity_missing"})
        self.assertEqual(wait["evidence"]["gate"], "green_proof")
        self.assertIn("green_planned_entity_missing", wait["reason"])
        self.assertNotRegex(wait["reason"], r"waiting for .*-plate")

    def test_empty_labs_without_starved_machines_wait_for_packs(self):
        wait = research()._supply_wait("green", "logistic-science-pack", {"reason": "labs_without_green_packs"})
        self.assertEqual(wait["evidence"]["gate"], "packs_wait")

    def test_starved_inputs_reads_native_status(self):
        self.assertEqual(starved_inputs([{"recipe": "inserter", "status_name": "full_output"}]), {})
        self.assertEqual(
            starved_inputs([{"recipe": "iron-gear-wheel", "status_name": "no_ingredients"}]),
            {"starved_recipes": ["iron-gear-wheel"]},
        )


if __name__ == "__main__":
    unittest.main()
