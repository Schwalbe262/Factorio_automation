"""Resource-conserving RCON adapter for the deterministic player.

This adapter deliberately has no dependency on strategy/model/foundry code.
Only initial freeplay inventory is supplied. Machines and the engine crafting
queue perform production; research and launch counters are observation-only.
"""

from __future__ import annotations

from dataclasses import replace
import functools
import json
import math
from pathlib import Path
import socket
import subprocess
import time
from typing import Any
import uuid

from .config import AppConfig, load_config
from .placement import RAIL_COST, rail_bounds
from ..actor_client import TRIGGER_CRAFT_BEFORE_LUA, TRIGGER_CRAFT_RECORD_LUA
from .factorio import (
    build_create_no_mod_save_command,
    build_start_no_mod_server_command,
    no_mod_save_path,
    wait_for_rcon,
)
from .rcon import FactorioRconClient, RconError, parse_json_response
from .deterministic_underground import OBSERVE_UNDERGROUND_LUA, underground_fields
from .deterministic_belt_switch_guard import (
    BELT_ROUTE_REPLACEMENT_LUA,
    validate_belt_route_replacement,
    validate_belt_switch_backend,
)
from .deterministic_coal_replacement_guard import (
    COAL_TRANSIT_REPLACEMENT_LUA,
    validate_coal_transit_replacement,
    validate_coal_replacement_backend,
)


BUILD_BATCH_LIMIT = 32
# Each child of a build_many is the ordinary paid ``build`` body (item removed before
# create_entity), so any entity without a placement role or recipe may share one round
# trip: furnaces and splitters were single builds (one pass each) in every block. Chests stay
# single: some audits find a chest's paid birth as a single ``build`` intent in job-events.
BUILD_BATCH_NAMES = frozenset(
    {
        "transport-belt",
        "small-electric-pole",
        "medium-electric-pole",
        "pipe",
        "inserter",
        "burner-inserter",
        "long-handed-inserter",
        "fast-inserter",
        "splitter",
        "stone-furnace",
        "steel-furnace",
    }
)


def counts_effect(method):
    """Bump ``game.act_epoch`` before and after every ``act``, also one that raises.

    Readers that reuse a world survey (``DeterministicBootstrap._existing_cells``)
    accept it only while the epoch is unchanged, so any action the actor issued
    (a nested one too) invalidates it. The bump after the call also discards a
    survey taken while the action ran.
    """

    @functools.wraps(method)
    def act(self, action):
        self.act_epoch = getattr(self, "act_epoch", 0) + 1
        try:
            return method(self, action)
        finally:
            self.act_epoch = getattr(self, "act_epoch", 0) + 1

    return act


# Ground pickup inserts by name and count. Never turn a partly used
# magazine back into a full one, even if it changed since the survey.
GROUND_STACK_LUA = r"""
local function recoverable_ground_stack(stack)
 if not stack or not stack.valid_for_read then return false end
 local proto=stack.prototype
 if proto.type=="item" then return true end
 return proto.type=="ammo" and (stack.name=="firearm-magazine" or stack.name=="piercing-rounds-magazine"
  or stack.name=="uranium-rounds-magazine") and stack.health==1 and stack.quality.name=="normal"
  and proto.magazine_size and proto.magazine_size>0 and stack.ammo==proto.magazine_size
end
"""


RECOVER_EQUIPPED_AMMO_LUA = r"""
if not d or d.world_id~=x.expected_actor_world_id or a.unit_number~=x.expected_actor_unit_number
 or a.force~=f then return failure("equipped_ammo_actor_identity_changed") end
local proto=prototypes.item[x.item]
if x.item~="firearm-magazine" or not proto or proto.type~="ammo" or not proto.magazine_size or proto.magazine_size<=0
 or type(x.count)~="number" or x.count~=math.floor(x.count) or x.count<1 or x.count>math.min(100,proto.stack_size)
 then return failure("invalid_equipped_ammo_request") end
local ammo=a.get_inventory(defines.inventory.character_ammo)
if not ammo or not ammo.valid or type(x.slot)~="number" or x.slot~=math.floor(x.slot) or x.slot<1 or x.slot>#ammo
 then return failure("equipped_ammo_slot_missing") end
local source=ammo[x.slot]
if not source.valid_for_read or source.name~=x.item or source.quality.name~="normal" or source.ammo~=proto.magazine_size
 then return failure("equipped_ammo_stack_changed") end
if not inv or not inv.valid then return failure("character_main_inventory_missing") end
local amount=math.min(x.count,source.count,inv.get_insertable_count{name=x.item,quality="normal"})
if amount<1 then return success{status="waiting",reason="character_main_inventory_full",moved=0} end
local inserted=inv.insert{name=x.item,quality="normal",count=amount}
--[[ Only complete normal magazines are split. Preserve every other slot and
 subtract exactly the quantity the main inventory accepted in this command. ]]
source.count=source.count-inserted
return success{status=inserted>0 and "succeeded" or "waiting",moved=inserted,
 source_inventory="character_ammo",destination_inventory="character_main"}
"""


def validate_equipped_ammo_recovery(action: dict[str, Any]) -> None:
    if action.get("type") != "recover_equipped_ammo":
        return
    if (
        action.get("item") != "firearm-magazine"
        or not isinstance(action.get("expected_actor_world_id"), str)
        or not action["expected_actor_world_id"]
        or any(
            type(action.get(key)) is not int or action[key] < 1
            for key in ("slot", "count", "expected_actor_unit_number")
        )
        or action["count"] > 100
        or "position" in action
    ):
        raise ValueError("equipped ammo recovery requires a bounded slot, item, world and actor identity")


def validate_mine_guard(action: dict[str, Any]) -> None:
    validate_belt_route_replacement(action)
    validate_coal_transit_replacement(action)
    identity = {"expected_entity_unit", "expected_entity_world_id"}
    if identity.intersection(action):
        unit = action.get("expected_entity_unit")
        if (
            not identity.issubset(action)
            or action.get("type") != "mine"
            or type(action.get("count", 1)) is not int
            or action.get("count", 1) != 1
            or not isinstance(unit, int)
            or isinstance(unit, bool)
            or unit < 1
            or not isinstance(action.get("expected_entity_world_id"), str)
            or not action["expected_entity_world_id"]
        ):
            raise ValueError("invalid owned entity mining guard")
    if "row_replacement" in action and (
        not identity.issubset(action)
        or (action.get("name"), action["row_replacement"])
        not in (("inserter", "fast-inserter"), ("assembling-machine-1", "assembling-machine-2"))
    ):
        raise ValueError("invalid production row replacement")
    if "lab_replacement" in action:
        replacement = action["lab_replacement"]
        position = replacement.get("position") if isinstance(replacement, dict) else None
        unit = replacement.get("unit_number") if isinstance(replacement, dict) else None
        if (
            not identity.issubset(action)
            or action.get("name") != "lab"
            or not isinstance(unit, int)
            or isinstance(unit, bool)
            or unit < 1
            or unit == action.get("expected_entity_unit")
            or not isinstance(position, dict)
            or not all(
                isinstance(position.get(axis), (int, float))
                and not isinstance(position[axis], bool)
                and math.isfinite(position[axis])
                for axis in ("x", "y")
            )
        ):
            raise ValueError("invalid laboratory retirement guard")
    keys = {"expected_world_id", "expected_unit_number", "exhausted_source_receiver", "required_replacement_item"}
    if not keys.intersection(action):
        return
    receiver = action.get("exhausted_source_receiver")
    position = receiver.get("position") if isinstance(receiver, dict) else None
    unit = action.get("expected_unit_number")
    valid = (
        keys.issubset(action)
        and action.get("type") == "mine"
        and action.get("name") == "burner-mining-drill"
        and type(action.get("count", 1)) is int
        and action.get("count", 1) == 1
        and isinstance(action.get("expected_world_id"), str)
        and bool(action["expected_world_id"])
        and isinstance(unit, int)
        and not isinstance(unit, bool)
        and unit > 0
        and action.get("required_replacement_item") == "electric-mining-drill"
        and isinstance(receiver, dict)
        and isinstance(receiver.get("name"), str)
        and bool(receiver["name"])
        and isinstance(position, dict)
        and all(
            isinstance(position.get(k), (int, float))
            and not isinstance(position[k], bool)
            and math.isfinite(position[k])
            for k in ("x", "y")
        )
    )
    if not valid:
        raise ValueError("invalid exhausted source mining guard")


GUARDED_MINE_LUA = (
    r"""
if x.expected_entity_unit then
 if not d or d.world_id~=x.expected_entity_world_id then return failure("owned_mine_world_changed") end
 if not e or not e.valid or e.unit_number~=x.expected_entity_unit or e.force~=f then return failure("owned_mine_target_changed") end
 if x.row_replacement then
  if inv.get_item_count{name=x.row_replacement,quality="normal"}<1 then return failure("row_replacement_missing") end
  if e.type=="inserter" and e.held_stack.valid_for_read then return success{status="waiting",reason="row_arm_busy"} end
 end
end
if x.lab_replacement then
 if e.name~="lab" or not e.minable then return failure("lab_retirement_target_changed") end
 local input=e.get_inventory(defines.inventory.lab_input);local modules=e.get_module_inventory()
 if f.current_research or not input or not input.is_empty() or (modules and not modules.is_empty())
  then return failure("lab_retirement_not_idle_empty") end
 local replacement=target(x.lab_replacement.position,"lab")
 if not replacement or replacement.unit_number~=x.lab_replacement.unit_number or replacement==e
  or replacement.force~=f or replacement.energy<=0 then return failure("lab_retirement_replacement_changed") end
 if inv.get_insertable_count("lab")<1 then return failure("lab_retirement_inventory_full") end
end
if x.expected_world_id then
 if not d or d.world_id~=x.expected_world_id then return failure("source_upgrade_world_changed") end
 if not e or not e.valid or e.unit_number~=x.expected_unit_number or e.name~="burner-mining-drill" or e.force~=f
  then return failure("source_upgrade_target_changed") end
 local receiver=target(x.exhausted_source_receiver.position,x.exhausted_source_receiver.name)
 if not receiver or receiver.force~=f or (receiver.type~="container" and receiver.type~="furnace")
  then return failure("source_upgrade_receiver_changed") end
 local p=e.drop_position;local b=receiver.bounding_box
 if p.x<b.left_top.x or p.x>b.right_bottom.x or p.y<b.left_top.y or p.y>b.right_bottom.y
  then return failure("source_upgrade_receiver_changed") end
 local radius=e.prototype.mining_drill_radius
 for _,ore in pairs(s.find_entities_filtered{area={{e.position.x-radius,e.position.y-radius},
   {e.position.x+radius,e.position.y+radius}},type="resource"}) do
  if ore.amount>0 then return failure("source_upgrade_drill_not_exhausted") end
 end
 if inv.get_item_count(x.required_replacement_item)<1 then return failure("source_upgrade_replacement_missing") end
end
"""
    + BELT_ROUTE_REPLACEMENT_LUA
    + COAL_TRANSIT_REPLACEMENT_LUA
)


def run_config(
    seed: int = 20260908, *, runtime: Path | None = None, server_port: int = 34200, rcon_port: int = 27015
) -> AppConfig:
    cfg = load_config()
    root = Path(runtime) if runtime else cfg.runtime_dir / "deterministic" / str(seed)
    return replace(
        cfg,
        runtime_dir=root.resolve(),
        log_dir=(root / "logs").resolve(),
        slurm_enabled=False,
        server_port=server_port,
        rcon_port=rcon_port,
    )


def start_world(cfg: AppConfig, *, seed: int, new_world: bool = False, backend: str = "assisted") -> subprocess.Popen:
    """Create only a new isolated save, or resume its explicitly saved state."""
    save = no_mod_save_path(cfg)
    if backend not in {"assisted", "character"}:
        raise ValueError("unknown deterministic backend")
    newly_created = not save.exists()
    if new_world and save.exists():
        raise FileExistsError(f"World already exists; use --resume: {save}")
    try:
        connection = socket.create_connection((cfg.rcon_host, cfg.rcon_port), timeout=0.3)
    except OSError:
        pass
    else:
        connection.close()
        raise RuntimeError("RCON port is already in use; select --connect-only for the existing run")
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    if not save.exists():
        if not new_world:
            raise FileNotFoundError(f"No saved world; use --new-world: {save}")
        save.parent.mkdir(parents=True, exist_ok=True)
        command = build_create_no_mod_save_command(cfg, save)
        settings_path = Path(command[command.index("--map-gen-settings") + 1])
        # All controls use the game's default preset, with the agreed cliff exception.
        settings_path.write_text(
            json.dumps(
                {"seed": seed, "cliff_settings": {"name": "cliff", "richness": 0, "cliff_elevation_interval": 0}}
            ),
            encoding="utf-8",
        )
        with (cfg.log_dir / "create-world.log").open("wb") as log:
            subprocess.run(
                command,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    if backend == "character":
        from .deterministic_navigation import prepare_character_save

        prepare_character_save(cfg, newly_created=newly_created)
    command = build_start_no_mod_server_command(cfg, save_path=save)
    with (cfg.log_dir / "server-process.log").open("ab") as log:
        proc = subprocess.Popen(
            command, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    (cfg.runtime_dir / "server.pid").write_text(str(proc.pid), encoding="ascii")
    try:
        wait_for_rcon(cfg, timeout_seconds=60)
    except Exception:
        proc.terminate()
        raise
    return proc


_HELPERS = r"""
local d=storage.deterministic_player
local a=d and d.actor
if d and d.crafting_player_index and d.detached_actor==nil and (not a or not a.valid) then
 local owner=game.get_player(d.crafting_player_index)
 if owner and owner.name=="FactoryAutomaton" and owner.connected and owner.character and owner.character.valid
    and d.crafting_actor_unit_number and owner.character.unit_number==d.crafting_actor_unit_number then
  a=owner.character;d.actor=a
 end
end
local s=game.surfaces.nauvis
local f=game.forces.player
local function contents(inv)
  local out={}
  if inv and inv.valid then
    for _,row in pairs(inv.get_contents()) do out[row.name]=(out[row.name] or 0)+row.count end
  end
  return out
end
local function pos(p) return {x=p.x,y=p.y} end
local function target(p,name)
  local rows=s.find_entities_filtered{position=p,radius=0.2,name=name}
  for _,e in pairs(rows) do if e.valid then return e end end
end
local function success(t) t=t or {};t.ok=true;return t end
local function failure(reason) return {ok=false,reason=reason} end
"""


def _whole_json(text: str) -> bool:
    """A query prints exactly one JSON object, so a parseable reply needs no further packets."""
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


# Native crafting-queue entries (prerequisites included) allowed before a new
# hand craft waits. One entry at a time made every job that needed a craft
# stand still while another item was being made (user: "while crafting it
# only crafts").
CRAFT_QUEUE_ENTRIES = 8
# A move whose target has enemies (units, nests, worms) this close fails ``trip_target_threatened``
# (a known outcome): the planner defers the trip or picks another target. A player-less character
# never fires its gun, so a biter group at the destination kills it there.
TRIP_THREAT_RADIUS = 32
TRIP_THREAT_LUA = """
if s.count_entities_filtered{position=x.position,radius=TRIP_THREAT_RADIUS,force="enemy",type={"unit","unit-spawner","turret"},limit=1}>0
 then return failure("trip_target_threatened") end
"""


def _without_line_comments(line: str) -> str:
    """The Lua line without a trailing ``--`` comment (block comments ``--[[ ]]`` and ``--`` inside quotes stay).

    A script is sent as one line, so a line comment would swallow everything
    after it ("'end' expected near <eof>"): it broke every insert on 2026-11-13.
    """
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif line.startswith("--", index) and not line.startswith("--[[", index):
            return line[:index]
        index += 1
    return line


def _expand_transport_rows(rows):
    """Restore the public entity schema in place, preserving the native entity order."""
    for i, row in enumerate(rows):
        if isinstance(row, str):
            kind, uid, px, py, facing, hp_text, code, text, item, count = row.split("|", 9)
            name = {"b": "transport-belt", "p": "pipe"}[kind]
            unit, x, y, direction = int(uid), float(px), float(py), int(facing)
            hp = maximum = int(hp_text)
            energy, connected = 0, False
            status, label = int(code) if code else False, text or False
            payload = {item: int(count)} if item else {}
        elif isinstance(row, list):
            name, unit, x, y, direction, hp, maximum, energy, status, label, connected, payload = row
        else:
            continue
        e = dict(
            name=name,
            type=name,
            unit_number=unit,
            position=dict(x=x, y=y),
            direction=direction,
            health=hp,
            max_health=maximum,
            energy=energy,
            inventory={},
            fluids={},
            electric_network_connected=connected,
        )
        if status is not False:
            e["status"] = status
        if label is not False:
            e["status_name"] = label
        if name in ("small-electric-pole", "medium-electric-pole", "big-electric-pole", "substation", "inserter"):
            e["type"] = "inserter" if name == "inserter" else "electric-pole"
            if payload is not False:
                e["electric_network_id"] = payload
        else:
            e["belt_inventory" if name == "transport-belt" else "fluids"] = payload
        rows[i] = e


class DeterministicGame:
    def __init__(self, cfg: AppConfig, *, backend: str = "assisted"):
        if backend not in {"assisted", "character"}:
            raise ValueError("backend must be assisted or character")
        self.cfg = cfg
        self.backend = backend
        self._confirmed = False
        self.observation_metrics: dict[str, dict[str, float]] = {}
        self.act_epoch = 0  # counts_effect

    def _measure_observation(self, kind, started, value, queries=1):
        metric = self.observation_metrics.setdefault(kind, {"observations": 0, "queries": 0, "seconds": 0, "bytes": 0})
        metric["observations"] += 1
        metric["queries"] += queries
        metric["seconds"] += time.perf_counter() - started
        metric["bytes"] += len(json.dumps(value, separators=(",", ":")).encode("utf-8"))

    def observe_waiting(self):
        """Compact wake-up evidence only; never an input to action planning."""
        started = time.perf_counter()
        value = self.query("""
if not a or not a.valid then return failure("agent_dead") end
local count=0;local damaged=0;local fuel_alarm=false
for _,e in pairs(s.find_entities_filtered{force=f}) do
 if e.valid and e.type~="character" then
  count=count+1
  if e.health and e.max_health and e.health<e.max_health then damaged=damaged+1 end
  local good,burner=pcall(function() return e.burner end)
  if good and burner and burner.remaining_burning_fuel<1000000 then
   local fuel=e.get_fuel_inventory()
   if not fuel or fuel.is_empty() then fuel_alarm=true end
  end
 end
end
local queue=a.crafting_queue or {};local research=f.current_research
return success{world_id=d.world_id,surface=s.name,tick=game.tick,actor_unit_number=a.unit_number,
 crafting_queue_length=#queue,research=research and research.name or nil,entity_count=count,
 damaged=damaged,actor_damaged=a.health<a.max_health,fuel_alarm=fuel_alarm,
 enemies=s.count_entities_filtered{position={0,0},radius=128,force="enemy",type={"unit","unit-spawner"}}}
""")
        self._measure_observation("waiting", started, value)
        return value

    def query(self, body: str) -> dict[str, Any]:
        if not self._confirmed:
            # Confirm with an inert command. Never retry a timed-out mutation.
            for attempt in range(2):
                try:
                    with FactorioRconClient(
                        self.cfg.rcon_host, self.cfg.rcon_port, self.cfg.rcon_password, timeout=2
                    ) as c:
                        c.execute('/silent-command rcon.print("ready")', drain_seconds=0.02)
                    self._confirmed = True
                    break
                except TimeoutError:
                    if attempt:
                        raise
        lua = "local good,result=pcall(function() " + _HELPERS + body + " end); "
        lua += "if not good then result={ok=false,reason=tostring(result)} end; rcon.print(helpers.table_to_json(result or {}))"
        command = "/silent-command " + " ".join(_without_line_comments(line) for line in lua.splitlines())
        started = time.perf_counter()
        try:
            return parse_json_response(self._execute(command, drain_seconds=0.02))
        finally:
            elapsed = time.perf_counter() - started
            stats = self.__dict__.setdefault("query_stats", {"count": 0, "seconds": 0.0})
            stats["count"] += 1
            stats["seconds"] += elapsed
            # Per-script totals show which query dominates a slow planner.
            # Keyed by the start of the script, which names it well enough.
            text = " ".join(body.split())
            if text.startswith("if not d or d.world_id~="):
                # Skip the world guard that WorldBoundGame puts first.
                text = text.partition("end; ")[2]
            label = text[:72]
            row = self.__dict__.setdefault("query_profile", {}).setdefault(label, [0, 0.0])
            row[0] += 1
            row[1] += elapsed

    def _execute(self, command: str, *, drain_seconds: float) -> str:
        """Send one command. A long-lived session sets keep_connection to reuse one authenticated socket."""
        if not getattr(self, "keep_connection", False):
            with FactorioRconClient(
                self.cfg.rcon_host, self.cfg.rcon_port, self.cfg.rcon_password, timeout=30
            ) as client:
                return client.execute(command, drain_seconds=drain_seconds, complete=_whole_json)
        client = getattr(self, "_client", None)
        if client is None or client.peer_closed():
            # Reconnecting here is safe: nothing has been sent on the dead socket.
            if client is not None:
                client.close()
            client = FactorioRconClient(self.cfg.rcon_host, self.cfg.rcon_port, self.cfg.rcon_password, timeout=30)
            client.connect()
            self._client = client
        try:
            return client.execute(command, drain_seconds=drain_seconds, complete=_whole_json)
        except BaseException:
            # The command may or may not have run. Drop the socket and let the
            # caller treat the outcome as unknown; never resend it here.
            client.close()
            self._client = None
            raise

    def close(self) -> None:
        client = getattr(self, "_client", None)
        if client is not None:
            client.close()
            self._client = None

    def initialize(self) -> dict[str, Any]:
        wid = str(uuid.uuid4())
        return self.query(
            """
if d then
  if not a or not a.valid then return failure("agent_dead") end
  return success{world_id=d.world_id,position=pos(a.position),inventory=contents(a.get_main_inventory())}
end
local spawn=f.get_spawn_position(s)
local where=s.find_non_colliding_position("character",spawn,32,0.5)
if not where then return failure("no_character_spawn") end
local actor=s.create_entity{name="character",position=where,force=f}
if not actor then return failure("character_creation_failed") end
storage.deterministic_player={world_id="""
            + json.dumps(wid)
            + """,actor=actor,created_tick=game.tick}
local items={['iron-plate']=8,wood=1,pistol=1,['firearm-magazine']=10,['burner-mining-drill']=1,['stone-furnace']=1}
for name,count in pairs(items) do actor.insert{name=name,count=count} end
return success{world_id=storage.deterministic_player.world_id,position=pos(actor.position),inventory=contents(actor.get_main_inventory())}
"""
        )

    def observe(self, radius: float = 384) -> dict[str, Any]:
        # Patch seeds (``resources``) come from growing search rings: one capped search over the
        # whole radius returns an arbitrary 2000 tiles, and with more ore than that the "nearest"
        # tile could lie on a far, uncharted patch (seed 3442106081, fleet all-1113-2155).
        started = time.perf_counter()
        observation = self.query(
            OBSERVE_UNDERGROUND_LUA
            + """
if not a or not a.valid then return failure("agent_dead") end
local equipped=a.get_inventory(defines.inventory.character_ammo);local recoverable={}
if equipped and equipped.valid then for i=1,#equipped do local stack=equipped[i]
 if stack.valid_for_read and stack.name=="firearm-magazine" and stack.prototype.type=="ammo" and stack.quality.name=="normal"
  and stack.prototype.magazine_size>0 and stack.ammo==stack.prototype.magazine_size then
  recoverable[#recoverable+1]={slot=i,item=stack.name,count=stack.count} end
end end
local rows={};local status_names={}
local grid_names={["small-electric-pole"]=true,["medium-electric-pole"]=true,
 ["big-electric-pole"]=true,substation=true,inserter=true}
for name,id in pairs(defines.entity_status)do status_names[id]=name end
for _,e in pairs(s.find_entities_filtered{force=f}) do
 if e.valid and (e.name=="transport-belt" or e.name=="pipe") then
  local belt=e.name=="transport-belt";local payload={}
  if belt then
   for lane=1,2 do
    for _,item in pairs(e.get_transport_line(lane).get_contents())do
     payload[item.name]=(payload[item.name] or 0)+item.count
    end
   end
  else payload=e.get_fluid_contents() end
  local p=e.position;local status=e.status;local connected=e.is_connected_to_electric_network()
  local item,n=next(payload);local hp=e.health;local maximum=e.max_health;local energy=e.energy
  if hp==maximum and hp%1==0 and energy==0 and not connected and p.x*2%1==0 and p.y*2%1==0
   and (not item or (n%1==0 and not next(payload,item) and not string.find(item,"|",1,true))) then
   rows[#rows+1]=table.concat({belt and "b" or "p",e.unit_number,p.x,p.y,e.direction,hp,
    status or "",status_names[status] or "",item or "",n or ""},"|")
  else
   rows[#rows+1]={e.name,e.unit_number,p.x,p.y,e.direction,hp,maximum,energy,
    status or false,status_names[status] or false,connected,payload}
  end
 elseif e.valid and grid_names[e.name] then
  local p=e.position;local status=e.status
  rows[#rows+1]={e.name,e.unit_number,p.x,p.y,e.direction,e.health,e.max_health,e.energy,
   status or false,status_names[status] or false,e.is_connected_to_electric_network(),e.electric_network_id or false}
 elseif e.valid and e.type~="character" then
  local r={name=e.name,type=e.type,unit_number=e.unit_number,position=pos(e.position),direction=e.direction,
    health=e.health,max_health=e.max_health,energy=e.energy,status=e.status,inventory={},fluids={}}
  r.status_name=status_names[r.status]
  if e.name=="pumpjack" or e.name=="oil-refinery" or e.name=="assembling-machine-2" or e.name=="chemical-plant" then
   local slots=e.get_module_inventory()
   r.free_speed_slots=slots and slots.get_insertable_count{name="speed-module",quality="normal"} or 0
  end
  if e.type=="assembling-machine" or e.type=="furnace" or e.type=="rocket-silo" then
   local good,recipe=pcall(function() return e.get_recipe() end)
   if good and recipe then r.recipe=recipe.name end
   local has_products,products=pcall(function() return e.products_finished end)
   if has_products then r.products_finished=products end
  end
  local has_burner,burner=pcall(function() return e.burner end)
  if has_burner and burner then r.remaining_burning_fuel=burner.remaining_burning_fuel end
  local has_network,network=pcall(function() return e.electric_network_id end)
  if has_network then r.electric_network_id=network end
  local has_connection,connected=pcall(function() return e.is_connected_to_electric_network() end)
  if has_connection then r.electric_network_connected=connected end
  for i=1,e.get_max_inventory_index() do
   local inv=e.get_inventory(i)
   if inv then for name,n in pairs(contents(inv)) do r.inventory[name]=(r.inventory[name] or 0)+n end end
  end
  local has_output,output=pcall(function() return e.get_output_inventory() end)
  if has_output and output then r.output_inventory=contents(output) end
  if e.type=="underground-belt" then
   for key,value in pairs(observe_underground(e)) do r[key]=value end
  elseif e.type=="transport-belt" then
   r.belt_inventory={}
   for lane=1,2 do
    for _,row in pairs(e.get_transport_line(lane).get_contents()) do
     r.belt_inventory[row.name]=(r.belt_inventory[row.name] or 0)+row.count
    end
   end
  elseif e.type=="splitter" then
   r.splitter_input_priority=e.splitter_input_priority
   r.splitter_output_priority=e.splitter_output_priority
   local has_filter,flt=pcall(function() return e.splitter_filter end)
   if has_filter and flt then r.splitter_filter=flt.name and (type(flt.name)=="string" and flt.name or flt.name.name) or nil end
  end
  local has_fluid,fluids=pcall(function() return e.get_fluid_contents() end)
  if has_fluid and fluids then r.fluids=fluids end
  if e.type=="rocket-silo" then
   r.rocket_parts=e.rocket_parts
   for name,id in pairs(defines.rocket_silo_status) do if e.rocket_silo_status==id then r.rocket_silo_status=name;break end end
  end
  rows[#rows+1]=r
 end
end
local techs={}
for name,t in pairs(f.technologies) do if t.researched then techs[name]=true end end
local enabled={}
for name,r in pairs(f.recipes) do if r.enabled then enabled[name]=true end end
local resources={}
for _,name in ipairs({'iron-ore','copper-ore','coal','stone','crude-oil'}) do
 local best=nil;local dist=math.huge
 for _,r in ipairs({"""
            + ",".join(str(float(r)) for r in sorted({min(r, float(radius)) for r in (48, 96, 192, float(radius))}))
            + """}) do
  for _,e in pairs(s.find_entities_filtered{position={0,0},radius=r,name=name,limit=2000}) do
   local ds=e.position.x^2+e.position.y^2;if ds<dist then best=e;dist=ds end
  end
  if best then break end
 end
 if best then resources[name]={position=pos(best.position),amount=best.amount} end
end
local stats=f.get_item_production_statistics(s)
local production={}
for _,name in ipairs({'iron-plate','copper-plate','coal','automation-science-pack','logistic-science-pack','chemical-science-pack','electronic-circuit','rocket-part','transport-belt'}) do
 production[name]={produced=stats.get_input_count(name),consumed=stats.get_output_count(name)}
end
local current=f.current_research
local research_queue={}
for _,t in pairs(f.research_queue or {}) do research_queue[#research_queue+1]=t.name end
local deferred_repairs={}
for unit,receipt in pairs(d.repair_deferred or {}) do
 if receipt.retry_tick>game.tick then deferred_repairs[#deferred_repairs+1]=unit end
end
table.sort(deferred_repairs)
return success{world_id=d.world_id,tick=game.tick,surface=s.name,position=pos(a.position),inventory=contents(a.get_main_inventory()),
 deferred_repair_units=deferred_repairs,
 inventory_empty_slots=a.get_main_inventory().count_empty_stacks(),
 actor_unit_number=a.unit_number,equipped_ammo=contents(equipped),recoverable_equipped_ammo=recoverable,
 repair_pending=d.native_repair and {request=d.native_repair.request} or nil,
 crafting_queue=a.crafting_queue,entities=rows,resources=resources,technologies=techs,enabled_recipes=enabled,
 research=current and current.name or nil,research_queue=research_queue,research_progress=f.research_progress,production=production,rockets_launched=f.rockets_launched,
 enemies=s.count_entities_filtered{position={0,0},radius=128,force="enemy",type={"unit","unit-spawner"}}}
"""
        )
        if observation.get("ok"):
            _expand_transport_rows(observation.get("entities", []))
            from .deterministic_launch import OBSERVE_LAUNCH_LUA

            observation["launch"] = self.query(OBSERVE_LAUNCH_LUA)
        self._measure_observation("full", started, observation, queries=2 if observation.get("ok") else 1)
        return observation

    @counts_effect
    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        validate_belt_switch_backend(action, self.backend)
        validate_belt_route_replacement(action)
        validate_coal_replacement_backend(action, self.backend)
        validate_coal_transit_replacement(action)
        if "coal_ring" in action and action.get("type") != "take":
            raise ValueError("coal ring is a collection action")
        if action.get("type") == "build":
            underground_fields(action)
        elif "belt_to_ground_type" in action:
            raise ValueError("underground role is only valid on build actions")
        if action.get("type") in {"repair", "finish_repair"}:
            from .deterministic_repair_control import run_repair

            return self._record_action(action, run_repair(self, action))
        validate_mine_guard(action)
        validate_equipped_ammo_recovery(action)
        if "count" in action and (
            isinstance(action["count"], bool) or not isinstance(action["count"], int) or action["count"] < 1
        ):
            raise ValueError("action count must be a positive integer")
        if action.get("type") == "bar" and (
            isinstance(action.get("slots"), bool) or not isinstance(action.get("slots"), int) or action["slots"] < 0
        ):
            raise ValueError("bar slots must be a non-negative integer")
        if action.get("type") == "build_many":
            return self._record_action(action, self._build_many(action))
        encoded = json.dumps(json.dumps(action, separators=(",", ":")))
        body = "local x=helpers.json_to_table(" + encoded + "); "
        body += 'if not a or not a.valid then return failure("agent_dead") end; '
        body += "local inv=a.get_main_inventory(); "
        kind = action.get("type")
        if kind == "commission_freight":
            from ..freight_train import ACT

            body += "local strict=" + ("true" if self.backend == "character" else "false") + ";"
            body += (
                "local ok,r=pcall(function() "
                + ACT
                + ' end);if not ok then return failure("freight_outcome_unknown") end;return r'
            )
        elif kind == "recover_equipped_ammo":
            body += RECOVER_EQUIPPED_AMMO_LUA
        elif kind == "craft":
            body += f"local CRAFT_QUEUE_ENTRIES={CRAFT_QUEUE_ENTRIES};"
            body += """
local recipe=f.recipes[x.recipe]
if not recipe or not recipe.enabled then return failure("recipe_locked") end
if a.crafting_queue_size>=CRAFT_QUEUE_ENTRIES then return success{status="waiting",reason="crafting_queue_busy"} end
"""
            body += TRIGGER_CRAFT_BEFORE_LUA
            body += """
local n=a.begin_crafting{count=x.count or 1,recipe=x.recipe}
if n<=0 then return failure("not_craftable") end
"""
            body += TRIGGER_CRAFT_RECORD_LUA
            body += """
return success{status="running",started=n}
"""
        elif kind == "move":
            # Threat check of every trip: never move the actor into enemies (TRIP_THREAT_RADIUS).
            body += f"local TRIP_THREAT_RADIUS={TRIP_THREAT_RADIUS};"
            body += TRIP_THREAT_LUA
            if self.backend == "character":
                body += """
local dx=x.position.x-a.position.x;local dy=x.position.y-a.position.y
if dx*dx+dy*dy<1 then a.walking_state={walking=false};return success{status="succeeded"} end
local angle=math.atan2(dy,dx);local direction=(math.floor(angle/(math.pi/4)+0.5)*2+4)%16
a.walking_state={walking=true,direction=direction}
return success{status="running",position=pos(a.position)}
"""
            else:
                body += """
local p=s.find_non_colliding_position("character",x.position,8,0.5)
if not p then return failure("position_blocked") end
if not a.teleport(p) then return failure("move_failed") end
return success{status="succeeded",position=pos(a.position)}
"""
        elif kind == "mine":
            body += """
local e=target(x.position,x.name)
if not e then return failure("target_missing") end
if string.find(e.name,"crash%-site") or string.find(e.name,"wreck") then return failure("protected_artifact") end
"""
            body += GUARDED_MINE_LUA
            if self.backend == "character":
                body += """
if not a.can_reach_entity(e) then return failure("out_of_reach") end
a.mining_state={mining=true,position=e.position}
return success{status="running"}
"""
            else:
                body += """
if e.type=="resource" and e.prototype.resource_category~="basic-solid" then return failure("resource_requires_machine") end
if e.type=="resource" then
 local amount=math.min(x.count or 1,50,e.amount,inv.get_insertable_count(e.name))
 if amount<1 then return failure("inventory_full") end
 local inserted=inv.insert{name=e.name,count=amount}
 if inserted>=e.amount then e.destroy() else e.amount=e.amount-inserted end
 return success{status="succeeded",mined=inserted,assisted=true}
end
if not a.mine_entity(e) then return failure("mining_failed") end
return success{status="succeeded"}
"""
        elif kind == "build":
            if "acid_repair" in action:
                from ..acid_restore import CHECK

                body += CHECK + 'if not acid_site(x) then return failure("acid_repair_site_changed") end; '
            if "water_peers" in action:
                from ..late_water import CHECK

                body += CHECK + 'if not water_site(x) then return failure("commissioned_water_site_changed") end; '
            body += """
if x.science_ghost and (not x.previous_unit or
 (x.name~="small-electric-pole" and x.name~="assembling-machine-2")) then return failure("invalid_science_rebuild") end
if x.grid_ghost and x.name~="small-electric-pole" then return failure("invalid_grid_rebuild") end
local mine_cargo=x.mine_cargo or "coal"
if x.mine_ghost and (x.steam_ghost or x.science_ghost or x.grid_ghost or x.processor_ghost or
 (mine_cargo~="coal" and mine_cargo~="iron-ore" and mine_cargo~="copper-ore") or
 (x.name~="electric-mining-drill" and x.name~="transport-belt" and x.name~="small-electric-pole") or
 (x.name=="electric-mining-drill" and x.mining_resource~=mine_cargo) or
 (x.mining_resource and x.mining_resource~=mine_cargo)) then return failure("invalid_mine_rebuild") end
local loss_ghost=x.mine_ghost or x.steam_ghost or x.science_ghost or x.grid_ghost or x.processor_ghost
local processor=x.processor_ghost and x.name=="assembling-machine-2"
if processor and not (f.recipes["processing-unit"] and f.recipes["processing-unit"].enabled) then return failure("recipe_locked") end
if loss_ghost then
 local matched=false
 for _,g in pairs(s.find_entities_filtered{position=x.position,type="entity-ghost",force=f}) do
  if g.unit_number==loss_ghost and g.ghost_name==x.name and g.quality.name=="normal"
   and (not processor or (g.get_recipe() or {}).name=="processing-unit")
   and g.position.x==x.position.x and g.position.y==x.position.y
   and (g.direction==(x.direction or 0) or (x.name=="steam-engine" and g.direction%8==(x.direction or 0)%8))
   and (x.name~="underground-belt" or g.belt_to_ground_type==x.belt_to_ground_type)
   and d and d.world_id==x.world_id then matched=true end
 end
 if not matched then return success{status="waiting",reason=x.mine_ghost and "mine_ghost_changed" or x.processor_ghost and "processor_ghost_changed" or (x.science_ghost or x.grid_ghost) and "science_ghost_changed" or "steam_ghost_changed"} end
end
local existing=target(x.position,x.name)
if existing then
 if x.belt_to_ground_type and (existing.force~=f or existing.surface~=s
  or existing.position.x~=x.position.x or existing.position.y~=x.position.y
  or existing.belt_to_ground_type~=x.belt_to_ground_type) then return failure("existing_underground_mismatch") end
 local desired=x.direction or 0
 local axis_only=x.name=="steam-engine" or x.name=="steam-turbine"
 local square=x.name=="gun-turret" or x.name=="stone-furnace" or x.name=="steel-furnace"
 if existing.direction~=desired and not (square and existing.force==f)
  and not (axis_only and existing.direction%8==desired%8) then return failure("existing_direction_mismatch") end
 return success{status="succeeded",reused=true,unit_number=existing.unit_number}
end
local proto=prototypes.entity[x.name]
if not proto then return failure("unknown_entity") end
local item=x.item or x.name
local price=nil
for _,cost in pairs(proto.items_to_place_this or {}) do if cost.name==item then price=cost.count or 1 end end
if not price or price<1 then return failure("invalid_placement_item") end
if inv.get_item_count(item)<price then return failure("missing_item:"..item) end
"""
            if action["name"] in RAIL_COST:
                x0, y0, x1, y1 = rail_bounds(action)
                area = json.dumps([[x0, y0], [x1, y1]], allow_nan=False)
                body += f"""
if item~="rail" or price~={RAIL_COST[action["name"]]} then return failure("rail_placement_price_changed") end
local rail_area=helpers.json_to_table({json.dumps(area)})
if s.count_entities_filtered{{area=rail_area,type="resource"}}>0 then return failure("rail_over_resource") end
"""
            if "load_replacement" in action:
                body += """
if x.load_replacement~=true or x.name~="gun-turret" or not d or d.world_id~=x.world_id
 or not a.unit_number or a.unit_number~=x.expected_actor_unit then return failure("replacement_post_changed") end
local function full_magazines(st)
 if not st.valid_for_read or st.name~="firearm-magazine" or st.quality.name~="normal" then return 0 end
 return st.count-(st.ammo<st.prototype.magazine_size and 1 or 0)
end
local available=0
for i=1,#inv do available=available+full_magazines(inv[i]) end
if available<10 then return failure("replacement_magazines_changed") end
"""
            if self.backend == "character":
                body += 'if ((x.position.x-a.position.x)^2+(x.position.y-a.position.y)^2)^0.5>a.build_distance then return failure("out_of_reach") end; '
            elif (
                action.get("cable_spill")
                or action.get("acid_repair") == "iron-plate"
                or action.get("science_mix")
                or action.get("plastic_coal_gap")
                or (action.get("mine_ghost") and action["name"] == "transport-belt")
                or (action.get("steam_ghost") and action["name"] in ("transport-belt", "underground-belt"))
            ):
                from .deterministic_spill import CABLE_PICKUP

                body += CABLE_PICKUP
            elif action.get("circuit_spill"):
                from .deterministic_spill import CIRCUIT_PICKUP

                body += CIRCUIT_PICKUP
            elif action.get("pickup_spill"):
                from .deterministic_spill import PICKUP

                body += PICKUP
            body += """
if not s.can_place_entity{name=x.name,position=x.position,direction=x.direction or 0,force=f,type=x.belt_to_ground_type} then return failure("placement_blocked") end
local paid=inv.remove{name=item,count=price}
if paid~=price then
 if paid>0 then inv.insert{name=item,count=paid} end
 return failure("missing_item:"..item)
end
local e=s.create_entity{name=x.name,position=x.position,direction=x.direction or 0,force=f,type=x.belt_to_ground_type,raise_built=true,player=a.player}
if not e then inv.insert{name=item,count=price};return failure("build_failed") end
if x.processor_ghost and x.name=="steel-chest" then
 local chest=e.get_inventory(defines.inventory.chest)
 if not chest or not chest.supports_bar() or #chest<3 then return failure("processor_stock_bar_unsupported") end
 chest.set_bar(3)
 if chest.get_bar()~=3 then return failure("processor_stock_bar_rejected") end
end
if processor then
 e.set_recipe("processing-unit")
 e.direction=x.direction or 0
 if (e.get_recipe() or {}).name~="processing-unit" or e.direction~=(x.direction or 0) then return failure("processor_recipe_rejected") end
end
if x.science_ghost then
 d.science_replacements=d.science_replacements or {}
 d.science_replacements[tostring(x.previous_unit)]=e.unit_number
end
if x.water_peers then
 d.water_replacements=d.water_replacements or {}
 d.water_replacements[tostring(x.previous_unit)]=e.unit_number
end
if x.acid_repair and x.previous_unit then
 d.acid_replacements=d.acid_replacements or {}
 d.acid_replacements[tostring(x.previous_unit)]=e.unit_number
end
"""
            if "load_replacement" in action:
                body += """
local dest=e.get_inventory(defines.inventory.turret_ammo)
local loaded=0
if dest and dest.valid and dest.get_item_count()==0 then
 for i=1,#inv do
  local st=inv[i]
  local n=math.min(10-loaded,full_magazines(st))
  if n>0 then
   local before=st.count
   local moved=dest.insert{name="firearm-magazine",quality="normal",count=n}
   st.count=before-moved
   loaded=loaded+moved
   if loaded==10 then break end
  end
 end
end
"""
                if "wall_facing" in action:
                    from ..post_walls import paid_walls

                    body += paid_walls(action)
                else:
                    body += 'return success{status="succeeded",unit_number=e.unit_number,loaded_magazines=loaded}'
            else:
                body += 'return success{status="succeeded",unit_number=e.unit_number}'
        elif kind in {"insert", "take"}:
            body += """
local e=target(x.position,x.name)
if not e then return failure("target_missing") end
if x.acid_start then
 if not d or d.world_id~=x.world_id or e.force~=f or not x.unit_number or e.unit_number~=x.unit_number
  or x.type~="insert" or x.inventory~="crafter_input" or x.item~="iron-plate" or x.count<20 or x.count>50
  or e.name~="chemical-plant" or (e.get_recipe() or {}).name~="sulfuric-acid" or e.products_finished~=0
  or e.get_item_count("iron-plate")~=0 or e.get_item_count("sulfur")<5 or (e.get_fluid_contents().water or 0)<100
  then return failure("acid_start_target_changed")end
end
if x.steam_restart then
 if not d or d.world_id~=x.world_id or e.force~=f or e.unit_number~=x.unit_number or x.item~="solid-fuel"
  then return failure("steam_restart_identity_changed")end
 if x.type=="take" then
  if e.name~="chemical-plant" or x.inventory or x.count~=40 or (e.get_recipe() or {}).name~=x.expected_recipe
   or e.get_output_inventory().get_item_count{name=x.item,quality="normal"}<50
   then return failure("steam_restart_fuel_changed")end
 elseif e.name~="boiler" or x.inventory~="fuel" or x.count>10 or e.status~=defines.entity_status.no_fuel
  or (e.get_fluid_contents().water or 0)<=0 then return failure("steam_restart_boiler_changed")end
end
if x.science_steel then
 if not d or d.world_id~=x.world_id or not x.unit_number or e.unit_number~=x.unit_number or e.force~=f
  or e.name~="steel-furnace" or x.type~="insert" or x.item~="coal" or x.inventory~="fuel"
  or not e.get_fuel_inventory() or e.get_fuel_inventory().index~=defines.inventory.fuel
 then return failure("science_steel_target_changed") end
end
if x.production_science then
 if not d or x.world_id~=d.world_id or not x.unit_number or e.unit_number~=x.unit_number
  or e.force~=f or not e.is_connected_to_electric_network() then return failure("production_science_target_changed") end
 if e.name=="lab" then
  local pack=x.military_science and "military-science-pack" or x.utility_science and "utility-science-pack" or "production-science-pack"
  if x.type~="insert" or x.inventory~="lab_input" or x.item~=pack then
   return failure("production_science_lab_changed") end
 else
  local battery=x.utility_science and e.name=="chemical-plant" and x.expected_recipe=="battery"
  local plastic=e.name=="chemical-plant" and x.expected_recipe=="plastic-bar" and x.type=="insert"
   and x.item=="coal" and x.count==50 and e.get_item_count("coal")==0
  local recipe=(e.name=="assembling-machine-2" or battery or plastic) and e.get_recipe()
  if not recipe or recipe.name~=x.expected_recipe or
   (x.type=="take" and (x.inventory~="crafter_output" or x.item~=recipe.name)) or
   (x.type=="insert" and x.inventory~="crafter_input") then return failure("production_science_recipe_changed") end
 end
end
if x.item=="space-science-pack" then
 if not d or x.world_id~=d.world_id or not x.unit_number or e.unit_number~=x.unit_number or e.force~=f
 then return failure("space_science_target_changed")end
 if x.type=="take" then
  local r=d.orbital_return
  if not r or r.unit~=e.unit_number or e.name~="cargo-landing-pad" or x.inventory~="cargo_landing_pad_main"
  then return failure("space_science_pad_changed")end
 elseif e.name~="lab" or x.inventory~="lab_input" or not e.is_connected_to_electric_network()
 then return failure("space_science_lab_changed")end
end
"""
            if self.backend == "character":
                ground_exception = 'e.type~="item-entity" and ' if kind == "take" else ""
                body += "if " + ground_exception + 'not a.can_reach_entity(e) then return failure("out_of_reach") end; '
            if action.get("item") == "repair-pack":
                from .deterministic_repair_control import TRANSFER_REPAIR_PACK_LUA

                body += TRANSFER_REPAIR_PACK_LUA
            if kind == "insert":
                if action.get("inventory") == "crafter_modules":
                    body += """
local recipe=(e.name=="oil-refinery" or e.name=="assembling-machine-2" or e.name=="chemical-plant") and e.get_recipe()
local allowed={["advanced-circuit"]=true,["engine-unit"]=true,["chemical-science-pack"]=true,["rocket-fuel"]=true,
 ["low-density-structure"]=true,["processing-unit"]=true}
local valid=recipe and ((e.name=="oil-refinery" and ((recipe.name=="basic-oil-processing" and not x.expected_recipe)
 or (recipe.name=="advanced-oil-processing" and recipe.name==x.expected_recipe)))
 or (e.name=="chemical-plant" and recipe.name=="solid-fuel-from-petroleum-gas" and recipe.name==x.expected_recipe)
 or (e.name=="assembling-machine-2" and allowed[recipe.name] and recipe.name==x.expected_recipe))
if not valid or e.force~=f or e.unit_number~=x.unit_number
 or (recipe.name=="processing-unit" and (not d or not x.world_id or d.world_id~=x.world_id))
 or x.item~="speed-module" or x.count~=1 or not f.technologies["speed-module"].researched
 or not e.get_module_inventory() or e.get_module_inventory().index~=defines.inventory.crafter_modules
 then return failure("crafter_upgrade_changed") end
"""
                if action.get("inventory") == "mining_drill_modules":
                    body += """
if e.name~="pumpjack" or e.force~=f or e.unit_number~=x.unit_number or x.item~="speed-module"
 or x.count~=1 or not f.technologies["speed-module"].researched or not e.get_module_inventory()
 then return failure("pumpjack_upgrade_changed") end
"""
                body += """
local n=math.min(x.count or 1,inv.get_item_count(x.item))
if n<=0 then return success{status="waiting",moved=0} end
local dest=x.inventory and defines.inventory[x.inventory] and e.get_inventory(defines.inventory[x.inventory]) or nil
local inserted=dest and dest.insert{name=x.item,count=n} or e.insert{name=x.item,count=n}
if inserted>0 then inv.remove{name=x.item,count=inserted} end
return success{status=inserted>0 and "succeeded" or "waiting",moved=inserted}
"""
            else:
                if "coal_ring" in action:
                    from ..coal_ring import TAKE_GUARD

                    body += TAKE_GUARD
                body += (
                    GROUND_STACK_LUA
                    + """
if e.type=="item-entity" then
 local stack=e.stack
 if not stack or not stack.valid_for_read or stack.name~=x.item then return failure("ground_item_changed") end
 if not recoverable_ground_stack(stack) then return failure("ground_stack_metadata_unsupported") end
 local quality=stack.quality.name
 if x.quality and x.quality~=quality then return failure("ground_item_quality_changed") end
"""
                )
                if self.backend == "character":
                    body += 'if (e.position.x-a.position.x)^2+(e.position.y-a.position.y)^2>a.item_pickup_distance^2 then return failure("out_of_pickup_reach") end; '
                body += """
 local amount=math.min(x.count or 1,stack.count)
 local moved=inv.insert{name=stack.name,quality=quality,count=amount}
 if moved>0 then
  if moved==stack.count then e.destroy() else stack.count=stack.count-moved end
 end
 return success{status=moved>0 and "succeeded" or "waiting",moved=moved,quality=quality}
end
local n=math.min(x.count or 1,inv.get_insertable_count(x.item))
if n<=0 then return success{status="waiting",moved=0} end
if e.type=="transport-belt" then
 local first=e.get_transport_line(1);local second=e.get_transport_line(2)
 local available=first.get_item_count(x.item)+second.get_item_count(x.item)
 if available<=0 then return success{status="waiting",moved=0} end
 local inserted=inv.insert{name=x.item,count=math.min(n,available)}
 if inserted<=0 then return success{status="waiting",moved=0} end
 local removed=first.remove_item{name=x.item,count=inserted}
 if removed<inserted then removed=removed+second.remove_item{name=x.item,count=inserted-removed} end
 if removed<inserted then inv.remove{name=x.item,count=inserted-removed} end
 return success{status=removed>0 and "succeeded" or "waiting",moved=removed}
end
local source=e.get_output_inventory()
if x.inventory and defines.inventory[x.inventory] then source=e.get_inventory(defines.inventory[x.inventory]) end
if not source then source=e.get_inventory(defines.inventory.chest) end
if not source then return failure("no_output_inventory") end
if x.mine_repair_source then
 local steel=e.type=="furnace" and x.mine_repair_source=="steel-plate" and e.status==defines.entity_status.full_output
 local assembly=e.type=="assembling-machine" and (x.mine_repair_source=="inserter"
  or x.mine_repair_source=="electronic-circuit" or x.mine_repair_source=="transport-belt")
 if x.world_id~=d.world_id or not x.unit_number or x.unit_number~=e.unit_number or e.force~=f
  or not (assembly or steel) or x.item~="iron-plate" or x.inventory~="crafter_input"
  or source.index~=defines.inventory.crafter_input or (e.get_recipe() or {}).name~=x.mine_repair_source
  then return failure("mine_repair_source_changed") end
 if (e.status~=defines.entity_status.full_output and e.status~=defines.entity_status.item_ingredient_shortage)
  or source.get_item_count{name=x.item,quality="normal"}<n+3 then return success{status="waiting",moved=0} end
end
local removed=source.remove{name=x.item,count=n}
if removed<=0 then return success{status="waiting",moved=0} end
local inserted=inv.insert{name=x.item,count=removed}
if inserted<removed then source.insert{name=x.item,count=removed-inserted} end
return success{status=inserted>0 and "succeeded" or "waiting",moved=inserted}
"""
        elif kind == "bar":
            body += """
local e=target(x.position,x.name)
if not e or e.type~="container" then return failure("container_missing") end
"""
            if self.backend == "character":
                body += 'if not a.can_reach_entity(e) then return failure("out_of_reach") end; '
            body += """
local chest=e.get_inventory(defines.inventory.chest)
if not chest or not chest.supports_bar() then return failure("inventory_bar_unsupported") end
if x.slots>#chest then return failure("bar_exceeds_inventory_size") end
chest.set_bar(x.slots+1)
local bar=chest.get_bar()
return bar==x.slots+1 and success{status="succeeded",slots=bar-1} or failure("inventory_bar_rejected")
"""
        elif kind == "recipe":
            body += """
local e=target(x.position,x.name)
if not e then return failure("target_missing") end
"""
            if self.backend == "character":
                body += 'if not a.can_reach_entity(e) then return failure("out_of_reach") end; '
            body += """
local r=f.recipes[x.recipe]
if not r or not r.enabled then return failure("recipe_locked") end
local current=e.get_recipe()
if not current or current.name~=x.recipe then e.set_recipe(x.recipe) end
if x.direction~=nil then e.direction=x.direction end
current=e.get_recipe()
if not current or current.name~=x.recipe then return failure("recipe_rejected") end
if x.direction~=nil and e.direction~=x.direction then return failure("recipe_direction_rejected") end
return success{status="succeeded",direction=e.direction}
"""
        elif kind == "research":
            body += """
local t=f.technologies[x.technology]
if not t then return failure("unknown_technology") end
if t.researched then return success{status="succeeded"} end
if t.prototype.research_trigger then return failure("natural_trigger_required") end
for _,prereq in pairs(t.prerequisites) do if not prereq.researched then return failure("prerequisite:"..prereq.name) end end
if f.current_research and f.current_research.name==t.name then return success{status="running"} end
if not f.add_research(t) then return failure("research_rejected") end
return success{status="running"}
"""
        elif kind == "research_queue":
            from ..research_queue import RESEARCH_QUEUE_LUA, validate_queue_action

            validate_queue_action(action)
            body += RESEARCH_QUEUE_LUA
        elif kind == "stop":
            from .deterministic_repair_control import STOP_REPAIR_LUA

            body += STOP_REPAIR_LUA
            body += 'a.walking_state={walking=false};a.mining_state={mining=false};return success{status="succeeded"}'
        elif kind == "steam_landfill":
            from ..steam_shore import BUILD

            if self.backend != "assisted":
                raise ValueError("steam_landfill requires the assisted backend")
            body += BUILD
        elif kind == "orbital_collector":
            from .deterministic_collector import BUILD

            body += BUILD
        elif kind == "balance_space_packs":
            from ..orbital_research import BALANCE

            if self.backend != "assisted":
                raise ValueError("balancing lab inventory requires the assisted backend")
            body += BALANCE
        elif kind == "orbital_return":
            from ..orbital_return import REQUEST

            body += REQUEST
        elif kind == "orbital_science":
            from .deterministic_space_science import BUILD

            body += BUILD
        elif kind == "orbital_crushing":
            from .deterministic_crushing import BUILD

            body += BUILD
        elif kind == "orbital_collection":
            from .deterministic_collection import BUILD

            body += BUILD
        elif kind == "orbital_crusher":
            from .deterministic_collector import BUILD_CRUSHER

            body += BUILD_CRUSHER
        elif kind == "science_round":
            if self.backend != "assisted":
                raise ValueError("science rounds require the assisted backend")
            from .deterministic_science import SCIENCE_ROUND

            body += SCIENCE_ROUND
        elif kind == "orbital_solar":
            from .deterministic_collector import BUILD_SOLAR

            body += BUILD_SOLAR
        elif kind == "retire_ammo_requests":
            from ..magazine_logistics import RETIRE

            body += RETIRE
        elif kind == "freighter_battery":
            from ..freighter_battery import BUILD

            body += BUILD
        elif kind == "freighter_intake":
            from ..freighter_intake import BUILD

            body += BUILD
        elif kind == "solar_cargo":
            from ..freighter_solar import SEND

            body += SEND
        elif kind == "solar_fill":
            from ..freighter_solar import FILL_SEND

            body += FILL_SEND
        elif kind == "freighter_solar":
            from ..freighter_solar import BUILD

            body += BUILD
        elif kind == "freighter_workshop":
            from ..freighter_workshop import BUILD

            body += BUILD
        elif kind == "freighter_payload":
            from ..freighter_payload import SEND

            body += SEND
        elif kind == "freighter_advance":
            from ..freighter_rebuild import advance

            body += advance(action["stage"])
        elif kind == "freighter_tank_cargo":
            from ..freighter_buffers import SEND

            body += SEND
        elif kind == "freighter_buffers":
            from ..freighter_buffers import BUILD

            body += BUILD
        elif kind == "freighter_spares":
            from ..freighter_route import SEND

            body += SEND
        elif kind in ("vulcanus_mining", "vulcanus_expansion"):
            from ..vulcanus_mining import BUILD

            if self.backend != "assisted":
                raise ValueError(f"{kind} requires the assisted backend")
            body += BUILD
        elif kind == "vulcanus_supply":
            from ..vulcanus_supply import ACT

            body += ACT
        elif kind == "vulcanus_receiver":
            from ..vulcanus_receiver import BUILD

            if self.backend != "assisted":
                raise ValueError("vulcanus_receiver requires the assisted backend")
            body += BUILD
        elif kind == "vulcanus_drop":
            from ..vulcanus_drop import SEND

            body += SEND
        elif kind == "freighter_reserve":
            from ..freighter_route import REFIT

            body += REFIT
        elif kind == "freighter_route":
            from ..freighter_route import BUILD

            body += BUILD
        elif kind == "freighter_propellant":
            from ..freighter_propellant import BUILD

            body += BUILD
        elif kind == "freighter_wings":
            from ..freighter_wings import SEND

            body += SEND
        elif kind == "water_inner":
            from ..freighter_water import SEND

            body += SEND
        elif kind == "freighter_water":
            from ..freighter_water import BUILD

            body += BUILD
        elif kind == "freighter_chemistry":
            from ..freighter_chemistry import SEND

            body += SEND
        elif kind == "freighter_mills":
            from ..freighter_mills import BUILD

            body += BUILD
        elif kind == "crusher_deck":
            from ..crusher_deck import SEND

            body += SEND
        elif kind == "freighter_resources":
            from ..freighter_resources import SEND

            body += SEND
        elif kind == "freighter_drive":
            from ..freighter_drive import ACT

            body += ACT
        elif kind == "freighter_thruster":
            from ..freighter_thruster import SEND

            body += SEND
        elif kind == "freighter_guard_kit":
            from ..freighter_guard import SEND

            body += SEND
        elif kind == "orbital_intake":
            from ..orbital_intake import BUILD

            body += BUILD
        elif kind in ("orbital_smelter", "orbital_smelter_kit"):
            from ..orbital_smelting import BUILD, SEND

            body += BUILD if kind == "orbital_smelter" else SEND
        elif kind in ("orbital_controls", "orbital_controls_kit"):
            from ..orbital_cycle import BUILD, SEND

            body += BUILD if kind == "orbital_controls" else SEND
        elif kind == "orbital_resupply":
            from ..orbital_resupply import SEND

            body += SEND
        elif kind in ("orbital_delivery", "orbital_workshop"):
            from .deterministic_cargo import CARGO_LUA, WORKSHOP_LUA

            body += WORKSHOP_LUA if kind == "orbital_workshop" else CARGO_LUA
        elif kind in ("launch", "freighter_launch"):
            from .deterministic_launch import LAUNCH_LUA

            body += LAUNCH_LUA
        else:
            raise ValueError(f"Unsupported deterministic action: {kind}")
        return self._record_action(action, self.query(body))

    def _record_action(self, action: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        with (self.cfg.log_dir / "actions.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"action": action, "result": result}, ensure_ascii=False) + "\n")
        return result

    def _build_many(self, action: dict[str, Any]) -> dict[str, Any]:
        """Amortize planning while retaining the ordinary build for every item."""
        if self.backend != "assisted":
            raise ValueError("build_many requires the assisted backend")
        rows = action.get("actions")
        if (
            set(action) - {"type", "actions", "reason"}
            or not isinstance(rows, list)
            or not 1 <= len(rows) <= BUILD_BATCH_LIMIT
        ):
            raise ValueError("build_many requires 1 to 32 infrastructure build actions")
        if "reason" in action and not isinstance(action["reason"], str):
            raise ValueError("build_many reasons must be strings")
        # Validate the entire envelope before the first mutation, including later
        # children that would otherwise fail only after earlier items were spent.
        for row in rows:
            if (
                not isinstance(row, dict)
                or set(row) - {"type", "name", "item", "position", "direction", "reason"}
                or row.get("type") != "build"
                or not isinstance(row.get("name"), str)
                or row["name"] not in BUILD_BATCH_NAMES
            ):
                raise ValueError(
                    "build_many accepts only ordinary BUILD_BATCH_NAMES builds (no underground role, no recipe)"
                )
            position = row.get("position")
            if (
                not isinstance(position, dict)
                or set(position) != {"x", "y"}
                or any(
                    isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                    for value in position.values()
                )
            ):
                raise ValueError("build_many requires finite x/y positions")
            direction = row.get("direction", 0)
            if isinstance(direction, bool) or not isinstance(direction, int) or direction not in (0, 4, 8, 12):
                raise ValueError("build_many requires cardinal build directions")
            if "item" in row and (not isinstance(row["item"], str) or not row["item"]):
                raise ValueError("build_many placement items must be nonempty names")
            if "reason" in row and not isinstance(row["reason"], str):
                raise ValueError("build_many reasons must be strings")
        results = []
        built = reused = 0
        for index, child in enumerate(rows):
            try:
                result = self.act(child)
            except (TimeoutError, RconError, OSError) as exc:
                # The last command may have executed. Keep the confirmed prefix
                # separate and stop the worker; a resume must observe the world.
                return {
                    "ok": False,
                    "status": "blocked",
                    "reason": "build_batch_outcome_unknown",
                    "completed": index,
                    "built": built,
                    "reused": reused,
                    "results": results,
                    "uncertain_index": index,
                    "exception": str(exc),
                    "exception_type": type(exc).__name__,
                }
            results.append(result)
            if not result.get("ok") or result.get("status") != "succeeded":
                return {
                    **result,
                    "ok": False,
                    "reason": result.get("reason", "build_batch_child_not_complete"),
                    "completed": index,
                    "built": built,
                    "reused": reused,
                    "results": results,
                    "failed_index": index,
                }
            if result.get("reused"):
                reused += 1
            else:
                built += 1
        return {
            "ok": True,
            "status": "succeeded",
            "completed": len(rows),
            "built": built,
            "reused": reused,
            "results": results,
        }

    def save(self) -> None:
        with FactorioRconClient(self.cfg.rcon_host, self.cfg.rcon_port, self.cfg.rcon_password) as c:
            c.execute("/server-save", drain_seconds=0.4)
        self.last_save_at = time.monotonic()
