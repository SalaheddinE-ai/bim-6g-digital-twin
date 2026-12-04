# BIM-6G Electromagnetic Digital Twin

IFC/BIM building models + Sionna RT radio simulation + sparse-measurement reconstruction +
LLM assistant (hybrid RAG, tool calling). Research demonstrator, built module by module
(M00 to M10). Current module: **M07 - Scenario management** (M00-M06 done; M05 reference simulation `sim_20261201T171333550686_eab987a3`).

## Quick start (WSL2 Ubuntu, Python 3.12 via uv)

```bash
cd ~/projects/bim-6g-digital-twin
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r requirements.lock
cp .env.example .env
python scripts/check_env.py          # environment report
python -m pytest                      # full M00 test suite
uvicorn backend.main:app --reload     # http://127.0.0.1:8000/docs
```

## Status labels used everywhere

PASS (tested OK) | FAIL (ran and failed) | BLOCKED (cannot run, external/environment issue) |
NOT RUN | PARTIAL. A skipped test whose reason starts with `BLOCKED:` is reported as BLOCKED.

## Layout

`apps/` UI (M10) | `backend/` API + config + logging | `modules/` engineering modules |
`database/` persistence (later) | `storage/` generated files (git-ignored) | `configs/` YAML |
`tests/{unit,integration,end_to_end,fixtures}` | `docs/` | `scripts/` | `notebooks/`

See `docs/` for architecture, dependency report, limitations and decision records.


## M01 - IFC ingestion

```bash
pytest tests/unit/test_bim_* -v
python scripts/ingest_ifc.py tests/fixtures/real_ifc/*.ifc --samples-dir docs/samples
```
See `docs/module_specifications.md` and `docs/decisions/ADR-004-bim-data-model.md`.

## Geometry (M02)

```bash
python scripts/build_geometry.py tests/fixtures/real_ifc/BuildingBIMModel.ifc
# -> storage/geometry/<building_id>/{geometry.json, meshes/*.ply, validation_report.md}
```
Material classes in `configs/materials.yaml` are ASSUMPTIONS until confirmed (see docs/limitations.md).

## Spatial graph (M03)

```bash
python scripts/build_spatial.py tests/fixtures/real_ifc/BuildingBIMModel.ifc
# -> storage/spatial/<building_id>/spatial_graph.json
```
```python
from modules.spatial.engine import SpatialEngine
eng = SpatialEngine.load("storage", "<building_id>")
eng.get_room_details("123"); eng.get_connected_spaces("123")
eng.add_access_point("AP_001", (22.7, 46.0, 2.5))
eng.find_elements_between_positions((22.7, 46.0, 2.5), (30.0, 40.0, 1.2))
```
Room relations are derived from geometry and labelled `provenance="geometry"` (see docs/limitations.md).

## Radio scene (M04)

```bash
python scripts/build_scene.py                                  # building auto-detected, configs/scene.yaml
python scripts/build_scene.py --load-sionna --preview          # + real Sionna RT load and small radio-map smoke test
# -> storage/scenes/<building_id>/<scene_id>/{scene.xml, scene_manifest.json, validation_report.md, ...}
pytest tests/unit/test_scene_* tests/integration/test_scene_* -v -rs
```
Inputs: M02 geometry (radio class = `material.em_material`) + M01 `building.json` (storeys, names).
The receiver plane sits `height_m` above the storey of the first transmitter (or `receiver_grid.storey` /
`floor_z_m` in `configs/scene.yaml`). Radio materials (ITU type + thickness) live in
`configs/radio_materials.yaml` and are ASSUMPTIONS until confirmed. `wall_model: calibrated` (default) corrects the
double wall crossing of BIM solids (see `docs/simulation_methodology.md`). Sionna RT 2.2.0 is in `requirements.lock`
(or `uv pip install -r requirements-sionna.txt`). See `docs/modules/M04_radio_scene_builder.md` and
`docs/decisions/ADR-M04-radio-scene-format.md`.

## Radio simulation (M05)

```bash
python scripts/run_simulation.py                       # latest scene; default = reference quality (depth 16, 5 seeds, ~100 s)
python scripts/run_simulation.py --repeats 1           # quick look (~20 s, no uncertainty)
python scripts/run_simulation.py --samples 5000000 --max-depth 6
python scripts/run_simulation.py --reproduce <simulation_id>
python scripts/validate_radio_model.py                 # Friis + single-wall checks vs ITU-R P.2040
python scripts/sweep_simulation.py                     # convergence: 1e7/3e7/1e8 samples x depth 8/12
python scripts/run_simulation.py --repeats 5           # 5 seeds averaged: per-cell error + coverage interval
# -> storage/simulations/<building_id>/<simulation_id>/{simulation.json, radiomap.npz, report.md, radiomap.png}
pytest tests/unit/test_radio_simulation.py tests/integration/test_radio_simulation.py -v -rs
```
Results are SIMULATED on assumed materials. Metric definitions: `docs/simulation_methodology.md`.
GPU (CUDA/OptiX) on WSL2: `bash scripts/setup_optix_wsl.sh` then `python scripts/check_gpu.py` (see `docs/installation.md`).

## Measurements & reconstruction (M06)

```bash
python scripts/reconstruction_experiment.py            # error vs density x lambda x wall mode x noise (latest reference)
python scripts/generate_measurements.py --ratio 0.02 --seed 0           # SIMULATED sparse set from the reference
python scripts/reconstruct.py <set_id>                                 # defaults: weak, lambda 0.01
python scripts/import_measurements.py survey.csv --building-id <id> --tx-id AP_001 --source "walk 2026-12-01"
pytest tests/unit/test_measurements.py tests/unit/test_reconstruction.py tests/integration/test_reconstruction_real.py -v -rs
```
Measurements are labelled REAL or SIMULATED; references are SIMULATED ground truth; outputs are RECONSTRUCTED
ESTIMATES. Method: `docs/reconstruction_methodology.md`.

## Scenario management (M07)

```bash
python scripts/scenario.py baseline                                    # snapshot M02 as scenario 'baseline' (once)
python scripts/scenario.py find --class IfcDoor --near 11.68,25.85,2.5 --storey "01 - Entry Level"
python scripts/scenario.py create --ops-file configs/scenarios/lobby_door_open.yaml
python scripts/scenario.py create --name "lobby split" --add-partition 7.8,21,16.2,21 --storey "01 - Entry Level"
python scripts/scenario.py list | show <id> | diff <a> <b> | verify <id> | select <id>
python scripts/compare_scenarios.py --after <scenario_id>              # M04 scenes + M05 runs (same backend) + delta map
# -> storage/scenarios/<building_id>/<scenario_id>/, storage/comparisons/<building_id>/<comparison_id>/
pytest tests/unit/test_scenarios.py tests/unit/test_scenario_compare.py tests/integration/test_scenarios_real_building.py tests/integration/test_scenarios_sionna.py -v -rs
```
Scenarios are immutable geometry versions; the M02 export is never modified. Differences are SIMULATED.
Details: `docs/modules/M07_scenario_management.md`.

