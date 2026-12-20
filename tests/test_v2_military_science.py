import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
from factorio_agent.military_science import feed, PACK, AMMO, BANK, operate, THIRD, TECH, flight_operate
from factorio_agent.jobs import RESEARCH_CAPABILITIES


class MilitaryTests(unittest.TestCase):
    def test_flight_bank_triples_pack_machines_without_stopping_existing_labs(self):
        from factorio_agent import military_science as ms

        ex = NS(
            game=NS(query=lambda _: dict(ok=True, done=False, remaining=["damage"])),
            site=NS(military_capacity=object()),
        )
        obs = dict(tick=100)
        original = list(BANK)
        with (
            patch.object(ms, "queue_action", return_value=None),
            patch.object(ms, "_labs", return_value=["lab"]),
            patch.object(ms, "feed", return_value={"type": "science_round"}) as feed_round,
            patch.object(ms.bank, "run_bank") as run,
        ):
            run.return_value = dict(status="blocked", reason="production_science_no_connected_site")
            flight_operate(ex, obs, {}, {}, original)
            feed_round.assert_called_once_with(ex, obs, original, ["lab"])
            flight_operate(ex, obs, {}, {}, original)
            self.assertEqual(run.call_count, 1)
            obs["tick"] += 3600
            run.side_effect = lambda ex, obs, owner, bank, survey, site, run: run(ex, obs, {}, {}, list(bank))
            flight_operate(ex, obs, {}, {}, original)
            self.assertEqual(feed_round.call_args.args[2].count(PACK), 6)
            self.assertEqual(original, list(BANK))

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
