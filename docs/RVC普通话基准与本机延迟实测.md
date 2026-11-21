# RVC 普通话基准与本机延迟实测

Windows 11 · RTX 4060 Laptop · RVC v2 CUDA · 已有 p231 和 maobailing 音色

固定普通话基准已完成。两款音色产出的 36 份变声音频均需试听确认。原设 p231 在本机从软件送入语音到 `CABLE Output` 回采，三轮 P95 为 **567–590 ms**。真实麦克风、VRChat 对端和游戏同跑仍待测。 [变声验收方案](RVC变声效果验收与一键自动调整方案.md)

## 普通话基准

18 条真人朗读取自 Google FLEURS `cmn_hans_cn` 的官方 test 集，分为开发 12 条和复核 6 条，两组文稿互不重复，每组男女标签各半。音频取自 FluidInference 的固定版本重打包，逐条匹配官方文稿和样本数，保留原 WAV 和 SHA-256。测试时将原文件从 16 kHz 转到 48 kHz 单声道。数据集缺少可验证的稳定说话人编号，语气标签仅用于挑选文稿。弱句尾、快说和临场表达仍需真实对话样本复核。 [Google FLEURS](https://huggingface.co/datasets/google/fleurs) · [重打包数据](https://huggingface.co/datasets/FluidInference/fleurs-full) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · 本机语料清单 `.work/voice-quality/fixtures/manifest.json`

| 音色和设置 | 句组 | 原声 → 变声识别错字数 | 新增识别错字数 | 各句处理 P95 | P95 ≥ 128 ms |
| --- | --- | ---: | ---: | ---: | ---: |
| p231，音高 0，索引 0.30 | 开发 12 句 | 19 → 40 | 23 | 93.74–148.94 ms | 1 句 |
| p231，音高 0，索引 0.30 | 复核 6 句 | 11 → 20 | 10 | 94.25–107.44 ms | 0 句 |
| maobailing，音高 0，关索引 | 开发 12 句 | 19 → 39 | 22 | 103.90–139.87 ms | 2 句 |
| maobailing，音高 0，关索引 | 复核 6 句 | 11 → 23 | 12 | 112.73–118.84 ms | 0 句 |

这轮使用与实时引擎一致的 160 ms 分块，以本地音频逐块推理。128 ms 是 160 ms 块长的 80%。表内范围取各句 P95 的最小和最大值。识别错字数含替换、删除和插入。新增错误按对应文稿位置统计，原声失误恰好被修正时仍单独计入变声新增的错误。两款配置的差异尚需逐句复听，原声识别也有误差。 36 份逐句数据 `.work/voice-quality/initial-benchmark.json`

### 评估器检查

- 静音和超满幅对照均被淘汰，原声直通对照为「待试听」。技术检查以波形电平、非有限值和可靠对齐后的持续缺音为主，中文识别标记可疑位置供复听。 对照结果 `.work/voice-quality/initial-benchmark.json`
- 旧批量试听的 76 份变声输出全部得到「待试听」。音频对应同一条约 8.65 秒的录音，识别器均返回文本，由于没有固定文稿，错漏字评估为空。持续电音、咬字清晰度、源语气和音色偏好仍由同源试听评定。 旧批量评估 `.work/voice-quality/historical.json`
- 共振峰接口已做单句冒烟。p231 固定升 4 半音、索引 0.30，共振峰 `0 / −0.5 / +0.5` 三档均输出 397,440 帧。有声基频中位数依次为 `168.94 / 169.90 / 170.84 Hz`，处理 P95 为 `95.14 / 94.74 / 96.56 ms`。首轮只确认这三组可运行并保持输出长度，听感和实际适用范围待复核。 共振峰数据 `.work/voice-quality/initial-benchmark.json`

## 一键调整实测

新版的「一键调整音色」录两句话，共 13 秒。前一句用于试调，后一句用于复核。交互流程最多做 4 组初筛、2 组单变量调整、2 组复核，候选共用已加载的模型和索引。源码用公开普通话片段试调 p231，8 次评测连同加载与识别用时 51.31 秒。点击「用这份」保存设置，按模型版本、麦克风和块长复用。点击「都不合适」记录排除项。录音和试听缓存在内存。 快速试调记录 `.work/voice-quality/calibration-quick.json`

打包版使用公开普通话、250 ms 分块和离线识别，从启动到得到两份待试听候选用时 89.31 秒。其中录入 13 秒，搜索约 70 秒。以同一测试入口测早期打包版，共需 143.5 秒。两版录入长度和搜索组数不同。 新版打包校准记录 `.work/voice-quality/frozen-calibration.json`

下表保留早期完整搜索的记录。两款在库音色各用两条公开普通话作试调、另外两条作复核。块长 160 ms，使用内存版中文识别。耗时从开发脚本启动到候选生成，包含识别和模型加载。两轮之间优化了兼容参数的模型复用，耗时还受所选音色和机器负载影响。

| 音色 | 评测次数 | 总耗时 | 复核新增识别错误 | 复核单块 P95 | 待试听 |
| --- | ---: | ---: | ---: | ---: | ---: |
| p231 | 12 | 187.77 秒 | 4／3 | 114.04／124.41 ms | 2 份 |
| maobailing | 12 | 177.48 秒 | 9／8 | 100.11／115.61 ms | 2 份 |

p231 的两份候选均为升 4 半音、关闭索引，区别在于共振峰偏移。maobailing 的两份均为升 6 半音，分别使用 0.60 索引和关闭索引。复核文稿共 43 字，原声识别有 5 处错误。表内数字是每个候选在文稿上新增的错误位置数。模型筛查仍需用户接受的正例来校准。p231 的两份 5 秒公开录音示例在 `测试资源/RVC一键调整试听`。 p231 逐组数据 `.work/voice-quality/calibration-p231.json` · maobailing 逐组数据 `.work/voice-quality/calibration-maobailing.json`

当前从此前听测中电音较少的 +4、+5、+6 半音开始试调这两款音色。识别错误用于排序和提示复听，波形无效、明显缺音和计算超预算用于淘汰。已实现基频轮廓偏差和缺失有声帧检查，以及 RVC 共振峰调整。自然度、咬字、语气和音色偏好由试听确认。辅音保护和目标音域参考待单变量验证。

## 本机延迟和资源

新版固定将实时变声送入 VB-CABLE。关闭监听后以 160 ms 分块运行 10 秒，从 `CABLE Output` 回采到变声。处理 63 块，P95 为 80.06 ms，丢帧、欠载和回采溢出均为 0，停止后回采静音。Windows 当前默认录制设备和默认通信设备均为 AULA-G7。VoxSolo 的「设置 → 打开录制设备」可将使用默认设备的应用接到 `CABLE Output`。本次实测覆盖本机虚拟麦克风链路。 回采数据 `.work/voice-quality/virtual-mic-routing/report.json` · [Windows 录制和通信设备](https://support.microsoft.com/en-us/surface/audio/surface-sound-volume-and-audio-accessories)

安装后的 EXE 再跑一次相同路线。记录 64 块，计算 P95 为 97.08 ms，丢帧、欠载及回采溢出均为 0，停止后静音。 打包版回采数据 `dist/VoxSoloCYF/data/reports/live-report.json`

以 10 ms 节拍向实时会话送入带时戳的数字原声，经 p231 单音色变声和 WASAPI 写入 VB-CABLE，再从 `CABLE Output` 回采。每轮处理 150 块、约 24 秒，通过 14 处语音片段做互相关对齐。测试未运行 VRChat。 延迟测量代码 `.work/voice-quality/run-local-delay.py` · 三轮原始数据 `.work/voice-quality/local-delay.json`

| 轮次 | 回路中位数 | 回路 P95 | 单块处理 P95 | 丢弃／欠载／回采溢出 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 570.90 ms | 570.90 ms | 85.42 ms | 0／0／0 |
| 2 | 590.19 ms | 590.19 ms | 74.15 ms | 0／0／0 |
| 3 | 555.40 ms | 566.54 ms | 84.28 ms | 0／0／0 |

三轮的 PyTorch 显存峰值分配为 **449 MiB**，峰值保留为 **458 MiB**。这是当前推理进程分配器的读数。物理采集延迟、系统总显存、内存和游戏帧时间留待同跑测量。回路数字含收集音频块、引擎处理、输出缓冲和虚拟线。先前约 105 ms 测的是虚拟线传输探针。 回路报告 `.work/voice-quality/local-delay.json`

用同一条数字原声和路由给四份待试听配置各跑了 24 秒。四轮均记录到 150 块，丢弃、欠载和回采溢出均为 0。 候选回路数据 `.work/voice-quality/calibration-local-delay.json`

| 音色与编号 | 单块处理 P95 | 本机回路 P95 |
| --- | ---: | ---: |
| p231 1 | 73.88 ms | 580.65 ms |
| p231 2 | 73.10 ms | 553.21 ms |
| maobailing 1 | 73.55 ms | 580.00 ms |
| maobailing 2 | 73.97 ms | 555.27 ms |

这轮候选的本机回路仍在半秒以上，与原设三轮的波动范围接近。长时稳态和 VRChat 接收端验收待测。本地识别的模型本体约 78 MiB，Python 识别运行库实测约 28 MiB。识别只在一键调整期间使用。

## 复现

在仓库根目录运行以下命令。脚本使用本机已有模型、固定版 FLEURS 清单、sherpa-onnx 中文识别资源和独立的开发运行库。回路脚本还读取 Windows 当前的 AULA 输入和 VB-CABLE 输出设备。报告生成位置为 `.work/voice-quality/`。

```powershell
$voiceQualityPython = '.\.venv\Scripts\voxsolo-python.exe'
& $voiceQualityPython -B .\.work\voice-quality\run_baseline.py
& $voiceQualityPython -B .\.work\voice-quality\run-local-delay.py
& $voiceQualityPython -B .\tools\verify_rvc_calibration.py --voice p231 `
  --report '.work/voice-quality/calibration-p231.json'
& $voiceQualityPython -B .\tools\verify_rvc_calibration.py --voice maobailing --index-rate 0.6 `
  --report '.work/voice-quality/calibration-maobailing.json'
& $voiceQualityPython -B .\.work\voice-quality\run-local-delay.py --candidates `
  '.work/voice-quality/calibration-p231.json' '.work/voice-quality/calibration-maobailing.json'
$voiceQualitySamples = '测试资源/RVC批量试听'
$voiceQualityAsr = Get-ChildItem -LiteralPath '.work/voice-quality/sherpa' -Recurse -Filter 'sherpa-onnx-offline.exe' | Select-Object -First 1 -ExpandProperty FullName
& $voiceQualityPython -B .\tools\verify_voice_quality.py `
  --source (Join-Path $voiceQualitySamples '00-原声.wav') `
  --recognizer $voiceQualityAsr `
  --model-dir '.work/voice-quality/sherpa-onnx-paraformer-zh-small-2024-03-09' `
  --report '.work/voice-quality/historical.json' $voiceQualitySamples
```

基准使用固定的 RVC `8f2fdbf483955f924b4c87ab34919170d0b704ed`、Python 3.12.13、PyTorch／torchaudio `2.7.1+cu118`、NVIDIA 驱动 `617.42`、半精度、随机种子 `42`、1 秒前文、40 ms 拼接和 RMVPE。识别用 CPU 双线程贪心解码。报告记录模型、索引和识别器的 SHA-256，语料清单记录对应输入文稿与文件哈希。本机开发脚本和数据路径依赖现有 `.work` 资源。 配置与结果 `.work/voice-quality/initial-benchmark.json` · 基准脚本 `.work/voice-quality/run_baseline.py` · [评估入口](../tools/verify_voice_quality.py)
