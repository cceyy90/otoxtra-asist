"""Occurrence-scoped automotive keyword recall regressions through real filter."""
import unittest

from agents.agent_fetcher import apply_keyword_filter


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
            "ÖTV zam kararı açıklandı",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.passes(text))

        for text in (
            "ÖTV oranı tütün ürünlerinde arttı",
            "Akaryakıt ÖTV zammı açıklandı",
            "Alkol ÖTV tarifesi güncellendi",
            "ÖTV düzenlemesi yürürlüğe girdi",
            "General law and regulation news",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.passes(text))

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
