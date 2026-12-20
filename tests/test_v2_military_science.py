import unittest
from types import SimpleNamespace as NS
from factorio_agent.military_science import feed, PACK, AMMO, BANK, operate, THIRD, TECH


class MilitaryTests(unittest.TestCase):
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
