"""OTX-114 / OTX-210: platform yeniden deneme davranisinin regresyon testi.

K-3 (plandan alinti): "`platforms/facebook.py::_post_with_retry` yayin
istegini **zaman asimi ve baglanti hatasinda yeniden deniyor**. Facebook
istegi kabul etmis ama yanit gelmemisse mukerrer paylasim olur."

OTX-210 sonrasi davranis:
  - Baglanti kurulamadan onceki ConnectTimeout ve ayni zamanda istek
    gonderilmeden sonra kopan ConnectionError(NewConnectionError) yeniden
    denenir.
  - ReadTimeout, istek gonderildikten sonra kopan baglanti
    (ConnectionError sarmalarindaki ProtocolError) ve API hata govdesi olmayan
    5xx yanitlar **tek denemede** kalir; sonuc `{"_ambiguous": True}` ile
    doner.
  - 429 ve bilinen yeniden denenebilir kodlar (4, 17, 32, 613) yeniden
    denenir; kalici 4xx ve API kodu 100 yeniden denilmez.
  - API kodu 1 ve 2 belirsiz kabul edilir: tek deneme, tekrar gonderilmez.
  - Threads (`threads_api._post_with_retry`): ayni sekilde 3 deneme.
  - Instagram story: yayin (`media_publish`) istegi **tek** deneme; ancak
    container olusturma asamasinda farkli gorsel host'lari denenir.

OTX-210'in tam kapsamli yayin yolu testleri (coklu gorsel, story, yayinlanmamis
upload) `tests/test_ambiguous_publish.py` dosyasinda yer alir.

Ek (PR #26): `FacebookMultipartAkisTestleri` yukaridaki kayittan ayridir; bir
duzeltmenin regresyon testidir (multipart dosya akisi her HTTP denemesinden
once basa alinir). K-3'e dokunmaz: deneme sayisi ve bekleme sureleri aynidir;
yeniden denenebilir hata kumesi OTX-210'un tanimladigidir, PR #26 bunu
degistirmez.
"""
import io
import os
import tempfile
import unittest
from unittest import mock

import requests
import urllib3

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
        """Baglanti kurulamadan onceki zaman asimi: yeniden denenebilir."""
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectTimeout("zaman asimi")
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

    def test_yesil_zaman_asimi_tek_deneme(self):
        """ReadTimeout: istek gonderildi; ikinci deneme mukerrer yayin riski."""
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("yanit yok")
        ) as post:
            sonuc = facebook._post_with_retry(
                url="https://graph.facebook.com/v1/page/feed",
                data={"message": "metin"},
                context="test",
            )

        self.assertTrue(sonuc.get("_ambiguous"))
        self.assertEqual(post.call_count, 1, "read timeout'tan sonra tekrar denenmemeli")
        self.assertEqual(self.uykular, [], "belge beklenmemeli")

    def test_baglanti_kurulamadiginda_tekrar_denenir(self):
        kopya = urllib3.exceptions.NewConnectionError(conn=None, message="baglanti reddi")
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectionError(kopya)
        ) as post:
            facebook._post_with_retry(url="https://ornek.test/x", data={"a": "b"}, context="test")

        self.assertEqual(post.call_count, 3, "kurulamayan baglanti yeniden denenmeli")
        self.assertEqual(self.uykular, [2.0, 4.0])

    def test_bilinmeyen_connection_error_tek_deneme(self):
        with mock.patch.object(
            facebook.requests, "post",
            side_effect=requests.exceptions.ConnectionError("bilinmeyen baglanti hatasi"),
        ) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={"a": "b"}, context="test")

        self.assertTrue(sonuc.get("_ambiguous"), "sınıflandırılamayan hatalar belirsiz kabul edilmeli")
        self.assertEqual(post.call_count, 1, "bilinmeyen baglanti hatasinda otomatik yeniden deneme yapilmamali")
        self.assertEqual(self.uykular, [], "belge beklenmemeli")

    def test_ikinci_denemede_basarili_olursa_tekrar_durur(self):
        yanitlar = [
            requests.exceptions.ConnectTimeout("ilk zaman asimi"),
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

    def test_http_500_api_hatasi_tekrar_denenir(self):
        hata = {"error": {"code": 4, "message": "Application request limit reached"}}
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, hata, "gecici")
        ) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(sonuc, {})
        self.assertEqual(post.call_count, 3, "bilinen yeniden denenebilir API kodlu 5xx tekrar denenebilir")

    def test_http_500_bos_govele_tek_deneme(self):
        """Govdesiz 5xx: istek islenebilir; yeniden gonderilmez."""
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, None, "")
        ) as post:
            sonuc = facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertTrue(sonuc.get("_ambiguous"))
        self.assertEqual(post.call_count, 1, "govele gore 5xx tekrar gonderilmemeli")
        self.assertEqual(self.uykular, [], "belge beklenmemeli")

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

    def test_gecici_api_hatasi_kodu_4_tekrar_denenir(self):
        hata = {"error": {"code": 4, "message": "Please try again later"}}
        with mock.patch.object(
            facebook.requests, "post", return_value=self._yanit(500, hata, "gecici")
        ) as post:
            facebook._post_with_retry(url="https://ornek.test/x", data={}, context="test")

        self.assertEqual(post.call_count, 3)

    def test_yeniden_denenebilir_hata_kumesi_sabit(self):
        """Hangi HTTP kodlari/API kodlari yeniden denenebilir sayiliyor."""
        self.assertTrue(facebook._should_retry_response({}, 429))
        # Gorevsiz 5xx: istegin islendigi bilinmez; yeniden denemez.
        self.assertFalse(facebook._should_retry_response({}, 500))
        self.assertFalse(facebook._should_retry_response({}, 503))
        self.assertFalse(facebook._should_retry_response({}, 400))
        self.assertFalse(facebook._should_retry_response({}, 403))
        for kod in (4, 17, 32, 613):
            self.assertTrue(
                facebook._should_retry_response({"error": {"code": kod}}), f"code={kod} tekrar denenmeli"
            )
        for kod in (1, 2):
            self.assertFalse(
                facebook._should_retry_response({"error": {"code": kod}}, 500),
                f"code={kod} belirsiz kabul edilmeli; yeniden denilmemeli",
            )
        self.assertFalse(facebook._should_retry_response({"error": {"code": 100}}))
        self.assertTrue(facebook._should_retry_response({"error": {"message": "temporary problem"}}))
        self.assertTrue(facebook._should_retry_response({"error": {"message": "rate limit hit"}}))

    def test_yayin_cagrisi_read_timeout_tek_deneme(self):
        """post_photo -> read timeout: yayin istegi tekrar gonderilmez."""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            gorsel = Path(tmp) / "a.jpg"
            gorsel.write_bytes(b"x")
            with mock.patch.object(
                facebook.requests, "post", side_effect=requests.exceptions.ReadTimeout("zaman asimi")
            ) as post:
                sonuc = facebook.post_photo(str(gorsel), "metin")

        self.assertIs(sonuc, facebook.AMBIGUOUS_PUBLISH)
        self.assertEqual(post.call_count, 1, "yayin istegi read timeout'tan sonra tekrar gonderilmemeli")
        self.assertEqual(self.uykular, [], "belge beklenmemeli")


class FacebookMultipartAkisTestleri(_AgTemel):
    """PR #26: multipart dosya akisi her HTTP denemesinden once basa alinir.

    Uretim bulgusu (14 Aralik 2026, 08:00-09:00): gorsel yuklemede ilk istegin
    ardindan `code=324 Requires upload file`. Kok neden adayi: `_post_with_retry`
    ayni acik dosya nesnesini her denemede yeniden veriyordu; requests akisi
    bulundugu konumdan okudugu icin yeniden deneme dosyayi bos gonderiyordu.

    Buradaki `requests.post` sahtesi ag kullanmaz, ama istek govdesini GERCEK
    requests kodlayicisiyla hazirlar: her cagri dosyayi uretimdeki gibi sonuna
    kadar tuketir. Icerik karsilastirmalari bayt duzeyindedir.

    Yeniden denenebilirlik OTX-210'un tanimladigidir (baglanti kurulmadan
    onceki hatalar, 429, kod 4/17/32/613); bu testler yalnizca basa alma
    davranisini dogrular, OTX-210'un siniflandirmasini degistirmez.
    """

    URL = "https://graph.facebook.com/v1/page-1/photos"
    # Tum bayt degerleri + CRLF/tire dizileri: ikili icerik birebir korunmali.
    ICERIK = bytes(range(256)) * 64 + b"\r\n\r\n--sinir--\r\n"

    _yanit = FacebookK3Testleri._yanit  # ayni sahte yanit kurucusu

    def setUp(self):
        super().setUp()
        gecici = tempfile.TemporaryDirectory()
        self.addCleanup(gecici.cleanup)
        self.gorsel = os.path.join(gecici.name, "gorsel.jpg")
        with open(self.gorsel, "wb") as dosya:
            dosya.write(self.ICERIK)

    def _tuketen_post(self, sonuclar):
        """Dosyayi tuketen `requests.post` sahtesi: (hazirlanan istekler, sahte)."""
        istekler = []
        sonuclar = list(sonuclar)

        def _post(url, data=None, files=None, **_diger):
            # Gercek requests kodlayicisi `files` akisini sonuna kadar okur;
            # hata/yanit ancak dosya tuketildikten SONRA doner (uretimdeki sira).
            istekler.append(requests.Request("POST", url, data=data, files=files).prepare())
            sonuc = sonuclar.pop(0)
            if isinstance(sonuc, Exception):
                raise sonuc
            return sonuc

        return istekler, _post

    @staticmethod
    def _parca(istek, alan="source"):
        """Hazirlanan multipart govdeden `alan` parcasinin ham baytlarini cikarir."""
        sinir = istek.headers["Content-Type"].split("boundary=", 1)[1].encode("ascii")
        for parca in istek.body.split(b"--" + sinir):
            basliklar, _ayrac, govde = parca.partition(b"\r\n\r\n")
            if f'name="{alan}"'.encode("ascii") in basliklar:
                return govde[:-2]  # parca sonundaki CRLF
        return None

    def _dosya_parcalari_esit(self, istekler, beklenenler):
        """Gonderilen istek sayisini ve her istegin `source` parcasini bayt duzeyinde dogrular.

        Liste yerine istek basina karsilastirilir: buyuk bayt listelerinde
        `assertEqual` basarisiz olunca difflib ile fark uretir ve dakikalarca
        surer; boylece bozuk bir degisiklik testi hizla ve kisa mesajla dusurur.
        """
        self.assertEqual(len(istekler), len(beklenenler), "gonderilen istek sayisi")
        for sira, (istek, beklenen) in enumerate(zip(istekler, beklenenler), start=1):
            self.assertEqual(self._parca(istek), beklenen, f"istek {sira}: dosya parcasi")

    def _gonderilmeden_reddedilir(self, files, hata_parcasi):
        """Yerel dosya hatasi: HTTP istegi yok, bekleme yok, tek ve acik ERROR, {}."""
        self.uykular.clear()
        with mock.patch.object(facebook.requests, "post") as post, \
             mock.patch.object(facebook, "log") as log:
            sonuc = facebook._post_with_retry(url=self.URL, data={}, files=files, context="test")

        self.assertEqual(sonuc, {}, "basarisizlik sozlesmesi degismedi: bos sozluk")
        post.assert_not_called()
        self.assertEqual(self.uykular, [], "yerel hatada bekleme/yeniden deneme yok")
        hatalar = [c.args[0] for c in log.call_args_list if c.args[1:] == ("ERROR",)]
        self.assertEqual(len(hatalar), 1, "tek ve acik ERROR kaydi")
        self.assertIn(f"attempt 1/{facebook._RETRY_ATTEMPTS}", hatalar[0])
        self.assertIn(hata_parcasi, hatalar[0])
        self.assertIn("Istek gonderilmedi", hatalar[0])

    def test_post_photo_ikinci_denemede_dosyanin_tamami_yeniden_gonderilir(self):
        """Ilk istek gecici hata dondurur; ikinci istek dosyayi bos degil TAM gonderir."""
        # Kod 4: OTX-210'da kesin yeniden denenebilir (kod 1/2 belirsizdir).
        gecici_hata = {"error": {"code": 4, "message": "Application request limit reached"}}
        istekler, post = self._tuketen_post(
            [
                self._yanit(500, gecici_hata, "gecici"),
                self._yanit(200, {"id": "foto-1", "post_id": "page-1_99"}),
            ]
        )
        with mock.patch.object(facebook.requests, "post", side_effect=post):
            sonuc = facebook.post_photo(self.gorsel, "metin")

        self.assertEqual(sonuc, "page-1_99")
        self.assertEqual(len(istekler), 2, "gecici hatadan sonra tek yeniden deneme")
        for sira, istek in enumerate(istekler, start=1):
            self.assertTrue(istek.url.endswith("/page-1/photos"))
            self.assertEqual(self._parca(istek), self.ICERIK, f"deneme {sira}: dosya tam gonderilmeli")
            self.assertEqual(self._parca(istek, "message"), b"metin")
            self.assertEqual(self._parca(istek, "access_token"), b"tok-1")
        self.assertEqual(self.uykular, [2.0], "bekleme suresi degismedi")

    def test_post_story_ortak_yukleme_yolu_da_dosyayi_tam_gonderir(self):
        """post_story -> _upload_unpublished_photo ayni sarmali kullanir; yayin adimi files=None."""
        istekler, post = self._tuketen_post(
            [
                requests.exceptions.Timeout("zaman asimi"),
                self._yanit(200, {"id": "foto-1"}),
                self._yanit(200, {"post_id": "story-1"}),
            ]
        )
        with mock.patch.object(facebook.requests, "post", side_effect=post):
            sonuc = facebook.post_story(self.gorsel)

        self.assertEqual(sonuc, "story-1")
        self.assertEqual(
            [istek.url.rsplit("/", 1)[-1] for istek in istekler],
            ["photos", "photos", "photo_stories"],
        )
        for istek in istekler[:2]:
            self.assertEqual(self._parca(istek), self.ICERIK)
            self.assertEqual(self._parca(istek, "published"), b"false")
        yayin = istekler[2]
        self.assertEqual(yayin.headers["Content-Type"], "application/x-www-form-urlencoded")
        self.assertEqual(yayin.body, "photo_id=foto-1&access_token=tok-1")
        self.assertEqual(self.uykular, [2.0])

    def test_her_denemeden_once_basa_alinir_ve_dosya_kapatilmaz(self):
        """Basa alma yalniz ikinci degil HER denemeden once yapilir; dosya cagiranindir."""
        # OTX-210'da kesin yeniden denenebilir hatalar: ConnectTimeout ve kod 4.
        istekler, post = self._tuketen_post(
            [
                requests.exceptions.ConnectTimeout("baglanti kurulamadi"),
                self._yanit(500, {"error": {"code": 4, "message": "Application request limit reached"}}, "gecici"),
                self._yanit(200, {"id": "foto-1"}),
            ]
        )
        konumlar = []

        with open(self.gorsel, "rb") as dosya:
            dosya.read(1000)  # cagiran dosyayi okumus olsa da ilk istek bastan gonderilir

            def _post_ve_konum(*args, **kwargs):
                try:
                    return post(*args, **kwargs)
                finally:
                    konumlar.append(dosya.tell())

            with mock.patch.object(facebook.requests, "post", side_effect=_post_ve_konum):
                sonuc = facebook._post_with_retry(
                    url=self.URL, data={"a": "b"}, files={"source": dosya}, context="test"
                )
            self.assertFalse(dosya.closed, "dosyayi kapatmak cagiranin isidir")

        self.assertEqual(sonuc, {"id": "foto-1"})
        self.assertEqual(
            konumlar, [len(self.ICERIK)] * 3, "her POST (ilki dahil) dosyayi sonuna kadar tuketir"
        )
        self._dosya_parcalari_esit(istekler, [self.ICERIK] * 3)
        self.assertEqual(self.uykular, [2.0, 4.0])

    def test_requests_dosya_bicimleri_her_denemede_tam_gonderilir(self):
        """Dogrudan dosya nesnesi ve requests'in 2/3/4'lu tuple (veya liste) bicimleri."""
        bicimler = {
            "dosya nesnesi": lambda akis: akis,
            "2'li tuple": lambda akis: ("a.jpg", akis),
            "3'lu tuple": lambda akis: ("a.jpg", akis, "image/jpeg"),
            "4'lu tuple": lambda akis: ("a.jpg", akis, "image/jpeg", {"X-Ek": "1"}),
            "3'lu liste": lambda akis: ["a.jpg", akis, "image/jpeg"],
        }
        for ad, kur in bicimler.items():
            with self.subTest(bicim=ad):
                akis = io.BytesIO(self.ICERIK)
                istekler, post = self._tuketen_post(
                    [self._yanit(500, {"error": {"code": 4, "message": "Application request limit reached"}}, "gecici"), self._yanit(200, {"id": "foto-1"})]
                )
                with mock.patch.object(facebook.requests, "post", side_effect=post):
                    sonuc = facebook._post_with_retry(
                        url=self.URL, data={"a": "b"}, files={"source": kur(akis)}, context="test"
                    )

                self.assertEqual(sonuc, {"id": "foto-1"})
                self._dosya_parcalari_esit(istekler, [self.ICERIK] * 2)
                self.assertFalse(akis.closed)

    def test_akis_olmayan_dosya_degerleri_oldugu_gibi_iletilir(self):
        """str/bytes/bytearray/None: tuketilecek akis yok; hata degildir, dokunulmaz."""
        ornekler = {
            "bytes": (b"ham-veri", b"ham-veri"),
            "bytearray": (bytearray(b"ham-veri"), b"ham-veri"),
            "str": ("ham-veri", b"ham-veri"),
            "tuple icinde bytes": (("a.jpg", b"ham-veri", "image/jpeg"), b"ham-veri"),
            "tuple icinde None": (("a.jpg", None), None),
        }
        for ad, (deger, beklenen) in ornekler.items():
            with self.subTest(bicim=ad):
                files = {"source": deger}
                istekler, post = self._tuketen_post(
                    [self._yanit(500, {"error": {"code": 4, "message": "Application request limit reached"}}, "gecici"), self._yanit(200, {"id": "foto-1"})]
                )
                with mock.patch.object(facebook.requests, "post", side_effect=post) as sahte:
                    sonuc = facebook._post_with_retry(
                        url=self.URL, data={"a": "b"}, files=files, context="test"
                    )

                self.assertEqual(sonuc, {"id": "foto-1"})
                self._dosya_parcalari_esit(istekler, [beklenen] * 2)
                self.assertIs(sahte.call_args.kwargs["files"], files)

    def test_files_none_davranisi_degismez(self):
        """Metin/feed istekleri: cagri bicimi, govde, deneme sayisi ve bekleme ayni."""
        veri = {"message": "metin", "access_token": "tok-1"}
        with mock.patch.object(
            facebook.requests, "post", side_effect=requests.exceptions.ConnectTimeout("baglanti kurulamadi")
        ) as post:
            sonuc = facebook._post_with_retry(url=self.URL, data=veri, files=None, context="test")

        self.assertEqual(sonuc, {})
        beklenen = mock.call(self.URL, data=veri, files=None, timeout=facebook._REQUEST_TIMEOUT)
        self.assertEqual(post.call_args_list, [beklenen] * facebook._RETRY_ATTEMPTS)
        self.assertEqual(self.uykular, [2.0, 4.0])

        self.uykular.clear()
        istekler, post = self._tuketen_post(
            [
                self._yanit(500, {"error": {"code": 4, "message": "Application request limit reached"}}, "gecici"),
                self._yanit(200, {"id": "page-1_7"}),
            ]
        )
        with mock.patch.object(facebook.requests, "post", side_effect=post):
            self.assertEqual(facebook.post_text("metin"), "page-1_7")

        self.assertEqual(len(istekler), 2)
        for istek in istekler:
            self.assertEqual(istek.headers["Content-Type"], "application/x-www-form-urlencoded")
            self.assertEqual(istek.body, "message=metin&access_token=tok-1")
        self.assertEqual(self.uykular, [2.0])

    def test_kapali_dosyada_istek_gonderilmez(self):
        """Kapali dosya uc kez 'denenmez'; ilk denemeden once acik hatayla durulur."""
        dosya = open(self.gorsel, "rb")
        dosya.close()
        self._gonderilmeden_reddedilir({"source": dosya}, "alan=source dosya akisi basa alinamadi")

    def test_denemeler_arasinda_kapanan_dosyayla_bos_istek_gonderilmez(self):
        """Yeniden deneme guvenle yapilamiyorsa bos dosya gondermek yerine durulur."""
        dosya = open(self.gorsel, "rb")
        self.addCleanup(dosya.close)

        def _post(*_a, **_k):
            dosya.close()
            raise requests.exceptions.ConnectTimeout("baglanti kurulamadi")

        with mock.patch.object(facebook.requests, "post", side_effect=_post) as post, \
             mock.patch.object(facebook, "log") as log:
            sonuc = facebook._post_with_retry(
                url=self.URL, data={}, files={"source": dosya}, context="test"
            )

        self.assertEqual(sonuc, {})
        self.assertEqual(post.call_count, 1, "basa alinamayan dosyayla ikinci istek gonderilmez")
        self.assertEqual(self.uykular, [], "yeniden deneme olmayacagi icin bekleme de yok")
        hatalar = [c.args[0] for c in log.call_args_list if c.args[1:] == ("ERROR",)]
        self.assertEqual(len(hatalar), 1)
        self.assertIn(f"attempt 2/{facebook._RETRY_ATTEMPTS}", hatalar[0])
        self.assertIn("alan=source dosya akisi basa alinamadi", hatalar[0])

    def _basa_alinamayan_akislar(self, veri):
        """Acik ve okunabilir ama basa alinamayan akislar: gercek boru ve `seek`'siz nesne."""
        okuma_ucu, yazma_ucu = os.pipe()
        self.assertEqual(os.write(yazma_ucu, veri), len(veri))
        os.close(yazma_ucu)
        boru = os.fdopen(okuma_ucu, "rb")
        self.addCleanup(boru.close)

        class _SeeksizAkis:
            def __init__(self):
                self._ic = io.BytesIO(veri)

            def read(self, *args):
                return self._ic.read(*args)

        return {"boru": boru, "seek'siz nesne": _SeeksizAkis()}

    def test_basa_alinamayan_akis_ilk_istekte_gonderilir(self):
        """Onceki davranis korunur: geri sarilamayan ama okunabilir akis ilk istekte gider."""
        veri = self.ICERIK[-4096:]
        for ad, akis in self._basa_alinamayan_akislar(veri).items():
            with self.subTest(akis=ad):
                istekler, post = self._tuketen_post([self._yanit(200, {"id": "foto-1"})])
                with mock.patch.object(facebook.requests, "post", side_effect=post):
                    sonuc = facebook._post_with_retry(
                        url=self.URL, data={"a": "b"}, files={"source": akis}, context="test"
                    )

                self.assertEqual(sonuc, {"id": "foto-1"})
                self._dosya_parcalari_esit(istekler, [veri])

    def test_basa_alinamayan_akista_ilk_istek_duserse_yeniden_denenmez(self):
        """Akis yeniden baslatilamiyorsa retry yok: bos/yarim dosyali ikinci istek ASLA gitmez."""
        veri = self.ICERIK[-4096:]
        gecici_hatalar = {
            "baglanti kurulmadan hata": lambda: requests.exceptions.ConnectTimeout("baglanti kurulamadi"),
            "http 429": lambda: self._yanit(429, {}, "cok fazla istek"),
            "kesin gecici api hatasi": lambda: self._yanit(
                500, {"error": {"code": 4, "message": "Application request limit reached"}}, "gecici"
            ),
        }
        for hata_adi, hata in gecici_hatalar.items():
            for akis_adi, akis in self._basa_alinamayan_akislar(veri).items():
                with self.subTest(hata=hata_adi, akis=akis_adi):
                    self.uykular.clear()
                    # Yeniden denenseydi ikinci istek "basarili" donerdi; gitmedigi dogrulanir.
                    istekler, post = self._tuketen_post(
                        [hata(), self._yanit(200, {"id": "foto-1"})]
                    )
                    with mock.patch.object(facebook.requests, "post", side_effect=post), \
                         mock.patch.object(facebook, "log") as log:
                        sonuc = facebook._post_with_retry(
                            url=self.URL, data={"a": "b"}, files={"source": akis}, context="test"
                        )

                    self.assertEqual(sonuc, {}, "basarisizlik sozlesmesi degismedi: bos sozluk")
                    # Tek istek gider ve akisin tamamini tasir; ikinci istek gonderilmez.
                    self._dosya_parcalari_esit(istekler, [veri])
                    self.assertEqual(self.uykular, [], "yeniden deneme olmayacagi icin bekleme de yok")
                    hatalar = [
                        c.args[0]
                        for c in log.call_args_list
                        if c.args[1:] == ("ERROR",) and "multipart" in c.args[0]
                    ]
                    self.assertEqual(len(hatalar), 1, "tek ve acik ERROR kaydi")
                    self.assertIn(f"attempt 2/{facebook._RETRY_ATTEMPTS}", hatalar[0])
                    self.assertIn("alan=source dosya akisi basa alinamadi", hatalar[0])
                    self.assertIn("Istek gonderilmedi", hatalar[0])

    def test_desteklenmeyen_files_bicimi_sessizce_gonderilmez(self):
        """Taninmayan bicim basa alinmadan gonderilmez; acik hatayla reddedilir."""
        akis = io.BytesIO(self.ICERIK)
        ornekler = {
            "1'li tuple": {"source": (akis,)},
            "5'li tuple": {"source": ("a.jpg", akis, "image/jpeg", {}, "fazla")},
            "dict olmayan files": [("source", akis)],
        }
        for ad, files in ornekler.items():
            with self.subTest(bicim=ad):
                self._gonderilmeden_reddedilir(files, "desteklenmeyen")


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
