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

## Addendum r3 (2026-12-01) - supersedes decision 3

12. **PLY files are copied into the scene** as `meshes/<object_name>.ply` (byte-identical, ~2 MB for the
    sample). Reason, found by the first real Sionna load: Mitsuba substitutes `$name` parameters in XML
    attribute values, and IFC GlobalIds contain `$`, so M02 file names (`<GlobalId>.ply`) cannot appear in
    `scene.xml` (`undefined parameter: $A36mXP3nyOYI8ni2vb`). `object_name` never contains `$`, and
    `render_scene_xml` refuses any `$`. Side benefit: a scene stays valid after M02 is rebuilt.
13. **Backend selection goes through `modules.radio.probe`** (ADR-002) before `sionna.rt` is imported:
    `sionna_available()` no longer imports `sionna.rt`, `load_in_sionna(..., backend=None)` uses
    `radio.backend` (auto -> CUDA probe -> LLVM). Previously Sionna picked CUDA by itself, which fails
    with "Could not initialize OptiX" on the WSL2 machine.

## Addendum r4 (2026-12-01) - wall model (decided after M05 validation)

14. **Evidence** (Sionna RT 2.2.0, LLVM, 5 GHz, one wall, normal incidence; user's machine): a single surface matches
    ITU-R P.2040 within 0.02 dB, but a closed solid with the full thickness loses exactly **2.0x** the dB (concrete
    0.20 m: 49.40 vs 24.68 dB) because Sionna applies the slab model at both faces. Half thickness is +1.57 dB off.
15. **Decision:** `wall_model: calibrated` (default). For each material, M04 writes the per-face thickness d_eff that
    solves 2 L(d_eff) = L(d) at normal incidence and the scene frequency (`modules/scene/p2040.py`, bisection).
    5 GHz: concrete 0.20 -> 0.094 m, plasterboard 0.10 -> 0.0417 m, wood 0.04 -> 0.0205 m, glass 0.02 -> 0.0140 m.
    Opaque materials (metal) keep d/2. The manifest records nominal and per-face thickness, target and two-face loss,
    and the residual error at 0/30/45/60 deg. `half` and `full` stay available (`full` reproduces pre-r4 results).
16. **Rejected for now:** mid-surface geometry (exact, but needs a robust mid-plane extraction for arbitrary BIM
    solids in M02/M04). Revisit if oblique accuracy matters (residual up to ~3 dB at 60 deg, see limitations).
