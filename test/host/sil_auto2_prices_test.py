"""[MOCKED!] Offline Auto2 calibration against synthetic UTC price schedules."""
import importlib.util
import json
from pathlib import Path
import unittest


path = Path(__file__).resolve().parents[2] / "docs/home-assistant/sil_auto2_prices.py"
spec = importlib.util.spec_from_file_location("sil_auto2_prices", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
calibrate = module.calibrate
DAY = 86400
START = 21000 * DAY


def schedule(now, target, prices, origin=2, **changes):
    origins = origin if isinstance(origin, list) else [origin] * len(prices)
    return dict(dict(t=target, r=now, d=900, n=len(prices), p=prices, o=origins,
                     tariff_aligned=True, held=False), **changes)


class PriceTests(unittest.TestCase):
    def setUp(self):
        self.memory = {}

    def test_last_quote_distinct_from_first_in_band(self):
        target = START + 8 * 3600
        for i, raw in enumerate(([400000, 500000], [350000, 510000])):
            at = START + i * 900
            calibrate(self.memory, at, schedule(at, target, raw))
        for i in (2, 3):
            at = START + i * 900
            _, stats = calibrate(self.memory, at, schedule(at, target, [390000, 490000], 1))
        self.assertEqual(stats[0]['bias'], -1)
        self.assertEqual(module.last_stats(self.memory),
                         dict(n=2, up=1, down=1, days=1, bias=1, mae=3))

    def test_final_confirmation_after_gap_does_not_count_as_last_minute(self):
        target = START + 5 * 3600
        calibrate(self.memory, START, schedule(START, target, [400000]))
        at = START + 7200
        calibrate(self.memory, at, schedule(at, target, [390000], 1))
        self.assertEqual(module.last_stats(self.memory)['n'], 0)

    def pair(self, day, error, count=8):
        now = START + day * DAY
        target = now + 3600
        errors = error if isinstance(error, list) else [error] * count
        raw = [-200000] * len(errors)
        final = [p + e for p, e in zip(raw, errors)]
        calibrate(self.memory, now, schedule(now, target, raw))
        adjusted, stats = calibrate(self.memory, now + 60, schedule(now + 60, target, final, 1))
        self.assertEqual(adjusted, final)
        return stats[0]

    def test_exact_target_band_boundaries_and_first_market_publication(self):
        target = START + 2 * DAY
        for hours, raw in [(36, -300000), (24, -250000), (12, -200000)]:
            now = target - hours * 3600
            for delay, price in [(0, raw), (60, 990000)]:
                packet = schedule(now + delay, target, [price])
                calibrate(self.memory, now + delay, packet)
                self.memory = json.loads(json.dumps(self.memory))
        now = target - 6 * 3600
        # A shifted schedule must match the delivery timestamp, not the array index.
        packet = schedule(now, target - 900, [1, -190000], [0, 1])
        values, stats = calibrate(self.memory, now, packet)
        self.assertEqual(values, [1, -190000])
        self.assertEqual([s["n"] for s in stats], [1, 1, 1])
        self.assertEqual([s["bias"] for s in stats], [1, 6, 11])
        self.assertEqual([s["old_mae"] for s in stats], [.4, 4.75, 8])
        self.assertIsNone(stats[0]["model_mae"])
        for delay, origin in [(60, 1), (120, 2), (180, 1)]:
            _, again = calibrate(self.memory, now + delay, schedule(now + delay, target, [1], origin))
            self.assertEqual(again, stats)

    def test_unknown_held_invalid_delayed_and_duplicate_inputs_cannot_train(self):
        target = START + 3600
        forecast = schedule(START, target, [120000])
        for change in ({"held": True}, {"tariff_aligned": False}, {"r": START + 1},
                       {"o": [0]}, {"d": 3600}, {"n": 2}, {"t": target + 1}):
            memory = {}
            calibrate(memory, START, dict(forecast, **change))
            _, stats = calibrate(memory, START + 900, schedule(START + 900, target, [150000], 1))
            self.assertEqual(stats[0]["n"], 0)
        calibrate(self.memory, START, forecast)
        saved = json.dumps(self.memory)
        for now, frame in [(START + 60, forecast), (START + 120, {}),
                           (START + 180, schedule(START + 180, target, [1], 1, held=True))]:
            _, stats = calibrate(self.memory, now, frame)
            self.assertEqual(json.dumps(self.memory), saved)
            self.assertEqual(stats[0]["n"], 0)
        _, stats = calibrate(self.memory, START + 240, schedule(START + 240, target, [150000], 1))
        self.assertEqual(stats[0]["bias"], 3)

    def test_clustered_samples_and_prospective_qualification(self):
        self.assertEqual(self.pair(0, -20000, 40)["offset"], 0)
        for day in range(1, 7):
            self.assertEqual(self.pair(day, -20000)["offset"], 0)
        stat = self.pair(7, -20000)
        self.assertEqual((stat["days"], stat["n"], stat["mae"]), (8, 96, 2))
        self.assertLess(stat["model_mae"], stat["mae"])
        self.assertTrue(-2 < stat["offset"] < 0)
        now = START + 8 * DAY
        packet = schedule(now, now + 900, [-200000] * 3, [0, 1, 2])
        prices, _ = calibrate(self.memory, now, packet)
        self.assertEqual(prices, [-200000, -200000, -200000 + round(stat["offset"] * 10000)])
        self.assertEqual(packet["p"], [-200000] * 3)
        values, _ = calibrate(self.memory, now + 60, schedule(now + 60, now + 37 * 3600, [-200000]))
        self.assertEqual(values, [-200000])

    def test_market_first_and_missed_delivery_cannot_be_backfilled(self):
        target = START + 900
        calibrate(self.memory, START, schedule(START, target, [50000], 1))
        calibrate(self.memory, START + 60, schedule(START + 60, target, [10000, 20000]))
        _, stats = calibrate(self.memory, START + 120, schedule(START + 120, target, [60000], 1))
        self.assertEqual(stats[0]["n"], 0)
        self.assertEqual(calibrate(self.memory, START + 180, None)[0], [])
        now = START + 3 * 3600
        _, stats = calibrate(self.memory, now, schedule(now, target + 900, [30000], 1))
        self.assertEqual(stats[0]["n"], 0)

    def test_premium_is_frozen_at_issue_and_unqualified_trials_stay_raw(self):
        for day in range(10):
            now = START + day * DAY
            target = now + 900
            calibrate(self.memory, now, schedule(now, target, [-100000]), premiums=(7, 8, 9))
            _, stats = calibrate(self.memory, now + 60, schedule(now + 60, target, [-90000], 1))
        first = stats[0]
        self.assertEqual((first["days"], first["old_mae"], first["offset"]), (10, .3, 0))
        self.assertIsNone(first["model_mae"])

    def test_validation_rejects_reversals_and_never_uses_later_data(self):
        for day in range(8):
            stat = self.pair(day, 20000 if day < 5 else -20000)
        self.assertGreater(stat["model_mae"], stat["mae"])
        self.assertEqual(stat["offset"], 0)
        for day in range(8, 22):
            stat = self.pair(day, -20000)
        self.assertLess(stat["offset"], 0)
        back, stats = calibrate(self.memory, START, schedule(START, START + 900, [12345]))
        self.assertEqual(back, [12345])
        self.assertEqual(stats[0]["n"], 0)
        _, stats = calibrate(self.memory, START + 60 * DAY, {})
        self.assertEqual(stats[0]["n"], 0)

    def test_outliers_do_not_dominate_and_offset_is_capped(self):
        for day in range(9):
            stat = self.pair(day, [20000] * 7 + [-500000])
        self.assertTrue(0 < stat["offset"] < 2)
        self.memory = {}
        for day in range(9):
            stat = self.pair(day, 200000)
        self.assertEqual(stat["offset"], 3)

    def test_dense_history_round_trip_and_size(self):
        for step in range(60):
            now = START + step * DAY // 2
            calibrate(self.memory, now, schedule(now, now + 900, [-2000000] * 144))
            _, stats = calibrate(self.memory, now + 60, schedule(now + 60, now + 900, [10000000] * 48, 1))
        encoded = json.dumps(self.memory, separators=(",", ":"), allow_nan=False)
        self.assertLess(len(encoded), 130000)
        self.assertEqual(json.loads(encoded), self.memory)
        for stat in stats:
            self.assertTrue(21 <= stat["days"] <= 24)
            self.assertGreaterEqual(stat["n"], 21 * 96)


if __name__ == "__main__":
    unittest.main()
