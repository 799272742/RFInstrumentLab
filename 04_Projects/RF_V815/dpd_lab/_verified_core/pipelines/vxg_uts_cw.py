# -*- coding: utf-8 -*-
"""Step04：Keysight M9484C VXG与UNI-T UTS3036A低功率CW联合验证。

正式入口：
    python steps/02_joint_debug/step04_vxg_uts_cw.py

固定链路：
    VXG→黑色2.4 mm同轴线→粉色细同轴线→S0；S0-A→UTS3036A，S0-B→UPO2104HD CH3（50 Ω）。

依次验证低功率CW点，并在成功、失败或中断时强制关闭VXG RF。功率放大器必须断开。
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
    get_keysight_m9484c_vxg_safe_cw_config,
    get_keysight_m9484c_vxg_uni_t_uts3036a_cw_output_validation_config,
    get_project_safety_config,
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
class KeysightM9484CVXGUniTUts3036ACWOutputValidationConfig:
    """VXG与UTS联合CW验证经过类型转换和安全合并后的运行时配置。"""

    vxg_resource: str
    vxg_visa_backend: str
    vxg_timeout_ms: int
    vxg_expected_model: str
    vxg_expected_serial_number: str
    vxg_rf_channel: int

    uts_resource: str
    uts_visa_backend: str
    uts_timeout_ms: int
    uts_expected_model: str

    carrier_frequency_hz: float
    power_points_dbm: tuple[float, ...]
    settle_time_s: float
    enable_rf_output: bool
    physical_connection_confirmed: bool
    termination_confirmed: bool
    hard_limit_dbm: float
    require_rf_off_at_start: bool
    require_rf_off_at_exit: bool
    require_error_queue_clear: bool

    expected_path_loss_db: float
    maximum_abs_power_error_db: float
    fail_on_power_error: bool

    spectrum: UniTUts3036ACarrierSpectrumTraceConfig
    save_trace_raw_text: bool
    save_summary_csv: bool
    save_summary_png: bool
    save_metadata: bool
    error_query_vxg: str
    error_query_uts3036a: str
    maximum_error_reads: int
    notes: str


def load_vxg_uts_cw_config(
) -> KeysightM9484CVXGUniTUts3036ACWOutputValidationConfig:
    """读取两台仪器、VXG与UTS联合CW验证和项目安全YAML，合并成一个不可变配置。"""
    vxg = get_keysight_m9484c_vxg_instrument_config()
    uts = get_uni_t_uts3036a_instrument_config()
    workflow_config = get_keysight_m9484c_vxg_uni_t_uts3036a_cw_output_validation_config()
    safety = get_project_safety_config()["low_power"]

    spectrum = UniTUts3036ACarrierSpectrumTraceConfig(
        center_frequency_hz=float(workflow_config["spectrum_center_frequency_hz"]),
        span_hz=float(workflow_config["spectrum_span_hz"]),
        rbw_hz=float(workflow_config["spectrum_rbw_hz"]),
        vbw_mode=str(workflow_config["spectrum_vbw_mode"]).upper(),
        vbw_hz=None,
        reference_level_dbm=float(workflow_config["spectrum_reference_level_dbm"]),
        input_attenuation_mode=str(
            workflow_config["spectrum_input_attenuation_mode"]
        ).upper(),
        input_attenuation_db=float(
            workflow_config["spectrum_input_attenuation_db"]
        ),
        preamplifier_enabled=bool(
            workflow_config["spectrum_preamplifier_enabled"]
        ),
        sweep_points=int(workflow_config["spectrum_sweep_points"]),
        trace_name=str(workflow_config["spectrum_trace_name"]).upper(),
        trace_type=str(workflow_config["spectrum_trace_type"]).upper(),
        single_sweep=True,
        restore_instrument_settings=bool(
            workflow_config["restore_uts3036a_settings"]
        ),
        resume_continuous_sweep_after_capture=True,
        transfer_format="ASCII",
        error_query=str(workflow_config["error_query_uts3036a"]),
        maximum_error_reads=int(workflow_config["maximum_error_reads"]),
        save_csv=bool(workflow_config["save_trace_csv"]),
        save_png=bool(workflow_config["save_trace_png"]),
        save_metadata=bool(workflow_config["save_metadata"]),
        marker_search_half_span_hz=float(
            workflow_config["spectrum_marker_search_half_span_hz"]
        ),
        notes=str(workflow_config.get("notes", "")),
    )

    return KeysightM9484CVXGUniTUts3036ACWOutputValidationConfig(
        vxg_resource=str(vxg["resource"]),
        vxg_visa_backend=str(vxg["visa_backend"]),
        vxg_timeout_ms=int(vxg["timeout_ms"]),
        vxg_expected_model=str(vxg["expected_idn_contains"]),
        vxg_expected_serial_number=str(vxg.get("serial_number", "")),
        vxg_rf_channel=int(workflow_config["vxg_rf_channel"]),
        uts_resource=str(uts["resource"]),
        uts_visa_backend=str(uts["visa_backend"]),
        uts_timeout_ms=int(uts["timeout_ms"]),
        uts_expected_model=str(uts["expected_idn_contains"]),
        carrier_frequency_hz=float(workflow_config["carrier_frequency_hz"]),
        power_points_dbm=tuple(float(v) for v in workflow_config["power_points_dbm"]),
        settle_time_s=float(workflow_config["settle_time_s"]),
        enable_rf_output=bool(workflow_config["enable_rf_output"]),
        physical_connection_confirmed=bool(
            workflow_config["physical_connection_confirmed"]
        ),
        termination_confirmed=bool(workflow_config["termination_confirmed"]),
        hard_limit_dbm=float(safety["keysight_m9484c_vxg_hard_limit_dbm"]),
        require_rf_off_at_start=bool(safety["require_rf_off_at_start"]),
        require_rf_off_at_exit=bool(safety["require_rf_off_at_exit"]),
        require_error_queue_clear=bool(safety["require_error_queue_clear"]),
        expected_path_loss_db=float(workflow_config["expected_path_loss_db"]),
        maximum_abs_power_error_db=float(workflow_config["maximum_abs_power_error_db"]),
        fail_on_power_error=bool(workflow_config["fail_on_power_error"]),
        spectrum=spectrum,
        save_trace_raw_text=bool(workflow_config["save_trace_raw_text"]),
        save_summary_csv=bool(workflow_config["save_summary_csv"]),
        save_summary_png=bool(workflow_config["save_summary_png"]),
        save_metadata=bool(workflow_config["save_metadata"]),
        error_query_vxg=str(workflow_config["error_query_vxg"]),
        error_query_uts3036a=str(workflow_config["error_query_uts3036a"]),
        maximum_error_reads=int(workflow_config["maximum_error_reads"]),
        notes=str(workflow_config.get("notes", "")),
    )


def validate_vxg_uts_cw_config(
    config: KeysightM9484CVXGUniTUts3036ACWOutputValidationConfig,
) -> None:
    """在打开VISA前完成所有可以离线判断的安全检查。"""
    if not config.vxg_resource or not config.uts_resource:
        raise ValueError("Keysight M9484C VXG或UNI-T UTS3036A资源为空")
    if config.vxg_rf_channel < 1:
        raise ValueError("Keysight M9484C VXG RF通道必须从1开始")
    if config.carrier_frequency_hz <= 0:
        raise ValueError("载波频率必须大于0 Hz")
    if not config.power_points_dbm:
        raise ValueError("VXG与UTS联合CW验证至少需要一个功率点")
    if any(not math.isfinite(value) for value in config.power_points_dbm):
        raise ValueError("功率点中存在非有限数值")
    if max(config.power_points_dbm) > config.hard_limit_dbm:
        raise RuntimeError(
            "VXG与UTS联合CW验证最大功率超过项目低功率硬上限："
            f"{max(config.power_points_dbm)} dBm > {config.hard_limit_dbm} dBm"
        )
    if config.settle_time_s < 0:
        raise ValueError("RF稳定等待时间不能为负数")
    if config.maximum_abs_power_error_db <= 0:
        raise ValueError("允许功率误差必须大于0 dB")
    if not config.enable_rf_output:
        raise RuntimeError(
            "VXG与UTS联合CW验证实际RF输出默认关闭。完成VXG RF OUT 1到UTS3036A "
            "RF INPUT接线后，请按教程人工启用enable_rf_output。"
        )
    if not config.physical_connection_confirmed:
        raise RuntimeError(
            "VXG与UTS联合CW验证请求打开RF，但physical_connection_confirmed仍为false。"
            "请先确认VXG RF OUT 1已经连接UTS3036A RF INPUT。"
        )
    if not config.termination_confirmed:
        raise RuntimeError(
            "VXG与UTS联合CW验证请求打开RF，但本工作流配置中的"
            "termination_confirmed仍为false。"
        )


def calculate_keysight_m9484c_vxg_uni_t_uts3036a_power_metrics(
    requested_power_dbm: float,
    actual_vxg_power_dbm: float,
    measured_peak_dbm: float,
    expected_path_loss_db: float,
) -> dict[str, float]:
    """计算设定值、VXG回读值和频谱仪实测值之间的误差。"""
    expected_at_analyzer_dbm = actual_vxg_power_dbm - expected_path_loss_db
    return {
        "requested_power_dbm": float(requested_power_dbm),
        "actual_vxg_power_dbm": float(actual_vxg_power_dbm),
        "measured_peak_dbm": float(measured_peak_dbm),
        "expected_path_loss_db": float(expected_path_loss_db),
        "expected_at_analyzer_dbm": float(expected_at_analyzer_dbm),
        "vxg_set_readback_error_db": float(
            actual_vxg_power_dbm - requested_power_dbm
        ),
        "measured_minus_vxg_readback_db": float(
            measured_peak_dbm - actual_vxg_power_dbm
        ),
        "measurement_error_after_path_loss_db": float(
            measured_peak_dbm - expected_at_analyzer_dbm
        ),
    }


def _set_keysight_m9484c_vxg_power(
    instrument: Any,
    rf_channel: int,
    requested_power_dbm: float,
    logger: RunLogger,
) -> float:
    """在RF关闭状态下设置一个功率点并立即回读。"""
    command = (
        f":SOURce:RF{rf_channel}:POWer {requested_power_dbm:.6f} DBM"
    )
    instrument.write(command)
    actual = float(
        instrument.query(f":SOURce:RF{rf_channel}:POWer?").strip()
    )
    logger.write(
        "设置Keysight M9484C VXG验证功率点",
        level="OK",
        command=command,
        requested=f"{requested_power_dbm:.3f} dBm",
        actual=f"{actual:.3f} dBm",
        message=f"回读误差={actual - requested_power_dbm:.6f} dB",
    )
    return actual


def _save_summary_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    """保存各功率点联合验证结果，使用Excel兼容的UTF-8 BOM。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "power_index",
        "requested_power_dbm",
        "actual_vxg_power_dbm",
        "measured_peak_frequency_hz",
        "carrier_frequency_error_hz",
        "measured_peak_dbm",
        "expected_path_loss_db",
        "expected_at_analyzer_dbm",
        "vxg_set_readback_error_db",
        "measured_minus_vxg_readback_db",
        "measurement_error_after_path_loss_db",
        "power_error_within_limit",
        "sweep_elapsed_s",
        "trace_points",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows({name: row.get(name, "") for name in fieldnames} for row in rows)


def _save_summary_plot(path: Path, rows: list[dict[str, Any]]) -> None:
    """仪器会话关闭后再绘制设定功率与实测功率对比图。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    requested = np.asarray(
        [row["requested_power_dbm"] for row in rows], dtype=np.float64
    )
    measured = np.asarray(
        [row["measured_peak_dbm"] for row in rows], dtype=np.float64
    )

    plt.rcParams["font.family"] = ["Times New Roman", "Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axis = plt.subplots(figsize=(7.5, 5.0))
    axis.plot(requested, requested, linestyle="--", label="Ideal")
    axis.plot(requested, measured, marker="o", label="Measured by UTS3036A")
    axis.set_xlabel("Keysight M9484C VXG Requested Power [dBm]")
    axis.set_ylabel("UNI-T UTS3036A Measured Peak [dBm]")
    axis.set_title("M9484C VXG CW Output Validation")
    axis.grid(True, alpha=0.3)
    axis.legend()
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)


def main() -> int:
    """执行VXG与UTS联合CW验证低功率CW真实输出与频谱仪联合验证。"""
    config = load_vxg_uts_cw_config()
    validate_vxg_uts_cw_config(config)

    # 结果根目录已经包含Step04和任务名，不再在子目录中重复完整仪器名，
    # 以避免Windows路径超过传统MAX_PATH限制。
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    result_name = "vxg_uts_cw"
    raw_dir = get_named_result_dir("raw") / result_name / run_id
    figure_dir = get_named_result_dir("figures") / result_name / run_id
    log_dir = get_named_result_dir("logs") / result_name / run_id
    metadata_path = (
        get_named_result_dir("metadata") / result_name / f"{run_id}.yaml"
    )
    logger = RunLogger(log_dir, result_name)

    vxg_rm = None
    vxg_instrument = None
    uts_rm = None
    uts_instrument = None
    uts_original_state: Optional[dict[str, str]] = None
    vxg_rf_channel_count = 1
    trace_records: list[dict[str, Any]] = []
    summary_rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    exit_code = 1
    measurement_completed = False
    final_vxg_rf_off_success = False
    uts_restore_success = not config.spectrum.restore_instrument_settings
    session_close_success = True

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": "Step04_VXG_UTS_CW_Multi_Power_Validation",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "config": asdict(config),
        "vxg_identity": {},
        "uts_identity": {},
        "uts_original_state": {},
        "uts_actual_settings": {},
        "measurements": [],
        "files": {},
        "warnings": warnings,
        "error": "",
        "measurement_completed": False,
        "final_vxg_rf_off_success": False,
        "instrument_restore_success": False,
        "session_close_success": False,
    }

    logger.write(
        "程序启动",
        message=(
            f"VXG={config.vxg_resource}，UTS3036A={config.uts_resource}，"
            f"频率={config.carrier_frequency_hz:.3f} Hz，"
            f"功率点={config.power_points_dbm}，RF允许={config.enable_rf_output}"
        ),
    )

    try:
        # 安全顺序：先连接射频源，并把第一项写操作固定为关闭RF。
        # 即使后续频谱仪连接失败，也能确保借用的VXG不遗留输出。
        vxg_rm, vxg_instrument = open_visa_resource(
            config.vxg_resource,
            config.vxg_visa_backend,
            config.vxg_timeout_ms,
        )
        logger.write("打开Keysight M9484C VXG VISA资源", level="OK")

        set_keysight_m9484c_vxg_channel_rf_output(
            vxg_instrument, config.vxg_rf_channel, False, logger
        )

        vxg_capabilities = query_keysight_m9484c_vxg_capabilities(
            vxg_instrument, logger
        )
        metadata["vxg_identity"] = vxg_capabilities
        vxg_rf_channel_count = int(vxg_capabilities["rf_channel_count"])
        vxg_idn = str(vxg_capabilities["idn"])
        if config.vxg_expected_model.upper() not in vxg_idn.upper():
            raise RuntimeError(f"连接对象不是预期M9484C：{vxg_idn}")
        if config.vxg_expected_serial_number and (
            config.vxg_expected_serial_number.upper() not in vxg_idn.upper()
        ):
            raise RuntimeError(
                "Keysight M9484C VXG序列号不一致："
                f"预期{config.vxg_expected_serial_number}，实际{vxg_idn}"
            )
        if config.vxg_rf_channel > vxg_rf_channel_count:
            raise RuntimeError(
                f"请求RF通道{config.vxg_rf_channel}，"
                f"真机只有{vxg_rf_channel_count}个RF通道"
            )

        force_keysight_m9484c_vxg_all_physical_channels_off(
            vxg_instrument, vxg_rf_channel_count, logger
        )
        if vxg_rf_channel_count > 1:
            set_keysight_m9484c_vxg_all_rf_outputs(
                vxg_instrument, False, logger
            )

        # 复用已经真机通过的VXG安全CW连续波配置逻辑，仅替换本步骤频率和首个功率点。
        vxg_base = load_keysight_m9484c_vxg_runtime_config()
        vxg_cw_config = replace(
            vxg_base,
            rf_channel=config.vxg_rf_channel,
            frequency_hz=config.carrier_frequency_hz,
            safe_start_power_dbm=config.power_points_dbm[0],
            enable_rf_output=False,
            termination_confirmed=config.termination_confirmed,
        )
        metadata["vxg_configured_state"] = (
            configure_keysight_m9484c_vxg_safe_cw(
                vxg_instrument,
                vxg_cw_config,
                vxg_rf_channel_count,
                logger,
            )
        )

        # 射频源已经明确处于OFF状态后，再连接和配置频谱仪。
        uts_rm, uts_instrument = open_visa_resource(
            config.uts_resource,
            config.uts_visa_backend,
            config.uts_timeout_ms,
        )
        logger.write("打开UNI-T UTS3036A VISA资源", level="OK")

        uts_idn = query_uni_t_uts3036a_text(uts_instrument, "*IDN?")
        uts_match = uni_t_uts3036a_model_matches(
            uts_idn, config.uts_expected_model
        )
        metadata["uts_identity"] = {
            "idn": uts_idn,
            "model_match": uts_match,
        }
        logger.write(
            "查询UNI-T UTS3036A仪器身份",
            level="OK" if uts_match else "ERROR",
            command="*IDN?",
            requested=config.uts_expected_model,
            actual=uts_idn,
        )
        if not uts_match:
            raise RuntimeError(f"连接对象不是预期UTS3036A：{uts_idn}")

        historical_uts_errors, historical_uts_state = (
            drain_uni_t_uts3036a_error_queue(
                uts_instrument,
                config.error_query_uts3036a,
                config.maximum_error_reads,
            )
        )
        logger.write(
            "检查UNI-T UTS3036A历史错误队列",
            level="WARNING" if historical_uts_errors else "OK",
            actual=str(historical_uts_errors or historical_uts_state),
        )

        uts_original_state = capture_uni_t_uts3036a_original_state(
            uts_instrument
        )
        metadata["uts_original_state"] = uts_original_state
        logger.write(
            "读取UNI-T UTS3036A原始关键设置",
            level="OK",
            actual=str(uts_original_state),
        )

        actual_uts_settings = configure_uni_t_uts3036a_spectrum(
            uts_instrument, config.spectrum
        )
        metadata["uts_actual_settings"] = actual_uts_settings
        logger.write(
            "配置UNI-T UTS3036A载波精细频谱参数",
            level="OK",
            actual=str(actual_uts_settings),
        )

        for index, requested_power_dbm in enumerate(
            config.power_points_dbm, start=1
        ):
            set_keysight_m9484c_vxg_channel_rf_output(
                vxg_instrument, config.vxg_rf_channel, False, logger
            )
            actual_vxg_power_dbm = _set_keysight_m9484c_vxg_power(
                vxg_instrument,
                config.vxg_rf_channel,
                requested_power_dbm,
                logger,
            )
            opc = vxg_instrument.query("*OPC?").strip()
            if opc != "1":
                raise RuntimeError(f"Keysight M9484C VXG *OPC?异常：{opc}")

            try:
                if vxg_rf_channel_count > 1:
                    set_keysight_m9484c_vxg_all_rf_outputs(
                        vxg_instrument, True, logger
                    )
                set_keysight_m9484c_vxg_channel_rf_output(
                    vxg_instrument, config.vxg_rf_channel, True, logger
                )
                logger.write(
                    f"保持第{index}/{len(config.power_points_dbm)}个低功率点",
                    level="OK",
                    requested=f"{requested_power_dbm:.3f} dBm",
                    actual=f"等待{config.settle_time_s:.3f} s后扫频",
                )
                time.sleep(config.settle_time_s)

                sweep_opc, sweep_elapsed_s = (
                    perform_uni_t_uts3036a_single_sweep(uts_instrument)
                )
                if sweep_opc != "1":
                    raise RuntimeError(
                        f"UNI-T UTS3036A第{index}次扫频OPC异常：{sweep_opc}"
                    )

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
                amplitude_dbm = parse_uni_t_uts3036a_ascii_trace(
                    trace_response
                )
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
                power_metrics = (
                    calculate_keysight_m9484c_vxg_uni_t_uts3036a_power_metrics(
                        requested_power_dbm,
                        actual_vxg_power_dbm,
                        trace_metrics["carrier_peak_amplitude_dbm"],
                        config.expected_path_loss_db,
                    )
                )
                power_error = power_metrics[
                    "measurement_error_after_path_loss_db"
                ]
                within_limit = (
                    abs(power_error) <= config.maximum_abs_power_error_db
                )

                row: dict[str, Any] = {
                    "power_index": index,
                    **power_metrics,
                    "measured_peak_frequency_hz": trace_metrics[
                        "carrier_peak_frequency_hz"
                    ],
                    "carrier_frequency_error_hz": trace_metrics[
                        "carrier_frequency_error_hz"
                    ],
                    "power_error_within_limit": within_limit,
                    "sweep_elapsed_s": sweep_elapsed_s,
                    "trace_points": trace_metrics["trace_points"],
                }
                summary_rows.append(row)
                trace_records.append(
                    {
                        "index": index,
                        "requested_power_dbm": requested_power_dbm,
                        "frequency_hz": frequency_hz,
                        "amplitude_dbm": amplitude_dbm,
                        "trace_response": trace_response,
                        "metrics": trace_metrics,
                    }
                )

                logger.write(
                    f"完成第{index}/{len(config.power_points_dbm)}个CW功率点",
                    level="OK" if within_limit else "WARNING",
                    requested=f"{requested_power_dbm:.3f} dBm",
                    actual=(
                        f"峰值={trace_metrics['carrier_peak_frequency_hz']:.3f} Hz，"
                        f"{trace_metrics['carrier_peak_amplitude_dbm']:.3f} dBm"
                    ),
                    message=(
                        f"校正后功率误差={power_error:.3f} dB，"
                        f"扫频耗时={sweep_elapsed_s:.3f} s"
                    ),
                )

                if config.fail_on_power_error and not within_limit:
                    raise RuntimeError(
                        f"第{index}个功率点误差超限：{power_error:.3f} dB"
                    )
            finally:
                # 每个功率点完成或失败后都立即关闭RF，缩短连续发射时间。
                set_keysight_m9484c_vxg_channel_rf_output(
                    vxg_instrument, config.vxg_rf_channel, False, logger
                )
                if vxg_rf_channel_count > 1:
                    set_keysight_m9484c_vxg_all_rf_outputs(
                        vxg_instrument, False, logger
                    )

        vxg_errors = read_keysight_m9484c_vxg_error_queue(
            vxg_instrument,
            config.error_query_vxg,
            logger,
            max_reads=config.maximum_error_reads,
        )
        metadata["vxg_error_queue"] = vxg_errors

        uts_errors, uts_error_state = drain_uni_t_uts3036a_error_queue(
            uts_instrument,
            config.error_query_uts3036a,
            config.maximum_error_reads,
        )
        metadata["uts_final_errors"] = uts_errors
        metadata["uts_final_error_state"] = uts_error_state
        if config.require_error_queue_clear and uts_errors:
            raise RuntimeError(f"UNI-T UTS3036A错误队列非空：{uts_errors}")
        logger.write(
            "检查UNI-T UTS3036A最终错误队列",
            level="WARNING" if uts_errors else "OK",
            actual=str(uts_errors or uts_error_state),
        )

        metadata["measurements"] = summary_rows
        measurement_completed = True
        metadata["measurement_completed"] = True
        logger.write(
            "VXG与UTS联合CW验证核心测量完成，进入安全收尾",
            level="OK",
            actual=f"完成{len(summary_rows)}个功率点",
            message="只有VXG最终RF关闭、UTS3036A设置恢复和会话关闭完成后，才判定整体成功。",
        )

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        logger.write("用户中断VXG与UTS联合CW验证", level="WARNING")
        exit_code = 130
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            "VXG与UTS联合CW验证低功率CW联合验证失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1
    finally:
        # 第一优先级：关闭VXG RF。此时先不关闭任何VISA ResourceManager，
        # 因为两个@py ResourceManager可能共享后端状态；提前关闭其中一个，
        # 可能使另一台仪器的会话失效，V5真机曾因此出现InvalidSession。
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
                final_vxg_rf_off_success = False
                metadata["final_vxg_rf_state"] = "off_failed"
                warnings.append(f"最终关闭VXG RF失败：{error}")
                logger.write(
                    "最终关闭Keysight M9484C VXG RF失败",
                    level="ERROR",
                    actual=str(error),
                )
        else:
            # 未建立VXG会话时，程序不可能通过脚本打开RF。
            final_vxg_rf_off_success = True
            metadata["final_vxg_rf_state"] = "not_opened_by_program"

        # 第二优先级：在任何仪器会话和ResourceManager关闭之前，
        # 恢复UNI-T UTS3036A原始设置。
        if config.spectrum.restore_instrument_settings:
            if uts_instrument is not None and uts_original_state is not None:
                restore_warnings = restore_uni_t_uts3036a_original_state(
                    uts_instrument, uts_original_state
                )
                warnings.extend(restore_warnings)
                uts_restore_success = not restore_warnings
                logger.write(
                    "恢复UNI-T UTS3036A原始关键设置",
                    level="WARNING" if restore_warnings else "OK",
                    actual=str(restore_warnings or "完成"),
                )
            elif measurement_completed:
                uts_restore_success = False
                warnings.append("核心测量完成，但缺少可用UTS3036A会话或原始状态，无法恢复")
                logger.write(
                    "恢复UNI-T UTS3036A原始关键设置",
                    level="ERROR",
                    actual="缺少可用会话或原始状态",
                )
        else:
            uts_restore_success = True
            logger.write(
                "跳过UNI-T UTS3036A原始设置恢复",
                level="OK",
                actual="配置明确禁用恢复",
            )

        # 第三优先级：先关闭两台仪器会话，再关闭两个ResourceManager。
        # 这样不会让某个ResourceManager的关闭动作提前使另一台仪器会话失效。
        if uts_instrument is not None:
            try:
                uts_instrument.close()
                logger.write("关闭UNI-T UTS3036A会话", level="OK")
            except Exception as error:
                session_close_success = False
                warnings.append(f"关闭UTS3036A会话失败：{error}")
                logger.write(
                    "关闭UNI-T UTS3036A会话失败",
                    level="WARNING",
                    actual=str(error),
                )

        if vxg_instrument is not None:
            try:
                vxg_instrument.close()
                logger.write("关闭Keysight M9484C VXG会话", level="OK")
            except Exception as error:
                session_close_success = False
                warnings.append(f"关闭VXG会话失败：{error}")
                logger.write(
                    "关闭Keysight M9484C VXG会话失败",
                    level="WARNING",
                    actual=str(error),
                )

        if uts_rm is not None:
            try:
                uts_rm.close()
                logger.write("关闭UTS3036A VISA资源管理器", level="OK")
            except Exception as error:
                session_close_success = False
                warnings.append(f"关闭UTS3036A资源管理器失败：{error}")
                logger.write(
                    "关闭UTS3036A VISA资源管理器失败",
                    level="WARNING",
                    actual=str(error),
                )

        if vxg_rm is not None:
            try:
                vxg_rm.close()
                logger.write("关闭VXG VISA资源管理器", level="OK")
            except Exception as error:
                session_close_success = False
                warnings.append(f"关闭VXG资源管理器失败：{error}")
                logger.write(
                    "关闭VXG VISA资源管理器失败",
                    level="WARNING",
                    actual=str(error),
                )

        metadata["final_vxg_rf_off_success"] = final_vxg_rf_off_success
        metadata["instrument_restore_success"] = uts_restore_success
        metadata["session_close_success"] = session_close_success

        # 核心测量完成后，只有RF关闭与频谱仪恢复均成功才标记整体success。
        # 恢复失败时使用非零退出码2，避免自动化流程把“测量完成但收尾失败”误判为完全成功。
        if measurement_completed:
            if final_vxg_rf_off_success and uts_restore_success:
                metadata["status"] = (
                    "success" if session_close_success else "success_with_close_warning"
                )
                exit_code = 0
                logger.write(
                    "VXG与UTS联合CW验证低功率CW联合验证与安全收尾成功",
                    level="OK" if session_close_success else "WARNING",
                    actual=f"完成{len(summary_rows)}个功率点",
                    message=(
                        "VXG RF已关闭，UTS3036A设置已恢复。"
                        + ("" if session_close_success else "存在会话关闭警告，详见元数据。")
                    ),
                )
            else:
                metadata["status"] = "completed_with_cleanup_failure"
                exit_code = 2
                logger.write(
                    "VXG与UTS联合CW验证核心测量完成，但安全收尾不完整",
                    level="ERROR",
                    actual=(
                        f"RF关闭成功={final_vxg_rf_off_success}，"
                        f"UTS3036A恢复成功={uts_restore_success}"
                    ),
                )

        # 所有VISA会话关闭后再保存图像，保持与已验证示波器修复一致的导入顺序。
        raw_dir.mkdir(parents=True, exist_ok=True)
        figure_dir.mkdir(parents=True, exist_ok=True)
        files: dict[str, Any] = {}
        for record in trace_records:
            index = int(record["index"])
            power_text = f"{record['requested_power_dbm']:+.0f}dBm".replace(
                "+", "p"
            ).replace("-", "m")
            stem = f"power_{index:02d}_{power_text}"

            if config.save_trace_raw_text:
                raw_path = raw_dir / f"{stem}_trace_raw.txt"
                raw_path.write_text(
                    str(record["trace_response"]), encoding="utf-8"
                )
                files[f"{stem}_raw"] = str(raw_path)
            if config.spectrum.save_csv:
                csv_path = raw_dir / f"{stem}_trace.csv"
                save_uni_t_uts3036a_trace_csv(
                    csv_path,
                    record["frequency_hz"],
                    record["amplitude_dbm"],
                )
                files[f"{stem}_csv"] = str(csv_path)
            if config.spectrum.save_png:
                png_path = figure_dir / f"{stem}_trace.png"
                save_uni_t_uts3036a_trace_plot(
                    png_path,
                    record["frequency_hz"],
                    record["amplitude_dbm"],
                    record["metrics"],
                )
                files[f"{stem}_png"] = str(png_path)

        if summary_rows and config.save_summary_csv:
            summary_csv = raw_dir / "cw_output_validation_summary.csv"
            _save_summary_csv(summary_csv, summary_rows)
            files["summary_csv"] = str(summary_csv)
        if summary_rows and config.save_summary_png:
            summary_png = figure_dir / "cw_output_validation_summary.png"
            _save_summary_plot(summary_png, summary_rows)
            files["summary_png"] = str(summary_png)

        metadata["measurements"] = summary_rows
        metadata["files"] = files
        metadata["warnings"] = warnings
        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        metadata["exit_code"] = exit_code
        if config.save_metadata:
            _save_yaml(metadata_path, metadata)
            logger.write("保存VXG与UTS联合CW验证元数据", level="OK", actual=str(metadata_path))
        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
