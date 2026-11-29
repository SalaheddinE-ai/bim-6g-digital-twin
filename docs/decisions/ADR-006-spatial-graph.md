# ADR-006: Spatial graph design (M03)

**Status:** accepted (M03)

## Context
The sample IFC states no room boundaries (no IfcRelSpaceBoundary), its 116 spaces overlap (25 full-height
zones contain 91 rooms), and 34 curtain walls have no geometry. The master prompt requires semantic
relations to stay distinct from geometric proximity.

## Decisions
1. **networkx MultiDiGraph behind a validating wrapper.** A relation registry fixes which node kinds each
   relation may link and which provenance it may have; anything else raises `InvalidRelationshipError`,
   also when reloading a saved file.
2. **Provenance on every edge** (`ifc` stated, `geometry` inferred, `user`). Inferred edges store their
   evidence (`probes`, `fraction`, `method`). Queries can filter by provenance.
3. **A point belongs to the smallest space containing it.** Nesting is inferred geometrically from sampled
   containment (>= 50%) and stored as `nested_in`; partial overlaps are reported, never merged. Names are
   never used to tell rooms from zones.
4. **Rooms on both sides of a wall/door are found by probing**: points just outside both faces of the
   element, at many positions along it (area-weighted samples), located with a 3-ray point-in-mesh
   majority. One observation = one (room, room) pair; `min_probe_hits` observations assert a relation.
   Probing uses the element's extent along its thin axis, not per-face sides: glazed panels sit in the centre
   plane and reveal faces are irrelevant (both found on the real file).
5. **Connectivity follows doors only** (`door_connects`); adjacency follows any separating element.
   Door state is not modelled (M07).
6. **Obstruction = exact segment/mesh crossings** on radio-scene solids, with element, order, distance and
   inside length; material classes are passed through with their "assumed" status.
7. **Ambiguity is an error** (`AmbiguousRoomError` with candidates), never a silent choice.
8. **Persistence:** one JSON (nodes, edges, issues, settings, origin offset); meshes stay in the M02 PLY files
   and load lazily.

## Measured on the real building (not targets)
94/100 doors link two spaces, 6 lead to an unmodelled side; every room locates to itself or an inner space
(116/116); door-host-wall agreement 99% (90/91) at 200 probes per element (76% at 80); spatial step ~7 s.

## Consequences
M04 uses `find_elements_between_positions` and `get_room_details` for receiver grids; M07 must change the
door model; M08 maps tool errors to clarification questions.
