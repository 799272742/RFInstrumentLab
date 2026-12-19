from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1]

def test_current_calibration_manifest():
    d=yaml.safe_load((ROOT/"calibration/calibration_manifest.yaml").read_text(encoding="utf-8"))
    assert len(d["current_records"])==3
    for item in d["current_records"]: assert (ROOT/"calibration"/item["path"]).exists()

def test_step09_boundary_observation_is_preserved():
    d=yaml.safe_load((ROOT/"calibration/03_direct_chain/step09_direct_chain_baseline_20260725.yaml").read_text(encoding="utf-8"))
    assert d["boundary_observation"]["crosses_4096_sample_boundary"] is True
