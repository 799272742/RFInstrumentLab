from __future__ import annotations

RUN_MODE_DESCRIPTIONS = {
    "dry_run": "只检查配置并建立结果目录，不连接仪器、不上传波形、不打开RF。",
    "live_low_power": "连接真实仪器并执行低功率流程；必须满足对应安全确认。",
}

STEP_TASK_DESCRIPTIONS = {
    "step01": {"safe_cw": "VXG低功率CW配置。", "iq_capability": "VXG I/Q能力只读检查。", "iq_upload": "上传测试I/Q并保持RF关闭。"},
    "step02": {"carrier_spectrum": "UTS载波频谱。", "harmonic_measurement": "UTS谐波测量。", "stability_measurement": "UTS稳定性测量。", "iq_record_scan": "UTS复数I/Q记录结构扫描。", "periodic_iq_alignment": "短周期I/Q对齐。", "unique_iq_alignment": "长周期唯一I/Q对齐。"},
    "step03": {"short_capture": "UPO短记录。", "raw_500k": "UPO RAW 500K。", "raw_5m": "UPO RAW 5M。", "full_regression": "依次运行短记录和RAW 500K。"},
    "step04": {"multi_power_cw": "VXG与UTS多功率点CW联合验证。"},
    "step05": {"three_instrument_cw": "VXG、UTS和UPO三仪器CW验证。"},
    "step06": {"unique_iq_acceptance": "长周期唯一I/Q链路3帧验收。"},
    "step07": {"three_power_points": "三功率点CW幅度校准。"},
    "step08": {"periodic_alignment": "短周期I/Q时间轴校准。"},
    "step09": {"unique_alignment": "无功放直连长周期唯一I/Q基线。"},
    "n5171b": {"safe_cw": "N5171B备用低功率CW。"},
    "dsox3104t": {"short_capture": "DSO-X短记录。", "long_capture": "DSO-X约1 ms记录。", "maximum_depth": "DSO-X最大深度。"},
}

def allowed_tasks(step_id: str) -> tuple[str, ...]:
    return tuple(STEP_TASK_DESCRIPTIONS.get(step_id.lower(), {}).keys())
