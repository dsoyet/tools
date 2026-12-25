import sys

from rich import print


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "World"
    print(f"[bold green]Hello, {name}![/bold green]")
