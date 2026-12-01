"""Receiver grid definition (a horizontal measurement plane for RadioMapSolver).

Sionna RT's RadioMapSolver takes `center`, `orientation`, `size` and
`cell_size`; with orientation (0, 0, 0) the plane is horizontal (normal +Z).
The grid is snapped to an integer number of cells so that baseline and
modified scenarios share exactly the same cells (required by M07 comparison).
"""

from __future__ import annotations

import math

import numpy as np

from .schemas import Issue, ReceiverGridRecord, ReceiverGridSettings


def build_grid(
    settings: ReceiverGridSettings,
    bbox_min: np.ndarray,
    bbox_max: np.ndarray,
    floor_z: float | None = None,
    floor_source: str = "geometry_min",
) -> tuple[ReceiverGridRecord, list[Issue]]:
    """`floor_z` comes from storeys.resolve_floor; None keeps the legacy rule
    (settings.floor_z_m, else lowest geometry point)."""
    issues: list[Issue] = []
    if settings.bounds_xy is not None:
        xmin, ymin, xmax, ymax = settings.bounds_xy
    else:
        xmin, ymin = float(bbox_min[0]), float(bbox_min[1])
        xmax, ymax = float(bbox_max[0]), float(bbox_max[1])
    m = settings.margin_m
    xmin, ymin, xmax, ymax = xmin - m, ymin - m, xmax + m, ymax + m

    r = settings.resolution_m
    nx = max(1, math.ceil((xmax - xmin) / r - 1e-9))
    ny = max(1, math.ceil((ymax - ymin) / r - 1e-9))
    size = (nx * r, ny * r)
    cx = xmin + size[0] / 2.0
    cy = ymin + size[1] / 2.0
    if floor_z is not None:
        floor = float(floor_z)
    elif settings.floor_z_m is not None:
        floor, floor_source = float(settings.floor_z_m), "config"
    else:
        floor = float(bbox_min[2])
    z = floor + settings.height_m

    if nx * ny > settings.max_cells:
        issues.append(
            Issue(
                severity="ERROR",
                code="GRID_TOO_LARGE",
                message=f"{nx}x{ny}={nx*ny} cells exceeds max_cells={settings.max_cells}; "
                "increase resolution_m, set bounds_xy, or raise max_cells",
            )
        )
    if not (bbox_min[2] - 1e-6 <= z <= bbox_max[2] + 1e-6):
        issues.append(
            Issue(severity="WARNING", code="GRID_OUTSIDE_BBOX_Z",
                  message=f"receiver plane z={z:.2f} m outside geometry z-range "
                  f"[{bbox_min[2]:.2f}, {bbox_max[2]:.2f}]")
        )
    if settings.bounds_xy is not None:
        bx = settings.bounds_xy
        if bx[2] < bbox_min[0] or bx[0] > bbox_max[0] or bx[3] < bbox_min[1] or bx[1] > bbox_max[1]:
            issues.append(Issue(severity="WARNING", code="GRID_OUTSIDE_BBOX_XY",
                                message="bounds_xy does not intersect the building footprint"))

    rec = ReceiverGridRecord(
        center=(round(cx, 6), round(cy, 6), round(z, 6)),
        size=(round(size[0], 6), round(size[1], 6)),
        cell_size=(r, r),
        orientation=(0.0, 0.0, 0.0),
        n_cells_x=nx,
        n_cells_y=ny,
        z_m=round(z, 6),
        floor_z_m=round(floor, 6),
        floor_source=floor_source,
    )
    return rec, issues


def cell_centers(grid: ReceiverGridRecord) -> np.ndarray:
    """(ny, nx, 3) array of cell-centre coordinates, row 0 = lowest y."""
    x0 = grid.center[0] - grid.size[0] / 2 + grid.cell_size[0] / 2
    y0 = grid.center[1] - grid.size[1] / 2 + grid.cell_size[1] / 2
    xs = x0 + grid.cell_size[0] * np.arange(grid.n_cells_x)
    ys = y0 + grid.cell_size[1] * np.arange(grid.n_cells_y)
    X, Y = np.meshgrid(xs, ys)
    return np.stack([X, Y, np.full_like(X, grid.z_m)], axis=-1)
