# -*- coding: utf-8 -*-
from pathlib import Path

import yaml

from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab.workflows.main_chain import _validate_workflow_config


def test_run_logger_compacts_portably_long_filename(tmp_path: Path) -> None:
    directory = tmp_path
    for index in range(5):
        directory = directory / ("very_long_result_directory_" + str(index))
    logger = RunLogger(directory, "extremely_long_instrument_and_workflow_prefix_" * 4)
    try:
        assert logger.text_path.exists()
        assert logger.csv_path.exists()
        assert len(str(logger.text_path)) <= 248
        assert len(str(logger.csv_path)) <= 248
    finally:
        logger.close()


def test_workflow_accepts_resume_from_step04() -> None:
    root = Path(__file__).resolve().parents[1]
    path = root / "config/workflows/main_chain_step01_to_step09.yaml"
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["workflow"]["start_from_step"] = "step04"
    _validate_workflow_config(cfg)


def test_step04_pipeline_uses_short_portable_group_names() -> None:
    root = Path(__file__).resolve().parents[1]
    text = (root / "dpd_lab/_verified_core/pipelines/vxg_uts_cw.py").read_text(encoding="utf-8")
    assert 'result_name = "vxg_uts_cw"' in text
    assert "cw_workflow_config" not in text
