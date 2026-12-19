# -*- coding: utf-8 -*-
"""I/Q时间轴校准：VXG参考I/Q与UTS3036A复频谱I/Q连续周期精细对齐和数据质量验证。

UTS3036A采用I/Q记录扫描真机验证的自动配置和数据路径：
    自动进入IQ复频谱 -> Span=2 MHz -> RBW=10 kHz -> IF=AUTO
    -> :FETCh:SPECtrum1? -> :FETCh:SPECtrum0?

本步仍为-25 dBm无功放验证；连续优化周期点数、分数时延和频偏，运行结束后人工按UTS实体Esc返回本地。
"""
from __future__ import annotations
import os

import csv
import sys
import time
import traceback
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dpd_lab._verified_core.common.config import (
    get_keysight_m9484c_vxg_instrument_config,
    get_periodic_iq_alignment_config,
    get_project_safety_config,
    get_uni_t_uts3036a_instrument_config,
)
from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource
from dpd_lab._verified_core.instruments.vxg_iq import (
    KeysightM9484CVXGIQRuntimeConfig,
    capture_keysight_m9484c_vxg_iq_signal_state,
    configure_keysight_m9484c_vxg_uploaded_waveform_off,
    delete_keysight_m9484c_vxg_project_waveform,
    restore_keysight_m9484c_vxg_iq_signal_state,
    upload_keysight_m9484c_vxg_ascii_waveform,
)
from dpd_lab._verified_core.instruments.vxg_cw import (
    read_keysight_m9484c_vxg_error_queue,
    set_keysight_m9484c_vxg_channel_rf_output,
)
from dpd_lab._verified_core.instruments.uts_iq import (
    UniTUts3036AIQSpectrumConfig,
    parse_uni_t_uts3036a_spectrum0,
    parse_uni_t_uts3036a_spectrum1,
    temporary_visa_timeout,
)
from dpd_lab._verified_core.instruments.uts_iq_scan import (
    UniTUts3036AIQSpectrumAutomaticConfig,
    apply_uni_t_uts3036a_iq_spectrum_scan_point,
    configure_uni_t_uts3036a_iq_spectrum_automatic_baseline,
    drain_uni_t_uts3036a_scan_errors,
    query_uni_t_uts3036a_iq_spectrum_scan_state,
    validate_uni_t_uts3036a_automatic_state,
)
from dpd_lab._verified_core.processing.iq_scan_model import IQRecordScanPoint
from dpd_lab._verified_core.processing.periodic_tools import (
    align_periodic_iq_capture,
    alignment_summary,
    build_periodic_iq_ascii_iq_payload,
    calculate_periodic_iq_reference_metrics,
    evaluate_periodic_iq_quality,
    generate_periodic_iq,
    save_periodic_iq_reference_files,
    summarize_periodic_iq_repetitions,
)


def classify_periodic_iq_activation_state(section: dict[str, Any]) -> str:
    names = (
        "allow_nonvolatile_upload",
        "enable_rf_output",
        "physical_connection_confirmed",
        "splitter_outputs_terminated_confirmed",
        "power_amplifier_disconnected_confirmed",
        "uts_iq_option_active_confirmed",
        "uts_network_checked",
        "manual_escape_after_run_confirmed",
    )
    flags = tuple(bool(section.get(name)) for name in names)
    if flags == (False,) * len(flags):
        return "safe_default"
    if flags == (True,) * len(flags):
        return "confirmed_low_power"
    raise RuntimeError(
        "I/Q对齐八项安全确认必须全部为false或全部为true：" + "、".join(names)
    )


def _save_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)


def _save_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        return
    fields: list[str] = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _build_vxg_runtime(section: dict[str, Any]) -> KeysightM9484CVXGIQRuntimeConfig:
    instrument = get_keysight_m9484c_vxg_instrument_config()
    hard_limit = float(
        get_project_safety_config()["low_power"]["keysight_m9484c_vxg_hard_limit_dbm"]
    )
    return KeysightM9484CVXGIQRuntimeConfig(
        resource=str(instrument["resource"]),
        visa_backend=str(instrument["visa_backend"]),
        timeout_ms=int(instrument["timeout_ms"]),
        expected_model=str(instrument["expected_idn_contains"]),
        expected_serial_number=str(instrument["serial_number"]),
        rf_channel=1,
        signal_group=1,
        signal_index=1,
        waveform_basename=str(section["waveform_basename"]),
        waveform_msus=str(section["waveform_msus"]).upper(),
        sample_rate_sps=float(section["waveform_sample_rate_sps"]),
        baseband_tone_hz=0.0,
        duration_s=float(section["upload_sample_count"]) / float(section["waveform_sample_rate_sps"]),
        amplitude_peak=float(section["waveform_amplitude_peak"]),
        initial_phase_rad=0.0,
        csv_decimal_places=int(section["csv_decimal_places"]),
        minimum_samples_project=1024,
        require_multiple_of_samples=8,
        waveform_extension_method="REPEAT",
        allow_nonvolatile_upload=bool(section["allow_nonvolatile_upload"]),
        delete_existing_same_name_before_upload=bool(section["delete_existing_same_name_before_upload"]),
        keep_uploaded_file_after_run=not bool(section["delete_project_waveform_after_run"]),
        select_waveform_after_upload=True,
        set_waveform_header_sample_rate=bool(section["set_waveform_header_sample_rate"]),
        set_waveform_header_rms=bool(section["set_waveform_header_rms"]),
        center_frequency_hz=float(section["carrier_frequency_hz"]),
        output_power_dbm=float(section["output_power_dbm"]),
        enable_rf_output=bool(section["enable_rf_output"]),
        physical_connection_confirmed=bool(section["physical_connection_confirmed"]),
        trigger_type="CONTINUOUS",
        continuous_mode="FREE",
        delete_project_waveform_after_run=bool(section["delete_project_waveform_after_run"]),
        restore_vxg_signal_state_after_run=bool(section["restore_vxg_signal_state"]),
        save_local_csv=True,
        save_local_npz=True,
        save_local_png=False,
        error_query_vxg=str(section["error_query_vxg"]),
        maximum_error_reads=int(section["maximum_error_reads"]),
        hard_limit_dbm=hard_limit,
        termination_confirmed=bool(section["splitter_outputs_terminated_confirmed"]),
    )


def _uts_capture_config(section: dict[str, Any]) -> UniTUts3036AIQSpectrumConfig:
    return UniTUts3036AIQSpectrumConfig(
        info_query=str(section["uts_info_query"]),
        iq_query=str(section["uts_iq_query"]),
        acquisition_timeout_ms=int(section["uts_acquisition_timeout_ms"]),
        minimum_iq_points=int(section["minimum_uts_iq_points"]),
        minimum_finite_pair_fraction=float(section["minimum_finite_pair_fraction"]),
        minimum_rms_v=float(section["minimum_iq_rms_v"]),
        maximum_abs_component_v=float(section["maximum_abs_iq_component_v"]),
        require_exact_value_count=bool(section["require_exact_iq_value_count"]),
        require_complex_flag=bool(section["require_complex_flag"]),
    )



def _build_uts_automatic_config(section: dict[str, Any]) -> UniTUts3036AIQSpectrumAutomaticConfig:
    return UniTUts3036AIQSpectrumAutomaticConfig(
        center_frequency_hz=float(section["uts_center_frequency_hz"]),
        attenuation_auto=bool(section["uts_attenuation_auto"]),
        attenuation_db=int(section["uts_attenuation_db"]),
        preamplifier_enabled=bool(section["uts_preamplifier_enabled"]),
        average_enabled=bool(section["uts_average_enabled"]),
        trigger_source=str(section["uts_trigger_source"]),
        transfer_format=str(section["uts_transfer_format"]),
        fft_window=str(section["uts_fft_window"]),
        final_continuous_state=bool(section["uts_final_continuous_state"]),
        control_timeout_ms=int(section["uts_control_timeout_ms"]),
        error_query=str(section["uts_error_query"]),
        maximum_error_reads=int(section["uts_maximum_error_reads"]),
    )


def _make_uts_log_callback(logger: RunLogger, stage: str):
    def callback(operation: str, command: str, response: str, level: str) -> None:
        logger.write(
            f"{stage}/{operation}",
            level=level,
            command=command,
            actual=response,
        )
    return callback


def _has_nonzero_scpi_error(errors: list[str]) -> bool:
    for value in errors:
        text = str(value).strip()
        if text and not text.startswith("+0") and not text.startswith("0,"):
            return True
    return False


def _normalize_on_off(value: str) -> bool:
    text = str(value).strip().upper()
    if text in {"1", "ON"}:
        return True
    if text in {"0", "OFF"}:
        return False
    raise ValueError(f"无法解析ON/OFF回读：{value}")


def _validate_recommended_iq_capture_recommended_state(state: dict[str, str], section: dict[str, Any]) -> None:
    validate_uni_t_uts3036a_automatic_state(
        state,
        expected_model=str(section["uts_expected_model"]),
        expected_serial_number=str(section["uts_expected_serial_number"]),
        expected_firmware=str(section["uts_expected_firmware"]),
        expected_center_frequency_hz=float(section["uts_center_frequency_hz"]),
        center_tolerance_hz=float(section["uts_center_frequency_tolerance_hz"]),
    )
    span = float(state["spectrum_span_hz"])
    rbw = float(state["spectrum_rbw_hz"])
    if abs(span - float(section["uts_span_hz"])) > float(section["uts_span_tolerance_hz"]):
        raise RuntimeError(f"UTS Span回读不符：{span} Hz")
    if abs(rbw - float(section["uts_rbw_hz"])) > float(section["uts_rbw_tolerance_hz"]):
        raise RuntimeError(f"UTS RBW回读不符：{rbw} Hz")
    if _normalize_on_off(state["if_path_auto"]) != bool(section["uts_if_path_auto"]):
        raise RuntimeError(f"UTS IFPath AUTO回读不符：{state['if_path_auto']}")
    if _normalize_on_off(state["continuous_state"]) != bool(section["uts_final_continuous_state"]):
        raise RuntimeError(f"UTS连续测量状态回读不符：{state['continuous_state']}")
    transfer = str(state["transfer_format"]).strip().upper()
    if not transfer.startswith("ASC"):
        raise RuntimeError(f"UTS传输格式不是ASCII/ASC8：{transfer}")


def _validate_recommended_iq_capture_capture_geometry(info: Any, section: dict[str, Any]) -> float:
    expected_points = int(section["expected_uts_iq_points"])
    allowed_points = int(section["allowed_uts_iq_point_deviation"])
    if abs(int(info.time_iq_points) - expected_points) > allowed_points:
        raise RuntimeError(
            f"UTS复数点数偏离I/Q记录扫描实测基准：{info.time_iq_points}，期望{expected_points}"
        )
    expected_fs = float(section["expected_uts_sample_rate_sps"])
    if abs(float(info.sample_rate_sps) - expected_fs) > float(section["maximum_uts_sample_rate_deviation_sps"]):
        raise RuntimeError(
            f"UTS采样率偏离I/Q记录扫描实测基准：{info.sample_rate_sps:.6f} S/s"
        )
    duration_us = float(info.time_iq_points * info.time_step_s * 1e6)
    if abs(duration_us - float(section["expected_uts_record_duration_us"])) > float(section["maximum_uts_record_duration_deviation_us"]):
        raise RuntimeError(
            f"UTS记录窗偏离I/Q记录扫描实测基准：{duration_us:.6f} us"
        )
    return duration_us

def _enable_vxg_iq_output(instrument: Any, config: KeysightM9484CVXGIQRuntimeConfig, logger: RunLogger) -> None:
    prefix = config.group_signal_prefix
    instrument.write(f":SOURce:RF{config.rf_channel}:FREQuency:MODE CW")
    instrument.write(f":SOURce:RF{config.rf_channel}:POWer:MODE FIXed")
    instrument.write(f":SOURce:RF{config.rf_channel}:FREQuency {config.center_frequency_hz:.12g}")
    instrument.write(f":SOURce:RF{config.rf_channel}:POWer {config.output_power_dbm:.12g}")
    instrument.write(f":SOURce:RF{config.rf_channel}:OUTPut:MODulation ON")
    instrument.write(f":SOURce:RF{config.rf_channel}:DM:STATe ON")
    instrument.write(f"{prefix} ON")
    if instrument.query("*OPC?").strip() != "1":
        raise RuntimeError("VXG开启I/Q Signal时*OPC?异常")
    signal_state = str(instrument.query(f"{prefix}?")).strip().upper()
    if signal_state not in {"1", "ON"}:
        raise RuntimeError(f"VXG Signal未开启：{signal_state}")
    set_keysight_m9484c_vxg_channel_rf_output(instrument, config.rf_channel, True, logger)


def _force_vxg_rf_off(instrument: Any, config: KeysightM9484CVXGIQRuntimeConfig, section: dict[str, Any], logger: RunLogger) -> bool:
    retries = int(section["vxg_rf_off_retries"])
    delay_s = float(section["vxg_rf_off_retry_delay_s"])
    for attempt in range(1, retries + 1):
        try:
            set_keysight_m9484c_vxg_channel_rf_output(instrument, config.rf_channel, False, logger)
            instrument.write(f"{config.group_signal_prefix} OFF")
            instrument.write(f":SOURce:RF{config.rf_channel}:OUTPut:MODulation OFF")
            instrument.write(f":SOURce:RF{config.rf_channel}:DM:STATe OFF")
            instrument.write(f":SOURce:RF{config.rf_channel}:PULM:STATe OFF")
            actual = str(instrument.query(f":SOURce:RF{config.rf_channel}:OUTPut?")).strip().upper()
            if actual in {"0", "OFF"}:
                logger.write("确认VXG RF已关闭", level="OK", actual=actual)
                return True
        except Exception as error:
            logger.write(
                "I/Q时间轴校准关闭VXG RF重试",
                level="WARNING",
                requested=f"attempt={attempt}/{retries}",
                actual=f"{type(error).__name__}: {error}",
            )
        time.sleep(delay_s)
    return False


def _save_capture_files(
    directory: Path,
    capture_index: int,
    info_response: str,
    iq_response: str,
    info: Any,
    iq: np.ndarray,
    section: dict[str, Any],
) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"capture_{capture_index:02d}"
    files: dict[str, str] = {}
    if bool(section["save_each_raw_response"]):
        info_path = directory / f"{stem}_spectrum1_raw.txt"
        iq_path = directory / f"{stem}_spectrum0_raw.txt"
        info_path.write_text(info_response, encoding="utf-8")
        iq_path.write_text(iq_response, encoding="utf-8")
        files["info_raw"] = str(info_path)
        files["iq_raw"] = str(iq_path)
    if bool(section["save_each_measured_csv"]):
        path = directory / f"{stem}_measured_iq.csv"
        time_s = info.time_start_s + np.arange(iq.size) * info.time_step_s
        np.savetxt(
            path,
            np.column_stack((time_s, iq.real, iq.imag, np.abs(iq))),
            delimiter=",", header="time_s,i_v,q_v,magnitude_v", comments="", fmt="%.12e",
        )
        files["measured_csv"] = str(path)
    if bool(section["save_each_measured_npz"]):
        path = directory / f"{stem}_measured_iq.npz"
        np.savez_compressed(
            path,
            complex_iq=iq,
            i=iq.real,
            q=iq.imag,
            time_start_s=info.time_start_s,
            time_step_s=info.time_step_s,
            sample_rate_sps=info.sample_rate_sps,
        )
        files["measured_npz"] = str(path)
    return files


def _save_alignment_files(directory: Path, capture_index: int, result: Any, section: dict[str, Any]) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"capture_{capture_index:02d}"
    files: dict[str, str] = {}
    if bool(section["save_each_aligned_npz"]):
        path = directory / f"{stem}_aligned_iq.npz"
        np.savez_compressed(
            path,
            reference_aligned=result.reference_aligned,
            measured_corrected=result.measured_corrected,
            fitted_output=result.fitted_output,
            error=result.error,
        )
        files["aligned_npz"] = str(path)
    if bool(section["save_each_alignment_csv"]):
        path = directory / f"{stem}_aligned_iq.csv"
        np.savetxt(
            path,
            np.column_stack((
                np.arange(result.measured_corrected.size),
                result.reference_aligned.real,
                result.reference_aligned.imag,
                result.measured_corrected.real,
                result.measured_corrected.imag,
                result.fitted_output.real,
                result.fitted_output.imag,
                np.abs(result.error),
            )),
            delimiter=",",
            header="index,reference_i,reference_q,measured_i,measured_q,fitted_i,fitted_q,error_magnitude",
            comments="", fmt="%.12e",
        )
        files["aligned_csv"] = str(path)
    return files


def _save_alignment_plots(jobs: list[tuple[Path, Any]]) -> None:
    if not jobs:
        return
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    # 中文优先使用微软雅黑；英文和数字由Times New Roman/DejaVu Sans回退。
    # 不打包字体文件，只使用操作系统已安装字体。
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei",
        "SimHei",
        "Arial Unicode MS",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False

    for directory, result in jobs:
        directory.mkdir(parents=True, exist_ok=True)
        count = min(300, result.measured_corrected.size)
        x = np.arange(count)

        fig, ax = plt.subplots(figsize=(10, 5))
        ax.plot(x, result.fitted_output[:count].real, label="Reference fitted I")
        ax.plot(x, result.measured_corrected[:count].real, label="Measured corrected I")
        ax.set_xlabel("Sample"); ax.set_ylabel("Amplitude [V]")
        ax.set_title("I/Q对齐 I-Component Alignment"); ax.grid(True, alpha=0.3); ax.legend()
        fig.tight_layout(); fig.savefig(directory / "alignment_i_overlay.png", dpi=180); plt.close(fig)

        fig, ax = plt.subplots(figsize=(10, 5))
        ax.plot(x, result.fitted_output[:count].imag, label="Reference fitted Q")
        ax.plot(x, result.measured_corrected[:count].imag, label="Measured corrected Q")
        ax.set_xlabel("Sample"); ax.set_ylabel("Amplitude [V]")
        ax.set_title("I/Q对齐 Q-Component Alignment"); ax.grid(True, alpha=0.3); ax.legend()
        fig.tight_layout(); fig.savefig(directory / "alignment_q_overlay.png", dpi=180); plt.close(fig)

        fig, ax = plt.subplots(figsize=(6, 6))
        ax.scatter(result.fitted_output.real, result.fitted_output.imag, s=10, label="Reference fitted")
        ax.scatter(result.measured_corrected.real, result.measured_corrected.imag, s=10, label="Measured corrected")
        ax.set_xlabel("I [V]"); ax.set_ylabel("Q [V]")
        ax.set_title("I/Q对齐 Complex-I/Q Comparison"); ax.grid(True, alpha=0.3); ax.legend()
        fig.tight_layout(); fig.savefig(directory / "alignment_complex_plane.png", dpi=180); plt.close(fig)

        fig, ax = plt.subplots(figsize=(10, 5))
        ax.plot(np.abs(result.error))
        ax.set_xlabel("Sample"); ax.set_ylabel("Error magnitude [V]")
        ax.set_title("I/Q对齐 Alignment Error Magnitude"); ax.grid(True, alpha=0.3)
        fig.tight_layout(); fig.savefig(directory / "alignment_error_magnitude.png", dpi=180); plt.close(fig)


def build_recommended_iq_capture_recommended_scan_point(section: dict[str, Any]) -> IQRecordScanPoint:
    """根据I/Q记录扫描真机推荐参数构造I/Q时间轴校准扫描点。

    index是IQRecordScanPoint的必填字段；集中构造可避免硬件路径遗漏参数。
    """
    return IQRecordScanPoint(
        index=1,
        name="recommended_iq_capture_span_2m_rbw_10k_auto",
        span_hz=float(section["uts_span_hz"]),
        rbw_hz=float(section["uts_rbw_hz"]),
        if_path_auto=bool(section["uts_if_path_auto"]),
        if_path=str(section["uts_if_path_manual_value"]),
        is_baseline=False,
    )


def main() -> int:
    section = get_periodic_iq_alignment_config()
    activation = classify_periodic_iq_activation_state(section)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_periodic_iq_alignment")
    raw_dir = get_named_result_dir("raw") / "periodic_iq_alignment" / run_id
    processed_dir = get_named_result_dir("processed") / "periodic_iq_alignment" / run_id
    figure_dir = get_named_result_dir("figures") / "periodic_iq_alignment" / run_id
    log_dir = get_named_result_dir("logs") / "periodic_iq_alignment" / run_id
    metadata_path = get_named_result_dir("metadata") / "periodic_iq_alignment" / f"{run_id}.yaml"
    logger = RunLogger(log_dir, "periodic_iq_alignment")

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": "Periodic_IQ_Timebase_Calibration",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "activation": activation,
        "status": "running",
        "config": section,
        "files": {},
        "captures": [],
        "warnings": [],
        "uts_configuration_mode": "automatic_iq_record_recommended",
    }
    exit_code = 1
    vxg_rm = vxg = uts_rm = uts = None
    vxg_original: dict[str, str] | None = None
    waveform_uploaded = False
    vxg_rf_may_have_been_enabled = False
    plot_jobs: list[tuple[Path, Any]] = []

    try:
        logger.write("I/Q对齐配置验证通过", level="OK", actual=f"activation={activation}")
        if activation == "safe_default":
            metadata["status"] = "safe_default_no_hardware_run"
            metadata["message"] = "八项安全确认均为false，未连接仪器、未上传波形、未开启RF"
            logger.write("I/Q对齐保持安全默认状态", level="OK", actual=metadata["message"])
            exit_code = 0
            return exit_code

        waveform = generate_periodic_iq(
            sample_rate_sps=float(section["waveform_sample_rate_sps"]),
            fundamental_sample_count=int(section["fundamental_sample_count"]),
            upload_sample_count=int(section["upload_sample_count"]),
            occupied_half_bandwidth_hz=float(section["occupied_half_bandwidth_hz"]),
            amplitude_peak=float(section["waveform_amplitude_peak"]),
            random_seed=int(section["waveform_random_seed"]),
        )
        reference_metrics = calculate_periodic_iq_reference_metrics(waveform)
        metadata["reference_metrics"] = reference_metrics
        if bool(section["save_reference_files"]):
            metadata["files"].update(save_periodic_iq_reference_files(raw_dir / "reference", waveform))
        payload = build_periodic_iq_ascii_iq_payload(waveform, int(section["csv_decimal_places"]))

        uts_instrument = get_uni_t_uts3036a_instrument_config()
        uts_rm, uts = open_visa_resource(
            str(uts_instrument["resource"]),
            str(uts_instrument["visa_backend"]),
            int(uts_instrument["timeout_ms"]),
        )
        uts_auto = _build_uts_automatic_config(section)
        metadata["uts_stale_errors_before_setup"] = drain_uni_t_uts3036a_scan_errors(
            uts, uts_auto
        )
        configure_uni_t_uts3036a_iq_spectrum_automatic_baseline(
            uts,
            uts_auto,
            log_callback=_make_uts_log_callback(logger, "uts_recommended_iq_capture_baseline"),
            mode_switch_wait_s=float(section["uts_mode_switch_wait_s"]),
        )
        recommended_point = build_recommended_iq_capture_recommended_scan_point(section)
        state = apply_uni_t_uts3036a_iq_spectrum_scan_point(
            uts,
            recommended_point,
            uts_auto,
            log_callback=_make_uts_log_callback(logger, "uts_recommended_iq_capture_recommended"),
        )
        _validate_recommended_iq_capture_recommended_state(state, section)
        setup_errors = drain_uni_t_uts3036a_scan_errors(uts, uts_auto)
        metadata["uts_errors_after_automatic_setup"] = setup_errors
        if _has_nonzero_scpi_error(setup_errors):
            raise RuntimeError(
                "UTS3036A I/Q时间轴校准自动配置产生SCPI错误：" + " | ".join(setup_errors)
            )
        metadata["uts_automatic_state"] = state
        logger.write(
            "UTS3036A I/Q记录扫描推荐配置已自动复现",
            level="OK",
            actual=(
                f"fc={state['center_frequency_hz']}，Span={state['spectrum_span_hz']}，"
                f"RBW={state['spectrum_rbw_hz']}，IF_auto={state['if_path_auto']}"
            ),
        )

        vxg_config = _build_vxg_runtime(section)
        vxg_rm, vxg = open_visa_resource(
            vxg_config.resource, vxg_config.visa_backend, vxg_config.timeout_ms
        )
        set_keysight_m9484c_vxg_channel_rf_output(vxg, vxg_config.rf_channel, False, logger)
        vxg_original = capture_keysight_m9484c_vxg_iq_signal_state(vxg, vxg_config)
        metadata["vxg_original_state"] = vxg_original
        metadata["vxg_upload"] = upload_keysight_m9484c_vxg_ascii_waveform(
            vxg, vxg_config, payload, logger
        )
        waveform_uploaded = True
        metadata["vxg_selected"] = configure_keysight_m9484c_vxg_uploaded_waveform_off(
            vxg, vxg_config, logger
        )
        vxg_rf_may_have_been_enabled = True
        _enable_vxg_iq_output(vxg, vxg_config, logger)
        logger.write(
            "I/Q时间轴校准 VXG低功率周期I/Q已开启",
            level="OK",
            actual=(
                f"fc={section['carrier_frequency_hz']} Hz，P={section['output_power_dbm']} dBm，"
                f"period={reference_metrics['fundamental_period_us']:.3f} us"
            ),
        )
        time.sleep(float(section["settle_time_s"]))

        capture_config = _uts_capture_config(section)
        rows: list[dict[str, Any]] = []
        repetitions = int(section["capture_repetitions"])
        for index in range(1, repetitions + 1):
            capture_dir = raw_dir / f"capture_{index:02d}"
            with temporary_visa_timeout(uts, capture_config.acquisition_timeout_ms):
                info_response = str(uts.query(capture_config.info_query))
                iq_response = str(uts.query(capture_config.iq_query))
            # 原始响应在任何解析前保存。
            if bool(section["save_each_raw_response"]):
                capture_dir.mkdir(parents=True, exist_ok=True)
                (capture_dir / "spectrum1_raw.txt").write_text(info_response, encoding="utf-8")
                (capture_dir / "spectrum0_raw.txt").write_text(iq_response, encoding="utf-8")

            info = parse_uni_t_uts3036a_spectrum1(info_response, capture_config)
            record_duration_us = _validate_recommended_iq_capture_capture_geometry(info, section)
            captured_periods = (info.time_iq_points * info.time_step_s) / waveform.fundamental_period_s
            if captured_periods < float(section["minimum_fundamental_periods_in_capture"]):
                raise RuntimeError(
                    f"UTS单帧仅覆盖{captured_periods:.3f}个基本周期，少于"
                    f"{section['minimum_fundamental_periods_in_capture']}；请调整复频谱记录窗或基本周期"
                )
            measured_iq, finite_fraction, magnitude_rms, magnitude_peak = parse_uni_t_uts3036a_spectrum0(
                iq_response, info, capture_config
            )
            files = _save_capture_files(
                capture_dir, index, info_response, iq_response, info, measured_iq, section
            )
            result = align_periodic_iq_capture(
                waveform,
                measured_iq,
                info.sample_rate_sps,
                remove_reference_dc=bool(section["remove_reference_dc"]),
                remove_measured_dc=bool(section["remove_measured_dc"]),
                evaluate_conjugated_iq=bool(section["evaluate_conjugated_iq"]),
                maximum_sample_rate_error_ppm=float(section["maximum_sample_rate_error_ppm_for_search"]),
                minimum_periods_for_clock_refinement=int(section["minimum_periods_for_clock_refinement"]),
                maximum_frequency_offset_hz=float(section["maximum_frequency_offset_hz_for_search"]),
                optimizer_max_iterations=int(section["continuous_optimizer_max_iterations"]),
                optimizer_tolerance=float(section["continuous_optimizer_tolerance"]),
                optimizer_start_count=int(section["continuous_optimizer_start_count"]),
            )
            summary = alignment_summary(result)
            quality = evaluate_periodic_iq_quality(
                summary,
                minimum_normalized_correlation=float(section["minimum_normalized_correlation"]),
                maximum_nmse_db=float(section["maximum_nmse_db"]),
                maximum_evm_percent=float(section["maximum_evm_percent"]),
                maximum_abs_sample_rate_error_ppm=float(section["maximum_abs_sample_rate_error_ppm"]),
                maximum_abs_frequency_offset_hz=float(section["maximum_abs_frequency_offset_hz"]),
            )
            row = {
                "repetition": index,
                "uts_time_iq_points": info.time_iq_points,
                "uts_time_step_s": info.time_step_s,
                "uts_sample_rate_sps": info.sample_rate_sps,
                "uts_record_duration_us": record_duration_us,
                "captured_fundamental_periods": captured_periods,
                "finite_pair_fraction": finite_fraction,
                "measured_magnitude_rms_v": magnitude_rms,
                "measured_magnitude_peak_v": magnitude_peak,
                **summary,
                **{key: value for key, value in quality.items() if key != "thresholds"},
            }
            rows.append(row)
            files.update(_save_alignment_files(processed_dir / f"capture_{index:02d}", index, result, section))
            metadata["captures"].append({"summary": row, "files": files})
            if bool(section["save_each_alignment_png"]):
                plot_jobs.append((figure_dir / f"capture_{index:02d}", result))
            logger.write(
                "完成I/Q时间轴校准复数I/Q采集与对齐",
                level="OK" if quality["quality_ok"] else "WARNING",
                actual=(
                    f"{index}/{repetitions}，N={info.time_iq_points}，Fs={info.sample_rate_sps:.3f} S/s，"
                    f"corr={summary['normalized_correlation']:.5f}，NMSE={summary['nmse_db']:.3f} dB，"
                    f"EVM={summary['evm_percent']:.3f}%"
                ),
            )
            if index < repetitions:
                time.sleep(float(section["repetition_interval_s"]))

        repetition_summary = summarize_periodic_iq_repetitions(rows)
        sample_rate_stable = (
            repetition_summary["reported_sample_rate_peak_to_peak_sps"]
            <= float(section["maximum_reported_sample_rate_peak_to_peak_sps"])
        )
        gain_stable = (
            repetition_summary["gain_magnitude_peak_to_peak_relative"]
            <= float(section["maximum_gain_magnitude_peak_to_peak_relative"])
        )
        estimated_period_stable = (
            repetition_summary["estimated_period_points_peak_to_peak"]
            <= float(section["maximum_estimated_period_points_peak_to_peak"])
        )
        record_durations = np.asarray(
            [float(row["uts_record_duration_us"]) for row in rows], dtype=np.float64
        )
        record_duration_peak_to_peak_us = float(np.ptp(record_durations))
        record_duration_stable = (
            record_duration_peak_to_peak_us
            <= float(section["maximum_record_duration_peak_to_peak_us"])
        )
        overall_quality_ok = bool(
            (repetition_summary["all_repetitions_quality_ok"] or not bool(section["require_all_repetitions_quality_ok"]))
            and (repetition_summary["orientation_consistent"] or not bool(section["require_orientation_consistent"]))
            and sample_rate_stable
            and record_duration_stable
            and gain_stable
            and estimated_period_stable
        )
        active_step = os.environ.get("DPD_LAB_ACTIVE_STEP", "").strip().lower()
        next_step_when_passed = {
            "step02": "UTS3036A单机时间轴验证通过；继续Step02其他任务或进入Step03 UPO2104HD单机回归。",
            "step08": "保持无功放固定链路，进入Step09无功放直连基线。",
        }.get(active_step, "保持无功放条件，固化当前I/Q时间轴校准结果。")
        final_summary = {
            "overall_quality_ok": overall_quality_ok,
            "reported_sample_rate_stable": sample_rate_stable,
            "record_duration_stable": record_duration_stable,
            "record_duration_peak_to_peak_us": record_duration_peak_to_peak_us,
            "gain_magnitude_stable": gain_stable,
            "estimated_period_points_stable": estimated_period_stable,
            **repetition_summary,
            "interpretation": (
                "无共同硬件触发时，循环时延和绝对复相位不作为跨记录稳定性指标；"
                "本步验证数据出口、采样率、相关性、NMSE、EVM、频偏和增益幅度。"
            ),
            "next_step_when_passed": next_step_when_passed,
            "next_step_when_failed": "不加入功放；检查参考周期、UTS复频谱状态、量程和对齐门槛。",
        }
        metadata["summary"] = final_summary
        if bool(section["save_summary_csv"]):
            path = processed_dir / "periodic_iq_alignment_repetitions.csv"
            _save_rows(path, rows)
            metadata["files"]["repetitions_csv"] = str(path)
        if bool(section["save_summary_yaml"]):
            path = processed_dir / "periodic_iq_alignment_quality_report.yaml"
            _save_yaml(path, {"reference": reference_metrics, "repetitions": rows, "summary": final_summary})
            metadata["files"]["quality_report_yaml"] = str(path)

        if overall_quality_ok:
            metadata["status"] = "success"
            exit_code = 0
            logger.write("I/Q时间轴校准连续周期精细对齐与数据质量验证通过", level="OK", actual=str(final_summary))
        else:
            metadata["status"] = "quality_failed"
            exit_code = 2
            logger.write("I/Q时间轴校准采集完成但质量门槛未全部通过", level="WARNING", actual=str(final_summary))

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        exit_code = 130
        logger.write("用户中断I/Q时间轴校准", level="WARNING")
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        metadata["traceback"] = traceback.format_exc()
        exit_code = 1
        logger.write(
            "I/Q时间轴校准失败", level="ERROR", actual=metadata["error"],
            message=metadata["traceback"].replace("\n", " | "),
        )
    finally:
        cleanup_warnings: list[str] = []
        rf_off_confirmed = not vxg_rf_may_have_been_enabled
        if vxg is not None:
            rf_off_confirmed = _force_vxg_rf_off(vxg, _build_vxg_runtime(section), section, logger)
            if not rf_off_confirmed:
                cleanup_warnings.append("无法通过SCPI确认VXG RF为OFF，请立即人工关闭RF Output")
            try:
                if vxg_original is not None and bool(section["restore_vxg_signal_state"]):
                    cleanup_warnings.extend(
                        restore_keysight_m9484c_vxg_iq_signal_state(
                            vxg, _build_vxg_runtime(section), vxg_original
                        )
                    )
            except Exception as error:
                cleanup_warnings.append(f"恢复VXG原始状态失败：{type(error).__name__}: {error}")
            try:
                if waveform_uploaded and bool(section["delete_project_waveform_after_run"]):
                    deleted = delete_keysight_m9484c_vxg_project_waveform(
                        vxg, _build_vxg_runtime(section), logger
                    )
                    metadata["vxg_waveform_deleted"] = bool(deleted)
                    if not deleted:
                        cleanup_warnings.append("未能删除I/Q时间轴校准项目波形")
            except Exception as error:
                cleanup_warnings.append(f"删除I/Q时间轴校准波形失败：{type(error).__name__}: {error}")
            # 恢复状态和删除波形后再次强制关闭并回读，最终状态以本次复核为准。
            final_off = _force_vxg_rf_off(vxg, _build_vxg_runtime(section), section, logger)
            rf_off_confirmed = bool(rf_off_confirmed and final_off)
            try:
                metadata["vxg_error_queue"] = read_keysight_m9484c_vxg_error_queue(
                    vxg, str(section["error_query_vxg"]), logger,
                    max_reads=int(section["maximum_error_reads"]),
                )
            except Exception as error:
                cleanup_warnings.append(f"读取VXG错误队列失败：{type(error).__name__}: {error}")
        metadata["vxg_rf_off_confirmed"] = rf_off_confirmed
        if uts is not None:
            try:
                uts_auto_final = _build_uts_automatic_config(section)
                metadata["uts_error_queue_final"] = drain_uni_t_uts3036a_scan_errors(
                    uts, uts_auto_final
                )
                if _has_nonzero_scpi_error(metadata["uts_error_queue_final"]):
                    cleanup_warnings.append(
                        "UTS3036A结束时存在非零SCPI错误："
                        + " | ".join(metadata["uts_error_queue_final"])
                    )
            except Exception as error:
                cleanup_warnings.append(
                    f"读取UTS3036A结束错误队列失败：{type(error).__name__}: {error}"
                )

        # 先完成全部VXG安全清理，再关闭任一ResourceManager。
        for obj, label in ((uts, "UTS会话"), (vxg, "VXG会话"), (uts_rm, "UTS资源管理器"), (vxg_rm, "VXG资源管理器")):
            if obj is not None:
                try:
                    obj.close()
                    logger.write(f"关闭{label}", level="OK")
                except Exception as error:
                    cleanup_warnings.append(f"关闭{label}失败：{type(error).__name__}: {error}")

        try:
            _save_alignment_plots(plot_jobs)
        except Exception as error:
            cleanup_warnings.append(f"生成I/Q时间轴校准图片失败：{type(error).__name__}: {error}")

        metadata["warnings"].extend(cleanup_warnings)
        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        if activation == "confirmed_low_power":
            deferred = os.environ.get("DPD_LAB_DEFER_UTS_LOCAL_RETURN", "0") == "1"
            logger.write(
                "UTS3036A本地模式恢复提示",
                level="INFO" if deferred else "WARNING",
                actual="主工作流结束后统一按一次Esc" if deferred else "请按频谱仪实体Esc键，并测试旋钮、数字键和触屏",
            )
        if vxg_rf_may_have_been_enabled and not rf_off_confirmed and activation == "confirmed_low_power":
            exit_code = 2
            logger.write("VXG RF未确认关闭", level="ERROR", actual="请立即人工关闭RF Output")
        if bool(section.get("save_metadata", True)):
            _save_yaml(metadata_path, metadata)
            logger.write("保存I/Q时间轴校准元数据", level="OK", actual=str(metadata_path))
        logger.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
