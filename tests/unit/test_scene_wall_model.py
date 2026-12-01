"""M04 r4 - wall model: calibrated per-face thickness so that a closed BIM solid (two faces)
loses what ONE ITU-R P.2040 slab loses (M05 validation found 2.0x the dB loss with `full`)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from pydantic import ValidationError

from modules.scene import p2040
from modules.scene.builder import SceneBuilder
from modules.scene.schemas import SceneConfig
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
BID = "bld_synthetic01"
CASES = [("concrete", 0.20), ("plasterboard", 0.10), ("wood", 0.04), ("glass", 0.02),
         ("brick", 0.15), ("ceiling_board", 0.02)]


@pytest.mark.parametrize("itu,d", CASES)
def test_two_faces_equal_one_slab_at_normal_incidence(itu, d):
    deff, how = p2040.calibrated_thickness(itu, d, 5e9)
    assert how == "calibrated" and 0 < deff < d
    assert p2040.two_face_loss_db(itu, deff, 5e9) == pytest.approx(p2040.slab_loss_db(itu, d, 5e9), abs=1e-6)


def test_values_observed_in_m05_validation():
    """Sionna measured (user's machine, 5 GHz): plane = P.2040 within 0.02 dB; solid_half = 26.251 dB
    for 0.2 m concrete. The analytic two-face model must reproduce that half-thickness value."""
    assert p2040.slab_loss_db("concrete", 0.2, 5e9) == pytest.approx(24.699, abs=0.05)
    assert p2040.two_face_loss_db("concrete", 0.1, 5e9) == pytest.approx(26.251, abs=0.05)
    assert p2040.two_face_loss_db("plasterboard", 0.05, 5e9) == pytest.approx(4.849, abs=0.05)
    assert p2040.two_face_loss_db("glass", 0.01, 5e9) == pytest.approx(2.471, abs=0.05)


def test_opaque_and_transparent_materials():
    assert p2040.calibrated_thickness("metal", 0.01, 5e9) == (0.005, "opaque_half")
    assert p2040.calibrated_thickness("vacuum", 0.2, 5e9) == (0.1, "transparent")


def test_calibration_is_exact_at_the_scene_frequency_and_polarization_symmetry():
    for f in (2.4e9, 3.5e9, 5e9, 6e9, 28e9):
        for itu, d in CASES:
            deff = p2040.calibrated_thickness(itu, d, f)[0]
            assert p2040.two_face_loss_db(itu, deff, f) == pytest.approx(p2040.slab_loss_db(itu, d, f), abs=1e-6)
    assert abs(p2040.slab_transmission("concrete", 0.2, 5e9, 0.0, "TE")) == pytest.approx(
        abs(p2040.slab_transmission("concrete", 0.2, 5e9, 0.0, "TM")))


def test_oblique_error_is_reported_not_hidden():
    deff = p2040.calibrated_thickness("concrete", 0.2, 5e9)[0]
    err = p2040.oblique_errors_db("concrete", 0.2, deff, 5e9)
    assert err["0deg"] == pytest.approx(0.0, abs=1e-3) and abs(err["60deg"]) > 1.0


# ----------------------------------------------------------------- builder integration
def _build(tmp_path, wall_model=None, freq=5e9):
    make_two_room_building(tmp_path, BID)
    d = two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml"))
    d["simulation"] = {"frequency_hz": freq}
    if wall_model:
        d["wall_model"] = wall_model
    return SceneBuilder(tmp_path, ROOT).build(BID, SceneConfig.model_validate(d))


def _xml_thickness(res) -> dict[str, float]:
    root = ET.parse(res.scene_dir / "scene.xml").getroot()
    return {b.get("id"): float(b.find("float[@name='thickness']").get("value")) for b in root.iter("bsdf")}


def test_default_wall_model_is_calibrated(tmp_path):
    res = _build(tmp_path)
    assert res.ok
    xml = _xml_thickness(res)
    for r in res.manifest.radio_materials:
        assert r.wall_model == "calibrated" and r.calibration == "calibrated"
        assert xml[r.material_id] == pytest.approx(r.thickness_m, rel=1e-5)
        assert r.thickness_m == pytest.approx(p2040.calibrated_thickness(r.itu_type, r.nominal_thickness_m, 5e9)[0])
        assert r.two_face_loss_db == pytest.approx(r.target_loss_db, abs=1e-3)
        assert set(r.oblique_error_db) == {"0deg", "30deg", "45deg", "60deg"}
    assert "Wall model: `calibrated`" in (res.scene_dir / "validation_report.md").read_text()


@pytest.mark.parametrize("model,factor", [("half", 0.5), ("full", 1.0)])
def test_half_and_full_models(tmp_path, model, factor):
    res = _build(tmp_path, model)
    xml = _xml_thickness(res)
    for r in res.manifest.radio_materials:
        assert r.wall_model == model and r.calibration is None
        assert xml[r.material_id] == pytest.approx(factor * r.nominal_thickness_m, rel=1e-5)
    if model == "full":  # documents the double counting
        r = next(r for r in res.manifest.radio_materials if r.itu_type == "concrete")
        assert r.two_face_loss_db == pytest.approx(2 * r.target_loss_db, abs=1e-3)


def test_wall_model_changes_scene_id_and_uses_scene_frequency(tmp_path):
    ids = {m: _build(tmp_path / m, m).manifest.scene_id for m in ("calibrated", "half", "full")}
    assert len(set(ids.values())) == 3
    m35 = _build(tmp_path / "f35", freq=3.5e9).manifest  # calibrated at the scene's own frequency
    for r in m35.radio_materials:
        assert r.thickness_m == pytest.approx(
            p2040.calibrated_thickness(r.itu_type, r.nominal_thickness_m, 3.5e9)[0], rel=1e-6)


def test_invalid_wall_model_rejected():
    d = two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml"))
    d["wall_model"] = "quarter"
    with pytest.raises(ValidationError):
        SceneConfig.model_validate(d)


def test_repo_scene_configs():
    from modules.scene.builder import load_config

    main = load_config(ROOT / "configs" / "scene.yaml")
    assert main.wall_model == "calibrated" and main.transmitters[0].position == (11.68, 25.85, 2.5)
    elec = load_config(ROOT / "configs" / "scene_ap_electrical.yaml")
    assert elec.transmitters[0].position == (22.7, 46.0, 2.5)
    assert elec.ray_tracing == main.ray_tracing  # fair comparison between AP positions
