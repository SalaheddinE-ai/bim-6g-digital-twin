
## Radio scene (M04)

```bash
python scripts/build_scene.py                                  # building auto-detected, configs/scene.yaml
python scripts/build_scene.py --load-sionna --preview          # + real Sionna RT load and small radio-map smoke test
# -> storage/scenes/<building_id>/<scene_id>/{scene.xml, scene_manifest.json, validation_report.md, ...}
```
Radio materials (ITU type + thickness) live in `configs/radio_materials.yaml` and are ASSUMPTIONS until confirmed.
Sionna RT is installed separately: `uv pip install -r requirements-sionna.txt`. See `docs/modules/M04_radio_scene_builder.md`
and `docs/decisions/ADR-M04-radio-scene-format.md`.
