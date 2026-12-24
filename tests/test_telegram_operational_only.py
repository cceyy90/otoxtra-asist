"""Telegram girisi kapali, operasyon bildirimleri ve yayin akisi korunur."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from core import env_loader, orchestrator, runner, state_manager
from agents import agent_publisher as publisher
from platforms import telegram


class TelegramOperationalOnlyTests(unittest.TestCase):
    def _run_orchestrator(self, all_test):
        # Gercek giris noktasi ve karar sirasi; yalnizca disk/ag sinirlari ve
        # agir asamalar sahte. Telegram'da bekleyen bir fotograf varmis gibi.
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(env_loader, 'load_env'), \
             mock.patch.object(orchestrator, 'load_config', return_value={}), \
             mock.patch.object(orchestrator, 'get_posted_news', return_value={}), \
             mock.patch.object(orchestrator, 'increment_action_trigger', return_value=1), \
             mock.patch.object(orchestrator, '_save_posted_data_if_enabled'), \
             mock.patch.object(orchestrator, '_save_check_time'), \
             mock.patch.object(orchestrator, '_log_run_start_context'), \
             mock.patch.object(orchestrator, '_send_weekly_report_if_needed') as weekly, \
             mock.patch.object(telegram, 'consume_pending_shareable_content', return_value={'article': {'title': 'sahte'}}) as consume, \
             mock.patch.object(telegram, '_telegram_api_get') as telegram_get, \
             mock.patch.object(telegram, '_download_telegram_file') as download, \
             mock.patch.object(orchestrator, '_check_daily_limit', return_value=True), \
             mock.patch.object(orchestrator, '_check_min_interval', return_value=True), \
             mock.patch.object(orchestrator, 'init_pipeline', return_value=True), \
             mock.patch.object(orchestrator, '_run_agent', return_value=True) as run_agent, \
             mock.patch.object(orchestrator, '_log_source_health'), \
             mock.patch.object(orchestrator, '_log_image_summary'), \
             mock.patch.object(orchestrator, '_is_score_skipped', return_value=(False, '')), \
             mock.patch.object(orchestrator, '_is_publish_skipped', return_value=(False, '')):
            if all_test:
                runner.apply_flags(runner.parse_args(['--tum-test']))
                self.assertEqual(os.environ.get('TUM_PLATFORMLAR_TEST'), 'true')
            orchestrator.main()
            consume.assert_not_called()
            telegram_get.assert_not_called()
            download.assert_not_called()
            weekly.assert_called_once()
            self.assertEqual([call.args[0] for call in run_agent.call_args_list], [
                'agent_fetcher', 'agent_scorer', 'agent_writer', 'agent_image', 'agent_publisher'
            ])

    def test_normal_run_does_not_consume_telegram_content(self):
        self._run_orchestrator(False)

    def test_tum_test_does_not_consume_telegram_content(self):
        self._run_orchestrator(True)

    def test_existing_pending_groups_are_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'telegram_updates_state.json'
            original = b'{"last_update_id": 23, "pending_groups": [{"group_key": "fake", "items": [{"file_id": "fake"}]}]}'
            state.write_bytes(original)
            with mock.patch.object(telegram, '_state_file_path', return_value=str(state)):
                self._run_orchestrator(False)
            self.assertEqual(state.read_bytes(), original)

    def _valid_pipeline(self, stage):
        article = stage["output"]["article"]
        now = datetime.now(timezone.utc).isoformat()
        return {
            "run_id": "telegram-test-run", "status": "running", "started_at": now,
            "stages": {
                "fetch": {"status": "done", "output": {"articles": [article]}, "updated_at": now},
                "score": {"status": "done", "output": {"selected_article": dict(article), "skipped": False}, "updated_at": now},
                "write": {"status": "done", "output": {"article": dict(article)}, "updated_at": now},
                "image": {"status": "done", "output": stage["output"], "updated_at": now},
                "publish": {"status": "waiting", "output": None, "updated_at": now},
            },
        }

    def _run_publisher(self, test_mode, no_record=False):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
            'IG_USER_ID': 'fake', 'IG_ACCESS_TOKEN': 'fake',
            'FB_PAGE_ID': 'fake', 'FB_ACCESS_TOKEN': 'fake',
        }, clear=True):
            image = Path(tmp) / 'image.jpg'
            image.write_bytes(b'fake image')
            story = Path(tmp) / 'story.jpg'
            story.write_bytes(b'fake story')
            stage = {'status': 'done', 'output': {
                'article': {
                    'title': 'sahte', 'link': 'https://example.invalid/sahte', 'score': 90,
                    'score_valid': True, 'gate_passed': True, 'gate_request_id': 'telegram-test-gate',
                    'gate_decision': 'eligible',
                }, 'post_text': 'sahte metin',
                'image_source': 'rss', 'image_path': str(image),
            }}
            pipeline = self._valid_pipeline(stage)
            settings = {'posting': {'max_daily_posts': 10},
                        'threads': {'enabled': True, 'mode': 'text_and_image'},
                        'instagram': {'enabled': True}, 'facebook': {'enabled': True}}
            flags = (['--tum-test'] if test_mode else []) + (['--kayit-yok'] if no_record else [])
            runner.apply_flags(runner.parse_args(flags))
            calls = []
            def call(name):
                def result(*args, **kwargs):
                    calls.append(name)
                    return 'fake-id'
                return result
            with mock.patch.object(publisher, 'get_stage', return_value=stage), \
                 mock.patch.object(publisher, 'get_pipeline', return_value=pipeline), \
                 mock.patch.object(publisher, 'set_stage'), \
                 mock.patch.object(publisher, 'load_config', return_value=settings), \
                 mock.patch.object(publisher, 'get_posted_news', return_value={}), \
                 mock.patch.object(publisher, '_check_daily_limit', return_value=True), \
                 mock.patch.object(publisher, '_check_skip_probability', return_value=(True, '')), \
                 mock.patch.object(publisher, '_record_posted'), \
                 mock.patch.object(publisher, '_record_shared_variant_cooldowns'), \
                 mock.patch.object(publisher, '_build_story_card', return_value=str(story)), \
                 mock.patch.object(publisher, '_build_health_report', return_value='ok'), \
                 mock.patch.object(publisher, 'get_today_action_count', return_value=1), \
                 mock.patch.object(publisher, 'get_today_post_count', return_value=1), \
                 mock.patch.object(publisher.fb_platform, 'post_photo', side_effect=call('facebook')), \
                 mock.patch.object(publisher.fb_platform, 'post_story', side_effect=call('facebook_story')), \
                 mock.patch.object(publisher.threads_platform, 'post_with_image', side_effect=call('threads')), \
                 mock.patch.object(publisher.ig_platform, 'post_story', side_effect=call('instagram')), \
                 mock.patch.object(telegram, 'send_message', return_value=True) as notify:
                self.assertTrue(publisher.run())
                notify.assert_called_once()
                message = notify.call_args.args[0]
                if test_mode:
                    self.assertIn('gerçek yayın yapılmadı', message)
                    self.assertNotIn('paylaşım yapıldı', message.casefold())
                else:
                    self.assertIn('paylaşım yapıldı', message.casefold())
            return calls

    def test_platform_paths_and_operational_notification_are_preserved(self):
        self.assertEqual(self._run_publisher(False),
                         ['facebook', 'threads', 'instagram', 'facebook_story'])

    def test_tum_test_skips_all_platform_publications_but_keeps_notification(self):
        self.assertEqual(self._run_publisher(True), [])

    def test_kayit_yok_alone_does_not_disable_platform_paths(self):
        self.assertEqual(self._run_publisher(False, no_record=True),
                         ['facebook', 'threads', 'instagram', 'facebook_story'])

    def test_image_test_never_sends_telegram_photo(self):
        stage = {'status': 'done', 'output': {
            'article': {
                'title': 'sahte', 'link': 'https://example.invalid/sahte', 'score': 90,
                'score_valid': True, 'gate_passed': True, 'gate_request_id': 'telegram-image-test-gate',
                'gate_decision': 'eligible',
            }, 'post_text': 'sahte', 'image_source': 'rss'
        }}
        pipeline = self._valid_pipeline(stage)
        for flags in (['--gorsel-test'], ['--tum-test', '--gorsel-test']):
            with self.subTest(flags=flags), mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(publisher, 'get_stage', return_value=stage), \
                 mock.patch.object(publisher, 'get_pipeline', return_value=pipeline), \
                 mock.patch.object(publisher, 'set_stage') as update, \
                 mock.patch.object(publisher, '_send_test_image_to_telegram') as send:
                runner.apply_flags(runner.parse_args(flags))
                self.assertTrue(publisher.run())
                send.assert_not_called()
                self.assertEqual(update.call_args.kwargs['output']['skip_reason'], 'image_test_mode')

    def test_tum_test_does_not_disable_state_but_kayit_yok_does(self):
        for flags, should_save in ((['--tum-test'], True),
                                   (['--tum-test', '--kayit-yok'], False)):
            with self.subTest(flags=flags), mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(orchestrator, 'get_posted_news', return_value={}), \
                 mock.patch.object(orchestrator, 'save_last_check_time') as update, \
                 mock.patch.object(orchestrator, 'save_posted_news') as save:
                runner.apply_flags(runner.parse_args(flags))
                orchestrator._save_check_time()
                self.assertEqual(update.called, should_save)
                self.assertEqual(save.called, should_save)

    def test_kayit_yok_preserves_existing_pipeline(self):
        # Eski durum regresyon testi: artik gecici pipeline bellekten okunur,
        # diskteki mevcut kayit degismez.
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / 'pipeline.json'
            original = b'{"run_id":"existing"}'
            path.write_bytes(original)
            runner.apply_flags(runner.parse_args(['--tum-test', '--kayit-yok']))
            with mock.patch.object(state_manager, '_PIPELINE_PATH', str(path)):
                self.assertTrue(state_manager.init_pipeline('sahte-calistirma'))
                self.assertEqual(state_manager.get_pipeline()['run_id'], 'sahte-calistirma')
                self.assertEqual(path.read_bytes(), original)

    def test_runner_failure_notification_is_preserved(self):
        with mock.patch.object(runner, 'send_telegram', return_value=True) as send:
            runner.notify_failure('fake error')
            send.assert_called_once()
            self.assertIn('fake error', send.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
