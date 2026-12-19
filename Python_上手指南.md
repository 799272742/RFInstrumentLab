# 可选工具 · Python 实验回放与采集

[返回控制网络与协议](00_从这里开始.html)

**需要复用配套代码时，先完成一条可核对的记录。** 先解压整个文件夹到可写的短路径，例如 `D:\RFInstrumentLab`。双击 `START_OFFLINE.cmd`。只要装有兼容的 64 位 Python，就能用随包实测样本检查读数和保存流程，无需连接设备。

> 交接版本 2026-12-19 · Windows x64 · 默认离线。第一轮保持所有射频源输出关闭、断开功放和匹配器 RF 输入。不要把功放输出接到测量仪器上。老实验的 IP、确认勾选和校准值不能代替现场检查。

## 1　先看到 PASS

使用 64 位 Python 3.9 环境复现历史项目。本次快速工具用 3.9.1 测过，历史工程记录为 3.9.25。随包没有 Python 安装程序。若电脑只装有其他 Python 版本，可先尝试离线自检，通过后再决定是否建独立历史环境。完整工程有老版本科学计算依赖，建议单独隔离。

在资源管理器打开解压后的项目根目录，在地址栏输入 `powershell` 回车。下列命令每次只需执行一行。若电脑只识别 `py -3.9`，用它替代 `python`。

~~~powershell
python --version
python -I -S .\01_QuickStart\lab.py verify
python -I -S .\01_QuickStart\lab.py offline
~~~

- `verify` 按交接清单核对文件。请在修改配置之前运行。后续主动修改过的文件会列为差异，程序不会覆盖。
- `offline` 重新解析历史频谱、1001 个复数点、20000 个示波器预览点、276 帧匹配器反馈及 65 条到位记录。双击入口只做这一步。
- 打开 [07_Runs](07_Runs/) 里最新的 `OFFLINE` 文件夹，确认 `status.txt` 有 PASS，`uts_iq.csv` 有 1001 行数据和一行表头，`spectrum.csv` 有频率与幅度两列。这只证明电脑能运行和写文件。

## 2　只准备你手边的仪器

| 接口 | 准备工作 | 软件或资料 |
|---|---|---|
| EXG、VXG、UTS、MXA 的 LAN | 直连或使用实验室仪器网。读面板 IP，在电脑网卡设置同网段且不冲突的地址。不要改借用仪器的地址。 | 快速工具自带 PyVISA 和 pyvisa-py，使用 VXI-11。无需先安装全部 SDK。 |
| UPO、DSO-X 的 USB | 使用仪器 USB Device 口与数据线。先在已安装的 VISA 管理器确认型号，再复制 USB 资源串。 | [Keysight IO Libraries Suite 21.2.207](03_Software/Keysight_VISA/) 和 VC++ 运行库。已有可用系统 VISA 时先沿用，避免并装冲突。 |
| 匹配器 USB 转 RS-485 | 依厂家说明核对接线，设备管理器确认 COM 号和芯片。关闭占用串口的上位机，等待自检结束。 | 仅 CH340/CH341 转换器选用 [CH341SER](03_Software/USB_RS485/)。[厂家上位机](03_Software/Matcher_DLCS/) 为独立 ZIP，整包解压，保留 DLL。 |
| 选用 UNI-T 官方接口 | 仅在需要厂商 SDK 时解压，先核实具体型号和支持范围。 | [UNI-T SDK V2.3](03_Software/UNI-T/) 为 RAR 归档，快速工具不依赖它。 |

### 生成新电脑配置

~~~powershell
python -I -S .\01_QuickStart\lab.py init
notepad .\01_QuickStart\devices.local.json
~~~

只需初始化一次。按照铭牌、面板和 VISA 管理器，修改所选仪器的 `resource`、`serial`，最后只把该项 `checked` 改为 `true`，保留 JSON 双引号和逗号。串口只填 COM 号。示例中的旧值仅供比对。无需配置未借到的仪器。重复初始化会拒绝覆盖。

| 代号 | 型号 | 过去的连接 | 使用边界 |
|---|---|---|---|
| exg | N5171B | 192.168.50.100，早期记录另有地址 | CW 与状态回读，历史机未授权任意 I/Q |
| vxg | M9484C | 169.254.95.154 | 波形上传回放，三仪器联调的激励源 |
| uts | UTS3036A | 192.168.50.110 | 频谱、短窗复数 I/Q，先核对 IQ 分析选件 |
| upo | UPO2104HD | USB，CH3 | 原始波形曾按 20 块下载 500000 点 |
| dsox | DSO-X 3104T | USB，CH3 | 备用，长记录曾下载 625000 点 |
| mxa | N9021B | 169.254.227.190 或 169.254.221.208 | 曾采 100 ms 长 I/Q。快速入口只查询身份 |
| matcher | 双电容匹配器 | COM9，115200，8N1 | 独立 RS-485 支路，首次只收帧 |

### 识别单台设备

以 UTS 为例。将最后一个词替换为表内 LAN 或 USB 设备代号即可。不要对串口使用这条命令。

~~~powershell
python -I -S .\01_QuickStart\lab.py id uts
~~~

通过标准为返回 `*IDN?`，型号和序列号都吻合，并生成 `LIVE_uts_id/idn.txt` 和 `status.txt`。命令只查询指定设备，不扫描网段。会话期间前面板可能进入 Remote，退出后按仪器说明恢复 Local。身份不一致先查接线和铭牌，不要绕过检查。

## 3　选一条路线，保存第一份真机数据

### A　优先试普通频谱，不依赖 IQ 选件

UTS 面板切到 SA，选择线性扫频、非零 Span、TRACE1、dBm 和 ASCII 返回格式，等扫描稳定。射频源保持关闭即可读取底噪。读取当前迹线不保证触发了一次新扫描。

~~~powershell
python -I -S .\01_QuickStart\lab.py trace uts
~~~

打开最新 `LIVE_uts_trace` 目录，核对 `spectrum.csv` 首尾频率与面板一致、数据列有限，另有原始文本和身份回读。输出幅度单位依据现场 dBm 设置。零跨度、对数扫频和其他幅度单位不适用。

### B　已有 IQ 选件时再试复数采样

面板选择 IQ 分析 → 复频谱测量，选择 ASCII 数据格式和稳定的连续测量。历史参考为中心 13.56 MHz、Span 2 MHz、RBW 10 kHz、平均关闭。确认已有有效记录后运行。

~~~powershell
python -I -S .\01_QuickStart\lab.py iq uts
~~~

工具先读 `:FETCh:SPECtrum1?`，再读 `:FETCh:SPECtrum0?`，检查复数标志、时间步长、有限值及 I/Q 成对点数，保存原始响应和 `uts_iq.csv`。历史单帧约 143.964 µs，无法覆盖完整 1 kHz 周期。现场记录长度以实际回读为准。不要改用历史异常的 WAVeform0 路径。

### C　只有匹配器也能开始

断开 RF 输入，确认自检完成、串口未占用、无正在进行的运动。确认实际 COM 号后运行以下命令。此入口打开串口接收，不发送目标电容或复位命令。

~~~powershell
python -I -S .\01_QuickStart\lab.py listen matcher
~~~

约 8 秒内收到 10 帧且计数有变化时通过。查看 `feedback.csv` 中的 C1、C2、计数和导纳，与上位机分时核对。原始流保存在 `rx.bin`。无 RF 时的导纳不能用来判定真实匹配效果。

> 只有生成 PASS 文件的目录才表示该次读数检查通过。快速工具不启动信号源、不改变示波器设置、不驱动电容。真机采集质量仍要和仪器面板、触发、校准及接线逐项核对。

## 4　恢复完整实验

快速工具与完整工程使用独立配置。修改 JSON 不会改变旧工程的 YAML。进入真机模式前将已经核对的地址和序列号填入对应工程，保留原始模板供下次换机使用。若电脑设置了 `DPD_LAB_CONFIG_ROOT`，先在新 PowerShell 会话中清除该配置覆盖或确认来源。

### 射频主链路

完整项目使用独立环境。以下命令从项目根目录执行。安装 requirements 需要可用的软件源或提前准备好对应 Python 版本的离线包。不要在压缩包中运行。

~~~powershell
python -m venv .venv-rf
.\.venv-rf\Scripts\python.exe -m pip install -r .\04_Projects\RF_V815\requirements.txt
.\.venv-rf\Scripts\python.exe .\04_Projects\RF_V815\workflows\run_main_chain_step01_to_step09.py
~~~

最后一条命令只在未修改的交接配置下默认离线。先查 `04_Projects/RF_V815/config/workflows/main_chain_step01_to_step09.yaml`，确认 `mode: dry_run`。结果位于工程的 `results/00_workflows`。9 步执行通过时，离线的质量评价应跳过。

1. 在 `config/00_project.yaml` 逐项核对地址、USB 资源串、序列号、VISA 后端和全局限制。两台示波器用 64 位系统 VISA。按现场情况确认 DLL 路径。
2. 主链为 M9484C RF OUT 1 → 黑色 2.4 mm 线 → 粉色细线 → S0 二路功分器。A 口经 CA 到 UTS，B 口经 CB 到 UPO CH3 50 Ω。全程断开功放，核对终端、输入保护、预计功率、接头、RF OFF 与当前 IQ 授权。禁止把历史功率偏差直接当成补偿值。
3. 仅在上述实物与配置一致、现场允许上传和低功率发射时，才由操作员逐项核对工作流 `safety` 下 11 项并切换到 `live_low_power`。再次执行工作流将真实上传波形、操作仪器并开启 RF。缺少任何一台主仪器就停在单机读数步骤。不要拿 EXG 替代 VXG。
4. 检查步骤结果、原始波形、错误队列、源 RF OFF 回读及仪器恢复情况。出现异常先用仪器面板关闭 RF 并核实，不依赖软件急停。实验后改回 dry_run 并重置现场确认，防止下次误发射。

| 要做的事 | RF_V815 内的入口和配置 |
|---|---|
| EXG、DSO-X 单机 | `steps/others/` 与 `config/others/`。EXG 发射开关默认关闭 |
| VXG、UTS、UPO | `steps/01_single_instrument/` 与同名配置目录。UPO 的默认激励来源包含 VXG，真机前查 stimulus_mode |
| CW、幅度和 I/Q 联调 | `steps/02_joint_debug/`。主流程中 Step05 核对两路幅度，Step06 核对 I/Q |
| 校准与基线 | `steps/03_calibration/`。接线变化后需要重新测量 |
| MXA 长记录 | [MXA 参考源码与设置](02_Instruments/MXA_N9021B/source_reference/) 和 [历史验收](05_Samples/MXA_N9021B/)。独立参考，不在九步主链中 |

### 匹配器工程

另开 PowerShell，从总项目根目录执行。两个工程依赖版本不同，不共用虚拟环境。

~~~powershell
python -m venv .venv-matcher
.\.venv-matcher\Scripts\python.exe -m pip install -r .\04_Projects\Matcher_V230\requirements.txt
.\.venv-matcher\Scripts\python.exe -m unittest discover -s .\04_Projects\Matcher_V230\tests
~~~

核对 `04_Projects/Matcher_V230/config/hardware.yaml` 中的串口，保持三个安全开关关闭。需要长记录时才运行下行，实际打开串口约 60 秒，查看工程 `outputs` 的帧日志与汇总。

~~~powershell
.\.venv-matcher\Scripts\python.exe .\04_Projects\Matcher_V230\step01_receive_test.py
~~~

Step02 是会实际移动电容的控制诊断，Step03 回放预计算目标，Step04 实际测速。请先阅读厂家手册和项目限制。控制前必须现场确认自检完成、RF 断开、行程与人员安全。发现异常运动立即按厂家停机程序处理，停止脚本不等于硬件急停。历史 65/65 到位只证明位置执行。

## 5　常见卡点与交班

| 现象 | 优先检查 |
|---|---|
| 找不到 Python 或导入失败 | 确认 64 位解释器及完整解压。快速工具依赖同级 vendor 和匹配器代码目录。完整工程需另装依赖 |
| 设备无法连接 | 对照铭牌、网卡、实际 IP 和 VISA 管理器。UTS 重启后特别检查掩码。169.254 与 192.168.50 两个地址段需要各自可达 |
| 示波器连接失败 | USB Device 数据线、系统 VISA 位数、资源串和其他程序占用。LAN 的 @py 后端不代替此处的 USB 驱动 |
| UTS 读不到 I/Q | 先试 trace，核对 IQ 选件、复频谱模式、ASCII 和是否已有数据。结束按 Esc 恢复本地 |
| 串口没有反馈 | 关闭 DLCS 等占用进程，核对 COM、芯片驱动、485 A/B 和自检。不要用发运动指令来排查 |
| 路径过长 | 解压到短路径，避免多层重复项目名。运行射频单元测试时给 pytest 指定新的短临时目录 |
| 结果不一致 | 分清 OFFLINE 与 LIVE。只通过 ID 查询不能代替波形验收。不同链路的校准值不可混用 |

**交班记录**　请填写 [现场交接表](00_Guide/现场交接表.md)，保存本次仪器型号、资源串、时间、接线、结果目录、RF 退出状态和待解决事项。交给下一位同事时使用原始交接 ZIP，避免带入实机开关和本机配置。

## 6　查资料

| 目录 | 内容 |
|---|---|
| [00_Guide](00_Guide/) | 交接表、历史接线说明、补充资料清单 |
| [01_QuickStart](01_QuickStart/) | 离线回放、身份查询、UTS 读数、匹配器监听和模拟测试 |
| [02_Instruments](02_Instruments/) | [EXG](02_Instruments/EXG_N5171B/manuals/)、[UTS](02_Instruments/UTS3036A/)、[匹配器](02_Instruments/Matcher/)、[思仪网分](02_Instruments/Ceyear_VNA/manuals/)及参考代码。带 .txt 后缀的源码仅供查阅 |
| [03_Software](03_Software/) | 已去重的厂商软件，按需安装，未代为运行 |
| [04_Projects](04_Projects/) | [RF_V815](04_Projects/RF_V815/) 和 [Matcher_V230](04_Projects/Matcher_V230/) 两套可独立配置的工程 |
| [05_Samples](05_Samples/) | 按型号和实验分类的历史实测样本。示波器仅带预览，完整原始数据留在原工程 |
| [06_Inventory](06_Inventory/) | 来源、交接改动、离线测试结果、SHA-256 清单 |
| [07_Runs](07_Runs/) | 快速工具每次新建的结果，按日期及 OFFLINE 或 LIVE 区分 |
