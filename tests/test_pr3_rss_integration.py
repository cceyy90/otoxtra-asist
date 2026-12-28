"""Real RSS/Atom XML through fetch, cache, publisher time filter and scorer freshness."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

try:
    from netguard import no_network
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import no_network

import feedparser
from agents import agent_fetcher, scorer_engine
from core import news_cache, shadow_collector, shadow_metrics


FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
TURKEY_NOW = NOW.astimezone(timezone(timedelta(hours=3)))
RSS_URL = "https://fixture.example/rss.xml"
ATOM_URL = "https://fixture.example/atom.xml"
EXPECTED = {
    "rss/valid-rfc": "2026-12-25T07:30:00+00:00",
    "rss/valid-iso": "2026-12-25T11:15:00+00:00",
    "rss/missing": "",
    "rss/malformed": "",
    "rss/invalid-calendar": "",
    "rss/invalid-rfc": "",
    "rss/invalid-hour": "",
    "rss/old": "2026-12-24T18:00:00+00:00",
    "rss/trt": "2026-12-25T07:30:00+00:00",
    "rss/trt-priority": "2026-12-25T07:30:00+00:00",
    "atom/published-priority": "2026-12-25T07:00:00+00:00",
    "atom/invalid-published-valid-updated": "2026-12-25T09:30:00+00:00",
    "atom/updated-only": "2026-12-25T11:45:00+00:00",
    "atom/invalid-both": "",
    "atom/missing": "",
    "atom/future": "2026-12-25T14:00:00+00:00",
    "atom/naive": "2026-12-25T10:00:00+00:00",
    "atom/trt-priority": "2026-12-25T07:30:00+00:00",
    "atom/numeric-offset": "2026-12-25T07:30:00+00:00",
}


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def _key(url):
    return url.removeprefix("https://fixture.example/")


def _config(name):
    if name == "sources":
        return {"feeds": [
            {"name": "PR3 RSS", "url": RSS_URL, "priority": "medium", "language": "tr"},
            {"name": "PR3 Atom", "url": ATOM_URL, "priority": "medium", "language": "tr"},
        ]}
    if name == "settings":
        return {"news": {"max_articles_per_source": 25, "max_article_age_hours": 12,
                         "smart_cutoff_grace_minutes": 90},
                "posting": {"feed_fetch_delay_seconds": 0, "feed_fetch_delay_jitter_seconds": 0}}
    return {}


def _response(url, **kwargs):
    files = {RSS_URL: "pr3_rss_dates.xml", ATOM_URL: "pr3_atom_dates.xml"}
    if url not in files:
        raise AssertionError(f"unexpected network URL: {url}")
    return SimpleNamespace(content=(FIXTURES / files[url]).read_bytes())


class RssAtomDateIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cache = root / "news_cache.json"
        self.lock = root / ".calisiyor.lock"
        self.metrics = root / "shadow_metrics.json"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(no_network())
        self.stack.enter_context(mock.patch.dict(os.environ, {"NEWS_MAX_AGE_HOURS": "12",
                                                               "NEWS_SMART_CUTOFF_GRACE_MINUTES": "90"}))
        self.stack.enter_context(mock.patch.object(news_cache, "CACHE_FILE", str(self.cache)))
        self.stack.enter_context(mock.patch.object(news_cache, "_utc_now", return_value=NOW))
        self.stack.enter_context(mock.patch.object(shadow_collector, "LOCK_FILE", str(self.lock)))
        self.stack.enter_context(mock.patch.object(shadow_metrics, "METRICS_FILE", str(self.metrics)))
        self.stack.enter_context(mock.patch.object(shadow_metrics, "_utc_now", return_value=NOW))
        self.stack.enter_context(mock.patch.object(agent_fetcher, "load_config", side_effect=_config))
        self.stack.enter_context(mock.patch.object(agent_fetcher, "datetime", FixedDateTime))
        self.stack.enter_context(mock.patch.object(agent_fetcher, "_is_test_mode", return_value=False))
        self.stack.enter_context(mock.patch.object(agent_fetcher, "get_posted_news", return_value={
            "posts": [], "last_check_time": (NOW - timedelta(hours=24)).isoformat(),
        }))
        self.stack.enter_context(mock.patch("core.helpers.get_turkey_now", return_value=TURKEY_NOW))
        self.stack.enter_context(mock.patch.object(agent_fetcher, "_sleep_between_feeds"))
        self.request = self.stack.enter_context(mock.patch.object(agent_fetcher, "_request_with_retry", side_effect=_response))
        self.stack.enter_context(mock.patch.object(scorer_engine, "get_turkey_now", return_value=TURKEY_NOW))
        self.ai = self.stack.enter_context(mock.patch.object(scorer_engine, "ask_ai", side_effect=AssertionError("model/API forbidden")))

    def _collect(self):
        return shadow_collector.run_shadow_collect(articles_provider=agent_fetcher.fetch_all_feeds)

    def _scored(self, article):
        article = dict(article)
        article.update(gate_passed=True, gate_request_id=_key(article["link"]), score_valid=True,
                       base_ai_score=50, score=50, score_breakdown={
                           "guncellik": 5, "etkilesim_potansiyeli": 10, "benzersizlik": 15,
                           "gundem_gucu": 10, "paylasilabilirlik": 10,
                       })
        return article

    def test_real_xml_fetch_cache_publisher_time_and_scorer_freshness(self):
        rss = feedparser.parse((FIXTURES / "pr3_rss_dates.xml").read_bytes())
        atom = feedparser.parse((FIXTURES / "pr3_atom_dates.xml").read_bytes())
        self.assertFalse(rss.bozo)
        self.assertFalse(atom.bozo)
        self.assertEqual(len(rss.entries), 12)
        self.assertEqual(len(atom.entries), 11)
        self.assertEqual(rss.entries[4]["published_parsed"][:3], (2026, 3, 2))
        self.assertEqual(atom.entries[1]["published_parsed"][:3], (2026, 3, 2))
        self.assertEqual(atom.entries[3]["updated_parsed"][:3], (2027, 1, 1))
        self.assertEqual(rss.entries[9]["published_parsed"][:6], (2026, 12, 25, 10, 30, 0))
        self.assertEqual(atom.entries[7]["published_parsed"][:6], (2026, 12, 25, 10, 30, 0))
        self.assertEqual(atom.entries[8]["published_parsed"][:6], (2026, 12, 25, 7, 30, 0))

        result = self._collect()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["fetched"], 19)
        self.assertEqual(result["added"], 19)
        self.assertEqual(result["skipped_duplicate"], 0)
        self.assertEqual(result["pruned"], 0)
        self.assertEqual(result["total_cached"], 19)
        self.assertEqual(result["sources"], {"ok": 2, "error": 0, "no_entries": 0, "disabled": 0, "other": 0, "total": 2})
        self.assertEqual({name: (value["status"], value["count"]) for name, value in result["source_health"].items()},
                         {"PR3 RSS": ("ok", 10), "PR3 Atom": ("ok", 9)})
        self.assertEqual([call.args[0] for call in self.request.call_args_list], [RSS_URL, ATOM_URL])
        self.assertTrue(self.cache.exists())

        cached = news_cache.read_articles()
        self.assertEqual(len(cached), 19)
        cache_by_url = {_key(item["url"]): item for item in cached}
        self.assertEqual({key: item["published_at"] for key, item in cache_by_url.items()}, EXPECTED)
        self.assertTrue(all(item["fetched_at"] == NOW.isoformat() for item in cached))
        publisher_articles = [agent_fetcher._publisher_article_from_cache(item) for item in cached]
        self.assertEqual({_key(a["link"]): a["published"] for a in publisher_articles}, EXPECTED)

        passed = agent_fetcher.apply_time_filter(publisher_articles)
        passed_keys = {_key(a["link"]) for a in passed}
        self.assertEqual(passed_keys, set(EXPECTED) - {"rss/old"})
        self.assertIn("rss/missing", passed_keys)
        self.assertIn("rss/malformed", passed_keys)
        self.assertIn("atom/invalid-both", passed_keys)
        self.assertIn("atom/future", passed_keys)

        scored = [self._scored(article) for article in publisher_articles]
        scorer_engine.apply_freshness_bonus(scored)
        by_url = {_key(a["link"]): a for a in scored}
        for key in ("rss/missing", "rss/malformed", "rss/invalid-calendar", "rss/invalid-rfc",
                    "rss/invalid-hour", "atom/invalid-both", "atom/missing", "atom/future"):
            with self.subTest(key=key):
                self.assertEqual(by_url[key]["freshness_bonus"], 0)
                self.assertEqual(by_url[key]["freshness_bonus_applied"], 0)
                self.assertEqual(by_url[key]["score"], 50)
        for key in ("rss/valid-rfc", "rss/valid-iso", "rss/trt", "rss/trt-priority",
                    "atom/published-priority", "atom/invalid-published-valid-updated", "atom/updated-only",
                    "atom/naive", "atom/trt-priority", "atom/numeric-offset"):
            with self.subTest(key=key):
                self.assertEqual(by_url[key]["freshness_bonus"], 4)
                self.assertEqual(by_url[key]["freshness_bonus_applied"], 4)
                self.assertEqual(by_url[key]["score"], 54)
        self.assertEqual(by_url["rss/old"]["freshness_bonus"], -4)
        self.assertEqual(by_url["rss/old"]["score"], 46)
        self.assertTrue(all(a["score"] == sum(a["score_breakdown"].values()) for a in scored))
        self.ai.assert_not_called()

    def test_trt_and_numeric_offsets_match_utc_and_example_freshness(self):
        self._collect()
        cached = {_key(item["url"]): item for item in news_cache.read_articles()}
        keys = ("rss/trt", "rss/trt-priority", "atom/trt-priority", "atom/numeric-offset")
        for key in keys:
            with self.subTest(key=key):
                item = cached[key]
                article = agent_fetcher._publisher_article_from_cache(item)
                self.assertEqual(article["published"], EXPECTED[key])
                self.assertEqual(datetime.fromisoformat(article["published"]).astimezone(timezone.utc).isoformat(),
                                 "2026-12-25T07:30:00+00:00")
                for hour, minute, expected in ((7, 0, 0), (12, 0, 4), (13, 30, 1), (19, 30, -4)):
                    with self.subTest(hour=hour, minute=minute):
                        now = datetime(2026, 12, 25, hour, minute, tzinfo=timezone.utc)
                        with mock.patch.object(scorer_engine, "get_turkey_now", return_value=now):
                            scored = self._scored(article)
                            scorer_engine.apply_freshness_bonus([scored])
                        self.assertEqual(scored["freshness_bonus"], expected)
                        self.assertEqual(scored["freshness_bonus_applied"], expected)
                        self.assertEqual(scored["score"], 50 + expected)
        with mock.patch.object(scorer_engine, "get_turkey_now",
                               return_value=datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)):
            self.assertEqual(scorer_engine._calculate_freshness_bonus("2026-12-25T13:00:00Z"), 4)
        self.ai.assert_not_called()

    def test_empty_incoming_date_keeps_existing_valid_cache_and_other_old_items(self):
        legacy = {"title": "Legacy Toyota archive", "link": "https://fixture.example/legacy",
                  "published": "2026-12-25T08:00:00.123456+03:00", "summary": "Legacy archive text."}
        existing = {"title": "Volvo reports a safety update", "link": "https://fixture.example/rss/missing",
                    "published": "2026-12-25T08:00:00+00:00", "summary": "Existing valid publication."}
        news_cache.upsert_articles([legacy, existing])
        before = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
        result = self._collect()
        self.assertEqual(result["fetched"], 19)
        self.assertEqual(result["added"], 18)
        self.assertEqual(result["skipped_duplicate"], 1)
        self.assertEqual(result["merged"], 1)
        self.assertEqual(result["total_cached"], 20)
        after = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
        self.assertEqual(after["legacy"], before["legacy"])
        self.assertEqual(after["rss/missing"]["published_at"], existing["published"])
        self.assertEqual(after["rss/malformed"]["published_at"], "")
        self.assertEqual(after["atom/invalid-both"]["published_at"], "")
        self.ai.assert_not_called()

    def test_verified_published_replaces_wrong_cache_only_for_same_url_and_stays_stable(self):
        wrong = "2026-12-25T13:00:00+00:00"
        corrected = "2026-12-25T07:30:00+00:00"
        seeds = [
            {"title": "Lexus publishes a Turkey time priority update",
             "link": "https://fixture.example/rss/trt-priority", "published": wrong,
             "summary": "Lexus provides a publication and later update with explicit timezones.",
             "source_name": "PR3 RSS"},
            {"title": "Subaru publishes a Turkey time priority update",
             "link": "https://fixture.example/atom/trt-priority", "published": wrong,
             "summary": "Subaru provides a publication and later update with explicit timezones.",
             "source_name": "PR3 Atom"},
            {"title": "Legacy unrelated archive", "link": "https://fixture.example/legacy",
             "published": "2026-12-25T08:00:00+00:00", "summary": "Legacy remains unchanged.",
             "source_name": "Legacy"},
        ]
        news_cache.upsert_articles(seeds)
        before = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
        result = self._collect()
        self.assertEqual(result["merged"], 2)
        self.assertEqual(result["total_cached"], 20)
        after = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
        self.assertEqual(after["legacy"], before["legacy"])
        keys = ("rss/trt-priority", "atom/trt-priority")
        for key in keys:
            with self.subTest(key=key):
                self.assertEqual(after[key]["published_at"], corrected)
                self.assertEqual(after[key]["fetched_at"], NOW.isoformat())
                for field in ("title", "url", "source", "source_name", "summary", "text"):
                    self.assertEqual(after[key][field], before[key][field])

        for _ in range(2):
            result = self._collect()
            self.assertEqual(result["added"], 0)
            self.assertEqual(result["merged"], 19)
            repeated = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
            self.assertEqual(repeated["legacy"], before["legacy"])
            for key in keys:
                self.assertEqual(repeated[key]["published_at"], corrected)

        publisher_articles = [agent_fetcher._publisher_article_from_cache(after[key]) for key in keys]
        passed = agent_fetcher.apply_time_filter(publisher_articles)
        self.assertEqual([article["published"] for article in passed], [corrected, corrected])
        with mock.patch.object(scorer_engine, "get_turkey_now",
                               return_value=datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)):
            scored = [self._scored(article) for article in passed]
            scorer_engine.apply_freshness_bonus(scored)
        for article in scored:
            self.assertEqual(article["published"], corrected)
            self.assertEqual(article["freshness_bonus"], 1)
            self.assertEqual(article["freshness_bonus_applied"], 1)
            self.assertEqual(article["score"], 51)
        self.ai.assert_not_called()

    def test_missing_invalid_and_updated_fallback_do_not_replace_existing_valid_cache(self):
        old = "2026-12-25T08:00:00+00:00"
        keys = ("rss/missing", "rss/malformed", "rss/invalid-calendar",
                "atom/invalid-published-valid-updated", "atom/updated-only", "atom/invalid-both")
        news_cache.upsert_articles([
            {"title": f"Existing {key}", "link": f"https://fixture.example/{key}",
             "published": old, "summary": "Existing valid date."}
            for key in keys
        ])
        self._collect()
        cached = {_key(item["url"]): item for item in news_cache.read_articles()}
        for key in keys:
            with self.subTest(key=key):
                self.assertEqual(cached[key]["published_at"], old)

        fetched, _ = agent_fetcher.fetch_all_feeds()
        by_key = {_key(article["link"]): article for article in fetched}
        for key in keys:
            self.assertNotIn("published_at", by_key[key])
        for key in ("rss/missing", "rss/malformed", "rss/invalid-calendar", "atom/invalid-both"):
            self.assertEqual(by_key[key]["published"], "")
        self.assertEqual(by_key["atom/invalid-published-valid-updated"]["published"],
                         "2026-12-25T09:30:00+00:00")
        self.assertEqual(by_key["atom/updated-only"]["published"], "2026-12-25T11:45:00+00:00")
        self.ai.assert_not_called()

    def test_direct_merge_requires_explicit_verification_to_replace_existing_date(self):
        old = "2026-12-25T13:00:00+00:00"
        corrected = "2026-12-25T07:30:00+00:00"
        existing = {"published_at": old}
        incoming = {"published_at": corrected}
        self.assertEqual(news_cache.merge_item(existing, incoming)["published_at"], old)
        self.assertEqual(news_cache.merge_item(existing, incoming, published_at_verified=False)["published_at"], old)
        self.assertEqual(news_cache.merge_item(existing, incoming, published_at_verified=True)["published_at"], corrected)
        self.assertEqual(news_cache.merge_item({}, incoming)["published_at"], corrected)
        self.assertEqual(news_cache.merge_item(existing, {"published_at": "2026-12-25"},
                                                published_at_verified=True)["published_at"], old)
        self.assertEqual(news_cache.merge_item({}, {"published_at": "2026-12-25"},
                                                published_at_verified=True)["published_at"], "")
        self.assertEqual(news_cache.merge_item({}, {"published_at": "invalid"},
                                                published_at_verified=True)["published_at"], "")
        self.assertEqual(existing, {"published_at": old})
        self.assertEqual(incoming, {"published_at": corrected})

    def test_date_only_values_cannot_seed_cache_or_publication_evidence(self):
        values = ("2026-12-25", "20261225", "2026-12-25Z", "2026-12-25+03:00",
                  "2026-W52-5", "2026-359", "2026-12", "2026", "2026-12-25T")
        valid = "2026-12-25T07:30:00+00:00"
        for index, value in enumerate(values):
            with self.subTest(value=value):
                self.assertEqual(news_cache._verified_published_at({"published_at": value}), "")
                for flag in (None, False, True):
                    kwargs = {} if flag is None else {"published_at_verified": flag}
                    self.assertEqual(news_cache.merge_item({}, {"published_at": value}, **kwargs)["published_at"], "")
                    self.assertEqual(news_cache.merge_item({"published_at": valid}, {"published_at": value},
                                                           **kwargs)["published_at"], valid)
                for alias in ("published_at", "published"):
                    url = f"https://fixture.example/date-only/{index}/{alias}"
                    news_cache.upsert_articles([{"title": f"Date only {index} {alias}", "link": url, alias: value}])
                    record = next(item for item in news_cache.read_articles() if item["url"] == url)
                    self.assertEqual(record["published_at"], "")
                    self.assertEqual(record["fetched_at"], NOW.isoformat())
                    self.assertEqual(agent_fetcher._publisher_article_from_cache(record)["published"], "")
        self.assertEqual(news_cache.merge_item({"published_at": "2026-12-25"},
                                               {"published_at": valid})["published_at"], valid)
        self.ai.assert_not_called()

    def test_date_only_aliases_cannot_overwrite_valid_cache_and_later_time_can_fill(self):
        valid = "2026-12-25T07:30:00+00:00"
        for index, alias in enumerate(("published_at", "published")):
            url = f"https://fixture.example/date-only-existing/{index}"
            with self.subTest(alias=alias):
                news_cache.upsert_articles([{"title": f"Existing {alias}", "link": url, "published_at": valid}])
                news_cache.upsert_articles([{"title": f"Existing {alias}", "link": url, alias: "20261225"}])
                record = next(item for item in news_cache.read_articles() if item["url"] == url)
                self.assertEqual(record["published_at"], valid)
                self.assertEqual(agent_fetcher._publisher_article_from_cache(record)["published"], valid)

        url = "https://fixture.example/date-only-then-valid"
        news_cache.upsert_articles([{"title": "Later timestamp", "link": url, "published": "2026-12-25"}])
        self.assertEqual(next(item for item in news_cache.read_articles() if item["url"] == url)["published_at"], "")
        news_cache.upsert_articles([{"title": "Later timestamp", "link": url,
                                     "published_at": "2026-12-25T10:30:00+03:00"}])
        record = next(item for item in news_cache.read_articles() if item["url"] == url)
        self.assertEqual(record["published_at"], valid)
        self.assertEqual(agent_fetcher._publisher_article_from_cache(record)["published"], valid)
        self.ai.assert_not_called()

    def test_cache_existing_alias_is_authoritative_only_when_explicit_and_valid(self):
        url = "https://fixture.example/direct"
        other = "https://fixture.example/other"
        wrong = "2026-12-25T13:00:00+00:00"
        corrected = "2026-12-25T07:30:00+00:00"
        news_cache.upsert_articles([
            {"title": "Direct", "link": url, "published": wrong},
            {"title": "Other", "link": other, "published": "2026-12-25T08:00:00+00:00"},
        ])
        before = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
        news_cache.upsert_articles([{"title": "Direct", "link": url,
                                     "published": "2026-12-25T09:00:00+00:00"}])
        self.assertEqual(news_cache.read_articles()[0]["published_at"], wrong)
        news_cache.upsert_articles([{"title": "Direct", "link": url,
                                     "published": "2026-12-25T09:00:00+00:00",
                                     "published_at": "2026-12-25T10:30:00+03:00"}])
        self.assertEqual(news_cache.read_articles()[0]["published_at"], corrected)
        news_cache.upsert_articles([{"title": "Direct", "link": url,
                                     "published": "2026-12-25T14:00:00+00:00",
                                     "published_at": "2026-02-30T10:20:00Z"}])
        self.assertEqual(news_cache.read_articles()[0]["published_at"], corrected)
        news_cache.upsert_articles([{"title": "Direct", "link": url,
                                     "published": "2026-12-25T14:00:00+00:00",
                                     "published_at": "2026-12-25"}])
        self.assertEqual(news_cache.read_articles()[0]["published_at"], corrected)
        news_cache.upsert_articles([{"title": "Direct", "link": url,
                                     "published_at": "2026-12-25T07:30:00Z"}])
        after = {_key(item["url"]): dict(item) for item in news_cache.read_articles()}
        self.assertEqual(after["direct"]["published_at"], corrected)
        self.assertEqual(after["other"], before["other"])
        self.assertNotIn("published_date_source", news_cache.ITEM_FIELDS)
        self.ai.assert_not_called()


if __name__ == "__main__":
    unittest.main()
