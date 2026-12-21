"""One site authority per runtime: the surveyed map and its master plan.

``SiteService(game)`` is shared by every controller of a runtime. On first
use it asks the game for the world id and the player spawn, surveys the
square of half-size ``half_size`` tiles around the spawn, computes the
master plan (:func:`site.masterplan.plan_site`) and caches both in the
runtime directory:

* ``site-map.json``  - ``{"world_id", "map": <WorldMap JSON>}``; the map
  carries the plan's zone reservations and allocation blocks;
* ``site-plan.json`` - ``{"world_id", "start", "half_size", "plan": ...}``.

A cache with a different world id (a new save or another seed) is ignored
and replaced. Every allocation change is persisted at once, so a restart
continues with the same land handed out.

Existing player entities found by the survey are ``entity`` features of the
map; the planner and the allocator treat them as occupied tiles. Call
:meth:`SiteService.refresh` on a rectangle before a decision that depends on
the current entities there (one cheap survey query per 96-tile slice).

Coordinates are map tiles (x east, y south); rects are half-open, see
:mod:`site.geometry`.
"""

from __future__ import annotations

import json
from pathlib import Path

from .geometry import Rect
from .masterplan import MasterPlan, plan_site
from .planmodel import SiteConfig, SiteError
from .planzones import Allocation, Corridor, Zone
from .survey import survey_area, update
from .worldmap import WorldMap

MAP_FILE = "site-map.json"
PLAN_FILE = "site-plan.json"
BOARD_FILE = "pcb-board.json"
# Owner of the planned-tile marks for other blocks' hardware (see SiteService.mark_board_hardware).
BOARD_HARDWARE_OWNER = "board-hardware"
HALF_SIZE = 384
IDENTITY_LUA = (
    "local p=f.get_spawn_position(s) return {ok=true,world_id=d.world_id,x=math.floor(p.x),y=math.floor(p.y)}"
)


class SiteService:
    """Lazily surveyed map + master plan, cached per world id.

    ``surveyor(game, rect) -> WorldMap`` and ``updater(world, game, rect)``
    default to the live bulk survey; tests pass fakes.
    """

    def __init__(
        self,
        game,
        *,
        half_size: int = HALF_SIZE,
        config: SiteConfig | None = None,
        surveyor=None,
        updater=None,
        floor_blocks=None,
    ):
        self.game = game
        self.half_size = half_size
        self.config = config or SiteConfig()
        # site.floorplan.FloorBlock list (factorio_agent.floor_blocks); None: no planned floor.
        self.floor_blocks = None if floor_blocks is None else tuple(floor_blocks)
        self.root = Path(game.cfg.runtime_dir)
        self._surveyor = surveyor or (lambda g, rect: survey_area(g, rect).world)
        self._updater = updater or (lambda world, g, rect: update(world, g, rect))
        self._world: WorldMap | None = None
        self._plan: MasterPlan | None = None
        self.world_id = None
        self.surveys = 0

    def science_steel(self, builder, obs, board):
        from ..science_steel import prepare

        return prepare(self.game, builder, obs, board)

    def reconnect_machine(self, builder, obs, machine):
        from ..power_grid import reconnect_network

        return reconnect_network(self.game, builder, obs, machine["name"], unit=machine["unit_number"])

    def reconnect_steam_bank(self, builder, obs, factory, bank):
        """Join two powered grids, excluding the isolated generators as source poles."""
        from math import dist

        from ..power_grid import plan_connection
        from ..transport import xy

        poles = [e for e in obs["entities"] if e["name"] == "small-electric-pole" and e.get("unit_number")]
        sources = {xy(e) for e in poles if e.get("electric_network_id") == factory}
        targets = {xy(e) for e in poles if e.get("electric_network_id") == bank}
        if not sources or not targets or factory == bank:
            return None
        for x, y in sorted(targets, key=lambda t: (min(dist(t, s) for s in sources), t))[:4]:
            plan = plan_connection(self.game, builder, obs, dict(x=x, y=y), sources=sources)
            if plan.get("ok") and any(xy(e) not in sources | targets for e in plan["entities"]):
                action = builder.ensure_plan(obs, plan)
                if action.get("type"):
                    return action
        return None

    def steam_coal_bridge(self, builder, obs, board, sources, targets):
        from ..steam_bridge import prepare

        return prepare(self.game, builder, obs, board, sources, targets)

    def second_steam_arm(self, builder, obs, board, plan, sources):
        from ..steam_bridge import second_arm

        return second_arm(self.game, builder, obs, board, plan, sources)

    def science_power_gap(self, builder, obs, machines):
        from ..science_restore import power_gap

        return power_gap(self.game, builder, obs, machines)

    def sulfur_preview_anchor(self, obs, preview):
        """Recheck a header's consumer site before the usual full route and reservation checks."""
        from ..planning import survey_slots

        core = preview.get("core", {})
        if (
            not preview.get("prospective_only")
            or preview.get("world_id") != obs["world_id"]
            or preview.get("product") != "sulfur"
            or not core.get("reserved_area")
            or not core.get("anchor")
        ):
            return None
        survey = survey_slots(self.game, [[core["reserved_area"]]])
        if survey.get("ok") and 1 in survey.get("legal", []):
            return core["anchor"]["x"], core["anchor"]["y"]

    def production_science(self, builder, obs, board):
        from ..production_science import prepare

        return prepare(self.game, builder, obs, board)

    def military_science(self, builder, obs, board):
        from ..military_science import BANK
        from ..production_science import prepare

        return prepare(self.game, builder, obs, board, bank=BANK)

    def military_capacity(self, builder, obs, board):
        from ..military_science import EXPANSION
        from ..production_science import prepare

        return prepare(self.game, builder, obs, board, bank=EXPANSION)

    def utility_science(self, builder, obs, board):
        from ..utility_science import prepare

        return prepare(self.game, builder, obs, board)

    def parallel_science(self, builder, obs, blue, board):
        """Use the reverse side of a built science header and its own delivery belt."""
        from ..parallel_science import prepare

        return prepare(self.game, builder, obs, blue, board)

    def science_tail(self, builder, obs, blue, board):
        from ..parallel_science import prepare

        return prepare(self.game, builder, obs, blue, board, tail=True)

    def ore_bypass(self, builder, obs, board, bank, tap):
        from ..ore_bypass import prepare

        return prepare(self.game, builder, obs, board, bank, tap)

    def parallel_engine(self, builder, obs, board, state):
        from ..parallel_engines import prepare

        return prepare(self.game, builder, obs, board, state)

    def engine_outlet(self, builder, obs, board, state):
        from ..parallel_engines import prepare

        return prepare(self.game, builder, obs, board, state, outlet=True)

    def engine_mirror(self, builder, obs, board, state):
        from ..parallel_engines import prepare

        return prepare(self.game, builder, obs, board, state, mirror=True)

    def vulcanus_mining(self, *, expand=False):
        from ..vulcanus_mining import EXPANSION, SURVEY

        return self.game.query(EXPANSION if expand else SURVEY)

    def vulcanus_receiver(self):
        """Survey the cargo pod's own surface without reusing Nauvis site coordinates."""
        from ..vulcanus_receiver import SURVEY

        return self.game.query(SURVEY)

    def parallel_cable(self, builder, obs, board, row):
        from ..parallel_cable import prepare

        return prepare(self.game, builder, obs, board, row)

    def parallel_density(self, builder, obs, board, row):
        from ..parallel_density import prepare

        return prepare(self.game, builder, obs, board, row)

    def parallel_foundation(self, builder, obs, board, row):
        from ..parallel_foundation import prepare

        return prepare(self.game, builder, obs, board, row)

    def parallel_green(self, builder, obs, board):
        from ..parallel_green import prepare

        return prepare(self.game, builder, obs, board)

    def parallel_lab(self, builder, obs, board, sources):
        from ..parallel_labs import prepare

        return prepare(self.game, builder, obs, board, sources)

    def parallel_circuits(self, builder, obs, red, board, *, wire=False, tail=False):
        from ..parallel_circuits import prepare

        return prepare(self.game, builder, obs, red, board, wire=wire, tail=tail)

    def gas_link(self, builder, obs, catalog):
        """Survey a powered transfer line between commissioned petroleum networks."""
        from ..gas_link import prepare

        return prepare(self.game, builder, obs, catalog, self.root)

    def refinery_extension(self, controller, obs):
        from ..parallel_refinery import prepare

        return prepare(controller, obs)

    def pumped_well(self, builder, obs, catalog):
        from ..pumped_well import prepare

        return prepare(self.game, builder, obs, catalog, self.root)

    def parallel_oil(self, builder, obs, catalog, *, fuel=False):
        from ..parallel_oil import prepare

        return prepare(self.game, builder, obs, catalog, self.root, fuel=fuel)

    def crude_link(self, builder, obs, catalog):
        """Survey a short connection between two commissioned crude headers."""
        from ..crude_link import prepare

        return prepare(self.game, builder, obs, catalog, self.root)

    def collector_site(self):
        """Survey the delivered hub and resume its reserved construction site across saves."""
        from ..core.deterministic_collector import OBSERVE

        return self.game.query(OBSERVE)

    def orbital_science_site(self):
        from ..core.deterministic_space_science import OBSERVE

        return self.game.query(OBSERVE)

    def crushing_site(self):
        from ..core.deterministic_crushing import OBSERVE

        return self.game.query(OBSERVE)

    def collection_site(self):
        from ..core.deterministic_collection import OBSERVE

        return self.game.query(OBSERVE)

    def crusher_site(self):
        from ..core.deterministic_collector import OBSERVE_CRUSHER

        return self.game.query(OBSERVE_CRUSHER)

    def solar_site(self):
        from ..core.deterministic_collector import OBSERVE_SOLAR

        return self.game.query(OBSERVE_SOLAR)

    # ----- loading ---------------------------------------------------------
    def _identity(self) -> tuple[object, tuple[int, int]]:
        reply = self.game.query(IDENTITY_LUA)
        if not isinstance(reply, dict) or not reply.get("ok"):
            raise SiteError(f"site identity query failed: {reply!r}")
        return reply["world_id"], (int(reply["x"]), int(reply["y"]))

    def _read_cache(self, world_id) -> bool:
        map_path = self.root / MAP_FILE
        plan_path = self.root / PLAN_FILE
        if not (map_path.exists() and plan_path.exists()):
            return False
        try:
            stored_map = json.loads(map_path.read_text(encoding="utf-8"))
            stored_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if stored_map.get("world_id") != world_id or stored_plan.get("world_id") != world_id:
            return False
        if stored_plan.get("half_size") != self.half_size:
            return False
        self._world = WorldMap.from_json(json.dumps(stored_map["map"]))
        self._plan = MasterPlan.from_dict(stored_plan["plan"])
        self.world_id = world_id
        if self._plan.floor is None and self.floor_blocks is not None:
            self._plan_floor_late()
        return True

    def _plan_floor_late(self) -> None:
        """Floor for a plan written before floors existed (or with another floor version).

        Built and allocated blocks are never moved: each becomes a fixed slot of its block; only
        blocks without an allocation get a slot on the land still free (board hardware marked).
        """
        self._release_stale(legacy_only=True, save=False)
        self.mark_board_hardware()
        try:
            warnings = self._plan.plan_floor(self._world, self.floor_blocks)
        finally:
            self._world.clear_plans(BOARD_HARDWARE_OWNER)
        self._plan.warnings = tuple(self._plan.warnings) + tuple(warnings)
        self.save()

    def _build(self, world_id, start: tuple[int, int]) -> None:
        h = self.half_size
        rect = Rect(start[0] - h, start[1] - h, start[0] + h, start[1] + h)
        world = self._surveyor(self.game, rect)
        self.surveys += 1
        self._plan = plan_site(world, start=start, config=self.config, floor_blocks=self.floor_blocks)
        self._world = world
        self.world_id = world_id
        self.save()

    def _ensure(self, world_id=None) -> None:
        if self._plan is not None and (world_id is None or world_id == self.world_id):
            return
        if world_id is not None and self._read_cache(world_id):
            return
        current, start = self._identity()
        if world_id is not None and current != world_id:
            raise SiteError(f"game reports world {current!r}, caller expected {world_id!r}")
        if self._read_cache(current):
            return
        self._build(current, start)

    def save(self) -> None:
        """Write both cache files (atomic replace each)."""
        self.root.mkdir(parents=True, exist_ok=True)
        map_payload = {"world_id": self.world_id, "map": json.loads(self._world.to_json())}
        plan_payload = {
            "world_id": self.world_id,
            "start": list(self._plan.start),
            "half_size": self.half_size,
            "plan": self._plan.to_dict(),
        }
        for name, payload in ((MAP_FILE, map_payload), (PLAN_FILE, plan_payload)):
            path = self.root / name
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            temporary.replace(path)

    # ----- reads -------------------------------------------------------------
    def world(self, world_id=None) -> WorldMap:
        """The surveyed map (with reservations) for ``world_id`` (None: the current world)."""
        self._ensure(world_id)
        return self._world

    def plan(self, world_id=None) -> MasterPlan:
        self._ensure(world_id)
        return self._plan

    def zone(self, name: str, world_id=None) -> Zone | None:
        return self.plan(world_id).zone(name)

    def corridor(self, name: str, world_id=None) -> Corridor | None:
        return self.plan(world_id).corridor(name)

    def refresh(self, rect: Rect, world_id=None) -> None:
        """Re-survey ``rect`` (widened to whole chunks); reservations are kept."""
        world = self.world(world_id)
        self._updater(world, self.game, rect)
        self.surveys += 1
        self.save()

    # ----- allocation --------------------------------------------------------
    def mark_board_hardware(self) -> int:
        """Mark other blocks' planned hardware outside their reserved areas as planned map tiles.

        The cached map only knows surveyed entities. A block registered on the
        board (``pcb-board.json``) may still be unbuilt, and its power bridge
        or routed belts leave its reserved area, so neither the survey nor a
        reserved-area check sees them; a new block could then be allocated on
        top of them. :meth:`allocate` and :meth:`allocate_candidates` call
        this first: stale marks (owner :data:`BOARD_HARDWARE_OWNER`) are
        dropped and every such entity of the current board is marked with
        :meth:`WorldMap.apply_plan`; the allocator treats ``plan`` tiles as
        occupied. The marks are removed again right after the allocation, so
        they are never saved and never block :meth:`extend`. A missing,
        unreadable or other-world board marks nothing. Returns the number of
        marked entities.
        """
        from ..board import external_hardware

        world = self._world
        world.clear_plans(BOARD_HARDWARE_OWNER)
        try:
            board = json.loads((self.root / BOARD_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        if not isinstance(board, dict) or board.get("world_id") != self.world_id:
            return 0
        blocks = board.get("blocks")
        if not isinstance(blocks, dict):
            return 0
        marked = 0
        for _name, e in external_hardware(blocks):
            try:
                world.apply_plan([e], owner=BOARD_HARDWARE_OWNER)
            except (KeyError, TypeError, ValueError):
                continue
            marked += 1
        return marked

    def allocation(self, name: str, world_id=None) -> Allocation | None:
        return next((a for a in self.plan(world_id).allocations if a.name == name), None)

    def allocate(
        self, kind: str, along: int, depth: int, *, name: str, returns_to_bus: bool = True, world_id=None
    ) -> Allocation:
        """Next free district block (see :meth:`MasterPlan.allocate`); persisted.

        An existing allocation of the same name is returned unchanged, so a
        repeated call after a restart does not hand out a second block.
        """
        existing = self.allocation(name, world_id)
        if existing is not None:
            return existing
        self.mark_board_hardware()
        try:
            allocation = self._plan.allocate(self._world, kind, along, depth, name=name, returns_to_bus=returns_to_bus)
        finally:
            self._world.clear_plans(BOARD_HARDWARE_OWNER)
        self.save()
        return allocation

    def allocate_candidates(
        self, kind: str, along: int, depth: int, *, name: str, count: int, returns_to_bus: bool = True, world_id=None
    ) -> list[Allocation]:
        """Up to ``count`` distinct blocks ``<name>#<i>`` in allocator order.

        Earlier unused candidates of the same name are released first. The
        caller keeps one with :meth:`keep_only` (or releases all).
        """
        self.release_prefix(name + "#", world_id)
        self.mark_board_hardware()
        found = []
        try:
            for index in range(count):
                try:
                    found.append(
                        self._plan.allocate(
                            self._world,
                            kind,
                            along,
                            depth,
                            name=f"{name}#{index}",
                            returns_to_bus=returns_to_bus,
                            settled=False,
                        )
                    )
                except SiteError:
                    break
        finally:
            self._world.clear_plans(BOARD_HARDWARE_OWNER)
        self.save()
        return found

    def keep_only(self, prefix: str, keep: str | None, world_id=None) -> None:
        """Release every allocation starting with ``prefix`` except ``keep``, which is settled."""
        self.release_prefix(prefix, world_id, keep=keep)
        if keep is not None and self.allocation(keep, world_id) is not None:
            if self._plan.settle(keep).settled is True:
                self.save()

    # ----- unused candidates ---------------------------------------------------
    def release_unsettled(self) -> list[str]:
        """Release candidate blocks nobody chose (``Allocation.settled`` False; see :meth:`_release_stale`).

        Called after every job step (``StarterExecutors.step``): a controller allocates its
        candidates and settles one within the same step, so a candidate still unsettled after the
        step was left behind by a failure path or an exception (eval-1575138435: six
        ``advanced_circuit_production#0..5`` filled the rest of the bus). Does nothing before the
        plan is loaded. Returns the released names.
        """
        if self._plan is None or self._world is None:
            return []
        return self._release_stale(legacy_only=False, save=True)

    def _release_stale(self, *, legacy_only: bool, save: bool) -> list[str]:
        """Release stale candidates: ``settled`` False (unless ``legacy_only``), or ``settled`` None
        (a plan written before the flag) when two or more ``<name>#<i>`` siblings remain (a settled
        group keeps exactly one). Never a block whose land holds a registered board block or whose
        name any runtime state file mentions (a chosen block whose settle was missed)."""
        plan = self._plan
        groups: dict[str, list] = {}
        for a in plan.allocations:
            if "#" in a.name:
                groups.setdefault(a.name.rsplit("#", 1)[0], []).append(a)
        stale = []
        for members in groups.values():
            for a in members:
                if a.settled is False and not legacy_only:
                    stale.append(a)
                elif a.settled is None and len(members) >= 2:
                    stale.append(a)
        if not stale:
            return []
        protected = self._referenced({a.name for a in stale}) | self._on_board_blocks(stale)
        released = []
        for a in stale:
            if a.name in protected:
                continue
            plan.release(self._world, a.name)
            released.append(a.name)
        if released and save:
            self.save()
        return released

    def _referenced(self, names: set[str]) -> set[str]:
        """Names that occur in a runtime JSON file other than the site plan/map (controller states)."""
        found: set[str] = set()
        for path in sorted(self.root.glob("*.json")):
            if path.name in (MAP_FILE, PLAN_FILE) or len(found) == len(names):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            found |= {n for n in names if f'"{n}"' in text}
        return found

    def _on_board_blocks(self, allocations) -> set[str]:
        """Allocations whose rect overlaps a registered board block's ``reserved_area``."""
        try:
            board = json.loads((self.root / BOARD_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        if not isinstance(board, dict) or board.get("world_id") != self.world_id:
            return set()
        areas = []
        for block in (board.get("blocks") or {}).values():
            area = block.get("reserved_area") if isinstance(block, dict) else None
            try:
                (x0, y0), (x1, y1) = area
                areas.append((float(x0), float(y0), float(x1), float(y1)))
            except (TypeError, ValueError):
                continue
        hit = set()
        for a in allocations:
            r = a.rect
            if any(x0 < r.x1 and r.x0 < x1 and y0 < r.y1 and r.y0 < y1 for x0, y0, x1, y1 in areas):
                hit.add(a.name)
        return hit

    def release_prefix(self, prefix: str, world_id=None, keep: str | None = None) -> int:
        plan = self.plan(world_id)
        names = [a.name for a in plan.allocations if a.name.startswith(prefix) and a.name != keep]
        for name in names:
            plan.release(self._world, name)
        if names:
            self.save()
        return len(names)

    def release(self, name: str, world_id=None) -> Allocation:
        allocation = self.plan(world_id).release(self._world, name)
        self.save()
        return allocation

    def extend(self, name: str, extra_along: int, world_id=None) -> Allocation:
        allocation = self.plan(world_id).extend(self._world, name, extra_along)
        self.save()
        return allocation
