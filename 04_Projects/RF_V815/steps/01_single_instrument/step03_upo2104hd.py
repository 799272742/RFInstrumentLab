# -*- coding: utf-8 -*-
from __future__ import annotations
import sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from dpd_lab.runtime.run_context import execute_step
from dpd_lab.pipelines.single_instrument.upo import run

if __name__ == "__main__":
    raise SystemExit(execute_step(config_path="01_single_instrument/step03_upo2104hd.yaml", phase="01_single_instrument", step_id="step03", dispatcher=run))
