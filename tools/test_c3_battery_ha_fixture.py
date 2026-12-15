"""Render the actual offline HA package templates; does not open a socket."""

import unittest
from pathlib import Path

import jinja2
import yaml


class FixtureLoader(yaml.SafeLoader):
    pass


FixtureLoader.add_constructor("!secret", lambda loader, n: loader.construct_scalar(n))
PACKAGE = yaml.load(
    (
        Path(__file__).resolve().parents[1]
        / "homeassistant/audiopro_c3_battery.yaml.example"
    ).read_text(),
    Loader=FixtureLoader,
)
RESOURCE = PACKAGE["rest"][0]
VALIDATE = RESOURCE["sensor"][0]["value_template"]
PERCENT = PACKAGE["template"][0]["sensor"][0]
AUTO = PACKAGE["automation"][0]
RECOVER, WARN = AUTO["actions"][0]["choose"]
FEED = "sensor.audio_pro_c3_battery_feed"
LATCH = "input_boolean.audiopro_c3_battery_notice_sent"


def state(percent=None, power=None, age=None, low=False):
    return {
        "percent": percent,
        "external_power": power,
        "sample_age_s": age,
        "mcu_low": low,
    }


class BatteryFixture(unittest.TestCase):
    def setUp(self):
        self.payload = {}
        self.states = {FEED: "unavailable", LATCH: "off"}
        self.env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        self.env.globals.update(
            is_state=lambda entity, value: self.states.get(entity) == value,
            state_attr=lambda entity, attr: (
                self.payload.get(attr) if entity == FEED else None
            ),
        )

    def render(self, template, **kwargs):
        return (
            self.env.from_string(template)
            .render(feed=FEED, latch=LATCH, **kwargs)
            .strip()
        )

    def feed(self, payload):
        self.payload = payload
        self.states[FEED] = self.render(VALIDATE, value_json=payload)

    def evaluated_action(self):
        outer = AUTO["conditions"][0]["value_template"]
        if self.render(outer) == "True":
            for branch, name in [(RECOVER, "recover"), (WARN, "warn")]:
                if self.render(branch["conditions"][0]["value_template"]) == "True":
                    self.states[LATCH] = "on" if name == "warn" else "off"
                    return name
        return None

    def test_exact_contract_rejects_bad_types_extra_keys_and_fake_percent(self):
        for bad in [
            None,
            [],
            {},
            {"error": 403},
            state("100", False, 0),
            state(True, False, 0),
            state(101, False, 0),
            state(-1, False, 0),
            state(15, "false", 0),
            state(15, False, -1),
            state(15, False, None),
            state(None, False, 0),
            state(15, False, True),
            state(15, False, 0, "true"),
            {**state(15, False, 0), "playing": "unused"},
        ]:
            with self.subTest(payload=bad):
                self.feed(bad)
                self.assertEqual(self.states[FEED], "invalid")
        self.assertEqual(self.render(VALIDATE), "invalid")
        self.feed(state())
        self.assertEqual(self.states[FEED], "ready")
        self.assertEqual(self.render(PERCENT["availability"]), "False")
        for actual in [0, 100]:
            self.feed(state(actual, False, 0))
            self.assertEqual(self.render(PERCENT["availability"]), "True")
            self.assertEqual(self.render(PERCENT["state"]), str(actual))

    def test_low_hysteresis_restart_unavailable_and_double_notice(self):
        for percent, age, power, expected in [
            (16, 0, False, None),
            (15, 121, False, None),
            (15, 120, None, None),
            (15, 120, True, None),
            (15, 120, False, "warn"),
            (14, 0, False, None),
            (18, 0, False, None),
            (20, 0, True, None),
            (21, 121, False, None),
        ]:
            self.feed(state(percent, power, age))
            self.assertEqual(self.evaluated_action(), expected)
        self.states[FEED] = "unavailable"
        self.assertIsNone(self.evaluated_action())
        self.assertEqual(self.states[LATCH], "on")
        self.feed(state(15, False, 0))
        self.assertIsNone(self.evaluated_action())
        self.feed(state(21, True, 0))
        self.assertEqual(self.evaluated_action(), "recover")
        self.feed(state(15, False, 0))
        self.assertEqual(self.evaluated_action(), "warn")

    def test_explicit_mcu_alert_without_level_only_on_confirmed_battery(self):
        self.feed(state(None, None, None, True))
        self.assertIsNone(self.evaluated_action())
        self.feed(state(None, False, None, True))
        self.assertEqual(self.evaluated_action(), "warn")
        message = WARN["sequence"][0]["data"]["message"]
        self.assertIn("Колонка сообщила", self.render(message))
        self.feed(state(15, False, 0))
        self.assertIn("15%", self.render(message))
        self.feed(state(21, False, 0, True))
        self.assertIsNone(self.evaluated_action())

    def test_tls_single_poll_startup_trigger_restore_and_stable_notification_id(self):
        self.assertEqual(len(PACKAGE["rest"]), 1)
        self.assertTrue(RESOURCE["verify_ssl"])
        self.assertEqual(RESOURCE["resource"], "c3_battery_status_url")
        self.assertEqual(
            RESOURCE["headers"]["Authorization"], "c3_battery_read_authorization"
        )
        self.assertNotIn("initial", PACKAGE["input_boolean"][LATCH.split(".")[1]])
        self.assertIn({"trigger": "homeassistant", "event": "start"}, AUTO["triggers"])
        self.assertEqual(
            RECOVER["sequence"][1]["data"]["notification_id"],
            WARN["sequence"][0]["data"]["notification_id"],
        )


if __name__ == "__main__":
    unittest.main()
