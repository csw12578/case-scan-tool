# 案卷扫描本地程序

把 `case-scan-pdf-organize` 技能做成 Windows 本地桌面程序：不联网、不调用大模型，只使用自造或去标识样张开发。程序尚未开工，当前只有需求与技术方案文档。

- 已确认的需求决策：[docs/decisions-local-case-scan.md](docs/decisions-local-case-scan.md)
- 待确认的技术方案：[docs/architecture.md](docs/architecture.md)
- 版本与验收记录：[docs/交付清单.md](docs/交付清单.md)

本仓库只收源码、文档、模板。真实案卷、扫描图、运行缓存、日志、打包产物和备份一律不入库（见 `.gitignore`）。本机开发用 DSH 自带的 Git；交付给同事的绿色版不依赖 DSH 或 Git。
