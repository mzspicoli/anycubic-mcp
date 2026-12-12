# Notes for coding agents

MCP server in Python (stdio) that edits and slices Anycubic Slicer Next projects through the slicer's command line.
[CONTRIBUTING.md](CONTRIBUTING.md) has the commands and the rules for changes, [docs/design.md](docs/design.md) the code
map.

- Never write to the user's project or to the app's configuration. Every slicer run gets its own `--datadir`.
- Replace an output file only with `overwrite: true`.
- Raise `ToolError` for anything the client should read. The SDK hides the text of other exceptions.
- Nothing may talk to a printer.
- Code, commits and documentation are in English, without personal data or paths of one machine.
