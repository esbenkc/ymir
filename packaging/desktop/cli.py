"""PyInstaller entry of the `ymir` command line that ships inside the desktop app (the agents call it)."""
import sys

from ymir.cli import main

sys.exit(main())
