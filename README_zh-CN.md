[English](README.md) | **[中文](README_zh-CN.md)**

# PawnLogic

面向 CTF 比赛的终端 AI agent。连接你自己的模型接口，在本机执行命令和 CTF 工具，用来分析题目、推进解题过程，并整理 writeup。当前公开发布版本是 **0.4.9**。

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
```

常用命令：

```text
/provider add                  # 添加 OpenAI / Anthropic / Responses 接口
/model <alias>                 # 切换模型
/permission <strict|ctf|auto>  # 切换命令权限模式（默认 ctf）
/ctf init [name]               # 新建题目目录（题目名可省略）
/ctf solved [flag]             # 记录已确认的 flag
/ctf writeup                   # 导出 writeup 草稿
/pwnenv                        # 检查 CTF 工具链
/help                          # 查看全部命令
```

## 说明

请只在 CTF 比赛，以及你有权测试的靶场或题目环境中使用。PawnLogic 会以你的用户权限执行真实命令，不是安全沙箱。

## 文档

- [CHANGELOG.md](CHANGELOG.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
- [LICENSE](LICENSE)

问题请提交到 [GitHub Issues](https://github.com/john0123412/PawnLogic/issues)。
