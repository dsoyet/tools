# Tools

每个命令都是独立的 PEP 723 脚本。安装 [uv](https://docs.astral.sh/uv/) 后，可直接运行单个文件。首次运行时，uv 会准备该脚本所需的 Python 和依赖。

```sh
uv run hello.py
uv run info.py Alice
uv run whisperjav.py --help
uv run whisperjav.py translate --help
uv run youtube-transcribe.py --help
uv run zhihu-fetch.py --help
```

也可以把文件路径换成 GitHub Raw URL，无需克隆仓库。例如

```sh
uv run https://raw.githubusercontent.com/dsoyet/tools/main/hello.py Alice
```

如需直接使用命令名，由外部环境管理入口。Windows 推荐使用 Scoop Shim，将命令映射到 `uv run <脚本绝对路径>` 并转发参数。

转写模型默认按来源缓存在 `$XDG_DATA_HOME/models`，未设置时使用 `~/.local/share/models`。`youtube-transcribe` 可通过 `--model-dir` 或 `--model-cache` 指定目录。

## 开发检查

在仓库根目录运行以下命令。ty 通过 uv 分别加载各脚本的环境。只检查一个工具时，可使用 `uvx ty check hello.py`。

```sh
uvx ruff format --check
uvx ruff check
uvx ty check
```
