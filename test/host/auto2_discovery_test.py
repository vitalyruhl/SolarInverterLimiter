"""Verify the MQTT select templates with a [MOCKED!] HA clock."""
import json
from pathlib import Path
import unittest

import jinja2


class OperatingModeDiscovery(unittest.TestCase):
    def test_select_round_trip(self):
        source = Path(__file__).resolve().parents[2] / "docs/home-assistant/mqtt-discovery.json"
        discovery = json.loads(source.read_text(encoding="utf-8"))
        cfg = discovery["homeassistant/select/energy_review_20261031/solar_limiter_operating_mode/config"]
        modes = {
            "Automatik": "automatic",
            "Auto2": "auto2",
            "Hausverbrauch folger": "household_follow",
            "Batterie-lade-Vorrang": "charge_priority",
            "PV-Folger": "pv_follow",
        }
        self.assertEqual(cfg["options"], list(modes))
        self.assertEqual(cfg["default_entity_id"], "select.solar_limiter_operating_mode")
        self.assertEqual(cfg["state_topic"], "SolarLimiter/Control/Mode")
        self.assertEqual(cfg["command_topic"], "SolarLimiter/Control/Mode/set")
        self.assertFalse(cfg["retain"])
        self.assertFalse(cfg["optimistic"])
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.globals.update(now=lambda: 1800000000, as_timestamp=lambda stamp: stamp)
        env.filters["to_json"] = json.dumps
        available = env.from_string(next(item["value_template"] for item in cfg["availability"]
                                         if item["topic"] == cfg["state_topic"]))
        state = env.from_string(cfg["value_template"])
        command = env.from_string(cfg["command_template"])
        for label, wire in modes.items():
            with self.subTest(mode=wire):
                self.assertEqual(available.render(value=wire), "online")
                self.assertEqual(state.render(value=wire), label)
                self.assertEqual(json.loads(command.render(value=label)),
                                 {"mode": wire, "expires_at": 1800000030})
        self.assertEqual(available.render(value="Auto2"), "offline")
        self.assertEqual(state.render(value="Auto2"), "")


if __name__ == "__main__":
    unittest.main()
