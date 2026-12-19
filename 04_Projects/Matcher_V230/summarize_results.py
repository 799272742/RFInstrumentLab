#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总最近一次Step02或Step03实验结果。无需命令行参数。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent
OUTPUT_ROOT = PROJECT_ROOT / "outputs"

# 指定某次结果目录时填入Path；保持None则自动选择最近目录。
TARGET_RUN_DIR = None


def find_latest_run() -> Path:
    candidates = []
    for path in OUTPUT_ROOT.glob("*"):
        if not path.is_dir():
            continue
        if (path / "algorithm_results.csv").exists() or (path / "target_results.csv").exists():
            candidates.append(path)
    if not candidates:
        raise FileNotFoundError("outputs中没有可汇总的Step02或Step03结果目录")
    return max(candidates, key=lambda item: item.stat().st_mtime)


def _movement_only(df: pd.DataFrame) -> pd.DataFrame:
    if "movement_required" in df.columns:
        mask = pd.to_numeric(df["movement_required"], errors="coerce").fillna(0) == 1
    elif "already_at_target" in df.columns:
        mask = pd.to_numeric(df["already_at_target"], errors="coerce").fillna(0) == 0
    else:
        mask = pd.to_numeric(df["send_attempts"], errors="coerce").fillna(0) > 0
    return df[mask].copy()


def main() -> None:
    run_dir = Path(TARGET_RUN_DIR) if TARGET_RUN_DIR else find_latest_run()
    result_path = run_dir / "algorithm_results.csv"
    if not result_path.exists():
        result_path = run_dir / "target_results.csv"

    df = pd.read_csv(result_path)
    if "is_recovery" in df.columns:
        df = df[pd.to_numeric(df["is_recovery"], errors="coerce").fillna(0) == 0].copy()
    moved = _movement_only(df)

    success_all = pd.to_numeric(df["success_flag"], errors="coerce")
    success = pd.to_numeric(moved["success_flag"], errors="coerce")
    attempts_col = "physical_frame_count" if "physical_frame_count" in moved.columns else "send_attempts"
    attempts = pd.to_numeric(moved[attempts_col], errors="coerce")
    total_time = pd.to_numeric(moved["first_send_to_stable_s"], errors="coerce")
    last_send_time = pd.to_numeric(moved["last_send_to_stable_s"], errors="coerce")
    communication_delay = pd.to_numeric(moved["first_send_to_motion_s"], errors="coerce")
    mechanical_time = pd.to_numeric(moved["motion_to_arrive_s"], errors="coerce") + pd.to_numeric(
        moved["arrive_to_stable_s"], errors="coerce"
    )
    first_send = pd.to_numeric(moved["first_send_success"], errors="coerce")
    strategy_success = pd.to_numeric(moved.get("first_strategy_success", pd.Series(dtype=float)), errors="coerce")
    wall = pd.to_numeric(df.get("execute_wall_s", pd.Series(dtype=float)), errors="coerce")

    summary_df = pd.DataFrame(
        [
            {
                "run_directory": run_dir.name,
                "record_count_all": len(df),
                "movement_target_count": len(moved),
                "already_at_target_count": len(df) - len(moved),
                "success_count_all": int(success_all.fillna(0).sum()),
                "success_rate_all": success_all.mean(),
                "movement_success_count": int(success.fillna(0).sum()),
                "movement_success_rate": success.mean(),
                "movement_first_send_success_rate": first_send.mean(),
                "movement_first_strategy_success_rate": strategy_success.mean(),
                "all_recorded_target_call_wall_s": wall.sum(min_count=1),
                "movement_mean_physical_frame_count": attempts.mean(),
                "successful_movement_send_to_stable_sum_s": total_time[success == 1].sum(min_count=1),
                "successful_movement_send_to_stable_mean_s": total_time[success == 1].mean(),
                "movement_mean_last_send_to_stable_s": last_send_time.mean(),
                "movement_mean_send_to_motion_s": communication_delay.mean(),
                "movement_mean_motion_and_settle_s": mechanical_time.mean(),
            }
        ]
    )
    summary_df.to_csv(run_dir / "summary_metrics.csv", index=False, encoding="utf-8-sig")

    failed = df[success_all != 1]
    failed.to_csv(run_dir / "failed_records.csv", index=False, encoding="utf-8-sig")

    text = summary_df.to_string(index=False)
    (run_dir / "summary_metrics.txt").write_text(text, encoding="utf-8")
    print(f"汇总目录：{run_dir}")
    print(text)


if __name__ == "__main__":
    main()
