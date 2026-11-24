"""
core/env_loader.py - Sunucuda ayarları ve anahtarları dosyadan okur.

Sıra (önce gelen kazanır, sistem ortam değişkenleri her zaman önceliklidir):
  1. Sistemde zaten tanımlı ortam değişkenleri
  2. .env              -> GİZLİ anahtarlar (repoya girmez, sadece sunucuda durur)
  3. config/runtime.env -> Gizli olmayan çalışma ayarları (repoda durur)
"""
import os
from pathlib import Path
from typing import List

_ROOT = Path(__file__).resolve().parent.parent


def _parse_line(line: str):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, _, value = line.partition("=")
    key = key.strip()
    if key.startswith("export "):
        key = key[len("export "):].strip()
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    elif " #" in value:
        value = value.split(" #", 1)[0].strip()
    if not key or not key.replace("_", "").isalnum():
        return None
    return key, value


def load_env_file(path: Path) -> List[str]:
    """Dosyadaki, henüz tanımlı olmayan değişkenleri ortama yükler. Yüklenen anahtarları döner."""
    loaded: List[str] = []
    try:
        if not path.is_file():
            return loaded
        for raw in path.read_text(encoding="utf-8").splitlines():
            parsed = _parse_line(raw)
            if not parsed:
                continue
            key, value = parsed
            if key not in os.environ:
                os.environ[key] = value
                loaded.append(key)
    except Exception:
        return loaded
    return loaded


def load_env() -> List[str]:
    """.env ve config/runtime.env dosyalarını yükler (tekrar çağrılması zararsızdır)."""
    loaded = load_env_file(_ROOT / ".env")
    loaded += load_env_file(_ROOT / "config" / "runtime.env")
    return loaded
