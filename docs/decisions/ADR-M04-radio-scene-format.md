# ADR (M04) - Radio scene format and BIM traceability

- Status: Accepted (M04)
- Date: 2026-11-30

## Context

M04 must turn M02 geometry into a scene that NVIDIA Sionna RT can ray-trace, while
keeping a link from every radio object back to its IFC GlobalId (needed by M07
scenario edits and M08 evidence).

Sionna RT >= 1.0 is built on Mitsuba 3 / Dr.Jit. Scenes are loaded with
`sionna.rt.load_scene(filename, merge_shapes=True|False)` from a Mitsuba 3 XML
file. Radio materials based on ITU-R P.2040 are declared as
`<bsdf type="itu-radio-material">` with a `type` string and a `thickness` float.
By default `load_scene` merges shapes that share a material, which would destroy
the element-level mapping.

## Decision

1. **Write Mitsuba 3 XML directly** (no Blender / Bonsai in the pipeline). Blender
   remains an optional inspection tool only.
2. **One `<shape type="ply">` per BIM element**, id `mesh-<object_name>` where
   `object_name` is derived from the GlobalId (`$` -> `-S`). The scene is always
   loaded with `merge_shapes=False`.
3. **PLY files are referenced, not copied**: relative paths from `scene.xml` to
   `storage/geometry/<building_id>/meshes/`. M02 output is never modified.
4. **Materials = ITU type + thickness only.** Permittivity/conductivity are
   computed by Sionna RT from ITU-R P.2040 for the scene frequency. The mapping
   (`configs/radio_materials.yaml`) resolves material class -> IFC type ->
   default, records how each choice was made, and flags `assumption` vs
   `documented`. Frequency validity bands are checked per material.
5. **The builder never imports Sionna.** All scene logic is pure Python/numpy
   and unit-tested on CPU; `modules/scene/sionna_loader.py` is the only Sionna
   boundary, covered by integration tests that are skipped as BLOCKED when the
   library is missing.
6. **Deterministic scene id** `scn_<sha256(geometry inputs + config + mapping)[:12]>`.
   Same inputs => same id; any change => new id. Baseline and modified
   scenarios therefore never overwrite each other.
7. **Receiver grid snapped to whole cells** and stored as
   `center / size / cell_size / orientation` (RadioMapSolver arguments), so that
   M07 before/after maps share identical cells.

## Consequences

- ~500 objects for the real fixture instead of a handful of merged meshes:
  slightly slower load, but exact GlobalId traceability.
- Door open/closed (M07) = include/exclude the door leaf shape; partition
  add/remove = add/remove one PLY + shape.
- Changing a material thickness changes the scene id (intended).
- Ray-tracing parameters are recorded in the manifest but executed in M05.

## Addendum r2 (2026-12-01)

8. **M04 reads M01 `building.json`** (optional) for storey elevations and element names. Without it the
   scene still builds, with `STOREYS_UNAVAILABLE` / `FLOOR_FROM_GEOMETRY_MIN`.
9. **Receiver floor = storey of the transmitter** by default, never silently the lowest geometry point.
10. **Test fixtures are produced through the producer's schema** (`GeometryModel`, `BuildingModel`) rather
    than hand-written JSON, so a contract change in M01/M02 breaks M04 tests instead of production data.
11. Point-in-solid reuses `modules.spatial.geom.points_in_mesh` (M03, pure numpy) instead of a second copy.
