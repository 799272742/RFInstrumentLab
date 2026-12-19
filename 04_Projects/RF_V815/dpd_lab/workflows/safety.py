from __future__ import annotations
from typing import Any
from dpd_lab._verified_core.common.visa import open_visa_resource
from dpd_lab._verified_core.instruments.vxg_cw import load_keysight_m9484c_vxg_runtime_config

def force_vxg_rf_off(*, verify: bool = True) -> dict[str, Any]:
    runtime = load_keysight_m9484c_vxg_runtime_config()
    rm = None; instrument = None
    result: dict[str, Any] = {"success": False, "resource": runtime.resource, "rf_channel": runtime.rf_channel}
    try:
        rm, instrument = open_visa_resource(runtime.resource, runtime.visa_backend, runtime.timeout_ms)
        command = f":SOURce:RF{runtime.rf_channel}:OUTPut OFF"
        instrument.write(command)
        result["command"] = command
        if verify:
            state = str(instrument.query(f":SOURce:RF{runtime.rf_channel}:OUTPut?")).strip()
            result["readback"] = state
            result["success"] = state in {"0", "OFF"}
        else:
            result["success"] = True
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        if instrument is not None:
            try: instrument.close()
            except Exception: pass
        if rm is not None:
            try: rm.close()
            except Exception: pass
    return result
