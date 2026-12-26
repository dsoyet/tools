# /// script
# requires-python = ">=3.12"
# dependencies = ["rich"]
# ///

import sys

from rich import print


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "World"
    print(f"[bold green]Hello, {name}![/bold green]")


if __name__ == "__main__":
    main()
