# -*- coding: utf-8 -*-
"""Keysight M9484C VXG VXG I/Q测试I/Q波形生成与离线检查。

本文件只处理电脑端数组和文件，不连接真实仪器。

正式测试波形：
    I[n] = A cos(2π f_bb n / f_s + φ0)
    Q[n] = A sin(2π f_bb n / f_s + φ0)

它是恒包络复指数。理想正交调制后，RF频谱应主要出现在载波一侧；
具体位于上边带还是下边带取决于仪器的I/Q符号约定，I/Q回放会同时搜索
fc+f_bb与fc-f_bb，并报告实际方向和镜像抑制度。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


@dataclass(frozen=True)
class KeysightM9484CVXGIQWaveform:
    """电脑端生成的一条Keysight M9484C VXG测试波形。"""

    time_s: np.ndarray
    i: np.ndarray
    q: np.ndarray
    sample_rate_sps: float
    baseband_tone_hz: float
    duration_s: float
    amplitude_peak: float

    @property
    def complex_iq(self) -> np.ndarray:
        return self.i + 1j * self.q

    @property
    def sample_count(self) -> int:
        return int(self.i.size)


def calculate_keysight_m9484c_vxg_iq_sample_count(
    sample_rate_sps: float,
    duration_s: float,
) -> int:
    """按采样率和时长计算整数采样点数，并拒绝明显不合理配置。"""
    if sample_rate_sps <= 0:
        raise ValueError("Keysight M9484C VXG I/Q采样率必须大于0")
    if duration_s <= 0:
        raise ValueError("Keysight M9484C VXG I/Q波形时长必须大于0")
    sample_count = int(round(sample_rate_sps * duration_s))
    if sample_count < 1:
        raise ValueError("Keysight M9484C VXG I/Q波形采样点数小于1")
    return sample_count


def validate_keysight_m9484c_vxg_iq_waveform_requirements(
    sample_count: int,
    minimum_samples: int,
    required_multiple: int,
) -> None:
    """检查项目规定的最小长度和整数倍要求。"""
    if minimum_samples < 1:
        raise ValueError("minimum_samples必须大于0")
    if required_multiple < 1:
        raise ValueError("required_multiple必须大于0")
    if sample_count < minimum_samples:
        raise ValueError(
            f"波形只有{sample_count}点，小于项目最小值{minimum_samples}点"
        )
    if sample_count % required_multiple != 0:
        raise ValueError(
            f"波形点数{sample_count}不是{required_multiple}的整数倍"
        )


def generate_keysight_m9484c_vxg_complex_tone(
    *,
    sample_rate_sps: float,
    baseband_tone_hz: float,
    duration_s: float,
    amplitude_peak: float,
    initial_phase_rad: float = 0.0,
) -> KeysightM9484CVXGIQWaveform:
    """生成首尾相位连续的恒包络复基带单音。"""
    if not 0.0 < amplitude_peak <= 1.0:
        raise ValueError("I/Q峰值幅度必须位于(0, 1]范围")
    if abs(baseband_tone_hz) >= sample_rate_sps / 2.0:
        raise ValueError("基带单音频率必须严格小于奈奎斯特频率")

    sample_count = calculate_keysight_m9484c_vxg_iq_sample_count(
        sample_rate_sps, duration_s
    )
    time_s = np.arange(sample_count, dtype=np.float64) / sample_rate_sps
    phase = (
        2.0 * np.pi * baseband_tone_hz * time_s
        + float(initial_phase_rad)
    )
    i = amplitude_peak * np.cos(phase)
    q = amplitude_peak * np.sin(phase)

    return KeysightM9484CVXGIQWaveform(
        time_s=time_s,
        i=i.astype(np.float64, copy=False),
        q=q.astype(np.float64, copy=False),
        sample_rate_sps=float(sample_rate_sps),
        baseband_tone_hz=float(baseband_tone_hz),
        duration_s=float(sample_count / sample_rate_sps),
        amplitude_peak=float(amplitude_peak),
    )


def build_keysight_m9484c_vxg_ascii_iq_payload(
    waveform: KeysightM9484CVXGIQWaveform,
    decimal_places: int = 9,
) -> bytes:
    """生成VXG支持的UTF-8 ASCII I,Q两列CSV字节流。

    官方格式要求每行前两列是I和Q浮点数。这里不写表头，避免仪器把文字
    当作数值解析；每行使用LF换行并以UTF-8无BOM编码。
    """
    if decimal_places < 1 or decimal_places > 15:
        raise ValueError("CSV小数位数应位于1～15")
    fmt = f"{{:.{decimal_places}f}},{{:.{decimal_places}f}}\n"
    text = "".join(fmt.format(i_value, q_value) for i_value, q_value in zip(waveform.i, waveform.q))
    return text.encode("utf-8")


def calculate_keysight_m9484c_vxg_iq_waveform_metrics(
    waveform: KeysightM9484CVXGIQWaveform,
) -> dict[str, Any]:
    """计算幅度、RMS、首尾连续性和电脑端FFT峰值。"""
    complex_iq = waveform.complex_iq
    magnitude = np.abs(complex_iq)
    rms_complex = float(np.sqrt(np.mean(np.abs(complex_iq) ** 2)))
    rms_i = float(np.sqrt(np.mean(waveform.i ** 2)))
    rms_q = float(np.sqrt(np.mean(waveform.q ** 2)))

    spectrum = np.fft.fftshift(np.fft.fft(complex_iq))
    frequency_hz = np.fft.fftshift(
        np.fft.fftfreq(waveform.sample_count, d=1.0 / waveform.sample_rate_sps)
    )
    peak_index = int(np.argmax(np.abs(spectrum)))

    # 循环边界相位误差：最后一点之后再前进一步，应回到第一点。
    next_phase = (
        2.0 * np.pi * waveform.baseband_tone_hz
        * waveform.sample_count / waveform.sample_rate_sps
    )
    periodicity_error = abs(np.exp(1j * next_phase) - 1.0)

    return {
        "sample_count": waveform.sample_count,
        "sample_rate_sps": waveform.sample_rate_sps,
        "duration_s": waveform.duration_s,
        "baseband_tone_hz": waveform.baseband_tone_hz,
        "i_min": float(np.min(waveform.i)),
        "i_max": float(np.max(waveform.i)),
        "q_min": float(np.min(waveform.q)),
        "q_max": float(np.max(waveform.q)),
        "magnitude_min": float(np.min(magnitude)),
        "magnitude_max": float(np.max(magnitude)),
        "complex_rms": rms_complex,
        "i_rms": rms_i,
        "q_rms": rms_q,
        "computer_fft_peak_frequency_hz": float(frequency_hz[peak_index]),
        "periodicity_error": float(periodicity_error),
    }


def save_keysight_m9484c_vxg_iq_local_files(
    output_dir: Path,
    waveform: KeysightM9484CVXGIQWaveform,
    csv_payload: bytes,
    *,
    save_csv: bool,
    save_npz: bool,
    save_png: bool,
) -> dict[str, str]:
    """保存电脑端CSV、NPZ和教学检查图。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    if save_csv:
        csv_path = output_dir / "keysight_m9484c_vxg_iq_waveform.csv"
        csv_path.write_bytes(csv_payload)
        files["local_csv"] = str(csv_path)

    if save_npz:
        npz_path = output_dir / "keysight_m9484c_vxg_iq_waveform.npz"
        np.savez_compressed(
            npz_path,
            time_s=waveform.time_s,
            i=waveform.i,
            q=waveform.q,
            complex_iq=waveform.complex_iq,
            sample_rate_sps=waveform.sample_rate_sps,
            baseband_tone_hz=waveform.baseband_tone_hz,
        )
        files["local_npz"] = str(npz_path)

    if save_png:
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt

        preview_count = min(500, waveform.sample_count)
        time_us = waveform.time_s[:preview_count] * 1e6

        figure, axis = plt.subplots(figsize=(8.0, 4.8))
        axis.plot(time_us, waveform.i[:preview_count], label="I")
        axis.plot(time_us, waveform.q[:preview_count], label="Q")
        axis.set_xlabel("Time [us]")
        axis.set_ylabel("Normalized Amplitude")
        axis.set_title("Keysight M9484C VXG VXG I/Q Complex Baseband Tone")
        axis.grid(True, alpha=0.3)
        axis.legend()
        figure.tight_layout()
        time_path = output_dir / "keysight_m9484c_vxg_iq_time_preview.png"
        figure.savefig(time_path, dpi=180)
        plt.close(figure)
        files["time_preview_png"] = str(time_path)

        figure, axis = plt.subplots(figsize=(5.5, 5.5))
        axis.plot(waveform.i[:preview_count], waveform.q[:preview_count])
        axis.set_xlabel("I")
        axis.set_ylabel("Q")
        axis.set_title("Keysight M9484C VXG VXG I/Q I/Q Plane")
        axis.grid(True, alpha=0.3)
        axis.set_aspect("equal", adjustable="box")
        figure.tight_layout()
        iq_path = output_dir / "keysight_m9484c_vxg_iq_plane.png"
        figure.savefig(iq_path, dpi=180)
        plt.close(figure)
        files["iq_plane_png"] = str(iq_path)

    return files
