"""Playlist grouping must be portable and must not relocate existing work."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harbor


class PlaylistFolderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.output = self.root / 'downloads'
        self.manager = harbor.Manager(self.root / 'data', self.output, start_worker=False)
        self.addCleanup(self.manager.shutdown)

    @staticmethod
    def playlist_url(ident='PLAlpha'):
        return 'https://www.youtube.com/playlist?list=' + ident

    @staticmethod
    def listing(ident='PLAlpha', title='Piano lessons', video_ids=('one', 'two', 'three')):
        return {'id': ident, 'title': title,
                'webpage_url': PlaylistFolderTests.playlist_url(ident),
                'entries': [{'id': item, 'title': 'Video ' + item,
                             'url': 'https://www.youtube.com/watch?v=' + item}
                            for item in video_ids]}

    def add_playlist(self, ident='PLAlpha', title='Piano lessons', video_ids=('one', 'two', 'three'), **options):
        with mock.patch.object(harbor, 'run_listing', return_value=self.listing(ident, title, video_ids)):
            return self.manager.add_jobs([self.playlist_url(ident)], playlists=True, **options)['jobs']

    def test_all_playlist_videos_share_the_named_subfolder(self):
        jobs = self.add_playlist()
        self.assertEqual(len(jobs), 3)
        self.assertEqual({job['output_dir'] for job in jobs}, {str(self.output / 'Piano lessons')})
        self.assertEqual(len({job['id'] for job in jobs}), 3)
        for job in jobs:
            self.assertEqual(job['playlist_id'], 'PLAlpha')
            self.assertEqual(job['playlist_title'], 'Piano lessons')
            self.assertEqual(job['playlist_url'], self.playlist_url())

    def test_audio_downloads_use_the_playlist_subfolder(self):
        jobs = self.add_playlist(mode='audio')
        self.assertEqual({job['mode'] for job in jobs}, {'audio'})
        self.assertEqual({job['output_dir'] for job in jobs}, {str(self.output / 'Piano lessons')})

    def test_single_videos_keep_their_existing_per_job_directories(self):
        jobs = self.manager.add_jobs(['https://example.org/one', 'https://example.org/two'])['jobs']
        for job in jobs:
            self.assertEqual(Path(job['output_dir']), self.output / job['id'])
            self.assertFalse(job.get('playlist_id'))
        self.assertNotEqual(jobs[0]['output_dir'], jobs[1]['output_dir'])

    def test_mixed_batch_keeps_playlist_group_and_single_video_separate(self):
        with mock.patch.object(harbor, 'run_listing', return_value=self.listing()):
            jobs = self.manager.add_jobs([self.playlist_url(), 'https://example.org/single'], playlists=True)['jobs']
        grouped = [job for job in jobs if job.get('playlist_id')]
        singles = [job for job in jobs if not job.get('playlist_id')]
        self.assertEqual(len(grouped), 3)
        self.assertEqual(len(singles), 1)
        self.assertEqual({job['output_dir'] for job in grouped}, {str(self.output / 'Piano lessons')})
        self.assertEqual(Path(singles[0]['output_dir']), self.output / singles[0]['id'])

    def test_same_video_in_two_playlists_gets_a_job_in_each_folder(self):
        first = self.add_playlist('PLAlpha', 'First playlist', ('shared',))
        second = self.add_playlist('PLBeta', 'Second playlist', ('shared',))
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(first[0]['url'], second[0]['url'])
        self.assertNotEqual(first[0]['output_dir'], second[0]['output_dir'])

    def test_reselecting_same_playlist_deduplicates_active_jobs_in_that_context(self):
        first = self.add_playlist()
        again = self.add_playlist()
        self.assertEqual(len(first), 3)
        self.assertEqual(again, [])
        self.assertEqual(len(self.manager.jobs), 3)

    def test_single_video_already_queued_does_not_suppress_playlist_copy(self):
        single = self.manager.add_jobs(['https://www.youtube.com/watch?v=shared'])['jobs'][0]
        playlist = self.add_playlist(video_ids=('shared',))
        self.assertEqual(len(playlist), 1)
        self.assertEqual(playlist[0]['url'], single['url'])
        self.assertNotEqual(playlist[0]['output_dir'], single['output_dir'])

    def test_playlist_identity_and_shared_destination_survive_restart(self):
        jobs = self.add_playlist()
        self.manager.shutdown()
        restarted = harbor.Manager(self.root / 'data', self.output, start_worker=False)
        try:
            self.assertEqual([(job['id'], job['playlist_id'], job['playlist_title'], job['playlist_url'], job['output_dir']) for job in restarted.jobs],
                             [(job['id'], job['playlist_id'], job['playlist_title'], job['playlist_url'], job['output_dir']) for job in jobs])
            self.assertTrue(all(job['status'] == 'queued' for job in restarted.jobs))
        finally:
            restarted.shutdown()

    def test_retry_and_destination_setting_changes_do_not_relocate_queued_playlist(self):
        jobs = self.add_playlist()
        destination = jobs[0]['output_dir']
        Path(destination).mkdir(parents=True)
        partial = Path(destination) / 'Video one [one].mp4.part'
        partial.write_bytes(b'partial transfer')
        self.manager.set_settings({'output_dir': str(self.root / 'new download destination')})
        self.manager.action(jobs[0]['id'], 'pause')
        self.manager.action(jobs[0]['id'], 'retry')
        self.assertEqual({job['output_dir'] for job in self.manager.jobs}, {destination})
        self.assertEqual(partial.read_bytes(), b'partial transfer')

    def test_legacy_jobs_without_playlist_metadata_keep_existing_paths_and_statuses(self):
        jobs = self.manager.add_jobs(['https://example.org/legacy-one', 'https://example.org/legacy-two'])['jobs']
        first = self.manager.jobs[0]
        first['status'] = 'paused'
        old_folder = Path(first['output_dir'])
        old_folder.mkdir(parents=True)
        partial = old_folder / 'existing.mp4.part'
        partial.write_bytes(b'keep existing partial')
        self.manager.shutdown()
        saved = json.loads((self.root / 'data' / 'state.json').read_text())
        for job in saved['jobs']:
            for key in ('playlist_id', 'playlist_title', 'playlist_url'):
                job.pop(key, None)
        (self.root / 'data' / 'state.json').write_text(json.dumps(saved))
        restarted = harbor.Manager(self.root / 'data', self.output, start_worker=False)
        try:
            self.assertEqual([(job['id'], job['output_dir']) for job in restarted.jobs], [(job['id'], job['output_dir']) for job in jobs])
            self.assertEqual([job['status'] for job in restarted.jobs], ['paused', 'queued'])
            self.assertFalse(any(job.get('playlist_id') for job in restarted.jobs))
            self.assertEqual(partial.read_bytes(), b'keep existing partial')
        finally:
            restarted.shutdown()


    def test_canonical_playlist_identity_is_used_for_music_urls_and_extra_parameters(self):
        raw = 'https://music.youtube.com/playlist?list=PLAlpha&feature=share'
        with mock.patch.object(harbor, 'run_listing', return_value=self.listing()):
            jobs = self.manager.add_jobs([raw], playlists=True)['jobs']
        self.assertEqual({job['playlist_url'] for job in jobs}, {self.playlist_url()})
        self.assertEqual({job['playlist_id'] for job in jobs}, {'PLAlpha'})

    def test_sanitized_title_collisions_use_different_stable_subfolders(self):
        first = self.add_playlist('PLAlpha', 'Concert: evening', ('one',))
        second = self.add_playlist('PLBeta', 'Concert? evening', ('two',))
        safe = harbor.playlist_folder_name('Concert: evening')
        first_name = Path(first[0]['output_dir']).name
        second_name = Path(second[0]['output_dir']).name
        self.assertEqual(first_name, safe)
        self.assertNotEqual(first_name.casefold(), second_name.casefold())
        self.assertTrue(second_name.startswith(safe + ' ['))
        self.assertEqual(Path(first[0]['output_dir']).parent, self.output)
        self.assertEqual(Path(second[0]['output_dir']).parent, self.output)

    def test_case_insensitive_title_collisions_are_separated(self):
        first = self.add_playlist('PLAlpha', 'Jazz', ('one',))
        second = self.add_playlist('PLBeta', 'JAZZ', ('two',))
        self.assertNotEqual(Path(first[0]['output_dir']).name.casefold(), Path(second[0]['output_dir']).name.casefold())

    def test_folder_assignments_survive_clear_and_restart_and_title_changes(self):
        first = self.add_playlist('PLAlpha', 'Jazz', ('one',))
        second = self.add_playlist('PLBeta', 'Jazz', ('two',))
        assigned = {'PLAlpha': first[0]['output_dir'], 'PLBeta': second[0]['output_dir']}
        self.manager.clear_queue()
        self.manager.shutdown()
        restarted = harbor.Manager(self.root / 'data', self.output, start_worker=False)
        try:
            for ident in ('PLAlpha', 'PLBeta'):
                with self.subTest(ident=ident), mock.patch.object(harbor, 'run_listing', return_value=self.listing(ident, 'Renamed playlist', ('new-' + ident,))):
                    added = restarted.add_jobs([self.playlist_url(ident)], playlists=True)['jobs']
                self.assertEqual(len(added), 1)
                self.assertEqual(added[0]['output_dir'], assigned[ident])
                self.assertEqual(added[0]['playlist_title'], 'Renamed playlist')
            state = json.loads((self.root / 'data' / 'state.json').read_text())
            self.assertEqual(len(state['playlist_folders']), 2)
        finally:
            restarted.shutdown()

    def test_same_playlist_under_new_destination_gets_that_destination_without_moving_old_jobs(self):
        original = self.add_playlist(video_ids=('one',))
        new_root = self.root / 'other downloads'
        self.manager.set_settings({'output_dir': str(new_root)})
        new_jobs = self.add_playlist(video_ids=('two',))
        self.assertEqual(self.manager.jobs[0]['output_dir'], original[0]['output_dir'])
        self.assertEqual(Path(new_jobs[0]['output_dir']), new_root / 'Piano lessons')


    def test_preset_filenames_differ_inside_the_same_playlist_folder(self):
        templates = []
        expected_labels = []
        choices = [('video', '720', 'video-720p'), ('video', '1080', 'video-1080p'),
                   ('video', '2160-h264', 'video-2160-h264'), ('video', 'best', 'video-best'),
                   ('audio', 'best', 'audio-mp3')]
        with mock.patch.object(harbor, 'javascript_runtime', return_value={'ok': False}), mock.patch.object(harbor, 'find_tool', return_value=None):
            for mode, quality, label in choices:
                jobs = self.add_playlist(video_ids=('shared',), mode=mode, quality=quality)
                self.assertEqual(len(jobs), 1)
                command = harbor.build_command(jobs[0], self.manager.settings, engine=['engine'])
                self.assertEqual(command[command.index('--paths') + 1], str(self.output / 'Piano lessons'))
                template = command[command.index('--output') + 1]
                self.assertIn('[' + label + ']', template)
                self.assertIn('%(id)s', template)
                self.assertIn('--no-overwrites', command)
                templates.append(template)
                expected_labels.append(label)
        self.assertEqual(len(set(templates)), len(choices))
        self.assertEqual({job['output_dir'] for job in self.manager.jobs}, {str(self.output / 'Piano lessons')})

    def test_existing_file_with_playlist_title_is_preserved_and_avoided(self):
        self.output.mkdir()
        existing = self.output / 'Piano lessons'
        existing.write_bytes(b'existing unrelated file')
        jobs = self.add_playlist()
        self.assertEqual(existing.read_bytes(), b'existing unrelated file')
        self.assertEqual(len({job['output_dir'] for job in jobs}), 1)
        self.assertNotEqual(Path(jobs[0]['output_dir']), existing)
        self.assertEqual(Path(jobs[0]['output_dir']).parent, self.output)

    def test_playlist_folder_symlink_is_rejected_without_enqueuing_or_touching_target(self):
        self.output.mkdir()
        outside = self.root / 'unrelated outside folder'
        outside.mkdir()
        sentinel = outside / 'keep.txt'
        sentinel.write_bytes(b'keep this file')
        link = self.output / 'Piano lessons'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Directory symlinks are unavailable for this account')
        with self.assertRaises(ValueError):
            self.add_playlist()
        self.assertEqual(self.manager.jobs, [])
        self.assertEqual(self.manager.playlist_folders, [])
        self.assertEqual(sentinel.read_bytes(), b'keep this file')


    def test_h264_conversions_keep_different_video_ids_after_identical_long_titles(self):
        jobs = self.add_playlist(title='Long titles', video_ids=('video-alpha', 'video-beta'), quality='2160-h264')
        folder = Path(jobs[0]['output_dir'])
        folder.mkdir(parents=True)
        common_title = 'A' * 100
        sources = [folder / (common_title + ' [' + ident + '] [video-2160-h264].mkv')
                   for ident in ('video-alpha', 'video-beta')]
        originals = (b'first independent video', b'second independent video')
        for source, content in zip(sources, originals):
            source.write_bytes(content)
        self.assertEqual(sources[0].stem[:100], sources[1].stem[:100])
        original_popen = subprocess.Popen
        encoder_commands = []
        def encoder(command, **kwargs):
            if not command or command[0] != 'ffmpeg':
                return original_popen(command, **kwargs)
            encoder_commands.append(command)
            source = command[command.index('-i') + 1]
            code = ("from pathlib import Path\nimport sys\n"
                    "Path(sys.argv[2]).write_bytes(b'converted: ' + Path(sys.argv[1]).read_bytes())\n"
                    "print('out_time_us=1000000',flush=True)\n")
            return original_popen([sys.executable, '-c', code, source, command[-1]], **kwargs)
        def probe(path):
            converted = Path(path).suffix == '.mp4'
            return {'streams': [{'codec_type': 'video', 'codec_name': 'h264' if converted else 'vp9',
                                 'pix_fmt': 'yuv420p', 'width': 1920, 'height': 1080},
                                {'codec_type': 'audio', 'codec_name': 'aac' if converted else 'opus'}],
                    'format': {'format_name': 'mov,mp4' if converted else 'matroska,webm', 'duration': '1'}}
        with mock.patch.object(harbor, 'probe_media', side_effect=probe), mock.patch.object(harbor, 'find_tool', return_value='ffmpeg'), mock.patch.object(harbor.subprocess, 'Popen', side_effect=encoder):
            results = [Path(self.manager._convert_h264(job['id'], source)) for job, source in zip(jobs, sources)]
        self.assertNotEqual(results[0], results[1])
        self.assertEqual(len(encoder_commands), 2)
        self.assertEqual({path.parent for path in results}, {folder})
        self.assertIn('[video-alpha]', results[0].name)
        self.assertIn('[video-beta]', results[1].name)
        for source, result, content in zip(sources, results, originals):
            self.assertEqual(source.read_bytes(), content)
            self.assertEqual(result.read_bytes(), b'converted: ' + content)
        self.assertEqual(self.manager._processes, {})


class PlaylistFolderNameTests(unittest.TestCase):
    def assert_portable_component(self, name):
        self.assertTrue(name)
        self.assertNotIn(name, ('.', '..'))
        self.assertEqual(name, name.rstrip(' .'))
        self.assertFalse(any(char in name for char in '<>:"/\\|?*'))
        self.assertFalse(any(ord(char) < 32 or ord(char) == 127 for char in name))
        self.assertEqual(Path(name).name, name)
        self.assertLessEqual(len(name.encode('utf-8')), 120)

    def test_plain_title_is_kept_readable(self):
        self.assertEqual(harbor.playlist_folder_name('Piano lessons'), 'Piano lessons')

    def test_forbidden_characters_controls_and_traversal_stay_one_safe_component(self):
        for title in ('../../Holiday\\Trips:2026?*|<test>', 'A\x00B\nC\rD\tE\x7f', ' C:\\Users\\example\\Music. '):
            with self.subTest(title=repr(title)):
                self.assert_portable_component(harbor.playlist_folder_name(title))

    def test_windows_device_names_are_escaped_including_extensions_and_superscripts(self):
        for title in ('CON', 'con.txt', 'PRN', 'AUX', 'NUL.', 'COM1', 'com9.log', 'LPT1', 'LPT9.txt', 'COM¹', 'COM².txt', 'COM³', 'LPT¹', 'LPT².txt', 'LPT³'):
            with self.subTest(title=title):
                name = harbor.playlist_folder_name(title)
                self.assertTrue(name.startswith('_'))
                self.assert_portable_component(name)

    def test_unicode_is_preserved_and_normalized_to_nfc(self):
        raw = '音楽 🎹 Cafe\u0301'
        name = harbor.playlist_folder_name(raw)
        self.assertEqual(name, '音楽 🎹 Café')
        self.assertEqual(unicodedata.normalize('NFC', name), name)
        self.assert_portable_component(name)

    def test_blank_dot_only_and_trailing_space_titles_get_safe_results(self):
        for title in ('', '   ', '.', '..', ' ... '):
            with self.subTest(title=title):
                self.assertEqual(harbor.playlist_folder_name(title), 'Playlist')
        self.assertEqual(harbor.playlist_folder_name('  Piano   lessons...  '), 'Piano lessons')

    def test_long_multibyte_titles_are_capped_without_splitting_unicode_characters(self):
        for title in ('🎵' * 100, '音楽' * 100, 'é' * 200, 'a' * 300):
            with self.subTest(title=title[:8]):
                name = harbor.playlist_folder_name(title)
                self.assert_portable_component(name)
                self.assertNotIn('\ufffd', name)
                self.assertEqual(name, harbor.playlist_folder_name(title))


if __name__ == '__main__':
    unittest.main()
