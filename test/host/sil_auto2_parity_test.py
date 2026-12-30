"""[MOCKED!] Compare the C++ host executable with the native HA dispatch module.

Run with the path to the executable built from auto2_dispatch_test.cpp.
"""

import importlib.util
import math
from pathlib import Path
import random
import subprocess
import sys


path = Path(__file__).resolve().parents[2] / "docs/home-assistant/sil_auto2_dispatch.py"
spec = importlib.util.spec_from_file_location("sil_auto2_dispatch", path)
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)


def cases():
    yield [0.18, 0.25], [500, None], [550, 550], 0, 1000, {}
    yield [0.18, 0.26], [500, None], [550, 550], 0, 1000, {}
    yield [0.1] + [0.5] * 4, [1000, 0, 0, 0, 0], [1000] * 5, 650, 1000, {}
    yield [0.1, 0.5], [1000, 0], [600, 1000], 0, 1000, dict(first_hours=0.1, charge_limit=600)
    yield [0.3] * 3, [0, 100, 0], [900, 100, 900], 10, 1000, dict(enabled=False)
    yield [0, -0.3, 0.3], [0, 1900, None], [500] * 3, 810, 1000, {}
    yield [0.12, 0.1, 0.4], [0, 600, 0], [500, 100, 500], 100, 1000, {}
    yield [0.12, 0.1, 0.4], [0, None, 0], [500, 100, 500], 100, 1000, {}
    rng = random.Random(512)
    for i in range(32):
        length = 144 if i < 24 else rng.randrange(1, 144)
        prices = [rng.choice([-0.01, 0, 0.1, 0.18, 0.25, 0.32, 0.59]) if i % 2
                  else rng.randrange(-100000, 700000) / 1e6 for _ in range(length)]
        solar = [rng.choice([None, 0, rng.randrange(2500)]) for _ in prices]
        loads = [rng.randrange(1800) for _ in prices]
        options = dict(first_hours=rng.randrange(1, 901) / 3600, target=rng.choice([60, 80, 100]),
                       charge_limit=rng.choice([300, 1800]), limit=rng.choice([500, 900]),
                       enabled=bool(i % 3), margin=rng.choice([0, 0.05, 0.1]))
        yield prices, solar, loads, rng.randrange(5800), 131.25 * 51.38, options


def check(executable):
    instructions, expected = [], []
    for case, (prices, solar, loads, stock, capacity, options) in enumerate(cases()):
        config = dict(target=80, margin=0.05, limit=900, offset=100, off=5, on=8,
                      charge_limit=1800, enabled=True, first_hours=0.25)
        config.update(options)
        result = dispatch.plan(prices, solar, loads, stock, capacity, **config)
        instructions.append([len(prices), stock, capacity, config["target"], config["margin"],
                             config["limit"], config["offset"], config["off"], config["on"],
                             config["charge_limit"], int(config["enabled"])])
        for i, row in enumerate(result):
            instructions.append([prices[i], -1 if solar[i] is None else solar[i], loads[i],
                                 config["first_hours"] if i == 0 else 0.25])
            expected.append((case, i, row))
    payload = "".join(" ".join(map(str, line)) + "\n" for line in instructions)
    process = subprocess.run([str(Path(executable).resolve()), "--parity"], input=payload,
                             text=True, capture_output=True, check=True, timeout=30)
    rows = process.stdout.splitlines()
    if len(rows) != len(expected):
        raise AssertionError(f"Expected {len(expected)} output rows, received {len(rows)}")
    failures = []
    for (case, index, reference), line in zip(expected, rows):
        *powers, reason = line.split()
        for key, actual in zip(("charge", "discharge", "available"), powers):
            if not math.isclose(float(actual), reference[key], abs_tol=0.01, rel_tol=0):
                failures.append((case, index, key, reference[key], actual))
        if reason != reference["reason"]:
            failures.append((case, index, "reason", reference["reason"], reason))
    if failures:
        raise AssertionError(f"{len(failures)} differences. First ten: {failures[:10]}")
    print(f"[MOCKED!] Auto2 parity passed for {len(rows)} slots, including all reason codes.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Pass the Auto2 host executable as the only argument")
    check(sys.argv[1])
