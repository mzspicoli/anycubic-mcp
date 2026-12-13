# Contributing

Bug reports are the most useful thing right now, above all from Windows and from printers other than the Kobra X.

## Setting up

```bash
git clone https://github.com/mzspicoli/anycubic-mcp && cd anycubic-mcp && uv sync
```

| Command | What for |
|---|---|
| `uv run pytest -m "not slicer"` | Unit tests. They use a stand-in for the slicer |
| `uv run pytest` | Everything, with the slicer installed (under a minute) |
| `uvx ruff format . && uvx ruff check .` | Formatting and lint |

To try your copy in Claude Code:

```bash
claude mcp add --scope user anycubic-mcp-dev "--" uv run --directory "$PWD" anycubic-mcp
```

## Pull requests

- A tool that changes the model needs a test that reads the effect in the G-code. `tests/test_model_e2e.py` has plenty
  to copy from.
- Keep the user's files and the app's configuration read-only.
- Don't copy code from OrcaSlicer, Bambu Studio or PrusaSlicer. Their licence (AGPL) doesn't fit this one.
- Don't commit models, G-code or Anycubic's profiles. Tests build what they need.
- Add a line to the changelog.

For a new tool or a bigger change, open an issue first.

[docs/design.md](docs/design.md) has the code map. If the slicer does something odd, measure it and add it to
[docs/slicer-behaviour.md](docs/slicer-behaviour.md). After a new slicer version, run
`uv run python scripts/measure_values.py project.3mf` to update the words each setting accepts.
