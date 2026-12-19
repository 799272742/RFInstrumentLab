from __future__ import annotations
import json
import os
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable
import yaml

from dpd_lab.runtime.config import PROJECT_ROOT, load_step_config
from dpd_lab.runtime.artifacts import normalize_run_artifacts
from dpd_lab.runtime.options import RUN_MODE_DESCRIPTIONS, allowed_tasks


def _save_yaml(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as f:
        yaml.safe_dump(data,f,allow_unicode=True,sort_keys=False)


def execute_step(*, config_path: str, phase: str, step_id: str, dispatcher: Callable[[str], int]) -> int:
    cfg = load_step_config(config_path)
    step = cfg.get('step',{})
    task = str(step.get('active_task','')).strip()
    if str(step.get('id','')).lower() != step_id.lower():
        raise RuntimeError(f'配置Step编号不一致：期望{step_id}，实际{step.get("id")}')
    if not task: raise RuntimeError('active_task不能为空')
    valid_tasks = allowed_tasks(step_id)
    if task not in valid_tasks:
        raise RuntimeError(
            f'{step_id}的active_task无效：{task!r}；全部可选项：{list(valid_tasks)}'
        )
    mode = str(cfg.get('run',{}).get('mode','dry_run')).strip().lower()
    if mode not in RUN_MODE_DESCRIPTIONS:
        raise RuntimeError(
            f'run.mode无效：{mode!r}；全部可选项：{list(RUN_MODE_DESCRIPTIONS)}'
        )
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    run_root = PROJECT_ROOT/'results'/phase/step_id/task/stamp
    run_root.mkdir(parents=True,exist_ok=False)
    os.environ['DPD_LAB_ACTIVE_STEP'] = step_id
    os.environ['DPD_LAB_ACTIVE_TASK'] = task
    os.environ['DPD_LAB_RUN_ROOT'] = str(run_root)
    _save_yaml(run_root/'config_snapshot.yaml',cfg)
    context = {'phase':phase,'step_id':step_id,'task':task,'start_time':datetime.now().isoformat(timespec='seconds'),'config_path':config_path,'run_root':str(run_root)}
    _save_yaml(run_root/'run_context.yaml',context)
    exit_code = 0
    try:
        if mode == 'dry_run':
            _save_yaml(run_root/'report.yaml',{'status':'dry_run','message':'未连接仪器、未上传波形、未开启RF。','task':task})
            print(f'[OK] {step_id}安全干运行完成：task={task}，未控制仪器')
        else:
            exit_code = int(dispatcher(task))
    except Exception as e:
        exit_code = 1
        _save_yaml(run_root/'wrapper_error.yaml',{'error':f'{type(e).__name__}: {e}','traceback':traceback.format_exc()})
        raise
    finally:
        normalize_run_artifacts(run_root, step_id, task)
        files = []
        for p in sorted(run_root.rglob('*')):
            if p.is_file(): files.append(str(p.relative_to(run_root)))
        context.update({'end_time':datetime.now().isoformat(timespec='seconds'),'exit_code':exit_code,'file_count':len(files),'files':files})
        _save_yaml(run_root/'run_context.yaml',context)
        os.environ.pop('DPD_LAB_RUN_ROOT',None)
        os.environ.pop('DPD_LAB_ACTIVE_STEP',None)
        os.environ.pop('DPD_LAB_ACTIVE_TASK',None)
    return exit_code
