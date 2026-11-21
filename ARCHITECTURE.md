# 架构说明

VoxSoloCYF 面向 Windows 桌面模式 VRChat，使用两个独立进程：PySide6/Qt Quick 前端负责界面，Python worker 负责音频设备和 RVC 推理。QML 与 Python 之间通过 Qt 属性、信号和槽通信；前后端通过当前用户可访问的命名管道交换带版本的 JSON 控制消息。

## 主要目录

| 路径 | 职责 |
|---|---|
| `ui/` | QML 主窗口、页面、通用控件、主题、图标和界面翻译资源。 |
| `src/voxsolo/frontend/main.py` | 创建 Qt 应用、加载 QML、设置软件根目录并启动前端。支持 `--preview-ui` 和 `--smoke-ui`。 |
| `src/voxsolo/frontend/bridge.py` | `StudioBridge` 是 QML 的 ViewModel 和当前前端集成点，管理 UI 状态、worker 进程、消息路由、操作、诊断与设置。 |
| `src/voxsolo/frontend/file_conversion.py` | 记录文件页的选择、进度、试听与导出状态。 |
| `src/voxsolo/frontend/transport.py`、`src/voxsolo/backend/secure_pipe.py` | 连接本地命名管道。连接受当前用户安全描述符限制，并使用随机密钥进行认证。 |
| `src/voxsolo/frontend/settings_store.py`、`strings.py` | 设置读写，以及供 Python 界面逻辑使用的文案和错误信息。 |
| `src/voxsolo/backend/main.py` | worker 入口、控制命令分派、会话生命周期和状态事件。正常运行时不创建 Qt 窗口。 |
| `src/voxsolo/backend/audio/` | 实际 WASAPI 音频设备和固定音频样本适配。 |
| `src/voxsolo/backend/session/` | 实时 PCM 缓冲、分块处理、输入输出流管理和性能统计。 |
| `src/voxsolo/backend/session/file_conversion.py` | 解码本地音频，复用 RVC 引擎分块变声，把内存里的结果写成用户指定的 WAV。 |
| `src/voxsolo/backend/engines/rvc.py` | RVC v2 推理适配、HuBERT/RMVPE/音色与索引加载、GPU 推理及跨块拼接。 |
| `src/voxsolo/shared/` | 前后端共用的协议版本、运行环境、路径、错误和构建身份逻辑。 |
| `packaging/` | 前后端独立的 PyInstaller 配置，以及构建、校验、升级、发布和回滚工具。 |
| `tests/` | 设置、IPC、安全边界、前端操作和 worker 响应的自动化测试。 |

`StudioBridge` 目前仍是较大的集成模块。新增逻辑时应尽量归入已有的传输、设置、共享状态或业务模块，再由 bridge 连接 QML 与对应模块。

## 实时音频数据流

```text
麦克风
  -> WASAPI 共享模式采集，48 kHz 单声道 float32
  -> 有界 PCM 输入缓冲
  -> RVC 引擎分块转换与跨块拼接
  -> 有界输出缓冲
  -> 耳机输出，或 VB-CABLE 的 CABLE Input
  -> VRChat 选择 CABLE Output 作为麦克风
```

音频 PCM 和 PyTorch 张量只在 worker 进程中处理，不通过界面控制管道传输。worker 定期发送状态、电平和性能统计；高频遥测可以合并，以免积压控制消息。前端按相同协议版本和构建 ID 握手，避免混用不同版本的界面和 worker。

启用实时转换时，worker 校验物理输入与输出设备，加载模型并预热，然后打开音频流。停止或错误会结束会话并关闭流。VB-CABLE 模式将变声音频送到 `CABLE Input`，VRChat 应选择对应的 `CABLE Output` 作为输入设备。

## 预览与真实运行

`--preview-ui` 使用前端预览状态，不启动 worker，也不打开音频设备，适合界面布局和页面状态检查。`--smoke-ui` 同样不连接 worker，加载 QML 后退出，可用于 CI 检查 QML 导入与渲染入口。

产品运行时，前端通过 `QProcess` 启动同一软件目录内的 worker。worker 的 `--root` 参数决定模型、日志、缓存和报告位置。侧栏和页面操作依据 worker 握手返回的 capabilities 启用对应能力。

音频变声由 worker 调度，与实时变声和音色校准共用一个任务入口。窗口发送源文件路径、音色和用户选择的导出路径。转换结果留在 worker 内存，试听通过实体耳机或扬声器，导出采用同目录临时文件和原子重命名。

## 文件与数据归属

开发运行时默认根目录是仓库目录；冻结构建以可执行文件所在的软件目录为根目录。模型从 `models/base/` 和 `models/voices/p231/` 读取。运行数据位于软件目录内：

| 路径 | 内容 |
|---|---|
| `data/settings.json` | 设备选择、音高、分块长度和输出方式。 |
| `data/cache/gui/`、`data/cache/worker/` | Qt/QML、临时目录和推理运行缓存。 |
| `data/logs/` | 前端和 worker 日志。 |
| `data/reports/` | 设备清单、诊断或发布检查报告。 |
| `data/recordings/` | 旧版本用户主动保存的录音。当前软件不再创建试听录音，升级时仍保留该目录。 |

升级发布会保留 `data/` 和用户修改或导入的音色。发布事务、文件清单和目录要求见 `packaging/README.md`。

## 验证边界

GitHub Actions 在 Windows 上运行单元测试、发布事务测试、Ruff、离屏 QML smoke 和补丁空白检查。它不会验证 CUDA 实际推理、物理麦克风/耳机、VB-CABLE 音频回路或 VRChat 帧率。GPU 推理与设备检查需要在具备对应 Windows、NVIDIA 驱动、模型资源和音频设备的本机执行。
