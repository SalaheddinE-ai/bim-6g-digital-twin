import numpy as np
import pytest

from modules.spatial import geom

V = np.array(
    [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float
)
F = np.array(
    [[0, 3, 2], [0, 2, 1], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
     [2, 3, 7], [2, 7, 6], [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 5]]
)  # fmt: skip


def box(lo, hi):
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    return V * (hi - lo) + lo, F.copy()


# ---- point in mesh -----------------------------------------------------------------------------
def test_points_in_cube():
    p = [[0.5, 0.5, 0.5], [0.1, 0.9, 0.2], [1.5, 0.5, 0.5], [0.5, 0.5, -0.1], [-3, -3, -3]]
    assert geom.points_in_mesh(p, V, F).tolist() == [True, True, False, False, False]


def test_points_in_two_disjoint_boxes_and_the_gap():
    v1, f1 = box((0, 0, 0), (1, 1, 1))
    v2, f2 = box((2, 0, 0), (3, 1, 1))
    v, f = np.vstack([v1, v2]), np.vstack([f1, f2 + 8])
    got = geom.points_in_mesh([[0.5, 0.5, 0.5], [2.5, 0.5, 0.5], [1.5, 0.5, 0.5]], v, f)
    assert got.tolist() == [True, True, False]  # the notch between the boxes is outside


def test_majority_vote_absorbs_a_single_bad_ray():
    """A stray sliver crossing only the first ray must not flip the answer (mesh noise)."""
    p = np.array([10.0, 10.0, 10.0])  # far outside the unit cube
    c = p + 2.0 * geom._RAY_DIRS[0]
    sliver = np.array([c + [0, 0.05, 0], c + [0, -0.05, 0.05], c + [0, -0.05, -0.05]])
    v, f = np.vstack([V, sliver]), np.vstack([F, [8, 9, 10]])
    assert not geom.points_in_mesh([p], v, f)[0]  # 1 of 3 rays says "inside": outvoted
    assert geom.points_in_mesh([p], v, f, min_votes=1)[0]  # what the vote protects against


def test_points_in_mesh_many_points_and_chunking_agree():
    v, f = box((0, 0, 0), (4, 4, 4))
    rng = np.random.default_rng(0)
    pts = rng.uniform(-1, 5, (500, 3))
    expected = np.all((pts > 0) & (pts < 4), axis=1)
    np.testing.assert_array_equal(geom.points_in_mesh(pts, v, f), expected)


def test_points_in_mesh_degenerate_inputs():
    assert geom.points_in_mesh(np.zeros((0, 3)), V, F).shape == (0,)
    assert geom.points_in_mesh([[0.5, 0.5, 0.5]], V, np.zeros((0, 3), int)).tolist() == [False]


# ---- segment / mesh ----------------------------------------------------------------------------
def test_segment_through_cube_hits_twice_at_the_faces():
    ts = geom.segment_hits([-1, 0.5, 0.5], [3, 0.5, 0.5], V, F)
    np.testing.assert_allclose(ts, [0.25, 0.5])  # x = 0 and x = 1 along a 4 m segment


def test_segment_starting_inside_hits_once():
    ts = geom.segment_hits([0.5, 0.5, 0.5], [3, 0.5, 0.5], V, F)
    assert len(ts) == 1 and ts[0] == pytest.approx(0.5 / 2.5)


def test_segment_miss_short_and_degenerate():
    assert len(geom.segment_hits([-1, 5, 5], [3, 5, 5], V, F)) == 0
    assert len(geom.segment_hits([-1, 0.5, 0.5], [-0.5, 0.5, 0.5], V, F)) == 0  # stops before it
    assert len(geom.segment_hits([0, 0, 0], [0, 0, 0], V, F)) == 0


def test_segment_through_shared_edge_is_merged():
    # passes exactly through the diagonal of a face: two triangles, one physical crossing point
    ts = geom.segment_hits([0.5, 0.5, -1], [0.5, 0.5, 2], V, F)
    assert len(ts) == 2 and np.all(np.diff(ts) > 0)


def test_segment_aabb_mask():
    mins = np.array([[0, 0, 0], [10, 10, 10], [0, 5, 0]], float)
    maxs = np.array([[1, 1, 1], [11, 11, 11], [1, 6, 1]], float)
    assert geom.segment_aabb_mask([-1, 0.5, 0.5], [3, 0.5, 0.5], mins, maxs).tolist() == [
        True,
        False,
        False,
    ]
    assert (
        geom.segment_aabb_mask([-1, 0.5, 0.5], [-0.2, 0.5, 0.5], mins, maxs).tolist() == [False] * 3
    )
    # axis-parallel segment (zero components) outside the slab of box 0 must not hit it
    assert geom.segment_aabb_mask([5, 0.5, 0.5], [6, 0.5, 0.5], mins, maxs).tolist() == [False] * 3


# ---- thin axis and probes ----------------------------------------------------------------------
@pytest.mark.parametrize("angle", [0.0, 30.0, 90.0, 135.0])
def test_thin_axis_is_perpendicular_to_a_wall(angle):
    v, _ = box((0, 0, 0), (4, 0.2, 3))
    a = np.radians(angle)
    rot = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    u = geom.thin_axis(v @ rot.T)
    along = rot @ np.array([1.0, 0, 0])
    assert abs(u @ along) < 1e-6 and u[2] == 0 and np.linalg.norm(u) == pytest.approx(1)


def probes(v, f, **kw):
    args = dict(offset=0.05, max_samples=50, min_area=0.05, z_margin=0.3)
    return geom.mirrored_probes(v, f, **{**args, **kw})


def test_probes_of_a_wall_are_just_outside_both_faces():
    v, f = box((0, 0, 0), (4, 0.2, 3))
    plus, minus, t = probes(v, f)
    assert t == pytest.approx(0.2) and len(plus) == len(minus) > 0
    assert sorted({round(float(y), 6) for y in np.r_[plus[:, 1], minus[:, 1]]}) == [-0.05, 0.25]
    lateral = np.r_[plus[:, 0], minus[:, 0]]
    assert lateral.min() > 0 and lateral.max() < 4  # inside the wall length, away from the ends
    assert plus[:, 2].min() >= 0.3 - 1e-9 and plus[:, 2].max() <= 3 - 0.3 + 1e-9


def test_long_walls_get_samples_along_their_whole_length():
    v, f = box((0, 0, 0), (40, 0.2, 3))
    plus, _, _ = probes(v, f, max_samples=400)
    assert plus[:, 0].min() < 5 and plus[:, 0].max() > 35 and len(plus) >= 20


def test_glazed_panel_in_the_centre_plane_still_yields_probes():
    """Regression (real file): large faces sit mid-thickness, frame faces are tiny."""
    pane = [[0, 0.06, 0], [0.9, 0.06, 0], [0.9, 0.06, 2.1], [0, 0.06, 2.1]]
    frame = [
        [0, 0, 0.5],
        [0.01, 0, 0.5],
        [0, 0, 0.51],
        [0, 0.12, 0.5],
        [0.01, 0.12, 0.5],
        [0, 0.12, 0.51],
    ]
    v = np.array(pane + frame, float)
    f = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [7, 8, 9]])
    plus, minus, t = probes(v, f)
    assert t == pytest.approx(0.12) and len(plus) > 0
    assert sorted({round(float(y), 6) for y in np.r_[plus[:, 1], minus[:, 1]]}) == [-0.05, 0.17]


def test_low_walls_keep_probes_because_the_margin_shrinks():
    v, f = box((0, 0, 0), (3, 0.14, 0.64))  # 0.64 m sill wall: a fixed 0.3 m margin would drop all
    plus, _, _ = probes(v, f)
    assert len(plus) > 0 and plus[:, 2].min() >= 0.16 - 1e-9


def test_probes_degenerate_inputs():
    empty = np.zeros((0, 3), int)
    assert len(probes(V, empty)[0]) == 0
    flat = np.array([[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]], float)  # zero thickness
    assert len(probes(flat, np.array([[0, 1, 2], [0, 2, 3]]))[0]) == 0
