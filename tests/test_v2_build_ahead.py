"""FactoryBuilder.ensure_plan builds carried plan entities while an earlier one waits for its item."""

from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

from factorio_agent.core.deterministic_builder import BUILD_AHEAD_CHECKS, FactoryBuilder

WAIT = {"status": "waiting", "reason": "waiting for drill-fed iron-plate production"}
CATALOG = SimpleNamespace(
    fingerprint="c",
    entities={
        "transport-belt": {"type": "transport-belt"},
        "boiler": {"type": "boiler"},
        "steam-engine": {"type": "generator"},
        "inserter": {"type": "inserter"},
        "assembling-machine-2": {"type": "assembling-machine"},
        "electric-mining-drill": {"type": "mining-drill"},
    },
)


class Game:
    backend = "assisted"

    def __init__(self, root, blocked=()):
        self.cfg = SimpleNamespace(runtime_dir=str(root))
        self.blocked = set(blocked)
        self.queries = 0

    def query(self, body):
        self.queries += 1
        return {"ok": not any(name in body for name in self.blocked)}


class Bootstrap:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def ensure_item(self, observation, item, count):
        self.calls.append((item, count))
        return dict(self.result)


def entity(name, x, y=0):
    return {"name": name, "position": {"x": x, "y": y}, "direction": 0}


class BuildAheadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def builder(self, result=WAIT, blocked=()):
        self.game = Game(self.root, blocked)
        self.bootstrap = Bootstrap(result)
        return FactoryBuilder(self.game, self.bootstrap, CATALOG)

    def obs(self, inventory):
        return {"world_id": "w", "tick": 10, "entities": [], "inventory": inventory}

    def plan(self, *entities):
        return {"ok": True, "entities": list(entities)}

    def test_rail_plan_prices_curves_and_never_builds_one_with_two_items(self):
        from factorio_agent.core.deterministic_builder import _plan

        builder = self.builder()
        curve = dict(entity("curved-rail-a", 1, 2), count=1)
        plan = _plan([curve, curve, entity("curved-rail-b", 3, 7), entity("straight-rail", 1, -1)], [])
        self.assertEqual(plan["required_items"], {"rail": 7})
        builder.ensure_plan(self.obs({"rail": 2}), plan)
        self.assertEqual(self.bootstrap.calls, [("rail", 7)])
        self.assertIsNone(builder._build_ahead(self.obs({"rail": 2}), plan, [curve], lambda _: None))
        action = builder.ensure_plan(self.obs({"rail": 3}), plan)
        self.assertEqual((action["type"], action["name"], action["item"]), ("build", "curved-rail-a", "rail"))

    def test_rail_action_charges_native_cost_or_preserves_inventory(self):
        from factorio_agent.core.deterministic_game import DeterministicGame

        try:
            from lupa import LuaRuntime
        except ImportError:
            self.skipTest("Lua runtime unavailable")
        game = DeterministicGame(None)
        game.query = lambda body: body
        game._record_action = lambda action, result: result
        lua = LuaRuntime()
        setup = """
local inv={get_item_count=function() return stock end,
 remove=function(q) local n=math.min(limit,q.count) stock=stock-n return n end,
 insert=function(q) stock=stock+q.count return q.count end}
local a={valid=true,get_main_inventory=function() return inv end}
local prototypes={entity={[action.name]={items_to_place_this={{name="rail",count=price}}}}}
local helpers={json_to_table=function(t) if t:sub(1,1)=="[" then return t end return action end}
local function target() return nil end
local built=0
local s={count_entities_filtered=function(q) assert(q.type=="resource") return ore end,
 can_place_entity=function() return true end,
 create_entity=function() if create then built=built+1 return {unit_number=4} end end}
local function failure(q) return q end
local function success(q) return q.status end
local function run()
"""
        for name, price in (("straight-rail", 1), ("curved-rail-a", 3), ("curved-rail-b", 3)):
            action = dict(entity(name, 1, 2), type="build", item="rail", count=1)
            body = game.act(action)
            run = lua.eval(
                "function(action,stock,price,limit,ore,create) " + setup + body + " end return run(),stock,built end"
            )
            row = lua.table_from(action, recursive=True)
            self.assertEqual(run(row, 5, price, 5, 0, True), ("succeeded", 5 - price, 1))
            self.assertEqual(run(row, 5, price, 5, 0, False), ("build_failed", 5, 0))
            self.assertEqual(run(row, 5, price, 5, 1, True), ("rail_over_resource", 5, 0))
            self.assertEqual(run(row, 5, price + 1, 5, 0, True), ("rail_placement_price_changed", 5, 0))
            self.assertEqual(run(row, 5, price, price - 1, 0, True), ("missing_item:rail", 5, 0))
            self.assertEqual(run(row, 0, price, 5, 0, True), ("missing_item:rail", 0, 0))

    def test_remote_iron_can_fund_one_tunnel_pair_without_the_whole_route(self):
        item = "underground-belt"
        plan = self.plan(
            *(dict(entity(item, x), belt_to_ground_type="input" if x % 2 == 0 else "output") for x in range(20))
        )
        builder = self.builder()
        craft = dict(type="craft", recipe=item, count=1)
        ensure = self.bootstrap.ensure_item = Mock(side_effect=[WAIT, WAIT, craft])
        obs = dict(self.obs({"iron-plate": 20}), connecting_remote_iron=True)
        self.assertEqual(builder.ensure_plan(obs, plan), craft)
        self.assertEqual([call.args[2] for call in ensure.call_args_list], [20, 4, 2])

    def test_start_one_affordable_assembler_when_two_wait_for_iron(self):
        item = "assembling-machine-2"
        plan = self.plan(entity(item, 0), entity(item, 4))
        obs = self.obs({"iron-plate": 50})
        builder = self.builder()
        craft = dict(type="craft", recipe=item, count=1)
        ensure = self.bootstrap.ensure_item = Mock(side_effect=[WAIT, craft])
        self.assertEqual(builder.ensure_plan(obs, plan), craft)
        self.assertEqual([call.args[2] for call in ensure.call_args_list], [2, 1])

    def test_smaller_request_does_not_redirect_collection_or_override_queue(self):
        plan = self.plan(entity("inserter", 0), entity("inserter", 1))
        obs = self.obs({"iron-plate": 4})
        builder = self.builder()
        busy = dict(status="waiting", reason="engine crafting queue is busy")
        self.bootstrap.ensure_item = Mock(side_effect=[WAIT, dict(type="take", item="iron-plate"), busy])
        self.assertEqual(builder.ensure_plan(obs, plan), WAIT)
        self.assertEqual(builder.ensure_plan(obs, plan), busy)

    def test_waiting_for_belts_places_a_carried_boiler(self):
        plan = self.plan(entity("transport-belt", 0), entity("transport-belt", 1), entity("boiler", 5))
        action = self.builder().ensure_plan(self.obs({"boiler": 1}), plan)
        self.assertEqual((action["type"], action["name"], action["position"]), ("build", "boiler", {"x": 5, "y": 0}))
        self.assertEqual(self.bootstrap.calls, [("transport-belt", 2)])

    def test_a_real_acquisition_action_is_returned_unchanged(self):
        craft = {"type": "craft", "recipe": "transport-belt", "count": 1}
        plan = self.plan(entity("transport-belt", 0), entity("boiler", 5))
        self.assertEqual(self.builder(result=craft).ensure_plan(self.obs({"boiler": 1}), plan), craft)

    def test_blocked_acquisition_is_not_overridden(self):
        blocked = {"status": "blocked", "reason": "required recipe is locked"}
        plan = self.plan(entity("transport-belt", 0), entity("boiler", 5))
        self.assertEqual(self.builder(result=blocked).ensure_plan(self.obs({"boiler": 1}), plan), blocked)

    def test_drills_and_inserters_keep_plan_order(self):
        plan = self.plan(entity("transport-belt", 0), entity("inserter", 2), entity("electric-mining-drill", 6))
        result = self.builder().ensure_plan(self.obs({"inserter": 1, "electric-mining-drill": 1}), plan)
        self.assertEqual(result, WAIT)

    def test_obstructed_or_uncarried_later_entities_leave_the_wait(self):
        plan = self.plan(entity("transport-belt", 0), entity("boiler", 5), entity("steam-engine", 9))
        self.assertEqual(self.builder(blocked={"boiler"}).ensure_plan(self.obs({"boiler": 1}), plan), WAIT)
        self.assertEqual(self.builder().ensure_plan(self.obs({}), plan), WAIT)

    def test_placement_checks_are_bounded(self):
        boilers = [entity("boiler", 10 + 4 * i) for i in range(BUILD_AHEAD_CHECKS + 3)]
        plan = self.plan(entity("transport-belt", 0), *boilers)
        result = self.builder(blocked={"boiler"}).ensure_plan(self.obs({"boiler": 9}), plan)
        self.assertEqual(result, WAIT)
        self.assertEqual(self.game.queries, BUILD_AHEAD_CHECKS)


class BlockingGame(Game):
    """The batch placement query (``can_place`` of several specs) rejects the given positions."""

    def __init__(self, root, positions):
        super().__init__(root)
        self.positions = positions

    def query(self, body):
        self.queries += 1
        blocked = [
            {"name": "transport-belt", "position": {"x": x, "y": 0}, "reason": "terrain_or_entity_collision"}
            for x in self.positions
            if f'\\"x\\":{x},' in body
        ]
        return {"ok": not blocked, "blocked": blocked}


class BuildBatchTests(BuildAheadTests):
    """One build_many round trip for every carried plan entity (deterministic_builder._affordable_builds)."""

    def names(self, action):
        return [(row["name"], row["position"]["x"]) for row in action["actions"]]

    def test_missing_items_are_passed_over_not_a_stop(self):
        catalog = dict(CATALOG.entities, **{"stone-furnace": {"type": "furnace"}, "splitter": {"type": "splitter"}})
        plan = self.plan(
            entity("transport-belt", 0),
            entity("pipe", 1),  # not carried: passed over
            entity("transport-belt", 2),
            entity("stone-furnace", 3),
            entity("inserter", 5),  # carried, but behind a passed-over entity: keeps plan order
            entity("splitter", 6),
        )
        builder = self.builder()
        builder.catalog = SimpleNamespace(fingerprint="c", entities=catalog)
        action = builder.ensure_plan(
            self.obs({"transport-belt": 5, "stone-furnace": 1, "inserter": 1, "splitter": 1}), plan
        )
        self.assertEqual(action["type"], "build_many")
        self.assertEqual(
            self.names(action),
            [("transport-belt", 0), ("transport-belt", 2), ("stone-furnace", 3), ("splitter", 6)],
        )
        self.assertTrue(all(row["type"] == "build" for row in action["actions"]))  # ordinary paid builds

    def test_waiting_entity_lets_all_carried_belts_go_in_one_trip(self):
        belts = [entity("transport-belt", x) for x in range(1, 9)]
        plan = self.plan(entity("inserter", 0), *belts, entity("inserter", 20))
        action = self.builder().ensure_plan(self.obs({"transport-belt": 8, "inserter": 0}), plan)
        self.assertEqual(action["type"], "build_many")
        self.assertEqual([x for _, x in self.names(action)], list(range(1, 9)))
        self.assertIn("waits for its item", action["reason"])
        self.assertEqual(self.bootstrap.calls, [("inserter", 2)])

    def test_rejected_placements_leave_the_batch(self):
        self.builder()
        self.game = BlockingGame(self.root, positions=(2,))
        builder = FactoryBuilder(self.game, self.bootstrap, CATALOG)
        plan = self.plan(*(entity("transport-belt", x) for x in range(4)))
        action = builder.ensure_plan(self.obs({"transport-belt": 4}), plan)
        self.assertEqual(action["type"], "build_many")
        self.assertEqual([x for _, x in self.names(action)], [0, 1, 3])

    def test_deferred_items_are_passed_over(self):
        builder = self.builder()
        rows = builder._affordable_builds(
            self.obs({"transport-belt": 2, "inserter": 2}),
            [entity("transport-belt", 0), entity("inserter", 1), entity("transport-belt", 2)],
            skipped=frozenset({"pipe"}),
        )
        self.assertEqual([r["position"]["x"] for r in rows], [0, 2])

    def test_batch_is_bounded(self):
        from factorio_agent.core.deterministic_game import BUILD_BATCH_LIMIT

        plan = self.plan(*(entity("transport-belt", x) for x in range(BUILD_BATCH_LIMIT + 8)))
        action = self.builder().ensure_plan(self.obs({"transport-belt": 100}), plan)
        self.assertEqual(len(action["actions"]), BUILD_BATCH_LIMIT)


class CraftReserveTests(BuildAheadTests):
    """Fleet all-1114-0256: the district's underground pair waited while build ahead placed its belts."""

    def catalog(self):
        entities = dict(CATALOG.entities, **{"underground-belt": {"type": "underground-belt"}})
        recipes = {
            "underground-belt": {
                "ingredients": [
                    {"type": "item", "name": "iron-plate", "amount": 10},
                    {"type": "item", "name": "transport-belt", "amount": 5},
                ],
                "products": [{"name": "underground-belt", "amount": 2}],
            }
        }
        return SimpleNamespace(fingerprint="c", entities=entities, recipes=recipes)

    def plan_with_pair(self, belts):
        pair = [
            dict(entity("underground-belt", 0), belt_to_ground_type="input"),
            dict(entity("underground-belt", 3), belt_to_ground_type="output"),
        ]
        return self.plan(*pair, *(entity("transport-belt", 10 + x) for x in range(belts)))

    def test_the_waiting_craft_keeps_its_carried_ingredients(self):
        builder = self.builder()
        builder.catalog = self.catalog()
        self.assertEqual(builder.craft_reserve("underground-belt", 2), {"iron-plate": 10, "transport-belt": 5})
        self.assertEqual(builder.craft_reserve("underground-belt", 3), {"iron-plate": 20, "transport-belt": 10})
        # 5 carried belts are the pair's craft: nothing is built ahead, the wait stands
        result = builder.ensure_plan(self.obs({"transport-belt": 5}), self.plan_with_pair(4))
        self.assertEqual(result, WAIT)
        self.assertEqual(self.bootstrap.calls, [("underground-belt", 2)])

    def test_belts_beyond_the_reserve_are_still_built_ahead(self):
        builder = self.builder()
        builder.catalog = self.catalog()
        action = builder.ensure_plan(self.obs({"transport-belt": 8}), self.plan_with_pair(6))
        self.assertEqual(action["type"], "build_many")
        self.assertEqual([x for _, x in BuildBatchTests.names(None, action)], [10, 11, 12])

    def test_a_catalog_without_the_recipe_reserves_nothing(self):
        builder = self.builder()
        self.assertEqual(builder.craft_reserve("underground-belt", 2), {})
        action = builder.ensure_plan(self.obs({"transport-belt": 5}), self.plan_with_pair(4))
        self.assertEqual(action["type"], "build_many")


class GroundItemGame(Game):
    """Placement fails (an item stack lies on the tile); the footprint survey finds only that stack."""

    def query(self, body):
        self.queries += 1
        if "find_entities_filtered" in body:
            stack = {"name": "item-on-ground", "position": {"x": 97.5, "y": -40.5}, "item": "firearm-magazine"}
            return {"ok": True, "world_id": "w", "ground": [dict(stack, quality="normal", count=1)]}
        return {"ok": False, "blocked": [{"name": "iron-chest", "reason": "terrain_or_entity_collision"}]}


class ChestOrderTests(BuildAheadTests):
    """Seeds 1024125955 / 1188507449 (long-1114-0039): the magazine row's chest blocked for good."""

    def test_ground_magazine_survey_and_paid_take_recheck_rounds(self):
        from factorio_agent.core.deterministic_game import DeterministicGame
        from test_v2_rocket_stages import LuaRuntime, _one_line

        if not LuaRuntime:
            self.skipTest("Lua runtime required")
        lua = LuaRuntime()
        lua.execute("""
function success(t)t.ok=true return t end
function failure(reason)return {ok=false,reason=reason}end
function pos(p)return p end
d={world_id="w"}
defines={build_check_type={manual_ghost=1}}
prototypes={entity={["iron-chest"]={collision_box={left_top={x=-.3,y=-.3},right_bottom={x=.3,y=.3}}}}}
stack={valid_for_read=true,name="firearm-magazine",count=2,health=1,quality={name="normal"},
 prototype={type="ammo",magazine_size=10},ammo=10}
drop={type="item-entity",name="item-on-ground",position={x=1.3,y=1.5},stack=stack,
 destroy=function()destroyed=true end}
s={find_entities_filtered=function()return {drop}end,can_place_entity=function()return true end}
function target(p,name)if name==drop.name then return drop end end
held=0
a={valid=true,get_main_inventory=function()return {insert=function(v)held=held+1 return 1 end}end}
helpers={json_to_table=function()return args end}
""")
        builder = self.builder()
        game = DeterministicGame.__new__(DeterministicGame)
        game.backend = "assisted"
        game._record_action = lambda action, result: result
        game.query = lambda body: dict(lua.execute(_one_line(body)))
        builder.game = game
        chest = entity("iron-chest", 1.5, 1.5)
        lua.globals().args = lua.table_from(chest, recursive=True)
        for change in ("stack.ammo=9", "stack.health=.5", "stack.quality.name='rare'"):
            lua.execute(change)
            self.assertIsNone(builder._recover_ground_items(dict(world_id="w"), chest))
            lua.execute("stack.ammo=10;stack.health=1;stack.quality.name='normal'")

        # Capture the actual survey and convert its Lua result into a game response.
        def survey(body):
            result = lua.execute(_one_line(body))
            return dict(ok=result.ok, world_id=result.world_id, ground=[dict(result.ground[1])])

        game.query = survey
        action = builder._recover_ground_items(dict(world_id="w"), chest)
        action["position"] = dict(action["position"])
        self.assertEqual(action["count"], 2)
        lua.globals().args = lua.table_from(action, recursive=True)
        game.query = lambda body: lua.execute(_one_line(body))
        lua.execute("stack.ammo=7")
        self.assertFalse(game.act(action).ok)
        self.assertEqual(lua.eval("held"), 0)
        lua.execute("stack.ammo=10")
        self.assertEqual(game.act(action).moved, 1)
        self.assertEqual(lua.eval("stack.count"), 1)
        self.assertIsNone(lua.eval("destroyed"))
        self.assertEqual(game.act(action).moved, 1)
        self.assertTrue(lua.eval("destroyed"))
        self.assertEqual(lua.eval("held"), 2)

    def row(self):
        arm = dict(entity("inserter", 97.5, -39.5), direction=8)
        chest = entity("iron-chest", 97.5, -40.5)
        pole = entity("small-electric-pole", 96.5, -39.5)
        return arm, chest, pole

    def test_a_chest_is_built_before_the_inserter_that_drops_into_it(self):
        from factorio_agent.core.deterministic_builder import containers_before_their_inserters

        arm, chest, pole = self.row()
        belt = entity("transport-belt", 90.5, -30.5)
        self.assertEqual(containers_before_their_inserters([belt, arm, chest, pole]), [belt, chest, arm, pole])
        aside = entity("iron-chest", 99.5, -39.5)  # not on the inserter's axis: order kept
        self.assertEqual(containers_before_their_inserters([arm, aside]), [arm, aside])
        builder = self.builder()
        action = builder.ensure_plan(self.obs({"inserter": 1, "iron-chest": 1}), self.plan(arm, chest, pole))
        first = action["actions"][0] if action["type"] == "build_many" else action
        self.assertEqual((first["name"], first["position"]), ("iron-chest", chest["position"]))

    def test_items_lying_on_a_reserved_tile_are_picked_up_first(self):
        _, chest, _ = self.row()
        builder = self.builder()
        builder.game = GroundItemGame(self.root)
        action = builder.ensure_plan(self.obs({"iron-chest": 1}), self.plan(chest))
        self.assertEqual(
            (action["type"], action["item"], action["position"]), ("take", "firearm-magazine", chest["position"])
        )
        self.assertIn("reserved iron-chest tile", action["reason"])


if __name__ == "__main__":
    unittest.main()
