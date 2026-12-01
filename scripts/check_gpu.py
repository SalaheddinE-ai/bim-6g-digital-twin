#!/usr/bin/env python
"""GPU / OptiX diagnostics for Sionna RT on WSL2.

  python scripts/check_gpu.py            # environment checks + real probes (CUDA, LLVM)
  python scripts/check_gpu.py --no-probe # environment checks only

Prints PASS / FAIL / BLOCKED / INFO per item; never modifies anything.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _row(status: str, name: str, detail: str = "") -> None:
    print(f"{status:8s} {name:<34s} {detail}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-probe", action="store_true")
    args = ap.parse_args(argv)

    try:
        wsl = "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        wsl = False
    _row("INFO", "WSL2", str(wsl))

    smi = shutil.which("nvidia-smi")
    if smi:
        out = subprocess.run(
            [smi, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
        )
        _row(
            "PASS" if out.returncode == 0 else "FAIL",
            "nvidia-smi",
            out.stdout.strip() or out.stderr.strip(),
        )
    else:
        _row("BLOCKED", "nvidia-smi", "not found (no NVIDIA driver visible)")

    for lib in ("libcuda.so.1",):
        try:
            ctypes.CDLL(lib)
            _row("PASS", f"load {lib}")
        except OSError as exc:
            _row("FAIL", f"load {lib}", str(exc))

    path = os.environ.get("DRJIT_LIBOPTIX_PATH")
    _row("INFO", "DRJIT_LIBOPTIX_PATH", path or "(not set - run scripts/setup_optix_wsl.sh)")
    target = path or "libnvoptix.so.1"
    try:
        ctypes.CDLL(target)
        _row("PASS", "load libnvoptix", target)
    except OSError as exc:
        _row("BLOCKED", "load libnvoptix", str(exc).splitlines()[0])
    if path:
        binf = Path(path).parent / "nvoptix.bin"
        _row("PASS" if binf.is_file() else "FAIL", "nvoptix.bin next to libnvoptix", str(binf))

    if args.no_probe:
        return 0
    from modules.radio.probe import probe_backend

    for kind, missing in (("cuda", "BLOCKED"), ("llvm", "FAIL")):
        r = probe_backend(kind)
        _row(
            "PASS" if r.ok else missing,
            f"Sionna RT probe ({kind})",
            f"{r.seconds:.1f}s {r.detail[:150]}",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
