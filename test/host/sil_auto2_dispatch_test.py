"""[MOCKED!] Synthetic quarter-hours through the production read-only planner."""

import importlib.util
import math
from pathlib import Path
import random
import unittest


path = Path(__file__).resolve().parents[2] / "docs/home-assistant/sil_auto2_dispatch.py"
spec = importlib.util.spec_from_file_location("sil_auto2_dispatch", path)
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)


class DispatchTests(unittest.TestCase):
    def test_solar_shift_has_an_opportunity_cost_and_a_margin(self):
        # 500 DC W can supply 450 W directly or store 101.25 AC Wh in 15 minutes.
        def compare(later_price):
            return dispatch.plan([0.18, later_price], [500, 0], [550, 550], 0, 1000)

        direct, later = compare(0.25)
        self.assertEqual(direct["direct"], 450)
        self.assertEqual(direct["paid"], 0)
        self.assertEqual(later["discharge"], 0)
        shift, release = compare(0.26)
        self.assertEqual(shift["reason"], "shift")
        self.assertAlmostEqual(shift["charge"], 450)
        self.assertAlmostEqual(shift["paid"], 101.25)
        self.assertEqual(shift["free"], 0)
        self.assertAlmostEqual(shift["direct"], 0)
        self.assertAlmostEqual(release["discharge"], 405)
        self.assertAlmostEqual(release["available"], 0)

    def test_target_caps_paid_shift_but_not_surplus(self):
        # Full DC capacity 1000 Wh gives 855 AC Wh above 5% reserve.
        prices = [0.1] + [0.5] * 4
        loads = [1000] * 5
        first = dispatch.plan(prices, [1000, 0, 0, 0, 0], loads, 650, 1000)[0]
        self.assertAlmostEqual(first["paid"], 25)
        self.assertAlmostEqual(first["available"], 675)
        low = dispatch.plan(prices, [1000, 0, 0, 0, 0], loads, 650, 1000, target=70)[0]
        self.assertEqual(low["charge"], 0)
        excess = dispatch.plan([0.14], [1800], [100], 810, 1000)[0]
        self.assertAlmostEqual(excess["free"], 45)
        self.assertAlmostEqual(excess["available"], 855)
        self.assertEqual(excess["reason"], "surplus")

    def test_future_free_solar_makes_headroom_valuable(self):
        # The same evening load must not reserve energy twice.
        def scenario(midday):
            return dispatch.plan([0.12, 0.1, 0.4], [0, midday, 0], [500, 100, 500], 100, 1000)

        dark = scenario(None)
        self.assertEqual(dark[0]["reason"], "hold")
        self.assertFalse(dark[1]["solar_known"])
        self.assertTrue(dark[2]["solar_known"])
        self.assertEqual(dark[1]["charge"], 0)
        self.assertEqual(dark[2]["discharge"], 400)
        sunny = scenario(600)
        self.assertEqual(sunny[0]["discharge"], 400)
        self.assertAlmostEqual(sunny[1]["free"], 121.5)
        self.assertEqual(sunny[2]["discharge"], 400)

    def test_fractional_first_slot_and_reserve_latch(self):
        first, second = dispatch.plan([0.2, 0.1], [0, 0], [900, 900], 60, 1000, first_hours=0.1)
        self.assertAlmostEqual(first["discharge"], 600)
        self.assertFalse(first["enabled"])
        self.assertEqual(second["discharge"], 0)
        first, second, third = dispatch.plan(
            [0.3, 0.3, 0.3], [0, 100, 0], [900, 100, 900], 10, 1000, enabled=False)
        self.assertEqual(first["reason"], "reserve")
        self.assertTrue(second["enabled"])
        self.assertAlmostEqual(third["discharge"], 121)

    def test_partial_charge_counts_surplus_before_displaced_direct_pv(self):
        first, later = dispatch.plan([0.1, 0.6], [1000, 0], [600, 1000], 0, 1000,
                                     first_hours=0.1, charge_limit=600)
        # 900 AC W PV minus 500 W usable now gives 36 free AC Wh in 6 minutes.
        self.assertAlmostEqual(first["free"], 36)
        self.assertAlmostEqual(first["paid"], 18)
        self.assertAlmostEqual(first["direct"], 300)
        self.assertAlmostEqual(first["charge"], 600)
        self.assertAlmostEqual(later["discharge"], 216)
        self.assertAlmostEqual(later["available"], 0)

    def test_same_later_demand_is_not_funded_twice(self):
        early, late, release = dispatch.plan(
            [0.2, 0.1, 0.5], [500, 500, 0], [550, 550, 500], 0, 1000)
        self.assertEqual(early["paid"], 0)
        self.assertAlmostEqual(late["paid"], 100)
        self.assertAlmostEqual(release["discharge"], 400)
        self.assertAlmostEqual(release["available"], 0)

    def test_fixed_intent_uses_actual_solar_and_demand(self):
        # A smaller realized load creates unavoidable surplus, even on a discharge intent.
        row = dispatch.realize(0.4, 1000, 550, 100, 1000, {"charge": 0, "discharge": 900})
        self.assertEqual(row["direct"], 450)
        self.assertAlmostEqual(row["charge"], 450)
        self.assertEqual(row["free"], 101.25)
        self.assertEqual(row["discharge"], 0)
        row = dispatch.realize(0.4, 500, 1400, 100, 1000, {"charge": 0, "discharge": 250})
        self.assertEqual(row["direct"], 450)
        self.assertEqual(row["discharge"], 250)
        row = dispatch.realize(0.4, 500, 550, 0, 1000, {"charge": 900, "discharge": 0}, charge_limit=100)
        self.assertAlmostEqual(row["charge"], 100)
        self.assertAlmostEqual(row["direct"], 350)

    def test_nonpositive_price_preserves_pv_for_storage(self):
        for price in (-0.1, 0):
            first = dispatch.plan([price], [500], [800], 150, 1000)[0]
            replay = dispatch.realize(price, 500, 800, 150, 1000, {"charge": 0, "discharge": 800})
            for row in (first, replay):
                self.assertEqual(row["reason"], "price_stop")
                self.assertEqual(row["direct"] + row["discharge"], 0)
                self.assertEqual(row["paid"], 0)
                self.assertAlmostEqual(row["charge"], 450)

    def test_replay_of_forecast_preserves_energy_and_constraints(self):
        rng = random.Random(42)
        prices = [rng.choice([-0.01, 0.1, 0.15, 0.32, 0.6]) for _ in range(144)]
        solar = [rng.choice([None, 0, 150, 1000, 3000]) for _ in prices]
        loads = [rng.randrange(2100) for _ in prices]
        stock, enabled = 300.0, True
        options = dict(limit=650, offset=120, charge_limit=480, on=12, off=7)
        result = dispatch.plan(prices, solar, loads, stock, 1100, first_hours=0.04, **options)
        self.assertEqual(len(result), 144)
        for index, row in enumerate(result):
            hours = 0.25 if index else 0.04
            actual = dispatch.realize(prices[index], solar[index], loads[index], stock, 1100, row,
                                      hours=hours, enabled=enabled, **options)
            for key in ("charge", "discharge", "direct", "available", "free", "paid"):
                self.assertAlmostEqual(row[key], actual[key])
                self.assertGreaterEqual(row[key], 0)
            self.assertLessEqual(row["available"], 1100 * 0.93 * 0.9 + 1e-7)
            self.assertLessEqual(row["charge"], 480 + 1e-7)
            self.assertEqual(row["charge"] * row["discharge"], 0)
            demand = min(650, max(0, loads[index] - 120))
            self.assertLessEqual(row["direct"] + row["discharge"], demand + 1e-7)
            self.assertLessEqual(row["direct"] / 0.9 + row["charge"] / 0.9, (solar[index] or 0) + 1e-7)
            self.assertAlmostEqual(row["free"] + row["paid"], row["charge"] * hours * 0.9)
            self.assertAlmostEqual(stock + (row["charge"] * 0.9 - row["discharge"]) * hours,
                                   row["available"])
            stock, enabled = row["available"], row["enabled"]

    def test_invalid_inputs(self):
        for prices, solar, loads in (([0.3], [], [100]), ([0.3] * 145, [0] * 145, [100] * 145),
                                     ([math.nan], [0], [100]), ([0.2], [math.inf], [100])):
            with self.assertRaises(ValueError):
                dispatch.plan(prices, solar, loads, 0, 1000)
        for kwargs in ({"first_hours": 0}, {"first_hours": 0.3}, {"on": 5}, {"target": 110}):
            with self.assertRaises(ValueError):
                dispatch.plan([0.2], [100], [100], 0, 1000, **kwargs)


if __name__ == "__main__":
    unittest.main()
