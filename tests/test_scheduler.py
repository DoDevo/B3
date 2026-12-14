"""Tests for b3_agent.scheduler (mocked time and subprocess)."""

import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from b3_agent import scheduler as scheduler_module
from b3_agent.scheduler import (
    Scheduler,
    classify_command,
    next_run,
    parse_schedule,
)

UTC = timezone.utc
# 2026-12-13 is a Sunday.
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)


class ParseTests(unittest.TestCase):
    def test_cron_weekday_range(self):
        friday = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
        self.assertEqual(
            next_run("0 9 * * MON-FRI", friday),
            datetime(2026, 12, 14, 9, 0, tzinfo=UTC))

    def test_cron_steps_and_ranges(self):
        self.assertEqual(next_run("*/15 * * * *", NOW + timedelta(minutes=7)),
                         NOW + timedelta(minutes=15))
        self.assertEqual(next_run("0 9-17/2 * * *", NOW),
                         datetime(2026, 12, 13, 11, 0, tzinfo=UTC))
        self.assertEqual(next_run("2/20 * * * *", NOW),
                         NOW + timedelta(minutes=2))

    def test_cron_sunday_is_zero_or_seven(self):
        saturday = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
        expected = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)
        self.assertEqual(next_run("0 8 * * 0", saturday), expected)
        self.assertEqual(next_run("0 8 * * 7", saturday), expected)
        self.assertEqual(next_run("0 8 * * SUN", saturday), expected)

    def test_cron_dom_dow_or_semantics(self):
        # Both day fields restricted: Monday the 14th matches via dow,
        # long before the next 1st of a month.
        self.assertEqual(next_run("0 0 1 * MON", NOW),
                         datetime(2026, 12, 14, 0, 0, tzinfo=UTC))

    def test_cron_month_names_and_leap_day(self):
        self.assertEqual(next_run("30 6 15 JAN *", NOW),
                         datetime(2027, 1, 15, 6, 30, tzinfo=UTC))
        self.assertEqual(
            next_run("0 0 29 2 *", datetime(2027, 3, 1, tzinfo=UTC)),
            datetime(2028, 2, 29, 0, 0, tzinfo=UTC))

    def test_aliases_interval_daily_once(self):
        self.assertEqual(next_run("@daily", NOW),
                         datetime(2026, 12, 14, 0, 0, tzinfo=UTC))
        self.assertEqual(next_run("@hourly", NOW), NOW + timedelta(hours=1))
        self.assertEqual(parse_schedule("every 2 hours")["seconds"], 7200)
        self.assertEqual(parse_schedule("every 90s")["seconds"], 90)
        self.assertEqual(parse_schedule("every 1d")["seconds"], 86400)
        self.assertEqual(next_run("daily at 9:30", NOW),
                         datetime(2026, 12, 14, 9, 30, tzinfo=UTC))
        self.assertEqual(next_run("daily 11:00", NOW),
                         NOW + timedelta(hours=1))
        once = parse_schedule("in 45m", now=NOW)
        self.assertEqual(next_run(once, NOW + timedelta(days=3)),
                         NOW + timedelta(minutes=45))  # missed once stays due
        at = parse_schedule("at 2026-12-25 08:00")
        self.assertEqual(at["kind"], "once")

    def test_invalid_schedules(self):
        for bad in ("61 * * * *", "*/0 * * * *", "0 9 5-2 * *",
                    "every 0m", "daily 25:00", "nonsense", "1 2 3",
                    "0 9 * * FUNDAY", "", "every 5 parsecs"):
            with self.assertRaises(ValueError, msg=bad):
                parse_schedule(bad, now=NOW)

    def test_fallback_data_dirs(self):
        home = Path("/home/tester")
        self.assertEqual(
            scheduler_module._fallback_data_dir(
                "win32", {"APPDATA": "C:/Users/t/AppData/Roaming"}, home),
            Path("C:/Users/t/AppData/Roaming/B3"))
        self.assertEqual(
            scheduler_module._fallback_data_dir("darwin", {}, home),
            home / "Library" / "Application Support" / "B3")
        self.assertEqual(
            scheduler_module._fallback_data_dir("linux", {}, home),
            home / ".local" / "share" / "b3")
        self.assertEqual(
            scheduler_module._fallback_data_dir(
                "linux", {"XDG_DATA_HOME": "/xdg"}, home),
            Path("/xdg/b3"))
        self.assertEqual(
            scheduler_module._fallback_data_dir(
                "linux", {"B3_DATA_DIR": "/custom"}, home),
            Path("/custom"))


class ClassifyTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(classify_command(["echo", "hi"])["level"], "safe")
        self.assertEqual(classify_command(["git", "status"])["level"], "safe")
        self.assertEqual(classify_command(["python", "--version"])["level"], "safe")
        self.assertEqual(classify_command(["curl", "https://example.com"])["level"],
                         "approval")
        self.assertEqual(classify_command(["python", "script.py"])["level"],
                         "approval")
        self.assertEqual(classify_command(["sudo", "ls"])["level"], "approval")
        for blocked in (["rm", "-rf", "/"], ["format", "c:"],
                        ["shutdown", "now"], ["dd", "of=/dev/sda"],
                        ["mkfs.ext4", "/dev/sda1"]):
            self.assertEqual(classify_command(blocked)["level"], "blocked",
                             msg=str(blocked))


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = [NOW]
        self.delivered = []
        self.scheduler = Scheduler(
            Path(self.tmp.name), now_fn=lambda: self.clock[0],
            on_result=self.delivered.append)

    def advance(self, **kwargs):
        self.clock[0] += timedelta(**kwargs)

    def test_add_list_remove_persist(self):
        job = self.scheduler.add("every 1h", "check the inbox", name="inbox")
        self.assertEqual(job["next_run_at"], (NOW + timedelta(hours=1)).isoformat())
        reloaded = Scheduler(Path(self.tmp.name))
        self.assertEqual([j["name"] for j in reloaded.list_jobs()], ["inbox"])
        self.assertEqual(reloaded.get("INBOX")["id"], job["id"])
        self.assertIn("inbox", reloaded.describe())
        self.assertTrue(reloaded.remove(job["id"]))
        self.assertFalse(reloaded.remove(job["id"]))
        self.assertEqual(reloaded.list_jobs(), [])
        raw = json.loads((Path(self.tmp.name) / "schedules.json")
                         .read_text(encoding="utf-8"))
        self.assertEqual(raw, {"jobs": []})

    def test_add_requires_exactly_one_payload(self):
        with self.assertRaises(ValueError):
            self.scheduler.add("every 1h")
        with self.assertRaises(ValueError):
            self.scheduler.add("every 1h", "prompt", command=["echo"])

    def test_check_due_on_open_and_run_prompt(self):
        self.scheduler.add("every 1h", "summarise news", name="news")
        self.assertEqual(self.scheduler.check_due_on_open(), [])
        self.advance(hours=1)
        due = self.scheduler.check_due_on_open()
        self.assertEqual([j["name"] for j in due], ["news"])
        self.assertIn("1 scheduled job(s) due", self.scheduler.due_summary())
        results = self.scheduler.check_due_on_open(
            run=True, run_prompt=lambda prompt: "done: " + prompt)
        self.assertEqual(results[0]["status"], "success")
        self.assertEqual(results[0]["output"], "done: summarise news")
        self.assertEqual(self.delivered[0]["status"], "success")
        stored = self.scheduler.get("news")
        self.assertEqual(stored["last_status"], "success")
        self.assertEqual(stored["run_count"], 1)
        self.assertEqual(stored["next_run_at"],
                         (NOW + timedelta(hours=2)).isoformat())

    def test_claim_is_persisted_before_prompt_runs(self):
        self.scheduler.add("every 1h", "work", name="work")
        self.advance(hours=1)
        seen = {}

        def runner(prompt):
            stored = Scheduler(Path(self.tmp.name)).get("work")
            seen["status"] = stored["last_status"]
            seen["next"] = stored["next_run_at"]
            return "ok"

        self.scheduler.run_due(runner)
        self.assertEqual(seen["status"], "running")
        self.assertEqual(seen["next"], (NOW + timedelta(hours=2)).isoformat())

    def test_missed_interval_slots_collapse(self):
        self.scheduler.add("every 1h", "tick", name="tick")
        self.advance(hours=3, minutes=30)  # 11:00, 12:00, 13:00 all missed
        results = self.scheduler.run_due(lambda prompt: "ok")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["missed_slots"], 2)
        self.assertEqual(self.scheduler.get("tick")["next_run_at"],
                         (NOW + timedelta(hours=4)).isoformat())

    def test_prompt_without_runner_stays_due(self):
        self.scheduler.add("in 5m", "later", name="later")
        self.advance(minutes=10)
        results = self.scheduler.run_due()
        self.assertEqual(results[0]["status"], "skipped_no_runner")
        self.assertEqual(len(self.scheduler.due_jobs()), 1)

    def test_once_job_disables_after_run(self):
        self.scheduler.add("in 30m", "remind me", name="once")
        self.advance(hours=5)
        results = self.scheduler.run_due(lambda prompt: "ok")
        self.assertEqual(results[0]["status"], "success")
        stored = self.scheduler.get("once")
        self.assertFalse(stored["enabled"])
        self.assertIsNone(stored["next_run_at"])

    def test_pause_and_resume(self):
        self.scheduler.add("every 1h", "x", name="x")
        self.scheduler.pause("x")
        self.advance(hours=2)
        self.assertEqual(self.scheduler.due_jobs(), [])
        self.scheduler.resume("x")
        self.assertEqual(self.scheduler.due_jobs(), [])  # next is in future
        self.advance(hours=1)
        self.assertEqual(len(self.scheduler.due_jobs()), 1)

    def test_safe_command_runs_with_mocked_subprocess(self):
        completed = subprocess.CompletedProcess(
            ["echo", "hi"], 0, stdout="hi\n", stderr="")
        # Patch before constructing: Scheduler captures subprocess.run.
        with mock.patch.object(scheduler_module.subprocess, "run",
                               return_value=completed) as run:
            scheduler = Scheduler(Path(self.tmp.name),
                                  now_fn=lambda: self.clock[0])
            scheduler.add("every 1h", command=["echo", "hi"], name="echo")
            self.advance(hours=1)
            results = scheduler.run_due()
        self.assertEqual(results[0]["status"], "success")
        self.assertEqual(results[0]["output"], "hi\n")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["echo", "hi"])
        self.assertFalse(kwargs["shell"])

    def test_command_needing_approval_waits_then_runs(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess(
            ["python", "s.py"], 0, stdout="ran", stderr=""))
        scheduler = Scheduler(Path(self.tmp.name),
                              now_fn=lambda: self.clock[0], runner=runner)
        scheduler.add("every 1h", command=["python", "s.py"], name="script")
        self.advance(hours=1)
        results = scheduler.run_due()  # no approval callback available
        self.assertEqual(results[0]["status"], "awaiting_approval")
        runner.assert_not_called()
        self.assertEqual(len(scheduler.due_jobs()), 1)  # still due
        results = scheduler.run_due(approval_callback=lambda job: True)
        self.assertEqual(results[0]["status"], "success")
        runner.assert_called_once()

    def test_approval_denied_advances_schedule(self):
        runner = mock.Mock()
        scheduler = Scheduler(Path(self.tmp.name),
                              now_fn=lambda: self.clock[0], runner=runner)
        scheduler.add("every 1h", command=["python", "s.py"], name="script")
        self.advance(hours=1)
        results = scheduler.run_due(approval_callback=lambda job: False)
        self.assertEqual(results[0]["status"], "denied")
        runner.assert_not_called()
        self.assertEqual(scheduler.due_jobs(), [])

    def test_preapproval_requires_creation_time_approval(self):
        with self.assertRaises(PermissionError):
            self.scheduler.add("every 1h", command=["python", "s.py"],
                               approval="preapproved")
        runner = mock.Mock(return_value=subprocess.CompletedProcess(
            [], 0, stdout="ok", stderr=""))
        scheduler = Scheduler(Path(self.tmp.name),
                              now_fn=lambda: self.clock[0], runner=runner)
        job = scheduler.add("every 1h", command=["python", "s.py"],
                            name="ok", approved=True)
        self.assertEqual(job["approval"], "preapproved")
        self.advance(hours=1)
        self.assertEqual(scheduler.run_due()[0]["status"], "success")

    def test_blocked_command_cannot_be_added(self):
        with self.assertRaises(ValueError):
            self.scheduler.add("daily 03:00", command=["rm", "-rf", "/"],
                               approved=True)

    def test_always_approval_for_prompt(self):
        self.scheduler.add("every 1h", "ask first", name="ask",
                           approval="always")
        self.advance(hours=1)
        results = self.scheduler.run_due(lambda prompt: "ok")
        self.assertEqual(results[0]["status"], "awaiting_approval")
        results = self.scheduler.run_due(lambda prompt: "ok",
                                         approval_callback=lambda job: True)
        self.assertEqual(results[0]["status"], "success")

    def test_failed_and_timed_out_commands(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess(
            ["echo"], 3, stdout="", stderr="boom"))
        scheduler = Scheduler(Path(self.tmp.name),
                              now_fn=lambda: self.clock[0], runner=runner)
        scheduler.add("every 1h", command=["echo"], name="fail")
        self.advance(hours=1)
        result = scheduler.run_due()[0]
        self.assertEqual(result["status"], "failed")
        self.assertIn("exit code 3", result["error"])
        self.assertEqual(scheduler.get("fail")["last_output"], "boom")

        runner.side_effect = subprocess.TimeoutExpired(["echo"], 5)
        scheduler.add("in 1m", command=["echo"], name="slow")
        self.advance(minutes=2)
        result = scheduler.run_due()[0]
        self.assertEqual(result["status"], "timeout")

    def test_corrupt_store_is_quarantined(self):
        path = Path(self.tmp.name) / "schedules.json"
        path.write_text("{not json", encoding="utf-8")
        scheduler = Scheduler(Path(self.tmp.name))
        self.assertEqual(scheduler.list_jobs(), [])
        self.assertIsNotNone(scheduler.load_error)
        self.assertTrue(list(Path(self.tmp.name).glob("*.corrupt-*")))

    def test_fresh_lock_blocks_run_due(self):
        self.scheduler.add("in 1m", "x", name="x")
        self.advance(minutes=2)
        lock = Path(self.tmp.name) / "schedules.json.lock"
        lock.write_text("123", encoding="utf-8")
        self.assertEqual(self.scheduler.run_due(lambda prompt: "ok"), [])
        self.assertIsNotNone(self.scheduler.last_lock_error)


if __name__ == "__main__":
    unittest.main()


class Lane4CronTests(unittest.TestCase):
    def test_validate_fields(self):
        from b3_agent.scheduler import validate_cron_fields
        out = validate_cron_fields({'repeat': 3, 'skills': ['a'], 'deliver': 'telegram'})
        self.assertEqual(out['repeat'], 3)
        with self.assertRaises(ValueError):
            validate_cron_fields({'bogus': 1})
        with self.assertRaises(ValueError):
            validate_cron_fields({'no_agent': True})
    def test_repeat_and_deliver(self):
        from b3_agent.scheduler import deliver_result, repeat_exhausted
        self.assertTrue(repeat_exhausted({'repeat': 2, 'run_count': 2}))
        self.assertFalse(repeat_exhausted({'repeat': 2, 'run_count': 1}))
        self.assertEqual(deliver_result({}, 'hi'), 'local')
        self.assertEqual(deliver_result({}, None), 'silent')
        sent = []
        deliver_result({'deliver': 'telegram'}, 'hi', lambda t, x: sent.append((t, x)))
        self.assertEqual(sent, [('telegram', 'hi')])
    def test_script_job_silence(self):
        from b3_agent.scheduler import run_script_job
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'job.py'
            path.write_text("print('[SILENT]')", encoding='utf-8')
            self.assertIsNone(run_script_job({'script': str(path)}))
            path.write_text("print('done')", encoding='utf-8')
            self.assertEqual(run_script_job({'script': str(path)}), 'done')
    def test_scheduler_has_hermes_operations(self):
        for name in ('update_job', 'trigger_job', 'pause_job', 'resume_job'):
            self.assertTrue(hasattr(Scheduler, name), name)
