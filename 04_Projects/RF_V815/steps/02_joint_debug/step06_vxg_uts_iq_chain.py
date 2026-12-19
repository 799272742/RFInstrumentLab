# -*- coding: utf-8 -*-
from __future__ import annotations
import sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from dpd_lab.runtime.run_context import execute_step
from dpd_lab.pipelines.joint_debug.vxg_uts_iq import run

if __name__ == "__main__":
    raise SystemExit(execute_step(config_path="02_joint_debug/step06_vxg_uts_iq_chain.yaml", phase="02_joint_debug", step_id="step06", dispatcher=run))
