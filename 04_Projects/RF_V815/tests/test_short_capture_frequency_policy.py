from __future__ import annotations

import os

from dpd_lab._verified_core.common.config import clear_config_cache
from dpd_lab._verified_core.instruments.upo import (
    evaluate_waveform_quality,
    load_uni_t_upo2104hd_capture_profile,
)


def _activate(task: str) -> None:
    os.environ["DPD_LAB_ACTIVE_STEP"] = "step03"
    os.environ["DPD_LAB_ACTIVE_TASK"] = task
    clear_config_cache()


def _healthy_metrics_with_bad_short_fft() -> dict[str, float | int]:
    return {
        "raw_code_unique_count": 500,
        "invalid_word_sentinel_fraction": 0.0,
        "voltage_peak_to_peak_v": 0.014,
        "voltage_ac_rms_v": 0.0048,
        "estimated_frequency_hz": 10_182_311.0,
        "frequency_error_hz": -3_377_689.0,
    }


def test_short_capture_treats_frequency_as_diagnostic_only() -> None:
    _activate("short_capture")
    profile = load_uni_t_upo2104hd_capture_profile(profile_name_override="screen_short")
    assert profile.validate_carrier_frequency is False
    assert evaluate_waveform_quality(_healthy_metrics_with_bad_short_fft(), profile) == []


def test_raw_500k_still_enforces_frequency_quality() -> None:
    _activate("raw_500k")
    profile = load_uni_t_upo2104hd_capture_profile(profile_name_override="raw_500k")
    assert profile.validate_carrier_frequency is True
    failures = evaluate_waveform_quality(_healthy_metrics_with_bad_short_fft(), profile)
    assert any("载波频率误差超限" in item for item in failures)
