from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_main_steps_are_exactly_01_to_09():
    expected = {f"step{index:02d}" for index in range(1, 10)}
    py_ids = {path.stem.split("_", 1)[0] for path in (ROOT / "steps").rglob("step*_*.py")}
    yaml_ids = {path.stem.split("_", 1)[0] for path in (ROOT / "config").rglob("step*_*.yaml")}
    assert py_ids == expected
    assert yaml_ids == expected
    for token in expected:
        assert len(list((ROOT / "steps").rglob(f"{token}_*.py"))) == 1
        assert len(list((ROOT / "config").rglob(f"{token}_*.yaml"))) == 1


def test_auxiliary_instruments_are_in_others():
    assert (ROOT / "steps/others/n5171b_safe_cw.py").is_file()
    assert (ROOT / "steps/others/dsox3104t_capture.py").is_file()
    assert (ROOT / "config/others/n5171b_safe_cw.yaml").is_file()
    assert (ROOT / "config/others/dsox3104t_capture.yaml").is_file()


def test_all_formal_configs_default_to_dry_run():
    for path in (ROOT / "config").rglob("*.yaml"):
        if "04_pa_measurement" in str(path) or path.name == "00_project.yaml":
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if "run" in data:
            assert data["run"]["mode"] == "dry_run"
