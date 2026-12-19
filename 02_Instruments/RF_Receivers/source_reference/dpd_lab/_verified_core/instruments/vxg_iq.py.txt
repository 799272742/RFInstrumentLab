# -*- coding: utf-8 -*-
"""Keysight M9484C VXG任意I/Q能力诊断、CSV上传与波形选择控制。

对应步骤：
    Step01/iq_capability：能力和内存只读诊断，RF保持关闭；
    Step01/iq_upload：生成并上传小型CSV I/Q文件，RF保持关闭；
    联合I/Q链路验收由Step06负责。

官方实现依据：
    - M9484C支持CSV/TXT文件，每行前两列为I、Q浮点数；
    - :MMEMory:DATA可使用IEEE二进制块把文件写入非易失存储；
    - NVCSVWFM1对应Channel 1的Waveforms/Channel1目录；
    - :SOURce:GROup1:SIGNal1:MODE WAVeform选择波形文件模式；
    - :SOURce:GROup1:SIGNal1:WAVeform选择文件；
    - Signal Enable与RF Output是两层独立开关；
    - 真机固件A.16.30.01不支持MEMory:WAVeform:HEADer:DESCription，
      清理版不再发送该非必要命令。

借用设备保护：
    本模块只允许删除与本项目完全同名的单个文件，不允许使用删除全部波形、
    清空整个通道或修改网络配置的命令。
"""

from __future__ import annotations

import csv
import sys
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dpd_lab._verified_core.common.config import (
    get_keysight_m9484c_vxg_instrument_config,
    get_keysight_m9484c_vxg_iq_waveform_config,
    get_project_safety_config,
)
from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab.runtime.identity import canonical_label, canonical_stem
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource
from dpd_lab._verified_core.instruments.vxg_cw import (
    force_keysight_m9484c_vxg_all_physical_channels_off,
    query_keysight_m9484c_vxg_capabilities,
    read_keysight_m9484c_vxg_error_queue,
    parse_keysight_m9484c_vxg_scpi_error_code,
    set_keysight_m9484c_vxg_channel_rf_output,
)
from dpd_lab._verified_core.processing.vxg_waveform import (
    build_keysight_m9484c_vxg_ascii_iq_payload,
    calculate_keysight_m9484c_vxg_iq_waveform_metrics,
    generate_keysight_m9484c_vxg_complex_tone,
    save_keysight_m9484c_vxg_iq_local_files,
    validate_keysight_m9484c_vxg_iq_waveform_requirements,
)


@dataclass(frozen=True)
class KeysightM9484CVXGIQRuntimeConfig:
    """V8中VXG I/Q能力、上传和联合验证共用配置。"""

    resource: str
    visa_backend: str
    timeout_ms: int
    expected_model: str
    expected_serial_number: str
    rf_channel: int
    signal_group: int
    signal_index: int
    waveform_basename: str
    waveform_msus: str
    sample_rate_sps: float
    baseband_tone_hz: float
    duration_s: float
    amplitude_peak: float
    initial_phase_rad: float
    csv_decimal_places: int
    minimum_samples_project: int
    require_multiple_of_samples: int
    waveform_extension_method: str
    allow_nonvolatile_upload: bool
    delete_existing_same_name_before_upload: bool
    keep_uploaded_file_after_run: bool
    select_waveform_after_upload: bool
    set_waveform_header_sample_rate: bool
    set_waveform_header_rms: bool
    center_frequency_hz: float
    output_power_dbm: float
    enable_rf_output: bool
    physical_connection_confirmed: bool
    trigger_type: str
    continuous_mode: str
    delete_project_waveform_after_run: bool
    restore_vxg_signal_state_after_run: bool
    save_local_csv: bool
    save_local_npz: bool
    save_local_png: bool
    error_query_vxg: str
    maximum_error_reads: int
    hard_limit_dbm: float
    termination_confirmed: bool

    @property
    def instrument_file_spec(self) -> str:
        return f"{self.waveform_msus}:{self.waveform_basename}"

    @property
    def group_signal_prefix(self) -> str:
        return (
            f":SOURce:GROup{self.signal_group}:"
            f"SIGNal{self.signal_index}"
        )


def load_keysight_m9484c_vxg_iq_runtime_config() -> KeysightM9484CVXGIQRuntimeConfig:
    """合并VXG连接、VXG I/Q和项目低功率安全配置。"""
    instrument = get_keysight_m9484c_vxg_instrument_config()
    section = get_keysight_m9484c_vxg_iq_waveform_config()
    if not isinstance(section, dict):
        raise KeyError(
            "keysight_m9484c_vxg_iq_waveform.yaml中缺少"
            "keysight_m9484c_vxg_iq_waveform配置段"
        )
    low_power = get_project_safety_config()["low_power"]

    return KeysightM9484CVXGIQRuntimeConfig(
        resource=str(instrument["resource"]),
        visa_backend=str(instrument["visa_backend"]),
        timeout_ms=int(instrument["timeout_ms"]),
        expected_model=str(instrument["expected_idn_contains"]),
        expected_serial_number=str(instrument["serial_number"]),
        rf_channel=int(section["rf_channel"]),
        signal_group=int(section["signal_group"]),
        signal_index=int(section["signal_index"]),
        waveform_basename=str(section["waveform_basename"]),
        waveform_msus=str(section["waveform_msus"]).upper(),
        sample_rate_sps=float(section["sample_rate_sps"]),
        baseband_tone_hz=float(section["baseband_tone_hz"]),
        duration_s=float(section["duration_s"]),
        amplitude_peak=float(section["amplitude_peak"]),
        initial_phase_rad=float(section["initial_phase_rad"]),
        csv_decimal_places=int(section["csv_decimal_places"]),
        minimum_samples_project=int(section["minimum_samples_project"]),
        require_multiple_of_samples=int(section["require_multiple_of_samples"]),
        waveform_extension_method=str(section["waveform_extension_method"]).upper(),
        allow_nonvolatile_upload=bool(section["allow_nonvolatile_upload"]),
        delete_existing_same_name_before_upload=bool(
            section["delete_existing_same_name_before_upload"]
        ),
        keep_uploaded_file_after_run=bool(
            section["keep_uploaded_file_after_run"]
        ),
        select_waveform_after_upload=bool(section["select_waveform_after_upload"]),
        set_waveform_header_sample_rate=bool(
            section["set_waveform_header_sample_rate"]
        ),
        set_waveform_header_rms=bool(section["set_waveform_header_rms"]),
        center_frequency_hz=float(section["center_frequency_hz"]),
        output_power_dbm=float(section["output_power_dbm"]),
        enable_rf_output=bool(section["enable_rf_output"]),
        physical_connection_confirmed=bool(section["physical_connection_confirmed"]),
        trigger_type=str(section["trigger_type"]).upper(),
        continuous_mode=str(section["continuous_mode"]).upper(),
        delete_project_waveform_after_run=bool(
            section["delete_project_waveform_after_run"]
        ),
        restore_vxg_signal_state_after_run=bool(
            section["restore_vxg_signal_state_after_run"]
        ),
        save_local_csv=bool(section["save_local_csv"]),
        save_local_npz=bool(section["save_local_npz"]),
        save_local_png=bool(section["save_local_png"]),
        error_query_vxg=str(section["error_query_vxg"]),
        maximum_error_reads=int(section["maximum_error_reads"]),
        hard_limit_dbm=float(low_power["keysight_m9484c_vxg_hard_limit_dbm"]),
        termination_confirmed=bool(section["termination_confirmed"]),
    )


def validate_keysight_m9484c_vxg_iq_config(
    config: KeysightM9484CVXGIQRuntimeConfig,
) -> None:
    """在连接真机前校验文件名、采样率、功率和安全门。"""
    if not config.resource.strip():
        raise ValueError("Keysight M9484C VXG资源字符串为空")
    if config.timeout_ms <= 0:
        raise ValueError("Keysight M9484C VXG通信超时必须大于0")
    if config.rf_channel < 1 or config.signal_group < 1 or config.signal_index < 1:
        raise ValueError("RF通道、Signal Group和Signal编号必须从1开始")
    if not config.waveform_basename.isascii():
        raise ValueError("借用VXG波形文件名必须只包含ASCII字符")
    if any(char in config.waveform_basename for char in ',;:\\/'):
        raise ValueError("波形basename不得包含逗号、分号、冒号或路径分隔符")
    if config.waveform_msus != f"NVCSVWFM{config.rf_channel}":
        raise ValueError(
            "当前项目要求CSV波形写入与RF通道一致的NVCSVWFM<channel>目录"
        )
    if config.sample_rate_sps <= 0:
        raise ValueError("I/Q采样率必须大于0")
    if abs(config.baseband_tone_hz) >= config.sample_rate_sps / 2.0:
        raise ValueError("基带单音必须位于奈奎斯特频率以内")
    if config.output_power_dbm > config.hard_limit_dbm:
        raise RuntimeError(
            f"I/Q回放输出功率{config.output_power_dbm} dBm超过"
            f"项目低功率硬上限{config.hard_limit_dbm} dBm"
        )
    if config.enable_rf_output:
        if not config.physical_connection_confirmed:
            raise RuntimeError("I/Q回放请求打开RF，但physical_connection_confirmed仍为false")
        if not config.termination_confirmed:
            raise RuntimeError("I/Q回放请求打开RF，但termination_confirmed仍为false")
    if config.trigger_type not in {"CONTINUOUS", "CONT"}:
        raise ValueError("I/Q回放当前只允许CONTINUOUS连续回放")
    if config.continuous_mode not in {"FREE", "FREERUN", "FREE_RUN"}:
        raise ValueError("I/Q回放当前只允许FREE自由运行")


def normalize_keysight_m9484c_vxg_on_off(response: str) -> str:
    """把ON/OFF和1/0回读统一成1或0。"""
    text = str(response).strip().upper()
    if text in {"1", "ON"}:
        return "1"
    if text in {"0", "OFF"}:
        return "0"
    return text


def safe_query_keysight_m9484c_vxg(
    instrument: Any,
    command: str,
) -> dict[str, Any]:
    """能力诊断使用的安全查询；失败时记录异常而不中断其他查询。"""
    try:
        return {"supported": True, "response": instrument.query(command).strip(), "error": ""}
    except Exception as error:
        return {
            "supported": False,
            "response": "",
            "error": f"{type(error).__name__}: {error}",
        }


def capture_keysight_m9484c_vxg_iq_signal_state(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
) -> dict[str, str]:
    """读取VXG I/Q可能修改的VXG关键状态，后续按可用项恢复。"""
    prefix = config.group_signal_prefix
    queries = {
        "rf_output": f":SOURce:RF{config.rf_channel}:OUTPut?",
        "rf_frequency_hz": f":SOURce:RF{config.rf_channel}:FREQuency?",
        "rf_power_dbm": f":SOURce:RF{config.rf_channel}:POWer?",
        "output_modulation": f":SOURce:RF{config.rf_channel}:OUTPut:MODulation?",
        "iq_modulation": f":SOURce:RF{config.rf_channel}:DM:STATe?",
        "pulse_modulation": f":SOURce:RF{config.rf_channel}:PULM:STATe?",
        "signal_state": f"{prefix}?",
        "signal_mode": f"{prefix}:MODE?",
        "waveform_file": f"{prefix}:WAVeform?",
        "trigger_type": f"{prefix}:TRIGger:TYPE?",
        "continuous_mode": f"{prefix}:TRIGger:TYPE:CONTinuous?",
        "waveform_sample_rate_sps": f"{prefix}:WAVeform:SCLock:RATE?",
        # 该设置是全局导入行为。借用设备上修改前必须保存，结束后恢复。
        "waveform_extension_method": ":MEMory:IMPort:WEXTension?",
    }
    state: dict[str, str] = {}
    for name, command in queries.items():
        result = safe_query_keysight_m9484c_vxg(instrument, command)
        if result["supported"]:
            state[name] = str(result["response"])
    return state


def restore_keysight_m9484c_vxg_iq_signal_state(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
    state: dict[str, str],
) -> list[str]:
    """在RF关闭和Signal关闭前提下尽量恢复原始关键状态。"""
    warnings: list[str] = []
    prefix = config.group_signal_prefix

    def write(command: str, label: str) -> None:
        try:
            instrument.write(command)
        except Exception as error:
            warnings.append(f"恢复{label}失败：{type(error).__name__}: {error}")

    # 无论原始状态如何，恢复过程开头和结尾都保持RF关闭。
    write(f":SOURce:RF{config.rf_channel}:OUTPut OFF", "RF输出关闭")
    write(f"{prefix} OFF", "Signal关闭")

    if "waveform_extension_method" in state:
        write(
            f":MEMory:IMPort:WEXTension {state['waveform_extension_method']}",
            "波形扩展方法",
        )
    if "signal_mode" in state:
        write(f"{prefix}:MODE {state['signal_mode']}", "Signal模式")
    if "waveform_file" in state and state["waveform_file"].strip('"'):
        # 仅在原先确实选中过其他且仍存在的文件时恢复。VXG可能保留一个已经
        # 已被前序流程删除的“选中波形名称”；直接重新选择会向错误队列写入-256。
        original_file = state["waveform_file"].strip().strip('"')
        if original_file.upper() != config.instrument_file_spec.upper():
            try:
                memory_alias, original_basename = original_file.split(":", 1)
                catalog = instrument.query(
                    f':MMEMory:CATalog? "{memory_alias}:"'
                ).strip()
                if original_basename.upper() in catalog.upper():
                    write(f'{prefix}:WAVeform "{original_file}"', "原始波形文件")
            except ValueError:
                warnings.append(f"跳过无法解析的原始波形文件名：{original_file}")
            except Exception as error:
                warnings.append(
                    f"检查原始波形文件是否存在失败，已安全跳过恢复："
                    f"{type(error).__name__}: {error}"
                )
    if "waveform_sample_rate_sps" in state:
        write(
            f"{prefix}:WAVeform:SCLock:RATE {state['waveform_sample_rate_sps']}",
            "波形采样率",
        )
    if "trigger_type" in state:
        write(f"{prefix}:TRIGger:TYPE {state['trigger_type']}", "触发类型")
    if "continuous_mode" in state:
        write(
            f"{prefix}:TRIGger:TYPE:CONTinuous {state['continuous_mode']}",
            "连续触发模式",
        )
    if "rf_frequency_hz" in state:
        write(
            f":SOURce:RF{config.rf_channel}:FREQuency {state['rf_frequency_hz']}",
            "RF频率",
        )
    if "rf_power_dbm" in state:
        write(
            f":SOURce:RF{config.rf_channel}:POWer {state['rf_power_dbm']}",
            "RF功率",
        )
    # 借用设备安全底线：不恢复任何原先为ON的发射链状态。
    # 数值、波形选择和触发配置可以恢复，但最终Signal、调制和RF都保持OFF，
    # 防止后续有人误触RF按钮时立刻发射本项目波形。
    write(f"{prefix} OFF", "最终Signal关闭")
    write(
        f":SOURce:RF{config.rf_channel}:OUTPut:MODulation OFF",
        "最终输出调制关闭",
    )
    write(
        f":SOURce:RF{config.rf_channel}:DM:STATe OFF",
        "最终I/Q调制关闭",
    )
    write(
        f":SOURce:RF{config.rf_channel}:PULM:STATe OFF",
        "最终脉冲调制关闭",
    )
    write(f":SOURce:RF{config.rf_channel}:OUTPut OFF", "最终RF输出关闭")
    return warnings


def build_keysight_m9484c_vxg_ieee_block(payload: bytes) -> bytes:
    """构造SCPI IEEE 488.2确定长度二进制块。"""
    length_text = str(len(payload)).encode("ascii")
    return b"#" + str(len(length_text)).encode("ascii") + length_text + payload


def upload_keysight_m9484c_vxg_ascii_waveform(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
    payload: bytes,
    logger: RunLogger,
) -> dict[str, Any]:
    """把本项目唯一CSV文件上传到借用VXG的Channel 1非易失目录。"""
    if not config.allow_nonvolatile_upload:
        raise RuntimeError(
            "Step01（iq_upload）默认禁止写入借用VXG。确认后请把"
            "allow_nonvolatile_upload改为true。"
        )

    file_spec = config.instrument_file_spec
    if config.delete_existing_same_name_before_upload:
        # 先查目录，再只删除完全同名的项目文件。这样首次上传时不会因为
        # 文件不存在而向借用VXG错误队列写入-257。
        catalog = instrument.query(
            f':MMEMory:CATalog? "{config.waveform_msus}:"'
        ).strip()
        if config.waveform_basename.upper() in catalog.upper():
            delete_command = f':MMEMory:DELete "{file_spec}"'
            instrument.write(delete_command)
            delete_opc = instrument.query("*OPC?").strip()
            if delete_opc != "1":
                raise RuntimeError(
                    f"删除同名旧测试波形*OPC?异常：{delete_opc}"
                )
            logger.write(
                "删除Keysight M9484C VXG同名旧测试波形",
                level="OK",
                command=delete_command,
                actual=file_spec,
            )
        else:
            logger.write(
                "Keysight M9484C VXG中不存在同名旧测试波形",
                level="OK",
                actual=file_spec,
            )

    command_prefix = f':MMEMory:DATA "{file_spec}",'.encode("ascii")
    raw_command = command_prefix + build_keysight_m9484c_vxg_ieee_block(payload) + b"\n"
    instrument.write_raw(raw_command)
    opc = instrument.query("*OPC?").strip()
    if opc != "1":
        raise RuntimeError(f"Keysight M9484C VXG波形上传*OPC?异常：{opc}")

    logger.write(
        "上传Keysight M9484C VXG CSV I/Q波形",
        level="OK",
        command=f':MMEMory:DATA "{file_spec}",<IEEE_BLOCK>',
        requested=f"{len(payload)} bytes",
        actual=f"OPC={opc}",
    )

    if config.set_waveform_header_sample_rate:
        instrument.write(
            f':MEMory:WAVeform:HEADer:SAMPle:RATE "{file_spec}",'
            f"{config.sample_rate_sps:.12g}"
        )
    if config.set_waveform_header_rms:
        instrument.write(
            f':MEMory:WAVeform:HEADer:RMS "{file_spec}",'
            f"{config.amplitude_peak:.12g}"
        )
    instrument.query("*OPC?")

    file_size = int(float(instrument.query(f':MEMory:SIZE? "{file_spec}"').strip()))
    if file_size <= 0:
        raise RuntimeError(f"上传后文件大小异常：{file_size}")

    catalog = instrument.query(f':MMEMory:CATalog? "{config.waveform_msus}:"').strip()
    return {
        "instrument_file_spec": file_spec,
        "payload_bytes": len(payload),
        "instrument_file_size_bytes": file_size,
        "catalog": catalog,
    }


def configure_keysight_m9484c_vxg_uploaded_waveform_off(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
    logger: RunLogger,
) -> dict[str, str]:
    """选择已上传波形并校验采样率，但保持Signal、调制和RF关闭。"""
    prefix = config.group_signal_prefix
    file_spec = config.instrument_file_spec

    set_keysight_m9484c_vxg_channel_rf_output(
        instrument, config.rf_channel, False, logger
    )
    instrument.write(f"{prefix} OFF")
    instrument.write(f":SOURce:RF{config.rf_channel}:OUTPut:MODulation OFF")
    instrument.write(f":SOURce:RF{config.rf_channel}:DM:STATe OFF")
    instrument.write(f"{prefix}:MODE WAVeform")
    instrument.write(f'{prefix}:WAVeform "{file_spec}"')
    instrument.write(
        f"{prefix}:WAVeform:SCLock:RATE {config.sample_rate_sps:.12g}"
    )
    instrument.write(f"{prefix}:TRIGger:TYPE CONTinuous")
    instrument.write(f"{prefix}:TRIGger:TYPE:CONTinuous FREE")
    opc = instrument.query("*OPC?").strip()
    if opc != "1":
        raise RuntimeError(f"Keysight M9484C VXG选择波形*OPC?异常：{opc}")

    selected = instrument.query(f"{prefix}:WAVeform?").strip()
    mode = instrument.query(f"{prefix}:MODE?").strip()
    sample_rate = instrument.query(f"{prefix}:WAVeform:SCLock:RATE?").strip()
    signal_state = normalize_keysight_m9484c_vxg_on_off(
        instrument.query(f"{prefix}?")
    )
    rf_state = normalize_keysight_m9484c_vxg_on_off(
        instrument.query(f":SOURce:RF{config.rf_channel}:OUTPut?")
    )

    if signal_state != "0" or rf_state != "0":
        raise RuntimeError(
            f"Step01（iq_upload）结束时Signal/RF必须为0，实际{signal_state}/{rf_state}"
        )

    logger.write(
        "选择Keysight M9484C VXG测试I/Q波形并保持输出关闭",
        level="OK",
        requested=file_spec,
        actual=(
            f"selected={selected}, mode={mode}, sample_rate={sample_rate}, "
            f"signal={signal_state}, rf={rf_state}"
        ),
    )
    return {
        "selected_waveform": selected,
        "signal_mode": mode,
        "sample_rate_sps": sample_rate,
        "signal_state": signal_state,
        "rf_output_state": rf_state,
    }


def delete_keysight_m9484c_vxg_project_waveform(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
    logger: Optional[RunLogger] = None,
) -> bool:
    """只删除本项目唯一同名NVM文件，不清空其他波形。

    删除前先查询对应目录。文件已经不存在时直接视为清理完成，避免向
    VXG错误队列写入``File name not found``。调用方应先关闭RF、Signal和
    调制，并恢复上传前的波形选择。
    """
    command = f':MMEMory:DELete "{config.instrument_file_spec}"'
    try:
        catalog = instrument.query(
            f':MMEMory:CATalog? "{config.waveform_msus}:"'
        ).strip()
        if config.waveform_basename.upper() not in catalog.upper():
            if logger is not None:
                logger.write(
                    "Keysight M9484C VXG项目波形已不存在",
                    level="OK",
                    actual=config.instrument_file_spec,
                )
            return True
        instrument.write(command)
        opc = instrument.query("*OPC?").strip()
        if opc != "1":
            raise RuntimeError(f"删除项目波形*OPC?异常：{opc}")
        if logger is not None:
            logger.write(
                "删除Keysight M9484C VXG项目波形",
                level="OK",
                command=command,
                actual=config.instrument_file_spec,
            )
        return True
    except Exception as error:
        if logger is not None:
            logger.write(
                "删除Keysight M9484C VXG项目波形失败",
                level="WARNING",
                command=command,
                actual=f"{type(error).__name__}: {error}",
            )
        return False


def query_keysight_m9484c_vxg_iq_capabilities(
    instrument: Any,
    config: KeysightM9484CVXGIQRuntimeConfig,
) -> dict[str, Any]:
    """执行Step01/iq_capability非发射能力和内存查询。"""
    prefix = config.group_signal_prefix
    query_map = {
        "waveform_extension_method": ":MEMory:IMPort:WEXTension?",
        "default_binary_file_format": ":SYSTem:WAVeform:BFILe:FORMat:DEFault?",
        "signal_mode": f"{prefix}:MODE?",
        "signal_state": f"{prefix}?",
        "arb_state_compatibility": ":SOURce:RADio:ARB:STATe?",
        "waveform_quantum": f"{prefix}:WAVeform:INFormation:QUANtum?",
        "segment_length_minimum": f"{prefix}:WAVeform:INFormation:SLENgth:MINimum?",
        "signal_sample_rate": f"{prefix}:SCLock:RATE?",
        "selected_waveform": f"{prefix}:WAVeform?",
        "nv_csv_catalog": f':MMEMory:CATalog? "{config.waveform_msus}:"',
        "arb_memory_catalog": f':MMEMory:CATalog? "SWFM{config.rf_channel}:"',
    }
    return {
        name: {
            "command": command,
            **safe_query_keysight_m9484c_vxg(instrument, command),
        }
        for name, command in query_map.items()
    }


def _save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)


def run_keysight_m9484c_vxg_iq_capability() -> int:
    """Step01/iq_capability：连接VXG、强制RF关闭并查询I/Q能力。"""
    config = load_keysight_m9484c_vxg_iq_runtime_config()
    validate_keysight_m9484c_vxg_iq_config(config)
    task_label = canonical_label("step01", "iq_capability")
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + canonical_stem("step01", "iq_capability")
    result_name = "step01_vxg"
    log_dir = get_named_result_dir("logs") / result_name / run_id
    metadata_path = get_named_result_dir("metadata") / result_name / f"{run_id}.yaml"
    logger = RunLogger(log_dir, result_name)

    rm = None
    instrument = None
    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": task_label,
        "status": "running",
        "config": asdict(config),
        "identity": {},
        "capabilities": {},
        "error_queue": [],
        "error": "",
    }
    exit_code = 1

    try:
        rm, instrument = open_visa_resource(config.resource, config.visa_backend, config.timeout_ms)
        logger.write("打开Keysight M9484C VXG VISA资源", level="OK")
        set_keysight_m9484c_vxg_channel_rf_output(instrument, config.rf_channel, False, logger)
        instrument.write(f"{config.group_signal_prefix} OFF")

        identity = query_keysight_m9484c_vxg_capabilities(instrument, logger)
        metadata["identity"] = identity
        if config.expected_model.upper() not in str(identity["idn"]).upper():
            raise RuntimeError(f"连接对象不是预期M9484C：{identity['idn']}")
        if config.expected_serial_number.upper() not in str(identity["idn"]).upper():
            raise RuntimeError(f"M9484C序列号不一致：{identity['idn']}")

        metadata["capabilities"] = query_keysight_m9484c_vxg_iq_capabilities(
            instrument, config
        )
        errors = read_keysight_m9484c_vxg_error_queue(
            instrument,
            config.error_query_vxg,
            logger,
            max_reads=config.maximum_error_reads,
        )
        metadata["error_queue"] = errors
        nonzero_errors = [
            response
            for response in errors
            if parse_keysight_m9484c_vxg_scpi_error_code(response) != 0
        ]
        if nonzero_errors:
            raise RuntimeError(
                f"{task_label}能力诊断结束，但VXG错误队列包含非零错误："
                + " | ".join(nonzero_errors)
            )
        metadata["status"] = "success"
        exit_code = 0
        logger.write(
            f"Keysight M9484C VXG {task_label} I/Q能力诊断通过",
            level="OK",
            actual=str(metadata["capabilities"]),
        )
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            f"Keysight M9484C VXG {task_label}失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
    finally:
        if instrument is not None:
            try:
                set_keysight_m9484c_vxg_channel_rf_output(
                    instrument, config.rf_channel, False, logger
                )
                instrument.write(f"{config.group_signal_prefix} OFF")
            except Exception as error:
                logger.write(f"{task_label}最终关闭输出失败", level="ERROR", actual=str(error))
            instrument.close()
            logger.write("关闭Keysight M9484C VXG会话", level="OK")
        if rm is not None:
            rm.close()
            logger.write("关闭VISA资源管理器", level="OK")
        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        _save_yaml(metadata_path, metadata)
        logger.write(f"保存{task_label}元数据", level="OK", actual=str(metadata_path))
        logger.close()
    return exit_code


def run_keysight_m9484c_vxg_iq_upload() -> int:
    """Step01/iq_upload：上传I/Q并保持RF与Signal关闭。"""
    config = load_keysight_m9484c_vxg_iq_runtime_config()
    validate_keysight_m9484c_vxg_iq_config(config)
    if not config.allow_nonvolatile_upload:
        raise RuntimeError(
            "Step01（iq_upload）默认禁止写入借用VXG；请在确认后将"
            "allow_nonvolatile_upload改为true。"
        )

    task_label = canonical_label("step01", "iq_upload")
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + canonical_stem("step01", "iq_upload")
    result_name = "step01_vxg"
    raw_dir = get_named_result_dir("raw") / result_name / run_id
    figure_dir = get_named_result_dir("figures") / result_name / run_id
    log_dir = get_named_result_dir("logs") / result_name / run_id
    metadata_path = get_named_result_dir("metadata") / result_name / f"{run_id}.yaml"
    logger = RunLogger(log_dir, result_name)

    waveform = generate_keysight_m9484c_vxg_complex_tone(
        sample_rate_sps=config.sample_rate_sps,
        baseband_tone_hz=config.baseband_tone_hz,
        duration_s=config.duration_s,
        amplitude_peak=config.amplitude_peak,
        initial_phase_rad=config.initial_phase_rad,
    )
    validate_keysight_m9484c_vxg_iq_waveform_requirements(
        waveform.sample_count,
        config.minimum_samples_project,
        config.require_multiple_of_samples,
    )
    payload = build_keysight_m9484c_vxg_ascii_iq_payload(
        waveform, config.csv_decimal_places
    )
    local_files = save_keysight_m9484c_vxg_iq_local_files(
        raw_dir,
        waveform,
        payload,
        save_csv=config.save_local_csv,
        save_npz=config.save_local_npz,
        save_png=False,
    )
    if config.save_local_png:
        local_files.update(
            save_keysight_m9484c_vxg_iq_local_files(
                figure_dir,
                waveform,
                payload,
                save_csv=False,
                save_npz=False,
                save_png=True,
            )
        )

    rm = None
    instrument = None
    original_state: dict[str, str] = {}
    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": task_label,
        "status": "running",
        "config": asdict(config),
        "waveform_metrics": calculate_keysight_m9484c_vxg_iq_waveform_metrics(waveform),
        "files": local_files,
        "upload": {},
        "selected_state": {},
        "restore_warnings": [],
        "error_queue": [],
        "error": "",
    }
    exit_code = 1

    try:
        rm, instrument = open_visa_resource(config.resource, config.visa_backend, config.timeout_ms)
        logger.write("打开Keysight M9484C VXG VISA资源", level="OK")
        set_keysight_m9484c_vxg_channel_rf_output(instrument, config.rf_channel, False, logger)
        instrument.write(f"{config.group_signal_prefix} OFF")
        original_state = capture_keysight_m9484c_vxg_iq_signal_state(instrument, config)
        metadata["original_state"] = original_state

        instrument.write(f":MEMory:IMPort:WEXTension {config.waveform_extension_method}")
        metadata["upload"] = upload_keysight_m9484c_vxg_ascii_waveform(
            instrument, config, payload, logger
        )
        if config.select_waveform_after_upload:
            metadata["selected_state"] = configure_keysight_m9484c_vxg_uploaded_waveform_off(
                instrument, config, logger
            )

        errors = read_keysight_m9484c_vxg_error_queue(
            instrument,
            config.error_query_vxg,
            logger,
            max_reads=config.maximum_error_reads,
        )
        metadata["error_queue"] = errors
        nonzero_errors = [
            response
            for response in errors
            if parse_keysight_m9484c_vxg_scpi_error_code(response) != 0
        ]
        if nonzero_errors:
            raise RuntimeError(
                f"{task_label}上传结束，但VXG错误队列包含非零错误："
                + " | ".join(nonzero_errors)
            )
        metadata["status"] = "success"
        exit_code = 0
        logger.write(
            f"Keysight M9484C VXG {task_label}上传与RF关闭验证成功",
            level="OK",
            actual=config.instrument_file_spec,
        )
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            f"Keysight M9484C VXG {task_label}失败",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
    finally:
        if instrument is not None:
            try:
                set_keysight_m9484c_vxg_channel_rf_output(
                    instrument, config.rf_channel, False, logger
                )
                instrument.write(f"{config.group_signal_prefix} OFF")
                instrument.write(f":SOURce:RF{config.rf_channel}:OUTPut:MODulation OFF")
                instrument.write(f":SOURce:RF{config.rf_channel}:DM:STATe OFF")
                if original_state:
                    metadata["restore_warnings"] = restore_keysight_m9484c_vxg_iq_signal_state(
                        instrument, config, original_state
                    )
                if not config.keep_uploaded_file_after_run:
                    delete_keysight_m9484c_vxg_project_waveform(instrument, config, logger)

                # 恢复动作完成后再次读取错误队列。任何非零历史错误都会
                # 原样写入元数据，便于根据真实固件做最小修改。
                metadata["cleanup_error_queue"] = (
                    read_keysight_m9484c_vxg_error_queue(
                        instrument,
                        config.error_query_vxg,
                        logger,
                        max_reads=config.maximum_error_reads,
                    )
                )
            except Exception as error:
                metadata["restore_warnings"].append(
                    f"{task_label}安全收尾失败：{type(error).__name__}: {error}"
                )
                logger.write(f"{task_label}安全收尾失败", level="ERROR", actual=str(error))

            if metadata["restore_warnings"]:
                if metadata.get("status") == "success":
                    metadata["status"] = "completed_with_restore_warnings"
                    exit_code = 2
            instrument.close()
            logger.write("关闭Keysight M9484C VXG会话", level="OK")
        if rm is not None:
            rm.close()
            logger.write("关闭VISA资源管理器", level="OK")
        metadata["end_time"] = datetime.now().isoformat(timespec="seconds")
        _save_yaml(metadata_path, metadata)
        logger.write(f"保存{task_label}元数据", level="OK", actual=str(metadata_path))
        logger.close()
    return exit_code


def main_capability() -> int:
    return run_keysight_m9484c_vxg_iq_capability()


def main_upload() -> int:
    return run_keysight_m9484c_vxg_iq_upload()
