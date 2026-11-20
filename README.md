# VoxSoloCYF

用于 Windows 桌面模式 VRChat 的本地实时变声软件。便携目录自带推理运行库、HuBERT、RMVPE 和 VCTK p231 女声音色。

| 部分 | 实现 |
|---|---|
| 前端 | PySide6＋Qt Quick/QML |
| 后端 | 独立 Python 实时工作进程 |
| 转换 | 标准 RVC v2、PyTorch CUDA、RMVPE |
| 训练 | 已有独立页面，Python 扩展待接入 |
| 交付 | 双 EXE 程序目录，双击运行 |
| 存储 | 模型、配置、缓存和日志位于软件目录。试听录音默认留在内存，主动保存才写 WAV |

## 使用

1. 双击 `dist/VoxSoloCYF/VoxSoloCYF.exe`。戴好耳机，在首页点击「开始变声」。若提示设置设备，选好麦克风和耳机再返回首页。
2. 用于 VRChat 时，首页选「虚拟麦克风」，并按需选「带监听」。在 VRChat 的麦克风设备中选择 `CABLE Output`。虚拟麦克风使用 Windows 上已安装的 VB-CABLE。
3. 「试听」可录最多 5 秒，分别播放原声和变声。默认只留在内存，重录或退出时清空。点击「保存录音」会把两份 WAV 写入 `data/recordings/`。

## 开发与构建

```powershell
.\tools\setup-rvc-smoke.ps1 -Desktop
.\.venv\Scripts\python.exe -B .\tools\fetch_rvc_assets.py --wav
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
.\.venv\Scripts\python.exe -B -m voxsolo.frontend.main --preview-ui
.\packaging\build-voxsolo.ps1 -Publish
```

外置 `ui/` 包含 QML 页面、主题和图标。`src/voxsolo/frontend/` 管理界面状态和子进程。`src/voxsolo/backend/` 独立提供设备、音频会话和 RVC 推理。`src/voxsolo/shared/` 定义控制协议、模型路径和构建身份。前端可用预览模式独立运行。后端可通过 `VoxSoloWorker.exe --root <软件目录> --list-devices` 独立枚举设备，结果保存在 `data/reports/devices.json`。

本次更新见 [首页监听、试听音量与构建整理方案](docs/首页监听、试听音量与构建整理方案.md)。双进程架构见 [界面改版与工程加固方案](docs/界面改版与工程加固方案.md) 和 [打包文档](packaging/README.md)。原始 GPU 原型的命令、样本出处及实测见 [第一步 GPU 实测](docs/第一步-GPU实测.md)。
