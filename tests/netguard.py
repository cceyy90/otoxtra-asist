"""Testler icin paylasilan izolasyon yardimcilari.

unittest discovery (start dir = tests/, sys.path'te tests/ var) ve
`python -m unittest tests.test_x` (kok) cagrimlarinda calisacak sekilde
kullanimi test dosyalarindadir: once `from netguard import ...`, yoksa
tests/ dizinini sys.path'e ekleyip tekrar dener.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

# Alt surecler (python/git/pip) icin: soket katmaninda kesin engel.
# Import sirasinda asla hata firlatmaz; yalniz soket cagrilari patlar.
_SITECUSTOMIZE = """\
try:
    import socket

    def _blocked(*args, **kwargs):
        raise RuntimeError("no-network guard (otoxtra test): DNS/HTTP engellendi")

    socket.getaddrinfo = _blocked
    socket.create_connection = _blocked
    try:
        socket.socket.connect = _blocked
        socket.socket.connect_ex = _blocked
    except Exception:
        pass
except Exception:
    pass
"""

_BLOCKED_MESSAGE = "Ag izolasyonu: gercek DNS/HTTP istegi denendi"


@contextlib.contextmanager
def no_network():
    """Bu testim gercek DNS/HTTP cikisini engeller (ebeveyn + alt surecler).

    - Ebeveyn surec: soket katmani patch'lenir (AssertionError).
    - Cocuk surecler: PYTHONPATH uzerinden sitecustomize enjekte edilir;
      python cocuklari soket cagrisi yapamaz. PYTHONPATH cikista eski
      haline getirilir.
    """
    def _blocked(*args, **kwargs):
        raise AssertionError(_BLOCKED_MESSAGE)

    guard_dir = tempfile.mkdtemp(prefix="otx-no-network-")
    Path(guard_dir, "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    old_pythonpath = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = guard_dir + (os.pathsep + old_pythonpath if old_pythonpath else "")
    try:
        with patch("socket.getaddrinfo", side_effect=_blocked), \
             patch("socket.create_connection", side_effect=_blocked), \
             patch("socket.socket.connect", side_effect=_blocked), \
             patch("socket.socket.connect_ex", side_effect=_blocked):
            yield
    finally:
        if old_pythonpath is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = old_pythonpath
        shutil.rmtree(guard_dir, ignore_errors=True)


FORBIDDEN_IMPORTS = (
    "core.orchestrator",
    "core.runner",
    "core.ai_client",
    "agents.agent_publisher",
    "agents.agent_writer",
    "agents.agent_scorer",
    "agents.scorer_engine",
    "platforms.telegram",
    "platforms.facebook",
    "platforms.instagram",
    "platforms.threads",
)


def _resolve_absolute(name: str, package: str | None) -> str:
    if not name.startswith("."):
        return name
    if not package:
        return name.lstrip(".")
    level = len(name) - len(name.lstrip("."))
    parts = package.split(".")
    base = parts[: len(parts) - (level - 1)] if level > 1 else parts
    rest = name.lstrip(".")
    return ".".join(base + ([rest] if rest else []))


def _check_targets(full: str, extra: list[str], forbidden) -> None:
    targets = ([full] if full else []) + [f"{full}.{item}" for item in extra]
    for target in targets:
        for blocked in forbidden:
            if target == blocked or target.startswith(blocked + "."):
                raise AssertionError(
                    f"Izolasyon: yasakli modul import denemesi: {target} "
                    f"(blok: {blocked})"
                )


@contextlib.contextmanager
def forbid_imports(forbidden=FORBIDDEN_IMPORTS):
    """Yasakli modul import denemelerini dogrudan izler.

    `builtins.__import__` (import/from-import) ve `importlib.import_module`
    (tembel/yukleyiciler) uzerinden yakalar. Modul onceden yuklenmis olsa
    bile calisma ani import denemesi AssertionError ile duser.
    """
    import builtins
    import importlib

    real_import = builtins.__import__
    real_import_module = importlib.import_module

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            package = (globals or {}).get("__package__") or (globals or {}).get("__name__") or ""
            full = _resolve_absolute("." * level + name, package)
        else:
            full = name or ""
        _check_targets(full, [item for item in (fromlist or ()) if item != "*"], forbidden)
        return real_import(name, globals, locals, fromlist, level)

    def guarded_import_module(name, package=None):
        full = _resolve_absolute(name, package)
        _check_targets(full, [], forbidden)
        return real_import_module(name, package)

    with patch.object(builtins, "__import__", guarded_import), \
         patch.object(importlib, "import_module", guarded_import_module):
        yield
