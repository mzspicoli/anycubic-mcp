"""Ask Claude the evaluation questions with this server as its only tools, and compare the answers.

    uv run python evals/run.py [--model sonnet]

Needs the `claude` command, signed in, and Anycubic Slicer Next. Each question is a conversation of its own."""

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

HERE = Path(__file__).parent


def ask(question: str, project: Path, config: Path, model: str, folder: Path) -> tuple[str, int, float]:
    prompt = (
        f"The Anycubic Slicer Next project is {project}. Use the tools to find the answer. Do not export or save "
        f"anything.\n\n{question}\n\nEnd with a last line holding only the answer, after 'ANSWER: '."
    )
    command = ["claude", "-p", "--model", model, "--output-format", "json", "--strict-mcp-config"]
    command += [
        "--mcp-config",
        str(config),
        "--tools",
        "",
        "--allowedTools",
        "mcp__slicer",
        "--max-turns",
        "30",
    ]
    command += ["--setting-sources", "", "--no-session-persistence"]
    done = subprocess.run(
        command, input=prompt, capture_output=True, text=True, cwd=folder, timeout=900, check=False
    )
    try:
        reply = json.loads(done.stdout)
    except ValueError:
        return f"(no reply: {(done.stderr or done.stdout)[-300:]})", 0, 0.0
    text = str(reply.get("result") or reply.get("subtype"))
    answer = text.rsplit("ANSWER:", 1)[-1].strip().strip("`*. ")
    return answer, reply.get("num_turns", 0), reply.get("total_cost_usd", 0.0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="sonnet")
    model = parser.parse_args().model
    pairs = [
        (p.findtext("question"), p.findtext("answer"))
        for p in ElementTree.parse(HERE / "evaluation.xml").getroot().findall("qa_pair")
    ]
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name).resolve()
        subprocess.run([sys.executable, str(HERE / "make_project.py"), name], check=True)
        config = folder / "mcp.json"
        server = {"command": sys.executable, "args": ["-m", "anycubic_3mf_mcp"]}
        config.write_text(json.dumps({"mcpServers": {"slicer": server}}))
        with ThreadPoolExecutor(3) as pool:
            project = folder / "workshop.3mf"
            replies = list(pool.map(lambda p: ask(p[0], project, config, model, folder), pairs))
    right = 0
    for (question, expected), (answer, turns, cost) in zip(pairs, replies, strict=True):
        good = expected.lower() == answer.lower()
        right += good
        print(
            f"{'ok  ' if good else 'MISS'} {turns:2} turns ${cost:.3f}  {question[:70]}\n      {expected!r} <- {answer!r}"
        )
    print(f"{right} of {len(pairs)}")
    return 0 if right == len(pairs) else 1


if __name__ == "__main__":
    sys.exit(main())
