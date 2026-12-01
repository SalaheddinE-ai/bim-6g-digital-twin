"""TEST-ONLY stand-in solvers for orchestration tests and plumbing checks.

They return analytic free-space values (Friis, walls ignored) with variant "TEST-ONLY ...". Results
produced with them are NOT radio simulations and must never be reported as such.
"""

from __future__ import annotations

import numpy as np

from modules.scene.receiver_grid import cell_centers

from .metrics import friis_path_gain
from .solver import SolverOutput

TEST_VARIANT = "TEST-ONLY analytic free space"


def analytic_free_space_solver(scene_dir, manifest, rt, backend) -> SolverOutput:
    c = cell_centers(manifest.receiver_grid)
    pg = np.stack([friis_path_gain(np.linalg.norm(c - np.asarray(t.position), axis=-1), manifest.frequency_hz)
                   for t in manifest.transmitters])
    return SolverOutput(path_gain=pg, rss_w=None, cell_centers=c, variant=TEST_VARIANT, seconds=0.0,
                        software={"solver": "analytic test stand-in"})


def noisy_free_space_solver(scene_dir, manifest, rt, backend) -> SolverOutput:
    """Friis x seed-dependent multiplicative noise (emulates Monte-Carlo scatter between repeats)."""
    out = analytic_free_space_solver(scene_dir, manifest, rt, backend)
    out.path_gain = out.path_gain * np.random.default_rng(rt.seed).uniform(0.7, 1.3, out.path_gain.shape)
    return out
