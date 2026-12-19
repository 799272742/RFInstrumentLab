# -*- coding: utf-8 -*-
"""UNI-T UPO2104HD CH3射频波形采集与数据保存能力验证。

步骤：
- Step03（short_capture）：NORMal模式短记录和屏幕PNG；
- Step03（raw_500k）：RAW模式500 kpts分块下载；
- Step03（raw_5m）：RAW模式5 Mpts分块下载。

安全边界：
- 本采集核心只控制UPO2104HD；外层Step03可按stimulus_mode自动控制低功率VXG辅助CW；
- 不连接或控制功率放大器；
- 运行前必须确认低功率VXG→功分器→UPO2104HD CH3链路；
- CH3会临时切换为50 Ω、DC、1X和Full BW，结束后恢复原始状态；
- RAW深存储只在示波器STOP状态读取；
- USB Device二进制数据使用Keysight系统VISA和PyVISA的IEEE块读取接口；
- 每次最多读取25,000点，并依据:WAVeform:STARt?自动推进。
"""

from __future__ import annotations

import csv
import math
import sys
import time
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
from dpd_lab._verified_core.common.config import (
    get_uni_t_upo2104hd_instrument_config,
    get_uni_t_upo2104hd_rf_waveform_config,
)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@dataclass(frozen=True)
class UnitUPO2104HDWaveformPreamble:
    format_text: str
    acquisition_type: str
    points: int
    count: int
    x_increment_s: float
    x_origin_s: float
    x_reference: float
    y_increment_v: float
    y_origin_v: float
    y_reference: float


@dataclass(frozen=True)
class UnitUPO2104HDCaptureProfile:
    name: str
    step_label: str
    channel: int
    carrier_frequency_hz: float
    waveform_mode: str
    memory_depth: str
    timebase_scale_s_per_div: float
    require_exact_downloaded_points: bool
    save_full_csv: bool

    allow_scope_configuration_and_capture: bool
    low_power_direct_vxg_chain_confirmed: bool
    power_amplifier_disconnected_confirmed: bool

    configure_input_load_ohm: int
    configure_coupling: str
    configure_probe_ratio: str
    configure_bandwidth_limit: str
    configure_vertical_scale_v_per_div: float
    configure_vertical_offset_v: float
    disable_other_analog_channels: bool

    acquisition_type: str
    acquisition_settle_s: float
    timebase_offset_s: float
    chunk_points: int
    word_byte_order: str

    restore_instrument_settings: bool
    resume_run_after_capture: bool
    save_screen_png: bool
    save_raw_npy: bool
    save_npz: bool
    save_preview_csv: bool
    save_png: bool
    preview_points: int
    fft_points: int
    zoom_cycles: int
    maximum_harmonic: int
    minimum_effective_sample_rate_sps: float
    minimum_raw_unique_count: int
    maximum_invalid_word_sentinel_fraction: float
    minimum_valid_peak_to_peak_v: float
    minimum_valid_ac_rms_v: float
    maximum_frequency_error_hz: float
    validate_carrier_frequency: bool
    reset_normal_waveform_window: bool
    metadata_fields: dict[str, Any]


def normalize_model_text(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())


def uni_t_upo2104hd_model_matches(
    idn: str,
    expected_fragments: list[str],
) -> bool:
    normalized = normalize_model_text(idn)
    return all(
        normalize_model_text(fragment) in normalized
        for fragment in expected_fragments
        if str(fragment).strip()
    )


def parse_scpi_error(response: str) -> tuple[Optional[int], str]:
    text = response.strip()
    first, separator, remainder = text.partition(",")
    try:
        code = int(float(first.replace("+", "").strip()))
    except ValueError:
        code = None
    message = remainder.strip().strip('"') if separator else ""
    return code, message


def parse_ieee4882_definite_block(payload: bytes) -> bytes:
    """从#<位数><长度><数据>中提取数据区。"""
    raw = bytes(payload).lstrip()
    if not raw.startswith(b"#"):
        return raw.rstrip(b"\r\n")
    if len(raw) < 2:
        raise ValueError("IEEE数据块头长度不足")
    digit_count = int(chr(raw[1]))
    if digit_count <= 0:
        raise ValueError("不支持不定长IEEE数据块")
    if len(raw) < 2 + digit_count:
        raise ValueError("IEEE数据块长度字段不完整")
    byte_count = int(raw[2 : 2 + digit_count].decode("ascii"))
    start = 2 + digit_count
    stop = start + byte_count
    if len(raw) < stop:
        raise ValueError(
            f"IEEE数据块声明{byte_count}字节，实际仅{len(raw) - start}字节"
        )
    return raw[start:stop]


def parse_text_or_block(payload: bytes) -> str:
    return parse_ieee4882_definite_block(payload).decode(
        "ascii", errors="strict"
    ).strip()


def parse_uni_t_upo2104hd_waveform_preamble(
    response: str,
) -> UnitUPO2104HDWaveformPreamble:
    fields = [item.strip() for item in response.strip().split(",")]
    if len(fields) != 10:
        raise ValueError(
            f"UPO2104HD波形前导应为10字段，实际{len(fields)}：{response!r}"
        )
    return UnitUPO2104HDWaveformPreamble(
        format_text=fields[0],
        acquisition_type=fields[1],
        points=int(float(fields[2])),
        count=int(float(fields[3])),
        x_increment_s=float(fields[4]),
        x_origin_s=float(fields[5]),
        x_reference=float(fields[6]),
        y_increment_v=float(fields[7]),
        y_origin_v=float(fields[8]),
        y_reference=float(fields[9]),
    )


def decode_word_payload(payload: bytes, byte_order: str) -> np.ndarray:
    data = bytes(payload)
    if len(data) % 2:
        raise ValueError(f"WORD数据字节数必须为偶数，实际{len(data)}")
    order = str(byte_order).strip().lower()
    if order == "little":
        dtype = np.dtype("<i2")
    elif order == "big":
        dtype = np.dtype(">i2")
    else:
        raise ValueError("word_byte_order只允许little或big")
    return np.frombuffer(data, dtype=dtype).astype(np.int16, copy=True)


def scale_uni_t_upo2104hd_waveform(
    raw_codes: np.ndarray,
    preamble: UnitUPO2104HDWaveformPreamble,
) -> tuple[np.ndarray, np.ndarray]:
    raw = np.asarray(raw_codes, dtype=np.int16)
    indices = np.arange(raw.size, dtype=np.float64)
    time_s = (
        (indices - preamble.x_reference) * preamble.x_increment_s
        + preamble.x_origin_s
    )
    voltage_v = (
        (raw.astype(np.float64) - preamble.y_reference)
        * preamble.y_increment_v
        + preamble.y_origin_v
    )
    return time_s, voltage_v


def memory_depth_to_points(value: str) -> Optional[int]:
    mapping = {
        "25K": 25_000,
        "250K": 250_000,
        "500K": 500_000,
        "5M": 5_000_000,
        "50M": 50_000_000,
        "100M": 100_000_000,
    }
    return mapping.get(str(value).strip().upper())


def resolve_expected_record_points(
    profile: UnitUPO2104HDCaptureProfile,
    memory_depth_readback: str,
    instrument_points_per_read: int,
) -> int:
    """确定整条记录应下载的点数。

    UPO在RAW模式下，`:WAVeform:POINts?`返回的是每次DATA?读取的块长，
    不是采集存储深度。整记录点数优先使用采集后的MEMory:DEPTh回读，
    其次使用profile的memory_depth，最后才退化为仪器当前块长。
    """
    if profile.waveform_mode != "RAW":
        return int(instrument_points_per_read)
    readback_points = memory_depth_to_points(memory_depth_readback)
    if readback_points is not None and readback_points > 0:
        return int(readback_points)
    profile_points = memory_depth_to_points(profile.memory_depth)
    if profile_points is not None and profile_points > 0:
        return int(profile_points)
    if instrument_points_per_read > 0:
        return int(instrument_points_per_read)
    raise RuntimeError("无法确定UPO RAW整记录点数")


def select_preview_indices(length: int, maximum_points: int) -> np.ndarray:
    if length <= 0:
        return np.empty(0, dtype=np.int64)
    if maximum_points <= 0:
        raise ValueError("preview_points必须大于0")
    if length <= maximum_points:
        return np.arange(length, dtype=np.int64)
    return np.linspace(0, length - 1, maximum_points, dtype=np.int64)


def estimate_frequency_fft(
    voltage_v: np.ndarray,
    sample_rate_sps: float,
    expected_frequency_hz: float,
    maximum_fft_points: int,
) -> dict[str, float | int]:
    values = np.asarray(voltage_v, dtype=np.float64)
    if values.size < 32 or not np.all(np.isfinite(values)) or float(np.ptp(values)) <= np.finfo(float).eps:
        return {
            "frequency_hz": float("nan"),
            "fft_points": int(values.size),
            "frequency_resolution_hz": float("nan"),
        }
    n = min(values.size, max(32, int(maximum_fft_points)))
    start = (values.size - n) // 2
    segment = values[start : start + n].copy()
    segment -= float(np.mean(segment))
    window = np.hanning(n)
    spectrum = np.abs(np.fft.rfft(segment * window))
    frequencies = np.fft.rfftfreq(n, d=1.0 / sample_rate_sps)
    resolution = sample_rate_sps / n

    low = max(0.0, expected_frequency_hz * 0.8)
    high = min(sample_rate_sps / 2.0, expected_frequency_hz * 1.2)
    candidates = np.flatnonzero((frequencies >= low) & (frequencies <= high))
    if candidates.size == 0:
        return {
            "frequency_hz": float("nan"),
            "fft_points": n,
            "frequency_resolution_hz": resolution,
        }

    peak = int(candidates[np.argmax(spectrum[candidates])])
    interpolated = float(peak)
    if 1 <= peak < spectrum.size - 1:
        alpha = float(spectrum[peak - 1])
        beta = float(spectrum[peak])
        gamma = float(spectrum[peak + 1])
        denominator = alpha - 2.0 * beta + gamma
        if abs(denominator) > np.finfo(float).eps:
            interpolated += 0.5 * (alpha - gamma) / denominator

    return {
        "frequency_hz": interpolated * resolution,
        "fft_points": n,
        "frequency_resolution_hz": resolution,
    }


def calculate_waveform_metrics(
    raw_codes: np.ndarray,
    voltage_v: np.ndarray,
    time_s: np.ndarray,
    profile: UnitUPO2104HDCaptureProfile,
) -> dict[str, Any]:
    raw = np.asarray(raw_codes, dtype=np.int16)
    voltage = np.asarray(voltage_v, dtype=np.float64)
    axis = np.asarray(time_s, dtype=np.float64)
    if not (raw.size == voltage.size == axis.size):
        raise ValueError("原始码、电压和时间轴长度不一致")
    if raw.size < 2:
        raise ValueError("采样点数不足")
    increments = np.diff(axis)
    if not np.all(increments > 0):
        raise ValueError("时间轴不是严格递增")

    sample_rate = 1.0 / float(np.median(increments))
    duration = float(axis[-1] - axis[0])
    fft = estimate_frequency_fft(
        voltage,
        sample_rate,
        profile.carrier_frequency_hz,
        profile.fft_points,
    )
    scale = profile.configure_vertical_scale_v_per_div
    display_half_range = 4.0 * scale
    absolute_deviation = np.abs(voltage - profile.configure_vertical_offset_v)
    maximum_abs = float(np.max(absolute_deviation))
    robust_abs = float(np.quantile(absolute_deviation, 0.999))
    absolute_utilization = (
        maximum_abs / display_half_range if display_half_range > 0 else None
    )
    robust_utilization = (
        robust_abs / display_half_range if display_half_range > 0 else None
    )

    unique_count = int(np.unique(raw).size)
    invalid_sentinel_count = int(np.count_nonzero(raw == -1))
    invalid_sentinel_fraction = invalid_sentinel_count / int(raw.size)
    voltage_centered = voltage - float(np.mean(voltage))

    return {
        "downloaded_points": int(raw.size),
        "duration_s": duration,
        "effective_sample_rate_sps": sample_rate,
        "voltage_min_v": float(np.min(voltage)),
        "voltage_max_v": float(np.max(voltage)),
        "voltage_peak_to_peak_v": float(np.ptp(voltage)),
        "voltage_mean_v": float(np.mean(voltage)),
        "voltage_rms_v": float(np.sqrt(np.mean(np.square(voltage)))),
        "voltage_ac_rms_v": float(np.sqrt(np.mean(np.square(voltage_centered)))),
        "voltage_standard_deviation_v": float(np.std(voltage)),
        "raw_code_min": int(np.min(raw)),
        "raw_code_max": int(np.max(raw)),
        "raw_code_unique_count": unique_count,
        "raw_code_standard_deviation": float(np.std(raw.astype(np.float64))),
        "invalid_word_sentinel_count": invalid_sentinel_count,
        "invalid_word_sentinel_fraction": invalid_sentinel_fraction,
        "display_half_range_v": display_half_range,
        "vertical_range_utilization": robust_utilization,
        "vertical_range_utilization_robust_p99_9": robust_utilization,
        "vertical_range_utilization_absolute_max": absolute_utilization,
        "estimated_frequency_hz": float(fft["frequency_hz"]),
        "frequency_error_hz": float(fft["frequency_hz"])
        - profile.carrier_frequency_hz,
        "estimated_cycle_count": duration * float(fft["frequency_hz"]),
        "fft_points": int(fft["fft_points"]),
        "fft_frequency_resolution_hz": float(fft["frequency_resolution_hz"]),
        "carrier_frequency_validation_enabled": bool(profile.validate_carrier_frequency),
        "harmonic_nyquist_pass": bool(
            sample_rate > 2.0
            * profile.maximum_harmonic
            * profile.carrier_frequency_hz
        ),
    }


def evaluate_waveform_quality(
    metrics: dict[str, Any],
    profile: UnitUPO2104HDCaptureProfile,
) -> list[str]:
    failures: list[str] = []
    if int(metrics["raw_code_unique_count"]) < profile.minimum_raw_unique_count:
        failures.append(
            f"原始码唯一值数量不足：{metrics['raw_code_unique_count']}<"
            f"{profile.minimum_raw_unique_count}"
        )
    if float(metrics["invalid_word_sentinel_fraction"]) > profile.maximum_invalid_word_sentinel_fraction:
        failures.append(
            "0xFFFF无效WORD哨兵比例过高："
            f"{metrics['invalid_word_sentinel_fraction']:.6f}>"
            f"{profile.maximum_invalid_word_sentinel_fraction:.6f}"
        )
    if float(metrics["voltage_peak_to_peak_v"]) < profile.minimum_valid_peak_to_peak_v:
        failures.append(
            f"波形峰峰值过低：{metrics['voltage_peak_to_peak_v']:.6e}<"
            f"{profile.minimum_valid_peak_to_peak_v:.6e} V"
        )
    if float(metrics["voltage_ac_rms_v"]) < profile.minimum_valid_ac_rms_v:
        failures.append(
            f"去直流RMS过低：{metrics['voltage_ac_rms_v']:.6e}<"
            f"{profile.minimum_valid_ac_rms_v:.6e} V"
        )
    if profile.validate_carrier_frequency:
        estimated = float(metrics["estimated_frequency_hz"])
        if not math.isfinite(estimated):
            failures.append("波形近似恒定，无法得到可信载波频率")
        elif abs(float(metrics["frequency_error_hz"])) > profile.maximum_frequency_error_hz:
            failures.append(
                f"载波频率误差超限：{metrics['frequency_error_hz']:.6e} Hz，"
                f"上限={profile.maximum_frequency_error_hz:.6e} Hz"
            )
    return failures


def load_yaml_file(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML顶层必须是映射：{path}")
    return data


def load_uni_t_upo2104hd_resource(
    project_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    # V8统一从config/00_project.yaml读取资源地址。
    return get_uni_t_upo2104hd_instrument_config()


def load_uni_t_upo2104hd_capture_profile(
    project_root: Path = PROJECT_ROOT,
    profile_name_override: Optional[str] = None,
) -> UnitUPO2104HDCaptureProfile:
    # V8短YAML通过适配器合并到真机验证过的UPO配置。
    section = get_uni_t_upo2104hd_rf_waveform_config()
    profiles = section.get("profiles")
    if not isinstance(profiles, dict):
        raise KeyError("缺少profiles配置段")
    name = str(
        profile_name_override or section.get("active_profile", "")
    ).strip()
    selected = profiles.get(name)
    if not isinstance(selected, dict):
        raise KeyError(f"profiles中不存在{name!r}")

    channel = int(section.get("channel", 3))
    if channel not in {1, 2, 3, 4}:
        raise ValueError("channel必须为1～4")
    waveform_mode = str(selected.get("waveform_mode", "RAW")).upper()
    if waveform_mode not in {"NORMAL", "RAW"}:
        raise ValueError("waveform_mode只允许NORMal或RAW")
    memory_depth = str(selected.get("memory_depth", "500K")).upper()
    if memory_depth not in {"AUTO", "25K", "250K", "500K", "5M", "50M", "100M"}:
        raise ValueError("memory_depth不是UPO2104HD支持的档位")
    chunk_points = int(section.get("chunk_points", 25000))
    if not 1 <= chunk_points <= 25000:
        raise ValueError("chunk_points必须在1～25000之间")

    return UnitUPO2104HDCaptureProfile(
        name=name,
        step_label=str(selected.get("step_label", "UPO采集")),
        channel=channel,
        carrier_frequency_hz=float(section.get("carrier_frequency_hz", 13.56e6)),
        waveform_mode=waveform_mode,
        memory_depth=memory_depth,
        timebase_scale_s_per_div=float(
            selected.get("timebase_scale_s_per_div", 1e-4)
        ),
        require_exact_downloaded_points=bool(
            selected.get("require_exact_downloaded_points", waveform_mode == "RAW")
        ),
        save_full_csv=bool(selected.get("save_full_csv", False)),
        allow_scope_configuration_and_capture=bool(
            section.get("allow_scope_configuration_and_capture", False)
        ),
        low_power_direct_vxg_chain_confirmed=bool(
            section.get("low_power_direct_vxg_chain_confirmed", False)
        ),
        power_amplifier_disconnected_confirmed=bool(
            section.get("power_amplifier_disconnected_confirmed", False)
        ),
        configure_input_load_ohm=int(section.get("configure_input_load_ohm", 50)),
        configure_coupling=str(section.get("configure_coupling", "DC")).upper(),
        configure_probe_ratio=str(section.get("configure_probe_ratio", "1X")).upper(),
        configure_bandwidth_limit=str(
            section.get("configure_bandwidth_limit", "FULL")
        ).upper(),
        configure_vertical_scale_v_per_div=float(
            section.get("configure_vertical_scale_v_per_div", 0.02)
        ),
        configure_vertical_offset_v=float(
            section.get("configure_vertical_offset_v", 0.0)
        ),
        disable_other_analog_channels=bool(
            section.get("disable_other_analog_channels", True)
        ),
        acquisition_type=str(section.get("acquisition_type", "NORMal")),
        acquisition_settle_s=float(section.get("acquisition_settle_s", 1.0)),
        timebase_offset_s=float(section.get("timebase_offset_s", 0.0)),
        chunk_points=chunk_points,
        word_byte_order=str(section.get("word_byte_order", "little")).lower(),
        restore_instrument_settings=bool(
            section.get("restore_instrument_settings", True)
        ),
        resume_run_after_capture=bool(
            section.get("resume_run_after_capture", True)
        ),
        save_screen_png=bool(section.get("save_screen_png", True)),
        save_raw_npy=bool(section.get("save_raw_npy", True)),
        save_npz=bool(section.get("save_npz", True)),
        save_preview_csv=bool(section.get("save_preview_csv", True)),
        save_png=bool(section.get("save_png", True)),
        preview_points=int(section.get("preview_points", 20000)),
        fft_points=int(section.get("fft_points", 1048576)),
        zoom_cycles=int(section.get("zoom_cycles", 10)),
        maximum_harmonic=int(section.get("maximum_harmonic", 5)),
        minimum_effective_sample_rate_sps=float(
            section.get("minimum_effective_sample_rate_sps", 200e6)
        ),
        minimum_raw_unique_count=int(section.get("minimum_raw_unique_count", 8)),
        maximum_invalid_word_sentinel_fraction=float(
            section.get("maximum_invalid_word_sentinel_fraction", 0.05)
        ),
        minimum_valid_peak_to_peak_v=float(
            section.get("minimum_valid_peak_to_peak_v", 0.001)
        ),
        minimum_valid_ac_rms_v=float(
            section.get("minimum_valid_ac_rms_v", 0.0002)
        ),
        maximum_frequency_error_hz=float(
            selected.get(
                "maximum_frequency_error_hz",
                section.get("maximum_frequency_error_hz", 2e6),
            )
        ),
        validate_carrier_frequency=bool(
            selected.get(
                "validate_carrier_frequency",
                section.get("validate_carrier_frequency", True),
            )
        ),
        reset_normal_waveform_window=bool(
            section.get("reset_normal_waveform_window", True)
        ),
        metadata_fields=dict(section.get("metadata", {}) or {}),
    )


def validate_capture_safety(profile: UnitUPO2104HDCaptureProfile) -> None:
    flags = (
        profile.allow_scope_configuration_and_capture,
        profile.low_power_direct_vxg_chain_confirmed,
        profile.power_amplifier_disconnected_confirmed,
    )
    if flags != (True, True, True):
        raise RuntimeError(
            "Step03运行前必须把三个UPO低功率安全确认全部设为true："
            "allow_scope_configuration_and_capture、"
            "low_power_direct_vxg_chain_confirmed、"
            "power_amplifier_disconnected_confirmed"
        )
    if profile.configure_input_load_ohm != 50:
        raise RuntimeError("当前功分器同轴支路必须使用50 Ω输入")
    if profile.configure_coupling != "DC":
        raise RuntimeError("当前Step03基线要求CH3使用DC耦合")
    if profile.configure_probe_ratio not in {"1", "1X"}:
        raise RuntimeError("当前BNC直连链路必须使用1X探头倍率")


def query_text(instrument: Any, command: str) -> str:
    return str(instrument.query(command)).strip()


def query_float(instrument: Any, command: str) -> float:
    return float(query_text(instrument, command))


def query_int(instrument: Any, command: str) -> int:
    return int(float(query_text(instrument, command)))


def safe_query(instrument: Any, command: str) -> str:
    try:
        return query_text(instrument, command)
    except Exception as error:
        return f"QUERY_FAILED: {type(error).__name__}: {error}"


def query_raw_message(instrument: Any, command: str) -> bytes:
    previous = getattr(instrument, "read_termination", "\n")
    try:
        instrument.read_termination = None
        instrument.write(command)
        return bytes(instrument.read_raw())
    finally:
        instrument.read_termination = previous


def query_text_or_block(instrument: Any, command: str) -> str:
    return parse_text_or_block(query_raw_message(instrument, command))


def query_binary_block(instrument: Any, command: str) -> bytes:
    return parse_ieee4882_definite_block(query_raw_message(instrument, command))


def query_binary_values_array(
    instrument: Any,
    command: str,
    *,
    datatype: str,
    is_big_endian: bool,
    expected_points: int = 0,
) -> np.ndarray:
    """使用PyVISA标准IEEE二进制块接口读取数据。

    UPO2104HD正式使用USB Device和Keysight系统VISA。读取IEEE二进制块时
    不依赖额外文本终止符，而由IEEE块头或expected_points确定数据长度。
    """
    previous_termination = getattr(instrument, "read_termination", "\n")
    try:
        instrument.read_termination = None
        values = instrument.query_binary_values(
            command,
            datatype=datatype,
            is_big_endian=is_big_endian,
            container=np.array,
            header_fmt="ieee",
            expect_termination=False,
            data_points=max(0, int(expected_points)),
            chunk_size=int(getattr(instrument, "chunk_size", 4_194_304)),
        )
    finally:
        instrument.read_termination = previous_termination
    return np.asarray(values)


def query_word_waveform_values(
    instrument: Any,
    command: str,
    *,
    byte_order: str,
    expected_points: int = 0,
) -> np.ndarray:
    order = str(byte_order).strip().lower()
    if order not in {"little", "big"}:
        raise ValueError("word_byte_order只允许little或big")
    values = query_binary_values_array(
        instrument,
        command,
        datatype="h",
        is_big_endian=(order == "big"),
        expected_points=expected_points,
    )
    return values.astype(np.int16, copy=False)


def query_u8_binary_block(
    instrument: Any,
    command: str,
) -> bytes:
    values = query_binary_values_array(
        instrument,
        command,
        datatype="B",
        is_big_endian=False,
    )
    return np.asarray(values, dtype=np.uint8).tobytes()


def drain_error_queue(
    instrument: Any,
    maximum_reads: int = 30,
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for _ in range(maximum_reads):
        raw = query_text(instrument, ":SYSTem:ERRor?")
        code, message = parse_scpi_error(raw)
        if code == 0:
            break
        errors.append({"code": code, "message": message, "raw": raw})
        if code is None:
            break
    return errors


def capture_original_state(instrument: Any, channel: int) -> dict[str, Any]:
    state: dict[str, Any] = {
        "trigger_status": safe_query(instrument, ":TRIGger:STATus?"),
        "trigger_mode": safe_query(instrument, ":TRIGger:MODe?"),
        "trigger_sweep": safe_query(instrument, ":TRIGger:SWEep?"),
        "trigger_edge_source": safe_query(
            instrument, ":TRIGger:EDGe:SOURce?"
        ),
        "trigger_edge_level": safe_query(
            instrument, ":TRIGger:EDGe:LEVel?"
        ),
        "timebase_type": safe_query(instrument, ":TIMebase:TYPe?"),
        "timebase_scale": safe_query(instrument, ":TIMebase:SCALe?"),
        "timebase_offset": safe_query(instrument, ":TIMebase:OFFSet?"),
        "acquisition_type": safe_query(instrument, ":ACQuire:TYPe?"),
        "memory_depth": safe_query(
            instrument, ":ACQuire:MEMory:DEPTh?"
        ),
        "channel_display": {},
        "target_channel": {},
    }
    for index in range(1, 5):
        state["channel_display"][index] = safe_query(
            instrument, f":CHANnel{index}:DISPlay?"
        )
    prefix = f":CHANnel{channel}"
    state["target_channel"] = {
        "load": safe_query(instrument, f"{prefix}:LOAD?"),
        "coupling": safe_query(instrument, f"{prefix}:COUPling?"),
        "probe": safe_query(instrument, f"{prefix}:PROBe?"),
        "bandwidth_limit": safe_query(instrument, f"{prefix}:BWLimit?"),
        "scale": safe_query(instrument, f"{prefix}:SCALe?"),
        "offset": safe_query(instrument, f"{prefix}:OFFSet?"),
        "invert": safe_query(instrument, f"{prefix}:INVert?"),
    }
    return state


def _write_if_valid(
    instrument: Any,
    command_prefix: str,
    value: Any,
) -> None:
    text = str(value).strip()
    if not text or text.startswith("QUERY_FAILED"):
        return
    instrument.write(f"{command_prefix} {text}")


def restore_original_state(
    instrument: Any,
    state: dict[str, Any],
    channel: int,
    resume_run: bool,
) -> None:
    instrument.write(":STOP")
    target = state.get("target_channel", {})
    prefix = f":CHANnel{channel}"
    _write_if_valid(instrument, f"{prefix}:LOAD", target.get("load"))
    _write_if_valid(instrument, f"{prefix}:COUPling", target.get("coupling"))
    probe = target.get("probe")
    if probe and not str(probe).startswith("QUERY_FAILED"):
        instrument.write(f"{prefix}:PROBe {probe}")
    _write_if_valid(
        instrument, f"{prefix}:BWLimit", target.get("bandwidth_limit")
    )
    _write_if_valid(instrument, f"{prefix}:SCALe", target.get("scale"))
    _write_if_valid(instrument, f"{prefix}:OFFSet", target.get("offset"))
    invert = target.get("invert")
    if invert and not str(invert).startswith("QUERY_FAILED"):
        instrument.write(
            f"{prefix}:INVert {'ON' if int(float(invert)) else 'OFF'}"
        )

    _write_if_valid(
        instrument, ":ACQuire:TYPe", state.get("acquisition_type")
    )
    _write_if_valid(
        instrument, ":ACQuire:MEMory:DEPTh", state.get("memory_depth")
    )
    _write_if_valid(instrument, ":TIMebase:TYPe", state.get("timebase_type"))
    _write_if_valid(
        instrument, ":TIMebase:SCALe", state.get("timebase_scale")
    )
    _write_if_valid(
        instrument, ":TIMebase:OFFSet", state.get("timebase_offset")
    )
    _write_if_valid(instrument, ":TRIGger:MODe", state.get("trigger_mode"))
    _write_if_valid(
        instrument, ":TRIGger:EDGe:SOURce", state.get("trigger_edge_source")
    )
    _write_if_valid(
        instrument, ":TRIGger:EDGe:LEVel", state.get("trigger_edge_level")
    )
    _write_if_valid(
        instrument, ":TRIGger:SWEep", state.get("trigger_sweep")
    )

    for index, displayed in state.get("channel_display", {}).items():
        text = str(displayed)
        if text.startswith("QUERY_FAILED"):
            continue
        instrument.write(
            f":CHANnel{int(index)}:DISPlay "
            f"{'ON' if int(float(text)) else 'OFF'}"
        )
    if resume_run:
        instrument.write(":RUN")


def configure_capture(
    instrument: Any,
    profile: UnitUPO2104HDCaptureProfile,
) -> dict[str, Any]:
    channel = profile.channel
    prefix = f":CHANnel{channel}"
    instrument.write(":STOP")
    if profile.disable_other_analog_channels:
        for index in range(1, 5):
            instrument.write(
                f":CHANnel{index}:DISPlay "
                f"{'ON' if index == channel else 'OFF'}"
            )
    else:
        instrument.write(f"{prefix}:DISPlay ON")

    instrument.write(f"{prefix}:SELect")
    instrument.write(f"{prefix}:LOAD {profile.configure_input_load_ohm}")
    instrument.write(f"{prefix}:COUPling {profile.configure_coupling}")
    instrument.write(f"{prefix}:PROBe {profile.configure_probe_ratio}")
    instrument.write(
        f"{prefix}:BWLimit {profile.configure_bandwidth_limit}"
    )
    instrument.write(
        f"{prefix}:SCALe {profile.configure_vertical_scale_v_per_div:.12g}"
    )
    instrument.write(
        f"{prefix}:OFFSet {profile.configure_vertical_offset_v:.12g}"
    )
    instrument.write(f"{prefix}:INVert OFF")

    instrument.write(":TIMebase:TYPe YT")
    instrument.write(
        f":TIMebase:SCALe {profile.timebase_scale_s_per_div:.12g}"
    )
    instrument.write(
        f":TIMebase:OFFSet {profile.timebase_offset_s:.12g}"
    )
    instrument.write(f":ACQuire:TYPe {profile.acquisition_type}")
    instrument.write(
        f":ACQuire:MEMory:DEPTh {profile.memory_depth}"
    )
    instrument.write(":TRIGger:MODe EDGE")
    instrument.write(f":TRIGger:EDGe:SOURce CHANnel{channel}")
    instrument.write(":TRIGger:EDGe:LEVel 0")
    instrument.write(":TRIGger:SWEep AUTO")
    opc = query_text(instrument, "*OPC?")
    return {
        "opc": opc,
        "channel_display": safe_query(
            instrument, f":CHANnel{channel}:DISPlay?"
        ),
        "load_ohm": safe_query(instrument, f":CHANnel{channel}:LOAD?"),
        "coupling": safe_query(instrument, f":CHANnel{channel}:COUPling?"),
        "probe_ratio": safe_query(instrument, f":CHANnel{channel}:PROBe?"),
        "bandwidth_limit": safe_query(
            instrument, f":CHANnel{channel}:BWLimit?"
        ),
        "vertical_scale_v_per_div": safe_query(
            instrument, f":CHANnel{channel}:SCALe?"
        ),
        "timebase_scale_s_per_div": safe_query(
            instrument, ":TIMebase:SCALe?"
        ),
        "memory_depth": safe_query(
            instrument, ":ACQuire:MEMory:DEPTh?"
        ),
    }


def acquire_and_stop(
    instrument: Any,
    settle_s: float,
) -> dict[str, Any]:
    instrument.write(":RUN")
    time.sleep(max(0.1, settle_s))
    instrument.write(":STOP")
    opc = query_text(instrument, "*OPC?")
    status = safe_query(instrument, ":TRIGger:STATus?")
    return {"opc": opc, "trigger_status": status}


def configure_waveform_read(
    instrument: Any,
    profile: UnitUPO2104HDCaptureProfile,
) -> tuple[UnitUPO2104HDWaveformPreamble, int]:
    instrument.write(f":WAVeform:SOURce CHANnel{profile.channel}")
    instrument.write(
        f":WAVeform:MODe {'NORMal' if profile.waveform_mode == 'NORMAL' else 'RAW'}"
    )
    instrument.write(":WAVeform:FORMat WORD")
    if profile.waveform_mode == "NORMAL" and profile.reset_normal_waveform_window:
        instrument.write(":WAVeform:STARt 1")
        available_points = query_int(instrument, ":WAVeform:POINts?")
        if available_points > 0:
            instrument.write(f":WAVeform:POINts {available_points}")
        query_text(instrument, "*OPC?")
    total_points = query_int(instrument, ":WAVeform:POINts?")
    preamble_text = query_text_or_block(
        instrument, ":WAVeform:PREamble?"
    )
    preamble = parse_uni_t_upo2104hd_waveform_preamble(preamble_text)
    return preamble, total_points


def download_normal_waveform(
    instrument: Any,
    byte_order: str,
    expected_points: int,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    values = query_word_waveform_values(
        instrument,
        ":WAVeform:DATA?",
        byte_order=byte_order,
        expected_points=expected_points,
    )
    return values, [
        {
            "chunk_index": 1,
            "start_before": 1,
            "start_after": -1,
            "points": int(values.size),
            "bytes": int(values.nbytes),
        }
    ]


def download_raw_waveform_chunks(
    instrument: Any,
    *,
    chunk_points: int,
    byte_order: str,
    expected_total_points: Optional[int],
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """按UPO手册定义的自动推进方式读取RAW整记录。

    `:WAVeform:POINts`定义单次返回块长；连续执行DATA?后，
    仪器内部读取起点自动推进，START?在最后一块后返回-1。
    expected_total_points必须表示采集存储深度，而不是单次块长。
    """
    chunk_points = int(chunk_points)
    if chunk_points <= 0:
        raise ValueError("chunk_points必须大于0")
    expected = int(expected_total_points) if expected_total_points else None
    if expected is not None and expected <= 0:
        raise ValueError("expected_total_points必须大于0")

    instrument.write(f":WAVeform:POINts {chunk_points}")
    chunks: list[np.ndarray] = []
    records: list[dict[str, Any]] = []
    maximum_chunks = (
        math.ceil(expected / chunk_points) + 2 if expected else 10000
    )

    previous_start: Optional[int] = None
    downloaded = 0
    for chunk_index in range(1, maximum_chunks + 1):
        start_before = query_int(instrument, ":WAVeform:STARt?")
        if start_before == -1:
            break
        if previous_start is not None and start_before <= previous_start:
            raise RuntimeError(
                f"RAW分块起点没有前进：{previous_start}→{start_before}"
            )

        requested_this_chunk = (
            min(chunk_points, expected - downloaded)
            if expected is not None
            else chunk_points
        )
        if requested_this_chunk <= 0:
            break
        if requested_this_chunk != chunk_points:
            instrument.write(f":WAVeform:POINts {requested_this_chunk}")

        values = query_word_waveform_values(
            instrument,
            ":WAVeform:DATA?",
            byte_order=byte_order,
            expected_points=requested_this_chunk,
        )
        if values.size == 0:
            raise RuntimeError("RAW分块返回0点")
        start_after = query_int(instrument, ":WAVeform:STARt?")
        downloaded += int(values.size)

        chunks.append(values)
        records.append(
            {
                "chunk_index": chunk_index,
                "start_before": start_before,
                "start_after": start_after,
                "requested_points": requested_this_chunk,
                "points": int(values.size),
                "cumulative_points": downloaded,
                "bytes": int(values.nbytes),
            }
        )
        previous_start = start_before

        if expected is not None and downloaded >= expected:
            break
        if start_after == -1:
            break
    else:
        raise RuntimeError(
            "RAW分块读取超过安全上限："
            f"目标={expected_total_points}点，块长={chunk_points}点，"
            f"已读取={downloaded}点"
        )

    if not chunks:
        raise RuntimeError("没有读取到RAW波形数据")
    combined = np.concatenate(chunks)
    if expected is not None and combined.size > expected:
        combined = combined[:expected]
    return combined, records


def get_pyplot() -> Any:
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    return plt


def save_preview_csv(
    path: Path,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    raw_codes: np.ndarray,
    maximum_points: int,
) -> int:
    indices = select_preview_indices(raw_codes.size, maximum_points)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["index", "time_s", "voltage_v", "raw_code"])
        for index in indices:
            writer.writerow(
                [
                    int(index),
                    f"{float(time_s[index]):.16e}",
                    f"{float(voltage_v[index]):.12e}",
                    int(raw_codes[index]),
                ]
            )
    return int(indices.size)


def save_full_csv(
    path: Path,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    raw_codes: np.ndarray,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["index", "time_s", "voltage_v", "raw_code"])
        for index in range(raw_codes.size):
            writer.writerow(
                [
                    index,
                    f"{float(time_s[index]):.16e}",
                    f"{float(voltage_v[index]):.12e}",
                    int(raw_codes[index]),
                ]
            )


def save_plots(
    figure_dir: Path,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    profile: UnitUPO2104HDCaptureProfile,
    sample_rate_sps: float,
) -> dict[str, str]:
    plt = get_pyplot()
    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    indices = select_preview_indices(time_s.size, profile.preview_points)
    overview = figure_dir / f"channel{profile.channel}_waveform_overview.png"
    fig, ax = plt.subplots(figsize=(10, 4.8))
    ax.plot(time_s[indices] * 1e3, voltage_v[indices], linewidth=0.8)
    ax.set_xlabel("Time [ms]")
    ax.set_ylabel("Voltage [V]")
    ax.set_title("UNI-T UPO2104HD CH3 Waveform Overview")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig.savefig(overview, dpi=180)
    plt.close(fig)
    files["overview_png"] = str(overview)

    center = 0.5 * (time_s[0] + time_s[-1])
    span = profile.zoom_cycles / profile.carrier_frequency_hz
    mask = (time_s >= center - span / 2) & (time_s <= center + span / 2)
    zoom = figure_dir / f"channel{profile.channel}_waveform_zoom.png"
    fig, ax = plt.subplots(figsize=(10, 4.8))
    ax.plot((time_s[mask] - center) * 1e9, voltage_v[mask], linewidth=1.0)
    ax.set_xlabel("Time Relative to Record Center [ns]")
    ax.set_ylabel("Voltage [V]")
    ax.set_title(f"UPO2104HD CH3 Zoom ({profile.zoom_cycles} Cycles)")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig.savefig(zoom, dpi=180)
    plt.close(fig)
    files["zoom_png"] = str(zoom)

    n = min(voltage_v.size, profile.fft_points)
    start = (voltage_v.size - n) // 2
    segment = voltage_v[start : start + n].astype(np.float64, copy=True)
    segment -= np.mean(segment)
    window = np.hanning(n)
    spectrum = np.fft.rfft(segment * window)
    magnitude = 20.0 * np.log10(
        np.maximum(np.abs(spectrum), np.finfo(float).tiny)
    )
    frequencies = np.fft.rfftfreq(n, d=1.0 / sample_rate_sps)
    maximum_frequency = min(
        sample_rate_sps / 2,
        max(100e6, profile.maximum_harmonic * profile.carrier_frequency_hz * 1.1),
    )
    mask = frequencies <= maximum_frequency
    spectrum_path = figure_dir / f"channel{profile.channel}_spectrum_preview.png"
    fig, ax = plt.subplots(figsize=(10, 4.8))
    ax.plot(frequencies[mask] / 1e6, magnitude[mask], linewidth=0.8)
    ax.set_xlabel("Frequency [MHz]")
    ax.set_ylabel("Magnitude [dB, Preview]")
    ax.set_title("UPO2104HD CH3 FFT Preview")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig.savefig(spectrum_path, dpi=180)
    plt.close(fig)
    files["spectrum_png"] = str(spectrum_path)
    return files


def to_builtin(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): to_builtin(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_builtin(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(
            to_builtin(data),
            file,
            allow_unicode=True,
            sort_keys=False,
        )


def main(
    profile_name: Optional[str] = None,
    step_name: Optional[str] = None,
) -> int:
    from dpd_lab._verified_core.common.logging import RunLogger
    from dpd_lab._verified_core.common.paths import get_named_result_dir
    from dpd_lab._verified_core.common.visa import open_visa_resource

    profile = load_uni_t_upo2104hd_capture_profile(
        profile_name_override=profile_name
    )
    scope = load_uni_t_upo2104hd_resource()
    validate_capture_safety(profile)

    run_id = datetime.now().strftime(
        f"%Y%m%d_%H%M%S_uni_t_upo2104hd_ch{profile.channel}_{profile.name}"
    )
    raw_dir = get_named_result_dir("raw") / "uni_t_upo2104hd" / run_id
    figure_dir = get_named_result_dir("figures") / "uni_t_upo2104hd" / run_id
    log_dir = get_named_result_dir("logs") / "uni_t_upo2104hd" / run_id
    metadata_path = (
        get_named_result_dir("metadata")
        / "uni_t_upo2104hd"
        / f"{run_id}.yaml"
    )
    logger = RunLogger(log_dir, "uni_t_upo2104hd_rf_waveform")
    rm = None
    instrument = None
    original_state: Optional[dict[str, Any]] = None
    exit_code = 1

    files: dict[str, str] = {}

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": step_name or profile.step_label,
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "instrument": scope,
        "profile": asdict(profile),
        "identity": {},
        "original_state": {},
        "configuration_readback": {},
        "acquisition": {},
        "preamble": {},
        "transfer": {},
        "metrics": {},
        "files": {},
        "warnings": [],
        "error": "",
    }

    try:
        logger.write(
            "程序启动",
            message=(
                f"资源={scope['resource']}，后端={scope['visa_backend']}，"
                f"通道=CH{profile.channel}，profile={profile.name}；"
                "本采集核心只控制UPO；外层Step03可自动管理低功率VXG，功率放大器始终断开。"
            ),
        )
        rm, instrument = open_visa_resource(
            scope["resource"],
            scope["visa_backend"],
            max(
                int(scope.get("timeout_ms", 15000)),
                int(scope.get("transfer_timeout_ms", 180000)),
            ),
        )
        instrument.timeout = int(scope.get("transfer_timeout_ms", 180000))
        instrument.chunk_size = int(scope.get("visa_chunk_size_bytes", 4194304))
        instrument.write_termination = "\n"
        instrument.read_termination = "\n"
        logger.write(
            "打开UNI-T UPO2104HD VISA资源",
            level="OK",
            actual=scope["resource"],
        )

        idn = query_text(instrument, "*IDN?")
        version = query_text(instrument, ":SYSTem:VERSion?")
        expected = list(scope.get("expected_idn_contains", []))
        matched = uni_t_upo2104hd_model_matches(idn, expected)
        metadata["identity"] = {
            "idn": idn,
            "system_version": version,
            "model_match": matched,
        }
        logger.write(
            "查询UNI-T UPO2104HD身份和版本",
            level="OK" if matched else "ERROR",
            requested=str(expected),
            actual=f"{idn} | {version}",
        )
        if not matched:
            raise RuntimeError(f"示波器身份不匹配：{idn}")

        historical_errors = drain_error_queue(instrument)
        metadata["historical_scpi_errors"] = historical_errors
        logger.write(
            "检查历史SCPI错误队列",
            level="WARNING" if historical_errors else "OK",
            actual=str(historical_errors or '0,"No error"'),
        )

        original_state = capture_original_state(instrument, profile.channel)
        metadata["original_state"] = original_state
        logger.write(
            "读取UNI-T UPO2104HD原始状态",
            level="OK",
            actual=str(original_state),
        )

        configuration = configure_capture(instrument, profile)
        metadata["configuration_readback"] = configuration
        logger.write(
            "配置UNI-T UPO2104HD CH3低功率采集",
            level="OK",
            actual=str(configuration),
            message="CH3=50 Ω、DC、1X、Full BW；其他通道按配置临时关闭。",
        )
        if int(float(configuration["load_ohm"])) != 50:
            raise RuntimeError(
                f"CH3输入负载未成功切换到50 Ω：{configuration['load_ohm']}"
            )

        acquisition_start = time.perf_counter()
        acquisition = acquire_and_stop(
            instrument, profile.acquisition_settle_s
        )
        acquisition["elapsed_s"] = time.perf_counter() - acquisition_start
        acquisition["memory_depth_readback"] = safe_query(
            instrument, ":ACQuire:MEMory:DEPTh?"
        )
        metadata["acquisition"] = acquisition
        logger.write(
            "完成RUN等待后STOP采集",
            level="OK",
            actual=str(acquisition),
        )

        raw_dir.mkdir(parents=True, exist_ok=True)
        figure_dir.mkdir(parents=True, exist_ok=True)
        if profile.save_screen_png:
            screen_path = figure_dir / "uni_t_upo2104hd_screen.png"
            screen_data = query_u8_binary_block(instrument, ":DISPlay:DATA? PNG")
            screen_path.write_bytes(screen_data)
            files["screen_png"] = str(screen_path)
            metadata["files"] = files
            logger.write("保存Step03采集后示波器屏幕PNG", level="OK", actual=str(screen_path))

        preamble, points_per_read = configure_waveform_read(
            instrument, profile
        )
        expected_record_points = resolve_expected_record_points(
            profile,
            str(acquisition.get("memory_depth_readback", "")),
            points_per_read,
        )
        metadata["preamble"] = asdict(preamble)
        metadata["transfer"]["instrument_points_per_read_before_chunking"] = points_per_read
        metadata["transfer"]["expected_record_points"] = expected_record_points
        metadata["transfer"]["waveform_start_before_download"] = safe_query(
            instrument, ":WAVeform:STARt?"
        )
        metadata["transfer"]["waveform_points_before_download"] = safe_query(
            instrument, ":WAVeform:POINts?"
        )
        logger.write(
            "配置波形读取并读取前导",
            level="OK",
            actual=(
                f"mode={profile.waveform_mode}，points_per_read={points_per_read}，"
                f"expected_record_points={expected_record_points}，"
                f"xinc={preamble.x_increment_s:.6e}s，"
                f"yinc={preamble.y_increment_v:.6e}V"
            ),
        )

        transfer_start = time.perf_counter()
        if profile.waveform_mode == "RAW":
            raw_codes, chunk_records = download_raw_waveform_chunks(
                instrument,
                chunk_points=profile.chunk_points,
                byte_order=profile.word_byte_order,
                expected_total_points=expected_record_points,
            )
        else:
            raw_codes, chunk_records = download_normal_waveform(
                instrument,
                profile.word_byte_order,
                points_per_read,
            )
        transfer_elapsed = time.perf_counter() - transfer_start
        metadata["transfer"].update(
            {
                "chunk_records": chunk_records,
                "chunk_count": len(chunk_records),
                "downloaded_points": int(raw_codes.size),
                "downloaded_bytes": int(raw_codes.nbytes),
                "transfer_elapsed_s": transfer_elapsed,
                "payload_rate_bytes_per_s": (
                    raw_codes.nbytes / transfer_elapsed
                    if transfer_elapsed > 0
                    else None
                ),
            }
        )

        if (
            profile.require_exact_downloaded_points
            and expected_record_points > 0
            and raw_codes.size != expected_record_points
        ):
            raise RuntimeError(
                f"完整下载失败：目标整记录{expected_record_points}点，"
                f"实际下载{raw_codes.size}点"
            )

        time_s, voltage_v = scale_uni_t_upo2104hd_waveform(
            raw_codes, preamble
        )
        metrics = calculate_waveform_metrics(
            raw_codes, voltage_v, time_s, profile
        )
        quality_failures = evaluate_waveform_quality(metrics, profile)
        metrics["waveform_quality_ok"] = not quality_failures
        metrics["waveform_quality_failures"] = quality_failures
        metadata["metrics"] = metrics

        if metrics["effective_sample_rate_sps"] < (
            profile.minimum_effective_sample_rate_sps
        ):
            warning = (
                "有效采样率低于建议值："
                f"{metrics['effective_sample_rate_sps']:.6g}<"
                f"{profile.minimum_effective_sample_rate_sps:.6g} Sa/s"
            )
            metadata["warnings"].append(warning)
            logger.write("有效采样率偏低", level="WARNING", actual=warning)
        if not metrics["harmonic_nyquist_pass"]:
            raise RuntimeError("有效采样率不满足五次谐波奈奎斯特条件")
        utilization = metrics.get("vertical_range_utilization")
        if utilization is not None and utilization >= 0.90:
            warning = f"垂直量程利用率较高：{utilization:.3f}"
            metadata["warnings"].append(warning)
            logger.write("可能接近垂直削顶", level="WARNING", actual=warning)
        if utilization is not None and utilization <= 0.05:
            warning = f"垂直量程利用率较低：{utilization:.3f}"
            metadata["warnings"].append(warning)
            logger.write("波形幅度相对量程偏小", level="WARNING", actual=warning)

        logger.write(
            "完成波形分块下载与电压时间恢复",
            level="OK",
            actual=str(metrics),
        )

        if profile.save_raw_npy:
            raw_path = raw_dir / f"channel{profile.channel}_raw_word.npy"
            np.save(raw_path, raw_codes)
            files["raw_npy"] = str(raw_path)

        if profile.save_npz:
            npz_path = raw_dir / f"channel{profile.channel}_waveform_full.npz"
            np.savez(
                npz_path,
                raw_code=raw_codes,
                voltage_v=voltage_v.astype(np.float32),
                time_s=time_s,
                x_increment_s=np.array(
                    [preamble.x_increment_s], dtype=np.float64
                ),
                x_origin_s=np.array(
                    [preamble.x_origin_s], dtype=np.float64
                ),
                x_reference=np.array(
                    [preamble.x_reference], dtype=np.float64
                ),
                y_increment_v=np.array(
                    [preamble.y_increment_v], dtype=np.float64
                ),
                y_origin_v=np.array(
                    [preamble.y_origin_v], dtype=np.float64
                ),
                y_reference=np.array(
                    [preamble.y_reference], dtype=np.float64
                ),
                carrier_frequency_hz=np.array(
                    [profile.carrier_frequency_hz], dtype=np.float64
                ),
            )
            files["npz"] = str(npz_path)

        if profile.save_preview_csv:
            preview_path = (
                raw_dir / f"channel{profile.channel}_waveform_preview.csv"
            )
            preview_count = save_preview_csv(
                preview_path,
                time_s,
                voltage_v,
                raw_codes,
                profile.preview_points,
            )
            metadata["transfer"]["preview_csv_points"] = preview_count
            files["preview_csv"] = str(preview_path)

        if profile.save_full_csv:
            full_csv = (
                raw_dir / f"channel{profile.channel}_waveform_full.csv"
            )
            save_full_csv(full_csv, time_s, voltage_v, raw_codes)
            files["full_csv"] = str(full_csv)

        chunk_manifest = raw_dir / f"channel{profile.channel}_chunk_manifest.yaml"
        save_yaml(
            chunk_manifest,
            {
                "waveform_mode": profile.waveform_mode,
                "instrument_points_per_read": points_per_read,
                "expected_record_points": expected_record_points,
                "downloaded_points": int(raw_codes.size),
                "chunk_points_setting": profile.chunk_points,
                "chunks": chunk_records,
            },
        )
        files["chunk_manifest_yaml"] = str(chunk_manifest)

        if profile.save_png:
            files.update(
                save_plots(
                    figure_dir,
                    time_s,
                    voltage_v,
                    profile,
                    metrics["effective_sample_rate_sps"],
                )
            )

        metadata["files"] = files
        final_errors = drain_error_queue(instrument)
        metadata["final_scpi_errors"] = final_errors
        logger.write(
            "检查UNI-T UPO2104HD最终错误队列",
            level="WARNING" if final_errors else "OK",
            actual=str(final_errors or '0,"No error"'),
        )
        if final_errors:
            raise RuntimeError(f"采集结束存在SCPI错误：{final_errors}")
        if quality_failures:
            logger.write(
                "Step03波形有效性验证失败",
                level="ERROR",
                actual=" | ".join(quality_failures),
                message="原始数据、屏幕PNG、CSV、NPZ和诊断图已保存。",
            )
            raise RuntimeError("；".join(quality_failures))

        metadata["status"] = "success"
        logger.write(
            f"UNI-T UPO2104HD {profile.step_label}执行成功",
            level="OK",
            actual=(
                f"CH{profile.channel}，{raw_codes.size}点，"
                f"{len(chunk_records)}块，"
                f"fs={metrics['effective_sample_rate_sps']:.6g} Sa/s，"
                f"f={metrics['estimated_frequency_hz']:.6g} Hz"
                + ("（诊断值，不作为短记录通过门槛）" if not profile.validate_carrier_frequency else "")
            ),
        )
        exit_code = 0

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        logger.write("用户中断", level="WARNING")
        exit_code = 130

    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            f"UNI-T UPO2104HD {step_name or profile.step_label}失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1

    finally:
        if instrument is not None and original_state is not None:
            if profile.restore_instrument_settings:
                try:
                    restore_original_state(
                        instrument,
                        original_state,
                        profile.channel,
                        profile.resume_run_after_capture,
                    )
                    logger.write(
                        "恢复UNI-T UPO2104HD原始设置与运行状态",
                        level="OK",
                    )
                except Exception as error:
                    warning = (
                        f"恢复示波器状态失败："
                        f"{type(error).__name__}: {error}"
                    )
                    metadata["warnings"].append(warning)
                    logger.write(
                        "恢复UNI-T UPO2104HD状态失败",
                        level="WARNING",
                        actual=warning,
                    )

        if instrument is not None:
            try:
                instrument.close()
                logger.write("关闭UNI-T UPO2104HD会话", level="OK")
            except Exception as error:
                logger.write(
                    "关闭UNI-T UPO2104HD会话失败",
                    level="WARNING",
                    actual=f"{type(error).__name__}: {error}",
                )
        if rm is not None:
            try:
                rm.close()
                logger.write("关闭VISA资源管理器", level="OK")
            except Exception as error:
                logger.write(
                    "关闭VISA资源管理器失败",
                    level="WARNING",
                    actual=f"{type(error).__name__}: {error}",
                )

        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        metadata["exit_code"] = exit_code
        save_yaml(metadata_path, metadata)
        logger.write(
            f"保存UNI-T UPO2104HD {step_name or profile.step_label}元数据",
            level="OK",
            actual=str(metadata_path),
        )
        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
