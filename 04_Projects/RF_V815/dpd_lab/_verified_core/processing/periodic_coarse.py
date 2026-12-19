# -*- coding: utf-8 -*-
"""周期复数I/Q序列的采样率、共轭方向、循环时延、频偏和复增益对齐。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import signal


@dataclass(frozen=True)
class PeriodicIQAlignmentResult:
    orientation: str
    reported_output_sample_rate_sps: float
    estimated_output_sample_rate_sps: float
    sample_rate_error_ppm: float
    resampled_period_points: int
    cyclic_delay_output_samples: float
    cyclic_delay_input_samples: float
    cyclic_delay_s: float
    frequency_offset_hz: float
    complex_gain: complex
    normalized_correlation: float
    nmse_db: float
    evm_percent: float
    reference_aligned: np.ndarray
    measured_corrected: np.ndarray
    fitted_output: np.ndarray
    error: np.ndarray


def _validate_iq(values: np.ndarray, name: str) -> np.ndarray:
    array = np.asarray(values, dtype=np.complex128)
    if array.ndim != 1 or array.size < 16:
        raise ValueError(f"{name}必须是一维复数数组且至少16点")
    if not np.all(np.isfinite(array.real)) or not np.all(np.isfinite(array.imag)):
        raise ValueError(f"{name}包含NaN或Inf")
    return array


def _cyclic_correlation(reference_period: np.ndarray, measured_folded: np.ndarray) -> np.ndarray:
    return np.fft.ifft(
        np.fft.fft(measured_folded) * np.conj(np.fft.fft(reference_period))
    )


def _parabolic_peak_offset(values: np.ndarray, index: int) -> float:
    count = values.size
    y1 = float(values[(index - 1) % count])
    y2 = float(values[index])
    y3 = float(values[(index + 1) % count])
    denominator = y1 - 2.0 * y2 + y3
    if abs(denominator) < 1.0e-18:
        return 0.0
    offset = 0.5 * (y1 - y3) / denominator
    return float(np.clip(offset, -0.5, 0.5))


def _fractional_period_shift(period: np.ndarray, shift_samples: float) -> np.ndarray:
    n = period.size
    bins = np.fft.fftfreq(n)
    return np.fft.ifft(
        np.fft.fft(period) * np.exp(-2j * np.pi * bins * float(shift_samples))
    )


def _fold_measurement(measured: np.ndarray, period_points: int) -> np.ndarray:
    periods = measured.size // period_points
    if periods < 1:
        raise ValueError("测量长度不足一个参考周期")
    trimmed = measured[: periods * period_points]
    return trimmed.reshape(periods, period_points).mean(axis=0)


def _estimate_period_points(
    reference: np.ndarray,
    measured: np.ndarray,
    input_sample_rate_sps: float,
    reported_output_sample_rate_sps: float,
    maximum_sample_rate_error_ppm: float,
    minimum_periods_for_clock_refinement: int,
    evaluate_conjugated_iq: bool,
) -> tuple[int, str, float]:
    nominal = int(round(reference.size * reported_output_sample_rate_sps / input_sample_rate_sps))
    if nominal < 16:
        raise ValueError("输出侧参考周期点数过小")
    max_delta = max(1, int(math.ceil(nominal * maximum_sample_rate_error_ppm * 1.0e-6)))
    if measured.size < minimum_periods_for_clock_refinement * nominal:
        candidates = [nominal]
    else:
        candidates = list(range(max(16, nominal - max_delta), nominal + max_delta + 1))

    best_score = -1.0
    best_period = nominal
    best_orientation = "normal"
    for candidate in candidates:
        periods = measured.size // candidate
        if periods < 1:
            continue
        folded = _fold_measurement(measured, candidate)
        ref = signal.resample(reference, candidate)
        orientations = [("normal", folded)]
        if evaluate_conjugated_iq:
            orientations.append(("conjugated", np.conj(folded)))
        for orientation, current in orientations:
            corr = _cyclic_correlation(ref, current)
            denominator = np.linalg.norm(ref) * np.linalg.norm(current)
            score = float(np.max(np.abs(corr)) / denominator) if denominator > 0 else 0.0
            if score > best_score:
                best_score = score
                best_period = candidate
                best_orientation = orientation
    return best_period, best_orientation, best_score


def _estimate_cfo(
    reference_aligned: np.ndarray,
    measured: np.ndarray,
    sample_rate_sps: float,
    maximum_frequency_offset_hz: float,
) -> float:
    product = measured * np.conj(reference_aligned)
    magnitude = np.abs(product)
    threshold = np.percentile(magnitude, 25.0)
    valid = magnitude >= threshold
    if np.count_nonzero(valid) < 16:
        valid = np.ones(product.size, dtype=bool)
    phase = np.unwrap(np.angle(product[valid]))
    index = np.flatnonzero(valid).astype(np.float64)
    weights = magnitude[valid]
    design = np.column_stack((index, np.ones(index.size)))
    weighted = design * np.sqrt(weights)[:, None]
    target = phase * np.sqrt(weights)
    slope, _ = np.linalg.lstsq(weighted, target, rcond=None)[0]
    frequency_offset = float(slope * sample_rate_sps / (2.0 * np.pi))
    return float(np.clip(frequency_offset, -maximum_frequency_offset_hz, maximum_frequency_offset_hz))


def align_periodic_complex_iq(
    reference_iq: np.ndarray,
    measured_iq: np.ndarray,
    *,
    input_sample_rate_sps: float,
    reported_output_sample_rate_sps: float,
    remove_reference_dc: bool = True,
    remove_measured_dc: bool = True,
    evaluate_conjugated_iq: bool = True,
    maximum_sample_rate_error_ppm: float = 1000.0,
    minimum_periods_for_clock_refinement: int = 2,
    maximum_frequency_offset_hz: float = 5000.0,
) -> PeriodicIQAlignmentResult:
    reference = _validate_iq(reference_iq, "reference_iq").copy()
    measured = _validate_iq(measured_iq, "measured_iq").copy()
    if input_sample_rate_sps <= 0 or reported_output_sample_rate_sps <= 0:
        raise ValueError("输入和输出采样率必须大于0")
    if remove_reference_dc:
        reference -= np.mean(reference)
    if remove_measured_dc:
        measured -= np.mean(measured)

    period_points, orientation, _ = _estimate_period_points(
        reference,
        measured,
        input_sample_rate_sps,
        reported_output_sample_rate_sps,
        maximum_sample_rate_error_ppm,
        minimum_periods_for_clock_refinement,
        evaluate_conjugated_iq,
    )
    if orientation == "conjugated":
        measured = np.conj(measured)

    reference_period = signal.resample(reference, period_points)
    folded = _fold_measurement(measured, period_points)
    corr = _cyclic_correlation(reference_period, folded)
    peak_index = int(np.argmax(np.abs(corr)))
    fractional = _parabolic_peak_offset(np.abs(corr), peak_index)
    delay_samples = float((peak_index + fractional) % period_points)
    shifted_period = _fractional_period_shift(reference_period, delay_samples)
    repeats = int(math.ceil(measured.size / period_points))
    reference_aligned = np.tile(shifted_period, repeats)[: measured.size]

    frequency_offset = _estimate_cfo(
        reference_aligned,
        measured,
        reported_output_sample_rate_sps,
        maximum_frequency_offset_hz,
    )
    index = np.arange(measured.size, dtype=np.float64)
    measured_corrected = measured * np.exp(
        -2j * np.pi * frequency_offset * index / reported_output_sample_rate_sps
    )

    gain_denominator = np.vdot(reference_aligned, reference_aligned)
    if abs(gain_denominator) <= 0:
        raise RuntimeError("参考序列能量为0")
    complex_gain = np.vdot(reference_aligned, measured_corrected) / gain_denominator
    fitted = complex_gain * reference_aligned
    error = measured_corrected - fitted
    measured_energy = float(np.sum(np.abs(measured_corrected) ** 2))
    fitted_energy = float(np.sum(np.abs(fitted) ** 2))
    error_energy = float(np.sum(np.abs(error) ** 2))
    normalized_correlation = float(
        abs(np.vdot(reference_aligned, measured_corrected))
        / (np.linalg.norm(reference_aligned) * np.linalg.norm(measured_corrected))
    )
    nmse_db = float(10.0 * np.log10(error_energy / measured_energy)) if error_energy > 0 else float("-inf")
    evm_percent = float(100.0 * np.sqrt(error_energy / fitted_energy)) if fitted_energy > 0 else float("inf")
    estimated_output_sample_rate = float(period_points / reference.size * input_sample_rate_sps)
    sample_rate_error_ppm = float(
        (estimated_output_sample_rate / reported_output_sample_rate_sps - 1.0) * 1.0e6
    )
    delay_s = delay_samples / estimated_output_sample_rate
    delay_input_samples = delay_s * input_sample_rate_sps

    return PeriodicIQAlignmentResult(
        orientation=orientation,
        reported_output_sample_rate_sps=float(reported_output_sample_rate_sps),
        estimated_output_sample_rate_sps=estimated_output_sample_rate,
        sample_rate_error_ppm=sample_rate_error_ppm,
        resampled_period_points=int(period_points),
        cyclic_delay_output_samples=delay_samples,
        cyclic_delay_input_samples=float(delay_input_samples),
        cyclic_delay_s=float(delay_s),
        frequency_offset_hz=frequency_offset,
        complex_gain=complex(complex_gain),
        normalized_correlation=normalized_correlation,
        nmse_db=nmse_db,
        evm_percent=evm_percent,
        reference_aligned=reference_aligned,
        measured_corrected=measured_corrected,
        fitted_output=fitted,
        error=error,
    )


def alignment_result_to_summary(result: PeriodicIQAlignmentResult) -> dict[str, Any]:
    return {
        "orientation": result.orientation,
        "reported_output_sample_rate_sps": result.reported_output_sample_rate_sps,
        "estimated_output_sample_rate_sps": result.estimated_output_sample_rate_sps,
        "sample_rate_error_ppm": result.sample_rate_error_ppm,
        "resampled_period_points": result.resampled_period_points,
        "cyclic_delay_output_samples": result.cyclic_delay_output_samples,
        "cyclic_delay_input_samples": result.cyclic_delay_input_samples,
        "cyclic_delay_s": result.cyclic_delay_s,
        "frequency_offset_hz": result.frequency_offset_hz,
        "complex_gain_real": float(result.complex_gain.real),
        "complex_gain_imag": float(result.complex_gain.imag),
        "complex_gain_magnitude": float(abs(result.complex_gain)),
        "complex_gain_phase_rad": float(np.angle(result.complex_gain)),
        "normalized_correlation": result.normalized_correlation,
        "nmse_db": result.nmse_db,
        "evm_percent": result.evm_percent,
        "delay_interpretation": "周期内循环时延；无共同硬件触发时不代表绝对硬件延迟",
    }
