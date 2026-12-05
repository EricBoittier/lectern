"""Claude Code and OpenCode with the lectern MCP server attached.

From the app (``assistantscreen``) the server is attached for one session
only: Claude Code gets ``--mcp-config <file>`` (the user's own MCP servers
stay, as ``--strict-mcp-config`` is not used), OpenCode a config file named
by ``OPENCODE_CONFIG``, which it merges over the user's own. What is being
read goes into a context file the server's ``current_context`` tool reads, and
into the system prompt (Claude Code) or the instructions (OpenCode).

``lectern mcp-config`` prints how to register the server for good; nothing
here ever changes the user's own Claude Code or OpenCode configuration.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from lectern import mcptools, paths

CLAUDE = "claude"
OPENCODE = "opencode"
NAMES = {CLAUDE: "Claude Code", OPENCODE: "OpenCode"}
SERVER_NAME = "lectern"
# Read-only tools Claude Code may use without asking each time in a session started from the app.
READ_TOOLS = (
    "current_context", "search_texts", "read_text", "grep_texts", "list_highlights", "list_notes", "read_note",
    "vault_search", "backlinks", "tags", "calendar", "tasks", "daily_note", "bibtex", "cite_key", "docs_search",
    "docs_read", "mail_search", "mail_read",
)
_FALLBACK_PATHS = {
    CLAUDE: ("/opt/homebrew/bin/claude", "~/.local/bin/claude", "~/.claude/local/claude", "/usr/local/bin/claude"),
    OPENCODE: ("~/.local/bin/opencode", "~/.opencode/bin/opencode", "/opt/homebrew/bin/opencode", "/usr/local/bin/opencode"),
}


def find_program(name: str) -> str | None:
    """The program's path: on PATH, else where its installers put it."""
    found = shutil.which(name)
    if found:
        return found
    for candidate in _FALLBACK_PATHS.get(name, ()):
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def server_command(writes: bool = False) -> list[str]:
    """How to start ``lectern mcp`` with this very Python."""
    return [sys.executable, "-m", "lectern", "mcp", *(["--allow-writes"] if writes else [])]


def server_environment(context_file: Path | None = None) -> dict[str, str]:
    environment = {"LECTERN_DATA": str(paths.data_dir())}
    if context_file is not None:
        environment[mcptools.CONTEXT_ENV] = str(context_file)
    return environment


def claude_config(writes: bool = False, context_file: Path | None = None) -> dict:
    """An ``--mcp-config`` file for Claude Code."""
    command, *args = server_command(writes)
    return {"mcpServers": {SERVER_NAME: {
        "type": "stdio", "command": command, "args": args, "env": server_environment(context_file),
    }}}


def opencode_config(writes: bool = False, context_file: Path | None = None, instructions: Path | None = None) -> dict:
    """A config for OpenCode (``OPENCODE_CONFIG``), merged over the user's own."""
    config: dict = {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {SERVER_NAME: {
            "type": "local", "command": server_command(writes), "environment": server_environment(context_file), "enabled": True,
        }},
    }
    if instructions is not None:
        config["instructions"] = [str(instructions)]
    return config


# -- what is being read ---------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """What the user has in front of them when they ask."""

    text_id: int | None = None
    title: str = ""
    authors: str = ""
    source: str = ""
    url: str = ""
    paragraph: int | None = None  # numbered from 1
    paragraphs_total: int | None = None
    text_note: str = ""  # the text's note file
    notebook_note: str = ""  # the note last opened in the notebook
    vault: str = ""

    def as_json(self) -> dict:
        reading = None
        if self.text_id is not None:
            reading = {
                "id": self.text_id, "title": self.title, "authors": self.authors, "source": self.source, "url": self.url,
                "paragraph_at_top_of_page": self.paragraph, "paragraphs_total": self.paragraphs_total,
                "note_file": self.text_note or None,
            }
        return {"reading": reading, "notebook_note": self.notebook_note or None, "vault": self.vault or None}

    def prompt(self) -> str:
        """Words for the system prompt or the instructions."""
        lines = [
            "You were started from lectern, the user's terminal reading desk. Its MCP server `lectern` is attached:",
            "search_texts, read_text, grep_texts, list_highlights, read_note, vault_search, calendar, tasks, docs and",
            "read-only mail. Paragraphs are numbered from 1 (¶ in the user's notes). Email can only be drafted.",
        ]
        if self.text_id is not None:
            where = f", at ¶{self.paragraph}" if self.paragraph else ""
            total = f" of {self.paragraphs_total}" if self.paragraphs_total and where else ""
            who = f" by {self.authors}" if self.authors else ""
            lines.append(
                f"The user is reading “{self.title}”{who} (lectern text id {self.text_id}){where}{total}. "
                f"“This”, “what I'm reading” and the like mean it: read it with read_text(id={self.text_id}"
                + (f", start_paragraph={self.paragraph}" if self.paragraph else "") + ")."
            )
            if self.text_note:
                lines.append(f"Their note file on it is {self.text_note} (read_note(text_id={self.text_id})).")
        if self.notebook_note:
            lines.append(f"The notebook note they are working on is {self.notebook_note} (read_note, add_to_notebook).")
        lines.append("current_context gives these details again.")
        return "\n".join(lines)


# -- a session ----------------------------------------------------------------------


@dataclass
class Session:
    """The files of one session and the command that starts it."""

    tool: str
    directory: Path  # the session's own files, removed afterwards
    command: list[str]

    def cleanup(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    return path


def prepare(
    tool: str, reading: Reading, workdir: Path | None = None, prompt: str = "", writes: bool = True, program: str | None = None,
    session: str = "", resume: bool = False,
) -> Session:
    """Write the session's files and make its command line.

    ``session`` names the program's session: Claude Code starts a new one
    under that id, or resumes it with ``resume``; OpenCode resumes it (it
    makes up the ids of new sessions itself). Raises ``FileNotFoundError``
    if the program is not installed.
    """
    if tool not in NAMES:
        raise ValueError(f"unknown assistant {tool!r}")
    program = program or find_program(tool)
    if not program:
        raise FileNotFoundError(f"{NAMES[tool]} is not installed ({tool} is not on the PATH)")
    directory = Path(tempfile.mkdtemp(prefix=f"lectern-{tool}-"))  # private to the user
    context = _write(directory / "context.json", json.dumps(reading.as_json(), ensure_ascii=False, indent=1))
    workdir = workdir if workdir is not None and workdir.is_dir() else None
    if tool == CLAUDE:
        config = _write(directory / "mcp.json", json.dumps(claude_config(writes, context), indent=1))
        # the prompt first: the options after it take several values each
        chosen = (["--resume", session] if resume else ["--session-id", session]) if session else []
        command = [
            program, *([prompt] if prompt else []), *chosen, "--mcp-config", str(config),
            "--append-system-prompt", reading.prompt(),
            "--allowedTools", ",".join(f"mcp__{SERVER_NAME}__{name}" for name in READ_TOOLS),
        ]
        if workdir is not None:
            command = ["/bin/sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", str(workdir), *command]
    else:
        instructions = _write(directory / "lectern.md", reading.prompt() + "\n")
        config = _write(directory / "opencode.json", json.dumps(opencode_config(writes, context, instructions), indent=1))
        # a private server, so that this session's config is the one it reads
        command = ["/usr/bin/env", f"OPENCODE_CONFIG={config}", program, "--standalone"]
        if session:
            command += ["--session", session]
        if prompt:
            command += ["--prompt", prompt]
        if workdir is not None:
            command.append(str(workdir))
    return Session(tool, directory, command)


# -- registering for good (printed only) --------------------------------------------


def registration(tool: str, writes: bool = False) -> str:
    """How to add the server to the user's own configuration, to copy by hand."""
    command = server_command(writes)
    environment = server_environment()
    if tool == CLAUDE:
        flags = " ".join(f"-e {shlex.quote(f'{name}={value}')}" for name, value in environment.items())
        line = f"claude mcp add --scope user {SERVER_NAME} {flags} -- {shlex.join(command)}"
        return (
            "# Claude Code: run this once (user scope: every project). Nothing has been changed.\n"
            f"{line}\n\n"
            "# or, per project, in .mcp.json:\n"
            + json.dumps(claude_config(writes), indent=2)
            + "\n"
        )
    if tool == OPENCODE:
        snippet = {"mcp": opencode_config(writes)["mcp"]}
        flags = " ".join(f"--env {shlex.quote(f'{name}={value}')}" for name, value in environment.items())
        return (
            "# OpenCode: add this to ~/.config/opencode/opencode.json (or a project's opencode.json).\n"
            "# Nothing has been changed.\n"
            + json.dumps(snippet, indent=2)
            + "\n\n# or: opencode mcp add --global "
            + f"{SERVER_NAME} {flags} -- {shlex.join(command)}\n"
        )
    raise ValueError(f"unknown assistant {tool!r}: claude or opencode")
