"""允许在源码模式下用 python -m case_scan 启动桌面界面。"""

from .ui import main


if __name__ == "__main__":
    raise SystemExit(main())
