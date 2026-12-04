# Testing strategy

- `tests/unit`: pure logic, no external components. The Sionna probe is stubbed ONLY in
  `test_backend_resolution.py` (selection logic); this never counts as proof the simulator works.
- `tests/integration`: real components. `test_sionna_probe.py` runs real Sionna RT (marker
  `sionna`); the GPU test (marker `gpu`) is reported BLOCKED when CUDA/OptiX is unusable.
- `tests/end_to_end`: the full workflow (late modules). Never marked PASS if a step is mocked.
- Commands: `python -m pytest` (all), `-m "not gpu"`, `-m sionna`, `-m "not sionna"`.
- Always run with `-ra` (already in config) so skip reasons, including `BLOCKED:`, are visible.

## M00 acceptance criteria

| Criterion | Evidence |
|---|---|
| Environment validation | `scripts/check_env.py` |
| Dependencies reproducible | `requirements.lock` installs in a fresh Python 3.12 venv |
| Configuration loading | `tests/unit/test_config.py` |
| Logging initialisation | `tests/unit/test_logging.py` |
| Application startup | `tests/integration/test_api_health.py` |
| Pytest infrastructure | markers registered, `--strict-markers` |

## Test isolation (lesson from M00 review)

Tests must not depend on the developer's machine. `tests/conftest.py` removes `BIM6G_*`
environment variables and redirects `DEFAULT_ENV_FILE` to a non-existent file, so a real `.env`
cannot change results. (A failing `test_yaml_values_are_used` on the user's machine revealed this:
a copied `.env` set `app.env=dev` and, by design, outranked the YAML value.)

## M02 acceptance criteria

| Criterion | Evidence |
|---|---|
| Mesh extraction, element-ID preservation | `test_geometry_pipeline.py` (exact boxes, GlobalId keys, PLY round trip) |
| Coordinate and unit conversion | same file: identical metre geometry from m / cm / mm files; far-origin recentring with recoverable offset |
| Transformation correctness | `test_geometry_meshops.py` + rotated/translated wall in `test_geometry_pipeline.py` |
| Geometry and invalid-mesh validation | meshops tests + injected NaN / out-of-range / empty / degenerate / failed meshes |
| Missing geometry, duplicates | missing and curtain-wall cases; coincident duplicate excluded from the radio scene |
| Material mapping (traceable, assumptions) | `test_geometry_materials.py` + `test_geometry_sionna_materials.py` (ranges equal Sionna's table) |
| Real building | `test_geometry_real_ifc.py` (accounting, units, levels vs storey elevations, no failures) |

**Mutation check (done once during M02 review):** the code was deliberately broken in 9 ways
(recentring off, duplicates kept, no welding, no normal flip, placement check on all classes, units
ignored, invalid meshes accepted, a material range excluding 5 GHz, ...) and every break made at least
one test fail. Re-run this kind of check whenever a module's tests look "too green".

## M03 acceptance criteria

| Criterion | Evidence |
|---|---|
| Node and edge creation, invalid relationship handling | `test_spatial_graph.py` (registry, kinds, provenance, canonical order, tampered documents) |
| Room adjacency, door-room relationships | `test_spatial_engine.py` (hand-checked building: A-B via W1+D1, B-C, A-N wall only, C unreachable from N) |
| Spatial query correctness, missing element handling | same file + typed errors for unknown/ambiguous/non-room ids, bad positions, bad radius |
| Geometry-validated obstruction | segment crossings, ordering, lengths, column/outer wall/empty path, symmetry |
| Graph serialisation and reload | engine + real building: `to_document()` equal, lazy PLY loading, float32 tolerance |
| Real building | `test_spatial_real_ifc.py` (IFC relations kept, nesting, self-location 116/116, doors 94/100, door-host 99%, door sides 94/94) |

**Mutation check (M03):** 12 deliberate breaks (largest-space location, vote threshold, no door edges,
no canonical order, probes inside the element, wrong inside-length sign, connectivity via adjacency, frame
not converted, kind validation off, ambiguity ignored, crossings not merged, probe cap 80). All are caught.
Two were caught only after adding a test (the ray vote; the cap regression is caught by the real-building test).

## M04 acceptance criteria

| Criterion | Evidence |
|---|---|
| Scene generation, XML consistency, determinism, rebuild from saved config, M02 immutability | `test_scene_builder.py` |
| Config / PLY / ITU band validation, invalid scene rejection | `test_scene_contracts.py`, `test_scene_builder.py` |
| Real M02/M01 contract, material resolution, receiver floor, exact TX check | `test_scene_m02_contract.py` (fixture built with M02 `GeometryModel` + M01 `BuildingModel`) |
| Real building consistency with M02 (objects, material counts, floor, names) | `test_scene_real_building.py` (NOT RUN without storage output) |
| Loaded successfully by Sionna RT (objects, names, materials, thickness, frequency), smoke radio map | `test_scene_sionna.py` + `scripts/build_scene.py --load-sionna --preview` (BLOCKED without Sionna) |

**Mutation check (M04 r2):** 11 deliberate breaks (em_material ignored, include_in_radio_scene ignored, floor =
geometry min, storey picks lowest, origin offset not applied, names not joined, exact TX test off, slab check off,
unmapped class silent, ceiling_board mapping removed, per-object resolution lost) + r3: meshes referenced by
GlobalId file name again, XML `$` guard removed. All 13 caught.
**Lesson (M04 r1):** 57 green tests did not detect three real-data defects because the fixture's JSON layout
was hand-written; fixtures must be produced through the upstream module's schema.
**Lesson (M04 r3):** a format that is only parsed by the external engine (Mitsuba XML) needs a test that runs the
real parser; unit tests of our own writer cannot prove loadability. Engine-specific rules learnt that way get a
cheap unit guard afterwards (here: no `$` in scene.xml).

## M05 acceptance criteria

| Criterion | Evidence |
|---|---|
| Load scene, validate frequency/TX/receivers, reject invalid input | `test_radio_simulation.py` (unit) |
| Execute a small real simulation, valid results, dimensions | `test_radio_simulation.py` (integration, Sionna) |
| Save and reload, reproduce from saved configuration | unit (orchestration) + integration (real re-run) |
| Detect simulation failures | unit (FAILED records, bad solver output) + integration (real engine error) |
| Metric definitions verified | Friis free space, P_tx + PG vs Sionna rss, ITU-R P.2040 slab |
| GPU backend | `test_sionna_probe.py::test_cuda_backend_runs_real_simulation` + `compare_backends.py` |

**Mutation check (M05):** 17 breaks (PG>1 accepted, shape check off, Prx sign, no-signal counted as covered, outdoor
cells in stats, best_tx -1 lost, W->dBm, Friis 4pi->2pi, grid check off, failure not recorded, override ignored,
INVALID scene accepted, space mask off, obstacle mask off, low-signal warning off, P.2040 17.98 constant, P.2040
conductivity exponent). 17 caught; the P.2040 constant was missed at first and caught after adding a
first-principles permittivity test.

**Mutation check (M04 r4 wall model):** 8 breaks (calibrated silently = half, bisection inverted, single face counted,
default full, XML keeps nominal thickness, oblique errors dropped, metal calibrated, TE reflection sign). 8 caught.

**Mutation check (M05 r4 repeats):** 6 breaks (SE without sqrt(k), mean->max, same seed every repeat, lower bound =
upper bound, running mean not cumulative, unknown error treated as 0). 6 caught. Full M05 + wall-model set: 31/31.
**Lesson (M05 r4):** mutation runs must disable Python bytecode caching (`python -B`, `PYTHONDONTWRITEBYTECODE=1`): a
same-size mutation restored within the same second left a stale `.pyc` that kept the mutant alive in later runs.

## M06 acceptance criteria
| Criterion | Evidence |
|---|---|
| CSV loading, coordinate and value validation | `test_measurements.py` |
| Graph construction, connectivity, boundary-aware behaviour | `test_reconstruction.py` (wall modes, components) |
| Reconstruction with synthetic data and missing measurements | `test_reconstruction.py` (harmonic, NaN components) |
| RMSE / MAE calculation | `test_reconstruction.py::test_baselines_and_error_metrics` |
| Performance vs measurement density on the real building | `test_reconstruction_real.py`, `reconstruction_experiment.py` |

**Mutation check (M06):** 14 breaks (aggregation, data weights, Laplacian sign, weak alpha, cut, unobservable->0,
held-out set, RMSE formula, cell mapping, synthetic noise, silent row drop, tamper check, wall crossing test,
ineligible cells). 14 caught.

## M07 acceptance criteria
| Criterion | Evidence |
|---|---|
| Independent original and modified scenarios | `test_create_child_open_door` (M02 and parent trees byte-compared), real-building tests |
| Traceable changes | records: modifications + resolved details, element ids, lineage, geometry versions |
| No silent corruption | atomic creation, ERROR = nothing stored, SHA-256 per file, `BaselineSourceChanged` |
| Reproducibility | `reproduce()` re-applies operations (same geometry hash); deterministic GlobalIds |
| Radio before/after (real engine) | `test_scenarios_sionna.py` (two-room, real Sionna RT), `compare_scenarios.py` |

Orchestration of the comparison is tested with a TEST-ONLY wall-counting solver (Friis + 10 dB per solid crossed),
labelled TEST-ONLY in every output. Real radio effects are only claimed from Sionna RT runs.

**Mutation check (M07):** 23 breaks (door not excluded, door closed by flag instead of restore, external / load-bearing /
hosted rules, partition box orientation, slab underside, outside-building check, double removal, open-mesh overlap,
immutability, file-hash check, baseline source check, ERROR not blocking, grid pinning, grid centre ignored, region
ignoring the after obstacles, seeds / backend / material gates, delta sign, SE combination, GlobalId '$'). 23 caught
(after two test fixes: immutability asserted as ScenarioError, extra-file tamper; partition placed on cell centres).
r2: 4 more (fixed 2.0 instead of Student t, wrong df, improved-but-uncovered = all improved, per-space counts not
masked). 27/27 caught.
