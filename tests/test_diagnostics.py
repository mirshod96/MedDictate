"""Подбор модели под компьютер."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dictation import diagnostics as d  # noqa: E402
from dictation.model_manager import CATALOG  # noqa: E402

FW, MLX = CATALOG["faster-whisper"], CATALOG["mlx"]


def info(**kw):
    base = dict(cpu_name="CPU", threads=8, ram_gb=16, free_disk_gb=100, gflops=300)
    base.update(kw)
    return d.SystemInfo(**base)


class TestRecommend(unittest.TestCase):
    def test_weak_office_pc_gets_small_and_warning(self):
        r = d.recommend(info(threads=4, ram_gb=8, gflops=40), "faster-whisper", FW)
        self.assertEqual(r.title, "Small")
        self.assertEqual(r.mode, "instant")

    def test_mid_pc_gets_small(self):
        r = d.recommend(info(threads=4, ram_gb=8, gflops=110), "faster-whisper", FW)
        self.assertEqual(r.title, "Small")
        self.assertLessEqual(r.rtf, 0.5)

    def test_strong_cpu_gets_turbo(self):
        r = d.recommend(info(threads=16, ram_gb=32, gflops=400), "faster-whisper", FW)
        self.assertEqual(r.title, "Large-v3 Turbo")
        self.assertEqual(r.mode, "hybrid")

    def test_low_ram_avoids_big_models(self):
        r = d.recommend(info(threads=16, ram_gb=3, gflops=600), "faster-whisper", FW)
        self.assertEqual(r.title, "Small")

    def test_nvidia_without_cuda_warns_to_install_cuda_variant(self):
        r = d.recommend(info(nvidia_present=True, gpu_name="GeForce RTX 3060", gpu_vram_gb=12, gflops=150),
                        "faster-whisper", FW)
        self.assertTrue(any("-cuda" in w for w in r.warnings))

    def test_nvidia_with_cuda(self):
        r = d.recommend(info(nvidia_present=True, cuda_usable=True, gpu_name="RTX 3060", gpu_vram_gb=12),
                        "faster-whisper", FW)
        self.assertEqual(r.title, "Large-v3")
        self.assertEqual(r.mode, "hybrid")
        r4 = d.recommend(info(nvidia_present=True, cuda_usable=True, gpu_name="GTX 1650", gpu_vram_gb=4),
                         "faster-whisper", FW)
        self.assertEqual(r4.title, "Large-v3 Turbo")

    def test_mac(self):
        self.assertEqual(d.recommend(info(apple_silicon=True, ram_gb=16), "mlx", MLX).title, "Large-v3 Turbo")
        self.assertEqual(d.recommend(info(apple_silicon=True, ram_gb=8), "mlx", MLX).title, "Large-v3 Turbo (4-bit)")

    def test_large_vosk_only_with_enough_ram(self):
        self.assertFalse(d.recommend(info(ram_gb=8), "faster-whisper", FW).vosk_large)
        self.assertTrue(d.recommend(info(ram_gb=16), "faster-whisper", FW).vosk_large)

    def test_recommended_model_exists_in_catalog(self):
        for backend, cat in CATALOG.items():
            for g in (20, 100, 300, 800):
                for ram in (4, 8, 16):
                    r = d.recommend(info(gflops=g, ram_gb=ram, apple_silicon=backend == "mlx"), backend, cat)
                    self.assertIn(r.repo, {m.repo for m in cat})

    def test_real_machine_probe(self):
        i = d.collect(None)
        self.assertGreater(i.threads, 0)
        self.assertGreater(i.gflops, 0)
        self.assertTrue(i.cpu_name)


if __name__ == "__main__":
    unittest.main()
