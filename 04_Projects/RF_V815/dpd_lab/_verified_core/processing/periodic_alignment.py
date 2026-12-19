# -*- coding: utf-8 -*-
"""周期复数I/Q的连续周期长度、分数时延、频偏和复增益联合对齐。

该模块用于I/Q时间轴校准无功放精细对齐。与早期整数周期点数方法不同，本实现把
输出侧每个参考周期的点数作为浮点参数优化，避免331/332点整数选择造成的帧间
质量分裂。复增益始终使用闭式最小二乘解，不参与数值优化。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import optimize

from dpd_lab._verified_core.processing.periodic_coarse import align_periodic_complex_iq


@dataclass(frozen=True)
class ContinuousPeriodicIQAlignmentResult:
    orientation: str
    reported_output_sample_rate_sps: float
    estimated_output_sample_rate_sps: float
    sample_rate_error_ppm: float
    estimated_period_points: float
    coarse_integer_period_points: int
    cyclic_delay_output_samples: float
    cyclic_delay_input_samples: float
    cyclic_delay_s: float
    frequency_offset_hz: float
    complex_gain: complex
    normalized_correlation: float
    nmse_db: float
    evm_percent: float
    optimizer_success: bool
    optimizer_function_evaluations: int
    optimizer_objective: float
    reference_aligned: np.ndarray
    measured_corrected: np.ndarray
    fitted_output: np.ndarray
    error: np.ndarray

    @property
    def resampled_period_points(self) -> int:
        """兼容整数别名字段；仅表示连续周期点数的四舍五入整数。"""
        return int(round(self.estimated_period_points))


def _validate_iq(values: np.ndarray, name: str) -> np.ndarray:
    array = np.asarray(values, dtype=np.complex128)
    if array.ndim != 1 or array.size < 16:
        raise ValueError(f"{name}必须是一维复数数组且至少16点")
    if not np.all(np.isfinite(array.real)) or not np.all(np.isfinite(array.imag)):
        raise ValueError(f"{name}包含NaN或Inf")
    return array


def _fourier_model(reference_period: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    count = int(reference_period.size)
    coefficients = np.fft.fft(reference_period) / count
    harmonics = np.fft.fftfreq(count) * count
    threshold = max(float(np.max(np.abs(coefficients))) * 1.0e-13, 1.0e-15)
    active = np.abs(coefficients) > threshold
    return harmonics[active].astype(np.float64), coefficients[active].astype(np.complex128)


def _evaluate_periodic_reference(
    sample_count: int,
    reference_count: int,
    harmonics: np.ndarray,
    coefficients: np.ndarray,
    period_points: float,
    delay_output_samples: float,
) -> np.ndarray:
    index = np.arange(sample_count, dtype=np.float64)
    reference_index = (index - float(delay_output_samples)) * reference_count / float(period_points)
    phase = 2j * np.pi * np.outer(reference_index / reference_count, harmonics)
    return np.exp(phase) @ coefficients


def _fit_metrics(reference: np.ndarray, measured: np.ndarray) -> tuple[float, complex, float, float]:
    reference_energy = float(np.vdot(reference, reference).real)
    measured_energy = float(np.vdot(measured, measured).real)
    if reference_energy <= 0.0 or measured_energy <= 0.0:
        return 0.0, 0.0 + 0.0j, float("inf"), float("inf")
    gain = np.vdot(reference, measured) / reference_energy
    fitted = gain * reference
    error = measured - fitted
    error_energy = float(np.vdot(error, error).real)
    fitted_energy = float(np.vdot(fitted, fitted).real)
    correlation = float(abs(np.vdot(reference, measured)) / np.sqrt(reference_energy * measured_energy))
    nmse_db = float(10.0 * np.log10(error_energy / measured_energy)) if error_energy > 0 else float("-inf")
    evm_percent = float(100.0 * np.sqrt(error_energy / fitted_energy)) if fitted_energy > 0 else float("inf")
    return correlation, complex(gain), nmse_db, evm_percent


def _optimize_orientation(
    reference: np.ndarray,
    measured_oriented: np.ndarray,
    *,
    input_sample_rate_sps: float,
    reported_output_sample_rate_sps: float,
    maximum_sample_rate_error_ppm: float,
    maximum_frequency_offset_hz: float,
    minimum_periods_for_clock_refinement: int,
    optimizer_max_iterations: int,
    optimizer_tolerance: float,
    optimizer_start_count: int,
    coarse_result: Any,
) -> dict[str, Any]:
    coarse = coarse_result

    reference_count = int(reference.size)
    nominal_period = reference_count * reported_output_sample_rate_sps / input_sample_rate_sps
    relative = float(maximum_sample_rate_error_ppm) * 1.0e-6
    period_min = max(16.0, nominal_period * (1.0 - relative))
    period_max = nominal_period * (1.0 + relative)
    harmonics, coefficients = _fourier_model(reference)
    sample_count = int(measured_oriented.size)
    sample_index = np.arange(sample_count, dtype=np.float64)

    def objective(parameters: np.ndarray) -> float:
        period_points, delay_fraction, frequency_offset_hz = map(float, parameters)
        if not period_min <= period_points <= period_max:
            return 1000.0 + abs(period_points - np.clip(period_points, period_min, period_max))
        if abs(frequency_offset_hz) > maximum_frequency_offset_hz:
            return 1000.0 + abs(frequency_offset_hz) - maximum_frequency_offset_hz
        delay_fraction = delay_fraction % 1.0
        reference_aligned = _evaluate_periodic_reference(
            sample_count,
            reference_count,
            harmonics,
            coefficients,
            period_points,
            delay_fraction * period_points,
        )
        reference_with_cfo = reference_aligned * np.exp(
            2j * np.pi * frequency_offset_hz * sample_index / reported_output_sample_rate_sps
        )
        correlation, _, _, _ = _fit_metrics(reference_with_cfo, measured_oriented)
        return float(1.0 - correlation * correlation)

    coarse_period = float(coarse.resampled_period_points)
    coarse_delay_fraction = float(coarse.cyclic_delay_output_samples / coarse_period) % 1.0
    starts: list[np.ndarray] = [
        np.asarray([coarse_period, coarse_delay_fraction, coarse.frequency_offset_hz], dtype=np.float64),
        np.asarray([nominal_period, coarse_delay_fraction, coarse.frequency_offset_hz], dtype=np.float64),
    ]
    offsets = (-0.5, 0.5, -1.0, 1.0)
    for offset in offsets:
        if len(starts) >= int(optimizer_start_count):
            break
        candidate = float(np.clip(coarse_period + offset, period_min, period_max))
        starts.append(np.asarray([candidate, coarse_delay_fraction, coarse.frequency_offset_hz], dtype=np.float64))
    starts = starts[: max(1, int(optimizer_start_count))]

    best_result = None
    total_evaluations = 0
    for start in starts:
        result = optimize.minimize(
            objective,
            start,
            method="Nelder-Mead",
            options={
                "maxiter": int(optimizer_max_iterations),
                "xatol": float(optimizer_tolerance),
                "fatol": float(optimizer_tolerance),
                "adaptive": False,
            },
        )
        total_evaluations += int(result.nfev)
        if best_result is None or float(result.fun) < float(best_result.fun):
            best_result = result
    if best_result is None:
        raise RuntimeError("连续周期对齐优化未产生结果")

    period_points, delay_fraction, frequency_offset_hz = map(float, best_result.x)
    period_points = float(np.clip(period_points, period_min, period_max))
    delay_fraction %= 1.0
    frequency_offset_hz = float(np.clip(
        frequency_offset_hz, -maximum_frequency_offset_hz, maximum_frequency_offset_hz
    ))
    delay_output_samples = delay_fraction * period_points
    reference_aligned = _evaluate_periodic_reference(
        sample_count,
        reference_count,
        harmonics,
        coefficients,
        period_points,
        delay_output_samples,
    )
    measured_corrected = measured_oriented * np.exp(
        -2j * np.pi * frequency_offset_hz * sample_index / reported_output_sample_rate_sps
    )
    correlation, gain, nmse_db, evm_percent = _fit_metrics(reference_aligned, measured_corrected)
    fitted_output = gain * reference_aligned
    error = measured_corrected - fitted_output
    return {
        "period_points": period_points,
        "coarse_period_points": int(coarse.resampled_period_points),
        "delay_output_samples": delay_output_samples,
        "frequency_offset_hz": frequency_offset_hz,
        "complex_gain": gain,
        "normalized_correlation": correlation,
        "nmse_db": nmse_db,
        "evm_percent": evm_percent,
        "optimizer_success": bool(best_result.success),
        "optimizer_function_evaluations": total_evaluations,
        "optimizer_objective": float(best_result.fun),
        "reference_aligned": reference_aligned,
        "measured_corrected": measured_corrected,
        "fitted_output": fitted_output,
        "error": error,
    }


def align_continuous_periodic_complex_iq(
    reference_iq: np.ndarray,
    measured_iq: np.ndarray,
    *,
    input_sample_rate_sps: float,
    reported_output_sample_rate_sps: float,
    remove_reference_dc: bool = True,
    remove_measured_dc: bool = True,
    evaluate_conjugated_iq: bool = True,
    maximum_sample_rate_error_ppm: float = 10000.0,
    minimum_periods_for_clock_refinement: int = 2,
    maximum_frequency_offset_hz: float = 5000.0,
    optimizer_max_iterations: int = 1000,
    optimizer_tolerance: float = 1.0e-10,
    optimizer_start_count: int = 4,
) -> ContinuousPeriodicIQAlignmentResult:
    reference = _validate_iq(reference_iq, "reference_iq").copy()
    measured = _validate_iq(measured_iq, "measured_iq").copy()
    if input_sample_rate_sps <= 0 or reported_output_sample_rate_sps <= 0:
        raise ValueError("输入和输出采样率必须大于0")
    if remove_reference_dc:
        reference -= np.mean(reference)
    if remove_measured_dc:
        measured -= np.mean(measured)

    coarse = align_periodic_complex_iq(
        reference,
        measured,
        input_sample_rate_sps=input_sample_rate_sps,
        reported_output_sample_rate_sps=reported_output_sample_rate_sps,
        remove_reference_dc=False,
        remove_measured_dc=False,
        evaluate_conjugated_iq=evaluate_conjugated_iq,
        maximum_sample_rate_error_ppm=maximum_sample_rate_error_ppm,
        minimum_periods_for_clock_refinement=minimum_periods_for_clock_refinement,
        maximum_frequency_offset_hz=maximum_frequency_offset_hz,
    )
    best_orientation = coarse.orientation
    current = np.conj(measured) if best_orientation == "conjugated" else measured
    best = _optimize_orientation(
        reference,
        current,
        input_sample_rate_sps=input_sample_rate_sps,
        reported_output_sample_rate_sps=reported_output_sample_rate_sps,
        maximum_sample_rate_error_ppm=maximum_sample_rate_error_ppm,
        maximum_frequency_offset_hz=maximum_frequency_offset_hz,
        minimum_periods_for_clock_refinement=minimum_periods_for_clock_refinement,
        optimizer_max_iterations=optimizer_max_iterations,
        optimizer_tolerance=optimizer_tolerance,
        optimizer_start_count=optimizer_start_count,
        coarse_result=coarse,
    )
    # 仅当粗判方向的连续优化仍明显失败时，才尝试相反方向，避免真机10帧重复做双倍优化。
    if evaluate_conjugated_iq and float(best["normalized_correlation"]) < 0.98:
        opposite_orientation = "conjugated" if best_orientation == "normal" else "normal"
        opposite_measured = np.conj(measured) if opposite_orientation == "conjugated" else measured
        opposite_coarse = align_periodic_complex_iq(
            reference,
            opposite_measured,
            input_sample_rate_sps=input_sample_rate_sps,
            reported_output_sample_rate_sps=reported_output_sample_rate_sps,
            remove_reference_dc=False,
            remove_measured_dc=False,
            evaluate_conjugated_iq=False,
            maximum_sample_rate_error_ppm=maximum_sample_rate_error_ppm,
            minimum_periods_for_clock_refinement=minimum_periods_for_clock_refinement,
            maximum_frequency_offset_hz=maximum_frequency_offset_hz,
        )
        opposite = _optimize_orientation(
            reference,
            opposite_measured,
            input_sample_rate_sps=input_sample_rate_sps,
            reported_output_sample_rate_sps=reported_output_sample_rate_sps,
            maximum_sample_rate_error_ppm=maximum_sample_rate_error_ppm,
            maximum_frequency_offset_hz=maximum_frequency_offset_hz,
            minimum_periods_for_clock_refinement=minimum_periods_for_clock_refinement,
            optimizer_max_iterations=optimizer_max_iterations,
            optimizer_tolerance=optimizer_tolerance,
            optimizer_start_count=1,
            coarse_result=opposite_coarse,
        )
        if float(opposite["normalized_correlation"]) > float(best["normalized_correlation"]):
            best = opposite
            best_orientation = opposite_orientation

    period_points = float(best["period_points"])
    estimated_output_sample_rate_sps = period_points / reference.size * input_sample_rate_sps
    sample_rate_error_ppm = (
        estimated_output_sample_rate_sps / reported_output_sample_rate_sps - 1.0
    ) * 1.0e6
    delay_s = float(best["delay_output_samples"]) / estimated_output_sample_rate_sps
    delay_input_samples = delay_s * input_sample_rate_sps
    return ContinuousPeriodicIQAlignmentResult(
        orientation=best_orientation,
        reported_output_sample_rate_sps=float(reported_output_sample_rate_sps),
        estimated_output_sample_rate_sps=float(estimated_output_sample_rate_sps),
        sample_rate_error_ppm=float(sample_rate_error_ppm),
        estimated_period_points=period_points,
        coarse_integer_period_points=int(best["coarse_period_points"]),
        cyclic_delay_output_samples=float(best["delay_output_samples"]),
        cyclic_delay_input_samples=float(delay_input_samples),
        cyclic_delay_s=float(delay_s),
        frequency_offset_hz=float(best["frequency_offset_hz"]),
        complex_gain=complex(best["complex_gain"]),
        normalized_correlation=float(best["normalized_correlation"]),
        nmse_db=float(best["nmse_db"]),
        evm_percent=float(best["evm_percent"]),
        optimizer_success=bool(best["optimizer_success"]),
        optimizer_function_evaluations=int(best["optimizer_function_evaluations"]),
        optimizer_objective=float(best["optimizer_objective"]),
        reference_aligned=np.asarray(best["reference_aligned"], dtype=np.complex128),
        measured_corrected=np.asarray(best["measured_corrected"], dtype=np.complex128),
        fitted_output=np.asarray(best["fitted_output"], dtype=np.complex128),
        error=np.asarray(best["error"], dtype=np.complex128),
    )


def continuous_alignment_result_to_summary(
    result: ContinuousPeriodicIQAlignmentResult,
) -> dict[str, Any]:
    return {
        "orientation": result.orientation,
        "reported_output_sample_rate_sps": result.reported_output_sample_rate_sps,
        "estimated_output_sample_rate_sps": result.estimated_output_sample_rate_sps,
        "sample_rate_error_ppm": result.sample_rate_error_ppm,
        "estimated_period_points": result.estimated_period_points,
        "coarse_integer_period_points": result.coarse_integer_period_points,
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
        "optimizer_success": result.optimizer_success,
        "optimizer_function_evaluations": result.optimizer_function_evaluations,
        "optimizer_objective": result.optimizer_objective,
        "delay_interpretation": "周期内分数循环时延；无共同硬件触发时不代表绝对硬件延迟",
        "sample_rate_interpretation": (
            "estimated_output_sample_rate_sps为校准波形的有效时间尺度；"
            "UTS SPECtrum1报告采样率仍作为原始时间轴元数据保留"
        ),
    }
