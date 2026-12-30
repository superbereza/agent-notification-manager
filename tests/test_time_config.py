import pathlib
import tempfile
import unittest

from helpers import at
from agent_notification_manager.config import load_config, load_subs, ConfigError
from agent_notification_manager.timeparse import parse_at, parse_duration, in_hours, TimeError


class Times(unittest.TestCase):
    now = at("2030-01-10 12:00")

    def test_clock_time_is_today_or_tomorrow(self):
        self.assertEqual(parse_at("18:00", self.now, "UTC"), at("2030-01-10 18:00"))
        self.assertEqual(parse_at("09:30", self.now, "UTC"), at("2030-01-11 09:30"))
        self.assertEqual(parse_at("18:00", self.now, "Europe/Moscow"), at("2030-01-10 15:00"))

    def test_iso(self):
        self.assertEqual(parse_at("2030-02-01T10:00", self.now, "Europe/Moscow"), at("2030-02-01 07:00"))
        self.assertEqual(parse_at("2030-02-01T10:00+02:00", self.now, "UTC"), at("2030-02-01 08:00"))
        self.assertEqual(parse_at("2030-02-01 10:00", self.now, "UTC"), at("2030-02-01 10:00"))

    def test_bad_times(self):
        for bad in ("2020-01-01T10:00", "25:00", "2030-02-01", "soon", "", "18"):
            with self.assertRaises(TimeError, msg=bad):
                parse_at(bad, self.now, "UTC")

    def test_durations(self):
        self.assertEqual([parse_duration(x) for x in ("30s", "30m", "2h", "1d", "1h30m")],
                         [30, 1800, 7200, 86400, 5400])
        for bad in ("", "0m", "5", "-5m", "m", "1x", "9999999d"):
            with self.assertRaises(TimeError, msg=bad):
                parse_duration(bad)

    def test_dst(self):
        # Berlin springs forward on 2030-03-31: 02:30 doesn't exist, the reminder must still land that night
        t = parse_at("2030-03-31T02:30", self.now, "Europe/Berlin")
        self.assertIn(t, (at("2030-03-31 00:30"), at("2030-03-31 01:30")))
        # tomorrow at 09:00 is 09:00 on the wall after the shift, not 24 h later
        t = parse_at("09:00", at("2030-03-30 20:00"), "Europe/Berlin")
        self.assertEqual(t, at("2030-03-31 07:00"))

    def test_active_hours(self):
        self.assertTrue(in_hours("09:00-23:00", at("2030-01-10 09:00"), "UTC"))
        self.assertFalse(in_hours("09:00-23:00", at("2030-01-10 23:00"), "UTC"))
        self.assertTrue(in_hours("07:00-01:00", at("2030-01-10 00:30"), "UTC"))
        self.assertFalse(in_hours("07:00-01:00", at("2030-01-10 03:00"), "UTC"))
        self.assertTrue(in_hours("", at("2030-01-10 03:00"), "UTC"))


class Files(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name)
        (self.d / "subs").mkdir()

    def test_defaults_without_a_file(self):
        c = load_config(self.d)
        self.assertEqual((c.repeat_every, c.repeats, c.active), (900, 3, ""))

    def test_config(self):
        (self.d / "config.toml").write_text(
            'timezone="Europe/Moscow"\nactive="07:00-01:00"\nrepeat_every="10m"\nrepeats=1\n'
            '[a2a.helper]\nurl="https://agent.example.com"\ntoken_file="/x"\n')
        c = load_config(self.d)
        self.assertEqual((c.timezone, c.repeat_every, c.repeats), ("Europe/Moscow", 600, 1))
        self.assertEqual(c.a2a["helper"].url, "https://agent.example.com")

    def test_config_errors_name_the_problem(self):
        for text, word in (('timezone="Mars/Base"', "timezone"), ('active="9-23"', "active"), ('repeats=-1', "repeats"),
                           ('repeat="5m"', "repeat"), ('nonsense', "config.toml"),
                           ('[a2a.x]\nurl="https://[bad"', "url"), ('[a2a.x]\nurl="https://h/agents/x"', "json"),
                           ('[a2a.x]\nurl="http://agent.example.com"', "https")):
            (self.d / "config.toml").write_text(text)
            with self.assertRaisesRegex(ConfigError, word, msg=text):
                load_config(self.d)

    def test_one_broken_subscription_does_not_hurt_others(self):
        (self.d / "subs/good.toml").write_text(
            'to="bb:thr_1"\n[source]\ncommand=["echo"]\nevery="5m"\n')
        (self.d / "subs/bad.toml").write_text('to="bb:thr_1"\n')
        (self.d / "subs/worse.toml").write_text('to=')
        (self.d / "subs/str.toml").write_text('to="bb:thr_1"\n[source]\ncommand="rm -rf"\n')
        subs, errors = load_subs(self.d, load_config(self.d))
        self.assertEqual(list(subs), ["good"])
        self.assertEqual(set(errors), {"bad", "worse", "str"})
        s = subs["good"]
        self.assertEqual((s.every, s.timeout, s.cwd, s.shadow), (300, 60, str(self.d / "subs"), False))


if __name__ == "__main__":
    unittest.main()
