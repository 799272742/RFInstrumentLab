# 配套软件

从 [私有发行版 v1.0.0](https://github.com/799272742/RFInstrumentLab/releases/tag/v1.0.0) 下载完整 ZIP，解压后在 03_Software 中按需查找。Git 仓库保留清单和使用说明，安装文件只在完整包中。请核对数字签名、设备型号与厂商许可，不要公开转发。

| 目录 | 用途 |
|---|---|
| Keysight_VISA | Keysight IO Libraries Suite 21.2.207 和 VC++ 运行库 |
| USB_RS485 | CH341SER，仅适用于匹配的 USB 转串口芯片 |
| Matcher_DLCS | 匹配器厂家控制系统，需完整解压并保留 DLL |
| UNI-T | SDK V2.3 归档，VISA 读取不依赖它 |

各文件的 SHA-256 见 [软件校验表](SHA256SUMS.txt)。完整工程的 Python 环境依赖另见各工程 requirements.txt。
