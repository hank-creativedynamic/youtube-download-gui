"""Regression tests for reliability and security boundaries, without external downloads."""
from __future__ import annotations

import http.client
import json
import subprocess
import stat
import zipfile
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

# harbor.py is deliberately imported normally so its actual public API is exercised.
import harbor


class URLValidationTests(unittest.TestCase):
    def test_valid_http_and_https_links_are_accepted(self):
        for url in ("https://www.youtube.com/watch?v=example", "http://media.example.org/file.mp4", "https://example.org/video?q=hello%20world&x=1"):
            with self.subTest(url=url):
                self.assertEqual(harbor.validate_url(url), url)

    def test_non_web_schemes_and_cli_options_are_rejected(self):
        for url in ("--exec=touch /tmp/unsafe", "file:///etc/passwd", "ftp://example.org/a", "javascript:alert(1)", "data:text/html,x", "example.org/video", "", "https://"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    harbor.validate_url(url)

    def test_credentials_and_control_characters_are_rejected(self):
        for url in ("https://user:secret@example.org/video", "https://example.org/video\n--exec=bad", "https://example.org/video\r", "https://example.org/\x00bad"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    harbor.validate_url(url)

    def test_local_network_literal_addresses_are_rejected(self):
        for url in ("http://localhost/a", "http://127.0.0.1/a", "http://127.99.0.1/a", "http://10.0.0.2/a", "http://192.168.1.2/a", "http://169.254.169.254/latest/meta-data", "http://[::1]/a", "http://[fc00::1]/a"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    harbor.validate_url(url)


class ErrorClassificationTests(unittest.TestCase):
    def assertRetryable(self, message, expected):
        result = harbor.classify_error(message)
        self.assertEqual(len(result), 3)
        kind, recovery, retryable = result
        self.assertIsInstance(kind, str)
        self.assertTrue(recovery, "Every failure should explain a recovery action")
        self.assertIs(retryable, expected)

    def test_transient_network_failures_can_retry(self):
        for message in ("ERROR: Connection timed out", "ERROR: HTTP Error 503: Service Unavailable", "ERROR: HTTP Error 429: Too Many Requests", "ERROR: Connection reset by peer"):
            with self.subTest(message=message):
                self.assertRetryable(message, True)

    def test_unavailable_content_does_not_retry_forever(self):
        for message in ("ERROR: Video unavailable", "ERROR: This video is private", "ERROR: Unsupported URL: https://example.org", "ERROR: Sign in to confirm your age"):
            with self.subTest(message=message):
                self.assertRetryable(message, False)

    def test_disk_and_permission_failures_require_user_action(self):
        for message in ("ERROR: No space left on device", "ERROR: Permission denied"):
            with self.subTest(message=message):
                self.assertRetryable(message, False)


class OutputVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.destination = self.root / "job"
        self.destination.mkdir()

    def test_nonempty_file_inside_job_directory_is_verified(self):
        path = self.destination / "video.mp4"
        path.write_bytes(b"media data")
        self.assertEqual(harbor.verify_outputs([str(path)], self.destination), [str(path.resolve())])

    def test_missing_file_is_not_success(self):
        with self.assertRaises(ValueError):
            harbor.verify_outputs([str(self.destination / "missing.mp4")], self.destination)

    def test_empty_file_is_not_success(self):
        path = self.destination / "empty.mp4"
        path.touch()
        with self.assertRaises(ValueError):
            harbor.verify_outputs([str(path)], self.destination)

    def test_no_reported_outputs_is_not_success(self):
        with self.assertRaises(ValueError):
            harbor.verify_outputs([], self.destination)

    def test_unrelated_file_outside_job_directory_is_rejected(self):
        outside = self.root / "unrelated.mp4"
        outside.write_bytes(b"old unrelated data")
        with self.assertRaises(ValueError):
            harbor.verify_outputs([str(outside)], self.destination)

    def test_symlink_to_outside_file_is_rejected(self):
        outside = self.root / "unrelated.mp4"
        outside.write_bytes(b"old unrelated data")
        alias = self.destination / "linked.mp4"
        try:
            alias.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks unavailable")
        with self.assertRaises(ValueError):
            harbor.verify_outputs([str(alias)], self.destination)

    def test_directory_is_not_a_completed_output(self):
        with self.assertRaises(ValueError):
            harbor.verify_outputs([str(self.destination)], self.destination)


class CommandConstructionTests(unittest.TestCase):
    def make_command(self, **changes):
        job = {
            "id": "test-job", "url": "https://example.org/video?q=a&b=c",
            "title": "test video", "mode": "video", "quality": "best",
            "output_dir": "/tmp/Harbor test/test-job", "attempt": 1,
        }
        job.update(changes)
        settings = {"output_dir": "/tmp/Harbor test", "browser": "none", "max_attempts": 3}
        return harbor.build_command(job, settings, engine=[sys.executable, "-m", "yt_dlp"])

    def test_command_keeps_url_as_one_argument_after_option_separator(self):
        command = self.make_command()
        self.assertIsInstance(command, list)
        self.assertEqual(command[:3], [sys.executable, "-m", "yt_dlp"])
        self.assertEqual(command[-2:], ["--", "https://example.org/video?q=a&b=c"])

    def test_command_enforces_resume_and_strict_fragment_handling(self):
        command = self.make_command()
        for option in ("--continue", "--part", "--abort-on-unavailable-fragments", "--ignore-config", "--no-playlist", "--no-simulate"):
            with self.subTest(option=option):
                self.assertIn(option, command)
        self.assertNotIn("--ignore-errors", command)
        self.assertNotIn("--no-check-certificates", command)
        self.assertNotIn("--skip-unavailable-fragments", command)

    def test_retries_are_bounded(self):
        command = self.make_command()
        self.assertNotIn("infinite", command)
        for option in ("--retries", "--fragment-retries"):
            self.assertIn(option, command)
            count = int(command[command.index(option) + 1])
            self.assertGreater(count, 0)
            self.assertLessEqual(count, 10)

    def test_audio_mode_requests_extraction(self):
        command = self.make_command(mode="audio")
        self.assertTrue("--extract-audio" in command or "-x" in command)
        self.assertIn("--audio-format", command)


class QueuePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data_dir = self.root / "data"
        self.output_dir = self.root / "downloads"
        self.manager = self.new_manager()

    def new_manager(self):
        manager = harbor.Manager(self.data_dir, self.output_dir, start_worker=False)
        self.addCleanup(manager.shutdown)
        return manager

    def test_queue_and_job_destination_survive_restart(self):
        jobs = self.manager.add_jobs(["https://example.org/video"])["jobs"]
        original = jobs[0]
        self.manager.shutdown()
        restarted = self.new_manager()
        restored = restarted.snapshot()["jobs"][0]
        self.assertEqual(restored["id"], original["id"])
        self.assertEqual(restored["url"], original["url"])
        self.assertEqual(restored["output_dir"], original["output_dir"])
        self.assertEqual(restored["status"], "queued")

    def test_interrupted_job_restores_paused(self):
        self.manager.add_jobs(["https://example.org/video"])
        self.manager.shutdown()
        path = self.data_dir / "state.json"
        state = json.loads(path.read_text())
        state["jobs"][0]["status"] = "downloading"
        state["jobs"][0]["progress"] = 42.5
        path.write_text(json.dumps(state))
        restored = self.new_manager().snapshot()["jobs"][0]
        self.assertEqual(restored["status"], "paused")

    def test_output_directory_is_stable_across_settings_change_and_resume(self):
        original = self.manager.add_jobs(["https://example.org/video"])["jobs"][0]
        destination = original["output_dir"]
        self.manager.set_settings({"output_dir": str(self.root / "new destination")})
        self.manager.action(original["id"], "pause")
        self.manager.action(original["id"], "retry")
        restored = self.manager.snapshot()["jobs"][0]
        self.assertEqual(restored["output_dir"], destination)
        self.assertEqual(restored["status"], "queued")

    def test_job_directories_do_not_collide(self):
        jobs = self.manager.add_jobs(["https://example.org/one", "https://example.org/two"])["jobs"]
        self.assertNotEqual(jobs[0]["output_dir"], jobs[1]["output_dir"])
        for job in jobs:
            self.assertTrue(Path(job["output_dir"]).is_relative_to(self.output_dir.resolve()))

    def test_invalid_batch_does_not_enqueue_partial_batch(self):
        with self.assertRaises(ValueError):
            self.manager.add_jobs(["https://example.org/good", "--exec=bad"])
        self.assertEqual(self.manager.snapshot()["jobs"], [])

    def test_corrupt_state_is_preserved_for_recovery(self):
        self.manager.shutdown()
        corrupt = self.data_dir / "state.json"
        corrupt.write_text("{broken state")
        restarted = self.new_manager()
        self.assertEqual(restarted.snapshot()["jobs"], [])
        backups = [p for p in self.data_dir.iterdir() if "corrupt" in p.name]
        self.assertTrue(backups, "Original malformed state should be backed up")
        self.assertTrue(any("{broken state" in p.read_text() for p in backups if p.is_file()))

    def test_invalid_retry_limits_and_browser_names_are_rejected(self):
        for patch in ({"max_attempts": 0}, {"max_attempts": 6}, {"max_attempts": -1}, {"max_attempts": 2.5}, {"browser": "arbitrary --exec=bad"}):
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    self.manager.set_settings(patch)

    def test_existing_file_cannot_be_used_as_output_directory(self):
        path = self.root / "existing-file"
        path.write_text("not a directory")
        with self.assertRaises((ValueError, OSError)):
            self.manager.set_settings({"output_dir": str(path)})


class WorkerProcessTests(unittest.TestCase):
    """Use real short-lived local processes, without invoking yt-dlp or a network."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = harbor.Manager(self.root / "data", self.root / "downloads", start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.job = self.manager.add_jobs(["https://example.org/video"])["jobs"][0]
        self.health = mock.patch.object(self.manager, "health", return_value={
            "yt_dlp": {"ok": True}, "ffmpeg": {"ok": True},
        })
        self.health.start()
        self.addCleanup(self.health.stop)

    def run_script(self, code):
        script = self.root / "fake_engine.py"
        script.write_text(code, encoding="utf-8")
        with mock.patch.object(harbor, "build_command", return_value=[sys.executable, str(script)]):
            self.manager._run_job(self.job["id"])
        return self.manager.jobs[0]

    def test_zero_exit_without_output_is_failed(self):
        result = self.run_script("print('The engine exited without producing a file')\n")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["attempt"], 1)
        self.assertEqual(result["files"], [])
        self.assertIn("final file", result["error"])

    def test_zero_exit_with_missing_reported_file_is_failed(self):
        missing = str(Path(self.job["output_dir"]) / "missing.mp4")
        result = self.run_script("import json\nprint('__HARBOR_FILE__' + json.dumps(" + repr(missing) + "))\n")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["files"], [])

    def test_verified_output_is_completed(self):
        output = str(Path(self.job["output_dir"]) / "video.mp4")
        code = ("import json\nfrom pathlib import Path\n"
                + "path = Path(" + repr(output) + ")\n"
                + "path.write_bytes(b'finished media file')\n"
                + "print('__HARBOR_TITLE__' + json.dumps('A downloaded title'))\n"
                + "print('__HARBOR_FILE__' + json.dumps(str(path)))\n")
        result = self.run_script(code)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["progress"], 100)
        self.assertEqual(result["title"], "A downloaded title")
        self.assertEqual(result["files"], [str(Path(output).resolve())])

    def test_process_failure_does_not_report_completed_even_with_a_file(self):
        output = str(Path(self.job["output_dir"]) / "video.mp4")
        code = ("import json,sys\nfrom pathlib import Path\n"
                + "path = Path(" + repr(output) + ")\npath.write_bytes(b'partial media')\n"
                + "print('__HARBOR_FILE__' + json.dumps(str(path)))\n"
                + "print('ERROR: Permission denied')\nsys.exit(1)\n")
        result = self.run_script(code)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["files"], [])
        self.assertEqual(result["attempt"], 1)

    def test_transient_process_failure_stops_at_attempt_limit(self):
        self.manager.set_settings({"max_attempts": 2})
        counter = self.root / "attempt-count.txt"
        code = ("import sys\nfrom pathlib import Path\n"
                + "p=Path(" + repr(str(counter)) + ")\n"
                + "n=int(p.read_text()) if p.exists() else 0\np.write_text(str(n+1))\n"
                + "print('ERROR: Connection timed out')\nsys.exit(1)\n")
        result = self.run_script(code)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["attempt"], 2)
        self.assertEqual(counter.read_text(), "2")
        self.assertTrue(result["recovery"])


class StopAndResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = harbor.Manager(self.root / "data", self.root / "downloads", start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.job = self.manager.add_jobs(["https://example.org/video"])["jobs"][0]

    def wait_until(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.01)
        self.fail("Timed out waiting for worker state")

    def test_cancel_stops_process_and_preserves_partial_file(self):
        partial = Path(self.job["output_dir"]) / "video.mp4.part"
        code = ("import json,time\nfrom pathlib import Path\n"
                + "Path(" + repr(str(partial)) + ").write_bytes(b'partial download')\n"
                + "print('__HARBOR_PROGRESS__' + json.dumps({'status':'downloading','downloaded_bytes':25,'total_bytes':100}),flush=True)\n"
                + "time.sleep(30)\n")
        health = {"yt_dlp": {"ok": True}, "ffmpeg": {"ok": True}}
        with mock.patch.object(self.manager, "health", return_value=health), mock.patch.object(harbor, "build_command", return_value=[sys.executable, "-c", code]):
            thread = threading.Thread(target=self.manager._run_job, args=(self.job["id"],), daemon=True)
            thread.start()
            self.wait_until(lambda: self.manager.jobs[0]["status"] == "downloading")
            self.assertEqual(self.manager.jobs[0]["progress"], 25)
            self.manager.action(self.job["id"], "cancel")
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive(), "Cancel must terminate the active process promptly")
        self.assertEqual(self.manager.jobs[0]["status"], "cancelled")
        self.assertEqual(self.manager.jobs[0]["files"], [])
        self.assertEqual(partial.read_bytes(), b"partial download")
        self.assertNotIn(self.job["id"], self.manager._processes)

    def test_retry_waits_for_the_previous_preflight_to_finish(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        health = {"yt_dlp": {"ok": True}, "ffmpeg": {"ok": True}}
        def blocked_health():
            entered.set()
            release.wait(5)
            return health
        with mock.patch.object(self.manager, "health", side_effect=blocked_health):
            thread = threading.Thread(target=self.manager._run_job, args=(self.job["id"],), daemon=True)
            thread.start()
            self.assertTrue(entered.wait(5))
            self.manager.action(self.job["id"], "pause")
            with self.assertRaises(ValueError):
                self.manager.action(self.job["id"], "retry")
            release.set()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.manager.jobs[0]["status"], "paused")
        self.manager.action(self.job["id"], "retry")
        self.assertEqual(self.manager.jobs[0]["status"], "queued")


class HTTPBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.manager = harbor.Manager(root / "data", root / "downloads", start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.snapshot = mock.patch.object(self.manager, "snapshot", return_value={"jobs": [], "settings": {}, "health": {}})
        self.snapshot.start()
        self.addCleanup(self.snapshot.stop)
        self.server = harbor.Server(("127.0.0.1", 0), harbor.Handler)
        self.server.manager, self.server.token = self.manager, "unit-test-token"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method="GET", path="/api/state", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), json.loads(data)
        finally:
            conn.close()

    def test_api_requires_correct_token(self):
        for headers in ({}, {"X-Harbor-Token": "wrong-token"}):
            with self.subTest(headers=headers):
                status, _, _ = self.request(headers=headers)
                self.assertEqual(status, 401)
        status, headers, data = self.request(headers={"X-Harbor-Token": "unit-test-token"})
        self.assertEqual(status, 200)
        self.assertEqual(data["jobs"], [])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_foreign_origin_is_rejected_even_with_correct_token(self):
        status, _, _ = self.request(headers={"X-Harbor-Token": "unit-test-token", "Origin": "https://hostile.example"})
        self.assertEqual(status, 403)

    def test_rebound_hostname_is_rejected_even_with_correct_token(self):
        status, _, _ = self.request(headers={"X-Harbor-Token": "unit-test-token", "Host": "hostile.example"})
        self.assertEqual(status, 403)

    def test_unauthenticated_post_does_not_modify_queue(self):
        status, _, _ = self.request("POST", "/api/jobs", json.dumps({"urls": ["https://example.org/video"]}), {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        self.assertEqual(self.manager.jobs, [])

    def test_authenticated_post_adds_download(self):
        status, _, result = self.request("POST", "/api/jobs", json.dumps({"urls": ["https://example.org/video"]}), {"Content-Type": "application/json", "X-Harbor-Token": "unit-test-token"})
        self.assertEqual(status, 200)
        self.assertEqual(len(result["jobs"]), 1)
        self.assertEqual(len(self.manager.jobs), 1)

    def test_invalid_json_and_scalar_bodies_are_rejected(self):
        for body in ("{broken", "[]", '"text"'):
            with self.subTest(body=body):
                status, _, _ = self.request("POST", "/api/jobs", body, {"Content-Type": "application/json", "X-Harbor-Token": "unit-test-token"})
                self.assertEqual(status, 400)
        self.assertEqual(self.manager.jobs, [])

    def test_oversized_request_is_rejected_before_reading(self):
        status, _, _ = self.request("POST", "/api/jobs", None, {"Content-Length": "100000", "Content-Type": "application/json", "X-Harbor-Token": "unit-test-token"})
        self.assertEqual(status, 400)
        self.assertEqual(self.manager.jobs, [])


class SearchAndPlaylistTests(unittest.TestCase):
    def make_entries(self, count):
        return [{"id": f"video-{i}", "title": f"Video {i}", "url": f"https://www.youtube.com/watch?v=video-{i}"} for i in range(count)]

    def test_video_search_caps_results_at_ten(self):
        with mock.patch.object(harbor, "run_listing", return_value={"entries": self.make_entries(25)}) as listing:
            result = harbor.search("  blender animation  ", "videos", {"browser": "none"})
        self.assertEqual(len(result["results"]), 10)
        self.assertEqual(result["query"], "blender animation")
        listing.assert_called_once_with("ytsearch10:blender animation", {"browser": "none"})

    def test_playlist_search_uses_youtube_playlist_filter_and_ignores_channels(self):
        entries = [{"id": "PL-example", "title": "Example playlist", "url": "https://www.youtube.com/playlist?list=PL-example"},
                   {"id": "channel", "title": "Channel", "url": "https://www.youtube.com/@channel"}]
        with mock.patch.object(harbor, "run_listing", return_value={"entries": entries}) as listing:
            result = harbor.search("music & art", "playlists", {})
        target, settings = listing.call_args.args
        parsed = harbor.urllib.parse.urlsplit(target)
        query = harbor.urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.hostname, "www.youtube.com")
        self.assertEqual(parsed.path, "/results")
        self.assertEqual(query["search_query"], ["music & art"])
        self.assertEqual(query["sp"], ["EgIQAw=="])
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["kind"], "playlist")
        self.assertEqual(result["results"][0]["id"], "PL-example")

    def test_search_validation_fails_before_loading(self):
        with mock.patch.object(harbor, "run_listing") as listing:
            for query, kind in (("", "videos"), ("x" * 301, "videos"), ("hello\nworld", "videos"), ("hello", "channels")):
                with self.subTest(query=query, kind=kind), self.assertRaises(ValueError):
                    harbor.search(query, kind, {})
        listing.assert_not_called()

    def test_video_search_normalizes_to_single_video_without_playlist_parameter(self):
        entry = {"id": "abc", "url": "https://www.youtube.com/watch?v=abc&list=PL-example", "title": "Video"}
        with mock.patch.object(harbor, "run_listing", return_value={"entries": [entry]}):
            result = harbor.search("video", "videos", {})
        self.assertEqual(result["results"][0]["url"], "https://www.youtube.com/watch?v=abc")

    def test_playlist_expansion_deduplicates_video_links(self):
        entries = self.make_entries(3)
        entries += [dict(entries[0], url=entries[0]["url"] + "&list=PL-example"), None]
        with mock.patch.object(harbor, "run_listing", return_value={"title": "A playlist", "entries": entries}) as listing:
            result = harbor.expand_playlist("https://www.youtube.com/playlist?list=PL-example", {})
        self.assertEqual(len(result["entries"]), 3)
        self.assertFalse(result["truncated"])
        listing.assert_called_once_with("https://www.youtube.com/playlist?list=PL-example", {}, timeout=120, limit=501)

    def test_playlist_expansion_caps_at_five_hundred_and_reports_truncation(self):
        with mock.patch.object(harbor, "run_listing", return_value={"title": "Large playlist", "entries": self.make_entries(501)}):
            result = harbor.expand_playlist("https://www.youtube.com/playlist?list=PL-example", {})
        self.assertEqual(len(result["entries"]), 500)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["limit"], 500)

    def test_explicit_playlist_selection_creates_separate_jobs_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = harbor.Manager(root / "data", root / "downloads", start_worker=False)
            try:
                entries = self.make_entries(3) + [self.make_entries(1)[0]]
                with mock.patch.object(harbor, "run_listing", return_value={"title": "A playlist", "entries": entries}):
                    result = manager.add_jobs(["https://www.youtube.com/playlist?list=PL-example"], playlists=True)
                self.assertEqual(len(result["jobs"]), 3)
                self.assertEqual({job["output_dir"] for job in result["jobs"]}, {str((root / "downloads" / "A playlist").resolve())})
                self.assertEqual({job["title"] for job in result["jobs"]}, {"Video 0", "Video 1", "Video 2"})
                self.assertTrue(all(job["status"] == "queued" for job in result["jobs"]))
            finally:
                manager.shutdown()

    def test_playlist_is_never_expanded_without_explicit_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = harbor.Manager(root / "data", root / "downloads", start_worker=False)
            try:
                with mock.patch.object(harbor, "run_listing") as listing:
                    with self.assertRaises(ValueError):
                        manager.add_jobs(["https://www.youtube.com/playlist?list=PL-example"])
                listing.assert_not_called()
                self.assertEqual(manager.jobs, [])
            finally:
                manager.shutdown()


class EngineUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = harbor.Manager(self.root / "data", self.root / "downloads", start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.app_dir = mock.patch.object(harbor, "APP_DIR", self.root)
        self.app_dir.start()
        self.addCleanup(self.app_dir.stop)
        self.engine_dir = self.root / ".engine"
        self.old_release = "a" * 16
        self.old_python = self.engine_dir / "releases" / self.old_release / ("Scripts/python.exe" if harbor.os.name == "nt" else "bin/python")
        self.old_python.parent.mkdir(parents=True)
        self.old_python.write_bytes(b"prior working interpreter placeholder")
        self.pointer = self.engine_dir / "current.json"
        self.original_pointer = json.dumps({"release": self.old_release})
        self.pointer.write_text(self.original_pointer)

    def wait_for_update(self):
        deadline = time.monotonic() + 5
        while self.manager.updating and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.manager.updating, "Mocked update should finish promptly")

    def assert_previous_engine_retained(self):
        self.assertEqual(self.pointer.read_text(), self.original_pointer)
        self.assertEqual(harbor.engine_prefix(), [str(self.old_python), "-m", "yt_dlp"])
        self.assertTrue(self.manager.update_error)

    def test_failed_install_preserves_previous_engine_pointer(self):
        results = [subprocess.CompletedProcess([], 0, "", ""),
                   subprocess.CompletedProcess([], 1, "install starting", "network unavailable")]
        with mock.patch.object(harbor.subprocess, "run", side_effect=results) as run:
            self.manager.start_update()
            self.wait_for_update()
        self.assertEqual(run.call_count, 2)
        self.assert_previous_engine_retained()

    def test_failed_new_engine_verification_preserves_previous_pointer(self):
        results = [subprocess.CompletedProcess([], 0, "", ""),
                   subprocess.CompletedProcess([], 0, "installed", ""),
                   subprocess.CalledProcessError(1, ["python", "-m", "yt_dlp", "--version"])]
        with mock.patch.object(harbor.subprocess, "run", side_effect=results) as run:
            self.manager.start_update()
            self.wait_for_update()
        self.assertEqual(run.call_count, 3)
        self.assert_previous_engine_retained()


class RuntimeChecksumTests(unittest.TestCase):
    def test_checksum_mismatch_keeps_existing_runtime_and_never_executes_download(self):
        import runtime_setup
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "bin" / "deno"
            existing.parent.mkdir()
            existing.write_bytes(b"previous runtime")
            archive_name = "deno-x86_64-apple-darwin.zip"
            url = runtime_setup.ASSET_PREFIX + "v2.3.0/" + archive_name
            release = {"tag_name": "v2.3.0", "assets": [{"name": archive_name, "browser_download_url": url, "digest": "sha256:" + "a" * 64}]}
            def read_url(requested, destination=None, limit=None):
                if requested == runtime_setup.RELEASE_API:
                    return json.dumps(release).encode()
                self.assertEqual(requested, url)
                self.assertIsNotNone(destination)
                destination.write_bytes(b"corrupted archive")
                return "b" * 64
            with mock.patch.object(runtime_setup, "_asset_name", return_value=(archive_name, "deno")), mock.patch.object(runtime_setup, "_read_url", side_effect=read_url), mock.patch.object(runtime_setup.subprocess, "run") as run:
                with self.assertRaisesRegex(runtime_setup.RuntimeInstallError, "SHA256"):
                    runtime_setup.install_runtime(root)
            self.assertEqual(existing.read_bytes(), b"previous runtime")
            run.assert_not_called()


class StandalonePathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "user home"

    def test_frozen_or_explicit_standalone_mode_is_detected(self):
        with mock.patch.dict(harbor.os.environ, {}, clear=True), mock.patch.object(harbor.sys, "frozen", True, create=True):
            self.assertTrue(harbor.is_standalone())
        with mock.patch.dict(harbor.os.environ, {"YTDLP_GUI_STANDALONE": "1"}, clear=True), mock.patch.object(harbor.sys, "frozen", False, create=True):
            self.assertTrue(harbor.is_standalone())
        with mock.patch.dict(harbor.os.environ, {}, clear=True), mock.patch.object(harbor.sys, "frozen", False, create=True):
            self.assertFalse(harbor.is_standalone())

    def test_mac_standalone_state_and_runtime_live_outside_app_bundle(self):
        with mock.patch.object(harbor, "is_standalone", return_value=True), mock.patch.object(harbor.sys, "platform", "darwin"), mock.patch.object(harbor.Path, "home", return_value=self.home), mock.patch.dict(harbor.os.environ, {}, clear=True):
            expected = self.home / "Library" / "Application Support" / harbor.APP_NAME
            self.assertEqual(harbor.user_data_dir(), expected)
            self.assertEqual(harbor.default_data_dir(), expected / "data")
            self.assertEqual(harbor.runtime_dir(), expected / "runtime")
            self.assertEqual(harbor.default_download_dir(), self.home / "Downloads" / harbor.APP_NAME)
            self.assertFalse(expected.exists(), "Resolving default paths should not create user files")

    def test_windows_user_data_uses_localappdata(self):
        local = self.root / "Windows profile" / "AppData" / "Local"
        with mock.patch.object(harbor.sys, "platform", "win32"), mock.patch.dict(harbor.os.environ, {"LOCALAPPDATA": str(local)}, clear=True):
            self.assertEqual(harbor.user_data_dir(), local / harbor.APP_NAME)

    def test_windows_missing_localappdata_falls_back_to_user_profile(self):
        with mock.patch.object(harbor.sys, "platform", "win32"), mock.patch.object(harbor.Path, "home", return_value=self.home), mock.patch.dict(harbor.os.environ, {}, clear=True):
            self.assertEqual(harbor.user_data_dir(), self.home / "AppData" / "Local" / harbor.APP_NAME)

    def test_source_mode_preserves_folder_local_paths(self):
        with mock.patch.object(harbor, "is_standalone", return_value=False), mock.patch.object(harbor, "APP_DIR", self.root):
            self.assertEqual(harbor.default_data_dir(), self.root / "data")
            self.assertEqual(harbor.default_download_dir(), self.root / "downloads")
            self.assertEqual(harbor.runtime_dir(), self.root / ".runtime")

    def test_explicit_data_and_bundle_overrides_are_resolved(self):
        with mock.patch.dict(harbor.os.environ, {"YTDLP_GUI_DATA_DIR": str(self.root / "external data"), "YTDLP_GUI_BUNDLE_DIR": str(self.root / "read only app resources")}):
            self.assertEqual(harbor.user_data_dir(), (self.root / "external data").resolve())
            self.assertEqual(harbor.bundle_dir(), (self.root / "read only app resources").resolve())


class StandaloneEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "read only app resources"
        self.data = self.root / "user writable data"
        self.filename = "yt-dlp.exe" if harbor.os.name == "nt" else "yt-dlp_macos"
        for name, value in (("is_standalone", True), ("bundle_dir", self.bundle), ("user_data_dir", self.data)):
            patch = mock.patch.object(harbor, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def make_file(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"executable placeholder")
        return path

    def test_bundled_engine_runs_directly_without_gui_interpreter(self):
        executable = self.make_file(self.bundle / "bin" / self.filename)
        with mock.patch.object(harbor.importlib.util, "find_spec", side_effect=AssertionError("Standalone mode must not inspect Python modules")):
            self.assertEqual(harbor.engine_prefix(), [str(executable)])

    def test_verified_user_update_takes_priority_over_bundled_engine(self):
        self.make_file(self.bundle / "bin" / self.filename)
        updated = self.make_file(self.data / "engine" / self.filename)
        self.assertEqual(harbor.engine_prefix(), [str(updated)])

    def test_missing_standalone_engine_does_not_relaunch_gui_with_python_flags(self):
        with mock.patch.object(harbor.shutil, "which", return_value="/global/yt-dlp"), mock.patch.object(harbor.importlib.util, "find_spec", return_value=object()):
            self.assertEqual(harbor.engine_prefix(), [])

    def test_bundled_tools_select_matching_architecture(self):
        filename = "ffmpeg.exe" if harbor.os.name == "nt" else "ffmpeg"
        arm = self.make_file(self.bundle / "bin" / "arm64" / filename)
        intel = self.make_file(self.bundle / "bin" / "x86_64" / filename)
        with mock.patch.object(harbor.platform, "machine", return_value="arm64"):
            self.assertEqual(harbor.bundled_tool("ffmpeg"), str(arm))
        with mock.patch.object(harbor.platform, "machine", return_value="x86_64"):
            self.assertEqual(harbor.bundled_tool("ffmpeg"), str(intel))

    def test_standalone_health_never_runs_gui_as_python(self):
        executable = self.make_file(self.bundle / "bin" / self.filename)
        manager = harbor.Manager(self.root / "queue", self.root / "downloads", start_worker=False)
        try:
            with mock.patch.object(harbor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "2026.11.30\n", "")) as run, mock.patch.object(harbor, "javascript_runtime", return_value={"ok": False, "name": "not installed", "path": None}), mock.patch.object(harbor, "find_tool", return_value=None):
                health = manager.health(force=True)
            self.assertTrue(health["yt_dlp"]["ok"])
            self.assertTrue(health["ejs"]["ok"])
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], [str(executable), "--version"])
        finally:
            manager.shutdown()

    def test_standalone_update_uses_binary_updater_without_venv_or_pip(self):
        import standalone_tools
        manager = harbor.Manager(self.root / "queue", self.root / "downloads", start_worker=False)
        try:
            with mock.patch.object(standalone_tools, "update_engine", return_value={"version": "2026.11.30"}) as updater, mock.patch.object(harbor.subprocess, "run") as run:
                manager.start_update()
                deadline = time.monotonic() + 5
                while manager.updating and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertFalse(manager.updating)
            updater.assert_called_once_with(self.data / "engine", harbor.ENV)
            run.assert_not_called()
            self.assertIsNone(manager.update_error)
        finally:
            manager.shutdown()


class FrozenChildEnvironmentTests(unittest.TestCase):
    def test_frozen_child_environment_drops_parent_bootloader_and_dyld_state(self):
        original = {"PATH": "/usr/bin", "_PYI_ARCHIVE_FILE": "/Applications/App.app/Contents/MacOS/app", "_PYI_PARENT_PROCESS_LEVEL": "1", "_MEIPASS2": "/tmp/extracted-app", "DYLD_LIBRARY_PATH": "/tmp/extracted-app", "DYLD_FRAMEWORK_PATH": "/tmp/extracted-app", "DYLD_INSERT_LIBRARIES": "injected.dylib", "LD_LIBRARY_PATH": "/tmp/extracted-app", "LD_LIBRARY_PATH_ORIG": "/vendor/lib", "USER_SETTING": "retained"}
        sanitized = harbor.sanitized_child_env(original, frozen=True)
        self.assertEqual(sanitized["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertEqual(sanitized["LD_LIBRARY_PATH"], "/vendor/lib")
        self.assertEqual(sanitized["PATH"], "/usr/bin")
        self.assertEqual(sanitized["USER_SETTING"], "retained")
        self.assertFalse(any(key.startswith("_PYI_") for key in sanitized))
        for key in ("_MEIPASS2", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "DYLD_INSERT_LIBRARIES"):
            self.assertNotIn(key, sanitized)
        self.assertIn("_PYI_ARCHIVE_FILE", original, "Sanitizing a child must not mutate its parent's environment")

    def test_frozen_child_removes_library_path_when_no_original_exists(self):
        sanitized = harbor.sanitized_child_env({"LD_LIBRARY_PATH": "/tmp/extracted-app"}, frozen=True)
        self.assertNotIn("LD_LIBRARY_PATH", sanitized)


class StandaloneUpdateAtomicityTests(unittest.TestCase):
    def test_checksum_failure_keeps_previous_standalone_engine(self):
        import standalone_tools
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = "yt-dlp.exe" if standalone_tools.os.name == "nt" else "yt-dlp_macos"
            previous = root / filename
            previous.write_bytes(b"previous engine")
            url = standalone_tools.PREFIX + "2026.11.30/" + filename
            release = {"assets": [{"name": filename, "browser_download_url": url, "digest": "sha256:" + "a" * 64}]}
            def read_https(requested, limit=None, destination=None):
                if requested == standalone_tools.RELEASE_API:
                    return json.dumps(release).encode()
                self.assertEqual(requested, url)
                destination.write_bytes(b"corrupted new binary")
                return "b" * 64
            with mock.patch.object(standalone_tools, "read_https", side_effect=read_https), mock.patch.object(standalone_tools.subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "checksum"):
                    standalone_tools.update_engine(root, {})
            self.assertEqual(previous.read_bytes(), b"previous engine")
            run.assert_not_called()


class QueueClearTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.job = self.manager.add_jobs(['https://example.org/video'])['jobs'][0]

    def test_clear_removes_saved_entries_and_keeps_downloaded_files(self):
        destination = Path(self.job['output_dir'])
        destination.mkdir(parents=True)
        completed = destination / 'finished.mp4'
        partial = destination / 'in-progress.mp4.part'
        completed.write_bytes(b'finished data')
        partial.write_bytes(b'partial data')
        result = self.manager.clear_queue()
        self.assertEqual(result['cleared'], 1)
        self.assertEqual(self.manager.jobs, [])
        state = json.loads((self.root / 'data' / 'state.json').read_text())
        self.assertEqual(state['jobs'], [])
        self.assertFalse(self.manager._clearing)
        self.assertEqual(completed.read_bytes(), b'finished data')
        self.assertEqual(partial.read_bytes(), b'partial data')

    def test_clear_preserves_prior_queue_pause_setting(self):
        for was_paused in (False, True):
            with self.subTest(was_paused=was_paused):
                self.manager.pause_queue(was_paused)
                self.manager.clear_queue()
                self.assertIs(self.manager.paused, was_paused)

    def test_queue_mutations_are_blocked_during_clear(self):
        self.manager._clearing = True
        try:
            with self.assertRaises(ValueError):
                self.manager.add_jobs(['https://example.org/another'])
            with self.assertRaises(ValueError):
                self.manager.action(self.job['id'], 'pause')
            with self.assertRaises(ValueError):
                self.manager.clear_queue()
            with self.assertRaises(ValueError):
                self.manager.pause_queue(False)
            self.assertEqual(len(self.manager.jobs), 1)
        finally:
            self.manager._clearing = False

    def test_save_failure_does_not_leave_queue_locked_in_clearing_state(self):
        with mock.patch.object(self.manager, '_save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.manager.clear_queue()
        self.assertFalse(self.manager._clearing)
        self.assertFalse(self.manager.paused)
        self.assertEqual(len(self.manager.jobs), 1)

    def test_stop_timeout_keeps_entries_and_releases_clear_guard(self):
        self.manager._running_id = self.job['id']
        try:
            with self.assertRaises(ValueError):
                self.manager.clear_queue(timeout=0.01)
            self.assertEqual(len(self.manager.jobs), 1)
            self.assertFalse(self.manager._clearing)
            self.assertFalse(self.manager.paused)
        finally:
            self.manager._running_id = None

    def test_clear_stops_active_process_before_removing_entries(self):
        partial = Path(self.job['output_dir']) / 'video.mp4.part'
        code = ("import json,time\nfrom pathlib import Path\n"
                + "Path(" + repr(str(partial)) + ").write_bytes(b'partial download')\n"
                + "print('__HARBOR_PROGRESS__'+json.dumps({'status':'downloading','downloaded_bytes':10,'total_bytes':100}),flush=True)\n"
                + "time.sleep(30)\n")
        health = {'yt_dlp': {'ok': True}, 'ffmpeg': {'ok': True}}
        with mock.patch.object(self.manager, 'health', return_value=health), mock.patch.object(harbor, 'build_command', return_value=[sys.executable, '-c', code]):
            thread = threading.Thread(target=self.manager._run_job, args=(self.job['id'],), daemon=True)
            thread.start()
            deadline = time.monotonic() + 5
            while self.manager.jobs[0]['status'] != 'downloading' and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.manager.jobs[0]['status'], 'downloading')
            self.manager.clear_queue(timeout=5)
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.manager.jobs, [])
        self.assertIsNone(self.manager._running_id)
        self.assertEqual(self.manager._processes, {})
        self.assertEqual(partial.read_bytes(), b'partial download')


class H264PresetTests(unittest.TestCase):
    def media_info(self, **video_changes):
        video = {'codec_type': 'video', 'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'width': 3840, 'height': 2160}
        video.update(video_changes)
        return {'streams': [video, {'codec_type': 'audio', 'codec_name': 'aac'}], 'format': {'format_name': 'mov,mp4,m4a,3gp,3g2,mj2', 'duration': '1.0'}}

    def test_h264_aac_eight_bit_mp4_up_to_2160p_is_accepted(self):
        self.assertTrue(harbor.h264_compatible(self.media_info(), require_mp4=True, require_audio=True))
        self.assertTrue(harbor.h264_compatible(self.media_info(width=1280, height=720), require_mp4=True))

    def test_incompatible_codec_pixel_format_and_dimensions_are_rejected(self):
        for changes in ({'codec_name': 'vp9'}, {'codec_name': 'av1'}, {'pix_fmt': 'yuv420p10le'}, {'pix_fmt': 'yuv444p'}, {'width': 3839}, {'height': 2159}, {'width': 4096}, {'height': 4320}, {'width': 0}):
            with self.subTest(changes=changes):
                self.assertFalse(harbor.h264_compatible(self.media_info(**changes), require_mp4=True))

    def test_non_mp4_or_non_aac_output_is_rejected(self):
        info = self.media_info()
        info['format']['format_name'] = 'matroska,webm'
        self.assertFalse(harbor.h264_compatible(info, require_mp4=True))
        self.assertTrue(harbor.h264_compatible(info))
        info = self.media_info()
        info['streams'][1]['codec_name'] = 'opus'
        self.assertFalse(harbor.h264_compatible(info, require_mp4=True))

    def test_silent_video_is_allowed_unless_audio_is_required(self):
        info = self.media_info()
        info['streams'] = info['streams'][:1]
        self.assertTrue(harbor.h264_compatible(info, require_mp4=True))
        self.assertFalse(harbor.h264_compatible(info, require_mp4=True, require_audio=True))

    def test_cover_art_alone_is_not_a_video(self):
        info = self.media_info()
        info['streams'][0]['disposition'] = {'attached_pic': 1}
        self.assertFalse(harbor.h264_compatible(info, require_mp4=True))

    def test_download_preset_limits_source_height_and_keeps_real_conversion_required(self):
        job = {'id': 'test-job', 'url': 'https://example.org/video', 'output_dir': '/tmp/download', 'mode': 'video', 'quality': '2160-h264'}
        with mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}):
            command = harbor.build_command(job, {'browser': 'none'}, engine=['engine'])
        self.assertIn('[height<=2160]', command[command.index('--format') + 1])
        self.assertEqual(command[-2:], ['--', job['url']])
        self.assertNotIn('--ignore-errors', command)


class QueueEpochTests(unittest.TestCase):
    def test_playlist_started_before_clear_cannot_repopulate_queue_afterward(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = harbor.Manager(root / 'data', root / 'downloads', start_worker=False)
            entered, release = threading.Event(), threading.Event()
            errors = []
            def expand(url, settings):
                entered.set()
                release.wait(5)
                return {'entries': [{'url': 'https://example.org/from-playlist', 'title': 'A video'}], 'truncated': False}
            def add():
                try:
                    manager.add_jobs(['https://www.youtube.com/playlist?list=PL-example'], playlists=True)
                except Exception as error:
                    errors.append(error)
            try:
                with mock.patch.object(harbor, 'expand_playlist', side_effect=expand):
                    thread = threading.Thread(target=add, daemon=True)
                    thread.start()
                    self.assertTrue(entered.wait(5))
                    manager.clear_queue()
                    release.set()
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(manager.jobs, [])
                self.assertTrue(errors)
                self.assertIsInstance(errors[0], ValueError)
            finally:
                release.set()
                manager.shutdown()


class H264ConversionVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = harbor.Manager(self.root / 'data', self.root / 'downloads', start_worker=False)
        self.addCleanup(self.manager.shutdown)
        self.job = self.manager.add_jobs(['https://example.org/video'], quality='2160-h264')['jobs'][0]
        self.source = Path(self.job['output_dir']) / 'original.webm'
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b'original source media')
        self.original_popen = subprocess.Popen
        self.commands = []

    def info(self, codec='h264'):
        return {'streams': [{'codec_type': 'video', 'codec_name': codec, 'pix_fmt': 'yuv420p', 'width': 1920, 'height': 1080}, {'codec_type': 'audio', 'codec_name': 'aac' if codec == 'h264' else 'opus'}], 'format': {'format_name': 'mov,mp4' if codec == 'h264' else 'matroska,webm', 'duration': '1'}}

    def fake_encoder(self, command, **kwargs):
        if not command or command[0] != 'ffmpeg':
            return self.original_popen(command, **kwargs)
        self.commands.append(command)
        code = "from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_bytes(b'encoder output')\nprint('out_time_us=1000000',flush=True)\n"
        return self.original_popen([sys.executable, '-c', code, command[-1]], **kwargs)

    def test_zero_exit_incompatible_output_is_rejected_and_original_kept(self):
        with mock.patch.object(harbor, 'probe_media', side_effect=[self.info('vp9'), self.info('vp9')]), mock.patch.object(harbor, 'find_tool', return_value='ffmpeg'), mock.patch.object(harbor.subprocess, 'Popen', side_effect=self.fake_encoder):
            with self.assertRaisesRegex(ValueError, 'verification'):
                self.manager._convert_h264(self.job['id'], self.source)
        self.assertEqual(self.source.read_bytes(), b'original source media')
        self.assertFalse(self.source.with_name('original [H264].mp4').exists())
        self.assertEqual(self.manager._processes, {})

    def test_success_requires_probe_verified_h264_aac_mp4(self):
        with mock.patch.object(harbor, 'probe_media', side_effect=[self.info('vp9'), self.info('h264')]), mock.patch.object(harbor, 'find_tool', return_value='ffmpeg'), mock.patch.object(harbor.subprocess, 'Popen', side_effect=self.fake_encoder):
            result = Path(self.manager._convert_h264(self.job['id'], self.source))
        self.assertEqual(result.suffix, '.mp4')
        self.assertEqual(result.read_bytes(), b'encoder output')
        self.assertEqual(self.source.read_bytes(), b'original source media')
        command = self.commands[0]
        self.assertEqual(command[command.index('-c:v') + 1], 'libx264')
        self.assertEqual(command[command.index('-pix_fmt') + 1], 'yuv420p')
        self.assertEqual(command[command.index('-c:a') + 1], 'aac')
        self.assertIn('force_divisible_by=2', command[command.index('-vf') + 1])
        self.assertEqual(self.manager._processes, {})


    def test_clear_terminates_active_conversion_and_keeps_original_and_partial_files(self):
        failures = []
        def slow_encoder(command, **kwargs):
            if not command or command[0] != 'ffmpeg':
                return self.original_popen(command, **kwargs)
            code = "from pathlib import Path\nimport sys,time\nPath(sys.argv[1]).write_bytes(b'partial converted media')\nprint('out_time_us=1000',flush=True)\ntime.sleep(30)\n"
            return self.original_popen([sys.executable, '-c', code, command[-1]], **kwargs)
        def convert():
            with self.manager.lock:
                self.manager._running_id = self.job['id']
            try:
                self.manager._convert_h264(self.job['id'], self.source)
            except Exception as error:
                failures.append(error)
            finally:
                with self.manager.lock:
                    self.manager._running_id = None
        with mock.patch.object(harbor, 'probe_media', return_value=self.info('vp9')), mock.patch.object(harbor, 'find_tool', return_value='ffmpeg'), mock.patch.object(harbor.subprocess, 'Popen', side_effect=slow_encoder):
            thread = threading.Thread(target=convert, daemon=True)
            thread.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if self.manager._processes and list(self.source.parent.glob('.h264-*.mp4')):
                    break
                time.sleep(0.01)
            self.assertTrue(self.manager._processes, 'FFmpeg conversion must be tracked as an active process')
            self.manager.clear_queue(timeout=5)
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.manager.jobs, [])
        self.assertEqual(self.manager._processes, {})
        self.assertIsNone(self.manager._running_id)
        self.assertEqual(self.source.read_bytes(), b'original source media')
        staged = list(self.source.parent.glob('.h264-*.mp4'))
        self.assertTrue(staged)
        self.assertEqual(staged[0].read_bytes(), b'partial converted media')
        self.assertTrue(failures)
        self.assertIsInstance(failures[0], ValueError)


class AppUpdateArchiveTests(unittest.TestCase):
    def setUp(self):
        import app_updates
        self.updates = app_updates
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def archive(self, entries):
        path = self.root / 'update.zip'
        with zipfile.ZipFile(path, 'w') as archive:
            for name, value in entries:
                if isinstance(name, zipfile.ZipInfo):
                    archive.writestr(name, value)
                else:
                    archive.writestr(name, value)
        return path

    def mac_entries(self):
        app = 'youtube download gui macOS/youtube download gui.app'
        return [(app + '/Contents/Info.plist', b'plist placeholder'), (app + '/Contents/MacOS/youtube download gui', b'executable')]

    def symlink(self, name, target):
        info = zipfile.ZipInfo(name)
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        return info, target

    def test_stable_versions_are_compared_numerically(self):
        self.assertGreater(self.updates.version_key('v1.10.0'), self.updates.version_key('1.9.9'))
        for value in ('1.2', '01.2.0', '1.2.0-beta', '../1.2.0', ''):
            with self.subTest(value=value), self.assertRaises(self.updates.AppUpdateError):
                self.updates.version_key(value)

    def test_update_repository_is_an_owner_name_pair(self):
        self.assertEqual(self.updates.validate_repository('example-user/youtube-download-gui'), 'example-user/youtube-download-gui')
        for value in ('https://github.com/example/repo', '../repo', 'owner/repo/extra', 'owner/..', 'owner/repo?token=secret', ''):
            with self.subTest(value=value), self.assertRaises(self.updates.AppUpdateError):
                self.updates.validate_repository(value)

    def test_mac_archive_accepts_only_framework_symlinks_inside_app(self):
        entries = self.mac_entries()
        app = 'youtube download gui macOS/youtube download gui.app'
        entries += [(app + '/Contents/Frameworks/Test.framework/Versions/A/Test', b'library')]
        entries += [self.symlink(app + '/Contents/Frameworks/Test.framework/Versions/Current', 'A'), self.symlink(app + '/Contents/Frameworks/Test.framework/Test', 'Versions/Current/Test')]
        result = self.updates.validate_zip(self.archive(entries), 'Darwin')
        self.assertEqual(result['app_relative'], app)

    def test_mac_symlink_escape_and_cycle_are_rejected(self):
        app = 'youtube download gui macOS/youtube download gui.app'
        for links in ([self.symlink(app + '/Contents/escape', '../../../../outside')], [self.symlink(app + '/Contents/A', 'B'), self.symlink(app + '/Contents/B', 'A')]):
            with self.subTest(links=[item[0].filename for item in links]), self.assertRaises(self.updates.AppUpdateError):
                self.updates.validate_zip(self.archive(self.mac_entries() + links), 'Darwin')

    def test_traversal_absolute_and_backslash_paths_are_rejected(self):
        for name in ('../outside', '/absolute/outside', 'youtube download gui macOS/../../outside', 'C:/outside', 'folder\\outside'):
            with self.subTest(name=name), self.assertRaises(self.updates.AppUpdateError):
                self.updates.validate_zip(self.archive(self.mac_entries() + [(name, b'bad')]), 'Darwin')

    def test_windows_symlinks_reserved_names_and_case_duplicates_are_rejected(self):
        for entries in ([self.symlink('youtube download gui/bin/link', 'ffmpeg.exe')], [('youtube download gui/CON.txt', b'bad')], [('youtube download gui/app/A.py', b'a'), ('youtube download gui/app/a.py', b'b')]):
            with self.subTest(entries=[str(e[0]) for e in entries]), self.assertRaises(self.updates.AppUpdateError):
                self.updates.validate_zip(self.archive(entries), 'Windows')

    def test_checksum_disagreement_prevents_installation(self):
        repo = 'example/app'
        name = self.updates.ASSET_NAMES['Darwin']
        asset = {'name': name, 'browser_download_url': f'https://github.com/{repo}/releases/download/v1.2.0/{name}', 'digest': 'sha256:' + 'a' * 64}
        sums = {'name': 'SHA256SUMS.txt', 'browser_download_url': f'https://github.com/{repo}/releases/download/v1.2.0/SHA256SUMS.txt'}
        with mock.patch.object(self.updates, '_read_https', return_value=('b' * 64 + '  ' + name + '\n').encode()):
            with self.assertRaisesRegex(self.updates.AppUpdateError, 'disagree'):
                self.updates._checksum({'assets': [asset, sums]}, asset, repo)


if __name__ == "__main__":
    unittest.main()
