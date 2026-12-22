import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import codex_usage as usage


class CreditsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = str(Path(self.temp.name) / 'credits.json')

    def render(self, credits, total=None, account='test-account'):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            usage.print_credits(json.dumps({'account_id': account, 'credits': credits}),
                                total=total, cache_path=self.cache)
        return output.getvalue()

    def test_live_shape_and_declining_balance(self):
        first = self.render({'balance': '62121.8007870000', 'has_credits': True})
        self.assertIn('0.0% used', first)
        self.assertIn('62,121.80 credits remaining', first)
        self.assertNotIn('Reference:', first)
        self.assertIn('░' * 30, first)
        second = self.render({'balance': '31060.9003935'})
        self.assertIn('50.0% used', second)
        self.assertIn('█' * 15 + '░' * 15, second)
        self.assertNotIn('test-account', Path(self.cache).read_text())

    def test_top_up_and_account_isolation(self):
        self.render({'balance': 100})
        self.assertIn('0.0% used', self.render({'balance': 200}))
        self.assertIn('50.0% used', self.render({'balance': 100}))
        self.assertIn('0.0% used', self.render({'balance': 10}, account='other'))

    def test_explicit_total_does_not_write_cache(self):
        output = self.render({'balance': 25}, total=100)
        self.assertIn('75.0% used', output)
        self.assertIn('█' * 22 + '░' * 8, output)
        self.assertNotIn('Reference:', output)
        self.assertFalse(Path(self.cache).exists())
        self.assertIn('0.0% used', self.render({'balance': 125}, total=100))

    def test_zero_and_negative(self):
        self.render({'balance': 100})
        self.assertIn('100.0% used', self.render({'balance': 0}))
        self.assertIn('100.0% used', self.render({'has_credits': False}))
        self.assertIn('-2.00 credits remaining', self.render({'balance': -2}))

    def test_zero_without_reference(self):
        self.assertIn('percentage unavailable', self.render({'balance': 0}))

    def test_unlimited_and_missing(self):
        self.assertIn('unlimited', self.render({'unlimited': True}))
        self.assertIn('not provided', self.render(None))
        for value in (None, 'bad', 'nan', 'inf', True):
            with self.subTest(value=value):
                self.assertIn('not provided', self.render({'balance': value}))
        self.assertFalse(Path(self.cache).exists())

    def test_invalid_body(self):
        for body in ('invalid', '[]', None):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                usage.print_credits(body, cache_path=self.cache)
            self.assertIn('not provided', output.getvalue())

    def test_cache_failure_and_missing_account(self):
        with patch.object(usage.os, 'makedirs', side_effect=PermissionError):
            self.assertIn('percentage unavailable', self.render({'balance': 10}))
        self.assertIn('percentage unavailable', self.render({'balance': 10}, account=None))
        Path(self.cache).write_text('invalid json')
        self.assertIn('0.0% used', self.render({'balance': 10}))

    def test_cli_total_validation(self):
        for value in ('0', '-1', 'nan', 'inf', 'abc'):
            with self.assertRaises(usage.argparse.ArgumentTypeError):
                usage.positive_number(value)
        self.assertEqual(usage.positive_number('100.5'), 100.5)

    def test_existing_weekly_quota_mapping(self):
        quotas = usage.parse_quota_payload({'rate_limit': {
            'primary_window': {'used_percent': 100, 'limit_window_seconds': 604800,
                               'reset_after_seconds': 60}, 'secondary_window': None}}, {})
        self.assertEqual(quotas, {'7d': (100.0, 60)})

    def test_main_includes_credits_and_tokens(self):
        stats = dict(all_time=100, today=10, last_7d=50, daily=usage.empty_stats(7)["daily"])
        with patch.object(usage, 'fetch_codex_usage', return_value=(200, {},
                '{"credits":{"balance":"50"},"rate_limit":{"primary_window":{"used_percent":10}}}')), \
             patch.object(usage, 'local_token_stats', return_value=stats), \
             patch.object(usage, 'claude_quota', return_value=(None, [('7d', 17, 3600)], 'Live')), \
             patch.object(usage, 'claude_token_stats', return_value=stats), \
             patch('sys.argv', ['tokens', '--credits-total', '100']), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            usage.main()
        self.assertIn('50.0% used', output.getvalue())
        self.assertIn('Local tokens used', output.getvalue())
        self.assertNotIn('Error:', output.getvalue())


class DashboardTests(unittest.TestCase):
    def test_control_request_and_live_week(self):
        reply = {"type": "control_response", "response": {
            "request_id": "tokens", "subtype": "success",
            "response": {"rate_limits": {
                "five_hour": {"utilization": 85},
                "seven_day": {"utilization": 32, "utilization_precise": 32.4,
                              "resets_at": "2026-01-01T01:00:00Z"},
            }},
        }}
        config = {"oauthAccount": {"organizationType": "claude_team"}}
        with patch.object(usage, "claude_binary", return_value="/test/claude"), \
             patch.object(usage, "read_json", return_value=config), \
             patch.object(usage.subprocess, "run") as run, \
             patch.object(usage.time, "time", return_value=1767225600):
            run.return_value.stdout = "warning\n" + json.dumps(reply)
            self.assertEqual(usage.claude_quota(),
                             ("Team", [("5h", 85, None), ("7d", 32.4, 3600)], "Live"))
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(request["type"], "control_request")
        self.assertEqual(request["request"]["subtype"], "get_usage")
        self.assertIn("--no-session-persistence", run.call_args.args[0])

    def test_claude_session_and_overall_weekly_windows(self):
        limits = {"limits": [{"kind": "session", "percent": 77},
                             {"kind": "weekly_scoped", "percent": 80},
                             {"kind": "weekly_all", "percent": 10}]}
        self.assertEqual(usage.claude_windows(limits), [("5h", 77, None), ("7d", 10, None)])
        self.assertEqual(usage.claude_windows({"five_hour": {"utilization": 1}}),
                         [("5h", 1, None)])
        self.assertEqual(usage.claude_windows({"five_hour": None, "seven_day": None}), [])

    def test_plan_names(self):
        self.assertEqual(usage.plan_name("pro"), "Pro")
        self.assertEqual(usage.plan_name("claude_team"), "Team")
        self.assertIsNone(usage.plan_name(None))
        account = {"organizationType": "claude_max", "userRateLimitTier": "default_claude_max_20x"}
        self.assertEqual(usage.claude_plan({"oauthAccount": account}), "Max 20x")
        self.assertIsNone(usage.claude_plan({}))

    def test_codex_windows_follow_the_plan(self):
        week = {"used_percent": 54, "limit_window_seconds": 604800, "reset_after_seconds": 60}
        five = {"used_percent": 20, "limit_window_seconds": 18000, "reset_after_seconds": 30}
        pro = {"plan_type": "pro", "rate_limit": {"primary_window": week, "secondary_window": None}}
        plus = {"plan_type": "plus", "rate_limit": {"primary_window": five, "secondary_window": week}}
        with patch.object(usage, "fetch_codex_usage", return_value=(200, {}, json.dumps(pro))):
            self.assertEqual(usage.codex_quota()[0], ("Pro", [("7d", 54.0, 60)], "Live"))
        with patch.object(usage, "fetch_codex_usage", return_value=(200, {}, json.dumps(plus))):
            self.assertEqual(usage.codex_quota()[0],
                             ("Plus", [("5h", 20.0, 30), ("7d", 54.0, 60)], "Live"))

    def test_cache_requires_same_account_and_current_window(self):
        window = {"utilization": 29, "resets_at": "2026-01-01T01:00:00Z"}
        snapshot = {"accountUuid": "a", "fetchedAtMs": 1767225500000,
                    "utilization": {"seven_day": window}}
        config = {"cachedUsageUtilization": snapshot, "oauthAccount": {"accountUuid": "a"}}
        with patch.object(usage, "fetch_claude_usage", side_effect=OSError), \
             patch.object(usage, "read_json", return_value=config), \
             patch.object(usage.time, "time", return_value=1767225600):
            plan, windows, source = usage.claude_quota()
            self.assertEqual(windows, [("7d", 29, 3600)])
            self.assertIn("Cache", source)
            snapshot["accountUuid"] = "b"
            self.assertEqual(usage.claude_quota()[1], [])
            snapshot["accountUuid"] = "a"
            window["resets_at"] = "2025-12-31T23:59:59Z"
            self.assertEqual(usage.claude_quota()[1], [])

    def test_claude_counts_each_response_once_across_transcripts(self):
        with tempfile.TemporaryDirectory() as root, patch.object(usage, "CLAUDE_DIR", root):
            folder = Path(root) / "projects" / "test"
            folder.mkdir(parents=True)
            record = {"type": "assistant", "message": {"id": "m", "usage": {
                "input_tokens": 2, "output_tokens": 4, "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 3, "cache_creation": {"nested": 3}}}}
            line = json.dumps(record) + "\n"
            (folder / "a.jsonl").write_text(line * 2 + "{")
            (folder / "b.jsonl").write_text(line)
            stats = usage.claude_token_stats()
            self.assertEqual(stats["today"], 19)
            self.assertEqual(stats["last_7d"], 19)
            self.assertEqual(len(stats["daily"]), 7)

    def test_codex_cache_reuses_unchanged_files_only(self):
        with tempfile.TemporaryDirectory() as root, patch.object(usage, "SESSIONS_DIR", root), \
             patch.dict(usage.os.environ, HOME=root):
            log = Path(root) / "log.jsonl"
            def event(n):
                return json.dumps({"payload": {"type": "token_count",
                    "info": {"total_token_usage": {"total_tokens": n}}}}) + "\n"
            log.write_text(event(10) + event(13) + event(2))
            self.assertEqual(usage.local_token_stats()["today"], 15)
            with patch.object(usage, "codex_session_days", wraps=usage.codex_session_days) as read:
                self.assertEqual(usage.local_token_stats()["last_7d"], 15)
                read.assert_not_called()
                log.write_text(event(20))
                self.assertEqual(usage.local_token_stats()["all_time"], 20)
                read.assert_called_once()

    def test_chart_and_weekly_only_at_multiple_widths(self):
        stats = usage.finish_stats(usage.empty_stats(7))
        for width in (35, 40, 64, 74, 80, 110):
            with self.subTest(width=width), contextlib.redirect_stdout(io.StringIO()) as out:
                usage.print_dashboard(
                    (("Pro", [("7d", 12, 3600)], "Live"), stats),
                    (("Team", [("5h", 40, 600), ("7d", 100, 86400)], "Live"), stats), width)
                text = out.getvalue()
                self.assertIn("88.0% left", text)
                self.assertIn("No 5h limit", text)
                self.assertIn("Pro · Live", text)
                self.assertIn("5h  60.0% left", text)
                self.assertIn("7d  0.0% left", text)
                self.assertIn("Team · Live", text)
                self.assertNotIn("\033", text)
                self.assertRegex(text, "[\u2801-\u28ff]")
                self.assertLessEqual(max(map(len, text.splitlines())), width)

    def test_missing_codex_login_does_not_hide_claude(self):
        stats = usage.finish_stats(usage.empty_stats(7))
        with patch.object(usage, "fetch_codex_usage", side_effect=RuntimeError), \
             patch.object(usage, "CLAUDE_CONFIG", "/nonexistent/.claude.json"), \
             patch.object(usage, "fetch_claude_usage", return_value={"seven_day": {"utilization": 34}}), \
             patch.object(usage, "local_token_stats", return_value=stats), \
             patch.object(usage, "claude_token_stats", return_value=stats), \
             patch("sys.argv", ["tokens"]), contextlib.redirect_stdout(io.StringIO()) as out:
            usage.main()
        self.assertIn("66.0% left", out.getvalue())
        self.assertIn("Limits unavailable", out.getvalue())
        self.assertIn("No 5h limit", out.getvalue())


if __name__ == '__main__':
    unittest.main()
