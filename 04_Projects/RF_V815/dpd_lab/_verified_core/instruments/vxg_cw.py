# -*- coding: utf-8 -*-
"""VXG安全CW：Keysight M9484C VXG矢量信号发生器LAN与安全CW控制。

运行入口：
    python steps/01_single_instrument/step01_vxg.py

使用配置：
    config/keysight_m9484c_vxg_instrument.yaml
    config/keysight_m9484c_vxg_safe_cw.yaml
    config/project_safety.yaml

本步骤的边界：
    1. 验证实验交换机LAN、VXI-11和PyVISA-py连接；
    2. 查询*IDN?、*OPT?和RF通道数；
    3. 强制关闭通道1 RF输出；
    4. 关闭输出调制、I/Q调制和脉冲调制；
    5. 设置通道1为13.56 MHz、-30 dBm固定连续波模式；
    6. 回读参数、读取SCPI错误队列并保存元数据；
    7. 默认不打开RF输出，结束时再次强制关闭。

本步骤不实现：
    - 任意I/Q文件上传；
    - 波形选择和循环回放；
    - 采样率、波形标度与标记配置；
    - 与示波器或频谱仪的联合采集。

安全说明：
    当前只允许低功率仪器验证，不连接约500 W功率放大器。代码不执行
    *RST，不修改用户功率限制、校准数据、参考源或持久化系统设置。
"""

from __future__ import annotations

import sys
import time
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dpd_lab._verified_core.common.config import (
    get_keysight_m9484c_vxg_instrument_config,
    get_keysight_m9484c_vxg_safe_cw_config,
    get_project_safety_config,
)
from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource


@dataclass(frozen=True)
class KeysightM9484CVXGRuntimeConfig:
    """Keysight M9484C VXG VXG安全CW运行时配置。"""

    resource: str
    visa_backend: str
    timeout_ms: int
    expected_model: str
    expected_serial_number: str
    expected_firmware_version: str
    expected_options: tuple[str, ...]
    expected_rf_channel_count: int
    rf_channel: int
    frequency_hz: float
    safe_start_power_dbm: float
    enable_rf_output: bool
    rf_on_dwell_s: float
    disable_output_modulation: bool
    disable_iq_modulation: bool
    disable_pulse_modulation: bool
    frequency_mode: str
    power_mode: str
    frequency_tolerance_hz: float
    power_tolerance_db: float
    error_query: str
    hard_limit_dbm: float
    termination_confirmed: bool
    require_rf_off_at_start: bool
    require_rf_off_at_exit: bool
    require_error_queue_clear: bool


def load_keysight_m9484c_vxg_runtime_config() -> KeysightM9484CVXGRuntimeConfig:
    """合并Keysight M9484C VXG连接、CW和项目安全配置。"""
    instrument_config = get_keysight_m9484c_vxg_instrument_config()
    safe_cw_config = get_keysight_m9484c_vxg_safe_cw_config()
    low_power_safety = get_project_safety_config()["low_power"]

    return KeysightM9484CVXGRuntimeConfig(
        resource=str(instrument_config["resource"]),
        visa_backend=str(instrument_config["visa_backend"]),
        timeout_ms=int(instrument_config["timeout_ms"]),
        expected_model=str(instrument_config["expected_idn_contains"]),
        expected_serial_number=str(instrument_config["serial_number"]),
        expected_firmware_version=str(instrument_config["firmware_version"]),
        expected_options=tuple(
            str(value) for value in instrument_config["installed_options"]
        ),
        expected_rf_channel_count=int(
            instrument_config["expected_rf_channel_count"]
        ),
        rf_channel=int(safe_cw_config["rf_channel"]),
        frequency_hz=float(safe_cw_config["center_frequency_hz"]),
        safe_start_power_dbm=float(safe_cw_config["safe_start_power_dbm"]),
        enable_rf_output=bool(safe_cw_config["enable_rf_output"]),
        rf_on_dwell_s=float(safe_cw_config["rf_on_dwell_s"]),
        disable_output_modulation=bool(
            safe_cw_config["disable_output_modulation"]
        ),
        disable_iq_modulation=bool(
            safe_cw_config["disable_iq_modulation"]
        ),
        disable_pulse_modulation=bool(
            safe_cw_config["disable_pulse_modulation"]
        ),
        frequency_mode=str(safe_cw_config["frequency_mode"]).upper(),
        power_mode=str(safe_cw_config["power_mode"]).upper(),
        frequency_tolerance_hz=float(
            safe_cw_config["frequency_tolerance_hz"]
        ),
        power_tolerance_db=float(safe_cw_config["power_tolerance_db"]),
        error_query=str(safe_cw_config["error_query"]),
        hard_limit_dbm=float(
            low_power_safety["keysight_m9484c_vxg_hard_limit_dbm"]
        ),
        termination_confirmed=bool(low_power_safety["termination_confirmed"]),
        require_rf_off_at_start=bool(
            low_power_safety["require_rf_off_at_start"]
        ),
        require_rf_off_at_exit=bool(
            low_power_safety["require_rf_off_at_exit"]
        ),
        require_error_queue_clear=bool(
            low_power_safety["require_error_queue_clear"]
        ),
    )


def validate_keysight_m9484c_vxg_config(
    config: KeysightM9484CVXGRuntimeConfig,
) -> None:
    """在连接真机前检查Keysight M9484C VXG配置和低功率限制。"""
    if not config.resource.strip():
        raise ValueError("Keysight M9484C VXG VISA资源字符串为空")
    if config.timeout_ms <= 0:
        raise ValueError("Keysight M9484C VXG通信超时必须大于0 ms")
    if config.rf_channel < 1:
        raise ValueError("Keysight M9484C VXG RF通道编号必须从1开始")
    if config.frequency_hz <= 0:
        raise ValueError("Keysight M9484C VXG目标频率必须大于0 Hz")
    if config.safe_start_power_dbm > config.hard_limit_dbm:
        raise RuntimeError(
            "Keysight M9484C VXG安全起始功率超过项目低功率硬上限："
            f"{config.safe_start_power_dbm} dBm > {config.hard_limit_dbm} dBm"
        )
    if config.frequency_mode != "CW":
        raise ValueError("VXG安全CW频率模式必须为CW")
    if config.power_mode not in {"FIX", "FIXED"}:
        raise ValueError("VXG安全CW功率模式必须为FIX或FIXED")
    if config.rf_on_dwell_s < 0:
        raise ValueError("RF输出保持时间不能为负数")
    if config.enable_rf_output and not config.termination_confirmed:
        raise RuntimeError(
            "YAML请求打开Keysight M9484C VXG RF输出，但"
            "project_safety.yaml中的termination_confirmed仍为false。"
            "请先连接可靠50 Ω低功率终端或安全测量链路。"
        )


def parse_keysight_m9484c_vxg_scpi_error_code(response: str) -> int:
    """解析0,"No error"和-113,"Undefined header"等错误返回。"""
    first_field = response.strip().replace("+", "").split(",", maxsplit=1)[0]
    return int(float(first_field.strip()))


def read_keysight_m9484c_vxg_error_queue(
    instrument: Any,
    command: str,
    logger: RunLogger,
    max_reads: int = 30,
) -> list[str]:
    """连续读取Keysight M9484C VXG错误队列，直到返回错误码0。"""
    responses: list[str] = []

    for _ in range(max_reads):
        response = instrument.query(command).strip()
        responses.append(response)
        code = parse_keysight_m9484c_vxg_scpi_error_code(response)

        logger.write(
            "检查Keysight M9484C VXG SCPI错误队列",
            level="OK" if code == 0 else "ERROR",
            command=command,
            actual=response,
        )

        if code == 0:
            return responses

    raise RuntimeError(
        f"连续读取{max_reads}次后错误队列仍未清零：{responses}"
    )


def _normalize_on_off_response(response: str) -> str:
    """把ON/OFF、1/0统一为字符串1或0。"""
    text = response.strip().upper()
    if text in {"1", "ON"}:
        return "1"
    if text in {"0", "OFF"}:
        return "0"
    raise ValueError(f"无法识别开关状态返回：{response}")


def _query_float(instrument: Any, command: str) -> float:
    """执行SCPI查询并转换为浮点数。"""
    return float(instrument.query(command).strip())


def set_keysight_m9484c_vxg_channel_rf_output(
    instrument: Any,
    rf_channel: int,
    enabled: bool,
    logger: RunLogger,
) -> str:
    """设置并回读指定Keysight M9484C VXG RF通道输出状态。"""
    state_text = "ON" if enabled else "OFF"
    command = f":SOURce:RF{rf_channel}:OUTPut {state_text}"
    query = f":SOURce:RF{rf_channel}:OUTPut?"
    instrument.write(command)
    actual = _normalize_on_off_response(instrument.query(query))
    expected = "1" if enabled else "0"

    logger.write(
        "设置Keysight M9484C VXG通道RF输出",
        level="OK" if actual == expected else "ERROR",
        command=command,
        requested=expected,
        actual=actual,
    )

    if actual != expected:
        raise RuntimeError(
            f"Keysight M9484C VXG RF{rf_channel}输出状态校验失败："
            f"期望{expected}，实际{actual}"
        )
    return actual


def force_keysight_m9484c_vxg_all_physical_channels_off(
    instrument: Any,
    rf_channel_count: int,
    logger: RunLogger,
) -> dict[int, str]:
    """逐一关闭全部物理RF通道，避免多通道仪器残留通道输出状态。"""
    states: dict[int, str] = {}
    for channel in range(1, rf_channel_count + 1):
        states[channel] = set_keysight_m9484c_vxg_channel_rf_output(
            instrument, channel, False, logger
        )
    return states


def set_keysight_m9484c_vxg_all_rf_outputs(
    instrument: Any,
    enabled: bool,
    logger: RunLogger,
) -> str:
    """设置多通道Keysight M9484C VXG的RF Out (All)主开关。"""
    state_text = "ON" if enabled else "OFF"
    command = f":SOURce:RFALL:OUTPut {state_text}"
    query = ":SOURce:RFALL:OUTPut?"
    instrument.write(command)
    actual = _normalize_on_off_response(instrument.query(query))
    expected = "1" if enabled else "0"

    logger.write(
        "设置Keysight M9484C VXG全部RF输出主开关",
        level="OK" if actual == expected else "ERROR",
        command=command,
        requested=expected,
        actual=actual,
    )

    if actual != expected:
        raise RuntimeError(
            "Keysight M9484C VXG RF Out (All)状态校验失败："
            f"期望{expected}，实际{actual}"
        )
    return actual


def set_keysight_m9484c_vxg_modulation_state(
    instrument: Any,
    rf_channel: int,
    command_suffix: str,
    enabled: bool,
    action: str,
    logger: RunLogger,
) -> str:
    """设置并回读输出调制、I/Q调制或脉冲调制状态。"""
    state_text = "ON" if enabled else "OFF"
    base = f":SOURce:RF{rf_channel}:{command_suffix}"
    command = f"{base} {state_text}"
    query = f"{base}?"
    instrument.write(command)
    actual = _normalize_on_off_response(instrument.query(query))
    expected = "1" if enabled else "0"

    logger.write(
        action,
        level="OK" if actual == expected else "ERROR",
        command=command,
        requested=expected,
        actual=actual,
    )

    if actual != expected:
        raise RuntimeError(f"{action}校验失败：期望{expected}，实际{actual}")
    return actual


def query_keysight_m9484c_vxg_capabilities(
    instrument: Any,
    logger: RunLogger,
) -> dict[str, Any]:
    """查询Keysight M9484C VXG身份、选件和可用RF通道数。"""
    idn = instrument.query("*IDN?").strip()
    options_text = instrument.query("*OPT?").strip()
    options = tuple(
        item.strip() for item in options_text.split(",") if item.strip()
    )
    rf_channel_count = int(float(instrument.query(":SOURce:RF:COUNt?").strip()))

    logger.write(
        "查询Keysight M9484C VXG仪器身份",
        level="OK",
        command="*IDN?",
        actual=idn,
    )
    logger.write(
        "查询Keysight M9484C VXG已安装选件",
        level="OK",
        command="*OPT?",
        actual=options_text,
    )
    logger.write(
        "查询Keysight M9484C VXG RF通道数",
        level="OK",
        command=":SOURce:RF:COUNt?",
        actual=str(rf_channel_count),
    )

    return {
        "idn": idn,
        "options": options,
        "options_text": options_text,
        "rf_channel_count": rf_channel_count,
    }


def read_keysight_m9484c_vxg_channel_state(
    instrument: Any,
    rf_channel: int,
) -> dict[str, Any]:
    """读取Keysight M9484C VXG指定RF通道的关键非破坏性状态。"""
    return {
        "rf_output": _normalize_on_off_response(
            instrument.query(f":SOURce:RF{rf_channel}:OUTPut?")
        ),
        "output_modulation": _normalize_on_off_response(
            instrument.query(f":SOURce:RF{rf_channel}:OUTPut:MODulation?")
        ),
        "iq_modulation": _normalize_on_off_response(
            instrument.query(f":SOURce:RF{rf_channel}:DM:STATe?")
        ),
        "pulse_modulation": _normalize_on_off_response(
            instrument.query(f":SOURce:RF{rf_channel}:PULM:STATe?")
        ),
        "frequency_mode": instrument.query(
            f":SOURce:RF{rf_channel}:FREQuency:MODE?"
        ).strip(),
        "power_mode": instrument.query(
            f":SOURce:RF{rf_channel}:POWer:MODE?"
        ).strip(),
        "frequency_hz": _query_float(
            instrument, f":SOURce:RF{rf_channel}:FREQuency?"
        ),
        "power_dbm": _query_float(
            instrument, f":SOURce:RF{rf_channel}:POWer?"
        ),
    }


def configure_keysight_m9484c_vxg_safe_cw(
    instrument: Any,
    config: KeysightM9484CVXGRuntimeConfig,
    rf_channel_count: int,
    logger: RunLogger,
) -> dict[str, Any]:
    """把Keysight M9484C VXG通道1配置为RF关闭的安全连续波状态。"""
    channel = config.rf_channel

    # 多通道VXG存在RF Out (All)主开关。当前Option 001通常返回单通道，
    # 只有真机查询结果大于1时才操作主开关，避免单通道固件兼容问题。
    all_output_state = "not_applicable"
    if rf_channel_count > 1:
        all_output_state = set_keysight_m9484c_vxg_all_rf_outputs(
            instrument, False, logger
        )

    physical_channel_states = (
        force_keysight_m9484c_vxg_all_physical_channels_off(
            instrument, rf_channel_count, logger
        )
    )

    if config.disable_output_modulation:
        set_keysight_m9484c_vxg_modulation_state(
            instrument,
            channel,
            "OUTPut:MODulation",
            False,
            "关闭Keysight M9484C VXG输出调制总开关",
            logger,
        )
    if config.disable_iq_modulation:
        set_keysight_m9484c_vxg_modulation_state(
            instrument,
            channel,
            "DM:STATe",
            False,
            "关闭Keysight M9484C VXG I/Q调制",
            logger,
        )
    if config.disable_pulse_modulation:
        set_keysight_m9484c_vxg_modulation_state(
            instrument,
            channel,
            "PULM:STATe",
            False,
            "关闭Keysight M9484C VXG脉冲调制",
            logger,
        )

    # 明确切换到固定频率和固定功率模式。当前固件A.16.30.01支持
    # FREQuency:MODE CW和POWer:MODE FIXed命令。
    frequency_mode_command = (
        f":SOURce:RF{channel}:FREQuency:MODE {config.frequency_mode}"
    )
    instrument.write(frequency_mode_command)
    actual_frequency_mode = instrument.query(
        f":SOURce:RF{channel}:FREQuency:MODE?"
    ).strip().upper()
    frequency_mode_ok = actual_frequency_mode.startswith("CW")
    logger.write(
        "设置Keysight M9484C VXG固定频率模式",
        level="OK" if frequency_mode_ok else "ERROR",
        command=frequency_mode_command,
        requested="CW",
        actual=actual_frequency_mode,
    )
    if not frequency_mode_ok:
        raise RuntimeError(f"频率模式回读异常：{actual_frequency_mode}")

    power_mode_command = f":SOURce:RF{channel}:POWer:MODE FIXed"
    instrument.write(power_mode_command)
    actual_power_mode = instrument.query(
        f":SOURce:RF{channel}:POWer:MODE?"
    ).strip().upper()
    power_mode_ok = actual_power_mode.startswith("FIX")
    logger.write(
        "设置Keysight M9484C VXG固定功率模式",
        level="OK" if power_mode_ok else "ERROR",
        command=power_mode_command,
        requested="FIX",
        actual=actual_power_mode,
    )
    if not power_mode_ok:
        raise RuntimeError(f"功率模式回读异常：{actual_power_mode}")

    frequency_command = (
        f":SOURce:RF{channel}:FREQuency {config.frequency_hz:.12g} HZ"
    )
    instrument.write(frequency_command)
    actual_frequency_hz = _query_float(
        instrument, f":SOURce:RF{channel}:FREQuency?"
    )
    frequency_error_hz = actual_frequency_hz - config.frequency_hz
    frequency_ok = abs(frequency_error_hz) <= config.frequency_tolerance_hz
    logger.write(
        "设置Keysight M9484C VXG连续波频率",
        level="OK" if frequency_ok else "ERROR",
        command=frequency_command,
        requested=f"{config.frequency_hz:.6f} Hz",
        actual=f"{actual_frequency_hz:.6f} Hz",
        message=f"误差={frequency_error_hz:.6f} Hz",
    )
    if not frequency_ok:
        raise RuntimeError(
            f"Keysight M9484C VXG频率回读误差超限：{frequency_error_hz} Hz"
        )

    power_command = (
        f":SOURce:RF{channel}:POWer {config.safe_start_power_dbm:.6f} DBM"
    )
    instrument.write(power_command)
    actual_power_dbm = _query_float(
        instrument, f":SOURce:RF{channel}:POWer?"
    )
    power_error_db = actual_power_dbm - config.safe_start_power_dbm
    power_ok = abs(power_error_db) <= config.power_tolerance_db
    logger.write(
        "设置Keysight M9484C VXG安全起始功率",
        level="OK" if power_ok else "ERROR",
        command=power_command,
        requested=f"{config.safe_start_power_dbm:.3f} dBm",
        actual=f"{actual_power_dbm:.3f} dBm",
        message=f"误差={power_error_db:.6f} dB",
    )
    if not power_ok:
        raise RuntimeError(
            f"Keysight M9484C VXG功率回读误差超限：{power_error_db} dB"
        )

    opc = instrument.query("*OPC?").strip()
    logger.write(
        "等待Keysight M9484C VXG配置完成",
        level="OK" if opc == "1" else "ERROR",
        command="*OPC?",
        requested="1",
        actual=opc,
    )
    if opc != "1":
        raise RuntimeError(f"Keysight M9484C VXG *OPC?返回异常：{opc}")

    final_state = read_keysight_m9484c_vxg_channel_state(
        instrument, channel
    )
    return {
        "rf_channel": channel,
        "rf_channel_count": rf_channel_count,
        "rf_all_output": all_output_state,
        "physical_channel_output_states": physical_channel_states,
        "frequency_hz": actual_frequency_hz,
        "frequency_error_hz": frequency_error_hz,
        "power_dbm": actual_power_dbm,
        "power_error_db": power_error_db,
        "channel_state": final_state,
    }


def run_keysight_m9484c_vxg_optional_low_power_output(
    instrument: Any,
    config: KeysightM9484CVXGRuntimeConfig,
    rf_channel_count: int,
    logger: RunLogger,
) -> dict[str, Any]:
    """在三重安全条件满足时短暂打开低功率RF，随后强制关闭。"""
    if not config.enable_rf_output:
        logger.write(
            "跳过Keysight M9484C VXG RF输出打开",
            level="OK",
            message="默认安全模式只设置和回读13.56 MHz、-30 dBm，不发射RF。",
        )
        return {"executed": False}

    # 多通道仪器在打开RF Out (All)前，先逐一关闭全部物理通道，
    # 然后只打开目标通道，避免其他通道因保留ON状态而意外发射。
    force_keysight_m9484c_vxg_all_physical_channels_off(
        instrument, rf_channel_count, logger
    )
    if rf_channel_count > 1:
        set_keysight_m9484c_vxg_all_rf_outputs(instrument, True, logger)
    set_keysight_m9484c_vxg_channel_rf_output(
        instrument, config.rf_channel, True, logger
    )

    logger.write(
        "保持Keysight M9484C VXG低功率RF输出",
        level="OK",
        requested=f"{config.rf_on_dwell_s:.3f} s",
        actual=f"{config.rf_on_dwell_s:.3f} s",
        message="只用于已经确认的50 Ω低功率终端或安全测量链路。",
    )
    time.sleep(config.rf_on_dwell_s)

    set_keysight_m9484c_vxg_channel_rf_output(
        instrument, config.rf_channel, False, logger
    )
    if rf_channel_count > 1:
        set_keysight_m9484c_vxg_all_rf_outputs(instrument, False, logger)

    return {
        "executed": True,
        "dwell_s": config.rf_on_dwell_s,
        "power_dbm": config.safe_start_power_dbm,
    }


def write_keysight_m9484c_vxg_metadata(
    path: Path,
    metadata: dict[str, Any],
) -> None:
    """把VXG安全CW运行结果保存为UTF-8 YAML。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(
            metadata,
            file,
            allow_unicode=True,
            sort_keys=False,
        )


def main() -> int:
    """执行Keysight M9484C VXG VXG安全CW安全连接与CW配置。"""
    config = load_keysight_m9484c_vxg_runtime_config()
    validate_keysight_m9484c_vxg_config(config)

    run_id = datetime.now().strftime(
        "%Y%m%d_%H%M%S_step01_vxg_safe_cw"
    )
    log_dir = (
        get_named_result_dir("logs")
        / "keysight_m9484c_vxg"
        / run_id
    )
    metadata_dir = (
        get_named_result_dir("metadata") / "keysight_m9484c_vxg"
    )
    metadata_path = metadata_dir / f"{run_id}.yaml"

    logger = RunLogger(log_dir, "keysight_m9484c_vxg")
    rm = None
    instrument = None
    rf_channel_count = 1

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": "VXG安全CW_Keysight_M9484C_VXG_LAN_And_Safe_CW",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "config": asdict(config),
        "identity": {},
        "configured": {},
        "optional_rf_output": {},
        "final_rf_state": "unknown",
        "error_queue": [],
        "error": "",
        "note": (
            "本步骤只验证Keysight M9484C VXG的LAN、身份、选件、"
            "RF通道数和安全CW控制；任意I/Q上传留到后续步骤。"
        ),
    }

    logger.write(
        "程序启动",
        message=(
            f"资源={config.resource}，后端={config.visa_backend}，"
            f"RF通道={config.rf_channel}，RF允许={config.enable_rf_output}"
        ),
    )

    exit_code = 1

    try:
        rm, instrument = open_visa_resource(
            config.resource,
            config.visa_backend,
            config.timeout_ms,
        )
        logger.write(
            "打开Keysight M9484C VXG VISA资源",
            level="OK",
            requested=config.resource,
            actual=config.resource,
        )

        # 安全优先：在查询其他信息前先关闭当前配置的RF通道。
        if config.require_rf_off_at_start:
            set_keysight_m9484c_vxg_channel_rf_output(
                instrument, config.rf_channel, False, logger
            )

        capabilities = query_keysight_m9484c_vxg_capabilities(
            instrument, logger
        )
        metadata["identity"] = capabilities
        rf_channel_count = int(capabilities["rf_channel_count"])

        idn = str(capabilities["idn"])
        if config.expected_model.upper() not in idn.upper():
            raise RuntimeError(
                f"连接对象不是预期Keysight M9484C VXG：{idn}"
            )
        if config.expected_serial_number and (
            config.expected_serial_number.upper() not in idn.upper()
        ):
            raise RuntimeError(
                "Keysight M9484C VXG序列号与面板记录不一致："
                f"预期{config.expected_serial_number}，实际{idn}"
            )

        missing_options = sorted(
            set(config.expected_options) - set(capabilities["options"])
        )
        if missing_options:
            logger.write(
                "Keysight M9484C VXG选件与面板记录存在差异",
                level="WARNING",
                requested=",".join(config.expected_options),
                actual=str(capabilities["options_text"]),
                message=f"未在*OPT?返回中找到：{missing_options}",
            )

        if rf_channel_count != config.expected_rf_channel_count:
            logger.write(
                "Keysight M9484C VXG RF通道数与面板选件预期不同",
                level="WARNING",
                requested=str(config.expected_rf_channel_count),
                actual=str(rf_channel_count),
                message="继续按真机查询结果执行安全关闭和配置。",
            )
        if config.rf_channel > rf_channel_count:
            raise RuntimeError(
                f"请求RF通道{config.rf_channel}，但真机只有{rf_channel_count}个RF通道"
            )

        if config.require_rf_off_at_start:
            force_keysight_m9484c_vxg_all_physical_channels_off(
                instrument, rf_channel_count, logger
            )
            if rf_channel_count > 1:
                set_keysight_m9484c_vxg_all_rf_outputs(
                    instrument, False, logger
                )

        metadata["configured"] = configure_keysight_m9484c_vxg_safe_cw(
            instrument,
            config,
            rf_channel_count,
            logger,
        )

        metadata["optional_rf_output"] = (
            run_keysight_m9484c_vxg_optional_low_power_output(
                instrument,
                config,
                rf_channel_count,
                logger,
            )
        )

        metadata["error_queue"] = read_keysight_m9484c_vxg_error_queue(
            instrument,
            config.error_query,
            logger,
        )
        if config.require_error_queue_clear:
            final_error_code = parse_keysight_m9484c_vxg_scpi_error_code(
                metadata["error_queue"][-1]
            )
            if final_error_code != 0:
                raise RuntimeError(
                    f"Keysight M9484C VXG最终错误队列未清零：{metadata['error_queue']}"
                )

        metadata["status"] = "success"
        logger.write(
            "Keysight M9484C VXG VXG安全CW执行成功",
            level="OK",
            actual=(
                f"RF通道数={rf_channel_count}，"
                f"频率={metadata['configured']['frequency_hz']:.3f} Hz，"
                f"功率={metadata['configured']['power_dbm']:.3f} dBm"
            ),
        )
        exit_code = 0

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        logger.write(
            "用户中断Keysight M9484C VXG VXG安全CW",
            level="WARNING",
            message="检测到Ctrl+C，进入最终RF关闭流程。",
        )
        exit_code = 130

    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            "Keysight M9484C VXG VXG安全CW异常",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1

    finally:
        if instrument is not None:
            if config.require_rf_off_at_exit:
                try:
                    final_states = (
                        force_keysight_m9484c_vxg_all_physical_channels_off(
                            instrument, rf_channel_count, logger
                        )
                    )
                    metadata["final_rf_state"] = final_states
                    if rf_channel_count > 1:
                        set_keysight_m9484c_vxg_all_rf_outputs(
                            instrument, False, logger
                        )
                except Exception as shutdown_error:
                    metadata["final_rf_state"] = "shutdown_failed"
                    logger.write(
                        "最终关闭Keysight M9484C VXG RF输出失败",
                        level="ERROR",
                        actual=(
                            f"{type(shutdown_error).__name__}: {shutdown_error}"
                        ),
                        message=(
                            "请立即在Keysight M9484C VXG前面板手动关闭RF输出。"
                        ),
                    )
                    try:
                        instrument.write(
                            f":SOURce:RF{config.rf_channel}:OUTPut OFF"
                        )
                    except Exception:
                        pass

            try:
                instrument.close()
                logger.write("关闭Keysight M9484C VXG仪器会话", level="OK")
            except Exception as close_error:
                logger.write(
                    "关闭Keysight M9484C VXG仪器会话失败",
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
        write_keysight_m9484c_vxg_metadata(metadata_path, metadata)
        logger.write(
            "保存Keysight M9484C VXG VXG安全CW元数据",
            level="OK",
            actual=str(metadata_path),
        )
        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
