"""
tests/test_x_html_primary.py — X HTML birincil toplayici ve yapı değişikliği alarmı (PR #23)

Kapsam:
  1. HTML örneklerinden gönderi/metin/tarih/ID/fotoğraf çıkarımı ve
     fotoğrafın ilgili gönderiye ait olduğunun doğrulanması.
  2. Bozuk/değişmiş HTML'in yapısal hata olarak sınıflandırılması
     (missing_markers / json_unparsable / missing_fields).
  3. Geçerli ama gönderisi olmayan sayfanın parser bozulmasından ayrılması
     (alarm üretmez).
  4. Ağ/403/429/erişim engelinin yapı değişikliği sayılmaması.
  5. HTML başarılıysa Nitter çağrılmaması; başarısızsa fallback'in çalışması;
     Nitter da başarısızsa kaynak hatasının doğru raporlanması.
  6. HTML ve Nitter canonical URL / status_id uyumu.
  7. Telegram yapı alarmının aynı sorun için tekrarlanmaması (dedup).
  8. Bir X kaynağındaki hatanın diğer kaynakları durdurmaması.
  9. Mevcut haber nesnesi ve görsel alanlarının korunması.
 10. Handle çıkarımı, tek istek/çalışma kuralı ve X_HTML_PRIMARY kill-switch.

Not: Orijinal /tmp/otoxtra_x_live_parser.py ve 7 hesaba ait kayıtlı HTML
örnekleri bu ortamda mevcut değildir; örnekler parser sözleşmesine uygun
olarak yeniden kurulmuş sentetik HTML'lerdir (bilinen sınır: PR açıklaması).
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

try:
    from netguard import no_network
except ModuleNotFoundError:  # `python -m unittest tests.test_x` (kökten) çağrısı
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import no_network

# Testlerde instance sağlık durumu diske (data/nitter_health.json) yazılmasın.
os.environ.setdefault("NITTER_HEALTH_STATE", "false")

import requests

from agents import agent_fetcher, fetcher_x_html
from agents.fetcher_x_html import (
    build_articles_from_tweets,
    build_alert_text,
    canonical_status_url,
    collect_structure_alerts,
    dispatch_structure_alerts,
    extract_x_handle,
    fetch_x_timeline,
    parse_x_timeline_html,
    x_html_primary_enabled,
)

_HANDLE = "eozpeynirci"


# ── Sentetik X profil HTML örnekleri (parser sözleşmesi) ─────────────────────

def _tweet_node(rest_id, text, created_at, screen_name=_HANDLE, photos=None, videos=None):
    legacy = {"full_text": text, "created_at": created_at}
    media = []
    for url in photos or []:
        media.append({"type": "photo", "media_url_https": url})
    for url in videos or []:
        media.append({"type": "video", "media_url_https": url})
    if media:
        legacy["extended_entities"] = {"media": media}
    return {
        "__typename": "Tweet",
        "rest_id": str(rest_id),
        "core": {"user_results": {"result": {"screen_name": screen_name}}},
        "legacy": legacy,
    }


def _entry(entry_id, tweet_node):
    return {
        "entryId": entry_id,
        "content": {"itemContent": {"tweet_results": {"result": tweet_node}}},
    }


def _timeline_html(payload) -> str:
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>X</title>"
        f"<script>window.__INITIAL_STATE__ = {json.dumps(payload)};</script>"
        "</head><body><div>profile timeline</div></body></html>"
    )


def _valid_payload():
    """3 kendi gönderisi + 1 yabancı yazar + 1 video + 1 alıntılı gönderi."""
    own_with_photo = _tweet_node(
        "2105226138918203776",
        "Yeni Togg T10X fiyatı açıklandı &amp; indirim geldi",
        "Fri, 11 Dec 2026 10:00:00 +0000",
        photos=["https://pbs.twimg.com/media/AAA111.jpg?format=jpg&name=large"],
    )
    # Alıntılı gönderi: kendi gövdesi içinde; ayrı gonderi SAYILMAMALI.
    own_with_photo["legacy"]["quoted_status_result"] = {
        "result": _tweet_node(
            "999000111", "Alintilanmis eski gonderi", "Thu, 10 Dec 2026 09:00:00 +0000",
            screen_name="baskasi",
        )
    }
    own_two_photos = _tweet_node(
        "2105226138918204000",
        "İki fotoğraflı haber: fabrika turu",
        "Fri, 11 Dec 2026 11:30:00 +0000",
        photos=[
            "https://pbs.twimg.com/media/BBB222.jpg?format=jpg&name=large",
            "https://pbs.twimg.com/media/CCC333.jpg?format=jpg&name=large",
        ],
    )
    own_video = _tweet_node(
        "2105226138918205000",
        "Video gonderi (kapsam disi)",
        "Fri, 11 Dec 2026 12:00:00 +0000",
        videos=["https://pbs.twimg.com/media/VID444.jpg?format=jpg&name=large"],
    )
    foreign = _tweet_node(
        "2105226138918206000",
        "Baska hesabin gonderisi timeline'da gorunuyor",
        "Fri, 11 Dec 2026 12:30:00 +0000",
        screen_name="baskasi",
        photos=["https://pbs.twimg.com/media/FFF555.jpg?format=jpg&name=large"],
    )
    return {"timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": [
        _entry("tweet-2105226138918203776", own_with_photo),
        _entry("tweet-2105226138918204000", own_two_photos),
        _entry("tweet-2105226138918205000", own_video),
        _entry("tweet-2105226138918206000", foreign),
    ]}]}}


VALID_HTML = _timeline_html(_valid_payload())
EMPTY_HTML = _timeline_html({"timeline": {"instructions": []}})
NO_MARKERS_HTML = (
    "<!DOCTYPE html><html><head><title>Log in to X</title></head>"
    "<body><div>Please sign in to continue</div></body></html>"
)
BROKEN_JSON_HTML = (
    "<html><head><script>window.__INITIAL_STATE__ = "
    "{\"timeline\": {\"instructions\": [{\"type\": \"TimelineAddEn"
    "</script></head><body>x</body></html>"
)
MISSING_FIELDS_HTML = _timeline_html({
    "timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": [
        {"entryId": "tweet-555", "content": {"itemContent": {"tweet_results": {
            "result": {"rest_id": "555", "legacy": {"full_text": "tarih yok"}},
        }}}},
    ]}]},
})
ACCESS_WALL_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    "<body>Checking your browser before accessing X. "
    "Making sure you're not a bot!</body></html>"
)


# ── Yardımcılar ──────────────────────────────────────────────────────────────

def _rss_response(link, title="Nitter haberi"):
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel><title>t</title>'
        f"<item><title>{title}</title><link>{link}</link>"
        "<pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate></item>"
        "</channel></rss>"
    ).encode("utf-8")
    response = mock.Mock()
    response.status_code = 200
    response.content = content
    return response


def _feeds(*feed_urls):
    feeds = []
    for idx, url in enumerate(feed_urls, start=1):
        feeds.append({
            "name": f"Kaynak{idx}",
            "url": url,
            "priority": "medium",
            "language": "tr",
            "can_scrape_image": True,
            "enabled": True,
        })
    return feeds


class _FetchBase(unittest.TestCase):
    """fetch_all_feeds entegrasyon testleri için ortak izolasyon."""

    def setUp(self):
        self._env = mock.patch.dict(os.environ, {
            "NITTER_HEALTH_STATE": "false",
            "X_HTML_ALERT_STATE_PATH": os.path.join(tempfile.mkdtemp(prefix="xhtml-alert-"), "alerts.json"),
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        fetcher_x_html._memory_alert_state.clear()
        self.addCleanup(fetcher_x_html._memory_alert_state.clear)

    def _run_fetch(self, feed_urls, html_response=None, html_side_effect=None,
                   nitter_response=None, nitter_side_effect=None, settings=None):
        """fetch_all_feeds'i ağdan izole çalıştırır; (makaleler, sağlık) döner.

        html_response: str | callable(url)->str ; nitter_response: response |
        callable(feed_url)->response ; nitter_side_effect: exception |
        callable(feed_url)->exception|None
        """
        feeds = _feeds(*feed_urls)
        html_calls = []
        nitter_calls = []

        def fake_html_request(url, **kwargs):
            html_calls.append(url)
            if html_side_effect is not None:
                raise html_side_effect
            body = html_response or ""
            if callable(body):
                body = body(url)
            response = mock.Mock()
            response.status_code = 200
            response.encoding = "utf-8"
            response.text = body
            return response

        def fake_nitter(feed_url, feed_name, timeout, http_attempts, http_base_wait):
            nitter_calls.append(feed_url)
            if nitter_side_effect is not None:
                exc = nitter_side_effect(feed_url) if callable(nitter_side_effect) else nitter_side_effect
                if exc is not None:
                    raise exc
            if nitter_response is not None:
                # Mock nesneleri de callable'dır; yalnızca gerçek fonksiyonlar çağrılır.
                if callable(nitter_response) and not hasattr(nitter_response, "content"):
                    response = nitter_response(feed_url)
                else:
                    response = nitter_response
                if response is not None:
                    return response
            return _rss_response(f"https://nitter.kareem.one/{_HANDLE}/status/42")

        def fake_load_config(ad):
            if ad == "sources":
                return {"feeds": feeds}
            if ad == "settings":
                return settings or {}
            return {}

        with mock.patch.object(fetcher_x_html, "_request_with_retry", side_effect=fake_html_request), \
             mock.patch.object(agent_fetcher, "_fetch_nitter_feed_response", side_effect=fake_nitter), \
             mock.patch.object(agent_fetcher, "load_config", side_effect=fake_load_config), \
             mock.patch.object(agent_fetcher, "_sleep_between_feeds"), \
             mock.patch.object(agent_fetcher.time, "sleep"):
            with no_network():
                articles, health = agent_fetcher.fetch_all_feeds()
        self._html_calls = html_calls
        self._nitter_calls = nitter_calls
        return articles, health


# ── 1. Handle çıkarımı ───────────────────────────────────────────────────────

class HandleCikarimiTestleri(unittest.TestCase):
    def test_dz_kullanici_rss_yolundan_handle_alinir(self):
        self.assertEqual(extract_x_handle("https://nitter.kareem.one/eozpeynirci/rss"), "eozpeynirci")
        self.assertEqual(extract_x_handle("https://shitter.thepixora.com/DoluBatarya/rss"), "DoluBatarya")

    def test_buyuk_kucuk_harf_korunur(self):
        self.assertEqual(extract_x_handle("https://nitter.kareem.one/HakanDOGU/rss"), "HakanDOGU")

    def test_nitter_olmayan_feed_bos_doner(self):
        self.assertEqual(extract_x_handle("https://www.donanimhaber.com/rss/anasayfa"), "")

    def test_arama_ve_rezerve_yollar_alinmaz(self):
        self.assertEqual(extract_x_handle("https://nitter.kareem.one/search/rss?f=tweets&q=togg"), "")
        self.assertEqual(extract_x_handle("https://nitter.kareem.one/i/rss"), "")
        self.assertEqual(extract_x_handle("https://nitter.kareem.one/hashtag/rss"), "")

    def test_gecersiz_url_bos_doner(self):
        self.assertEqual(extract_x_handle(""), "")
        self.assertEqual(extract_x_handle("not-a-url"), "")


# ── 2. Parser: çıkarım ve sınıflandırma ─────────────────────────────────────

class ParserCikarimTestleri(unittest.TestCase):
    def test_gonderi_metin_tarih_id_ve_fotograf_cikarilir(self):
        result = parse_x_timeline_html(VALID_HTML, _HANDLE)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.detail, "")
        ids = [t["status_id"] for t in result.tweets]
        self.assertEqual(ids, [
            "2105226138918203776", "2105226138918204000", "2105226138918205000",
        ])
        first = result.tweets[0]
        # Entity çözümleme + metin
        self.assertIn("Togg T10X", first["text"])
        self.assertIn("& indirim", first["text"])
        self.assertNotIn("&amp;", first["text"])
        # Tarih ISO UTC
        self.assertEqual(first["published"], "2026-12-11T10:00:00+00:00")
        # Kanonik URL
        self.assertEqual(first["url"], "https://x.com/eozpeynirci/status/2105226138918203776")

    def test_fotograf_gonderiye_aittir(self):
        result = parse_x_timeline_html(VALID_HTML, _HANDLE)
        by_id = {t["status_id"]: t for t in result.tweets}
        self.assertEqual(by_id["2105226138918203776"]["photos"],
                         ["https://pbs.twimg.com/media/AAA111.jpg?format=jpg&name=large"])
        self.assertEqual(by_id["2105226138918204000"]["photos"], [
            "https://pbs.twimg.com/media/BBB222.jpg?format=jpg&name=large",
            "https://pbs.twimg.com/media/CCC333.jpg?format=jpg&name=large",
        ])
        # Video gönderisinin fotoğrafı yok (video kapsam dışı).
        self.assertEqual(by_id["2105226138918205000"]["photos"], [])

    def test_baska_hesabin_gonderisi_elenir(self):
        result = parse_x_timeline_html(VALID_HTML, _HANDLE)
        ids = [t["status_id"] for t in result.tweets]
        self.assertNotIn("2105226138918206000", ids)

    def test_alintili_gonderi_ayri_gonderi_sayilmaz(self):
        result = parse_x_timeline_html(VALID_HTML, _HANDLE)
        ids = [t["status_id"] for t in result.tweets]
        self.assertNotIn("999000111", ids)

    def test_canonical_url_handle_ve_id_ile_kurulur(self):
        self.assertEqual(
            canonical_status_url("sekizsilindir", "2105226138918203776"),
            "https://x.com/sekizsilindir/status/2105226138918203776",
        )
        self.assertEqual(canonical_status_url("u", "abc"), "")
        self.assertEqual(canonical_status_url("", "123"), "")


class ParserSiniflandirmaTestleri(unittest.TestCase):
    def test_bozuk_html_yapisa_suspe_uretir(self):
        for html, expected_detail in (
            (NO_MARKERS_HTML, "missing_markers"),
            (BROKEN_JSON_HTML, "json_unparsable"),
            (MISSING_FIELDS_HTML, "missing_fields"),
        ):
            with self.subTest(detail=expected_detail):
                result = parse_x_timeline_html(html, _HANDLE)
                self.assertEqual(result.status, "structure_suspected")
                self.assertEqual(result.detail, expected_detail)
                self.assertTrue(result.structure_suspected)

    def test_bos_html_yapisa_suspe_uretir(self):
        result = parse_x_timeline_html("", _HANDLE)
        self.assertEqual(result.status, "structure_suspected")
        self.assertEqual(result.detail, "missing_markers")

    def test_gecerli_ama_gonderisi_olmayan_sayfa_alarmsiz_ok(self):
        # Gerçekten yeni gönderi yok: yapısal bozulma alarmı ÜRETMEZ.
        result = parse_x_timeline_html(EMPTY_HTML, _HANDLE)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.tweets, [])
        self.assertFalse(result.structure_suspected)

    def test_erisim_engeli_yapi_degisikligi_degildir(self):
        result = parse_x_timeline_html(ACCESS_WALL_HTML, _HANDLE)
        self.assertEqual(result.status, "network_error")
        self.assertEqual(result.detail, "access_wall")
        self.assertFalse(result.structure_suspected)


# ── 3. Fetch sınıflandırması (ağ hataları) ──────────────────────────────────

class FetchSonucTestleri(unittest.TestCase):
    def _fetch_with(self, result):
        if isinstance(result, BaseException):
            patcher = mock.patch.object(fetcher_x_html, "_request_with_retry", side_effect=result)
        else:
            patcher = mock.patch.object(fetcher_x_html, "_request_with_retry", return_value=result)
        with patcher:
            return fetch_x_timeline(_HANDLE)

    def test_http_403_network_error_sayilir(self):
        error_response = mock.Mock()
        error_response.status_code = 403
        exc = requests.exceptions.HTTPError("403 Client Error")
        exc.response = error_response
        outcome = self._fetch_with(exc)
        self.assertEqual(outcome.status, "network_error")
        self.assertEqual(outcome.detail, "http_403")
        self.assertFalse(outcome.structure_suspected)

    def test_zaman_asimi_network_error_sayilir(self):
        outcome = self._fetch_with(requests.exceptions.Timeout("timed out"))
        self.assertEqual((outcome.status, outcome.detail), ("network_error", "timeout"))

    def test_beklenmeyen_hata_yapi_suphesi_degildir(self):
        outcome = self._fetch_with(RuntimeError("bozuk ortam"))
        self.assertEqual(outcome.status, "network_error")
        self.assertTrue(outcome.detail.startswith("unexpected:"))

    def test_basarili_istek_parser_sonucunu_dondurur(self):
        outcome = self._fetch_with(mock.Mock(status_code=200, encoding="utf-8", text=VALID_HTML))
        self.assertEqual(outcome.status, "ok")
        self.assertEqual(len(outcome.tweets), 3)

    def test_yapisa_suspe_parser_sonucunu_dondurur(self):
        outcome = self._fetch_with(mock.Mock(status_code=200, encoding="utf-8", text=BROKEN_JSON_HTML))
        self.assertEqual(outcome.status, "structure_suspected")
        self.assertEqual(outcome.detail, "json_unparsable")


# ── 4. fetch_all_feeds entegrasyonu ──────────────────────────────────────────

class FetchAllFeedsEntegrasyon(_FetchBase):
    FEED = f"https://nitter.kareem.one/{_HANDLE}/rss"

    def test_html_basariliysa_nitter_cagirilmaz(self):
        articles, health = self._run_fetch([self.FEED], html_response=VALID_HTML)
        self.assertEqual(self._nitter_calls, [], "HTML başarılıyken Nitter isteği atılmamalı")
        self.assertEqual(len(self._html_calls), 1)
        self.assertEqual(len(articles), 3)
        entry = health["Kaynak1"]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["count"], 3)
        self.assertEqual(entry["html"]["status"], "ok")

    def test_html_basarisizsa_nitter_fallback_calisir(self):
        articles, health = self._run_fetch(
            [self.FEED], html_response=BROKEN_JSON_HTML,
            nitter_response=_rss_response("https://nitter.kareem.one/eozpeynirci/status/42"),
        )
        self.assertEqual(len(self._html_calls), 1)
        self.assertEqual(len(self._nitter_calls), 1, "HTML yapısal olarak geçersizken Nitter denenmeli")
        self.assertEqual(len(articles), 1)
        entry = health["Kaynak1"]
        self.assertEqual(entry["status"], "ok")
        # HTML başarısızlığı gizlenmez: kaynak sağlık kaydında fallback nedeni görünür.
        self.assertEqual(entry["html"]["status"], "structure_suspected")
        self.assertEqual(entry["html"]["detail"], "json_unparsable")
        self.assertEqual(entry["html"]["fallback"], "nitter_ok")
        self.assertEqual(entry["html"]["handle"], "@eozpeynirci")

    def test_html_ve_nitter_de_basarissizsa_kaynak_hatasi_raporlanir(self):
        articles, health = self._run_fetch(
            [self.FEED], html_response=NO_MARKERS_HTML,
            nitter_side_effect=RuntimeError("tum instance'lar basarisiz"),
        )
        self.assertEqual(articles, [])
        entry = health["Kaynak1"]
        self.assertEqual(entry["status"], "error")
        self.assertTrue(entry["detail"])
        self.assertEqual(entry["html"]["status"], "structure_suspected")
        self.assertEqual(entry["html"]["detail"], "missing_markers")
        self.assertEqual(entry["html"]["fallback"], "nitter_error")

    def test_ag_hatalari_kaynak_sagliginda_network_error(self):
        _err = requests.exceptions.HTTPError("429")
        _err.response = mock.Mock(status_code=429)
        articles, health = self._run_fetch(
            [self.FEED], html_side_effect=_err,
            nitter_response=_rss_response("https://nitter.kareem.one/eozpeynirci/status/42"),
        )
        entry = health["Kaynak1"]
        self.assertEqual(entry["status"], "ok")  # Nitter fallback başarılı
        self.assertEqual(entry["html"]["status"], "network_error")
        self.assertEqual(entry["html"]["detail"], "http_429")
        # Ağ hatası yapı alarmı gibi raporlanmaz.
        self.assertEqual(collect_structure_alerts(health), [])

    def test_gecerli_bos_html_nitter_cagirmaz_ve_no_entries_raporlar(self):
        articles, health = self._run_fetch([self.FEED], html_response=EMPTY_HTML)
        self.assertEqual(articles, [])
        self.assertEqual(self._nitter_calls, [], "HTML geçerliyse Nitter isteği yapılmamalı")
        entry = health["Kaynak1"]
        self.assertEqual(entry["status"], "no_entries")
        self.assertEqual(entry["html"]["status"], "ok")
        self.assertEqual(collect_structure_alerts(health), [])

    def test_html_ve_nitter_ayni_kanonik_url_ve_id_yapar(self):
        status_id = "2105226138918203776"
        payload = {"timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": [
            _entry(f"tweet-{status_id}", _tweet_node(
                status_id, "Ornek gonderi", "Fri, 11 Dec 2026 10:00:00 +0000",
            )),
        ]}]}}
        html_articles, _ = self._run_fetch([self.FEED], html_response=_timeline_html(payload))
        rss_link = f"https://nitter.kareem.one/{_HANDLE}/status/{status_id}"
        nitter_articles, _ = self._run_fetch(
            [self.FEED], html_response=NO_MARKERS_HTML,
            nitter_response=_rss_response(rss_link, title="Ornek gonderi"),
        )
        self.assertEqual(len(html_articles), 1)
        self.assertEqual(len(nitter_articles), 1)
        self.assertEqual(html_articles[0]["link"], nitter_articles[0]["link"])
        self.assertEqual(
            html_articles[0]["link"],
            f"https://x.com/{_HANDLE}/status/{status_id}",
        )

    def test_bir_kaynaktaki_hata_diger_kaynagi_durdurmaz(self):
        def html_for(url):
            # İlk handle bozuk HTML, ikincisi kendi gönderileriyle geçerli:
            # HTML sonucu kaynak (handle) bazlıdır.
            if url.endswith("/sekizsilindir"):
                payload = {"timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": [
                    _entry("tweet-777", _tweet_node(
                        "777", "Sekizsilindir haberi", "Fri, 11 Dec 2026 10:00:00 +0000",
                        screen_name="sekizsilindir",
                    )),
                ]}]}}
                return _timeline_html(payload)
            return BROKEN_JSON_HTML

        articles, health = self._run_fetch(
            [self.FEED, "https://nitter.kareem.one/sekizsilindir/rss"],
            html_response=html_for,
            nitter_side_effect=RuntimeError("nitter da kapali"),
        )
        self.assertEqual(health["Kaynak1"]["status"], "error")
        self.assertEqual(health["Kaynak2"]["status"], "ok")
        self.assertTrue(articles, "İkinci kaynak haber üretmeli")
        self.assertEqual(len(articles), 1)

    def test_ayni_handle_icin_calismada_tek_html_istegi(self):
        articles, health = self._run_fetch(
            [self.FEED, f"https://nitter.netbub.com/{_HANDLE}/rss"],
            html_response=VALID_HTML,
        )
        self.assertEqual(len(self._html_calls), 1, "Aynı handle için tekrar istek atılmamalı")
        self.assertEqual(self._html_calls[0], f"https://x.com/{_HANDLE}")
        self.assertEqual(health["Kaynak1"]["status"], "ok")
        self.assertEqual(health["Kaynak2"]["status"], "ok")

    def test_x_html_primary_kapatilinca_html_istek_atilmaz(self):
        with mock.patch.dict(os.environ, {"X_HTML_PRIMARY": "false"}):
            self.assertFalse(x_html_primary_enabled())
            articles, health = self._run_fetch(
                [self.FEED], html_response=VALID_HTML,
                nitter_response=_rss_response(f"https://nitter.kareem.one/{_HANDLE}/status/42"),
            )
        self.assertEqual(self._html_calls, [], "Kill-switch açıkken HTML isteği yapılmamalı")
        self.assertEqual(len(self._nitter_calls), 1)
        self.assertNotIn("html", health["Kaynak1"])

    def test_haber_nesnesi_ve_gorsel_alanlari_korunur(self):
        html_articles, _ = self._run_fetch([self.FEED], html_response=VALID_HTML)
        nitter_articles, _ = self._run_fetch(
            [self.FEED], html_response=NO_MARKERS_HTML,
            nitter_response=_rss_response(f"https://nitter.kareem.one/{_HANDLE}/status/42"),
        )
        rss_keys = set(nitter_articles[0].keys())
        html_keys = set(html_articles[0].keys())
        self.assertEqual(html_keys, rss_keys, "HTML haberi mevcut alan setiyle aynı olmalı")
        article = html_articles[0]
        # Görsel alan çiftlerinin tutarlılığı
        self.assertTrue(article["image_url"])
        self.assertEqual(article["rss_image_url"], article["image_url"])
        self.assertIn(article["image_url"], article["image_candidates"])
        self.assertIn(article["image_source"], ("rss", "article"))
        self.assertEqual(article["source_name"], "Kaynak1")
        self.assertEqual(article["source_priority"], "medium")
        self.assertEqual(article["language"], "tr")
        self.assertTrue(article["can_scrape_image"])
        self.assertEqual(article["trend_count"], 1)
        self.assertEqual(article["trend_bonus"], 0)
        self.assertTrue(article["topic_fingerprint"])
        self.assertTrue(article["published"])
        self.assertTrue(article["summary"])

    def test_yapisa_suspe_kaynagi_basari_sagligi_gizlemez(self):
        # Nitter fallback başarılı olsa bile HTML şüphesi sağlık kaydında görünür.
        _, health = self._run_fetch(
            [self.FEED], html_response=MISSING_FIELDS_HTML,
            nitter_response=_rss_response(f"https://nitter.kareem.one/{_HANDLE}/status/42"),
        )
        entry = health["Kaynak1"]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["html"]["status"], "structure_suspected")
        self.assertEqual(entry["html"]["detail"], "missing_fields")
        self.assertEqual(entry["html"]["fallback"], "nitter_ok")


# ── 5. Haber nesnesi üretimi (birim) ─────────────────────────────────────────

class HaberNesnesiTestleri(unittest.TestCase):
    FEED_INFO = {"name": "Emre Ozpeynirci", "priority": "medium", "language": "tr",
                 "can_scrape_image": True, "_handle": _HANDLE}

    def _tweets(self):
        return parse_x_timeline_html(VALID_HTML, _HANDLE).tweets

    def test_build_alanlari_ve_limit(self):
        articles = build_articles_from_tweets(
            self._tweets(), self.FEED_INFO, max_count=2, now_iso="2026-12-11T15:00:00+03:00",
        )
        self.assertEqual(len(articles), 2)
        article = articles[0]
        self.assertEqual(article["link"], "https://x.com/eozpeynirci/status/2105226138918203776")
        self.assertEqual(article["nitter_url"], "")
        self.assertEqual(article["source_instance"], "")
        self.assertIn("Togg T10X", article["title"])
        # Başlık tek satıra indirgenir, özet ham metni korur.
        self.assertNotIn("\n", article["title"])

    def test_fotografsiz_gonderi_gorselAlanlarini_bos_birakir(self):
        payload = {"timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": [
            _entry("tweet-1", _tweet_node("1", "Fotografsiz metin", "Fri, 11 Dec 2026 10:00:00 +0000")),
        ]}]}}
        tweets = parse_x_timeline_html(_timeline_html(payload), _HANDLE).tweets
        articles = build_articles_from_tweets(tweets, self.FEED_INFO, 10, "2026-12-11T15:00:00+03:00")
        article = articles[0]
        self.assertEqual(article["image_url"], "")
        self.assertEqual(article["rss_image_url"], "")
        self.assertEqual(article["image_candidates"], [])
        self.assertEqual(article["image_source"], "none")

    def test_basliksiz_gonderi_haber_yapilmaz(self):
        payload = {"timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": [
            _entry("tweet-1", _tweet_node("1", "   ", "Fri, 11 Dec 2026 10:00:00 +0000")),
        ]}]}}
        tweets = parse_x_timeline_html(_timeline_html(payload), _HANDLE).tweets
        articles = build_articles_from_tweets(tweets, self.FEED_INFO, 10, "2026-12-11T15:00:00+03:00")
        self.assertEqual(articles, [])


# ── 6. Telegram yapı uyarısı (dedup) ─────────────────────────────────────────

class TelegramUyariTestleri(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = os.path.join(self.tmpdir.name, "alerts.json")
        self._env = mock.patch.dict(os.environ, {
            "X_HTML_ALERT_STATE_PATH": self.state_path,
            "PERSIST_STATE": "true",
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        fetcher_x_html._memory_alert_state.clear()
        self.addCleanup(fetcher_x_html._memory_alert_state.clear)

    def _health(self, detail="missing_markers", status="structure_suspected", fallback="nitter_ok"):
        return {
            "Emre Ozpeynirci": {
                "status": "ok", "count": 7, "detail": "", "attempts": 1, "instance": "nitter.kareem.one",
                "html": {
                    "status": status, "detail": detail, "handle": "@eozpeynirci",
                    "fallback": fallback,
                },
            },
        }

    def test_yapi_suphesi_telegram_uyarisi_gonderir(self):
        sent = []
        count = dispatch_structure_alerts(
            self._health(), send_func=lambda text: sent.append(text) or True, now_epoch=1000.0,
        )
        self.assertEqual(count, 1)
        self.assertEqual(len(sent), 1)
        message = sent[0]
        self.assertIn("@eozpeynirci", message)
        self.assertIn("html_structure_suspected", message)
        self.assertIn("missing_markers", message)
        self.assertIn("Nitter basarili (7 gonderi)", message)
        self.assertIn("timeline/JSON", message)

    def test_ayni_kaynak_ve_ayni_sorun_tekrar_gonderilmez(self):
        sent = []
        send = lambda text: sent.append(text) or True
        first = dispatch_structure_alerts(self._health(), send_func=send, now_epoch=1000.0)
        second = dispatch_structure_alerts(self._health(), send_func=send, now_epoch=2000.0)
        third = dispatch_structure_alerts(self._health(), send_func=send, now_epoch=1000.0 + 3599)
        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(third, 0)
        self.assertEqual(len(sent), 1)

    def test_bekleme_suresi_dolunca_tekrar_gonderilir(self):
        sent = []
        send = lambda text: sent.append(text) or True
        cooldown = fetcher_x_html._DEFAULT_ALERT_COOLDOWN_MINUTES * 60
        dispatch_structure_alerts(self._health(), send_func=send, now_epoch=1000.0)
        count = dispatch_structure_alerts(self._health(), send_func=send, now_epoch=1000.0 + cooldown + 1)
        self.assertEqual(count, 1)
        self.assertEqual(len(sent), 2)

    def test_farkli_sorun_ayri_uyari_gonderir(self):
        sent = []
        send = lambda text: sent.append(text) or True
        dispatch_structure_alerts(self._health(detail="missing_markers"), send_func=send, now_epoch=1000.0)
        count = dispatch_structure_alerts(self._health(detail="json_unparsable"), send_func=send, now_epoch=1000.0)
        self.assertEqual(count, 1)
        self.assertEqual(len(sent), 2)

    def test_ag_hatalari_uyari_uretmez(self):
        sent = []
        count = dispatch_structure_alerts(
            self._health(status="network_error", detail="http_403"),
            send_func=lambda text: sent.append(text) or True, now_epoch=1000.0,
        )
        self.assertEqual(count, 0)
        self.assertEqual(sent, [])

    def test_basarisiz_gonderim_isaretlenmez_yeniden_denener(self):
        sent = []
        # İlk deneme başarısız (Telegram yok/erişilemedi) → işaretlenmemeli.
        count1 = dispatch_structure_alerts(self._health(), send_func=lambda text: False, now_epoch=1000.0)
        count2 = dispatch_structure_alerts(self._health(), send_func=lambda text: sent.append(text) or True, now_epoch=1100.0)
        self.assertEqual(count1, 0)
        self.assertEqual(count2, 1)
        self.assertEqual(len(sent), 1)

    def test_uyari_metni_hassas_icerik_tasimaz(self):
        text = build_alert_text("Emre Ozpeynirci", "eozpeynirci", "missing_markers",
                                {"fallback": "nitter_ok"}, fallback_count=5)
        self.assertNotIn("<script", text.lower())
        self.assertNotIn("__initial_state__", text.lower())
        self.assertNotIn("window.", text.lower())

    def test_durum_dosyasi_kalici_yazilir(self):
        dispatch_structure_alerts(self._health(), send_func=lambda text: True, now_epoch=1000.0)
        self.assertTrue(os.path.exists(self.state_path))
        with open(self.state_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertIn("eozpeynirci|missing_markers", data["sent"])

    def test_kaynak_sagligi_olmadan_bisey_yapilmaz(self):
        self.assertEqual(dispatch_structure_alerts({}, send_func=lambda text: True), 0)
        self.assertEqual(dispatch_structure_alerts(None, send_func=lambda text: True), 0)


# ── 7. Orchestrator bağlantısı ───────────────────────────────────────────────

class OrchestratorBaglantiTestleri(unittest.TestCase):
    def test_fetch_sonrasinda_yapi_uyarisi_cagrilir(self):
        from core import orchestrator
        health = {"Kaynak1": {"html": {"status": "structure_suspected", "detail": "missing_markers"}}}
        stage = {"output": {"source_health": health}}
        with mock.patch.object(orchestrator, "get_stage", return_value=stage), \
             mock.patch("agents.fetcher_x_html.dispatch_structure_alerts") as dispatch:
            orchestrator._send_x_html_alerts()
        dispatch.assert_called_once_with(health)

    def test_saglik_alani_yoksa_cagri_yapilmaz(self):
        from core import orchestrator
        stage = {"output": {"source_health": {}}}
        with mock.patch.object(orchestrator, "get_stage", return_value=stage), \
             mock.patch("agents.fetcher_x_html.dispatch_structure_alerts") as dispatch:
            orchestrator._send_x_html_alerts()
        dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
