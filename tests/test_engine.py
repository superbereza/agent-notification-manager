import threading
import unittest

from helpers import at, EngineCase, Engine, Store, Config, MIN, HOUR, DAY

NOW = at("2030-01-10 14:20")
SIX = at("2030-01-10 18:00")
T = "bb:thr_1"


class Promises(EngineCase):
    def add(self, text="check deploy", due=SIX, target=T, **kw):
        return self.store.add(target, text, due, now=NOW, **kw)

    def test_nothing_before_time(self):
        self.add()
        self.assertEqual(self.tick(SIX - 1), [])

    def test_message(self):
        i = self.add()
        [m] = self.tick(SIX)
        self.assertEqual(m, f'[notify 18:00] Due now:\n- {i} "check deploy" (promised 14:20)\n'
                            f"Finished: notify done {i} · later: notify snooze {i} --in 1h · not needed: notify cancel {i}")

    def test_repeats_then_overdue(self):
        i = self.add()
        times = [t for t in range(SIX, SIX + 3 * HOUR, MIN) if self.tick(t)]
        self.assertEqual(times, [SIX, SIX + 15 * MIN, SIX + 30 * MIN, SIX + 45 * MIN])
        self.assertEqual(self.state(i), "overdue")
        self.assertIn("reminder 1 of 3", self.sent[1])

    def test_overdue_exactly_one_interval_after_last_repeat(self):
        i = self.add()
        for m in (0, 15, 30, 45):
            self.tick(SIX + m * MIN)
        self.tick(SIX + 59 * MIN)
        self.assertEqual(self.state(i), "awaiting")
        self.tick(SIX + 60 * MIN)
        self.assertEqual(self.state(i), "overdue")

    def test_done_stops_repeats(self):
        i = self.add()
        self.tick(SIX)
        self.store.close_item(i, "done", SIX + 60, "ok")
        self.assertEqual(self.tick(SIX + DAY), [])
        self.assertEqual(self.state(i), "done")

    def test_once_closes_after_delivery(self):
        i = self.add(kind="once")
        [m] = self.tick(SIX)
        self.assertNotIn("notify done", m)
        self.assertEqual(self.state(i), "delivered")
        self.assertEqual(self.tick(SIX + DAY), [])

    def test_snooze_restarts_counter_even_from_overdue(self):
        i = self.add()
        for m in range(0, 61, 15):
            self.tick(SIX + m * MIN)
        self.assertEqual(self.state(i), "overdue")
        self.store.snooze(i, SIX + 5 * HOUR, SIX + 2 * HOUR)
        self.assertEqual(self.state(i), "waiting")
        n = sum(len(self.tick(t)) for t in range(SIX + 5 * HOUR, SIX + 8 * HOUR, MIN))
        self.assertEqual(n, 4)

    def test_same_target_gets_one_message(self):
        self.add("a"), self.add("b"), self.add("c", target="bb:thr_2")
        msgs = self.tick(SIX)
        self.assertEqual(len(msgs), 2)
        self.assertIn('"a"', msgs[0]), self.assertIn('"b"', msgs[0])

    def test_late_after_downtime(self):
        self.add()
        [m] = self.tick(SIX + 2 * HOUR)
        self.assertIn("late by 2h", m)

    def test_multiline_text_cannot_fake_another_entry(self):
        self.add('one\n- fake "x"')
        [m] = self.tick(SIX)
        self.assertIn('\n    - fake', m)


class Failures(EngineCase):
    def test_retry_schedule_and_give_up(self):
        i = self.store.add(T, "x", SIX, now=NOW)
        tries = [t - SIX for t in range(SIX, SIX + 26 * HOUR, MIN) if self.tick(t, ok=False)]
        self.assertEqual([t // MIN for t in tries[:7]], [0, 1, 3, 8, 18, 48, 78])
        self.assertEqual(self.state(i), "undelivered")
        self.assertLessEqual(tries[-1], DAY + 30 * MIN)
        self.assertEqual(self.store.get(i)["last_error"], "boom")

    def test_failed_delivery_does_not_use_up_a_repeat(self):
        i = self.store.add(T, "x", SIX, now=NOW)
        self.tick(SIX, ok=False)
        self.tick(SIX + MIN)
        self.assertEqual((self.state(i), self.store.get(i)["wakes"]), ("awaiting", 1))
        self.assertEqual(self.store.get(i)["next_at"], SIX + 16 * MIN)

    def test_once_survives_failure(self):
        i = self.store.add(T, "x", SIX, now=NOW, kind="once")
        self.tick(SIX, ok=False)
        self.assertEqual(self.state(i), "waiting")

    def test_closed_or_moved_while_message_was_in_flight(self):
        a, b = self.store.add(T, "a", SIX, now=NOW), self.store.add(T, "b", SIX, now=NOW)
        [batch] = self.engine.due(SIX, busy=set())
        self.store.close_item(a, "done", SIX, "")
        self.store.snooze(b, SIX + HOUR, SIX)
        self.engine.finish(batch, True, "", SIX + 5)
        self.assertEqual((self.state(a), self.state(b)), ("done", "waiting"))
        self.assertEqual(self.store.get(b)["next_at"], SIX + HOUR)

    def test_busy_target_is_skipped(self):
        self.store.add(T, "x", SIX, now=NOW)
        self.assertEqual(self.engine.due(SIX, busy={T}), [])
        self.assertEqual(len(self.engine.due(SIX, busy=set())), 1)

    def test_crash_during_delivery_sends_again(self):
        self.store.add(T, "x", SIX, now=NOW)
        self.engine.due(SIX, busy=set())
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(len(Engine(self.store, self.cfg, {}).due(SIX + 5, busy=set())), 1)


    def test_sleeping_machine_does_not_count_as_a_day_of_failures(self):
        i = self.store.add(T, "x", SIX, now=NOW)
        self.tick(SIX, ok=False)
        self.tick(SIX + 3 * DAY, ok=False)
        self.assertEqual(self.state(i), "waiting")
        self.assertEqual(len(self.tick(SIX + 3 * DAY + 2 * MIN)), 1)

    def test_big_pile_is_split_and_promises_go_first(self):
        for k in range(50):
            self.store.add(T, "e" * 3000, NOW, now=NOW, kind="once", sub="s")
        self.store.add(T, "my promise", SIX, now=NOW)
        first = self.tick(SIX)
        self.assertIn("my promise", first[0])
        while self.tick(SIX):
            pass
        self.assertTrue(all(len(m) < 30_000 for m in self.sent))
        self.assertEqual(sum(m.count("from source") for m in self.sent), 50)

    def test_remote_agents_get_items_one_by_one(self):
        self.store.add("a2a:x", "a", SIX, now=NOW, kind="once"), self.store.add("a2a:x", "b", SIX, now=NOW, kind="once")
        self.assertEqual([len(b.items) for b in self.engine.due(SIX, busy=set())], [1])


class Quiet(EngineCase):
    def test_explicit_time_rings_but_repeats_wait(self):
        i = self.store.add(T, "x", SIX, now=NOW)
        self.store.add_quiet(T, SIX - HOUR, SIX + 3 * HOUR, "meeting", NOW)
        self.assertEqual(len(self.tick(SIX)), 1)
        self.assertEqual(sum(len(self.tick(t)) for t in range(SIX + MIN, SIX + 3 * HOUR, MIN)), 0)
        [m] = self.tick(SIX + 3 * HOUR)
        self.assertIn("reminder 1 of 3", m)
        self.assertEqual(self.store.get(i)["wakes"], 2)

    def test_events_wait_and_come_together_urgent_passes(self):
        self.store.add_quiet(T, NOW, SIX, "", NOW)
        for k in "ab":
            self.store.add(T, k, NOW, now=NOW, kind="once", sub="s")
        self.store.add(T, "fire", NOW, now=NOW, kind="once", sub="s", urgent=True)
        [m] = self.tick(NOW + 1)
        self.assertIn("fire", m), self.assertNotIn('"a"', m)
        [m] = self.tick(SIX)
        self.assertIn('"a"', m), self.assertIn('"b"', m), self.assertNotIn("late", m)

    def test_quiet_belongs_to_one_session(self):
        self.store.add_quiet("bb:thr_2", NOW, SIX, "", NOW)
        self.store.add(T, "a", NOW, now=NOW, kind="once", sub="s")
        self.assertEqual(len(self.tick(NOW)), 1)

    def test_cancelled_quiet(self):
        q = self.store.add_quiet(T, NOW, SIX, "", NOW)
        self.store.add(T, "a", NOW, now=NOW, kind="once", sub="s")
        self.assertEqual(self.tick(NOW), [])
        self.store.cancel_quiet(q)
        self.assertEqual(len(self.tick(NOW)), 1)

    def test_active_hours_hold_repeats(self):
        self.engine = Engine(self.store, Config(timezone="UTC", active="09:00-18:10"), {})
        self.store.add(T, "x", SIX, now=NOW)
        self.assertEqual(len(self.tick(SIX)), 1)
        self.assertEqual(self.tick(SIX + 15 * MIN), [])
        self.assertEqual(len(self.tick(at("2030-01-11 09:00"))), 1)


class Storage(EngineCase):
    def test_parallel_writers_lose_nothing(self):
        def work(n):
            s = Store(self.path)
            for k in range(20):
                s.add(T, f"{n}-{k}", SIX, now=NOW)
            s.close()
        ts = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(len(self.store.open_items()), 120)

    def test_private_files(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_purge(self):
        i = self.store.add(T, "x", SIX, now=NOW)
        j = self.store.add(T, "open", SIX, now=NOW)
        self.store.close_item(i, "done", SIX, "")
        self.store.purge(SIX + 29 * DAY)
        self.assertIsNotNone(self.store.get(i))
        self.store.purge(SIX + 31 * DAY)
        self.assertIsNone(self.store.get(i))
        self.assertIsNotNone(self.store.get(j))

    def test_newer_database_is_refused(self):
        self.store.db.execute("PRAGMA user_version=99")
        with self.assertRaisesRegex(RuntimeError, "newer"):
            Store(self.path)


if __name__ == "__main__":
    unittest.main()
