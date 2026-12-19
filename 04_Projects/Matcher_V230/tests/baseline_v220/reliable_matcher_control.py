#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可靠目标执行器：支持单帧、双帧脉冲、手动预激活和无动作重发。"""

from __future__ import annotations

import csv
import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Union

import yaml

from matcher_protocol import RFMatcherClient, quantize_cap_pf


FRAME_LOG_FIELDS = [
    "context_json",
    "send_strategy",
    "strategy_parameter_s",
    "target_c1_pf",
    "target_c2_pf",
    "attempts_at_frame",
    "last_tx_role",
    "last_tx_counter",
    "last_tx_counter_hex",
    "echo_matches_last_tx_low",
    "echo_matches_last_tx_high",
    "read_c1_pf",
    "read_c2_pf",
    "error_c1_pf",
    "error_c2_pf",
    "motion_detected_frame",
    "inside_tolerance_frame",
    "stable_count",
    "timestamp",
    "perf_counter",
    "counter_rx",
    "counter_tx_low",
    "counter_tx_high",
    "mode",
    "mode_dup",
    "match_enable",
    "frame_tail_hex",
    "tail_matches_document",
    "y_real_s",
    "y_imag_s",
    "gamma_abs",
    "vswr",
    "frame_hex",
]

COMMAND_LOG_FIELDS = [
    "context_json",
    "send_strategy",
    "strategy_parameter_s",
    "attempt_index",
    "send_role",
    "planned_offset_s",
    "timestamp",
    "perf_counter",
    "tx_counter",
    "tx_counter_hex",
    "target_c1_pf",
    "target_c2_pf",
    "aligned_after_status_frame",
    "pre_tx_status_timestamp",
    "pre_tx_status_perf_counter",
    "pre_tx_c1_pf",
    "pre_tx_c2_pf",
    "pre_tx_counter_rx",
    "pre_tx_counter_tx_low",
    "pre_tx_counter_tx_high",
    "rx_to_tx_delay_s",
    "frame_hex",
]

TARGET_RESULT_FIELDS = [
    "context_json",
    "send_strategy",
    "strategy_parameter_s",
    "target_c1_pf",
    "target_c2_pf",
    "actual_start_c1_pf",
    "actual_start_c2_pf",
    "actual_final_c1_pf",
    "actual_final_c2_pf",
    "final_error_c1_pf",
    "final_error_c2_pf",
    "already_at_target",
    "movement_required",
    "success_flag",
    "timeout_flag",
    "motion_detected",
    "first_send_success",
    "send_attempts",
    "physical_frame_count",
    "target_frame_count",
    "preactivation_frame_count",
    "attempts_to_motion",
    "tx_counters_used",
    "first_send_to_motion_s",
    "target_send_to_motion_s",
    "motion_to_arrive_s",
    "arrive_to_stable_s",
    "first_send_to_stable_s",
    "target_send_to_stable_s",
    "last_send_to_stable_s",
    "frame_count",
    "failure_reason",
]


def load_yaml(path: Union[Path, str]) -> Dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file)
    return data or {}


def timestamp_for_name() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def create_output_dir(root: Union[Path, str], prefix: str) -> Path:
    path = Path(root) / f"{prefix}_{timestamp_for_name()}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def open_csv_writer(path: Path, fieldnames: Iterable[str]):
    file = path.open("w", newline="", encoding="utf-8-sig")
    writer = csv.DictWriter(file, fieldnames=list(fieldnames), extrasaction="ignore")
    writer.writeheader()
    return file, writer


def require_hardware_safety(hardware_config: Dict[str, Any]) -> None:
    safety = hardware_config.get("safety", {})
    required = [
        "enable_hardware_control",
        "matcher_self_test_completed",
        "rf_input_disconnected_confirmed",
    ]
    not_ready = [name for name in required if safety.get(name) is not True]
    if not_ready:
        raise RuntimeError(
            "硬件控制安全开关未全部确认："
            + ", ".join(not_ready)
            + "。请检查config/hardware.yaml。"
        )


def build_client(hardware_config: Dict[str, Any], raw_stream_path: Path) -> RFMatcherClient:
    serial_cfg = hardware_config["serial"]
    matcher_cfg = hardware_config["matcher"]
    return RFMatcherClient(
        port=serial_cfg["port"],
        baudrate=int(serial_cfg.get("baudrate", 115200)),
        timeout_s=float(serial_cfg.get("read_timeout_s", 0.1)),
        z0_ohm=float(matcher_cfg.get("z0_ohm", 50.0)),
        raw_stream_path=raw_stream_path,
    )


def validate_target_range(
    target_c1_pf: float,
    target_c2_pf: float,
    hardware_config: Dict[str, Any],
) -> None:
    matcher = hardware_config["matcher"]
    if not float(matcher["c1_min_pf"]) <= target_c1_pf <= float(matcher["c1_max_pf"]):
        raise ValueError(f"C1={target_c1_pf} pF超出安全范围")
    if not float(matcher["c2_min_pf"]) <= target_c2_pf <= float(matcher["c2_max_pf"]):
        raise ValueError(f"C2={target_c2_pf} pF超出安全范围")


def read_current_caps(client: RFMatcherClient, frame_count: int = 3) -> Dict[str, Any]:
    last = None
    for _ in range(max(1, int(frame_count))):
        frame = client.read_one_frame(max_wait_s=2.0)
        if frame is not None:
            last = frame
    if last is None:
        raise RuntimeError("未能读取匹配器当前C1/C2状态")
    return last


def _finite_or_nan(value: Any) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else math.nan
    except Exception:
        return math.nan


def _command_row(
    context_json: str,
    send_strategy: str,
    strategy_parameter_s: Any,
    attempt_index: int,
    send_role: str,
    planned_offset_s: float,
    tx: Dict[str, Any],
    pre_tx_frame: Optional[Dict[str, Any]],
    aligned: bool,
) -> Dict[str, Any]:
    pre_perf = None if pre_tx_frame is None else float(pre_tx_frame["perf_counter"])
    tx_perf = float(tx["perf_counter"])
    return {
        "context_json": context_json,
        "send_strategy": send_strategy,
        "strategy_parameter_s": strategy_parameter_s,
        "attempt_index": attempt_index,
        "send_role": send_role,
        "planned_offset_s": planned_offset_s,
        **tx,
        "aligned_after_status_frame": int(aligned and pre_tx_frame is not None),
        "pre_tx_status_timestamp": "" if pre_tx_frame is None else pre_tx_frame.get("timestamp", ""),
        "pre_tx_status_perf_counter": "" if pre_perf is None else pre_perf,
        "pre_tx_c1_pf": "" if pre_tx_frame is None else pre_tx_frame.get("c1_pf", ""),
        "pre_tx_c2_pf": "" if pre_tx_frame is None else pre_tx_frame.get("c2_pf", ""),
        "pre_tx_counter_rx": "" if pre_tx_frame is None else pre_tx_frame.get("counter_rx", ""),
        "pre_tx_counter_tx_low": "" if pre_tx_frame is None else pre_tx_frame.get("counter_tx_low", ""),
        "pre_tx_counter_tx_high": "" if pre_tx_frame is None else pre_tx_frame.get("counter_tx_high", ""),
        "rx_to_tx_delay_s": "" if pre_perf is None else max(0.0, tx_perf - pre_perf),
    }


def _empty_success_at_target(
    context_json: str,
    strategy: str,
    parameter: Any,
    target_c1: float,
    target_c2: float,
    start_c1: float,
    start_c2: float,
) -> Dict[str, Any]:
    return {
        "context_json": context_json,
        "send_strategy": strategy,
        "strategy_parameter_s": parameter,
        "target_c1_pf": target_c1,
        "target_c2_pf": target_c2,
        "actual_start_c1_pf": start_c1,
        "actual_start_c2_pf": start_c2,
        "actual_final_c1_pf": start_c1,
        "actual_final_c2_pf": start_c2,
        "final_error_c1_pf": abs(start_c1 - target_c1),
        "final_error_c2_pf": abs(start_c2 - target_c2),
        "already_at_target": 1,
        "movement_required": 0,
        "success_flag": 1,
        "timeout_flag": 0,
        "motion_detected": 0,
        "first_send_success": "",
        "send_attempts": 0,
        "physical_frame_count": 0,
        "target_frame_count": 0,
        "preactivation_frame_count": 0,
        "attempts_to_motion": "",
        "tx_counters_used": "",
        "first_send_to_motion_s": math.nan,
        "target_send_to_motion_s": math.nan,
        "motion_to_arrive_s": math.nan,
        "arrive_to_stable_s": 0.0,
        "first_send_to_stable_s": 0.0,
        "target_send_to_stable_s": 0.0,
        "last_send_to_stable_s": 0.0,
        "frame_count": 0,
        "failure_reason": "",
    }


def execute_target(
    client: RFMatcherClient,
    target_c1_pf: float,
    target_c2_pf: float,
    control_config: Dict[str, Any],
    hardware_config: Dict[str, Any],
    frame_writer: Optional[csv.DictWriter] = None,
    command_writer: Optional[csv.DictWriter] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """执行一个C1/C2目标。

    send_strategy支持：
    - retry：单帧发送；未观察到运动时按no_motion_retry_s重发。
    - single：只发送一次并持续观察，不自动恢复。
    - double_pulse：向同一目标连续发送两帧，间隔double_pulse_interval_s。
    - preactivate_then_single：先发送当前位置作为手动模式预激活，再单次发送目标。
    """

    context = context or {}
    context_json = json.dumps(context, ensure_ascii=False, sort_keys=True)

    target_c1 = quantize_cap_pf(target_c1_pf)
    target_c2 = quantize_cap_pf(target_c2_pf)
    validate_target_range(target_c1, target_c2, hardware_config)

    strategy = str(control_config.get("send_strategy", "retry")).strip().lower()
    if strategy not in {"retry", "single", "double_pulse", "preactivate_then_single"}:
        raise ValueError(f"不支持的send_strategy：{strategy}")

    c1_tol = float(control_config.get("c1_tolerance_pf", 1.0))
    c2_tol = float(control_config.get("c2_tolerance_pf", 1.0))
    motion_threshold = float(control_config.get("motion_threshold_pf", 0.5))
    stable_required = int(control_config.get("stable_frame_count", 3))
    no_motion_retry_s = float(control_config.get("no_motion_retry_s", 1.2))
    target_timeout_s = float(control_config.get("target_timeout_s", 20.0))
    max_attempts = int(control_config.get("max_send_attempts", 4))
    send_guard_delay_s = float(control_config.get("send_guard_delay_s", 0.04))
    post_success_delay_s = float(control_config.get("post_success_delay_s", 0.35))
    align_after_frame = bool(control_config.get("align_send_after_status_frame", True))
    fresh_frame_wait_s = float(control_config.get("fresh_status_frame_wait_s", 1.0))
    double_interval_s = float(control_config.get("double_pulse_interval_s", 0.10))
    preactivation_delay_s = float(control_config.get("preactivation_delay_s", 0.20))
    counters = [int(value) & 0xFF for value in control_config.get("counter_sequence", [127])]
    if not counters:
        raise ValueError("counter_sequence不能为空")

    if strategy == "double_pulse":
        strategy_parameter: Any = double_interval_s
    elif strategy == "preactivate_then_single":
        strategy_parameter = preactivation_delay_s
    elif strategy == "retry":
        strategy_parameter = no_motion_retry_s
    else:
        strategy_parameter = target_timeout_s

    start_frame = read_current_caps(client, frame_count=3)
    start_c1 = float(start_frame["c1_pf"])
    start_c2 = float(start_frame["c2_pf"])

    start_inside = abs(start_c1 - target_c1) <= c1_tol and abs(start_c2 - target_c2) <= c2_tol
    if start_inside:
        return _empty_success_at_target(
            context_json, strategy, strategy_parameter, target_c1, target_c2, start_c1, start_c2
        )

    step_start = time.perf_counter()
    first_send_perf: Optional[float] = None
    first_target_send_perf: Optional[float] = None
    last_send_perf: Optional[float] = None
    motion_perf: Optional[float] = None
    arrive_perf: Optional[float] = None
    stable_perf: Optional[float] = None
    attempts_at_motion: Optional[int] = None
    stable_count = 0
    frame_count = 0
    send_count = 0
    target_frame_count = 0
    preactivation_frame_count = 0
    counters_used: list[str] = []
    last_frame = start_frame
    last_tx_counter: Optional[int] = None
    last_tx_counter_hex = ""
    last_tx_role = ""
    pre_tx_frame: Optional[Dict[str, Any]] = start_frame

    # 固定发送计划。retry策略的后续重发在循环中动态加入。
    planned: list[Dict[str, Any]] = []
    if strategy == "single":
        planned = [{"offset": 0.0, "role": "target", "c1": target_c1, "c2": target_c2}]
    elif strategy == "double_pulse":
        planned = [
            {"offset": 0.0, "role": "target_pulse_1", "c1": target_c1, "c2": target_c2},
            {"offset": double_interval_s, "role": "target_pulse_2", "c1": target_c1, "c2": target_c2},
        ]
    elif strategy == "preactivate_then_single":
        planned = [
            {"offset": 0.0, "role": "preactivate", "c1": start_c1, "c2": start_c2},
            {"offset": preactivation_delay_s, "role": "target", "c1": target_c1, "c2": target_c2},
        ]
    else:
        planned = [{"offset": 0.0, "role": "target", "c1": target_c1, "c2": target_c2}]

    next_plan_index = 0
    next_retry_perf: Optional[float] = None

    def send_one(item: Dict[str, Any], planned_offset_s: float) -> None:
        nonlocal send_count, target_frame_count, preactivation_frame_count
        nonlocal first_send_perf, first_target_send_perf, last_send_perf
        nonlocal last_tx_counter, last_tx_counter_hex, last_tx_role, pre_tx_frame, next_retry_perf

        # 只有第一个发送或retry重发选择对齐；固定间隔脉冲不等待新状态帧，以免改变间隔。
        aligned = bool(align_after_frame and (strategy == "retry" or send_count == 0))
        if aligned and send_count > 0:
            fresh = client.read_one_frame(max_wait_s=fresh_frame_wait_s)
            if fresh is not None:
                pre_tx_frame = fresh
        counter = counters[send_count % len(counters)]
        tx = client.send_manual_caps(
            float(item["c1"]),
            float(item["c2"]),
            tx_counter=counter,
            guard_delay_s=send_guard_delay_s if aligned else 0.0,
        )
        send_count += 1
        role = str(item["role"])
        if role.startswith("target"):
            target_frame_count += 1
            if first_target_send_perf is None:
                first_target_send_perf = float(tx["perf_counter"])
        else:
            preactivation_frame_count += 1
        if first_send_perf is None:
            first_send_perf = float(tx["perf_counter"])
        last_send_perf = float(tx["perf_counter"])
        last_tx_counter = int(tx["tx_counter"])
        last_tx_counter_hex = str(tx["tx_counter_hex"])
        last_tx_role = role
        counters_used.append(last_tx_counter_hex)
        if strategy == "retry" and role.startswith("target"):
            next_retry_perf = last_send_perf + no_motion_retry_s
        if command_writer is not None:
            command_writer.writerow(
                _command_row(
                    context_json=context_json,
                    send_strategy=strategy,
                    strategy_parameter_s=strategy_parameter,
                    attempt_index=send_count,
                    send_role=role,
                    planned_offset_s=planned_offset_s,
                    tx=tx,
                    pre_tx_frame=pre_tx_frame,
                    aligned=aligned,
                )
            )
        pre_tx_frame = None

    while time.perf_counter() - step_start <= target_timeout_s:
        now_perf = time.perf_counter()

        # 到点后执行固定计划中的发送。
        while next_plan_index < len(planned):
            item = planned[next_plan_index]
            due = step_start + float(item["offset"])
            if now_perf + 1e-6 < due:
                break
            send_one(item, float(item["offset"]))
            next_plan_index += 1
            now_perf = time.perf_counter()

        # retry策略：无运动且达到重发时刻时，再发送同一目标。
        if (
            strategy == "retry"
            and next_plan_index >= len(planned)
            and motion_perf is None
            and send_count < max_attempts
            and next_retry_perf is not None
            and now_perf >= next_retry_perf
        ):
            send_one(
                {"offset": now_perf - step_start, "role": "target_retry", "c1": target_c1, "c2": target_c2},
                now_perf - step_start,
            )
            now_perf = time.perf_counter()

        # 对20～100 ms短脉冲间隔，不调用可能受串口timeout阻塞的读取，直接等待到发送时刻。
        if next_plan_index < len(planned):
            due = step_start + float(planned[next_plan_index]["offset"])
            remaining_to_send = due - now_perf
            if 0 < remaining_to_send <= max(client.timeout_s + 0.01, 0.02):
                time.sleep(remaining_to_send)
                continue

        # 下一次计划发送前用短超时读取，避免长时间阻塞。
        wait_s = max(client.timeout_s + 0.05, 0.12)
        if next_plan_index < len(planned):
            due = step_start + float(planned[next_plan_index]["offset"])
            wait_s = max(0.005, min(wait_s, due - now_perf))
        elif strategy == "retry" and motion_perf is None and next_retry_perf is not None:
            wait_s = max(0.005, min(wait_s, next_retry_perf - now_perf))

        frame = client.read_one_frame(max_wait_s=wait_s)
        if frame is None:
            continue

        frame_count += 1
        last_frame = frame
        frame_perf = float(frame["perf_counter"])
        read_c1 = float(frame["c1_pf"])
        read_c2 = float(frame["c2_pf"])
        err_c1 = abs(read_c1 - target_c1)
        err_c2 = abs(read_c2 - target_c2)
        inside = err_c1 <= c1_tol and err_c2 <= c2_tol
        moved = (
            abs(read_c1 - start_c1) >= motion_threshold
            or abs(read_c2 - start_c2) >= motion_threshold
        )

        if motion_perf is None and moved:
            motion_perf = frame_perf
            attempts_at_motion = send_count

        if inside:
            if arrive_perf is None:
                arrive_perf = frame_perf
            stable_count += 1
        else:
            stable_count = 0
            arrive_perf = None

        if frame_writer is not None:
            echo_low = int(frame.get("counter_tx_low", -1))
            echo_high = int(frame.get("counter_tx_high", -1))
            frame_writer.writerow(
                {
                    "context_json": context_json,
                    "send_strategy": strategy,
                    "strategy_parameter_s": strategy_parameter,
                    "target_c1_pf": target_c1,
                    "target_c2_pf": target_c2,
                    "attempts_at_frame": send_count,
                    "last_tx_role": last_tx_role,
                    "last_tx_counter": "" if last_tx_counter is None else last_tx_counter,
                    "last_tx_counter_hex": last_tx_counter_hex,
                    "echo_matches_last_tx_low": int(last_tx_counter is not None and echo_low == last_tx_counter),
                    "echo_matches_last_tx_high": int(last_tx_counter is not None and echo_high == last_tx_counter),
                    "read_c1_pf": read_c1,
                    "read_c2_pf": read_c2,
                    "error_c1_pf": err_c1,
                    "error_c2_pf": err_c2,
                    "motion_detected_frame": int(moved),
                    "inside_tolerance_frame": int(inside),
                    "stable_count": stable_count,
                    **frame,
                }
            )

        if stable_count >= stable_required:
            stable_perf = frame_perf
            break

    success = stable_perf is not None
    final_c1 = _finite_or_nan(last_frame.get("c1_pf"))
    final_c2 = _finite_or_nan(last_frame.get("c2_pf"))

    if success and post_success_delay_s > 0:
        time.sleep(post_success_delay_s)

    first_send_success: Any = ""
    if send_count > 0:
        if attempts_at_motion is not None:
            first_send_success = int(attempts_at_motion == 1)
        elif success:
            first_send_success = int(send_count == 1)

    failure_reason = ""
    if not success:
        if motion_perf is not None:
            failure_reason = "已检测到运动，但在总超时时间内未稳定到位"
        elif strategy == "single":
            failure_reason = "单次发送后在观察时间内未检测到运动"
        elif strategy == "double_pulse":
            failure_reason = "双帧发送后在观察时间内未检测到运动"
        elif strategy == "preactivate_then_single":
            failure_reason = "预激活后单次目标发送未触发运动"
        elif send_count >= max_attempts:
            failure_reason = "达到最大重发次数后仍未检测到运动"
        else:
            failure_reason = "目标执行总超时"

    def delta(end: Optional[float], begin: Optional[float]) -> float:
        if end is None or begin is None:
            return math.nan
        return max(0.0, float(end) - float(begin))

    return {
        "context_json": context_json,
        "send_strategy": strategy,
        "strategy_parameter_s": strategy_parameter,
        "target_c1_pf": target_c1,
        "target_c2_pf": target_c2,
        "actual_start_c1_pf": start_c1,
        "actual_start_c2_pf": start_c2,
        "actual_final_c1_pf": final_c1,
        "actual_final_c2_pf": final_c2,
        "final_error_c1_pf": abs(final_c1 - target_c1) if math.isfinite(final_c1) else math.nan,
        "final_error_c2_pf": abs(final_c2 - target_c2) if math.isfinite(final_c2) else math.nan,
        "already_at_target": 0,
        "movement_required": 1,
        "success_flag": int(success),
        "timeout_flag": int(not success),
        "motion_detected": int(motion_perf is not None),
        "first_send_success": first_send_success,
        "send_attempts": send_count,
        "physical_frame_count": send_count,
        "target_frame_count": target_frame_count,
        "preactivation_frame_count": preactivation_frame_count,
        "attempts_to_motion": "" if attempts_at_motion is None else attempts_at_motion,
        "tx_counters_used": ";".join(counters_used),
        "first_send_to_motion_s": delta(motion_perf, first_send_perf),
        "target_send_to_motion_s": delta(motion_perf, first_target_send_perf),
        "motion_to_arrive_s": delta(arrive_perf, motion_perf),
        "arrive_to_stable_s": delta(stable_perf, arrive_perf),
        "first_send_to_stable_s": delta(stable_perf, first_send_perf),
        "target_send_to_stable_s": delta(stable_perf, first_target_send_perf),
        "last_send_to_stable_s": delta(stable_perf, last_send_perf),
        "frame_count": frame_count,
        "failure_reason": failure_reason,
    }
