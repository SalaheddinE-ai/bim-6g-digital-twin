# ADR-002: CPU-first radio backend, GPU optional

Status: accepted. Context: on the target WSL2 machine CUDA initialises but OptiX is missing, so
Sionna RT scene loading fails on the CUDA variant, while LLVM works.
Decision: `radio.backend: auto|cuda|llvm`; `auto` probes CUDA with a real tiny simulation in a
subprocess and falls back to LLVM. GPU tests are marked `gpu` and report BLOCKED when unusable.
Consequences: development is never blocked by the GPU path. Revisit at M05 if CPU is too slow.

## Addendum (M05, 2026-12-01): enabling OptiX on WSL2

The Windows driver projects CUDA (`/usr/lib/wsl/lib`) but not the OptiX user-space library into WSL2.
`scripts/setup_optix_wsl.sh <NVIDIA-Linux-x86_64-<ver>.run>` extracts (does not install) `libnvoptix`,
`libnvidia-rtcore`, `libnvidia-gpucomp` and `nvoptix.bin` from a Linux driver package of the same branch into
`~/.local/share/bim6g/optix-wsl/<ver>/`, and hooks `DRJIT_LIBOPTIX_PATH` + `LD_LIBRARY_PATH` into
`.venv/bin/activate`. Nothing in Windows is modified (unlike the Mitsuba guide, which copies into
`C:\Windows\System32\lxss\lib`); `libcuda`/`libnvidia-ptxjitcompiler` are deliberately NOT replaced.
Undo: `--uninstall`. Verification: the existing CUDA probe; `scripts/check_gpu.py`; `scripts/compare_backends.py`
(same simulation on LLVM and CUDA). `auto` keeps falling back to LLVM if OptiX still fails. Unofficial NVIDIA path:
WSL2 OptiX timings are not representative.
