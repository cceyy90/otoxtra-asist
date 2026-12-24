"""Yayin engeli ve kalici/gecici pipeline icin ayrik regresyon testleri."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from agents import agent_publisher as publisher
from core import runner, state_manager


class PipelineStorageVerification(unittest.TestCase):
    def test_all_stages_pass_results_in_memory_and_normal_disk_mode(self):
        for no_record in (True, False):
            with self.subTest(no_record=no_record), tempfile.TemporaryDirectory() as tmp, \
                 mock.patch.dict(os.environ, {}, clear=True):
                path = Path(tmp) / 'queue' / 'pipeline.json'
                if no_record:
                    runner.apply_flags(runner.parse_args(['--kayit-yok']))
                with mock.patch.object(state_manager, '_PIPELINE_PATH', str(path)):
                    self.assertTrue(state_manager.init_pipeline('test-flow'))
                    value = 'baslangic'
                    previous = None
                    for stage in state_manager.VALID_STAGES:
                        if previous is not None:
                            value = state_manager.get_stage(previous)['output']['value']
                        value = value + '-' + stage
                        self.assertTrue(state_manager.set_stage(stage, 'done', output={'value': value}))
                        self.assertEqual(state_manager.get_stage(stage)['output']['value'], value)
                        previous = stage
                    self.assertEqual(state_manager.get_status(), 'completed')
                    self.assertEqual(path.exists(), not no_record)
                    if not no_record:
                        # Tekrar okuma dosya tabanli durumda gercek diskten yapilir.
                        self.assertEqual(state_manager.get_pipeline()['stages']['publish']['output']['value'], value)


class TumTestPlatformVerification(unittest.TestCase):
    def _run_and_check(self, platform_name):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
            'FB_PAGE_ID': 'fake', 'FB_ACCESS_TOKEN': 'fake',
            'IG_USER_ID': 'fake', 'IG_ACCESS_TOKEN': 'fake',
        }, clear=True), ExitStack() as stack:
            image = Path(tmp) / 'image.jpg'
            image.write_bytes(b'fake')
            story = Path(tmp) / 'story.jpg'
            story.write_bytes(b'fake')
            article = {
                'title': 'sahte', 'link': 'https://example.invalid/sahte', 'score': 90,
                'score_valid': True, 'gate_passed': True, 'gate_request_id': 'test-gate-1',
                'gate_decision': 'eligible',
            }
            stage = {'status': 'done', 'output': {
                'article': article, 'post_text': 'sahte',
                'image_source': 'rss', 'image_paths': [str(image)],
            }}
            now = datetime.now(timezone.utc).isoformat()
            pipeline = {
                'run_id': 'verification-run', 'status': 'running', 'started_at': now,
                'stages': {
                    'fetch': {'status': 'done', 'output': {'articles': [article]}, 'updated_at': now},
                    'score': {'status': 'done', 'output': {'selected_article': article, 'skipped': False}, 'updated_at': now},
                    'write': {'status': 'done', 'output': {'article': article}, 'updated_at': now},
                    'image': {'status': 'done', 'output': stage['output'], 'updated_at': now},
                    'publish': {'status': 'waiting', 'output': None, 'updated_at': now},
                },
            }
            settings = {'posting': {'max_daily_posts': 10},
                        'facebook': {'enabled': True}, 'instagram': {'enabled': True},
                        'threads': {'enabled': True, 'mode': 'text_and_image'}}
            runner.apply_flags(runner.parse_args(['--tum-test']))
            for name, value in [
                ('get_stage', stage), ('get_pipeline', pipeline), ('load_config', settings), ('get_posted_news', {}),
                ('_build_story_card', str(story)), ('_build_health_report', 'ok'),
                ('get_today_action_count', 1), ('get_today_post_count', 1),
                ('_send_telegram_notification', True),
            ]:
                stack.enter_context(mock.patch.object(publisher, name, return_value=value))
            stack.enter_context(mock.patch.object(publisher, 'set_stage'))
            paths = {
                'facebook': (publisher.fb_platform, ['post_text', 'post_photo', 'post_photos', 'post_multi_photo', 'post_album', 'post_story']),
                'threads': (publisher.threads_platform, ['post_text', 'post_with_image', 'post_carousel']),
                'instagram': (publisher.ig_platform, ['post_story']),
            }
            spies = {}
            for name, (module, funcs) in paths.items():
                spies[name] = [stack.enter_context(mock.patch.object(module, func))
                               for func in funcs if hasattr(module, func)]
            self.assertTrue(publisher.run())
            self.assertTrue(spies[platform_name])
            for spy in spies[platform_name]:
                spy.assert_not_called()

    def test_tum_test_blocks_facebook_publication(self):
        self._run_and_check('facebook')

    def test_tum_test_blocks_threads_publication(self):
        self._run_and_check('threads')

    def test_tum_test_blocks_instagram_publication(self):
        self._run_and_check('instagram')


if __name__ == '__main__':
    unittest.main()
