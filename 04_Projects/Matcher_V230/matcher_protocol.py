#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""匹配器RS485协议、串口收发和状态帧解析。"""

from __future__ import annotations

import math
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # 允许在未安装pyserial的电脑上先做离线语法与数据检查
    serial = None
    list_ports = None


FRAME_HEADER_RX = b"\x55\xAB"
FRAME_HEADER_TX = b"\x55\xAA"
RX_CORE_FRAME_LENGTH = 26  # 实测核心帧：帧头2字节 + 数据24字节
RX_DOCUMENTED_FRAME_LENGTH = 27  # 厂家文档声称另有1字节0x1E帧尾
TX_FRAME_LENGTH = 18


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def bytes_to_hex(data: bytes) -> str:
    return " ".join(f"{value:02X}" for value in data)


def list_serial_devices() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if list_ports is None:
        return rows
    for item in list_ports.comports():
        rows.append(
            {
                "device": item.device,
                "description": item.description,
                "hwid": item.hwid,
                "vid": item.vid,
                "pid": item.pid,
                "serial_number": item.serial_number,
                "manufacturer": item.manufacturer,
                "product": item.product,
            }
        )
    return rows


def _u16(lo: int, hi: int) -> int:
    return (int(hi) << 8) | int(lo)


def _i16(lo: int, hi: int) -> int:
    value = _u16(lo, hi)
    return value - 0x10000 if value >= 0x8000 else value


def _i32_le(b0: int, b1: int, b2: int, b3: int) -> int:
    value = (int(b3) << 24) | (int(b2) << 16) | (int(b1) << 8) | int(b0)
    return value - 0x100000000 if value >= 0x80000000 else value


def _split_u16_le(value: int) -> tuple[int, int]:
    value = int(value) & 0xFFFF
    return value & 0xFF, (value >> 8) & 0xFF


def quantize_cap_pf(value_pf: float) -> float:
    """协议以0.1 pF为单位下发。"""
    return round(float(value_pf) * 10.0) / 10.0


def build_manual_command_frame(tx_counter: int, c1_pf: float, c2_pf: float) -> bytes:
    c1_x10 = int(round(float(c1_pf) * 10.0))
    c2_x10 = int(round(float(c2_pf) * 10.0))
    c1_lo, c1_hi = _split_u16_le(c1_x10)
    c2_lo, c2_hi = _split_u16_le(c2_x10)

    payload = bytes(
        [
            int(tx_counter) & 0xFF,
            0x01,  # 手动模式
            0x01,  # 匹配使能
            0x00,  # 非预设模式
            c1_lo,
            c1_hi,
            c2_lo,
            c2_hi,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
        ]
    )
    frame = FRAME_HEADER_TX + payload
    if len(frame) != TX_FRAME_LENGTH:
        raise RuntimeError(f"控制帧长度异常：{len(frame)}")
    return frame


def parse_status_frame(frame: bytes, z0_ohm: float = 50.0) -> Dict[str, Any]:
    if len(frame) not in {RX_CORE_FRAME_LENGTH, RX_DOCUMENTED_FRAME_LENGTH}:
        raise ValueError(
            f"状态帧长度应为{RX_CORE_FRAME_LENGTH}或{RX_DOCUMENTED_FRAME_LENGTH}字节，"
            f"实际为{len(frame)}字节"
        )
    if not frame.startswith(FRAME_HEADER_RX):
        raise ValueError("状态帧头不是0x55AB")

    payload = frame[2:]
    y_real_raw = _u16(payload[4], payload[5])
    y_imag_raw = _i16(payload[6], payload[7])
    c1_raw = _u16(payload[8], payload[9])
    c2_raw = _u16(payload[10], payload[11])
    voltage_raw = _i32_le(payload[12], payload[13], payload[14], payload[15])
    current_raw = _i32_le(payload[16], payload[17], payload[18], payload[19])
    phase_raw = _i16(payload[20], payload[21])

    y_real_s = y_real_raw / 10000.0
    y_imag_s = y_imag_raw / 10000.0
    c1_pf = c1_raw / 10.0
    c2_pf = c2_raw / 10.0

    zin = complex(math.nan, math.nan)
    gamma = complex(math.nan, math.nan)
    gamma_abs = math.nan
    vswr = math.nan
    try:
        admittance = complex(y_real_s, y_imag_s)
        if abs(admittance) > 1e-15:
            zin = 1.0 / admittance
            denominator = zin + float(z0_ohm)
            if abs(denominator) > 1e-15:
                gamma = (zin - float(z0_ohm)) / denominator
                gamma_abs = abs(gamma)
                if gamma_abs < 1.0:
                    vswr = (1.0 + gamma_abs) / (1.0 - gamma_abs)
    except Exception:
        pass

    frame_tail = payload[24] if len(payload) >= 25 else None

    return {
        "timestamp": now_str(),
        "frame_hex": bytes_to_hex(frame),
        "frame_length": len(frame),
        "counter_rx": payload[0],
        "mode": payload[1],
        "mode_dup": payload[2],
        "match_enable": payload[3],
        "y_real_raw": y_real_raw,
        "y_imag_raw": y_imag_raw,
        "c1_raw_x10": c1_raw,
        "c2_raw_x10": c2_raw,
        "voltage_raw": voltage_raw,
        "current_raw": current_raw,
        "phase_raw": phase_raw,
        "counter_tx_low": payload[22],
        "counter_tx_high": payload[23],
        "frame_tail": frame_tail if frame_tail is not None else "",
        "frame_tail_hex": f"0x{frame_tail:02X}" if frame_tail is not None else "",
        "tail_matches_document": int(frame_tail == 0x1E) if frame_tail is not None else 0,
        "y_real_s": y_real_s,
        "y_imag_s": y_imag_s,
        "c1_pf": c1_pf,
        "c2_pf": c2_pf,
        "zin_real_ohm": zin.real,
        "zin_imag_ohm": zin.imag,
        "gamma_real": gamma.real,
        "gamma_imag": gamma.imag,
        "gamma_abs": gamma_abs,
        "vswr": vswr,
    }


class RFMatcherClient:
    """简单的串口客户端，保留完整原始接收字节流。"""

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout_s: float = 0.1,
        z0_ohm: float = 50.0,
        raw_stream_path: Optional[Path] = None,
        dtr_enabled: bool = True,
        rts_enabled: bool = True,
    ) -> None:
        self.port = str(port)
        self.baudrate = int(baudrate)
        self.timeout_s = float(timeout_s)
        self.z0_ohm = float(z0_ohm)
        self.raw_stream_path = Path(raw_stream_path) if raw_stream_path else None
        self.dtr_enabled = bool(dtr_enabled)
        self.rts_enabled = bool(rts_enabled)

        self.ser = None
        self.rx_buffer = bytearray()
        self.rx_read_times: list[float] = []
        self.extracted_read_perf: Optional[float] = None
        self.stale_input_bytes = 0
        self.raw_file = None
        self.last_rx_perf: Optional[float] = None
        self.discarded_bytes_total = 0
        self.discarded_byte_counts: Counter[int] = Counter()
        self.parsed_frames_total = 0
        self.truncated_frames_total = 0

    def open(self) -> None:
        if serial is None:
            raise RuntimeError("未安装pyserial，请先执行：python -m pip install -r requirements.txt")
        self.ser = serial.Serial(
            port=None,
            baudrate=self.baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            # Set once. Windows pyserial timeout setters reconfigure the whole
            # port (SetCommState), so never change timeouts while receiving.
            timeout=0,
        )
        # Configure modem lines before opening, matching the selected host app.
        self.ser.dtr = self.dtr_enabled
        self.ser.rts = self.rts_enabled
        self.ser.port = self.port
        self.ser.open()
        try:
            self.ser.reset_input_buffer()
            self.ser.reset_output_buffer()
        except Exception:
            pass
        self.rx_buffer.clear()
        self.rx_read_times.clear()
        if self.raw_stream_path is not None:
            self.raw_stream_path.parent.mkdir(parents=True, exist_ok=True)
            self.raw_file = self.raw_stream_path.open("wb")

    def close(self) -> None:
        if self.raw_file is not None:
            self.raw_file.flush()
            self.raw_file.close()
            self.raw_file = None
        if self.ser is not None and self.ser.is_open:
            self.ser.close()

    def __enter__(self) -> "RFMatcherClient":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _read_chunk(self, max_wait_s: Optional[float] = None) -> bytes:
        if self.ser is None or not self.ser.is_open:
            raise RuntimeError("串口未打开")
        waiting = int(self.ser.in_waiting)
        if waiting <= 0:
            pause = .01 if max_wait_s is None else max(0.0, min(.01, max_wait_s))
            if pause:
                time.sleep(pause)
            return b""
        # Nonblocking drain of bytes already queued. Deadline control belongs
        # in the host loop, not in repeated serial-device reconfiguration.
        chunk = self.ser.read(waiting)
        read_perf = time.perf_counter()
        if chunk:
            if self.raw_file is not None:
                self.raw_file.write(chunk)
                self.raw_file.flush()
            self.rx_buffer.extend(chunk)
            self.rx_read_times.extend([read_perf] * len(chunk))
        return chunk

    def _consume(self, count: int) -> None:
        del self.rx_buffer[:count]
        del self.rx_read_times[:count]

    def discard_pending_input(self) -> None:
        """Archive bytes already pending before a new observation window.

        Do not reset the driver buffer: preserve the bytes in raw_serial_stream.
        Fresh host reads still do not establish device-side acquisition times.
        """
        self._read_chunk(max_wait_s=0.0)
        self.stale_input_bytes += len(self.rx_buffer)
        self._consume(len(self.rx_buffer))

    def _extract_frame(self) -> Optional[bytes]:
        while True:
            if len(self.rx_buffer) < 2:
                return None

            start = self.rx_buffer.find(FRAME_HEADER_RX)
            if start < 0:
                # 保留最后一个0x55，防止帧头被拆到两个串口读取块中。
                keep = 1 if self.rx_buffer[-1] == 0x55 else 0
                drop = len(self.rx_buffer) - keep
                if drop > 0:
                    dropped = bytes(self.rx_buffer[:drop])
                    self._consume(drop)
                    self.discarded_bytes_total += drop
                    self.discarded_byte_counts.update(dropped)
                return None

            if start > 0:
                dropped = bytes(self.rx_buffer[:start])
                self._consume(start)
                self.discarded_bytes_total += start
                self.discarded_byte_counts.update(dropped)

            if len(self.rx_buffer) < RX_CORE_FRAME_LENGTH:
                return None
            if len(self.rx_buffer) == RX_CORE_FRAME_LENGTH and self.rx_buffer[-1] == 0x55:
                return None  # Possible next header straddling this read boundary.

            # A damaged/truncated packet must not borrow bytes from the next
            # status packet. Check its repeated mode fields to reduce confusion
            # with a coincidental 55 AB in measurement payloads. This protocol
            # has no checksum: resynchronization is conservative, not proof of
            # packet integrity. Preserve all rejected bytes in the raw log.
            nested = self.rx_buffer.find(FRAME_HEADER_RX, 2, RX_CORE_FRAME_LENGTH + 1)
            resync = False
            while 0 < nested < RX_CORE_FRAME_LENGTH:
                if len(self.rx_buffer) < nested + 6:
                    return None
                mode, duplicate, enabled = self.rx_buffer[nested + 3:nested + 6]
                if mode in (0, 1) and duplicate == mode and enabled in (0, 1, 0x11):
                    dropped = bytes(self.rx_buffer[:nested])
                    self._consume(nested)
                    self.discarded_bytes_total += nested
                    self.discarded_byte_counts.update(dropped)
                    self.truncated_frames_total += 1
                    resync = True
                    break
                nested = self.rx_buffer.find(FRAME_HEADER_RX, nested + 2, RX_CORE_FRAME_LENGTH + 1)
            if resync:
                continue

            # 实测历史日志表明：核心数据在第26字节结束；其后可能有0xFF填充，
            # 也可能直接出现下一帧的0x55。固定取27字节会吞掉下一帧帧头。
            frame = bytes(self.rx_buffer[:RX_CORE_FRAME_LENGTH])
            self.extracted_read_perf = (
                self.rx_read_times[RX_CORE_FRAME_LENGTH - 1]
                if len(self.rx_read_times) >= RX_CORE_FRAME_LENGTH else None
            )
            self._consume(RX_CORE_FRAME_LENGTH)
            return frame

    def read_one_frame(self, max_wait_s: float = 2.0) -> Optional[Dict[str, Any]]:
        if self.ser is None or not self.ser.is_open:
            raise RuntimeError("串口未打开")

        deadline = time.perf_counter() + float(max_wait_s)
        while time.perf_counter() <= deadline:
            frame = self._extract_frame()
            if frame is not None:
                parsed_perf = time.perf_counter()
                perf = self.extracted_read_perf if self.extracted_read_perf is not None else parsed_perf
                parsed = parse_status_frame(frame, z0_ohm=self.z0_ohm)
                parsed["perf_counter"] = perf
                parsed["parsed_perf_counter"] = parsed_perf
                parsed["timestamp_source"] = "host_read_completion"
                parsed["discarded_bytes_total"] = self.discarded_bytes_total
                parsed["truncated_frames_total"] = self.truncated_frames_total
                self.last_rx_perf = perf
                self.parsed_frames_total += 1
                return parsed
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            self._read_chunk(max_wait_s=remaining)
        return None

    def wait_for_guard(self, guard_delay_s: float) -> None:
        if self.last_rx_perf is None:
            return
        remaining = self.last_rx_perf + float(guard_delay_s) - time.perf_counter()
        if remaining > 0:
            time.sleep(remaining)

    def send_manual_caps(
        self,
        c1_pf: float,
        c2_pf: float,
        tx_counter: int,
        guard_delay_s: float = 0.0,
    ) -> Dict[str, Any]:
        if self.ser is None or not self.ser.is_open:
            raise RuntimeError("串口未打开")
        self.wait_for_guard(guard_delay_s)
        frame = build_manual_command_frame(tx_counter, c1_pf, c2_pf)
        perf = time.perf_counter()
        self.ser.write(frame)
        self.ser.flush()
        write_end = time.perf_counter()
        return {
            "timestamp": now_str(),
            "perf_counter": perf,
            "write_complete_perf_counter": write_end,
            "write_duration_s": write_end - perf,
            "tx_counter": int(tx_counter) & 0xFF,
            "tx_counter_hex": f"0x{int(tx_counter) & 0xFF:02X}",
            "target_c1_pf": quantize_cap_pf(c1_pf),
            "target_c2_pf": quantize_cap_pf(c2_pf),
            "frame_hex": bytes_to_hex(frame),
        }
