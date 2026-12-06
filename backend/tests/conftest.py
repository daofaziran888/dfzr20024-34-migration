"""pytest 会话级隔离：所有测试使用独立的临时 SQLite，避免本地运行残留数据
或多次测试会话互相污染种子数据。

必须在任何 ``app.*`` 模块导入 ``app.store``（模块级创建 Store 单例）之前
设置 ``WORKBENCH_DB``；conftest 在测试模块收集前加载，因此这里设置即可。
若运行者已显式指定 ``WORKBENCH_DB``（例如做重启验证），则尊重该设置。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

if not os.environ.get("WORKBENCH_DB"):
    _tmp_dir = Path(tempfile.mkdtemp(prefix="workbench-pytest-"))
    os.environ["WORKBENCH_DB"] = str(_tmp_dir / "workbench.sqlite3")
