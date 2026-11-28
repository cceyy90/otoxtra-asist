"""OTX-114: platform yeniden deneme davranisinin MEVCUT halinin kaydi (K-3).

BU TESTLER BIR DUZELTME DEGILDIR. Amac, plan K-3 riskini oldugu gibi
belgelemektir:

  K-3 (plandan alinti): "`platforms/facebook.py::_post_with_retry` yayin
  istegini **zaman asimi ve baglanti hatasinda yeniden deniyor**. Facebook
  istegi kabul etmis ama yanit gelmemisse mukerrer paylasim olur. Bu risk
  bugun mevcut."

Duzeltme OTX-210'un konusudur ve ayri onay gerektirir. Burada yalnizca:

  - Facebook: 3 deneme, ayni URL/govde, artan bekleme (2s, 4s), sonra {}.
  - Threads (`threads_api._post_with_retry`): ayni sekilde 3 deneme.
  - Instagram story: yayin (`media_publish`) istegi **tek** deneme; ancak
    container olusturma asamasinda farkli gorsel host'lari denenir.
  - Kalici olmayan hatada (or. 400 / code=100) yeniden deneme YOK.

Bu dosyadaki assert'ler, davranisi duzeltmek isteyen bir degisikligin
K-3'u bilincli olarak ele aldigini gostermesi icin de kullanilabilir.
"""
import os
import unittest
from unittest import mock

import requests

from platforms import facebook, instagram, threads_api


class _AgTemel(unittest.TestCase):
    def setUp(self):
        self._ortam = mock.patch.dict(
            os.environ,
            {"FB_PAGE_ID": "page-1", "FB_ACCESS_TOKEN": "tok-1"},
            clear=True,
        )
        self._ortam.start()
        self.addCleanup(self._ortam.stop)
        # Gercek bekleme olmasin; ancak kac saniye istendigi kaydedilsin.
        self.uykular = []
        self._uyku = mock.patch.object(facebook.time, "sleep", side_effect=self.uykular.append)
        self._uyku.start()
        self.addCleanup(self._uyku.stop)


class FacebookK3Testleri(_AgTemel):
    """K-3: FB yayin istegi zaman asiminda AYNI istegi tekrarlar."""

    def _yanit(self, status=200, json_govde=None, metin=""):
        yanit = mock.MagicMock()
        yanit.status_code = status
        yanit.json.return_value = json_govde if json_govde is not None else {}
        yanit.text = metin
        return yanit

    def test_zaman_asiminda_ayni_istek_uc_kez_gonderilir(self):
        """MEVCUT RISK: 3 kez ayni URL ve ayni govde -> mukerrer paylasim riski."""
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.Timeout("zaman asimi")
        ) as post:
            sonuc = facebook._post_with_retry(
                url="https://graph.facebook.com/v1/page/feed",
                data={"message": "metin"},
                context="test",
            )

        self.assertEqual(sonuc, {}, "tum denemeler basarisizsa bos sozluk doner")
        self.assertEqual(post.call_count, facebook._RETRY_ATTEMPTS)
        urller = {c.args[0] for c in post.call_args_list}
        govdeler = [c.kwargs["data"] for c in post.call_args_list]
        self.assertEqual(urller, {"https://graph.facebook.com/v1/page/feed"})
        self.assertEqual(govdeler, [{"message": "metin"}] * 3, "ayni govde tekrar tekrar gonderilir")
        self.assertEqual(self.uykular, [2.0, 4.0], "bekleme ustel artar (2s, 4s)")

    def test_baglanti_hatasinda_da_tekrar_denenir(self):
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectionError("baglanti yok")
        ) as post:
            facebook._post_with_retry(url="https://ornek.test/x", data={"a": "b"}, context="test")

        self.assertEqual(post.call_count, 3)

    def test_ikinci_denemede_basarili_olursa_tekrar_durur(self):
        yanitlar = [
            requests.exceptions.Timeout("ilk zaman asimi"),
            self._yanit(200, {"id": "post-1"}),
        ]

        def _post(*_a, **_k):
            sonuc = yanitlar.pop(0)
            if isinstance(sonuc, Exception):
                raise sonuc
            return sonuc

        with mock.patch.object(facebook.requests, "post", side_effect=_post) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(sonuc, {"id": "post-1"})
        self.assertEqual(post.call_count, 2, "basaridan sonra tekrar denenmemeli")
        self.assertEqual(self.uykular, [2.0])

    def test_http_500_tekrar_denenir(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, {}, "sunucu hatasi")
        ) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(sonuc, {})
        self.assertEqual(post.call_count, 3, "5xx tekrar denenebilir sayilir (K-3 kapsami)")

    def test_http_429_tekrar_denenir(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(429, {}, "rate limit")
        ) as post:
            facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(post.call_count, 3)

    def test_kalici_http_400_tekrar_denenmez(self):
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(400, {}, "gecersiz istek")
        ) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(sonuc, {})
        self.assertEqual(post.call_count, 1, "kalici hatada tekrar denenmemeli")

    def test_api_hatasi_kodu_100_tekrar_denenmez(self):
        hata = {"error": {"code": 100, "message": "Invalid parameter", "type": "OAuthException"}}
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(400, hata, "hata")
        ) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(post.call_count, 1)
        self.assertIn("error", sonuc, "kalici API hatasi cagirana dondurulur")

    def test_gecici_api_hatasi_kodu_2_tekrar_denenir(self):
        hata = {"error": {"code": 2, "message": "Please try again later"}}
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, hata, "gecici")
        ) as post:
            facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(post.call_count, 3)

    def test_yeniden_denenebilir_hata_kumesi_sabit(self):
        """Hangi HTTP kodlari/API kodlari yeniden denenebilir sayiliyor."""
        self.assertTrue(facebook._should_retry_response({}, 429))
        self.assertTrue(facebook._should_retry_response({}, 500))
        self.assertTrue(facebook._should_retry_response({}, 503))
        self.assertFalse(facebook._should_retry_response({}, 400))
        self.assertFalse(facebook._should_retry_response({}, 403))
        for kod in (1, 2, 4, 17, 32, 613):
            self.assertTrue(
                facebook._should_retry_response({"error": {"code": kod}}), f"code={kod} tekrar denenmeli"
            )
        self.assertFalse(facebook._should_retry_response({"error": {"code": 100}}))
        self.assertTrue(facebook._should_retry_response({"error": {"message": "temporary problem"}}))
        self.assertTrue(facebook._should_retry_response({"error": {"message": "rate limit hit"}}))

    def test_yayin_cagrisi_da_ayni_retry_sarmalini_kullanir(self):
        """post_photo -> _post_with_retry: yayin yolu da K-3'ten etkilenir."""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            gorsel = Path(tmp) / "a.jpg"
            gorsel.write_bytes(b"x")
            with mock.patch.object(
                facebook.requests, "post", side_effect=requests.exceptions.Timeout("zaman asimi")
            ) as post:
                sonuc = facebook.post_photo(str(gorsel), "metin")

        self.assertIsNone(sonuc)
        self.assertEqual(post.call_count, 3, "yayin istegi de 3 kez gonderilir (K-3)")


class ThreadsK3Testleri(_AgTemel):
    """K-3: Threads tarafinda da ayni tekrar davranisi var."""

    def setUp(self):
        super().setUp()
        self.uykular.clear()
        self._uyku.stop()
        self._uyku = mock.patch.object(threads_api.time, "sleep", side_effect=self.uykular.append)
        self._uyku.start()
        self.addCleanup(self._uyku.stop)

    def test_zaman_asiminda_uc_deneme(self):
        with mock.patch.object(
            threads_api.requests, "post", side_effect=requests.exceptions.Timeout("zaman asimi")
        ) as post:
            sonuc = threads_api._post_with_retry(
                "https://graph.threads.net/v1/threads", {"text": "metin"}, context="test"
            )

        self.assertEqual(sonuc, {})
        self.assertEqual(post.call_count, threads_api._RETRY_ATTEMPTS)
        self.assertEqual(self.uykular, [2.0, 4.0])

    def test_threads_sabitleri_fb_ile_ayni(self):
        self.assertEqual(threads_api._RETRY_ATTEMPTS, facebook._RETRY_ATTEMPTS)
        self.assertEqual(threads_api._RETRY_BASE_WAIT, facebook._RETRY_BASE_WAIT_SECONDS)


class InstagramStoryRetryTestleri(unittest.TestCase):
    """Instagram story: yayin istegi TEK deneme, host failover ayri."""

    def setUp(self):
        self._ortam = mock.patch.dict(
            os.environ, {"IG_USER_ID": "ig-1", "IG_ACCESS_TOKEN": "igtok"}, clear=True
        )
        self._ortam.start()
        self.addCleanup(self._ortam.stop)

    def test_yayin_istegi_zaman_asiminda_tekrar_edilmez(self):
        """media_publish tek POST; zaman asiminda yeniden denenmez (mukerrer riski yok)."""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            gorsel = Path(tmp) / "s.jpg"
            gorsel.write_bytes(b"x")

            container = mock.MagicMock(status_code=200)
            container.json.return_value = {"id": "container-1"}
            durum = mock.MagicMock(status_code=200)
            durum.json.return_value = {"status_code": "FINISHED"}

            with mock.patch.object(instagram, "get_public_url_with_host", return_value=("https://u/x.jpg", "ImgBB")), \
                 mock.patch.object(instagram, "_create_story_container", return_value=("container-1", False)), \
                 mock.patch.object(instagram.time, "sleep"), \
                 mock.patch.object(instagram.requests, "get", return_value=durum), \
                 mock.patch.object(
                     instagram.requests, "post", side_effect=requests.exceptions.Timeout("zaman asimi")
                 ) as post:
                sonuc = instagram.post_story(str(gorsel))

        self.assertIsNone(sonuc)
        yayin_cagrilari = [c for c in post.call_args_list if "media_publish" in str(c.args[0])]
        self.assertEqual(len(yayin_cagrilari), 1, "media_publish yalnizca bir kez denenir")

    def test_host_failover_ayri_bir_katman(self):
        """Gorsel host'u reddedilirse farkli host denenir (mukerrer paylasim degil).

        Akis (mevcut kod): container #1 (host A) reddedilir -> container #2
        (host B) kabul -> tek `media_publish`. Yani host yeniden denemesi
        yayin istegini COGALTMAZ; K-3 kapsami yalnizca yayin istegidir.
        """
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            gorsel = Path(tmp) / "s.jpg"
            gorsel.write_bytes(b"x")

            def _container_yaniti(basarili):
                y = mock.MagicMock(status_code=200 if basarili else 400)
                y.json.return_value = (
                    {"id": "container-1"}
                    if basarili
                    else {"error": {"code": 9004, "message": "media fetch failed"}}
                )
                return y

            yayin = mock.MagicMock(status_code=200)
            yayin.json.return_value = {"id": "story-1"}

            with mock.patch.object(
                instagram,
                "get_public_url_with_host",
                side_effect=[("https://u1/x.jpg", "ImgBB"), ("https://u2/x.jpg", "Catbox")],
            ), \
                 mock.patch.object(instagram.time, "sleep"), \
                 mock.patch.object(instagram.requests, "get") as get, \
                 mock.patch.object(
                     instagram.requests, "post",
                     side_effect=[_container_yaniti(False), _container_yaniti(True), yayin],
                 ) as post:
                get.return_value = mock.MagicMock(status_code=200, json=mock.MagicMock(return_value={"status_code": "FINISHED"}))
                sonuc = instagram.post_story(str(gorsel))

        self.assertEqual(sonuc, "story-1")
        yayin_cagrilari = [c for c in post.call_args_list if "media_publish" in str(c.args[0])]
        self.assertEqual(len(yayin_cagrilari), 1, "yayin istegi tek kalir")

if __name__ == "__main__":
    unittest.main()
