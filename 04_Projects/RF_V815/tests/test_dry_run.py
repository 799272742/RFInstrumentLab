from pathlib import Path
import subprocess,sys,os
ROOT=Path(__file__).resolve().parents[1]

def test_all_main_steps_safe_dry_run():
    for p in sorted((ROOT/"steps").rglob("step*.py")):
        r=subprocess.run([sys.executable,str(p)],cwd=ROOT,capture_output=True,text=True,encoding="utf-8",env=dict(os.environ,PYTHONIOENCODING="utf-8"),timeout=30)
        assert r.returncode==0, f"{p}\n{r.stdout}\n{r.stderr}"
        assert "未控制仪器" in r.stdout
