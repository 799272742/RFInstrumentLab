# -*- coding: utf-8 -*-
"""Keysight DSO-X 3104T单通道射频波形采集。

本模块统一实现短记录联通验证、约1 ms长记录和最大存储深度采集，默认采集CH3。

安全边界：
- 不控制N5171B，不自动打开任何RF输出；
- 不执行*RST或AUToscale；
- 不修改通道量程、偏置、耦合、输入阻抗和探头倍率；
- 只临时修改通道显示、时基、采集类型和触发扫描方式；
- 波形下载完成后恢复原始设置，并可恢复RUN状态。

运行入口：
    python steps/others/dsox3104t_capture.py
    通过config/others/dsox3104t_capture.yaml选择long_capture任务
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
from typing import Any, Iterable, Optional, Union

import numpy as np
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
from dpd_lab._verified_core.common.config import (
    get_keysight_dsox3104t_instrument_config,
    get_keysight_dsox3104t_rf_waveform_config,
)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def get_pyplot() -> Any:
    """仅在写入 PNG 时加载 Matplotlib，避免影响 VISA DLL 的加载。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    return plt


@dataclass(frozen=True)
class KeysightDSOX3104TWaveformPreamble:
    """示波器波形前导的10个标准字段。"""

    format_code: int
    acquisition_type_code: int
    points: int
    average_count: int
    x_increment_s: float
    x_origin_s: float
    x_reference: float
    y_increment_v: float
    y_origin_v: float
    y_reference: float


@dataclass(frozen=True)
class KeysightDSOX3104TCaptureProfile:
    """从YAML解析出的单次射频波形采集配置。"""

    name: str
    channel: int
    carrier_frequency_hz: float
    change_timebase: bool
    timebase_scale_s_per_div: Optional[float]
    requested_points: Union[int, str]
    save_full_csv: bool
    save_npz: bool
    save_raw_binary: bool
    save_preview_csv: bool
    save_png: bool
    preview_points: int
    fft_points: int
    zoom_cycles: int
    maximum_harmonic: int
    sample_rate_warning_sps: float
    transfer_timeout_ms: int
    visa_chunk_size_bytes: int
    disable_other_analog_channels: bool
    resume_run_after_capture: bool
    restore_instrument_settings: bool
    expected_idn_contains: str
    metadata_fields: dict[str, Any]


def normalize_model_text(value: str) -> str:
    """去掉非字母数字字符，用于兼容型号中的空格和连字符差异。"""
    return "".join(ch for ch in value.upper() if ch.isalnum())


def keysight_dsox3104t_model_matches(idn: str, expected_model: str) -> bool:
    expected = normalize_model_text(expected_model)
    actual = normalize_model_text(idn)
    return bool(expected) and expected in actual


def parse_scpi_error(response: str) -> tuple[Optional[int], str]:
    """解析'+0,No error'或'-410,"Query INTERRUPTED"'。"""
    text = response.strip()
    first, separator, remainder = text.partition(",")
    try:
        code = int(float(first.replace("+", "").strip()))
    except ValueError:
        code = None
    message = remainder.strip().strip('"') if separator else ""
    return code, message


def parse_keysight_dsox3104t_waveform_preamble(response: str) -> KeysightDSOX3104TWaveformPreamble:
    """解析:WAVeform:PREamble?返回的10字段文本。"""
    fields = [item.strip() for item in response.strip().split(",")]
    if len(fields) != 10:
        raise ValueError(
            f"波形前导字段数应为10，实际为{len(fields)}：{response!r}"
        )

    return KeysightDSOX3104TWaveformPreamble(
        format_code=int(float(fields[0])),
        acquisition_type_code=int(float(fields[1])),
        points=int(float(fields[2])),
        average_count=int(float(fields[3])),
        x_increment_s=float(fields[4]),
        x_origin_s=float(fields[5]),
        x_reference=float(fields[6]),
        y_increment_v=float(fields[7]),
        y_origin_v=float(fields[8]),
        y_reference=float(fields[9]),
    )


def scale_keysight_dsox3104t_waveform(
    raw_codes: np.ndarray,
    preamble: KeysightDSOX3104TWaveformPreamble,
) -> tuple[np.ndarray, np.ndarray]:
    """把BYTE原始码转换为时间轴和电压。"""
    raw = np.asarray(raw_codes, dtype=np.uint8)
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


def select_preview_indices(length: int, maximum_points: int) -> np.ndarray:
    """返回用于CSV预览和总览绘图的均匀抽取索引。"""
    if length <= 0:
        return np.empty(0, dtype=np.int64)
    if maximum_points <= 0:
        raise ValueError("maximum_points必须大于0")
    if length <= maximum_points:
        return np.arange(length, dtype=np.int64)
    return np.linspace(0, length - 1, maximum_points, dtype=np.int64)


def estimate_frequency_fft(
    voltage_v: np.ndarray,
    sample_rate_sps: float,
    expected_frequency_hz: float,
    maximum_fft_points: int,
    relative_search_half_width: float = 0.20,
) -> dict[str, float | int]:
    """使用加窗FFT和抛物线插值估计主频。"""
    values = np.asarray(voltage_v, dtype=np.float64)
    if values.size < 32:
        return {
            "frequency_hz": float("nan"),
            "fft_points": int(values.size),
            "frequency_resolution_hz": float("nan"),
        }
    if not math.isfinite(sample_rate_sps) or sample_rate_sps <= 0:
        raise ValueError("sample_rate_sps必须为正数")

    n = min(values.size, max(32, int(maximum_fft_points)))
    start = (values.size - n) // 2
    segment = values[start : start + n].copy()
    segment -= float(np.mean(segment))

    window = np.hanning(n)
    spectrum = np.abs(np.fft.rfft(segment * window))
    frequencies = np.fft.rfftfreq(n, d=1.0 / sample_rate_sps)
    resolution = sample_rate_sps / n

    search_low = max(0.0, expected_frequency_hz * (1.0 - relative_search_half_width))
    search_high = min(
        sample_rate_sps / 2.0,
        expected_frequency_hz * (1.0 + relative_search_half_width),
    )
    mask = (frequencies >= search_low) & (frequencies <= search_high)
    candidate_indices = np.flatnonzero(mask)
    if candidate_indices.size == 0:
        return {
            "frequency_hz": float("nan"),
            "fft_points": n,
            "frequency_resolution_hz": resolution,
        }

    peak_index = int(candidate_indices[np.argmax(spectrum[candidate_indices])])
    interpolated_index = float(peak_index)

    if 1 <= peak_index < spectrum.size - 1:
        alpha = float(spectrum[peak_index - 1])
        beta = float(spectrum[peak_index])
        gamma = float(spectrum[peak_index + 1])
        denominator = alpha - 2.0 * beta + gamma
        if abs(denominator) > np.finfo(float).eps:
            interpolated_index += 0.5 * (alpha - gamma) / denominator

    return {
        "frequency_hz": interpolated_index * resolution,
        "fft_points": n,
        "frequency_resolution_hz": resolution,
    }


def calculate_keysight_dsox3104t_waveform_metrics(
    raw_codes: np.ndarray,
    voltage_v: np.ndarray,
    time_s: np.ndarray,
    hardware_sample_rate_sps: float,
    carrier_frequency_hz: float,
    maximum_harmonic: int,
    fft_points: int,
) -> dict[str, Any]:
    """计算波形完整性、幅值、频率和削顶指标。"""
    raw = np.asarray(raw_codes, dtype=np.uint8)
    voltage = np.asarray(voltage_v, dtype=np.float64)
    time_axis = np.asarray(time_s, dtype=np.float64)

    if not (raw.size == voltage.size == time_axis.size):
        raise ValueError("原始码、时间轴和电压数组长度不一致")
    if raw.size < 2:
        raise ValueError("采样点数不足")

    increments = np.diff(time_axis)
    if not np.all(increments > 0):
        raise ValueError("恢复后的时间轴不是严格递增")

    transfer_sample_rate_sps = 1.0 / float(np.median(increments))
    duration_s = float(time_axis[-1] - time_axis[0])
    fft_result = estimate_frequency_fft(
        voltage,
        transfer_sample_rate_sps,
        carrier_frequency_hz,
        fft_points,
    )

    minimum_nyquist_rate_sps = 2.0 * maximum_harmonic * carrier_frequency_hz
    clipped_low_count = int(np.count_nonzero(raw == 1))
    clipped_high_count = int(np.count_nonzero(raw == 255))
    hole_count = int(np.count_nonzero(raw == 0))

    return {
        "downloaded_points": int(raw.size),
        "time_start_s": float(time_axis[0]),
        "time_end_s": float(time_axis[-1]),
        "duration_s": duration_s,
        "hardware_sample_rate_sps": float(hardware_sample_rate_sps),
        "transfer_sample_rate_sps": transfer_sample_rate_sps,
        "minimum_sample_rate_for_harmonics_sps": minimum_nyquist_rate_sps,
        "harmonic_nyquist_pass": bool(
            transfer_sample_rate_sps > minimum_nyquist_rate_sps
        ),
        "voltage_min_v": float(np.min(voltage)),
        "voltage_max_v": float(np.max(voltage)),
        "voltage_peak_to_peak_v": float(np.ptp(voltage)),
        "voltage_mean_v": float(np.mean(voltage)),
        "voltage_rms_v": float(np.sqrt(np.mean(np.square(voltage)))),
        "raw_code_min": int(np.min(raw)),
        "raw_code_max": int(np.max(raw)),
        "hole_count": hole_count,
        "hole_ratio": hole_count / raw.size,
        "clipped_low_count": clipped_low_count,
        "clipped_high_count": clipped_high_count,
        "clipped_ratio": (clipped_low_count + clipped_high_count) / raw.size,
        "estimated_frequency_hz": float(fft_result["frequency_hz"]),
        "frequency_error_hz": float(fft_result["frequency_hz"])
        - carrier_frequency_hz,
        "estimated_cycle_count": duration_s * float(fft_result["frequency_hz"]),
        "fft_points": int(fft_result["fft_points"]),
        "fft_frequency_resolution_hz": float(
            fft_result["frequency_resolution_hz"]
        ),
    }


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML根节点必须是映射：{path}")
    return data


def load_keysight_dsox3104t_capture_profile(
    project_root: Path = PROJECT_ROOT,
    profile_name_override: Optional[str] = None,
) -> KeysightDSOX3104TCaptureProfile:
    """读取统一示波器YAML，并解析入口脚本指定的Profile。"""
    # V8短YAML通过适配器合并到真机验证过的DSO-X配置。
    section = get_keysight_dsox3104t_rf_waveform_config()

    profile_name = str(
        profile_name_override or section.get("active_profile", "")
    ).strip()
    profiles = section.get("profiles")
    if not profile_name or not isinstance(profiles, dict):
        raise ValueError("capture_profile或profiles配置无效")
    selected = profiles.get(profile_name)
    if not isinstance(selected, dict):
        raise KeyError(f"profiles中不存在{profile_name!r}")

    requested = selected.get("requested_points", 1_000_000)
    if isinstance(requested, str):
        requested = requested.strip().upper()
        if requested not in {"MAX", "MAXIMUM"}:
            raise ValueError("requested_points字符串只允许MAX或MAXIMUM")
        requested = "MAX"
    else:
        requested = int(requested)
        allowed_points = {
            100,
            250,
            500,
            1000,
            2000,
            5000,
            10000,
            20000,
            50000,
            100000,
            200000,
            500000,
            1000000,
            2000000,
            4000000,
            8000000,
        }
        if requested not in allowed_points:
            raise ValueError(
                "requested_points必须是Keysight支持的离散点数或MAX"
            )

    channel = int(section.get("channel", 3))
    if channel not in {1, 2, 3, 4}:
        raise ValueError("channel必须为1、2、3或4")

    return KeysightDSOX3104TCaptureProfile(
        name=profile_name,
        channel=channel,
        carrier_frequency_hz=float(section.get("carrier_frequency_hz", 13.56e6)),
        change_timebase=bool(selected.get("change_timebase", True)),
        timebase_scale_s_per_div=(
            None
            if selected.get("timebase_scale_s_per_div") is None
            else float(selected["timebase_scale_s_per_div"])
        ),
        requested_points=requested,
        save_full_csv=bool(selected.get("save_full_csv", True)),
        save_npz=bool(selected.get("save_npz", section.get("save_npz", True))),
        save_raw_binary=bool(section.get("save_raw_binary", True)),
        save_preview_csv=bool(section.get("save_preview_csv", True)),
        save_png=bool(section.get("save_png", True)),
        preview_points=int(section.get("preview_points", 20000)),
        fft_points=int(section.get("fft_points", 1048576)),
        zoom_cycles=int(section.get("zoom_cycles", 10)),
        maximum_harmonic=int(section.get("maximum_harmonic", 5)),
        sample_rate_warning_sps=float(section.get("sample_rate_warning_sps", 500e6)),
        transfer_timeout_ms=int(section.get("transfer_timeout_ms", 120000)),
        visa_chunk_size_bytes=int(section.get("visa_chunk_size_bytes", 20971520)),
        disable_other_analog_channels=bool(
            section.get("disable_other_analog_channels", True)
        ),
        resume_run_after_capture=bool(
            section.get("resume_run_after_capture", True)
        ),
        restore_instrument_settings=bool(
            section.get("restore_instrument_settings", True)
        ),
        expected_idn_contains=str(
            section.get("expected_idn_contains", "DSO-X 3104T")
        ),
        metadata_fields=dict(section.get("metadata", {}) or {}),
    )


def load_keysight_dsox3104t_resource(
    project_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """读取Keysight DSO-X 3104T数字示波器专属连接配置。"""
    section = get_keysight_dsox3104t_instrument_config()
    resource = str(section.get("resource", "")).strip()
    if not resource:
        raise ValueError("keysight_dsox3104t_instrument.resource为空")

    return {
        "resource": resource,
        "visa_backend": str(section.get("visa_backend", "")).strip(),
        "timeout_ms": int(section.get("timeout_ms", 10000)),
        "expected_idn_contains": str(
            section.get("expected_idn_contains", "DSO-X 3104T")
        ),
    }


def query_text(instrument: Any, command: str) -> str:
    return str(instrument.query(command)).strip()


def query_float(instrument: Any, command: str) -> float:
    return float(query_text(instrument, command))


def query_int(instrument: Any, command: str) -> int:
    return int(float(query_text(instrument, command)))


def safe_query(instrument: Any, command: str) -> str:
    """非关键元数据查询失败时返回错误文本，不中断采集。"""
    try:
        return query_text(instrument, command)
    except Exception as error:  # pragma: no cover - 依赖真实仪器状态
        return f"QUERY_FAILED: {type(error).__name__}: {error}"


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


def capture_original_state(instrument: Any) -> dict[str, Any]:
    state = {
        "timebase_mode": query_text(instrument, ":TIMebase:MODE?"),
        "timebase_scale_s_per_div": query_float(instrument, ":TIMebase:SCALe?"),
        "timebase_position_s": query_float(instrument, ":TIMebase:POSition?"),
        "trigger_sweep": query_text(instrument, ":TRIGger:SWEep?"),
        "acquisition_type": query_text(instrument, ":ACQuire:TYPE?"),
        "channel_display": {},
    }
    for channel in range(1, 5):
        state["channel_display"][channel] = query_int(
            instrument, f":CHANnel{channel}:DISPlay?"
        )
    return state


def capture_channel_metadata(instrument: Any, channel: int) -> dict[str, Any]:
    prefix = f":CHANnel{channel}"
    return {
        "display": safe_query(instrument, f"{prefix}:DISPlay?"),
        "scale_v_per_div": safe_query(instrument, f"{prefix}:SCALe?"),
        "offset_v": safe_query(instrument, f"{prefix}:OFFSet?"),
        "coupling": safe_query(instrument, f"{prefix}:COUPling?"),
        "input_impedance": safe_query(instrument, f"{prefix}:IMPedance?"),
        "probe_ratio": safe_query(instrument, f"{prefix}:PROBe?"),
        "bandwidth_limit": safe_query(instrument, f"{prefix}:BWLimit?"),
    }


def configure_capture(
    instrument: Any,
    profile: KeysightDSOX3104TCaptureProfile,
) -> None:
    instrument.write(":TIMebase:MODE MAIN")
    if profile.change_timebase:
        if profile.timebase_scale_s_per_div is None:
            raise ValueError("change_timebase为true时必须配置时基")
        instrument.write(
            f":TIMebase:SCALe {profile.timebase_scale_s_per_div:.12g}"
        )
    instrument.write(":ACQuire:TYPE NORMal")
    instrument.write(":TRIGger:SWEep AUTO")

    if profile.disable_other_analog_channels:
        for channel in range(1, 5):
            state = "ON" if channel == profile.channel else "OFF"
            instrument.write(f":CHANnel{channel}:DISPlay {state}")
    else:
        instrument.write(f":CHANnel{profile.channel}:DISPlay ON")


def perform_digitize(instrument: Any, channel: int) -> str:
    instrument.write(f":DIGitize CHANnel{channel}")
    return query_text(instrument, "*OPC?")


def configure_waveform_transfer(
    instrument: Any,
    channel: int,
    requested_points: Union[int, str],
) -> dict[str, Any]:
    instrument.write(f":WAVeform:SOURce CHANnel{channel}")
    instrument.write(":WAVeform:FORMat BYTE")
    instrument.write(":WAVeform:UNSigned 1")
    instrument.write(":WAVeform:POINts:MODE RAW")

    instrument.write(":WAVeform:POINts MAXimum")
    maximum_transferable_points = query_int(instrument, ":WAVeform:POINts?")

    if requested_points == "MAX":
        requested_command = ":WAVeform:POINts MAXimum"
    else:
        requested_command = f":WAVeform:POINts {int(requested_points)}"
    instrument.write(requested_command)
    actual_points_setting = query_int(instrument, ":WAVeform:POINts?")

    return {
        "points_mode": query_text(instrument, ":WAVeform:POINts:MODE?"),
        "format": query_text(instrument, ":WAVeform:FORMat?"),
        "unsigned": query_text(instrument, ":WAVeform:UNSigned?"),
        "maximum_transferable_points": maximum_transferable_points,
        "requested_points_command": requested_command,
        "instrument_points_setting": actual_points_setting,
    }


def download_waveform(instrument: Any) -> np.ndarray:
    values = instrument.query_binary_values(
        ":WAVeform:DATA?",
        datatype="B",
        is_big_endian=False,
        container=np.array,
        expect_termination=True,
    )
    return np.asarray(values, dtype=np.uint8)


def restore_original_state(
    instrument: Any,
    state: dict[str, Any],
    resume_run: bool,
) -> None:
    """尽力恢复，不在此函数中吞掉错误。"""
    instrument.write(f":TIMebase:MODE {state['timebase_mode']}")
    instrument.write(
        f":TIMebase:SCALe {float(state['timebase_scale_s_per_div']):.12g}"
    )
    instrument.write(
        f":TIMebase:POSition {float(state['timebase_position_s']):.12g}"
    )
    instrument.write(f":ACQuire:TYPE {state['acquisition_type']}")
    instrument.write(f":TRIGger:SWEep {state['trigger_sweep']}")

    for channel, displayed in state["channel_display"].items():
        instrument.write(
            f":CHANnel{int(channel)}:DISPlay {'ON' if int(displayed) else 'OFF'}"
        )

    if resume_run:
        instrument.write(":RUN")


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
        writer.writerows(
            (
                index,
                f"{float(time_s[index]):.16e}",
                f"{float(voltage_v[index]):.12e}",
                int(raw_codes[index]),
            )
            for index in range(raw_codes.size)
        )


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
        writer.writerows(
            (
                int(index),
                f"{float(time_s[index]):.16e}",
                f"{float(voltage_v[index]):.12e}",
                int(raw_codes[index]),
            )
            for index in indices
        )
    return int(indices.size)


def configure_plot_font() -> Any:
    """返回配置完成的无界面绘图库。"""
    plt = get_pyplot()
    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def save_overview_plot(
    path: Path,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    maximum_points: int,
) -> None:
    plt = configure_plot_font()
    indices = select_preview_indices(time_s.size, maximum_points)
    figure, axis = plt.subplots(figsize=(10, 4.8))
    axis.plot(time_s[indices] * 1e3, voltage_v[indices], linewidth=0.8)
    axis.set_xlabel("Time [ms]")
    axis.set_ylabel("Voltage [V]")
    axis.set_title("DSO-X 3104T Long-Record Waveform Overview")
    axis.grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def save_zoom_plot(
    path: Path,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    carrier_frequency_hz: float,
    cycles: int,
) -> None:
    plt = configure_plot_font()
    target_span = max(1, cycles) / carrier_frequency_hz
    center = 0.5 * (time_s[0] + time_s[-1])
    mask = (time_s >= center - target_span / 2.0) & (
        time_s <= center + target_span / 2.0
    )
    if np.count_nonzero(mask) < 10:
        mask = np.ones(time_s.size, dtype=bool)

    local_time_ns = (time_s[mask] - center) * 1e9
    figure, axis = plt.subplots(figsize=(10, 4.8))
    axis.plot(local_time_ns, voltage_v[mask], linewidth=1.0)
    axis.set_xlabel("Time Relative to Record Center [ns]")
    axis.set_ylabel("Voltage [V]")
    axis.set_title(f"Waveform Zoom ({cycles} Carrier Cycles)")
    axis.grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def save_spectrum_preview_plot(
    path: Path,
    voltage_v: np.ndarray,
    sample_rate_sps: float,
    maximum_fft_points: int,
    plot_max_frequency_hz: float,
) -> None:
    plt = configure_plot_font()
    n = min(voltage_v.size, maximum_fft_points)
    start = (voltage_v.size - n) // 2
    segment = np.asarray(voltage_v[start : start + n], dtype=np.float64)
    segment -= np.mean(segment)
    window = np.hanning(n)
    coherent_gain = np.mean(window)
    spectrum = np.fft.rfft(segment * window)
    magnitude = 2.0 * np.abs(spectrum) / max(n * coherent_gain, 1e-30)
    magnitude_dbv = 20.0 * np.log10(np.maximum(magnitude, 1e-15))
    frequency_hz = np.fft.rfftfreq(n, d=1.0 / sample_rate_sps)

    maximum = min(plot_max_frequency_hz, sample_rate_sps / 2.0)
    mask = frequency_hz <= maximum

    figure, axis = plt.subplots(figsize=(10, 4.8))
    axis.plot(frequency_hz[mask] / 1e6, magnitude_dbv[mask], linewidth=0.8)
    axis.set_xlabel("Frequency [MHz]")
    axis.set_ylabel("Magnitude [dBV, Preview]")
    axis.set_title("FFT Spectrum Preview")
    axis.grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def main(
    profile_name: Optional[str] = None,
    step_name: Optional[str] = None,
) -> int:
    """真实仪器运行入口。入口脚本通过profile_name选择短记录或长记录。"""
    # 延迟导入项目公共模块，使纯函数单元测试不依赖完整项目目录。
    from dpd_lab._verified_core.common.logging import RunLogger
    from dpd_lab._verified_core.common.paths import get_named_result_dir
    from dpd_lab._verified_core.common.visa import open_visa_resource

    profile = load_keysight_dsox3104t_capture_profile(profile_name_override=profile_name)
    scope_config = load_keysight_dsox3104t_resource()
    expected_model = profile.expected_idn_contains or scope_config[
        "expected_idn_contains"
    ]

    run_id = datetime.now().strftime(
        f"%Y%m%d_%H%M%S_keysight_dsox3104t_ch{profile.channel}_{profile.name}"
    )
    raw_dir = get_named_result_dir("raw") / "keysight_dsox3104t" / run_id
    figure_dir = get_named_result_dir("figures") / "keysight_dsox3104t" / run_id
    log_dir = get_named_result_dir("logs") / "keysight_dsox3104t" / run_id
    metadata_path = (
        get_named_result_dir("metadata") / "keysight_dsox3104t" / f"{run_id}.yaml"
    )

    logger = RunLogger(log_dir, "keysight_dsox3104t_rf_waveform")
    rm = None
    instrument = None
    original_state: Optional[dict[str, Any]] = None
    exit_code = 1

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": step_name or "Keysight_DSOX3104T_RF_Waveform_Capture",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "instrument": scope_config,
        "profile": asdict(profile),
        "user_metadata": profile.metadata_fields,
        "identity": {},
        "original_state": {},
        "channel_metadata": {},
        "acquisition": {},
        "transfer": {},
        "preamble": {},
        "metrics": {},
        "files": {},
        "warnings": [],
        "error": "",
    }

    try:
        logger.write(
            "程序启动",
            message=(
                f"资源={scope_config['resource']}，"
                f"后端={scope_config['visa_backend'] or '系统默认VISA'}，"
                f"通道={profile.channel}，profile={profile.name}"
            ),
        )

        rm, instrument = open_visa_resource(
            scope_config["resource"],
            scope_config["visa_backend"],
            max(scope_config["timeout_ms"], profile.transfer_timeout_ms),
        )
        instrument.timeout = profile.transfer_timeout_ms
        instrument.chunk_size = profile.visa_chunk_size_bytes
        instrument.write_termination = "\n"
        instrument.read_termination = "\n"

        logger.write(
            "打开示波器VISA资源",
            level="OK",
            requested=scope_config["resource"],
            actual=scope_config["resource"],
        )

        try:
            instrument.clear()
            logger.write("清理VISA输入输出缓冲区", level="OK")
        except Exception as error:
            warning = f"VISA clear失败：{type(error).__name__}: {error}"
            metadata["warnings"].append(warning)
            logger.write("清理VISA缓冲区失败", level="WARNING", actual=warning)

        idn = query_text(instrument, "*IDN?")
        matched = keysight_dsox3104t_model_matches(idn, expected_model)
        metadata["identity"] = {"idn": idn, "model_match": matched}
        logger.write(
            "查询示波器身份",
            level="OK" if matched else "ERROR",
            command="*IDN?",
            requested=expected_model,
            actual=idn,
        )
        if not matched:
            raise RuntimeError(f"仪器型号不匹配：{idn}")

        historical_errors = drain_error_queue(instrument)
        logger.write(
            "清理连接前错误队列",
            level="WARNING" if historical_errors else "OK",
            actual=str(historical_errors or "+0,No error"),
        )
        metadata["historical_errors"] = historical_errors

        original_state = capture_original_state(instrument)
        metadata["original_state"] = original_state
        metadata["channel_metadata"] = capture_channel_metadata(
            instrument, profile.channel
        )
        logger.write(
            "读取示波器原始状态",
            level="OK",
            actual=str(original_state),
        )

        configure_capture(instrument, profile)
        logger.write(
            "配置单通道射频波形采集状态",
            level="OK",
            actual=(
                f"CH{profile.channel}，"
                + (
                    f"时基={profile.timebase_scale_s_per_div:.6g} s/div，"
                    if profile.change_timebase
                    else "保留当前时基，"
                )
                + "MAIN、NORMal、AUTO"
            ),
            message=(
                "不修改输入阻抗、耦合、探头倍率、量程和偏置；"
                "如启用单通道优化，只临时关闭其他通道显示。"
            ),
        )

        digitize_start = time.perf_counter()
        opc = perform_digitize(instrument, profile.channel)
        digitize_elapsed_s = time.perf_counter() - digitize_start
        logger.write(
            "执行单次数字化采集",
            level="OK" if opc == "1" else "WARNING",
            command=f":DIGitize CHANnel{profile.channel}",
            actual=f"OPC={opc}，耗时={digitize_elapsed_s:.3f} s",
        )

        hardware_sample_rate_sps = query_float(instrument, ":ACQuire:SRATe?")
        hardware_acquisition_points = query_int(instrument, ":ACQuire:POINts?")
        metadata["acquisition"] = {
            "digitize_opc": opc,
            "digitize_elapsed_s": digitize_elapsed_s,
            "hardware_sample_rate_sps": hardware_sample_rate_sps,
            "hardware_acquisition_points": hardware_acquisition_points,
            "timebase_scale_s_per_div": query_float(
                instrument, ":TIMebase:SCALe?"
            ),
            "timebase_position_s": query_float(
                instrument, ":TIMebase:POSition?"
            ),
        }
        logger.write(
            "读取硬件采集参数",
            level="OK",
            actual=str(metadata["acquisition"]),
        )

        transfer_info = configure_waveform_transfer(
            instrument,
            profile.channel,
            profile.requested_points,
        )
        metadata["transfer"] = transfer_info
        logger.write(
            "配置RAW波形传输",
            level="OK",
            requested=str(profile.requested_points),
            actual=str(transfer_info),
        )

        preamble_text = query_text(instrument, ":WAVeform:PREamble?")
        preamble = parse_keysight_dsox3104t_waveform_preamble(preamble_text)
        metadata["preamble"] = asdict(preamble)
        logger.write(
            "读取波形前导参数",
            level="OK",
            command=":WAVeform:PREamble?",
            requested=f"{transfer_info['instrument_points_setting']}点",
            actual=(
                f"前导点数={preamble.points}，"
                f"X增量={preamble.x_increment_s:.6e} s"
            ),
        )

        download_start = time.perf_counter()
        raw_codes = download_waveform(instrument)
        download_elapsed_s = time.perf_counter() - download_start
        time_s, voltage_v = scale_keysight_dsox3104t_waveform(raw_codes, preamble)

        if raw_codes.size != preamble.points:
            raise RuntimeError(
                f"下载点数{raw_codes.size}与前导点数{preamble.points}不一致"
            )

        metrics = calculate_keysight_dsox3104t_waveform_metrics(
            raw_codes,
            voltage_v,
            time_s,
            hardware_sample_rate_sps,
            profile.carrier_frequency_hz,
            profile.maximum_harmonic,
            profile.fft_points,
        )
        metrics["download_elapsed_s"] = download_elapsed_s
        metrics["usb_payload_rate_bytes_per_s"] = (
            raw_codes.nbytes / download_elapsed_s
            if download_elapsed_s > 0
            else None
        )
        metadata["metrics"] = metrics

        if not metrics["harmonic_nyquist_pass"]:
            raise RuntimeError(
                "传输后的有效采样率不满足最高目标谐波的奈奎斯特条件："
                f"fs={metrics['transfer_sample_rate_sps']:.6g}，"
                f"最低要求={metrics['minimum_sample_rate_for_harmonics_sps']:.6g}"
            )
        if metrics["transfer_sample_rate_sps"] < profile.sample_rate_warning_sps:
            warning = (
                "传输后的有效采样率低于建议值："
                f"{metrics['transfer_sample_rate_sps']:.6g} < "
                f"{profile.sample_rate_warning_sps:.6g} Sa/s"
            )
            metadata["warnings"].append(warning)
            logger.write("有效采样率偏低", level="WARNING", actual=warning)
        if metrics["clipped_ratio"] > 0:
            warning = f"检测到削顶码比例={metrics['clipped_ratio']:.6e}"
            metadata["warnings"].append(warning)
            logger.write("检测到波形削顶", level="WARNING", actual=warning)
        if metrics["hole_ratio"] > 0:
            warning = f"检测到未采集空洞码比例={metrics['hole_ratio']:.6e}"
            metadata["warnings"].append(warning)
            logger.write("检测到波形空洞码", level="WARNING", actual=warning)

        logger.write(
            "完成波形下载与缩放恢复",
            level="OK",
            actual=str(metrics),
        )

        raw_dir.mkdir(parents=True, exist_ok=True)
        figure_dir.mkdir(parents=True, exist_ok=True)

        files: dict[str, str] = {}
        if profile.save_raw_binary:
            raw_binary_path = raw_dir / f"channel{profile.channel}_raw_codes.bin"
            raw_codes.tofile(raw_binary_path)
            files["raw_binary"] = str(raw_binary_path)

        if profile.save_npz:
            npz_path = raw_dir / f"channel{profile.channel}_waveform_full.npz"
            np.savez(
                npz_path,
                time_s=time_s,
                voltage_v=voltage_v.astype(np.float32),
                raw_code=raw_codes,
                sample_rate_sps=np.array(
                    [metrics["transfer_sample_rate_sps"]], dtype=np.float64
                ),
                carrier_frequency_hz=np.array(
                    [profile.carrier_frequency_hz], dtype=np.float64
                ),
            )
            files["npz"] = str(npz_path)

        if profile.save_full_csv:
            full_csv_path = raw_dir / f"channel{profile.channel}_waveform_full.csv"
            save_full_csv(full_csv_path, time_s, voltage_v, raw_codes)
            files["full_csv"] = str(full_csv_path)

        if profile.save_preview_csv:
            preview_csv_path = (
                raw_dir / f"channel{profile.channel}_waveform_preview.csv"
            )
            preview_count = save_preview_csv(
                preview_csv_path,
                time_s,
                voltage_v,
                raw_codes,
                profile.preview_points,
            )
            files["preview_csv"] = str(preview_csv_path)
            metadata["transfer"]["preview_csv_points"] = preview_count

        preamble_path = raw_dir / f"channel{profile.channel}_preamble.yaml"
        save_yaml(
            preamble_path,
            {
                "preamble_raw": preamble_text,
                "preamble": asdict(preamble),
                "transfer": transfer_info,
            },
        )
        files["preamble_yaml"] = str(preamble_path)

        if profile.save_png:
            overview_path = (
                figure_dir / f"channel{profile.channel}_waveform_overview.png"
            )
            zoom_path = figure_dir / f"channel{profile.channel}_waveform_zoom.png"
            spectrum_path = (
                figure_dir / f"channel{profile.channel}_spectrum_preview.png"
            )
            save_overview_plot(
                overview_path, time_s, voltage_v, profile.preview_points
            )
            save_zoom_plot(
                zoom_path,
                time_s,
                voltage_v,
                profile.carrier_frequency_hz,
                profile.zoom_cycles,
            )
            save_spectrum_preview_plot(
                spectrum_path,
                voltage_v,
                metrics["transfer_sample_rate_sps"],
                profile.fft_points,
                plot_max_frequency_hz=max(
                    100e6,
                    profile.maximum_harmonic
                    * profile.carrier_frequency_hz
                    * 1.15,
                ),
            )
            files.update(
                {
                    "overview_png": str(overview_path),
                    "zoom_png": str(zoom_path),
                    "spectrum_png": str(spectrum_path),
                }
            )

        metadata["files"] = files
        final_errors = drain_error_queue(instrument)
        metadata["final_scpi_errors"] = final_errors
        logger.write(
            "检查示波器系统错误队列",
            level="WARNING" if final_errors else "OK",
            actual=str(final_errors or "+0,No error"),
        )
        if final_errors:
            raise RuntimeError(f"采集结束后存在SCPI错误：{final_errors}")

        metadata["status"] = "success"
        logger.write(
            "DSO-X 3104T单通道射频波形采集成功",
            level="OK",
            actual=(
                f"CH{profile.channel}，下载{raw_codes.size}点，"
                f"时长={metrics['duration_s']:.6g} s，"
                f"有效采样率={metrics['transfer_sample_rate_sps']:.6g} Sa/s，"
                f"主频={metrics['estimated_frequency_hz']:.6g} Hz"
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
            "DSO-X 3104T射频波形采集失败",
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
                        profile.resume_run_after_capture,
                    )
                    logger.write(
                        "恢复示波器原始设置与运行状态",
                        level="OK",
                    )
                except Exception as restore_error:
                    warning = (
                        f"{type(restore_error).__name__}: {restore_error}"
                    )
                    metadata["warnings"].append(
                        f"恢复示波器状态失败：{warning}"
                    )
                    logger.write(
                        "恢复示波器状态失败",
                        level="WARNING",
                        actual=warning,
                    )
            elif profile.resume_run_after_capture:
                try:
                    instrument.write(":RUN")
                    logger.write("恢复示波器RUN状态", level="OK")
                except Exception as run_error:
                    logger.write(
                        "恢复示波器RUN状态失败",
                        level="WARNING",
                        actual=f"{type(run_error).__name__}: {run_error}",
                    )

        if instrument is not None:
            try:
                instrument.close()
                logger.write("关闭示波器会话", level="OK")
            except Exception as close_error:
                logger.write(
                    "关闭示波器会话失败",
                    level="WARNING",
                    actual=f"{type(close_error).__name__}: {close_error}",
                )

        if rm is not None:
            try:
                rm.close()
                logger.write("关闭VISA资源管理器", level="OK")
            except Exception as close_error:
                logger.write(
                    "关闭VISA资源管理器失败",
                    level="WARNING",
                    actual=f"{type(close_error).__name__}: {close_error}",
                )

        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        metadata["exit_code"] = exit_code
        save_yaml(metadata_path, metadata)
        logger.write(
            "保存射频波形采集元数据",
            level="OK",
            actual=str(metadata_path),
        )
        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
