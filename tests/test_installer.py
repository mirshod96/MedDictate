"""Тесты логики современного установщика (вне Windows реестр и PowerShell пропускаются)."""
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dictation.installer import ops  # noqa: E402

sys.path.insert(0, str(ROOT / "packaging" / "windows"))
from make_payload import make_payload  # noqa: E402


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self._env = {k: os.environ.get(k) for k in ("APPDATA", "LOCALAPPDATA", "USERPROFILE")}
        os.environ.update(APPDATA=str(t / "Roaming"), LOCALAPPDATA=str(t / "Local"), USERPROFILE=str(t / "User"))
        app = t / "dist" / "MedDictate"
        (app / "_internal" / "dictation").mkdir(parents=True)
        (app / "MedDictate.exe").write_bytes(b"MZ" + os.urandom(2000))
        (app / "_internal" / "dictation" / "x.pyc").write_bytes(os.urandom(5000))
        (app / "_internal" / "big.dll").write_bytes(os.urandom(3_000_000))
        self.payload = make_payload(app, t / "build")
        self.target = ops.default_install_dir()

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_payload_meta(self):
        info = ops.read_payload_info(self.payload)
        self.assertEqual(info.files, 3)
        self.assertGreater(info.unpacked_bytes, 3_000_000)

    def test_install_progress_and_shortcuts(self):
        events = []
        exe = ops.install(self.payload, ops.InstallOptions(self.target), lambda *e: events.append(e))
        self.assertTrue(exe.exists())
        self.assertTrue((self.target / ops.MARKER).exists())
        self.assertTrue((self.target / "_internal" / "big.dll").exists())
        self.assertTrue((ops.start_menu_dir() / "MedDictate.lnk").exists())
        self.assertTrue((ops.desktop_dir() / "MedDictate.lnk").exists())
        steps = sorted({e[0] for e in events})
        self.assertEqual(steps, [0, 1, 2, 3])
        copy = [e[1] for e in events if e[0] == 1]
        self.assertEqual(copy, sorted(copy), "прогресс копирования не убывает")
        self.assertAlmostEqual(copy[-1], 1.0)

    def test_upgrade_removes_stale_files(self):
        ops.install(self.payload, ops.InstallOptions(self.target, desktop_shortcut=False))
        stale = self.target / "_internal" / "old_module.pyc"
        stale.write_bytes(b"old")
        ops.install(self.payload, ops.InstallOptions(self.target, desktop_shortcut=False))
        self.assertFalse(stale.exists(), "файлы старой версии должны удаляться")
        self.assertTrue((self.target / ops.APP_EXE).exists())

    def test_refuses_foreign_nonempty_folder_and_drive_root(self):
        foreign = Path(self.tmp.name) / "Documents"
        foreign.mkdir()
        (foreign / "thesis.docx").write_text("важно")
        with self.assertRaises(RuntimeError):
            ops.install(self.payload, ops.InstallOptions(foreign))
        self.assertTrue((foreign / "thesis.docx").exists(), "чужие файлы не тронуты")
        self.assertIsNotNone(ops.safe_target(Path(Path(self.tmp.name).anchor)))

    def test_rejects_path_traversal(self):
        evil = Path(self.tmp.name) / "evil.zip"
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("MedDictate.exe", b"MZ")
            z.writestr("../../escape.txt", b"x")
        with self.assertRaises(RuntimeError):
            ops.install(evil, ops.InstallOptions(self.target, desktop_shortcut=False, start_menu=False))
        self.assertFalse((Path(self.tmp.name) / "escape.txt").exists())

    def test_cancel(self):
        with self.assertRaises(RuntimeError):
            ops.install(self.payload, ops.InstallOptions(self.target), cancelled=lambda: True)

    def test_uninstall_keeps_user_data_unless_asked(self):
        ops.install(self.payload, ops.InstallOptions(self.target))
        data = ops.user_data_dir()
        (data / "models").mkdir(parents=True)
        ops.uninstall(self.target, remove_user_data=False)
        self.assertFalse(self.target.exists())
        self.assertFalse((ops.start_menu_dir() / "MedDictate.lnk").exists())
        self.assertTrue(data.exists(), "модели и словари остаются, если не выбрано удаление")
        ops.install(self.payload, ops.InstallOptions(self.target))
        ops.uninstall(self.target, remove_user_data=True)
        self.assertFalse(data.exists())


class SetupEntryTest(unittest.TestCase):
    def test_self_test_and_silent_install(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            app = t / "app"
            app.mkdir()
            (app / "MedDictate.exe").write_bytes(b"MZ")
            payload = make_payload(app, t / "p")
            env = dict(os.environ, APPDATA=str(t / "R"), LOCALAPPDATA=str(t / "L"), USERPROFILE=str(t / "U"),
                       QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT))
            entry = ROOT / "packaging" / "windows" / "setup_main.py"
            r = subprocess.run([sys.executable, str(entry), "--self-test", "--payload", str(payload),
                                "--out", str(t / "r.json")], env=env, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr.decode())
            self.assertTrue(json.loads((t / "r.json").read_text(encoding="utf-8"))["ok"])
            r = subprocess.run([sys.executable, str(entry), "--silent", "--no-launch", "--payload", str(payload)],
                               env=env, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr.decode())
            self.assertTrue((t / "L" / "Programs" / "MedDictate" / "MedDictate.exe").exists())


if __name__ == "__main__":
    unittest.main()
