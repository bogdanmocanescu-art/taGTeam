#!/usr/bin/env python3
"""Stop hook and detached typer for automatic /clear + continue (Linux X11 + xdotool). See autotype.py."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from autotype import main

if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
