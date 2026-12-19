# -*- coding: utf-8 -*-
"""VISA连接公共函数。

设计原则：
1. 所有仪器脚本统一通过本文件建立VISA连接；
2. 保留已经验证通过的pyvisa-py（@py）连接方式；
3. USB示波器优先使用Keysight系统VISA；
4. Windows下显式VISA DLL路径自动规范化；
5. 默认VISA发现失败时，自动尝试系统目录中的visa64.dll/visa32.dll；
6. 资源打开失败时自动关闭ResourceManager，避免残留会话。
"""

from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import Any, Iterable

try:
    import pyvisa
except ModuleNotFoundError:  # 允许无VISA环境执行离线测试
    class _PyVisaUnavailable:
        @staticmethod
        def ResourceManager(*args, **kwargs):
            raise ModuleNotFoundError(
                "未安装pyvisa；真机运行请在DPDInstrumentLab环境安装requirements.txt。"
            )
    pyvisa = _PyVisaUnavailable()


def _deduplicate(values: Iterable[str]) -> list[str]:
    """按原顺序去重。"""
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def _normalize_library_path(value: str) -> str:
    """规范化VISA DLL路径，同时保留可选的@ivi后缀。"""
    text = str(value).strip()
    if not text:
        return ""

    suffix = ""
    path_text = text

    # PyVISA允许使用“库路径@ivi”的形式。
    if text.lower().endswith("@ivi"):
        suffix = "@ivi"
        path_text = text[:-4]

    # 只对DLL路径做Windows路径规范化，不影响@py等后端名称。
    if path_text.lower().endswith(".dll"):
        path_text = os.path.normpath(path_text.replace("/", os.sep))

    return f"{path_text}{suffix}"


def _windows_system_visa_candidates() -> list[str]:
    """返回与当前Python位数匹配的常见Windows VISA库路径。"""
    if os.name != "nt":
        return []

    windows_dir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    system32 = windows_dir / "System32"
    python_bits = struct.calcsize("P") * 8

    preferred_name = "visa64.dll" if python_bits == 64 else "visa32.dll"
    alternate_name = "visa32.dll" if python_bits == 64 else "visa64.dll"

    candidates: list[str] = []
    for name in (preferred_name, alternate_name):
        path = system32 / name
        if path.exists():
            normalized = _normalize_library_path(str(path))
            candidates.extend([normalized, f"{normalized}@ivi"])

    return _deduplicate(candidates)


def build_visa_backend_candidates(backend: str) -> list[str]:
    """构造VISA后端尝试顺序。

    参数示例：
    - "@py"：只使用pyvisa-py；
    - ""：先系统默认VISA，再尝试Windows系统VISA DLL；
    - "C:/Windows/System32/visa64.dll"：
      先规范化后的DLL路径，再尝试“路径@ivi”。
    """
    requested = str(backend or "").strip()

    if requested == "@py":
        return ["@py"]

    if requested:
        normalized = _normalize_library_path(requested)
        candidates = [normalized]

        if normalized.lower().endswith(".dll"):
            candidates.append(f"{normalized}@ivi")
        elif normalized.lower().endswith(".dll@ivi"):
            candidates.append(normalized[:-4])

        return _deduplicate(candidates)

    # 空配置保持第2步原有标准：先用系统默认VISA。
    # 若Windows注册发现异常，再尝试Keysight/IVI系统DLL。
    return _deduplicate([""] + _windows_system_visa_candidates())


def create_visa_resource_manager(
    backend: str,
) -> tuple[pyvisa.ResourceManager, str]:
    """创建VISA资源管理器，并返回实际成功使用的后端。"""
    attempts: list[str] = []
    errors: list[str] = []

    for candidate in build_visa_backend_candidates(backend):
        display_name = candidate or "系统默认VISA"
        attempts.append(display_name)

        try:
            rm = (
                pyvisa.ResourceManager(candidate)
                if candidate
                else pyvisa.ResourceManager()
            )
            return rm, candidate
        except Exception as error:
            errors.append(
                f"{display_name}: {type(error).__name__}: {error}"
            )

    raise RuntimeError(
        "无法创建VISA资源管理器。"
        f"尝试顺序={attempts}；错误={' | '.join(errors)}"
    )


def open_visa_resource(
    resource: str,
    backend: str,
    timeout_ms: int,
) -> tuple[pyvisa.ResourceManager, Any]:
    """使用统一连接策略打开VISA仪器资源。"""
    resource_text = str(resource).strip()
    if not resource_text:
        raise ValueError("VISA资源字符串为空")

    timeout_value = int(timeout_ms)
    if timeout_value <= 0:
        raise ValueError("VISA超时时间必须大于0")

    rm = None

    try:
        rm, _ = create_visa_resource_manager(backend)
        instrument = rm.open_resource(resource_text)
        instrument.timeout = timeout_value
        instrument.write_termination = "\n"
        instrument.read_termination = "\n"
        return rm, instrument

    except Exception:
        if rm is not None:
            try:
                rm.close()
            except Exception:
                pass
        raise


def read_error_codes(
    instrument: Any,
    command: str,
    max_reads: int = 20,
) -> list[str]:
    """连续读取SCPI错误队列，直到错误码为0或达到上限。"""
    responses: list[str] = []

    for _ in range(max_reads):
        response = instrument.query(command).strip()
        responses.append(response)

        code_text = (
            response.replace("+", "")
            .split(",", maxsplit=1)[0]
            .strip()
        )

        try:
            code = int(float(code_text))
        except ValueError:
            break

        if code == 0:
            break

    return responses
