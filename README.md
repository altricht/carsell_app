# carsell_app · 汽车销量报告与预测的数据侧（分支 A）

纯标准库、离线、只读的 IF-01 静态数据契约实现。Q-B1（是否服务化）未关闭，
本仓库**不提供 HTTP 服务、端点、鉴权、数据库、迁移、seed 或凭据**；前端继续
按已审核的静态文件契约消费数据。

## 目录

| 路径 | 作用 |
|---|---|
| `src/carsell_app/measures.py` / `baseline.py` / `metrics.py` | 与 `carsell` 基础件同形的口径隔离、基线方法与 7 个评估口径（逐字镜像，不内置阈值或换算系数） |
| `src/carsell_app/contract.py` | BD-01：契约加载、全量校验、12 点校验、等距月度序列、候选车派生 |
| `src/carsell_app/forecast.py` | BD-02：`seasonal_naive(period=12)` 的 12 点产出、三态降级、留痕构造 |
| `tools/build_contract.py` | BD-03：默认只校验；显式 `--out` 才写出，且不得覆盖 `--source` |
| `data/carsell.sample.json` | IF-01 契约实例（与 `carsell/web/data/carsell.sample.json` 逐字一致，样例数据 · 非真实市场统计） |
| `tests/` | 并入 `unittest discover` 的新增用例 |

## 命令

```sh
python3 -m unittest discover -s tests -v
python3 tools/build_contract.py --check                     # 默认行为，不写文件
python3 tools/build_contract.py --out /tmp/contract.json \
    --generated-at 2026-12-30 --method seasonal_naive       # 显式写出
```

`--out` 的写出是确定性的（相同 `--source` / `--generated-at` / `--method` 字节一致），
不读取系统时钟或环境变量。生成器不在页面加载、镜像启动或流水线中自动执行。

数据口径、厂商清单、数据来源、方法与精度阈值仍属待确认项（Q-B2/B3/B6/B10 等）；
样例中的厂商、车型、销量与预测点为显式标注的演示数值，不是真实市场统计。
