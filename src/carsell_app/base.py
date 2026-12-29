"""复用既有基础件（BDA-3、BSC-03/05/06、design.md 1.2 / 5.5）。

``carsell`` 仓库的 ``src/carsell`` 提供 ``measures.py`` / ``metrics.py`` /
``baseline.py``；本模块只做**路径发现与导入**，不复制、不重复定义等价实现，
也不在后端仓库内改动或写入前端仓库文件。

查找顺序（均非密钥、非本地业务配置）：

1. 环境变量 ``CARSELL_BASE_SRC``（镜像运行时注入为 ``/app/base``）；
2. ``/app/base``（镜像内基础件位置）；
3. 工作区同级 ``carsell/src``（本地开发 / 测试时的检出目录）。

找不到时明确报错，不静默降级为自造实现，也不回填换算系数、验收阈值。
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace


def _candidates():
    configured = os.environ.get("CARSELL_BASE_SRC")
    if configured:
        yield Path(configured)
    yield Path("/app/base")
    # src/carsell_app/base.py → 上溯 3 层为任务工作区根目录
    yield Path(__file__).resolve().parents[3] / "carsell" / "src"


def load_base():
    """返回 ``SimpleNamespace(measures, metrics, baseline)``。"""
    for root in _candidates():
        if not (root / "carsell" / "measures.py").is_file():
            continue
        path = str(root)
        if path not in sys.path:
            sys.path.insert(0, path)
        from carsell import baseline, measures, metrics  # noqa: PLC0415

        return SimpleNamespace(measures=measures, metrics=metrics, baseline=baseline)
    raise RuntimeError(
        "未找到既有基础件 carsell/src/carsell；请设置 CARSELL_BASE_SRC 指向包含 carsell 包的目录"
    )
