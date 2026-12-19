from __future__ import annotations

import os

from dpd_lab._verified_core.common.config import clear_config_cache
from dpd_lab._verified_core.instruments.upo import evaluate_waveform_quality
from dpd_lab._verified_core.pipelines.cw_power_calibration import (
    load_cw_power_calibration_config,
)
from dpd_lab._verified_core.pipelines.three_instrument_cw import (
    load_three_instrument_cw_config,
)


def _activate(step: str, task: str) -> None:
    os.environ["DPD_LAB_ACTIVE_STEP"] = step
    os.environ["DPD_LAB_ACTIVE_TASK"] = task
    clear_config_cache()


def _healthy_amplitude_with_bad_short_fft() -> dict[str, float | int]:
    return {
        "raw_code_unique_count": 733,
        "invalid_word_sentinel_fraction": 0.0,
        "voltage_peak_to_peak_v": 0.0147,
        "voltage_ac_rms_v": 0.00483,
        "estimated_frequency_hz": 9_727_018.0,
        "frequency_error_hz": -3_832_982.0,
    }


def test_step05_short_record_uses_uts_for_frequency_authority() -> None:
    _activate("step05", "three_instrument_cw")
    profile = load_three_instrument_cw_config().upo_profile
    assert profile.waveform_mode == "NORMAL"
    assert profile.validate_carrier_frequency is False
    assert evaluate_waveform_quality(_healthy_amplitude_with_bad_short_fft(), profile) == []


def test_step07_short_record_uses_uts_for_frequency_authority() -> None:
    _activate("step07", "three_power_points")
    profile = load_cw_power_calibration_config().upo_profile
    assert profile.waveform_mode == "NORMAL"
    assert profile.validate_carrier_frequency is False
    assert evaluate_waveform_quality(_healthy_amplitude_with_bad_short_fft(), profile) == []
