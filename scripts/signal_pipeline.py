#!/usr/bin/env python3
"""跨平台入口：转发到已归档的金融信号管线。"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


TARGET = Path(__file__).resolve().parents[1] / "src" / "financial" / "signal_pipeline.py"
SPEC = spec_from_file_location("archived_financial_signal_pipeline", TARGET)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"无法加载归档模块：{TARGET}")
MODULE = module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


if __name__ == "__main__":
    MODULE.main()
