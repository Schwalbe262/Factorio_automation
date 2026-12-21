"""``StarterExecutors``: the controllers of one ``run`` command and the capability dispatch.

``__init__`` and the lazy ``_xxx()`` factories construct the controllers.
``step``/``proof``/``record_action`` run a shared prelude, then the handler
registered for the capability (``capability_registry``, ``handlers/``).
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from .capability_registry import get_handler, handler_for
from .core.deterministic_bootstrap import FUEL_WAIT
from .jobs import (
    CAPABILITIES,
    IDLE_RESEARCH_INTERVAL_TICKS,
    Ledger,
    _owns_research,
    _unresolved_world_effect,
    is_active,
)


def flow_proof(obs: dict, result: dict) -> dict | None:
    """Generic proof for a capability without its own: machine plates plus a verified flow of >= 1800 ticks."""
    produced = obs.get("production", {})
    if not all(produced.get(name, {}).get("produced", 0) > 0 for name in ("iron-plate", "copper-plate")):
        return None
    evidence = result.get("evidence", {})
    if evidence.get("flow_verified") and evidence.get("verification_ticks", 0) >= 1800:
        return {"tick": obs["tick"], **evidence}
    return None


class StarterExecutors:
    """Explicit temporary v1 executor reuse, with no v1 strategic supervisor."""

    def __init__(self, game, catalog):
        self.game, self.catalog = game, catalog
        from .construction_supply import V2Bootstrap
        from .power_layout import V2FactoryBuilder

        self.bootstrap = V2Bootstrap(game, catalog)
        self.builder = V2FactoryBuilder(game, self.bootstrap, catalog)
        from .mining import StarterCapacity
        from .research import StarterResearch

        self.capacity = StarterCapacity(game, self.bootstrap)
        self.research = StarterResearch(game, self.bootstrap, catalog)
        from .power_layout import RegularizePower

        self.power_layout = RegularizePower(game, self.builder)
        from .industry import BootstrapLogistics

        self.industry = BootstrapLogistics(game, self.bootstrap, self.builder, catalog)
        self.bootstrap_research_targets = {}
        from .electric_mining import ElectricCoal

        self.electric_coal = ElectricCoal(game, self.bootstrap, self.builder)
        from .site.service import SiteService

        # One map survey + master plan per runtime, shared by every site consumer.
        from .rocket_plan import site_config

        # A new site plan reserves bus lanes for the rocket bill's shared items (rocket_plan.bus_lane_order)
        # and plans the floor: one slot per known block by production chain (floor_blocks, site.floorplan).
        from .floor_blocks import floor_blocks

        config = site_config(catalog)
        self.site = SiteService(game, config=config, floor_blocks=floor_blocks(catalog, config.lane_order))
        from .outposts import MiningOutposts

        self.outposts = MiningOutposts(game, self.bootstrap, self.builder, site=self.site)
        from .smelting import SmeltingDistrict

        self.smelting = SmeltingDistrict(game, self.bootstrap, self.builder, catalog, site=self.site)
        from .paired_smelting import PairedSmelting

        self.paired = PairedSmelting(game, self.builder, catalog, self.smelting)
        from .paired_mining import PairedMining

        self.paired_mining = PairedMining(game, self.bootstrap, self.builder, catalog, self.outposts, self.smelting)
        from .science import AutomaticScience

        self.science = AutomaticScience(game, self.builder, catalog, site=self.site)
        from .green_science import LogisticScience

        self.green = LogisticScience(game, self.builder, catalog, self.smelting, self.science, site=self.site)
        from .steam_expansion import SteamExpansion

        self.steam_expansion = SteamExpansion(game, self.builder, catalog, self.outposts, site=self.site)
        from .defense_perimeter import DefensePerimeter

        self.perimeter = DefensePerimeter(game, self.bootstrap, catalog)
        from .defense_repairs import DefenseRepairs

        self.defense_repairs = DefenseRepairs(game, self.bootstrap, self.perimeter)
        from .defense_hardening import DefenseHardening

        self.hardening = DefenseHardening(game, self.bootstrap, self.builder, catalog, self.perimeter)
        self.hardening.wall_repair = self.defense_repairs.wall_action
        from .bastion_maintenance import BastionMaintenance

        self.bastion_maintenance = BastionMaintenance(game, self.bootstrap, catalog, self.perimeter, self.hardening)
        self.nest_sweep = None
        self.piercing_ammo = None
        self.piercing_path = Path(game.cfg.runtime_dir) / "piercing-ammo.json"
        self.construction_mall = None
        self.radar_coverage = None
        self.construction_mall_path = Path(game.cfg.runtime_dir) / "construction-mall.json"
        self.bootstrap.construction_stock_source = self._construction_stock
        from .starter_retirement import StarterRetirement

        # Starter cells of a resource with a permanent source: no fuel, no rebuild, mined later.
        self.starter_retirement = StarterRetirement(game, self.bootstrap, self.builder)
        self.bootstrap.retirement = self.starter_retirement
        self.base_coal_recovery = None
        self.water_distribution = None
        from .radar_network import RadarNetwork

        self.radars = RadarNetwork(game, self.builder, catalog, self.perimeter)
        self.outposts.perimeter = self.perimeter
        from .planned_bus import PlannedBus

        # Fresh-map bus from the site plan; BusFactory below is the old development-map migration.
        self.planned_bus = PlannedBus(game, self.builder, catalog, self.smelting, site=self.site)
        from .bus_factory import BusFactory

        self.bus_factory = BusFactory(game, self.builder, catalog, self.smelting, self.science, self.green)
        from .bus_tap import BusTap
        from .machine_stock import MachineStock
        from .production_rows import ProductionRows

        self.production_rows = ProductionRows(
            game,
            self.builder,
            catalog,
            site=self.site,
            tap_factory=lambda: BusTap(
                game, self.builder, catalog, bus_factory=self.bus_factory, science=self.science, green=self.green
            ),
        )
        # Finished produce rows are construction stock; large hand crafts wait for them.
        self.bootstrap.machine_stock = MachineStock(self.production_rows)
        from .supply_cell import SupplyCell, chain_stock

        # Temporary hand-fed cell: a second machine stock source behind the produce rows.
        self.supply_cell = SupplyCell(
            game, self.bootstrap, self.builder, catalog, site=self.site, rows_stock=self.bootstrap.machine_stock
        )
        self.bootstrap.machine_stock = chain_stock(self.bootstrap.machine_stock, self.supply_cell.stock)
        self.bootstrap.cell_intermediates = self.supply_cell.intermediate_take
        from .inventory_storage import InventoryStorage

        self.storage = InventoryStorage(game, catalog)
        self.storage.keep_extra = self._rocket_claims  # silo / payload materials stay carried
        from .carried_surplus import CarriedSurplus

        # Carried fuel/ore beyond known demand goes into consumers, then storage chests (depots).
        self.carried_surplus = CarriedSurplus(catalog, storage=self.storage, retirement=self.starter_retirement)
        self.carried_surplus.steam = self.steam_expansion
        self.starter_retirement.surplus = self.carried_surplus
        self.bootstrap.fuel_depot = self.carried_surplus.depot_take
        from .power_coal_feed import hand_fed_wood_reserve
        from .wood_burner_feed import WoodBurnerFeed

        # Wood is burned in the power plant: hand-fed boiler first, then the wood feed chest (wood_burner_feed.py).
        self.wood_burner_feed = WoodBurnerFeed(game, self.builder, catalog, surplus=self.carried_surplus)
        self.carried_surplus.wood_feed = self.wood_burner_feed
        self.carried_surplus.reserve = lambda o, item: hand_fed_wood_reserve(self.builder, catalog, o, item)
        from .science_retirement import StartupScienceRetirement

        # Obsolete startup science cell: dismantled once the permanent row researches (obsolete.py).
        self.science_retirement = StartupScienceRetirement(game, catalog, self.storage)
        from .material_supply import DedicatedMaterials

        self.material_supply = DedicatedMaterials(
            game, self.builder, catalog, self.outposts, perimeter=self.perimeter, smelting=self.smelting
        )
        from .power_coal_tap import PowerCoalTap

        # Boiler coal from the coal patch trunk; the starter feed retires (mine_trunk rule).
        self.power_coal_tap = PowerCoalTap(game, self.builder, catalog, outposts=self.outposts, smelting=self.smelting)
        from .trunk_return_feed import TrunkReturnFeed

        # Surplus coal/ore back onto its patch trunk; its chest is the item's first surplus sink.
        self.trunk_return_feed = TrunkReturnFeed(
            game, self.builder, catalog, outposts=self.outposts, smelting=self.smelting, surplus=self.carried_surplus
        )
        self.carried_surplus.return_feeds = self.trunk_return_feed
        self.carried_surplus.root = Path(game.cfg.runtime_dir)
        self._remote = {}  # resource -> RemoteSmelting (remote_smelting), built on first use
        from .trunk_lane import TrunkLane

        self.trunk_lane = TrunkLane(game, self.builder, catalog, outposts=self.outposts, smelting=self.smelting)
        from .head_rework import FeedHeadRework

        # A built district bank's shared feed head replaced by the split head (head_rework.py).
        self.feed_head_rework = FeedHeadRework(game, self.builder, catalog, smelting=self.smelting)
        self.chemical_coal = DedicatedMaterials(
            game,
            self.builder,
            catalog,
            self.outposts,
            perimeter=self.perimeter,
            purpose="chemistry",
            smelting=self.smelting,
        )
        from .resource_reroute import SteamCoalReroute

        self.steam_coal_reroute = SteamCoalReroute(game, self.builder, catalog, self.steam_expansion, self.outposts)
        from .green_bus_reroute import GreenBusReroute

        self.green_bus_reroute = GreenBusReroute(
            game, self.builder, catalog, self.bus_factory, self.science, self.green, self.smelting
        )
        from .legacy_coal_cleanup import LegacyCoalCleanup

        self.legacy_coal_cleanup = LegacyCoalCleanup(
            game, self.bootstrap, self.builder, catalog, self.storage, self.steam_expansion, self.outposts
        )
        from .ore_transport_reroute import OreTransportReroute

        self.ore_transport_reroute = OreTransportReroute(
            game, self.builder, catalog, self.smelting, self.outposts, bus_factory=self.bus_factory, green=self.green
        )
        from .furnace_upgrade import FurnaceUpgrade

        self.furnace_upgrade = FurnaceUpgrade(
            game, self.builder, catalog, self.smelting, self.paired, outposts=self.outposts
        )
        from .industrial import IndustrialOperations

        self.industrial_operations = IndustrialOperations(
            game,
            self.builder,
            catalog,
            self.perimeter,
            bus_factory=self.bus_factory,
            science=self.science,
            green=self.green,
            site=self.site,
        )
        from .shared_coal_tap import SharedCoalTap

        self.steel_coal_supply = SharedCoalTap(
            game, self.builder, catalog, self.industrial_operations.brick, industrial=self.industrial_operations
        )
        from .oil_gathering import OilGathering

        self.oil_gathering = OilGathering(game, self.builder, catalog, self.perimeter)
        from .water_gathering import WaterGathering

        self.water = WaterGathering(game, self.builder, catalog, self.perimeter)
        from .petroleum import BasicPetroleum

        self.petroleum = BasicPetroleum(game, self.builder, catalog, self.perimeter, site=self.site)
        from .ammo_production import AmmoProduction

        self.ammo = AmmoProduction(
            game,
            self.builder,
            catalog,
            self.perimeter,
            bus_factory=self.bus_factory,
            science=self.science,
            green=self.green,
            rows=self.production_rows,
        )
        self.perimeter.ammo_source = self.ammo
        from .engine_production import EngineProduction

        self.engines = EngineProduction(
            game,
            self.builder,
            catalog,
            self.perimeter,
            bus_factory=self.bus_factory,
            science=self.science,
            green=self.green,
            steel=self.industrial_operations.steel,
            rows=self.production_rows,
        )
        from .defense_relocation import DefenseRelocation

        self.engines.relocation = DefenseRelocation(
            game, self.bootstrap, self.builder, catalog, self.perimeter, self.engines
        )
        from .chemical_production import ChemicalProduction

        self.chemicals = ChemicalProduction(game, self.builder, catalog, self.perimeter, site=self.site)
        from .gas_distribution import GasDistribution

        self.gas_distribution = GasDistribution(
            game, self.builder, catalog, self.perimeter, petroleum=self.petroleum, chemical=self.chemicals
        )
        self.infrastructure_repair = None
        self.registered_belt_repair = None
        self.steel_capacity = None
        self.engine_capacity = None
        from .advanced_circuits import AdvancedCircuitProduction

        self.advanced_circuits = AdvancedCircuitProduction(
            game,
            self.builder,
            catalog,
            self.perimeter,
            bus_factory=self.bus_factory,
            science=self.science,
            green=self.green,
            chemical=self.chemicals,
            site=self.site,
        )
        from .chemical_science import ChemicalScience

        self.blue = ChemicalScience(
            game,
            self.builder,
            catalog,
            self.perimeter,
            engine=self.engines,
            advanced=self.advanced_circuits,
            chemical=self.chemicals,
            science=self.science,
            green=self.green,
            bus_factory=self.bus_factory,
            site=self.site,
        )
        from .normal_research import NormalResearch

        self.normal_research = NormalResearch(game, catalog, self.science, self.green, blue=self.blue)
        ledger = Ledger(Path(game.cfg.runtime_dir)).data
        self.radar_auto_enabled = any(
            j["capability"] == "radar_network" and j["status"] == "succeeded" for j in ledger["jobs"].values()
        )
        self.mall_auto_enabled = any(
            j["capability"] == "construction_mall" and j["status"] == "succeeded" for j in ledger["jobs"].values()
        )
        self.registered_belt_autodetect = (
            any(
                j["capability"] == "advanced_circuit_production" and j["status"] == "succeeded"
                for j in ledger["jobs"].values()
            )
            and (Path(game.cfg.runtime_dir) / "advanced-circuits.json").exists()
        )
        self.infrastructure_autodetect = any(
            j["capability"] == "basic_petroleum" and j["status"] == "succeeded" for j in ledger["jobs"].values()
        ) and all(
            (Path(game.cfg.runtime_dir) / name).exists()
            for name in ("basic-petroleum.json", "pcb-board.json", "fluid-sources.json")
        )
        self.base_coal_autodetect = any(
            j["capability"] == "steam_expansion" and j["status"] == "succeeded" for j in ledger["jobs"].values()
        ) and all(
            (Path(game.cfg.runtime_dir) / name).exists()
            for name in ("factory-builder.json", "steam-coal-reroute.json", "mining-outposts.json")
        )
        self.industrial_mode = any(
            j["capability"] == "smelting_district" and j["status"] == "succeeded" for j in ledger["jobs"].values()
        )

    def _rocket_claims(self, obs):
        """``{item: units}`` an active rocket stage job collects (its ``evidence.needs``), for storage."""
        from .rocket_stages import STAGES

        claims: dict = {}
        for job in self._same_world_jobs(obs) or ():
            if job.get("capability") not in STAGES or not is_active(job):
                continue
            needs = (job.get("evidence") or {}).get("needs")
            for item, units in (needs or {}).items() if isinstance(needs, dict) else ():
                if isinstance(units, (int, float)) and not isinstance(units, bool):
                    claims[item] = max(claims.get(item, 0), int(units))
        return claims

    def _rocket_silo(self):
        """The ``rocket_silo`` controller (lazy: the catalog's silo is read on first use)."""
        if getattr(self, "rocket_silo", None) is None:
            from .rocket_stages import RocketSilo

            self.rocket_silo = RocketSilo(self.game, self.builder, self.bootstrap, self.catalog, site=self.site)
        return self.rocket_silo

    def _rocket_parts(self):
        if getattr(self, "rocket_parts", None) is None:
            from .rocket_feed import RocketParts

            self.rocket_parts = RocketParts(self.game, self.builder, self.bootstrap, self.catalog, self._rocket_silo())
        return self.rocket_parts

    def _rocket_launch(self):
        if getattr(self, "rocket_launch", None) is None:
            from .rocket_feed import RocketLaunch

            self.rocket_launch = RocketLaunch(self.game, self.bootstrap, self.catalog, self._rocket_silo())
        return self.rocket_launch

    def _piercing_factory(self):
        if self.piercing_ammo is None:
            from .piercing_ammo import PiercingAmmo

            self.piercing_ammo = PiercingAmmo(self.game, self.builder, self.catalog, self.perimeter)
        self.piercing_ammo.reserve_mine_iron = getattr(self, "reserve_mine_iron", False) is True
        return self.piercing_ammo

    def _bootstrap_research(self, parameters):
        from .industry import BootstrapLogistics, validate_bootstrap_research

        validate_bootstrap_research(parameters)
        name = parameters["technology"]
        if not hasattr(self, "bootstrap_research_targets"):
            self.bootstrap_research_targets = {}
        if name not in self.bootstrap_research_targets:
            self.bootstrap_research_targets[name] = BootstrapLogistics(
                self.game, self.bootstrap, self.builder, self.catalog, technology=name
            )
        return self.bootstrap_research_targets[name]

    def _next_bootstrap_target(self, obs):
        """The batch controller of the first unresearched finite bootstrap research step of the roadmap, or None."""
        from .industry import _red_only_fixed, bootstrap_technologies

        researched = obs.get("technologies", {})
        for technology in bootstrap_technologies():
            if researched.get(technology) or not _red_only_fixed(self.catalog, technology):
                continue
            if technology == "logistics":
                return self.industry
            return self._bootstrap_research({"technology": technology})
        return None

    def record_action(self, capability, obs, action, receipt, parameters=None):
        pipeline = getattr(self, "science_pipeline", None)
        if pipeline is not None:
            pipeline.record_action(action, receipt)
            if pipeline.target_controller is not None:
                self._adopt_science_target(pipeline.target_controller)
        handler = get_handler(capability)
        if handler is not None and handler.record_action is not None:
            handler.record_action(self, obs, action, receipt, parameters)

    def _component_reserve(self):
        if getattr(self, "components", None) is None:
            from .component_reserve import ComponentReserve

            self.components = ComponentReserve(self.game, self.bootstrap, self.catalog)
        return self.components

    def _adopt_science_target(self, controller):
        """Use the pipeline's freshly written next-batch controller from now on (no stale cached state)."""
        if controller.technology == "logistics":
            self.industry = controller
        else:
            if not hasattr(self, "bootstrap_research_targets"):
                self.bootstrap_research_targets = {}
            self.bootstrap_research_targets[controller.technology] = controller

    def _science_wait_action(self, obs, batch, result):
        """While a funded batch only waits, fund the next batch back to back (science_pipeline)."""
        if result.get("status") != "waiting" or result.get("type"):
            return result
        if not result.get("evidence", {}).get("autonomous_wait"):
            funded = getattr(batch, "funding_complete", None)
            if obs.get("research") != getattr(batch, "technology", None) or not callable(funded) or not funded(obs):
                return result
        from .science_pipeline import SciencePipeline

        if getattr(self, "science_pipeline", None) is None:
            self.science_pipeline = SciencePipeline(self.game, self.bootstrap, self.builder, self.catalog)
        action = self.science_pipeline.next_action(obs, batch)
        if action and self.science_pipeline.target_controller is not None:
            self._adopt_science_target(self.science_pipeline.target_controller)
        return action or result

    def _funded_startup_owner(self, obs):
        # Any finite red-only batch owns its running research; the state file
        # only exists after that batch passed native admission and was funded.
        from .industry import validate_bootstrap_research

        technology = obs.get("research")
        try:
            validate_bootstrap_research({"technology": technology})
        except ValueError:
            return None
        if technology == "logistics" or obs.get("technologies", {}).get(technology):
            return None
        root = getattr(getattr(getattr(self, "game", None), "cfg", None), "runtime_dir", None)
        if (
            not isinstance(root, (str, Path))
            or not (Path(root) / ("bootstrap-research-" + technology + ".json")).exists()
        ):
            return None
        batch = self._bootstrap_research({"technology": technology})
        allocated = batch.state.get("allocated_inputs", {})
        return batch if any(type(n) is int and n > 0 for n in allocated.values()) else None

    def _existing_startup_batch(self, parameters):
        if parameters.get("technology") != "electric-mining-drill":
            return None
        root = getattr(getattr(getattr(self, "game", None), "cfg", None), "runtime_dir", None)
        if not isinstance(root, (str, Path)):
            return None
        if not (Path(root) / "bootstrap-research-electric-mining-drill.json").exists():
            return None
        batch = self._bootstrap_research(parameters)
        # A real reserved batch, including an invalid binding, must be handled
        # by its owner rather than paying for a second research implementation.
        return batch if batch.state else None

    def _construction_factory(self):
        if self.construction_mall is None:
            from .construction_mall import ConstructionMall

            self.construction_mall = ConstructionMall(
                self.game,
                self.builder,
                self.catalog,
                self.perimeter,
                bus_factory=self.bus_factory,
                science=self.science,
                green=self.green,
                smelting=self.smelting,
            )
        return self.construction_mall

    def _construction_stock(self, obs, item, count):
        factory = getattr(self, "construction_mall", None)
        if factory is None:
            path = getattr(self, "construction_mall_path", None)
            if path is None or not path.exists():
                return None
            factory = self._construction_factory()
        return factory.ensure_stock(obs, item, count) if factory.has_stock_cell(item) else None

    def _coverage_factory(self):
        if getattr(self, "radar_coverage", None) is None:
            from .radar_coverage import RadarCoverage

            self.radar_coverage = RadarCoverage(
                self.game, self.builder, self.catalog, self.perimeter, radars=self.radars
            )
        return self.radar_coverage

    def _mall_pending(self):
        factory = getattr(self, "construction_mall", None)
        path = getattr(self, "construction_mall_path", None)
        if factory is None and path is not None and path.exists():
            factory = self._construction_factory()
        return tuple(getattr(factory, "pending_items", ())) if factory is not None else ()

    def _mall_queue_upkeep(self, obs, *, pending_only=False):
        pending = self._mall_pending()
        if not pending and (pending_only or not getattr(self, "mall_auto_enabled", False)):
            return None
        if obs.get("tick", 0) < getattr(self, "mall_retry_tick", 0):
            return getattr(self, "mall_diagnostic", None)
        factory = self._construction_factory()
        product = (
            pending[0]
            if pending
            else next(
                (
                    q
                    for q in ("underground-belt", "splitter", "assembling-machine-1", "inserter", "gun-turret")
                    if not factory.has_stock_cell(q)
                ),
                None,
            )
        )
        if product is None:
            return None
        result = factory.step(obs, {"product": product})
        self.mall_diagnostic = result if not result.get("type") else None
        if result.get("status") == "blocked":
            self.mall_retry_tick = obs.get("tick", 0) + 1800
        return None if result.get("status") == "succeeded" else result

    def _radar_upkeep(self, obs, *, active_only=False):
        factory = getattr(self, "radar_coverage", None)
        active = (
            factory is not None and bool(getattr(factory, "state", {})) and factory.state.get("phase") != "verified"
        )
        if active_only and not active:
            return None
        if not active and not getattr(self, "radar_auto_enabled", False):
            return None
        if obs.get("tick", 0) < getattr(self, "radar_retry_tick", 0):
            return getattr(self, "radar_diagnostic", None) if active else None
        factory = self._coverage_factory()
        result = factory.upkeep(obs)
        self.radar_diagnostic = result if not result.get("type") else None
        if not result.get("type"):
            self.radar_retry_tick = obs.get("tick", 0) + (
                1800 if result.get("status") in ("succeeded", "blocked") else 180
            )
            # A commissioned batch releases its board snapshot even when
            # visibility or another radar site is still outstanding.
            if active_only and factory.state.get("phase") == "verified":
                return None
        return None if result.get("status") == "succeeded" else result

    def _continue_background_construction(self, obs, capability):
        # A controller's board snapshot stays valid until that build completes.
        if capability in ("power", "starter", "research", "defense_perimeter", "steam_expansion", "electric_coal"):
            return None
        if self._mall_pending():
            return self._mall_queue_upkeep(obs, pending_only=True)
        # Recheck completed coverage as the factory grows. A rejected site
        # before construction (e.g. insufficient power) must leave jobs free
        # to build the missing infrastructure.
        if getattr(self, "radar_auto_enabled", False):
            factory = self._coverage_factory()
            if factory.state.get("phase") == "verified":
                result = self._radar_upkeep(obs)
                if factory.state.get("phase") == "verified":
                    return None
                return result
        return self._radar_upkeep(obs, active_only=True)

    def _coal_recovery(self):
        if self.base_coal_recovery is None:
            from .base_coal_recovery import BaseCoalRecovery

            self.base_coal_recovery = BaseCoalRecovery(
                self.game,
                self.builder,
                self.catalog,
                self.perimeter,
                steam=self.steam_expansion,
                outposts=self.outposts,
                reroute=self.steam_coal_reroute,
            )
        return self.base_coal_recovery

    def _water_distribution(self):
        if self.water_distribution is None:
            from .water_distribution import WaterDistribution

            self.water_distribution = WaterDistribution(
                self.game, self.builder, self.catalog, self.perimeter, water=self.water, site=self.site
            )
        return self.water_distribution

    # ----- late fluid blocks (rocket tail): lazy, one instance per profile -----------------
    def _fluid_cache(self) -> dict:
        if not hasattr(self, "_fluid_instances"):
            self._fluid_instances = {}
        return self._fluid_instances

    def _oil_source(self, source_key: str | None):
        """``OilGathering`` for the canonical crude source or a namespaced one (``advanced-crude``)."""
        if not source_key or source_key == "crude-oil":
            return self.oil_gathering
        cache = self._fluid_cache()
        if ("oil", source_key) not in cache:
            from .oil_gathering import OilGathering

            cache["oil", source_key] = OilGathering(
                self.game, self.builder, self.catalog, self.perimeter, source_key=source_key
            )
        return cache["oil", source_key]

    def remote_smelting(self, resource):
        """``RemoteSmelting`` of ``resource``'s plate (one block per ore, ``remote-smelting-<ore>.json``)."""
        if resource not in self._remote:
            from .remote_smelting import RemoteSmelting

            self._remote[resource] = RemoteSmelting(
                self.game, self.builder, self.catalog, site=self.site, outposts=self.outposts, resource=resource
            )
        return self._remote[resource]

    def bus_lane(self, item):
        """``BusLane`` of ``item`` (one lane per item, ``bus-lane-<item>.json``)."""
        cache = self.__dict__.setdefault("_bus_lanes", {})
        if item not in cache:
            from .bus_lane import BusLane

            cache[item] = BusLane(self.game, self.builder, self.catalog, outposts=self.outposts, item=item)
        return cache[item]

    def _steam_stage(self, parameters):
        """``SteamExpansion`` of a power growth stage (``power_growth.stage_of``; stage 1 is ``steam_expansion``)."""
        from .power_growth import stage_of

        stage = stage_of(parameters)
        if stage == 1:
            return self.steam_expansion
        cache = self._fluid_cache()
        if ("steam", stage) not in cache:
            from .steam_expansion import SteamExpansion

            cache["steam", stage] = SteamExpansion(
                self.game, self.builder, self.catalog, self.outposts, site=self.site, stage=stage
            )
        return cache["steam", stage]

    def _water_source(self, source_key: str | None):
        """``WaterGathering`` for the canonical intake or a namespaced one (``advanced-water``, ``acid-water``)."""
        if not source_key or source_key == "water":
            return self.water
        cache = self._fluid_cache()
        if ("water", source_key) not in cache:
            from .water_gathering import WaterGathering

            cache["water", source_key] = WaterGathering(
                self.game, self.builder, self.catalog, self.perimeter, source_key=source_key
            )
        return cache["water", source_key]

    def _advanced_petroleum(self):
        cache = self._fluid_cache()
        if "advanced_petroleum" not in cache:
            from .advanced_petroleum import AdvancedPetroleum

            cache["advanced_petroleum"] = AdvancedPetroleum(
                self.game, self.builder, self.catalog, self.perimeter, site=getattr(self, "site", None)
            )
        return cache["advanced_petroleum"]

    def _fluid_products(self):
        cache = self._fluid_cache()
        if "fluid_products" not in cache:
            from .fluid_products import FluidProducts

            cache["fluid_products"] = FluidProducts(
                self.game,
                self.builder,
                self.catalog,
                self.perimeter,
                bus_factory=self.bus_factory,
                science=self.science,
                green=self.green,
                site=getattr(self, "site", None),
            )
        return cache["fluid_products"]

    def _fluid_distribution(self, parameters: dict):
        cache = self._fluid_cache()
        key = ("distribution", parameters["source_key"], tuple(parameters["aliases"]))
        if key not in cache:
            from .fluid_distribution import FluidDistribution

            cache[key] = FluidDistribution(
                self.game,
                self.builder,
                self.catalog,
                self.perimeter,
                source_key=parameters["source_key"],
                aliases=tuple(parameters["aliases"]),
            )
        return cache[key]

    def _critical_coal_upkeep(self, obs):
        if obs.get("tick", 0) < getattr(self, "coal_retry_tick", 0):
            return getattr(self, "coal_retry_diagnostic", None)
        factory = getattr(self, "base_coal_recovery", None)
        if factory is None:
            if not getattr(self, "base_coal_autodetect", False):
                return None
            factory = self._coal_recovery()
        if not factory.state:
            diagnostic = factory.depletion_diagnostic(obs)
            if not diagnostic.get("ok") or not diagnostic.get("depleted"):
                return None
        result = factory.step(obs)
        if result.get("status") == "blocked":
            self.coal_retry_tick = obs["tick"] + 1800
            self.coal_retry_diagnostic = result
        return None if result.get("status") == "succeeded" else result

    def _steel_capacity(self):
        if self.steel_capacity is None:
            from .steel_capacity import SteelCapacity

            self.steel_capacity = SteelCapacity(
                self.game,
                self.builder,
                self.catalog,
                self.perimeter,
                steel=self.industrial_operations.steel,
                industrial=self.industrial_operations,
            )
        return self.steel_capacity

    def _engine_capacity(self):
        if self.engine_capacity is None:
            from .engine_capacity import EngineCapacity

            self.engine_capacity = EngineCapacity(
                self.game, self.builder, self.catalog, self.perimeter, engine=self.engines
            )
        return self.engine_capacity

    def _piercing_upkeep(self, obs):
        factory = getattr(self, "piercing_ammo", None)
        if factory is None:
            path = getattr(self, "piercing_path", None)
            if path is None or not path.exists():
                return None
            factory = self._piercing_factory()
        return factory.upkeep(obs) if getattr(factory, "commissioned", False) else None

    def _red_ammo_upkeep(self, obs):
        path = getattr(self, "piercing_path", None)
        if path is None or not path.exists() or obs.get("tick", 0) < getattr(self, "next_red_tick", 0):
            return None
        factory = self._piercing_factory()
        if not factory.commissioned:
            return None
        from .defense_ammo_policy import DefenseAmmoPolicy

        # Let science courier actions run between optional ammunition topoffs
        # even when a large factory goes six seconds between observations.
        self.next_red_tick = obs["tick"] + (900 if obs.get("research") == "rocket-silo" else 120)
        policy = DefenseAmmoPolicy(self.game, self.catalog, self.perimeter, factory)
        upgrade = policy.step(obs)
        if upgrade and upgrade.get("type"):
            return upgrade
        if upgrade and upgrade.get("status") == "blocked":
            self.ammo_diagnostic = upgrade
            return None
        supply = factory.upkeep(obs)
        return supply if supply and supply.get("type") else None

    def _infrastructure_upkeep(self, obs):
        """Survey registered pipes without making a failed survey stop defenses."""
        if obs.get("tick", 0) < getattr(self, "infrastructure_retry_tick", 0):
            return None
        factory = getattr(self, "infrastructure_repair", None)
        if factory is None:
            if not getattr(self, "infrastructure_autodetect", False):
                return None
            from .infrastructure_repair import InfrastructureRepair

            factory = self.infrastructure_repair = InfrastructureRepair(
                self.game, self.builder, self.catalog, petroleum=self.petroleum, gas=self.gas_distribution
            )
        result = factory.step(obs)
        self.infrastructure_diagnostic = factory.last_diagnostic
        if result and result.get("type"):
            return result
        # Material waits retry promptly; quiet or rejected surveys stay bounded.
        delay = (
            180
            if (factory.last_diagnostic or {}).get("reason") == "normally prepay registered pipe replacements"
            else 1800
        )
        self.infrastructure_retry_tick = obs.get("tick", 0) + delay
        return None

    def _registered_belt_upkeep(self, obs, *, require_loss=False):
        if obs.get("tick", 0) < getattr(self, "belt_repair_retry_tick", 0):
            return None
        factory = getattr(self, "registered_belt_repair", None)
        if factory is None:
            if not getattr(self, "registered_belt_autodetect", False):
                return None
            from .registered_belt_repair import RegisteredBeltRepair

            factory = self.registered_belt_repair = RegisteredBeltRepair(
                self.game, self.builder, self.catalog, advanced=self.advanced_circuits, blue=getattr(self, "blue", None)
            )
        if require_loss and not factory.science_loss(obs):
            return None
        result = factory.step(obs)
        self.belt_repair_diagnostic = factory.last_diagnostic
        if result and result.get("type"):
            return result
        delay = (
            180
            if (factory.last_diagnostic or {}).get("reason") == "normally fund registered belt replacements"
            else 1800
        )
        self.belt_repair_retry_tick = obs.get("tick", 0) + delay
        return None

    def starter_observation(self, obs):
        return {
            **obs,
            "entities": [
                e
                for e in obs.get("entities", [])
                if not self.builder.owns_automated_burner(e)
                and not self.smelting.owns_furnace(e, obs)
                and not (getattr(self, "paired", None) and self.paired.owns_furnace(e, obs))
                and not (getattr(self, "paired_mining", None) and self.paired_mining.retires_legacy(e, obs))
                and not (getattr(self, "legacy_coal_cleanup", None) and self.legacy_coal_cleanup.retires_legacy(e, obs))
                and not (getattr(self, "steam_expansion", None) and self.steam_expansion.owns_burner(e, obs))
            ],
        }

    def _defense_with_fuel(self, obs, result):
        if result and not result.get("type") and result.get("status") == "waiting":
            fuel = self.bootstrap.maintain_fuel(self.starter_observation(obs))
            if fuel and fuel.get("type"):
                return fuel
            if result.get("reason") in (
                "waiting for drill-fed iron-plate production",
                "waiting for normally assembled factory magazines",
            ):
                # Defense consumes the very iron whose furnaces are stopped.
                from .iron_recovery import refuel, repair_feed

                return refuel(self, obs) or repair_feed(self, obs) or result
        return result

    def _same_world_jobs(self, obs):
        """Persisted jobs of the observed world, or None when no matching ledger is readable."""
        game = getattr(self, "game", None)
        if game is None:
            return None
        path = Path(game.cfg.runtime_dir) / "jobs.json"
        if not path.exists():
            return None
        ledger = json.loads(path.read_text(encoding="utf-8"))
        if ledger.get("schema_version") != 2 or ledger.get("world_id") != obs.get("world_id"):
            return None
        return [job for job in ledger.get("jobs", {}).values() if job.get("world_id") == obs["world_id"]]

    def idle_action(self, obs):
        """Use a pass in which no job acted: burner fuel upkeep first, then lab research.

        Fuel upkeep returns the ordinary batched take/insert action from
        ``bootstrap.maintain_fuel``. The rest keeps the native research queue filled:

        None while any job has an unresolved world effect, an active bootstrap
        job owns research (a research-owning capability other than ``research``),
        a funded bootstrap batch runs its technology, within
        IDLE_RESEARCH_INTERVAL_TICKS of the previous attempt, without a proven
        automatic lab science supply, or when the queue is full or already
        holds every planned technology. Otherwise one ``research_queue`` action
        writes ``research_queue_plan`` (roadmap, then preferences, then cheapest).
        """
        jobs = self._same_world_jobs(obs)
        if jobs is None or _unresolved_world_effect(jobs):
            return None
        # Burner fuel first. Research jobs deliberately skip starter upkeep, so
        # while only they are active nobody fuelled the iron cells and a machine
        # science batch waited for plates until it stalled (live, seed 397906970).
        bootstrap = getattr(self, "bootstrap", None)
        from .power_coal_feed import boiler_upkeep  # hand-fed boiler first (power_coal_feed.py)

        boiler = boiler_upkeep(self, obs)
        if isinstance(boiler, dict) and boiler.get("type"):
            return boiler
        surplus = getattr(self, "carried_surplus", None)
        disposal = surplus.step(obs, idle=True) if surplus is not None else None
        if disposal:
            return disposal
        if bootstrap is not None:
            fuel = bootstrap.maintain_fuel(self.starter_observation(obs))
            if isinstance(fuel, dict) and fuel.get("type"):
                return fuel
        cell = getattr(self, "supply_cell", None)
        feed = cell.idle_feed(obs) if cell is not None else None
        if isinstance(feed, dict) and feed.get("type"):
            return feed
        # Bootstrap batches own the lab one hand-funded technology at a time;
        # the native queue is filled only beside ordinary ``research`` jobs.
        if any(
            is_active(job) and _owns_research(job.get("capability")) and job.get("capability") != "research"
            for job in jobs
        ):
            return None
        last = getattr(self, "idle_research_tick", None)
        if last is not None and 0 <= obs["tick"] - last < IDLE_RESEARCH_INTERVAL_TICKS:
            return None
        self.idle_research_tick = obs["tick"]
        if obs.get("research") and self._funded_startup_owner(obs) is not None:
            return None
        from .research_queue import queue_action

        plan = self.research_queue_plan(obs, jobs=jobs)
        return queue_action(obs, plan, reason="keep the native research queue filled") if plan else None

    def _last_silo_prerequisite(self, obs, name):
        silo = self.catalog.technologies.get("rocket-silo", {})
        done = obs.get("technologies") or {}
        return not done.get("rocket-silo") and {p for p in silo.get("prerequisites", []) if not done.get(p)} == {name}

    @staticmethod
    def _iron_outpost(capability, parameters):
        return capability == "mining_outpost" and (parameters or {}).get("resource") == "iron-ore"

    def research_turn(self, obs, jobs, order):
        """Give unqueued or completed research a turn even during continuous maintenance."""
        from .research_queue import native_queue

        from .science_engine_supply import uses_pack

        # A drill batch needs several trips. Spending each haul on steel between
        # trips can exhaust the last iron on the map before a new mine starts.
        banks = (getattr(getattr(self, "outposts", None), "state", {}) or {}).get("banks", [])
        remote = [
            bank
            for bank in banks
            if bank.get("consumer_connection")
            and bank["plan"].get("resource") == "iron-ore"
            and bank["plan"].get("other_patch")
        ]
        mines = [k for k in order if self._iron_outpost(jobs[k]["capability"], jobs[k].get("parameters"))]
        expanding = bool(mines) and any(not bank.get("ready") for bank in remote)
        if mines and not expanding and obs["tick"] % 10800 < 3600:
            # A local extension keeps its original bank marked ready. Protect
            # its drill purchases for one minute in three while labs keep running.
            from .outposts import missing_iron_extension_drills

            expanding = any(missing_iron_extension_drills(obs, bank) for bank in banks)
        self.reserve_mine_iron = expanding
        if self.reserve_mine_iron and uses_pack(self, obs) and obs["tick"] % 10800 >= 3600:
            # Once a proven remote mine is producing, reserve one minute in
            # three for growing it. Keep science and processing units supplied.
            working = {
                (e["position"]["x"], e["position"]["y"])
                for e in obs.get("entities", ())
                if e["name"] == "electric-mining-drill" and e.get("status_name") == "working"
            }
            if any(
                (spec["position"]["x"], spec["position"]["y"]) in working
                for bank in remote
                if bank.get("ready")
                for spec in bank["plan"]["entities"]
                if spec["name"] == "electric-mining-drill"
            ):
                self.reserve_mine_iron = False
        owners = [k for k in order if _owns_research(jobs[k]["capability"])]
        # A busy silo can consume every pass before the first survey of its
        # replacement mine. Alternate by observation tick across slice restarts.
        if mines and not owners and jobs[order[0]]["capability"] in ("produce", "rocket_silo", "rocket_parts"):
            from .outposts import depleted_drill_majority

            silo = [k for k in order if jobs[k]["capability"] in ("rocket_silo", "rocket_parts")]
            mine = mines[0]
            if (
                silo
                and (jobs[mine].get("last_tick") or 0) < max(jobs[k].get("last_tick") or 0 for k in [order[0], *silo])
                and not any(jobs[k]["capability"] in ("nest_sweep", "defense_perimeter") for k in order)
                and not _unresolved_world_effect(jobs.values())
                and (
                    expanding
                    or depleted_drill_majority(
                        obs,
                        [b for b in banks if b.get("ready") and b["plan"].get("resource") == "iron-ore"],
                    )
                )
            ):
                return mine
        # Pack deliveries can consume every turn through all three upgrades.
        # Interleave the shipyard while leaving sweep and material guards intact.
        if len(owners) == 1 and jobs[owners[0]]["capability"] == "freighter_weapons":
            route = next((k for k in order if jobs[k]["capability"] == "freighter_route"), None)
            if (
                route
                and order[0] in (route, owners[0])
                and not any(jobs[k]["capability"] in ("nest_sweep", "defense_perimeter") for k in order)
                and not _unresolved_world_effect(jobs.values())
            ):
                turns = jobs[route]["actions"] + jobs[owners[0]]["actions"]
                return route if turns % 3 == 0 else owners[0]
        # Once cargo lands, platform construction consumes only orbital stock.
        # Finish the bounded orders before a long terrestrial site search.
        if not owners and not any(jobs[k]["capability"] in ("nest_sweep", "defense_perimeter") for k in order):
            drive = next((k for k in order if jobs[k]["capability"] in ("freighter_drive", "freighter_intake")), None)
            if drive and drive != order[0] and not _unresolved_world_effect(jobs.values()):
                if jobs[drive]["capability"] == "freighter_intake":
                    from .freighter_intake import SURVEY
                else:
                    from .freighter_drive import SURVEY

                offer = self.game.query(SURVEY)
                if offer.get("ok") and offer.get("status") in ("ready", "succeeded"):
                    return drive
        # Long mine corridors and late science both need many consecutive
        # actions. Alternate first refusal across slices, retaining slack guards.
        if (
            len(owners) == 1
            and jobs[owners[0]]["capability"] == "utility_science"
            and obs.get("research") == "research-speed-6"
            and not any(jobs[k]["capability"] in ("nest_sweep", "defense_perimeter") for k in order)
            and not _unresolved_world_effect(jobs.values())
        ):
            outposts = [k for k in order if jobs[k]["capability"] == "mining_outpost"]
            if outposts and order[0] in (owners[0], outposts[0]):
                turns = sum(jobs[k]["actions"] for k in owners + outposts)
                return outposts[0] if turns % 2 else owners[0]
        # Continuous pack deliveries otherwise starve even cost-free clearing.
        # Count both jobs across slices. Priority changes neither slack claims nor guards.
        if (
            expanding
            and len(owners) == 1
            and jobs[owners[0]]["capability"] == "production_science"
            and not any(jobs[k]["capability"] == "nest_sweep" for k in order)
            and not _unresolved_world_effect(jobs.values())
            and (jobs[owners[0]]["actions"] + jobs[mines[0]]["actions"]) % 3 == 2
        ):
            return mines[0]
        if len(owners) != 1 or jobs[owners[0]]["capability"] != "research":
            return None
        name = jobs[owners[0]]["parameters"].get("technology")
        queue = native_queue(obs)
        if not name or (name in queue and ("rocket-silo" in queue or not self._last_silo_prerequisite(obs, name))):
            return None
        if obs["tick"] < getattr(self, "next_queue_turn", 0) or _unresolved_world_effect(jobs.values()):
            return None
        if any(jobs[k]["capability"] == "nest_sweep" for k in order) or self._funded_startup_owner(obs):
            return None
        self.next_queue_turn = obs["tick"] + IDLE_RESEARCH_INTERVAL_TICKS
        self.queue_turn = (obs["tick"], name)
        return owners[0]

    def research_queue_plan(self, obs, *, first=None, jobs=None):
        """``research_queue.plan_queue`` steered by the roadmap; ``first`` leads the wanted technologies.

        Empty without a proven automatic lab supply (bootstrap phase).
        """
        supplied = self.normal_research.supplied_packs(obs)
        if not supplied:
            return []
        from . import progression, research_policy
        from .research_queue import plan_queue

        if jobs is None:
            jobs = self._same_world_jobs(obs) or []
        wanted = progression.roadmap_wanted_technologies(jobs, obs.get("technologies") or {})
        # The static roadmap ends at blue. Include the generated launch and
        # orbital steps before optional upgrades consume the available packs.
        if (obs.get("technologies") or {}).get("chemical-science-pack") and "rocket-silo" in self.catalog.technologies:
            from .rocket_plan import receipt

            tail = obs.get("rocket_plan")
            if tail is None:
                try:
                    tail = receipt(self.catalog, obs, capabilities=CAPABILITIES)
                except (AttributeError, KeyError, TypeError, ValueError):
                    # A partial catalog can still support ordinary research.
                    tail = {}
            wanted.extend(
                step.parameters["technology"]
                for step in progression.tail_steps({"rocket_plan": tail})
                if step.capability == "research" and isinstance(step.parameters.get("technology"), str)
            )
        if first:
            wanted = [first] + [name for name in wanted if name != first]
            if self._last_silo_prerequisite(obs, first):
                wanted = [first, "rocket-silo"] + [n for n in wanted if n not in (first, "rocket-silo")]
        return plan_queue(
            self.catalog,
            obs,
            wanted_recipes=progression.roadmap_wanted_recipes(jobs, CAPABILITIES),
            wanted_technologies=[name for name in wanted if name in self.catalog.technologies],
            preferences=research_policy.legacy_upgrade_preferences(),
            supplied_packs=supplied,
        )

    def _restore_steam(self, obs, jobs):
        """Replace missing paid plant components only while their original footprint is still registered."""
        stages = [
            j["parameters"] for j in jobs if j.get("capability") == "steam_expansion" and j.get("status") == "succeeded"
        ]
        commissioned = any(j.get("capability") == "power" and j.get("status") == "succeeded" for j in jobs)
        if not stages and not commissioned:
            return None
        live = {(e["position"]["x"], e["position"]["y"]) for e in obs["entities"]}
        missing = []
        # Every later bank may share the original intake. The builder owns its
        # verified plan independently of the expansion blocks on the board.
        if commissioned:
            base = self.builder.state
            if (
                base.get("world_id") == obs["world_id"]
                and base.get("catalog_fingerprint") == self.catalog.fingerprint
                and base.get("power_verified_once") is True
            ):
                for e in base.get("power_plan", {}).get("entities", []):
                    if e["name"] == "offshore-pump" and (e["position"]["x"], e["position"]["y"]) not in live:
                        missing.append(e)
        for params in stages:
            plant = self._steam_stage(params)
            state = plant.state
            if (
                state.get("world_id") != obs["world_id"]
                or state.get("catalog_fingerprint") != self.catalog.fingerprint
                or state.get("coal_source") != "trunk_tap"
            ):
                continue
            entities = state["plan"]["entities"]
            lost = [e for e in entities if (e["position"]["x"], e["position"]["y"]) not in live]
            if not lost:
                continue
            path = plant.path.parent / "pcb-board.json"
            if not path.exists():
                continue
            board = json.loads(path.read_text(encoding="utf-8"))
            if (
                board.get("world_id") != obs["world_id"]
                or board.get("catalog_fingerprint") != self.catalog.fingerprint
                or board["blocks"].get(plant.block, {}).get("entities") != entities
            ):
                continue
            missing.extend(lost)
        if missing:
            # Rejoin separated networks before asking the mall for parts.
            missing.sort(key=lambda e: e["name"] != "small-electric-pole")
            action = self.builder.ensure_plan(obs, {"ok": True, "entities": missing})
            if action.get("type"):
                return action
        return None

    def _restore_district(self, obs, jobs):
        """Use the current board, excluding unbuilt growth slots and superseded routes."""
        completed = {j["capability"] for j in jobs if j.get("status") == "succeeded"}
        if "smelting_district" not in completed:
            return None
        path = Path(self.game.cfg.runtime_dir) / "pcb-board.json"
        if not path.exists():
            return None
        board = json.loads(path.read_text(encoding="utf-8"))
        if board.get("world_id") != obs["world_id"] or board.get("catalog_fingerprint") != self.catalog.fingerprint:
            return None
        names = ["smelting_district"]
        if "basic_petroleum" in completed:
            names.append("basic_petroleum")
        for job in jobs:
            if job.get("status") == "succeeded" and job.get("capability") == "bus_lane":
                item = job.get("parameters", {}).get("item")
                if item and ":" not in item:
                    names.append("bus_lane:" + item)
        live = {(e["position"]["x"], e["position"]["y"]) for e in obs["entities"]}
        if "automation_science" in completed:
            from .science_growth import build_plan

            state = self.science.state
            if (
                state.get("world_id") == obs["world_id"]
                and state.get("catalog_fingerprint") == self.catalog.fingerprint
            ):
                # The original lab power links can run outside the board block.
                # Restore only poles in the paid stage, never its growth slots.
                poles = [
                    e
                    for e in build_plan(state)["entities"]
                    if e["name"] == "small-electric-pole" and (e["position"]["x"], e["position"]["y"]) not in live
                ]
                if poles:
                    action = self.builder.ensure_plan(obs, {"ok": True, "entities": poles})
                    if action.get("type"):
                        return action
        if "logistic_science" in completed:
            from .planned_tap import released_tiles
            from .transport import xy

            green = self.green.state
            plan = board["blocks"].get("logistic_science", {})
            if (
                green.get("phase") == "verified"
                and green.get("published")
                and green.get("world_id") == obs["world_id"]
                and green.get("catalog_fingerprint") == self.catalog.fingerprint
                and plan.get("ok")
                and plan.get("clearance_world_id") == obs["world_id"]
                and green.get("plan") == plan
            ):
                # A later bus splitter owns its released tiles even when it too is lost.
                released = released_tiles(path.parent, obs["world_id"], include_pending=True)
                actual = {(e["name"], *xy(e)): e for e in obs["entities"]}
                repairs = []
                for e in plan["entities"]:
                    if e["name"] == "transport-belt" and xy(e) in released:
                        continue
                    current = actual.get((e["name"], *xy(e)))
                    if xy(e) not in live or (current and e.get("recipe") and not current.get("recipe")):
                        repairs.append(e)
                if repairs:
                    action = self.builder.ensure_plan(obs, {"ok": True, "entities": repairs})
                    if action.get("type"):
                        return action
        for name in names:
            plan = board["blocks"].get(name, {})
            if not plan.get("ok") or plan.get("clearance_world_id") != obs["world_id"]:
                continue
            missing = [e for e in plan["entities"] if (e["position"]["x"], e["position"]["y"]) not in live]
            if missing and name.startswith("bus_lane:"):
                from .bus_lane import route_tap_tiles
                from .planned_tap import released_tiles
                from .transport import xy

                released = released_tiles(path.parent, obs["world_id"], include_pending=True)
                released.update(route_tap_tiles(path.parent, obs["world_id"]))
                missing = [e for e in missing if e["name"] != "transport-belt" or xy(e) not in released]
            if missing:
                action = self.builder.ensure_plan(obs, {"ok": True, "entities": missing})
                if action.get("type"):
                    return action
        return None

    def _approved_initial_defense(self, obs, *, maintain_armed=False):
        """Finish an already requested perimeter; never invent a defense job."""
        perimeter = getattr(self, "perimeter", None)
        if perimeter is None:
            return None
        adaptive = bool(getattr(perimeter, "adaptive_enabled", False))
        armed = getattr(perimeter, "state", {}).get("phase") == "armed"
        if armed and not maintain_armed and not adaptive:
            return None
        if not all(obs.get("enabled_recipes", {}).get(name) for name in ("gun-turret", "firearm-magazine")):
            return None
        same_world = self._same_world_jobs(obs)
        # No background defense mutation during any unresolved world effect,
        # even an empty durable intent or a clean older defense approval.
        if same_world is None or _unresolved_world_effect(same_world):
            return None
        rows = [job for job in same_world if job.get("capability") == "defense_perimeter"]
        known = {"pending", "running", "waiting", "paused", "blocked", "failed", "succeeded"}
        if not any(job.get("status") in known and job.get("parameters") == {} for job in rows):
            return None
        # Background: urgent risk builds now; a quiet-to-approaching growth waits for defense_growth.
        upgrade = self._red_ammo_upkeep(obs)
        if upgrade:
            return upgrade
        staging = False
        if any(
            j.get("capability") == "nest_sweep" and j.get("status") in ("pending", "running", "waiting")
            for j in same_world
        ):
            from .nest_sweep import POST_COUNT

            path = Path(self.game.cfg.runtime_dir) / "nest-sweep.json"
            wave = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            staging = any(
                j.get("capability") == "nest_sweep"
                and j.get("status") in ("pending", "running", "waiting")
                and (j.get("parameters") or {}).get("polluted_spawner")
                for j in same_world
            ) or (
                wave.get("world_id") == obs["world_id"]
                and wave.get("phase") in ("stock", "register", "deploy")
                and not wave.get("wave", {}).get("group_id")
                and obs.get("inventory", {}).get("gun-turret", 0) <= POST_COUNT
            )
        # Keep refilling existing guns while the active wave collects its paid batch.
        result = (
            perimeter.step(obs, background=True) if (adaptive or not armed) and not staging else perimeter.upkeep(obs)
        )
        if (
            adaptive
            and result is not None
            and result.get("status") == "blocked"
            and str(result.get("reason", "")).startswith("adaptive_defense_")
        ):
            self.defense_policy_diagnostic = result
            result = perimeter.upkeep(obs)
        from .defense_perimeter import AMMO_BATCH_WAIT

        if result and result.get("status") == "waiting" and result.get("reason") == AMMO_BATCH_WAIT:
            return None
        result = self._defense_with_fuel(obs, result)
        # Commissioning defense cannot complete the unrelated mining/build job.
        if result and (result.get("type") or result.get("status") != "succeeded"):
            return result
        if getattr(self, "radar_auto_enabled", False):
            from .power_grid import reconnect_radars

            bridge = reconnect_radars(self.game, self.builder, obs)
            if bridge:
                return bridge
        if any(j.get("capability") == "automation_science" and j.get("status") == "succeeded" for j in same_world):
            from .power_grid import reconnect_network

            bridge = reconnect_network(self.game, self.builder, obs, "lab")
            if bridge:
                return bridge
        if getattr(self, "registered_belt_autodetect", False):
            from .plant_recovery import restore

            plant = restore(self, obs)
            if plant:
                return plant
            belt = self._registered_belt_upkeep(obs, require_loss=True)
            if belt:
                return belt
        return self._restore_steam(obs, same_world) or self._restore_district(obs, same_world)

    def starter_upkeep(self, obs):
        surplus = getattr(self, "carried_surplus", None)
        disposal = surplus.step(obs) if surplus is not None else None
        if disposal:  # carried surplus into its consumers before storage deposits it (carried_surplus.py)
            return disposal
        if getattr(self, "storage", None):
            storage = self.storage.step(obs)
            if storage:
                return storage
        if getattr(self, "bastion_maintenance", None):
            bastion = self.bastion_maintenance.step(obs)
            if bastion:
                return bastion
        if getattr(self, "perimeter", None):
            defense = self.perimeter.upkeep(obs)
            if defense:
                return defense
        if getattr(self, "defense_repairs", None):
            if getattr(self, "hardening", None):
                wall = self.hardening.upkeep(obs)
                if wall:
                    return wall
            repair = self.defense_repairs.next_action(obs)
            if repair:
                return repair
        # Hand-fed boiler before the burner cells: a dead boiler stops research and assemblers.
        from .power_coal_feed import boiler_upkeep

        boiler = boiler_upkeep(self, obs)
        if boiler:
            return boiler
        filtered = self.starter_observation(obs)
        if not getattr(self, "industrial_mode", False):
            return self.bootstrap.next_action(filtered)
        if self.smelting.state.get("world_id") != obs["world_id"]:
            return {"status": "blocked", "reason": "industrial_supply_world_changed"}
        required = {"steam-power", "electronics", "automation-science-pack"}
        if not required.issubset(obs.get("technologies", {})):
            return {"status": "blocked", "reason": "industrial_natural_unlocks_missing"}
        upkeep = self.bootstrap.maintain_fuel(filtered)
        if upkeep and not upkeep.get("type") and upkeep.get("status") == "waiting":
            upkeep = {**upkeep, FUEL_WAIT: True}  # as bootstrap.next_action: the job keeps working
        return upkeep or {"status": "succeeded", "reason": "industrial supplies retain ordinary starter fuel upkeep"}

    def survey_slice(self):
        """``bootstrap.survey_slice``: drill-cell surveys may be reused inside one ``run_jobs`` slice."""
        bootstrap = getattr(self, "bootstrap", None)
        scope = getattr(bootstrap, "survey_slice", None)
        return scope() if callable(scope) else contextlib.nullcontext()

    def begin_survey_pass(self, obs: dict) -> None:
        """``bootstrap.begin_survey_pass``: the pass observation that bounds survey reuse."""
        begin = getattr(getattr(self, "bootstrap", None), "begin_survey_pass", None)
        if callable(begin):
            begin(obs)

    def step(self, capability: str, obs: dict, parameters: dict | None = None) -> dict:
        """The prelude every capability shares, then its registered handler's step."""
        from factorio_agent.core.deterministic_repair_control import pending_repair

        cleanup = pending_repair(obs)
        if cleanup:
            return cleanup
        from .orbital_cycle import control

        adjustment, freight_offer = control(self, obs)
        if adjustment:
            return adjustment
        from .iron_recovery import emergency_coal, post_launch_coal, restore_collector
        from .iron_restart import recover_for_job
        from .district_restart import restart as restart_district
        from .mine_restore import restore as restore_mine
        from .steam_restore import restart
        from .steam_bridge import recover as recover_steam_feed
        from .power_coal_tap import PowerCoalTap

        feed = getattr(self, "power_coal_tap", None)
        power = (
            emergency_coal(self, obs, capability)
            or (feed.restore_tap(obs) if isinstance(feed, PowerCoalTap) else None)
            or restart(self, obs)
            or restore_mine(self, obs)
            or recover_steam_feed(self, obs)
            or post_launch_coal(self, obs, capability)
            or restart_district(self, obs)
            or recover_for_job(self, obs, capability, parameters)
            or restore_collector(self, obs, capability)
        )
        if power:
            return power
        if (
            obs.get("enabled_recipes", {}).get("piercing-rounds-magazine")
            and getattr(self, "piercing_path", None)
            and self.piercing_path.exists()
        ):
            from .magazine_logistics import retire, bus_step

            delivery = retire(self, obs) or bus_step(self, obs)
            if delivery:
                return delivery
        if freight_offer and capability not in ("defense_perimeter", "nest_sweep"):
            from .orbital_cycle import freight

            delivery = freight(self, obs, freight_offer)
            if delivery:
                return delivery
        if obs.get("launch"):
            from .furnace_upgrade import upgrade_turn

            turn = upgrade_turn(self, capability, obs, parameters)
            if turn:
                return turn
        is_research = capability == "research"
        if is_research and getattr(self, "queue_turn", None) == (
            obs.get("tick"),
            (parameters or {}).get("technology"),
        ):
            self.queue_turn = None
            name = parameters["technology"]
            if obs.get("technologies", {}).get(name):
                return self.normal_research.step(obs, parameters)
            plan = self.research_queue_plan(obs, first=name)
            if name not in plan:
                from .lab_lane_recovery import proposal

                recovery = proposal(self, obs)
                if recovery:
                    return recovery
            if name in plan:
                action = self.normal_research.step(obs, parameters, plan=plan)
                if action.get("type") == "research_queue":
                    return action
        # Retired and not in CAPABILITIES; an old ledger row gets this stable answer.
        if capability == "nest_assault":
            return {"status": "blocked", "reason": "staged_assault_retired_use_concentrated_nest_sweep"}
        if capability == "starter_research" and obs.get("technologies", {}).get((parameters or {}).get("technology")):
            return self.research.step(obs, parameters or {})
        gun_bridge = capability == "bootstrap_research" and (parameters or {}).get("technology") == "gun-turret"
        if is_research:
            from .handlers.research import silo_supply_turn

            supply = silo_supply_turn(self, obs)
            if supply:
                return supply
        # The sweep handler services bastions and uses wait time for perimeter
        # refills. Adaptive rebuilding here can spend every gun it is staging.
        if capability not in ("defense_perimeter", "nest_sweep") and not gun_bridge:
            # Perimeter crafting runs before the mine handler and can otherwise
            # block every job while the remote mine's surplus plate source sits full.
            defense_obs = obs
            if self._iron_outpost(capability, parameters) and getattr(self, "reserve_mine_iron", False) is True:
                defense_obs = dict(obs, connecting_remote_iron=True)
            initial_defense = self._approved_initial_defense(
                defense_obs, maintain_armed=capability == "bootstrap_research"
            )
            if initial_defense:
                if (
                    initial_defense.get("status") == "waiting"
                    and not initial_defense.get("type")
                    and initial_defense.get("reason") == "waiting for drill-fed iron-plate production"
                    and getattr(self, "registered_belt_autodetect", False)
                ):
                    # Fuel and iron recovery already ran. Only spend finished belts
                    # while waiting for the turret's plates, never craft from them.
                    belt = self._registered_belt_upkeep(obs, require_loss=True)
                    if belt and (
                        belt.get("type") in ("repair_registered_belts", "reconcile_registered_belts")
                        or (belt.get("type") in ("take", "take_many") and belt.get("item") == "transport-belt")
                    ):
                        return belt
                if (
                    initial_defense.get("status") == "waiting"
                    and not initial_defense.get("type")
                    and initial_defense.get("reason")
                    in ("waiting for normally assembled factory magazines", "engine crafting queue is busy")
                ):
                    if obs.get("research") == "productivity-module-2":
                        from .orbital_resupply import lab_delivery

                        return lab_delivery(self, obs, capability) or initial_defense
                    if obs.get("research") in (
                        "research-speed-6",
                        "space-platform-thruster",
                        "planet-discovery-vulcanus",
                    ):
                        from .handlers.utility import passive_defense_turn

                        return passive_defense_turn(self, obs, capability) or initial_defense
                return initial_defense
            from .power_layout import restore_starter_steam
            from .steam_restore import restore as restore_expansion

            repair = restore_starter_steam(self, obs) or restore_expansion(self, obs)
            if repair:
                return repair
            # A broken trunk can starve the science needed to unlock processing units.
            from .planned_bus import PlannedBus

            bus = getattr(self, "planned_bus", None)
            if isinstance(bus, PlannedBus):
                repair = bus.restore_feed(obs)
                if repair:
                    return repair
        try:
            if capability in ("research", "produce", "rocket_silo", "rocket_parts", "rocket_launch") and (
                obs.get("research") or obs.get("technologies", {}).get("rocket-silo")
            ):
                from .iron_recovery import refuel, repair_feed, restore
                from .processor_restore import restore as restore_processors
                from .science_engine_supply import restart_circuits

                repair = (
                    repair_feed(self, obs) or restore_processors(self, obs) or restore(self, obs) or refuel(self, obs)
                )
                if repair:
                    return repair
                if obs.get("launch"):
                    from .parallel_green import refill_existing

                    refill = refill_existing(self, obs) or restart_circuits(
                        self, obs, (parameters or {}).get("technology")
                    )
                    if refill:
                        return refill
            if obs.get("launch") and capability not in ("defense_perimeter", "nest_sweep"):
                if capability.startswith("orbital_"):
                    from .parallel_green import refill_existing

                    refill = refill_existing(self, obs)
                    if refill:
                        return refill
                if obs.get("enabled_recipes", {}).get("processing-unit") and obs["tick"] >= getattr(
                    self, "next_processor_feed_repair", 0
                ):
                    from .electric_engine_supply import processor_prerequisite

                    self.next_processor_feed_repair = obs["tick"] + 90
                    repair = processor_prerequisite(self, obs)
                    if repair and repair.get("type"):
                        return repair
                from .parallel_density import supply_steel
                from .pumped_well import grow as grow_well

                turn = supply_steel(self, obs) or grow_well(self, obs)
                if turn:
                    return turn
                if obs.get("enabled_recipes", {}).get("processing-unit"):
                    from .parallel_cable import grow as grow_cable
                    from .processor_restore import grow as grow_processors

                    wire = grow_cable(self, obs)
                    if wire:
                        return wire
                    if capability in (
                        "research",
                        "rocket_silo",
                        "rocket_parts",
                        "rocket_launch",
                        "orbital_delivery",
                        "orbital_workshop",
                    ):
                        expansion = grow_processors(self, obs)
                        if expansion:
                            return expansion
                if obs["launch"].get("rockets_launched", 0) > 0 or obs.get("enabled_recipes", {}).get(
                    "processing-unit"
                ):
                    from .parallel_density import grow

                    expansion = grow(self, obs)
                    if expansion:
                        return expansion
            if capability in ("research", "production_science", "utility_science", "industrial_research") and obs.get(
                "launch"
            ):
                from .parallel_labs import grow_red

                expansion = grow_red(self, obs)
                if expansion:
                    return expansion
                if capability in ("production_science", "utility_science", "industrial_research"):
                    from .parallel_circuits import grow as grow_circuits

                    expansion = grow_circuits(self, obs, tail=True)
                    if expansion:
                        return expansion
            if capability in ("bus_lane", "mining_outpost"):
                from .machine_stock import protect_belt_feed

                repair = protect_belt_feed(self, obs)
                if repair:
                    return repair
            result = handler_for(capability).step(self, obs, parameters)
            if result and capability in (
                "rocket_silo",
                "rocket_parts",
                "rocket_launch",
                "orbital_delivery",
                "orbital_workshop",
            ):
                from .processor_restore import grow_during_wait

                expansion = grow_during_wait(self, obs, result)
                if expansion:
                    return expansion
            if (
                result
                and result.get("status") == "waiting"
                and result.get("reason") == "waiting for machine-made transport-belt"
            ):
                from .machine_stock import restore_belt_supply

                repair = restore_belt_supply(self.production_rows, obs, result)
                if repair:
                    return repair
            if not is_research and obs.get("research") and obs.get("launch"):
                from .science_engine_supply import native_science_turn

                return native_science_turn(self, obs, result)
            return result
        finally:
            self._release_unused_candidates()

    def _release_unused_candidates(self) -> None:
        """Candidate blocks no controller settled in this step go back to the bus (``SiteService.release_unsettled``)."""
        site = getattr(self, "site", None)
        release = getattr(site, "release_unsettled", None)
        if not callable(release):
            return
        try:
            release()
        except Exception:  # noqa: BLE001 - releasing spare candidates must never fail a step
            return

    def proof(self, capability: str, obs: dict, result: dict, parameters: dict | None = None) -> dict | None:
        handler = get_handler(capability)
        if handler is not None and handler.proof is not None:
            return handler.proof(self, obs, result, parameters)
        return flow_proof(obs, result)
