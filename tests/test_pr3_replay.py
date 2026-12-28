"""Offline A/B/C summary and evidence utility tests; no model calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from agents.scorer_contract import _format_articles_numbered, _normalize_scorer_title
from tools import pr3_scoring_replay as replay


class SummaryReplayTests(unittest.TestCase):
    def test_a_matches_runtime_150_b_and_c_are_offline_cleaned(self):
        title = "Leapmotor B03 21.900 euro: Türkiye’ye gelse kaç TL olur?"
        summary = ("Leapmotor B03, Fransa’da 21.900 eurodan siparişe açıldı. Aynı otomobil Türkiye’ye "
                   "gelse ne olurdu? Hesabımıza göre üretim Çin’de yapılırsa… " + title +
                   " yazısı ilk önce otomobilkolik üzerinde ortaya çıktı.")
        row = {"title": title, "summary": summary, "score": 73, "base_ai_score": 68,
               "freshness_bonus": 7, "trend_bonus": 1, "score_breakdown": {
                   "guncellik": 20, "etkilesim_potansiyeli": 19, "benzersizlik": 13,
                   "gundem_gucu": 14, "paylasilabilirlik": 7}}
        report = replay.prepare([row], prompt="offline prompt")
        self.assertEqual(report["variants"]["A"]["articles"][0]["summary"], summary[:147] + "...")
        self.assertEqual(report["variants"]["B"]["articles"][0]["summary"],
                         summary.split(title + " yazısı")[0].rstrip())
        self.assertEqual(report["variants"]["C"]["articles"][0]["summary"],
                         summary.split(title + " yazısı")[0].rstrip())
        self.assertTrue(report["details"][0]["cleaning_changed"])
        self.assertFalse(report["model_api_called"])
        self.assertIsNone(report["model_results"])
        self.assertEqual(report["historical"][0]["c_component_over_max"], ["guncellik"])
        self.assertEqual(report["historical"][0]["f2_status"], "unknown_missing_applied")

    def test_truncation_is_exact_for_150_and_300(self):
        for limit in (150, 300):
            self.assertEqual(replay.truncate_summary("x" * limit, limit), "x" * limit)
            self.assertEqual(replay.truncate_summary("x" * (limit + 1), limit), "x" * (limit - 3) + "...")
        self.assertEqual(replay.raw_summary({"summary": "  x  "}), "x")
        self.assertEqual(replay.raw_summary({}), "No summary")

    def test_cleaning_is_conservative_for_togg_and_html(self):
        self.assertEqual(replay.clean_summary("Togg gerçekleri Video", "Togg gerçekleri"),
                         "Togg gerçekleri Video")
        self.assertEqual(replay.clean_summary("<p>Bir &amp; iki</p><p>Üç</p>", "Başlık"), "Bir & iki Üç")

    def test_timestamp_groups_are_suspect_not_proof(self):
        stamp = "2026-12-24T20:25:01.285308+03:00"
        data = {"scored_records": [
            {"title": "Sahibinden", "title_id": "s", "source_id_hash": "source", "published": stamp,
             "fetched_at": "2026-12-24T17:30:45+00:00"},
            {"title": "AB", "title_id": "a", "source_id_hash": "source", "published": stamp,
             "fetched_at": "2026-12-24T17:30:45+00:00"},
        ], "current_cache_context": []}
        groups = replay._timestamp_groups(data)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["distinct_titles"], 2)
        self.assertTrue(groups[0]["suspected_now_iso"])
        self.assertIn("not proof", groups[0]["provenance"])

    def test_historical_porsche_is_not_recomputed_or_relabelled(self):
        row = {"title": "Porsche", "score": 83, "base_ai_score": 68, "freshness_bonus": 7,
               "trend_bonus": 1, "score_breakdown": {"guncellik": 20, "etkilesim_potansiyeli": 22,
               "benzersizlik": 17, "gundem_gucu": 16, "paylasilabilirlik": 8}}
        historical = replay._historical_row(row)
        self.assertEqual(historical["breakdown_sum"], 83)
        self.assertTrue(historical["score_matches_breakdown"])
        self.assertEqual(historical["base_plus_nominal_bonuses"], 76)
        self.assertFalse(historical["base_plus_nominal_matches_score"])
        self.assertEqual(historical["c_component_over_max"], ["guncellik", "etkilesim_potansiyeli"])

    def test_quality_examples_from_supplied_export_without_inventing_raw_values(self):
        # Exact summaries available in the supplied, normalized PR-3 export; not AI raw responses.
        nissan_x = (
            "Çin baskısı Japon otomotivinde ezberleri bozuyor... Toyota, Nissan’a ortak olabilir‼️ "
            "Kısa süre önce 14 Japon otomotiv üreticisinin Çin rekabetine karşı güçlerini birleştirme "
            "kararı aldığını paylaşmıştım. Şimdi çok daha büyük bir adım gündemde. [HANDLE] haberine "
            "göre Toyota ve Nissan, motor ve hibrit sistem tedarikinin yanı sıra sermaye ortaklığını da "
            "görüşüyor. Toyota’nın Nissan’a ortak olması masada. Honda da Nissan ile sermaye ortaklığını "
            "yeniden değerlendirebilir. Henüz kesinleşmiş bir anlaşma yok ama Japon otomotiv sanayisinde "
            "dengeler değişiyor. Çin rekabeti artık sadece otomobilleri değil, şirketlerin ortaklık "
            "yapılarını da şekillendiriyor."
        )
        cases = [
            ("Togg gerçekleri", "Togg gerçekleri Video", (21, 21, 21), 35, 42),
            ("Sahibinden: “İkinci el otomobilde fiyatlar kasım ayında yatay seyretti”",
             "Bahçeşehir Üniversitesi Ekonomik ve Toplumsal Araştırmalar Merkezi (BETAM) tarafından "
             "Sahibinden platformunda yayınlanan ilanlardan hareketle hazırlanan ve ikinci el otomobil "
             "piyasasının genel durumunu analiz eden “Otomobil Piyasası Görünümü” raporunun yenisi "
             "yayımlandı. Kasım ayı verilerine göre ortalama otomobil fiyatı 1 milyon 291 bin TL olarak "
             "gerçekleşti. Ortalama otomobil fiyatı bir önceki aya kıyasla yüzde 0,3, geçen yılın aynı "
             "ayına kıyasla ise yüzde 11,9 artış gösterdi. Enflasyondan arındırılmış (reel) ortalama "
             "otomobil fiyat endeksi 130 olarak gerçekleşirken; bir önceki aya kıyasla yüzde 0,8, geçen "
             "yılın aynı ayına kıyasla ise yüzde 14 geriledi. Genç araçlarda ortalama otomobil fiyatı "
             "2019 modellerde 1 milyon 421 bin TL, 2020 modellerde 1 milyon 650 bin TL, 2021 "
             "modellerde 1 milyon 689 bin TL, 2022 modellerde 1 milyon 840 bin TL, 2023 modellerde "
             "2 milyon 9 bin TL, 2024 modellerde ise 2 milyon 199 bin TL olarak gerçekleşti. Yıllık "
             "fiyat değişiminde en yüksek artış yüzde 7,5 il", (150, 150, 300), None, 48),
            ("Ariya yüzlü tek seferlik Nissan Z inanılmaz görünüyor!",
             "Bu garip tasarım, Nissan Otomobil Teknik Koleji öğrencilerine ait.", (66, 66, 66), 42, 47),
            (nissan_x, nissan_x, (150, 150, 300), None, 46),
            ("Leapmotor B03 21.900 euro: Türkiye’ye gelse kaç TL olur?",
             "Leapmotor B03, Fransa’da 21.900 eurodan siparişe açıldı. Aynı otomobil Türkiye’ye "
             "gelse ne olurdu? Hesabımıza göre üretim Çin’de yapılırsa… Leapmotor B03 21.900 euro: "
             "Türkiye’ye gelse kaç TL olur? yazısı ilk önce otomobilkolik üzerinde ortaya çıktı.",
             (150, 139, 139), 68, 73),
            ("Elektrikli Porsche Boxster 23 Şubat'ta tanıtılacak!",
             "400.000'den fazla benzinli örneğin ardından, elektrik hikayesi başlıyor.",
             (72, 72, 72), 68, 83),
            ("Ferrari, 80. yıl dönümü için yeni logosunu tanıttı!",
             "2027 yılı için büyük planları var.", (34, 34, 34), None, 67),
            ("Avrupa Birliği, “Made in EU” düzenlemesinde uzlaşıya varamadı",
             "CNBC-e tarafından aktarıldığı kadarıyla Avrupa Birliği’nin (AB) Avrupa’da üretilen "
             "otomobillere öncelik verilmesini amaçlayan “Made in EU” düzenlemesine ilişkin "
             "müzakerelerinde bir kez daha uzlaşma sağlanamadı. AB Daimi Temsilciler Komitesi’nin "
             "(COREPER I) bugün gerçekleştirdiği toplantıda 27 üye ülke arasındaki görüş ayrılıkları "
             "giderilemedi. Düzenlemeye ilişkin bir sonraki toplantının 13 Ocak 2027’de yapılması "
             "planlanırken, Türkiye’nin Made in EU’nun kapsamına alınması halen beklenmiyor. "
             "Avrupa Birliği, “Made in EU” düzenlemesinde uzlaşıya varamadı yazısı ilk olarak "
             "Teknoloji haberleri - LOG üzerinde yayınlandı.", (150, 150, 300), None, 59),
            ("Made in EU yol haritası güncelleniyor",
             "Bakanlık, OSD, TAYSAD ve OİB ile otomotivin 2027 yol haritasını değerlendirdi. "
             "Yol haritasında AB ile koordinasyon, haksız rekabete karşı tedbir ve yeni yatırım "
             "destekleri öne çıkıyor.", (150, 150, 184), None, 50),
        ]
        report = replay.prepare([{"title": title, "summary": summary, "score": score,
                                  "base_ai_score": base} for title, summary, _, base, score in cases],
                                prompt="offline")
        self.assertEqual(set(report["quality_examples"]),
                         {"Togg", "Sahibinden", "Nissan", "Leapmotor", "Porsche", "Ferrari", "AB-Made in EU"})
        self.assertEqual(len(report["quality_examples"]["Nissan"]), 2)
        for detail, historical, (title, summary, lengths, base, score) in zip(
                report["details"], report["historical"], cases):
            with self.subTest(title=title):
                self.assertEqual(detail["summaries"]["A"], replay.truncate_summary(summary, 150))
                self.assertEqual(tuple(detail["variant_lengths"].values()), lengths)
                self.assertEqual(historical["base_ai_score"], base)
                self.assertEqual(historical["score"], score)
                self.assertIsNone(historical["trend_bonus_applied"])
        self.assertEqual(sum(row["cleaning_changed"] for row in report["details"]), 2)
        self.assertNotIn("yazısı ilk", report["details"][4]["summaries"]["B"])
        self.assertNotIn("yazısı ilk", report["details"][7]["summaries"]["B"])
        self.assertEqual(report["details"][7]["cleaned_length"], 494)
        self.assertIn("yeni yatırım destekleri", report["details"][8]["summaries"]["C"])
        self.assertFalse(report["model_api_called"])

    def test_optional_offline_results_compare_only_paired_valid_rows(self):
        prepared = replay.prepare([{"title": "A", "summary": "x"}, {"title": "B", "summary": "y"}],
                                  prompt="offline")
        detail = {"guncellik": 10, "etkilesim_potansiyeli": 10, "benzersizlik": 10,
                  "gundem_gucu": 10, "paylasilabilirlik": 10}
        def row(index, title, score=50):
            components = dict(detail)
            components["guncellik"] += score - 50
            return {"request_id": f"pr3-{index:06d}", "sira": index, "baslik": title,
                    "puan": score, "detay": components}
        results = {"A": [row(1, "A"), row(2, "B")], "B": [row(1, "A", 51)], "C": [row(1, "A", 52)]}
        comparison = replay.compare_results(prepared, results)
        self.assertEqual(comparison["variants"]["A"]["valid"], 2)
        self.assertEqual(comparison["variants"]["B"]["invalid"], 1)
        self.assertEqual(comparison["paired_deltas"]["C-A"]["paired"], 1)
        self.assertEqual(comparison["paired_deltas"]["C-A"]["mean"], 2)
        self.assertFalse(comparison["model_api_called"])

    def test_batch_size_local_order_and_formatter_match_production(self):
        summary = "<p>" + "x" * 320 + "</p>"
        rows = [{"title": f"İSTANBUL IŞIK {i}", "summary": summary, "gate_request_id": f"gate-{i}"}
                for i in range(1, 18)]
        report = replay.prepare(rows, prompt="same scorer prompt")
        for key, variant in report["variants"].items():
            with self.subTest(variant=key):
                self.assertEqual(variant["batch_size"], 8)
                self.assertEqual(variant["batch_count"], 3)
                self.assertEqual([len(batch["articles"]) for batch in variant["batches"]], [8, 8, 1])
                self.assertEqual([[a["sira"] for a in batch["articles"]] for batch in variant["batches"]],
                                 [list(range(1, 9)), list(range(1, 9)), [1]])
                self.assertEqual([a["request_id"] for a in variant["articles"]], [f"gate-{i}" for i in range(1, 18)])
                self.assertEqual([a["global_index"] for a in variant["articles"]], list(range(1, 18)))
                for batch in variant["batches"]:
                    expected = "same scorer prompt\n\n" + _format_articles_numbered(batch["articles"], variant["limit"])
                    self.assertEqual(batch["model_input"], expected)
                    self.assertTrue(batch["model_input"].startswith("same scorer prompt\n\n1. request_id:"))
                self.assertEqual(variant["model_inputs"], [batch["model_input"] for batch in variant["batches"]])
                self.assertEqual(variant["model_input"], variant["model_inputs"])
                self.assertEqual(variant["model_input_text"], "\n\n".join(variant["model_inputs"]))
        self.assertEqual(report["variants"]["A"]["articles"][0]["summary"], summary[:147] + "...")
        self.assertEqual(report["variants"]["B"]["articles"][0]["summary"], "x" * 147 + "...")
        self.assertEqual(report["variants"]["C"]["articles"][0]["summary"], "x" * 297 + "...")
        self.assertEqual(_format_articles_numbered([{"gate_request_id": "x", "title": "A", "summary": summary}]),
                         '1. request_id: "x" | Baslik: A | Ozet: ' + summary[:147] + "...")

    def test_title_normalization_and_batch_local_validation_match_production(self):
        title = "İSTANBUL IŞIK  \t A\u0301"
        returned = "istanbul ışık á"
        self.assertEqual(_normalize_scorer_title(title), _normalize_scorer_title(returned))
        rows = [{"title": title if i == 9 else f"Toyota {i}", "summary": "x"} for i in range(1, 10)]
        prepared = replay.prepare(rows, prompt="offline")
        detail = {"guncellik": 10, "etkilesim_potansiyeli": 10, "benzersizlik": 10,
                  "gundem_gucu": 10, "paylasilabilirlik": 10}
        def row(index, baslik, order=None):
            return {"request_id": f"pr3-{index:06d}", "sira": order if order is not None else (index - 1) % 8 + 1,
                    "baslik": baslik, "puan": 50, "detay": detail}
        valid = [row(i, returned if i == 9 else f"Toyota {i}") for i in range(1, 10)]
        comparison = replay.compare_results(prepared, {key: valid for key in replay.VARIANTS})
        self.assertTrue(all(data["valid"] == 9 for data in comparison["variants"].values()))
        wrong_global = [row(i, returned if i == 9 else f"Toyota {i}", 9 if i == 9 else None) for i in range(1, 10)]
        comparison = replay.compare_results(prepared, {key: wrong_global for key in replay.VARIANTS})
        self.assertEqual(comparison["variants"]["A"]["invalid_rows"],
                         [{"request_id": "pr3-000009", "reason": "order_mismatch"}])
        duplicate_order = [row(i, returned if i == 9 else f"Toyota {i}", 1 if i == 2 else None) for i in range(1, 10)]
        comparison = replay.compare_results(prepared, {key: duplicate_order for key in replay.VARIANTS})
        self.assertEqual(comparison["variants"]["A"]["valid"], 7)
        self.assertEqual({entry["request_id"] for entry in comparison["variants"]["A"]["invalid_rows"]},
                         {"pr3-000001", "pr3-000002"})
        self.assertTrue(all(entry["reason"] == "order_conflict" for entry in comparison["variants"]["A"]["invalid_rows"] if entry["request_id"] == "pr3-000001"))
        nested = [valid[:8], valid[8:]]
        comparison = replay.compare_results(prepared, {key: nested for key in replay.VARIANTS})
        self.assertTrue(all(data["valid"] == 9 for data in comparison["variants"].values()))

    def test_cli_refuses_to_overwrite_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            output = Path(tmp) / "output.json"
            source.write_text(json.dumps([{"title": "A", "summary": "x"}]), encoding="utf-8")
            output.write_text("keep", encoding="utf-8")
            with mock.patch("sys.argv", ["pr3", "--input", str(source), "--output", str(output)]), \
                 mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as exc:
                    replay.main()
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(output.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
