#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step02：诊断匹配器为何通常需要两帧，并自动验证推荐发送策略。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
from typing import Any, Dict

import pandas as pd
import yaml

from reliable_matcher_control import (
    COMMAND_LOG_FIELDS,
    FRAME_LOG_FIELDS,
    TARGET_RESULT_FIELDS,
    build_client,
    create_output_dir,
    execute_target,
    load_yaml,
    open_csv_writer,
    require_hardware_safety,
    validate_target_range,
)


PROJECT_ROOT = Path(__file__).resolve().parent
HARDWARE_CONFIG = PROJECT_ROOT / "config" / "hardware.yaml"
TEST_CONFIG = PROJECT_ROOT / "config" / "communication_test.yaml"
OUTPUT_ROOT = PROJECT_ROOT / "outputs"


def _movement_only(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df.copy()
    flag = pd.to_numeric(df["movement_required"], errors="coerce").fillna(0) == 1
    return df[flag].copy()


def _strategy_config(base: Dict[str, Any], strategy: str, value: float | None = None) -> Dict[str, Any]:
    cfg = deepcopy(base)
    cfg["send_strategy"] = strategy
    if strategy == "single" and value is not None:
        cfg["target_timeout_s"] = float(value)
        cfg["max_send_attempts"] = 1
    elif strategy == "double_pulse" and value is not None:
        cfg["double_pulse_interval_s"] = float(value)
        cfg["max_send_attempts"] = 2
    elif strategy == "preactivate_then_single" and value is not None:
        cfg["preactivation_delay_s"] = float(value)
        cfg["max_send_attempts"] = 2
    return cfg


def _strategy_id(strategy: str, value: float | None) -> str:
    if value is None:
        return strategy
    return f"{strategy}_{value:.3f}s"


def _discard_summary(client) -> pd.DataFrame:
    rows = []
    for byte_value, count in sorted(client.discarded_byte_counts.items()):
        rows.append(
            {
                "byte_dec": int(byte_value),
                "byte_hex": f"0x{int(byte_value):02X}",
                "count": int(count),
                "classification": "expected_padding" if int(byte_value) == 0xFF else "other_discarded_byte",
            }
        )
    return pd.DataFrame(rows, columns=["byte_dec", "byte_hex", "count", "classification"])


def main() -> None:
    hardware = load_yaml(HARDWARE_CONFIG)
    config = load_yaml(TEST_CONFIG)
    require_hardware_safety(hardware)

    test_cfg = config["control_test"]
    mode = str(test_cfg.get("mode", "mechanism_diagnostic")).strip().lower()
    if mode != "mechanism_diagnostic":
        raise ValueError("V2.3默认只支持control_test.mode=mechanism_diagnostic")

    targets = [list(map(float, item)) for item in test_cfg["targets"]]
    if not targets:
        raise ValueError("诊断目标不能为空")
    for target in targets:
        validate_target_range(*target, hardware)
    base_control = config["control"]
    diagnostic_cfg = test_cfg["diagnostic"]
    recovery_cfg = _strategy_config(base_control, "retry")
    recovery_cfg.update(test_cfg.get("recovery_control", {}))
    recovery_cfg["send_strategy"] = "retry"

    out_dir = create_output_dir(OUTPUT_ROOT, "step02_mechanism_diagnostic")
    (OUTPUT_ROOT / "latest_communication_validation.json").write_text(
        json.dumps({"version": "2.3.0", "ready_for_algorithm_replay": False,
                    "status": "diagnostic_in_progress", "run_directory": out_dir.name}), encoding="utf-8")
    shutil.copy2(HARDWARE_CONFIG, out_dir / "hardware_config_snapshot.yaml")
    shutil.copy2(TEST_CONFIG, out_dir / "communication_test_config_snapshot.yaml")
    frame_file, frame_writer = open_csv_writer(out_dir / "frame_log.csv", FRAME_LOG_FIELDS)
    command_file, command_writer = open_csv_writer(out_dir / "command_log.csv", COMMAND_LOG_FIELDS)
    result_fields = [
        "diagnostic_phase",
        "strategy_id",
        "condition_value_s",
        "condition_index",
        "repeat_index",
        "target_index",
        "is_recovery",
        "is_verification",
        *TARGET_RESULT_FIELDS,
    ]
    result_file, result_writer = open_csv_writer(out_dir / "target_results.csv", result_fields)

    client = build_client(hardware, out_dir / "raw_serial_stream.bin")
    rows: list[Dict[str, Any]] = []

    def run_target(
        phase: str,
        strategy: str,
        value: float | None,
        repeat_index: int,
        target_index: int,
        target: list[float],
        control_cfg: Dict[str, Any],
        condition_index: int = 1,
        is_recovery: bool = False,
        is_verification: bool = False,
    ) -> Dict[str, Any]:
        sid = _strategy_id(strategy, value)
        context = {
            "experiment": "communication_mechanism_diagnostic",
            "diagnostic_phase": phase,
            "strategy_id": sid,
            "condition_value_s": value,
            "condition_index": condition_index,
            "repeat_index": repeat_index,
            "target_index": target_index,
            "is_recovery": is_recovery,
            "is_verification": is_verification,
        }
        c1_pf, c2_pf = target
        result = execute_target(
            client=client,
            target_c1_pf=c1_pf,
            target_c2_pf=c2_pf,
            control_config=control_cfg,
            hardware_config=hardware,
            frame_writer=frame_writer,
            command_writer=command_writer,
            context=context,
        )
        row = {
            "diagnostic_phase": phase,
            "strategy_id": sid,
            "condition_value_s": "" if value is None else value,
            "condition_index": condition_index,
            "repeat_index": repeat_index,
            "target_index": target_index,
            "is_recovery": int(is_recovery),
            "is_verification": int(is_verification),
            **result,
        }
        result_writer.writerow(row)
        rows.append(row)
        frame_file.flush()
        command_file.flush()
        result_file.flush()
        return result

    def recover_if_needed(target: list[float], failed_result: Dict[str, Any], phase: str, index: int) -> None:
        if int(failed_result.get("success_flag", 0)) == 1:
            return
        print("          诊断目标未到位，使用已验证的1.2 s重发策略恢复到该目标。")
        recovery = run_target(
            phase=f"{phase}_recovery",
            strategy="retry",
            value=float(recovery_cfg.get("no_motion_retry_s", 1.2)),
            repeat_index=1,
            target_index=index,
            target=target,
            control_cfg=recovery_cfg,
            is_recovery=True,
        )
        if int(recovery.get("success_flag", 0)) != 1:
            raise RuntimeError(f"恢复定位失败：{recovery.get('failure_reason')}")

    print(f"[Step02 V2.3] 输出目录：{out_dir}")
    print("[Step02 V2.3] 将依次测试：单帧长等待、双帧间隔扫描、手动模式预激活和推荐策略复核。")
    print("[Step02 V2.3] 本步骤会真实控制匹配器，按Ctrl+C可停止并关闭串口。")

    selected: Dict[str, Any] | None = None
    verification_rows: pd.DataFrame = pd.DataFrame()

    try:
        client.open()

        # A. 单帧长等待：排除第一帧只是延迟执行。
        single_cfg = diagnostic_cfg.get("single_frame", {})
        if bool(single_cfg.get("enabled", True)):
            observation_s = float(single_cfg.get("observation_s", 3.0))
            repeat_count = int(single_cfg.get("repeat_count", 1))
            control_cfg = _strategy_config(base_control, "single", observation_s)
            print(f"\n[A] 单帧长等待：每个目标只发送1帧，观察{observation_s:.3f} s。")
            for repeat_index in range(1, repeat_count + 1):
                for target_index, target in enumerate(targets, start=1):
                    print(
                        f"[A] repeat={repeat_index}/{repeat_count}, target={target_index}/{len(targets)}: "
                        f"C1={target[0]:.1f}, C2={target[1]:.1f}"
                    )
                    result = run_target(
                        "single_frame_long_wait",
                        "single",
                        observation_s,
                        repeat_index,
                        target_index,
                        target,
                        control_cfg,
                    )
                    print(
                        f"    success={result['success_flag']}, motion={result['motion_detected']}, "
                        f"frames={result['physical_frame_count']}, time={result['first_send_to_stable_s']}"
                    )
                    recover_if_needed(target, result, "single_frame_long_wait", target_index)

        # B. 双帧间隔扫描。
        double_cfg = diagnostic_cfg.get("double_pulse", {})
        if bool(double_cfg.get("enabled", True)):
            intervals = [float(v) for v in double_cfg.get("intervals_s", [0.02, 0.05, 0.1, 0.2, 0.5])]
            repeat_count = int(double_cfg.get("repeat_count_per_interval", 1))
            for condition_index, interval_s in enumerate(intervals, start=1):
                control_cfg = _strategy_config(base_control, "double_pulse", interval_s)
                print(f"\n[B] 双帧间隔={interval_s:.3f} s。")
                for repeat_index in range(1, repeat_count + 1):
                    for target_index, target in enumerate(targets, start=1):
                        result = run_target(
                            "double_pulse_interval_scan",
                            "double_pulse",
                            interval_s,
                            repeat_index,
                            target_index,
                            target,
                            control_cfg,
                            condition_index=condition_index,
                        )
                        print(
                            f"[B] interval={interval_s:.3f}, target={target_index}/{len(targets)}, "
                            f"success={result['success_flag']}, attempts_to_motion={result['attempts_to_motion']}, "
                            f"time={result['first_send_to_stable_s']}"
                        )
                        recover_if_needed(target, result, "double_pulse_interval_scan", target_index)

        # C. 先向当前位置发一帧，再单次发送目标。
        pre_cfg = diagnostic_cfg.get("preactivation", {})
        if bool(pre_cfg.get("enabled", True)):
            delays = [float(v) for v in pre_cfg.get("delays_s", [0.05, 0.2])]
            repeat_count = int(pre_cfg.get("repeat_count_per_delay", 1))
            for condition_index, delay_s in enumerate(delays, start=1):
                control_cfg = _strategy_config(base_control, "preactivate_then_single", delay_s)
                print(f"\n[C] 手动预激活延时={delay_s:.3f} s。")
                for repeat_index in range(1, repeat_count + 1):
                    for target_index, target in enumerate(targets, start=1):
                        result = run_target(
                            "manual_preactivation_scan",
                            "preactivate_then_single",
                            delay_s,
                            repeat_index,
                            target_index,
                            target,
                            control_cfg,
                            condition_index=condition_index,
                        )
                        print(
                            f"[C] delay={delay_s:.3f}, target={target_index}/{len(targets)}, "
                            f"success={result['success_flag']}, time={result['first_send_to_stable_s']}"
                        )
                        recover_if_needed(target, result, "manual_preactivation_scan", target_index)

        # 根据诊断数据选择成功率达标且总时间最短的固定发送策略。
        diagnosis_df = pd.DataFrame(rows)
        diagnosis_df = diagnosis_df[
            (pd.to_numeric(diagnosis_df["is_recovery"], errors="coerce").fillna(0) == 0)
            & (pd.to_numeric(diagnosis_df["is_verification"], errors="coerce").fillna(0) == 0)
        ].copy()
        diagnosis_df = _movement_only(diagnosis_df)

        summary_rows = []
        for strategy_id, group in diagnosis_df.groupby("strategy_id", sort=False):
            success = pd.to_numeric(group["success_flag"], errors="coerce")
            total_time = pd.to_numeric(group["first_send_to_stable_s"], errors="coerce")
            target_time = pd.to_numeric(group["target_send_to_stable_s"], errors="coerce")
            frames = pd.to_numeric(group["physical_frame_count"], errors="coerce")
            attempts_to_motion = pd.to_numeric(group["attempts_to_motion"], errors="coerce")
            successful = success == 1
            first_frame_motion_rate = (attempts_to_motion[successful] == 1).mean() if successful.any() else float("nan")
            first = group.iloc[0]
            summary_rows.append(
                {
                    "strategy_id": strategy_id,
                    "send_strategy": first["send_strategy"],
                    "strategy_parameter_s": pd.to_numeric(pd.Series([first["strategy_parameter_s"]]), errors="coerce").iloc[0],
                    "movement_target_count": len(group),
                    "success_rate": success.mean(),
                    "mean_first_send_to_stable_s": total_time[successful].mean(),
                    "mean_target_send_to_stable_s": target_time[successful].mean(),
                    "mean_physical_frame_count": frames.mean(),
                    "motion_after_first_frame_rate": first_frame_motion_rate,
                }
            )
        strategy_summary = pd.DataFrame(
            summary_rows,
            columns=[
                "strategy_id", "send_strategy", "strategy_parameter_s",
                "movement_target_count", "success_rate",
                "mean_first_send_to_stable_s", "mean_target_send_to_stable_s",
                "mean_physical_frame_count", "motion_after_first_frame_rate",
            ],
        )
        strategy_summary.to_csv(out_dir / "strategy_summary.csv", index=False, encoding="utf-8-sig")

        selection_cfg = diagnostic_cfg.get("selection", {})
        min_success_rate = float(selection_cfg.get("minimum_success_rate", 1.0))
        candidates = strategy_summary[
            pd.to_numeric(strategy_summary["success_rate"], errors="coerce") >= min_success_rate
        ].copy() if not strategy_summary.empty else strategy_summary.copy()
        candidates = candidates[pd.to_numeric(candidates["movement_target_count"], errors="coerce") >= len(targets)]
        if not candidates.empty:
            candidates = candidates.sort_values(
                ["mean_first_send_to_stable_s", "mean_physical_frame_count"],
                kind="stable",
            )
            best = candidates.iloc[0]
            selected = {
                "strategy_id": str(best["strategy_id"]),
                "send_strategy": str(best["send_strategy"]),
                "strategy_parameter_s": float(best["strategy_parameter_s"]),
                "diagnostic_success_rate": float(best["success_rate"]),
                "diagnostic_mean_time_s": float(best["mean_first_send_to_stable_s"]),
            }

            # D. 自动复核推荐策略。
            verify_repeats = int(selection_cfg.get("verification_repeat_count", 3))
            verify_control = _strategy_config(
                base_control,
                selected["send_strategy"],
                selected["strategy_parameter_s"],
            )
            print(
                f"\n[D] 推荐策略：{selected['strategy_id']}。"
                f"开始{len(targets) * verify_repeats}次连续复核。"
            )
            verify_start = len(rows)
            for repeat_index in range(1, verify_repeats + 1):
                for target_index, target in enumerate(targets, start=1):
                    result = run_target(
                        "recommended_strategy_verification",
                        selected["send_strategy"],
                        selected["strategy_parameter_s"],
                        repeat_index,
                        target_index,
                        target,
                        verify_control,
                        is_verification=True,
                    )
                    print(
                        f"[D] repeat={repeat_index}/{verify_repeats}, target={target_index}/{len(targets)}, "
                        f"success={result['success_flag']}, time={result['first_send_to_stable_s']}"
                    )
                    if int(result.get("success_flag", 0)) != 1:
                        recover_if_needed(target, result, "recommended_strategy_verification", target_index)
            verification_rows = pd.DataFrame(rows[verify_start:])
            verification_rows = verification_rows[
                pd.to_numeric(verification_rows["is_verification"], errors="coerce").fillna(0) == 1
            ].copy()
        else:
            print("\n[D] 没有诊断策略达到最低成功率，不执行推荐策略复核。")

    except KeyboardInterrupt:
        print("[Step02 V2.3] 用户中止。已保存此前日志。")
    except Exception as exc:
        failed_validation = {
            "version": "2.3.0", "ready_for_algorithm_replay": False,
            "status": "failed", "run_directory": out_dir.name,
            "failure_reason": repr(exc),
        }
        failure_text = json.dumps(failed_validation, ensure_ascii=False, indent=2)
        (out_dir / "communication_validation.json").write_text(failure_text, encoding="utf-8")
        (OUTPUT_ROOT / "latest_communication_validation.json").write_text(failure_text, encoding="utf-8")
        raise
    finally:
        client.close()
        frame_file.close()
        command_file.close()
        result_file.close()

    all_df = pd.DataFrame(rows)
    all_df.to_csv(out_dir / "target_results_copy.csv", index=False, encoding="utf-8-sig")

    discard_df = _discard_summary(client)
    discard_df.to_csv(out_dir / "discarded_byte_summary.csv", index=False, encoding="utf-8-sig")
    ff_count = int(client.discarded_byte_counts.get(0xFF, 0))
    other_discard_count = int(client.discarded_bytes_total - ff_count)

    verify_success_rate = float("nan")
    verify_mean_time = float("nan")
    verify_count = 0
    if not verification_rows.empty:
        verification_rows = _movement_only(verification_rows)
        verify_count = len(verification_rows)
        verify_success = pd.to_numeric(verification_rows["success_flag"], errors="coerce")
        verify_time = pd.to_numeric(verification_rows["first_send_to_stable_s"], errors="coerce")
        verify_success_rate = verify_success.mean()
        verify_mean_time = verify_time[verify_success == 1].mean()

    required_verify_count = len(targets) * int(
        diagnostic_cfg.get("selection", {}).get("verification_repeat_count", 3)
    )
    ready = bool(
        selected is not None
        and verify_count == required_verify_count
        and not pd.isna(verify_success_rate)
        and verify_success_rate == 1.0
    )

    control_override: Dict[str, Any] = {}
    if selected is not None:
        control_override = {
            "send_strategy": selected["send_strategy"],
            "counter_sequence": [int(value) for value in base_control.get("counter_sequence", [127])],
        }
        if selected["send_strategy"] == "double_pulse":
            control_override["double_pulse_interval_s"] = selected["strategy_parameter_s"]
        elif selected["send_strategy"] == "preactivate_then_single":
            control_override["preactivation_delay_s"] = selected["strategy_parameter_s"]

    validation = {
        "version": "2.3.0",
        "validated_hardware": {key: hardware[key] for key in ("serial", "matcher")},
        "run_directory": out_dir.name,
        "test_mode": mode,
        "recommended_strategy": selected,
        "recommended_control_override": control_override,
        "verification_target_count": verify_count,
        "verification_success_rate": None if pd.isna(verify_success_rate) else float(verify_success_rate),
        "verification_mean_time_s": None if pd.isna(verify_mean_time) else float(verify_mean_time),
        "ready_for_algorithm_replay": ready,
        "discarded_bytes_total": int(client.discarded_bytes_total),
        "discarded_ff_padding_count": ff_count,
        "discarded_other_byte_count": other_discard_count,
    }
    validation_text = json.dumps(validation, ensure_ascii=False, indent=2)
    (out_dir / "communication_validation.json").write_text(validation_text, encoding="utf-8")
    (OUTPUT_ROOT / "latest_communication_validation.json").write_text(validation_text, encoding="utf-8")

    if control_override:
        recommended_yaml = {
            "source_step02_run": out_dir.name,
            "ready_for_algorithm_replay": ready,
            "control_override": control_override,
        }
        (out_dir / "recommended_strategy.yaml").write_text(
            yaml.safe_dump(recommended_yaml, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    summary_lines = [
        "匹配器Step02通信机制诊断摘要（V2.3）",
        f"诊断及复核记录总数：{len(all_df)}",
        f"推荐策略：{selected['strategy_id'] if selected else '无'}",
        f"复核移动目标数：{verify_count}",
        f"复核最终到位成功率：{verify_success_rate * 100:.2f}%" if not pd.isna(verify_success_rate) else "复核最终到位成功率：无",
        f"复核平均硬件时间：{verify_mean_time:.6f} s" if not pd.isna(verify_mean_time) else "复核平均硬件时间：无",
        f"解析前丢弃字节总数：{client.discarded_bytes_total}",
        f"其中0xFF填充字节：{ff_count}",
        f"其他丢弃字节：{other_discard_count}",
        f"允许进入Step03：{'是' if ready else '否'}",
        "",
        "各策略诊断结果：",
    ]
    if (out_dir / "strategy_summary.csv").exists():
        summary_df = pd.read_csv(out_dir / "strategy_summary.csv")
        summary_lines.append(summary_df.to_string(index=False))
    else:
        summary_lines.append("未形成完整策略统计。")
    summary = "\n".join(summary_lines)
    (out_dir / "summary.txt").write_text(summary, encoding="utf-8")
    print("\n" + summary)


if __name__ == "__main__":
    main()
