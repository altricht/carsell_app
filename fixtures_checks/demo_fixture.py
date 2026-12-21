"""标注来源与版本的机制演示夹具（BM-18、DR-7、AC-BG-08）。

结构样例，非真实业务数据；仅用于机制走查与自动检查夹具，不作为验收证据，
也不伪装成物理契约响应。夹具中的数值是样例事实量级，不是阈值、容差、
换算系数、SLA 或任何「待调研确认」参数的回填结论。
"""

from __future__ import annotations

from contracts.dispatch import SEMANTIC_ACTIONS
from governance.authz_audit import Actor

FIXTURE_SOURCE = "机制夹具（结构样例，非真实业务数据、非验收证据）"
FIXTURE_VERSION = "fixture-v1"

CAPABILITY_TOKENS = ("data-ingest", "actuals-backfill", "downstream-integration", "export.request")

SAMPLE_FACTS = [
    {
        "period": "2026-01",
        "variant_id": "fixture-variant-1",
        "region": "大区-样例",
        "region_level": "大区",
        "channel_type": "经销",
        "measure_type": "retail",
        "data_version": "fixture-data-v1",
        "etl_time": "2026-02-01T00:00:00+00:00",
        "volume": 12,
        "capacity_limit": 100,
    },
    {
        "period": "2026-02",
        "variant_id": "fixture-variant-1",
        "region": "大区-样例",
        "region_level": "大区",
        "channel_type": "经销",
        "measure_type": "retail",
        "data_version": "fixture-data-v1",
        "etl_time": "2026-03-01T00:00:00+00:00",
        "volume": 14,
        "capacity_limit": 100,
    },
]


def describe_fixture() -> dict:
    return {
        "source": FIXTURE_SOURCE,
        "version": FIXTURE_VERSION,
        "mode": "demo-fixture",
        "label": "演示夹具（结构样例，非真实业务数据，不用于验收）",
        "sample_facts": [dict(row) for row in SAMPLE_FACTS],
        "note": "样例事实量级不是阈值/容差/系数/SLA；须显式开启且不用于判定达标",
    }


def fixture_actor() -> Actor:
    """显式声明权限与数据范围的机制夹具操作人；不代表任何已定角色（BO-10）。"""
    return Actor(
        name="fixture-operator",
        permissions=frozenset(set(SEMANTIC_ACTIONS) | set(CAPABILITY_TOKENS)),
        regions=frozenset({"大区-样例"}),
        brands=frozenset({"品牌-样例"}),
        sensitive=True,
    )


def fixture_clock(lines: list[str] | None = None):
    """可注入的可控时钟（用于豁免过期与审计时间走查）。"""
    values = iter(lines or ["2026-03-10T00:00:00+00:00"] * 64)
    sentinel = (lines or ["2026-03-10T00:00:00+00:00"])[-1]

    def clock() -> str:
        try:
            return next(values)
        except StopIteration:
            return sentinel

    return clock


def install_fixture(backend) -> dict:
    """在给定后端实例上装配标注来源与版本的机制夹具（不写任何未确认参数）。

    返回可直接用于后续走查的标识；调用方仍须显式执行预测/回填等动作。
    """
    actor = fixture_actor()
    backend.master.put_variant(
        {
            "group": "集团-样例",
            "brand": "品牌-样例",
            "series": "车系-样例",
            "variant_id": "fixture-variant-1",
            "config_id": "配置款-样例",
            "version": "fixture-master-v1",
            "effective_from": "2026-01-01T00:00:00+00:00",
            "lifecycle_stage": "在售",
            "powertrain": "纯电",
            "price_band": "A",
        },
        actor,
    )
    backend.features.register(
        {
            "feature_id": "fixture-feature-1",
            "definition": "样例特征定义（机制走查用）",
            "source": FIXTURE_SOURCE,
            "lag": 1,
            "available_start": "2026-01-01T00:00:00+00:00",
            "version": "fixture-feature-v1",
            "data_arrival_lag": "已声明",
            "event_publish_time": "已声明",
        },
        actor,
    )
    backend.training.submit(
        {
            "experiment_id": "fixture-experiment-1",
            "model_id": "fixture-model-1",
            "version": "fixture-model-v1",
            "parameters": {"route": "baseline"},
            "seed": "fixture-seed",
            "versions": {"data": "fixture-data-v1", "feature": "fixture-feature-v1"},
            "available_start": "2026-01-01T00:00:00+00:00",
            "data_arrival_lag": "已声明",
            "event_publish_time": "已声明",
        },
        actor,
    )
    backend.request("model.approve", {"model_id": "fixture-model-1"}, actor)
    backend.configure_source(
        "fixture-source-1",
        {
            "kind": "records",
            "measure_type": "retail",
            "data_version": "fixture-data-v1",
            "records": [dict(row) for row in SAMPLE_FACTS],
        },
        actor,
    )
    ingest = backend.ingest({"source_id": "fixture-source-1", "batch_id": "fixture-batch-1", "mode": "full"}, actor)
    return {
        "source": FIXTURE_SOURCE,
        "version": FIXTURE_VERSION,
        "actor": actor,
        "ingest": ingest,
        "variant_id": "fixture-variant-1",
        "data_version": "fixture-data-v1",
        "feature_version": "fixture-feature-v1",
        "model_version": "fixture-model-v1",
        "note": "夹具仅装配机制对象；未回填任何阈值/容差/系数/SLA",
    }
