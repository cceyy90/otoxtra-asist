"""OTX-210: Facebook yayin sonuçlarının belirsizlik (ambiguous) durumu.

Bu dosya, yanıtı alamayan bir yayin isteğinin tekrar gönderilmemesi ve
sonucunun çağırana ayrı bir sinyalle iletilmesi davranışını test eder.

Kapsam:
  - ReadTimeout / istek gönderildikten sonra bağlantı kopması / gövdesiz 5xx:
    yayın istekleri TEK denemede kalır; ikinci yayın riski yok.
  - ConnectTimeout / bağlantı reddi / 429: yeniden denenebilir.
  - Çoklu görsel v1 feed'inde belirsiz sonuç: v2 formatına geçilmez.
  - Yayınlanmamış görsel yüklemesi: belirsiz olsa bile 3 denemeye devam eder.
  - 2xx + JSON olmayan gövde: başarılı sayılmaz ama yeniden denenmez.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
import urllib3

from platforms import facebook


class _FacebookBelirsizTemel(unittest.TestCase):
    def setUp(self):
        self._ortam = mock.patch.dict(
            os.environ,
            {"FB_PAGE_ID": "page-1", "FB_ACCESS_TOKEN": "tok-1"},
            clear=True,
        )
        self._ortam.start()
        self.addCleanup(self._ortam.stop)

        self.uykular = []
        self._uyku = mock.patch.object(facebook.time, "sleep", side_effect=self.uykular.append)
        self._uyku.start()
        self.addCleanup(self._uyku.stop)

    @staticmethod
    def _yanit(status=200, json_govde=None, metin=""):
        yanit = mock.MagicMock()
        yanit.status_code = status
        yanit.json.return_value = json_govde
        yanit.text = metin
        return yanit

    def _gorsel(self, icerik=b"x"):
        dizin = tempfile.TemporaryDirectory()
        self.addCleanup(dizin.cleanup)
        yol = Path(dizin.name) / "gorsel.jpg"
        yol.write_bytes(icerik)
        return str(yol)


class PostTextBelirsizTestleri(_FacebookBelirsizTemel):
    def test_read_timeout_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("yanit yok")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "read timeout'tan sonra yayin tekrar gonderilmemeli")
        self.assertEqual(self.uykular, [], "bekleyecek bir yeniden deneme yok")

    def test_istek_sonrasi_baglanti_kopmasi_tek_deneme(self):
        kopya = urllib3.exceptions.ProtocolError("connection reset by peer")
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectionError(kopya)
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "istem gonderildikten sonra tekrar gonderilmemeli")

    def test_5xx_bos_govele_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, None, "")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "gövdesiz 5xx tekrar gönderilmemeli")
        self.assertEqual(self.uykular, [])

    def test_2xx_json_olmayan_govele_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(200, None, "<html>tepsi</html>")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "JSON olmayan 2xx yanıt tekrar gönderilmemeli")

    def test_bos_2xx_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(200, {}, "")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1)

    def test_connect_timeout_uc_kez_denenir(self):
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectTimeout("baglanti kurulamadi")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "ConnectTimeout yeniden denenmeli")
        self.assertEqual(self.uykular, [2.0, 4.0])

    def test_baglanti_reddi_uc_kez_denenir(self):
        kopya = urllib3.exceptions.NewConnectionError(conn=None, message="connection refused")
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectionError(kopya)
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "baglanti reddi yeniden denenmeli")
        self.assertEqual(self.uykular, [2.0, 4.0])

    def test_429_uc_kez_denenir(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(429, {}, "rate limit")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "429 yeniden denenmeli")

    def test_kalici_400_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(400, {}, "gecersiz istek")
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 1, "kalici 4xx tekrar gönderilmemeli")


class ApiHataKoduBelirsizTestleri(_FacebookBelirsizTemel):
    """API kod 1/2 ve sınıflandırılamayan ConnectionError: tek deneme."""

    def _hata_yaniti(self, kod, status=500, mesaj="belirsiz"):
        return self._yanit(status, {"error": {"code": kod, "message": mesaj}}, "hata")

    def _gorsel(self):
        dizin = tempfile.TemporaryDirectory()
        self.addCleanup(dizin.cleanup)
        yol = Path(dizin.name) / "gorsel.jpg"
        yol.write_bytes(b"x")
        return str(yol)

    def _iki_gorsel(self):
        dizin = tempfile.TemporaryDirectory()
        self.addCleanup(dizin.cleanup)
        bir = Path(dizin.name) / "bir.jpg"
        iki = Path(dizin.name) / "iki.jpg"
        bir.write_bytes(b"bir")
        iki.write_bytes(b"iki")
        return [str(bir), str(iki)]

    def test_code_1_tek_deneme_belirsiz(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._hata_yaniti(1)
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "API code 1 yayin istegi tek deneme kalsin")
        self.assertEqual(self.uykular, [], "bekleyecek yeniden deneme yok")

    def test_code_2_tek_deneme_belirsiz(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._hata_yaniti(2)
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "API code 2 yayin istegi tek deneme kalsin")
        self.assertEqual(self.uykular, [], "bekleyecek yeniden deneme yok")

    def test_code_1_5xx_status_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._hata_yaniti(1, 500)
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "genel 5xx kontrolü code 1'i ezmemeli")

    def test_v1_code_1_v2_denenmez(self):
        yol = self._iki_gorsel()
        with mock.patch.object(
            facebook, "_upload_unpublished_photo", side_effect=["m1", "m2"]
        ), mock.patch.object(
            facebook.requests, "post", return_value=self._hata_yaniti(1)
        ) as post:
            sonuc = facebook.post_photos(yol, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "code 1 belirsiz; v2 denenmemeli")

    def test_story_publish_code_1_tek_deneme(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests,
            "post",
            side_effect=[self._yanit(200, {"id": "photo-1"}), self._hata_yaniti(1)],
        ) as post:
            sonuc = facebook.post_story(gorsel)

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 2, "story yayini tek deneme kalsin")

    def test_bilinmeyen_connection_error_tek_deneme_belirsiz(self):
        with mock.patch.object(
            facebook.requests, "post",
            side_effect=requests.exceptions.ConnectionError("bilinmeyen baglanti hatasi"),
        ) as post:
            sonuc = facebook.post_text("metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "sınıflandırılamayan ConnectionError otomatik yeniden denenmemeli")
        self.assertEqual(self.uykular, [])

    def test_429_ve_kurulamayan_baglanti_uc_kez_denenir(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(429, {}, "rate limit")
        ) as post:
            sonuc = facebook.post_text("metin")
        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "429 yeniden denenmeli")

        kopya = urllib3.exceptions.NewConnectionError(conn=None, message="connection refused")
        with mock.patch.object(
            facebook.requests, "post",
            side_effect=requests.exceptions.ConnectionError(kopya),
        ) as post:
            sonuc = facebook.post_text("metin")
        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "kurulamayan baglanti yeniden denenmeli")

    def test_should_retry_response_kuralar(self):
        self.assertFalse(facebook._should_retry_response({"error": {"code": 1}}, 500))
        self.assertFalse(facebook._should_retry_response({"error": {"code": 2}}, 500))
        self.assertTrue(facebook._should_retry_response({}, 429))
        self.assertTrue(facebook._should_retry_response({"error": {"code": 4}}, 500))
        self.assertFalse(facebook._should_retry_response({}, 500))


class PostPhotoBelirsizTestleri(_FacebookBelirsizTemel):
    def test_read_timeout_tek_deneme(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("yanit yok")
        ) as post:
            sonuc = facebook.post_photo(gorsel, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.uykular, [])

    def test_5xx_bos_govele_tek_deneme(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, None, "")
        ) as post:
            sonuc = facebook.post_photo(gorsel, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1)

    def test_2xx_json_olmayan_govele_tek_deneme(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(200, None, "<html></html>")
        ) as post:
            sonuc = facebook.post_photo(gorsel, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1)


class PostPhotosBelirsizTestleri(_FacebookBelirsizTemel):
    def _iki_gorsel(self):
        dizin = tempfile.TemporaryDirectory()
        self.addCleanup(dizin.cleanup)
        bir = Path(dizin.name) / "bir.jpg"
        iki = Path(dizin.name) / "iki.jpg"
        bir.write_bytes(b"bir")
        iki.write_bytes(b"iki")
        return [str(bir), str(iki)]

    def test_v1_read_timeout_v2_denenmez(self):
        yol = self._iki_gorsel()
        with mock.patch.object(
            facebook, "_upload_unpublished_photo", side_effect=["m1", "m2"]
        ) as yukle, mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("yanit yok")
        ) as post:
            sonuc = facebook.post_photos(yol, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "v1 belirsiz; v2 denenmemeli")
        self.assertEqual(yukle.call_count, 2)

    def test_v1_5xx_bos_govele_v2_denenmez(self):
        yol = self._iki_gorsel()
        with mock.patch.object(
            facebook, "_upload_unpublished_photo", side_effect=["m1", "m2"]
        ), mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, None, "")
        ) as post:
            sonuc = facebook.post_photos(yol, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1)

    def test_v1_json_olmayan_2xx_v2_denenmez(self):
        yol = self._iki_gorsel()
        with mock.patch.object(
            facebook, "_upload_unpublished_photo", side_effect=["m1", "m2"]
        ), mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(200, None, "<html></html>")
        ) as post:
            sonuc = facebook.post_photos(yol, "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "JSON olmayan 2xx'te v2 denenmemeli")

    def test_v1_kalici_hatada_v2_yedegi_calisir(self):
        yol = self._iki_gorsel()
        hata = {"error": {"code": 100, "message": "invalid parameter"}}
        with mock.patch.object(
            facebook, "_upload_unpublished_photo", side_effect=["m1", "m2"]
        ), mock.patch.object(
            facebook.requests,
            "post",
            side_effect=[self._yanit(400, hata, "hata"), self._yanit(200, {"id": "post-2"})],
        ) as post:
            sonuc = facebook.post_photos(yol, "metin")

        self.assertEqual(sonuc, "post-2")
        self.assertEqual(post.call_count, 2, "kalici format hatasinda v2 denenmeli")


class PostStoryBelirsizTestleri(_FacebookBelirsizTemel):
    def _gorsel(self):
        dizin = tempfile.TemporaryDirectory()
        self.addCleanup(dizin.cleanup)
        yol = Path(dizin.name) / "hikaye.jpg"
        yol.write_bytes(b"hikaye")
        return str(yol)

    def test_upload_belirsiz_uc_kez_denenir(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("yanit yok")
        ) as post:
            sonuc = facebook.post_story(gorsel)

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "yayinlanmamis upload uc kez denenebilir")
        self.assertEqual(self.uykular, [2.0, 4.0])

    def test_publish_read_timeout_tek_deneme(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests,
            "post",
            side_effect=[self._yanit(200, {"id": "photo-1"}), requests.exceptions.ReadTimeout("yanit yok")],
        ) as post:
            sonuc = facebook.post_story(gorsel)

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 2, "yayin istegi tek deneme kalsin")
        self.assertEqual(self.uykular, [])

    def test_publish_5xx_bos_govele_tek_deneme(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests,
            "post",
            side_effect=[self._yanit(200, {"id": "photo-1"}), self._yanit(500, None, "")],
        ) as post:
            sonuc = facebook.post_story(gorsel)

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 2)


class UploadUnpublishedFotografBelirsizTestleri(_FacebookBelirsizTemel):
    def test_read_timeout_uc_kez_denenir(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("yanit yok")
        ) as post:
            sonuc = facebook._upload_unpublished_photo(gorsel, "tok", "page-1")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "gorsel olarak gorunmedigi icin uc deneme")

    def test_5xx_bos_govele_uc_kez_denenir(self):
        gorsel = self._gorsel()
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, None, "")
        ) as post:
            sonuc = facebook._upload_unpublished_photo(gorsel, "tok", "page-1")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3)


if __name__ == "__main__":
    unittest.main()
