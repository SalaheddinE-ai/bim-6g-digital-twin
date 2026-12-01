"""Minimal, dependency-free PLY reader/writer (numpy only).

M04 only needs vertex positions and triangle indices to validate meshes and
compute bounding boxes; Mitsuba reads the PLY files itself. Supports ASCII and
binary (little/big endian) PLY with `vertex` (x, y, z, ...) and `face`
(vertex_indices / vertex_index list) elements, which is what trimesh and
IfcOpenShell-based exporters produce.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

_PLY_TYPES = {
    "char": "i1", "int8": "i1",
    "uchar": "u1", "uint8": "u1",
    "short": "i2", "int16": "i2",
    "ushort": "u2", "uint16": "u2",
    "int": "i4", "int32": "i4",
    "uint": "u4", "uint32": "u4",
    "float": "f4", "float32": "f4",
    "double": "f8", "float64": "f8",
}


class PlyError(ValueError):
    """Raised for unreadable or malformed PLY files."""


@dataclass
class Mesh:
    vertices: np.ndarray  # (N, 3) float64
    faces: np.ndarray  # (M, 3) int64 (polygons are fan-triangulated)

    @property
    def n_vertices(self) -> int:
        return int(self.vertices.shape[0])

    @property
    def n_triangles(self) -> int:
        return int(self.faces.shape[0])

    def bbox(self) -> tuple[np.ndarray, np.ndarray]:
        if self.n_vertices == 0:
            raise PlyError("empty mesh has no bounding box")
        return self.vertices.min(axis=0), self.vertices.max(axis=0)


@dataclass
class _Element:
    name: str
    count: int
    props: list[tuple]  # ("scalar", name, dtype) | ("list", name, count_dtype, item_dtype)


def _parse_header(fh) -> tuple[str, list[_Element]]:
    magic = fh.readline().strip()
    if magic != b"ply":
        raise PlyError("not a PLY file (missing 'ply' magic)")
    fmt = None
    elements: list[_Element] = []
    while True:
        raw = fh.readline()
        if not raw:
            raise PlyError("unexpected end of file in header")
        line = raw.decode("ascii", errors="replace").strip()
        if not line or line.startswith(("comment", "obj_info")):
            continue
        tok = line.split()
        if tok[0] == "format":
            fmt = tok[1]
        elif tok[0] == "element":
            elements.append(_Element(tok[1], int(tok[2]), []))
        elif tok[0] == "property":
            if not elements:
                raise PlyError("property before element")
            if tok[1] == "list":
                elements[-1].props.append(("list", tok[4], _PLY_TYPES[tok[2]], _PLY_TYPES[tok[3]]))
            else:
                elements[-1].props.append(("scalar", tok[2], _PLY_TYPES[tok[1]]))
        elif tok[0] == "end_header":
            break
    if fmt not in ("ascii", "binary_little_endian", "binary_big_endian"):
        raise PlyError(f"unsupported PLY format: {fmt}")
    return fmt, elements


def _triangulate(polys: list[np.ndarray]) -> np.ndarray:
    tris: list[np.ndarray] = []
    for p in polys:
        if len(p) < 3:
            continue
        if len(p) == 3:
            tris.append(p[None, :])
        else:
            idx = np.arange(1, len(p) - 1)
            tris.append(np.stack([np.full_like(idx, p[0]), p[idx], p[idx + 1]], axis=1))
    if not tris:
        return np.zeros((0, 3), dtype=np.int64)
    return np.concatenate(tris).astype(np.int64)


def read_ply(path: str | Path) -> Mesh:
    path = Path(path)
    if not path.is_file():
        raise PlyError(f"file not found: {path}")
    try:
        with path.open("rb") as fh:
            fmt, elements = _parse_header(fh)
            if fmt == "ascii":
                return _read_ascii(fh, elements)
            return _read_binary(fh, elements, "<" if fmt == "binary_little_endian" else ">")
    except PlyError:
        raise
    except Exception as exc:
        raise PlyError(f"cannot parse {path.name}: {exc}") from exc


def _vertex_xyz(names: list[str], data: dict[str, np.ndarray]) -> np.ndarray:
    for k in ("x", "y", "z"):
        if k not in names:
            raise PlyError("vertex element lacks x/y/z")
    return np.stack([data["x"], data["y"], data["z"]], axis=1).astype(np.float64)


def _read_ascii(fh, elements: list[_Element]) -> Mesh:
    lines = iter(fh.read().decode("ascii", errors="replace").split("\n"))
    verts = np.zeros((0, 3))
    polys: list[np.ndarray] = []
    for el in elements:
        if el.name == "vertex":
            names = [p[1] for p in el.props]
            rows = []
            for _ in range(el.count):
                rows.append([float(t) for t in next(lines).split()[: len(names)]])
            arr = np.asarray(rows, dtype=np.float64).reshape(el.count, len(names))
            verts = _vertex_xyz(names, {n: arr[:, i] for i, n in enumerate(names)})
        elif el.name == "face":
            for _ in range(el.count):
                tok = next(lines).split()
                n = int(tok[0])
                polys.append(np.asarray([int(t) for t in tok[1 : 1 + n]], dtype=np.int64))
        else:
            for _ in range(el.count):
                next(lines)
    return Mesh(verts, _triangulate(polys))


def _read_binary(fh, elements: list[_Element], endian: str) -> Mesh:
    buf = fh.read()
    off = 0
    verts = np.zeros((0, 3))
    faces = np.zeros((0, 3), dtype=np.int64)
    for el in elements:
        has_list = any(p[0] == "list" for p in el.props)
        if not has_list:
            dt = np.dtype([(p[1], endian + p[2]) for p in el.props])
            arr = np.frombuffer(buf, dtype=dt, count=el.count, offset=off)
            off += dt.itemsize * el.count
            if el.name == "vertex":
                verts = _vertex_xyz(list(dt.names), {n: arr[n] for n in dt.names})
            continue
        # Element with a list property: fast path for the common case of a single
        # triangle list (count == 3 everywhere), slow generic path otherwise.
        if el.name == "face" and len(el.props) == 1:
            _, _, cdt, idt = el.props[0]
            cdt_, idt_ = np.dtype(endian + cdt), np.dtype(endian + idt)
            tri_dt = np.dtype([("n", cdt_), ("i", idt_, (3,))])
            if el.count and off + tri_dt.itemsize * el.count <= len(buf):
                arr = np.frombuffer(buf, dtype=tri_dt, count=el.count, offset=off)
                if np.all(arr["n"] == 3):
                    faces = arr["i"].astype(np.int64)
                    off += tri_dt.itemsize * el.count
                    continue
        polys: list[np.ndarray] = []
        for _ in range(el.count):
            for p in el.props:
                if p[0] == "scalar":
                    off += np.dtype(p[2]).itemsize
                else:
                    cdt_, idt_ = np.dtype(endian + p[2]), np.dtype(endian + p[3])
                    n = int(np.frombuffer(buf, dtype=cdt_, count=1, offset=off)[0])
                    off += cdt_.itemsize
                    vals = np.frombuffer(buf, dtype=idt_, count=n, offset=off).astype(np.int64)
                    off += idt_.itemsize * n
                    if el.name == "face" and p[1] in ("vertex_indices", "vertex_index"):
                        polys.append(vals)
        if el.name == "face":
            faces = _triangulate(polys)
    return Mesh(verts, faces)


def write_ply(path: str | Path, vertices: np.ndarray, faces: np.ndarray) -> None:
    """Write a binary little-endian PLY (used by tests and synthetic fixtures)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    v = np.asarray(vertices, dtype="<f4")
    f = np.asarray(faces, dtype="<i4")
    header = (
        "ply\nformat binary_little_endian 1.0\n"
        f"element vertex {len(v)}\nproperty float x\nproperty float y\nproperty float z\n"
        f"element face {len(f)}\nproperty list uchar int vertex_indices\nend_header\n"
    ).encode("ascii")
    tri_dt = np.dtype([("n", "u1"), ("i", "<i4", (3,))])
    tri = np.zeros(len(f), dtype=tri_dt)
    tri["n"] = 3
    tri["i"] = f
    with path.open("wb") as fh:
        fh.write(header)
        fh.write(v.tobytes())
        fh.write(tri.tobytes())


def validate_mesh(mesh: Mesh) -> list[tuple[str, str]]:
    """Return a list of (code, message) problems; empty list means usable."""
    problems: list[tuple[str, str]] = []
    if mesh.n_vertices == 0:
        problems.append(("MESH_EMPTY", "mesh has no vertices"))
        return problems
    if mesh.n_triangles == 0:
        problems.append(("MESH_NO_FACES", "mesh has no triangles"))
        return problems
    if not np.all(np.isfinite(mesh.vertices)):
        problems.append(("MESH_NON_FINITE", "mesh contains NaN/Inf vertices"))
    if mesh.faces.min() < 0 or mesh.faces.max() >= mesh.n_vertices:
        problems.append(("MESH_BAD_INDEX", "face index out of range"))
        return problems
    tri = mesh.vertices[mesh.faces]
    area2 = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    n_degen = int(np.sum(area2 < 1e-12))
    if n_degen == mesh.n_triangles:
        problems.append(("MESH_ALL_DEGENERATE", "all triangles have zero area"))
    elif n_degen:
        problems.append(("MESH_SOME_DEGENERATE", f"{n_degen} zero-area triangles"))
    return problems


def is_closed(mesh: Mesh) -> bool:
    """True if every undirected edge is shared by exactly two triangles (watertight, manifold)."""
    if mesh.n_triangles == 0:
        return False
    f = mesh.faces
    e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    _, counts = np.unique(e, axis=0, return_counts=True)
    return bool(np.all(counts == 2))


def contains_point(mesh: Mesh, p) -> bool:
    """Point-in-solid test, reusing M03's ray-parity primitive (3 skewed rays, majority vote).
    Only meaningful when is_closed(mesh)."""
    from modules.spatial.geom import points_in_mesh  # pure numpy, tested in M03

    return bool(points_in_mesh([p], mesh.vertices, mesh.faces)[0])
