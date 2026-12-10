"""Упаковывает собранное приложение (dist/MedDictate) в payload.zip для современного установщика.

    python packaging/windows/make_payload.py dist/MedDictate build/payload [--variant cuda]
"""
import argparse
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def make_payload(app_dir: Path, out_dir: Path, variant: str = "") -> Path:
    app_dir, out_dir = Path(app_dir), Path(out_dir)
    if not (app_dir / "MedDictate.exe").exists() and not (app_dir / "MedDictate").exists():
        raise SystemExit(f"В {app_dir} нет MedDictate.exe — сначала соберите приложение")
    version = re.search(r'__version__ = "([^"]+)"',
                        (ROOT / "dictation" / "__init__.py").read_text(encoding="utf-8")).group(1)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = out_dir / "payload.zip"
    files, size = 0, 0
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(app_dir.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(app_dir).as_posix())
                files += 1
                size += f.stat().st_size
    meta = {"version": version, "files": files, "unpacked_bytes": size, "variant": variant}
    payload.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"payload.zip: {files} файлов, {size / 1e9:.2f} ГБ → {payload.stat().st_size / 1e9:.2f} ГБ")
    return payload


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("app_dir")
    ap.add_argument("out_dir")
    ap.add_argument("--variant", default="")
    a = ap.parse_args()
    make_payload(Path(a.app_dir), Path(a.out_dir), a.variant)
