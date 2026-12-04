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

## Addendum 2 (2026-12-02): GPU verified - BLOCKED -> PASS

Measured on the user's machine (2026-12-02): RTX 4060 Laptop, Windows driver 617.42, WSL user-mode driver
615.78.05, OptiX libraries from Linux package 615.78.08 (closest public release of the same 615.78 line).
The version to match is the WSL user-mode driver printed in the `NVIDIA-SMI x.y.z` header, NOT the Windows driver
number; `setup_optix_wsl.sh` now reads it and checks the package is on the same major.minor line.

| Check | Result |
|---|---|
| `setup_optix_wsl.sh` probe | PASS (`cuda_ad_mono_polarized`, path_gain [1, 20, 20]) |
| `check_gpu.py` | all PASS: libcuda, libnvoptix, nvoptix.bin, probe cuda 3.1 s, probe llvm 2.1 s |
| `tests/integration/test_sionna_probe.py` | 2 passed (llvm + cuda) - the former BLOCKED skip now runs |
| `validate_radio_model.py --backend cuda` (1e7 rays) | Friis median -0.003 dB, max 0.006 dB; calibrated wall vs P.2040: concrete 24.689/24.683, plasterboard 4.560/4.573, wood 1.324/1.320, glass 2.868/2.887 dB (same as LLVM within 0.001 dB) |
| `compare_backends.py` (reference scene, depth 16, 1e8 rays x 5 seeds) | signal mask agreement 1.0 (6480/6480); abs diff median 0.002 dB, p95 0.119 dB, max 4.26 dB; identical coverage at 3 thresholds within 0.1 point |
| Solver time (WSL2, NOT a benchmark) | LLVM 123.3 s, CUDA 6.3 s (about 20x) |

Reading: the CUDA backend reproduces the LLVM results. The near-zero median difference with the same seeds suggests
both backends draw (almost) the same ray sequence, so this is an implementation-agreement check rather than two
independent Monte-Carlo estimates; the single 4.26 dB cell is in the noisy tail (reference per-cell SE p90 0.85 dB).
Decision: `auto` now selects CUDA on this machine. LLVM remains the fallback and the CPU reference; every record
stores its backend variant, and comparisons (M05 reproduce, M07 before/after) must use the same backend.
