# VoxSoloCYF

VoxSoloCYF 是 Windows 本地变声软件，以实时对话变声为主要目标，同时提供录音文件变声。 [当前方案](docs/当前方案.md)

| 用途 | 引擎 |
| --- | --- |
| CPU 实时麦克风 | MeanVC 2（3 步），边说边出 |
| GPU 发言 | Seed-VC v1 Small（25 步，22.05k）：按住自定义发言键/组合键录音，松开后整段转换并自动送出；不是连续实时 |
| 音频文件 | NVIDIA GPU 用 Seed-VC v1 Base（50 步），CPU 用 MeanVC 2 |
| 界面 | PySide6 和 Qt Quick/QML |
| 运行 | 双击 QML 界面程序，由同目录的独立 Python 工作进程处理声音 |
| 存储 | 模型、设置、日志和导入音色均保存在软件目录 |

## 使用

双击 `dist/VoxSoloCYF/VoxSoloCYF.exe`。在首页「虚拟麦克风」卡片测试连接。可在目标应用内选择 `CABLE Output` 为录音设备，也可打开 Windows「录制」设置，将它设为默认设备和默认通信设备，供使用系统默认麦克风的应用收音。从「音色库」选择音色，再回首页开始变声。选 CPU 可边说边出。选 GPU 是整段发言：在设置里点键块后直接按发言键（可加 Ctrl/Shift/Alt/Win），按住说话，松开后等 Small 25 步转完整段再自动送出；VRChat OSC 可选，不依赖。「监听 / 不监听」控制是否从耳机播放变声后的声音。关闭窗口会收进系统托盘。托盘中的「退出」会停止采集及输出。 [VB-CABLE](https://vb-audio.com/Cable/)

从侧栏打开「音频变声」，选择本地 WAV、FLAC、OGG、MP3、M4A、AAC 或带音轨的 MP4，再选择音色并开始。变声完成后可分别在耳机中播放原声和变声。点「导出音频」可将结果保存为 WAV、FLAC 或 MP3。文件变声可以独立于虚拟麦克风使用。

从侧栏打开「音色库」，导入一段 **3～25 秒**清晰且已获授权的人声参考。导入的音色可以用于文件变声，拥有 MeanVC 2 音色特征的音色也可用于实时变声。程序附带两款有对应特征的普通话女声音色。

## 开发与构建

开发运行复用项目的 Python 3.12 环境和本地模型。前端可以用 `--preview-ui` 独立预览，用 `--smoke-ui` 验证 QML 加载。生成或更新双击版使用以下脚本。运行环境、权重来源和验证步骤详见打包文档。 [打包文档](packaging/README.md)

~~~powershell
.\packaging\build-voxsolo.ps1
.\packaging\build-voxsolo.ps1 -Publish
~~~

前端和 worker 通过本地命名管道通信。工作进程可用 `VoxSoloWorker.exe --root <软件目录> --list-devices` 枚举设备，结果写入 `data/reports/devices.json`。 [架构说明](ARCHITECTURE.md)

当前结论、实测数据与接入发布见 [当前方案](docs/当前方案.md) · [实测数据](docs/实测数据.md) · [接入与发布](docs/接入与发布.md)。
