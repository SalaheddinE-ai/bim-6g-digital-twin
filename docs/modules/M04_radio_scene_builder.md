# M04 - Radio Scene Builder

## Responsibility
Convert M02 geometry into a Sionna RT (Mitsuba 3 XML) radio scene with radio
materials, transmitters and a receiver grid, validate it, and keep every radio
object traceable to its IFC GlobalId.

## Input contract
| Input | Producer | Notes |
|---|---|---|
| `storage/geometry/<building_id>/geometry.json` | M02 | element list; key names are matched tolerantly (`global_id`/`GlobalId`, `ifc_type`/`type`, `material_class`/`material`, `mesh_path`/`ply`...) |
| `storage/geometry/<building_id>/meshes/*.ply` | M02 | metres, +Z up, one mesh per element |
| `configs/scene.yaml` | user | `SceneConfig` (frequency, TX, arrays, grid, ray-tracing params, geometry selection) |
| `configs/radio_materials.yaml` | user | `RadioMaterialMapping` (material class / IFC type -> ITU type + thickness) |

## Output contract - `storage/scenes/<building_id>/<scene_id>/`
| File | Content |
|---|---|
| `scene.xml` | Mitsuba 3 scene, one `ply` shape per element, `itu-radio-material` BSDFs |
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
| `MESH_UNREADABLE`, `MESH_EMPTY`, `MESH_ALL_DEGENERATE`, `MESH_BAD_INDEX`, `MESH_NON_FINITE` | WARNING | element skipped |
| `MATERIAL_ASSUMPTION` | WARNING | objects using non-documented materials |
| `ELEMENT_TYPE_UNKNOWN` | WARNING | meshes without IFC type kept (check M02 keys) |
| `TX_OUTSIDE_BBOX`, `TX_INSIDE_ELEMENT_BBOX` | WARNING | suspicious transmitter position |
| `GRID_OUTSIDE_BBOX_Z/XY` | WARNING | receiver plane outside the building |
| `IfcSpace`, `IfcOpeningElement`, ... | INFO | never part of the radio scene |

## Tests
- `tests/unit/test_scene_contracts.py` - config validation, PLY I/O, ITU materials and bands, grid.
- `tests/unit/test_scene_builder.py` - loader, full build on a synthetic two-room building, XML consistency, determinism, rebuild from saved config, M02 immutability, rejection cases.
- `tests/integration/test_scene_sionna.py` - real `sionna.rt.load_scene` on the synthetic and the real building, plus a tiny RadioMapSolver smoke test (room with the AP must be stronger than the room behind the partition). Skipped as `BLOCKED:` when Sionna RT is not importable.

## Known limitations
- Material classes and thicknesses are assumptions until checked against the building specification.
- Thin-slab ITU model: each surface is treated as a slab of the configured thickness; closed BIM solids therefore present two faces per wall (inherent to mesh-based RT, to be discussed in M05 methodology).
- No diffraction by default (`diffraction: false`) - enable and compare in M05.
- `TX_INSIDE_ELEMENT_BBOX` is a bbox heuristic, not an exact point-in-mesh test.
