# -*- coding: utf-8 -*-
"""周期I/Q对齐周期校准I/Q生成、对齐质量统计和结果保存。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from dpd_lab._verified_core.processing.periodic_coarse import PeriodicIQAlignmentResult
from dpd_lab._verified_core.processing.periodic_alignment import (
    ContinuousPeriodicIQAlignmentResult,
    align_continuous_periodic_complex_iq,
    continuous_alignment_result_to_summary,
)


@dataclass(frozen=True)
class PeriodicIQWaveform:
    fundamental_iq: np.ndarray
    upload_iq: np.ndarray
    sample_rate_sps: float
    occupied_half_bandwidth_hz: float
    random_seed: int
    amplitude_peak: float

    @property
    def fundamental_sample_count(self) -> int:
        return int(self.fundamental_iq.size)

    @property
    def upload_sample_count(self) -> int:
        return int(self.upload_iq.size)

    @property
    def fundamental_period_s(self) -> float:
        return float(self.fundamental_sample_count / self.sample_rate_sps)

    @property
    def period_s(self) -> float:
        return self.fundamental_period_s


def generate_periodic_iq(
    *,
    sample_rate_sps: float,
    fundamental_sample_count: int,
    upload_sample_count: int,
    occupied_half_bandwidth_hz: float,
    amplitude_peak: float,
    random_seed: int,
) -> PeriodicIQWaveform:
    if sample_rate_sps <= 0:
        raise ValueError("I/Q对齐采样率必须大于0")
    if fundamental_sample_count < 16:
        raise ValueError("I/Q对齐基本周期至少16点")
    if upload_sample_count < 1024 or upload_sample_count % 8 != 0:
        raise ValueError("I/Q对齐上传波形至少1024点且必须为8的整数倍")
    if upload_sample_count % fundamental_sample_count != 0:
        raise ValueError("上传点数必须是基本周期点数的整数倍")
    if not 0 < occupied_half_bandwidth_hz < sample_rate_sps / 2:
        raise ValueError("占用半带宽必须位于(0, Fs/2)")
    if not 0 < amplitude_peak <= 1:
        raise ValueError("峰值幅度必须位于(0,1]")

    frequency_hz = np.fft.fftfreq(
        fundamental_sample_count, d=1.0 / sample_rate_sps
    )
    bin_hz = sample_rate_sps / fundamental_sample_count
    active = (
        (np.abs(frequency_hz) <= occupied_half_bandwidth_hz)
        & (np.abs(frequency_hz) >= bin_hz * 0.5)
    )
    indices = np.flatnonzero(active)
    if indices.size < 6:
        raise ValueError("I/Q对齐基本周期有效频率栅格过少")
    rng = np.random.default_rng(int(random_seed))
    phases = rng.integers(0, 4, size=indices.size)
    spectrum = np.zeros(fundamental_sample_count, dtype=np.complex128)
    spectrum[indices] = np.exp(1j * (np.pi / 4 + phases * np.pi / 2))
    fundamental = np.fft.ifft(spectrum)
    fundamental -= np.mean(fundamental)
    peak = float(np.max(np.abs(fundamental)))
    if peak <= 0:
        raise RuntimeError("I/Q对齐基本周期峰值为0")
    fundamental *= float(amplitude_peak) / peak
    upload = np.tile(fundamental, upload_sample_count // fundamental_sample_count)
    return PeriodicIQWaveform(
        fundamental_iq=fundamental.astype(np.complex128, copy=False),
        upload_iq=upload.astype(np.complex128, copy=False),
        sample_rate_sps=float(sample_rate_sps),
        occupied_half_bandwidth_hz=float(occupied_half_bandwidth_hz),
        random_seed=int(random_seed),
        amplitude_peak=float(amplitude_peak),
    )


def build_periodic_iq_ascii_iq_payload(
    waveform: PeriodicIQWaveform,
    decimal_places: int,
) -> bytes:
    if not 1 <= int(decimal_places) <= 15:
        raise ValueError("CSV小数位数必须位于1～15")
    fmt = f"{{:.{int(decimal_places)}f}},{{:.{int(decimal_places)}f}}\n"
    return "".join(
        fmt.format(float(value.real), float(value.imag))
        for value in waveform.upload_iq
    ).encode("utf-8")


def calculate_periodic_iq_reference_metrics(waveform: PeriodicIQWaveform) -> dict[str, Any]:
    iq = waveform.fundamental_iq
    return {
        "sample_rate_sps": waveform.sample_rate_sps,
        "fundamental_sample_count": waveform.fundamental_sample_count,
        "upload_sample_count": waveform.upload_sample_count,
        "fundamental_period_s": waveform.fundamental_period_s,
        "fundamental_period_us": waveform.fundamental_period_s * 1e6,
        "upload_duration_s": waveform.upload_sample_count / waveform.sample_rate_sps,
        "occupied_half_bandwidth_hz": waveform.occupied_half_bandwidth_hz,
        "random_seed": waveform.random_seed,
        "magnitude_peak": float(np.max(np.abs(iq))),
        "magnitude_rms": float(np.sqrt(np.mean(np.abs(iq) ** 2))),
        "i_mean": float(np.mean(iq.real)),
        "q_mean": float(np.mean(iq.imag)),
    }


def align_periodic_iq_capture(
    waveform: PeriodicIQWaveform,
    measured_iq: np.ndarray,
    measured_sample_rate_sps: float,
    *,
    remove_reference_dc: bool,
    remove_measured_dc: bool,
    evaluate_conjugated_iq: bool,
    maximum_sample_rate_error_ppm: float,
    minimum_periods_for_clock_refinement: int,
    maximum_frequency_offset_hz: float,
    optimizer_max_iterations: int = 1000,
    optimizer_tolerance: float = 1.0e-10,
    optimizer_start_count: int = 4,
) -> ContinuousPeriodicIQAlignmentResult:
    return align_continuous_periodic_complex_iq(
        waveform.fundamental_iq,
        measured_iq,
        input_sample_rate_sps=waveform.sample_rate_sps,
        reported_output_sample_rate_sps=measured_sample_rate_sps,
        remove_reference_dc=remove_reference_dc,
        remove_measured_dc=remove_measured_dc,
        evaluate_conjugated_iq=evaluate_conjugated_iq,
        maximum_sample_rate_error_ppm=maximum_sample_rate_error_ppm,
        minimum_periods_for_clock_refinement=minimum_periods_for_clock_refinement,
        maximum_frequency_offset_hz=maximum_frequency_offset_hz,
        optimizer_max_iterations=optimizer_max_iterations,
        optimizer_tolerance=optimizer_tolerance,
        optimizer_start_count=optimizer_start_count,
    )


def evaluate_periodic_iq_quality(
    summary: dict[str, Any],
    *,
    minimum_normalized_correlation: float,
    maximum_nmse_db: float,
    maximum_evm_percent: float,
    maximum_abs_sample_rate_error_ppm: float,
    maximum_abs_frequency_offset_hz: float,
) -> dict[str, Any]:
    checks = {
        "correlation_ok": float(summary["normalized_correlation"]) >= minimum_normalized_correlation,
        "nmse_ok": float(summary["nmse_db"]) <= maximum_nmse_db,
        "evm_ok": float(summary["evm_percent"]) <= maximum_evm_percent,
        "sample_rate_ok": abs(float(summary["sample_rate_error_ppm"])) <= maximum_abs_sample_rate_error_ppm,
        "frequency_offset_ok": abs(float(summary["frequency_offset_hz"])) <= maximum_abs_frequency_offset_hz,
    }
    return {
        **checks,
        "quality_ok": bool(all(checks.values())),
        "thresholds": {
            "minimum_normalized_correlation": minimum_normalized_correlation,
            "maximum_nmse_db": maximum_nmse_db,
            "maximum_evm_percent": maximum_evm_percent,
            "maximum_abs_sample_rate_error_ppm": maximum_abs_sample_rate_error_ppm,
            "maximum_abs_frequency_offset_hz": maximum_abs_frequency_offset_hz,
        },
    }


def summarize_periodic_iq_repetitions(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        raise ValueError("I/Q对齐重复结果为空")
    def values(key: str) -> np.ndarray:
        return np.asarray([float(row[key]) for row in rows], dtype=np.float64)
    quality_count = sum(bool(row.get("quality_ok")) for row in rows)
    orientations = [str(row.get("orientation", "")) for row in rows]
    gain = values("complex_gain_magnitude")
    sample_rate = values("reported_output_sample_rate_sps")
    estimated_sample_rate = values("estimated_output_sample_rate_sps")
    estimated_period_points = values("estimated_period_points")
    correlation = values("normalized_correlation")
    nmse = values("nmse_db")
    evm = values("evm_percent")
    cfo = values("frequency_offset_hz")
    record_duration = values("uts_record_duration_us") if "uts_record_duration_us" in rows[0] else np.zeros(len(rows))
    return {
        "repetition_count": len(rows),
        "quality_pass_count": quality_count,
        "all_repetitions_quality_ok": quality_count == len(rows),
        "orientation_consistent": len(set(orientations)) == 1,
        "orientations": orientations,
        "reported_sample_rate_mean_sps": float(np.mean(sample_rate)),
        "reported_sample_rate_peak_to_peak_sps": float(np.ptp(sample_rate)),
        "estimated_sample_rate_mean_sps": float(np.mean(estimated_sample_rate)),
        "estimated_sample_rate_peak_to_peak_sps": float(np.ptp(estimated_sample_rate)),
        "estimated_period_points_mean": float(np.mean(estimated_period_points)),
        "estimated_period_points_peak_to_peak": float(np.ptp(estimated_period_points)),
        "gain_magnitude_mean": float(np.mean(gain)),
        "gain_magnitude_peak_to_peak": float(np.ptp(gain)),
        "gain_magnitude_peak_to_peak_relative": (
            float(np.ptp(gain) / np.mean(gain)) if float(np.mean(gain)) > 0 else float("inf")
        ),
        "correlation_minimum": float(np.min(correlation)),
        "correlation_mean": float(np.mean(correlation)),
        "nmse_worst_db": float(np.max(nmse)),
        "nmse_mean_db": float(np.mean(nmse)),
        "evm_worst_percent": float(np.max(evm)),
        "evm_mean_percent": float(np.mean(evm)),
        "frequency_offset_mean_hz": float(np.mean(cfo)),
        "frequency_offset_peak_to_peak_hz": float(np.ptp(cfo)),
        "record_duration_mean_us": float(np.mean(record_duration)),
        "record_duration_peak_to_peak_us": float(np.ptp(record_duration)),
        "cyclic_delay_note": "自由触发下每次周期内循环时延允许变化，不作为重复稳定性门槛",
        "complex_gain_phase_note": "自由触发和独立本振下相位允许变化，只统计增益幅度稳定性",
    }


def save_periodic_iq_reference_files(
    directory: Path,
    waveform: PeriodicIQWaveform,
) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    fundamental_csv = directory / "periodic_iq_reference_fundamental.csv"
    upload_csv = directory / "periodic_iq_reference_upload.csv"
    npz_path = directory / "periodic_iq_reference.npz"
    np.savetxt(
        fundamental_csv,
        np.column_stack((
            np.arange(waveform.fundamental_sample_count) / waveform.sample_rate_sps,
            waveform.fundamental_iq.real,
            waveform.fundamental_iq.imag,
        )),
        delimiter=",", header="time_s,i,q", comments="", fmt="%.12e",
    )
    np.savetxt(
        upload_csv,
        np.column_stack((
            np.arange(waveform.upload_sample_count) / waveform.sample_rate_sps,
            waveform.upload_iq.real,
            waveform.upload_iq.imag,
        )),
        delimiter=",", header="time_s,i,q", comments="", fmt="%.12e",
    )
    np.savez_compressed(
        npz_path,
        fundamental_iq=waveform.fundamental_iq,
        upload_iq=waveform.upload_iq,
        sample_rate_sps=waveform.sample_rate_sps,
        fundamental_period_s=waveform.fundamental_period_s,
    )
    return {
        "reference_fundamental_csv": str(fundamental_csv),
        "reference_upload_csv": str(upload_csv),
        "reference_npz": str(npz_path),
    }


def alignment_summary(result: ContinuousPeriodicIQAlignmentResult) -> dict[str, Any]:
    return continuous_alignment_result_to_summary(result)
