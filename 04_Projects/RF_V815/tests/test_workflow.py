from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from dpd_lab.workflows.main_chain import (
    _prepare_config_tree,
    _validate_workflow_config,
)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / "config/workflows/main_chain_step01_to_step09.yaml"


def _load() -> dict:
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def test_workflow_has_nine_fixed_chain_jobs(tmp_path):
    cfg = _load()
    assert [job["step_id"] for job in cfg["jobs"]] == [f"step{index:02d}" for index in range(1, 10)]
    _validate_workflow_config(cfg)
    _prepare_config_tree(cfg, tmp_path)
    assert (tmp_path / "03_calibration/step09_direct_chain_baseline.yaml").exists()


def test_workflow_does_not_include_auxiliary_instruments():
    text = WORKFLOW_PATH.read_text(encoding="utf-8").lower()
    assert "n5171b" not in text
    assert "dsox" not in text


def test_handover_defaults_to_offline():
    cfg = _load()
    assert cfg["workflow"]["mode"] == "dry_run"
    assert cfg["workflow"]["start_from_step"] == "step01"
    assert len(cfg["safety"]) == 11 and all(value is False for value in cfg["safety"].values())
    _validate_workflow_config(cfg)


def test_live_workflow_rejects_missing_confirmations_before_hardware_io():
    cfg = deepcopy(_load())
    cfg["workflow"]["mode"] = "live_low_power"
    cfg["safety"] = dict.fromkeys(cfg["safety"], True)
    cfg["safety"]["physical_connection_confirmed"] = False
    with pytest.raises(RuntimeError, match="真机安全确认未完成"):
        _validate_workflow_config(cfg)


def test_live_workflow_maps_fixed_chain_safety_to_each_step(tmp_path):
    cfg = deepcopy(_load())
    cfg["workflow"]["mode"] = "live_low_power"
    for key in cfg["safety"]:
        cfg["safety"][key] = True
    _validate_workflow_config(cfg)
    _prepare_config_tree(cfg, tmp_path)

    step01 = yaml.safe_load((tmp_path / "01_single_instrument/step01_vxg.yaml").read_text(encoding="utf-8"))
    step02 = yaml.safe_load((tmp_path / "01_single_instrument/step02_uts3036a.yaml").read_text(encoding="utf-8"))
    step03 = yaml.safe_load((tmp_path / "01_single_instrument/step03_upo2104hd.yaml").read_text(encoding="utf-8"))
    step04 = yaml.safe_load((tmp_path / "02_joint_debug/step04_vxg_uts_cw.yaml").read_text(encoding="utf-8"))

    assert step01["run"]["mode"] == "live_low_power"
    assert step01["step"]["active_task"] == "iq_upload"
    assert step01["tasks"]["iq_upload"]["allow_nonvolatile_upload"] is True
    assert step01["safety"]["physical_connection_confirmed"] is True
    assert step01["safety"]["termination_confirmed"] is True
    # Step01 only verifies upload/select/delete and must not turn Signal/RF on.
    assert step01["safety"]["allow_rf_output"] is False

    assert step02["safety"]["enable_rf_output"] is True
    assert step02["safety"]["allow_nonvolatile_upload"] is True
    assert step03["safety"]["allow_vxg_rf_output"] is True
    assert step03["safety"]["allow_scope_configuration_and_capture"] is True
    assert step04["safety"]["enable_rf_output"] is True
    assert step04["safety"]["termination_confirmed"] is True


def test_workflow_rejects_missing_or_reordered_job():
    cfg = _load()
    cfg["jobs"][0], cfg["jobs"][1] = cfg["jobs"][1], cfg["jobs"][0]
    with pytest.raises(ValueError, match="Step01～Step09"):
        _validate_workflow_config(cfg)


def test_child_output_is_streamed_and_saved(tmp_path, capsys):
    from dpd_lab.workflows.main_chain import _run_child_streaming
    import os
    import sys

    log_path = tmp_path / "child.log"
    return_code, timed_out = _run_child_streaming(
        [sys.executable, "-u", "-c", "print('VISIBLE_WORKFLOW_OUTPUT', flush=True)"],
        cwd=ROOT,
        env=os.environ.copy(),
        log_path=log_path,
        timeout_s=10.0,
    )
    assert return_code == 0
    assert timed_out is False
    assert "VISIBLE_WORKFLOW_OUTPUT" in capsys.readouterr().out
    assert "VISIBLE_WORKFLOW_OUTPUT" in log_path.read_text(encoding="utf-8")
