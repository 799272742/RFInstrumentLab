# -*- coding: utf-8 -*-
from __future__ import annotations
import sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from dpd_lab.workflows.safety import force_vxg_rf_off

if __name__ == "__main__":
    result = force_vxg_rf_off(verify=True)
    print(result)
    raise SystemExit(0 if result.get("success") else 1)
