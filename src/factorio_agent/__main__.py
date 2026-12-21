"""CLI used by the gameplay subagent; never calls a model API."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from factorio_agent.core.deterministic_state import RunLock, _atomic_json
from . import runtime
from .jobs import CAPABILITIES, Ledger, Request, StarterExecutors, control, run_jobs, run_slice, submit, summary


class OneShotServices:
    """Build game access objects per command. A long-lived session supplies cached ones instead."""

    def game(self, root):
        return runtime.game_for(root)

    def catalog(self, root, game):
        return runtime.catalog_for(root, game)

    def executors(self, root, game, catalog):
        return StarterExecutors(game, catalog)


def _client_free(root) -> bool:
    """A client-free TEST run (``actor-client.json`` ``client: none``): no player owns the actor."""
    from . import actor_client

    try:
        return actor_client.mode(root) == actor_client.NONE
    except (OSError, ValueError):
        return False


def execute(argv=None, services=None):
    """Run one typed command and return its receipt. Raises on failure; never prints."""
    services = services or OneShotServices()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=Path("runtime/v2/dev-101"))
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--seed", type=int, default=101)
    create.add_argument("--server-port", type=int, default=34260)
    create.add_argument("--rcon-port", type=int, default=27060)
    for command in (
        "start",
        "connect-player",
        "observe",
        "capabilities",
        "actor-status",
        "checkpoint",
        "detach-client",
        "client-free-presence",
        "respawn-actor",
    ):
        commands.add_parser(command)
    recovery = commands.add_parser("recover-actor")
    recovery.add_argument("--world-id", required=True)
    recovery.add_argument("--expected-old-unit", type=int, required=True)
    recovery.add_argument("--expected-new-unit", type=int, required=True)
    parking = commands.add_parser("return-to-base")
    parking.add_argument("--world-id", required=True)
    parking.add_argument("--expected-actor-unit", type=int, required=True)
    for name in ("belongings-status", "recover-belongings"):
        belongings = commands.add_parser(name)
        belongings.add_argument("--world-id", required=True)
        belongings.add_argument("--expected-actor-unit", type=int, required=True)
        belongings.add_argument("--death-tick", type=int, required=True)
    commands.add_parser("stop-worker")
    commands.add_parser("clear-worker-stop")
    commands.add_parser("status").add_argument("--key")
    request = commands.add_parser("request")
    request.add_argument("--key", required=True)
    request.add_argument("--world-id", required=True)
    request.add_argument("--observed-tick", type=int, required=True)
    request.add_argument("--capability", required=True)
    request.add_argument("--parameters", default="{}", help="JSON object matching the capability contract")
    request.add_argument("--resource")
    request.add_argument("--cells", type=int)
    request.add_argument("--technology")
    request.add_argument("--product")
    request.add_argument("--rate-per-minute", type=float)
    request.add_argument("--priority", type=int, default=0, help="higher runs first among active jobs")
    execute = commands.add_parser("run")
    selection = execute.add_mutually_exclusive_group(required=True)
    selection.add_argument("--key")
    selection.add_argument("--all", action="store_true", help="interleave every active job")
    execute.add_argument("--seconds", type=float, default=25)
    worker = commands.add_parser("worker")
    worker.add_argument("--key", required=True)
    worker.add_argument("--max-seconds", type=float, default=900)
    for name in ("pause", "resume", "reconcile", "retry"):
        control_parser = commands.add_parser(name)
        control_parser.add_argument("--key", required=True)
        if name == "retry":
            control_parser.add_argument("--remedy", help="remedy rung JSON {rung, kind, options} (remedy ladder)")
    what_if = commands.add_parser("what-if", help="read-only re-plan of a blocked job with remedy options")
    what_if.add_argument("--key", required=True)
    what_if.add_argument("--rung", required=True)
    what_if.add_argument("--kind", default="replan")
    what_if.add_argument("--options", default="{}", help="remedy options JSON object")
    what_if.add_argument("--seconds", type=float, default=30.0)
    what_if.add_argument("--next", default="null", help="next_remedy JSON recorded on the job")
    watch = commands.add_parser("watch")
    watch.add_argument("--hide", action="store_true")
    args = parser.parse_args(argv)
    root = args.runtime.resolve()
    if args.command == "create":
        result = runtime.create(root, seed=args.seed, server_port=args.server_port, rcon_port=args.rcon_port)
    elif args.command == "start":
        result = runtime.start(root)
    elif args.command == "connect-player":
        result = runtime.connect_player(root)
    elif args.command == "checkpoint":
        with RunLock(root / "writer.lock"):
            game = services.game(root)
            obs = game.query("return {ok=true,world_id=d.world_id,tick=game.tick}")
            if not obs.get("ok"):
                raise RuntimeError(obs.get("reason", "live world observation required"))
            game.save()
            Ledger(root).event("world-lifecycle", "checkpoint_requested", tick=obs["tick"], world_id=obs["world_id"])
            result = {"status": "checkpoint_requested", "world_id": obs["world_id"], "observed_tick": obs["tick"]}
    elif args.command == "detach-client":
        from .actor_client import detach

        with RunLock(root / "writer.lock"):
            game = services.game(root)
            result = detach(root, game, services.catalog(root, game))
            if result.get("status") == "succeeded":
                Ledger(root).event("actor-lifecycle", "actor_detached", tick=(result.get("record") or {}).get("tick"))
    elif args.command == "client-free-presence":
        from .actor_client import presence

        with RunLock(root / "writer.lock"):
            result = presence(root, services.game(root))
    elif args.command == "respawn-actor":
        # Client-free only: the engine's player respawn, emulated (actor_death, docs/v2/HEADLESS.md).
        from .actor_death import respawn

        with RunLock(root / "writer.lock"):
            result = respawn(root, services.game(root))
            if result.get("status") == "succeeded" and not result.get("alive"):
                Ledger(root).event("actor-lifecycle", "actor_respawned", tick=result.get("tick"), result=result)
    elif args.command == "watch":
        from factorio_agent.core.deterministic_character import set_client_visibility

        result = set_client_visibility(runtime.configuration(root), visible=not args.hide)
    elif args.command == "capabilities":
        result = CAPABILITIES
    elif args.command == "actor-status":
        from .actor_recovery import inspect_actor_recovery

        result = inspect_actor_recovery(services.game(root))
    elif args.command == "recover-actor":
        from .actor_recovery import execute_actor_recovery

        with RunLock(root / "writer.lock"):
            game = services.game(root)
            action = dict(
                type="recover_actor",
                world_id=args.world_id,
                expected_old_unit=args.expected_old_unit,
                expected_new_unit=args.expected_new_unit,
            )
            result = execute_actor_recovery(game, args.world_id, args.expected_old_unit, args.expected_new_unit)
            game._record_action(action, result)
            Ledger(root).event(
                "actor-lifecycle",
                "actor_recovery",
                tick=result.get("tick"),
                old_unit=args.expected_old_unit,
                new_unit=args.expected_new_unit,
                result=result,
            )
    elif args.command == "belongings-status":
        from .corpse_recovery import inspect_corpse_recovery

        result = inspect_corpse_recovery(services.game(root), args.world_id, args.expected_actor_unit, args.death_tick)
    elif args.command == "return-to-base":
        from .defense_repairs import return_to_spawn_action

        with RunLock(root / "writer.lock"):
            game = services.game(root)
            action = return_to_spawn_action(game, args.world_id, args.expected_actor_unit)
            result = game.act(action) if action.get("type") else action
            Ledger(root).event("actor-lifecycle", "return_to_base", result=result)
    elif args.command == "recover-belongings" and _client_free(root):
        # No player owns a client-free corpse: the paid trip of actor_death (safe only without enemies near it).
        from .actor_death import recover

        with RunLock(root / "writer.lock"):
            game = services.game(root)
            if getattr(game, "expected_world", None) not in (None, args.world_id):
                raise ValueError("belongings world disagrees with bound game")
            result = recover(root, game, args.expected_actor_unit, args.death_tick)
            Ledger(root).event("actor-lifecycle", "belongings_recovery", tick=result.get("tick"), result=result)
    elif args.command == "recover-belongings":
        from .corpse_recovery import execute_corpse_recovery

        with RunLock(root / "writer.lock"):
            game = services.game(root)
            action = dict(
                type="recover_owned_belongings",
                world_id=args.world_id,
                expected_actor_unit=args.expected_actor_unit,
                death_tick=args.death_tick,
                keep_single_repair_tool=True,
            )
            receipt = execute_corpse_recovery(
                game, args.world_id, args.expected_actor_unit, args.death_tick, keep_single_repair_tool=True
            )
            game._record_action(action, receipt)
            result = {k: v for k, v in receipt.items() if k != "conservation"}
            Ledger(root).event("actor-lifecycle", "belongings_recovery", tick=result.get("tick"), result=result)
    elif args.command == "status":
        data = Ledger(root).data
        result = data["jobs"].get(args.key, {"status": "error", "reason": "unknown_job_key"}) if args.key else data
    elif args.command == "stop-worker":
        if not root.is_dir():
            raise ValueError("runtime directory does not exist")
        # Out-of-band input, consumed between durable actions by run_slice.
        # Do not contend for its writer lock or edit the job ledger here.
        stop = root / "stop.json"
        if not stop.exists():
            _atomic_json(stop, {"source": "gameplay-worker-cli", "requested_at": time.time()})
        result = {"ok": True, "status": "stop_requested"}
    elif args.command == "clear-worker-stop":
        stop = root / "stop.json"
        if stop.exists():
            marker = json.loads(stop.read_text(encoding="utf-8"))
            if marker.get("source") != "gameplay-worker-cli":
                raise ValueError("stop marker belongs to another operator")
            stop.unlink()
        result = {"ok": True, "status": "worker_stop_cleared"}
    elif args.command == "observe":
        game = services.game(root)
        obs = game.observe()
        if not obs.get("ok"):
            raise RuntimeError(obs.get("reason", "observation_failed"))
        obs["electricity"] = runtime.electricity_snapshot(game)
        from .defense_policy import DefensePolicy, assess_risk

        try:
            obs["adaptive_defense_risk"] = assess_risk(DefensePolicy(game, None).survey(obs), obs["world_id"])
        except (ValueError, KeyError, TypeError, RuntimeError):
            obs["adaptive_defense_risk"] = {
                "status": "unavailable",
                "reason": "bounded current producer and threat facts unavailable",
            }
        from .diagnostics import (
            production_rates,
            construction_budget,
            port_lane_snapshot,
            smelting_throughput_bounds,
            factory_constraints,
        )

        obs["production_rate_measurement"] = production_rates(root, obs)
        obs["belt_lane_observation"] = port_lane_snapshot(root, game, obs)
        if (root / "catalog.json").exists():
            obs["known_project_construction_budget"] = construction_budget(root, obs, services.catalog(root, game))
            obs["smelting_throughput_bounds"] = smelting_throughput_bounds(root, obs, services.catalog(root, game))
            from .planned_furnaces import furnace_block_claims

            try:
                obs["furnace_block_claims"] = furnace_block_claims(root, obs, services.catalog(root, game))
            except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
                obs["furnace_block_claims"] = {"blocks": [], "error": f"{type(exc).__name__}: {exc}"[:200]}
            from .bandwidth_audit import receipt as bandwidth_receipt

            try:  # planned belts through the lane flow model (docs/v2/LAYOUT_PRINCIPLES.md)
                obs["belt_bandwidth"] = bandwidth_receipt(root, obs)
            except Exception as exc:  # an audit must never break observe
                obs["belt_bandwidth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .early_start import ledger_jobs
            from .head_rework import receipt as head_rework_receipt

            try:  # a district bank head that limits growth (head_rework.feed_head_rework_nodes)
                rework = head_rework_receipt(root, obs, ledger_jobs(root, obs.get("world_id")))
                if rework is not None:
                    obs["feed_head_rework"] = rework
            except Exception as exc:  # an estimate must never break observe
                obs["feed_head_rework_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .bus_lane import receipt as bus_lane_receipt

            try:  # lanes of the built planned bus (bus_lane.bus_lane_nodes)
                lanes = bus_lane_receipt(root, obs)
                if lanes is not None:
                    obs["bus_lanes"] = lanes
            except Exception as exc:  # a receipt must never break observe
                obs["bus_lanes_error"] = f"{type(exc).__name__}: {exc}"[:200]
            obs["factory_constraints"] = factory_constraints(root, obs, services.catalog(root, game))
            from .normal_research import ready_options

            obs["available_research"] = ready_options(services.catalog(root, game), obs)
            from .capability_gates import native_recipe_gates

            obs["native_capability_gates"] = native_recipe_gates(services.catalog(root, game), obs, CAPABILITIES)
            from .supply_planning import supply_options

            obs["resource_supply_options"] = supply_options(
                root,
                game,
                obs,
                services.catalog(root, game),
                obs["known_project_construction_budget"],
                obs["production_rate_measurement"],
            )
            from .progression import lookahead_demand

            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                obs["roadmap_material_demand"] = lookahead_demand(services.catalog(root, game), jobs_list, obs)
            except Exception as exc:  # a demand estimate must never break observe
                obs["roadmap_material_demand"] = {}
                obs["roadmap_material_demand_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .progression import retirement_demand

            try:  # the bill the starter plate cells serve until they retire (capacity_planning demand policy)
                jobs_list = list(Ledger(root).data["jobs"].values())
                obs["retirement_demand"] = retirement_demand(services.catalog(root, game), jobs_list, obs)
            except Exception as exc:
                obs["retirement_demand"] = {}
                obs["retirement_demand_error"] = f"{type(exc).__name__}: {exc}"[:200]
            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                if any(
                    j["capability"] == "ammo_production" and j["status"] == "succeeded" for j in jobs_list
                ) and not any(j["capability"] == "nest_sweep" and j["status"] != "succeeded" for j in jobs_list):
                    from .nest_sweep import NearbyThreats, pollution_node

                    stamp = (obs["world_id"], obs["tick"] // 1800)
                    if getattr(services, "pollution_scan_stamp", None) != stamp:
                        report = NearbyThreats(game, services.catalog(root, game)).survey(obs, stationary=True)
                        if not report.get("ok") or report.get("truncated"):
                            obs["pollution_sweep_error"] = report.get("detail") or report.get("reason") or "truncated"
                        else:
                            services.pollution_scan_node = pollution_node(report)
                            services.pollution_scan_stamp = stamp
                    if getattr(services, "pollution_scan_stamp", None) == stamp:
                        obs["pollution_sweep"] = services.pollution_scan_node
            except (OSError, KeyError, ValueError, TypeError, RuntimeError) as exc:
                obs["pollution_sweep_error"] = str(exc)[:200]
            from .progression import bulk_item_demand

            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                obs["bulk_item_demand"] = bulk_item_demand(services.catalog(root, game), jobs_list, obs)
            except Exception as exc:  # a demand estimate must never break observe
                obs["bulk_item_demand"] = {}
                obs["bulk_item_demand_error"] = f"{type(exc).__name__}: {exc}"[:200]
            try:
                from .production_rows import ProductionRows
                from .row_refit import belt_upgrade, engine_upgrade

                rows = ProductionRows(game, None, services.catalog(root, game))
                obs["engine_upgrade"] = engine_upgrade(rows, obs)
                obs["belt_upgrade"] = belt_upgrade(rows, obs)
            except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
                obs["belt_upgrade_error"] = str(exc)[:200]
            from .rocket_plan import receipt as rocket_receipt

            try:  # the generated roadmap tail to a launch (progression.roadmap_for)
                obs["rocket_plan"] = rocket_receipt(services.catalog(root, game), obs, capabilities=CAPABILITIES)
            except Exception as exc:  # a plan estimate must never break observe
                obs["rocket_plan_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .rocket_stages import receipt as rocket_stages_receipt

            try:  # are the silo / part / payload inputs produced anywhere (progression gate)
                obs["rocket_stages"] = rocket_stages_receipt(root, obs, services.catalog(root, game))
            except Exception as exc:  # a gate estimate must never break observe
                obs["rocket_stages_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .production_sources import plate_sources

            try:  # where a new produce row's plates would come from (progression.produce_nodes)
                plates = sorted(
                    {
                        p
                        for row in obs["bulk_item_demand"].values()
                        if isinstance(row, dict)
                        for p in row.get("raw_per_item") or {}
                    }
                )
                board_path = root / "pcb-board.json"
                board = json.loads(board_path.read_text(encoding="utf-8")) if board_path.exists() else {}
                obs["produce_plate_sources"] = plate_sources(board, plates, world_id=obs.get("world_id"))
            except Exception as exc:  # a source check must never break observe
                obs["produce_plate_sources_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .supply_cell import candidates as supply_cell_candidates

            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                obs["supply_cell_candidates"] = supply_cell_candidates(
                    services.catalog(root, game), jobs_list, obs, root=root
                )
            except Exception as exc:  # a demand estimate must never break observe
                obs["supply_cell_candidates_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .research_capacity import research_capacity_receipt

            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                from .pack_growth import receipt_inputs

                # The real growth unit of each built pack block and the district's unclaimed plates.
                units, spare = receipt_inputs(root, services.catalog(root, game), obs)
                obs["research_capacity"] = research_capacity_receipt(
                    services.catalog(root, game), jobs_list, obs, units=units, plate_spare=spare
                )
            except Exception as exc:  # a sizing estimate must never break observe
                obs["research_capacity_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .science_growth import growth_receipt

            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                growth = growth_receipt(root, services.catalog(root, game), jobs_list, obs)
                if growth is not None:
                    obs["science_growth"] = growth
            except Exception as exc:  # a growth estimate must never break observe
                obs["science_growth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .pack_growth import growth_receipt as pack_growth_receipt

            try:  # every other pack block (green split row): science_growth {pack, machines}
                jobs_list = list(Ledger(root).data["jobs"].values())
                packs = pack_growth_receipt(root, services.catalog(root, game), jobs_list, obs)
                if packs is not None:
                    obs["pack_growth"] = packs
            except Exception as exc:  # a growth estimate must never break observe
                obs["pack_growth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .throughput_growth import growth_receipt as throughput_growth_receipt

            try:
                jobs_list = list(Ledger(root).data["jobs"].values())
                throughput = throughput_growth_receipt(root, services.catalog(root, game), jobs_list, obs)
                if throughput is not None:
                    obs["throughput_growth"] = throughput
            except Exception as exc:  # a growth estimate must never break observe
                obs["throughput_growth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .mine_trunk import trunk_receipt

            try:  # patch trunk demand vs bank supply (mine_trunk.mine_trunk_nodes)
                trunks = trunk_receipt(root, list(Ledger(root).data["jobs"].values()), obs)
                if trunks is not None:
                    obs["mine_trunks"] = trunks
            except Exception as exc:  # a growth estimate must never break observe
                obs["mine_trunks_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .power_growth import power_receipt

            try:  # measured power demand vs capacity plus known loads (power_growth.power_growth_nodes)
                queue_path = Path(root) / "work_queue.json"
                queue = (
                    json.loads(queue_path.read_text(encoding="utf-8")).get("nodes", []) if queue_path.exists() else []
                )
                obs["power_growth"] = power_receipt(
                    obs, services.catalog(root, game), list(Ledger(root).data["jobs"].values()), queue
                )
            except Exception as exc:  # a growth estimate must never break observe
                obs["power_growth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .trunk_return_feed import receipt as return_feed_receipt

            try:  # surplus trips vs a return feed on the patch trunk (trunk_return_feed.trunk_return_feed_nodes)
                feeds = return_feed_receipt(root, obs, services.catalog(root, game))
                if feeds is not None:
                    obs["trunk_return_feeds"] = feeds
            except Exception as exc:  # an estimate must never break observe
                obs["trunk_return_feeds_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .freight_track import receipt as freight_receipt

            try:
                track = freight_receipt(root, obs)
                if track:
                    obs["freight_track"] = track
            except (OSError, ValueError, KeyError, TypeError) as exc:
                obs["freight_track_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .defense_perimeter import growth_receipt as defense_growth_receipt

            try:
                defense = defense_growth_receipt(root, obs)
                if defense is not None:
                    obs["defense_growth"] = defense
            except (OSError, ValueError, KeyError, TypeError) as exc:  # a growth estimate must never break observe
                obs["defense_growth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            from .bottleneck_audit import receipt as bottleneck_receipt

            try:  # sustained starvation / back-pressure -> bottlenecks, proposals, idle watchdog (PLANNERS.md)
                obs["bottlenecks"] = bottleneck_receipt(
                    root, services.catalog(root, game), list(Ledger(root).data["jobs"].values()), obs
                )
            except Exception as exc:  # an audit must never break observe
                obs["bottlenecks_error"] = f"{type(exc).__name__}: {exc}"[:200]
        from .early_start import inputs_receipt

        # Early start: which blocks have their inputs planned (progression.autopilot_nodes).
        obs["early_start_inputs"] = inputs_receipt(root, obs, CAPABILITIES)
        from .power_coal_feed import BELT_RECEIPT, feed_belt_receipt

        try:  # stocked machine-made belts for the coal feed gate (power_coal_feed.feed_step_ready)
            belts = feed_belt_receipt(root, obs)
            if belts is not None:
                obs[BELT_RECEIPT] = belts
        except Exception as exc:  # an estimate must never break observe
            obs[BELT_RECEIPT + "_error"] = f"{type(exc).__name__}: {exc}"[:200]
        from .wood_burner_feed import receipt as wood_receipt

        try:  # wood waiting for the boilers (wood_burner_feed.wood_burner_feed_nodes)
            wood = wood_receipt(root, obs)
            if wood is not None:
                obs["wood_burner_feed"] = wood
        except Exception as exc:  # an estimate must never break observe
            obs["wood_burner_feed_error"] = f"{type(exc).__name__}: {exc}"[:200]
        result = summary(obs, Ledger(root))
    elif args.command == "request":
        parameters = json.loads(args.parameters)
        typed = {
            name: getattr(args, name)
            for name in ("resource", "cells", "technology", "product", "rate_per_minute")
            if getattr(args, name) is not None
        }
        if typed:
            if parameters:
                raise ValueError("use typed parameters or JSON, not both")
            parameters = typed
        result = submit(
            root,
            services.game(root),
            Request(args.key, args.world_id, args.observed_tick, args.capability, parameters),
            priority=args.priority,
        )
    elif args.command in {"pause", "resume", "reconcile", "retry"}:
        rung = json.loads(args.remedy) if getattr(args, "remedy", None) else None
        result = control(root, services.game(root), args.key, args.command, remedy_rung=rung)
    elif args.command == "what-if":
        from .jobs import note_remedy
        from . import remedy as ladder

        options = json.loads(args.options)
        if not isinstance(options, dict) or not 0 < args.seconds <= 90:
            raise ValueError("what-if needs an options object and a budget in (0, 90] seconds")
        job = Ledger(root).data["jobs"].get(args.key)
        if job is None:
            raise ValueError("unknown job key")
        if not ladder.eligible(job):
            result = {"fits": None, "reason": "job_not_on_the_remedy_ladder", "status": job.get("status")}
        else:
            game = services.game(root)
            outcome = ladder.what_if(
                root, game, services.catalog(root, game), dict(job, key=args.key), options, budget_seconds=args.seconds
            )
            rung = ladder.Rung(args.rung, args.kind, options)
            check = ladder.record([], rung, ladder.needs_of(job) or {}, outcome, time.time())[-1]
            # Only the unchanged request refreshes the job's needs: a relaxed re-plan's failure is
            # not the job's constraint (and a new signature would re-open every rung).
            fresh = outcome.get("needs") if args.rung == ladder.REPLAN.name else None
            noted = note_remedy(root, args.key, check=check, next_remedy=json.loads(args.next), needs=fresh)
            result = dict(outcome, check=check, noted=noted.get("noted"))
    elif args.command in {"run", "worker"}:
        game = services.game(root)
        # Catalog publication and job execution share the same writer lock.
        with RunLock(root / "writer.lock"):
            catalog = services.catalog(root, game)
        executors = services.executors(root, game, catalog)
        if args.command == "run" and args.all:
            result = run_jobs(root, game, executors, seconds=args.seconds)
        elif args.command == "run":
            result = run_slice(root, game, executors, args.key, seconds=args.seconds)
        else:
            if not 0 < args.max_seconds <= 3600:
                raise ValueError("worker duration must be greater than zero and at most 3600 seconds")
            deadline = time.monotonic() + args.max_seconds
            while True:
                result = run_slice(
                    root, game, executors, args.key, seconds=min(50, max(0.001, deadline - time.monotonic()))
                )
                print(
                    json.dumps({k: result.get(k) for k in ("key", "status", "reason", "last_tick", "actions")}),
                    flush=True,
                )
                if (
                    result["status"] in {"succeeded", "blocked", "failed", "paused"}
                    or result["reason"] == "operator_stop_requested"
                    or time.monotonic() >= deadline
                ):
                    break
    return result


def main(argv=None):
    print(json.dumps(execute(argv), ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, FileNotFoundError, FileExistsError) as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
