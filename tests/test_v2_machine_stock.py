import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factorio_agent.construction_supply import HANDCRAFT_LIMIT, V2Bootstrap, validate_take_many
from factorio_agent.core.deterministic_bootstrap import DeterministicBootstrap
from factorio_agent.machine_stock import STALL_TICKS, MachineStock, protect_belt_feed, restore_belt_supply
from factorio_agent.production_rows import BLOCK_PREFIX, ProductionRows

ITEM = "transport-belt"
CHEST = {"name": "iron-chest", "position": {"x": 10.5, "y": 0.5}, "direction": 0}
MACHINE = {"name": "assembling-machine-1", "position": {"x": 2.5, "y": 0.5}, "direction": 0, "recipe": ITEM}
BELT = {"name": "transport-belt", "position": {"x": 8.5, "y": 0.5}, "direction": 4}
CRAFT = {"type": "craft", "recipe": ITEM, "count": 25, "reason": "engine craft transport-belt from live recipe"}


def live(e, unit, **extra):
    return dict(e, unit_number=unit, **extra)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = Mock(backend="assisted", expected_world="w")
        self.game.cfg = SimpleNamespace(runtime_dir=self.tmp.name)
        catalog = SimpleNamespace(fingerprint="fp", items={})
        self.rows = ProductionRows(self.game, Mock(), catalog)
        plan = {
            "entities": [MACHINE, BELT, CHEST],
            "ports": [
                {
                    "kind": "item",
                    "item": ITEM,
                    "direction": "output",
                    "name": "iron-chest",
                    "position": CHEST["position"],
                }
            ],
        }
        board = {"world_id": "w", "catalog_fingerprint": "fp", "blocks": {BLOCK_PREFIX + ITEM: plan}}
        (self.root / "pcb-board.json").write_text(json.dumps(board), encoding="utf-8")
        self.state = {
            "world_id": "w",
            "phase": "verified",
            "item": ITEM,
            "line": {"tail": {"chest": CHEST}, "main": {"entities": [MACHINE]}},
        }
        self.rows.save(ITEM, self.state)
        self.stock = MachineStock(self.rows)
        self.bootstrap = V2Bootstrap(self.game)
        self.bootstrap.catalog = catalog
        self.bootstrap.machine_stock = self.stock

    def tearDown(self):
        self.tmp.cleanup()

    def obs(self, chest=0, belt=0, finished=1, tick=100, inventory=None):
        return {
            "world_id": "w",
            "tick": tick,
            "inventory": inventory or {},
            "entities": [
                live(MACHINE, 1, products_finished=finished),
                live(BELT, 2, belt_inventory={ITEM: belt}),
                live(CHEST, 3, inventory={ITEM: chest}),
            ],
        }


class MachineStockTests(Fixture):
    def damaged_row(self):
        obs = self.obs()
        plan = self.rows._board(obs)["blocks"][BLOCK_PREFIX + ITEM]
        self.rows.save(ITEM, dict(self.state, plan=plan, catalog_fingerprint="fp"))
        obs["entities"].pop(1)
        return obs, dict(evidence=dict(machine=self.stock(obs, ITEM)))

    @patch("factorio_agent.planning.preflight", return_value=dict(ok=True))
    def test_carried_pair_repairs_source_before_long_extension(self, check):
        obs, _ = self.damaged_row()
        obs["launch"] = {"rockets_launched": 0}
        self.bootstrap.machine_stock = lambda obs, item: self.stock(obs, item)
        ex = SimpleNamespace(bootstrap=self.bootstrap, builder=self.rows.builder, production_rows=self.rows)
        self.rows.builder.ensure_plan.return_value = dict(BELT, type="build")
        self.assertIsNone(protect_belt_feed(ex, obs))
        obs["inventory"][ITEM] = 2
        self.assertEqual(protect_belt_feed(ex, obs)["position"], BELT["position"])
        obs["entities"].append(live(BELT, 4))
        self.assertIsNone(protect_belt_feed(ex, obs))
        check.assert_called_once()

    @patch("factorio_agent.planning.preflight", return_value=dict(ok=True))
    def test_remaining_belt_below_collection_batch_does_not_mask_damage(self, check):
        obs, result = self.damaged_row()
        result["evidence"].update(missing=32)
        self.rows.builder.ensure_plan.return_value = dict(BELT, type="build")
        obs["entities"][-1]["inventory"][ITEM] = 1
        self.assertEqual(restore_belt_supply(self.rows, obs, result)["type"], "build")
        obs["entities"][-1]["inventory"][ITEM] = 10
        self.assertIsNone(restore_belt_supply(self.rows, obs, result))
        check.assert_called_once()

    @patch("factorio_agent.planning.preflight", return_value=dict(ok=True))
    def test_repair_only_verified_empty_source(self, check):
        obs, result = self.damaged_row()
        self.rows.builder.ensure_plan.return_value = dict(BELT, type="build")
        self.assertEqual(restore_belt_supply(self.rows, obs, result)["type"], "build")
        with patch("factorio_agent.planned_tap.released_tiles", return_value={(8.5, 0.5)}):
            self.assertIsNone(restore_belt_supply(self.rows, obs, result))
        obs["entities"][-1]["inventory"][ITEM] = 1
        self.assertIsNone(restore_belt_supply(self.rows, obs, result))
        obs["entities"][-1]["inventory"][ITEM] = 0
        result["evidence"]["machine"]["chest"] = dict(CHEST, position=MACHINE["position"])
        self.assertIsNone(restore_belt_supply(self.rows, obs, result))
        check.assert_called_once()

    @patch("factorio_agent.planning.preflight")
    def test_repair_only_collects_loose_items(self, check):
        obs, result = self.damaged_row()
        check.return_value = dict(ok=False, reason="block_protected_entity_obstruction", entity="iron-chest")
        self.assertIsNone(restore_belt_supply(self.rows, obs, result))
        check.return_value["entity"] = "item-on-ground"
        pickup = self.rows.builder._recover_resource_cell_obstruction
        pickup.return_value = dict(type="mine")
        self.assertIsNone(restore_belt_supply(self.rows, obs, result))
        pickup.return_value = dict(type="take")
        self.assertEqual(restore_belt_supply(self.rows, obs, result), pickup.return_value)
        self.rows.builder.ensure_plan.assert_not_called()

    def test_second_row_supplies_its_own_stock_even_during_primary_repair(self):
        key = ITEM + "__row2"
        self.rows.save(ITEM, dict(self.state, sibling=dict(key=key)))
        chest = dict(CHEST, position=dict(x=30.5, y=0.5))
        machine = dict(MACHINE, position=dict(x=22.5, y=0.5))
        state = dict(self.state, line=dict(tail=dict(chest=chest), main=dict(entities=[machine])))
        self.rows.save(key, state)
        obs = self.obs(chest=3)
        obs["entities"].extend([live(machine, 4, products_finished=2), live(chest, 5, inventory={ITEM: 42})])
        self.assertEqual(self.stock(obs, ITEM)["stock"], 42)
        obs["entities"].pop(0)
        self.assertEqual(self.stock(obs, ITEM)["stock"], 42)
        self.rows.save(key, dict(state, world_id="another"))
        self.assertEqual(self.stock(obs, ITEM)["status"], "broken")

    def test_absent_building_producing_stalled_broken(self):
        self.assertIsNone(self.stock(self.obs(), "pipe"))
        self.assertEqual(self.stock(self.obs(chest=4), ITEM)["status"], "producing")
        self.assertEqual(self.stock(self.obs(tick=100 + STALL_TICKS), ITEM)["status"], "producing")
        self.assertEqual(self.stock(self.obs(tick=200 + STALL_TICKS), ITEM)["status"], "stalled")
        self.assertEqual(self.stock(self.obs(finished=2, tick=300 + STALL_TICKS), ITEM)["status"], "producing")
        broken = self.obs()
        broken["entities"].pop()
        self.assertEqual(self.stock(broken, ITEM)["status"], "broken")
        self.rows.save(ITEM, dict(self.state, phase="build"))
        self.assertEqual(self.stock(self.obs(), ITEM)["status"], "building")
        self.rows.save(ITEM, dict(self.state, world_id="other"))
        self.assertIsNone(self.stock(self.obs(), ITEM))


class HandcraftCapTests(Fixture):
    def ensure(self, obs, count):
        with patch.object(DeterministicBootstrap, "ensure_item", return_value=dict(CRAFT)) as parent:
            return self.bootstrap.ensure_item(obs, ITEM, count), parent

    def test_above_the_limit_takes_a_batch_from_the_row_chest_only(self):
        result, parent = self.ensure(self.obs(chest=30, belt=8), 40)
        parent.assert_not_called()
        self.assertEqual((result["type"], result["item"], result["count"]), ("take_many", ITEM, 40))
        self.assertEqual([s["unit_number"] for s in result["sources"]], [3])  # the row belt stays owned
        validate_take_many(result)

    def test_above_the_limit_with_a_small_stock_waits_instead_of_hand_crafting(self):
        result, parent = self.ensure(self.obs(chest=3), 40)
        parent.assert_not_called()
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["reason"], f"waiting for machine-made {ITEM}")
        self.assertEqual(result["evidence"]["limit"], HANDCRAFT_LIMIT)

    def test_at_or_below_the_limit_hand_crafting_is_unchanged(self):
        result, parent = self.ensure(self.obs(chest=3), HANDCRAFT_LIMIT)
        parent.assert_called_once()
        self.assertEqual(result, CRAFT)

    def test_held_inventory_needs_no_source(self):
        result, parent = self.ensure(self.obs(inventory={ITEM: 50}), 40)
        parent.assert_called_once()

    def test_no_row_means_todays_behaviour(self):
        self.bootstrap.machine_stock = Mock(return_value=None)
        result, parent = self.ensure(self.obs(chest=30), 40)
        self.assertEqual(result, CRAFT)

    def test_stalled_or_building_rows_fall_back_and_say_so(self):
        for status in ("stalled", "building", "broken"):
            with self.subTest(status=status):
                self.bootstrap.machine_stock = Mock(return_value={"status": status})
                result, parent = self.ensure(self.obs(chest=0), 40)
                parent.assert_called_once()
                self.assertEqual(result["type"], "craft")
                self.assertIn(f"machine-made {ITEM} {status}: hand-craft fallback", result["reason"])


if __name__ == "__main__":
    unittest.main()
