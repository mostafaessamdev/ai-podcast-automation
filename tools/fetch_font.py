"""tools/fetch_font.py - ينزّل خط Cairo العربي (رخصة OFL، مجاني للاستخدام التجاري)
اللي الترجمة المحروقة بتستخدمه.

    python tools/fetch_font.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import util  # noqa: E402

FONT_URL = "https://raw.githubusercontent.com/google/fonts/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf"
LICENSE_URL = "https://raw.githubusercontent.com/google/fonts/main/ofl/cairo/OFL.txt"


def main() -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_dir = os.path.join(here, "assets", "fonts")
    os.makedirs(out_dir, exist_ok=True)
    font = os.path.join(out_dir, "Cairo-Variable.ttf")
    if os.path.exists(font) and os.path.getsize(font) > 100000:
        print(f"[OK] الخط موجود بالفعل: {font}")
        return 0
    import requests

    for url, dest in ((FONT_URL, font), (LICENSE_URL, os.path.join(out_dir, "OFL.txt"))):
        print(f"بننزّل {os.path.basename(dest)} ...")
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        with open(dest, "wb") as f:
            f.write(r.content)
    print(f"[OK] تم: {font} ({os.path.getsize(font) // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
