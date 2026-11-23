# VoxSoloCYF 架构

VoxSoloCYF 由 PySide6/Qt Quick 前端和独立 Python worker 组成。前端展示设备、音色及会话状态，worker 管理音频设备、模型和 PCM。QML 通过 Qt 属性、信号和槽访问 ViewModel。前后端通过当前用户可访问的命名管道交换版本化 JSON 消息，连接受当前用户安全描述符限制并使用随机密钥认证。

## 源码

| 路径 | 职责 |
| --- | --- |
| `ui/` | 主窗口、页面、通用控件、主题与界面资源。 |
| `src/voxsolo/frontend/main.py`、`bridge.py` | 创建 Qt 界面、管理 worker 进程、把页面操作映射为命令。 |
| `src/voxsolo/frontend/file_conversion.py` | 音频页的选择、进度、试听和导出状态。 |
| `src/voxsolo/backend/main.py` | worker 入口、命令分派、任务生命周期、模型按需加载。 |
| `src/voxsolo/backend/audio/`、`session/` | WASAPI 音频设备、缓冲、实时会话、文件解码和导出。 |
| `src/voxsolo/backend/engines/seed_vc.py` | Seed-VC v1 Base GPU 文件推理，按参考音色自动对齐音高并用 50 步合成。 |
| `src/voxsolo/backend/engines/seed_vc_tiny.py` | Seed-VC v1 Tiny GPU 实时推理、音色参考和跨块对齐。 |
| `src/voxsolo/backend/engines/meanvc2.py`、`meanvc2_file.py` | MeanVC 2 CPU 实时与离线推理，复用已提取的音色特征。 |
| `src/voxsolo/backend/reference_voices.py` | 参考录音、音色特征与元数据的读取和导入。 |
| `src/voxsolo/shared/` | IPC 协议、运行环境、构建身份与错误消息。 |
| `packaging/`、`locks/` | 两个 EXE 的构建、模型和依赖记录、发布校验。 |

## 音频路径

- **实时麦克风。** WASAPI 以 48 kHz 单声道采集 → 输入缓冲 → Seed-VC v1 Tiny GPU 或 MeanVC 2 CPU → 变声写入 `CABLE Input`，开启监听时也送往耳机。VRChat 等应用从 `CABLE Output` 收音。会话退出时静音、关闭音频流。
- **文件变声。** Worker 解码原声，由 Seed-VC v1 Base GPU 或 MeanVC 2 CPU 转换并返回状态与进度。原声和合成波形可在内存中试听。导出按所选格式编码，通过同目录临时文件完成写入。
- **任务切换。** 两页各自默认 GPU 并保存设备偏好。CUDA 不可用时选择 CPU 并提示。文件和实时会话由同一 worker 串行调度，切换任务时按需释放模型。控制管道传输状态、电平、性能数据及操作消息。

目标音色按 ID 管理。`reference.wav` 为两档 Seed-VC 提供参考。`speaker.npy` 存放 MeanVC 2 音色特征。每个目录的 `voice.json` 记录名称和来源。界面按目录提供的资料启用相应模式。

## 交付目录与数据

| 路径 | 内容 |
| --- | --- |
| `VoxSoloCYF.exe`、`ui/`、`ui-runtime/` | 启动界面、外置 QML 和 Qt 运行库。 |
| `worker/VoxSoloWorker.exe`、`worker/runtime/` | 声音处理进程与一套 PyTorch/CUDA 运行库。 |
| `models/base/seed-vc-v1-tiny/`、`models/base/seed-vc-v1-base/`、`models/base/meanvc2/` | 三套引擎的固定权重。Tiny 和 Base 共用 CAMPPlus 音色编码器。 |
| `models/voices/`、`data/voices/` | 内置音色和用户导入音色。 |
| `data/settings.json` | 麦克风、耳机、监听、所选音色及两页的计算设备偏好。 |
| `data/logs/`、`data/cache/`、`data/reports/` | 日志、运行缓存和诊断。 |
| `manifest.json`、`licenses/` | 构建身份、文件清单与第三方许可。 |

开发模式以仓库目录为根，冻结构建以程序目录为根。worker 接受显式 `--root` 参数。升级保留用户的数据与导入资料，旧 RVC 音色退出活动音色库。

## 验证

`--preview-ui` 使用模拟设备和会话。`--smoke-ui` 在加载界面后退出。`--release-check` 验证实际双击版的前后端握手和设备枚举。CUDA 推理、虚拟麦克风回采、持续变声和 VRChat 并行属于本机验收。 [实测数据](docs/实测数据.md)
