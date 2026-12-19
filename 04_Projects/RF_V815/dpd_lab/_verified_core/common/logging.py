# -*- coding: utf-8 -*-
"""终端、文本和CSV日志。"""

from __future__ import annotations

import csv
import hashlib
from datetime import datetime
from pathlib import Path
from typing import TextIO

from dpd_lab.runtime.identity import canonical_stem, normalize_user_text


class RunLogger:
    FIELDNAMES = (
        "timestamp",
        "level",
        "action",
        "command",
        "requested",
        "actual",
        "message",
    )

    def __init__(self, directory: Path, prefix: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        canonical_prefix = canonical_stem() if canonical_stem() != "step_task" else prefix
        canonical_prefix = canonical_prefix.strip() or "run"

        # Windows传统路径上限约为260字符。项目路径可能包含较长的中文/英文目录，
        # 因此为日志文件保留余量；必要时仅压缩文件名，不改变结果目录结构。
        def _portable_path(suffix: str) -> Path:
            candidate = directory / f"{canonical_prefix}_{stamp}{suffix}"
            if len(str(candidate)) <= 240:
                return candidate
            digest = hashlib.sha1(canonical_prefix.encode("utf-8")).hexdigest()[:8]
            compact = directory / f"run_{stamp}_{digest}{suffix}"
            if len(str(compact)) > 248:
                compact = directory / f"r_{digest}{suffix}"
            return compact

        self.text_path = _portable_path(".log")
        self.csv_path = _portable_path(".csv")
        self._text: TextIO = self.text_path.open("w", encoding="utf-8")
        self._csv: TextIO = self.csv_path.open(
            "w", newline="", encoding="utf-8-sig"
        )
        self._writer = csv.DictWriter(
            self._csv, fieldnames=self.FIELDNAMES
        )
        self._writer.writeheader()
        self._csv.flush()

    def write(
        self,
        action: str,
        *,
        level: str = "INFO",
        command: str = "",
        requested: str = "",
        actual: str = "",
        message: str = "",
    ) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        action = normalize_user_text(action)
        command = normalize_user_text(command)
        requested = normalize_user_text(requested)
        actual = normalize_user_text(actual)
        message = normalize_user_text(message)
        line = (
            f"[{timestamp}] [{level}] {action}"
            f" | command={command}"
            f" | requested={requested}"
            f" | actual={actual}"
            f" | {message}"
        )
        print(line)
        self._text.write(line + "\n")
        self._text.flush()
        self._writer.writerow(
            {
                "timestamp": timestamp,
                "level": level,
                "action": action,
                "command": command,
                "requested": requested,
                "actual": actual,
                "message": message,
            }
        )
        self._csv.flush()

    def close(self) -> None:
        self._text.close()
        self._csv.close()
