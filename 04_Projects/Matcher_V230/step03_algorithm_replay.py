#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step03：读取统一算法CSV，在真实匹配器上逐条执行C1/C2目标。"""

from __future__ import annotations

import json
import shutil
import math
import time
from pathlib import Path
from typing import Any, Dict

import pandas as pd

from matcher_protocol import quantize_cap_pf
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
from replay_metrics import write_metrics


PROJECT_ROOT = Path(__file__).resolve().parent
HARDWARE_CONFIG = PROJECT_ROOT / "config" / "hardware.yaml"
REPLAY_CONFIG = PROJECT_ROOT / "config" / "algorithm_replay.yaml"
OUTPUT_ROOT = PROJECT_ROOT / "outputs"




def require_communication_validation(experiment_cfg: Dict[str, Any]) -> Dict[str, Any]:
    if not bool(experiment_cfg.get("require_step02_pass", True)):
        return {}
    validation_path = OUTPUT_ROOT / "latest_communication_validation.json"
    if not validation_path.exists():
        raise RuntimeError(
            "未找到Step02通信验证结果。请先运行python step02_control_test.py，"
            "并确保推荐发送策略已完成连续复核。"
        )
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    hardware = load_yaml(HARDWARE_CONFIG)
    if validation.get("version") != "2.3.0" or validation.get("validated_hardware") != {
        key: hardware[key] for key in ("serial", "matcher")
    }:
        raise RuntimeError("需要使用 V2.3 和当前硬件配置重新完成 Step02，旧版时序验证不适用。")
    if validation.get("ready_for_algorithm_replay") is not True:
        raise RuntimeError(
            "最近一次Step02尚未通过算法回放门槛："
            f"复核成功率={validation.get('verification_success_rate')}，"
            f"推荐策略={validation.get('recommended_strategy')}。"
            "请先完成V2.2 Step02通信机制诊断。"
        )
    return validation

def load_algorithm_table(path: Path, mode: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    required = {
        "method",
        "sample_order",
        "sample_id",
        "command_order",
        "target_c1_pf",
        "target_c2_pf",
    }
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"算法CSV缺少字段：{missing}")

    if df.empty:
        raise ValueError("算法CSV没有指令")
    for column in ("sample_order", "command_order", "target_c1_pf", "target_c2_pf"):
        df[column] = pd.to_numeric(df[column], errors="raise")
        if not df[column].map(math.isfinite).all():
            raise ValueError(f"{column} 含非有限值")
    for column in ("sample_order", "command_order"):
        if not ((df[column] >= 1) & (df[column] % 1 == 0)).all():
            raise ValueError(f"{column} 必须是正整数")
    if df[["method", "sample_id"]].isna().any().any():
        raise ValueError("method/sample_id 不能为空")
    if df["method"].nunique() != 1:
        raise ValueError("一次回放只能包含一个算法，避免混合起点和统计")
    if df.duplicated(["method", "sample_id", "command_order"]).any():
        raise ValueError("同一样本存在重复 command_order")
    if (df.groupby("sample_id")["sample_order"].nunique() > 1).any() or (
        df.groupby("sample_order")["sample_id"].nunique() > 1
    ).any():
        raise ValueError("sample_order 与 sample_id 必须一一对应")
    if mode == "single_target" and df.groupby("sample_id").size().max() != 1:
        raise ValueError("single_target模式要求每个sample_id只有一条指令")
    if mode not in {"single_target", "command_sequence"}:
        raise ValueError(f"不支持的algorithm.mode：{mode}")

    df = df.sort_values(["sample_order", "command_order"], kind="stable").reset_index(drop=True)
    df["target_c1_command_pf"] = df["target_c1_pf"].map(quantize_cap_pf)
    df["target_c2_command_pf"] = df["target_c2_pf"].map(quantize_cap_pf)
    return df


def main() -> None:
    hardware = load_yaml(HARDWARE_CONFIG)
    replay = load_yaml(REPLAY_CONFIG)
    require_hardware_safety(hardware)

    algorithm_cfg = replay["algorithm"]
    experiment_cfg = replay["experiment"]
    repeat_count = int(experiment_cfg.get("repeat_count", 1))
    if repeat_count < 1:
        raise ValueError("repeat_count 必须大于零")
    if not experiment_cfg.get("continuous_samples", True):
        raise ValueError("当前支持连续样本回放；不支持静默忽略 continuous_samples=false")
    control_cfg = dict(replay["control"])
    validation = require_communication_validation(experiment_cfg)
    if bool(experiment_cfg.get("use_step02_recommended_strategy", True)):
        override = validation.get("recommended_control_override", {}) if validation else {}
        if not override:
            raise RuntimeError("Step02未提供可用的recommended_control_override，不能开始算法回放。")
        control_cfg.update(override)
        print(f"[Step03] 已采用Step02推荐发送策略：{override}")
    algorithm_name = str(algorithm_cfg["name"])
    mode = str(algorithm_cfg["mode"])
    input_path = PROJECT_ROOT / str(algorithm_cfg["input_file"])
    df = load_algorithm_table(input_path, mode)
    if set(df["method"].astype(str)) != {algorithm_name}:
        raise ValueError("配置算法名称与CSV不一致")
    for row in df.itertuples():
        validate_target_range(row.target_c1_command_pf, row.target_c2_command_pf, hardware)

    out_dir = create_output_dir(OUTPUT_ROOT, f"step03_{algorithm_name}")
    shutil.copy2(input_path, out_dir / "input_data_snapshot.csv")
    shutil.copy2(HARDWARE_CONFIG, out_dir / "hardware_config_snapshot.yaml")
    shutil.copy2(REPLAY_CONFIG, out_dir / "algorithm_replay_config_snapshot.yaml")
    if validation:
        (out_dir / "step02_validation_snapshot.json").write_text(
            json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    (out_dir / "effective_control.json").write_text(
        json.dumps(control_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    frame_file, frame_writer = open_csv_writer(out_dir / "frame_log.csv", FRAME_LOG_FIELDS)
    command_file, command_writer = open_csv_writer(out_dir / "command_log.csv", COMMAND_LOG_FIELDS)

    metadata_fields = [
        "repeat_index",
        "method",
        "sample_order",
        "sample_id",
        "R_ohm",
        "X_ohm",
        "command_order",
        "is_final_target",
        "target_c1_raw_pf",
        "target_c2_raw_pf",
        "target_c1_command_pf",
        "target_c2_command_pf",
    ]
    result_file, result_writer = open_csv_writer(
        out_dir / "algorithm_results.csv",
        [*metadata_fields, *TARGET_RESULT_FIELDS],
    )

    client = build_client(hardware, out_dir / "raw_serial_stream.bin")
    all_results = []
    stop_on_failure = bool(experiment_cfg.get("stop_on_failure", True))

    print(f"[Step03] 算法：{algorithm_name}，模式：{mode}，指令数：{len(df)}")
    print(f"[Step03] 输出目录：{out_dir}")

    run_started = time.perf_counter()
    reset_wall_s = 0.0
    run_error = None
    interrupted = False
    try:
        client.open()
        for repeat_index in range(1, repeat_count + 1):
            if bool(experiment_cfg.get("reset_before_run", True)):
                reset_context = {
                    "experiment": "initial_positioning",
                    "repeat_index": repeat_index,
                    "algorithm": algorithm_name,
                }
                print(
                    f"[Step03] 第{repeat_index}轮初始定位："
                    f"C1={experiment_cfg['initial_c1_pf']}, C2={experiment_cfg['initial_c2_pf']}"
                )
                reset_result = execute_target(
                    client,
                    float(experiment_cfg["initial_c1_pf"]),
                    float(experiment_cfg["initial_c2_pf"]),
                    control_cfg,
                    hardware,
                    frame_writer,
                    command_writer,
                    reset_context,
                )
                reset_wall_s += reset_result["execute_wall_s"]
                if not reset_result["success_flag"]:
                    raise RuntimeError(f"初始定位失败：{reset_result['failure_reason']}")

            for row_index, source in df.iterrows():
                metadata: Dict[str, Any] = {
                    "repeat_index": repeat_index,
                    "method": source.get("method", algorithm_name),
                    "sample_order": source.get("sample_order"),
                    "sample_id": source.get("sample_id"),
                    "R_ohm": source.get("R_ohm", ""),
                    "X_ohm": source.get("X_ohm", ""),
                    "command_order": source.get("command_order"),
                    "is_final_target": source.get("is_final_target", ""),
                    "target_c1_raw_pf": source.get("target_c1_raw_pf", source["target_c1_pf"]),
                    "target_c2_raw_pf": source.get("target_c2_raw_pf", source["target_c2_pf"]),
                    "target_c1_command_pf": source["target_c1_command_pf"],
                    "target_c2_command_pf": source["target_c2_command_pf"],
                }
                context = {
                    "experiment": "algorithm_replay",
                    "repeat_index": repeat_index,
                    "algorithm": algorithm_name,
                    "sample_order": int(source["sample_order"]),
                    "sample_id": str(source["sample_id"]),
                    "command_order": int(source["command_order"]),
                }
                print(
                    f"[Step03] repeat={repeat_index}/{repeat_count}, "
                    f"row={row_index + 1}/{len(df)}, sample={source['sample_id']}, "
                    f"command={source['command_order']}, "
                    f"target=({source['target_c1_command_pf']:.1f}, {source['target_c2_command_pf']:.1f})"
                )
                result = execute_target(
                    client,
                    float(source["target_c1_command_pf"]),
                    float(source["target_c2_command_pf"]),
                    control_cfg,
                    hardware,
                    frame_writer,
                    command_writer,
                    context,
                )
                combined = {**metadata, **result}
                result_writer.writerow(combined)
                all_results.append(combined)
                frame_file.flush()
                command_file.flush()
                result_file.flush()
                if not result["success_flag"] and stop_on_failure:
                    raise RuntimeError(f"算法指令执行失败：{result['failure_reason']}")
    except KeyboardInterrupt:
        interrupted = True
        print("[Step03] 用户中止。")
    except Exception as exc:
        run_error = exc
    finally:
        client.close()
        frame_file.close()
        command_file.close()
        result_file.close()
        write_metrics(out_dir, all_results, df, repeat_count, {
            "run_wall_s": time.perf_counter() - run_started,
            "initial_positioning_call_wall_s": reset_wall_s,
            "interrupted": interrupted,
            "error": str(run_error) if run_error else "",
        })

    results = pd.DataFrame(all_results)
    if results.empty:
        summary = "未完成任何算法指令。"
    else:
        movement = pd.to_numeric(results.get("movement_required", 1), errors="coerce").fillna(0) == 1
        moved = results[movement].copy()
        success = moved[pd.to_numeric(moved["success_flag"], errors="coerce") == 1]
        times = pd.to_numeric(success["first_send_to_stable_s"], errors="coerce")
        first_send = pd.to_numeric(moved["first_send_success"], errors="coerce")
        attempts = pd.to_numeric(moved["send_attempts"], errors="coerce")
        summary = "\n".join(
            [
                f"{algorithm_name}匹配器硬件回放摘要",
                f"输入指令数：{len(df)}",
                f"已记录指令数：{len(results)}",
                f"实际移动指令数：{len(moved)}",
                f"移动指令最终到位成功率：{pd.to_numeric(moved['success_flag'], errors='coerce').mean() * 100:.2f}%" if not moved.empty else "移动指令最终到位成功率：无",
                f"单帧/重试策略单次成功率：{first_send.mean() * 100:.2f}%" if first_send.notna().any() else "单次发送成功率：双帧/预激活策略不适用",
                f"成功移动指令累计发送到稳定时间：{times.sum():.6f} s",
                f"成功移动指令平均发送到稳定时间：{times.mean():.6f} s",
                f"全部已记录指令调用耗时（含失败及前后等待）：{pd.to_numeric(results['execute_wall_s']).sum():.6f} s",
                f"移动指令平均发送次数：{attempts.mean():.3f}" if not moved.empty else "移动指令平均发送次数：无",
                "完整运行及初始定位耗时见 run_metrics.json；每个样本的多条命令合计见 sample_metrics.csv。",
                "这些是预生成轨迹的硬件回放时间，不包含在线算法计算和负载测量。",
            ]
        )
    (out_dir / "summary.txt").write_text(summary, encoding="utf-8")
    print(summary)
    if run_error is not None:
        raise run_error


if __name__ == "__main__":
    main()
