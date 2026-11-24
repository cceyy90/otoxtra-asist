"""Sunucu çalıştırıcı (core/runner.py) ve .env yükleyici (core/env_loader.py) testleri."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import env_loader, runner


class EnvLoaderTests(unittest.TestCase):
    def test_parse_line_variants(self):
        self.assertEqual(env_loader._parse_line("KEY=value"), ("KEY", "value"))
        self.assertEqual(env_loader._parse_line('KEY="a b"'), ("KEY", "a b"))
        self.assertEqual(env_loader._parse_line("export KEY='x'"), ("KEY", "x"))
        self.assertEqual(env_loader._parse_line("KEY=val # yorum"), ("KEY", "val"))
        self.assertIsNone(env_loader._parse_line("# yorum"))
        self.assertIsNone(env_loader._parse_line(""))
        self.assertIsNone(env_loader._parse_line("bozuk satir"))

    def test_system_env_wins_and_file_fills_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("OTX_TEST_A=dosya\nOTX_TEST_B=yeni\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"OTX_TEST_A": "sistem"}, clear=False):
                os.environ.pop("OTX_TEST_B", None)
                loaded = env_loader.load_env_file(path)
                self.assertEqual(os.environ["OTX_TEST_A"], "sistem")
                self.assertEqual(os.environ["OTX_TEST_B"], "yeni")
                self.assertEqual(loaded, ["OTX_TEST_B"])
                os.environ.pop("OTX_TEST_B", None)

    def test_missing_file_is_silent(self):
        self.assertEqual(env_loader.load_env_file(Path("/yok/boyle/.env")), [])


class RunnerTests(unittest.TestCase):
    def test_target_hour_gate(self):
        hours = [6, 7, 8, 9, 11, 13, 15, 17, 19, 20]
        self.assertTrue(runner.is_target_hour(9, hours))
        self.assertFalse(runner.is_target_hour(10, hours))
        self.assertFalse(runner.is_target_hour(3, hours))

    def test_flags_map_to_env(self):
        args = runner.parse_args(["--simdi", "--tum-test", "--kayit-yok", "--gecikme-yok"])
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("TUM_PLATFORMLAR_TEST", "PERSIST_STATE", "ENABLE_RANDOM_DELAY", "IMAGE_TEST_MODE"):
                os.environ.pop(k, None)
            runner.apply_flags(args)
            self.assertEqual(os.environ["TUM_PLATFORMLAR_TEST"], "true")
            self.assertEqual(os.environ["PERSIST_STATE"], "false")
            self.assertEqual(os.environ["ENABLE_RANDOM_DELAY"], "false")
            self.assertNotIn("IMAGE_TEST_MODE", os.environ)
            for k in ("TUM_PLATFORMLAR_TEST", "PERSIST_STATE", "ENABLE_RANDOM_DELAY"):
                os.environ.pop(k, None)

    def test_lock_blocks_second_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(runner, "_LOCK_PATH", Path(tmp) / "data" / ".lock"):
                first = runner.acquire_lock()
                self.assertIsNotNone(first)
                second = runner.acquire_lock()
                self.assertIsNone(second)
                first.close()
                third = runner.acquire_lock()
                self.assertIsNotNone(third)
                third.close()

    def test_timeout_is_not_swallowed_by_except_exception(self):
        self.assertFalse(issubclass(runner.BotTimeout, Exception))

    def test_bildir_flag_parsed_and_silent_without_env(self):
        args = runner.parse_args(["--bildir", "deneme"])
        self.assertEqual(args.bildir, "deneme")
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}):
            self.assertFalse(runner.send_telegram("deneme"))

    def test_notify_without_telegram_env_is_silent(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}):
            runner.notify_failure("deneme")


if __name__ == "__main__":
    unittest.main()
