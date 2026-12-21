"""Research lane: run_jobs offers action-free passes to executors.idle_action."""

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from factorio_agent import progression
from factorio_agent.core.rcon import RconError
from factorio_agent.jobs import (
    IDLE_RESEARCH_INTERVAL_TICKS,
    Ledger,
    Request,
    StarterExecutors,
    run_jobs,
    run_slice,
    submit,
)
from factorio_agent.normal_research import NormalResearch

RED = {"name": "automation-science-pack", "amount": 1}
GREEN = {"name": "logistic-science-pack", "amount": 1}
WAIT = {"status": "waiting", "reason": "crafting_queue_busy"}
RESEARCH = {"type": "research", "technology": "cheap", "reason": "idle"}


class Game:
    def __init__(self, root):
        self.cfg = SimpleNamespace(runtime_dir=str(root))
        self.observation = {"ok": True, "world_id": "world", "tick": 100, "entities": [], "production": {}}
        self.actions = []
        self.act_error = None

    def observe(self):
        return json.loads(json.dumps(self.observation))

    def act(self, action):
        self.actions.append(action)
        if self.act_error is not None:
            raise self.act_error
        self.observation["tick"] += 1
        return {"ok": True}

    def save(self):
        pass


class PlainExecutor:
    """Scripted per-capability results; the last result repeats once a script runs out."""

    def __init__(self, scripts, proofs=None):
        self.scripts = {capability: list(results) for capability, results in scripts.items()}
        self.proofs = proofs or {}
        self.steps = []

    def step(self, capability, obs, parameters=None):
        self.steps.append((capability, obs["tick"]))
        script = self.scripts[capability]
        return script.pop(0) if len(script) > 1 else script[0]

    def proof(self, capability, obs, result, parameters=None):
        return self.proofs.get(capability)


class Executor(PlainExecutor):
    """A scripted idle lane on top of scripted jobs; an exception in the script is raised."""

    def __init__(self, scripts, idle=(), proofs=None):
        super().__init__(scripts, proofs)
        self.idle = list(idle)
        self.idle_calls = []

    def idle_action(self, obs):
        self.idle_calls.append(obs["tick"])
        result = self.idle.pop(0) if self.idle else None
        if isinstance(result, BaseException):
            raise result
        return result


class RunJobsHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.game = Game(self.root)
        submit(self.root, self.game, Request("starter", "world", 100, "starter"))
        done = run_slice(
            self.root,
            self.game,
            PlainExecutor({"starter": [{"status": "succeeded"}]}, proofs={"starter": {"ok": 1}}),
            "starter",
        )
        self.assertEqual(done["status"], "succeeded")
        submit(self.root, self.game, Request("power", "world", self.game.observation["tick"], "power"))

    def events(self, key="lane:research"):
        lines = (self.root / "job-events.jsonl").read_text(encoding="utf-8").splitlines()
        return [row for row in map(json.loads, lines) if row["key"] == key]

    def test_action_free_pass_performs_and_logs_the_idle_action(self):
        executor = Executor({"power": [WAIT]}, idle=[RESEARCH])
        receipt = run_jobs(self.root, self.game, executor, seconds=0.05)
        self.assertEqual(self.game.actions[0], RESEARCH)
        self.assertEqual(receipt["idle_actions"], 1)
        self.assertEqual(receipt["actions"], 0)
        kinds = [row["event"] for row in self.events()]
        self.assertEqual(kinds[:2], ["action_intent", "action_result"])
        self.assertEqual(self.events()[0]["action"], RESEARCH)
        # No job record carries the idle action.
        self.assertNotIn("pending_action", Ledger(self.root).data["jobs"]["power"])
        self.assertNotIn("lane:research", Ledger(self.root).data["jobs"])

    def test_idle_action_starts_a_new_pass_on_a_fresh_observation(self):
        executor = Executor({"power": [WAIT]}, idle=[RESEARCH])
        run_jobs(self.root, self.game, executor, seconds=0.05)
        ticks = [tick for capability, tick in executor.steps if capability == "power"]
        self.assertGreaterEqual(len(ticks), 2)
        self.assertEqual(ticks[1], ticks[0] + 1)

    def test_not_called_on_a_pass_where_a_job_acted(self):
        craft = {"type": "craft", "recipe": "iron-gear-wheel", "count": 1}
        executor = Executor({"power": [craft, WAIT]})
        run_jobs(self.root, self.game, executor, seconds=0.05)
        acted_tick = executor.steps[0][1]
        self.assertNotIn(acted_tick, executor.idle_calls)
        self.assertIn(acted_tick + 1, executor.idle_calls)

    def test_receipt_reports_zero_idle_actions_when_lane_returns_nothing(self):
        executor = Executor({"power": [WAIT]})
        receipt = run_jobs(self.root, self.game, executor, seconds=0.05)
        self.assertEqual(receipt["idle_actions"], 0)
        self.assertEqual(self.game.actions, [])
        self.assertTrue(executor.idle_calls)

    def test_executor_without_hook_still_runs(self):
        receipt = run_jobs(self.root, self.game, PlainExecutor({"power": [WAIT]}), seconds=0.05)
        self.assertEqual(receipt["idle_actions"], 0)

    def test_ordinary_planning_failure_is_logged_and_swallowed(self):
        executor = Executor({"power": [WAIT]}, idle=[ValueError("unknown technology: ghost")])
        receipt = run_jobs(self.root, self.game, executor, seconds=0.05)
        self.assertEqual(receipt["idle_actions"], 0)
        errors = [row for row in self.events() if row["event"] == "action_error"]
        self.assertIn("ghost", errors[0]["error"])

    def test_ordinary_act_failure_is_logged_and_swallowed(self):
        self.game.act_error = RuntimeError("research rejected")
        executor = Executor({"power": [WAIT]}, idle=[RESEARCH])
        receipt = run_jobs(self.root, self.game, executor, seconds=0.05)
        self.assertEqual(receipt["idle_actions"], 0)
        self.assertEqual([row["event"] for row in self.events()], ["action_intent", "action_error"])

    def test_timeout_propagates(self):
        self.game.act_error = TimeoutError("server outcome unknown")
        executor = Executor({"power": [WAIT]}, idle=[RESEARCH])
        with self.assertRaises(TimeoutError):
            run_jobs(self.root, self.game, executor, seconds=0.05)

    def test_rcon_error_propagates_although_it_is_a_runtime_error(self):
        executor = Executor({"power": [WAIT]}, idle=[RconError("RCON connection closed")])
        with self.assertRaises(RconError):
            run_jobs(self.root, self.game, executor, seconds=0.05)


def tech(prerequisites=(), ingredients=(RED,), unit_count=10, unlocks=()):
    return {
        "prerequisites": list(prerequisites),
        "ingredients": list(ingredients),
        "unit_count": unit_count,
        "unlocks": list(unlocks),
    }


class Supply:
    def __init__(self, ok=True):
        self.ok = ok
        self.state = {}

    def proof(self, obs):
        return {"science_units": 5} if self.ok else None


class IdleActionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.catalog = SimpleNamespace(
            fingerprint="catalog",
            technologies={
                "cheap": tech(unit_count=1),
                "drill-tech": tech(unit_count=50, unlocks=["electric-mining-drill"]),
                "green-tech": tech(ingredients=(RED, GREEN), unit_count=1),
            },
        )
        self.science, self.green = Supply(), Supply(ok=False)
        game = SimpleNamespace(cfg=SimpleNamespace(runtime_dir=str(self.root)))
        self.executors = object.__new__(StarterExecutors)
        self.executors.game = game
        self.executors.catalog = self.catalog
        self.executors.normal_research = NormalResearch(game, self.catalog, self.science, self.green)
        self.jobs = {}
        self.write_jobs()

    def test_burner_fuel_upkeep_comes_before_research_and_runs_while_research_is_active(self):
        fuel = {"type": "insert", "item": "coal", "count": 8}
        seen = []

        def maintain_fuel(observation):
            seen.append(observation)
            return fuel

        self.executors.bootstrap = SimpleNamespace(maintain_fuel=maintain_fuel)
        self.executors.starter_observation = lambda obs: obs
        self.assertEqual(self.executors.idle_action(self.obs(research="cheap")), fuel)
        self.assertEqual(len(seen), 1)
        # A plain wait from fuel upkeep is not an action; research selection follows.
        self.executors.bootstrap = SimpleNamespace(maintain_fuel=lambda observation: {"status": "waiting"})
        self.assertIsNone(
            self.executors.idle_action(self.obs(research="cheap", research_queue=["cheap", "drill-tech"]))
        )

    def write_jobs(self, *rows):
        jobs = {f"j{index}": dict(row, world_id="world") for index, row in enumerate(rows)}
        ledger = {"schema_version": 2, "world_id": "world", "jobs": jobs, "last_tick": 0}
        (self.root / "jobs.json").write_text(json.dumps(ledger), encoding="utf-8")

    def obs(self, tick=1000, **extra):
        production = {name: {"consumed": 0} for name in ("automation-science-pack", "logistic-science-pack")}
        return {"world_id": "world", "tick": tick, "technologies": {}, "production": production, **extra}

    def roadmap_done_through(self, step_id):
        rows = []
        for step in progression.ROADMAP:
            rows.append({"capability": step.capability, "parameters": dict(step.parameters), "status": "succeeded"})
            if step.id == step_id:
                return rows
        raise AssertionError(step_id)

    def test_fallback_queues_supplied_research_cheapest_first(self):
        action = self.executors.idle_action(self.obs())
        self.assertEqual(action["type"], "research_queue")
        self.assertEqual(action["technologies"], ["cheap", "drill-tech"])

    def test_generated_rocket_research_precedes_optional_upgrades_after_blue(self):
        from factorio_agent.rocket_plan import research_id

        blue = {"name": "chemical-science-pack", "amount": 1}
        self.catalog.technologies.update(
            {
                "processing-unit": tech(ingredients=(RED, GREEN, blue)),
                "concrete": tech(ingredients=(RED, GREEN)),
                "rocket-silo": tech(prerequisites=("processing-unit", "concrete"), ingredients=(RED, GREEN, blue)),
                "mining-productivity-2": tech(ingredients=(RED, GREEN, blue)),
            }
        )
        tail = [
            dict(id=research_id(name), capability="research", parameters={"technology": name}, after=[])
            for name in ("processing-unit", "concrete", "rocket-silo")
        ]
        self.green.ok = True
        self.executors.normal_research.blue = Supply()
        obs = self.obs(research="cheap", technologies={"chemical-science-pack": True})
        jobs = self.roadmap_done_through("chemical_science")
        with patch("factorio_agent.rocket_plan.receipt", return_value={"tail": tail}) as receipt:
            plan = self.executors.research_queue_plan(obs, jobs=jobs)
            receipt.assert_called_once()
        self.assertEqual(plan[:4], ["cheap", "processing-unit", "concrete", "rocket-silo"])
        self.assertGreater(plan.index("mining-productivity-2"), 3)
        obs["rocket_plan"] = {"tail": tail}
        self.executors.normal_research.blue.ok = False
        plan = self.executors.research_queue_plan(obs, jobs=jobs)
        self.assertEqual(plan[:2], ["cheap", "concrete"])
        self.assertNotIn("processing-unit", plan)
        self.assertNotIn("rocket-silo", plan)

    def test_reserve_iron_between_hauls_only_for_an_active_remote_iron_bank(self):
        from types import SimpleNamespace
        from factorio_agent.handlers.research import _batch_iron

        ex = self.executors
        obs = self.obs(research="rocket-silo")
        obs["inventory"] = {"iron-plate": 50}
        bank = dict(consumer_connection=True, plan=dict(resource="iron-ore", other_patch={"distance": 230}))
        ex.outposts = SimpleNamespace(state=dict(banks=[bank]))
        jobs = {"mine": dict(capability="mining_outpost", parameters={"resource": "iron-ore"})}
        machine = dict(name="stone-furnace", position={"x": 1, "y": 2})
        ex.research_turn(obs, jobs, ["mine"])
        self.assertIsNone(_batch_iron(ex, obs, machine, "optional"))
        ex.research_turn(obs, jobs, [])
        self.assertEqual(_batch_iron(ex, obs, machine, "optional")["count"], 50)
        bank["ready"] = True
        ex.research_turn(obs, jobs, ["mine"])
        self.assertFalse(ex.reserve_mine_iron)
        drill = dict(name="electric-mining-drill", position={"x": 5.5, "y": 4.5})
        bank["plan"]["entities"] = [drill]
        ex.outposts.state["banks"].append(dict(bank, ready=False))
        obs.update(tick=4200, entities=[dict(drill, status_name="working")])
        ex.research_turn(obs, jobs, ["mine"])
        self.assertFalse(ex.reserve_mine_iron)
        self.catalog.technologies["fuel"] = dict(ingredients=[dict(name="chemical-science-pack")])
        obs["research"] = "cheap"
        ex.research_turn(obs, jobs, ["mine"])
        self.assertTrue(ex.reserve_mine_iron)
        obs["research"] = "fuel"
        ex.research_turn(obs, jobs, ["mine"])
        self.assertFalse(ex.reserve_mine_iron)
        obs["tick"] = 10800
        ex.research_turn(obs, jobs, ["mine"])
        self.assertTrue(ex.reserve_mine_iron)
        obs.update(tick=15000, entities=[dict(drill, status_name="no_minable_resources")])
        ex.research_turn(obs, jobs, ["mine"])
        self.assertTrue(ex.reserve_mine_iron)

    def test_connected_iron_extension_reserves_one_minute_only_until_drills_stand(self):
        from types import SimpleNamespace

        ex = self.executors
        obs = self.obs(research="rocket-silo")
        drill = dict(name="electric-mining-drill", position={"x": 1.5, "y": 3.5})
        bank = dict(ready=True, consumer_connection=True, plan=dict(resource="iron-ore", entities=[]))
        extension = dict(resource="iron-ore", entities=[drill])
        bank["pending_extension"] = dict(plan=extension)
        ex.outposts = SimpleNamespace(state=dict(banks=[bank]))
        jobs = {"mine": dict(capability="mining_outpost", parameters={"resource": "iron-ore"})}
        for tick, live, expected in [(3500, [], True), (3600, [], False), (10800, [], True), (10900, [drill], False)]:
            ex.research_turn(dict(obs, tick=tick, entities=live), jobs, ["mine"])
            self.assertEqual(ex.reserve_mine_iron, expected)
        bank["plan"]["entities"] = [drill]
        ex.research_turn(dict(obs, tick=1, entities=[]), jobs, ["mine"])
        self.assertFalse(ex.reserve_mine_iron)

    def test_silo_interleaves_depleted_iron_survey_and_paid_build_across_slices(self):
        from types import SimpleNamespace

        ex = self.executors
        drill = dict(name="electric-mining-drill", position={"x": 5.5, "y": 4.5})
        bank = dict(ready=True, plan=dict(resource="iron-ore", entities=[drill]))
        ex.outposts = SimpleNamespace(state=dict(banks=[bank]))
        obs = self.obs(research="rocket-silo")
        obs["entities"] = [dict(drill, status_name="working")]
        jobs = dict(
            processor=dict(capability="produce", last_tick=100),
            silo=dict(capability="rocket_silo", last_tick=90),
            mine=dict(capability="mining_outpost", parameters={"resource": "iron-ore"}, last_tick=10),
        )
        order = list(jobs)
        self.assertIsNone(ex.research_turn(obs, jobs, order))
        obs["entities"][0]["status_name"] = "no_minable_resources"
        self.assertEqual(ex.research_turn(obs, jobs, order), "mine")
        jobs["mine"]["last_tick"] = 101
        self.assertIsNone(ex.research_turn(obs, jobs, order))
        jobs["silo"]["last_tick"] = 102
        obs["entities"][0]["status_name"] = "working"
        ex.outposts.state["banks"].append(
            dict(consumer_connection=True, plan=dict(resource="iron-ore", other_patch=True))
        )
        self.assertEqual(ex.research_turn(obs, jobs, order), "mine")
        self.assertTrue(ex.reserve_mine_iron)
        jobs["silo"]["pending_action"] = {}
        self.assertIsNone(ex.research_turn(obs, jobs, order))
        del jobs["silo"]["pending_action"]
        jobs["defense"] = dict(capability="nest_sweep")
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))

    @patch("factorio_agent.utility_science.ammo_wait_delivery", return_value={"type": "science_round"})
    def test_late_science_uses_only_passive_magazine_wait(self, delivery):
        ex = self.executors
        obs = self.obs(research="research-speed-6")
        wait = dict(status="waiting", reason="waiting for normally assembled factory magazines")
        with patch.object(ex, "_approved_initial_defense", return_value=wait) as defense:
            self.assertEqual(ex.step("utility_science", obs, {}), delivery.return_value)
            defense.return_value = dict(wait, reason="engine crafting queue is busy")
            self.assertEqual(ex.step("utility_science", obs, {}), delivery.return_value)
            self.assertEqual(ex.step("produce", obs, {}), defense.return_value)
            for result in (dict(wait, status="blocked"), dict(wait, type="insert"), dict(wait, reason="repair")):
                defense.return_value = result
                self.assertEqual(ex.step("utility_science", obs, {}), result)
            self.assertEqual(delivery.call_count, 2)

    @patch("factorio_agent.orbital_research.step")
    def test_thruster_delivery_during_passive_wait_cannot_change_research_or_preempt_defense(self, delivery):
        ex = self.executors
        obs = self.obs(research="space-platform-thruster")
        wait = dict(status="waiting", reason="engine crafting queue is busy")
        delivery.return_value = dict(type="insert", item="space-science-pack")
        with patch.object(ex, "_approved_initial_defense", return_value=wait) as defense:
            self.assertEqual(ex.step("orbital_thruster", obs, {}), delivery.return_value)
            self.assertEqual(ex.step("produce", obs, {}), wait)
            delivery.return_value = dict(type="research_queue")
            self.assertEqual(ex.step("orbital_thruster", obs, {}), wait)
            defense.return_value = dict(type="repair")
            self.assertEqual(ex.step("orbital_thruster", obs, {}), defense.return_value)
            self.assertEqual(delivery.call_count, 2)

    def test_idle_turret_iron_wait_only_allows_finished_belt_recovery(self):
        ex = self.executors
        ex.registered_belt_autodetect = True
        obs = self.obs(research="logistics-2")
        wait = dict(status="waiting", reason="waiting for drill-fed iron-plate production")
        with (
            patch.object(ex, "_approved_initial_defense", return_value=wait) as defense,
            patch.object(ex, "_registered_belt_upkeep") as upkeep,
        ):
            for action in (dict(type="take_many", item="transport-belt"), dict(type="repair_registered_belts")):
                upkeep.return_value = action
                self.assertEqual(ex.step("water_distribution", obs, {}), action)
                self.assertTrue(upkeep.call_args.kwargs["require_loss"])
            for action in (dict(type="take_many", item="iron-plate"), dict(type="craft"), None):
                upkeep.return_value = action
                self.assertEqual(ex.step("water_distribution", obs, {}), wait)
            upkeep.reset_mock()
            for result in (dict(wait, status="blocked"), dict(wait, type="insert"), dict(wait, reason="other")):
                defense.return_value = result
                self.assertEqual(ex.step("water_distribution", obs, {}), result)
            upkeep.assert_not_called()

    def test_late_lab_and_mine_share_turns_across_slices_without_preempting_defense(self):
        ex = self.executors
        obs = self.obs(research="research-speed-6")
        jobs = {
            "coal": dict(capability="mining_outpost", parameters={"resource": "coal"}, actions=0),
            "lab": dict(capability="utility_science", actions=0),
        }
        for expected in ("lab", "coal", "lab", "coal"):
            key = ex.research_turn(obs, jobs, list(jobs))
            self.assertEqual(key, expected)
            jobs[key]["actions"] += 1
        jobs["coal"]["pending_action"] = {}
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))
        del jobs["coal"]["pending_action"]
        jobs["defense"] = dict(capability="nest_sweep")
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))
        jobs["defense"] = dict(capability="defense_perimeter")
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))
        jobs["defense"] = dict(capability="steam_expansion")
        self.assertIsNone(ex.research_turn(obs, jobs, ["defense", "coal", "lab"]))

    def test_remote_iron_gets_every_third_turn_during_production_science(self):
        ex = self.executors
        obs = self.obs(research="research-speed-5")
        bank = dict(consumer_connection=True, plan=dict(resource="iron-ore", other_patch={"distance": 417}))
        ex.outposts = SimpleNamespace(state=dict(banks=[bank]))
        jobs = {
            "packs": dict(capability="production_science", actions=0),
            "mine": dict(capability="mining_outpost", parameters={"resource": "iron-ore"}, actions=0),
        }
        for expected in [None, None, "mine", None, None]:
            turn = ex.research_turn(obs, jobs, list(jobs))
            self.assertEqual(turn, expected)
            jobs[turn or "packs"]["actions"] += 1
        jobs["packs"]["pending_action"] = {}
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))
        del jobs["packs"]["pending_action"]
        jobs["defense"] = dict(capability="nest_sweep")
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))
        del jobs["defense"]
        bank["ready"] = True
        self.assertIsNone(ex.research_turn(obs, jobs, list(jobs)))

    def test_remote_iron_reserve_reaches_perimeter_before_mine_handler(self):
        ex = self.executors
        obs = self.obs(research="research-speed-5")
        with patch.object(ex, "_approved_initial_defense", return_value={"status": "waiting"}) as defense:
            for resource, reserved in (("coal", True), ("iron-ore", False), ("iron-ore", True)):
                ex.reserve_mine_iron = reserved
                ex.step("mining_outpost", obs, {"resource": resource})
                view = defense.call_args.args[0]
                self.assertEqual(bool(view.get("connecting_remote_iron")), reserved and resource == "iron-ore")
                self.assertNotIn("connecting_remote_iron", obs)

    def test_remote_mine_supplies_only_the_belt_provider_it_is_waiting_for(self):
        from types import SimpleNamespace
        from factorio_agent.handlers.mining import _supply_mine_belts

        chest = dict(name="iron-chest", position=dict(x=2.5, y=1.5))
        spec = dict(name="assembling-machine-1", recipe="transport-belt", position=dict(x=4.5, y=2.5))
        line = dict(entities=[spec], tail=dict(chest=dict(chest, direction=0)))
        state = dict(world_id="w", catalog_fingerprint="c", item="transport-belt", phase="verified", line=line)
        ex = SimpleNamespace(
            reserve_mine_iron=True,
            production_rows=SimpleNamespace(state=lambda item: state),
            catalog=SimpleNamespace(fingerprint="c"),
        )
        wait = dict(
            status="waiting", reason="waiting for machine-made transport-belt", evidence=dict(machine=dict(chest=chest))
        )
        machine = dict(
            spec,
            electric_network_connected=True,
            unit_number=10,
            products_finished=2,
            inventory={},
            status_name="item_ingredient_shortage",
        )
        obs = dict(world_id="w", inventory={"iron-plate": 50}, entities=[machine])
        self.assertEqual(_supply_mine_belts(ex, obs, wait)["type"], "insert")
        ex.reserve_mine_iron = False
        self.assertIs(_supply_mine_belts(ex, obs, wait), wait)
        ex.reserve_mine_iron = True
        chest["position"] = dict(x=9, y=9)
        self.assertIs(_supply_mine_belts(ex, obs, wait), wait)

    def test_busy_factory_gives_approved_research_a_bounded_turn(self):
        rows = {
            "build": dict(capability="produce", status="waiting", parameters={}),
            "labs": dict(capability="research", status="waiting", parameters={"technology": "drill-tech"}),
        }
        ex = self.executors
        obs = self.obs(research="cheap", research_queue=["cheap"])
        self.assertEqual(ex.research_turn(obs, rows, list(rows)), "labs")
        self.assertEqual(ex.step("research", obs, rows["labs"]["parameters"])["type"], "research_queue")
        self.assertIsNone(ex.research_turn(obs, rows, list(rows)))
        obs["tick"] += 1000
        rows["build"]["pending_action"] = {"type": "build"}
        self.assertIsNone(ex.research_turn(obs, rows, list(rows)))
        del rows["build"]["pending_action"]
        obs["research_queue"].append("drill-tech")
        self.assertIsNone(ex.research_turn(obs, rows, list(rows)))
        self.catalog.technologies["rocket-silo"] = dict(prerequisites=["drill-tech", "smelting"])
        self.assertIsNone(ex.research_turn(obs, rows, list(rows)))
        obs["technologies"]["smelting"] = True
        self.assertEqual(ex.research_turn(obs, rows, list(rows)), "labs")
        obs["tick"] += 1000
        obs["research_queue"].append("rocket-silo")
        self.assertIsNone(ex.research_turn(obs, rows, list(rows)))
        obs["research_queue"].remove("drill-tech")
        obs["technologies"]["drill-tech"] = True
        for row in obs["production"].values():
            row["consumed"] += 1
        self.assertEqual(ex.research_turn(obs, rows, list(rows)), "labs")
        result = ex.step("research", obs, rows["labs"]["parameters"])
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["evidence"]["technology"], "drill-tech")

    def test_queue_holding_every_planned_technology_gives_none(self):
        self.assertIsNone(
            self.executors.idle_action(self.obs(research="cheap", research_queue=["cheap", "drill-tech"]))
        )

    def test_running_research_with_a_short_queue_is_refilled_behind_it(self):
        action = self.executors.idle_action(self.obs(research="cheap", research_queue=["cheap"]))
        self.assertEqual(action["technologies"], ["drill-tech"])

    def test_full_native_queue_is_not_touched(self):
        for index in range(7):
            self.catalog.technologies[f"filler-{index}"] = tech(unit_count=1)
        queue = [f"filler-{index}" for index in range(7)]
        self.assertIsNone(self.executors.idle_action(self.obs(research=queue[0], research_queue=queue)))

    def test_active_research_step_job_does_not_stop_the_queue_refill(self):
        self.write_jobs({"capability": "research", "parameters": {"technology": "x"}, "status": "waiting"})
        self.assertEqual(self.executors.idle_action(self.obs())["type"], "research_queue")

    def test_unresolved_pending_action_gives_none(self):
        self.write_jobs({"capability": "power", "parameters": {}, "status": "running", "pending_action": {}})
        self.assertIsNone(self.executors.idle_action(self.obs()))

    def test_active_bootstrap_job_owning_research_gives_none(self):
        self.write_jobs({"capability": "bootstrap_research", "parameters": {"technology": "x"}, "status": "waiting"})
        self.assertIsNone(self.executors.idle_action(self.obs()))

    def test_missing_or_foreign_ledger_gives_none(self):
        (self.root / "jobs.json").unlink()
        self.assertIsNone(self.executors.idle_action(self.obs()))
        self.write_jobs()
        self.assertIsNone(self.executors.idle_action(self.obs(world_id="other")))

    def test_no_proven_lab_supply_gives_none(self):
        self.science.ok = False
        self.assertIsNone(self.executors.idle_action(self.obs()))

    def test_unsupplied_pack_is_never_chosen(self):
        del self.catalog.technologies["cheap"]
        del self.catalog.technologies["drill-tech"]
        self.assertIsNone(self.executors.idle_action(self.obs()))
        self.green.ok = True
        action = self.executors.idle_action(self.obs(tick=1000 + IDLE_RESEARCH_INTERVAL_TICKS))
        self.assertEqual(action["technologies"], ["green-tech"])

    def test_roadmap_recipes_steer_the_choice(self):
        self.write_jobs(*self.roadmap_done_through("bootstrap_logistics"))
        action = self.executors.idle_action(self.obs())
        self.assertEqual(action["technologies"][0], "drill-tech")

    def test_roadmap_research_steps_steer_the_choice(self):
        self.catalog.technologies["steel-processing"] = tech(unit_count=40)
        self.catalog.technologies["logistic-science-pack"] = tech(unit_count=40)
        self.write_jobs(*self.roadmap_done_through("research_logistic_science_pack"))
        action = self.executors.idle_action(self.obs())
        self.assertEqual(action["technologies"][:2], ["steel-processing", "cheap"])

    def test_attempts_are_rate_limited_by_game_tick(self):
        self.assertIsNotNone(self.executors.idle_action(self.obs(tick=1000)))
        self.assertIsNone(self.executors.idle_action(self.obs(tick=1000 + IDLE_RESEARCH_INTERVAL_TICKS - 1)))
        self.assertIsNotNone(self.executors.idle_action(self.obs(tick=1000 + IDLE_RESEARCH_INTERVAL_TICKS)))

    def test_a_none_result_also_counts_as_an_attempt(self):
        self.science.ok = False
        self.assertIsNone(self.executors.idle_action(self.obs(tick=1000)))
        self.science.ok = True
        self.assertIsNone(self.executors.idle_action(self.obs(tick=1100)))
        self.assertIsNotNone(self.executors.idle_action(self.obs(tick=1000 + IDLE_RESEARCH_INTERVAL_TICKS)))


if __name__ == "__main__":
    unittest.main()
