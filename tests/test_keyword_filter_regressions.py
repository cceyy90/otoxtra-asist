"""Occurrence-scoped automotive keyword recall regressions through real filter."""
import unittest

from agents.agent_fetcher import _keyword_normalize, _matches_vehicle_otv, apply_keyword_filter
from core.helpers import _TR_MAP


class KeywordFilterRegressions(unittest.TestCase):
    def passes(self, title, summary=""):
        return bool(apply_keyword_filter([{
            "title": title,
            "summary": summary,
            "link": "https://example.invalid/keyword-test",
        }]))

    def test_battery_and_charging_recall_terms(self):
        for text in (
            "New battery chemistry expands range",
            "Yeni batarya teknolojisi tanıtıldı",
            "Araç pil kapasitesi güncellendi",
            "Charging network adds fast chargers",
            "Yeni şarj sistemi açıklandı",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

    def test_vehicle_software_and_in_car_ai_terms(self):
        for text in (
            "Vehicle software update reaches drivers",
            "Automotive software platform launches",
            "Car software adds a new feature",
            "Araç yazılım güncellemesi geldi",
            "Otomobil yazılımı yenilendi",
            "Otomotiv yazılım platformu açıklandı",
            "Software-defined vehicle architecture debuts",
            "Yazılım tanımlı araç teknolojisi tanıtıldı",
            "In-car AI assistant gets an update",
            "In-vehicle AI features expand",
            "Automotive AI system launches",
            "Vehicle AI platform announced",
            "Araç içi yapay zeka sistemi tanıtıldı",
            "Otomotiv yapay zeka çözümü açıklandı",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

    def test_fsd_requires_an_automotive_anchor_and_formula_requires_full_name(self):
        self.assertTrue(self.passes("Tesla FSD update reaches drivers"))
        self.assertTrue(self.passes("FSD software update for a Toyota vehicle"))
        self.assertFalse(self.passes("FSD support added to a desktop app"))
        self.assertFalse(self.passes("FSD system update for a desktop app"))
        self.assertFalse(self.passes("FSD battery technology for smartphones"))
        self.assertTrue(self.passes("Formula 1 team reveals its new car"))
        self.assertTrue(self.passes("Formula One driver wins the Grand Prix"))
        self.assertFalse(self.passes("F1 driver wins the Grand Prix"))

    def test_fsd_turkish_vehicle_inflections_reach_the_gate(self):
        # FSD araçlarında / araçlardaki gibi Türkçe çekimler keyword
        # filtresinden Gate'e ulaşmalı; yeni çekimler Gate'de de kanıttır.
        for text in (
            "FSD araçlarında sürüş özellikleri geliştirildi",
            "FSD araçlardaki özellikler güncellendi",
            "FSD araçtaki güncellemeler duyuruldu",
            "FSD aracından veri toplandı",
            "FSD aracıyla test edildi",
            "FSD araçları güncellendi",
            "FSD otomobillerde güncellendi",
            "FSD arabalarda güncellendi",
            "FSD otomobilleri için yeni özellik",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

        # Korumalar korunur: FSD + araç çekimi olmadan veya dozaj/mg
        # bağlamında paylaşıma izin verilmez.
        for text in (
            "FSD destek masaüstü uygulamasına eklendi",
            "FSD system update for a desktop app",
            "FSD battery technology for smartphones",
            "100 mg FSD supplement review",
            "FSD takviyesi 250 mg kapsül incelemesi",
            # "aracılığıyla" (vasıtasıyla) bir araç çekimi değildir.
            "FSD aracılığıyla yapılan destek duyuruldu",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

    def test_automotive_legislation_and_contextual_otv(self):
        for text in (
            "Automotive legislation changes this year",
            "Vehicle legislation draft was announced",
            "Automotive regulation enters force",
            "Vehicle regulation affects manufacturers",
            "Araç mevzuatı güncellendi",
            "Otomotiv mevzuatı değişti",
            "Araç düzenlemesi açıklandı",
            "Otomotiv düzenlemesi yürürlüğe girdi",
            "Araç ÖTV oranı değişti",
            "Otomobil ÖTV matrahı açıklandı",
            "Oto ÖTV indirimi duyuruldu",
            "ÖTV matrahı araç fiyatlarını düşürdü",
            "ÖTV zammı otomobil satışlarını etkiledi",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

        for text in (
            "ÖTV oranı tütün ürünlerinde arttı",
            "Akaryakıt ÖTV zammı açıklandı",
            "Alkol ÖTV tarifesi güncellendi",
            "ÖTV düzenlemesi yürürlüğe girdi",
            "General law and regulation news",
            # ÖTV matrahı/dilimi/indirimi/zammı tek başına otomotiv kanıtı değildir.
            "ÖTV zam kararı açıklandı",
            "ÖTV matrahı düzenlemesi yayımlandı",
            "ÖTV dilimi yeniden düzenlendi",
            "ÖTV indirimi duyuruldu",
            "Benzin ÖTV matrahı güncellendi",
            "Sigara ÖTV dilimi değişti",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

    def test_vehicle_otv_anchor_requires_a_vehicle_word(self):
        def vehicle_otv(text):
            return _matches_vehicle_otv(_keyword_normalize(text).translate(_TR_MAP))

        for text in (
            "Motorin ÖTV matrahı güncellendi",
            "Benzin ÖTV dilimi değişti",
            "Akaryakıt ÖTV zammı açıklandı",
            "Sigara ÖTV dilimi değişti",
            "Tütün ÖTV matrahı arttı",
            "Alkol ÖTV zammı yürürlükte",
            "ÖTV matrahı düzenlemesi yayımlandı",
        ):
            with self.subTest(text=text):
                self.assertFalse(vehicle_otv(text))

        for text in (
            "Araç ÖTV oranı değişti",
            "Otomobil ÖTV matrahı açıklandı",
            "ÖTV indirimi araç fiyatlarını düşürdü",
        ):
            with self.subTest(text=text):
                self.assertTrue(vehicle_otv(text))

    def test_motorin_fuel_news_is_not_an_automotive_include(self):
        # "motorin" (dizel) "motor" alt dizesini taşır; yakıt/ÖTV haberi
        # otomotiv akışına girmemeli.
        for text in (
            "Motorin ÖTV matrahı güncellendi",
            "Motorine ÖTV zammı geldi",
            "Motorin fiyatlarına ÖTV düzenlemesi",
            "Motorinin ÖTV dilimi değişti",
            "Motorin'in ÖTV'si arttı",
            "Motorin fiyatları bugün değişti",
            "Benzin ÖTV dilimi değişti",
            "Akaryakıt ÖTV zammı açıklandı",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

        # Özet metninde geçen "motorin" de tek başına otomotiv kanıtı değildir.
        self.assertFalse(self.passes(
            "ÖTV düzenlemesi", "Yeni düzenleme motorin ve benzini kapsıyor."
        ))

    def test_engine_motor_news_is_preserved(self):
        # Gerçek motor/otomobil motoru haberleri korunur; maskeleme yalnızca
        # "motorin" kelimesini kapsar.
        for text in (
            "Yeni motor teknolojisi tanıtıldı",
            "Motor arızası serviste giderildi",
            "Motor geliştirme çalışmaları sürüyor",
            "Otomobil motoru yenilendi",
            "1.6 motor seçeneği satışa sunuldu",
            "Turbo motor performansı arttı",
            "Motor sporları takvimi açıklandı",
            "Motor yağı değişimi önerileri",
            "Dizel motor üretimi arttı",
            "Elektrikli motor verimliliği gelişti",
            "Motorun gücü artırıldı",
            "Motorlar yeni standartlara uyumlu hale getirildi",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

        # Aynı metinde hem gerçek "motor" hem "motorin" varsa haber korunur.
        self.assertTrue(self.passes(
            "Yeni motor teknolojisi motorin tüketimini azaltıyor"
        ))

    def test_pil_matches_only_whole_battery_words(self):
        # "pil" alt dizesi pilav/pilot/piliç kelimelerini yakalamamalı.
        for text in (
            "Pilav tarifi ve püf noktaları",
            "Pilot eğitimi için yeni program",
            "Piliç eti fiyatları arttı",
            "Pilotluk sınavı açıklandı",
            "Pilavı nasıl yaparız",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

        # Gerçek pil ifadeleri kontrollü biçimde yakalanır.
        for text in (
            "Yeni pil teknolojisi tanıtıldı",
            "Araç pili kapasitesi güncellendi",
            "Elektrikli araçlarda piller yenilendi",
            "Pilleri daha uzun ömürlü yapan gelişme",
            "Pilin ısınma sorunu çözüldü",
            "Pillerin maliyeti düştü",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

    def test_mg_unit_is_not_brand_evidence_and_brand_context_is_kept(self):
        # mg = miligram; tek başına marka kanıtı değildir.
        for text in (
            "100 mg FSD supplement review",
            "Vitamin D 100 mg takviye değerlendirmesi",
            "FSD takviyesi 250 mg kapsül incelemesi",
            "500 mg 4 doz kullanım talimatı",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

        # Açık marka/model bağlamı korunur.
        for text in (
            "MG Motor yeni elektrikli modelini duyurdu",
            "MG4 Türkiye fiyat listesi açıklandı",
            "MG ZS yeni versiyon ile geldi",
            "MG HS satışa çıktı",
            "MG5 menzil testi tamamlandı",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

    def test_ram_1500_variants_are_occurrence_scoped(self):
        for text in ("RAM 1500 pickup pricing", "RAM-1500 pickup pricing", "RAM1500 pickup pricing"):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))
        self.assertTrue(self.passes("Toyota owners discuss Bayram travel plans"))
        self.assertFalse(self.passes("RAM 1500 pickup with 16 GB RAM memory"))
        self.assertFalse(self.passes("Toyota vehicle RAM memory upgrade"))
        self.assertFalse(self.passes("RAM memory benchmark for a desktop"))

    def test_lexus_rx_variants_and_independent_rx_exclusion(self):
        for text in (
            "Lexus RX gets an updated cabin",
            "Lexus RX 350h arrives this year",
            "Lexus RX350h arrives this year",
            "Lexus RX-350h arrives this year",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))
        self.assertFalse(self.passes("Lexus RX 350h owners compare a separate RX receiver"))

    def test_nvidia_drive_thor_occurrence_exceptions_are_exact(self):
        for text in (
            "NVIDIA DRIVE Thor powers the next vehicle platform",
            "NVIDIA DRIVE Thor GPU powers the vehicle system",
            "NVIDIA DRIVE Thor CPU powers the vehicle system",
            "NVIDIA DRIVE Thor yapay zeka çipi araçta kullanılıyor",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

        for text in (
            "NVIDIA GPU market update",
            "NVIDIA DRIVE Thor and a separate GPU update",
            "NVIDIA DRIVE Thor GPU and another GPU benchmark",
            "NVIDIA DRIVE Thor plus a separate NVIDIA announcement",
            "NVIDIA DRIVE Thor, GPU details follow",
            "NVIDIA DRIVE Thor uses an RTX graphics card",
            "NVIDIA DRIVE Thor data center announcement",
            "NVIDIA DRIVE Thor data-center announcement",
            "NVIDIA DRIVE Thor datacenter announcement",
            "NVIDIA DRIVE Thor plus a separate yapay zeka çipi",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

    def test_short_exclusion_word_boundaries_remain_intact(self):
        self.assertTrue(self.passes("Toyota Bayram campaign announced"))
        for term in ("RAM", "GPU", "CPU", "RTX", "RX"):
            with self.subTest(term=term):
                self.assertFalse(self.passes(f"Toyota vehicle {term} performance report"))


if __name__ == "__main__":
    unittest.main()
