"""Fail-closed publisher preflight tests; all social APIs are mocked."""
import copy
import os
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest import mock

from agents import agent_image, agent_publisher as publisher, agent_writer


class PublisherGateTests(unittest.TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        self.article = {
            "title": "Toyota model update",
            "link": "https://example.invalid/toyota",
            "score": 80,
            "score_valid": True,
            "manual_priority": False,
            "gate_passed": True,
            "gate_request_id": "pr2-000001",
            "gate_decision": "eligible",
            "gate_basis": "vehicle_product",
            "gate_evidence_quote": "Toyota announced the new model and its official price today.",
        }
        self.image_article = copy.deepcopy(self.article)
        self.pipeline = {
            "run_id": "test-run-20261221-1200",
            "status": "running",
            "started_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "stages": {
                "fetch": {"status": "done", "output": {"articles": [self.article]}, "updated_at": now.isoformat()},
                "score": {"status": "done", "output": {"selected_article": self.article, "skipped": False}, "updated_at": now.isoformat()},
                "write": {"status": "done", "output": {"article": copy.deepcopy(self.article)}, "updated_at": now.isoformat()},
                "image": {"status": "done", "output": {
                    "article": self.image_article,
                    "post_text": "Toyota model update.",
                    "image_source": "no_image",
                    "image_paths": [],
                }, "updated_at": now.isoformat()},
                "publish": {"status": "waiting", "output": None, "updated_at": now.isoformat()},
            },
        }
        self.platforms = {
            "facebook": mock.MagicMock(),
            "threads": mock.MagicMock(),
            "instagram": mock.MagicMock(),
        }
        self.platforms["facebook"].post_photos.return_value = "fb-id"
        self.platforms["facebook"].post_photo.return_value = "fb-id"
        self.platforms["facebook"].post_text.return_value = "fb-id"
        self.platforms["facebook"].post_story.return_value = "fb-story-id"
        self.platforms["threads"].post_carousel.return_value = "threads-id"
        self.platforms["threads"].post_with_image.return_value = "threads-id"
        self.platforms["threads"].post_text.return_value = "threads-id"
        self.platforms["instagram"].post_story.return_value = "ig-story-id"
        self.set_stage_patcher = mock.patch.object(publisher, "set_stage", return_value=True)
        self.set_stage = self.set_stage_patcher.start()
        self.addCleanup(self.set_stage_patcher.stop)
        self.get_pipeline = mock.patch.object(publisher, "get_pipeline", return_value=self.pipeline)
        self.get_pipeline.start()
        self.addCleanup(self.get_pipeline.stop)
        self.platform_patches = [
            mock.patch.object(publisher, "fb_platform", self.platforms["facebook"]),
            mock.patch.object(publisher, "threads_platform", self.platforms["threads"]),
            mock.patch.object(publisher, "ig_platform", self.platforms["instagram"]),
            mock.patch.object(publisher, "_publish_to_facebook", return_value="fb-id"),
            mock.patch.object(publisher, "_send_telegram_notification"),
            mock.patch.object(publisher, "get_posted_news", return_value={"posts": [], "daily_counts": {}, "stats": {}}),
            mock.patch.object(publisher, "load_config", return_value={
                "posting": {"max_daily_posts": 10},
                "threads": {"enabled": True, "mode": "text_only"},
                "instagram": {"enabled": True},
                "facebook": {"enabled": True},
            }),
            mock.patch.object(publisher, "_check_daily_limit", return_value=True),
            mock.patch.object(publisher, "_check_skip_probability", return_value=(True, "")),
            mock.patch.object(publisher, "_record_posted"),
            mock.patch.object(publisher, "_record_shared_variant_cooldowns"),
            mock.patch.object(publisher, "_build_story_card", return_value=None),
            mock.patch.object(publisher, "_build_health_report", return_value="ok"),
        ]
        for patcher in self.platform_patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.env = mock.patch.dict(os.environ, {"FB_PAGE_ID": "page", "FB_ACCESS_TOKEN": "token"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _reset_platform_calls(self):
        for platform in self.platforms.values():
            platform.reset_mock()
        publisher._publish_to_facebook.reset_mock()

    def _assert_no_platform_calls(self):
        self.assertEqual(publisher._publish_to_facebook.call_count, 0)
        for platform in self.platforms.values():
            self.assertEqual(platform.mock_calls, [])

    def _run_rejected(self, pipeline=None):
        if pipeline is not None:
            self.get_pipeline.stop()
            self.get_pipeline = mock.patch.object(publisher, "get_pipeline", return_value=pipeline)
            self.get_pipeline.start()
            self.addCleanup(self.get_pipeline.stop)
        self._reset_platform_calls()
        self.assertFalse(publisher.run())
        self._assert_no_platform_calls()
        last = self.set_stage.call_args
        self.assertEqual(last.args[:2], ("publish", "error"))
        self.assertIn("publisher_preflight_error", last.kwargs.get("error", last.args[3] if len(last.args) > 3 else ""))
        self.assertFalse(
            any(call.args[:2] == ("publish", "running") for call in self.set_stage.call_args_list),
            "preflight rejection must never mark publish as running",
        )

    def test_missing_inactive_and_stale_pipeline_are_rejected(self):
        self._run_rejected({})
        inactive = copy.deepcopy(self.pipeline)
        inactive["status"] = "completed"
        self._run_rejected(inactive)

        stale = copy.deepcopy(self.pipeline)
        old = (datetime.now(timezone.utc) - timedelta(minutes=36)).isoformat()
        stale["started_at"] = old
        stale["stages"]["image"]["updated_at"] = old
        self._run_rejected(stale)

        stale_score = copy.deepcopy(self.pipeline)
        stale_score["stages"]["score"]["updated_at"] = old
        self._run_rejected(stale_score)

        missing_timestamp = copy.deepcopy(self.pipeline)
        missing_timestamp["stages"]["write"].pop("updated_at", None)
        self._run_rejected(missing_timestamp)

    def test_incomplete_and_publish_running_or_done_stages_are_rejected(self):
        for status in ("running", "done"):
            pipeline = copy.deepcopy(self.pipeline)
            pipeline["stages"]["publish"]["status"] = status
            with self.subTest(publish_status=status):
                self._run_rejected(pipeline)
        pipeline = copy.deepcopy(self.pipeline)
        pipeline["stages"]["write"]["status"] = "waiting"
        self._run_rejected(pipeline)

    def test_missing_or_non_boolean_scorer_marker_is_rejected(self):
        for marker in (None, False, 1, "true"):
            pipeline = copy.deepcopy(self.pipeline)
            if marker is None:
                pipeline["stages"]["score"]["output"]["selected_article"].pop("gate_passed", None)
            else:
                pipeline["stages"]["score"]["output"]["selected_article"]["gate_passed"] = marker
            with self.subTest(marker=marker):
                self._run_rejected(pipeline)

    def test_scorer_and_image_scores_must_be_valid_and_identical(self):
        for marker, score in ((False, 80), (1, 80), (True, "80"), (True, 101)):
            pipeline = copy.deepcopy(self.pipeline)
            pipeline["stages"]["score"]["output"]["selected_article"]["score_valid"] = marker
            pipeline["stages"]["score"]["output"]["selected_article"]["score"] = score
            with self.subTest(marker=marker, score=score):
                self._run_rejected(pipeline)

        pipeline = copy.deepcopy(self.pipeline)
        pipeline["stages"]["image"]["output"]["article"]["score"] = 79
        self._run_rejected(pipeline)

    def test_scorer_image_request_id_link_and_title_must_match(self):
        mutations = (
            ("gate_request_id", "other-request"),
            ("link", "https://example.invalid/other"),
            ("title", "Different title"),
        )
        for key, value in mutations:
            pipeline = copy.deepcopy(self.pipeline)
            pipeline["stages"]["image"]["output"]["article"][key] = value
            with self.subTest(key=key):
                self._run_rejected(pipeline)

        pipeline = copy.deepcopy(self.pipeline)
        pipeline["stages"]["image"]["output"]["article"]["gate_passed"] = "true"
        self._run_rejected(pipeline)

    def test_gate_decision_must_be_eligible_for_every_stage(self):
        for stage_name, holder in (
            ("score", lambda pipeline: pipeline["stages"]["score"]["output"]["selected_article"]),
            ("write", lambda pipeline: pipeline["stages"]["write"]["output"]["article"]),
            ("image", lambda pipeline: pipeline["stages"]["image"]["output"]["article"]),
        ):
            for decision in (None, "ineligible", "uncertain", "ELIGIBLE", ""):
                pipeline = copy.deepcopy(self.pipeline)
                article = holder(pipeline)
                if decision is None:
                    article.pop("gate_decision", None)
                else:
                    article["gate_decision"] = decision
                with self.subTest(stage=stage_name, decision=decision):
                    self._run_rejected(pipeline)

    def test_writer_article_identity_must_match_scorer_article(self):
        mutations = (
            ("gate_request_id", "other-request"),
            ("link", "https://example.invalid/other"),
            ("title", "Different title"),
            ("score", 79),
            ("gate_passed", None),
            ("gate_decision", "uncertain"),
        )
        for key, value in mutations:
            pipeline = copy.deepcopy(self.pipeline)
            writer_article = pipeline["stages"]["write"]["output"]["article"]
            if value is None:
                writer_article.pop(key, None)
            else:
                writer_article[key] = value
            with self.subTest(key=key):
                self._run_rejected(pipeline)

    def test_missing_writer_article_is_rejected(self):
        pipeline = copy.deepcopy(self.pipeline)
        pipeline["stages"]["write"]["output"].pop("article", None)
        self._run_rejected(pipeline)

        pipeline = copy.deepcopy(self.pipeline)
        pipeline["stages"]["write"]["output"] = None
        self._run_rejected(pipeline)

    def test_preflight_precedes_image_test_flags_quota_and_manual_priority(self):
        pipeline = copy.deepcopy(self.pipeline)
        pipeline["stages"]["score"]["output"]["selected_article"]["gate_passed"] = False

        class ManualPriorityReadTracker(dict):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.read_count = 0

            def get(self, key, default=None):
                if key == "manual_priority":
                    self.read_count += 1
                return super().get(key, default)

        tracked_article = ManualPriorityReadTracker(
            pipeline["stages"]["image"]["output"]["article"]
        )
        tracked_article["manual_priority"] = True
        pipeline["stages"]["image"]["output"]["article"] = tracked_article
        flags = {
            "IMAGE_TEST_MODE": "true",
            "TUM_PLATFORMLAR_TEST": "true",
            "SADECE_FACEBOOK_TEST": "true",
            "SADECE_THREADS_TEST": "true",
        }
        test_mode_helpers = (
            "_is_image_test_mode",
            "_is_all_test_mode",
            "_is_fb_test_mode",
            "_is_threads_test_mode",
        )

        with mock.patch.dict(os.environ, flags, clear=False), ExitStack() as stack:
            spies = {
                name: stack.enter_context(mock.patch.object(
                    publisher, name, wraps=getattr(publisher, name)
                ))
                for name in test_mode_helpers
            }
            self._run_rejected(pipeline)

        for spy in spies.values():
            spy.assert_not_called()
        self.assertEqual(tracked_article.read_count, 0)
        publisher._check_daily_limit.assert_not_called()
        publisher._check_skip_probability.assert_not_called()
        publisher.load_config.assert_not_called()
        publisher.get_posted_news.assert_not_called()

    def test_valid_preflight_reaches_only_mocked_test_path(self):
        self._reset_platform_calls()
        with mock.patch.dict(os.environ, {"IMAGE_TEST_MODE": "true"}, clear=False):
            self.assertTrue(publisher.run())
        self._assert_no_platform_calls()
        self.assertEqual(self.set_stage.call_args.args[:2], ("publish", "done"))

    def test_writer_and_image_copy_contract_retains_gate_identity(self):
        score_article = self.pipeline["stages"]["score"]["output"]["selected_article"]
        writer_article = self.pipeline["stages"]["write"]["output"]["article"]
        image_article = self.pipeline["stages"]["image"]["output"]["article"]
        for field in ("score", "score_valid", "gate_passed", "gate_decision", "gate_request_id", "link", "title"):
            self.assertEqual(writer_article[field], score_article[field])
            self.assertEqual(image_article[field], score_article[field])

    def test_real_writer_and_image_run_preserve_gate_markers(self):
        score_article = copy.deepcopy(self.article)
        writer_updates = []
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(agent_writer, "get_stage", return_value={
                "status": "done", "output": {"selected_article": score_article, "skipped": False}
            }))
            stack.enter_context(mock.patch.object(
                agent_writer, "set_stage",
                side_effect=lambda *a, **k: writer_updates.append((a, k)) or True,
            ))
            stack.enter_context(mock.patch.object(agent_writer, "_try_attach_full_text"))
            stack.enter_context(mock.patch.object(agent_writer, "generate_post_text", return_value="mock post"))
            stack.enter_context(mock.patch.object(
                agent_writer, "generate_story_card_text",
                return_value={"baslik": "", "alt_metin": ""},
            ))
            self.assertTrue(agent_writer.run())
        write_output = next(kwargs["output"] for args, kwargs in writer_updates if args[:2] == ("write", "done"))
        writer_article = write_output["article"]

        image_updates = []
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(agent_image, "get_stage", return_value={
                "status": "done", "output": {"article": writer_article, "post_text": "mock post"}
            }))
            stack.enter_context(mock.patch.object(
                agent_image, "set_stage",
                side_effect=lambda *a, **k: image_updates.append((a, k)) or True,
            ))
            stack.enter_context(mock.patch.object(agent_image, "prepare_images", return_value=[]))
            self.assertTrue(agent_image.run())
        image_output = next(kwargs["output"] for args, kwargs in image_updates if args[:2] == ("image", "done"))
        for field in ("score", "score_valid", "gate_passed", "gate_decision", "gate_request_id", "link", "title"):
            self.assertEqual(writer_article[field], score_article[field])
            self.assertEqual(image_output["article"][field], score_article[field])


if __name__ == "__main__":
    unittest.main()
