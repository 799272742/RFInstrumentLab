# -*- coding: utf-8 -*-
"""I/Q记录扫描：UTS3036A IQ复频谱自动配置与记录长度扫描。

目标：
1. 用远程命令复现已经真机成功的IQ复频谱状态；
2. 扫描Span、RBW和自动/手动40 MHz中频路径；
3. 对每个点先保存SPECtrum1/0原始响应，再解析复数I/Q；
4. 在覆盖参考信号带宽和复采样率要求的配置中，推荐最长有效记录窗；
5. 对推荐点重复采集三次，验证点数和采样率稳定性。

本步骤不做参考I/Q对齐，不接功率放大器，不使用WAVeform0路径。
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
    get_iq_record_scan_config,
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
from dpd_lab._verified_core.processing.periodic_tools import (
    build_periodic_iq_ascii_iq_payload,
    calculate_periodic_iq_reference_metrics,
    generate_periodic_iq,
    save_periodic_iq_reference_files,
)
from dpd_lab._verified_core.processing.iq_scan_model import (
    IQRecordScanPoint,
    build_iq_record_scan_points,
    calculate_iq_record_capture_metrics,
    recommend_iq_record_configuration,
    summarize_iq_record_recommended_validation,
)


SAFETY_FLAG_NAMES = (
    "allow_nonvolatile_upload",
    "enable_rf_output",
    "physical_connection_confirmed",
    "splitter_outputs_terminated_confirmed",
    "power_amplifier_disconnected_confirmed",
    "uts_iq_option_active_confirmed",
    "uts_network_checked",
    "manual_escape_after_run_confirmed",
)


def classify_iq_record_activation_state(section: dict[str, Any]) -> str:
    flags = tuple(bool(section.get(name)) for name in SAFETY_FLAG_NAMES)
    if flags == (False,) * len(flags):
        return "safe_default"
    if flags == (True,) * len(flags):
        return "confirmed_low_power"
    raise RuntimeError(
        "I/Q记录扫描八项安全确认必须全部为false或全部为true："
        + "、".join(SAFETY_FLAG_NAMES)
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


def _has_nonzero_scpi_error(responses: list[str]) -> bool:
    """判断SCPI错误队列响应中是否出现非零错误码。"""
    for response in responses:
        code_text = str(response).replace("+", "").split(",", 1)[0].strip()
        try:
            if int(float(code_text)) != 0:
                return True
        except ValueError:
            return True
    return False


def _text_to_bool(value: Any) -> bool:
    text = str(value).strip().upper()
    if text in {"1", "ON"}:
        return True
    if text in {"0", "OFF"}:
        return False
    raise ValueError(f"无法解析ON/OFF回读：{value}")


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
        duration_s=float(section["upload_sample_count"])
        / float(section["waveform_sample_rate_sps"]),
        amplitude_peak=float(section["waveform_amplitude_peak"]),
        initial_phase_rad=0.0,
        csv_decimal_places=int(section["csv_decimal_places"]),
        minimum_samples_project=1024,
        require_multiple_of_samples=8,
        waveform_extension_method="REPEAT",
        allow_nonvolatile_upload=bool(section["allow_nonvolatile_upload"]),
        delete_existing_same_name_before_upload=bool(
            section["delete_existing_same_name_before_upload"]
        ),
        keep_uploaded_file_after_run=not bool(
            section["delete_project_waveform_after_run"]
        ),
        select_waveform_after_upload=True,
        set_waveform_header_sample_rate=bool(section["set_waveform_header_sample_rate"]),
        set_waveform_header_rms=bool(section["set_waveform_header_rms"]),
        center_frequency_hz=float(section["carrier_frequency_hz"]),
        output_power_dbm=float(section["output_power_dbm"]),
        enable_rf_output=bool(section["enable_rf_output"]),
        physical_connection_confirmed=bool(section["physical_connection_confirmed"]),
        trigger_type="CONTINUOUS",
        continuous_mode="FREE",
        delete_project_waveform_after_run=bool(
            section["delete_project_waveform_after_run"]
        ),
        restore_vxg_signal_state_after_run=bool(section["restore_vxg_signal_state"]),
        save_local_csv=True,
        save_local_npz=True,
        save_local_png=False,
        error_query_vxg=str(section["error_query_vxg"]),
        maximum_error_reads=int(section["maximum_vxg_error_reads"]),
        hard_limit_dbm=hard_limit,
        termination_confirmed=bool(section["splitter_outputs_terminated_confirmed"]),
    )


def _build_uts_automatic_config(
    section: dict[str, Any],
) -> UniTUts3036AIQSpectrumAutomaticConfig:
    return UniTUts3036AIQSpectrumAutomaticConfig(
        center_frequency_hz=float(section["carrier_frequency_hz"]),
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
        maximum_error_reads=int(section["maximum_uts_error_reads"]),
    )


def _build_uts_capture_config(section: dict[str, Any]) -> UniTUts3036AIQSpectrumConfig:
    return UniTUts3036AIQSpectrumConfig(
        info_query=str(section["uts_info_query"]),
        iq_query=str(section["uts_iq_query"]),
        acquisition_timeout_ms=int(section["uts_acquisition_timeout_ms"]),
        minimum_iq_points=int(section["minimum_iq_points_for_valid_capture"]),
        minimum_finite_pair_fraction=float(section["minimum_finite_pair_fraction"]),
        minimum_rms_v=float(section["minimum_iq_rms_v"]),
        maximum_abs_component_v=float(section["maximum_abs_iq_component_v"]),
        require_exact_value_count=bool(section["require_exact_iq_value_count"]),
        require_complex_flag=bool(section["require_complex_flag"]),
    )


def _enable_vxg_iq_output(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
    logger: RunLogger,
) -> None:
    prefix = config.group_signal_prefix
    instrument.write(f":SOURce:RF{config.rf_channel}:FREQuency:MODE CW")
    instrument.write(f":SOURce:RF{config.rf_channel}:POWer:MODE FIXed")
    instrument.write(
        f":SOURce:RF{config.rf_channel}:FREQuency {config.center_frequency_hz:.12g}"
    )
    instrument.write(
        f":SOURce:RF{config.rf_channel}:POWer {config.output_power_dbm:.12g}"
    )
    instrument.write(f":SOURce:RF{config.rf_channel}:OUTPut:MODulation ON")
    instrument.write(f":SOURce:RF{config.rf_channel}:DM:STATe ON")
    instrument.write(f"{prefix} ON")
    if str(instrument.query("*OPC?")).strip() != "1":
        raise RuntimeError("VXG开启I/Q记录扫描 I/Q Signal时*OPC?异常")
    signal_state = str(instrument.query(f"{prefix}?")).strip().upper()
    if signal_state not in {"1", "ON"}:
        raise RuntimeError(f"VXG I/Q记录扫描 Signal未开启：{signal_state}")
    set_keysight_m9484c_vxg_channel_rf_output(
        instrument, config.rf_channel, True, logger
    )


def _force_vxg_rf_off(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
    section: dict[str, Any],
    logger: RunLogger,
) -> bool:
    retries = int(section["vxg_rf_off_retries"])
    delay_s = float(section["vxg_rf_off_retry_delay_s"])
    for attempt in range(1, retries + 1):
        try:
            set_keysight_m9484c_vxg_channel_rf_output(
                instrument, config.rf_channel, False, logger
            )
            instrument.write(f"{config.group_signal_prefix} OFF")
            instrument.write(f":SOURce:RF{config.rf_channel}:OUTPut:MODulation OFF")
            instrument.write(f":SOURce:RF{config.rf_channel}:DM:STATe OFF")
            instrument.write(f":SOURce:RF{config.rf_channel}:PULM:STATe OFF")
            actual = str(
                instrument.query(f":SOURce:RF{config.rf_channel}:OUTPut?")
            ).strip().upper()
            if actual in {"0", "OFF"}:
                logger.write(
                    "确认I/Q记录扫描 VXG RF已关闭", level="OK", actual=actual
                )
                return True
        except Exception as error:
            logger.write(
                "I/Q记录扫描关闭VXG RF重试",
                level="WARNING",
                requested=f"attempt={attempt}/{retries}",
                actual=f"{type(error).__name__}: {error}",
            )
        time.sleep(delay_s)
    return False


def _make_uts_log_callback(logger: RunLogger, prefix: str):
    def callback(operation: str, command: str, response: str, status: str) -> None:
        logger.write(
            f"{prefix}/{operation}",
            level="OK" if status == "OK" else "WARNING",
            command=command,
            actual=response,
        )

    return callback


def _capture_one(
    instrument: Any,
    *,
    point: IQRecordScanPoint,
    state: dict[str, str],
    capture_config: UniTUts3036AIQSpectrumConfig,
    section: dict[str, Any],
    reference_sample_rate_sps: float,
    occupied_full_bandwidth_hz: float,
    output_dir: Path,
    label: str,
    save_csv: bool,
    logger: RunLogger,
) -> dict[str, Any]:
    """采集单帧。原始响应必须先落盘，再做任何解析。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    row: dict[str, Any] = {
        "point_index": point.index,
        "point_name": point.name,
        "capture_label": label,
        "is_baseline": point.is_baseline,
        "requested_span_hz": point.span_hz,
        "requested_rbw_hz": point.rbw_hz,
        "requested_if_path_auto": point.if_path_auto,
        "requested_if_path": point.if_path,
        "capture_valid": False,
        "error": "",
    }
    start = time.perf_counter()
    info_response = ""
    iq_response = ""
    try:
        actual_span = float(state["spectrum_span_hz"])
        actual_center = float(state["center_frequency_hz"])
        refresh_deadline = time.perf_counter() + float(
            section["measurement_refresh_timeout_s"]
        )
        refresh_records: list[dict[str, Any]] = []
        info = None
        info_duration = 0.0
        with temporary_visa_timeout(
            instrument, int(capture_config.acquisition_timeout_ms)
        ):
            while True:
                poll_start = time.perf_counter()
                info_response = str(instrument.query(capture_config.info_query))
                poll_duration = time.perf_counter() - poll_start
                info_duration += poll_duration
                poll_record: dict[str, Any] = {
                    "poll_index": len(refresh_records) + 1,
                    "duration_s": poll_duration,
                    "response_length": len(info_response),
                    "metadata_matches_requested_state": False,
                    "error": "",
                }
                try:
                    candidate = parse_uni_t_uts3036a_spectrum1(
                        info_response, capture_config
                    )
                    reported_span = abs(float(candidate.frequency_step_hz)) * max(
                        int(candidate.frequency_points) - 1, 1
                    )
                    reported_center = float(candidate.frequency_start_hz) + (
                        float(candidate.frequency_step_hz)
                        * max(int(candidate.frequency_points) - 1, 1)
                        / 2.0
                    )
                    span_relative_error = abs(reported_span - actual_span) / max(
                        abs(actual_span), 1.0
                    )
                    center_error_hz = abs(reported_center - actual_center)
                    poll_record.update(
                        {
                            "reported_frequency_span_hz": reported_span,
                            "reported_frequency_center_hz": reported_center,
                            "span_relative_error": span_relative_error,
                            "center_error_hz": center_error_hz,
                        }
                    )
                    matches = bool(
                        span_relative_error
                        <= float(
                            section[
                                "spectrum_metadata_span_relative_tolerance"
                            ]
                        )
                        and center_error_hz
                        <= float(section["spectrum_metadata_center_tolerance_hz"])
                    )
                    poll_record["metadata_matches_requested_state"] = matches
                    if matches:
                        info = candidate
                        refresh_records.append(poll_record)
                        break
                except Exception as poll_error:
                    poll_record["error"] = (
                        f"{type(poll_error).__name__}: {poll_error}"
                    )
                refresh_records.append(poll_record)
                if time.perf_counter() >= refresh_deadline:
                    raise RuntimeError(
                        "SPECtrum1在等待窗口内未刷新为当前Span/中心频率；"
                        f"actual_span={actual_span} Hz，actual_center={actual_center} Hz，"
                        f"last_poll={poll_record}"
                    )
                time.sleep(float(section["measurement_refresh_poll_interval_s"]))

            iq_start = time.perf_counter()
            iq_response = str(instrument.query(capture_config.iq_query))
            iq_duration = time.perf_counter() - iq_start

        if bool(section["save_raw_responses_for_every_point"]):
            (output_dir / "spectrum1_raw.txt").write_text(
                info_response, encoding="utf-8"
            )
            (output_dir / "spectrum0_raw.txt").write_text(
                iq_response, encoding="utf-8"
            )
            _save_yaml(
                output_dir / "spectrum1_refresh_poll.yaml", refresh_records
            )
        if info is None:
            raise RuntimeError("SPECtrum1刷新轮询未产生有效元数据")
        iq, finite_fraction, rms_v, peak_v = parse_uni_t_uts3036a_spectrum0(
            iq_response, info, capture_config
        )

        actual_rbw = float(state["spectrum_rbw_hz"])
        actual_if_auto = _text_to_bool(state["if_path_auto"])
        metrics = calculate_iq_record_capture_metrics(
            time_iq_points=info.time_iq_points,
            time_step_s=info.time_step_s,
            reported_total_scan_time_s=info.total_scan_time_s,
            finite_pair_fraction=finite_fraction,
            magnitude_rms_v=rms_v,
            magnitude_peak_v=peak_v,
            actual_span_hz=actual_span,
            actual_rbw_hz=actual_rbw,
            actual_if_path_auto=actual_if_auto,
            actual_if_path=str(state["if_path"]),
            reference_sample_rate_sps=reference_sample_rate_sps,
            occupied_full_bandwidth_hz=occupied_full_bandwidth_hz,
            span_guard_factor=float(section["occupied_bandwidth_guard_factor"]),
            sample_rate_guard_factor=float(
                section["minimum_complex_sample_rate_guard_factor"]
            ),
            minimum_record_duration_s=float(
                section["minimum_valid_record_duration_us"]
            )
            * 1e-6,
        )
        row.update(
            {
                "capture_valid": True,
                "frequency_peak_amplitude": info.frequency_peak_amplitude,
                "frequency_peak_hz": info.frequency_peak_hz,
                "frequency_points": info.frequency_points,
                "frequency_start_hz": info.frequency_start_hz,
                "frequency_step_hz": info.frequency_step_hz,
                "reported_frequency_span_hz": abs(info.frequency_step_hz) * max(info.frequency_points - 1, 1),
                "reported_frequency_center_hz": info.frequency_start_hz + info.frequency_step_hz * max(info.frequency_points - 1, 1) / 2.0,
                "spectrum1_refresh_poll_count": len(refresh_records),
                "time_start_s": info.time_start_s,
                "time_iq_is_complex": info.time_iq_is_complex,
                "average_count": info.average_count,
                "spectrum1_query_duration_s": info_duration,
                "spectrum0_query_duration_s": iq_duration,
                **metrics,
            }
        )
        if bool(section["save_iq_npz_for_every_valid_point"]):
            np.savez_compressed(
                output_dir / "measured_iq.npz",
                complex_iq=iq,
                i=iq.real,
                q=iq.imag,
                time_start_s=info.time_start_s,
                time_step_s=info.time_step_s,
                sample_rate_sps=info.sample_rate_sps,
                span_hz=actual_span,
                rbw_hz=actual_rbw,
            )
        if save_csv:
            time_axis = info.time_start_s + np.arange(iq.size) * info.time_step_s
            np.savetxt(
                output_dir / "measured_iq.csv",
                np.column_stack((time_axis, iq.real, iq.imag, np.abs(iq))),
                delimiter=",",
                header="time_s,i_v,q_v,magnitude_v",
                comments="",
                fmt="%.12e",
            )
        _save_yaml(output_dir / "state_readback.yaml", state)
        _save_yaml(output_dir / "capture_metrics.yaml", row)
        logger.write(
            "完成UTS3036A复频谱记录长度采集",
            level="OK",
            requested=(
                f"Span={point.span_hz:g} Hz，RBW={point.rbw_hz:g} Hz，"
                f"IF_auto={point.if_path_auto}"
            ),
            actual=(
                f"N={info.time_iq_points}，dt={info.time_step_s:.6e} s，"
                f"Fs={info.sample_rate_sps:.6g} S/s，"
                f"T={metrics['record_duration_us']:.3f} us"
            ),
        )
    except Exception as error:
        row["error"] = f"{type(error).__name__}: {error}"
        if info_response and bool(section["save_raw_responses_for_every_point"]):
            (output_dir / "spectrum1_raw.txt").write_text(
                info_response, encoding="utf-8"
            )
        if iq_response and bool(section["save_raw_responses_for_every_point"]):
            (output_dir / "spectrum0_raw.txt").write_text(
                iq_response, encoding="utf-8"
            )
        _save_yaml(output_dir / "state_readback.yaml", state)
        _save_yaml(output_dir / "capture_metrics.yaml", row)
        logger.write(
            "UTS3036A复频谱扫描点失败",
            level="WARNING",
            requested=point.name,
            actual=row["error"],
        )
    finally:
        row["total_point_duration_s"] = time.perf_counter() - start
    return row


def _point_from_recommended(
    recommended: dict[str, Any],
    points: list[IQRecordScanPoint],
) -> IQRecordScanPoint:
    name = str(recommended["point_name"])
    for point in points:
        if point.name == name:
            return point
    raise RuntimeError(f"推荐配置无法映射回扫描点：{name}")


def main() -> int:
    section = (
        get_iq_record_scan_config()
    )
    activation = classify_iq_record_activation_state(section)
    run_id = datetime.now().strftime(
        "%Y%m%d_%H%M%S_iq_record"
    )
    raw_dir = (
        get_named_result_dir("raw")
        / "iq_record_scan"
        / run_id
    )
    processed_dir = (
        get_named_result_dir("processed")
        / "iq_record_scan"
        / run_id
    )
    log_dir = (
        get_named_result_dir("logs")
        / "iq_record_scan"
        / run_id
    )
    metadata_path = (
        get_named_result_dir("metadata")
        / "iq_record_scan"
        / f"{run_id}.yaml"
    )
    logger = RunLogger(log_dir, "iq_record_scan")

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": "UTS3036A_IQ_Record_Scan",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "activation": activation,
        "status": "running",
        "config": section,
        "files": {},
        "baseline_validation": {},
        "scan_rows": [],
        "recommendation": {},
        "recommended_validation": {},
        "warnings": [],
    }
    exit_code = 1
    vxg_rm = vxg = uts_rm = uts = None
    vxg_original: dict[str, str] | None = None
    waveform_uploaded = False
    vxg_config: KeysightM9484CVXGIQRuntimeConfig | None = None
    rf_off_confirmed = False

    try:
        logger.write(
            "I/Q记录扫描配置验证通过",
            level="OK",
            actual=f"activation={activation}",
        )
        if activation == "safe_default":
            metadata["status"] = "safe_default_no_hardware_run"
            metadata["message"] = (
                "八项安全确认均为false，未连接仪器、未上传波形、未开启RF"
            )
            logger.write(
                "I/Q记录扫描保持安全默认状态",
                level="OK",
                actual=metadata["message"],
            )
            exit_code = 0
            return exit_code

        points = build_iq_record_scan_points(
            dict(section["baseline_point"]), dict(section["scan_matrix"])
        )
        metadata["scan_points"] = [asdict(point) for point in points]
        baseline_point = points[0]
        if not baseline_point.is_baseline:
            raise RuntimeError("I/Q记录扫描首个扫描点必须是已验证基准点")

        waveform = generate_periodic_iq(
            sample_rate_sps=float(section["waveform_sample_rate_sps"]),
            fundamental_sample_count=int(section["fundamental_sample_count"]),
            upload_sample_count=int(section["upload_sample_count"]),
            occupied_half_bandwidth_hz=float(
                section["occupied_half_bandwidth_hz"]
            ),
            amplitude_peak=float(section["waveform_amplitude_peak"]),
            random_seed=int(section["waveform_random_seed"]),
        )
        reference_metrics = calculate_periodic_iq_reference_metrics(waveform)
        reference_metrics["occupied_full_bandwidth_hz"] = 2.0 * float(
            section["occupied_half_bandwidth_hz"]
        )
        metadata["reference_metrics"] = reference_metrics
        if bool(section["save_reference_files"]):
            metadata["files"].update(
                save_periodic_iq_reference_files(raw_dir / "reference", waveform)
            )
        payload = build_periodic_iq_ascii_iq_payload(
            waveform, int(section["csv_decimal_places"])
        )

        vxg_config = _build_vxg_runtime(section)
        vxg_rm, vxg = open_visa_resource(
            vxg_config.resource, vxg_config.visa_backend, vxg_config.timeout_ms
        )
        set_keysight_m9484c_vxg_channel_rf_output(
            vxg, vxg_config.rf_channel, False, logger
        )
        vxg_original = capture_keysight_m9484c_vxg_iq_signal_state(
            vxg, vxg_config
        )
        metadata["vxg_original_state"] = vxg_original
        metadata["vxg_upload"] = upload_keysight_m9484c_vxg_ascii_waveform(
            vxg, vxg_config, payload, logger
        )
        waveform_uploaded = True
        metadata["vxg_selected"] = configure_keysight_m9484c_vxg_uploaded_waveform_off(
            vxg, vxg_config, logger
        )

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
            log_callback=_make_uts_log_callback(logger, "uts_baseline_setup"),
        )
        initial_state = query_uni_t_uts3036a_iq_spectrum_scan_state(
            uts,
            timeout_ms=int(section["uts_control_timeout_ms"]),
            log_callback=_make_uts_log_callback(logger, "uts_initial_state"),
        )
        validate_uni_t_uts3036a_automatic_state(
            initial_state,
            expected_model=str(section["uts_expected_model"]),
            expected_serial_number=str(section["uts_expected_serial_number"]),
            expected_firmware=str(section["uts_expected_firmware"]),
            expected_center_frequency_hz=float(section["carrier_frequency_hz"]),
            center_tolerance_hz=float(section["uts_center_frequency_tolerance_hz"]),
        )
        metadata["uts_initial_automatic_state"] = initial_state

        # 基准点先自动复现，确认与此前手动成功状态等效。
        baseline_state = apply_uni_t_uts3036a_iq_spectrum_scan_point(
            uts,
            baseline_point,
            uts_auto,
            log_callback=_make_uts_log_callback(logger, "baseline_apply"),
        )
        validate_uni_t_uts3036a_automatic_state(
            baseline_state,
            expected_model=str(section["uts_expected_model"]),
            expected_serial_number=str(section["uts_expected_serial_number"]),
            expected_firmware=str(section["uts_expected_firmware"]),
            expected_center_frequency_hz=float(section["carrier_frequency_hz"]),
            center_tolerance_hz=float(section["uts_center_frequency_tolerance_hz"]),
        )
        baseline_setup_errors = drain_uni_t_uts3036a_scan_errors(uts, uts_auto)
        metadata["uts_errors_after_baseline_setup"] = baseline_setup_errors
        if _has_nonzero_scpi_error(baseline_setup_errors):
            raise RuntimeError(
                "UTS3036A远程自动基准配置产生SCPI错误："
                + " | ".join(baseline_setup_errors)
            )

        _enable_vxg_iq_output(vxg, vxg_config, logger)
        logger.write(
            "I/Q记录扫描 VXG低功率宽带周期I/Q已开启",
            level="OK",
            actual=(
                f"fc={section['carrier_frequency_hz']} Hz，"
                f"P={section['output_power_dbm']} dBm，"
                f"BW={reference_metrics['occupied_full_bandwidth_hz']} Hz"
            ),
        )
        time.sleep(float(section["stimulus_settle_time_s"]))

        capture_config = _build_uts_capture_config(section)
        baseline_rows: list[dict[str, Any]] = []
        for repetition in range(1, int(section["baseline_validation_repetitions"]) + 1):
            if repetition > 1:
                time.sleep(float(section["point_interval_s"]))
            baseline_rows.append(
                _capture_one(
                    uts,
                    point=baseline_point,
                    state=baseline_state,
                    capture_config=capture_config,
                    section=section,
                    reference_sample_rate_sps=float(
                        section["waveform_sample_rate_sps"]
                    ),
                    occupied_full_bandwidth_hz=float(
                        reference_metrics["occupied_full_bandwidth_hz"]
                    ),
                    output_dir=raw_dir
                    / "baseline_validation"
                    / f"repeat_{repetition:02d}",
                    label=f"baseline_repeat_{repetition:02d}",
                    save_csv=bool(
                        section["save_iq_csv_for_baseline_and_recommended_only"]
                    ),
                    logger=logger,
                )
            )
        baseline_summary = summarize_iq_record_recommended_validation(
            baseline_rows,
            maximum_point_count_peak_to_peak=int(
                section["maximum_recommended_point_count_peak_to_peak"]
            ),
            maximum_sample_rate_relative_peak_to_peak=float(
                section["maximum_recommended_sample_rate_relative_peak_to_peak"]
            ),
        )
        metadata["baseline_validation"] = {
            "state": baseline_state,
            "rows": baseline_rows,
            "summary": baseline_summary,
        }
        _save_yaml(
            processed_dir / "baseline_automatic_reproduction.yaml",
            metadata["baseline_validation"],
        )
        if bool(section["require_baseline_valid_before_matrix"]) and not bool(
            baseline_summary["validation_ok"]
        ):
            raise RuntimeError(
                "远程自动配置未能稳定复现已验证的10 MHz/100 kHz基准点；"
                "停止参数矩阵扫描，不使用无效数据推荐配置"
            )

        # 基准点取第一次有效结果作为矩阵中的代表行，其余点各采一帧。
        scan_rows: list[dict[str, Any]] = [dict(baseline_rows[0])]
        for point in points[1:]:
            point_dir = raw_dir / "scan_points" / f"{point.index:02d}_{point.name}"
            point_start = time.perf_counter()
            try:
                state = apply_uni_t_uts3036a_iq_spectrum_scan_point(
                    uts,
                    point,
                    uts_auto,
                    log_callback=_make_uts_log_callback(
                        logger, f"scan_{point.index:02d}_apply"
                    ),
                )
                validate_uni_t_uts3036a_automatic_state(
                    state,
                    expected_model=str(section["uts_expected_model"]),
                    expected_serial_number=str(section["uts_expected_serial_number"]),
                    expected_firmware=str(section["uts_expected_firmware"]),
                    expected_center_frequency_hz=float(
                        section["carrier_frequency_hz"]
                    ),
                    center_tolerance_hz=float(
                        section["uts_center_frequency_tolerance_hz"]
                    ),
                )
                time.sleep(float(section["point_settle_time_s"]))
                row = _capture_one(
                    uts,
                    point=point,
                    state=state,
                    capture_config=capture_config,
                    section=section,
                    reference_sample_rate_sps=float(
                        section["waveform_sample_rate_sps"]
                    ),
                    occupied_full_bandwidth_hz=float(
                        reference_metrics["occupied_full_bandwidth_hz"]
                    ),
                    output_dir=point_dir,
                    label="matrix_capture",
                    save_csv=False,
                    logger=logger,
                )
                row["configuration_and_capture_duration_s"] = (
                    time.perf_counter() - point_start
                )
                try:
                    point_errors = drain_uni_t_uts3036a_scan_errors(uts, uts_auto)
                    row["uts_errors_after_point"] = point_errors
                    if _has_nonzero_scpi_error(point_errors):
                        row["capture_valid"] = False
                        row["eligible_for_recommendation"] = False
                        row["error"] = (
                            "扫描点产生UTS SCPI错误：" + " | ".join(point_errors)
                        )
                        logger.write(
                            "I/Q记录扫描扫描点存在UTS SCPI错误",
                            level="WARNING",
                            requested=point.name,
                            actual=row["error"],
                        )
                except Exception as error:
                    row["uts_error_query_failure"] = (
                        f"{type(error).__name__}: {error}"
                    )
                    row["capture_valid"] = False
                    row["eligible_for_recommendation"] = False
                    row["error"] = row.get("error") or row["uts_error_query_failure"]
                scan_rows.append(row)
            except Exception as error:
                row = {
                    "point_index": point.index,
                    "point_name": point.name,
                    "capture_label": "matrix_capture",
                    "is_baseline": point.is_baseline,
                    "requested_span_hz": point.span_hz,
                    "requested_rbw_hz": point.rbw_hz,
                    "requested_if_path_auto": point.if_path_auto,
                    "requested_if_path": point.if_path,
                    "capture_valid": False,
                    "eligible_for_recommendation": False,
                    "error": f"{type(error).__name__}: {error}",
                    "configuration_and_capture_duration_s": (
                        time.perf_counter() - point_start
                    ),
                }
                scan_rows.append(row)
                _save_yaml(point_dir / "capture_metrics.yaml", row)
                logger.write(
                    "I/Q记录扫描扫描点配置失败",
                    level="WARNING",
                    requested=point.name,
                    actual=row["error"],
                )
                if not bool(section["continue_on_scan_point_error"]):
                    raise
            time.sleep(float(section["point_interval_s"]))

        metadata["scan_rows"] = scan_rows
        recommendation = recommend_iq_record_configuration(
            scan_rows,
            prefer_if_path_auto_when_tied=bool(
                section["prefer_if_path_auto_when_tied"]
            ),
        )
        metadata["recommendation"] = recommendation
        if bool(section["save_scan_summary_csv"]):
            summary_csv = processed_dir / "iq_record_scan_summary.csv"
            _save_rows(summary_csv, scan_rows)
            metadata["files"]["scan_summary_csv"] = str(summary_csv)
        if bool(section["save_scan_summary_yaml"]):
            summary_yaml = processed_dir / "iq_record_scan_summary.yaml"
            _save_yaml(
                summary_yaml,
                {"reference": reference_metrics, "scan_rows": scan_rows},
            )
            metadata["files"]["scan_summary_yaml"] = str(summary_yaml)
        if bool(section["save_recommendation_yaml"]):
            recommendation_path = processed_dir / "iq_record_recommendation.yaml"
            _save_yaml(recommendation_path, recommendation)
            metadata["files"]["recommendation_yaml"] = str(
                recommendation_path
            )

        if recommendation.get("recommended") is None:
            metadata["status"] = "scan_completed_no_eligible_configuration"
            exit_code = 2
            logger.write(
                "I/Q记录扫描没有找到满足带宽和采样率要求的有效配置",
                level="WARNING",
                actual=str(recommendation),
            )
        else:
            recommended_point = _point_from_recommended(
                dict(recommendation["recommended"]), points
            )
            recommended_state = apply_uni_t_uts3036a_iq_spectrum_scan_point(
                uts,
                recommended_point,
                uts_auto,
                log_callback=_make_uts_log_callback(logger, "recommended_apply"),
            )
            recommended_setup_errors = drain_uni_t_uts3036a_scan_errors(
                uts, uts_auto
            )
            metadata["uts_errors_after_recommended_setup"] = recommended_setup_errors
            if _has_nonzero_scpi_error(recommended_setup_errors):
                raise RuntimeError(
                    "UTS3036A推荐配置产生SCPI错误："
                    + " | ".join(recommended_setup_errors)
                )
            time.sleep(float(section["point_settle_time_s"]))
            validation_rows: list[dict[str, Any]] = []
            for repetition in range(
                1, int(section["recommended_validation_repetitions"]) + 1
            ):
                if repetition > 1:
                    time.sleep(float(section["point_interval_s"]))
                validation_rows.append(
                    _capture_one(
                        uts,
                        point=recommended_point,
                        state=recommended_state,
                        capture_config=capture_config,
                        section=section,
                        reference_sample_rate_sps=float(
                            section["waveform_sample_rate_sps"]
                        ),
                        occupied_full_bandwidth_hz=float(
                            reference_metrics["occupied_full_bandwidth_hz"]
                        ),
                        output_dir=raw_dir
                        / "recommended_validation"
                        / f"repeat_{repetition:02d}",
                        label=f"recommended_repeat_{repetition:02d}",
                        save_csv=bool(
                            section[
                                "save_iq_csv_for_baseline_and_recommended_only"
                            ]
                        ),
                        logger=logger,
                    )
                )
            validation_summary = summarize_iq_record_recommended_validation(
                validation_rows,
                maximum_point_count_peak_to_peak=int(
                    section["maximum_recommended_point_count_peak_to_peak"]
                ),
                maximum_sample_rate_relative_peak_to_peak=float(
                    section[
                        "maximum_recommended_sample_rate_relative_peak_to_peak"
                    ]
                ),
            )
            metadata["recommended_validation"] = {
                "point": asdict(recommended_point),
                "state": recommended_state,
                "rows": validation_rows,
                "summary": validation_summary,
            }
            validation_path = (
                processed_dir / "iq_record_recommended_validation.yaml"
            )
            _save_yaml(validation_path, metadata["recommended_validation"])
            metadata["files"]["recommended_validation_yaml"] = str(
                validation_path
            )

            pass_all = bool(validation_summary["validation_ok"])
            if pass_all:
                metadata["status"] = "success"
                exit_code = 0
                logger.write(
                    "I/Q记录扫描自动配置、记录长度扫描和推荐点复验通过",
                    level="OK",
                    actual=(
                        f"recommended={recommended_point.name}，"
                        f"N={validation_summary['point_count_mean']:.1f}，"
                        f"Fs={validation_summary['sample_rate_mean_sps']:.6g} S/s"
                    ),
                )
            else:
                metadata["status"] = "recommended_validation_failed"
                exit_code = 2
                logger.write(
                    "I/Q记录扫描推荐配置已经找到，但三次重复稳定性未全部通过",
                    level="WARNING",
                    actual=str(validation_summary),
                )

        metadata["uts_final_state"] = query_uni_t_uts3036a_iq_spectrum_scan_state(
            uts,
            timeout_ms=int(section["uts_control_timeout_ms"]),
            log_callback=_make_uts_log_callback(logger, "uts_final_state"),
        )

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        exit_code = 130
        logger.write("用户中断I/Q记录扫描", level="WARNING")
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        metadata["traceback"] = traceback.format_exc()
        exit_code = 1
        logger.write(
            "I/Q记录扫描失败",
            level="ERROR",
            actual=metadata["error"],
            message=metadata["traceback"].replace("\n", " | "),
        )
    finally:
        cleanup_warnings: list[str] = []
        if vxg is not None and vxg_config is not None:
            rf_off_confirmed = _force_vxg_rf_off(
                vxg, vxg_config, section, logger
            )
            if not rf_off_confirmed:
                cleanup_warnings.append(
                    "无法通过SCPI确认VXG RF为OFF，请立即人工关闭RF Output"
                )
            try:
                if vxg_original is not None and bool(section["restore_vxg_signal_state"]):
                    cleanup_warnings.extend(
                        restore_keysight_m9484c_vxg_iq_signal_state(
                            vxg, vxg_config, vxg_original
                        )
                    )
            except Exception as error:
                cleanup_warnings.append(
                    f"恢复VXG原始状态失败：{type(error).__name__}: {error}"
                )
            try:
                if waveform_uploaded and bool(
                    section["delete_project_waveform_after_run"]
                ):
                    deleted = delete_keysight_m9484c_vxg_project_waveform(
                        vxg, vxg_config, logger
                    )
                    metadata["vxg_waveform_deleted"] = bool(deleted)
                    if not deleted:
                        cleanup_warnings.append("未能删除I/Q记录扫描项目波形")
            except Exception as error:
                cleanup_warnings.append(
                    f"删除I/Q记录扫描波形失败：{type(error).__name__}: {error}"
                )
            final_off = _force_vxg_rf_off(vxg, vxg_config, section, logger)
            rf_off_confirmed = bool(rf_off_confirmed and final_off)
            try:
                metadata["vxg_error_queue"] = read_keysight_m9484c_vxg_error_queue(
                    vxg,
                    str(section["error_query_vxg"]),
                    logger,
                    max_reads=int(section["maximum_vxg_error_reads"]),
                )
            except Exception as error:
                cleanup_warnings.append(
                    f"读取VXG错误队列失败：{type(error).__name__}: {error}"
                )
        metadata["vxg_rf_off_confirmed"] = rf_off_confirmed

        # 先完成VXG安全清理，再关闭任一会话或ResourceManager。
        for obj, label in (
            (uts, "UTS会话"),
            (vxg, "VXG会话"),
            (uts_rm, "UTS资源管理器"),
            (vxg_rm, "VXG资源管理器"),
        ):
            if obj is not None:
                try:
                    obj.close()
                    logger.write(f"关闭{label}", level="OK")
                except Exception as error:
                    cleanup_warnings.append(
                        f"关闭{label}失败：{type(error).__name__}: {error}"
                    )

        metadata["warnings"].extend(cleanup_warnings)
        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        if activation == "confirmed_low_power":
            deferred = os.environ.get("DPD_LAB_DEFER_UTS_LOCAL_RETURN", "0") == "1"
            logger.write(
                "UTS3036A本地模式恢复提示",
                level="INFO" if deferred else "WARNING",
                actual="主工作流结束后统一按一次Esc" if deferred else "请按频谱仪实体Esc键，并测试旋钮、数字键和触屏",
            )
        if activation == "confirmed_low_power" and not rf_off_confirmed:
            exit_code = 2
            logger.write(
                "VXG RF未确认关闭",
                level="ERROR",
                actual="请立即人工关闭RF Output",
            )
        if bool(section.get("save_metadata", True)):
            _save_yaml(metadata_path, metadata)
            logger.write(
                "保存I/Q记录扫描元数据", level="OK", actual=str(metadata_path)
            )
        logger.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
