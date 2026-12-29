# carsell_app · 车辆销售预测软件后端最小实现

后端交付段仓库 `carsell_app`（`https://github.com/altricht/carsell_app.git`）。
依据工作区根目录 `requirement.md` 与 `design.md` 实现**后端服务、数据与 API** 领域的最小可运行载体。

> **实现层载体声明**：仅用 Python 标准库（`http.server` + 进程内字典），零第三方依赖；
> 这是最小实现载体选择，**不构成对 BIV-09 / AD-1 / OD-01「技术中立」的关闭**，语言、框架、
> Web 服务器、数据库、调度器与部署编排仍待 S3 数据规模结论与 S8 评审确定。
> 所有业务数值（精度阈值、换算系数、容差、性能时长、告警阈值、SLA）一律「待回填 / 待判定」，
> 不生成占位数字、模拟进度或推测性告警结论；**不声明任何评审、验证、部署或验收结论**。

## 目录结构

```
src/carsell_app/
  base.py          复用 carsell 仓库既有 measures/metrics/baseline 基础件（只做路径发现，不复制实现）
  errors.py        既有六类错误类别：原因 + 下一步，不编造错误码（OD-04 待关闭）
  context.py       单一结果上下文对象、逐字段一致性核对、六注入点供给形状
  permissions.py   统一权限判定（区域/品牌隔离）与全链审计
  store.py         粒度主键、幂等、隔离区、四版本快照、监控计数的进程内载体
  service.py       BSC-01~14 构件与 BAPI-01~07 服务侧行为、SM-01~03、门禁、约束层
  interfaces.py    七类既有接口清单与单入口分派（不新增端点/方向、无下游回写）
  server.py        HTTP 入口（CONTAINER_PORT，默认 8080）
tests/             后端 unittest（仅 Python 标准库）
```

## 快速开始

```sh
# 在 carsell_app 检出目录内执行
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m carsell_app.server   # 监听 CONTAINER_PORT（默认 8080）
```

* 基础件发现顺序：`CARSELL_BASE_SRC`（镜像内 `/app/base`）→ `/app/base` → 工作区同级 `carsell/src`。
* 可选运行时配置：`CARSELL_PERMISSION_CONFIG`（JSON，权限维度与 capability 标识）、
  `HOST`、`CONTAINER_PORT`。镜像内不写入任何密钥、令牌、kubeconfig 或本地业务配置。
* 请求头 `X-Carsell-Actor` 仅传调用方标识（非令牌）；权限矩阵待 OD-02 / OU-04 关闭，
  未配置时一律按「权限判定结果待回填」拒绝写操作。

## 接口边界（BAPI-01~07，方向不变、不新增端点）

单一既有入口 `POST /`，请求体 `{"interface": "BAPI-03", "payload": {...}}`；
`GET /` 只返回服务级只读清单。清单见 `src/carsell_app/interfaces.py`：

| 接口 | 方向 | 服务方法 | 服务侧构件 |
|---|---|---|---|
| BAPI-01 数据源接入 | 入 | `ingest` | BSC-01/02/03/04 |
| BAPI-02 预测发起 | 出 / 内 | `submit_prediction` | BSC-03/07/08/10/12 |
| BAPI-03 预测结果查询 | 出 | `get_result` | BSC-08/10/12/13 |
| BAPI-04 实际值回填 | 入 | `backfill` | BSC-11/13 |
| BAPI-05 主数据与口径字典 | 出 | `dictionary` | BSC-03/13 |
| BAPI-06 报表导出 / 订阅 | 出 | `export` | BSC-12/13/14 |
| BAPI-07 下游系统集成 | 出（只读） | `integration` | BSC-12/13 |

`register_feature` / `rolling_origin_report` / `create_scenario` / `compare_scenarios` /
`freeze_version` / `rollback_version` / `replay` / `observability` 为**内部构件方法**
（BSC-05/06/09/10/14），不新增 HTTP 端点。

## 不变式落点（摘要）

* 口径守卫唯一来源：`carsell.measures.assert_same_measure` / `validate_measure`，跨口径混加拒绝；
  换算系数未回填，字典 API 输出 `待回填`。
* 质量门禁：五类结构性规则结论 + 隔离区 + 豁免原因文本；门禁未通过不登记数据版本、
  不进入训练 / 预测（BIV-10）。
* 幂等：采集按粒度主键与 `task_key`、预测按 `idempotency_key`、回填按粒度主键 + 关联版本。
* 状态机：SM-01 `created → queued → running → validating → published`（异常 `failed`）、
  SM-02 `draft → published → frozen → superseded`、SM-03 `scheduled → running → succeeded`
  （异常 `failed → retrying`）；不新增状态、不补取消分支（BO-11 / F-12 / OU-08）。
* 发布门禁：区间 / 归因 / 假设 / 一致性校验任一缺失即 `failed` 并返回缺口清单，
  结果库不产生部分写入；当前待回填态下服务**不产出任何预测数值**。
* 单一结果上下文：字段形状与 `carsell/web/src/js/data.js` 的 `EMPTY_CONTEXT` 及六个注入点对齐；
  未提供时业务值为 `null`；导出 / 订阅逐字段比对，不一致阻断并列出字段清单。
* 四版本快照中心：数据 / 特征 / 模型 / 参数版本 + 种子 + 操作人 + 生成时间 + 假设说明；
  冻结后不可覆盖写，回滚以新版本引用历史快照，缺失标记「不可复现」。
* 统一权限与审计：`permissions.decide` 唯一判定来源，越权拒绝并写审计；前端显隐不是判定来源。
* 层级协调组件可替换（`DefaultHierarchyCoordinator`）；约束层参数未回填时标注「不参与判定」。

## 边界

不修改 `carsell` 前端仓库任何文件；不新增 FR / 接口类别 / 端点 / SM 状态 / 下游回写入口；
不回填业务数值；不关闭 O / AD / OD / OU / BO / F；不锁定技术栈。
BAC-01~28 的用例执行与证据归档仍按 `design.md` 第 5 节由后续验证节点完成。
