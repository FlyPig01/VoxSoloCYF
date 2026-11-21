# VoxSoloCYF

面向 Windows 的本地变声软件，支持实时变声和音频变声。程序目录自带推理运行库、HuBERT、RMVPE 和 VCTK p231 女声音色。

| 部分 | 实现 |
|---|---|
| 前端 | PySide6＋Qt Quick/QML |
| 后端 | 独立 Python 实时工作进程 |
| 转换 | 标准 RVC v2、PyTorch CUDA、RMVPE |
| 训练 | 已有独立页面，Python 扩展待接入 |
| 交付 | 双 EXE 程序目录，双击运行 |
| 存储 | 模型、配置、缓存和日志位于软件目录。用户数据在升级时保留 |

## 使用

1. 打开 `dist/VoxSoloCYF/VoxSoloCYF.exe`，在「设置虚拟麦克风」测试设备。在需要变声的应用里把录音设备选为 `CABLE Output`，首次选一次即可。 [VB-CABLE](https://vb-audio.com/Cable/)
2. 首页点「开始变声」或「原声直通」。通话中点「切回原声」即可继续通话，接收端麦克风保持同一个设备。「监听 / 不监听」只控制自己的耳机。
3. 完全退出后，VoxSolo 停止采集和送声。若需要在关闭 VoxSolo 后用原声，在接收应用中选回实体麦克风。

安装版用 `VoxSoloCYF-Setup.exe` 安装，安装时将同目录的 `.bin` 文件留在一起。Windows「已安装的应用」提供卸载入口。卸载保留导入的音色、配置及共享的 VB-CABLE 驱动。若 Windows 仍将 VB-CABLE 用作默认输入，卸载时可打开录制设置或直接继续卸载。

从侧栏打开「音色库」，可导入 RVC v2 的 `.pth` 和可选的配套 `.index`。首页显示当前音色和模型类型。

从侧栏打开「音频变声」，选择本地 WAV、FLAC、OGG 或 MP3，确认音色后点「开始变声」。可以取消处理，或在完成后用耳机对比原声和变声。结果暂存在内存中，点「导出 WAV」才写入文件。音频变声可以在没有连接虚拟麦克风时使用。

点击首页「一键调整音色」，按提示读两句话，约 13 秒。软件自动比较设置，最多展示两份试听。选择「用这份」后，软件按音色、麦克风和音频块设置复用结果。原声和试听片段只留在内存。

## 开发与构建

开发时可用 [源码启动脚本](tools/启动VoxSoloCYF.cmd) 运行当前工作区。

```powershell
.\tools\setup-rvc-smoke.ps1 -Desktop
.\.venv\Scripts\python.exe -B .\tools\fetch_rvc_assets.py --wav
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
.\.venv\Scripts\python.exe -B -m voxsolo.frontend.main --preview-ui
.\packaging\build-voxsolo.ps1 -Publish
```

外置 `ui/` 包含 QML 页面、主题和图标。`src/voxsolo/frontend/` 管理界面状态和子进程。`src/voxsolo/backend/` 独立提供设备、音频会话和 RVC 推理。`src/voxsolo/shared/` 定义控制协议、模型路径和构建身份。前端可用预览模式独立运行。后端可通过 `VoxSoloWorker.exe --root <软件目录> --list-devices` 独立枚举设备，结果保存在 `data/reports/devices.json`。

一键调整可使用本地中文识别辅助筛选。开发环境用 `uv pip install -r locks/calibration-win-x64-py312.txt` 安装识别依赖，并把 `model.int8.onnx` 和 `tokens.txt` 放在 `.work/voice-quality/sherpa-onnx-paraformer-zh-small-2024-03-09/`。发布目录的模型路径为 `models/calibration/paraformer/`。未配置识别资源时，调整继续使用音频信号检查和试听。 [中文 Paraformer Small](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-paraformer/paraformer-models.html) · [实测报告](docs/RVC普通话基准与本机延迟实测.md)

`docs/` 收录开发方案和测试记录。双进程架构、打包步骤与虚拟麦克风验收分别见 [架构说明](ARCHITECTURE.md) · [打包文档](packaging/README.md) · [固定虚拟麦克风切换与验收](docs/固定虚拟麦克风切换与验收.md)。
