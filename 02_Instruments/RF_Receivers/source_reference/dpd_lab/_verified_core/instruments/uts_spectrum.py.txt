# -*- coding: utf-8 -*-
"""UNI-T UTS3036A载波频谱独立采集。

正式入口：
    python steps/01_single_instrument/step02_uts3036a.py

正式配置：
    config/00_project.yaml
    config/01_single_instrument/step02_uts3036a.yaml

本模块只控制UTS3036A，不会打开任何射频源。输入端只允许接入已确认的低功率链路，
功率放大器输出不得直接接入频谱仪。采集过程中不执行*RST，并在结束时恢复原始关键设置。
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
    get_uni_t_uts3036a_carrier_spectrum_trace_config,
    get_uni_t_uts3036a_instrument_config,
)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@dataclass(frozen=True)
class UniTUts3036ACarrierSpectrumTraceConfig:
    """一次标准频谱Trace采集所需的全部配置。"""

    center_frequency_hz: float
    span_hz: float
    rbw_hz: float
    vbw_mode: str
    vbw_hz: Optional[float]
    reference_level_dbm: float
    input_attenuation_mode: str
    input_attenuation_db: float
    preamplifier_enabled: bool
    sweep_points: int
    trace_name: str
    trace_type: str
    single_sweep: bool
    restore_instrument_settings: bool
    resume_continuous_sweep_after_capture: bool
    transfer_format: str
    error_query: str
    maximum_error_reads: int
    save_csv: bool
    save_png: bool
    save_metadata: bool
    marker_search_half_span_hz: float
    notes: str


def normalize_uni_t_uts3036a_model_text(value: str) -> str:
    """去除空格和标点，使UTS3036A、UTS-3036A等写法可以比较。"""
    return "".join(ch for ch in str(value).upper() if ch.isalnum())


def uni_t_uts3036a_model_matches(idn: str, expected_model: str) -> bool:
    """判断*IDN?中是否包含期望型号。"""
    expected = normalize_uni_t_uts3036a_model_text(expected_model)
    actual = normalize_uni_t_uts3036a_model_text(idn)
    return bool(expected) and expected in actual


def parse_uni_t_uts3036a_ascii_trace(response: str) -> np.ndarray:
    """解析`:TRACe:DATA? TRACE1`返回的ASCII逗号分隔功率数组。

    返回值单位由频谱仪当前幅度单位决定；标准频谱模式默认是dBm。
    """
    text = str(response).strip().replace("\r", "").replace("\n", ",")
    fields = [item.strip() for item in text.split(",") if item.strip()]
    if not fields:
        raise ValueError("Trace返回为空")
    try:
        values = np.asarray([float(item) for item in fields], dtype=np.float64)
    except ValueError as error:
        raise ValueError(f"Trace包含无法解析的字段：{text[:200]!r}") from error
    if values.size < 2:
        raise ValueError(f"Trace点数过少：{values.size}")
    if not np.all(np.isfinite(values)):
        raise ValueError("Trace中存在NaN或无穷大")
    return values


def build_uni_t_uts3036a_frequency_axis(
    start_frequency_hz: float,
    stop_frequency_hz: float,
    points: int,
) -> np.ndarray:
    """根据起始频率、终止频率和Trace点数构造等间隔频率轴。"""
    if points < 2:
        raise ValueError("频率轴至少需要2个点")
    if stop_frequency_hz <= start_frequency_hz:
        raise ValueError("终止频率必须大于起始频率")
    return np.linspace(start_frequency_hz, stop_frequency_hz, points)


def calculate_uni_t_uts3036a_trace_metrics(
    frequency_hz: np.ndarray,
    amplitude_dbm: np.ndarray,
    expected_carrier_hz: float,
    marker_search_half_span_hz: float,
) -> dict[str, Any]:
    """计算Trace点数、频率步长、全局峰值和载波附近峰值。"""
    frequency = np.asarray(frequency_hz, dtype=np.float64)
    amplitude = np.asarray(amplitude_dbm, dtype=np.float64)
    if frequency.size != amplitude.size:
        raise ValueError("频率轴和幅度数组长度不一致")
    if frequency.size < 2:
        raise ValueError("Trace点数不足")

    global_index = int(np.argmax(amplitude))
    local_mask = np.abs(frequency - expected_carrier_hz) <= marker_search_half_span_hz
    local_indices = np.flatnonzero(local_mask)
    if local_indices.size:
        local_index = int(local_indices[np.argmax(amplitude[local_indices])])
    else:
        local_index = global_index

    # 使用中位数估计频率步长，避免浮点末位误差。
    frequency_step_hz = float(np.median(np.diff(frequency)))
    # 排除载波附近区域后估计一个仅供快速观察的噪声底中位数。
    noise_mask = np.abs(frequency - frequency[local_index]) > max(
        5.0 * frequency_step_hz,
        marker_search_half_span_hz,
    )
    noise_floor = (
        float(np.median(amplitude[noise_mask]))
        if np.any(noise_mask)
        else float("nan")
    )

    return {
        "trace_points": int(amplitude.size),
        "start_frequency_hz": float(frequency[0]),
        "stop_frequency_hz": float(frequency[-1]),
        "frequency_step_hz": frequency_step_hz,
        "global_peak_frequency_hz": float(frequency[global_index]),
        "global_peak_amplitude_dbm": float(amplitude[global_index]),
        "carrier_peak_frequency_hz": float(frequency[local_index]),
        "carrier_peak_amplitude_dbm": float(amplitude[local_index]),
        "carrier_frequency_error_hz": float(frequency[local_index] - expected_carrier_hz),
        "noise_floor_median_dbm_preview": noise_floor,
        "carrier_to_noise_preview_db": (
            float(amplitude[local_index] - noise_floor)
            if math.isfinite(noise_floor)
            else float("nan")
        ),
    }


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML顶层必须是映射：{path}")
    return data


def load_uni_t_uts3036a_carrier_trace_runtime_config(project_root: Path = PROJECT_ROOT) -> tuple[dict[str, Any], UniTUts3036ACarrierSpectrumTraceConfig]:
    """读取仪器资源和频谱Trace参数，并执行不涉及真机的格式校验。"""
    # V8正式入口统一从00_project.yaml和step02_uts3036a.yaml读取。
    # project_root参数仅保留调用签名兼容性，正式配置统一由当前YAML适配器读取。
    instrument = get_uni_t_uts3036a_instrument_config()
    section = get_uni_t_uts3036a_carrier_spectrum_trace_config()
    resource = str(instrument.get("resource", "")).strip()
    if not resource:
        raise ValueError("config/00_project.yaml中的UTS3036A resource为空")

    config = UniTUts3036ACarrierSpectrumTraceConfig(
        center_frequency_hz=float(section["center_frequency_hz"]),
        span_hz=float(section["span_hz"]),
        rbw_hz=float(section["rbw_hz"]),
        vbw_mode=str(section.get("vbw_mode", "AUTO")).upper(),
        vbw_hz=(
            None if section.get("vbw_hz") is None else float(section["vbw_hz"])
        ),
        reference_level_dbm=float(section["reference_level_dbm"]),
        input_attenuation_mode=str(
            section.get("input_attenuation_mode", "MANUAL")
        ).upper(),
        input_attenuation_db=float(section["input_attenuation_db"]),
        preamplifier_enabled=bool(section.get("preamplifier_enabled", False)),
        sweep_points=int(section.get("sweep_points", 1001)),
        trace_name=str(section.get("trace_name", "TRACE1")).upper(),
        trace_type=str(section.get("trace_type", "WRITE")).upper(),
        single_sweep=bool(section.get("single_sweep", True)),
        restore_instrument_settings=bool(
            section.get("restore_instrument_settings", True)
        ),
        resume_continuous_sweep_after_capture=bool(
            section.get("resume_continuous_sweep_after_capture", True)
        ),
        transfer_format=str(section.get("transfer_format", "ASCII")).upper(),
        error_query=str(section.get("error_query", ":SYSTem:ERRor?")),
        maximum_error_reads=int(section.get("maximum_error_reads", 20)),
        save_csv=bool(section.get("save_csv", True)),
        save_png=bool(section.get("save_png", True)),
        save_metadata=bool(section.get("save_metadata", True)),
        marker_search_half_span_hz=float(
            section.get("marker_search_half_span_hz", 100e3)
        ),
        notes=str(section.get("notes", "")),
    )

    if config.center_frequency_hz <= 0 or config.span_hz <= 0:
        raise ValueError("中心频率和Span必须大于0")
    if config.rbw_hz <= 0:
        raise ValueError("RBW必须大于0")
    if config.vbw_mode not in {"AUTO", "MANUAL"}:
        raise ValueError("vbw_mode只允许AUTO或MANUAL")
    if config.vbw_mode == "MANUAL" and not config.vbw_hz:
        raise ValueError("手动VBW模式必须填写vbw_hz")
    if config.input_attenuation_mode not in {"AUTO", "MANUAL"}:
        raise ValueError("input_attenuation_mode只允许AUTO或MANUAL")
    if config.sweep_points < 101:
        raise ValueError("sweep_points过少")
    if config.transfer_format != "ASCII":
        raise ValueError("V2首次真机验证只启用ASCII Trace传输")

    instrument_config = {
        "resource": resource,
        "visa_backend": str(instrument.get("visa_backend", "")).strip(),
        "timeout_ms": int(instrument.get("timeout_ms", 30000)),
        "expected_idn_contains": str(
            instrument.get("expected_idn_contains", "UTS3036A")
        ),
    }
    return instrument_config, config


def query_uni_t_uts3036a_text(instrument: Any, command: str) -> str:
    return str(instrument.query(command)).strip()


def safe_query_uni_t_uts3036a(instrument: Any, command: str) -> str:
    """非关键状态查询失败时保留错误文本，不中断主采集。"""
    try:
        return query_uni_t_uts3036a_text(instrument, command)
    except Exception as error:  # 真机差异由日志记录
        return f"QUERY_FAILED: {type(error).__name__}: {error}"


def _write_and_verify_float(
    instrument: Any,
    set_command: str,
    query_command: str,
    requested: float,
) -> float:
    """写入一个浮点SCPI参数并立即回读，防止仪器静默拒绝设置。"""
    instrument.write(set_command)
    actual = float(query_uni_t_uts3036a_text(instrument, query_command))
    return actual


_UTS3036A_UNDOCUMENTED_ERROR_QUERIES = {
    ":SYSTEM:ERROR?",
    ":SYST:ERR?",
    "SYSTEM:ERROR?",
    "SYST:ERR?",
}


def drain_uni_t_uts3036a_error_queue(
    instrument: Any,
    error_query: str,
    maximum_reads: int,
) -> tuple[list[dict[str, Any]], str]:
    """读取系统错误队列，或在该固件不支持时明确跳过。

    UTS3036A V1.04.0079及当前编程手册没有定义`:SYSTem:ERRor?`。
    真机验证表明向该型号发送该命令会产生`-113 Undefined header`并弹出
    前面板远程命令错误窗口。为避免“查询错误本身制造新错误”，已知的
    未文档化命令和显式`DISABLED`配置均不再发送到仪器。
    """
    normalized = str(error_query or "").strip().upper().replace(" ", "")
    if normalized in {"", "NONE", "DISABLED", "UNSUPPORTED"}:
        return [], "disabled_by_config"
    if normalized in _UTS3036A_UNDOCUMENTED_ERROR_QUERIES:
        return [], "disabled_undocumented_for_uts3036a"

    errors: list[dict[str, Any]] = []
    try:
        for _ in range(maximum_reads):
            raw = query_uni_t_uts3036a_text(instrument, error_query)
            first, _, remainder = raw.partition(",")
            try:
                code = int(float(first.replace("+", "").strip()))
            except ValueError:
                return errors, f"unparseable:{raw}"
            if code == 0:
                return errors, raw
            errors.append(
                {"code": code, "message": remainder.strip().strip('"'), "raw": raw}
            )
        return errors, "maximum_reads_reached"
    except Exception as error:
        return errors, f"unsupported:{type(error).__name__}:{error}"


def prepare_uni_t_uts3036a_sa_mode(instrument: Any) -> dict[str, str]:
    """清理状态并切换到标准频谱扫描（SA）模式。

    Step02的I/Q任务完成后仪器可能仍停留在IQ模式。SA参数命令在IQ模式下会触发
    `-113 Undefined header`。本函数先保存原测量模块，再用编程手册规定的
    `:INSTrument:SELect SA`切换并回读确认。`*CLS`只清状态寄存器，不执行
    `*RST`，不会重置用户设置。
    """
    instrument.write("*CLS")
    original_module = query_uni_t_uts3036a_text(
        instrument, ":INSTrument:SELect?"
    ).strip().upper()
    if original_module != "SA":
        instrument.write(":INSTrument:SELect SA")
        opc = query_uni_t_uts3036a_text(instrument, "*OPC?")
        if opc != "1":
            raise RuntimeError(f"UTS3036A切换SA模式时*OPC?异常：{opc}")
        time.sleep(0.5)
    active_module = query_uni_t_uts3036a_text(
        instrument, ":INSTrument:SELect?"
    ).strip().upper()
    if active_module != "SA":
        raise RuntimeError(
            f"UTS3036A未进入SA模式：original={original_module}, actual={active_module}"
        )
    return {
        "original_measurement_module": original_module,
        "active_measurement_module": active_module,
    }


def capture_uni_t_uts3036a_original_state(instrument: Any) -> dict[str, str]:
    """切换到SA后保存本模块可能修改的关键状态。"""
    module_state = prepare_uni_t_uts3036a_sa_mode(instrument)
    commands = {
        "center_frequency_hz": ":FREQuency:CENTer?",
        "span_hz": ":FREQuency:SPAN?",
        "rbw_auto": ":BANDwidth:AUTO?",
        "rbw_hz": ":BANDwidth?",
        "vbw_auto": ":BANDwidth:VIDeo:AUTO?",
        "vbw_hz": ":BANDwidth:VIDeo?",
        "reference_level_dbm": ":DISPlay:WINDow:TRACe:Y:RLEVel?",
        "attenuation_auto": ":POWer:ATTenuation:AUTO?",
        "attenuation_db": ":POWer:ATTenuation?",
        "preamplifier": ":POWer:GAIN:STATe?",
        "sweep_points": ":SWEep:POINts?",
        "continuous_sweep": ":INITiate:CONTinuous?",
        "trace_type": ":TRACe1:TYPE?",
    }
    state = dict(module_state)
    state.update(
        {name: safe_query_uni_t_uts3036a(instrument, command) for name, command in commands.items()}
    )
    return state


def configure_uni_t_uts3036a_spectrum(instrument: Any, config: UniTUts3036ACarrierSpectrumTraceConfig) -> dict[str, Any]:
    """设置标准频谱模式参数并回读。

    这里使用编程手册中的完整SCPI命令，不依赖前面板菜单语言。
    """
    actual: dict[str, Any] = {}
    actual["center_frequency_hz"] = _write_and_verify_float(
        instrument,
        f":FREQuency:CENTer {config.center_frequency_hz:.12g}",
        ":FREQuency:CENTer?",
        config.center_frequency_hz,
    )
    actual["span_hz"] = _write_and_verify_float(
        instrument,
        f":FREQuency:SPAN {config.span_hz:.12g}",
        ":FREQuency:SPAN?",
        config.span_hz,
    )

    instrument.write(":BANDwidth:AUTO OFF")
    actual["rbw_hz"] = _write_and_verify_float(
        instrument,
        f":BANDwidth {config.rbw_hz:.12g}",
        ":BANDwidth?",
        config.rbw_hz,
    )

    if config.vbw_mode == "AUTO":
        instrument.write(":BANDwidth:VIDeo:AUTO ON")
        actual["vbw_auto"] = safe_query_uni_t_uts3036a(instrument, ":BANDwidth:VIDeo:AUTO?")
        actual["vbw_hz"] = safe_query_uni_t_uts3036a(instrument, ":BANDwidth:VIDeo?")
    else:
        instrument.write(":BANDwidth:VIDeo:AUTO OFF")
        actual["vbw_hz"] = _write_and_verify_float(
            instrument,
            f":BANDwidth:VIDeo {config.vbw_hz:.12g}",
            ":BANDwidth:VIDeo?",
            float(config.vbw_hz),
        )

    actual["reference_level_dbm"] = _write_and_verify_float(
        instrument,
        f":DISPlay:WINDow:TRACe:Y:RLEVel {config.reference_level_dbm:.12g}",
        ":DISPlay:WINDow:TRACe:Y:RLEVel?",
        config.reference_level_dbm,
    )

    if config.input_attenuation_mode == "AUTO":
        instrument.write(":POWer:ATTenuation:AUTO ON")
        actual["attenuation_auto"] = safe_query_uni_t_uts3036a(
            instrument, ":POWer:ATTenuation:AUTO?"
        )
        actual["attenuation_db"] = safe_query_uni_t_uts3036a(instrument, ":POWer:ATTenuation?")
    else:
        instrument.write(":POWer:ATTenuation:AUTO OFF")
        actual["attenuation_db"] = _write_and_verify_float(
            instrument,
            f":POWer:ATTenuation {config.input_attenuation_db:.12g}",
            ":POWer:ATTenuation?",
            config.input_attenuation_db,
        )

    instrument.write(
        f":POWer:GAIN:STATe {'ON' if config.preamplifier_enabled else 'OFF'}"
    )
    actual["preamplifier"] = safe_query_uni_t_uts3036a(instrument, ":POWer:GAIN:STATe?")

    instrument.write(f":SWEep:POINts {config.sweep_points}")
    actual["sweep_points"] = int(float(query_uni_t_uts3036a_text(instrument, ":SWEep:POINts?")))

    instrument.write(":TRACe:SELect 1")
    instrument.write(f":TRACe1:TYPE {config.trace_type}")
    instrument.write(":TRACe1:DISPlay ON")
    actual["trace_type"] = safe_query_uni_t_uts3036a(instrument, ":TRACe1:TYPE?")

    # ASCII首次验证最直观，便于直接检查原始返回文本。
    instrument.write(":FORMat ASCii")
    actual["trace_format"] = safe_query_uni_t_uts3036a(instrument, ":FORMat?")
    return actual


def perform_uni_t_uts3036a_single_sweep(instrument: Any) -> tuple[str, float]:
    """关闭连续扫频，执行一帧新扫频并用*OPC?等待完成。"""
    instrument.write(":INITiate:CONTinuous OFF")
    start = time.perf_counter()
    instrument.write(":INITiate:IMMediate")
    opc = query_uni_t_uts3036a_text(instrument, "*OPC?")
    return opc, time.perf_counter() - start


def restore_uni_t_uts3036a_original_state(instrument: Any, state: dict[str, str]) -> list[str]:
    """恢复SA参数，并在最后返回进入本步骤前的测量模块。"""
    warnings: list[str] = []

    def restore(command: str, value: str) -> None:
        if not value or value.startswith("QUERY_FAILED"):
            return
        try:
            instrument.write(f"{command} {value}")
        except Exception as error:
            warnings.append(f"恢复{command}失败：{type(error).__name__}: {error}")

    restore(":FREQuency:CENTer", state.get("center_frequency_hz", ""))
    restore(":FREQuency:SPAN", state.get("span_hz", ""))
    restore(":BANDwidth:AUTO", state.get("rbw_auto", ""))
    if state.get("rbw_auto", "").strip() in {"0", "OFF"}:
        restore(":BANDwidth", state.get("rbw_hz", ""))
    restore(":BANDwidth:VIDeo:AUTO", state.get("vbw_auto", ""))
    if state.get("vbw_auto", "").strip() in {"0", "OFF"}:
        restore(":BANDwidth:VIDeo", state.get("vbw_hz", ""))
    restore(
        ":DISPlay:WINDow:TRACe:Y:RLEVel",
        state.get("reference_level_dbm", ""),
    )
    restore(":POWer:ATTenuation:AUTO", state.get("attenuation_auto", ""))
    if state.get("attenuation_auto", "").strip() in {"0", "OFF"}:
        restore(":POWer:ATTenuation", state.get("attenuation_db", ""))
    restore(":POWer:GAIN:STATe", state.get("preamplifier", ""))
    restore(":SWEep:POINts", state.get("sweep_points", ""))
    restore(":TRACe1:TYPE", state.get("trace_type", ""))
    restore(":INITiate:CONTinuous", state.get("continuous_sweep", ""))

    original_module = state.get("original_measurement_module", "").strip().upper()
    if original_module and original_module != "SA" and not original_module.startswith("QUERY_FAILED"):
        try:
            instrument.write(f":INSTrument:SELect {original_module}")
            opc = query_uni_t_uts3036a_text(instrument, "*OPC?")
            if opc != "1":
                warnings.append(f"恢复测量模块{original_module}时*OPC?异常：{opc}")
            else:
                time.sleep(0.5)
                actual_module = query_uni_t_uts3036a_text(
                    instrument, ":INSTrument:SELect?"
                ).strip().upper()
                if actual_module != original_module:
                    warnings.append(
                        f"恢复测量模块不一致：requested={original_module}, actual={actual_module}"
                    )
        except Exception as error:
            warnings.append(
                f"恢复测量模块{original_module}失败：{type(error).__name__}: {error}"
            )
    return warnings


def save_uni_t_uts3036a_trace_csv(path: Path, frequency_hz: np.ndarray, amplitude_dbm: np.ndarray) -> None:
    """保存Excel可直接打开的UTF-8 BOM CSV。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["index", "frequency_hz", "amplitude_dbm"])
        writer.writerows(
            (
                index,
                f"{float(frequency):.12e}",
                f"{float(amplitude):.9e}",
            )
            for index, (frequency, amplitude) in enumerate(
                zip(frequency_hz, amplitude_dbm)
            )
        )


def save_uni_t_uts3036a_trace_plot(
    path: Path,
    frequency_hz: np.ndarray,
    amplitude_dbm: np.ndarray,
    metrics: dict[str, Any],
) -> None:
    """延迟导入Matplotlib，避免在VISA初始化前加载额外DLL。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axis = plt.subplots(figsize=(10, 5))
    axis.plot(frequency_hz / 1e6, amplitude_dbm, linewidth=0.9)
    axis.scatter(
        [metrics["carrier_peak_frequency_hz"] / 1e6],
        [metrics["carrier_peak_amplitude_dbm"]],
        s=25,
        zorder=3,
    )
    axis.set_xlabel("Frequency [MHz]")
    axis.set_ylabel("Amplitude [dBm]")
    axis.set_title("UNI-T UTS3036A Spectrum Trace")
    axis.grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)


def main() -> int:
    """Step02载波频谱真机运行入口。"""
    from dpd_lab._verified_core.common.logging import RunLogger
    from dpd_lab._verified_core.common.paths import get_named_result_dir
    from dpd_lab._verified_core.common.visa import open_visa_resource

    instrument_config, config = load_uni_t_uts3036a_carrier_trace_runtime_config()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_uni_t_uts3036a_carrier_spectrum_trace")
    raw_dir = get_named_result_dir("raw") / "uni_t_uts3036a" / run_id
    figure_dir = get_named_result_dir("figures") / "uni_t_uts3036a" / run_id
    log_dir = get_named_result_dir("logs") / "uni_t_uts3036a" / run_id
    metadata_path = (
        get_named_result_dir("metadata") / "uni_t_uts3036a" / f"{run_id}.yaml"
    )
    logger = RunLogger(log_dir, "uni_t_uts3036a_carrier_spectrum_trace")

    rm = None
    instrument = None
    original_state: Optional[dict[str, str]] = None
    exit_code = 1
    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": "UTS3036A_Carrier_Spectrum_Trace",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "instrument": instrument_config,
        "config": asdict(config),
        "identity": {},
        "original_state": {},
        "actual_settings": {},
        "sweep": {},
        "metrics": {},
        "files": {},
        "historical_errors": [],
        "final_error_state": "unknown",
        "warnings": [],
        "error": "",
    }

    try:
        logger.write(
            "程序启动",
            message=(
                f"资源={instrument_config['resource']}，"
                f"后端={instrument_config['visa_backend'] or '系统默认VISA'}"
            ),
        )
        rm, instrument = open_visa_resource(
            instrument_config["resource"],
            instrument_config["visa_backend"],
            instrument_config["timeout_ms"],
        )
        logger.write("打开频谱仪VISA资源", level="OK")

        idn = query_uni_t_uts3036a_text(instrument, "*IDN?")
        matched = uni_t_uts3036a_model_matches(idn, instrument_config["expected_idn_contains"])
        metadata["identity"] = {"idn": idn, "model_match": matched}
        logger.write(
            "查询频谱仪身份",
            level="OK" if matched else "ERROR",
            command="*IDN?",
            requested=instrument_config["expected_idn_contains"],
            actual=idn,
        )
        if not matched:
            raise RuntimeError(f"连接对象不是预期UTS3036A：{idn}")

        historical, historical_state = drain_uni_t_uts3036a_error_queue(
            instrument, config.error_query, config.maximum_error_reads
        )
        metadata["historical_errors"] = historical
        if historical_state.startswith("unsupported"):
            warning = f"系统错误查询命令待固件确认：{historical_state}"
            metadata["warnings"].append(warning)
            logger.write("检查历史错误队列", level="WARNING", actual=warning)
        else:
            logger.write(
                "检查历史错误队列",
                level="WARNING" if historical else "OK",
                actual=str(historical or historical_state),
            )

        original_state = capture_uni_t_uts3036a_original_state(instrument)
        metadata["original_state"] = original_state
        logger.write("读取频谱仪原始关键设置", level="OK", actual=str(original_state))

        actual_settings = configure_uni_t_uts3036a_spectrum(instrument, config)
        metadata["actual_settings"] = actual_settings
        logger.write("配置标准频谱参数", level="OK", actual=str(actual_settings))

        opc, elapsed_s = perform_uni_t_uts3036a_single_sweep(instrument)
        metadata["sweep"] = {"opc": opc, "elapsed_s": elapsed_s}
        logger.write(
            "执行单次扫频",
            level="OK" if opc == "1" else "WARNING",
            command=":INITiate:IMMediate; *OPC?",
            actual=f"OPC={opc}，耗时={elapsed_s:.3f} s",
        )

        start_frequency_hz = float(query_uni_t_uts3036a_text(instrument, ":FREQuency:STARt?"))
        stop_frequency_hz = float(query_uni_t_uts3036a_text(instrument, ":FREQuency:STOP?"))
        trace_response = query_uni_t_uts3036a_text(
            instrument, f":TRACe:DATA? {config.trace_name}"
        )
        # 先保存仪器原始返回，便于真机固件格式不兼容时直接交给本地Codex分析。
        raw_dir.mkdir(parents=True, exist_ok=True)
        trace_raw_path = raw_dir / "spectrum_trace_raw.txt"
        trace_raw_path.write_text(trace_response, encoding="utf-8")
        metadata["files"]["trace_raw_text"] = str(trace_raw_path)

        amplitude_dbm = parse_uni_t_uts3036a_ascii_trace(trace_response)
        frequency_hz = build_uni_t_uts3036a_frequency_axis(
            start_frequency_hz,
            stop_frequency_hz,
            amplitude_dbm.size,
        )
        metrics = calculate_uni_t_uts3036a_trace_metrics(
            frequency_hz,
            amplitude_dbm,
            config.center_frequency_hz,
            config.marker_search_half_span_hz,
        )
        metadata["metrics"] = metrics
        logger.write("下载并解析频谱Trace", level="OK", actual=str(metrics))

        raw_dir.mkdir(parents=True, exist_ok=True)
        figure_dir.mkdir(parents=True, exist_ok=True)
        files: dict[str, str] = dict(metadata.get("files", {}))
        if config.save_csv:
            csv_path = raw_dir / "spectrum_trace.csv"
            save_uni_t_uts3036a_trace_csv(csv_path, frequency_hz, amplitude_dbm)
            files["trace_csv"] = str(csv_path)
        if config.save_png:
            png_path = figure_dir / "spectrum_trace.png"
            save_uni_t_uts3036a_trace_plot(png_path, frequency_hz, amplitude_dbm, metrics)
            files["trace_png"] = str(png_path)
        metadata["files"] = files

        final_errors, final_state = drain_uni_t_uts3036a_error_queue(
            instrument, config.error_query, config.maximum_error_reads
        )
        metadata["final_errors"] = final_errors
        metadata["final_error_state"] = final_state
        if final_errors:
            raise RuntimeError(f"频谱采集后错误队列非空：{final_errors}")
        logger.write(
            "检查最终系统错误队列",
            level="WARNING" if final_state.startswith("unsupported") else "OK",
            actual=final_state,
        )

        metadata["status"] = "success"
        logger.write(
            "UTS3036A频谱Trace采集成功",
            level="OK",
            actual=(
                f"峰值={metrics['carrier_peak_frequency_hz']:.3f} Hz，"
                f"{metrics['carrier_peak_amplitude_dbm']:.3f} dBm"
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
            "UTS3036A频谱Trace采集失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1
    finally:
        if instrument is not None:
            if config.restore_instrument_settings and original_state is not None:
                warnings = restore_uni_t_uts3036a_original_state(instrument, original_state)
                metadata["warnings"].extend(warnings)
                logger.write(
                    "恢复频谱仪原始关键设置",
                    level="WARNING" if warnings else "OK",
                    actual=str(warnings or "完成"),
                )
            elif config.resume_continuous_sweep_after_capture:
                try:
                    instrument.write(":INITiate:CONTinuous ON")
                except Exception as error:
                    metadata["warnings"].append(str(error))
            try:
                instrument.close()
                logger.write("关闭频谱仪会话", level="OK")
            except Exception as error:
                logger.write("关闭频谱仪会话失败", level="WARNING", actual=str(error))
        if rm is not None:
            try:
                rm.close()
                logger.write("关闭VISA资源管理器", level="OK")
            except Exception as error:
                logger.write("关闭VISA资源管理器失败", level="WARNING", actual=str(error))

        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        metadata["exit_code"] = exit_code
        if config.save_metadata:
            save_yaml(metadata_path, metadata)
            logger.write("保存频谱Trace元数据", level="OK", actual=str(metadata_path))
        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
