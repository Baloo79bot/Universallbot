from __future__ import annotations

from pathlib import Path
from typing import Optional

ASSETS = Path(__file__).resolve().parent / "assets"
EXTENSIONS = (".gif", ".mp4", ".jpg", ".jpeg", ".png", ".webp")


def _find_asset(stem: str) -> Optional[Path]:
    for ext in EXTENSIONS:
        path = ASSETS / f"{stem}{ext}"
        if path.exists():
            return path
    return None


def load_birthday_gifs() -> dict[str, Optional[Path]]:
    return {
        "M": _find_asset("compleanno_m"),
        "F": _find_asset("compleanno_f"),
        "X": _find_asset("compleanno"),
    }


def gif_for_gender(gifs: dict[str, Optional[Path]], gender: Optional[str]) -> Optional[Path]:
    if gender in ("M", "F") and gifs.get(gender):
        return gifs[gender]
    return gifs.get("X") or gifs.get("M") or gifs.get("F")
