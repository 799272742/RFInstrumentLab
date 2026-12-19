from __future__ import annotations

import os
import time
from dataclasses import replace

from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource
from dpd_lab._verified_core.instruments.upo import main as run_upo_capture
from dpd_lab._verified_core.instruments.vxg_cw import (
    configure_keysight_m9484c_vxg_safe_cw,
    load_keysight_m9484c_vxg_runtime_config,
    query_keysight_m9484c_vxg_capabilities,
    read_keysight_m9484c_vxg_error_queue,
    set_keysight_m9484c_vxg_channel_rf_output,
    validate_keysight_m9484c_vxg_config,
)
from dpd_lab.runtime.config import load_step_config
from dpd_lab.runtime.identity import canonical_label


def _validate_stimulus_config(cfg: dict) -> tuple[str, float, float]:
    common = cfg.get("common", {})
    safety = cfg.get("safety", {})
    mode = str(common.get("stimulus_mode", "auto_vxg_cw")).strip().lower()
    allowed = ("auto_vxg_cw", "external_signal")
    if mode not in allowed:
        raise ValueError(f"stimulus_mode无效：{mode!r}；全部可选项：{list(allowed)}")

    shared_required = (
        "allow_scope_configuration_and_capture",
        "low_power_direct_vxg_chain_confirmed",
        "power_amplifier_disconnected_confirmed",
        "splitter_outputs_terminated_confirmed",
    )
    missing = [name for name in shared_required if not bool(safety.get(name, False))]
    if missing:
        raise RuntimeError("Step03物理安全确认未完成：" + "、".join(missing))

    if mode == "auto_vxg_cw" and not bool(safety.get("allow_vxg_rf_output", False)):
        raise RuntimeError("stimulus_mode=auto_vxg_cw时，allow_vxg_rf_output必须为true")
    if mode == "external_signal" and not bool(safety.get("external_signal_present_confirmed", False)):
        raise RuntimeError("stimulus_mode=external_signal时，external_signal_present_confirmed必须为true")

    power_dbm = float(common.get("stimulus_power_dbm", -30.0))
    settle_s = float(common.get("stimulus_settle_s", 0.8))
    if power_dbm > -10.0:
        raise RuntimeError("Step03辅助VXG功率不得超过项目低功率硬上限-10 dBm")
    if settle_s < 0:
        raise ValueError("stimulus_settle_s不能为负数")
    return mode, power_dbm, settle_s


def _run_with_auto_vxg(task: str, cfg: dict, power_dbm: float, settle_s: float) -> int:
    common = cfg.get("common", {})
    carrier_hz = float(common.get("carrier_frequency_hz", 13.56e6))
    logger = RunLogger(get_named_result_dir("logs") / "vxg_stimulus", "step03_vxg_stimulus")
    rm = None
    vxg = None
    capture_exit = 1
    cleanup_error: Exception | None = None

    runtime = replace(
        load_keysight_m9484c_vxg_runtime_config(),
        frequency_hz=carrier_hz,
        safe_start_power_dbm=power_dbm,
        enable_rf_output=False,
        termination_confirmed=True,
    )
    validate_keysight_m9484c_vxg_config(runtime)

    try:
        rm, vxg = open_visa_resource(runtime.resource, runtime.visa_backend, runtime.timeout_ms)
        logger.write("打开Step03辅助Keysight M9484C VXG VISA资源", level="OK", actual=runtime.resource)
        set_keysight_m9484c_vxg_channel_rf_output(vxg, runtime.rf_channel, False, logger)
        capabilities = query_keysight_m9484c_vxg_capabilities(vxg, logger)
        idn = str(capabilities["idn"])
        if runtime.expected_model not in idn or runtime.expected_serial_number not in idn:
            raise RuntimeError(f"Step03辅助VXG身份不匹配：{idn}")
        configure_keysight_m9484c_vxg_safe_cw(vxg, runtime, int(capabilities["rf_channel_count"]), logger)
        set_keysight_m9484c_vxg_channel_rf_output(vxg, runtime.rf_channel, True, logger)
        logger.write(
            "开启Step03辅助低功率CW并等待稳定",
            level="OK",
            requested=f"{carrier_hz:.3f} Hz, {power_dbm:.3f} dBm",
            actual=f"等待{settle_s:.3f} s",
        )
        time.sleep(settle_s)
        capture_exit = int(
            run_upo_capture(
                profile_name=str(cfg.get("tasks", {}).get(task, {}).get("profile", "")),
                step_name=canonical_label("step03", task),
            )
        )
    finally:
        if vxg is not None:
            try:
                set_keysight_m9484c_vxg_channel_rf_output(vxg, runtime.rf_channel, False, logger)
                final_state = str(vxg.query(f":SOURce:RF{runtime.rf_channel}:OUTPut?")).strip()
                logger.write("确认Step03辅助VXG RF已关闭", level="OK" if final_state in {"0", "OFF"} else "ERROR", actual=final_state)
                if final_state not in {"0", "OFF"}:
                    raise RuntimeError(f"Step03辅助VXG RF最终状态异常：{final_state}")
                read_keysight_m9484c_vxg_error_queue(vxg, runtime.error_query, logger)
            except Exception as error:
                cleanup_error = error
                logger.write("Step03辅助VXG安全收尾失败", level="ERROR", actual=f"{type(error).__name__}: {error}")
            try:
                vxg.close()
                logger.write("关闭Step03辅助VXG会话", level="OK")
            except Exception as error:
                logger.write("关闭Step03辅助VXG会话失败", level="WARNING", actual=f"{type(error).__name__}: {error}")
        if rm is not None:
            try:
                rm.close()
                logger.write("关闭Step03辅助VXG资源管理器", level="OK")
            except Exception as error:
                logger.write("关闭Step03辅助VXG资源管理器失败", level="WARNING", actual=f"{type(error).__name__}: {error}")
        logger.close()

    if cleanup_error is not None:
        raise cleanup_error
    return capture_exit


def _run_single(task: str, cfg: dict) -> int:
    tasks = cfg.get("tasks", {})
    selected = tasks.get(task)
    if not isinstance(selected, dict):
        raise ValueError(f"不支持的UPO2104HD任务：{task}")
    profile = str(selected.get("profile", "")).strip()
    if not profile:
        raise ValueError(f"Step03任务{task}缺少profile")
    previous_task = os.environ.get("DPD_LAB_ACTIVE_TASK", "")
    os.environ["DPD_LAB_ACTIVE_TASK"] = task
    try:
        mode, power_dbm, settle_s = _validate_stimulus_config(cfg)
        if mode == "auto_vxg_cw":
            return _run_with_auto_vxg(task, cfg, power_dbm, settle_s)
        return int(run_upo_capture(profile_name=profile, step_name=canonical_label("step03", task)))
    finally:
        if previous_task:
            os.environ["DPD_LAB_ACTIVE_TASK"] = previous_task
        else:
            os.environ.pop("DPD_LAB_ACTIVE_TASK", None)

def run(task: str) -> int:
    cfg = load_step_config("01_single_instrument/step03_upo2104hd.yaml")
    if task != "full_regression":
        return _run_single(task, cfg)
    subtasks = cfg.get("tasks", {}).get("full_regression", {}).get("subtasks", ["short_capture", "raw_500k"])
    if not isinstance(subtasks, list) or not subtasks:
        raise ValueError("Step03 full_regression.subtasks必须为非空列表")
    for subtask in subtasks:
        code = _run_single(str(subtask), cfg)
        if code != 0:
            return int(code)
    return 0
