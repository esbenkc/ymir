"""PyInstaller entry of the desktop app (the window)."""
import sys

from ymir.desktop import main

if sys.argv[1:2] == ["--apply-update"] and getattr(sys, "frozen", False):
    from ymir.selfupdate import helper
    sys.exit(helper(int(sys.argv[2]), sys.argv[3], sys.argv[4]))
sys.exit(main())
