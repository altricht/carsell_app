"""后端最小服务构件（BSC-01~14）与七类接口的服务侧实现（BII-01~07）。

设计依据：工作区根目录 ``design.md`` 第 2 / 3 节、``requirement.md`` 3.2/3.4/3.5/4 节。
边界纪律：

* 不新增接口类别 / 端点 / 方向，不含写向下游业务系统的端点（BIV-08、BR-16）；
* 不新增 SM-01~03 状态、不补取消分支（BO-11 / F-12 / OU-08）；
* 不回填精度阈值、换算系数、容差、性能时长、告警阈值等业务数值（A5、O4/O5）；
* 待回填 / 待判定的业务值一律 ``None`` / 文字标记，不填充占位数字或推测结论
  （BIV-11、BR-12、BAC-21）；
* 结果上下文、口径守卫、质量门禁、权限判定与版本登记各只有一个服务侧来源（2.5）。
"""

import copy
import hashlib
import json

from . import context as ctx
from .base import load_base
from .errors import ServiceError
from .permissions import audit, decide
from .store import QUALITY_RULES, Store, grain_key, now

REQUIRED_FACT_FIELDS = (
    "date", "model_sku_id", "region_code", "channel_type", "measure_type", "volume"
)

# 层级与口径沿用 requirement.md 4.1；城市层是否启用待 O7 / OU-07，不作裁定
PRODUCT_LEVELS = ("集团", "品牌", "车系", "车型款", "配置款")


class DefaultHierarchyCoordinator:
    """BSC-08 独立可替换组件；替换不得改变两条一致性契约（RK-05、OD-08）。"""

    name = "default"

    def coordinate(self, records, measure_type=None):
        """约束层顺序：非负 → 产能上限封顶 → 层级一致 → 口径隔离。

        产能上限 / 层级容差待回填时标注「不参与判定」（BIV-13、BAC-17），
        不生成任何推测数值。
        """
        return {
            "component": self.name,
            "constraints": [
                {"name": "非负", "status": "不参与判定", "reason": "结果值待回填"},
                {"name": "产能上限封顶", "status": "不参与判定", "reason": "产能上限参数待回填"},
                {"name": "层级一致", "status": "不参与判定", "reason": "层级容差参数待回填"},
                {"name": "口径隔离", "status": "已登记", "reason": "汇总前由唯一口径守卫执行"},
            ],
            "hierarchy_error": None,
            "levels": list(PRODUCT_LEVELS),
            "measure_type": measure_type,
            "record_count": len(records),
        }


class BackendService:
    """单实例服务：进程内存储 + 显式注入的基础件 / 权限配置 / 层级协调组件。"""

    def __init__(self, base=None, config=None, coordinator=None):
        self.base = base or load_base()
        self.store = Store()
        self.config = config or {}
        self.coordinator = coordinator or DefaultHierarchyCoordinator()

    # ---------------------------------------------------------------- 横切
    def _authorize(self, actor, capability, payload=None, write=False):
        """统一权限判定（信封级）；逐业务对象的隔离由 _check_object_scope 下沉。"""
        payload = payload or {}
        result = decide(
            self.config, actor, capability,
            payload.get("region_code"), payload.get("brand"),
        )
        self.store.monitor["permission_checks"] += 1
        if not result["allowed"]:
            self.store.monitor["permission_denials"] += 1
            audit(self.store.audit, actor, capability, payload.get("target", capability),
                  "denied", result["denyReason"])
            raise ServiceError(
                "权限拒绝", result["denyReason"],
                "联系管理员补齐统一权限判定来源或申请对应 capability；可在审计日志查询本次拒绝。",
            )
        if write:
            audit(self.store.audit, actor, capability, payload.get("target", capability),
                  "allowed", "统一权限判定通过")
        return result

    def _check_object_scope(self, actor, capability, payload, objects):
        """把区域 / 品牌隔离下沉到每条事实记录，而不只看请求信封（BIV-12、BAC-23）。"""
        payload = payload or {}
        for obj in objects or []:
            if not isinstance(obj, dict):
                continue
            scoped = decide(self.config, actor, capability,
                            obj.get("region_code"), obj.get("brand"))
            self.store.monitor["permission_checks"] += 1
            if not scoped["allowed"]:
                self.store.monitor["permission_denials"] += 1
                audit(self.store.audit, actor, capability,
                      payload.get("target", capability), "denied", scoped["denyReason"])
                raise ServiceError(
                    "权限拒绝", scoped["denyReason"],
                    "联系管理员补齐统一权限判定来源或申请对应 capability；可在审计日志查询本次拒绝。",
                )

    def _parameter_error(self, reason, missing_items=None):
        return ServiceError(
            "参数/口径校验拒绝", reason,
            "按既有七类接口的契约要素补齐请求字段后重试；不返回推测值。",
            missing_items,
        )

    def _measure_guard(self, records):
        """BSC-03：任何汇总 / 相加 / 导出前执行口径守卫（BIV-01、BR-01/02）。

        非对象记录由质量门禁按「完整性」隔离，不参与口径比对。
        """
        try:
            return self.base.measures.assert_same_measure(
                [item for item in records if isinstance(item, dict)])
        except self.base.measures.MeasureError as exc:
            raise self._parameter_error(f"口径守卫拒绝：{exc}") from exc

    def _request_digest(self, payload, records, exemptions):
        """幂等身份：来源 + 到达时间 + 规范化后的记录内容 + 豁免登记的内容摘要。"""
        canonical = {"source_id": payload.get("source_id"),
                     "arrived_at": payload.get("arrived_at"),
                     "records": records, "exemptions": exemptions}
        return hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False,
                                         default=str).encode("utf-8")).hexdigest()

    def _result_context(self, version_id=None):
        """BSC-12：已发布版本只有一份结果上下文对象；未发布时给空形状。"""
        if version_id and version_id in self.store.results:
            return copy.deepcopy(self.store.results[version_id])
        return ctx.empty_context(missing_items=["已发布结果版本"])

    def _injections(self, actor, payload, context, permission=None, task=None,
                    version=None, export_context=None):
        """注入点与本次授权共用同一判定结果（BIV-12、design.md 3.4 第 1 条）。"""
        if permission is None:
            permission = decide(self.config, actor, "read",
                                (payload or {}).get("region_code"), (payload or {}).get("brand"))
        return ctx.injections(context, permission, task=task, version=version,
                              export_context=export_context)

    # ------------------------------------------------- BAPI-01 / BSC-01/02/04
    def ingest(self, actor, payload=None):
        """数据源接入（入）：幂等、质量门禁、隔离区、豁免登记、SM-03 轨迹。"""
        payload = payload or {}
        self._authorize(actor, "ingest", payload, write=True)
        records = payload.get("records")
        source_id = payload.get("source_id")
        arrived_at = payload.get("arrived_at")
        exemptions = payload.get("exemptions", []) or []

        # 所有业务校验（含唯一口径守卫与逐记录权限隔离）前移到任何业务写入之前，
        # 拒绝时不得创建任务、幂等映射或监控计数（BIV-10/11、BR-17）。
        if not isinstance(records, list):
            raise self._parameter_error("records 必须是事实记录数组", ["records"])
        if not source_id or not arrived_at:
            raise self._parameter_error(
                "接入请求须带来源标识 source_id 与到达时间 arrived_at",
                [k for k in ("source_id", "arrived_at") if not payload.get(k)],
            )
        for exemption in exemptions:
            reason = exemption.get("reason") if isinstance(exemption, dict) else None
            if not reason:
                raise self._parameter_error("豁免登记必须带原因文本 reason")
        self._check_object_scope(actor, "ingest", payload, records)
        measure = self._measure_guard(records)
        digest = self._request_digest(payload, records, exemptions)

        task_key = payload.get("task_key") or f"{source_id}:{digest[:16]}"
        retry = False
        if task_key in self.store.ingestion_idempotency:
            task_id = self.store.ingestion_idempotency[task_key]
            task = self.store.ingestion_tasks[task_id]
            if task["status"] in ("failed", "retrying"):
                # 失败态的受控重跑：保留任务与轨迹，允许补齐后的内容，不产生重复事实
                task["sm03"].append("running")
                task["status"] = "running"
                task["retry_count"] = task.get("retry_count", 0) + 1
                task["request_digest"] = digest
                task["measure_type"] = measure
                self.store.monitor["retries"] += 1
                for key in [k for k in self.store.quarantine if k.startswith(task_id + ":")]:
                    del self.store.quarantine[key]
                self.store.quality_reports.pop(task_id, None)
                retry = True
            else:
                if task.get("measure_type") != measure:
                    raise self._parameter_error("口径守卫拒绝：同一幂等键的重放口径与首次请求不一致")
                if task.get("request_digest") != digest:
                    raise self._parameter_error(
                        "幂等键重放与首次请求内容不一致；相同 task_key 只能重放同一批事实")
                self.store.monitor["retries"] += 1
                return {"task": copy.deepcopy(task),
                        "quality_report": self.store.quality_reports.get(task_id),
                        "idempotent": True}
        else:
            task_id = self.store.next_id("ing")
            task = {
                "task_id": task_id,
                "source_id": source_id,
                "arrived_at": arrived_at,
                "sm03": ["scheduled", "running"],
                "status": "running",
                "idempotency_key": task_key,
                "retry_count": 0,
                "request_digest": digest,
                "measure_type": measure,
            }
            self.store.ingestion_tasks[task_id] = task
            self.store.ingestion_idempotency[task_key] = task_id
            self.store.monitor["ingestion_tasks"] += 1

        seen = set()
        accepted, quarantined = [], []
        rule_counts = {name: 0 for name in QUALITY_RULES}
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                quarantined.append({"index": index, "record": record,
                                    "issues": ["完整性: 记录不是对象"]})
                rule_counts["完整性"] += 1
                continue
            issues = []
            for field in REQUIRED_FACT_FIELDS:
                if record.get(field) in (None, ""):
                    issues.append(f"完整性: 缺少 {field}")
            key = grain_key(record)
            existing = self.store.facts.get(key)
            # 同一任务的受控重跑可覆盖自己的事实；跨任务的同主键仍是唯一性违规
            if key in seen or (existing is not None and existing.get("task_id") != task_id):
                issues.append("唯一性: 粒度主键重复")
            try:
                self.base.measures.validate_measure(record.get("measure_type"))
            except self.base.measures.MeasureError as exc:
                issues.append(f"一致性: {exc}")
            volume = record.get("volume")
            if isinstance(volume, bool) or not isinstance(volume, (int, float)) or volume < 0:
                issues.append("异常检测: volume 必须为非负数")
            # 及时性：只核对到达时间已声明，不回填 SLA 阈值（待 O3）
            if not arrived_at:
                issues.append("及时性: 到达时间未声明")
            if issues:
                quarantined.append({"index": index, "record": record, "issues": issues})
                for rule in QUALITY_RULES:
                    rule_counts[rule] += sum(1 for issue in issues if issue.startswith(rule))
                continue
            seen.add(key)
            fact = dict(record)
            fact["source_id"] = source_id
            fact["arrived_at"] = arrived_at
            fact["measure_type"] = self.base.measures.validate_measure(record["measure_type"])
            fact["task_id"] = task_id
            accepted.append(fact)

        gate_passed = bool(accepted) and not bool(quarantined)
        # 门禁未通过时整批不写入事实表（BAC-06：隔离且不进入训练 / 预测）
        if gate_passed:
            for fact in accepted:
                self.store.facts[grain_key(fact)] = fact
        for item in quarantined:
            key = f"{task_id}:{item['index']}"
            self.store.quarantine[key] = {
                "key": key, "record": item["record"], "issues": item["issues"],
                "reason": "质量门禁未通过，隔离存放且不进入训练 / 预测",
                "isolated_at": now(),
            }
        self.store.monitor["quarantined_records"] += len(quarantined)

        for exemption in exemptions:
            self.store.exemptions.append({
                "task_id": task_id, "reason": exemption["reason"],
                "record": exemption.get("record"), "registered_at": now(),
                "note": "豁免登记仅留痕，不改写门禁位置、不放行隔离数据",
            })

        report = {
            "task_id": task_id,
            "rules": rule_counts,
            "accepted": len(accepted),
            "quarantined": len(quarantined),
            "exemptions": len(self.store.exemptions),
            "gate_passed": gate_passed,
            "note": "阈值 / SLA 待 S3 回填，本节点只输出结构性规则结论",
        }
        self.store.quality_reports[task_id] = report

        data_version = None
        if gate_passed:
            task["sm03"].append("succeeded")
            task["status"] = "succeeded"
            snapshot = self.store.register_version(
                "data", actor,
                {"task_id": task_id, "source_id": source_id, "quality_report": report},
            )
            data_version = snapshot["version_id"]
            task["data_version"] = data_version
        else:
            self.store.monitor["quality_gate_failed"] += 1
            task["sm03"].extend(["failed", "retrying"])
            task["status"] = "retrying"
            task["error_category"] = "质量门禁未通过"
            task["missing_items"] = ["质量门禁结论：存在隔离记录或无可用事实"]
        return {
            "task": copy.deepcopy(task),
            "quality_report": report,
            "quarantined_keys": [k for k in self.store.quarantine if k.startswith(task_id + ":")],
            "idempotent": False,
            "retry": retry,
        }

    # --------------------------------------------- BAPI-02 / BSC-07/08/10/12
    def submit_prediction(self, actor, payload=None):
        """预测发起（出/内）：幂等键、SM-01、前置版本门禁、缺口清单、无部分写入。"""
        payload = payload or {}
        self._authorize(actor, "submit", payload, write=True)
        key = payload.get("idempotency_key")
        if not key:
            raise self._parameter_error("预测发起须带幂等键 idempotency_key", ["idempotency_key"])
        if key in self.store.prediction_idempotency:
            task_id = self.store.prediction_idempotency[key]
            return {"task": copy.deepcopy(self.store.prediction_tasks[task_id]),
                    "idempotent": True}

        measure = payload.get("measure_type")
        if measure:
            try:
                measure = self.base.measures.validate_measure(measure)
            except self.base.measures.MeasureError as exc:
                raise self._parameter_error(f"口径守卫拒绝：{exc}") from exc

        task_id = self.store.next_id("pred")
        task = {
            "task_id": task_id,
            "idempotency_key": key,
            "sm01": ["created", "queued", "running"],
            "status": "running",
            "missing_items": [],
            "measure_type": measure,
        }
        self.store.prediction_tasks[task_id] = task
        self.store.prediction_idempotency[key] = task_id
        self.store.monitor["prediction_tasks"] += 1

        gaps = []
        for kind, label in (("data", "数据版本"), ("feature", "特征版本"),
                            ("model", "模型版本"), ("param", "参数快照")):
            if not self.store.version_slots[kind]:
                gaps.append(label)
        if not self.store.quality_reports or not any(
                r["gate_passed"] for r in self.store.quality_reports.values()):
            gaps.append("质量门禁结论")
        if not measure:
            gaps.append("主口径（待回填）")
        if gaps:
            task["sm01"].append("failed")
            task["status"] = "failed"
            task["error_category"] = "前置版本缺失"
            task["missing_items"] = gaps
            self.store.monitor["prediction_failed"] += 1
            return {"task": copy.deepcopy(task), "idempotent": False}

        task["sm01"].append("validating")
        result_context = ctx.empty_context(missing_items=["已发布结果版本"])
        missing = [field for field in ctx.PUBLICATION_FIELDS
                   if result_context.get(field) is None]
        report = self.coordinator.coordinate([], measure_type=measure)
        if missing:
            # BIV-02：缺区间 / 归因 / 假设 / 一致性校验不进入 published
            task["sm01"].append("failed")
            task["status"] = "failed"
            task["error_category"] = "待回填数值不可判定"
            task["missing_items"] = missing
            task["hierarchy_report"] = report
            self.store.monitor["prediction_failed"] += 1
            return {"task": copy.deepcopy(task), "hierarchy_report": report,
                    "idempotent": False}

        # 仅在区间 / 归因 / 假设 / 一致性校验齐备时才发布；当前待回填态不可达，
        # 保留该分支作为 S8 冻结后回填真实结果的结构落点，绝不生成推测数值。
        snapshot = self.store.register_version("param", actor, {"task_id": task_id})
        result_context["version_ids"] = dict(snapshot["version_ids"])
        result_context["generated_at"] = snapshot["generated_at"]
        self.store.results[snapshot["version_id"]] = result_context
        task["sm01"].append("published")
        task["status"] = "published"
        task["result_version"] = snapshot["version_id"]
        return {"task": copy.deepcopy(task), "idempotent": False}

    # ------------------------------------------------------ BAPI-03 / BSC-12
    def get_result(self, actor, payload=None):
        """预测结果查询（出）：只读、统一权限、单一结果上下文与六注入点。"""
        payload = payload or {}
        permission = self._authorize(actor, "read", payload)
        version_id = payload.get("version_id")
        result_context = self._result_context(version_id)
        task = None
        if version_id and self.store.prediction_idempotency:
            for task_id, item in self.store.prediction_tasks.items():
                if item.get("result_version") == version_id:
                    task = {"task_id": task_id,
                            "idempotency_key": item["idempotency_key"],
                            "trajectory": list(item["sm01"])}
        version = self.store.versions.get(version_id) if version_id else None
        version_view = None
        if version:
            version_view = {"sm02": version["sm02"], "operator": version["operator"],
                            "version_ids": dict(version["version_ids"])}
        return {
            "context": result_context,
            "injections": self._injections(actor, payload, result_context,
                                          permission=permission, task=task,
                                          version=version_view),
            "hierarchy_report": self.coordinator.coordinate(
                list(self.store.facts.values()), measure_type=result_context["measure_type"]),
            "read_only": True,
        }

    # ------------------------------------------------------------ BAPI-04
    def backfill(self, actor, payload=None):
        """实际值回填（入）：按粒度主键幂等、待判定不生成推测告警、归因元数据关联。"""
        payload = payload or {}
        self._authorize(actor, "backfill", payload, write=True)
        missing = [f for f in REQUIRED_FACT_FIELDS if payload.get(f) in (None, "")]
        if missing or not payload.get("version_id"):
            raise self._parameter_error(
                "回填须带实际值、口径、粒度主键字段与关联版本",
                missing + ([] if payload.get("version_id") else ["version_id"]),
            )
        volume = payload["volume"]
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or volume < 0:
            raise self._parameter_error("实际值 volume 必须为非负数", ["volume"])
        try:
            payload["measure_type"] = self.base.measures.validate_measure(payload["measure_type"])
        except self.base.measures.MeasureError as exc:
            raise self._parameter_error(f"口径守卫拒绝：{exc}") from exc
        version_id = payload["version_id"]
        if version_id not in self.store.versions:
            raise ServiceError(
                "前置版本缺失", "关联版本不存在于四版本快照中心",
                "核对四版本快照中心后重试；不返回推测值。", ["version_id"],
            )
        key = (grain_key(payload), version_id)
        if key in self.store.backfills:
            existing = self.store.backfills[key]
            if existing["actual"] != volume or existing["measure_type"] != payload["measure_type"]:
                audit(self.store.audit, actor, "backfill", str(grain_key(payload)),
                      "conflict", "同一粒度主键与版本出现不同实际值")
                raise self._parameter_error(
                    "回填冲突：同一粒度主键与版本已有不同实际值，不静默忽略新值")
            return {"backfill": copy.deepcopy(existing), "idempotent": True}
        entry = {
            "grain_key": list(grain_key(payload)),
            "version_id": version_id,
            "actual": volume,
            "measure_type": payload["measure_type"],
            "deviation_status": ctx.PENDING_JUDGEMENT,
            "alert_level": None,
            "alert_reason": "告警阈值待回填，不生成推测性告警结论",
            "attribution": {"feature": None, "event": None, "structure": None,
                            "metadata": ctx.PENDING_FILL},
            "recorded_at": now(),
        }
        self.store.backfills[key] = entry
        self.store.monitor["backfills"] += 1
        return {"backfill": copy.deepcopy(entry), "idempotent": False}

    # ------------------------------------------------------------ BAPI-05
    def dictionary(self, actor, payload=None):
        """主数据与口径字典 API（出）：只读、标签取自 MEASURE_LABELS、换算待回填。"""
        payload = payload or {}
        self._authorize(actor, "read", payload)
        measures = self.base.measures
        return {
            "measure_types": [
                {"id": name, "label": measures.MEASURE_LABELS[name]}
                for name in sorted(measures.MEASURE_TYPES)
            ],
            "labels_source": "carsell.measures.MEASURE_LABELS",
            "dictionary_version": None,
            "conversion": {"status": ctx.PENDING_FILL, "source_measure": None,
                           "coefficient": None,
                           "note": "换算系数待 S1 双签字典 / O2 回填，本服务不内置"},
            "hierarchy_levels": {"product": list(PRODUCT_LEVELS),
                                 "city_level_enabled": None},
            "read_only": True,
        }

    # ------------------------------------------------------------ BAPI-06
    def export(self, actor, payload=None):
        """报表导出 / 订阅（出）：页面与导出物两个独立来源逐字段比对（BR-18、BAC-22）。"""
        payload = payload or {}
        permission = self._authorize(actor, "export", payload)
        # 页面侧：服务持有的唯一结果上下文；导出物侧：调用方提供的导出物上下文。
        result_context = self._result_context(payload.get("version_id"))
        supplied = payload.get("export_context")
        export_context = copy.deepcopy(supplied) if isinstance(supplied, dict) else None
        comparison = ctx.compare_contexts(result_context, export_context or {})
        if comparison["blocked"]:
            self.store.monitor["exports_blocked"] += 1
            return {
                "status": "blocked",
                "comparison": comparison,
                "export_context": export_context,
                "subscription": {"status": "blocked", "reason": comparison["reason"]},
                "note": "导出物上下文未提供或逐字段不一致：不生成导出物、不给出一致结论",
            }
        full_export_context = {field: copy.deepcopy(export_context[field])
                               for field in ctx.COMPARE_FIELDS}
        audit(self.store.audit, actor, "export", payload.get("version_id") or "export",
              "allowed", "页面与导出物逐字段一致后才交付")
        return {
            "status": "ready",
            "comparison": comparison,
            "export_context": full_export_context,
            "payload": result_context,
            "injections": self._injections(actor, payload, result_context,
                                          permission=permission,
                                          export_context=full_export_context),
            "subscription": {"status": "ready", "reason": ""},
        }

    # ------------------------------------------------------------ BAPI-07
    def integration(self, actor, payload=None):
        """下游系统集成（出）：只读消费边界，无写向下游系统的端点。"""
        payload = payload or {}
        self._authorize(actor, "read", payload)
        if payload.get("write_to_downstream"):
            raise self._parameter_error(
                "下游集成仅只读消费（REST API / 文件导出），接口清单不含写向下游系统的端点"
            )
        from .interfaces import INTERFACES  # 局部导入避免循环依赖

        return {
            "direction": "出（只读）",
            "consumers": ["产销协同", "供应链", "BI"],
            "channels": ["REST API", "文件导出"],
            "read_only_boundary": "接口清单中不得存在写向下游业务系统的端点（BIV-08、BR-16、AC-24）",
            "interfaces": copy.deepcopy(INTERFACES),
        }

    # ------------------------------------- BSC-05/06 内部构件（不新增端点）
    def register_feature(self, actor, payload=None):
        """特征注册表：元数据缺失的特征不进入实验（BIV-03、BAC-09）。"""
        payload = payload or {}
        self._authorize(actor, "operate", payload, write=True)
        required = ("name", "definition", "source", "lag", "available_from")
        missing = [f for f in required if payload.get(f) in (None, "")]
        if missing:
            raise self._parameter_error("特征元数据须含定义 / 来源 / 滞后阶数 / 可用起点", missing)
        entry = {f: payload[f] for f in required}
        entry.update({"whitelisted": False, "drift_status": ctx.PENDING_JUDGEMENT,
                      "registered_at": now(), "feature_version": None})
        self.store.features[payload["name"]] = entry
        snapshot = self.store.register_version("feature", actor, {"features": list(self.store.features)})
        for item in self.store.features.values():
            item["feature_version"] = snapshot["version_id"]
        audit(self.store.audit, actor, "register_feature", payload["name"], "registered")
        return {"feature": copy.deepcopy(entry), "feature_version": snapshot["version_id"]}

    def rolling_origin_report(self, actor, payload=None):
        """滚动原点回测：复用 baseline.rolling_origin_splits 与 metrics（不内置阈值）。"""
        payload = payload or {}
        self._authorize(actor, "read", payload)
        series = payload.get("series")
        min_train, horizon = payload.get("min_train"), payload.get("horizon")
        if not isinstance(series, list) or not isinstance(min_train, int) or not isinstance(horizon, int):
            raise self._parameter_error("回测请求须带 series / min_train / horizon")
        splits = list(self.base.baseline.rolling_origin_splits(series, min_train, horizon))
        metrics = {}
        forecast = payload.get("forecast")
        if isinstance(forecast, list):
            actual = [s for _, test in splits for s in test]
            if len(forecast) == len(actual):
                metrics["wape"] = self.base.metrics.wape(actual, forecast)
                metrics["mae"] = self.base.metrics.mae(actual, forecast)
                metrics["bias"] = self.base.metrics.bias(actual, forecast)
        return {
            "split_count": len(splits),
            "splits": [{"train_length": len(train), "test_length": len(test)}
                       for train, test in splits],
            "metrics": metrics,
            "thresholds": ctx.PENDING_FILL,
            "note": "切分只用截止点之前历史；分层分周期结论与基线提升率待 O4 / S7 回填",
        }

    # ------------------------------------- BSC-09/10 内部构件（不新增端点）
    def create_scenario(self, actor, payload=None):
        """情景为已发布基准的派生快照；不污染基准（BIV-14、BAC-18）。"""
        payload = payload or {}
        self._authorize(actor, "operate", payload, write=True)
        baseline_id = payload.get("baseline_version_id")
        if baseline_id not in self.store.results:
            raise ServiceError(
                "前置版本缺失", "情景须从已发布基准版本派生；当前无已发布结果版本",
                "先在 S8 冻结后完成预测发布，再发起情景派生。", ["已发布基准版本"],
            )
        baseline = self.store.results[baseline_id]
        digest = hashlib.sha256(
            json.dumps(baseline, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        scenario_id = self.store.next_id("scn")
        entry = {
            "scenario_id": scenario_id,
            "name": payload.get("name"),
            "baseline_version_id": baseline_id,
            "result_hash": digest,
            "params": payload.get("params") or {},
            "per_level_diff": ctx.PENDING_FILL,
            "created_at": now(),
        }
        self.store.scenarios[scenario_id] = entry
        snapshot = self.store.register_version("param", actor, {"scenario_id": scenario_id})
        entry["snapshot_version"] = snapshot["version_id"]
        audit(self.store.audit, actor, "create_scenario", scenario_id, "derived")
        return {"scenario": copy.deepcopy(entry),
                "baseline_unmodified": self.store.results[baseline_id] == baseline}

    def compare_scenarios(self, actor, payload=None):
        """≥2 情景对比；逐层级差异待回填，不生成推测数值。"""
        payload = payload or {}
        self._authorize(actor, "read", payload)
        ids = payload.get("scenario_ids") or []
        items = [self.store.scenarios[i] for i in ids if i in self.store.scenarios]
        return {"count": len(items), "scenarios": copy.deepcopy(items),
                "per_level_diff": ctx.PENDING_FILL,
                "same_baseline": len({i["baseline_version_id"] for i in items}) == 1 if items else False}

    def freeze_version(self, actor, payload=None):
        """SM-02 draft → published → frozen；冻结后不可编辑 / 覆盖写。"""
        payload = payload or {}
        self._authorize(actor, "operate", payload, write=True)
        version = self.store.versions.get(payload.get("version_id"))
        if not version:
            raise ServiceError("前置版本缺失", "版本不存在", "核对四版本快照中心后重试",
                               ["version_id"])
        if version["sm02"] == "frozen":
            raise ServiceError("参数/口径校验拒绝", "冻结后不可编辑 / 不可覆盖写",
                               "以新建版本引用历史快照实现回滚。")
        for state in ("published", "frozen"):
            if state not in version["trajectory"]:
                version["trajectory"].append(state)
        version["sm02"] = "frozen"
        audit(self.store.audit, actor, "freeze_version", version["version_id"], "frozen")
        return {"version": copy.deepcopy(version)}

    def rollback_version(self, actor, payload=None):
        """回滚以「新建版本引用历史快照」实现，不改写历史（BR-08、AD-3）。"""
        payload = payload or {}
        self._authorize(actor, "operate", payload, write=True)
        version = self.store.versions.get(payload.get("version_id"))
        if not version:
            raise ServiceError("前置版本缺失", "历史版本不存在", "核对版本快照中心后重试",
                               ["version_id"])
        snapshot = self.store.register_version(
            version["kind"], actor,
            {"rollback_from": version["version_id"], "snapshot": copy.deepcopy(version)},
        )
        version["sm02"] = "superseded"
        version["trajectory"].append("superseded")
        audit(self.store.audit, actor, "rollback_version", snapshot["version_id"], "created",
              f"引用历史快照 {version['version_id']}")
        return {"new_version_id": snapshot["version_id"],
                "referenced_version_id": version["version_id"]}

    def replay(self, actor, payload=None):
        """重放按快照比对；四版本缺失标记「不可复现」（BIV-06、BAC-11）。"""
        payload = payload or {}
        self._authorize(actor, "read", payload)
        version = self.store.versions.get(payload.get("version_id"))
        if not version:
            return {"reproducible": False, "reason": "不可复现：未找到版本快照"}
        missing = [kind for kind, vid in version["version_ids"].items() if not vid]
        comparisons = {kind: (vid in self.store.versions) for kind, vid in version["version_ids"].items()}
        return {
            "reproducible": not missing and all(comparisons.values()),
            "reason": "不可复现：四版本快照缺失" if missing else "",
            "version_comparison": comparisons,
            "metric_comparison": ctx.PENDING_FILL,
            "level_comparison": ctx.PENDING_FILL,
        }

    # ------------------------------------- BSC-14 内部构件（不新增端点）
    def observability(self, actor, payload=None):
        """监控项 / 配置版本与生效时间留痕；量化告警阈值待 O4 / O5 回填。"""
        payload = payload or {}
        self._authorize(actor, "read", payload)
        return {
            "monitor": dict(self.store.monitor),
            "monitor_items": ["采集任务状态与失败率", "质量规则结果与豁免", "特征漂移",
                              "模型精度与分层指标", "接口耗时与失败率", "层级一致性误差",
                              "任务重试与断点续传", "越权拒绝记录"],
            "config": {"version": None, "effective_at": None,
                       "items": sorted(self.store.config_items),
                       "status": ctx.PENDING_FILL},
            "alert_thresholds": None,
            "audit_entries": len(self.store.audit),
        }
