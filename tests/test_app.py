"""Тесты «обвязки» приложения: папки пользователя, менеджер моделей, хоткеи из настроек."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class TestUserFilesAndModels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["MEDDICTATE_HOME"] = self.tmp.name

    def tearDown(self):
        os.environ.pop("MEDDICTATE_HOME", None)
        self.tmp.cleanup()

    def test_first_run_copies_defaults_once(self):
        from dictation import paths
        cfg_path = paths.ensure_user_files()
        self.assertTrue((paths.user_dir() / "data" / "macros.json").exists())
        cfg_path.write_text(cfg_path.read_text(encoding="utf-8").replace('"Терапия"', '"Терапия"'), encoding="utf-8")
        marker = cfg_path.stat().st_mtime_ns
        paths.ensure_user_files()                       # повторный запуск не перезаписывает
        self.assertEqual(marker, cfg_path.stat().st_mtime_ns)

    def test_model_install_detection_and_activation(self):
        from dictation import model_manager, paths
        from dictation.config import AppConfig
        cfg_path = paths.ensure_user_files()
        cfg = AppConfig.load(cfg_path)
        self.assertFalse(model_manager.is_installed(cfg))
        info = model_manager.CATALOG[cfg.stt.resolved_backend()][0]
        dest = model_manager.model_path(cfg, info)
        dest.mkdir(parents=True)
        (dest / "config.json").write_text("{}")
        (dest / ("weights.safetensors" if cfg.stt.resolved_backend() == "mlx" else "model.bin")).write_bytes(b"x")
        model_manager.activate_model(cfg_path, cfg, info)
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertTrue(raw["stt"]["offline_mode"])
        cfg2 = AppConfig.load(cfg_path)
        self.assertTrue(model_manager.is_installed(cfg2))
        self.assertIn(info, model_manager.installed_models(cfg2))
        # фабрика движка видит локальную папку относительно папки пользователя
        from dataclasses import replace
        local = cfg2.resolve(model_manager.configured_model_ref(cfg2))
        self.assertTrue(local.is_dir())
        self.assertTrue(Path(replace(cfg2.stt).model if cfg2.stt.resolved_backend() != "mlx" else cfg2.stt.mlx_model))


class TestHotkeyCapture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_combo_from_sequence(self):
        from PyQt6.QtGui import QKeySequence
        from dictation.ui.settings_dialog import combo_from_sequence
        self.assertEqual(combo_from_sequence(QKeySequence("F9")), "f9")
        self.assertEqual(combo_from_sequence(QKeySequence("Alt+Space")), "alt+space")
        expected = "cmd+shift+d" if sys.platform == "darwin" else "ctrl+shift+d"
        self.assertEqual(combo_from_sequence(QKeySequence("Ctrl+Shift+D")), expected)
        self.assertIsNone(combo_from_sequence(QKeySequence()))

    def test_mac_combo_validation(self):
        from dictation.platforms.macos import parse_combo
        for combo in ("alt+space", "cmd+shift+d", "f13", "ctrl+alt+return"):
            parse_combo(combo)
        with self.assertRaises(ValueError):
            parse_combo("alt+шифт")


if __name__ == "__main__":
    unittest.main()
