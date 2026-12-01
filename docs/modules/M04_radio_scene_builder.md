# M04 - Radio Scene Builder

## Responsibility
Convert M02 geometry into a Sionna RT (Mitsuba 3 XML) radio scene with radio
materials, transmitters and a receiver grid, validate it, and keep every radio
object traceable to its IFC GlobalId.

## Input contract
| Input | Producer | Notes |
|---|---|---|
| `storage/geometry/<building_id>/geometry.json` | M02 | `GeometryModel` (`modules/geometry/schemas.py`): `meshes[]` of `MeshRecord`. M04 reads `global_id`, `ifc_class`, `mesh_file`, **`material.em_material`** (radio class) + `material.status`, **`include_in_radio_scene`**/`role`, `coordinate_system.origin_offset_m`. Simplified layouts (`elements`, `material_class`, `mesh_path`...) are still accepted by the tolerant loader. |
| `storage/geometry/<building_id>/meshes/*.ply` | M02 | metres, +Z up, one mesh per element (mesh frame: world = mesh + origin_offset_m) |
| `storage/bim/<building_id>/building.json` | M01 | optional: storey elevations (receiver floor) and element names (M02 has none) |
| `configs/scene.yaml` | user | `SceneConfig` (frequency, TX, arrays, grid, ray-tracing params, geometry selection) |
| `configs/radio_materials.yaml` | user | `RadioMaterialMapping` (material class / IFC type -> ITU type + thickness) |

## Output contract - `storage/scenes/<building_id>/<scene_id>/`
| File | Content |
|---|---|
| `scene.xml` | Mitsuba 3 scene, one `ply` shape per element, `itu-radio-material` BSDFs; never contains `$` |
| `meshes/<object_name>.ply` | byte-identical copies of the M02 PLYs (names without `$`) |
| `scene_manifest.json` | `SceneManifest`: objects (object_name <-> GlobalId, type, material, bbox, triangle count), materials (+ provenance), TX, arrays, grid, ray-tracing params, hashes, software versions, issues, status |
| `scene_config.yaml` | resolved config, enough to rebuild the identical scene |
| `radio_materials.snapshot.yaml` | mapping used |
| `validation_report.md` | human-readable report |
| `sionna_load_report.json` | only with `--load-sionna` |
| `preview_radiomap.{npz,png,json}` | only with `--preview`; **smoke test, not an M05 result** |

## Validation rules
| Code | Severity | Rule |
|---|---|---|
| `SCENE_EMPTY`, `GEOMETRY_EMPTY` | ERROR | no valid mesh selected |
| `UNITS_SUSPECT` | ERROR | scene extent > 2 km (geometry likely in mm) |
| `MATERIAL_FREQUENCY_UNSUPPORTED` | ERROR | ITU model not defined at the scene frequency |
| `GRID_TOO_LARGE` | ERROR | cells > `max_cells` |
| `OBJECT_NAME_COLLISION` | ERROR | two GlobalIds map to the same object name |
| `TX_INSIDE_ELEMENT` | ERROR | transmitter inside a closed (watertight) element mesh - exact ray-parity test (M03 primitive) |
| `STOREY_NOT_FOUND` | ERROR | `receiver_grid.storey` names no storey of building.json |
| `MATERIAL_CLASS_UNMAPPED` | WARNING | M02 em_material has no `by_material_class` entry; IFC-type fallback used |
| `FLOOR_FROM_GEOMETRY_MIN` | WARNING | no storey data: floor = lowest geometry point (too low with footings) |
| `GRID_INSIDE_SLAB` | WARNING | receiver plane cuts through a slab |
| `TX_NOT_ON_GRID_STOREY` | WARNING | transmitter not between the receiver floor and the next storey |
| `MESH_UNREADABLE`, `MESH_EMPTY`, `MESH_ALL_DEGENERATE`, `MESH_BAD_INDEX`, `MESH_NON_FINITE` | WARNING | element skipped |
| `MATERIAL_ASSUMPTION` | WARNING | objects using non-documented materials |
| `ELEMENT_TYPE_UNKNOWN` | WARNING | meshes without IFC type kept (check M02 keys) |
| `TX_OUTSIDE_BBOX`, `TX_INSIDE_ELEMENT_BBOX` | WARNING | suspicious transmitter position (bbox heuristic only for non-watertight meshes) |
| `ELEMENT_EXCLUDED_BY_M02`, `ORIGIN_OFFSET`, `STOREYS_UNAVAILABLE` | INFO | M02 radio flags honoured / recentred frame / no M01 storeys |
| `GRID_OUTSIDE_BBOX_Z/XY` | WARNING | receiver plane outside the building |
| `IfcSpace`, `IfcOpeningElement`, ... | INFO | never part of the radio scene |

## Receiver floor (r2)
`floor_z_m` (config) > `storey` (config, name or GlobalId) > storey containing the first transmitter
(M01 storey placement z, converted to the mesh frame) > lowest geometry point (WARNING). Recorded as
`receiver_grid.floor_z_m` / `floor_source` in the manifest and in the report.

## Material resolution (r2)
Per object, recorded as `SceneObjectRecord.material_resolved_from` (`material_class:<c>`, `ifc_type:<T>`,
`default`) and `material_status` (M02 `MaterialAssignment.status`). `tests/unit/test_scene_m02_contract.py`
fails if an M02 `em_material` in `configs/materials.yaml` has no entry in `configs/radio_materials.yaml`.
Thickness is per material class (not per element): e.g. concrete slabs and columns now use the 0.20 m
"concrete" entry instead of the 0.25/0.30 m IFC-type fallbacks.

## Tests
- `tests/unit/test_scene_contracts.py` - config validation, PLY I/O, ITU materials and bands, grid.
- `tests/unit/test_scene_builder.py` - loader, full build on a synthetic two-room building, XML consistency, determinism, rebuild from saved config, M02 immutability, rejection cases.
- `tests/unit/test_scene_m02_contract.py` - r2 regressions: real M02 schema (fixture built with M02's own
  `GeometryModel` and M01's `BuildingModel`), em_material resolution, config sync M02<->M04, names from M01,
  receiver floor rules, origin offset, exact TX containment (incl. rotated wall).
- `tests/integration/test_scene_real_building.py` - BuildingBIMModel M01/M02 output from `storage/` (NOT RUN
  if absent): object set == M02 radio set, material counts == M02 em_material counts, receiver plane on the
  AP's storey, TX not inside an element, every object named. Writes only to a temp dir.
- `tests/integration/test_scene_sionna.py` - real `sionna.rt.load_scene` on the synthetic and the real building, plus a tiny RadioMapSolver smoke test (room with the AP must be stronger than the room behind the partition). Skipped as `BLOCKED:` when Sionna RT is not importable.

## Known limitations
- Material classes and thicknesses are assumptions until checked against the building specification.
- Thin-slab ITU model: each surface is treated as a slab of the configured thickness; closed BIM solids therefore present two faces per wall (inherent to mesh-based RT, to be discussed in M05 methodology).
- No diffraction by default (`diffraction: false`) - enable and compare in M05.
- Exact TX containment only for closed meshes (221/476 real meshes are non-watertight after M02 repair):
  those fall back to the thin-element bbox heuristic.
- Receiver plane = one horizontal plane over the bbox of the whole building; cells outside the
  footprint or inside walls/columns are not masked (to do in M05 before computing statistics).
- Thickness per material class, not per element (no layer thicknesses from M01 yet).

## Revision r2 (2026-12-01) - defects found on the real building (scene scn_d2483bdcaee5)
1. **Materials ignored:** the loader did not read M02 `material.em_material`, so 476/476 objects used the
   IFC-type fallback (122 plasterboard partitions became 20 cm concrete; 17 glass doors became wood;
   18 metal slabs/columns became concrete). Fixed; real counts now match M02 exactly.
2. **Receiver plane in the slab:** floor = lowest geometry point = footing bottoms (-1.22 m), so the plane
   was at z = -0.02 m. Fixed with storey-based floor (entry level 0.0 m -> z = 1.2 m) + `GRID_INSIDE_SLAB`.
3. **No element names** (M02 has none): joined from M01 building.json.
4. M02 `include_in_radio_scene` now honoured; `requirements-sionna.txt` pinned 2.1.0 vs 2.2.0 in the lock
   (fixed to 2.2.0); Sionna load check now verifies material name and thickness too.
5. Why the 57 original tests missed 1-3: the synthetic fixture used a simplified geometry.json layout
   (`material_class` key, no footing, no names) that the real M02 never produces. The fixture is now built
   with M02's own schema classes.

## Revision r3 (2026-12-01) - first real Sionna RT run on the user's machine
Result before the fix: `test_scene_sionna.py` 3 FAIL (`Error while loading string (line 19, col 10): undefined
parameter: $000000000000000b`; real building: `$A36mXP3nyOYI8ni2vb`). The LLVM probe (`test_sionna_probe.py`)
PASSED on the same run, so Sionna RT itself works on the machine.
1. Mitsuba `$parameter` syntax vs IFC GlobalIds -> meshes copied under `$`-free names, XML guard, regression
   tests (`test_scene_m02_contract.py`). The 57 + 22 earlier tests could not see this: only the real parser does.
2. Loader did not use the project backend rule (ADR-002) and would have hit "Could not initialize OptiX" next ->
   `ensure_variant()` via `modules.radio.probe`, `--backend auto|cuda|llvm` in `scripts/build_scene.py`.
3. `LoadReport.sionna_version` now = installed distribution (`importlib.metadata`); `sionna_module_version` =
   `sionna.rt.__version__` (the run reported "2.1.0" from the module while the lock pins 2.2.0).
4. M04 ITU band table aligned with Sionna's table (it lacked the 110-330 GHz fits of several materials) and
   checked against the installed Sionna (`test_itu_bands_match_installed_sionna`), like M02 does.
5. Preview test now asserts the load first (the TypeError "scene must be an instance of Scene" was a
   consequence of the failed load, not a second defect).

## Revision r4 (2026-12-01) - wall model
`SceneConfig.wall_model` = `calibrated` (default) | `half` | `full`; physics in `modules/scene/p2040.py`;
`RadioMaterialRecord` gains `nominal_thickness_m`, `wall_model`, `calibration`, `target_loss_db`,
`two_face_loss_db`, `oblique_error_db` (schema m04.v3); the report shows them. Default AP moved to Lobby 102
(`configs/scene.yaml`), old AP in `configs/scene_ap_electrical.yaml`; default ray tracing depth 8, 1e7 samples
(from the M05 sweep). Tests: `tests/unit/test_scene_wall_model.py` (two faces = one slab at 2.4-28 GHz for 6
materials, values observed in Sionna reproduced analytically, opaque/transparent, builder writes what it records,
half/full, scene id, config); integration: solid_calibrated = plane within 0.3 dB in Sionna, P.2040 parameters =
installed Sionna table. Mutation check: 8/8 caught.
