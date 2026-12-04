# Module specifications

## M01 - BIM / IFC ingestion engine

**Contract:** `ingest_ifc(path, storage_dir=None) -> IngestResult(model, ifc_path, json_path,
report_path)`; raises `IfcLoadError` for missing / wrong-extension / empty / non-STEP /
unparseable / unsupported-schema files *before* anything is stored.

| File | Responsibility |
|---|---|
| `modules/bim/schemas.py` | BDM pydantic models (pure) |
| `modules/bim/parser.py` | `load_ifc`, SHA-256, building ID, source description |
| `modules/bim/properties.py` | attributes, psets/qtos, materials, placement, geometry reference |
| `modules/bim/relationships.py` | containment, aggregation, host (void+fill), space boundary, path connection |
| `modules/bim/extractor.py` | `extract_building(ifc, source, building_id) -> BuildingModel` |
| `modules/bim/validator.py` | `validate_building(model) -> ValidationReport` (pure) |
| `modules/bim/report.py` | `export_json`, `load_json`, `build_extraction_report` (pure) |
| `modules/bim/ingest.py` | orchestration + storage |
| `scripts/ingest_ifc.py` | CLI (also writes sample datasets) |

**Element data:** GlobalId, IFC class, name, object type, predefined type, tag, description,
raw scalar attributes, `dimensions_m`, property sets, quantities, materials, spatial context,
placement (m), geometry reference, source IFC schema.

**Relationships:** `aggregates`, `contains`, `hosted_in` (door/window -> wall, via opening),
`bounds_space`, `connects_to`. `hosted_in` carries `host_kind` = `opening` | `aggregate`
(curtain-wall panels).

**Validation codes:** error - `EMPTY_MODEL`, `DUPLICATE_GLOBAL_ID`, `MALFORMED_GLOBAL_ID`,
`MISSING_GLOBAL_ID`; warning - `NO_STOREYS`, `NO_SPATIAL_STRUCTURE`, `MISSING_NAME`,
`NO_SPATIAL_CONTAINER`, `MISSING_GEOMETRY`, `MISSING_MATERIAL`, `MISSING_PLACEMENT`,
`MISSING_DIMENSIONS`, `NO_HOST_ELEMENT`, `DANGLING_RELATIONSHIP`; info - `NO_SPACES`,
`MISSING_PROPERTIES`.

**Run:**
```bash
pytest tests/unit/test_bim_* -v                       # fixture-based
pytest tests/integration/test_bim_real_ifc.py -v      # real IFC in tests/fixtures/real_ifc/
python scripts/ingest_ifc.py tests/fixtures/real_ifc/*.ifc --samples-dir docs/samples
```


## M02 - Geometry processing engine

**Contract:** `build_geometry(model: BuildingModel, ifc_path, *, storage_dir=None, settings=None,
mapper=None, tessellator=None, ifc=None) -> GeometryResult(model: GeometryModel, meshes, geometry_dir,
geometry_path, report_path)`. Input = the M01 Building Data Model + the original IFC. Output = one
cleaned triangle mesh per geometry element (metres, Z up), keyed by BIM GlobalId.

| File | Responsibility |
|---|---|
| `modules/geometry/meshops.py` | pure numpy: transforms, welding, degenerate/unreferenced removal, orientation, watertightness, fingerprint, PLY I/O |
| `modules/geometry/materials.py` | traceable IFC-material -> radio-class mapping (`configs/materials.yaml`) |
| `modules/geometry/tessellate.py` | IfcOpenShell tessellation (world coordinates, metres) |
| `modules/geometry/pipeline.py` | orchestration, validation, recentring, duplicates, persistence |
| `modules/geometry/schemas.py`, `report.py` | `GeometryModel` (pydantic) and markdown report |
| `scripts/build_geometry.py` | CLI: IFC -> M01 ingest -> M02 geometry |

**Coordinate system:** metres, Z up, right-handed, IFC world coordinates (placements applied, no
map conversion). If coordinates exceed `geometry.recenter_threshold_m` (mode `auto`) all meshes are
shifted and `coordinate_system.origin_offset_m` is stored: `world_m = mesh_m + origin_offset_m`.

**Per element:** status (`ok | repaired | invalid | missing | failed`), role (`solid` obstructs radio
waves, `volume` = IfcSpace), bbox, area, volume (closed meshes only), repairs performed, material
assignment (always an assumption), `include_in_radio_scene` + `excluded_reason`, issues.

**Codes:** error - `EMPTY_MESH`, `NON_FINITE_VERTEX`, `FACE_INDEX_OUT_OF_RANGE`, `MALFORMED_MESH`,
`EMPTY_AFTER_CLEANING`, `TESSELLATION_FAILED`; warning - `MISSING_GEOMETRY`, `DUPLICATE_GEOMETRY`,
`INCONSISTENT_ORIENTATION`, `SUSPICIOUS_SIZE`, `PLACEMENT_MISMATCH`, `UNMAPPED_MATERIAL`;
info - `NO_OWN_GEOMETRY` (curtain walls), `NOT_WATERTIGHT`, `NON_MANIFOLD_EDGES`, `COMPOSITE_MATERIAL`.

**Run:**
```bash
python scripts/build_geometry.py tests/fixtures/real_ifc/BuildingBIMModel.ifc
pytest tests/unit/test_geometry_* -v                  # no IfcOpenShell needed
pytest tests/integration/test_geometry_pipeline.py    # synthetic IFC, exact boxes
pytest tests/integration/test_geometry_real_ifc.py    # real building acceptance
```


## M03 - Spatial reasoning engine

**Contract:** `build_spatial_graph(model: BuildingModel, geometry: GeometryModel, meshes, *, settings,
geometry_dir) -> SpatialEngine`. Inputs = M01 model + M02 geometry/meshes. Output = a typed, validated
graph (networkx `MultiDiGraph`) plus a query API; `engine.save(storage)` writes
`storage/spatial/<building_id>/spatial_graph.json`, `SpatialEngine.load(storage, building_id)` reloads it
(re-validating every node and edge; meshes are read lazily from `storage/geometry/<building_id>`).

| File | Responsibility |
|---|---|
| `modules/spatial/graph.py` | node kinds, relation registry (allowed endpoints + provenance), validated add_node/add_edge, JSON |
| `modules/spatial/geom.py` | pure numpy: point-in-mesh (3-ray majority), segment-mesh crossings, probes |
| `modules/spatial/builder.py` | IFC relations -> edges (`ifc`); nesting, room sides, adjacency, doors -> edges (`geometry`) |
| `modules/spatial/engine.py` | query API, access points, persistence |
| `modules/spatial/schemas.py`, `errors.py` | result models and typed errors |
| `scripts/build_spatial.py` | CLI: IFC -> M01 -> M02 -> M03 |

**Relations** (provenance in brackets): `aggregates`, `contains`, `hosted_in`, `connects_to` [ifc];
`bounds_space` [ifc or geometry]; `inside_space`, `nested_in`, `adjacent_to`, `door_connects`, `located_in`
[geometry]. Symmetric relations are stored once (canonical order). Geometry edges carry `probes`/`fraction`
and `method`. Semantic (IFC) and geometric inference are never mixed: filter with `provenance=`.

**Query API** (all positions in metres, `frame="world"` by default, `"mesh"` = M02 frame):
`get_element_by_global_id`, `get_room_details`, `get_adjacent_rooms(via=any|wall|door|window)`,
`get_connected_spaces(max_hops)`, `get_elements_in_room(bounding|inside|all)`, `get_nearby_access_points`,
`get_spatial_relationships(relation, direction, provenance)`, `find_elements_between_positions`,
plus `locate_point`, `spaces_containing`, `resolve_room`, `add_access_point`, `remove_access_point`.

**Errors** (never silent guesses): `ElementNotFoundError`, `NotARoomError`, `AmbiguousRoomError`
(carries the candidates), `InvalidRelationshipError`, `InvalidPositionError`, `GraphError`, `SpatialError`.

**How room relations are derived** (this IFC has no `IfcRelSpaceBoundary`): a point belongs to the
SMALLEST space containing it; for every wall/door/window, probe points are placed just outside both faces
at many positions along the element and located; a pair of different rooms is one observation; a relation
is asserted from `min_probe_hits` observations. Obstruction queries use the actual meshes.

**Run:**
```bash
python scripts/build_spatial.py tests/fixtures/real_ifc/BuildingBIMModel.ifc
pytest tests/unit/test_spatial_* -v                      # no IFC needed
pytest tests/integration/test_spatial_engine.py          # synthetic building, hand-checked
pytest tests/integration/test_spatial_real_ifc.py        # real building acceptance
```

## M04 - Radio scene builder

**Contract:** `SceneBuilder(storage_root, project_root).build(building_id, SceneConfig) -> BuildResult`
(`manifest: SceneManifest`, `scene_dir`). Inputs = M02 geometry (+ optional M01 building.json for storeys and
names) + `configs/scene.yaml` + `configs/radio_materials.yaml`. Output = `storage/scenes/<building_id>/<scene_id>/`
(Mitsuba 3 XML for `sionna.rt.load_scene(..., merge_shapes=False)` + manifest). Sionna boundary:
`modules/scene/sionna_loader.py` (`load_in_sionna`, `preview_radio_map`). Full specification, validation codes
and r2 changes: `docs/modules/M04_radio_scene_builder.md`.

## M05 - Radio simulation engine

**Contract:** `SimulationEngine(storage_root).run(building_id, scene_id=None, settings) -> SimulationResult`,
`reproduce(simulation_id)`. Input = M04 scene package; output = `storage/simulations/<building_id>/<simulation_id>/`
(`simulation.json`, `radiomap.npz`, report). Sionna boundary: `modules/radio/solver.py`. Metric definitions:
`docs/simulation_methodology.md`. Details: `docs/modules/M05_radio_simulation.md`.

## M06 - Measurements & reconstruction

**Contract:** `import_csv(...) -> MeasurementSet`, `sample_from_simulation(...) -> MeasurementSet (SIMULATED)`,
`ReconstructionEngine(storage).run(set_id, settings, reference_simulation_id=None) -> ReconstructionResult`,
`.experiment(simulation_id, ExperimentSettings)`. Method: `docs/reconstruction_methodology.md`; details:
`docs/modules/M06_measurements_reconstruction.md`.

## M07 - Scenario management

**Contract:** `ScenarioManager(storage).ensure_baseline(building_id)`, `.create(building_id, parent_id, modifications,
name) -> ScenarioRecord` (or `ScenarioValidationError`, nothing stored), `.validate`, `.load` (integrity-checked),
`.lineage`, `.diff`, `.reproduce`, `.select`, `.simulations`, `.build_scene(id, scene_config, reference_grid)`;
`compare_simulations(storage, before_sim, after_sim) -> ComparisonRecord`. Operations: `set_door_state`,
`add_partition`, `remove_partition`. Output: `storage/scenarios/<building_id>/<scenario_id>/` and
`storage/comparisons/<building_id>/<comparison_id>/`. Details: `docs/modules/M07_scenario_management.md`.
