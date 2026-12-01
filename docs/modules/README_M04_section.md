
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
`configs/radio_materials.yaml` and are ASSUMPTIONS until confirmed. Sionna RT 2.2.0 is in `requirements.lock`
(or `uv pip install -r requirements-sionna.txt`). See `docs/modules/M04_radio_scene_builder.md` and
`docs/decisions/ADR-M04-radio-scene-format.md`.
