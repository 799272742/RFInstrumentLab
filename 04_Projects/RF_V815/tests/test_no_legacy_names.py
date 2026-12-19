from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_active_project_has_no_obsolete_step_labels():
    forbidden = [
        "Step " + "8E",
        "Step" + "8E",
        "step" + "8e",
        "Step " + "8B",
        "step" + "8b",
        "Step " + "8A",
        "step" + "8a",
        "DPD_" + "STEP8",
        "V8" + "_0",
        "V8" + ".0",
        "V7" + ".",
        "Step02/" + "iq_",
        "Step04（" + "short_capture",
        "step03_" + "uts3036a",
        "keysight_m9484c_vxg_" + "step5",
        "keysight_n5171b_" + "step1",
        "run_keysight_dsox3104t_rf_short_" + "step2",
    ]
    roots = [
        ROOT / "dpd_lab",
        ROOT / "config",
        ROOT / "steps",
        ROOT / "workflows",
        ROOT / "calibration",
        ROOT / "records",
        ROOT / "datasets",
        ROOT / "docs",
        ROOT / "README.md",
        ROOT / "RUNBOOK.md",
        ROOT / "CHANGELOG.md",
        ROOT / "requirements.txt",
        ROOT / "environment_verified.yml",
        ROOT / "tools",
        ROOT / "仪器连接与调试要点总览.txt",
    ]
    for root in roots:
        files = [root] if root.is_file() else [
            path for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in {".py", ".yaml", ".yml", ".md", ".txt"}
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for token in forbidden:
                assert token not in text, f"{path}: {token}"
