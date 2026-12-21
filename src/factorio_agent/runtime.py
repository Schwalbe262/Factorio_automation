"""Isolated official-mod runtime. No v1 world startup or strategic supervisor."""

from __future__ import annotations

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from factorio_agent.core.config import load_config
from factorio_agent.core.deterministic_game import DeterministicGame, counts_effect
from factorio_agent.core.process_launch import spawn_console_independent
from factorio_agent.core.deterministic_state import RunAlreadyOwnedError, RunLock, _atomic_json
from factorio_agent.core.factorio import (
    build_create_no_mod_save_command,
    build_start_no_mod_server_command,
    no_mod_save_path,
    wait_for_rcon,
)
from .automation_config import AutomationConfig, load_automation_config


FACTORIO_VERSION = "2.1.28"

NETWORK_SEGMENT_SETTINGS = {
    "minimum_segment_size": 16384,
    "minimum_segment_size_peer_count": 20,
    "maximum_segment_size": 16384,
    "maximum_segment_size_peer_count": 10,
}


class WorldBoundGame(DeterministicGame):
    """Check world identity inside the same Lua command as every effect."""

    def __init__(self, cfg, expected_world: str | None = None):
        super().__init__(cfg)
        self.expected_world = expected_world

    def query(self, body: str) -> dict:
        if self.expected_world:
            body = (
                "if not d or d.world_id~="
                + json.dumps(self.expected_world)
                + ' then return failure("bound_world_changed") end; '
                + body
            )
        return super().query(body)

    @counts_effect
    def act(self, action: dict) -> dict:
        if action.get("type") == "turn_mine_input":
            from . import ore_bypass

            return self._record_action(action, ore_bypass.turn(self, action))
        if action.get("type") == "turn_blue_lab_tip":
            from . import lab_lane_recovery

            return self._record_action(action, lab_lane_recovery.turn(self, action))
        if action.get("type") == "recover_mixed_lab_packs":
            from . import lab_lane_recovery

            return self._record_action(action, lab_lane_recovery.execute(self, action))
        if action.get("type") == "retire_sweep_listener":
            from . import sweep_listener

            return self._record_action(action, sweep_listener.execute(self, Path(self.cfg.runtime_dir), action))
        if action.get("type") in (
            "detach_actor",
            "adopt_playerless_actor",
            "credit_hand_craft_trigger",
            "emulate_player_presence",
        ):
            from . import actor_client

            body = {
                "detach_actor": actor_client.execute_detach,
                "adopt_playerless_actor": actor_client.execute_adopt,
                "credit_hand_craft_trigger": actor_client.execute_credit,
                "emulate_player_presence": actor_client.execute_presence,
            }[action["type"]]
            return self._record_action(action, body(self, action))
        if action.get("type") in ("respawn_client_free_actor", "recover_client_free_belongings"):
            from . import actor_death

            body = {
                "respawn_client_free_actor": actor_death.execute_respawn,
                "recover_client_free_belongings": actor_death.execute_belongings,
            }[action["type"]]
            return self._record_action(action, body(self, action))
        if action.get("type") == "seed_paid_burner":
            from .paid_burner_seed import execute_paid_burner_seed

            return self._record_action(action, execute_paid_burner_seed(self, action))
        if action.get("type") == "reconcile_registered_belts":
            from .registered_belt_repair import execute_reconcile_registered_belts

            return self._record_action(action, execute_reconcile_registered_belts(self, action))
        if action.get("type") == "repair_registered_belts":
            from .registered_belt_repair import execute_repair_registered_belts

            return self._record_action(action, execute_repair_registered_belts(self, action))
        if action.get("type") == "repair_registered_infrastructure":
            from .infrastructure_repair import execute_repair_registered_infrastructure

            return self._record_action(action, execute_repair_registered_infrastructure(self, action))
        if action.get("type") in ("build_and_arm_bastion_post", "reconcile_bastion_rounds"):
            from .defense_deployment import execute_bastion_deployment

            return self._record_action(action, execute_bastion_deployment(self, action))
        if action.get("type") == "build_and_arm_bastion_group":
            from .defense_deployment import execute_bastion_group

            return self._record_action(action, execute_bastion_group(self, action))
        if action.get("type") == "start_nest_assault":
            from .nest_assault import execute_start_assault

            return self._record_action(action, execute_start_assault(self, action))
        if action.get("type") == "start_nest_sweep":
            from .nest_sweep import execute_start_sweep

            return self._record_action(action, execute_start_sweep(self, action))
        if action.get("type") == "upgrade_post_ammunition":
            from .post_ammo_transfer import execute_upgrade_post_ammunition

            return self._record_action(action, execute_upgrade_post_ammunition(self, action))
        if action.get("type") == "take_factory_magazines":
            from .factory_ammo_transfer import execute_take_factory_magazines

            return self._record_action(action, execute_take_factory_magazines(self, action))
        if action.get("type") == "mall_stock_limit":
            from .construction_mall import execute_mall_stock_limit

            return self._record_action(action, execute_mall_stock_limit(self, action))
        if action.get("type") == "take_mall_stock":
            from .construction_mall import execute_take_mall_stock

            return self._record_action(action, execute_take_mall_stock(self, action))
        if action.get("type") == "configure_piercing_factory":
            from .piercing_ammo import execute_configure_piercing

            return self._record_action(action, execute_configure_piercing(self, action))
        if action.get("type") == "supply_piercing_input":
            from .piercing_ammo import execute_supply_piercing_input

            return self._record_action(action, execute_supply_piercing_input(self, action))
        if action.get("type") == "build_defense_replacement":
            from .defense_relocation import execute_build_replacement

            return self._record_action(action, execute_build_replacement(self, action))
        if action.get("type") == "retire_defense_post":
            from .defense_relocation import execute_retire_post

            return self._record_action(action, execute_retire_post(self, action))
        if action.get("type") == "reconcile_defense_post_retirement":
            from .defense_relocation import execute_reconcile_retirement

            return self._record_action(action, execute_reconcile_retirement(self, action))
        if action.get("type") == "build_fluid_distribution":
            from .fluid_distribution import execute_build_fluid_distribution

            return self._record_action(action, execute_build_fluid_distribution(self, action))
        if action.get("type") == "configure_advanced_petroleum":
            from .advanced_petroleum import execute_configure_advanced_petroleum

            return self._record_action(action, execute_configure_advanced_petroleum(self, action))
        if action.get("type") == "build_furnace_gap":
            from .furnace_gap import execute_gap_build

            return self._record_action(action, execute_gap_build(self, action))
        if action.get("type") == "take_full_magazines":
            from .ammo_transfer import execute_take_full_magazines

            return self._record_action(action, execute_take_full_magazines(self, action))
        if action.get("type") == "configure_ammo_buffer":
            from .ammo_transfer import execute_configure_ammo_buffer

            return self._record_action(action, execute_configure_ammo_buffer(self, action))
        if action.get("type") == "deposit":
            from .storage_transfer import execute_deposit

            return self._record_action(action, execute_deposit(self, action))
        if action.get("type") == "feed_rocket_silo":
            from .rocket_feed import execute_feed_silo

            return self._record_action(action, execute_feed_silo(self, action))
        if action.get("type") == "insert" and {"expected_entity_unit", "expected_entity_world_id"}.intersection(action):
            p = action.get("position")
            unit = action.get("expected_entity_unit")
            world = action.get("expected_entity_world_id")
            allowed = {
                "type",
                "name",
                "position",
                "item",
                "inventory",
                "count",
                "expected_entity_unit",
                "expected_entity_world_id",
                "reason",
            }
            if (
                set(action) - allowed
                or action.get("name") != "gun-turret"
                or action.get("item") != "firearm-magazine"
                or action.get("inventory") != "turret_ammo"
                or type(action.get("count")) is not int
                or not 1 <= action["count"] <= 100
                or type(unit) is not int
                or unit < 1
                or not isinstance(world, str)
                or not world
                or not isinstance(p, dict)
                or set(p) != {"x", "y"}
                or any(type(p[k]) not in (int, float) or not math.isfinite(p[k]) for k in ("x", "y"))
            ):
                raise ValueError("guarded turret loading requires bounded normal ammo and exact world/unit identity")
            payload = json.dumps(json.dumps(action, separators=(",", ":")))
            body = (
                """
local x=helpers.json_to_table("""
                + payload
                + """)
if not d or d.world_id~=x.expected_entity_world_id then return failure("turret_world_changed") end
if not a or not a.valid or a.force~=f then return failure("agent_dead_or_force_changed") end
local e=target(x.position,"gun-turret")
if not e or e.unit_number~=x.expected_entity_unit or e.force~=f then return failure("owned_turret_changed") end
"""
            )
            if self.backend == "character":
                body += 'if not a.can_reach_entity(e) then return failure("out_of_reach") end; '
            body += """
local inv=a.get_main_inventory();local dest=e.get_inventory(defines.inventory.turret_ammo)
if not dest then return failure("turret_ammo_inventory_missing") end
local size=prototypes.item[x.item].magazine_size;local moved=0
for i=1,#inv do
 if moved>=x.count then break end
 local stack=inv[i]
 if stack.valid_for_read and stack.name==x.item and stack.quality.name=="normal" then
  local available=stack.count-(stack.ammo<size and 1 or 0)
  local n=math.min(x.count-moved,available)
  if n>0 then
   local inserted=dest.insert{name=x.item,quality="normal",count=n}
   if inserted>0 then stack.count=stack.count-inserted;moved=moved+inserted end
  end
 end
end
return success{status=moved>0 and "succeeded" or "waiting",moved=moved,unit_number=e.unit_number}
"""
            return self._record_action(action, self.query(body))
        if action.get("type") == "take_many":
            from .construction_supply import execute_take_many

            return self._record_action(action, execute_take_many(self, action))
        if action.get("type") == "mine_many":
            from .mining_batch import execute_mine_many

            return self._record_action(action, execute_mine_many(self, action))
        if action.get("type") != "configure_splitter":
            return super().act(action)
        allowed = {
            "type",
            "name",
            "position",
            "input_priority",
            "output_priority",
            "expected_splitter_unit",
            "expected_splitter_world_id",
            "reason",
            "filter",
        }
        flt = action.get("filter")
        p = action.get("position")
        unit = action.get("expected_splitter_unit")
        world = action.get("expected_splitter_world_id")
        if (
            set(action) - allowed
            or action.get("name") != "splitter"
            or type(unit) is not int
            or unit < 1
            or not isinstance(world, str)
            or not world
            or not isinstance(p, dict)
            or set(p) != {"x", "y"}
            or any(type(p[a]) not in (int, float) or not math.isfinite(p[a]) for a in ("x", "y"))
            or any(action.get(k) not in ("none", "left", "right") for k in ("input_priority", "output_priority"))
            # A filter (one item name) needs an output side to send it to.
            or (flt is not None and (not isinstance(flt, str) or not flt or action["output_priority"] == "none"))
        ):
            raise ValueError(
                "splitter configuration requires finite position, priorities and exact world/unit identity"
            )
        payload = json.dumps(json.dumps(action, separators=(",", ":")))
        body = (
            """
local x=helpers.json_to_table("""
            + payload
            + """)
if not d or d.world_id~=x.expected_splitter_world_id then return failure("splitter_world_changed") end
if not a or not a.valid or a.force~=f then return failure("agent_dead_or_force_changed") end
local e=target(x.position,"splitter")
if not e or e.unit_number~=x.expected_splitter_unit or e.force~=f then return failure("owned_splitter_changed") end
"""
        )
        if self.backend == "character":
            body += 'if not a.can_reach_entity(e) then return failure("out_of_reach") end; '
        body += """
e.splitter_input_priority=x.input_priority;e.splitter_output_priority=x.output_priority
local filter=nil
if x.filter then
 if not prototypes.item[x.filter] then return failure("unknown_filter_item") end
 e.splitter_filter={name=x.filter}
 local now=e.splitter_filter
 filter=now and (type(now.name)=="string" and now.name or now.name.name) or nil
 if filter~=x.filter then return failure("splitter_filter_not_set") end
end
return success{status="succeeded",unit_number=e.unit_number,input_priority=e.splitter_input_priority,output_priority=e.splitter_output_priority,filter=filter}
"""
        return self._record_action(action, self.query(body))


def configuration(root: Path):
    root = root.resolve()
    saved = json.loads((root / "run.json").read_text(encoding="utf-8"))
    if saved.get("schema_version") != 2 or saved.get("root") != str(root):
        raise ValueError("invalid or relocated v2 runtime")
    return replace(
        load_config(),
        runtime_dir=root,
        log_dir=root / "logs",
        rcon_host="127.0.0.1",
        server_port=saved["server_port"],
        rcon_port=saved["rcon_port"],
        rcon_password=saved["rcon_password"],
        slurm_enabled=False,
    )


def create(
    root: Path, *, seed: int, server_port: int, rcon_port: int, automation_config: AutomationConfig | None = None
) -> dict:
    root = root.resolve()
    if any(type(p) is not int or not 1024 <= p <= 65535 for p in (server_port, rcon_port)):
        raise ValueError("ports must be integers between 1024 and 65535")
    if server_port == rcon_port or type(seed) is not int or not 0 <= seed <= 2**32 - 1:
        raise ValueError("distinct ports and an unsigned 32-bit seed are required")
    options = automation_config if automation_config is not None else load_automation_config()
    if not isinstance(options, AutomationConfig):
        raise ValueError("validated automation config required")
    options.validate()
    root.mkdir(parents=True, exist_ok=True)
    with RunLock(root / "writer.lock"):
        if (root / "run.json").exists() or (root / "vanilla").exists():
            raise FileExistsError("runtime already exists; use start to resume")
        _atomic_json(
            root / "run.json",
            {
                "schema_version": 2,
                "root": str(root),
                "seed": seed,
                "server_port": server_port,
                "rcon_port": rcon_port,
                "rcon_password": secrets.token_urlsafe(24),
            },
        )
        cfg = configuration(root)
        cfg.log_dir.mkdir(parents=True, exist_ok=True)
        target = no_mod_save_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        command = build_create_no_mod_save_command(cfg, target)
        settings = Path(command[command.index("--map-gen-settings") + 1])
        # This snapshot applies only to this new generation, never to start().
        _atomic_json(settings, options.map_gen_settings(seed))
        _atomic_json(root / "world-generation-config.json", options.generation_snapshot(seed))
        with (cfg.log_dir / "create-world.log").open("wb") as output:
            subprocess.run(
                command,
                stdout=output,
                stderr=subprocess.STDOUT,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    return {"status": "created", "runtime": str(root), "seed": seed}


def start(root: Path) -> dict:
    cfg = configuration(root)
    with RunLock(root / "writer.lock"):
        if not no_mod_save_path(cfg).exists():
            raise FileNotFoundError("save creation did not complete; inspect create-world.log")
        # An unanswered connect is not proof that a process is dead. An exclusive
        # bind proves local availability without interpreting network timeouts.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((cfg.rcon_host, cfg.rcon_port))
        # Check UDP availability before starting a second world on the same port.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", cfg.server_port))
        command = build_start_no_mod_server_command(cfg)
        settings_path = Path(command[command.index("--server-settings") + 1])
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings.update(
            visibility={"public": False, "lan": False}, auto_pause=False, name="Factorio Luna v2", max_players=2
        )
        # With a client connected the server forwards each console command in
        # network segments, one per tick. The default 100-byte segment made a
        # 1 KB query take about 100 ms and a full observation over 500 ms.
        settings.update(NETWORK_SEGMENT_SETTINGS)
        _atomic_json(settings_path, settings)
        from factorio_agent.run_capacity import server_capacity

        with server_capacity(root.resolve().parent.parent):
            process = spawn_console_independent(command, log_path=cfg.log_dir / "server-process.log")
            from factorio_agent.core.deterministic_character import _identity

            _atomic_json(
                root / "server.json",
                {"pid": process.pid, "creation_time": _identity(process.pid), "started_at": time.time()},
            )
        # On timeout leave the handle/world in place for inspection, never restart.
        wait_for_rcon(cfg, timeout_seconds=60)
        old_settings = root / "world-settings.json"
        expected = json.loads(old_settings.read_text(encoding="utf-8"))["world_id"] if old_settings.exists() else None
        game = WorldBoundGame(cfg, expected)
        initialized = game.initialize()
        if expected and initialized.get("reason") == "agent_dead":
            # Resuming after a full shutdown: the world matched (the query is
            # bound to it) but the actor is the GUI player's character, which
            # only becomes valid again when the client reconnects.
            initialized = {"ok": True, "world_id": expected}
        if not initialized.get("ok"):
            raise RuntimeError(initialized.get("reason", "initialization_failed"))
        game.expected_world = initialized["world_id"]
        actual = game.query("""local m=game.map_settings;return {version=helpers.game_version,mods=script.active_mods,
            map_gen=s.map_gen_settings,enemy_expansion={enabled=m.enemy_expansion.enabled},
            pollution={enabled=m.pollution.enabled},evolution={time_factor=m.enemy_evolution.time_factor,
            destroy_factor=m.enemy_evolution.destroy_factor,pollution_factor=m.enemy_evolution.pollution_factor},
            speed=game.speed,world_id=d.world_id}""")
        _atomic_json(root / "world-settings.json", actual)
        if actual.get("version") != FACTORIO_VERSION or actual.get("mods", {}).get("space-age") != FACTORIO_VERSION:
            raise RuntimeError(f"acceptance requires installed Factorio/Space Age {FACTORIO_VERSION}")
        game.save()
        return {
            "status": "running",
            "pid": process.pid,
            "world_id": initialized["world_id"],
            "version": actual["version"],
            "server_port": cfg.server_port,
        }


def game_for(root: Path) -> DeterministicGame:
    saved = json.loads((root / "world-settings.json").read_text(encoding="utf-8"))
    return WorldBoundGame(configuration(root), saved["world_id"])


def rebind_live_player(root: Path, world: str, inspected: dict) -> bool:
    """Restore a stale Lua reference only for the same connected player and living unit."""
    owner = inspected.get("owner") or {}
    unit = inspected.get("old_unit")
    index = owner.get("index")
    if (
        inspected.get("world_id") != world
        or inspected.get("classification") != "old_character_still_live"
        or inspected.get("old_pointer", {}).get("valid") is not False
        or owner.get("connected") is not True
        or type(index) is not int
        or index <= 0
        or index != inspected.get("pinned_owner_index")
        or type(unit) is not int
        or unit <= 0
        or any((inspected.get(k) or {}).get("unit_number") != unit for k in ("successor", "live_old_character"))
    ):
        return False
    game = game_for(root)
    if game.expected_world != world:
        return False
    with RunLock(root / "writer.lock"):
        receipt = game.query(f"""
local p=game.get_player({index})
if d.detached_actor or d.crafting_player_index~={index} or d.crafting_actor_unit_number~={unit}
 or not p or not p.connected or p.name~=d.crafting_player_name or (d.actor and d.actor.valid)
 or not p.character or not p.character.valid or p.character.unit_number~={unit}
 or p.character.force~=f or p.character.surface~=s then return {{ok=false}} end
d.actor=p.character
return {{ok=true,unit=d.actor.unit_number}}
""")
    return receipt.get("ok") is True and receipt.get("unit") == unit


_view_delay = {}


def _defer_hidden_reconnect(root):
    """Give a dropped interactive client first use of the shared graphics startup lock."""
    from .core.deterministic_character import _identity, _view_requested, client_log_tail, dropped_log, hung_client

    try:
        pointer = json.loads((root.parent.parent / "active-runtime.json").read_text(encoding="utf-8"))
        active = Path(pointer["runtime"]).resolve()
        if active == root.resolve() or active.parent != root.parent.resolve():
            return False
        folder = active / "agent-client"
        state = json.loads((folder / "client-process.json").read_text(encoding="utf-8"))
        if not _view_requested(folder, state) or _identity(state["pid"]) != state["creation_time"]:
            return False
        # A sibling can receive its drop notification a few seconds before
        # the visible client. Wait one window check before starting graphics.
        now = time.monotonic()
        key = (str(active), state["pid"], state["creation_time"])
        delay = now - _view_delay.setdefault(key, now)
        if delay < 4:
            return True
        # Never starve the fleet if the active controller cannot recover.
        if delay >= 20:
            return False
        return dropped_log(client_log_tail(folder, state)) or bool(hung_client(active))
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False


def reconnect_dropped_player(root: Path, world: str, inspected: dict) -> bool:
    """Stagger graphics startup across worlds. A busy sibling leaves this client intact."""
    try:
        with RunLock(root.parent / "client-reconnect.lock"):
            if _defer_hidden_reconnect(root):
                return False
            return _reconnect_owned_player(root, world, inspected)
    except RunAlreadyOwnedError:
        return False


def _reconnect_owned_player(root: Path, world: str, inspected: dict) -> bool:
    """Reconnect a confirmed drop, including one retry after a fatal sound startup dialog."""
    from factorio_agent import actor_client
    from factorio_agent.core.deterministic_character import (
        _identity,
        _view_requested,
        client_log_tail,
        dropped_log,
        set_client_visibility,
        stop_crafting_client,
    )

    owner = inspected.get("owner") or {}
    if (
        inspected.get("world_id") != world
        or owner.get("connected") is not False
        or not owner.get("index")
        or owner["index"] != inspected.get("pinned_owner_index")
        or actor_client.mode(root) == actor_client.NONE
        or actor_client.detached(root)
    ):
        return False
    client = root / "agent-client"
    try:
        record = json.loads((client / "client-process.json").read_text(encoding="utf-8"))
        tail = client_log_tail(client, record)
        if not tail:
            return False
        # Retry this exact startup failure only while the original generated
        # config lacks the sound section. prepare_client upgrades it once.
        if b"Audio is disabled" in tail and tail.rstrip().endswith(
            b"Error Util.cpp:81: Value must be a dictionary in property tree at ROOT.sound"
        ):
            from .core.deterministic_character import client_defaults

            config = client / "client-config.ini"
            if config.read_text(encoding="utf-8") != client_defaults(configuration(root), client.resolve()):
                return False
            startup_failure = True
        else:
            startup_failure = False
    except (OSError, KeyError, ValueError, TypeError):
        return False
    if (
        (not startup_failure and not dropped_log(tail))
        or not record.get("pid")
        or not record.get("creation_time")
        or _identity(record["pid"]) != record["creation_time"]
    ):
        return False
    game = game_for(root)
    if game.expected_world != world:
        return False
    with RunLock(root / "writer.lock"):
        check = game.query(
            "local p=game.get_player(d.crafting_player_index);"
            "return {ok=true,offline=p and not p.connected,owner=p and p.index}"
        )
        if not check.get("offline") or check.get("owner") != owner["index"]:
            return False
        if json.loads((client / "client-process.json").read_text(encoding="utf-8")) != record:
            return False
        watching = _view_requested(client, record)
        stopped = stop_crafting_client(game.cfg)
        if stopped.get("status") != "stopped" or stopped.get("pid") != record["pid"]:
            return False
    # TerminateProcess can return before the old handle stops reporting live.
    # Polling it as a connecting client would immediately hit its old timeout.
    for _ in range(50):
        if _identity(record["pid"]) != record["creation_time"]:
            break
        time.sleep(0.1)
    connected = connect_player(root)
    if connected.get("status") != "ready":
        return False
    if watching and connected.get("pid") and not connected.get("detached"):
        # A replacement PID starts hidden. Preserve an explicit viewing request
        # without activating this window over the user's current application.
        set_client_visibility(game.cfg, visible=True, activate=False)
    return True


def connect_player(root: Path) -> dict:
    from factorio_agent.core.deterministic_character import ensure_crafting_player
    from factorio_agent import actor_client

    if actor_client.mode(root) == actor_client.NONE:
        # Client-free test run: never start a client; adopt the player-less actor.
        game = game_for(root)
        with RunLock(root / "writer.lock"):
            receipt = actor_client.adopt(root, game)
        if receipt.get("status") != "succeeded":
            return dict(status="blocked", reason=receipt.get("reason"), receipt=receipt)
        return dict(
            status="ready",
            detached=True,
            client_mode=actor_client.NONE,
            test_mode=actor_client.TEST_MODE,
            reason="client_free_actor_adopted",
            character_unit_number=(receipt.get("record") or {}).get("unit_number"),
            pid=None,
        )
    record = actor_client.detached(root)
    if record:
        # Server-only after the recorded transition: never start a client again.
        return dict(
            status="ready",
            detached=True,
            reason="actor_detached_server_only",
            character_unit_number=record.get("unit_number"),
            player_index=record.get("player_index"),
            pid=None,
        )
    game = game_for(root)
    with RunLock(root / "writer.lock"):
        from .sweep_listener import before_connect

        before_connect(root, game)
        deadline = time.monotonic() + 125
        while True:
            result = ensure_crafting_player(game)
            if result.get("status") != "running" or time.monotonic() >= deadline:
                return result
            time.sleep(0.5)


def catalog_for(root: Path, game: DeterministicGame):
    from factorio_agent.core.world_catalog import WorldCatalog

    path = root / "catalog.json"
    # Recipe geometry is stable in a pinned run; per-job recipe availability is
    # always checked against a fresh observation by the executor.
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("version") == FACTORIO_VERSION:
            return WorldCatalog.from_dict(cached)
    value = WorldCatalog.from_game(game.query)
    if value.version != FACTORIO_VERSION:
        raise RuntimeError(f"unexpected catalog version {value.version}, expected {FACTORIO_VERSION}")
    _atomic_json(path, value.to_dict())
    return value


def electricity_snapshot(game) -> dict:
    return game.query("""
local networks={};local rows={}
for _,pole in pairs(s.find_entities_filtered{force=f,type="electric-pole"}) do
 local id=pole.electric_network_id
 if id and not networks[id] then
  networks[id]=true;local stats=pole.electric_network_statistics
  rows[#rows+1]={network_id=id,generation_kw=stats.get_flow_count{name="steam-engine",category="output",
   precision_index=defines.flow_precision_index.five_seconds}*60/1000,
   total_steam_energy_generated=stats.get_output_count("steam-engine")}
 end
end
return {ok=true,tick=game.tick,networks=rows,scope="steam engine networks, measured engine statistics"}
""")
