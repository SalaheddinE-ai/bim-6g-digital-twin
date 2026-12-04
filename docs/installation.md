# Installation (WSL2 Ubuntu)

```bash
sudo apt update && sudo apt install -y build-essential git curl llvm unzip
curl -LsSf https://astral.sh/uv/install.sh | sh && source $HOME/.local/bin/env
cd ~/projects/bim-6g-digital-twin
uv python install 3.12
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r requirements.lock
cp .env.example .env
python scripts/check_env.py
python -m pytest
```

Keep the repo on the Linux filesystem (`~/projects`), not on `/mnt/c` or another Windows drive.
To regenerate the lock after editing `pyproject.toml`:
`uv pip compile pyproject.toml --extra bim --extra rt --extra dev --python-version 3.12 -o requirements.lock`

## Optional: GPU (CUDA/OptiX) ray tracing on WSL2

```bash
python scripts/check_gpu.py --no-probe            # what is visible now
bash scripts/setup_optix_wsl.sh                   # prints the WSL user-mode driver version (NVIDIA-SMI x.y.z) and a wget line
# download NVIDIA-Linux-x86_64-<that version, or closest of the same major.minor>.run into WSL (do not install it), then:
bash scripts/setup_optix_wsl.sh ~/NVIDIA-Linux-x86_64-<version>.run
deactivate; source .venv/bin/activate
python scripts/check_gpu.py                       # Sionna RT probe (cuda) must be PASS
python scripts/compare_backends.py --samples 1000000
```
Undo with `bash scripts/setup_optix_wsl.sh --uninstall`. See ADR-002 addenda.
Verified example: Windows driver 617.42 -> WSL user-mode 615.78.05 -> package 615.78.08 worked (exact .05 is not published).
After a Windows driver update, re-run the two commands above.
