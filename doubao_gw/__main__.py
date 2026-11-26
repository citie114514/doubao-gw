# -*- coding: utf-8 -*-
"""python -m doubao_gw 入口。"""
import sys

from .server import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
