import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factorio_agent import parallel_engines as pe
from factorio_agent.board import entity
from factorio_agent.core.deterministic_builder import FactoryBuilder


def main(d):
    dx, dy = pe.VECTORS[d]

    def port(item, i, j):
        return dict(item=item, facing=d, position=dict(x=0.5 - dy * i - dx * j, y=0.5 + dx * i - dy * j))

    return dict(
        layout_policy="recipe-row-main-bus-v1",
        count=1,
        entities=[entity(pe.MACHINE, 0.5, 0.5, recipe=pe.ITEM)],
        ports=[port(pe.ITEM, 3, -2), port("steel-plate", -3, 2), port("pipe", -4, 2), port("iron-gear-wheel", -4, 2)],
    )


class EngineGrowth(unittest.TestCase):
    def test_iron_budget_separates_steel_and_the_local_gear_and_pipe_rows(self):
        from factorio_agent.diagnostics import plate_stations

        recipes = {
            pe.ITEM: dict(
                energy=10,
                ingredients=[
                    dict(name="steel-plate", amount=1),
                    dict(name="iron-gear-wheel", amount=1),
                    dict(name="pipe", amount=2),
                ],
            ),
            "steel-plate": dict(ingredients=[dict(name="iron-plate", amount=5)]),
            "iron-gear-wheel": dict(ingredients=[dict(name="iron-plate", amount=2)]),
            "pipe": dict(ingredients=[dict(name="iron-plate", amount=1)]),
        }
        cat = SimpleNamespace(
            fingerprint="f",
            recipes=recipes,
            recipe_for_product=recipes.get,
            entities={pe.MACHINE: dict(crafting_speed=0.75)},
        )
        m = main(0)
        extension = dict(pe.layout(m), interface_units={"pin": 51}, clearance_world_id="w")
        steel = dict(
            owner="steel_production", name="steel_production:iron-plate", item="iron-plate", demand_per_minute=37.5
        )
        engine = dict(owner=pe.OWNER, name=pe.OWNER + ":iron-plate", item="iron-plate", demand_per_minute=13.2)
        plan = dict(layout_policy="paired")
        board = dict(
            world_id="w",
            catalog_fingerprint="f",
            blocks={pe.OWNER: m, pe.NAME: extension, "steel_production": plan},
            shared_main_bus=dict(stations=[steel, engine]),
        )
        state = dict(
            owner="steel_production",
            phase="verified",
            world_id="w",
            catalog_fingerprint="f",
            plan=plan,
            bank=dict(resource="iron-plate", per_side_count=4),
            rated=dict(furnace_count=2, raw_per_minute=37.5),
            taps=[steel],
        )
        with TemporaryDirectory() as root:
            Path(root, "planned-steel.json").write_text(json.dumps(state))
            stations = plate_stations(root, board, cat)
            self.assertEqual([s["demand_per_minute"] for s in stations], [150, 36])
            self.assertTrue(stations[1]["continuous_engine_feed"])
            self.assertEqual([steel["demand_per_minute"], engine["demand_per_minute"]], [37.5, 13.2])
            board["blocks"]["steel_production"] = {}
            engine["demand_per_minute"] = 60
            self.assertEqual([s["demand_per_minute"] for s in plate_stations(root, board, cat)], [37.5, 60])
            board["catalog_fingerprint"] = "other"
            self.assertEqual(plate_stations(root, board, cat), [steel, engine])

    def test_shared_steel_inlet_prices_each_published_machine_once(self):
        catalog = SimpleNamespace(
            fingerprint="f",
            entities={pe.MACHINE: dict(crafting_speed=0.75)},
            recipes={pe.ITEM: dict(energy=10, ingredients=[dict(name="steel-plate", amount=1)])},
        )
        for d in pe.VECTORS:
            m = main(d)
            blocks = {pe.OWNER: m}
            board = dict(world_id="w", catalog_fingerprint="f", blocks=blocks)
            self.assertEqual(pe.planned_steel_draw(board, catalog), 0)
            for key, kwargs, draw in (
                (pe.NAME, {}, 9),
                (pe.OUTLET, dict(outlet=True), 13.5),
                (pe.MIRROR, dict(mirror=True), 18),
            ):
                plan = pe.layout(m, **kwargs)
                blocks[key] = dict(plan, interface_units={"pin": 51}, clearance_world_id="w")
                self.assertEqual(pe.planned_steel_draw(board, catalog), draw)
            blocks[pe.MIRROR]["clearance_world_id"] = "old"
            self.assertEqual(pe.planned_steel_draw(board, catalog), 13.5)
            blocks[pe.OUTLET]["source"] = {}
            self.assertEqual(pe.planned_steel_draw(board, catalog), 9)
            blocks[pe.NAME]["interface_units"] = {}
            self.assertEqual(pe.planned_steel_draw(board, catalog), 0)

    @patch.object(pe, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_inlet_reuses_only_its_own_powered_pole(self, check):
        for d in pe.VECTORS:
            m = main(d)
            layout = pe.layout(m)
            pole = layout["entities"][0]
            headers = [*m["entities"], *layout["interfaces"], pole]
            row = dict(line=dict(main=m), plan=dict(entities=headers))
            board = dict(blocks={pe.OWNER: row["plan"]})
            live = [
                dict(e, unit_number=i, products_finished=1, electric_network_connected=True, electric_network_id=7)
                for i, e in enumerate(headers, 1)
            ]
            obs = dict(world_id="w", entities=live)
            builder = FactoryBuilder.__new__(FactoryBuilder)
            ready = pe.prepare(None, builder, obs, board, row)
            self.assertNotIn(pole, ready["entities"])
            self.assertNotIn("small-electric-pole", ready["required_items"])
            self.assertEqual(ready["interface_units"][pe._key(pole)], live[-1]["unit_number"])
            live[-1]["unit_number"] += 1
            self.assertNotEqual(pe._interfaces(obs, ready, row, board), ready["interface_units"])
            live[-1]["electric_network_id"] = 8
            self.assertIsNone(pe.prepare(None, builder, obs, board, row))
            live[-1]["electric_network_id"] = 7
            headers.pop()
            board["blocks"]["other"] = dict(entities=[pole])
            self.assertIsNone(pe.prepare(None, builder, obs, board, row))

    def test_steel_cleanup_is_scoped_to_bound_science_units(self):
        from factorio_agent.construction_supply import validate_take_many

        with TemporaryDirectory() as root:
            belt = dict(
                entity("transport-belt", 1.5, 2.5, 4), unit_number=6, belt_inventory={"steel-plate": 4, pe.ITEM: 2}
            )
            blue = dict(world_id="w", catalog_fingerprint="c", phase="verified", bindings={pe._key(belt): 6})
            obs = dict(world_id="w", entities=[belt])
            board = dict(blocks={pe.MIRROR: {}, pe.BLUE_OWNER: dict(entities=[belt])})
            ex = SimpleNamespace(
                blue=SimpleNamespace(state=blue),
                catalog=SimpleNamespace(fingerprint="c"),
                production_rows=SimpleNamespace(root=Path(root), _board=lambda obs: board),
            )
            action = pe.recover_steel(ex, obs)
            validate_take_many(action)
            self.assertEqual((action["count"], action["item"]), (4, "steel-plate"))
            belt["unit_number"] = 7
            self.assertIsNone(pe.recover_steel(ex, obs))

    @patch.object(pe, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_outlet_feeds_existing_science_belt_in_every_orientation(self, check):
        for d in pe.VECTORS:
            m = main(d)
            plan = pe.layout(m, outlet=True)
            _, mixed, steel_start, steel, machine, short, long, output = plan["entities"]
            receiver = plan["interfaces"][-1]
            for arm, reach, belt in ((short, 1, steel), (long, 2, mixed), (output, -1, receiver)):
                x, y = pe.xy(arm)
                dx, dy = pe.VECTORS[arm["direction"]]
                self.assertEqual((x + reach * dx, y + reach * dy), pe.xy(belt))
            dx, dy = pe.VECTORS[d]
            for src, dest in zip([*plan["interfaces"][:2], steel_start], [mixed, steel_start, steel]):
                x, y = pe.xy(src)
                self.assertEqual((x + dx, y + dy), pe.xy(dest))
            row = dict(line=dict(main=m), plan=dict(entities=m["entities"] + plan["interfaces"][:2]))
            board = dict(blocks={pe.OWNER: row["plan"]})
            live = [
                dict(e, unit_number=i, electric_network_connected=True, products_finished=1)
                for i, e in enumerate(row["plan"]["entities"] + [receiver], 1)
            ]
            obs = dict(world_id="w", entities=live)
            builder = FactoryBuilder.__new__(FactoryBuilder)
            self.assertIsNone(pe.prepare(None, builder, obs, board, row, outlet=True))
            board["blocks"][pe.BLUE_OWNER] = dict(entities=[receiver])
            ready = pe.prepare(None, builder, obs, board, row, outlet=True)
            self.assertEqual(ready["interface_units"][pe._key(receiver)], 4)
            live[-1]["direction"] = (d + 4) % 16
            self.assertIsNone(pe.prepare(None, builder, obs, board, row, outlet=True))
            live[-1]["direction"] = d
            live.append(dict(machine, unit_number=99))
            self.assertIsNone(pe.prepare(None, builder, obs, board, row, outlet=True))

    @patch.object(pe, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_mirror_shares_feeds_and_crosses_outlet_in_all_rotations(self, check):
        for d in pe.VECTORS:
            m = main(d)
            plan = pe.layout(m, mirror=True)
            machine, long, short, output, pole, first = plan["entities"][:6]
            mixed, steel, receiver = plan["interfaces"]
            for arm, reach, belt in ((short, 1, mixed), (long, 2, steel), (output, -1, first)):
                x, y = pe.xy(arm)
                dx, dy = pe.VECTORS[arm["direction"]]
                self.assertEqual((x + reach * dx, y + reach * dy), pe.xy(belt))
            dx, dy = pe.VECTORS[receiver["direction"]]
            x, y = pe.xy(plan["entities"][-1])
            turn = plan["entities"][-3]
            self.assertEqual((x + dx, y + dy), pe.xy(turn))
            tx, ty = pe.xy(turn)
            vx, vy = pe.VECTORS[turn["direction"]]
            self.assertEqual((tx + vx, ty + vy), pe.xy(receiver))
            sx, sy = pe.xy(steel)
            fx, fy = pe.VECTORS[d]
            self.assertNotIn((sx + 3 * fx, sy + 3 * fy), {pe.xy(e) for e in plan["entities"]})
            self.assertEqual(plan["underground_pairs"][0]["input"], list(pe.xy(plan["entities"][-2])))
            row = dict(line=dict(main=m), plan=dict(entities=m["entities"] + [mixed, steel]))
            board = dict(
                blocks={
                    pe.OWNER: row["plan"],
                    pe.OUTLET: pe.layout(m, outlet=True),
                    pe.BLUE_OWNER: dict(entities=[receiver]),
                }
            )
            live = [
                dict(e, unit_number=i, electric_network_connected=True, products_finished=1)
                for i, e in enumerate(row["plan"]["entities"] + [receiver], 1)
            ]
            obs = dict(world_id="w", entities=live)
            builder = FactoryBuilder.__new__(FactoryBuilder)
            self.assertTrue(pe.prepare(None, builder, obs, board, row, mirror=True))
            live[-1]["direction"] = d
            self.assertIsNone(pe.prepare(None, builder, obs, board, row, mirror=True))

    def test_rotated_pickups_and_output_belt(self):
        for d in pe.VECTORS:
            row = main(d)
            p = pe.layout(row)
            steel, mixed, output = p["entities"][2:5]
            for arm, reach, sign, receiver in (
                (steel, 1, 1, p["interfaces"][1]),
                (mixed, 2, 1, p["interfaces"][0]),
                (output, 1, -1, p["entities"][5]),
            ):
                x, y = pe.xy(arm)
                dx, dy = pe.VECTORS[arm["direction"]]
                self.assertEqual((x + sign * reach * dx, y + sign * reach * dy), pe.xy(receiver))
            row["ports"][2]["position"]["x"] += 1
            self.assertIsNone(pe.layout(row))

    @patch.object(pe, "preflight", return_value=dict(ok=True, clear_obstacles=[]))
    def test_publish_before_build_and_require_live_inputs_and_real_output(self, check):
        with TemporaryDirectory() as td:
            root = Path(td)
            m = main(0)
            headers = m["entities"] + pe.layout(m)["interfaces"]
            row = dict(
                line=dict(main=m),
                plan=dict(entities=headers),
                item=pe.ITEM,
                key=pe.KEY,
                phase="verified",
                world_id="w",
                catalog_fingerprint="c",
            )
            board = dict(blocks={pe.OWNER: row["plan"]})
            builder = FactoryBuilder.__new__(FactoryBuilder)
            builder.ensure_plan = Mock(return_value=dict(type="take_many"))
            ex = SimpleNamespace(
                production_rows=SimpleNamespace(root=root, state=lambda k: row, _board=lambda obs: board),
                site=SimpleNamespace(parallel_engine=lambda *args: pe.prepare(None, *args)),
                builder=builder,
                catalog=SimpleNamespace(fingerprint="c"),
                blue=SimpleNamespace(state=row),
            )
            live = [
                dict(e, unit_number=i, electric_network_connected=True, products_finished=1)
                for i, e in enumerate(headers, 1)
            ]
            obs = dict(
                world_id="w",
                entities=live,
                tick=200,
                research="rocket-silo",
                research_progress=0.5,
                enabled_recipes={pe.MACHINE: True},
            )
            board["blocks"]["other"] = dict(reserved_area=[[-1, 3], [2, 6]])
            self.assertIsNone(pe.prepare(None, builder, obs, board, row))
            del board["blocks"]["other"]
            ex.catalog.technologies = {"early-blue": {"ingredients": [{"name": "chemical-science-pack"}]}}
            self.assertIsNone(pe.grow(ex, dict(obs, research="green-only")))
            obs["research"] = "early-blue"
            self.assertEqual(pe.grow(ex, obs)["type"], "take_many")
            p = json.loads((root / "pcb-board.json").read_text())["blocks"][pe.NAME]
            builder.ensure_plan.return_value = dict(type="craft")
            from factorio_agent.handlers.research import silo_supply_turn

            self.assertEqual(silo_supply_turn(ex, obs)["type"], "craft")
            obs["research"] = "rocket-silo"
            self.assertEqual(ex.engine_collection_steps, 0)
            live.extend(
                dict(e, unit_number=i, electric_network_connected=True, products_finished=0)
                for i, e in enumerate(p["entities"], 20)
            )
            builder.ensure_plan.return_value = dict(status="succeeded")
            path = root / "parallel-engine.json"
            obs["tick"] += 500
            pe.grow(ex, obs)
            self.assertNotIn("verified_tick", json.loads(path.read_text()))
            live[5]["inventory"] = {"steel-plate": 2}
            machines = {pe._key(e): e for e in live if e.get("recipe")}
            self.assertEqual(pe.additional_consumer(ex, obs, row, machines), {"steel-plate": 2})
            self.assertIsNone(pe.additional_consumer(ex, dict(obs, world_id="other"), row, machines))
            live[5]["unit_number"] += 1
            self.assertIsNone(pe.additional_consumer(ex, obs, row, machines))
            live[5]["unit_number"] -= 1
            live[5]["products_finished"] = 1
            obs["tick"] += 500
            pe.grow(ex, obs)
            self.assertEqual(json.loads(path.read_text())["verified_tick"], obs["tick"])
            builder.ensure_plan.reset_mock()
            live[1]["unit_number"] += 100
            obs["tick"] += 4000
            pe.grow(ex, obs)
            builder.ensure_plan.assert_not_called()
