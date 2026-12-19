# -*- coding: utf-8 -*-
"""第1步：Keysight N5171B连续波射频低功率控制。

运行：
    python steps/others/n5171b_safe_cw.py

配置：
    config/keysight_n5171b_instrument.yaml
    config/keysight_n5171b_cw_rf.yaml
    config/project_safety.yaml

默认安全行为：
    连接仪器；
    立即关闭RF；
    查询*IDN?；
    关闭调制；
    设置13.56 MHz；
    设置-30 dBm；
    回读并检查；
    查询SCPI错误；
    最终再次关闭RF。

只有以下三个YAML条件同时满足，才会真正打开RF执行扫描：
    enable_rf_output: true
    run_power_scan: true
    termination_confirmed: true

本步骤禁止连接约500 W功率放大器。
"""

from __future__ import annotations

import sys
import time
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Union

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dpd_lab._verified_core.common.config import (
    get_keysight_n5171b_cw_rf_config,
    get_keysight_n5171b_instrument_config,
    get_project_safety_config,
)
from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource


@dataclass(frozen=True)
class KeysightN5171BRuntimeConfig:
    resource: str
    visa_backend: str
    timeout_ms: int
    expected_model: str
    frequency_hz: float
    safe_start_power_dbm: float
    power_scan_dbm: tuple[float, ...]
    dwell_time_s: float
    enable_rf_output: bool
    run_power_scan: bool
    disable_modulation: bool
    frequency_tolerance_hz: float
    power_tolerance_db: float
    error_query: str
    hard_limit_dbm: float
    termination_confirmed: bool
    require_rf_off_at_start: bool
    require_rf_off_at_exit: bool
    require_error_queue_clear: bool


def load_keysight_n5171b_runtime_config() -> KeysightN5171BRuntimeConfig:
    """读取Keysight N5171B连接、连续波和项目安全配置。"""
    keysight_n5171b_instrument_config = get_keysight_n5171b_instrument_config()
    keysight_n5171b_cw_rf_config = get_keysight_n5171b_cw_rf_config()
    project_low_power_safety_config = get_project_safety_config()["low_power"]

    return KeysightN5171BRuntimeConfig(
        resource=str(keysight_n5171b_instrument_config["resource"]),
        visa_backend=str(keysight_n5171b_instrument_config["visa_backend"]),
        timeout_ms=int(keysight_n5171b_instrument_config["timeout_ms"]),
        expected_model=str(
            keysight_n5171b_instrument_config["expected_idn_contains"]
        ),
        frequency_hz=float(keysight_n5171b_cw_rf_config["center_frequency_hz"]),
        safe_start_power_dbm=float(
            keysight_n5171b_cw_rf_config["safe_start_power_dbm"]
        ),
        power_scan_dbm=tuple(
            float(value)
            for value in keysight_n5171b_cw_rf_config["power_scan_dbm"]
        ),
        dwell_time_s=float(keysight_n5171b_cw_rf_config["dwell_time_s"]),
        enable_rf_output=bool(
            keysight_n5171b_cw_rf_config["enable_rf_output"]
        ),
        run_power_scan=bool(
            keysight_n5171b_cw_rf_config["run_power_scan"]
        ),
        disable_modulation=bool(
            keysight_n5171b_cw_rf_config["disable_modulation"]
        ),
        frequency_tolerance_hz=float(
            keysight_n5171b_cw_rf_config["frequency_tolerance_hz"]
        ),
        power_tolerance_db=float(
            keysight_n5171b_cw_rf_config["power_tolerance_db"]
        ),
        error_query=str(keysight_n5171b_cw_rf_config["error_query"]),
        hard_limit_dbm=float(
            project_low_power_safety_config["keysight_n5171b_hard_limit_dbm"]
        ),
        termination_confirmed=bool(
            project_low_power_safety_config["termination_confirmed"]
        ),
        require_rf_off_at_start=bool(
            project_low_power_safety_config["require_rf_off_at_start"]
        ),
        require_rf_off_at_exit=bool(
            project_low_power_safety_config["require_rf_off_at_exit"]
        ),
        require_error_queue_clear=bool(
            project_low_power_safety_config["require_error_queue_clear"]
        ),
    )

def validate_keysight_n5171b_config(config: KeysightN5171BRuntimeConfig) -> None:
    """在连接仪器前验证配置和安全限制。"""
    if not config.resource:
        raise ValueError("N5171B VISA资源字符串为空")
    if config.timeout_ms <= 0:
        raise ValueError("通信超时必须大于0 ms")
    if config.frequency_hz <= 0:
        raise ValueError("目标频率必须大于0 Hz")
    if config.safe_start_power_dbm > config.hard_limit_dbm:
        raise RuntimeError(
            "初始功率超过低功率硬上限："
            f"{config.safe_start_power_dbm} dBm > "
            f"{config.hard_limit_dbm} dBm"
        )
    if not config.power_scan_dbm:
        raise ValueError("功率扫描列表为空")
    if max(config.power_scan_dbm) > config.hard_limit_dbm:
        raise RuntimeError(
            "扫描功率超过低功率硬上限："
            f"{max(config.power_scan_dbm)} dBm > "
            f"{config.hard_limit_dbm} dBm"
        )
    if config.run_power_scan and not config.enable_rf_output:
        raise RuntimeError(
            "run_power_scan为true，但enable_rf_output仍为false"
        )
    if (
        config.enable_rf_output or config.run_power_scan
    ) and not config.termination_confirmed:
        raise RuntimeError(
            "YAML请求打开RF，但termination_confirmed仍为false。"
            "请先连接可靠50 Ω低功率终端或安全测量链路。"
        )


def parse_keysight_n5171b_scpi_error_code(response: str) -> int:
    """兼容'+0'、'0'和'-113,\"Undefined header\"'等返回格式。"""
    first_field = response.strip().replace("+", "").split(",", maxsplit=1)[0]
    return int(float(first_field.strip()))


def read_keysight_n5171b_error_queue(
    instrument: Any,
    command: str,
    logger: RunLogger,
    max_reads: int = 20,
) -> list[str]:
    """读取错误队列，直到返回0。"""
    responses: list[str] = []

    for _ in range(max_reads):
        response = instrument.query(command).strip()
        responses.append(response)

        try:
            code = parse_keysight_n5171b_scpi_error_code(response)
        except (TypeError, ValueError):
            logger.write(
                "解析SCPI错误返回失败",
                level="ERROR",
                command=command,
                actual=response,
            )
            raise RuntimeError(f"无法解析SCPI错误返回：{response}")

        logger.write(
            "检查SCPI错误队列",
            level="OK" if code == 0 else "ERROR",
            command=command,
            actual=response,
        )

        if code == 0:
            return responses

    raise RuntimeError(
        f"连续读取{max_reads}次后错误队列仍未返回0：{responses}"
    )


def set_keysight_n5171b_rf_output(
    instrument: Any,
    enabled: bool,
    logger: RunLogger,
) -> str:
    """设置并回读RF输出状态。"""
    command = ":OUTP ON" if enabled else ":OUTP OFF"
    instrument.write(command)

    state = instrument.query(":OUTP?").strip()
    expected = "1" if enabled else "0"

    logger.write(
        "设置RF输出",
        level="OK" if state == expected else "ERROR",
        command=command,
        requested=expected,
        actual=state,
    )

    if state != expected:
        raise RuntimeError(
            f"RF输出状态校验失败：期望{expected}，实际{state}"
        )
    return state


def set_keysight_n5171b_modulation_off(
    instrument: Any,
    logger: RunLogger,
) -> str:
    """关闭调制总开关，保证本步骤输出连续波。"""
    instrument.write(":OUTP:MOD OFF")
    state = instrument.query(":OUTP:MOD?").strip()

    is_off = state.upper() in {"0", "OFF"}
    logger.write(
        "关闭调制总开关",
        level="OK" if is_off else "ERROR",
        command=":OUTP:MOD OFF",
        requested="0",
        actual=state,
    )

    if not is_off:
        raise RuntimeError(f"调制状态未关闭：{state}")
    return state


def set_and_verify_keysight_n5171b_frequency(
    instrument: Any,
    frequency_hz: float,
    tolerance_hz: float,
    logger: RunLogger,
) -> float:
    """设置并回读连续波频率。"""
    command = f":FREQ {frequency_hz}HZ"
    instrument.write(command)
    actual = float(instrument.query(":FREQ?").strip())
    error_hz = abs(actual - frequency_hz)

    logger.write(
        "设置频率",
        level="OK" if error_hz <= tolerance_hz else "ERROR",
        command=command,
        requested=f"{frequency_hz:.6f} Hz",
        actual=f"{actual:.6f} Hz",
        message=f"误差={error_hz:.6f} Hz",
    )

    if error_hz > tolerance_hz:
        raise RuntimeError(
            f"频率回读超差：期望{frequency_hz} Hz，实际{actual} Hz"
        )
    return actual


def set_and_verify_keysight_n5171b_power(
    instrument: Any,
    power_dbm: float,
    tolerance_db: float,
    logger: RunLogger,
    action: str,
) -> float:
    """设置并回读功率。"""
    command = f":POW {power_dbm}DBM"
    instrument.write(command)
    actual = float(instrument.query(":POW?").strip())
    error_db = abs(actual - power_dbm)

    logger.write(
        action,
        level="OK" if error_db <= tolerance_db else "ERROR",
        command=command,
        requested=f"{power_dbm:.3f} dBm",
        actual=f"{actual:.3f} dBm",
        message=f"误差={error_db:.6f} dB",
    )

    if error_db > tolerance_db:
        raise RuntimeError(
            f"功率回读超差：期望{power_dbm} dBm，实际{actual} dBm"
        )
    return actual


def configure_keysight_n5171b_safe_cw(
    instrument: Any,
    config: KeysightN5171BRuntimeConfig,
    logger: RunLogger,
) -> dict[str, Union[float, str]]:
    """在RF关闭状态下配置13.56 MHz低功率连续波。"""
    set_keysight_n5171b_rf_output(instrument, False, logger)

    modulation_state = ""
    if config.disable_modulation:
        modulation_state = set_keysight_n5171b_modulation_off(instrument, logger)

    actual_frequency = set_and_verify_keysight_n5171b_frequency(
        instrument,
        config.frequency_hz,
        config.frequency_tolerance_hz,
        logger,
    )
    actual_power = set_and_verify_keysight_n5171b_power(
        instrument,
        config.safe_start_power_dbm,
        config.power_tolerance_db,
        logger,
        "设置初始安全功率",
    )

    errors = read_keysight_n5171b_error_queue(
        instrument,
        config.error_query,
        logger,
    )
    if config.require_error_queue_clear:
        last_code = parse_keysight_n5171b_scpi_error_code(errors[-1])
        if last_code != 0:
            raise RuntimeError(f"配置后SCPI错误队列未清空：{errors}")

    return {
        "frequency_hz": actual_frequency,
        "power_dbm": actual_power,
        "modulation_state": modulation_state,
    }


def run_keysight_n5171b_low_power_scan(
    instrument: Any,
    config: KeysightN5171BRuntimeConfig,
    logger: RunLogger,
) -> list[dict[str, Union[float, int, str]]]:
    """执行-30至-10 dBm小范围扫描，结束后立即关闭RF。"""
    results: list[dict[str, Union[float, int, str]]] = []

    first_power = config.power_scan_dbm[0]
    set_and_verify_keysight_n5171b_power(
        instrument,
        first_power,
        config.power_tolerance_db,
        logger,
        "设置扫描起始功率",
    )
    set_keysight_n5171b_rf_output(instrument, True, logger)

    try:
        for index, requested_power in enumerate(
            config.power_scan_dbm,
            start=1,
        ):
            actual_power = set_and_verify_keysight_n5171b_power(
                instrument,
                requested_power,
                config.power_tolerance_db,
                logger,
                f"设置扫描功率点{index}",
            )
            rf_state = instrument.query(":OUTP?").strip()

            if rf_state != "1":
                raise RuntimeError(
                    f"扫描点{index}时RF输出未保持开启"
                )

            errors = read_keysight_n5171b_error_queue(
                instrument,
                config.error_query,
                logger,
            )
            error_code = parse_keysight_n5171b_scpi_error_code(errors[-1])
            if config.require_error_queue_clear and error_code != 0:
                raise RuntimeError(
                    f"扫描点{index}出现SCPI错误：{errors}"
                )

            result = {
                "index": index,
                "requested_power_dbm": requested_power,
                "actual_power_dbm": actual_power,
                "rf_state": rf_state,
                "error_code": error_code,
            }
            results.append(result)

            logger.write(
                f"记录扫描功率点{index}",
                level="OK",
                requested=f"{requested_power:.3f} dBm",
                actual=(
                    f"{actual_power:.3f} dBm，"
                    f"RF={rf_state}，ERR={error_code}"
                ),
            )

            time.sleep(config.dwell_time_s)
    finally:
        set_keysight_n5171b_rf_output(instrument, False, logger)

    return results


def write_keysight_n5171b_metadata(
    path: Path,
    metadata: dict[str, Any],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(
            metadata,
            file,
            allow_unicode=True,
            sort_keys=False,
        )


def main() -> int:
    config = load_keysight_n5171b_runtime_config()
    validate_keysight_n5171b_config(config)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_n5171b_auxiliary_safe_cw")
    log_dir = get_named_result_dir("logs") / "keysight_n5171b" / run_id
    metadata_dir = get_named_result_dir("metadata") / "keysight_n5171b"
    metadata_path = metadata_dir / f"{run_id}.yaml"

    logger = RunLogger(log_dir, "keysight_n5171b")
    rm = None
    instrument = None

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "step": "N5171B_Auxiliary_CW_RF_Control",
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "config": asdict(config),
        "idn": "",
        "configured": {},
        "scan_results": [],
        "final_rf_state": "unknown",
        "error": "",
        "note": "低功率仪器控制步骤，未连接约500 W功放。",
    }

    logger.write(
        "程序启动",
        message=(
            f"资源={config.resource}，后端={config.visa_backend}，"
            f"RF允许={config.enable_rf_output}，"
            f"扫描允许={config.run_power_scan}"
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
            "打开VISA资源",
            level="OK",
            requested=config.resource,
            actual=config.resource,
        )

        if config.require_rf_off_at_start:
            set_keysight_n5171b_rf_output(instrument, False, logger)

        idn = instrument.query("*IDN?").strip()
        metadata["idn"] = idn
        model_ok = config.expected_model.upper() in idn.upper()

        logger.write(
            "查询仪器身份",
            level="OK" if model_ok else "ERROR",
            command="*IDN?",
            requested=config.expected_model,
            actual=idn,
        )
        if not model_ok:
            raise RuntimeError(
                f"连接对象不是预期N5171B：{idn}"
            )

        metadata["configured"] = configure_keysight_n5171b_safe_cw(
            instrument,
            config,
            logger,
        )

        if config.enable_rf_output and config.run_power_scan:
            metadata["scan_results"] = run_keysight_n5171b_low_power_scan(
                instrument,
                config,
                logger,
            )
        else:
            logger.write(
                "跳过RF打开和功率扫描",
                level="OK",
                message=(
                    "当前为默认安全模式。"
                    "只完成连接、身份查询、13.56 MHz、"
                    "-30 dBm设置和回读。"
                ),
            )

        metadata["status"] = "success"
        logger.write("第一步执行成功", level="OK")
        exit_code = 0

    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        metadata["error"] = "KeyboardInterrupt"
        logger.write(
            "用户中断",
            level="WARNING",
            message="检测到Ctrl+C，进入最终RF关闭流程",
        )
        exit_code = 130

    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = f"{type(error).__name__}: {error}"
        logger.write(
            "程序异常",
            level="ERROR",
            actual=metadata["error"],
            message=traceback.format_exc().replace("\n", " | "),
        )
        exit_code = 1

    finally:
        if instrument is not None:
            if config.require_rf_off_at_exit:
                try:
                    metadata["final_rf_state"] = set_keysight_n5171b_rf_output(
                        instrument,
                        False,
                        logger,
                    )
                except Exception as shutdown_error:
                    metadata["final_rf_state"] = "shutdown_failed"
                    logger.write(
                        "最终RF关闭失败",
                        level="ERROR",
                        actual=(
                            f"{type(shutdown_error).__name__}: "
                            f"{shutdown_error}"
                        ),
                        message=(
                            "请立即按N5171B前面板RF On/Off键"
                            "手动关闭输出。"
                        ),
                    )
                    try:
                        instrument.write(":OUTP OFF")
                    except Exception:
                        pass

            try:
                instrument.close()
                logger.write("关闭仪器会话", level="OK")
            except Exception as close_error:
                logger.write(
                    "关闭仪器会话失败",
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

        metadata["end_time"] = datetime.now().isoformat(
            timespec="seconds"
        )
        metadata["exit_code"] = exit_code
        write_keysight_n5171b_metadata(metadata_path, metadata)
        logger.write(
            "保存元数据",
            level="OK",
            actual=str(metadata_path),
        )
        logger.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
