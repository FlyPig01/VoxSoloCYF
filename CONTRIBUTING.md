# 贡献与本地验证

本项目当前针对 Windows x64 开发，Python 版本为 3.12。实时推理需要 NVIDIA GPU、兼容的 CUDA PyTorch 运行库和本地 RVC 资源。Python 源码在 `src/` 下，运行源码入口前需设置 `PYTHONPATH`。

## 准备开发环境

在仓库根目录使用 PowerShell。需预先安装 `uv` 和 Git，并保持网络可访问。脚本会准备 Python 3.12、固定版本的 RVC 源码及推理环境；`-Desktop` 会额外安装桌面实时音频依赖。

```powershell
.\tools\setup-rvc-smoke.ps1 -Desktop
.\.venv\Scripts\python.exe -B .\tools\fetch_rvc_assets.py --wav
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
```

仓库内锁文件位于 `locks/`。修改依赖时同步更新相应锁文件，并确认 Windows x64 / Python 3.12 环境可安装。完整软件构建使用现有 `.venv`、固定版本的 RVC 源码和模型资源，构建脚本本身不会安装依赖或下载资源。

## 常用检查

使用单独的 CI 检查环境，避免修改 GPU 推理环境中的依赖版本：

```powershell
uv venv .venv-ci --python 3.12
uv pip install --python .venv-ci\Scripts\python.exe -r locks\ci-win-x64-py312.txt
$python = '.venv-ci\Scripts\python.exe'
$ruff = '.venv-ci\Scripts\ruff.exe'
```

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
$env:QT_QPA_PLATFORM = 'offscreen'
& $python -B -m unittest discover -s tests -v
& $python -B packaging\test_release_bundle.py
& $ruff check src tests packaging
& $python -B tools\check_qml_lint.py --baseline ui\qmllint-baseline.json --report .work\qmllint-report.json
& $python -B -m voxsolo.frontend.main --smoke-ui --screenshot .work/ci-preview.png
git diff --check
```

开发预览可直接加载 QML 并使用模拟数据，不会启动声音 worker：

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
.\.venv\Scripts\python.exe -B -m voxsolo.frontend.main --preview-ui
```

Windows CI 会执行上述自动检查。QML 检查固定在 PySide6 6.11.1，并按文件与告警类别/数量比较审阅基线。Ruff 规则在 `pyproject.toml` 中维护，当前启用错误语法、明显错误和未使用导入相关检查。

## 真实设备验证

真实音频验证需要 Windows WASAPI 设备。VRChat 输出回路需要单独安装 VB-CABLE。确认环境和模型后，可按 `README.md` 运行真实软件，并用 `tools/verify_voxsolo_live.py` 采集实时会话诊断。原始 RVC GPU 冒烟测试工具位于 `tools/`，其临时源码、资源和输出位于被忽略的 `.work/`，不属于产品 `dist/`。

至少在提交前运行与改动范围对应的单元测试、Ruff 和离屏 QML smoke。音频设备、GPU 转换、VB-CABLE 回路和 VRChat 运行表现不能由 CI 自动验证，应在目标 Windows 机器单独测试并记录实际结果。

## 代码边界

- QML 页面放在 `ui/pages/`，通用视觉控件和主题分别放在 `ui/components/`、`ui/theme/`。
- QML 可见属性和操作通过 `StudioBridge` 暴露。设备、设置、会话和推理行为分别维护在前端设置/传输模块、`backend/audio/`、`backend/session/`、`backend/engines/` 中。
- 前后端控制消息使用 `src/voxsolo/shared/protocol.py` 的带版本 JSON 协议。不要通过该管道传输 PCM 或 GPU 张量。
- 文件路径应通过软件根目录或 `shared/paths.py` 解析，避免依赖当前工作目录。
- 新增文案应复用已有翻译机制；用户可见错误应提供可理解且可执行的说明。
- 不要提交 `.venv/`、`.work/`、`build/`、`dist/`、模型权重、索引、录音或本机日志。这些路径和模型文件类型已加入 `.gitignore`。

## 构建软件目录

确认 `.venv`、RVC checkout 和模型资源已准备后，在仓库根目录运行：

```powershell
.\packaging\build-voxsolo.ps1
```

该命令构建并验证双 EXE 软件目录，默认不发布到已安装目录，也不生成 ZIP。构建、校验、发布和回滚选项见 `packaging/README.md`。更改 QML 导入模块、worker 依赖、模型路径或协议时，应一并检查对应的 PyInstaller spec、发行清单和发布事务测试。
