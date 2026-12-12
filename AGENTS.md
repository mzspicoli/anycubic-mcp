# Guide for agents

MCP server (Python, stdio) that edits, slices and compares Anycubic Slicer Next 3MF projects through the
slicer's command line. Read [docs/agent-context/README.md](docs/agent-context/README.md) first, then
[handoff.md](docs/agent-context/handoff.md).

## Commands

```bash
uv sync                          # environment
uv run pytest -m "not slicer"    # unit tests, no slicer needed
uv run pytest                    # plus end to end over stdio with the installed slicer (about 10 s)
uvx ruff format . && uvx ruff check .
```

## Rules

- Never write to the user's project file or to the app's configuration folder. Every slicer run gets its own
  `--datadir`.
- An existing output file is replaced only with `overwrite: true`.
- Do not copy code from OrcaSlicer or its derivatives (AGPL-3.0). Work from observed behaviour.
- No Anycubic certificates, keys or profiles in the repository, and no models or G-code. Tests make their own.
- Nothing talks to a printer.
- Code, commits and documentation in English. No personal data or paths of a particular machine.
- Errors meant for the client are `ToolError`: the MCP SDK hides the text of any other exception.
- When the slicer surprises you, measure it and add it to
  [docs/slicer-behaviour.md](docs/slicer-behaviour.md).
- Publishing (GitHub, PyPI) needs the owner's explicit OK.
