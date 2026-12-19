# -*- coding: utf-8 -*-
"""UNI-T UTS3036A IQ复频谱远程自动配置与记录长度扫描控制。

只使用已由最新版编程手册定义、且当前真机复频谱路径已验证的命令。
严禁调用WAVeform0/1/2和WAVeform专用参数。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from dpd_lab._verified_core.common.visa import read_error_codes
from dpd_lab._verified_core.instruments.uts_iq import (
    UniTUts3036AIQSpectrumCapture,
    UniTUts3036AIQSpectrumConfig,
    acquire_uni_t_uts3036a_iq_spectrum,
    temporary_visa_timeout,
)
from dpd_lab._verified_core.processing.iq_scan_model import IQRecordScanPoint


LogCallback = Callable[[str, str, str, str], None]


@dataclass(frozen=True)
class UniTUts3036AIQSpectrumAutomaticConfig:
    center_frequency_hz: float
    attenuation_auto: bool
    attenuation_db: int
    preamplifier_enabled: bool
    average_enabled: bool
    trigger_source: str
    transfer_format: str
    fft_window: str
    final_continuous_state: bool
    control_timeout_ms: int
    error_query: str
    maximum_error_reads: int


def _normalize_on_off(value: str) -> bool:
    text = str(value).strip().upper()
    if text in {"1", "ON"}:
        return True
    if text in {"0", "OFF"}:
        return False
    raise ValueError(f"无法解析ON/OFF回读：{value}")


def _write(
    instrument: Any,
    command: str,
    *,
    timeout_ms: int,
    log_callback: LogCallback | None,
) -> None:
    with temporary_visa_timeout(instrument, timeout_ms):
        instrument.write(command)
    if log_callback:
        log_callback("write", command, "", "OK")


def _query(
    instrument: Any,
    command: str,
    *,
    timeout_ms: int,
    log_callback: LogCallback | None,
) -> str:
    with temporary_visa_timeout(instrument, timeout_ms):
        response = str(instrument.query(command)).strip()
    if log_callback:
        log_callback("query", command, response, "OK")
    return response


def query_uni_t_uts3036a_iq_spectrum_scan_state(
    instrument: Any,
    *,
    timeout_ms: int,
    log_callback: LogCallback | None = None,
) -> dict[str, str]:
    commands = {
        "identity": "*IDN?",
        "module": ":INSTrument:SELect?",
        "configuration": ":CONFigure?",
        "center_frequency_hz": ":FREQuency:CENTer?",
        "continuous_state": ":INITiate:CONTinuous?",
        "attenuation_auto": ":POWer:ATTenuation:AUTO?",
        "attenuation_db": ":POWer:ATTenuation?",
        "preamplifier": ":POWer:GAIN:STATe?",
        "spectrum_span_hz": ":SPECtrum:FREQuency:SPAN?",
        "spectrum_rbw_auto": ":SPECtrum:BANDwidth:AUTO?",
        "spectrum_rbw_hz": ":SPECtrum:BANDwidth?",
        "spectrum_average": ":SPECtrum:AVERage?",
        "spectrum_fft_window": ":SPECtrum:FFT:WINDow?",
        "if_path_auto": ":IFPath:AUTO?",
        "if_path": ":IFPath?",
        "trigger_source": ":TRIGger:SOURce?",
        "transfer_format": ":FORMat:TRACe:DATA?",
    }
    state: dict[str, str] = {}
    for name, command in commands.items():
        state[name] = _query(
            instrument,
            command,
            timeout_ms=timeout_ms,
            log_callback=log_callback,
        )
    return state


def configure_uni_t_uts3036a_iq_spectrum_automatic_baseline(
    instrument: Any,
    config: UniTUts3036AIQSpectrumAutomaticConfig,
    *,
    log_callback: LogCallback | None = None,
    mode_switch_wait_s: float = 1.0,
) -> None:
    """按固定安全顺序进入IQ复频谱，并设置与扫描点无关的参数。"""
    timeout = config.control_timeout_ms
    _write(instrument, ":INITiate:CONTinuous OFF", timeout_ms=timeout, log_callback=log_callback)
    _write(instrument, ":INSTrument:SELect IQ", timeout_ms=timeout, log_callback=log_callback)
    time.sleep(float(mode_switch_wait_s))
    _write(instrument, ":CONFigure:SPECtrum", timeout_ms=timeout, log_callback=log_callback)
    time.sleep(float(mode_switch_wait_s))
    _write(
        instrument,
        f":FREQuency:CENTer {config.center_frequency_hz:.12g}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(
        instrument,
        f":POWer:ATTenuation:AUTO {'ON' if config.attenuation_auto else 'OFF'}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    if not config.attenuation_auto:
        _write(
            instrument,
            f":POWer:ATTenuation {int(config.attenuation_db)}",
            timeout_ms=timeout,
            log_callback=log_callback,
        )
    _write(
        instrument,
        f":POWer:GAIN:STATe {'ON' if config.preamplifier_enabled else 'OFF'}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(
        instrument,
        f":SPECtrum:AVERage {'ON' if config.average_enabled else 'OFF'}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(
        instrument,
        f":SPECtrum:FFT:WINDow {config.fft_window}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(
        instrument,
        f":TRIGger:SOURce {config.trigger_source}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(
        instrument,
        f":FORMat:TRACe:DATA {config.transfer_format}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    opc = _query(instrument, "*OPC?", timeout_ms=timeout, log_callback=log_callback)
    if opc != "1":
        raise RuntimeError(f"UTS3036A自动基准配置*OPC?未返回1：{opc}")


def apply_uni_t_uts3036a_iq_spectrum_scan_point(
    instrument: Any,
    point: IQRecordScanPoint,
    config: UniTUts3036AIQSpectrumAutomaticConfig,
    *,
    log_callback: LogCallback | None = None,
) -> dict[str, str]:
    """设置一个Span/RBW/IF组合，重新开启连续测量并回读全部关键参数。"""
    timeout = config.control_timeout_ms
    _write(instrument, ":INITiate:CONTinuous OFF", timeout_ms=timeout, log_callback=log_callback)
    _write(
        instrument,
        f":IFPath:AUTO {'ON' if point.if_path_auto else 'OFF'}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    if not point.if_path_auto:
        _write(
            instrument,
            f":IFPath {point.if_path}",
            timeout_ms=timeout,
            log_callback=log_callback,
        )
    _write(
        instrument,
        f":SPECtrum:FREQuency:SPAN {point.span_hz:.12g}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(instrument, ":SPECtrum:BANDwidth:AUTO OFF", timeout_ms=timeout, log_callback=log_callback)
    _write(
        instrument,
        f":SPECtrum:BANDwidth {point.rbw_hz:.12g}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    _write(
        instrument,
        f":SPECtrum:AVERage {'ON' if config.average_enabled else 'OFF'}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    # 在连续测量重新开启前等待所有静态参数写入完成。避免小RBW、长记录点下
    # *OPC?被连续扫描本身拖住。
    opc = _query(instrument, "*OPC?", timeout_ms=timeout, log_callback=log_callback)
    if opc != "1":
        raise RuntimeError(f"UTS3036A扫描点{point.name}的静态配置*OPC?未返回1：{opc}")
    _write(
        instrument,
        f":INITiate:CONTinuous {'ON' if config.final_continuous_state else 'OFF'}",
        timeout_ms=timeout,
        log_callback=log_callback,
    )
    return query_uni_t_uts3036a_iq_spectrum_scan_state(
        instrument,
        timeout_ms=timeout,
        log_callback=log_callback,
    )


def validate_uni_t_uts3036a_automatic_state(
    state: dict[str, str],
    *,
    expected_model: str,
    expected_serial_number: str,
    expected_firmware: str,
    expected_center_frequency_hz: float,
    center_tolerance_hz: float,
) -> None:
    identity = str(state["identity"])
    if expected_model.upper() not in identity.upper():
        raise RuntimeError(f"UTS3036A型号不匹配：{identity}")
    if expected_serial_number and expected_serial_number.upper() not in identity.upper():
        raise RuntimeError(f"UTS3036A序列号不匹配：{identity}")
    if expected_firmware and expected_firmware.upper() not in identity.upper():
        raise RuntimeError(f"UTS3036A固件版本不匹配：{identity}")
    if str(state["module"]).strip().strip('"').upper() != "IQ":
        raise RuntimeError(f"UTS3036A未进入IQ模块：{state['module']}")
    if "SPECTRUM" not in str(state["configuration"]).strip().strip('"').upper():
        raise RuntimeError(f"UTS3036A未进入复频谱测量：{state['configuration']}")
    center = float(state["center_frequency_hz"])
    if abs(center - expected_center_frequency_hz) > center_tolerance_hz:
        raise RuntimeError(
            f"UTS3036A中心频率回读不符：{center} Hz，期望{expected_center_frequency_hz} Hz"
        )
    if _normalize_on_off(state["spectrum_average"]):
        raise RuntimeError("UTS3036A复频谱平均未关闭")


def acquire_uni_t_uts3036a_scan_capture(
    instrument: Any,
    capture_config: UniTUts3036AIQSpectrumConfig,
) -> UniTUts3036AIQSpectrumCapture:
    return acquire_uni_t_uts3036a_iq_spectrum(instrument, capture_config)


_UTS3036A_UNDOCUMENTED_ERROR_QUERIES = {
    ":SYSTEM:ERROR?",
    ":SYST:ERR?",
    "SYSTEM:ERROR?",
    "SYST:ERR?",
}


def drain_uni_t_uts3036a_scan_errors(
    instrument: Any,
    config: UniTUts3036AIQSpectrumAutomaticConfig,
) -> list[str]:
    """读取IQ流程错误状态；禁用项和未文档化查询不发送到真机。

    UTS3036A V1.04.0079及当前编程手册没有定义
    ``:SYSTem:ERRor?``。V8默认配置使用``DISABLED``，必须在调用
    通用``read_error_codes``前拦截，否则字符串``DISABLED``本身会被
    当作SCPI命令发送并制造新的``-113 Undefined header``。
    """
    normalized = str(config.error_query or "").strip().upper().replace(" ", "")
    if normalized in {"", "NONE", "DISABLED", "UNSUPPORTED"}:
        return []
    if normalized in _UTS3036A_UNDOCUMENTED_ERROR_QUERIES:
        return []
    return read_error_codes(
        instrument,
        config.error_query,
        max_reads=config.maximum_error_reads,
    )
