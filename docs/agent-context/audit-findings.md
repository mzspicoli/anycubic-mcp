# Audit of 2026-12-12

Checklists: Anthropic's `mcp-builder` skill and `mcp-audit` (Lifeoflunatic). The second is written for servers on a
network; rules about accounts, TLS, tokens, roles, rate limits and monitoring do not apply to a local program that
talks over standard input and output to the client that started it.

## Found and fixed

| Finding | Consequence | Fix |
|---|---|---|
| Arguments a tool does not know were dropped without a word | `plate_slice {plate: 1}` (the name is `plates`) sliced the wrong plates | Refused by every tool |
| Time of multi-colour prints read from the middle of the G-code | 21 minutes instead of 56 | The last match is the total; filament changes have their own row |
| No limits in the schemas | Negative indices were caught late or counted from the end | `ge`, `le` and descriptions on shared arguments |
| Lists said nothing about a next page | Clients could take one page for all | `next_offset` |
| No raw protocol tests | – | `tests/test_protocol.py`: bad JSON, unknown methods and tools, null, 5 MB arguments, 40 calls at once, UTF-8, shutdown |

## Checked and fine

- No secrets read beyond two values of the app's configuration; none in replies, errors or logs. No stack traces.
- XML is parsed without entities or network. ZIP members are never extracted by name.
- The slicer is started with a list of arguments, never through a shell; paths must be absolute.
- A project's post-processing script is never run or set. A file is replaced only with `overwrite`.
- Dependencies are locked in `uv.lock`. Every slicer run has a time limit and can be cancelled.

## Accepted

- The server reads and writes wherever its user can. Clients ask before a tool that writes.
- `plate_set_custom_gcode` accepts any line, as the app does. The text is in the exported file for anyone to read.
- Refusing unknown arguments uses a private attribute of the MCP SDK (`app.py`, `tool`). `tests/test_protocol.py`
  fails if an update breaks it.
- The evaluation (`evals/`) has answers checked by hand against the tools. Claude has not answered it yet: the
  `claude` command was signed out.
