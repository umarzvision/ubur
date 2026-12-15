# -*- coding: utf-8 -*-
"""Командная строка uBur: python autocut_cli.py секвенция.xml (то же самое — python -m ubur секвенция.xml)"""
import sys

from ubur.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
