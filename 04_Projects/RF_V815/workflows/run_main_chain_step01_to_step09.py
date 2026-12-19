# -*- coding: utf-8 -*-
"""Step01～Step09主链路自动回归的用户入口。

具体编排逻辑位于dpd_lab/workflows/main_chain.py。
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dpd_lab.workflows.main_chain import run_workflow


def main() -> int:
    return run_workflow()


if __name__ == "__main__":
    sys.exit(main())
