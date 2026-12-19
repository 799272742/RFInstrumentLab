# 交接副本默认 dry_run，以下原始记录的现场开关描述不适用。请先看项目根目录的 README。

# DPD_Lab_V8_1_5

13.56 MHz数字预失真实验主链路工程。主流程只保留Keysight M9484C VXG、UNI-T UTS3036A和UNI-T UPO2104HD；Keysight N5171B与Keysight DSO-X 3104T移入`others`，作为历史备用工具，不参与主编号和自动回归。

## 固定物理链路

```text
VXG RF OUT 1
→ C_TX1黑色2.4 mm同轴线
→ C_TX2粉色细同轴线
→ S0二路功分器
├─ S0-A → CA → UTS3036A
└─ S0-B → CB → UPO2104HD CH3（50 Ω）
```

Step01～Step09期间功率放大器必须完全断开。黑色2.4 mm线必须位于粉色细线之前，不能调换顺序。

## 九个主步骤

| Step | 入口 | 默认任务定位 |
|---|---|---|
| Step01 | `steps/01_single_instrument/step01_vxg.py` | VXG I/Q上传、选择、删除和RF关闭验证 |
| Step02 | `steps/01_single_instrument/step02_uts3036a.py` | UTS3036A复数I/Q数据出口与唯一序列对齐 |
| Step03 | `steps/01_single_instrument/step03_upo2104hd.py` | UPO短记录和RAW 500K完整回归 |
| Step04 | `steps/02_joint_debug/step04_vxg_uts_cw.py` | VXG＋UTS低功率CW联合验证 |
| Step05 | `steps/02_joint_debug/step05_vxg_uts_upo_cw.py` | 三仪器CW幅度交叉核验 |
| Step06 | `steps/02_joint_debug/step06_vxg_uts_iq_chain.py` | 3帧长周期唯一I/Q链路验收 |
| Step07 | `steps/03_calibration/step07_cw_power_calibration.py` | 三功率点CW幅度校准 |
| Step08 | `steps/03_calibration/step08_iq_timebase_calibration.py` | 10帧短周期I/Q时间轴校准 |
| Step09 | `steps/03_calibration/step09_direct_chain_baseline.py` | 10帧无功放直连基线 |

## 一键自动回归

入口：

```powershell
python workflows\run_main_chain_step01_to_step09.py
```

正式配置：

```text
config\workflows\main_chain_step01_to_step09.yaml
```

原版曾为真机执行配置。以下仅说明当时状态，交接副本已关闭：`workflow.mode`已经是`live_low_power`，`start_from_step`为`step01`，十一项固定链路确认均为`true`。运行入口后会从Step01开始控制真实仪器。

运行前必须再次人工确认：

1. 功率放大器完全断开；
2. VXG输出先接黑色2.4 mm同轴线，再接粉色细线；
3. S0-A接UTS3036A，S0-B接UPO2104HD CH3且为50 Ω；
4. UTS3036A网络、IQ选件和子网掩码正常；
5. 没有其他程序占用VXG、UTS3036A或UPO2104HD。

各Step独立正式YAML仍保持`dry_run`安全默认值；只有一键工作流YAML被设置为真机执行。

工作流为每一步建立临时配置树，各Step使用独立Python子进程。Step01只验证I/Q上传与清理，不打开Signal或RF；Step02～Step09按低功率固定链路执行。开始前及每一步结束后，编排器都会独立关闭并回读VXG RF。执行、质量或安全收尾任一失败时立即停止。

总报告保存在：

```text
results\00_workflows\main_chain_step01_to_step09\<时间戳>\
```


### 失败后从指定步骤恢复

工作流YAML支持：

```yaml
workflow:
  start_from_step: step04
```

全部可选项为`step01`至`step09`。例如Step01～Step03已经通过而Step04失败时，可以从Step04继续，不必重复前三步。恢复执行仍会在启动前强制关闭并回读VXG RF。

## 紧急关闭VXG RF

```powershell
python tools\emergency_rf_off.py
```

## 备用工具

```text
steps\others\n5171b_safe_cw.py
steps\others\dsox3104t_capture.py
config\others\
```

备用工具不参与Step01～Step09自动回归。

## 当前验证边界

Step01～Step09对应功能均已有逐项真机结果。连续自动工作流已经验证到Step07并暴露短记录频率误拒绝；V8.1.5继承并固化V8.1.4修复：Step03、Step05和Step07的约1 μs NORMAL短记录只验幅度与数据有效性，UTS3036A负责载波频率确认，UPO RAW 500K继续严格验频。V8.1.5需要使用本版真机工作流从Step01重新完成一次九步连续验收。
