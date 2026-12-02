"""Authentication failures must stop a queue safely without touching browser secrets."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harbor

YOUTUBE_URL = 'https://www.youtube.com/watch?v=example'
BOT_ERROR = "ERROR: [youtube] example: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies for authentication."


class AuthIssueClassificationTests(unittest.TestCase):
    def test_bot_confirmation_with_straight_or_curly_apostrophe_requires_checkpoint(self):
        for message in (BOT_ERROR, BOT_ERROR.replace("you're", 'you’re')):
            with self.subTest(message=message):
                issue = harbor.auth_issue_from_error(message, YOUTUBE_URL)
                self.assertIsInstance(issue, dict)
                for key in ('kind', 'title', 'message', 'url'):
                    self.assertTrue(issue.get(key))
                self.assertEqual(issue['url'], YOUTUBE_URL)

    def test_youtube_request_limits_require_checkpoint(self):
        for message in ('ERROR: HTTP Error 429: Too Many Requests', "ERROR: [youtube] This content isn't available, try again later", 'ERROR: [youtube] This content isn’t available, try again later'):
            with self.subTest(message=message):
                self.assertIsNotNone(harbor.auth_issue_from_error(message, YOUTUBE_URL))

    def test_actual_browser_cookie_extraction_errors_require_checkpoint(self):
        for message in ('ERROR: could not find Brave cookies database', 'ERROR: Could not copy Chrome cookie database', 'ERROR: Failed to decrypt with DPAPI', 'ERROR: unable to extract browser cookies'):
            with self.subTest(message=message):
                self.assertIsNotNone(harbor.auth_issue_from_error(message, YOUTUBE_URL))

    def test_private_age_and_deleted_content_remain_individual_failures(self):
        for message in ('ERROR: This video is private. Use --cookies-from-browser or --cookies for authentication.', 'ERROR: Sign in to confirm your age. Use --cookies-from-browser or --cookies for authentication.', 'ERROR: This video has been removed by the uploader', 'ERROR: Video unavailable'):
            with self.subTest(message=message):
                self.assertIsNone(harbor.auth_issue_from_error(message, YOUTUBE_URL))

    def test_ordinary_network_and_format_failures_are_not_auth_checkpoints(self):
        for message in ('ERROR: Connection timed out', 'ERROR: Requested format is not available', 'ERROR: HTTP Error 403: Forbidden', 'ERROR: No space left on device'):
            with self.subTest(message=message):
                self.assertIsNone(harbor.auth_issue_from_error(message, YOUTUBE_URL))


class BraveAndPacingTests(unittest.TestCase):
    def test_brave_opt_in_passes_only_browser_name_and_never_exports_cookie_file(self):
        with mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}):
            command = harbor.common_command({'browser': 'brave'}, engine=['engine'])
        self.assertEqual(command[command.index('--cookies-from-browser') + 1], 'brave')
        self.assertNotIn('--cookies', command)

    def test_browser_none_never_requests_cookie_extraction(self):
        with mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}):
            command = harbor.common_command({'browser': 'none'}, engine=['engine'])
        self.assertNotIn('--cookies-from-browser', command)
        self.assertNotIn('--cookies', command)

    def test_downloads_use_bounded_pacing(self):
        job = {'url': YOUTUBE_URL, 'mode': 'video', 'quality': 'best', 'output_dir': '/tmp/unused-pure-command'}
        with mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}):
            command = harbor.build_command(job, {'browser': 'none'}, engine=['engine'])
        self.assertEqual(command[command.index('--sleep-requests') + 1], '1')
        self.assertEqual(command[command.index('--sleep-interval') + 1], '5')
        self.assertEqual(command[command.index('--max-sleep-interval') + 1], '10')
        self.assertEqual(command[-2:], ['--', YOUTUBE_URL])


    def test_named_brave_profile_stays_one_argument(self):
        with mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}):
            command = harbor.common_command({'browser': 'brave', 'browser_profile': 'Profile 1'}, engine=['engine'])
        self.assertEqual(command[command.index('--cookies-from-browser') + 1], 'brave:Profile 1')



class AuthRecoveryBehaviorTests(unittest.TestCase):
    def setUp(self):
        access = mock.patch.object(harbor, 'ensure_browser_access', return_value=None)
        access.start()
        self.addCleanup(access.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.job = self.manager.add_jobs([YOUTUBE_URL])['jobs'][0]

    def record_bot_failure(self):
        with self.manager.lock:
            self.manager._record_failure(self.manager.jobs[0], BOT_ERROR)
            self.manager._save()

    def metadata(self):
        return {'id': 'example', 'title': 'Accessible example', 'formats': [{'format_id': '18', 'url': 'https://media.example.org/video?token=fixture_private_cookie_value', 'http_headers': {'Cookie': 'SESSION=fixture_private_cookie_value'}}], 'http_headers': {'Cookie': 'SESSION=fixture_private_cookie_value'}}

    def probe(self, metadata=None):
        response = subprocess.CompletedProcess([], 0, json.dumps(self.metadata() if metadata is None else metadata), '')
        with mock.patch.object(harbor, 'engine_prefix', return_value=['engine']), mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}), mock.patch.object(harbor.subprocess, 'run', return_value=response) as run:
            result = self.manager.test_auth(YOUTUBE_URL)
        return result, run.call_args.args[0]

    def test_bot_failure_pauses_queue_and_normal_resume_cannot_bypass_checkpoint(self):
        self.record_bot_failure()
        self.assertTrue(self.manager.paused)
        self.assertEqual(self.manager.auth_issue['kind'], 'youtube_login')
        self.assertTrue(self.manager.jobs[0]['auth_blocked'])
        with self.assertRaises(ValueError):
            self.manager.pause_queue(False)
        with self.assertRaises(ValueError):
            self.manager.action(self.job['id'], 'retry')
        with self.assertRaises(ValueError):
            self.manager.retry_auth_affected()

    def test_private_failure_does_not_pause_the_whole_queue(self):
        with self.manager.lock:
            self.manager._record_failure(self.manager.jobs[0], 'ERROR: This video is private. Use --cookies-from-browser or --cookies for authentication.')
        self.assertEqual(self.manager.jobs[0]['status'], 'failed')
        self.assertIsNone(self.manager.auth_issue)
        self.assertFalse(self.manager.paused)

    def test_first_bot_failure_stops_before_next_queued_download(self):
        self.manager.add_jobs(['https://www.youtube.com/watch?v=second'])
        count = self.root / 'engine-invocations.txt'
        code = ("from pathlib import Path\nimport sys\np=Path(" + repr(str(count)) + ")\n"
                + "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
                + "print(" + repr(BOT_ERROR) + ",flush=True)\nsys.exit(1)\n")
        health = {'yt_dlp': {'ok': True}, 'ffmpeg': {'ok': True}}
        with mock.patch.object(self.manager, 'health', return_value=health), mock.patch.object(harbor, 'build_command', return_value=[sys.executable, '-c', code]):
            thread = threading.Thread(target=self.manager._loop, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while not self.manager.auth_issue and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIsNotNone(self.manager.auth_issue)
                time.sleep(0.1)
                self.assertEqual(count.read_text(), '1')
                self.assertEqual(self.manager.jobs[1]['status'], 'queued')
                self.assertTrue(self.manager.paused)
            finally:
                self.manager.shutdown()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())

    def test_old_failed_logs_migrate_to_auth_checkpoint_without_losing_queue(self):
        self.manager.add_jobs(['https://www.youtube.com/watch?v=private', 'https://www.youtube.com/watch?v=pending'])
        first, private, pending = self.manager.jobs
        first.update(status='failed', error='Engine exited with code 1.', logs=[BOT_ERROR])
        private.update(status='failed', error='ERROR: This video is private', logs=[BOT_ERROR, 'ERROR: This video is private'])
        expected = [(job['id'], job['output_dir']) for job in self.manager.jobs]
        self.manager.shutdown()
        state_path = self.root / 'data' / 'state.json'
        state = json.loads(state_path.read_text())
        state.pop('auth_issue', None)
        state['settings'].pop('browser_profile', None)
        state_path.write_text(json.dumps(state))
        restarted = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        try:
            self.assertTrue(restarted.paused)
            self.assertEqual(restarted.auth_issue['kind'], 'youtube_login')
            self.assertTrue(restarted.jobs[0]['auth_blocked'])
            self.assertFalse(restarted.jobs[1].get('auth_blocked', False))
            self.assertEqual(restarted.jobs[2]['status'], 'queued')
            self.assertEqual([(job['id'], job['output_dir']) for job in restarted.jobs], expected)
        finally:
            restarted.shutdown()

    def test_bot_checkpoint_with_browser_none_never_reads_cookies(self):
        self.record_bot_failure()
        with mock.patch.object(harbor.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'browser'):
                self.manager.test_auth()
        run.assert_not_called()
        self.assertFalse(self.manager._auth_testing)

    def test_access_probe_simulates_extraction_and_discards_private_metadata(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        result, command = self.probe()
        self.assertTrue(result['ok'])
        for flag in ('--simulate', '--no-playlist', '--dump-single-json'):
            self.assertIn(flag, command)
        self.assertNotIn('--flat-playlist', command)
        self.assertNotIn('--no-simulate', command)
        self.assertEqual(command[command.index('--cookies-from-browser') + 1], 'brave')
        self.assertNotIn('--cookies', command)
        self.assertEqual(set(result), {'ok', 'message'})
        state = (self.root / 'data' / 'state.json').read_text()
        with mock.patch.object(self.manager, 'health', return_value={}):
            diagnostics = self.manager.diagnostics()
        self.assertNotIn('fixture_private_cookie_value', state + diagnostics + json.dumps(result))
        self.assertTrue(self.manager.auth_issue['can_retry'])

    def test_probe_without_downloadable_formats_does_not_unlock_retry(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        result, _ = self.probe({'id': 'example', 'title': 'Metadata only'})
        self.assertFalse(result['ok'])
        self.assertFalse(self.manager.auth_issue['can_retry'])
        with self.assertRaises(ValueError):
            self.manager.retry_auth_affected()

    def test_verified_bulk_retry_preserves_ids_destinations_and_partial_files(self):
        self.record_bot_failure()
        self.manager.add_jobs(['https://www.youtube.com/watch?v=private'])
        private = self.manager.jobs[1]
        private.update(status='failed', error='ERROR: This video is private')
        destination = Path(self.job['output_dir'])
        destination.mkdir(parents=True)
        partial = destination / 'video.mp4.part'
        partial.write_bytes(b'kept partial data')
        expected_id, expected_dir = self.job['id'], self.job['output_dir']
        self.manager.set_settings({'browser': 'brave'})
        self.probe()
        result = self.manager.retry_auth_affected(resume=True)
        self.assertEqual(result['requeued'], 1)
        self.assertEqual(self.manager.jobs[0]['status'], 'queued')
        self.assertEqual(self.manager.jobs[0]['id'], expected_id)
        self.assertEqual(self.manager.jobs[0]['output_dir'], expected_dir)
        self.assertEqual(self.manager.jobs[0]['attempt'], 0)
        self.assertEqual(self.manager.jobs[1]['status'], 'failed')
        self.assertEqual(partial.read_bytes(), b'kept partial data')
        self.assertIsNone(self.manager.auth_issue)
        self.assertFalse(self.manager.paused)

    def test_expired_access_check_requires_a_new_test_before_bulk_retry(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        self.probe()
        self.manager._auth_verified_at = time.monotonic() - 601
        with self.assertRaises(ValueError):
            self.manager.retry_auth_affected()
        self.assertEqual(self.manager.jobs[0]['status'], 'failed')

    def test_clear_queue_removes_auth_checkpoint(self):
        self.record_bot_failure()
        self.manager.clear_queue()
        self.assertEqual(self.manager.jobs, [])
        self.assertIsNone(self.manager.auth_issue)
        self.manager.pause_queue(False)
        saved = json.loads((self.root / 'data' / 'state.json').read_text())
        self.assertIsNone(saved['auth_issue'])

    def test_changed_profile_invalidates_an_inflight_successful_access_test(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        entered, release = threading.Event(), threading.Event()
        results = []
        def run(command, **kwargs):
            entered.set()
            release.wait(5)
            return subprocess.CompletedProcess(command, 0, json.dumps(self.metadata()), '')
        with mock.patch.object(harbor, 'engine_prefix', return_value=['engine']), mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}), mock.patch.object(harbor.subprocess, 'run', side_effect=run):
            thread = threading.Thread(target=lambda: results.append(self.manager.test_auth()), daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.manager.set_settings({'browser_profile': 'Profile 1'})
            finally:
                release.set()
                thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(results[0]['ok'])
        self.assertFalse(self.manager._auth_verified)
        self.assertFalse(self.manager.auth_issue['can_retry'])

    def test_clear_during_failed_access_test_does_not_recreate_checkpoint(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        entered, release = threading.Event(), threading.Event()
        results = []
        def run(command, **kwargs):
            entered.set()
            release.wait(5)
            return subprocess.CompletedProcess(command, 1, '', BOT_ERROR)
        with mock.patch.object(harbor, 'engine_prefix', return_value=['engine']), mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}), mock.patch.object(harbor.subprocess, 'run', side_effect=run):
            thread = threading.Thread(target=lambda: results.append(self.manager.test_auth()), daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.manager.clear_queue()
            finally:
                release.set()
                thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(results[0]['ok'])
        self.assertIsNone(self.manager.auth_issue)
        self.assertEqual(self.manager.jobs, [])
        self.assertFalse(self.manager._auth_testing)

    def test_successful_verification_is_not_trusted_across_restart(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        self.probe()
        self.manager.shutdown()
        restarted = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        try:
            self.assertTrue(restarted.paused)
            self.assertFalse(restarted._auth_verified)
            self.assertFalse(restarted.auth_issue['can_retry'])
        finally:
            restarted.shutdown()


    def test_active_download_prevents_cookie_access_probe(self):
        self.manager._running_id = self.job['id']
        try:
            with mock.patch.object(harbor.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    self.manager.test_auth(YOUTUBE_URL)
            run.assert_not_called()
        finally:
            self.manager._running_id = None

    def test_inflight_access_probe_prevents_download_start(self):
        self.manager._auth_testing = True
        try:
            with mock.patch.object(self.manager, 'health') as health, mock.patch.object(harbor, 'build_command') as command:
                self.manager._run_job(self.job['id'])
            health.assert_not_called()
            command.assert_not_called()
            self.assertEqual(self.manager.jobs[0]['status'], 'queued')
        finally:
            self.manager._auth_testing = False

    def test_failed_access_probe_does_not_persist_raw_cookie_headers(self):
        self.record_bot_failure()
        self.manager.set_settings({'browser': 'brave'})
        raw_error = BOT_ERROR + '\nCookie: SESSION=fixture_private_cookie_value'
        response = subprocess.CompletedProcess([], 1, '', raw_error)
        with mock.patch.object(harbor, 'engine_prefix', return_value=['engine']), mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}), mock.patch.object(harbor.subprocess, 'run', return_value=response):
            result = self.manager.test_auth()
        self.assertFalse(result['ok'])
        state = (self.root / 'data' / 'state.json').read_text()
        with mock.patch.object(self.manager, 'health', return_value={}):
            diagnostics = self.manager.diagnostics()
        self.assertNotIn('fixture_private_cookie_value', state + diagnostics + json.dumps(result))



class BrowserPrivacyPreflightTests(unittest.TestCase):
    def test_mac_brave_directory_permission_denial_is_actionable_and_auth_classified(self):
        with mock.patch.object(harbor.sys, 'platform', 'darwin'), mock.patch.object(harbor.Path, 'home', return_value=Path('/mock-user-home')), mock.patch.object(harbor.Path, 'is_dir', return_value=True), mock.patch.object(harbor.Path, 'iterdir', side_effect=PermissionError('Operation not permitted')) as listing, mock.patch.object(harbor.Path, 'open') as opening:
            with self.assertRaisesRegex(ValueError, 'macOS denied access') as caught:
                harbor.ensure_browser_access({'browser': 'brave'})
        listing.assert_called_once()
        opening.assert_not_called()
        issue = harbor.auth_issue_from_error(str(caught.exception), YOUTUBE_URL)
        self.assertEqual(issue['kind'], 'browser_cookies')

    def test_permitted_profile_listing_never_opens_cookie_database(self):
        with mock.patch.object(harbor.sys, 'platform', 'darwin'), mock.patch.object(harbor.Path, 'home', return_value=Path('/mock-user-home')), mock.patch.object(harbor.Path, 'is_dir', return_value=True), mock.patch.object(harbor.Path, 'iterdir', return_value=iter([Path('Default')])) as listing, mock.patch.object(harbor.Path, 'open') as opening:
            self.assertIsNone(harbor.ensure_browser_access({'browser': 'brave'}))
        listing.assert_called_once()
        opening.assert_not_called()

    def test_browser_none_and_non_mac_platform_do_not_inspect_brave_profile(self):
        for platform, browser in (('darwin', 'none'), ('win32', 'brave')):
            with self.subTest(platform=platform, browser=browser), mock.patch.object(harbor.sys, 'platform', platform), mock.patch.object(harbor.Path, 'home') as home, mock.patch.object(harbor.Path, 'iterdir') as listing:
                self.assertIsNone(harbor.ensure_browser_access({'browser': browser}))
                home.assert_not_called()
                listing.assert_not_called()


if __name__ == '__main__':
    unittest.main()
