"""古籍登记领域服务：含年代验证、跨模块数据暴露。"""
from __future__ import annotations
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.registry import registry
from app.store import store


class BookService(BaseModuleService):
    MODULE = "book"
    ENTITY = "古籍"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["书名", "著者", "版本年代", "册数", "馆藏编号", "保存状态", "登记员"]
    REQUIRED_FIELDS = ["书名", "著者", "版本年代"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交古籍": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        version_year = str(values.get("版本年代", "")).strip()
        if version_year:
            year_err = _validate_version_year(version_year)
            if year_err:
                return None, [year_err]
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def cross_module_snapshot(self) -> dict[str, Any]:
        """暴露本模块数据供其他模块（修复工序、纸页检测）引用。"""
        rows = store.rows(self.MODULE)
        confirmed = [r for r in rows if r.get("status") == "已确认"]
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "total": len(rows),
            "confirmed": len(confirmed),
            "items": [{"id": r["id"], "馆藏编号": r.get("馆藏编号"),
                        "书名": r.get("书名"), "版本年代": r.get("版本年代"),
                        "登记回执编号": r.get("登记回执编号")}
                      for r in confirmed[:20]],
        }

    def _run_action(self, entry_id: int, action: str, payload: Any = None) -> tuple[dict[str, Any] | None, str]:
        entry, message = super()._run_action(entry_id, action, payload)
        if entry is not None and action == "提交古籍" and entry.get("status") == "已确认":
            operator = ""
            if payload is not None:
                operator = str(getattr(payload, "operator", None) or "").strip()
            if not operator and isinstance(payload, dict):
                operator = str(payload.get("operator") or "").strip()
            receipt_no = registry.issue_receipt(entry, operator=operator or str(entry.get("登记员") or ""))
            message = f"{message}；登记端已签发原书登记回执 {receipt_no}，可供编目引用迁移核对实物身份"
        return entry, message


def _validate_version_year(version_year: str) -> str | None:
    """验证版本年代不是未来年份。"""
    import re
    current_year = datetime.now().year
    numbers = re.findall(r'\d{3,4}', version_year)
    for num_str in numbers:
        try:
            year = int(num_str)
            if year > current_year:
                return f"版本年代含未来年份 {year}（当前 {current_year}），请核对"
        except ValueError:
            continue
    return None