[English](README.md) | **[中文](README_zh-CN.md)**

# PawnLogic

面向 CTF 比赛与授权渗透测试的终端 AI agent。连接你自己的模型接口，在本机执行命令和安全工具，用来分析题目与目标、推进解题与测试过程，并整理 writeup 与测试发现。当前公开发布版本是 **0.4.9**。

## 安装

需要 Linux 或 WSL2，以及 Python 3.10+。

```bash
pip install pawnlogic
pawn
```

需要 CTF 工具链（pwntools、ROPgadget、ropper）时：

```bash
pip install 'pawnlogic[ctf]'
```

从源码安装：

```bash
git clone https://github.com/john0123412/PawnLogic.git
cd PawnLogic
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
pawn
```

第一次运行会进入 API 配置向导。项目不再内置任何预设 provider 或模型别名，由用户自行填写接口地址、密钥和模型，支持三种主流兼容格式：**OpenAI Chat Completions**（`/chat/completions`）、**Anthropic Messages**（`/messages`）与 **OpenAI Responses**（`/responses`）。密钥保存在 `~/.pawnlogic/.env`，不会写进项目目录。从带预设的旧版本升级、且只设置了旧的 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` 时，对应 provider 会自动迁移到 `~/.pawnlogic/custom_providers.json`。

## 使用

```bash
pawn                                  # 交互式终端界面
pawn --eval "分析当前目录里的题目文件"   # 执行一次后退出
pawn --continue                       # 继续最近的会话
pawn --mode pentest                   # 本次运行以 pentest 模式启动
```

常用命令：

```text
/provider add                  # 添加 OpenAI / Anthropic / Responses 接口
/model <alias>                 # 切换模型
/permission <strict|ctf|auto>  # 切换命令权限模式（默认 ctf）
/mode [name|list]              # 查看/切换模式预设（ctf/pentest）
/mode debug|user               # 切换输出详细程度
/ctf init [name]               # 新建题目目录（题目名可省略）
/ctf solved [flag]             # 记录已确认的 flag
/ctf writeup                   # 导出 writeup 草稿
/pwnenv                        # 检查 CTF 工具链
/help                          # 查看全部命令
```

## 模式

PawnLogic 内置两种模式预设。模式预设打包了可见的 skill 包、默认命令权限模式、提示词指引与工作区布局约定。切换模式会把权限重置为预设默认值（`auto` 权限不会跨模式保留），并把选择持久化到 `~/.pawnlogic/mode.json`。

- `ctf`（默认）：CTF skill 包，权限默认 `ctf`，每道题一个目录（`/ctf init`），目标授权走 `PAWNLOGIC_CTF_TARGETS`。
- `pentest`：渗透测试 skill 包，权限默认 `strict`，每个项目一个 engagement 目录（`scope.md`、`targets.md`、`evidence/`、`notes.md`、`report/`），只在授权范围内工作。

用 `/mode pentest` 或 `/mode ctf` 切换，`/mode list` 查看预设，`pawn --mode pentest` 单次启动，或设置 `PAWNLOGIC_MODE`。解析顺序为 `--mode` > `PAWNLOGIC_MODE` > 持久化选择 > `ctf`。可在 `~/.pawnlogic/modes/<name>.json` 新增自定义预设或覆盖内置预设。你自行安装的 skill 包在所有模式下都可用；用 `/skills` 禁用的包保持禁用。

## 说明

请只在 CTF 比赛、你有权测试的靶场，以及你获得授权的渗透测试中使用。PawnLogic 会以你的用户权限执行真实命令，不是安全沙箱。

## 文档

- [CHANGELOG.md](CHANGELOG.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
- [LICENSE](LICENSE)

问题请提交到 [GitHub Issues](https://github.com/john0123412/PawnLogic/issues)。
