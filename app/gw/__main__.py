"""python -m gw 入口：启动服务（含启动期厂商校验）。"""
import sys

from gw.app import main

if __name__ == "__main__":
    sys.exit(main())
