"""Gutenberg TUI: search and read texts in the terminal."""


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="gutenberg-tui", description="Search and read texts in the terminal.")
    parser.add_argument("location", nargs="?", help="a URL, DOI or arXiv number to open")
    arguments = parser.parse_args()
    from gutenberg_tui.app import GutenbergApp

    GutenbergApp(location=arguments.location).run()
