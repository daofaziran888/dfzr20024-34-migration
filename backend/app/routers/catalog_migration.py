"""编目引用迁移与古籍登记身份核对路由。

路由同时提供两套路径前缀（``/api/catalog-migration/...`` 与
``/api/catalog/migration/...``）以及若干语义别名，便于新旧客户端与
不同调用方按同一领域契约接入；业务判断全部在服务层完成。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from app.services.catalog import CatalogService
from app.services.catalog_migration import migration_service
from app.services.registry import registry
from app.store import store

router = APIRouter(prefix="/api", tags=["编目引用迁移"])

catalog_svc = CatalogService()


# ---------------------------------------------------------------------------
# 单条编目条目迁移实物引用 -> 编目引用迁移回执
# ---------------------------------------------------------------------------
@router.post("/catalog/{catalog_id}/citation-migration")
@router.post("/catalog/{catalog_id}/migration")
@router.post("/catalog/{catalog_id}/migrate")
@router.post("/catalog-migration/entries/{catalog_id}/migrate")
def migrate_catalog_citation(
    catalog_id: int, body: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """迁移单条编目条目的实物引用，返回编目引用迁移回执。"""
    entry, message, receipt = migration_service.migrate_entry(catalog_id, body)
    return {
        "ok": entry is not None,
        "message": message,
        "entry": entry,
        "receipt": receipt,
        "migration_receipt": receipt,
        "receipt_no": receipt.get("receipt_no") if receipt else None,
    }


@router.post("/catalog/{catalog_id}/migration/verify")
@router.post("/catalog/{catalog_id}/verify-citation")
@router.post("/catalog-migration/entries/{catalog_id}/verify")
def verify_catalog_citation(
    catalog_id: int, body: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """馆员核对原编号与实际古籍记录，裁决映射冲突并完成稳定绑定。"""
    entry, message, receipt = migration_service.verify_entry(catalog_id, body)
    return {
        "ok": entry is not None,
        "message": message,
        "entry": entry,
        "receipt": receipt,
        "migration_receipt": receipt,
        "receipt_no": receipt.get("receipt_no") if receipt else None,
    }


@router.post("/catalog/migrate")
@router.post("/catalog/migrate-citation")
@router.post("/catalog/migration/migrate")
@router.post("/catalog-migration/migrate")
def migrate_catalog_citation_by_body(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """集合式迁移入口：catalog_id/entry_id/id 放在请求体中，兼容不同客户端形状。"""
    catalog_id = body.get("catalog_id") or body.get("entry_id") or body.get("id")
    if catalog_id is None:
        return {"ok": False, "message": "缺少 catalog_id（编目条目ID）"}
    context = {k: v for k, v in body.items() if k not in ("catalog_id", "entry_id", "id")}
    entry, message, receipt = migration_service.migrate_entry(catalog_id, context)
    return {
        "ok": entry is not None,
        "message": message,
        "entry": entry,
        "receipt": receipt,
        "migration_receipt": receipt,
        "receipt_no": receipt.get("receipt_no") if receipt else None,
    }


@router.get("/catalog/migration")
def catalog_migration_overview() -> dict[str, Any]:
    """``GET /api/catalog/migration`` 别名：迁移看板。"""
    return migration_service.board()


@router.get("/catalog-migration/receipts/{receipt_no}")
@router.get("/catalog-migration/receipt/{receipt_no}")
@router.get("/catalog/migration/receipts/{receipt_no}")
@router.get("/catalog/receipts/{receipt_no}")
def get_migration_receipt(receipt_no: str) -> dict[str, Any]:
    """按回执号回查编目引用迁移回执（中断/重启后仍可查）。"""
    receipt = migration_service.get_receipt(receipt_no)
    if receipt is None:
        return {"ok": False, "message": f"编目引用迁移回执 {receipt_no} 不存在"}
    return {"ok": True, "message": "编目引用迁移回执可查", "receipt": receipt,
            "migration_receipt": receipt}


@router.get("/catalog/{catalog_id}/migration-receipt")
@router.get("/catalog/{catalog_id}/receipt")
def get_entry_migration_receipt(catalog_id: int) -> dict[str, Any]:
    entry = store.find("catalog", catalog_id)
    if entry is None:
        return {"ok": False, "message": f"编目条目 {catalog_id} 不存在或已归档"}
    mig = entry.get("migration") or {}
    receipt = mig.get("receipt") or migration_service.get_receipt(mig.get("receipt_no") or "")
    return {"ok": receipt is not None, "message": "已取得迁移回执" if receipt else "该条目尚未迁移实物引用",
            "entry": entry, "receipt": receipt, "migration_receipt": receipt}


# ---------------------------------------------------------------------------
# 迁移看板：新版本核对、存量依赖、可办理审核事项
# ---------------------------------------------------------------------------
@router.get("/catalog-migration/board")
@router.get("/catalog/migration/board")
@router.get("/catalog-migration/audit")
@router.get("/catalog/migration/status")
def migration_board() -> dict[str, Any]:
    """迁移总览：状态计数、存量编号依赖核对与无可靠身份的待办审核事项。"""
    return migration_service.board()


# ---------------------------------------------------------------------------
# 原迁移/确认申请：范围可见、逐条独立审核、中断续办
# ---------------------------------------------------------------------------
@router.post("/catalog-migration/applications")
@router.post("/catalog/migration/applications")
def create_migration_application(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    app, message = migration_service.create_application(body)
    return {"ok": app is not None, "message": message or "迁移申请已创建", "application": app}


@router.get("/catalog-migration/applications")
@router.get("/catalog/migration/applications")
def list_migration_applications() -> dict[str, Any]:
    return {"ok": True, "applications": migration_service.list_applications(),
            "items": migration_service.list_applications()}


@router.get("/catalog-migration/applications/{application_no}")
@router.get("/catalog/migration/applications/{application_no}")
def get_migration_application(application_no: str) -> dict[str, Any]:
    app = migration_service.get_application(application_no)
    if app is None:
        return {"ok": False, "message": f"迁移申请 {application_no} 不存在"}
    return {"ok": True, "message": "原申请范围与行项状态可查", "application": app}


@router.post("/catalog-migration/applications/{application_no}/process")
@router.post("/catalog/migration/applications/{application_no}/process")
def process_migration_application(
    application_no: str, body: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    only_pending = bool(body.get("only_pending", True))
    app, message = migration_service.process_application(application_no, only_pending=only_pending)
    return {"ok": app is not None, "message": message, "application": app}


@router.post("/catalog-migration/applications/{application_no}/items/{catalog_id}/migrate")
@router.post("/catalog/migration/applications/{application_no}/items/{catalog_id}/migrate")
def migrate_application_item(
    application_no: str, catalog_id: int, body: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    body = dict(body or {})
    body.setdefault("application_no", application_no)
    entry, message, receipt = migration_service.migrate_entry(catalog_id, body)
    return {"ok": entry is not None, "message": message, "entry": entry,
            "receipt": receipt, "migration_receipt": receipt}


# ---------------------------------------------------------------------------
# 旧登记窗兼容提交：一次申请含同册多条目，逐条兼容回执 + 迁移
# ---------------------------------------------------------------------------
@router.post("/catalog-migration/legacy-submissions")
@router.post("/catalog/legacy-submissions")
def legacy_submission(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """旧客户端提交原编号条目：返回可读兼容回执，并按原申请逐条迁移。"""
    return migration_service.legacy_submission(body)


# ---------------------------------------------------------------------------
# 古籍登记侧：身份核对与馆藏编号迁移
# ---------------------------------------------------------------------------
@router.get("/catalog-migration/identity")
@router.get("/book-registry/identity")
@router.get("/registry/identity")
def resolve_book_identity(
    collection_no: str = Query(default="", description="原馆藏编号"),
    receipt_no: str = Query(default="", description="原书登记回执编号"),
    book_id: int | None = Query(default=None),
) -> dict[str, Any]:
    """供编目迁移/新客户端核对馆藏引用对应的实际古籍记录。"""
    result = registry.resolve_identity(collection_no=collection_no, receipt_no=receipt_no, book_id=book_id)
    result["message"] = (
        "已核对到唯一可靠古籍身份" if result["reliable_identity"]
        else "身份存在待核实/冲突项，不能自动猜测归属"
    )
    return result


@router.post("/book/{book_id}/receipt")
def issue_book_receipt(book_id: int, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """为已登记/已确认古籍签发（或取回）原书登记回执。"""
    book = store.find("book", book_id)
    if book is None:
        return {"ok": False, "message": f"古籍记录 {book_id} 不存在"}
    operator = str(body.get("operator") or book.get("登记员") or "")
    with store.edit("book") as rows:
        target = next((r for r in rows if int(r.get("id", 0)) == book_id), None)
        if target is None:
            return {"ok": False, "message": f"古籍记录 {book_id} 不存在"}
        receipt_no = registry.issue_receipt(target, operator=operator)
    updated = store.find("book", book_id)
    return {"ok": True, "message": f"古籍 {book_id} 的原书登记回执为 {receipt_no}",
            "receipt_no": receipt_no, "登记回执编号": receipt_no, "entry": updated}


@router.post("/book/{book_id}/number-change")
def create_book_number_change(
    book_id: int, body: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """登记端受理馆藏编号更换（编号迁移）；默认状态为“已受理”。"""
    record, error = registry.create_number_change(
        old_collection_no=str(body.get("old_collection_no") or body.get("原馆藏编号") or ""),
        new_collection_no=str(body.get("new_collection_no") or body.get("新馆藏编号") or body.get("new_no") or ""),
        book_id=book_id,
        reason=str(body.get("reason") or ""),
        operator=str(body.get("operator") or ""),
        status=str(body.get("status") or "已受理"),
        confirm=bool(body.get("confirm") or body.get("confirmed")),
    )
    if record is None:
        return {"ok": False, "message": error}
    return {"ok": True, "message": f"编号迁移单 {record['change_no']} 已登记（{record['status']}）",
            "change": record, "number_change": record, "change_no": record["change_no"]}


@router.get("/book-number-changes")
def list_number_changes(status: str | None = Query(default=None)) -> dict[str, Any]:
    changes = registry.list_number_changes(status=status)
    return {"ok": True, "items": changes, "changes": changes, "total": len(changes)}


@router.post("/book-number-changes/{change_no}/confirm")
def confirm_number_change(change_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    record, error = registry.confirm_number_change(
        change_no, operator=str(body.get("operator") or "")
    )
    if record is None:
        return {"ok": False, "message": error}
    return {"ok": True,
            "message": f"编号迁移单 {change_no} 已确认，古籍实际编号已更换并保留原编号别名",
            "change": record, "number_change": record}
