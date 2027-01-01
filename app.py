#!/usr/bin/env python3
"""Friendly launcher for the local PetKit D4 web panel."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    sys.dont_write_bytecode = True
    root = Path(__file__).resolve().parent
    server_path = root / ".agents" / "skills" / "petkit-feeder" / "web" / "server.py"
    if not server_path.exists():
        print(f"找不到面板程序：{server_path}", file=sys.stderr)
        return 1
    spec = importlib.util.spec_from_file_location("petkit_feeder_web_server", server_path)
    if spec is None or spec.loader is None:
        print("无法加载面板程序。", file=sys.stderr)
        return 1
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return int(module.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
