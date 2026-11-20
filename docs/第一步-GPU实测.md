# 第一步 GPU 转换实测

2026-11-20 · Windows 11 x64 · RTX 4060 Laptop 8GB · Python 3.12.13 · PyTorch 2.7.1+cu118 · torchaudio 2.7.1+cu118 · FAISS CPU 1.13.0 · RVC 2.3.260718（`8f2fdbf483955f924b4c87ab34919170d0b704ed`）。

## 转换结果

14.84 秒 LibriSpeech 输入，16 kHz 单声道。输出为 40 kHz、16 位单声道 WAV。采用 p231 女声音色、RMVPE、FP16 和 250 ms 音频块，CUDA Graph 关闭。

| 运行方式 | 索引比例 | 模型加载 | 预热 | 每块耗时 p50 / p95 | PyTorch 分配峰值 | 实际索引查询 |
|---|---:|---:|---:|---:|---:|---:|
| Python | 0 | 1.37 s | 3.29 s | 112.2 / 123.8 ms | 451.3 MiB | — |
| Python | 0.3 | 1.83 s | 3.25 s | 119.7 / 134.8 ms | 451.3 MiB | 61/61 个测量块成功 |
| 打包 EXE | 0 | 1.08 s | 2.68 s | 116.6 / 132.2 ms | 451.3 MiB | — |
| 打包 EXE | 0.3 | 1.30 s | 2.74 s | 106.9 / 122.3 ms | 451.3 MiB | 61/61 个测量块成功 |

模型加载列包含 HuBERT、音色及启用时的索引。RMVPE 在预热时首次加载。块耗时含模型计算、索引、重采样、拼接和 GPU 到 CPU 的复制，设备和 VRChat 链路由第二步测量。显存列统计 PyTorch 活跃张量，CUDA 分配器预留峰值为 478.0 MiB，Windows 和其他进程另计。

p231 索引原始 `nprobe=1`，部分分区不足 8 个候选。实测将 `nprobe` 提到 16 后，每块均成功返回所需邻居。索引文件本身保留原样。

四次转换的 WAV 均通过非静音检查和写回校验，各处理了 61 块（含收尾块），均在 250 ms 的块预算内。EXE 从结果目录启动，以离线模式加载 EXE 同级的模型并完成转换。首次构建遗漏了动态导入的 `i18n.i18n`，改用显式导入后重新构建通过。

| 磁盘项目 | 本机文件大小 |
|---|---:|
| Python 3.12 解释器与标准库 | 62.5 MiB |
| `.venv` 内已装依赖 | 5.70 GiB |
| 基础模型、p231 音色及索引 | 548.8 MiB |
| **PyInstaller 文件夹，含运行库和全部测试模型** | **5.25 GiB（5.63 GB）** |

以上按文件长度统计。EXE 文件夹使用 4.65 GiB 运行库，另有约 549 MiB 模型和约 59 MiB 主程序，统计时排除了运行生成的缓存。开发环境和 EXE 文件夹是各自独立的副本，下载与构建缓存还会另占空间。

## 复现

在项目根目录运行以下 PowerShell 命令。网络不稳时，可给环境脚本传入 `-PythonIndex https://mirrors.aliyun.com/pypi/simple`。CUDA wheel 按 PyTorch 发布的 SHA-256 校验。资产固定版本和校验值位于 `tools/rvc-assets.json`。

```powershell
.\tools\setup-rvc-smoke.ps1
.\.venv\Scripts\python.exe -B .\tools\fetch_rvc_assets.py --wav
.\tools\verify-rvc-smoke.ps1

$assets = '.work/phase1/rvc/assets'
.\packaging\build-rvc-smoke.ps1 `
    -ModelPath "$assets/weights/Fp231rmvpe.pth" `
    -IndexPath "$assets/indices/added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index" `
    -AttributionPath @("$assets/licenses/RVC_UPSTREAM_NOTICE.txt", "$assets/licenses/VCTK_p231_MODEL_CARD.md", "$assets/STAGING_REPORT.json")
.\tools\verify-rvc-smoke.ps1 -Frozen
```

试听 WAV 和逐块计时 JSON 位于 `.work/phase1/results/`。冒烟测试包默认生成到 `.work/phase1/frozen/rvc-smoke/`，`-OutputRoot` 指定的是其父目录。该目录保存第一阶段的命令行测试 EXE、运行库和模型；正式软件仍位于 `dist/VoxSoloCYF/`。已有冒烟输出时可用 `-OutputRoot` 选择另一个目录，避免覆盖历史测试包。2026-11-21 起旧 `dist/rvc-smoke/` 完整迁移至上述开发目录。p231 是开发测试音色，正式内置音色仍待选定。样本语音为 Garth Comira 朗读，来自 LibriSpeech，依据 CC BY 4.0，转换输出为改编音频。[样本署名](https://librosa.org/data/audio/5703-47212-0000.txt) · [p231 模型卡](https://huggingface.co/Nekochu/RVC-VCTK_Voice-sample)

迁移前后对 4,641 个文件逐一核对 SHA-256、大小与相对路径，854 个子目录完整保留；文件总量为 5,632,467,972 字节。记录位于 `.work/phase1/rvc-smoke-migration.json`。随后从结果目录运行 `verify-rvc-smoke.ps1 -Frozen`，无索引和 0.3 索引两组均通过，新路径的 EXE 本地加载模型并输出完整 14.84 秒音频。索引组 61 个测量块检索成功，没有吞掉异常。该复核确认历史冻结包迁移后可用，没有重建 EXE；常规正式构建不包含冒烟包，也不生成 ZIP。
