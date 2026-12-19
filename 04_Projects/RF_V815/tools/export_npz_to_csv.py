# -*- coding: utf-8 -*-
"""把示波器完整NPZ重新导出为CSV。

使用方法：
1. 把本文件中的NPZ_PATH改成目标文件；
2. 运行`python tools/export_npz_to_csv.py`。

项目不使用argparse，避免每次运行都要记命令行参数。
"""
from __future__ import annotations
import csv
from pathlib import Path
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NPZ_PATH = PROJECT_ROOT / "results" / "others" / "dsox3104t" / "请替换为实际目录" / "channel3_waveform_full.npz"
OUTPUT_CSV = NPZ_PATH.with_suffix(".exported.csv")


def main() -> int:
    if not NPZ_PATH.exists():
        raise FileNotFoundError(f"请先修改NPZ_PATH：{NPZ_PATH}")
    data = np.load(NPZ_PATH)
    time_s = data["time_s"]
    voltage_v = data["voltage_v"]
    raw_code = data["raw_code"]
    if not (time_s.size == voltage_v.size == raw_code.size):
        raise ValueError("NPZ数组长度不一致")
    with OUTPUT_CSV.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["index", "time_s", "voltage_v", "raw_code"])
        writer.writerows(
            (index, f"{time_s[index]:.16e}", f"{voltage_v[index]:.12e}", int(raw_code[index]))
            for index in range(time_s.size)
        )
    print(f"已导出：{OUTPUT_CSV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
