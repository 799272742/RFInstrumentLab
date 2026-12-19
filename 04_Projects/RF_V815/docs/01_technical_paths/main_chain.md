# Step01～Step09固定主链路

## 物理链路

```text
VXG RF OUT 1
→ C_TX1黑色2.4 mm同轴线
→ C_TX2粉色细同轴线
→ S0二路功分器
├─ S0-A → CA → UTS3036A
└─ S0-B → CB → UPO2104HD CH3（50 Ω）
```

功率放大器在全部九个步骤中保持断开。黑色2.4 mm线和粉色细线的顺序不可调换。

## 阶段划分

### 01_single_instrument

- Step01：VXG I/Q上传和安全清理；
- Step02：UTS3036A复数I/Q数据出口和唯一序列对齐；
- Step03：UPO短记录与RAW 500K。

### 02_joint_debug

- Step04：VXG＋UTS多功率点CW；
- Step05：VXG＋UTS＋UPO三仪器CW幅度交叉核验；
- Step06：3帧长周期唯一I/Q链路验收。

### 03_calibration

- Step07：三功率点CW校准；
- Step08：10帧短周期I/Q时间轴校准；
- Step09：10帧长周期无功放直连基线。

Step09通过后，无功放主链路验证完成。下一阶段先设计功率放大器接入的功率预算、衰减链路和安全检查，不直接运行空白占位模块。
