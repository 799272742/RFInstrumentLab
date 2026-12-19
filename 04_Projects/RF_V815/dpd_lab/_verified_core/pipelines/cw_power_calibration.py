# -*- coding: utf-8 -*-
"""CW功率校准：三仪器三功率点CW幅度校准。"""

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
    get_cw_power_calibration_config,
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
    set_keysight_m9484c_vxg_channel_rf_output,
)
from dpd_lab._verified_core.instruments.upo import (
    UnitUPO2104HDCaptureProfile,
    acquire_and_stop,
    capture_original_state as capture_upo_original_state,
    configure_capture as configure_upo_capture,
    configure_waveform_read as configure_upo_waveform_read,
    download_normal_waveform,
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
from dpd_lab._verified_core.pipelines.three_instrument_cw import (
    calculate_cross_calibration_metrics,
    calculate_validated_scope_metrics,
)


@dataclass(frozen=True)
class CWPowerCalibrationConfig:
    raw: dict[str, Any]
    power_points_dbm: tuple[float, ...]
    hard_limit_dbm: float
    vxg: dict[str, Any]
    uts: dict[str, Any]
    upo: dict[str, Any]
    spectrum: UniTUts3036ACarrierSpectrumTraceConfig
    upo_profile: UnitUPO2104HDCaptureProfile


CW_POWER_CALIBRATION_GROUP = "cw_power_calibration"


def save_cw_power_calibration_upo_preview_csv(
    path: Path,
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    raw_codes: np.ndarray,
    maximum_points: int,
) -> int:
    """保存CW功率校准示波器预览CSV，并保留原始码列。

    该薄封装用于固定参数顺序，避免工作流调用底层函数时遗漏raw_codes。
    """
    return save_upo_preview_csv(
        path,
        time_s,
        voltage_v,
        raw_codes,
        maximum_points,
    )


def classify_cw_power_calibration_activation_state(section: dict[str, Any]) -> str:
    flags = (
        bool(section.get("enable_rf_output")),
        bool(section.get("physical_connection_confirmed")),
        bool(section.get("splitter_outputs_terminated_confirmed")),
        bool(section.get("power_amplifier_disconnected_confirmed")),
    )
    if flags == (False, False, False, False):
        return "safe_default"
    if flags == (True, True, True, True):
        return "confirmed_low_power"
    raise RuntimeError(
        "CW功率校准四重安全确认必须全部为false或全部为true："
        "enable_rf_output、physical_connection_confirmed、"
        "splitter_outputs_terminated_confirmed、power_amplifier_disconnected_confirmed"
    )


def load_cw_power_calibration_config() -> CWPowerCalibrationConfig:
    section = dict(
        get_cw_power_calibration_config()
    )
    vxg = dict(get_keysight_m9484c_vxg_instrument_config())
    uts = dict(get_uni_t_uts3036a_instrument_config())
    upo = dict(get_uni_t_upo2104hd_instrument_config())
    hard_limit = float(
        get_project_safety_config()["low_power"]["keysight_m9484c_vxg_hard_limit_dbm"]
    )
    spectrum = UniTUts3036ACarrierSpectrumTraceConfig(
        center_frequency_hz=float(section["spectrum_center_frequency_hz"]),
        span_hz=float(section["spectrum_span_hz"]),
        rbw_hz=float(section["spectrum_rbw_hz"]),
        vbw_mode=str(section["spectrum_vbw_mode"]).upper(),
        vbw_hz=None,
        reference_level_dbm=float(section["spectrum_reference_level_dbm"]),
        input_attenuation_mode=str(section["spectrum_input_attenuation_mode"]).upper(),
        input_attenuation_db=float(section["spectrum_input_attenuation_db"]),
        preamplifier_enabled=bool(section["spectrum_preamplifier_enabled"]),
        sweep_points=int(section["spectrum_sweep_points"]),
        trace_name=str(section["spectrum_trace_name"]).upper(),
        trace_type=str(section["spectrum_trace_type"]).upper(),
        single_sweep=True,
        restore_instrument_settings=bool(section["restore_uts3036a_settings"]),
        resume_continuous_sweep_after_capture=True,
        transfer_format="ASCII",
        error_query=str(section["error_query_uts3036a"]),
        maximum_error_reads=int(section["maximum_error_reads"]),
        save_csv=bool(section["save_each_uts_trace_csv"]),
        save_png=bool(section["save_each_uts_trace_png"]),
        save_metadata=bool(section["save_metadata"]),
        marker_search_half_span_hz=float(section["spectrum_marker_search_half_span_hz"]),
        notes=str(section.get("network_notes", "")),
    )
    profile = UnitUPO2104HDCaptureProfile(
        name="cw_power_multi_point",
        step_label=str(section["step_label"]),
        channel=int(section["scope_channel"]),
        carrier_frequency_hz=float(section["carrier_frequency_hz"]),
        waveform_mode=str(section["scope_waveform_mode"]).upper(),
        memory_depth=str(section["scope_memory_depth"]).upper(),
        timebase_scale_s_per_div=float(section["scope_timebase_scale_s_per_div"]),
        require_exact_downloaded_points=False,
        save_full_csv=False,
        allow_scope_configuration_and_capture=bool(section["enable_rf_output"]),
        low_power_direct_vxg_chain_confirmed=bool(section["physical_connection_confirmed"]),
        power_amplifier_disconnected_confirmed=bool(section["power_amplifier_disconnected_confirmed"]),
        configure_input_load_ohm=int(section["scope_input_load_ohm"]),
        configure_coupling=str(section["scope_coupling"]).upper(),
        configure_probe_ratio=str(section["scope_probe_ratio"]).upper(),
        configure_bandwidth_limit=str(section["scope_bandwidth_limit"]).upper(),
        configure_vertical_scale_v_per_div=float(section["scope_vertical_scale_v_per_div"]),
        configure_vertical_offset_v=float(section["scope_vertical_offset_v"]),
        disable_other_analog_channels=bool(section["scope_disable_other_analog_channels"]),
        acquisition_type=str(section["scope_acquisition_type"]),
        acquisition_settle_s=float(section["scope_acquisition_settle_s"]),
        timebase_offset_s=float(section["scope_timebase_offset_s"]),
        chunk_points=25000,
        word_byte_order=str(section["scope_word_byte_order"]).lower(),
        restore_instrument_settings=bool(section["restore_upo2104hd_settings"]),
        resume_run_after_capture=bool(section["resume_upo2104hd_after_capture"]),
        save_screen_png=bool(section["save_each_upo_screen_png"]),
        save_raw_npy=False,
        save_npz=bool(section["save_each_upo_npz"]),
        save_preview_csv=bool(section["save_each_upo_preview_csv"]),
        save_png=False,
        preview_points=20000,
        fft_points=1048576,
        zoom_cycles=10,
        maximum_harmonic=5,
        minimum_effective_sample_rate_sps=0.0,
        minimum_raw_unique_count=int(section["scope_minimum_raw_unique_count"]),
        maximum_invalid_word_sentinel_fraction=float(
            section["scope_maximum_invalid_word_sentinel_fraction"]
        ),
        minimum_valid_peak_to_peak_v=float(
            section["scope_minimum_valid_peak_to_peak_v"]
        ),
        minimum_valid_ac_rms_v=float(section["scope_minimum_valid_ac_rms_v"]),
        maximum_frequency_error_hz=float(
            section["scope_maximum_frequency_error_hz"]
        ),
        validate_carrier_frequency=bool(
            section["scope_validate_carrier_frequency"]
        ),
        reset_normal_waveform_window=bool(
            section["scope_reset_normal_waveform_window"]
        ),
        metadata_fields={"formal_chain": "S0-B + CB → UPO2104HD CH3"},
    )
    return CWPowerCalibrationConfig(
        raw=section,
        power_points_dbm=tuple(float(value) for value in section["power_points_dbm"]),
        hard_limit_dbm=hard_limit,
        vxg=vxg,
        uts=uts,
        upo=upo,
        spectrum=spectrum,
        upo_profile=profile,
    )


def validate_cw_power_calibration_config(config: CWPowerCalibrationConfig) -> None:
    section = config.raw
    if classify_cw_power_calibration_activation_state(section) != "confirmed_low_power":
        raise RuntimeError(
            "CW功率校准默认不发射RF。确认正式三仪器链路、两个50 Ω终端和功放断开后，"
            "将四个安全确认全部改为true。"
        )
    if not config.power_points_dbm:
        raise ValueError("CW功率校准至少需要一个功率点")
    if len(set(config.power_points_dbm)) != len(config.power_points_dbm):
        raise ValueError("CW功率校准功率点不得重复")
    if max(config.power_points_dbm) > config.hard_limit_dbm:
        raise RuntimeError("CW功率校准功率点超过项目低功率硬上限")
    if int(section["scope_input_load_ohm"]) != 50:
        raise RuntimeError("CW功率校准 UPO2104HD CH3必须为50 Ω")
    if section["chain_ids"]["excitation_path_definition"] != "TX0 = C_TX1 + C_TX2":
        raise RuntimeError("CW功率校准 TX0线缆顺序错误")


def calculate_cw_power_calibration_aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if len(rows) < 2:
        raise ValueError("CW功率校准汇总至少需要2个功率点")
    requested = np.asarray([row["requested_vxg_power_dbm"] for row in rows], dtype=float)
    analyzer = np.asarray([row["analyzer_power_dbm"] for row in rows], dtype=float)
    scope = np.asarray([row["scope_power_dbm"] for row in rows], dtype=float)
    residual = np.asarray([row["scope_minus_expected_db"] for row in rows], dtype=float)
    analyzer_slope, analyzer_intercept = np.polyfit(requested, analyzer, 1)
    scope_slope, scope_intercept = np.polyfit(requested, scope, 1)
    return {
        "power_point_count": int(len(rows)),
        "corrected_error_mean_db": float(np.mean(residual)),
        "corrected_error_std_db": float(np.std(residual, ddof=1)),
        "corrected_error_min_db": float(np.min(residual)),
        "corrected_error_max_db": float(np.max(residual)),
        "corrected_error_peak_to_peak_db": float(np.ptp(residual)),
        "recommended_scope_additive_correction_db": float(-np.mean(residual)),
        "analyzer_linearity_slope": float(analyzer_slope),
        "analyzer_linearity_intercept_dbm": float(analyzer_intercept),
        "scope_linearity_slope": float(scope_slope),
        "scope_linearity_intercept_dbm": float(scope_intercept),
        "analyzer_increment_db": np.diff(analyzer).tolist(),
        "scope_increment_db": np.diff(scope).tolist(),
    }


def _save_rows_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _save_summary_plot(path: Path, rows: list[dict[str, Any]], aggregate: dict[str, Any]) -> None:
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    requested = [row["requested_vxg_power_dbm"] for row in rows]
    analyzer = [row["analyzer_power_dbm"] for row in rows]
    scope = [row["scope_power_dbm"] for row in rows]
    residual = [row["scope_minus_expected_db"] for row in rows]
    figure, axes = plt.subplots(2, 1, figsize=(8, 8))
    axes[0].plot(requested, analyzer, marker="o", label="UTS3036A")
    axes[0].plot(requested, scope, marker="s", label="UPO2104HD")
    axes[0].set_xlabel("VXG Power [dBm]")
    axes[0].set_ylabel("Measured Power [dBm]")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend()
    axes[1].plot(requested, residual, marker="o")
    axes[1].axhline(float(aggregate["corrected_error_mean_db"]), linestyle="--")
    axes[1].set_xlabel("VXG Power [dBm]")
    axes[1].set_ylabel("Branch-corrected Error [dB]")
    axes[1].grid(True, alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _power_tag(power_dbm: float) -> str:
    sign = "m" if power_dbm < 0 else "p"
    return f"{sign}{abs(power_dbm):05.1f}dBm".replace(".", "p")


def main() -> int:
    config = load_cw_power_calibration_config()
    validate_cw_power_calibration_config(config)
    section = config.raw
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_cw_power")
    raw_dir = get_named_result_dir("raw") / CW_POWER_CALIBRATION_GROUP / run_id
    figure_dir = get_named_result_dir("figures") / CW_POWER_CALIBRATION_GROUP / run_id
    log_dir = get_named_result_dir("logs") / CW_POWER_CALIBRATION_GROUP / run_id
    calibration_dir = get_named_result_dir("calibration") / CW_POWER_CALIBRATION_GROUP / run_id
    metadata_path = get_named_result_dir("metadata") / CW_POWER_CALIBRATION_GROUP / f"{run_id}.yaml"
    logger = RunLogger(log_dir, CW_POWER_CALIBRATION_GROUP)

    vxg_rm = uts_rm = upo_rm = None
    vxg = uts = upo = None
    uts_original: Optional[dict[str, Any]] = None
    upo_original: Optional[dict[str, Any]] = None
    rf_count = 1
    rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    files: dict[str, str] = {}
    status = "failed"
    error_text = ""
    exit_code = 1

    try:
        logger.write(
            "程序启动",
            message=(
                f"CW功率校准，功率点={config.power_points_dbm}；"
                "链路=VXG→C_TX1黑色2.4 mm线→C_TX2粉色线→S0，"
                "A口UTS3036A，B口UPO2104HD CH3，功放断开。"
            ),
        )
        vxg_rm, vxg = open_visa_resource(config.vxg["resource"], config.vxg["visa_backend"], int(config.vxg["timeout_ms"]))
        set_keysight_m9484c_vxg_channel_rf_output(vxg, int(section["vxg_rf_channel"]), False, logger)
        capabilities = query_keysight_m9484c_vxg_capabilities(vxg, logger)
        rf_count = int(capabilities["rf_channel_count"])
        runtime = replace(
            load_keysight_m9484c_vxg_runtime_config(),
            rf_channel=int(section["vxg_rf_channel"]),
            frequency_hz=float(section["carrier_frequency_hz"]),
            safe_start_power_dbm=min(config.power_points_dbm),
            enable_rf_output=False,
            termination_confirmed=True,
        )
        configure_keysight_m9484c_vxg_safe_cw(vxg, runtime, rf_count, logger)

        try:
            uts_rm, uts = open_visa_resource(config.uts["resource"], config.uts["visa_backend"], int(config.uts["timeout_ms"]))
        except Exception as error:
            raise RuntimeError("无法连接UTS3036A；请检查重启后子网掩码是否为0.0.0.0。") from error
        uts_idn = query_uni_t_uts3036a_text(uts, "*IDN?")
        if not uni_t_uts3036a_model_matches(uts_idn, str(config.uts["expected_idn_contains"])):
            raise RuntimeError(f"UTS3036A身份不匹配：{uts_idn}")

        upo_rm, upo = open_visa_resource(
            config.upo["resource"],
            config.upo["visa_backend"],
            max(int(config.upo.get("timeout_ms", 15000)), int(config.upo.get("transfer_timeout_ms", 180000))),
        )
        upo.timeout = int(config.upo.get("transfer_timeout_ms", 180000))
        upo.chunk_size = int(config.upo.get("visa_chunk_size_bytes", 4194304))
        upo_idn = query_upo_text(upo, "*IDN?")
        if not uni_t_upo2104hd_model_matches(upo_idn, list(config.upo.get("expected_idn_contains", []))):
            raise RuntimeError(f"UPO2104HD身份不匹配：{upo_idn}")

        drain_uni_t_uts3036a_error_queue(uts, str(section["error_query_uts3036a"]), int(section["maximum_error_reads"]))
        drain_upo_error_queue(upo, int(section["maximum_error_reads"]))
        uts_original = capture_uni_t_uts3036a_original_state(uts)
        upo_original = capture_upo_original_state(upo, config.upo_profile.channel)
        configure_uni_t_uts3036a_spectrum(uts, config.spectrum)
        actual_upo = configure_upo_capture(upo, config.upo_profile)
        if int(float(actual_upo["load_ohm"])) != 50:
            raise RuntimeError("UPO2104HD CH3未成功配置为50 Ω")

        for index, requested_power in enumerate(config.power_points_dbm, start=1):
            tag = _power_tag(requested_power)
            point_raw = raw_dir / tag
            point_fig = figure_dir / tag
            set_keysight_m9484c_vxg_channel_rf_output(vxg, int(section["vxg_rf_channel"]), False, logger)
            vxg.write(f":SOURce:RF{int(section['vxg_rf_channel'])}:POWer {requested_power:.6f} DBM")
            actual_power = float(vxg.query(f":SOURce:RF{int(section['vxg_rf_channel'])}:POWer?").strip())
            try:
                set_keysight_m9484c_vxg_channel_rf_output(vxg, int(section["vxg_rf_channel"]), True, logger)
                logger.write(
                    f"开启第{index}/{len(config.power_points_dbm)}个CW功率校准功率点",
                    level="OK",
                    requested=f"{requested_power:.3f} dBm",
                    actual=f"等待{float(section['settle_time_s']):.3f} s",
                )
                time.sleep(float(section["settle_time_s"]))
                acquisition = acquire_and_stop(upo, config.upo_profile.acquisition_settle_s)
                preamble, total_points = configure_upo_waveform_read(upo, config.upo_profile)
                raw_codes, chunks = download_normal_waveform(upo, config.upo_profile.word_byte_order, total_points)
                time_s, voltage_v = scale_uni_t_upo2104hd_waveform(raw_codes, preamble)
                scope_metrics, quality_failures = calculate_validated_scope_metrics(
                    raw_codes,
                    time_s,
                    voltage_v,
                    config.upo_profile,
                    float(section["calculation_load_ohm"]),
                )
                if quality_failures:
                    point_raw.mkdir(parents=True, exist_ok=True)
                    np.savez_compressed(
                        point_raw / "upo_waveform_invalid_diagnostic.npz",
                        raw_codes=raw_codes,
                        time_s=time_s,
                        voltage_v=voltage_v,
                        **asdict(preamble),
                    )
                    raise RuntimeError(
                        "UPO波形有效性检查失败："
                        + "；".join(quality_failures)
                    )
                if raw_codes.size < int(section["minimum_scope_points"]):
                    raise RuntimeError("UPO下载点数不足")
                opc, sweep_elapsed = perform_uni_t_uts3036a_single_sweep(uts)
                if opc != "1":
                    raise RuntimeError(f"UTS单次扫频OPC异常：{opc}")
                start_hz = float(query_uni_t_uts3036a_text(uts, ":FREQuency:STARt?"))
                stop_hz = float(query_uni_t_uts3036a_text(uts, ":FREQuency:STOP?"))
                trace_text = query_uni_t_uts3036a_text(uts, f":TRACe:DATA? {config.spectrum.trace_name}")
                amplitude = parse_uni_t_uts3036a_ascii_trace(trace_text)
                frequency = build_uni_t_uts3036a_frequency_axis(start_hz, stop_hz, amplitude.size)
                trace_metrics = calculate_uni_t_uts3036a_trace_metrics(
                    frequency,
                    amplitude,
                    float(section["carrier_frequency_hz"]),
                    config.spectrum.marker_search_half_span_hz,
                )
                cross = calculate_cross_calibration_metrics(
                    float(trace_metrics["carrier_peak_amplitude_dbm"]),
                    float(scope_metrics["scope_power_dbm"]),
                    float(section["known_reference"]["scope_branch_minus_analyzer_branch_db"]),
                )
                row = {
                    "index": index,
                    "requested_vxg_power_dbm": requested_power,
                    "actual_vxg_power_dbm": actual_power,
                    "analyzer_peak_frequency_hz": trace_metrics["carrier_peak_frequency_hz"],
                    "analyzer_frequency_error_hz": trace_metrics["carrier_frequency_error_hz"],
                    **cross,
                    **scope_metrics,
                    "scope_dc_offset_within_limit": abs(float(scope_metrics["scope_dc_offset_v"])) <= float(section["maximum_scope_dc_offset_v"]),
                    "scope_vertical_utilization_within_limit": float(section["minimum_scope_vertical_utilization"]) <= float(scope_metrics["scope_vertical_utilization"]) <= float(section["maximum_scope_vertical_utilization"]),
                    "scope_vs_analyzer_corrected_within_limit": abs(float(cross["scope_minus_expected_db"])) <= float(section["maximum_abs_scope_vs_analyzer_branch_corrected_error_db"]),
                    "uts_trace_points": int(amplitude.size),
                    "upo_downloaded_points": int(raw_codes.size),
                    "sweep_elapsed_s": float(sweep_elapsed),
                }
                rows.append(row)
                records.append({
                    "tag": tag,
                    "frequency_hz": frequency,
                    "amplitude_dbm": amplitude,
                    "raw_codes": raw_codes,
                    "time_s": time_s,
                    "voltage_v": voltage_v,
                    "preamble": asdict(preamble),
                    "chunks": chunks,
                    "acquisition": acquisition,
                    "row": row,
                })
                logger.write(
                    f"完成第{index}/{len(config.power_points_dbm)}个CW功率校准功率点",
                    level="OK" if row["scope_vs_analyzer_corrected_within_limit"] else "WARNING",
                    actual=(
                        f"UTS={cross['analyzer_power_dbm']:.3f} dBm，"
                        f"UPO={cross['scope_power_dbm']:.3f} dBm，"
                        f"修正后偏差={cross['scope_minus_expected_db']:.3f} dB"
                    ),
                )
                point_raw.mkdir(parents=True, exist_ok=True)
                point_fig.mkdir(parents=True, exist_ok=True)
                if bool(section["save_each_uts_trace_csv"]):
                    save_uni_t_uts3036a_trace_csv(point_raw / "uts_trace.csv", frequency, amplitude)
                if bool(section["save_each_uts_trace_png"]):
                    save_uni_t_uts3036a_trace_plot(point_fig / "uts_trace.png", frequency, amplitude, trace_metrics)
                if bool(section["save_each_upo_npz"]):
                    np.savez_compressed(
                        point_raw / "upo_waveform.npz",
                        raw_codes=raw_codes,
                        time_s=time_s,
                        voltage_v=voltage_v,
                        **asdict(preamble),
                    )
                if bool(section["save_each_upo_preview_csv"]):
                    save_cw_power_calibration_upo_preview_csv(
                        point_raw / "upo_waveform_preview.csv",
                        time_s,
                        voltage_v,
                        raw_codes,
                        int(config.upo_profile.preview_points),
                    )
                if bool(section["save_each_upo_screen_png"]):
                    (point_fig / "upo_screen.png").write_bytes(query_u8_binary_block(upo, ":DISPlay:DATA? PNG"))
            finally:
                set_keysight_m9484c_vxg_channel_rf_output(vxg, int(section["vxg_rf_channel"]), False, logger)

        aggregate = calculate_cw_power_calibration_aggregate(rows)
        aggregate["all_point_amplitude_limits_passed"] = bool(all(row["scope_vs_analyzer_corrected_within_limit"] for row in rows))
        aggregate["all_scope_utilization_limits_passed"] = bool(all(row["scope_vertical_utilization_within_limit"] for row in rows))
        aggregate["corrected_error_stability_passed"] = bool(
            aggregate["corrected_error_peak_to_peak_db"] <= float(section["maximum_corrected_error_peak_to_peak_db"])
        )
        aggregate["analyzer_linearity_passed"] = bool(
            float(section["minimum_linearity_slope"]) <= aggregate["analyzer_linearity_slope"] <= float(section["maximum_linearity_slope"])
        )
        aggregate["scope_linearity_passed"] = bool(
            float(section["minimum_linearity_slope"]) <= aggregate["scope_linearity_slope"] <= float(section["maximum_linearity_slope"])
        )

        calibration_dir.mkdir(parents=True, exist_ok=True)
        if bool(section["save_summary_csv"]):
            path = calibration_dir / "cw_power_points.csv"
            _save_rows_csv(path, rows)
            files["summary_csv"] = str(path)
        if bool(section["save_summary_yaml"]):
            path = calibration_dir / "cw_power_calibration.yaml"
            with path.open("w", encoding="utf-8") as file:
                yaml.safe_dump(
                    {
                        "step": "CW功率校准",
                        "run_id": run_id,
                        "chain_ids": section["chain_ids"],
                        "known_reference": section["known_reference"],
                        "power_points": rows,
                        "aggregate": aggregate,
                        "application": {
                            "upo_power_corrected_dbm": "upo_raw_power_dbm + recommended_scope_additive_correction_db",
                            "scope_time_axis_role": "auxiliary_preview_only",
                        },
                    },
                    file,
                    allow_unicode=True,
                    sort_keys=False,
                )
            files["calibration_yaml"] = str(path)
        if bool(section["save_summary_png"]):
            path = figure_dir / "cw_power_summary.png"
            _save_summary_plot(path, rows, aggregate)
            files["summary_png"] = str(path)

        vxg_errors = read_keysight_m9484c_vxg_error_queue(vxg, str(section["error_query_vxg"]), logger, max_reads=int(section["maximum_error_reads"]))
        uts_errors, uts_state = drain_uni_t_uts3036a_error_queue(uts, str(section["error_query_uts3036a"]), int(section["maximum_error_reads"]))
        upo_errors = drain_upo_error_queue(upo, int(section["maximum_error_reads"]))
        if uts_errors or upo_errors:
            warnings.append(f"最终错误队列：UTS={uts_errors}，UPO={upo_errors}")
        status = "success"
        exit_code = 0
        logger.write(
            "CW功率校准三功率点CW幅度校准完成",
            level="OK",
            actual=(
                f"推荐UPO加性校正={aggregate['recommended_scope_additive_correction_db']:.3f} dB，"
                f"残差峰峰值={aggregate['corrected_error_peak_to_peak_db']:.3f} dB"
            ),
        )
    except KeyboardInterrupt:
        status = "interrupted"
        error_text = "KeyboardInterrupt"
        exit_code = 130
        logger.write("用户中断CW功率校准", level="WARNING")
    except Exception as error:
        status = "failed"
        error_text = f"{type(error).__name__}: {error}"
        logger.write("CW功率校准失败", level="ERROR", actual=error_text, message=traceback.format_exc().replace("\n", " | "))
    finally:
        if vxg is not None:
            try:
                force_keysight_m9484c_vxg_all_physical_channels_off(vxg, rf_count, logger)
            except Exception as error:
                warnings.append(f"最终关闭VXG RF失败：{error}")
        if bool(section.get("restore_uts3036a_settings", True)) and uts is not None and uts_original is not None:
            try:
                warnings.extend(restore_uni_t_uts3036a_original_state(uts, uts_original))
                logger.write("恢复UTS3036A原始设置", level="OK")
            except Exception as error:
                warnings.append(f"恢复UTS3036A失败：{error}")
        if bool(section.get("restore_upo2104hd_settings", True)) and upo is not None and upo_original is not None:
            try:
                restore_upo_original_state(upo, upo_original, config.upo_profile.channel, bool(section["resume_upo2104hd_after_capture"]))
                logger.write("恢复UPO2104HD原始设置", level="OK")
            except Exception as error:
                warnings.append(f"恢复UPO2104HD失败：{error}")
        for instrument in (upo, uts, vxg):
            if instrument is not None:
                try:
                    instrument.close()
                except Exception:
                    pass
        for rm in (upo_rm, uts_rm, vxg_rm):
            if rm is not None:
                try:
                    rm.close()
                except Exception:
                    pass
        metadata = {
            "run_id": run_id,
            "step": "CW功率校准",
            "status": status,
            "config": section,
            "power_points": rows,
            "files": files,
            "warnings": warnings,
            "error": error_text,
        }
        if rows:
            try:
                metadata["aggregate"] = calculate_cw_power_calibration_aggregate(rows) if len(rows) >= 2 else {}
            except Exception:
                metadata["aggregate"] = {}
        if bool(section.get("save_metadata", True)):
            metadata_path.parent.mkdir(parents=True, exist_ok=True)
            with metadata_path.open("w", encoding="utf-8") as file:
                yaml.safe_dump(metadata, file, allow_unicode=True, sort_keys=False)
        logger.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
