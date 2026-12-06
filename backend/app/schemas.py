"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    #: 迁移类动作返回的编目引用迁移回执（若有）。
    receipt: dict[str, Any] | None = None
    migration_receipt: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    # 允许旧客户端在顶层携带任意上下文字段（如确认申请号、客户端版本、回执证据）。
    model_config = ConfigDict(extra="allow")

    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None
    #: 编目引用迁移等场景的结构化上下文（证据、核对身份、操作员等）。
    context: dict[str, Any] | None = None
    operator: str | None = None
    application_no: str | None = None
    idempotency_key: str | None = None
    client: str | None = None


class ActionPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    operator: str | None = None
    application_no: str | None = None
    context: dict[str, Any] | None = None
    values: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None
