# 案卷扫描本地程序

把 `case-scan-pdf-organize` 技能做成 Windows 本地离线桌面程序：不联网、不调用云端或本地大模型，只使用 Windows 自带 OCR/PDF 和传统规则。仅用自造或去标识化样张开发、测试和演示。

## 使用与交付

- 面向使用者的步骤与安全边界：[使用说明](docs/使用说明.txt)
- 离线边界、绿色包结构与第三方许可：[版本与离线说明](docs/离线发布说明.txt)
- 本地 Git 标签、已实现功能和对应验收方式：[交付清单](docs/交付清单.md)

## 维护所需的事实

- 需求决策 D1–D16：[决策记录](docs/decisions-local-case-scan.md)；技术选型与模块分工：[技术方案](docs/architecture.md)。实现如与技术方案初稿有出入，以交付清单记明的已验证能力为准。
- 源码在 `src/case_scan/`；入口 `scripts/launcher.py`；构建脚本 `scripts/build_green.ps1`；自造样张生成器 `tests/make_synthetic.py`；用户可见流程的合成验收 `tests/smoke_ui.py`。
- 维护机运行 `tests/run-tests.cmd`：它只生成和使用 `_work/`、临时目录中的假数据，不接触真实案卷。界面冒烟会真实打开桌面窗口并操作扫描、人工核对、隔离还原/清空；需要本机有可用的 Python+Pillow 和 Windows 中文 OCR。运行期间不要同时操作该测试窗口。
- 构建用 Python 3.12 及依赖为开发机独立环境，运行绿色版不需要安装它们，也不需要 DSH、Git 或外网。`dist/` 是给同事拷贝的最终绿色目录与压缩包。

仓库只收源码、文档、模板与测试。真实案卷、扫描图、运行缓存、日志、打包产物和备份一律不入库（见 `.gitignore`）。不自动上传 GitHub、不自动推送。提交前运行自检/测试，`提交快照.cmd` 保存本地快照并移动 `latest-good`；`回滚.cmd` 由用户确认后回滚。
