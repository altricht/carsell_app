#!/usr/bin/env python3
"""BD-03 · 可复现的 IF-01 契约生成入口（默认只校验，显式 `--out` 才写出）。

手动执行，不在页面加载、镜像启动、Jenkins 构建或 unittest 中自动执行；
不读取当前时钟、环境/凭据，不引入随机、不注册定时任务、不写 seed/自愈逻辑。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from carsell_app.contract import (  # noqa: E402
    ContractError,
    TRACE_KEYS,
    load_contract,
    validate_contract,
    validate_forecast_entry,
)
from carsell_app.forecast import (  # noqa: E402
    HORIZON,
    METHOD,
    METHOD_VERSION,
    MIN_HISTORY,
    PERIOD,
    build_forecast_entries,
    build_trace,
)

DEFAULT_SOURCE = ROOT / "data" / "carsell.sample.json"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="校验或生成 IF-01 静态数据契约（默认只校验、不写任何文件）"
    )
    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="源契约路径")
    parser.add_argument("--check", action="store_true", help="只校验（默认行为）")
    parser.add_argument("--out", default=None, help="显式写出目标路径（不得等于 --source）")
    parser.add_argument("--generated-at", default=None, help="确定性生成日期；缺省取源契约 meta.generated_at")
    parser.add_argument("--method", default=METHOD, choices=[METHOD], help="V1 唯一预测方法")
    parser.add_argument("--data-version", default=None, help="可选数据版本；缺省取源契约 meta.data_version")
    return parser.parse_args(argv)


def check(d):
    """执行全量校验并逐条复核预测条目与留痕；不写任何文件。"""
    validate_contract(d)
    for model_id, entry in d["forecasts"].items():
        ok, message = validate_forecast_entry(d, model_id, entry)
        if not ok:
            raise ContractError("%s：%s" % (model_id, message))
    for key in TRACE_KEYS:
        if not d["trace"].get(key):
            raise ContractError("trace 缺少留痕字段 " + key)
    return {
        "categories": len(d["categories"]),
        "makers": len(d["makers"]),
        "models": len(d["models"]),
        "sales": len(d["sales"]),
        "forecasts": len(d["forecasts"]),
        "measure_type": d["meta"]["measure_type"],
        "data_version": d["meta"]["data_version"],
    }


def parameters_snapshot(d):
    """参数快照只包含实际方法参数与契约口径，不含阈值或精度结论。"""
    return json.dumps(
        {
            "method": METHOD,
            "period": PERIOD,
            "horizon": HORIZON,
            "min_history": MIN_HISTORY,
            "measure_type": d["meta"]["measure_type"],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def build_output(d, args):
    """按实际方法产出 forecasts 与 trace，形状仍为 IF-01 的 7 个顶层键。"""
    meta = dict(d["meta"])
    if args.data_version is not None:
        if not args.data_version.strip():
            raise ContractError("--data-version 不得为空")
        meta["data_version"] = args.data_version
    generated_at = args.generated_at if args.generated_at is not None else meta["generated_at"]
    if not generated_at or not generated_at.strip():
        raise ContractError("generated_at 不得为空；请显式传入 --generated-at")

    out = {
        "meta": meta,
        "categories": list(d["categories"]),
        "makers": [dict(m) for m in d["makers"]],
        "models": [dict(m) for m in d["models"]],
        "sales": [dict(f) for f in d["sales"]],
        "forecasts": build_forecast_entries(d, [m["model_id"] for m in d["models"]]),
        "trace": build_trace(
            {"meta": meta}, METHOD_VERSION, parameters_snapshot({"meta": meta}), generated_at
        ),
    }
    validate_contract(out)
    return out


def main(argv=None):
    args = parse_args(argv)
    source = Path(args.source)
    try:
        d = load_contract(source)
        summary = check(d)
        if args.out is None:
            print(
                "IF-01 契约校验通过：%(categories)s 类分类、%(makers)s 个厂商、%(models)s 款车、"
                "%(sales)s 条销量事实、%(forecasts)s 个预置预测条目；"
                "口径 %(measure_type)s，数据版本 %(data_version)s；未写任何文件。" % summary
            )
            return 0
        target = Path(args.out)
        if target.resolve() == source.resolve():
            raise ContractError("--out 不得覆盖 --source；覆盖已部署/既有数据须经 diff 审核与授权")
        out = build_output(d, args)
        payload = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8")
        print("已写出 %s：%s 个预测条目，方法 %s。" % (target, len(out["forecasts"]), METHOD))
        return 0
    except (ContractError, OSError, ValueError, TypeError, KeyError) as exc:
        print("契约校验/生成失败：%s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
