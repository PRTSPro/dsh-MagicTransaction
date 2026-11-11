"""`python -m strategy` 入口（双接口：默认人读，--json 走 envelope schema=1）。"""
import sys

from .cli import main

sys.exit(main())
