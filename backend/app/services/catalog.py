"""编目扩展领域服务。

在通用模块骨架之上实现“馆藏编号文本引用 -> 稳定古籍记录引用”的迁移契约：

* 旧客户端只提交 ``古籍编号`` 文本时照常建档，并返回可读的兼容回执；
* 新客户端提交稳定古籍引用（book_id / book:// 引用）时当场核对古籍身份；
* 存量条目通过 :class:`CatalogMigrationService` 迁移实物引用并取得迁移回执；
* 原编号、分类号、主题词、确认历史始终保留、可回查；
* 同一确认申请的同一行项（幂等键 / 申请号+行项号）不得重复建档。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.catalog_migration import (
    CONTRACT_COMPAT,
    CONTRACT_STABLE,
    STATUS_LABELS,
    migration_service,
    normalize_context,
)
from app.store import store


class CatalogService(BaseModuleService):
    MODULE = "catalog"
    ENTITY = "编目条目"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["古籍编号", "分类号", "主题词", "摘要", "编目员", "编目日期", "审核人"]
    REQUIRED_FIELDS = ["分类号", "主题词"]
    # 古籍编号不再是新契约下的硬性文本字段：稳定引用核对通过即可定位古籍。
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交编目条目": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    #: 迁移相关动作（走迁移服务的独立事务，不经过通用动作事务）。
    MIGRATION_ACTIONS = {
        "迁移实物引用": "migrate",
        "迁移引用": "migrate",
        "引用迁移": "migrate",
        "编目引用迁移": "migrate",
        "迁移古籍引用": "migrate",
        "迁移稳定引用": "migrate",
        "迁移编目引用": "migrate",
        "核对古籍身份": "verify",
        "核验古籍身份": "verify",
        "核对稳定引用": "verify",
        "核对引用身份": "verify",
        "核验引用": "verify",
        "核对映射": "verify",
        "核实映射": "verify",
        "馆员核对": "verify",
        "按迁移回执确认": "receipt_confirm",
        "按回执确认编目": "receipt_confirm",
        "按回执审核": "receipt_confirm",
        "按迁移回执审核": "receipt_confirm",
        "回执确认": "receipt_confirm",
    }

    # ------------------------------------------------------------------
    # 登记：兼容旧契约 + 校验新稳定引用 + 幂等去重
    # ------------------------------------------------------------------
    def create_entry(self, values: dict[str, Any], payload: Any = None) -> tuple[dict[str, Any] | None, list[str]]:
        ctx = normalize_context(payload)
        if isinstance(values, dict):
            ctx.update({k: v for k, v in values.items() if v not in (None, "")})
        with store.edit(self.MODULE):
            return self._create_catalog_entry(values or {}, ctx)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 兼容基类/其他调用方的两参用法。
        return self._create_catalog_entry(values, normalize_context(values))

    def _create_catalog_entry(
        self, values: dict[str, Any], ctx: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[str]]:
        classification = str(values.get("分类号") or "").strip()
        subjects = str(values.get("主题词") or "").strip()
        missing = [
            field for field in ("分类号", "主题词")
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        # 幂等：同一确认申请的同一行项 / 同一提交单号只能生成一条编目记录。
        idem_key = str(
            ctx.get("idempotency_key")
            or values.get("idempotency_key")
            or values.get("提交单号")
            or values.get("request_id")
            or ""
        ).strip()
        app_no = str(
            ctx.get("confirmation_application_no")
            or ctx.get("application_no")
            or values.get("确认申请号")
            or values.get("confirmation_application_no")
            or ""
        ).strip()
        item_no = ctx.get("item_no") or values.get("item_no") or values.get("条目序号")
        duplicate = self._find_duplicate(idem_key=idem_key, app_no=app_no, item_no=item_no)
        if duplicate is not None:
            duplicate["idempotent_replay"] = True
            return duplicate, []

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        # 标准列表字段原样落库（旧客户端的“古籍编号”文本始终保留）。
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})

        stable_citation, identity_errors = migration_service.check_stable_submission(values, ctx)
        if identity_errors:
            return None, identity_errors

        old_no = str(values.get("古籍编号") or "").strip()
        if stable_citation is not None:
            # 新客户端稳定引用路径：身份已核对，附 v2 引用；编号文本仅作来源留痕。
            entry["古籍编号"] = old_no or stable_citation.get("current_collection_no") or stable_citation["stable_ref"]
            entry["原馆藏编号"] = old_no or stable_citation.get("current_collection_no") or ""
            entry["original_collection_no"] = entry["原馆藏编号"]
            entry["citation_contract"] = CONTRACT_STABLE
            entry["citation_status"] = "verified"
            entry["citation_status_label"] = STATUS_LABELS["verified"]
            entry["citation"] = stable_citation
            entry["stable_book_id"] = stable_citation["book_id"]
            entry["stable_ref"] = stable_citation["stable_ref"]
            entry["citation_verification"] = {
                "ok": True,
                "book_id": stable_citation["book_id"],
                "stable_ref": stable_citation["stable_ref"],
                "basis": stable_citation["verification_basis"],
                "verified_at": stable_citation["verified_at"],
            }
        else:
            # 旧客户端文本契约：原样保存旧编号，签发可读兼容回执，等待迁移。
            entry["citation_contract"] = "catalog-citation/v1-text"
            entry["citation_status"] = "legacy"
            entry["citation_status_label"] = STATUS_LABELS["legacy"]
            entry["原馆藏编号"] = old_no
            entry["original_collection_no"] = old_no
            compat_no = f"CCR-{entry['id']:04d}"
            entry["compatibility_receipt"] = {
                "receipt_no": compat_no,
                "回执编号": compat_no,
                "receipt_type": "catalog_citation_compatibility",
                "类型": "旧登记窗兼容回执",
                "contract": CONTRACT_COMPAT,
                "compatible": True,
                "catalog_id": entry["id"],
                "original_collection_no": old_no,
                "原馆藏编号": old_no,
                "classification": classification,
                "issued_at": _now(),
                "message": (
                    f"旧版登记窗提交的馆藏编号 {old_no or '（空）'} 已按旧引用契约受理，"
                    f"兼容回执 {compat_no} 已生成；原编号、分类号 {classification} 与主题词均原样保存，"
                    "编目员打开条目迁移实物引用后即可定位稳定古籍记录。"
                ),
            }

        if app_no:
            entry["confirmation_application_no"] = app_no
            entry["确认申请号"] = app_no
        if item_no not in (None, ""):
            entry["confirmation_item_no"] = item_no
        if idem_key:
            entry["idempotency_key"] = idem_key
        entry["source_client"] = str(
            ctx.get("client") or ctx.get("source_client") or values.get("client") or "catalog-workbench"
        )
        entry["review_history"] = [
            {
                "type": "create",
                "action": "登记编目条目",
                "at": _now(),
                "operator": str(ctx.get("operator") or values.get("编目员") or ""),
                "note": "新契约稳定引用核对通过" if stable_citation else "旧契约馆藏编号文本受理",
            }
        ]
        entry["confirmation_history"] = list(entry["review_history"])
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _find_duplicate(
        self, *, idem_key: str, app_no: str, item_no: Any
    ) -> dict[str, Any] | None:
        rows = store.rows(self.MODULE)
        if idem_key:
            for row in rows:
                if str(row.get("idempotency_key") or row.get("提交单号") or "") == idem_key:
                    return row
        if app_no and item_no not in (None, ""):
            for row in rows:
                if (
                    str(row.get("confirmation_application_no") or row.get("确认申请号") or "") == app_no
                    and str(row.get("confirmation_item_no") or "") == str(item_no)
                ):
                    return row
        return None

    def creation_message(self, entry: dict[str, Any]) -> str:
        if entry.get("idempotent_replay"):
            return (
                f"同一确认申请/提交单号已生成编目条目 {entry['id']}，按幂等约定返回原记录，未重复建档"
            )
        compat = entry.get("compatibility_receipt")
        if compat:
            return f"{self.ENTITY}已登记；{compat['message']}"
        verification = entry.get("citation_verification")
        if verification:
            return (
                f"{self.ENTITY}已登记；稳定古籍引用 {verification['stable_ref']} "
                f"（古籍记录 #{verification['book_id']}）身份已核对通过"
            )
        return f"{self.ENTITY}已登记"

    # ------------------------------------------------------------------
    # 动作：迁移类动作独立事务；审核动作保留历史
    # ------------------------------------------------------------------
    def run_action(self, entry_id: int, action: str, payload: Any = None) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        kind = self.MIGRATION_ACTIONS.get(action)
        if kind == "migrate":
            ctx = self._action_context(payload)
            entry, message, _receipt = migration_service.migrate_entry(entry_id, ctx)
            return entry, message
        if kind == "verify":
            ctx = self._action_context(payload)
            entry, message, _receipt = migration_service.verify_entry(entry_id, ctx)
            return entry, message
        if kind == "receipt_confirm":
            return self._confirm_by_receipt(entry_id, payload)
        # 常规状态流转（提交确认 / 提交编目条目 / 撤回记录）。
        with store.edit(self.MODULE):
            return self._run_review_action(entry_id, action, payload)

    def _action_context(self, payload: Any) -> dict[str, Any]:
        ctx = normalize_context(payload)
        if isinstance(payload, dict):
            ctx.update({k: v for k, v in payload.items() if v not in (None, "")})
        return ctx

    def _run_review_action(
        self, entry_id: int, action: str, payload: Any = None
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        operator = self._operator_from(payload)
        remark = self._remark_from(payload)
        from_status = entry.get("status")
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        history = entry.setdefault("review_history", [])
        history.append(
            {
                "type": "review",
                "action": action,
                "from_status": from_status,
                "to_status": target,
                "operator": operator,
                "at": _now(),
                "note": remark,
            }
        )
        confirm_history = entry.setdefault("confirmation_history", [])
        confirm_history.append(
            {
                "type": "status_change",
                "action": action,
                "from": from_status,
                "to": target,
                "at": _now(),
                "operator": operator,
                "note": remark,
            }
        )
        if action == "提交编目条目" and target == "已确认":
            entry["审核人"] = operator or entry.get("审核人") or "主任编目师"
            mig = entry.get("migration") or {}
            if entry.get("citation_status") == "verified" and mig.get("receipt_no"):
                entry["审核依据回执"] = mig["receipt_no"]
                entry["confirmed_book_id"] = entry.get("stable_book_id")
                message = (
                    f"{self.ENTITY}已{action}；已按编目引用迁移回执 {mig['receipt_no']} "
                    f"确认实际古籍记录 {entry.get('stable_ref') or entry.get('stable_book_id')}"
                )
            elif entry.get("citation_status") in ("pending_verification", "conflict", "unresolved"):
                reason = entry.get("identity_pending_reason") or "古籍身份映射尚未核实"
                message = (
                    f"{self.ENTITY}已{action}（常规审核完成）；注意：稳定古籍身份尚未可靠绑定（{reason}），"
                    "迁移待核实事项仍保留，不得据此自动改绑古籍"
                )
            else:
                message = f"{self.ENTITY}已{action}"
        else:
            message = f"{self.ENTITY}已{action}"
        return entry, message

    def _confirm_by_receipt(self, entry_id: int, payload: Any) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        mig = entry.get("migration") or {}
        receipt = mig.get("receipt") or migration_service.get_receipt(mig.get("receipt_no") or "")
        if not receipt or receipt.get("verification_status") != "verified":
            return (
                None,
                "该条目尚无已核实的编目引用迁移回执，不能按回执确认实际古籍；"
                "请先完成实物引用迁移并核对身份，或走常规「提交编目条目」审核",
            )
        with store.edit(self.MODULE):
            target = store.find(self.MODULE, entry_id)
            target["status"] = "已确认"
            target["pending"] = False
            target["abnormal"] = False
            target["审核人"] = self._operator_from(payload) or target.get("审核人") or "主任编目师"
            target["审核依据回执"] = receipt["receipt_no"]
            target["confirmed_book_id"] = (receipt.get("resolved_book") or {}).get("book_id") or target.get("stable_book_id")
            target.setdefault("review_history", []).append(
                {
                    "type": "receipt_confirm",
                    "action": "按迁移回执确认",
                    "from_status": target.get("status"),
                    "to_status": "已确认",
                    "operator": self._operator_from(payload),
                    "at": _now(),
                    "note": f"依据回执 {receipt['receipt_no']} 确认实际古籍",
                }
            )
            target.setdefault("confirmation_history", []).append(
                {
                    "type": "receipt_confirm",
                    "receipt_no": receipt["receipt_no"],
                    "book_id": target.get("confirmed_book_id"),
                    "at": _now(),
                    "operator": self._operator_from(payload),
                }
            )
        updated = store.find(self.MODULE, entry_id)
        return updated, (
            f"编目条目 {entry_id} 已按编目引用迁移回执 {receipt['receipt_no']} "
            f"确认实际古籍 {target.get('stable_ref') or target.get('stable_book_id')}，审核完成"
        )

    @staticmethod
    def _operator_from(payload: Any) -> str:
        if payload is None:
            return ""
        value = getattr(payload, "operator", None)
        if value:
            return str(value)
        if isinstance(payload, dict):
            return str(payload.get("operator") or (payload.get("context") or {}).get("operator") or "")
        ctx = getattr(payload, "context", None)
        if isinstance(ctx, dict):
            return str(ctx.get("operator") or "")
        return ""

    @staticmethod
    def _remark_from(payload: Any) -> str:
        if payload is None:
            return ""
        value = getattr(payload, "remark", None)
        if value:
            return str(value)
        if isinstance(payload, dict):
            return str(payload.get("remark") or payload.get("note") or "")
        return ""

    # ------------------------------------------------------------------
    # 便于服务层/测试直接调用的语义别名
    # ------------------------------------------------------------------
    def migrate_citation(self, entry_id: int, context: dict[str, Any] | None = None):
        return migration_service.migrate_entry(entry_id, context or {})

    def migrate_reference(self, entry_id: int, context: dict[str, Any] | None = None):
        return self.migrate_citation(entry_id, context)

    def migrate_physical_reference(self, entry_id: int, context: dict[str, Any] | None = None):
        return self.migrate_citation(entry_id, context)

    def verify_citation(self, entry_id: int, context: dict[str, Any] | None = None):
        return migration_service.verify_entry(entry_id, context or {})

    def migration_board(self) -> dict[str, Any]:
        return migration_service.board()


def _now() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
