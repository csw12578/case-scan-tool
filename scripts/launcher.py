"""PyInstaller 的入口薄壳；真正的程序在 case_scan 包里。"""

from case_scan.ui import main


if __name__ == "__main__":
    raise SystemExit(main())
