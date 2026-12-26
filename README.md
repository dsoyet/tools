# Tools

每个命令都是独立的 PEP 723 脚本。安装 [uv](https://docs.astral.sh/uv/) 后，可直接运行单个文件。首次运行时，uv 会准备该脚本所需的 Python 和依赖。

```sh
uv run whisperjav.py --help
uv run whisperjav.py translate --help
uv run youtube-transcribe.py --help
uv run zhihu-fetch.py --help
```

也可以把文件路径换成 GitHub Raw URL，无需克隆仓库。例如

```sh
uv run https://raw.githubusercontent.com/dsoyet/tools/main/zhihu-fetch.py --help
```

如需直接使用命令名，由外部环境管理入口。Windows 推荐使用 Scoop Shim，将命令映射到 `uv run <脚本绝对路径>` 并转发参数。

转写模型默认按来源缓存在 `$XDG_DATA_HOME/models`，未设置时使用 `~/.local/share/models`。`youtube-transcribe` 可通过 `--model-dir` 或 `--model-cache` 指定目录。

在 Windows 上下载 YouTube 音频时，`youtube-transcribe.py` 默认通过 yt-dlp 的 Chrome 兼容接口读取 115 浏览器的 `%LOCALAPPDATA%\115Chrome\User Data\Default`。目录不存在时默认不使用 Cookie。可用 `--cookies-from-browser edge` 或 `--cookies-from-browser "chrome:Profile 1"` 指定其他浏览器或配置，也可用 `--no-cookies` 禁用。本地文件转写不读取 Cookie。

## 手动集成测试

安装 [Task](https://taskfile.dev/) 后，在仓库根目录运行。任务会实际执行转写或抓取，可能下载模型或媒体。`test:whisper` 和 `test:sensevoice` 默认使用 `https://youtu.be/r_XacvWPXZc`。可在 `--` 后直接传选项，或将替代路径、URL 或问题 ID 放在选项前。

```sh
task test:sensevoice
task test:sensevoice -- --duration 60 --no-cookies
task test:whisper
task test:whisper -- "data/sensevoice/r_XacvWPXZc/audio.webm"
task test:whisperjav
task test:whisperjav -- --pass1-vad-threshold 0.5
task test:whisperjav -- "path/to/video.mp4" --pass2-sensitivity balanced
task test:zhihu
task test:zhihu -- --max-answers 5
task test:zhihu -- 12345678 --max-answers 2
```

结果默认写入 `data/<任务名>/`（如 `data/whisper/`），Git 忽略整个 `data/` 目录。两个转写任务的下载目录独立。要复用已有音频，可像上例一样直接传入实际文件路径，跳过 YouTube 访问。

转写时会显示依赖导入、音频解码、模型加载和推理耗时。SenseVoice 会分别报告识别模型和语音活动检测模型的实际设备。首次加载可能包含模型下载。

| 任务 | 支持的输入 | 默认参数 |
| --- | --- | --- |
| `test:whisper` | 本地音视频或 YouTube URL | large-v3，自动检测语言，需要 CUDA |
| `test:sensevoice` | 本地音视频或 YouTube URL | 中文，使用 `cuda:0`，转写全长 |
| `test:whisperjav` | 本地音视频，默认 `D:\Copy\13dsvr01923_1_8k_180_LR.mp4` | 日语双通道，按 `pass1_primary` 合并，输出 SRT |
| `test:zhihu` | 可选的问题 ID、问题或回答 URL，放在选项前 | 问题 `639562113`，最多 3 条回答，跳过评论 |

`test:whisperjav` 使用 WhisperJAV v1.10.4 的 `--ensemble`。两个通道均使用 `semantic` 场景检测和 FireRedVAD（`firered-vad`）。

- 主通道使用 Cohere Transcribe 2 FP16（`cohere-crispasr`，`cohere-transcribe-2-f16`），灵敏度为 `balanced`，VAD 阈值为 `0.45`，通过 `--pass1-word-timestamps aligner` 启用对齐。
- 副通道使用 Qwen3-ASR（`qwen`），灵敏度为 `aggressive`。

这些默认值仅适用于测试任务。首次运行可能需要下载多个模型，后续运行沿用现有缓存。

## 开发检查

在仓库根目录运行以下命令。ty 通过 uv 分别加载各脚本的环境。只检查一个工具时，可使用 `uvx ty check youtube-transcribe.py`。

```sh
uvx ruff format --check
uvx ruff check
uvx ty check
```
