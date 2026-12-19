#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
匹配器 RS485 协议核心函数。

用于候选电容序列回放实验。封装：
1. 串口打开/关闭；
2. 手动电容下发；
3. 状态帧读取与解析；
4. 串口缓存清理；
5. 发送帧计数控制。

重要修正：
- 根据实测日志，当前匹配器对“上位机指令帧计数”并非完全忽略；
- 连续递增 01,02,03,04... 时，偶数计数帧可能不执行；
- 因此默认启用 force_odd_tx_counter=True，使发送计数为 01,03,05,07...
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Dict, List, Optional

try:
    import serial
    from serial.tools import list_ports
except Exception:  # pragma: no cover
    serial = None
    list_ports = None


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def list_serial_ports() -> List[str]:
    if list_ports is None:
        return []
    return [item.device for item in list_ports.comports()]


def int16_from_lo_hi(lo: int, hi: int) -> int:
    value = (hi << 8) | lo
    if value >= 0x8000:
        value -= 0x10000
    return value


def uint16_from_lo_hi(lo: int, hi: int) -> int:
    return (hi << 8) | lo


def int32_from_4bytes(b0: int, b1: int, b2: int, b3: int) -> int:
    value = (b3 << 24) | (b2 << 16) | (b1 << 8) | b0
    if value >= 0x80000000:
        value -= 0x100000000
    return value


def split_u16_le(value: int) -> List[int]:
    value = int(value) & 0xFFFF
    return [value & 0xFF, (value >> 8) & 0xFF]


def bytes_to_hex_string(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def calc_z_in_from_admittance(y_real_s: float, y_imag_s: float) -> complex:
    y_in = complex(y_real_s, y_imag_s)
    if abs(y_in) < 1e-15:
        raise ZeroDivisionError("导纳过小，无法计算 Z_in")
    return 1.0 / y_in


def calc_gamma_from_zin(z_in: complex, z0_ohm: float) -> complex:
    denominator = z_in + z0_ohm
    if abs(denominator) < 1e-15:
        raise ZeroDivisionError("Z_in + Z0 过小，无法计算 Gamma")
    return (z_in - z0_ohm) / denominator


def calc_vswr_from_gamma(gamma: complex) -> float:
    gamma_abs = abs(gamma)
    if gamma_abs >= 0.999999:
        return float("inf")
    return (1.0 + gamma_abs) / (1.0 - gamma_abs)


class RFMatcherClient:
    """商业匹配器串口客户端。"""

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout_s: float = 0.2,
        z0_ohm: float = 50.0,
        voltage_scale: float = 1.0,
        voltage_offset: float = 0.0,
        current_scale: float = 1.0,
        current_offset: float = 0.0,
        phase_scale_deg_per_lsb: float = 1.0,
        phase_offset_deg: float = 0.0,
        force_odd_tx_counter: bool = True,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout_s = timeout_s
        self.z0_ohm = z0_ohm

        self.voltage_scale = voltage_scale
        self.voltage_offset = voltage_offset
        self.current_scale = current_scale
        self.current_offset = current_offset
        self.phase_scale_deg_per_lsb = phase_scale_deg_per_lsb
        self.phase_offset_deg = phase_offset_deg

        # 关键修正：默认只使用奇数发送计数 01,03,05...
        self.force_odd_tx_counter = bool(force_odd_tx_counter)

        self.ser: Optional["serial.Serial"] = None
        self.tx_counter = 0
        self.rx_buffer = bytearray()

    def open(self) -> None:
        if serial is None:
            raise RuntimeError("未安装 pyserial，请先执行：pip install pyserial")

        self.ser = serial.Serial(
            port=self.port,
            baudrate=self.baudrate,
            timeout=self.timeout_s,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
        )

        # 打开串口后清理输入输出缓存，避免历史帧影响第一次计时
        try:
            self.ser.reset_input_buffer()
            self.ser.reset_output_buffer()
        except Exception:
            pass

        self.rx_buffer.clear()
        print(f"[INFO] 串口已打开: {self.port}, baudrate={self.baudrate}")
        print(f"[INFO] force_odd_tx_counter={self.force_odd_tx_counter}")

    def close(self) -> None:
        if self.ser is not None and self.ser.is_open:
            self.ser.close()
            print("[INFO] 串口已关闭")

    def _next_tx_counter(self) -> int:
        """
        生成下一条上位机指令帧计数。

        最终实测规律：
        - 1F 不执行；
        - 3F 执行；
        - 5F 不执行；
        - 7F 执行；
        - 9F 不执行；
        - BF 执行；
        - DF 不执行；
        - FF 执行。

        因此当前设备更像只采纳：
        tx_counter & 0x3F == 0x3F

        默认发送序列：
        3F, 7F, BF, FF, 3F, 7F, BF, FF...
        """
        if not self.force_odd_tx_counter:
            self.tx_counter = (self.tx_counter + 1) & 0xFF
            return self.tx_counter

        # 第一次直接从 0x3F 开始
        if self.tx_counter == 0:
            self.tx_counter = 0x3F
            return self.tx_counter

        # 后续每次加 0x40，保持低 6 位为 0x3F
        self.tx_counter = (self.tx_counter + 0x40) & 0xFF

        # 0xFF + 0x40 会回到 0x3F，不应该变成 0
        if self.tx_counter == 0 or (self.tx_counter & 0x3F) != 0x3F:
            self.tx_counter = 0x3F

        return self.tx_counter

    def _build_command_frame(
        self,
        auto_or_manual: int,
        match_enable: int,
        preset_mode: int,
        manual_c1_pf: float,
        manual_c2_pf: float,
        preset_c1_pf: float,
        preset_c2_pf: float,
        freq_comp_32bit: int,
    ) -> bytes:
        tx_counter = self._next_tx_counter()

        manual_c1_x10 = int(round(float(manual_c1_pf) * 10.0))
        manual_c2_x10 = int(round(float(manual_c2_pf) * 10.0))
        preset_c1_x10 = int(round(float(preset_c1_pf) * 10.0))
        preset_c2_x10 = int(round(float(preset_c2_pf) * 10.0))

        m_c1_lo, m_c1_hi = split_u16_le(manual_c1_x10)
        m_c2_lo, m_c2_hi = split_u16_le(manual_c2_x10)
        p_c1_lo, p_c1_hi = split_u16_le(preset_c1_x10)
        p_c2_lo, p_c2_hi = split_u16_le(preset_c2_x10)

        freq_comp_32bit = int(freq_comp_32bit) & 0xFFFFFFFF
        f0 = freq_comp_32bit & 0xFF
        f1 = (freq_comp_32bit >> 8) & 0xFF
        f2 = (freq_comp_32bit >> 16) & 0xFF
        f3 = (freq_comp_32bit >> 24) & 0xFF

        payload = bytes(
            [
                tx_counter,
                int(auto_or_manual) & 0xFF,
                int(match_enable) & 0xFF,
                int(preset_mode) & 0xFF,
                m_c1_lo,
                m_c1_hi,
                m_c2_lo,
                m_c2_hi,
                p_c1_lo,
                p_c1_hi,
                p_c2_lo,
                p_c2_hi,
                f0,
                f1,
                f2,
                f3,
            ]
        )

        return bytes([0x55, 0xAA]) + payload

    def _write_frame(self, frame: bytes, print_tx: bool = True) -> None:
        if self.ser is None or not self.ser.is_open:
            raise RuntimeError("串口未打开，无法发送命令")

        self.ser.write(frame)
        self.ser.flush()

        if print_tx:
            print(f"[TX] {bytes_to_hex_string(frame)}")

    def send_manual_caps(
        self,
        c1_pf: float,
        c2_pf: float,
        freq_comp_32bit: int = 0,
        print_tx: bool = True,
    ) -> bytes:
        frame = self._build_command_frame(
            auto_or_manual=1,
            match_enable=1,
            preset_mode=0,
            manual_c1_pf=c1_pf,
            manual_c2_pf=c2_pf,
            preset_c1_pf=0.0,
            preset_c2_pf=0.0,
            freq_comp_32bit=freq_comp_32bit,
        )
        self._write_frame(frame, print_tx=print_tx)
        return frame

    def send_stop(self, freq_comp_32bit: int = 0, print_tx: bool = True) -> bytes:
        frame = self._build_command_frame(
            auto_or_manual=0,
            match_enable=0,
            preset_mode=0,
            manual_c1_pf=0.0,
            manual_c2_pf=0.0,
            preset_c1_pf=0.0,
            preset_c2_pf=0.0,
            freq_comp_32bit=freq_comp_32bit,
        )
        self._write_frame(frame, print_tx=print_tx)
        return frame

    def drain_input(self, duration_s: float = 0.2) -> None:
        """
        清理串口缓存，避免上一轮残留帧影响计时。

        注意：这里只是清理上位机侧缓存，不影响匹配器继续周期性发送状态帧。
        """
        if self.ser is None or not self.ser.is_open:
            return

        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass

        self.rx_buffer.clear()

        # 再读一小段时间，把后续刚到的旧帧也消耗掉
        end_time = time.time() + float(duration_s)
        while time.time() < end_time:
            n_waiting = self.ser.in_waiting if self.ser.in_waiting > 0 else 1
            chunk = self.ser.read(n_waiting)
            if chunk:
                self.rx_buffer.extend(chunk)
                while self._try_extract_one_frame() is not None:
                    pass

        self.rx_buffer.clear()

    def _try_extract_one_frame(self) -> Optional[bytes]:
        full_len = 27

        while True:
            if len(self.rx_buffer) < 2:
                return None

            start_index = self.rx_buffer.find(b"\x55\xAB")
            if start_index < 0:
                self.rx_buffer.clear()
                return None

            if start_index > 0:
                del self.rx_buffer[:start_index]

            if len(self.rx_buffer) < full_len:
                return None

            frame = bytes(self.rx_buffer[:full_len])
            del self.rx_buffer[:full_len]
            return frame

    def read_one_frame(self, max_wait_s: float = 2.0) -> Optional[Dict[str, float]]:
        """读取并解析一帧状态帧；超时返回 None。"""
        if self.ser is None or not self.ser.is_open:
            raise RuntimeError("串口未打开，无法接收数据")

        t0 = time.perf_counter()
        while time.perf_counter() - t0 <= max_wait_s:
            frame = self._try_extract_one_frame()
            if frame is not None:
                data = self.parse_frame(frame)
                data["perf_counter"] = time.perf_counter()
                return data

            n_waiting = self.ser.in_waiting if self.ser.in_waiting > 0 else 1
            chunk = self.ser.read(n_waiting)
            if chunk:
                self.rx_buffer.extend(chunk)

        return None

    def parse_frame(self, frame: bytes) -> Dict[str, float]:
        if len(frame) != 27:
            raise ValueError(f"帧长度错误，期望 27，实际 {len(frame)}")

        if not (frame[0] == 0x55 and frame[1] == 0xAB):
            raise ValueError("帧头错误，不是 0x55AB")

        payload = frame[2:]

        counter_rx = payload[0]
        mode = payload[1]
        mode_dup = payload[2]
        match_enable = payload[3]

        y_real_raw = uint16_from_lo_hi(payload[4], payload[5])
        y_imag_raw = int16_from_lo_hi(payload[6], payload[7])

        c1_raw = uint16_from_lo_hi(payload[8], payload[9])
        c2_raw = uint16_from_lo_hi(payload[10], payload[11])

        v_amp_raw = int32_from_4bytes(payload[12], payload[13], payload[14], payload[15])
        i_amp_raw = int32_from_4bytes(payload[16], payload[17], payload[18], payload[19])
        phase_raw = int16_from_lo_hi(payload[20], payload[21])

        counter_tx_low = payload[22]
        counter_tx_high = payload[23]
        frame_tail = payload[24]
        tail_ok = 1 if frame_tail == 0x1E else 0

        y_real_s = y_real_raw / 10000.0
        y_imag_s = y_imag_raw / 10000.0
        c1_pf = c1_raw / 10.0
        c2_pf = c2_raw / 10.0

        v_rms = v_amp_raw * self.voltage_scale + self.voltage_offset
        i_rms = i_amp_raw * self.current_scale + self.current_offset
        phase_deg = phase_raw * self.phase_scale_deg_per_lsb + self.phase_offset_deg

        try:
            z_in = calc_z_in_from_admittance(y_real_s, y_imag_s)
            gamma = calc_gamma_from_zin(z_in, self.z0_ohm)
            gamma_abs = abs(gamma)
            vswr = calc_vswr_from_gamma(gamma)
        except Exception:
            z_in = complex(float("nan"), float("nan"))
            gamma = complex(float("nan"), float("nan"))
            gamma_abs = float("nan")
            vswr = float("nan")

        return {
            "timestamp": now_str(),
            "frame_hex": bytes_to_hex_string(frame),

            "counter_rx": counter_rx,
            "mode": mode,
            "mode_dup": mode_dup,
            "match_enable": match_enable,
            "tail_ok": tail_ok,

            "y_real_raw": y_real_raw,
            "y_imag_raw": y_imag_raw,
            "c1_raw_x10": c1_raw,
            "c2_raw_x10": c2_raw,
            "v_amp_raw": v_amp_raw,
            "i_amp_raw": i_amp_raw,
            "phase_raw": phase_raw,

            "y_real_s": y_real_s,
            "y_imag_s": y_imag_s,
            "c1_pf": c1_pf,
            "c2_pf": c2_pf,
            "v_rms": v_rms,
            "i_rms": i_rms,
            "phase_deg": phase_deg,

            "zin_real_ohm": z_in.real,
            "zin_imag_ohm": z_in.imag,
            "gamma_real": gamma.real,
            "gamma_imag": gamma.imag,
            "gamma_abs": gamma_abs,
            "vswr": vswr,

            "counter_tx_low": counter_tx_low,
            "counter_tx_high": counter_tx_high,
        }