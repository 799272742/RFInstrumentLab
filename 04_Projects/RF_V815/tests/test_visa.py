from __future__ import annotations

from pathlib import Path

import pytest

import dpd_lab._verified_core.common.visa as visa_utils


class FakeInstrument:
    def __init__(self) -> None:
        self.timeout = None
        self.write_termination = None
        self.read_termination = None


class FakeResourceManager:
    def __init__(self, backend: str, resource: str) -> None:
        self.backend = backend
        self.resource = resource
        self.instrument = FakeInstrument()
        self.closed = False

    def open_resource(self, resource: str):
        assert resource == self.resource
        return self.instrument

    def close(self) -> None:
        self.closed = True


def test_explicit_dll_path_is_normalized() -> None:
    candidates = visa_utils.build_visa_backend_candidates(
        "C:/Windows/System32/visa64.dll"
    )
    assert candidates[0].lower().endswith("visa64.dll")
    assert candidates[1].lower().endswith("visa64.dll@ivi")


def test_py_backend_is_preserved() -> None:
    assert visa_utils.build_visa_backend_candidates("@py") == ["@py"]


def test_empty_backend_starts_with_default() -> None:
    candidates = visa_utils.build_visa_backend_candidates("")
    assert candidates[0] == ""


def test_create_manager_falls_back_to_second_candidate(
    monkeypatch,
) -> None:
    attempts: list[str] = []

    monkeypatch.setattr(
        visa_utils,
        "build_visa_backend_candidates",
        lambda backend: ["first", "second"],
    )

    def fake_resource_manager(candidate=None):
        attempts.append(candidate or "")
        if candidate == "first":
            raise RuntimeError("first failed")
        return FakeResourceManager(candidate, "USB0::TEST::INSTR")

    monkeypatch.setattr(
        visa_utils.pyvisa,
        "ResourceManager",
        fake_resource_manager,
    )

    rm, selected = visa_utils.create_visa_resource_manager("ignored")
    assert selected == "second"
    assert rm.backend == "second"
    assert attempts == ["first", "second"]


def test_open_resource_sets_standard_attributes(
    monkeypatch,
) -> None:
    resource = "USB0::TEST::INSTR"
    fake_rm = FakeResourceManager("dll", resource)

    monkeypatch.setattr(
        visa_utils,
        "create_visa_resource_manager",
        lambda backend: (fake_rm, "dll"),
    )

    rm, instrument = visa_utils.open_visa_resource(
        resource,
        "dll",
        120000,
    )

    assert rm is fake_rm
    assert instrument.timeout == 120000
    assert instrument.write_termination == "\n"
    assert instrument.read_termination == "\n"


def test_open_resource_rejects_empty_resource() -> None:
    with pytest.raises(ValueError, match="VISA资源字符串为空"):
        visa_utils.open_visa_resource("", "", 10000)


def test_open_resource_rejects_invalid_timeout() -> None:
    with pytest.raises(ValueError, match="超时时间"):
        visa_utils.open_visa_resource(
            "USB0::TEST::INSTR",
            "",
            0,
        )
