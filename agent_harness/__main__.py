"""Run the Agent Harness command-line interface."""

import sqlite3
import sys

from .cli import main


if __name__ == "__main__":
    try:
        main()
    except (ValueError, sqlite3.Error) as error:
        sys.exit(str(error))
