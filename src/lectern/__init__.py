"""Lectern: search and read texts in the terminal."""


def main() -> None:
    import argparse
    import sys

    if sys.argv[1:2] in (["mcp"], ["mcp-config"]):  # the MCP server for Claude Code and OpenCode
        from lectern import mcpserver

        raise SystemExit(mcpserver.cli(sys.argv[1:]))
    parser = argparse.ArgumentParser(
        prog="lectern", description="Search and read texts in the terminal.",
        epilog="lectern mcp serves your texts and notes to Claude Code and OpenCode; lectern mcp-config prints how to register it.",
    )
    parser.add_argument("location", nargs="?", help="a URL, DOI or arXiv number to open")
    arguments = parser.parse_args()
    from lectern.app import LecternApp

    app = LecternApp(location=arguments.location)
    try:
        app.run()
    finally:
        app.forget_backdrop()
