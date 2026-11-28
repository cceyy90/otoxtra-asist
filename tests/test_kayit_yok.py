"""Kalici durum kapaliyken pipeline islevi ve dosya korumasi."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents import agent_publisher, fetcher_utils
from core import env_loader, orchestrator, runner, state_manager


class KayitYokTests(unittest.TestCase):
    def test_pipeline_stages_stay_in_memory_and_disk_stays_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'PERSIST_STATE': 'false'}, clear=True):
            path = Path(tmp) / 'pipeline.json'
            original = b'{"run_id":"onceki", "custom":"korunmali"}'
            path.write_bytes(original)
            with mock.patch.object(state_manager, '_PIPELINE_PATH', str(path)):
                self.assertTrue(state_manager.init_pipeline('test-run'))
                self.assertTrue(state_manager.set_stage('fetch', 'done', output={'articles': [1]}))
                self.assertEqual(state_manager.get_stage('fetch')['output'], {'articles': [1]})
                self.assertTrue(state_manager.set_stage('score', 'error', error='sahte hata'))
                self.assertEqual(state_manager.get_status(), 'error')
                self.assertEqual(path.read_bytes(), original)
                self.assertTrue(state_manager.init_pipeline('ikinci-run'))
                self.assertEqual(state_manager.get_stage('fetch')['status'], 'waiting')
                self.assertEqual(path.read_bytes(), original)

    def test_no_pipeline_file_is_created_and_normal_mode_still_writes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / 'queue' / 'pipeline.json'
            with mock.patch.object(state_manager, '_PIPELINE_PATH', str(path)):
                runner.apply_flags(runner.parse_args(['--kayit-yok']))
                self.assertTrue(state_manager.init_pipeline('gecici'))
                self.assertFalse(path.exists())
                os.environ.pop('PERSIST_STATE')
                self.assertTrue(state_manager.init_pipeline('kalici'))
                self.assertTrue(path.exists())
                self.assertEqual(state_manager.get_pipeline()['run_id'], 'kalici')

    def test_memory_output_is_not_mutated_by_reader(self):
        with mock.patch.dict(os.environ, {'PERSIST_STATE': 'false'}, clear=True):
            self.assertTrue(state_manager.init_pipeline('test-run'))
            self.assertTrue(state_manager.set_stage('fetch', 'done', output={'articles': [1]}))
            stage = state_manager.get_stage('fetch')
            stage['output']['articles'].append(2)
            self.assertEqual(state_manager.get_stage('fetch')['output']['articles'], [1])

    def test_lock_remains_shared_without_overwriting_existing_lock_file(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'PERSIST_STATE': 'false'}, clear=True):
            path = Path(tmp) / 'data' / '.calisiyor.lock'
            path.parent.mkdir()
            path.write_bytes(b'onceki-kilit-icerigi')
            with mock.patch.object(runner, '_LOCK_PATH', path):
                lock = runner.acquire_lock()
                self.assertIsNotNone(lock)
                try:
                    self.assertIsNone(runner.acquire_lock())
                    self.assertEqual(path.read_bytes(), b'onceki-kilit-icerigi')
                finally:
                    lock.close()

    def test_runner_fake_pipeline_preserves_existing_data_and_queue_files(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            (root / 'data').mkdir()
            (root / 'queue').mkdir()
            files = {
                root / 'data' / 'posted_news.json': b'{"posts":[],"daily_counts":{},"stats":{}}',
                root / 'data' / 'nitter_health.json': b'{"instances": {"fake": {}}}',
                root / 'data' / 'telegram_updates_state.json': b'{"last_update_id": 3, "pending_groups": ["fake"]}',
                root / 'data' / '.calisiyor.lock': b'lock-before',
                root / 'queue' / 'pipeline.json': b'{"run_id":"old"}',
            }
            for path, content in files.items():
                path.write_bytes(content)

            def fake_workflow():
                self.assertTrue(state_manager.init_pipeline('test-run'))
                self.assertTrue(state_manager.set_stage('fetch', 'done', output={'articles': [1]}))
                self.assertEqual(state_manager.get_stage('fetch')['output']['articles'], [1])
                orchestrator._save_check_time()
                orchestrator._record_error_stat('fake', 'fake')
                agent_publisher._record_posted({'title': 'fake'}, 'fake', 'fake', 0)
                fetcher_utils._record_nitter_instance_result('fake.example', False, reason='test')

            with mock.patch.object(runner, '_LOCK_PATH', root / 'data' / '.calisiyor.lock'), \
                 mock.patch.object(runner, '_setup_file_logging'), \
                 mock.patch.object(env_loader, 'load_env'), \
                 mock.patch.object(state_manager, '_PIPELINE_PATH', str(root / 'queue' / 'pipeline.json')), \
                 mock.patch.object(fetcher_utils, '_NITTER_HEALTH_PATH', str(root / 'data' / 'nitter_health.json')), \
                 mock.patch.object(fetcher_utils, '_nitter_health_cache', None), \
                 mock.patch.object(orchestrator, 'main', side_effect=fake_workflow), \
                 mock.patch('faulthandler.dump_traceback_later'), \
                 mock.patch('faulthandler.cancel_dump_traceback_later'):
                self.assertEqual(runner.main(['--simdi', '--tum-test', '--kayit-yok']), 0)
            for path, content in files.items():
                self.assertEqual(path.read_bytes(), content, path.name)


if __name__ == '__main__':
    unittest.main()
