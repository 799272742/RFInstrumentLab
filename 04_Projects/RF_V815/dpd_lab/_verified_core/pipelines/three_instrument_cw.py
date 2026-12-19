# -*- coding: utf-8 -*-
"""Step05：M9484C、UTS3036A与UPO2104HD低功率CW幅度交叉核验。

正式入口：
    python steps/02_joint_debug/step05_vxg_uts_upo_cw.py

固定链路：
    VXG→黑色2.4 mm同轴线→粉色细同轴线→S0；S0-A→UTS3036A，S0-B→UPO2104HD CH3（50 Ω）。

程序在打开RF前完成三台仪器的连接、身份检查和临时配置；功率放大器必须断开。
"""

from __future__ import annotations

import csv
import math
import sys
import time
import traceback
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dpd_lab._verified_core.common.config import (
    get_keysight_m9484c_vxg_instrument_config,
    get_keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_calibration_config,
    get_project_safety_config,
    get_uni_t_upo2104hd_instrument_config,
    get_uni_t_uts3036a_instrument_config,
)
from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource
from dpd_lab._verified_core.instruments.vxg_cw import (
    configure_keysight_m9484c_vxg_safe_cw,
    force_keysight_m9484c_vxg_all_physical_channels_off,
    load_keysight_m9484c_vxg_runtime_config,
    query_keysight_m9484c_vxg_capabilities,
    read_keysight_m9484c_vxg_error_queue,
    set_keysight_m9484c_vxg_all_rf_outputs,
    set_keysight_m9484c_vxg_channel_rf_output,
)
from dpd_lab._verified_core.instruments.upo import (
    UnitUPO2104HDCaptureProfile,
    acquire_and_stop,
    capture_original_state as capture_upo_original_state,
    calculate_waveform_metrics,
    configure_capture as configure_upo_capture,
    configure_waveform_read as configure_upo_waveform_read,
    download_normal_waveform,
    evaluate_waveform_quality,
    drain_error_queue as drain_upo_error_queue,
    query_text as query_upo_text,
    query_u8_binary_block,
    restore_original_state as restore_upo_original_state,
    save_preview_csv as save_upo_preview_csv,
    scale_uni_t_upo2104hd_waveform,
    uni_t_upo2104hd_model_matches,
)
from dpd_lab._verified_core.instruments.uts_spectrum import (
    UniTUts3036ACarrierSpectrumTraceConfig,
    build_uni_t_uts3036a_frequency_axis,
    calculate_uni_t_uts3036a_trace_metrics,
    capture_uni_t_uts3036a_original_state,
    configure_uni_t_uts3036a_spectrum,
    drain_uni_t_uts3036a_error_queue,
    parse_uni_t_uts3036a_ascii_trace,
    perform_uni_t_uts3036a_single_sweep,
    query_uni_t_uts3036a_text,
    restore_uni_t_uts3036a_original_state,
    save_uni_t_uts3036a_trace_csv,
    save_uni_t_uts3036a_trace_plot,
    uni_t_uts3036a_model_matches,
)


@dataclass(frozen=True)
class ThreeInstrumentCWCalibrationConfig:
    """三仪器CW联合验证经过类型转换后的完整运行配置。"""

    step_label: str
    carrier_frequency_hz: float
    vxg_rf_channel: int
    output_power_dbm: float
    settle_time_s: float

    enable_rf_output: bool
    physical_connection_confirmed: bool
    splitter_outputs_terminated_confirmed: bool
    power_amplifier_disconnected_confirmed: bool
    hard_limit_dbm: float
    require_rf_off_at_start: bool
    require_rf_off_at_exit: bool
    require_error_queue_clear: bool

    vxg: dict[str, Any]
    uts: dict[str, Any]
    upo: dict[str, Any]
    chain_ids: dict[str, Any]
    known_reference: dict[str, Any]

    spectrum: UniTUts3036ACarrierSpectrumTraceConfig
    upo_profile: UnitUPO2104HDCaptureProfile

    calculation_load_ohm: float
    minimum_scope_points: int
    maximum_scope_dc_offset_v: float
    maximum_scope_vertical_utilization: float
    minimum_scope_vertical_utilization: float
    maximum_abs_scope_vs_analyzer_branch_corrected_error_db: float
    fail_on_amplitude_error: bool

    restore_uts3036a_settings: bool
    restore_upo2104hd_settings: bool
    resume_upo2104hd_after_capture: bool
    save_uts_trace_raw_text: bool
    save_uts_trace_csv: bool
    save_uts_trace_png: bool
    save_upo_raw_npy: bool
    save_upo_npz: bool
    save_upo_preview_csv: bool
    save_upo_screen_png: bool
    save_summary_csv: bool
    save_summary_png: bool
    save_metadata: bool
    error_query_vxg: str
    error_query_uts3036a: str
    maximum_error_reads: int
    network_notes: str


def classify_three_instrument_cw_activation_state(three_instrument: dict[str, Any]) -> str:
    """判断三仪器CW联合验证四重安全确认是否为合法组合。"""
    flags = (
        bool(three_instrument.get("enable_rf_output")),
        bool(three_instrument.get("physical_connection_confirmed")),
        bool(three_instrument.get("splitter_outputs_terminated_confirmed")),
        bool(three_instrument.get("power_amplifier_disconnected_confirmed")),
    )
    if flags == (False, False, False, False):
        return "safe_default"
    if flags == (True, True, True, True):
        return "confirmed_low_power"
    raise RuntimeError(
        "三仪器CW联合验证四重安全确认必须全部为false或全部为true："
        "enable_rf_output、physical_connection_confirmed、"
        "splitter_outputs_terminated_confirmed、"
        "power_amplifier_disconnected_confirmed"
    )


def calculate_scope_ac_power_metrics(
    voltage_v: np.ndarray,
    load_ohm: float,
    vertical_scale_v_per_div: float,
) -> dict[str, float | int]:
    """用去直流后的UPO波形计算50 Ω等效功率和垂直量程利用率。"""
    values = np.asarray(voltage_v, dtype=np.float64)
    if values.ndim != 1:
        raise ValueError("UPO电压波形必须是一维数组")
    if values.size < 2:
        raise ValueError("UPO电压波形采样点不足")
    if not np.all(np.isfinite(values)):
        raise ValueError("UPO电压波形包含NaN或Inf")
    if not math.isfinite(load_ohm) or load_ohm <= 0:
        raise ValueError("计算负载必须为正有限数")
    if not math.isfinite(vertical_scale_v_per_div) or vertical_scale_v_per_div <= 0:
        raise ValueError("示波器垂直档位必须为正有限数")

    dc_offset_v = float(np.mean(values))
    ac_values = values - dc_offset_v
    rms_ac_v = float(np.sqrt(np.mean(np.square(ac_values))))
    rms_total_v = float(np.sqrt(np.mean(np.square(values))))
    absolute_ac = np.abs(ac_values)
    peak_abs_ac_v = float(np.max(absolute_ac))
    robust_peak_abs_ac_v = float(np.quantile(absolute_ac, 0.999))
    peak_to_peak_v = float(np.ptp(values))
    power_w = rms_ac_v * rms_ac_v / load_ohm
    power_dbm = (
        float(10.0 * math.log10(power_w / 1.0e-3))
        if power_w > 0.0
        else float("-inf")
    )
    display_half_range_v = 4.0 * vertical_scale_v_per_div
    utilization = robust_peak_abs_ac_v / display_half_range_v
    absolute_utilization = peak_abs_ac_v / display_half_range_v
    crest_factor = peak_abs_ac_v / rms_ac_v if rms_ac_v > 0 else float("inf")

    return {
        "scope_points": int(values.size),
        "scope_dc_offset_v": dc_offset_v,
        "scope_voltage_rms_ac_v": rms_ac_v,
        "scope_voltage_rms_total_v": rms_total_v,
        "scope_voltage_peak_abs_ac_v": peak_abs_ac_v,
        "scope_voltage_robust_peak_abs_ac_v_p99_9": robust_peak_abs_ac_v,
        "scope_voltage_peak_to_peak_v": peak_to_peak_v,
        "scope_power_w": power_w,
        "scope_power_dbm": power_dbm,
        "scope_display_half_range_v": display_half_range_v,
        "scope_vertical_utilization": utilization,
        "scope_vertical_utilization_robust_p99_9": utilization,
        "scope_vertical_utilization_absolute_max": absolute_utilization,
        "scope_crest_factor": crest_factor,
    }


def calculate_validated_scope_metrics(
    raw_codes: np.ndarray,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    profile: UnitUPO2104HDCaptureProfile,
    load_ohm: float,
) -> tuple[dict[str, Any], list[str]]:
    """联合步骤统一执行UPO波形有效性检查和50 Ω功率计算。"""
    waveform_metrics = calculate_waveform_metrics(
        raw_codes, voltage_v, time_s, profile
    )
    quality_failures = evaluate_waveform_quality(waveform_metrics, profile)
    scope_metrics = calculate_scope_ac_power_metrics(
        voltage_v, load_ohm, profile.configure_vertical_scale_v_per_div
    )
    scope_metrics.update(
        {
            "scope_waveform_quality_ok": not quality_failures,
            "scope_waveform_quality_failures": quality_failures,
            "scope_raw_code_unique_count": int(
                waveform_metrics["raw_code_unique_count"]
            ),
            "scope_invalid_word_sentinel_fraction": float(
                waveform_metrics["invalid_word_sentinel_fraction"]
            ),
            "scope_estimated_frequency_hz": float(
                waveform_metrics["estimated_frequency_hz"]
            ),
            "scope_frequency_error_hz": float(
                waveform_metrics["frequency_error_hz"]
            ),
            "scope_effective_sample_rate_sps": float(
                waveform_metrics["effective_sample_rate_sps"]
            ),
        }
    )
    return scope_metrics, quality_failures


def calculate_cross_calibration_metrics(
    analyzer_power_dbm: float,
    scope_power_dbm: float,
    scope_branch_has_less_loss_db: float,
) -> dict[str, float]:
    """计算UPO实测功率相对UTS支路修正后预期值的偏差。"""
    expected_scope_power_dbm = (
        float(analyzer_power_dbm) + float(scope_branch_has_less_loss_db)
    )
    return {
        "analyzer_power_dbm": float(analyzer_power_dbm),
        "scope_power_dbm": float(scope_power_dbm),
        "scope_branch_has_less_loss_db": float(scope_branch_has_less_loss_db),
        "expected_scope_power_from_analyzer_dbm": expected_scope_power_dbm,
        "scope_minus_expected_db": float(scope_power_dbm - expected_scope_power_dbm),
        "scope_minus_analyzer_raw_db": float(scope_power_dbm - analyzer_power_dbm),
    }


def load_three_instrument_cw_config() -> ThreeInstrumentCWCalibrationConfig:
    """读取三台仪器配置、三仪器CW联合验证 YAML和项目硬安全上限。"""
    vxg = dict(get_keysight_m9484c_vxg_instrument_config())
    uts = dict(get_uni_t_uts3036a_instrument_config())
    upo = dict(get_uni_t_upo2104hd_instrument_config())
    three_instrument = dict(
        get_keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_calibration_config()
    )
    low_power = get_project_safety_config()["low_power"]

    spectrum = UniTUts3036ACarrierSpectrumTraceConfig(
        center_frequency_hz=float(three_instrument["spectrum_center_frequency_hz"]),
        span_hz=float(three_instrument["spectrum_span_hz"]),
        rbw_hz=float(three_instrument["spectrum_rbw_hz"]),
        vbw_mode=str(three_instrument["spectrum_vbw_mode"]).upper(),
        vbw_hz=None,
        reference_level_dbm=float(three_instrument["spectrum_reference_level_dbm"]),
        input_attenuation_mode=str(
            three_instrument["spectrum_input_attenuation_mode"]
        ).upper(),
        input_attenuation_db=float(three_instrument["spectrum_input_attenuation_db"]),
        preamplifier_enabled=bool(three_instrument["spectrum_preamplifier_enabled"]),
        sweep_points=int(three_instrument["spectrum_sweep_points"]),
        trace_name=str(three_instrument["spectrum_trace_name"]).upper(),
        trace_type=str(three_instrument["spectrum_trace_type"]).upper(),
        single_sweep=True,
        restore_instrument_settings=bool(three_instrument["restore_uts3036a_settings"]),
        resume_continuous_sweep_after_capture=True,
        transfer_format="ASCII",
        error_query=str(three_instrument["error_query_uts3036a"]),
        maximum_error_reads=int(three_instrument["maximum_error_reads"]),
        save_csv=bool(three_instrument["save_uts_trace_csv"]),
        save_png=bool(three_instrument["save_uts_trace_png"]),
        save_metadata=bool(three_instrument["save_metadata"]),
        marker_search_half_span_hz=float(
            three_instrument["spectrum_marker_search_half_span_hz"]
        ),
        notes=str(three_instrument.get("network_notes", "")),
    )

    # 该profile只服务于三仪器CW联合验证。四个安全布尔值由三仪器CW联合验证独立配置传入，
    # 不读取UPO采集配置，避免不同工作流相互解锁。
    upo_profile = UnitUPO2104HDCaptureProfile(
        name="three_instrument_cw_calibration",
        step_label=str(three_instrument["step_label"]),
        channel=int(three_instrument["scope_channel"]),
        carrier_frequency_hz=float(three_instrument["carrier_frequency_hz"]),
        waveform_mode=str(three_instrument["scope_waveform_mode"]).upper(),
        memory_depth=str(three_instrument["scope_memory_depth"]).upper(),
        timebase_scale_s_per_div=float(
            three_instrument["scope_timebase_scale_s_per_div"]
        ),
        require_exact_downloaded_points=False,
        save_full_csv=False,
        allow_scope_configuration_and_capture=bool(three_instrument["enable_rf_output"]),
        low_power_direct_vxg_chain_confirmed=bool(
            three_instrument["physical_connection_confirmed"]
        ),
        power_amplifier_disconnected_confirmed=bool(
            three_instrument["power_amplifier_disconnected_confirmed"]
        ),
        configure_input_load_ohm=int(three_instrument["scope_input_load_ohm"]),
        configure_coupling=str(three_instrument["scope_coupling"]).upper(),
        configure_probe_ratio=str(three_instrument["scope_probe_ratio"]).upper(),
        configure_bandwidth_limit=str(
            three_instrument["scope_bandwidth_limit"]
        ).upper(),
        configure_vertical_scale_v_per_div=float(
            three_instrument["scope_vertical_scale_v_per_div"]
        ),
        configure_vertical_offset_v=float(three_instrument["scope_vertical_offset_v"]),
        disable_other_analog_channels=bool(
            three_instrument["scope_disable_other_analog_channels"]
        ),
        acquisition_type=str(three_instrument["scope_acquisition_type"]),
        acquisition_settle_s=float(three_instrument["scope_acquisition_settle_s"]),
        timebase_offset_s=float(three_instrument["scope_timebase_offset_s"]),
        chunk_points=25000,
        word_byte_order=str(three_instrument["scope_word_byte_order"]).lower(),
        restore_instrument_settings=bool(three_instrument["restore_upo2104hd_settings"]),
        resume_run_after_capture=bool(three_instrument["resume_upo2104hd_after_capture"]),
        save_screen_png=bool(three_instrument["save_upo_screen_png"]),
        save_raw_npy=bool(three_instrument["save_upo_raw_npy"]),
        save_npz=bool(three_instrument["save_upo_npz"]),
        save_preview_csv=bool(three_instrument["save_upo_preview_csv"]),
        save_png=False,
        preview_points=20000,
        fft_points=1048576,
        zoom_cycles=10,
        maximum_harmonic=5,
        minimum_effective_sample_rate_sps=0.0,
        minimum_raw_unique_count=int(three_instrument["scope_minimum_raw_unique_count"]),
        maximum_invalid_word_sentinel_fraction=float(
            three_instrument["scope_maximum_invalid_word_sentinel_fraction"]
        ),
        minimum_valid_peak_to_peak_v=float(
            three_instrument["scope_minimum_valid_peak_to_peak_v"]
        ),
        minimum_valid_ac_rms_v=float(three_instrument["scope_minimum_valid_ac_rms_v"]),
        maximum_frequency_error_hz=float(
            three_instrument["scope_maximum_frequency_error_hz"]
        ),
        validate_carrier_frequency=bool(
            three_instrument["scope_validate_carrier_frequency"]
        ),
        reset_normal_waveform_window=bool(
            three_instrument["scope_reset_normal_waveform_window"]
        ),
        metadata_fields={
            "connection_type": "USB Device",
            "formal_chain": "S0-B + CB → UPO2104HD CH3",
            "time_axis_role": "auxiliary_preview_only",
        },
    )

    return ThreeInstrumentCWCalibrationConfig(
        step_label=str(three_instrument["step_label"]),
        carrier_frequency_hz=float(three_instrument["carrier_frequency_hz"]),
        vxg_rf_channel=int(three_instrument["vxg_rf_channel"]),
        output_power_dbm=float(three_instrument["output_power_dbm"]),
        settle_time_s=float(three_instrument["settle_time_s"]),
        enable_rf_output=bool(three_instrument["enable_rf_output"]),
        physical_connection_confirmed=bool(
            three_instrument["physical_connection_confirmed"]
        ),
        splitter_outputs_terminated_confirmed=bool(
            three_instrument["splitter_outputs_terminated_confirmed"]
        ),
        power_amplifier_disconnected_confirmed=bool(
            three_instrument["power_amplifier_disconnected_confirmed"]
        ),
        hard_limit_dbm=float(low_power["keysight_m9484c_vxg_hard_limit_dbm"]),
        require_rf_off_at_start=bool(low_power["require_rf_off_at_start"]),
        require_rf_off_at_exit=bool(low_power["require_rf_off_at_exit"]),
        require_error_queue_clear=bool(low_power["require_error_queue_clear"]),
        vxg=vxg,
        uts=uts,
        upo=upo,
        chain_ids=dict(three_instrument["chain_ids"]),
        known_reference=dict(three_instrument["known_reference"]),
        spectrum=spectrum,
        upo_profile=upo_profile,
        calculation_load_ohm=float(three_instrument["calculation_load_ohm"]),
        minimum_scope_points=int(three_instrument["minimum_scope_points"]),
        maximum_scope_dc_offset_v=float(three_instrument["maximum_scope_dc_offset_v"]),
        maximum_scope_vertical_utilization=float(
            three_instrument["maximum_scope_vertical_utilization"]
        ),
        minimum_scope_vertical_utilization=float(
            three_instrument["minimum_scope_vertical_utilization"]
        ),
        maximum_abs_scope_vs_analyzer_branch_corrected_error_db=float(
            three_instrument[
                "maximum_abs_scope_vs_analyzer_branch_corrected_error_db"
            ]
        ),
        fail_on_amplitude_error=bool(three_instrument["fail_on_amplitude_error"]),
        restore_uts3036a_settings=bool(three_instrument["restore_uts3036a_settings"]),
        restore_upo2104hd_settings=bool(three_instrument["restore_upo2104hd_settings"]),
        resume_upo2104hd_after_capture=bool(
            three_instrument["resume_upo2104hd_after_capture"]
        ),
        save_uts_trace_raw_text=bool(three_instrument["save_uts_trace_raw_text"]),
        save_uts_trace_csv=bool(three_instrument["save_uts_trace_csv"]),
        save_uts_trace_png=bool(three_instrument["save_uts_trace_png"]),
        save_upo_raw_npy=bool(three_instrument["save_upo_raw_npy"]),
        save_upo_npz=bool(three_instrument["save_upo_npz"]),
        save_upo_preview_csv=bool(three_instrument["save_upo_preview_csv"]),
        save_upo_screen_png=bool(three_instrument["save_upo_screen_png"]),
        save_summary_csv=bool(three_instrument["save_summary_csv"]),
        save_summary_png=bool(three_instrument["save_summary_png"]),
        save_metadata=bool(three_instrument["save_metadata"]),
        error_query_vxg=str(three_instrument["error_query_vxg"]),
        error_query_uts3036a=str(three_instrument["error_query_uts3036a"]),
        maximum_error_reads=int(three_instrument["maximum_error_reads"]),
        network_notes=str(three_instrument.get("network_notes", "")),
    )


def validate_three_instrument_config(config: ThreeInstrumentCWCalibrationConfig) -> None:
    """在任何VISA连接和RF动作之前完成离线安全检查。"""
    state = classify_three_instrument_cw_activation_state(
        {
            "enable_rf_output": config.enable_rf_output,
            "physical_connection_confirmed": config.physical_connection_confirmed,
            "splitter_outputs_terminated_confirmed": (
                config.splitter_outputs_terminated_confirmed
            ),
            "power_amplifier_disconnected_confirmed": (
                config.power_amplifier_disconnected_confirmed
            ),
        }
    )
    if state != "confirmed_low_power":
        raise RuntimeError(
            "三仪器CW联合验证默认保持RF关闭。确认正式三仪器链路、两个功分器输出均已连接50 Ω输入、"
            "功率放大器完全断开后，再把四个安全确认全部改为true。"
        )
    if config.output_power_dbm > config.hard_limit_dbm:
        raise RuntimeError(
            f"三仪器CW联合验证功率{config.output_power_dbm:.3f} dBm超过低功率硬上限"
            f"{config.hard_limit_dbm:.3f} dBm"
        )
    if config.carrier_frequency_hz <= 0:
        raise ValueError("载波频率必须大于0 Hz")
    if config.vxg_rf_channel < 1:
        raise ValueError("VXG RF通道必须从1开始")
    if config.upo_profile.waveform_mode != "NORMAL":
        raise RuntimeError("三仪器CW联合验证固定使用UPO2104HD NORMal短记录")
    if config.upo_profile.configure_input_load_ohm != 50:
        raise RuntimeError("三仪器CW联合验证 UPO2104HD CH3必须为50 Ω输入")
    if config.upo_profile.configure_coupling != "DC":
        raise RuntimeError("三仪器CW联合验证 UPO2104HD CH3必须为DC耦合")
    if config.minimum_scope_points < 2:
        raise ValueError("minimum_scope_points至少为2")
    if config.maximum_abs_scope_vs_analyzer_branch_corrected_error_db <= 0:
        raise ValueError("幅度误差限必须大于0 dB")


def _set_vxg_power(
    instrument: Any,
    rf_channel: int,
    requested_power_dbm: float,
    logger: RunLogger,
) -> float:
    """在RF关闭状态下设置VXG功率并回读。"""
    command = f":SOURce:RF{rf_channel}:POWer {requested_power_dbm:.6f} DBM"
    instrument.write(command)
    actual = float(
        instrument.query(f":SOURce:RF{rf_channel}:POWer?").strip()
    )
    logger.write(
        "设置Keysight M9484C VXG 三仪器CW联合验证功率",
        level="OK",
        command=command,
        requested=f"{requested_power_dbm:.3f} dBm",
        actual=f"{actual:.3f} dBm",
        message=f"回读误差={actual - requested_power_dbm:.6f} dB",
    )
    return actual


def _save_summary_csv(path: Path, summary: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(summary.keys())
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow(summary)


def _save_summary_plot(path: Path, summary: dict[str, Any]) -> None:
    """会话关闭后绘制UTS与UPO功率对比图。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    labels = [
        "UTS3036A\nS0-A+CA",
        "UPO2104HD\nS0-B+CB",
        "UPO Expected\nfrom UTS",
    ]
    values = [
        float(summary["analyzer_power_dbm"]),
        float(summary["scope_power_dbm"]),
        float(summary["expected_scope_power_from_analyzer_dbm"]),
    ]
    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axis = plt.subplots(figsize=(7.5, 5.0))
    axis.bar(labels, values)
    axis.set_ylabel("Power [dBm]")
    axis.set_title("Three-Instrument CW Amplitude Cross-Calibration")
    axis.grid(True, axis="y", alpha=0.3)
    for index, value in enumerate(values):
        axis.text(index, value, f"{value:.3f}", ha="center", va="bottom")
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)


def _to_builtin(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _to_builtin(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_builtin(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


# 三仪器CW联合验证会同时生成日志、原始数据、图像、标定汇总和元数据。
# 早期既有真机记录使用完整仪器名称重复构造目录和文件名，在较深的Windows项目目录下
# 会超过传统MAX_PATH限制（用户现场报错路径长度为291个字符）。
# 这里仅压缩磁盘路径名称，仪器完整名称仍保留在日志、元数据和文档中。
THREE_INSTRUMENT_CW_RESULT_GROUP = "three_instrument_cw"


def build_three_instrument_run_id(now: Optional[datetime] = None) -> str:
    """生成简短且可排序的三仪器CW联合验证运行编号。"""
    current = datetime.now() if now is None else now
    return current.strftime("%Y%m%d_%H%M%S_three_instrument")


def build_three_instrument_output_paths(run_id: str) -> dict[str, Path]:
    """生成避免Windows传统路径长度问题的三仪器CW联合验证输出路径。"""
    if not run_id or any(char in run_id for char in '<>:"/\\|?*'):
        raise ValueError(f"非法三仪器CW联合验证运行编号：{run_id!r}")
    return {
        "raw_dir": get_named_result_dir("raw") / THREE_INSTRUMENT_CW_RESULT_GROUP / run_id,
        "figure_dir": (
            get_named_result_dir("figures") / THREE_INSTRUMENT_CW_RESULT_GROUP / run_id
        ),
        "log_dir": get_named_result_dir("logs") / THREE_INSTRUMENT_CW_RESULT_GROUP / run_id,
        "calibration_dir": (
            get_named_result_dir("calibration") / THREE_INSTRUMENT_CW_RESULT_GROUP / run_id
        ),
        "metadata_path": (
            get_named_result_dir("metadata")
            / THREE_INSTRUMENT_CW_RESULT_GROUP
            / f"{run_id}.yaml"
        ),
    }


def main() -> int:
    """执行三仪器CW联合验证三仪器CW幅度交叉校准。"""
    config = load_three_instrument_cw_config()
    validate_three_instrument_config(config)

    run_id = build_three_instrument_run_id()
    output_paths = build_three_instrument_output_paths(run_id)
    raw_dir = output_paths["raw_dir"]
    figure_dir = output_paths["figure_dir"]
    log_dir = output_paths["log_dir"]
    calibration_dir = output_paths["calibration_dir"]
    metadata_path = output_paths["metadata_path"]
    logger = RunLogger(log_dir, THREE_INSTRUMENT_CW_RESULT_GROUP)

    vxg_rm = None
    vxg_instrument = None
    uts_rm = None
    uts_instrument = None
    upo_rm = None
    upo_instrument = None
    uts_original_state: Optional[dict[str, Any]] = None
    upo_original_state: Optional[dict[str, Any]] = None
    vxg_rf_channel_count = 1
    measurement_completed = False
    final_vxg_rf_off_success = False
    uts_restore_success = not config.restore_uts3036a_settings
    upo_restore_success = not config.restore_upo2104hd_settings
    warnings: list[str] = []
    files: dict[str, str] = {}
    summary: dict[str, Any] = {}
    trace_record: Optional[dict[str, Any]] = None
    upo_record: Optional[dict[str, Any]] = None
    exit_code = 1

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": config.step_label,
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "chain_ids": config.chain_ids,
        "known_reference": config.known_reference,
        "config": _to_builtin(asdict(config)),
        "identity": {},
        "historical_errors": {},
        "original_state": {},
        "actual_settings": {},
        "measurement": {},
        "summary": {},
        "files": {},
        "warnings": warnings,
        "error": "",
    }

    try:
        logger.write(
            "程序启动",
            message=(
                f"Step={config.step_label}，频率={config.carrier_frequency_hz:.3f} Hz，"
                f"功率={config.output_power_dbm:.3f} dBm；"
                "正式链路=VXG→C_TX1黑色2.4 mm线→C_TX2粉色线→S0，"
                "A口接UTS3036A，B口接UPO2104HD CH3；功率放大器必须断开。"
            ),
        )

        # 先打开并确认三台仪器；此阶段VXG始终保持RF关闭。
        vxg_rm, vxg_instrument = open_visa_resource(
            config.vxg["resource"],
            config.vxg["visa_backend"],
            int(config.vxg["timeout_ms"]),
        )
        logger.write("打开Keysight M9484C VXG VISA资源", level="OK")
        set_keysight_m9484c_vxg_channel_rf_output(
            vxg_instrument, config.vxg_rf_channel, False, logger
        )
        vxg_capabilities = query_keysight_m9484c_vxg_capabilities(
            vxg_instrument, logger
        )
        vxg_rf_channel_count = int(vxg_capabilities["rf_channel_count"])
        vxg_idn = str(vxg_capabilities["idn"])
        expected_vxg_model = str(config.vxg["expected_idn_contains"])
        expected_vxg_serial = str(config.vxg.get("serial_number", ""))
        if expected_vxg_model.upper() not in vxg_idn.upper():
            raise RuntimeError(f"VXG身份不匹配：{vxg_idn}")
        if expected_vxg_serial and expected_vxg_serial.upper() not in vxg_idn.upper():
            raise RuntimeError(
                f"VXG序列号不一致：预期{expected_vxg_serial}，实际{vxg_idn}"
            )
        if config.vxg_rf_channel > vxg_rf_channel_count:
            raise RuntimeError(
                f"请求RF通道{config.vxg_rf_channel}，真机只有"
                f"{vxg_rf_channel_count}个RF通道"
            )
        metadata["identity"]["vxg"] = vxg_capabilities

        # 使用现有安全CW模块配置频率、模式和安全起始功率；继续保持RF关闭。
        vxg_runtime = load_keysight_m9484c_vxg_runtime_config()
        vxg_runtime = replace(
            vxg_runtime,
            rf_channel=config.vxg_rf_channel,
            frequency_hz=config.carrier_frequency_hz,
            safe_start_power_dbm=config.output_power_dbm,
            enable_rf_output=False,
            termination_confirmed=True,
        )
        configure_keysight_m9484c_vxg_safe_cw(
            vxg_instrument, vxg_runtime, vxg_rf_channel_count, logger
        )

        try:
            uts_rm, uts_instrument = open_visa_resource(
                config.uts["resource"],
                config.uts["visa_backend"],
                int(config.uts["timeout_ms"]),
            )
        except Exception as error:
            raise RuntimeError(
                "无法连接UNI-T UTS3036A。该仪器重启后曾出现子网掩码0.0.0.0；"
                "请人工确认IP=192.168.50.110、子网掩码正确且VXI-11可用。"
            ) from error
        logger.write("打开UNI-T UTS3036A VISA资源", level="OK")
        uts_idn = query_uni_t_uts3036a_text(uts_instrument, "*IDN?")
        if not uni_t_uts3036a_model_matches(
            uts_idn, str(config.uts["expected_idn_contains"])
        ):
            raise RuntimeError(f"UTS3036A身份不匹配：{uts_idn}")
        metadata["identity"]["uts3036a"] = {"idn": uts_idn}
        logger.write(
            "查询UNI-T UTS3036A身份",
            level="OK",
            actual=uts_idn,
        )

        upo_rm, upo_instrument = open_visa_resource(
            config.upo["resource"],
            config.upo["visa_backend"],
            max(
                int(config.upo.get("timeout_ms", 15000)),
                int(config.upo.get("transfer_timeout_ms", 180000)),
            ),
        )
        upo_instrument.timeout = int(
            config.upo.get("transfer_timeout_ms", 180000)
        )
        upo_instrument.chunk_size = int(
            config.upo.get("visa_chunk_size_bytes", 4194304)
        )
        logger.write("打开UNI-T UPO2104HD VISA资源", level="OK")
        upo_idn = query_upo_text(upo_instrument, "*IDN?")
        upo_version = query_upo_text(upo_instrument, ":SYSTem:VERSion?")
        expected_upo = list(config.upo.get("expected_idn_contains", []))
        if not uni_t_upo2104hd_model_matches(upo_idn, expected_upo):
            raise RuntimeError(f"UPO2104HD身份不匹配：{upo_idn}")
        metadata["identity"]["upo2104hd"] = {
            "idn": upo_idn,
            "system_version": upo_version,
        }
        logger.write(
            "查询UNI-T UPO2104HD身份和版本",
            level="OK",
            actual=f"{upo_idn} | {upo_version}",
        )

        # 读取历史错误，避免把实验前残留错误误认为本次产生。
        uts_historical, uts_historical_state = drain_uni_t_uts3036a_error_queue(
            uts_instrument,
            config.error_query_uts3036a,
            config.maximum_error_reads,
        )
        upo_historical = drain_upo_error_queue(
            upo_instrument, config.maximum_error_reads
        )
        metadata["historical_errors"] = {
            "uts3036a": uts_historical,
            "uts3036a_state": uts_historical_state,
            "upo2104hd": upo_historical,
        }
        logger.write(
            "检查两台测量仪器历史错误队列",
            level="WARNING" if (uts_historical or upo_historical) else "OK",
            actual=str(metadata["historical_errors"]),
        )

        # 保存原始状态并完成两台测量仪器配置。三台仪器全部准备好后才允许打开RF。
        uts_original_state = capture_uni_t_uts3036a_original_state(
            uts_instrument
        )
        upo_original_state = capture_upo_original_state(
            upo_instrument, config.upo_profile.channel
        )
        metadata["original_state"] = {
            "uts3036a": uts_original_state,
            "upo2104hd": upo_original_state,
        }

        actual_uts_settings = configure_uni_t_uts3036a_spectrum(
            uts_instrument, config.spectrum
        )
        actual_upo_settings = configure_upo_capture(
            upo_instrument, config.upo_profile
        )
        metadata["actual_settings"] = {
            "uts3036a": actual_uts_settings,
            "upo2104hd": actual_upo_settings,
        }
        if int(float(actual_upo_settings["load_ohm"])) != 50:
            raise RuntimeError(
                f"UPO2104HD CH3未成功切换为50 Ω：{actual_upo_settings['load_ohm']}"
            )
        logger.write(
            "完成UTS3036A与UPO2104HD临时测量配置",
            level="OK",
            actual=str(metadata["actual_settings"]),
        )

        # RF开启前最后一次确认VXG输出关闭，然后设置正式单点功率。
        set_keysight_m9484c_vxg_channel_rf_output(
            vxg_instrument, config.vxg_rf_channel, False, logger
        )
        actual_vxg_power_dbm = _set_vxg_power(
            vxg_instrument,
            config.vxg_rf_channel,
            config.output_power_dbm,
            logger,
        )
        opc = vxg_instrument.query("*OPC?").strip()
        if opc != "1":
            raise RuntimeError(f"VXG *OPC?异常：{opc}")

        try:
            set_keysight_m9484c_vxg_channel_rf_output(
                vxg_instrument, config.vxg_rf_channel, True, logger
            )
            logger.write(
                "开启三仪器CW联合验证低功率CW并等待稳定",
                level="OK",
                requested=f"{config.output_power_dbm:.3f} dBm",
                actual=f"等待{config.settle_time_s:.3f} s",
            )
            time.sleep(config.settle_time_s)

            # CW信号无需严格触发同步。先完成示波器短记录，再执行频谱仪单次精扫。
            upo_acquisition = acquire_and_stop(
                upo_instrument, config.upo_profile.acquisition_settle_s
            )
            preamble, upo_total_points = configure_upo_waveform_read(
                upo_instrument, config.upo_profile
            )
            raw_codes, chunk_records = download_normal_waveform(
                upo_instrument,
                config.upo_profile.word_byte_order,
                upo_total_points,
            )
            time_s, voltage_v = scale_uni_t_upo2104hd_waveform(
                raw_codes, preamble
            )
            scope_metrics, quality_failures = calculate_validated_scope_metrics(
                raw_codes,
                time_s,
                voltage_v,
                config.upo_profile,
                config.calculation_load_ohm,
            )
            if quality_failures:
                raw_dir.mkdir(parents=True, exist_ok=True)
                np.savez_compressed(
                    raw_dir / "upo_ch3_invalid_waveform_diagnostic.npz",
                    raw_codes=raw_codes,
                    time_s=time_s,
                    voltage_v=voltage_v,
                    **asdict(preamble),
                )
                raise RuntimeError(
                    "UPO波形有效性检查失败：" + "；".join(quality_failures)
                )
            if raw_codes.size < config.minimum_scope_points:
                raise RuntimeError(
                    f"UPO下载点数不足：{raw_codes.size}<"
                    f"{config.minimum_scope_points}"
                )

            sweep_opc, sweep_elapsed_s = perform_uni_t_uts3036a_single_sweep(
                uts_instrument
            )
            if sweep_opc != "1":
                raise RuntimeError(f"UTS3036A单次扫频OPC异常：{sweep_opc}")
            start_frequency_hz = float(
                query_uni_t_uts3036a_text(
                    uts_instrument, ":FREQuency:STARt?"
                )
            )
            stop_frequency_hz = float(
                query_uni_t_uts3036a_text(
                    uts_instrument, ":FREQuency:STOP?"
                )
            )
            trace_response = query_uni_t_uts3036a_text(
                uts_instrument,
                f":TRACe:DATA? {config.spectrum.trace_name}",
            )
            amplitude_dbm = parse_uni_t_uts3036a_ascii_trace(trace_response)
            frequency_hz = build_uni_t_uts3036a_frequency_axis(
                start_frequency_hz,
                stop_frequency_hz,
                amplitude_dbm.size,
            )
            trace_metrics = calculate_uni_t_uts3036a_trace_metrics(
                frequency_hz,
                amplitude_dbm,
                config.carrier_frequency_hz,
                config.spectrum.marker_search_half_span_hz,
            )

            cross_metrics = calculate_cross_calibration_metrics(
                trace_metrics["carrier_peak_amplitude_dbm"],
                float(scope_metrics["scope_power_dbm"]),
                float(
                    config.known_reference[
                        "scope_branch_minus_analyzer_branch_db"
                    ]
                ),
            )
            amplitude_error = abs(cross_metrics["scope_minus_expected_db"])
            amplitude_within_limit = amplitude_error <= (
                config.maximum_abs_scope_vs_analyzer_branch_corrected_error_db
            )
            dc_within_limit = abs(
                float(scope_metrics["scope_dc_offset_v"])
            ) <= config.maximum_scope_dc_offset_v
            utilization = float(scope_metrics["scope_vertical_utilization"])
            utilization_within_limit = (
                config.minimum_scope_vertical_utilization
                <= utilization
                <= config.maximum_scope_vertical_utilization
            )

            summary = {
                "requested_vxg_power_dbm": config.output_power_dbm,
                "actual_vxg_power_dbm": actual_vxg_power_dbm,
                "carrier_frequency_hz": config.carrier_frequency_hz,
                "analyzer_peak_frequency_hz": trace_metrics[
                    "carrier_peak_frequency_hz"
                ],
                "analyzer_frequency_error_hz": trace_metrics[
                    "carrier_frequency_error_hz"
                ],
                **cross_metrics,
                **scope_metrics,
                "scope_dc_offset_within_limit": dc_within_limit,
                "scope_vertical_utilization_within_limit": (
                    utilization_within_limit
                ),
                "scope_vs_analyzer_corrected_within_limit": (
                    amplitude_within_limit
                ),
                "sweep_elapsed_s": sweep_elapsed_s,
                "uts_trace_points": int(amplitude_dbm.size),
                "upo_downloaded_points": int(raw_codes.size),
                "upo_preamble_x_increment_s": preamble.x_increment_s,
                "upo_time_axis_role": "auxiliary_preview_only",
            }
            trace_record = {
                "frequency_hz": frequency_hz,
                "amplitude_dbm": amplitude_dbm,
                "trace_response": trace_response,
                "metrics": trace_metrics,
            }
            upo_record = {
                "raw_codes": raw_codes,
                "time_s": time_s,
                "voltage_v": voltage_v,
                "preamble": asdict(preamble),
                "chunk_records": chunk_records,
                "acquisition": upo_acquisition,
            }
            metadata["measurement"] = {
                "uts3036a": {
                    "metrics": trace_metrics,
                    "sweep_elapsed_s": sweep_elapsed_s,
                },
                "upo2104hd": {
                    "preamble": asdict(preamble),
                    "acquisition": upo_acquisition,
                    "chunk_records": chunk_records,
                    "metrics": scope_metrics,
                },
            }
            metadata["summary"] = summary
            measurement_completed = True

            logger.write(
                "完成三仪器CW联合验证三仪器CW幅度交叉测量",
                level="OK" if amplitude_within_limit else "WARNING",
                requested=(
                    f"VXG={config.output_power_dbm:.3f} dBm，"
                    f"f={config.carrier_frequency_hz:.3f} Hz"
                ),
                actual=(
                    f"UTS={cross_metrics['analyzer_power_dbm']:.3f} dBm，"
                    f"UPO Vrms(ac)={scope_metrics['scope_voltage_rms_ac_v']:.6f} V，"
                    f"UPO={cross_metrics['scope_power_dbm']:.3f} dBm"
                ),
                message=(
                    f"支路修正后偏差={cross_metrics['scope_minus_expected_db']:.3f} dB，"
                    f"DC={scope_metrics['scope_dc_offset_v']:.6f} V，"
                    f"量程利用率={utilization:.3f}"
                ),
            )

            if not dc_within_limit:
                warnings.append(
                    f"UPO直流偏置超出建议值：{scope_metrics['scope_dc_offset_v']:.6f} V"
                )
            if not utilization_within_limit:
                warnings.append(
                    f"UPO垂直量程利用率不在建议范围：{utilization:.3f}"
                )
            if not amplitude_within_limit:
                warning = (
                    "UPO相对UTS支路修正后幅度偏差超出建议值："
                    f"{cross_metrics['scope_minus_expected_db']:.3f} dB"
                )
                warnings.append(warning)
                if config.fail_on_amplitude_error:
                    raise RuntimeError(warning)
        finally:
            # 核心测量完成或任意异常后都立刻关闭RF。
            set_keysight_m9484c_vxg_channel_rf_output(
                vxg_instrument, config.vxg_rf_channel, False, logger
            )
            if vxg_rf_channel_count > 1:
                set_keysight_m9484c_vxg_all_rf_outputs(
                    vxg_instrument, False, logger
                )

        # RF已关闭但UPO仍保持STOP波形，先保存测量画面，再进入状态恢复。
        if config.save_upo_screen_png and measurement_completed:
            try:
                figure_dir.mkdir(parents=True, exist_ok=True)
                screen_path = figure_dir / "upo_ch3_screen.png"
                screen_path.write_bytes(
                    query_u8_binary_block(upo_instrument, ":DISPlay:DATA? PNG")
                )
                files["upo_screen_png"] = str(screen_path)
                logger.write(
                    "保存UNI-T UPO2104HD 三仪器CW联合验证屏幕PNG",
                    level="OK",
                    actual=str(screen_path),
                )
            except Exception as error:
                warnings.append(f"保存UPO屏幕PNG失败：{error}")
                logger.write(
                    "保存UNI-T UPO2104HD屏幕PNG失败",
                    level="WARNING",
                    actual=str(error),
                )

        vxg_errors = read_keysight_m9484c_vxg_error_queue(
            vxg_instrument,
            config.error_query_vxg,
            logger,
            max_reads=config.maximum_error_reads,
        )
        uts_errors, uts_final_state = drain_uni_t_uts3036a_error_queue(
            uts_instrument,
            config.error_query_uts3036a,
            config.maximum_error_reads,
        )
        upo_errors = drain_upo_error_queue(
            upo_instrument, config.maximum_error_reads
        )
        metadata["final_errors"] = {
            "vxg": vxg_errors,
            "uts3036a": uts_errors,
            "uts3036a_state": uts_final_state,
            "upo2104hd": upo_errors,
        }
        if config.require_error_queue_clear and (uts_errors or upo_errors):
            raise RuntimeError(
                f"测量仪器最终错误队列非空：UTS={uts_errors}，UPO={upo_errors}"
            )
        logger.write(
            "检查三台仪器最终错误队列",
            level="WARNING" if (uts_errors or upo_errors) else "OK",
            actual=str(metadata["final_errors"]),
        )

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        logger.write("用户中断三仪器CW联合验证", level="WARNING")
        exit_code = 130
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            "三仪器CW联合验证三仪器CW幅度交叉校准失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1
    finally:
        # 第一优先级：在关闭任何会话或ResourceManager之前强制关闭VXG RF。
        if vxg_instrument is not None:
            try:
                force_keysight_m9484c_vxg_all_physical_channels_off(
                    vxg_instrument, vxg_rf_channel_count, logger
                )
                if vxg_rf_channel_count > 1:
                    set_keysight_m9484c_vxg_all_rf_outputs(
                        vxg_instrument, False, logger
                    )
                final_vxg_rf_off_success = True
                metadata["final_vxg_rf_state"] = "off"
            except Exception as error:
                metadata["final_vxg_rf_state"] = "off_failed"
                warnings.append(f"最终关闭VXG RF失败：{error}")
                logger.write(
                    "最终关闭Keysight M9484C VXG RF失败",
                    level="ERROR",
                    actual=str(error),
                )
        else:
            final_vxg_rf_off_success = True
            metadata["final_vxg_rf_state"] = "not_opened_by_program"

        # 第二优先级：恢复测量仪器状态，再关闭各自会话。
        if config.restore_uts3036a_settings:
            if uts_instrument is not None and uts_original_state is not None:
                try:
                    restore_warnings = restore_uni_t_uts3036a_original_state(
                        uts_instrument, uts_original_state
                    )
                    warnings.extend(restore_warnings)
                    uts_restore_success = True
                    logger.write(
                        "恢复UNI-T UTS3036A原始关键设置",
                        level="WARNING" if restore_warnings else "OK",
                        actual=str(restore_warnings or "完成"),
                    )
                except Exception as error:
                    warnings.append(f"恢复UTS3036A失败：{error}")
                    logger.write(
                        "恢复UNI-T UTS3036A原始设置失败",
                        level="ERROR",
                        actual=str(error),
                    )
            elif uts_instrument is None:
                uts_restore_success = True

        if config.restore_upo2104hd_settings:
            if upo_instrument is not None and upo_original_state is not None:
                try:
                    restore_upo_original_state(
                        upo_instrument,
                        upo_original_state,
                        config.upo_profile.channel,
                        config.resume_upo2104hd_after_capture,
                    )
                    upo_restore_success = True
                    logger.write(
                        "恢复UNI-T UPO2104HD原始关键设置",
                        level="OK",
                        actual="完成",
                    )
                except Exception as error:
                    warnings.append(f"恢复UPO2104HD失败：{error}")
                    logger.write(
                        "恢复UNI-T UPO2104HD原始设置失败",
                        level="ERROR",
                        actual=str(error),
                    )
            elif upo_instrument is None:
                upo_restore_success = True

        for name, instrument in (
            ("UNI-T UPO2104HD", upo_instrument),
            ("UNI-T UTS3036A", uts_instrument),
            ("Keysight M9484C VXG", vxg_instrument),
        ):
            if instrument is not None:
                try:
                    instrument.close()
                    logger.write(f"关闭{name}会话", level="OK")
                except Exception as error:
                    warnings.append(f"关闭{name}会话失败：{error}")

        for name, rm in (
            ("UPO2104HD VISA资源管理器", upo_rm),
            ("UTS3036A VISA资源管理器", uts_rm),
            ("VXG VISA资源管理器", vxg_rm),
        ):
            if rm is not None:
                try:
                    rm.close()
                    logger.write(f"关闭{name}", level="OK")
                except Exception as error:
                    warnings.append(f"关闭{name}失败：{error}")

        # 仪器会话全部关闭后才保存大文件和绘图，避免Matplotlib影响VISA。
        if measurement_completed and trace_record is not None and upo_record is not None:
            try:
                raw_dir.mkdir(parents=True, exist_ok=True)
                calibration_dir.mkdir(parents=True, exist_ok=True)
                figure_dir.mkdir(parents=True, exist_ok=True)

                if config.save_uts_trace_raw_text:
                    path = raw_dir / "uts_trace_raw.txt"
                    path.write_text(
                        str(trace_record["trace_response"]), encoding="utf-8"
                    )
                    files["uts_trace_raw_text"] = str(path)
                if config.save_uts_trace_csv:
                    path = raw_dir / "uts_trace.csv"
                    save_uni_t_uts3036a_trace_csv(
                        path,
                        trace_record["frequency_hz"],
                        trace_record["amplitude_dbm"],
                    )
                    files["uts_trace_csv"] = str(path)
                if config.save_uts_trace_png:
                    path = figure_dir / "uts_trace.png"
                    save_uni_t_uts3036a_trace_plot(
                        path,
                        trace_record["frequency_hz"],
                        trace_record["amplitude_dbm"],
                        trace_record["metrics"],
                    )
                    files["uts_trace_png"] = str(path)

                if config.save_upo_raw_npy:
                    path = raw_dir / "upo_ch3_raw.npy"
                    np.save(path, upo_record["raw_codes"])
                    files["upo_raw_npy"] = str(path)
                if config.save_upo_npz:
                    path = raw_dir / "upo_ch3_waveform.npz"
                    np.savez(
                        path,
                        raw_code=upo_record["raw_codes"],
                        voltage_v=upo_record["voltage_v"].astype(np.float32),
                        time_s=upo_record["time_s"],
                        carrier_frequency_hz=np.array(
                            [config.carrier_frequency_hz], dtype=np.float64
                        ),
                        load_ohm=np.array(
                            [config.calculation_load_ohm], dtype=np.float64
                        ),
                    )
                    files["upo_npz"] = str(path)
                if config.save_upo_preview_csv:
                    path = raw_dir / "upo_ch3_preview.csv"
                    save_upo_preview_csv(
                        path,
                        upo_record["time_s"],
                        upo_record["voltage_v"],
                        upo_record["raw_codes"],
                        20000,
                    )
                    files["upo_preview_csv"] = str(path)

                if config.save_summary_csv:
                    path = calibration_dir / "three_instrument_cw_calibration_summary.csv"
                    _save_summary_csv(path, _to_builtin(summary))
                    files["summary_csv"] = str(path)
                if config.save_summary_png:
                    path = figure_dir / "three_instrument_cw_calibration_summary.png"
                    _save_summary_plot(path, summary)
                    files["summary_png"] = str(path)
            except Exception as error:
                warnings.append(f"保存三仪器CW联合验证结果文件失败：{error}")
                logger.write(
                    "保存三仪器CW联合验证结果文件失败",
                    level="ERROR",
                    actual=str(error),
                    message=traceback.format_exc().replace("\n", " | "),
                )
                exit_code = 1

        overall_success = (
            measurement_completed
            and final_vxg_rf_off_success
            and uts_restore_success
            and upo_restore_success
            and exit_code not in {130}
            and not str(metadata.get("error", ""))
        )
        if overall_success:
            metadata["status"] = "success"
            exit_code = 0
            logger.write(
                "三仪器CW联合验证三仪器CW幅度交叉校准与安全收尾成功",
                level="OK",
                actual=(
                    f"UTS={summary.get('analyzer_power_dbm', float('nan')):.3f} dBm，"
                    f"UPO={summary.get('scope_power_dbm', float('nan')):.3f} dBm"
                ),
                message="VXG RF已关闭，UTS3036A和UPO2104HD设置已恢复。",
            )
        elif metadata["status"] == "running":
            metadata["status"] = "failed"
            if not metadata["error"]:
                metadata["error"] = (
                    "测量、RF关闭或仪器状态恢复未全部成功"
                )

        metadata["measurement_completed"] = measurement_completed
        metadata["final_vxg_rf_off_success"] = final_vxg_rf_off_success
        metadata["uts_restore_success"] = uts_restore_success
        metadata["upo_restore_success"] = upo_restore_success
        metadata["files"] = files
        metadata["warnings"] = warnings
        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")

        if config.save_metadata:
            try:
                _save_yaml(metadata_path, _to_builtin(metadata))
                logger.write(
                    "保存三仪器CW联合验证元数据",
                    level="OK",
                    actual=str(metadata_path),
                )
            except Exception as error:
                logger.write(
                    "保存三仪器CW联合验证元数据失败",
                    level="ERROR",
                    actual=str(error),
                )
                if exit_code == 0:
                    exit_code = 1

        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
