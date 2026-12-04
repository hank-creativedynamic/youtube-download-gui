"""Public operations may recover once from an unreadable opted-in login."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harbor

VIDEO = 'https://www.youtube.com/watch?v=example'
PLAYLIST = 'https://www.youtube.com/playlist?list=PLExample'
DPAPI = 'ERROR: Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927 for more info'
BOT = "ERROR: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies for authentication."
PRIVATE = 'ERROR: This video is private. Use --cookies-from-browser or --cookies for authentication.'


class BrowserCookieErrorTests(unittest.TestCase):
    def test_identifies_actual_browser_read_and_decryption_failures(self):
        for error in (DPAPI, 'ERROR: Unable to extract browser cookies',
                      'ERROR: could not find Brave cookies database',
                      'ERROR: Could not copy Chrome cookie database',
                      'ERROR: Keychain access denied', 'ERROR: Cookie database is locked'):
            with self.subTest(error=error):
                self.assertTrue(harbor.browser_cookie_error(error))

    def test_cookie_in_authentication_help_does_not_mean_extraction_failed(self):
        for error in (BOT, PRIVATE, 'ERROR: Sign in to confirm your age. Use --cookies for authentication.',
                      'ERROR: HTTP Error 403: Forbidden', 'ERROR: Connection timed out',
                      'ERROR: No space left on device', 'ERROR: Permission denied writing file',
                      'ERROR: Requested format is not available'):
            with self.subTest(error=error):
                self.assertFalse(harbor.browser_cookie_error(error))


class CookieListingFallbackTests(unittest.TestCase):
    def setUp(self):
        self.settings = {'browser': 'brave', 'browser_profile': 'Profile 1',
                         'output_dir': '/unused', 'max_attempts': 3}
        self.saved_settings = copy.deepcopy(self.settings)
        for name, value in [('engine_prefix', ['fake-engine']), ('javascript_runtime', {'ok': False}),
                            ('ensure_browser_access', None)]:
            patcher = mock.patch.object(harbor, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def success(kind='videos'):
        entries = ([{'id': 'PLExample', 'url': PLAYLIST, 'title': 'Example playlist'}]
                   if kind == 'playlists' else [{'id': 'example', 'url': VIDEO, 'title': 'Example video'}])
        return subprocess.CompletedProcess([], 0, json.dumps({'title': 'Example playlist', 'entries': entries}), '')

    @staticmethod
    def failure(error=DPAPI):
        return subprocess.CompletedProcess([], 1, '', error)

    def assert_login_then_public(self, calls):
        self.assertEqual(len(calls), 2)
        first, second = [item.args[0] for item in calls]
        self.assertEqual(first[first.index('--cookies-from-browser') + 1], 'brave:Profile 1')
        self.assertNotIn('--cookies-from-browser', second)
        self.assertNotIn('--cookies', second)
        self.assertEqual(first[-1], second[-1])
        self.assertEqual(self.settings, self.saved_settings)

    def test_video_search_recovers_once_without_changing_selected_login(self):
        with mock.patch.object(harbor.subprocess, 'run', side_effect=[self.failure(), self.success()]) as run:
            result = harbor.search('example', 'videos', self.settings)
        self.assert_login_then_public(run.call_args_list)
        self.assertEqual([r['url'] for r in result['results']], [VIDEO])
        self.assertTrue(result.get('cookie_fallback'))
        self.assertTrue(result.get('warning'))
        self.assertNotIn(DPAPI, result['warning'])

    def test_playlist_search_recovers_once_and_labels_public_results(self):
        with mock.patch.object(harbor.subprocess, 'run', side_effect=[self.failure(), self.success('playlists')]) as run:
            result = harbor.search('example', 'playlists', self.settings)
        self.assert_login_then_public(run.call_args_list)
        self.assertEqual([r['url'] for r in result['results']], [PLAYLIST])
        self.assertTrue(result.get('cookie_fallback'))

    def test_public_playlist_expansion_recovers_from_cookie_failure(self):
        with mock.patch.object(harbor.subprocess, 'run', side_effect=[self.failure(), self.success()]) as run:
            result = harbor.expand_playlist(PLAYLIST, self.settings)
        self.assert_login_then_public(run.call_args_list)
        self.assertEqual([r['url'] for r in result['entries']], [VIDEO])
        self.assertEqual(result['title'], 'Example playlist')

    def test_valid_browser_login_does_not_add_anonymous_request_or_warning(self):
        with mock.patch.object(harbor.subprocess, 'run', return_value=self.success()) as run:
            result = harbor.search('example', 'videos', self.settings)
        self.assertEqual(run.call_count, 1)
        self.assertFalse(result.get('cookie_fallback', False))
        self.assertFalse(result.get('warning'))

    def test_browser_none_does_not_retry_a_cookie_looking_error(self):
        settings = dict(self.settings, browser='none')
        with mock.patch.object(harbor.subprocess, 'run', return_value=self.failure()) as run:
            with self.assertRaises(ValueError):
                harbor.search('example', 'videos', settings)
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('--cookies-from-browser', run.call_args.args[0])

    def test_network_private_bot_and_format_errors_do_not_trigger_anonymous_retry(self):
        for error in ('ERROR: Connection timed out', PRIVATE, BOT,
                      'ERROR: Requested format is not available', 'ERROR: HTTP Error 403: Forbidden'):
            with self.subTest(error=error), mock.patch.object(harbor.subprocess, 'run', return_value=self.failure(error)) as run:
                with self.assertRaises(ValueError):
                    harbor.search('example', 'videos', self.settings)
                self.assertEqual(run.call_count, 1)

    def test_anonymous_failure_reports_current_problem_without_old_dpapi_text(self):
        with mock.patch.object(harbor.subprocess, 'run', side_effect=[self.failure(), self.failure('ERROR: Connection timed out')]) as run:
            with self.assertRaises(ValueError) as caught:
                harbor.search('example', 'videos', self.settings)
        self.assert_login_then_public(run.call_args_list)
        message = str(caught.exception)
        self.assertIn('timed out', message.lower())
        self.assertNotIn('DPAPI', message)

    def test_second_cookie_failure_is_terminal_instead_of_a_fallback_loop(self):
        with mock.patch.object(harbor.subprocess, 'run', return_value=self.failure()) as run:
            with self.assertRaises(ValueError):
                harbor.search('example', 'videos', self.settings)
        self.assertEqual(run.call_count, 2)

    def test_repeated_engine_dpapi_text_becomes_one_short_actionable_message(self):
        error = DPAPI + DPAPI + "\nTraceback:\nAttributeError: 'NoneType' object has no attribute 'decode'"
        with mock.patch.object(harbor.subprocess, 'run', return_value=self.failure(error)):
            with self.assertRaises(ValueError) as caught:
                harbor.search('example', 'videos', self.settings)
        message = str(caught.exception)
        self.assertIn('Firefox', message)
        self.assertNotIn('Traceback', message)
        self.assertNotIn('NoneType', message)
        self.assertLess(len(message), 800)

    def test_browser_privacy_preflight_can_recover_without_reading_browser_data(self):
        def access(settings):
            if settings['browser'] != 'none':
                raise ValueError("Unable to extract browser cookies: macOS denied access to Brave's profile")
        with mock.patch.object(harbor, 'ensure_browser_access', side_effect=access) as preflight, mock.patch.object(harbor.subprocess, 'run', return_value=self.success()) as run:
            result = harbor.search('example', 'videos', self.settings)
        self.assertEqual([call.args[0]['browser'] for call in preflight.call_args_list], ['brave', 'none'])
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('--cookies-from-browser', run.call_args.args[0])
        self.assertTrue(result.get('cookie_fallback'))
        self.assertEqual(self.settings, self.saved_settings)


class CookieDownloadFallbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.manager = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.manager.set_settings({'browser': 'brave', 'browser_profile': 'Profile 1', 'max_attempts': 1})
        self.job = self.manager.add_jobs([VIDEO])['jobs'][0]
        self.ident, self.destination = self.job['id'], self.job['output_dir']
        self.script = self.root / 'fake_engine.py'
        self.invocations = self.root / 'calls.json'
        for target, name, value in [(self.manager, 'health', {'yt_dlp': {'ok': True}, 'ffmpeg': {'ok': True}}),
                                    (harbor, 'engine_prefix', [sys.executable, str(self.script)]),
                                    (harbor, 'javascript_runtime', {'ok': False}),
                                    (harbor, 'ensure_browser_access', None)]:
            patcher = mock.patch.object(target, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_engine(self, first_error=DPAPI, public_error=None):
        self.script.write_text(
            "from pathlib import Path\nimport json,sys\n"
            + "counter=Path(" + repr(str(self.invocations)) + ")\n"
            + "calls=json.loads(counter.read_text()) if counter.exists() else []\n"
            + "calls.append(sys.argv[1:]);counter.write_text(json.dumps(calls))\n"
            + "if '--cookies-from-browser' in sys.argv:\n"
            + " print(" + repr(first_error) + ",flush=True);sys.exit(1)\n"
            + ("print(" + repr(public_error) + ",flush=True);sys.exit(1)\n" if public_error else
               "path=Path(sys.argv[sys.argv.index('--paths')+1])/'video.mp4'\n"
               + "path.write_bytes(b'complete public media')\n"
               + "print('__HARBOR_FILE__'+json.dumps(str(path)),flush=True)\n"), encoding='utf-8')
        self.manager._run_job(self.ident)
        return self.manager.jobs[0], json.loads(self.invocations.read_text())

    def assert_two_preserved_destinations(self, calls):
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][calls[0].index('--cookies-from-browser') + 1], 'brave:Profile 1')
        self.assertNotIn('--cookies-from-browser', calls[1])
        self.assertNotIn('--cookies', calls[1])
        self.assertEqual([cmd[cmd.index('--paths') + 1] for cmd in calls], [self.destination, self.destination])
        self.assertEqual(self.manager.settings['browser'], 'brave')
        self.assertEqual(self.manager.settings['browser_profile'], 'Profile 1')
        self.assertEqual(self.manager.jobs[0]['id'], self.ident)

    def test_one_attempt_limit_still_allows_one_cookie_recovery_and_verified_completion(self):
        job, calls = self.run_engine()
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(len(job['files']), 1)
        self.assertEqual(Path(job['files'][0]).read_bytes(), b'complete public media')
        self.assertIsNone(self.manager.auth_issue)
        self.assertFalse(self.manager.paused)
        self.assertEqual(self.manager._processes, {})

    def test_cookie_error_followed_by_long_engine_traceback_still_recovers(self):
        traceback = DPAPI + '\nTraceback (most recent call last):\n' + '\n'.join(
            '  File engine.py, line ' + str(number) for number in range(25))
        traceback += "\nAttributeError: 'NoneType' object has no attribute 'decode'"
        job, calls = self.run_engine(first_error=traceback)
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'completed')

    def test_anonymous_private_failure_is_not_misclassified_from_old_dpapi_log(self):
        job, calls = self.run_engine(public_error=PRIVATE)
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'failed')
        self.assertIn('private', job['error'].lower())
        self.assertNotIn('DPAPI', job['error'])
        self.assertIsNone(self.manager.auth_issue)
        self.assertFalse(job.get('auth_blocked', False))
        self.assertFalse(self.manager.paused)

    def test_anonymous_network_failure_stops_at_the_normal_attempt_limit(self):
        job, calls = self.run_engine(public_error='ERROR: Connection timed out')
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'failed')
        self.assertIn('timed out', job['error'].lower())
        self.assertNotIn('DPAPI', job['error'])
        self.assertIsNone(self.manager.auth_issue)

    def test_anonymous_unknown_failure_does_not_restore_old_cookie_checkpoint_after_restart(self):
        job, calls = self.run_engine(public_error='ERROR: Unrecognized processing failure')
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'failed')
        self.assertNotIn('DPAPI', job['error'])
        self.manager.shutdown()
        restarted = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        try:
            self.assertEqual(restarted.jobs[0]['id'], self.ident)
            self.assertEqual(restarted.jobs[0]['status'], 'failed')
            self.assertIsNone(restarted.auth_issue)
            self.assertFalse(restarted.paused)
        finally:
            restarted.shutdown()

    def test_browser_privacy_preflight_retries_public_download_without_touching_cookies(self):
        def access(settings):
            if settings['browser'] != 'none':
                raise ValueError("Unable to extract browser cookies: macOS denied access to Brave's profile")
        with mock.patch.object(harbor, 'ensure_browser_access', side_effect=access) as preflight:
            job, calls = self.run_engine()
        self.assertEqual([call.args[0]['browser'] for call in preflight.call_args_list], ['brave', 'none'])
        self.assertEqual(len(calls), 1)
        self.assertNotIn('--cookies-from-browser', calls[0])
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(self.manager.settings['browser'], 'brave')

    def test_anonymous_bot_check_still_pauses_queue_for_real_signin(self):
        job, calls = self.run_engine(public_error=BOT)
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(self.manager.auth_issue['kind'], 'youtube_login')
        self.assertTrue(self.manager.paused)

    def test_anonymous_second_cookie_error_cannot_retry_indefinitely(self):
        job, calls = self.run_engine(public_error=DPAPI)
        self.assert_two_preserved_destinations(calls)
        self.assertEqual(job['status'], 'failed')

    def test_ordinary_private_failure_does_not_drop_selected_login(self):
        job, calls = self.run_engine(first_error=PRIVATE)
        self.assertEqual(len(calls), 1)
        self.assertEqual(job['status'], 'failed')
        self.assertIsNone(self.manager.auth_issue)

    def test_strict_access_probe_does_not_turn_cookie_failure_into_anonymous_success(self):
        response = subprocess.CompletedProcess([], 1, '', DPAPI)
        with mock.patch.object(harbor.subprocess, 'run', return_value=response) as run:
            result = self.manager.test_auth(VIDEO)
        self.assertFalse(result['ok'])
        self.assertEqual(run.call_count, 1)
        self.assertIn('--cookies-from-browser', run.call_args.args[0])
        self.assertEqual(self.manager.auth_issue['kind'], 'browser_cookies')
        self.assertFalse(self.manager.auth_issue['can_retry'])


if __name__ == '__main__':
    unittest.main()
