# Decisions

## 2026-12-12: wrap the command line instead of porting OrcaSlicer's server

OrcaSlicer's server is tied to the window of OrcaSlicer 2.5+. Anycubic's public source (2.3.1.0, last commit in
February 2026) does not match the installed app (2.0.0.3 in its own numbering). A port would mean building and
maintaining a fork.

## 2026-12-12: Python, official MCP SDK 2.x, numpy, lxml

The prototypes are Python and the work is files, XML and subprocesses. SDK 2.x is current: 1.x code
(`FastMCP`) does not run on it. numpy reads meshes of millions of triangles in seconds. lxml keeps namespace
declarations when rewriting the 3MF, which the standard library drops.

## 2026-12-12: one open project, edited as a copy

Same model as OrcaSlicer's tools, so the same names and habits work. The user's file is copied on open. Slices
run on snapshots, so edits during a slice are safe and mark it stale. Unchanged ZIP members are copied without
recompressing them, which matters with 400 MB of mesh XML.

## 2026-12-12: refuse post-processing scripts

A project can name programs for the slicer to run after slicing. A downloaded 3MF must not run code through an
agent, so such projects are not sliced and `post_process` cannot be set.

## 2026-12-12: name `anycubic-mcp`

The owner's choice, in place of the first name, `anycubic-3mf-mcp`. On this date it was free on PyPI and npm.
Two GitHub repositories have the same name ([0xnolanyu](https://github.com/0xnolanyu/anycubic-mcp),
[arcane-D7](https://github.com/arcane-D7/anycubic-mcp)), so the description has to tell them apart.
`anycubic-slicer-mcp` is taken on PyPI.

## 2026-12-12: Manifold for cutting, joining and simplifying

[manifold3d](https://github.com/elalish/manifold) (Apache-2.0) gives closed results from closed meshes, has wheels
for every platform and needs only numpy. It is the one dependency added for the modelling tools.

## 2026-12-12: pictures drawn here

A window capture needs the app open and the screen recording permission of macOS, and shows whatever the window
shows. Drawing with numpy works without either, for any layer, and can be tested. Clients with computer use can
photograph the app's window themselves.

## 2026-12-12: what was taken from the mcp-builder and mcp-audit skills, and what was not

Taken: arguments a tool does not know are refused, limits in the schemas, `idempotentHint`, `next_offset` in lists,
raw protocol tests, ten evaluation questions. Not taken: a service prefix in tool names (they follow OrcaSlicer's on
purpose, and clients add the server's name) and replies in Markdown (one JSON form is enough). Findings:
[agent-context/audit-findings.md](agent-context/audit-findings.md).

## Open: licence

Proposed: MIT, as in the neighbouring projects. Nothing was copied from OrcaSlicer (AGPL-3.0) or from the
projects below; the server runs the slicer as a separate program and ships none of its files or profiles. Until
the owner decides, there is no licence, and nobody else may use the code.

# Neighbouring projects

Looked at on 2026-12-12.

| Project | What it does | Overlap |
|---|---|---|
| [pri-te-sh/anycubic-slicer-mcp](https://github.com/pri-te-sh/anycubic-slicer-mcp) (MIT, on PyPI, 1.4.1) | Slices model files with presets and overrides, previews, calibration, diagnosis, project planning, LAN and cloud printing, clicks in the window. Windows and macOS, tested on a Kobra X | **Large** for STL files: slicing, presets, statistics, comparison of variants |
| [EmreTekir/anycubic-slicer-mcp](https://github.com/EmreTekir/anycubic-slicer-mcp) (MIT) | Slices model files, previews, saves presets. Can slice a 3MF with its own settings, but not change them. Windows | Medium |
| [0xnolanyu/anycubic-mcp](https://github.com/0xnolanyu/anycubic-mcp) (MIT) | Anycubic cloud: upload, start, camera, queue | None |
| [arcane-D7/anycubic-mcp](https://github.com/arcane-D7/anycubic-mcp) (MIT) | 119 tools for slicer, LAN, cloud and CAD. Node, Windows | Some |

What this project adds: it edits an existing 3MF **project** and keeps the rest of it (the first one slices a
3MF with presets in place of the project's settings), object overrides, edits to the scene, jobs for slices of
minutes, a retry after a crash, checks for what the slicer ignores in silence, and repeats for its random
variation. What the first one has and this one lacks: printing, calibration and Windows testing.
