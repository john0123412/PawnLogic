**[English](README.md)** | [Chinese (Simplified)](README_zh-CN.md)

# PawnLogic

A terminal AI agent for CTF competitions and authorized penetration testing. It connects to your own model endpoint, runs local commands and security tools, helps analyze challenges and targets, drives the solve and testing workflows, and drafts writeups and findings. The current public release is **0.4.9**.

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
pawn --mode pentest                          # start in pentest mode for this run
```

Common commands:

```text
/provider add            # add an OpenAI / Anthropic / Responses endpoint
/model <alias>           # switch model
/permission <strict|ctf|auto>  # set shell permission mode (default: ctf)
/mode [name|list]        # show/switch mode profile (ctf/pentest)
/mode debug|user         # switch output verbosity
/ctf init [name]       # create a challenge directory (name optional)
/ctf solved [flag]       # record a confirmed flag
/ctf writeup             # export a writeup draft
/pwnenv                  # check CTF toolchain status
/help                    # list all commands
```

## Modes

PawnLogic ships two mode profiles. A mode preset bundles the visible skill packs, the default shell permission mode, prompt guidance, and the workspace layout convention. Switching modes resets permission to the preset default (an `auto` permission never carries across a switch) and persists the choice in `~/.pawnlogic/mode.json`.

- `ctf` (default): CTF skill packs, permission default `ctf`, one directory per challenge (`/ctf init`), target authorization through `PAWNLOGIC_CTF_TARGETS`.
- `pentest`: penetration-testing skill packs, permission default `strict`, one engagement directory (`scope.md`, `targets.md`, `evidence/`, `notes.md`, `report/`), work only inside the authorized scope.

Switch with `/mode pentest` or `/mode ctf`, list presets with `/mode list`, start a single run with `pawn --mode pentest`, or set `PAWNLOGIC_MODE`. Resolution order is `--mode` > `PAWNLOGIC_MODE` > persisted choice > `ctf`. Custom presets can be added or built-ins overridden with JSON files in `~/.pawnlogic/modes/<name>.json`. Skill packs you install yourself stay available in every mode; packs you disabled with `/skills` stay disabled.

## Scope

Use PawnLogic only for CTF competitions, authorized labs, and penetration tests you are authorized to perform. It executes real commands with your user permissions and is not a security sandbox.

## Documentation

- [CHANGELOG.md](CHANGELOG.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
- [LICENSE](LICENSE)

Report issues on [GitHub Issues](https://github.com/john0123412/PawnLogic/issues).
