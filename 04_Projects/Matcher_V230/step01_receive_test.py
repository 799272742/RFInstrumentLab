#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step01：只接收匹配器状态帧，不发送控制命令。"""

from __future__ import annotations

import csv
import shutil
import statistics
import time
from collections import Counter
from pathlib import Path

import pandas as pd

from matcher_protocol import list_serial_devices
from reliable_matcher_control import build_client, create_output_dir, load_yaml


PROJECT_ROOT = Path(__file__).resolve().parent
HARDWARE_CONFIG = PROJECT_ROOT / "config" / "hardware.yaml"
TEST_CONFIG = PROJECT_ROOT / "config" / "communication_test.yaml"
OUTPUT_ROOT = PROJECT_ROOT / "outputs"


def main() -> None:
    hardware = load_yaml(HARDWARE_CONFIG)
    test = load_yaml(TEST_CONFIG)
    duration_s = float(test["receive_test"].get("duration_s", 60.0))

    out_dir = create_output_dir(OUTPUT_ROOT, "step01_receive")
    shutil.copy2(HARDWARE_CONFIG, out_dir / "hardware_config_snapshot.yaml")
    raw_path = out_dir / "raw_serial_stream.bin"
    frame_path = out_dir / "frame_log.csv"
    ports_path = out_dir / "serial_ports.csv"
    summary_path = out_dir / "summary.txt"

    pd.DataFrame(list_serial_devices()).to_csv(ports_path, index=False, encoding="utf-8-sig")

    client = build_client(hardware, raw_path)
    rows = []
    print(f"[Step01] 输出目录：{out_dir}")
    print(f"[Step01] 打开串口：{hardware['serial']['port']}")
    print("[Step01] 只接收，不发送任何控制命令。按Ctrl+C可提前停止。")

    try:
        client.open()
        start = time.perf_counter()
        while time.perf_counter() - start < duration_s:
            frame = client.read_one_frame(max_wait_s=0.5)
            if frame is not None:
                rows.append(frame)
                print(
                    f"\rframes={len(rows):5d}  "
                    f"C1={frame['c1_pf']:7.1f} pF  C2={frame['c2_pf']:7.1f} pF  "
                    f"len={frame['frame_length']}",
                    end="",
                    flush=True,
                )
    except KeyboardInterrupt:
        print("\n[Step01] 用户中止接收。")
    finally:
        client.close()
        print()

    if rows:
        pd.DataFrame(rows).to_csv(frame_path, index=False, encoding="utf-8-sig")
        intervals = [
            rows[index]["perf_counter"] - rows[index - 1]["perf_counter"]
            for index in range(1, len(rows))
        ]
        tails = Counter(row["frame_tail_hex"] for row in rows if row["frame_tail_hex"])
        interval_text = (
            f"平均={statistics.mean(intervals):.6f} s，中位数={statistics.median(intervals):.6f} s，"
            f"最小={min(intervals):.6f} s，最大={max(intervals):.6f} s"
            if intervals
            else "有效帧不足2帧"
        )
    else:
        frame_path.write_text("", encoding="utf-8")
        tails = Counter()
        interval_text = "未收到有效状态帧"

    summary = "\n".join(
        [
            "匹配器Step01纯接收诊断摘要",
            f"串口：{hardware['serial']['port']}",
            f"计划接收时长：{duration_s:.1f} s",
            f"有效状态帧数：{len(rows)}",
            f"帧间隔统计：{interval_text}",
            f"解析帧尾分布：{dict(tails) if tails else '核心26字节帧不含帧尾'}",
            f"核心帧外丢弃字节总数：{client.discarded_bytes_total}",
            f"检测到的断帧重新同步次数：{client.truncated_frames_total}",
            f"核心帧外字节分布：{ {f'0x{k:02X}': v for k, v in client.discarded_byte_counts.items()} }",
            f"原始字节流：{raw_path.name}",
            "说明：历史原始日志更符合26字节核心帧，其后可能有0xFF填充或直接进入下一帧；本版不再固定吞取第27字节。",
        ]
    )
    summary_path.write_text(summary, encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
