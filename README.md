# carsell_app · 汽车销量预测系统后端最小实现

后端预测服务 / 数据底座：DRD 9 的 7 类契约类别的服务端承载、D-01~D-07 对象域、
S-01~S-10 能力域、7 类状态机、四版本锁定、配置三元组与治理横切。

> 本仓库**只承载后端代码**；前端预测看板在 `carsell`，产品/需求/设计/评审/实现/测试/交付
> 文档留在任务工作区根目录。技术选型（BO-1/O8）、存储物理设计与 DDL、API 物理字段名/错误码/
> 分页/版本化路由/协议、部署拓扑、鉴权与加密实现、幂等键与并发策略、导出格式与订阅通道
> 均为**待确认**，本实现不把它们写成已定接口或已核实参数。

## 起步载体（BD-A2 可选建议，不是选型定稿）

Python 3 标准库，无第三方依赖、无构建管线、无外部服务。领域组件经 `backend.Backend`
显式指针注入；存储与数据源适配器、层级协调组件、建模层均可整体替换，替换范围限于
B0 物理契约映射与 B4 适配器实现，B1~B3 领域语义与 B5 横切契约不变。

## 分层与组件落位

| 层 | 目录 | 逻辑组件 |
|---|---|---|
| B0 契约与语义入口 | `contracts/` | BM-01 `dispatch.py`、BM-02 `normalize.py`、BM-03 `errors.py` |
| B1 应用服务 | `services/` | BM-05 `forecast.py`、BM-06 `scenario.py`、BM-07 `deviation.py`、BM-08 `version.py`、BM-09 `export.py`、BM-10 `master_config.py` |
| B2 特征与模型 | `features/`、`models/` | BM-11 `registry.py`、BM-12 `training_backtest.py`、BM-13 `reconcile_constraints.py` |
| B3 接入与调度 | `ingest/` | BM-14 `adapters_schedule.py`、BM-15 `quality_gate.py` |
| B4 存储与对象域 | `store/` | BM-16 `domains.py` + 可替换 `adapters.py` |
| B5 治理与验证支持 | `governance/`、`fixtures_checks/`、`tests/` | BM-04 `authz_audit.py`、BM-17 `observability.py`、BM-18 夹具/检查/走查清单 |

`backend.py` 是装配入口（等价于设计中的 `newStore` 显式注入），`backend.Backend.request()`
是 B0 唯一的语义动作分派入口（`{action, params}` 语义信封的进程内对应物）。

## 契约边界（重要）

- `request()` / `dispatch()` 是**进程内机制分派**，响应带 `mode: mechanism-dispatch`；
  `transport_status()` 在物理端点未配置时显式返回「契约未配置」，不伪造契约响应。
  物理字段名、错误码取值、分页、版本化路由、协议与联调环境待 BO-4/O16/DO-2 关闭后
  只改 `contracts/` 三处即可。
- 7 类契约类别与 28 个语义动作转录自 `carsell/web/contract/client.js` 已登记的观察值；
  `ACTION_CAPABILITIES` 是服务端能力落点，不是新增跨仓库接口。
- 入向 / 非前端类别（数据源接入、实际值回填、下游只读消费）经 `Backend.ingest()` /
  `backfill()` / `downstream()` 能力级入口承载；V1.0 不回写业务系统。
- 四要素（口径标识、点预测与 P10/P50/P90、假设说明、版本标识）为一个完整性单元；
  结果查询、导出、下游只读消费共用 `contracts/normalize.py` 的完整性校验。

## 待确认数值的占位策略

- 默认配置项只有语义键，值为 `None`、来源为 `None`、状态「未回填」；
  未回填时返回「数值判定未启用」，不产生达标/不达标或超阈值结论。
- 换算规则未双签不可启用、无内置系数；及时性 SLA、容差、告警阈值、重试/超时/并发界、
  导出格式与订阅通道均为待确认，不写入配置、代码、响应或导出。
- 指标（WAPE/MAPE/RMSE/MAE/Bias/Pinball Loss/区间覆盖率/层级一致性误差/基线提升率）
  只计算数值；四类车型分层报告与冷启动单独结论为结构性必做项，报告无阈值结论。
- 演示夹具在 `fixtures_checks/demo_fixture.py`，需 `create_backend(fixture_enabled=True)`
  显式开启，标注来源与版本，仅作机制走查，不作验收证据。

## 项目自身命令（从本仓库根目录执行）

```bash
python3 -m unittest discover -s tests -v   # 机制检查夹具（标准库 unittest）
python3 -m compileall -q backend.py contracts services features models ingest store governance fixtures_checks tests
```

无需安装依赖、无构建步骤、不启动服务、不连接外部数据源。

## 最小走查示例

```python
from backend import create_backend
from fixtures_checks.demo_fixture import install_fixture

b = create_backend()
f = install_fixture(b)                 # 标注来源与版本的机制夹具
actor = f["actor"]
r = b.request("forecast.start", {
    "measure_type": "retail", "level": "车型款", "horizon": "3m",
    "region": "大区-样例", "brand": "品牌-样例", "assumptions": "机制夹具假设说明",
}, actor)
task_id = r["data"]["task_id"]
b.forecast.run(task_id, actor, {"attempts": [{"version_key": "result:walkthrough-1"}]})
print(b.request("results.query", {"task_id": task_id}, actor)["data"]["status"])
```

其余待人工/联调走查项见 `fixtures_checks/walkthrough.md`。
