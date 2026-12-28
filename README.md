**[English](README.md)** | [Chinese (Simplified)](README_zh-CN.md)

# PawnLogic

A terminal AI agent for CTF competitions. It connects to your own model endpoint, runs local commands and CTF tools, helps analyze challenges, drives the solve workflow, and drafts writeups. The current public release is **0.4.9**.

## Install

Requires Linux or WSL2 and Python 3.10+.

```bash
pip install pawnlogic
pawn
```

With CTF tool dependencies (pwntools, ROPgadget, ropper):

```bash
pip install 'pawnlogic[ctf]'
```

From source:

```bash
git clone https://github.com/john0123412/PawnLogic.git
cd PawnLogic
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
pawn
```

First run opens provider setup. No preset providers or model aliases are bundled — enter your own endpoint using any of the three mainstream API formats: **OpenAI Chat Completions** (`/chat/completions`), **Anthropic Messages** (`/messages`), or **OpenAI Responses** (`/responses`). Keys are stored in `~/.pawnlogic/.env`, outside the repository. Upgrading from a preset-based release with only a legacy `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` set migrates that provider into `~/.pawnlogic/custom_providers.json` automatically.

## Usage

```bash
pawn                                         # interactive terminal UI
pawn --eval "Inspect the challenge files"    # single-shot run
pawn --continue                              # resume the latest session
```

Common commands:

```text
/provider add            # add an OpenAI / Anthropic / Responses endpoint
/model <alias>           # switch model
/permission <strict|ctf|auto>  # set shell permission mode (default: ctf)
/ctf init [name]       # create a challenge directory (name optional)
/ctf solved [flag]       # record a confirmed flag
/ctf writeup             # export a writeup draft
/pwnenv                  # check CTF toolchain status
/help                    # list all commands
```

## Scope

Use PawnLogic only for CTF competitions and authorized labs or challenge environments. It executes real commands with your user permissions and is not a security sandbox.

## Documentation

- [CHANGELOG.md](CHANGELOG.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
- [LICENSE](LICENSE)

Report issues on [GitHub Issues](https://github.com/john0123412/PawnLogic/issues).
