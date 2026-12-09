"""Генерирует version_info.txt (ресурс версии для свойств MedDictate.exe в Проводнике).

    python packaging/windows/make_version_info.py 1.0.0
"""
import sys
from pathlib import Path

version = sys.argv[1] if len(sys.argv) > 1 else "1.0.0"
nums = (version.split(".") + ["0", "0", "0", "0"])[:4]
tup = ", ".join(str(int("".join(c for c in n if c.isdigit()) or 0)) for n in nums)

TEMPLATE = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({tup}), prodvers=({tup}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('041904B0', [
      StringStruct('CompanyName', 'MedDictate'),
      StringStruct('FileDescription', 'MedDictate — медицинская голосовая диктовка'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'MedDictate'),
      StringStruct('OriginalFilename', 'MedDictate.exe'),
      StringStruct('ProductName', 'MedDictate'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [0x0419, 1200])])
  ]
)
"""
out = Path(__file__).with_name("version_info.txt")
out.write_text(TEMPLATE, encoding="utf-8")
print("version_info.txt:", version)
