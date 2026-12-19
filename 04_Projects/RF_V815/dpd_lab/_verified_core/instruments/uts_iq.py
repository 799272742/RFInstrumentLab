# -*- coding: utf-8 -*-
"""UNI-T UTS3036A IQ复频谱模式的只读复数I/Q采集。

已验证真机路径：
    IQ分析 -> 复频谱测量 -> :FETCh:SPECtrum1? -> :FETCh:SPECtrum0?

本模块只发送查询命令，不切换模块、不重置测量、不启动/停止扫描，也不修改
频谱仪参数。操作者必须在运行前通过前面板建立正确的IQ复频谱状态。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class UniTUts3036AIQSpectrumConfig:
    info_query: str = ":FETCh:SPECtrum1?"
    iq_query: str = ":FETCh:SPECtrum0?"
    acquisition_timeout_ms: int = 30000
    minimum_iq_points: int = 200
    minimum_finite_pair_fraction: float = 1.0
    minimum_rms_v: float = 1.0e-9
    maximum_abs_component_v: float = 10.0
    require_exact_value_count: bool = True
    require_complex_flag: bool = True


@dataclass(frozen=True)
class UniTUts3036AIQSpectrumInfo:
    raw_values: np.ndarray
    frequency_peak_amplitude: float
    frequency_peak_hz: float
    frequency_points: int
    frequency_start_hz: float
    frequency_step_hz: float
    time_iq_points: int
    time_start_s: float
    time_step_s: float
    time_iq_is_complex: int
    total_scan_time_s: float
    average_count: int

    @property
    def sample_rate_sps(self) -> float:
        return float(1.0 / self.time_step_s)


@dataclass(frozen=True)
class UniTUts3036AIQSpectrumCapture:
    info: UniTUts3036AIQSpectrumInfo
    complex_iq: np.ndarray
    info_response: str
    iq_response: str
    finite_pair_fraction: float
    magnitude_rms_v: float
    magnitude_peak_v: float


@contextmanager
def temporary_visa_timeout(instrument: Any, timeout_ms: int):
    original = getattr(instrument, "timeout", None)
    instrument.timeout = int(timeout_ms)
    try:
        yield
    finally:
        if original is not None:
            try:
                instrument.timeout = original
            except Exception:
                pass


def _parse_ascii_values(response: str) -> np.ndarray:
    text = str(response).strip()
    if not text:
        raise ValueError("UTS3036A返回为空")
    tokens = [item.strip() for item in text.replace("\r", "").replace("\n", ",").split(",")]
    tokens = [item for item in tokens if item]
    if not tokens:
        raise ValueError("UTS3036A返回中没有数值字段")
    try:
        return np.asarray([float(item) for item in tokens], dtype=np.float64)
    except ValueError as error:
        raise ValueError(f"UTS3036A ASCII数值解析失败：{error}") from error


def parse_uni_t_uts3036a_spectrum1(response: str, config: UniTUts3036AIQSpectrumConfig) -> UniTUts3036AIQSpectrumInfo:
    values = _parse_ascii_values(response)
    if values.size < 11:
        raise ValueError(f"SPECtrum1字段不足：{values.size} < 11")
    if not np.all(np.isfinite(values[:11])):
        bad = np.flatnonzero(~np.isfinite(values[:11]))
        raise ValueError(f"SPECtrum1前11个字段包含NaN/Inf，索引={bad[:10].tolist()}")

    frequency_points = int(round(float(values[2])))
    time_iq_points = int(round(float(values[5])))
    complex_flag = int(round(float(values[8])))
    average_count = int(round(float(values[10])))

    if frequency_points <= 0:
        raise ValueError(f"SPECtrum1频域点数无效：{frequency_points}")
    if time_iq_points < int(config.minimum_iq_points):
        raise ValueError(
            f"SPECtrum1时域I/Q点数过少：{time_iq_points} < {config.minimum_iq_points}"
        )
    if float(values[7]) <= 0.0:
        raise ValueError(f"SPECtrum1时间步进无效：{values[7]}")
    if config.require_complex_flag and complex_flag != 1:
        raise ValueError(f"SPECtrum1复数标志不是1：{complex_flag}")

    return UniTUts3036AIQSpectrumInfo(
        raw_values=values,
        frequency_peak_amplitude=float(values[0]),
        frequency_peak_hz=float(values[1]),
        frequency_points=frequency_points,
        frequency_start_hz=float(values[3]),
        frequency_step_hz=float(values[4]),
        time_iq_points=time_iq_points,
        time_start_s=float(values[6]),
        time_step_s=float(values[7]),
        time_iq_is_complex=complex_flag,
        total_scan_time_s=float(values[9]),
        average_count=average_count,
    )


def parse_uni_t_uts3036a_spectrum0(
    response: str,
    info: UniTUts3036AIQSpectrumInfo,
    config: UniTUts3036AIQSpectrumConfig,
) -> tuple[np.ndarray, float, float, float]:
    values = _parse_ascii_values(response)
    expected = 2 * int(info.time_iq_points)
    if config.require_exact_value_count and values.size != expected:
        raise ValueError(f"SPECtrum0标量数不匹配：{values.size} != {expected}")
    if values.size < expected:
        raise ValueError(f"SPECtrum0数据不足：{values.size} < {expected}")
    values = values[:expected]
    i = values[0::2]
    q = values[1::2]
    finite_pairs = np.isfinite(i) & np.isfinite(q)
    finite_fraction = float(np.mean(finite_pairs)) if finite_pairs.size else 0.0
    if finite_fraction < float(config.minimum_finite_pair_fraction):
        raise ValueError(
            f"SPECtrum0有限I/Q对比例不足：{finite_fraction:.6f} < "
            f"{config.minimum_finite_pair_fraction:.6f}"
        )
    if not np.all(finite_pairs):
        bad = np.flatnonzero(~finite_pairs)
        raise ValueError(f"SPECtrum0包含非有限I/Q对，前部索引={bad[:10].tolist()}")

    iq = i.astype(np.complex128) + 1j * q.astype(np.complex128)
    maximum_component = float(max(np.max(np.abs(i)), np.max(np.abs(q))))
    if maximum_component > float(config.maximum_abs_component_v):
        raise ValueError(
            f"SPECtrum0分量幅度异常：{maximum_component:.6g} V > "
            f"{config.maximum_abs_component_v:.6g} V"
        )
    magnitude = np.abs(iq)
    rms = float(np.sqrt(np.mean(magnitude**2)))
    peak = float(np.max(magnitude))
    if rms <= float(config.minimum_rms_v):
        raise ValueError(f"SPECtrum0复数I/Q RMS过小：{rms:.6g} V")
    return iq, finite_fraction, rms, peak


def query_uni_t_uts3036a_iq_spectrum_state(instrument: Any, timeout_ms: int = 5000) -> dict[str, str]:
    commands = {
        "identity": "*IDN?",
        "module": ":INSTrument:SELect?",
        "configuration": ":CONFigure?",
        "center_frequency_hz": ":FREQuency:CENTer?",
        "continuous_state": ":INITiate:CONTinuous?",
        "spectrum_span_hz": ":SPECtrum:FREQuency:SPAN?",
        "spectrum_rbw_hz": ":SPECtrum:BANDwidth?",
        "spectrum_average": ":SPECtrum:AVERage?",
        "trigger_source": ":TRIGger:SOURce?",
        "transfer_format": ":FORMat:TRACe:DATA?",
    }
    results: dict[str, str] = {}
    with temporary_visa_timeout(instrument, timeout_ms):
        for name, command in commands.items():
            results[name] = str(instrument.query(command)).strip()
    return results


def validate_uni_t_uts3036a_iq_spectrum_state(
    state: dict[str, str],
    *,
    expected_model: str,
    expected_serial_number: str,
    expected_center_frequency_hz: float,
    center_tolerance_hz: float,
) -> None:
    identity = str(state.get("identity", ""))
    if expected_model.upper() not in identity.upper():
        raise RuntimeError(f"UTS3036A型号不匹配：{identity}")
    if expected_serial_number and expected_serial_number.upper() not in identity.upper():
        raise RuntimeError(f"UTS3036A序列号不匹配：{identity}")
    if str(state.get("module", "")).strip().strip('"').upper() != "IQ":
        raise RuntimeError(f"UTS3036A当前模块不是IQ：{state.get('module')}")
    configuration = str(state.get("configuration", "")).strip().strip('"').upper()
    if "SPECTRUM" not in configuration:
        raise RuntimeError(f"UTS3036A当前测量不是复频谱：{state.get('configuration')}")
    center = float(state.get("center_frequency_hz", "nan"))
    if not np.isfinite(center) or abs(center - expected_center_frequency_hz) > center_tolerance_hz:
        raise RuntimeError(
            f"UTS3036A中心频率不符合要求：{center} Hz，期望{expected_center_frequency_hz} Hz"
        )


def acquire_uni_t_uts3036a_iq_spectrum(
    instrument: Any,
    config: UniTUts3036AIQSpectrumConfig,
) -> UniTUts3036AIQSpectrumCapture:
    with temporary_visa_timeout(instrument, config.acquisition_timeout_ms):
        info_response = str(instrument.query(config.info_query))
        iq_response = str(instrument.query(config.iq_query))
    info = parse_uni_t_uts3036a_spectrum1(info_response, config)
    iq, finite_fraction, rms, peak = parse_uni_t_uts3036a_spectrum0(
        iq_response, info, config
    )
    return UniTUts3036AIQSpectrumCapture(
        info=info,
        complex_iq=iq,
        info_response=info_response,
        iq_response=iq_response,
        finite_pair_fraction=finite_fraction,
        magnitude_rms_v=rms,
        magnitude_peak_v=peak,
    )
