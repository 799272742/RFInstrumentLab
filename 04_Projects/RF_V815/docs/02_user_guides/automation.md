# Step01～Step09自动回归

工作流入口：

```powershell
python workflows\run_main_chain_step01_to_step09.py
```

工作流配置：`config/workflows/main_chain_step01_to_step09.yaml`。

## V8.1.5交付状态

- `workflow.mode: live_low_power`；
- `workflow.start_from_step: step01`；
- 十一项工作流级安全确认均为`true`；
- 正式Step YAML不被自动改写，仍保持单步`dry_run`安全默认；
- 执行工作流入口后会连接仪器、上传波形并按各步骤要求短时打开低功率RF。

## 真机运行

运行前必须人工复核固定链路和安全条件。真机配置会在连接仪器前再次校验，任何确认缺失都会直接拒绝运行。

固定链路必须为：

```text
VXG→黑色2.4 mm线→粉色细线→S0
S0-A→UTS3036A
S0-B→UPO2104HD CH3（50 Ω）
```

功率放大器必须断开。

## 编排行为

- Step01～Step09严格按编号运行；
- 每一步采用独立Python子进程；
- Step01只验证I/Q上传、选择、删除及Signal/RF关闭；
- Step03的`full_regression`依次运行短记录和RAW 500K；
- 开始前及每一步后独立执行VXG RF OFF并回读；
- 执行、质量或安全任一失败时停止；
- 每一步均保存控制台日志和状态YAML；
- 总报告保存到`results/00_workflows/main_chain_step01_to_step09/<时间戳>/`；
- 全部结束后统一按UTS3036A实体Esc。

## 结果判定

子进程返回码为0并不单独代表通过。编排器同时检查：

```text
execution_success
quality_success
safety_cleanup_success
```

三项全部为`true`才继续下一步。


## 终端输出

V8.1.2起，编排器会实时显示每个子步骤的原始控制台日志，同时保存到总运行目录中的`stepXX_console.log`。启动时会明确显示当前是`dry_run`还是真机`live_low_power`。
