"""Hand-checkable building for the spatial tests (metres; rooms touch the wall faces).

    y
    8.2 +----------+
        |    N     |   N is only partly inside ZONE (overlap fraction ~0.2)
    4.2 +----W3----+
    4.0 |          |
        |  A  D1  B  D2  C          ZONE (z 0..3) covers x 0..12.4, y -1..5 and contains A, B, C
        W0   W1    W2
      0 +----------+----+----+--> x      walls are 0.2 thick: W1 x 4.0..4.2, W2 x 8.2..8.4
       -0.2 0     4.0  8.2

Rooms: A x0..4, B x4.2..8.2, C x8.4..12.4 (y 0..4, z 0..2.8); N x0..4, y4.2..8.2.
Doors D1 (A|B) and D2 (B|C) fill y 1.5..2.4, z 0..2.1. COL stands in B (x 5.85..6.15, y 1.85..2.15).
A and N are separated by W3 but have no door; W0 is an outer wall of A.
"""

from tests.fixtures.geometry_ifc import Spec

ROOM_H = 2.8
SCENE3 = (
    Spec("IfcSpace", "ZONE", (0.0, -1.0, 0.0), (12.4, 6.0, 3.0)),
    Spec("IfcSpace", "A", (0.0, 0.0, 0.0), (4.0, 4.0, ROOM_H)),
    Spec("IfcSpace", "B", (4.2, 0.0, 0.0), (4.0, 4.0, ROOM_H)),
    Spec("IfcSpace", "C", (8.4, 0.0, 0.0), (4.0, 4.0, ROOM_H)),
    Spec("IfcSpace", "N", (0.0, 4.2, 0.0), (4.0, 4.0, ROOM_H)),
    Spec("IfcWall", "W0", (0.0, 0.0, 0.0), (4.0, 0.2, 3.0), rot_deg=90.0),
    Spec("IfcWall", "W1", (4.2, 0.0, 0.0), (4.0, 0.2, 3.0), rot_deg=90.0),
    Spec("IfcWall", "W2", (8.4, 0.0, 0.0), (4.0, 0.2, 3.0), rot_deg=90.0),
    Spec("IfcWall", "W3", (0.0, 4.0, 0.0), (4.0, 0.2, 3.0)),
    Spec("IfcDoor", "D1", (4.2, 1.5, 0.0), (0.9, 0.2, 2.1), rot_deg=90.0),
    Spec("IfcDoor", "D2", (8.4, 1.5, 0.0), (0.9, 0.2, 2.1), rot_deg=90.0),
    Spec("IfcColumn", "COL", (5.85, 1.85, 0.0), (0.3, 0.3, ROOM_H)),
)
