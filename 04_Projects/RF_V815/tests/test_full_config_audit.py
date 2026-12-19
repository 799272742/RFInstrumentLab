from __future__ import annotations

import os
import numpy as np

from dpd_lab._verified_core.common.config import clear_config_cache
from dpd_lab._verified_core.instruments.uts_iq_scan import (
    UniTUts3036AIQSpectrumAutomaticConfig,
    drain_uni_t_uts3036a_scan_errors,
)
from dpd_lab._verified_core.pipelines.cw_power_calibration import (
    load_cw_power_calibration_config,
)
from dpd_lab._verified_core.pipelines.three_instrument_cw import (
    calculate_scope_ac_power_metrics,
    calculate_validated_scope_metrics,
    load_three_instrument_cw_config,
)


class NoQueryUTS:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def query(self, command: str) -> str:
        self.queries.append(command)
        raise AssertionError(f"禁用的错误查询不应发送到UTS3036A：{command}")


def _automatic_config(error_query: str) -> UniTUts3036AIQSpectrumAutomaticConfig:
    return UniTUts3036AIQSpectrumAutomaticConfig(
        center_frequency_hz=13_560_000.0,
        attenuation_auto=False,
        attenuation_db=10,
        preamplifier_enabled=False,
        average_enabled=False,
        trigger_source="FREE",
        transfer_format="ASC8",
        fft_window="HANNING",
        final_continuous_state=True,
        control_timeout_ms=15_000,
        error_query=error_query,
        maximum_error_reads=20,
    )


def activate(monkeypatch, step_id: str, task: str) -> None:
    monkeypatch.setenv("DPD_LAB_ACTIVE_STEP", step_id)
    monkeypatch.setenv("DPD_LAB_ACTIVE_TASK", task)
    clear_config_cache()


def test_uts_disabled_error_query_performs_zero_io() -> None:
    instrument = NoQueryUTS()
    assert drain_uni_t_uts3036a_scan_errors(instrument, _automatic_config("DISABLED")) == []
    assert instrument.queries == []


def test_three_instrument_and_power_calibration_profiles_construct(monkeypatch) -> None:
    activate(monkeypatch, "step05", "three_instrument_cw")
    joint = load_three_instrument_cw_config()
    assert joint.upo_profile.minimum_raw_unique_count == 8
    assert joint.upo_profile.reset_normal_waveform_window is True

    activate(monkeypatch, "step07", "three_power_points")
    power = load_cw_power_calibration_config()
    assert power.upo_profile.minimum_raw_unique_count == 8
    assert power.upo_profile.reset_normal_waveform_window is True


def test_joint_scope_quality_gate_rejects_all_ffff(monkeypatch) -> None:
    activate(monkeypatch, "step05", "three_instrument_cw")
    profile = load_three_instrument_cw_config().upo_profile
    points = 2500
    time_s = np.arange(points, dtype=np.float64) / 312_500_000.0
    raw_codes = np.full(points, -1, dtype=np.int16)
    voltage_v = np.zeros(points, dtype=np.float64)
    metrics, failures = calculate_validated_scope_metrics(
        raw_codes, time_s, voltage_v, profile, 50.0
    )
    assert metrics["scope_waveform_quality_ok"] is False
    assert failures


def test_joint_scope_utilization_uses_robust_percentile() -> None:
    values = 0.01 * np.sin(np.linspace(0.0, 100.0, 10_000, endpoint=False))
    values[0] = 1.0
    metrics = calculate_scope_ac_power_metrics(values, 50.0, 0.01)
    assert metrics["scope_vertical_utilization"] < 0.30
    assert metrics["scope_vertical_utilization_absolute_max"] > 20.0


def test_all_main_and_aux_runtime_builders_construct(monkeypatch) -> None:
    from dpd_lab._verified_core.instruments.dsox import (
        load_keysight_dsox3104t_capture_profile,
        load_keysight_dsox3104t_resource,
    )
    from dpd_lab._verified_core.instruments.n5171b import load_keysight_n5171b_runtime_config
    from dpd_lab._verified_core.instruments.upo import (
        load_uni_t_upo2104hd_capture_profile,
        load_uni_t_upo2104hd_resource,
    )
    from dpd_lab._verified_core.instruments.uts_dpd_spectrum import load_uni_t_uts3036a_dpd_spectrum_runtime_config
    from dpd_lab._verified_core.instruments.uts_spectrum import load_uni_t_uts3036a_carrier_trace_runtime_config
    from dpd_lab._verified_core.instruments.vxg_cw import load_keysight_m9484c_vxg_runtime_config
    from dpd_lab._verified_core.instruments.vxg_iq import load_keysight_m9484c_vxg_iq_runtime_config
    from dpd_lab._verified_core.pipelines.vxg_uts_cw import load_vxg_uts_cw_config
    from dpd_lab._verified_core.common.config import (
        get_iq_record_scan_config,
        get_periodic_iq_alignment_config,
        get_unique_iq_alignment_config,
    )
    from dpd_lab._verified_core.pipelines.periodic_iq_alignment import (
        _build_uts_automatic_config as periodic_uts_automatic,
        _build_vxg_runtime as periodic_vxg_runtime,
        _uts_capture_config as periodic_uts_capture,
    )
    from dpd_lab._verified_core.pipelines.unique_iq_alignment import (
        _build_uts_automatic_config as unique_uts_automatic,
        _build_vxg_runtime as unique_vxg_runtime,
        _uts_capture_config as unique_uts_capture,
    )
    from dpd_lab._verified_core.pipelines.uts_iq_record_scan import (
        _build_uts_automatic_config as scan_uts_automatic,
        _build_uts_capture_config as scan_uts_capture,
        _build_vxg_runtime as scan_vxg_runtime,
    )

    activate(monkeypatch, "step01", "safe_cw")
    load_keysight_m9484c_vxg_runtime_config()
    activate(monkeypatch, "step01", "iq_upload")
    load_keysight_m9484c_vxg_iq_runtime_config()

    activate(monkeypatch, "step02", "carrier_spectrum")
    load_uni_t_uts3036a_carrier_trace_runtime_config()
    activate(monkeypatch, "step02", "harmonic_measurement")
    load_uni_t_uts3036a_dpd_spectrum_runtime_config()
    activate(monkeypatch, "step02", "stability_measurement")
    load_uni_t_uts3036a_dpd_spectrum_runtime_config()

    for task, profile in (("short_capture", "screen_short"), ("raw_500k", "raw_500k"), ("raw_5m", "raw_5m")):
        activate(monkeypatch, "step03", task)
        load_uni_t_upo2104hd_resource()
        loaded = load_uni_t_upo2104hd_capture_profile(profile_name_override=profile)
        assert loaded.name == profile

    activate(monkeypatch, "step04", "multi_power_cw")
    load_vxg_uts_cw_config()
    activate(monkeypatch, "step05", "three_instrument_cw")
    load_three_instrument_cw_config()
    activate(monkeypatch, "step07", "three_power_points")
    load_cw_power_calibration_config()

    activate(monkeypatch, "step02", "iq_record_scan")
    section = get_iq_record_scan_config()
    scan_vxg_runtime(section); scan_uts_automatic(section); scan_uts_capture(section)

    for step_id, task in (("step02", "periodic_iq_alignment"), ("step08", "periodic_alignment")):
        activate(monkeypatch, step_id, task)
        section = get_periodic_iq_alignment_config()
        periodic_vxg_runtime(section); periodic_uts_automatic(section); periodic_uts_capture(section)

    for step_id, task in (("step02", "unique_iq_alignment"), ("step06", "unique_iq_acceptance"), ("step09", "unique_alignment")):
        activate(monkeypatch, step_id, task)
        section = get_unique_iq_alignment_config()
        unique_vxg_runtime(section); unique_uts_automatic(section); unique_uts_capture(section)

    activate(monkeypatch, "n5171b", "safe_cw")
    load_keysight_n5171b_runtime_config()
    for task, profile in (("short_capture", "short_validation"), ("long_capture", "long_1ms"), ("maximum_depth", "maximum_depth")):
        activate(monkeypatch, "dsox3104t", task)
        load_keysight_dsox3104t_resource()
        load_keysight_dsox3104t_capture_profile(profile)


def test_step03_active_task_selects_expected_profile(monkeypatch) -> None:
    from dpd_lab._verified_core.common.config import get_uni_t_upo2104hd_rf_waveform_config

    activate(monkeypatch, "step03", "short_capture")
    short_cfg = get_uni_t_upo2104hd_rf_waveform_config()
    assert short_cfg["profile"] == "screen_short"

    activate(monkeypatch, "step03", "raw_500k")
    raw_cfg = get_uni_t_upo2104hd_rf_waveform_config()
    assert raw_cfg["profile"] == "raw_500k"
