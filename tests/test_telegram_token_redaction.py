"""platforms/telegram.py token sizintisi regresyon testleri."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import requests

from platforms import telegram

FAKE_SECRET_PART = "AAFakeSecretTokenValue_DoNotLog98765"
FAKE_TOKEN = f"999888777:{FAKE_SECRET_PART}"
FAKE_ENCODED_TOKEN = quote(FAKE_TOKEN, safe="")
FAKE_CHAT_ID = "-1001234567890"


def _mock_response(status_code: int = 200, text: str = "", json_data=None):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_data
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class TelegramTokenRedactionTests(unittest.TestCase):
    def _env(self):
        return {
            "TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
            "TELEGRAM_CHAT_ID": FAKE_CHAT_ID,
        }

    def _capture_logs(self, fn):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = fn()
        return result, buf.getvalue()

    def _assert_no_sensitive_leak(self, logs: str):
        self.assertNotIn(FAKE_TOKEN, logs)
        self.assertNotIn(FAKE_SECRET_PART, logs)
        self.assertNotIn(FAKE_ENCODED_TOKEN, logs)
        self.assertNotIn(FAKE_ENCODED_TOKEN.lower(), logs.lower())
        self.assertNotIn("999888777:", logs)
        self.assertNotIn("api.telegram.org", logs.lower())
        self.assertNotIn("https://", logs.lower())
        self.assertNotIn("http://", logs.lower())

    def test_send_message_exception_logs_only_type_not_token(self):
        exc = requests.exceptions.ConnectionError(
            "HTTPSConnectionPool(host='api.telegram.org', port=443): "
            f"Max retries exceeded with url: /bot{FAKE_TOKEN}/sendMessage"
        )
        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", side_effect=exc):
            ok, logs = self._capture_logs(lambda: telegram.send_message("deneme"))

        self.assertFalse(ok)
        self.assertIn("telegram.send_message hata: ConnectionError", logs)
        self._assert_no_sensitive_leak(logs)

    def test_telegram_api_get_exception_logs_only_type_not_token(self):
        exc = requests.exceptions.Timeout(
            f"Read timed out for https://api.telegram.org/bot{FAKE_TOKEN}/getUpdates"
        )
        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "get", side_effect=exc):
            result, logs = self._capture_logs(lambda: telegram._telegram_api_get("getUpdates"))

        self.assertIsNone(result)
        self.assertIn("telegram.getUpdates hata: Timeout", logs)
        self._assert_no_sensitive_leak(logs)

    def test_download_telegram_file_exception_logs_only_type_not_token(self):
        exc = requests.exceptions.SSLError(
            f"SSL error fetching https://api.telegram.org/file/bot{FAKE_TOKEN}/photos/file_1.jpg"
        )
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram, "get_project_root", return_value=tmp), \
             mock.patch.object(
                 telegram,
                 "_telegram_api_get",
                 return_value={"ok": True, "result": {"file_path": "photos/file_1.jpg"}},
             ), \
             mock.patch.object(telegram.requests, "get", side_effect=exc):
            local_path, logs = self._capture_logs(
                lambda: telegram._download_telegram_file("file-1", update_id=10, message_id=20)
            )

        self.assertEqual(local_path, "")
        self.assertIn("telegram.file download hata: SSLError", logs)
        self._assert_no_sensitive_leak(logs)

    def test_telegram_api_post_exception_logs_only_type_not_token(self):
        exc = requests.exceptions.RequestException(
            f"POST https://api.telegram.org/bot{FAKE_TOKEN}/deleteMessage failed"
        )
        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", side_effect=exc):
            result, logs = self._capture_logs(
                lambda: telegram._telegram_api_post(
                    "deleteMessage", {"chat_id": FAKE_CHAT_ID, "message_id": 1}
                )
            )

        self.assertIsNone(result)
        self.assertIn("telegram.deleteMessage hata: RequestException", logs)
        self._assert_no_sensitive_leak(logs)

    def test_finalize_cleanup_exception_logs_only_type_not_exc_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_file = Path(tmp) / "tg_1_2.jpg"
            media_file.write_bytes(b"img")
            exc = PermissionError(f"cannot remove file with token {FAKE_TOKEN}")
            with mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(telegram.os, "remove", side_effect=exc):
                _, logs = self._capture_logs(
                    lambda: telegram.finalize_consumed_shareable_content(
                        {"image_path": str(media_file), "image_paths": [str(media_file)]}
                    )
                )

        self.assertIn("telegram local file cleanup hata: PermissionError", logs)
        self.assertNotIn(str(media_file), logs)
        self._assert_no_sensitive_leak(logs)

    def test_http_error_html_and_plain_body_never_leak_token_or_url(self):
        html_body = (
            "<html>502 Bad Gateway for "
            f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage "
            f"(/bot{FAKE_TOKEN}/sendMessage)</html>"
        )
        resp = _mock_response(status_code=502, text=html_body)

        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", return_value=resp), \
             mock.patch.object(telegram.requests, "get", return_value=resp):
            ok, send_logs = self._capture_logs(lambda: telegram.send_message("merhaba"))
            get_res, get_logs = self._capture_logs(lambda: telegram._telegram_api_get("getUpdates"))
            post_res, post_logs = self._capture_logs(
                lambda: telegram._telegram_api_post("deleteMessage", {"message_id": 1})
            )

        self.assertFalse(ok)
        self.assertIsNone(get_res)
        self.assertIsNone(post_res)
        self.assertIn("telegram.send_message HTTP 502", send_logs)
        self.assertIn("telegram.getUpdates HTTP 502", get_logs)
        self.assertIn("telegram.deleteMessage HTTP 502", post_logs)
        for logs in (send_logs, get_logs, post_logs):
            self._assert_no_sensitive_leak(logs)

    def test_http_error_json_body_redacts_token_and_url(self):
        json_body = json.dumps(
            {
                "ok": False,
                "error_code": 401,
                "description": (
                    f"Unauthorized for https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage "
                    f"token={FAKE_TOKEN} encoded={FAKE_ENCODED_TOKEN} "
                    f"secret={FAKE_SECRET_PART}"
                ),
                "debug_url": f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage",
            }
        )
        resp = _mock_response(status_code=401, text=json_body)

        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", return_value=resp), \
             mock.patch.object(telegram.requests, "get", return_value=resp):
            ok, send_logs = self._capture_logs(lambda: telegram.send_message("merhaba"))
            get_res, get_logs = self._capture_logs(lambda: telegram._telegram_api_get("getFile"))
            post_res, post_logs = self._capture_logs(
                lambda: telegram._telegram_api_post("deleteMessage", {"message_id": 1})
            )

        self.assertFalse(ok)
        self.assertIsNone(get_res)
        self.assertIsNone(post_res)
        for logs in (send_logs, get_logs, post_logs):
            self.assertIn("HTTP 401", logs)
            self.assertIn("error_code=401", logs)
            self._assert_no_sensitive_leak(logs)

    def test_http_error_json_preserves_safe_telegram_description(self):
        json_body = json.dumps(
            {
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: chat not found",
            }
        )
        resp = _mock_response(status_code=400, text=json_body)

        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", return_value=resp):
            ok, logs = self._capture_logs(lambda: telegram.send_message("merhaba"))

        self.assertFalse(ok)
        self.assertIn("HTTP 400", logs)
        self.assertIn("Bad Request: chat not found", logs)
        self._assert_no_sensitive_leak(logs)

    def test_download_telegram_file_http_error_never_leaks_token_or_url(self):
        resp = _mock_response(
            status_code=404,
            text=f"Not Found: https://api.telegram.org/file/bot{FAKE_TOKEN}/photos/file_1.jpg",
        )
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram, "get_project_root", return_value=tmp), \
             mock.patch.object(
                 telegram,
                 "_telegram_api_get",
                 return_value={"ok": True, "result": {"file_path": "photos/file_1.jpg"}},
             ), \
             mock.patch.object(telegram.requests, "get", return_value=resp):
            local_path, logs = self._capture_logs(
                lambda: telegram._download_telegram_file("file-1", update_id=10, message_id=20)
            )

        self.assertEqual(local_path, "")
        self.assertIn("telegram.file download HTTP 404", logs)
        self._assert_no_sensitive_leak(logs)

    def test_api_error_response_redacts_token_url_and_extra_fields(self):
        api_error = {
            "ok": False,
            "error_code": 400,
            "description": (
                f"Bad Request: /bot{FAKE_TOKEN}/sendMessage "
                f"https://api.telegram.org/file/bot{FAKE_TOKEN}/photos/1.jpg "
                f"token={FAKE_TOKEN}"
            ),
            "leaked_extra": FAKE_TOKEN,
        }
        resp = _mock_response(status_code=200, json_data=api_error)

        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", return_value=resp), \
             mock.patch.object(telegram.requests, "get", return_value=resp):
            ok, send_logs = self._capture_logs(lambda: telegram.send_message("merhaba"))
            get_res, get_logs = self._capture_logs(lambda: telegram._telegram_api_get("getUpdates"))
            post_res, post_logs = self._capture_logs(
                lambda: telegram._telegram_api_post("deleteMessage", {"message_id": 1})
            )

        self.assertFalse(ok)
        self.assertIsNone(get_res)
        self.assertIsNone(post_res)
        for logs in (send_logs, get_logs, post_logs):
            self.assertIn("API error", logs)
            self.assertIn("error_code=400", logs)
            self._assert_no_sensitive_leak(logs)

    def test_api_error_redacts_token_across_truncation_boundary(self):
        padded_desc = ("x" * 245) + FAKE_TOKEN
        resp = _mock_response(
            status_code=200,
            json_data={"ok": False, "error_code": 400, "description": padded_desc},
        )
        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "post", return_value=resp):
            ok, logs = self._capture_logs(lambda: telegram.send_message("merhaba"))

        self.assertFalse(ok)
        self._assert_no_sensitive_leak(logs)

    def test_api_error_non_dict_and_string_error_code_never_leak_token(self):
        non_dict_resp = _mock_response(
            status_code=200,
            json_data=[f"https://api.telegram.org/bot{FAKE_TOKEN}/getUpdates"],
        )
        string_code_resp = _mock_response(
            status_code=200,
            json_data={"ok": False, "error_code": FAKE_TOKEN},
        )

        with mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram.requests, "get", return_value=non_dict_resp), \
             mock.patch.object(telegram.requests, "post", return_value=string_code_resp):
            get_res, get_logs = self._capture_logs(lambda: telegram._telegram_api_get("getUpdates"))
            post_res, post_logs = self._capture_logs(
                lambda: telegram._telegram_api_post("deleteMessage", {"message_id": 1})
            )
            send_res, send_logs = self._capture_logs(lambda: telegram.send_message("merhaba"))

        self.assertIsNone(get_res)
        self.assertIsNone(post_res)
        self.assertFalse(send_res)
        for logs in (get_logs, post_logs, send_logs):
            self._assert_no_sensitive_leak(logs)

    def test_normal_success_behavior_is_preserved(self):
        send_resp = _mock_response(status_code=200, json_data={"ok": True, "result": {"message_id": 7}})
        get_resp = _mock_response(status_code=200, json_data={"ok": True, "result": [{"update_id": 1}]})
        post_resp = _mock_response(status_code=200, json_data={"ok": True, "result": True})
        file_resp = _mock_response(status_code=200)
        file_resp.iter_content.return_value = [b"fake-", b"image-bytes"]

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, self._env(), clear=True), \
             mock.patch.object(telegram, "get_project_root", return_value=tmp):
            with mock.patch.object(telegram.requests, "post", return_value=send_resp):
                ok, send_logs = self._capture_logs(lambda: telegram.send_message("selam"))
            self.assertTrue(ok)
            self.assertIn("telegram.send_message basarili", send_logs)
            self._assert_no_sensitive_leak(send_logs)

            with mock.patch.object(telegram.requests, "get", return_value=get_resp):
                got, get_logs = self._capture_logs(lambda: telegram._telegram_api_get("getUpdates"))
            self.assertEqual(got, {"ok": True, "result": [{"update_id": 1}]})
            self._assert_no_sensitive_leak(get_logs)

            with mock.patch.object(telegram.requests, "post", return_value=post_resp):
                posted, post_logs = self._capture_logs(
                    lambda: telegram._telegram_api_post("deleteMessage", {"message_id": 7})
                )
            self.assertEqual(posted, {"ok": True, "result": True})
            self._assert_no_sensitive_leak(post_logs)

            with mock.patch.object(
                telegram,
                "_telegram_api_get",
                return_value={"ok": True, "result": {"file_path": "photos/pic.png"}},
            ), mock.patch.object(telegram.requests, "get", return_value=file_resp):
                saved_path, dl_logs = self._capture_logs(
                    lambda: telegram._download_telegram_file("file-1", update_id=3, message_id=4)
                )
            self.assertTrue(saved_path.endswith("tg_3_4.png"))
            self.assertEqual(Path(saved_path).read_bytes(), b"fake-image-bytes")
            self._assert_no_sensitive_leak(dl_logs)


if __name__ == "__main__":
    unittest.main()
