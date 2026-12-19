# -*- coding: utf-8 -*-
"""UNI-T UTS3036A面向DPD实验的正式频谱测量。

本文件在已经真机通过的载波频谱任务单次窄带Trace基础上，增加两个正式测量入口：

1. 谐波测量任务：宽带谐波测量
   - 先采集1～75 MHz宽带总览；
   - 再分别以1～5次谐波为中心进行精细扫频；
   - 计算各次谐波峰值、相对基波的dBc和THD预览值；
   - 保存每条Trace、汇总表、图像、日志和YAML元数据。

2. 稳定性测量任务：重复扫频稳定性测量
   - 在13.56 MHz附近连续执行多次“单次扫频”；
   - 统计载波频率和载波功率的均值、标准差、峰峰值；
   - 保存全部Trace矩阵、逐次指标、汇总图和YAML元数据。

配置文件：
    config/uni_t_uts3036a_instrument.yaml
    config/uni_t_uts3036a_dpd_spectrum.yaml

运行入口：
    python steps/01_single_instrument/step02_uts3036a.py（harmonic_measurement）
    python steps/01_single_instrument/step02_uts3036a.py（stability_measurement）

安全边界：
    - 本模块不会控制N5171B，也不会自动打开RF输出；
    - 默认参数只适用于N5171B直接输出约-11 dBm的低功率验证；
    - 功率放大器输出禁止直接接入频谱仪；
    - 高功率实验必须先完成耦合器、外部衰减和输入功率预算；
    - 不执行*RST；采集结束后尽量恢复频谱仪原始关键设置。

重要测量口径：
    - 宽带总览的频率步长约为74 kHz，只用于观察全局频谱和发现杂散；
    - 各次谐波的正式幅度和dBc来自逐谐波精细扫频，而不是宽带总览；
    - THD由频谱仪测得的谐波功率比换算，标记为“预览值”，不能替代
      经过线缆损耗、频响和动态范围校准后的最终计量结果。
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
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
from dpd_lab._verified_core.common.config import (
    get_uni_t_uts3036a_dpd_spectrum_config,
    get_uni_t_uts3036a_instrument_config,
)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 复用已经在真实UTS3036A上验证成功的SCPI、Trace解析和状态恢复函数。
from dpd_lab._verified_core.instruments.uts_spectrum import (  # noqa: E402
    UniTUts3036ACarrierSpectrumTraceConfig,
    build_uni_t_uts3036a_frequency_axis,
    calculate_uni_t_uts3036a_trace_metrics,
    capture_uni_t_uts3036a_original_state,
    configure_uni_t_uts3036a_spectrum,
    drain_uni_t_uts3036a_error_queue,
    uni_t_uts3036a_model_matches,
    parse_uni_t_uts3036a_ascii_trace,
    perform_uni_t_uts3036a_single_sweep,
    query_uni_t_uts3036a_text,
    restore_uni_t_uts3036a_original_state,
    save_uni_t_uts3036a_trace_csv,
    save_uni_t_uts3036a_trace_plot,
    save_yaml,
)


@dataclass(frozen=True)
class UniTUts3036ACommonSpectrumSettings:
    """谐波测量任务和稳定性测量任务共用的频谱仪设置。"""

    reference_level_dbm: float
    input_attenuation_mode: str
    input_attenuation_db: float
    preamplifier_enabled: bool
    vbw_mode: str
    vbw_hz: Optional[float]
    sweep_points: int
    trace_name: str
    trace_type: str
    transfer_format: str
    restore_instrument_settings: bool
    resume_continuous_sweep_after_capture: bool
    error_query: str
    maximum_error_reads: int


@dataclass(frozen=True)
class UniTUts3036AHarmonicOverviewSettings:
    """1～75 MHz宽带总览参数。"""

    start_frequency_hz: float
    stop_frequency_hz: float
    rbw_hz: float
    marker_search_half_span_hz: float
    save_raw_text: bool
    save_csv: bool
    save_png: bool


@dataclass(frozen=True)
class UniTUts3036AHarmonicPrecisionSettings:
    """逐谐波精细扫频参数。"""

    span_hz: float
    rbw_hz: float
    marker_search_half_span_hz: float
    save_raw_text: bool
    save_csv: bool
    save_each_png: bool


@dataclass(frozen=True)
class UniTUts3036AHarmonicMeasurementSettings:
    """谐波测量任务完整参数。"""

    overview: UniTUts3036AHarmonicOverviewSettings
    precision: UniTUts3036AHarmonicPrecisionSettings
    save_summary_csv: bool
    save_summary_yaml: bool
    save_summary_png: bool
    notes: str


@dataclass(frozen=True)
class UniTUts3036AStabilityMeasurementSettings:
    """稳定性测量任务完整参数。"""

    center_frequency_hz: float
    span_hz: float
    rbw_hz: float
    marker_search_half_span_hz: float
    repeat_count: int
    interval_s: float
    save_each_raw_text: bool
    save_trace_matrix_csv: bool
    save_trace_matrix_npz: bool
    save_metrics_csv: bool
    save_summary_yaml: bool
    save_overlay_png: bool
    save_series_png: bool
    notes: str


@dataclass(frozen=True)
class UniTUts3036ADpdSpectrumRuntimeConfig:
    """DPD频谱测量的顶层运行参数。"""

    carrier_frequency_hz: float
    harmonic_orders: Tuple[int, ...]
    low_power_only: bool
    external_source_controlled_manually: bool
    common: UniTUts3036ACommonSpectrumSettings
    harmonic_measurement: UniTUts3036AHarmonicMeasurementSettings
    stability_measurement: UniTUts3036AStabilityMeasurementSettings


def _load_yaml(path: Path) -> Dict[str, Any]:
    """读取UTF-8 YAML，并确保顶层是映射。"""
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML顶层必须是映射：{path}")
    return data


def _require_mapping(parent: Dict[str, Any], key: str) -> Dict[str, Any]:
    """读取必需的YAML映射段，缺失时给出明确错误。"""
    value = parent.get(key)
    if not isinstance(value, dict):
        raise KeyError(f"缺少或格式错误的配置段：{key}")
    return value


def load_uni_t_uts3036a_dpd_spectrum_runtime_config(
    project_root: Path = PROJECT_ROOT,
) -> Tuple[Dict[str, Any], UniTUts3036ADpdSpectrumRuntimeConfig]:
    """读取仪器资源和谐波测量任务/4C参数，并完成离线校验。"""
    # V8正式入口统一从00_project.yaml和step02_uts3036a.yaml读取。
    instrument = get_uni_t_uts3036a_instrument_config()
    resource = str(instrument.get("resource", "")).strip()
    if not resource:
        raise ValueError("config/00_project.yaml中的UTS3036A resource为空")
    section = get_uni_t_uts3036a_dpd_spectrum_config()
    common_data = _require_mapping(section, "common")
    harmonic_data = _require_mapping(section, "harmonic_measurement")
    overview_data = _require_mapping(harmonic_data, "overview")
    precision_data = _require_mapping(harmonic_data, "precision")
    stability_data = _require_mapping(section, "stability_measurement")

    common = UniTUts3036ACommonSpectrumSettings(
        reference_level_dbm=float(common_data["reference_level_dbm"]),
        input_attenuation_mode=str(
            common_data.get("input_attenuation_mode", "MANUAL")
        ).upper(),
        input_attenuation_db=float(common_data["input_attenuation_db"]),
        preamplifier_enabled=bool(
            common_data.get("preamplifier_enabled", False)
        ),
        vbw_mode=str(common_data.get("vbw_mode", "AUTO")).upper(),
        vbw_hz=(
            None
            if common_data.get("vbw_hz") is None
            else float(common_data["vbw_hz"])
        ),
        sweep_points=int(common_data.get("sweep_points", 1001)),
        trace_name=str(common_data.get("trace_name", "TRACE1")).upper(),
        trace_type=str(common_data.get("trace_type", "WRITE")).upper(),
        transfer_format=str(
            common_data.get("transfer_format", "ASCII")
        ).upper(),
        restore_instrument_settings=bool(
            common_data.get("restore_instrument_settings", True)
        ),
        resume_continuous_sweep_after_capture=bool(
            common_data.get("resume_continuous_sweep_after_capture", True)
        ),
        error_query=str(common_data.get("error_query", ":SYSTem:ERRor?")),
        maximum_error_reads=int(common_data.get("maximum_error_reads", 20)),
    )

    overview = UniTUts3036AHarmonicOverviewSettings(
        start_frequency_hz=float(overview_data["start_frequency_hz"]),
        stop_frequency_hz=float(overview_data["stop_frequency_hz"]),
        rbw_hz=float(overview_data["rbw_hz"]),
        marker_search_half_span_hz=float(
            overview_data.get("marker_search_half_span_hz", 300e3)
        ),
        save_raw_text=bool(overview_data.get("save_raw_text", True)),
        save_csv=bool(overview_data.get("save_csv", True)),
        save_png=bool(overview_data.get("save_png", True)),
    )
    precision = UniTUts3036AHarmonicPrecisionSettings(
        span_hz=float(precision_data["span_hz"]),
        rbw_hz=float(precision_data["rbw_hz"]),
        marker_search_half_span_hz=float(
            precision_data.get("marker_search_half_span_hz", 100e3)
        ),
        save_raw_text=bool(precision_data.get("save_raw_text", True)),
        save_csv=bool(precision_data.get("save_csv", True)),
        save_each_png=bool(precision_data.get("save_each_png", True)),
    )
    harmonic = UniTUts3036AHarmonicMeasurementSettings(
        overview=overview,
        precision=precision,
        save_summary_csv=bool(harmonic_data.get("save_summary_csv", True)),
        save_summary_yaml=bool(harmonic_data.get("save_summary_yaml", True)),
        save_summary_png=bool(harmonic_data.get("save_summary_png", True)),
        notes=str(harmonic_data.get("notes", "")),
    )
    stability = UniTUts3036AStabilityMeasurementSettings(
        center_frequency_hz=float(stability_data["center_frequency_hz"]),
        span_hz=float(stability_data["span_hz"]),
        rbw_hz=float(stability_data["rbw_hz"]),
        marker_search_half_span_hz=float(
            stability_data.get("marker_search_half_span_hz", 100e3)
        ),
        repeat_count=int(stability_data.get("repeat_count", 10)),
        interval_s=float(stability_data.get("interval_s", 0.2)),
        save_each_raw_text=bool(
            stability_data.get("save_each_raw_text", False)
        ),
        save_trace_matrix_csv=bool(
            stability_data.get("save_trace_matrix_csv", True)
        ),
        save_trace_matrix_npz=bool(
            stability_data.get("save_trace_matrix_npz", True)
        ),
        save_metrics_csv=bool(stability_data.get("save_metrics_csv", True)),
        save_summary_yaml=bool(
            stability_data.get("save_summary_yaml", True)
        ),
        save_overlay_png=bool(stability_data.get("save_overlay_png", True)),
        save_series_png=bool(stability_data.get("save_series_png", True)),
        notes=str(stability_data.get("notes", "")),
    )

    orders = tuple(int(value) for value in section.get("harmonic_orders", []))
    runtime = UniTUts3036ADpdSpectrumRuntimeConfig(
        carrier_frequency_hz=float(section["carrier_frequency_hz"]),
        harmonic_orders=orders,
        low_power_only=bool(section.get("low_power_only", True)),
        external_source_controlled_manually=bool(
            section.get("external_source_controlled_manually", True)
        ),
        common=common,
        harmonic_measurement=harmonic,
        stability_measurement=stability,
    )

    _validate_runtime_config(runtime)
    instrument_config = {
        "resource": resource,
        "visa_backend": str(instrument.get("visa_backend", "")).strip(),
        "timeout_ms": int(instrument.get("timeout_ms", 30000)),
        "expected_idn_contains": str(
            instrument.get("expected_idn_contains", "UTS3036A")
        ),
    }
    return instrument_config, runtime


def _validate_runtime_config(config: UniTUts3036ADpdSpectrumRuntimeConfig) -> None:
    """检查频率、点数和安全模式，防止错误YAML进入真机流程。"""
    if config.carrier_frequency_hz <= 0:
        raise ValueError("carrier_frequency_hz必须大于0")
    if not config.harmonic_orders:
        raise ValueError("harmonic_orders不能为空")
    if any(order < 1 for order in config.harmonic_orders):
        raise ValueError("谐波阶数必须为正整数")
    if len(set(config.harmonic_orders)) != len(config.harmonic_orders):
        raise ValueError("harmonic_orders不能重复")
    if not config.low_power_only:
        raise ValueError("当前代码只允许low_power_only=true")
    if config.common.sweep_points < 101:
        raise ValueError("sweep_points至少为101")
    if config.common.transfer_format != "ASCII":
        raise ValueError("当前真机验证只允许ASCII Trace传输")
    if config.common.vbw_mode not in {"AUTO", "MANUAL"}:
        raise ValueError("vbw_mode只允许AUTO或MANUAL")
    if config.common.input_attenuation_mode not in {"AUTO", "MANUAL"}:
        raise ValueError("input_attenuation_mode只允许AUTO或MANUAL")
    if config.harmonic_measurement.overview.stop_frequency_hz <= (
        config.harmonic_measurement.overview.start_frequency_hz
    ):
        raise ValueError("宽带总览终止频率必须大于起始频率")
    maximum_harmonic_hz = (
        max(config.harmonic_orders) * config.carrier_frequency_hz
    )
    if config.harmonic_measurement.overview.stop_frequency_hz < maximum_harmonic_hz:
        raise ValueError("宽带总览终止频率没有覆盖最高次谐波")
    if config.harmonic_measurement.precision.span_hz <= 0:
        raise ValueError("逐谐波精扫Span必须大于0")
    if config.stability_measurement.repeat_count < 2:
        raise ValueError("稳定性重复次数至少为2")
    if config.stability_measurement.interval_s < 0:
        raise ValueError("稳定性采样间隔不能为负数")


def _make_trace_config(
    common: UniTUts3036ACommonSpectrumSettings,
    center_frequency_hz: float,
    span_hz: float,
    rbw_hz: float,
    marker_search_half_span_hz: float,
    notes: str,
) -> UniTUts3036ACarrierSpectrumTraceConfig:
    """把谐波测量任务/4C的Profile转换为已验证的标准Trace配置对象。"""
    return UniTUts3036ACarrierSpectrumTraceConfig(
        center_frequency_hz=float(center_frequency_hz),
        span_hz=float(span_hz),
        rbw_hz=float(rbw_hz),
        vbw_mode=common.vbw_mode,
        vbw_hz=common.vbw_hz,
        reference_level_dbm=common.reference_level_dbm,
        input_attenuation_mode=common.input_attenuation_mode,
        input_attenuation_db=common.input_attenuation_db,
        preamplifier_enabled=common.preamplifier_enabled,
        sweep_points=common.sweep_points,
        trace_name=common.trace_name,
        trace_type=common.trace_type,
        single_sweep=True,
        restore_instrument_settings=common.restore_instrument_settings,
        resume_continuous_sweep_after_capture=(
            common.resume_continuous_sweep_after_capture
        ),
        transfer_format=common.transfer_format,
        error_query=common.error_query,
        maximum_error_reads=common.maximum_error_reads,
        save_csv=True,
        save_png=True,
        save_metadata=True,
        marker_search_half_span_hz=float(marker_search_half_span_hz),
        notes=notes,
    )


def acquire_uni_t_uts3036a_trace(
    instrument: Any,
    trace_config: UniTUts3036ACarrierSpectrumTraceConfig,
    expected_peak_hz: float,
) -> Dict[str, Any]:
    """配置仪器、执行一帧新扫频并下载一条ASCII Trace。

    返回值同时保存原始文本、频率轴、幅度数组、配置回读和扫频耗时。
    上层脚本负责把这些数据写入不同文件。
    """
    actual_settings = configure_uni_t_uts3036a_spectrum(instrument, trace_config)
    opc, elapsed_s = perform_uni_t_uts3036a_single_sweep(instrument)
    if opc != "1":
        raise RuntimeError(f"单次扫频未正常完成，*OPC?返回：{opc!r}")

    start_frequency_hz = float(query_uni_t_uts3036a_text(instrument, ":FREQuency:STARt?"))
    stop_frequency_hz = float(query_uni_t_uts3036a_text(instrument, ":FREQuency:STOP?"))
    trace_response = query_uni_t_uts3036a_text(
        instrument, f":TRACe:DATA? {trace_config.trace_name}"
    )
    amplitude_dbm = parse_uni_t_uts3036a_ascii_trace(trace_response)
    frequency_hz = build_uni_t_uts3036a_frequency_axis(
        start_frequency_hz,
        stop_frequency_hz,
        amplitude_dbm.size,
    )
    metrics = calculate_uni_t_uts3036a_trace_metrics(
        frequency_hz,
        amplitude_dbm,
        expected_peak_hz,
        trace_config.marker_search_half_span_hz,
    )
    return {
        "actual_settings": actual_settings,
        "opc": opc,
        "elapsed_s": float(elapsed_s),
        "trace_response": trace_response,
        "frequency_hz": frequency_hz,
        "amplitude_dbm": amplitude_dbm,
        "metrics": metrics,
    }


def extract_uni_t_uts3036a_overview_harmonic_peaks(
    frequency_hz: np.ndarray,
    amplitude_dbm: np.ndarray,
    carrier_frequency_hz: float,
    harmonic_orders: Sequence[int],
    search_half_span_hz: float,
) -> List[Dict[str, float]]:
    """从宽带总览中提取各次谐波附近的近似峰值。

    宽带总览的点间隔较大，因此这些结果只用于快速检查谐波是否存在、
    是否出现异常杂散；正式dBc仍以逐谐波精细扫频为准。
    """
    frequency = np.asarray(frequency_hz, dtype=np.float64)
    amplitude = np.asarray(amplitude_dbm, dtype=np.float64)
    if frequency.size != amplitude.size or frequency.size < 2:
        raise ValueError("宽带总览频率轴和幅度数组无效")
    rows: List[Dict[str, float]] = []
    for order in harmonic_orders:
        target_hz = float(order) * float(carrier_frequency_hz)
        mask = np.abs(frequency - target_hz) <= float(search_half_span_hz)
        indices = np.flatnonzero(mask)
        if indices.size == 0:
            rows.append(
                {
                    "order": int(order),
                    "target_frequency_hz": target_hz,
                    "peak_frequency_hz": float("nan"),
                    "frequency_error_hz": float("nan"),
                    "amplitude_dbm": float("nan"),
                }
            )
            continue
        peak_index = int(indices[np.argmax(amplitude[indices])])
        peak_frequency_hz = float(frequency[peak_index])
        rows.append(
            {
                "order": int(order),
                "target_frequency_hz": target_hz,
                "peak_frequency_hz": peak_frequency_hz,
                "frequency_error_hz": peak_frequency_hz - target_hz,
                "amplitude_dbm": float(amplitude[peak_index]),
            }
        )
    return rows


def calculate_uni_t_uts3036a_harmonic_table(
    precision_results: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """根据逐谐波精扫结果计算dBc和THD预览。

    dBc定义：Pn[dBm] - P1[dBm]。
    在相同50 Ω阻抗下，电压幅度比平方等于功率比，因此：
        THD = sqrt(sum(Pn/P1)), n=2..N
    最后同时给出百分数和20*log10(THD)形式。
    """
    if not precision_results:
        raise ValueError("逐谐波精扫结果为空")

    ordered = sorted(precision_results, key=lambda item: int(item["order"]))
    fundamental_items = [item for item in ordered if int(item["order"]) == 1]
    if not fundamental_items:
        raise ValueError("缺少基波精扫结果，无法计算dBc")
    fundamental_dbm = float(
        fundamental_items[0]["metrics"]["carrier_peak_amplitude_dbm"]
    )

    table: List[Dict[str, Any]] = []
    harmonic_power_ratios: List[float] = []
    for item in ordered:
        order = int(item["order"])
        target_hz = float(item["target_frequency_hz"])
        metrics = item["metrics"]
        peak_frequency_hz = float(metrics["carrier_peak_frequency_hz"])
        amplitude_dbm = float(metrics["carrier_peak_amplitude_dbm"])
        relative_dbc = amplitude_dbm - fundamental_dbm
        if order >= 2:
            harmonic_power_ratios.append(10.0 ** (relative_dbc / 10.0))
        table.append(
            {
                "order": order,
                "target_frequency_hz": target_hz,
                "peak_frequency_hz": peak_frequency_hz,
                "frequency_error_hz": peak_frequency_hz - target_hz,
                "amplitude_dbm": amplitude_dbm,
                "relative_to_fundamental_dbc": relative_dbc,
                "noise_floor_median_dbm_preview": float(
                    metrics["noise_floor_median_dbm_preview"]
                ),
                "peak_to_noise_preview_db": float(
                    metrics["carrier_to_noise_preview_db"]
                ),
                "sweep_elapsed_s": float(item["elapsed_s"]),
            }
        )

    thd_ratio = math.sqrt(sum(harmonic_power_ratios))
    thd_percent = 100.0 * thd_ratio
    thd_db = 20.0 * math.log10(thd_ratio) if thd_ratio > 0 else float("-inf")
    summary = {
        "fundamental_amplitude_dbm": fundamental_dbm,
        "thd_preview_ratio": thd_ratio,
        "thd_preview_percent": thd_percent,
        "thd_preview_db": thd_db,
    }
    return table, summary


def calculate_uni_t_uts3036a_stability_summary(
    metrics_rows: Sequence[Dict[str, Any]],
) -> Dict[str, float]:
    """统计重复扫频中载波频率、功率和耗时的稳定性。"""
    if len(metrics_rows) < 2:
        raise ValueError("稳定性统计至少需要2次有效扫频")
    frequencies = np.asarray(
        [row["carrier_peak_frequency_hz"] for row in metrics_rows],
        dtype=np.float64,
    )
    amplitudes = np.asarray(
        [row["carrier_peak_amplitude_dbm"] for row in metrics_rows],
        dtype=np.float64,
    )
    elapsed = np.asarray(
        [row["sweep_elapsed_s"] for row in metrics_rows],
        dtype=np.float64,
    )
    return {
        "valid_sweep_count": int(len(metrics_rows)),
        "carrier_frequency_mean_hz": float(np.mean(frequencies)),
        "carrier_frequency_std_hz": float(np.std(frequencies, ddof=1)),
        "carrier_frequency_min_hz": float(np.min(frequencies)),
        "carrier_frequency_max_hz": float(np.max(frequencies)),
        "carrier_frequency_peak_to_peak_hz": float(np.ptp(frequencies)),
        "carrier_amplitude_mean_dbm": float(np.mean(amplitudes)),
        "carrier_amplitude_std_db": float(np.std(amplitudes, ddof=1)),
        "carrier_amplitude_min_dbm": float(np.min(amplitudes)),
        "carrier_amplitude_max_dbm": float(np.max(amplitudes)),
        "carrier_amplitude_peak_to_peak_db": float(np.ptp(amplitudes)),
        "sweep_elapsed_mean_s": float(np.mean(elapsed)),
        "sweep_elapsed_std_s": float(np.std(elapsed, ddof=1)),
    }


def _save_harmonic_summary_csv(path: Path, rows: Sequence[Dict[str, Any]]) -> None:
    """保存逐谐波峰值和dBc汇总表。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "order",
        "target_frequency_hz",
        "peak_frequency_hz",
        "frequency_error_hz",
        "amplitude_dbm",
        "relative_to_fundamental_dbc",
        "noise_floor_median_dbm_preview",
        "peak_to_noise_preview_db",
        "sweep_elapsed_s",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _save_harmonic_summary_plot(
    path: Path,
    rows: Sequence[Dict[str, Any]],
) -> None:
    """保存H2～H5相对基波dBc柱状图。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    selected = [row for row in rows if int(row["order"]) >= 2]
    orders = [f"H{int(row['order'])}" for row in selected]
    values = [float(row["relative_to_fundamental_dbc"]) for row in selected]
    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axis = plt.subplots(figsize=(8, 5))
    axis.bar(orders, values)
    axis.set_xlabel("Harmonic Order")
    axis.set_ylabel("Relative Level [dBc]")
    axis.set_title("UTS3036A Harmonic Levels")
    axis.grid(True, axis="y", alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _save_stability_metrics_csv(
    path: Path,
    rows: Sequence[Dict[str, Any]],
) -> None:
    """保存每次扫频的载波峰值和耗时。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "index",
        "timestamp",
        "carrier_peak_frequency_hz",
        "carrier_frequency_error_hz",
        "carrier_peak_amplitude_dbm",
        "noise_floor_median_dbm_preview",
        "carrier_to_noise_preview_db",
        "sweep_elapsed_s",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _save_trace_matrix_csv(
    path: Path,
    frequency_hz: np.ndarray,
    traces_dbm: np.ndarray,
) -> None:
    """把频率轴和所有重复Trace保存到一个CSV中。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(
            ["frequency_hz"]
            + [f"trace_{index + 1:03d}_dbm" for index in range(traces_dbm.shape[0])]
        )
        for column_index, frequency in enumerate(frequency_hz):
            writer.writerow(
                [f"{float(frequency):.12e}"]
                + [
                    f"{float(value):.9e}"
                    for value in traces_dbm[:, column_index]
                ]
            )


def _save_stability_overlay_plot(
    path: Path,
    frequency_hz: np.ndarray,
    traces_dbm: np.ndarray,
) -> None:
    """将所有重复Trace叠加到一张图中，观察频谱形状是否漂移。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axis = plt.subplots(figsize=(10, 5))
    for trace in traces_dbm:
        axis.plot(frequency_hz / 1e6, trace, linewidth=0.8, alpha=0.65)
    axis.set_xlabel("Frequency [MHz]")
    axis.set_ylabel("Amplitude [dBm]")
    axis.set_title("UTS3036A Repeated Spectrum Traces")
    axis.grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _save_stability_series_plot(
    path: Path,
    rows: Sequence[Dict[str, Any]],
) -> None:
    """保存载波功率随重复次数变化的序列图。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    indices = [int(row["index"]) for row in rows]
    amplitudes = [float(row["carrier_peak_amplitude_dbm"]) for row in rows]
    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axis = plt.subplots(figsize=(8, 5))
    axis.plot(indices, amplitudes, marker="o")
    axis.set_xlabel("Sweep Index")
    axis.set_ylabel("Carrier Amplitude [dBm]")
    axis.set_title("UTS3036A Carrier Amplitude Stability")
    axis.grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _prepare_run_paths(run_suffix: str) -> Dict[str, Path]:
    """创建本次运行对应的raw、figures、logs和metadata路径。"""
    from dpd_lab._verified_core.common.paths import get_named_result_dir

    run_id = datetime.now().strftime(f"%Y%m%d_%H%M%S_{run_suffix}")
    return {
        "run_id": Path(run_id),
        "raw_dir": get_named_result_dir("raw") / "uni_t_uts3036a" / run_id,
        "figure_dir": get_named_result_dir("figures") / "uni_t_uts3036a" / run_id,
        "log_dir": get_named_result_dir("logs") / "uni_t_uts3036a" / run_id,
        "metadata_path": (
            get_named_result_dir("metadata") / "uni_t_uts3036a" / f"{run_id}.yaml"
        ),
    }


def main_harmonics() -> int:
    """谐波测量任务：执行宽带总览和1～5次谐波逐频点精扫。"""
    from dpd_lab._verified_core.common.logging import RunLogger
    from dpd_lab._verified_core.common.visa import open_visa_resource

    instrument_config, runtime = load_uni_t_uts3036a_dpd_spectrum_runtime_config()
    paths = _prepare_run_paths("uni_t_uts3036a_dpd_harmonics")
    run_id = str(paths["run_id"])
    raw_dir = paths["raw_dir"]
    figure_dir = paths["figure_dir"]
    metadata_path = paths["metadata_path"]
    logger = RunLogger(paths["log_dir"], "uni_t_uts3036a_dpd_harmonics")

    rm = None
    instrument = None
    original_state: Optional[Dict[str, str]] = None
    exit_code = 1
    metadata: Dict[str, Any] = {
        "run_id": run_id,
        "step": "UTS3036A_DPD_Harmonics",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "instrument": instrument_config,
        "config": asdict(runtime),
        "identity": {},
        "original_state": {},
        "overview": {},
        "precision_harmonics": [],
        "harmonic_table": [],
        "summary": {},
        "files": {},
        "historical_errors": [],
        "final_errors": [],
        "final_error_state": "unknown",
        "warnings": [],
        "error": "",
    }

    try:
        logger.write(
            "程序启动",
            message=(
                f"资源={instrument_config['resource']}，"
                "模式=宽带总览＋逐谐波精扫，外部RF源由人工控制"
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
            instrument,
            runtime.common.error_query,
            runtime.common.maximum_error_reads,
        )
        metadata["historical_errors"] = historical
        logger.write(
            "检查历史错误队列",
            level="WARNING" if historical else "OK",
            actual=historical_state,
        )

        original_state = capture_uni_t_uts3036a_original_state(instrument)
        metadata["original_state"] = original_state
        logger.write("读取频谱仪原始关键设置", level="OK", actual=str(original_state))

        # 1. 宽带总览：由start/stop换算成center/span，继续复用已验证SCPI。
        overview_cfg = runtime.harmonic_measurement.overview
        overview_center_hz = 0.5 * (
            overview_cfg.start_frequency_hz + overview_cfg.stop_frequency_hz
        )
        overview_span_hz = (
            overview_cfg.stop_frequency_hz - overview_cfg.start_frequency_hz
        )
        overview_trace_cfg = _make_trace_config(
            runtime.common,
            overview_center_hz,
            overview_span_hz,
            overview_cfg.rbw_hz,
            overview_cfg.marker_search_half_span_hz,
            "谐波测量任务宽带总览",
        )
        overview_result = acquire_uni_t_uts3036a_trace(
            instrument,
            overview_trace_cfg,
            runtime.carrier_frequency_hz,
        )
        overview_harmonic_peaks = extract_uni_t_uts3036a_overview_harmonic_peaks(
            overview_result["frequency_hz"],
            overview_result["amplitude_dbm"],
            runtime.carrier_frequency_hz,
            runtime.harmonic_orders,
            overview_cfg.marker_search_half_span_hz,
        )
        metadata["overview"] = {
            "actual_settings": overview_result["actual_settings"],
            "elapsed_s": overview_result["elapsed_s"],
            "metrics": overview_result["metrics"],
            "harmonic_peaks_preview": overview_harmonic_peaks,
        }
        logger.write(
            "完成1～75 MHz宽带总览",
            level="OK",
            actual=str(overview_result["metrics"]),
        )
        raw_dir.mkdir(parents=True, exist_ok=True)
        figure_dir.mkdir(parents=True, exist_ok=True)
        if overview_cfg.save_raw_text:
            path = raw_dir / "wideband_overview_raw.txt"
            path.write_text(overview_result["trace_response"], encoding="utf-8")
            metadata["files"]["wideband_raw"] = str(path)
        if overview_cfg.save_csv:
            path = raw_dir / "wideband_overview.csv"
            save_uni_t_uts3036a_trace_csv(
                path,
                overview_result["frequency_hz"],
                overview_result["amplitude_dbm"],
            )
            metadata["files"]["wideband_csv"] = str(path)
        if overview_cfg.save_png:
            path = figure_dir / "wideband_overview.png"
            save_uni_t_uts3036a_trace_plot(
                path,
                overview_result["frequency_hz"],
                overview_result["amplitude_dbm"],
                overview_result["metrics"],
            )
            metadata["files"]["wideband_png"] = str(path)

        # 2. 逐谐波精扫：每次把目标谐波放在中心，避免宽带频率步长造成幅度低估。
        precision_cfg = runtime.harmonic_measurement.precision
        precision_results: List[Dict[str, Any]] = []
        for order in runtime.harmonic_orders:
            target_frequency_hz = order * runtime.carrier_frequency_hz
            trace_cfg = _make_trace_config(
                runtime.common,
                target_frequency_hz,
                precision_cfg.span_hz,
                precision_cfg.rbw_hz,
                precision_cfg.marker_search_half_span_hz,
                f"谐波测量任务 H{order}精细扫频",
            )
            result = acquire_uni_t_uts3036a_trace(
                instrument,
                trace_cfg,
                target_frequency_hz,
            )
            item = {
                "order": int(order),
                "target_frequency_hz": float(target_frequency_hz),
                "actual_settings": result["actual_settings"],
                "elapsed_s": result["elapsed_s"],
                "metrics": result["metrics"],
            }
            precision_results.append(item)
            metadata["precision_harmonics"].append(item)
            logger.write(
                f"完成H{order}精细扫频",
                level="OK",
                actual=(
                    f"目标={target_frequency_hz:.3f} Hz，"
                    f"峰值={result['metrics']['carrier_peak_frequency_hz']:.3f} Hz，"
                    f"{result['metrics']['carrier_peak_amplitude_dbm']:.3f} dBm"
                ),
            )
            prefix = f"harmonic_h{order}"
            if precision_cfg.save_raw_text:
                path = raw_dir / f"{prefix}_raw.txt"
                path.write_text(result["trace_response"], encoding="utf-8")
                metadata["files"][f"{prefix}_raw"] = str(path)
            if precision_cfg.save_csv:
                path = raw_dir / f"{prefix}_trace.csv"
                save_uni_t_uts3036a_trace_csv(path, result["frequency_hz"], result["amplitude_dbm"])
                metadata["files"][f"{prefix}_csv"] = str(path)
            if precision_cfg.save_each_png:
                path = figure_dir / f"{prefix}_trace.png"
                save_uni_t_uts3036a_trace_plot(
                    path,
                    result["frequency_hz"],
                    result["amplitude_dbm"],
                    result["metrics"],
                )
                metadata["files"][f"{prefix}_png"] = str(path)

        harmonic_table, summary = calculate_uni_t_uts3036a_harmonic_table(precision_results)
        metadata["harmonic_table"] = harmonic_table
        metadata["summary"] = summary
        logger.write("计算谐波dBc与THD预览", level="OK", actual=str(summary))

        if runtime.harmonic_measurement.save_summary_csv:
            path = raw_dir / "harmonic_summary.csv"
            _save_harmonic_summary_csv(path, harmonic_table)
            metadata["files"]["harmonic_summary_csv"] = str(path)
        if runtime.harmonic_measurement.save_summary_png:
            path = figure_dir / "harmonic_levels_dbc.png"
            _save_harmonic_summary_plot(path, harmonic_table)
            metadata["files"]["harmonic_summary_png"] = str(path)
        if runtime.harmonic_measurement.save_summary_yaml:
            path = raw_dir / "harmonic_summary.yaml"
            save_yaml(
                path,
                {
                    "harmonic_table": harmonic_table,
                    "summary": summary,
                    "measurement_note": (
                        "dBc以逐谐波精扫的H1为基准；THD为未做链路频响校准的预览值。"
                    ),
                },
            )
            metadata["files"]["harmonic_summary_yaml"] = str(path)

        final_errors, final_state = drain_uni_t_uts3036a_error_queue(
            instrument,
            runtime.common.error_query,
            runtime.common.maximum_error_reads,
        )
        metadata["final_errors"] = final_errors
        metadata["final_error_state"] = final_state
        if final_errors:
            raise RuntimeError(f"谐波测量后错误队列非空：{final_errors}")
        logger.write("检查最终系统错误队列", level="OK", actual=final_state)

        metadata["status"] = "success"
        logger.write(
            "UTS3036A DPD谐波频谱测量成功",
            level="OK",
            actual=(
                f"基波={summary['fundamental_amplitude_dbm']:.3f} dBm，"
                f"THD预览={summary['thd_preview_percent']:.6g}%"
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
            "UTS3036A DPD谐波频谱测量失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1
    finally:
        if instrument is not None:
            if runtime.common.restore_instrument_settings and original_state is not None:
                warnings = restore_uni_t_uts3036a_original_state(instrument, original_state)
                metadata["warnings"].extend(warnings)
                logger.write(
                    "恢复频谱仪原始关键设置",
                    level="WARNING" if warnings else "OK",
                    actual=str(warnings or "完成"),
                )
            elif runtime.common.resume_continuous_sweep_after_capture:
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
        save_yaml(metadata_path, metadata)
        logger.write("保存谐波测量任务元数据", level="OK", actual=str(metadata_path))
        logger.close()

    return exit_code


def main_stability() -> int:
    """稳定性测量任务：连续重复扫频并统计载波频率、功率稳定性。"""
    from dpd_lab._verified_core.common.logging import RunLogger
    from dpd_lab._verified_core.common.visa import open_visa_resource

    instrument_config, runtime = load_uni_t_uts3036a_dpd_spectrum_runtime_config()
    paths = _prepare_run_paths("uni_t_uts3036a_dpd_stability")
    run_id = str(paths["run_id"])
    raw_dir = paths["raw_dir"]
    figure_dir = paths["figure_dir"]
    metadata_path = paths["metadata_path"]
    logger = RunLogger(paths["log_dir"], "uni_t_uts3036a_dpd_stability")

    rm = None
    instrument = None
    original_state: Optional[Dict[str, str]] = None
    exit_code = 1
    metadata: Dict[str, Any] = {
        "run_id": run_id,
        "step": "UTS3036A_DPD_Stability",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "instrument": instrument_config,
        "config": asdict(runtime),
        "identity": {},
        "original_state": {},
        "actual_settings": {},
        "metrics_rows": [],
        "summary": {},
        "files": {},
        "historical_errors": [],
        "final_errors": [],
        "final_error_state": "unknown",
        "warnings": [],
        "error": "",
    }

    try:
        logger.write(
            "程序启动",
            message=(
                f"资源={instrument_config['resource']}，"
                f"重复次数={runtime.stability_measurement.repeat_count}，"
                "外部RF源由人工控制"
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
            instrument,
            runtime.common.error_query,
            runtime.common.maximum_error_reads,
        )
        metadata["historical_errors"] = historical
        logger.write(
            "检查历史错误队列",
            level="WARNING" if historical else "OK",
            actual=historical_state,
        )
        original_state = capture_uni_t_uts3036a_original_state(instrument)
        metadata["original_state"] = original_state
        logger.write("读取频谱仪原始关键设置", level="OK", actual=str(original_state))

        stability = runtime.stability_measurement
        trace_cfg = _make_trace_config(
            runtime.common,
            stability.center_frequency_hz,
            stability.span_hz,
            stability.rbw_hz,
            stability.marker_search_half_span_hz,
            "稳定性测量任务重复扫频稳定性",
        )

        # 首次循环配置仪器；后续每次仍调用acquire_one_trace并回读设置，
        # 这样日志更完整，也能及时发现仪器参数被面板操作改动。
        frequency_reference: Optional[np.ndarray] = None
        traces: List[np.ndarray] = []
        metrics_rows: List[Dict[str, Any]] = []
        raw_dir.mkdir(parents=True, exist_ok=True)
        figure_dir.mkdir(parents=True, exist_ok=True)

        for index in range(1, stability.repeat_count + 1):
            result = acquire_uni_t_uts3036a_trace(
                instrument,
                trace_cfg,
                runtime.carrier_frequency_hz,
            )
            frequency_hz = np.asarray(result["frequency_hz"], dtype=np.float64)
            amplitude_dbm = np.asarray(result["amplitude_dbm"], dtype=np.float64)
            if frequency_reference is None:
                frequency_reference = frequency_hz.copy()
                metadata["actual_settings"] = result["actual_settings"]
            else:
                if frequency_hz.shape != frequency_reference.shape or not np.allclose(
                    frequency_hz,
                    frequency_reference,
                    rtol=0.0,
                    atol=1e-6,
                ):
                    raise RuntimeError(f"第{index}次扫频的频率轴与首次不一致")
            traces.append(amplitude_dbm)
            row = {
                "index": index,
                "timestamp": datetime.now().isoformat(timespec="milliseconds"),
                "carrier_peak_frequency_hz": float(
                    result["metrics"]["carrier_peak_frequency_hz"]
                ),
                "carrier_frequency_error_hz": float(
                    result["metrics"]["carrier_frequency_error_hz"]
                ),
                "carrier_peak_amplitude_dbm": float(
                    result["metrics"]["carrier_peak_amplitude_dbm"]
                ),
                "noise_floor_median_dbm_preview": float(
                    result["metrics"]["noise_floor_median_dbm_preview"]
                ),
                "carrier_to_noise_preview_db": float(
                    result["metrics"]["carrier_to_noise_preview_db"]
                ),
                "sweep_elapsed_s": float(result["elapsed_s"]),
            }
            metrics_rows.append(row)
            metadata["metrics_rows"].append(row)
            logger.write(
                f"完成第{index}/{stability.repeat_count}次扫频",
                level="OK",
                actual=(
                    f"峰值={row['carrier_peak_frequency_hz']:.3f} Hz，"
                    f"{row['carrier_peak_amplitude_dbm']:.3f} dBm，"
                    f"耗时={row['sweep_elapsed_s']:.3f} s"
                ),
            )
            if stability.save_each_raw_text:
                path = raw_dir / f"stability_trace_{index:03d}_raw.txt"
                path.write_text(result["trace_response"], encoding="utf-8")
                metadata["files"][f"raw_trace_{index:03d}"] = str(path)
            if index < stability.repeat_count and stability.interval_s > 0:
                time.sleep(stability.interval_s)

        if frequency_reference is None or not traces:
            raise RuntimeError("没有获得任何稳定性Trace")
        traces_dbm = np.vstack(traces)
        summary = calculate_uni_t_uts3036a_stability_summary(metrics_rows)
        metadata["summary"] = summary
        logger.write("计算重复扫频稳定性统计", level="OK", actual=str(summary))

        if stability.save_trace_matrix_csv:
            path = raw_dir / "stability_trace_matrix.csv"
            _save_trace_matrix_csv(path, frequency_reference, traces_dbm)
            metadata["files"]["trace_matrix_csv"] = str(path)
        if stability.save_trace_matrix_npz:
            path = raw_dir / "stability_trace_matrix.npz"
            np.savez_compressed(
                path,
                frequency_hz=frequency_reference,
                traces_dbm=traces_dbm,
            )
            metadata["files"]["trace_matrix_npz"] = str(path)
        if stability.save_metrics_csv:
            path = raw_dir / "stability_metrics.csv"
            _save_stability_metrics_csv(path, metrics_rows)
            metadata["files"]["metrics_csv"] = str(path)
        if stability.save_summary_yaml:
            path = raw_dir / "stability_summary.yaml"
            save_yaml(
                path,
                {
                    "summary": summary,
                    "metrics_rows": metrics_rows,
                    "measurement_note": (
                        "当前结果为频谱仪短时重复扫频稳定性，不等同于功放输出长期稳定性。"
                    ),
                },
            )
            metadata["files"]["summary_yaml"] = str(path)
        if stability.save_overlay_png:
            path = figure_dir / "stability_trace_overlay.png"
            _save_stability_overlay_plot(path, frequency_reference, traces_dbm)
            metadata["files"]["overlay_png"] = str(path)
        if stability.save_series_png:
            path = figure_dir / "stability_carrier_power_series.png"
            _save_stability_series_plot(path, metrics_rows)
            metadata["files"]["series_png"] = str(path)

        final_errors, final_state = drain_uni_t_uts3036a_error_queue(
            instrument,
            runtime.common.error_query,
            runtime.common.maximum_error_reads,
        )
        metadata["final_errors"] = final_errors
        metadata["final_error_state"] = final_state
        if final_errors:
            raise RuntimeError(f"稳定性测量后错误队列非空：{final_errors}")
        logger.write("检查最终系统错误队列", level="OK", actual=final_state)

        metadata["status"] = "success"
        logger.write(
            "UTS3036A DPD重复扫频稳定性测量成功",
            level="OK",
            actual=(
                f"功率均值={summary['carrier_amplitude_mean_dbm']:.3f} dBm，"
                f"标准差={summary['carrier_amplitude_std_db']:.6g} dB，"
                f"频率峰峰值={summary['carrier_frequency_peak_to_peak_hz']:.3f} Hz"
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
            "UTS3036A DPD重复扫频稳定性测量失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1
    finally:
        if instrument is not None:
            if runtime.common.restore_instrument_settings and original_state is not None:
                warnings = restore_uni_t_uts3036a_original_state(instrument, original_state)
                metadata["warnings"].extend(warnings)
                logger.write(
                    "恢复频谱仪原始关键设置",
                    level="WARNING" if warnings else "OK",
                    actual=str(warnings or "完成"),
                )
            elif runtime.common.resume_continuous_sweep_after_capture:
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
        save_yaml(metadata_path, metadata)
        logger.write("保存稳定性测量任务元数据", level="OK", actual=str(metadata_path))
        logger.close()

    return exit_code
