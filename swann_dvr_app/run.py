#!/usr/bin/env python3
"""Convenience launcher for Swann DVR Studio."""

import sys
from swann_dvr.app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
