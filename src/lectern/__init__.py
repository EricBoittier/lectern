"""Lectern: search and read texts in the terminal."""


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="lectern", description="Search and read texts in the terminal.")
    parser.add_argument("location", nargs="?", help="a URL, DOI or arXiv number to open")
    arguments = parser.parse_args()
    from lectern.app import LecternApp

    app = LecternApp(location=arguments.location)
    try:
        app.run()
    finally:
        app.forget_backdrop()
