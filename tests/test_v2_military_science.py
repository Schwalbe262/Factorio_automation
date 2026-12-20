import unittest
from types import SimpleNamespace as NS
from factorio_agent.military_science import feed, PACK, AMMO, BANK, operate, THIRD, TECH, flight_operate
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class MilitaryTests(unittest.TestCase):
    def test_freighter_weapons_uses_research_slot_and_remaining_native_upgrades(self):
        self.assertIn("freighter_weapons", RESEARCH_CAPABILITIES)
        remaining = ["physical-projectile-damage-5", "weapon-shooting-speed-4"]
        ex = NS(game=NS(query=lambda _: dict(ok=True, done=False, remaining=remaining)))
        self.assertEqual(flight_operate(ex, {}, {}, {}, [])["technologies"], remaining)

    def test_reserve_for_perimeter(self):
        machine = dict(recipe=PACK, inventory={})
        plant = NS(proof=lambda *a, **kw: dict(native=dict(output_full_magazines=109)))
        ex = NS(
            catalog=NS(recipes={PACK: dict(ingredients=[dict(name=AMMO, amount=1)])}), _piercing_factory=lambda: plant
        )
        self.assertEqual(feed(ex, dict(inventory={}), [machine], [])["status"], "waiting")
        self.assertEqual(BANK.count(PACK), 2)

    def test_damage_order(self):
        for third, name in [(False, THIRD), (True, TECH)]:
            ex = NS(game=NS(query=lambda _: dict(ok=True, done=False, third=third)))
            self.assertEqual(operate(ex, {}, {}, {}, [])["technologies"], [name])

    def test_round_splits_inputs_and_delivers_new_output_once(self):
        recipes = {PACK: dict(ingredients=[dict(name="grenade", amount=1)])}
        machines = [
            dict(
                recipe=PACK,
                name="assembling-machine-2",
                inventory={},
                unit_number=i,
                position=dict(x=i, y=0),
                output_inventory={PACK: 6},
            )
            for i in (1, 2)
        ]
        labs = [
            dict(
                name="lab",
                unit_number=i,
                position=dict(x=i, y=1),
                inventory={"automation-science-pack": 5, "logistic-science-pack": 5},
            )
            for i in (3, 4)
        ]
        obs = dict(inventory={"grenade": 5}, world_id="w")
        action = feed(NS(catalog=NS(recipes=recipes)), obs, machines, labs)
        self.assertEqual(action["type"], "science_round")
        self.assertEqual([m["count"] for m in action["moves"]], [6, 6, 5, 5, 3, 2])
        self.assertEqual([m["unit_number"] for m in action["moves"]], [1, 2, 3, 4, 1, 2])
        self.assertEqual(obs["inventory"], {"grenade": 5})
