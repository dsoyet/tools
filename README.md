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

## 手动集成测试

安装 [Task](https://taskfile.dev/) 后，在仓库根目录运行。将 `--` 后的示例路径、URL 或问题 ID 换成自己的输入。任务会实际执行转写或抓取，可能下载模型或媒体。

```sh
task test:whisper -- "path/to/audio file.wav"
task test:sensevoice -- "https://www.youtube.com/watch?v=VIDEO_ID" --device cpu --duration 60
task test:whisperjav -- "path/to/video.mp4" --mode fast
task test:zhihu
task test:zhihu -- --max-answers 5
task test:zhihu -- 12345678 --max-answers 2
```

可在输入后追加原工具的选项来覆盖默认值。结果默认写入 `data/<任务名>/`（如 `data/whisper/`），Git 忽略整个 `data/` 目录。

| 任务 | 支持的输入 | 默认参数 |
| --- | --- | --- |
| `test:whisper` | 本地音视频或 YouTube URL | large-v3，自动检测语言，需要 CUDA |
| `test:sensevoice` | 本地音视频或 YouTube URL | 中文，使用 `cuda:0`，转写全长 |
| `test:whisperjav` | 本地音视频 | 日语，`balanced` 模式，输出 SRT |
| `test:zhihu` | 可选的问题 ID、问题或回答 URL，放在选项前 | 问题 `639562113`，最多 3 条回答，跳过评论 |

## 开发检查

在仓库根目录运行以下命令。ty 通过 uv 分别加载各脚本的环境。只检查一个工具时，可使用 `uvx ty check youtube-transcribe.py`。

```sh
uvx ruff format --check
uvx ruff check
uvx ty check
```
