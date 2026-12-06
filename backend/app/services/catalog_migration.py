"""编目引用迁移领域服务：旧馆藏编号文本契约 -> 可定位古籍记录的稳定引用契约。

设计要点（对应迁移需求）：

1. **只增不毁**：迁移从不覆盖编目条目里的原 ``古籍编号``（旧馆藏编号文本），
   分类号、主题词、审核历史全部保留；稳定引用以独立的 ``citation`` 块附加。
2. **凭证据核对**：通过登记侧的原书登记回执、馆员指定的古籍记录或
   唯一无冲突的编号匹配来确认身份；多候选、受理中的编号变更、映射缺失时
   只签发“待核实/冲突”回执，绝不自动猜测绑定。
3. **回执可查、幂等可续**：每次迁移签发 ``编目引用迁移回执`` 并落 SQLite；
   同一轮重试复用回执；中断后可按原申请逐条继续，条目级迁移相互独立提交。
4. **新旧并存**：旧客户端提交纯编号文本仍走兼容回执；新客户端提交稳定引用
   必须当场核对古籍身份，否则拒绝建档；同一确认申请的同一行项不得重复建档。
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.store import store
from app.services.registry import (
    CHANGE_ACCEPTED,
    CHANGE_CONFIRMED,
    date_tag,
    now_text,
    registry,
)

APPLICATIONS_KEY = f"{store.INTERNAL_PREFIX}catalog_applications"
RECEIPTS_KEY = f"{store.INTERNAL_PREFIX}catalog_receipts"

#: 引用契约版本
CONTRACT_LEGACY = "catalog-citation/v1-text"
CONTRACT_STABLE = "ancient-book-citation/v2"
CONTRACT_COMPAT = "catalog-citation/v1-compatible"

#: 迁移核实状态
ST_VERIFIED = "verified"
ST_PENDING = "pending_verification"
ST_CONFLICT = "conflict"
ST_UNRESOLVED = "unresolved"

STATUS_LABELS = {
    ST_VERIFIED: "已核实绑定",
    ST_PENDING: "映射待核实",
    ST_CONFLICT: "归属冲突",
    ST_UNRESOLVED: "无登记记录",
    "legacy": "旧文本引用（未迁移）",
}

_RECEIPT_KEYS = (
    "registration_receipt_no", "登记回执编号", "登记回执", "原书登记回执",
    "book_registration_receipt", "receipt_no", "实物回执",
)
_BOOK_ID_KEYS = (
    "book_id", "古籍记录ID", "古籍记录id", "古籍记录编号", "stable_book_id",
    "book_record_id", "ref_book_id",
)
_APP_NO_KEYS = (
    "application_no", "申请编号", "迁移申请号", "迁移申请编号",
    "migration_application_no", "confirmation_application_no", "确认申请号",
)
_ITEM_NO_KEYS = ("item_no", "条目序号", "item_index", "line_no")
_OPERATOR_KEYS = ("operator", "operator_name", "migrated_by", "编目员", "审核员", "cataloger")
_IDEM_KEYS = ("idempotency_key", "request_id", "client_request_no", "幂等键", "提交单号")


def _first(ctx: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = ctx.get(key)
        if value not in (None, ""):
            return value
    return None


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return {}


def normalize_context(raw: Any) -> dict[str, Any]:
    """把 HTTP/动作载荷里各种可能的字段形状归一化为扁平上下文。"""
    ctx: dict[str, Any] = {}
    if hasattr(raw, "model_dump") and callable(getattr(raw, "model_dump")):
        try:
            dumped = raw.model_dump(exclude_none=True)
            if isinstance(dumped, dict):
                ctx.update(dumped)
        except Exception:  # pragma: no cover - 防御性
            pass
    elif isinstance(raw, dict):
        ctx.update(raw)
    # 嵌套 evidence / context / values / citation 展开（扁平字段优先）。
    for nested_key in ("evidence", "context", "values", "citation"):
        nested = _as_dict(ctx.get(nested_key))
        for key, value in nested.items():
            ctx.setdefault(key, value)
    return ctx


def parse_book_ref(value: Any) -> int | None:
    """从 ``book://1``、``BOOK-0001``、``BOOK:1`` 或纯数字中解析古籍记录主键。"""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    match = re.search(r"(\d+)\s*$", text)
    if text.lower().startswith(("book://", "book:", "book-", "book ")) and match:
        return int(match.group(1))
    match = re.fullmatch(r"BOOK-?(\d+)", text, flags=re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def _serial(prefix: str, rows: list[dict[str, Any]], field: str) -> int:
    tag = date_tag()
    pattern = re.compile(rf"^{re.escape(prefix)}-{tag}-(\d+)$")
    best = 0
    for row in rows:
        match = pattern.match(str(row.get(field) or ""))
        if match:
            best = max(best, int(match.group(1)))
    return best + 1


def _book_brief(candidate: dict[str, Any] | None) -> dict[str, Any] | None:
    if not candidate:
        return None
    return {
        "book_id": candidate.get("book_id"),
        "stable_ref": candidate.get("stable_ref"),
        "book_ref": candidate.get("book_ref"),
        "书名": candidate.get("书名"),
        "著者": candidate.get("著者"),
        "版本年代": candidate.get("版本年代"),
        "当前馆藏编号": candidate.get("当前馆藏编号"),
        "登记回执编号": candidate.get("登记回执编号"),
        "match_reason": candidate.get("match_reason"),
        "number_change_no": candidate.get("number_change_no"),
    }


class CatalogMigrationService:
    """编目引用迁移与迁移申请台账。"""

    # ------------------------------------------------------------------
    # 回执台账
    # ------------------------------------------------------------------
    def get_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        receipt_no = str(receipt_no or "").strip()
        if not receipt_no:
            return None
        for receipt in store.rows(RECEIPTS_KEY):
            if receipt.get("receipt_no") == receipt_no or receipt.get("回执编号") == receipt_no:
                return receipt
        # 回执可能已随编目条目落库而台账写入前中断：从条目内嵌回执回查。
        for entry in store.rows("catalog"):
            mig = entry.get("migration") or {}
            embedded = mig.get("receipt")
            if isinstance(embedded, dict) and embedded.get("receipt_no") == receipt_no:
                return embedded
            for event in entry.get("migration_events", []):
                if isinstance(event, dict) and event.get("receipt_no") == receipt_no:
                    return event.get("receipt") or event
        return None

    def _issue_receipt_no(self) -> str:
        serial = _serial("CMR", store.rows(RECEIPTS_KEY), "receipt_no")
        return f"CMR-{date_tag()}-{serial:04d}"

    def _save_receipt(self, receipt: dict[str, Any]) -> None:
        with store.edit(RECEIPTS_KEY) as ledger:
            for index, row in enumerate(ledger):
                if row.get("receipt_no") == receipt["receipt_no"]:
                    ledger[index] = receipt
                    break
            else:
                ledger.append(receipt)

    # ------------------------------------------------------------------
    # 身份核对与迁移判定
    # ------------------------------------------------------------------
    def _decide(
        self,
        *,
        old_no: str,
        resolution: dict[str, Any],
        ctx: dict[str, Any],
    ) -> tuple[str, dict[str, Any] | None, str, str]:
        """返回 ``(核实状态, 命中候选, 绑定依据, 未绑定原因)``。"""
        receipt_evidence = _first(ctx, _RECEIPT_KEYS)
        book_evidence = _first(ctx, _BOOK_ID_KEYS)
        explicit_book_id = parse_book_ref(book_evidence)
        if explicit_book_id is None and isinstance(ctx.get("evidence"), dict):
            explicit_book_id = parse_book_ref(
                _first(normalize_context(ctx["evidence"]), _BOOK_ID_KEYS)
            )

        # 1) 原书登记回执是最强实物身份证据。
        if receipt_evidence:
            rno = str(receipt_evidence).strip()
            book_id = resolution.get("receipt_book_id")
            if book_id is not None:
                candidate = next(
                    (c for c in resolution["candidates"] if c.get("book_id") == book_id),
                    None,
                )
                if not old_no or resolution.get("receipt_link_ok"):
                    basis = f"原书登记回执 {rno} 与古籍登记记录核对一致"
                    return ST_VERIFIED, candidate, basis, ""
                return (
                    ST_CONFLICT, None, "",
                    f"登记回执 {rno} 对应古籍与原编号 {old_no} 的编号链路不一致，不能据此绑定",
                )
            return (
                ST_PENDING, None, "",
                f"原书登记回执 {rno} 在古籍登记中未核对到记录，请核对回执号后重试",
            )

        # 2) 馆员/新客户端显式指定实际古籍记录。
        if explicit_book_id is not None:
            candidate = next(
                (c for c in resolution["candidates"] if c.get("book_id") == explicit_book_id),
                None,
            )
            if candidate is None:
                book = next(
                    (b for b in store.rows("book") if int(b.get("id", 0)) == explicit_book_id),
                    None,
                )
                if book is None:
                    return ST_CONFLICT, None, "", f"指定的古籍记录 #{explicit_book_id} 不存在"
                candidate = {
                    "book_id": explicit_book_id,
                    "stable_ref": f"book://{explicit_book_id}",
                    "book_ref": f"BOOK-{explicit_book_id:04d}",
                    "书名": book.get("书名", ""),
                    "当前馆藏编号": book.get("馆藏编号", ""),
                    "登记回执编号": registry_receipt(book),
                    "match_reason": "explicit_book_id",
                }
            linked = (
                not old_no
                or str(candidate.get("当前馆藏编号") or "") == old_no
                or old_no in [str(a) for a in candidate.get("编号别名", [])]
                or candidate.get("match_reason") in ("number_change", "registration_receipt_original_no")
                or any(
                    c.get("book_id") == candidate["book_id"]
                    and str(c.get("old_collection_no") or "") == old_no
                    for c in resolution.get("number_changes", [])
                )
                or bool(resolution.get("receipt_book_id") == candidate["book_id"])
            )
            if linked:
                return (
                    ST_VERIFIED, candidate,
                    f"馆员核对确认实际古籍记录 {candidate.get('book_ref')}《{candidate.get('书名', '')}》",
                    "",
                )
            return (
                ST_CONFLICT, None, "",
                f"指定古籍记录 {candidate.get('book_ref')} 与原编号 {old_no} 无登记/变更链路，禁止跨古籍误绑定",
            )

        # 3) 馆员显式确认编号映射（无具体 book_id 时要求唯一候选）。
        if ctx.get("confirm_mapping") or str(ctx.get("mapping_confirmed") or "").lower() in ("true", "1", "yes"):
            candidates = resolution["candidates"]
            if len(candidates) == 1:
                return ST_VERIFIED, candidates[0], "馆员核对确认原馆藏编号与实际古籍记录映射", ""
            if not candidates:
                return ST_UNRESOLVED, None, "", f"原编号 {old_no} 在古籍登记中无记录，无法确认映射"
            return ST_CONFLICT, None, "", "原编号对应多册古籍，需指定具体古籍记录后才能确认"

        # 4) 无额外证据：仅在唯一、无受理中变更冲突时允许编号文本直接核对。
        if resolution.get("number_only_reliable"):
            return (
                ST_VERIFIED, resolution["candidates"][0],
                "原馆藏编号与古籍登记当前记录唯一核对一致", "",
            )

        candidates = resolution["candidates"]
        if not candidates:
            return ST_UNRESOLVED, None, "", f"原馆藏编号 {old_no} 在古籍登记中未找到对应古籍记录"
        if resolution.get("pending_changes"):
            return (
                ST_PENDING, None, "",
                f"原编号 {old_no} 存在受理中的编号迁移单 "
                f"{'、'.join(resolution['pending_changes'])}，编号映射与审核冲突，需凭实物回执或馆员核对逐条确认",
            )
        if resolution.get("ambiguous"):
            return ST_CONFLICT, None, "", f"原编号 {old_no} 同时指向多册古籍记录，不能自动猜测归属"
        if resolution.get("confirmed_changes"):
            return (
                ST_PENDING, None, "",
                f"原编号 {old_no} 已随编号迁移单 {'、'.join(resolution['confirmed_changes'])} 更换，"
                "需核对本条目实物回执后绑定稳定引用",
            )
        return ST_PENDING, None, "", "原编号到古籍记录的映射尚未核实"

    # ------------------------------------------------------------------
    # 单条迁移（核心用例）
    # ------------------------------------------------------------------
    def migrate_entry(
        self, catalog_id: int | str, raw_ctx: Any = None, *, strict: bool = False
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        ctx = normalize_context(raw_ctx)
        try:
            cid = int(catalog_id)
        except (TypeError, ValueError):
            return None, f"编目条目编号无效：{catalog_id}", None
        entry = store.find("catalog", cid)
        if entry is None:
            return None, f"编目条目 {cid} 不存在或已归档", None

        prior = entry.get("migration") or {}
        old_no = str(entry.get("古籍编号") or ctx.get("old_collection_no") or "").strip()
        operator = str(_first(ctx, _OPERATOR_KEYS) or entry.get("编目员") or "编目员").strip()
        app_no = str(_first(ctx, _APP_NO_KEYS) or "").strip() or str(prior.get("application_no") or "").strip()
        # 行项号在同一申请的多轮迁移/核实中保持稳定，缺省时沿用上一轮。
        item_no = _first(ctx, _ITEM_NO_KEYS) or prior.get("item_no")
        remark = str(ctx.get("remark") or ctx.get("note") or "")

        evidence_fingerprint = self._fingerprint(ctx)
        if (
            prior.get("receipt_no")
            and not ctx.get("force")
            and not ctx.get("reverify")
            and prior.get("evidence_fingerprint") == evidence_fingerprint
            and prior.get("status") == ST_VERIFIED
        ):
            receipt = prior.get("receipt") or self.get_receipt(prior["receipt_no"])
            if receipt is not None:
                return (
                    entry,
                    f"编目条目 {cid} 已取得编目引用迁移回执 {receipt['receipt_no']}，"
                    "同一迁移请求幂等返回既有回执",
                    receipt,
                )

        resolution = registry.resolve_identity(
            collection_no=old_no,
            receipt_no=str(_first(ctx, _RECEIPT_KEYS) or ""),
            book_id=_first(ctx, _BOOK_ID_KEYS),
        )
        status, candidate, basis, reason = self._decide(old_no=old_no, resolution=resolution, ctx=ctx)

        # 人工核实入口是“裁决”操作：核对不通过时直接失败且不改写既有绑定，
        # 避免一次错误的 book_id 把已核实条目降级或造成跨古籍误绑。
        if strict and status != ST_VERIFIED:
            return None, f"人工核对未通过，未改动编目条目绑定：{reason or STATUS_LABELS[status]}", None

        round_no = int(prior.get("round") or 0) + (1 if prior.get("receipt_no") else 0)
        receipt_no = prior.get("receipt_no") if (
            prior.get("receipt_no") and status == ST_VERIFIED and not ctx.get("force")
        ) else self._issue_receipt_no()
        # 升级核对时保留同一回执号作为该条目的正式迁移回执，历史事件留痕。
        if prior.get("receipt_no") and ctx.get("upgrade_receipt"):
            receipt_no = prior["receipt_no"]

        stable_citation = None
        if status == ST_VERIFIED and candidate is not None:
            stable_citation = self.build_citation(old_no=old_no, candidate=candidate, basis=basis)

        receipt = self._build_receipt(
            entry=entry,
            cid=cid,
            receipt_no=receipt_no,
            round_no=max(round_no, 1),
            app_no=app_no or str(prior.get("application_no") or ""),
            item_no=item_no,
            operator=operator,
            status=status,
            candidate=candidate,
            basis=basis,
            reason=reason,
            resolution=resolution,
            stable_citation=stable_citation,
            remark=remark,
            evidence=dict(ctx),
        )

        early = self.early_confirmation_verdict(
            status=status, app_no=app_no or str(prior.get("application_no") or ""),
            item_context=ctx,
        )
        receipt["early_confirmation"] = early
        receipt["可否先确认办理"] = "允许" if early["allowed"] else "暂不允许"

        # 1) 编目条目本身：原编号与分类信息原样保留，附加稳定引用与迁移块。
        with store.edit("catalog") as rows:
            target = next((r for r in rows if int(r.get("id", 0)) == cid), None)
            if target is None:
                return None, f"编目条目 {cid} 在写入时不存在", None
            target["原馆藏编号"] = old_no
            target["original_collection_no"] = old_no
            target["citation_contract"] = CONTRACT_STABLE if stable_citation else CONTRACT_LEGACY
            target["citation_status"] = status
            target["citation_status_label"] = STATUS_LABELS[status]
            if stable_citation is not None:
                target["citation"] = stable_citation
                target["stable_book_id"] = stable_citation["book_id"]
                target["stable_ref"] = stable_citation["stable_ref"]
            else:
                # 未绑定也保留核对线索，便于馆员继续处理。
                target["citation"] = None
                target["identity_pending_reason"] = reason
            migration_block = {
                "receipt_no": receipt_no,
                "回执编号": receipt_no,
                "round": receipt["round"],
                "application_no": receipt["application_no"],
                "item_no": receipt["item_no"],
                "status": status,
                "status_label": STATUS_LABELS[status],
                "migrated_at": receipt["issued_at"],
                "migrated_by": operator,
                "evidence_fingerprint": evidence_fingerprint,
                "receipt": receipt,
            }
            target["migration"] = migration_block
            events = target.setdefault("migration_events", [])
            events.append(
                {
                    "receipt_no": receipt_no,
                    "round": receipt["round"],
                    "status": status,
                    "status_label": STATUS_LABELS[status],
                    "at": receipt["issued_at"],
                    "operator": operator,
                    "message": receipt["message"],
                }
            )
            history = target.setdefault("confirmation_history", [])
            history.append(
                {
                    "type": "citation_migration",
                    "receipt_no": receipt_no,
                    "from_contract": CONTRACT_LEGACY,
                    "to_contract": CONTRACT_STABLE if stable_citation else CONTRACT_LEGACY,
                    "old_collection_no": old_no,
                    "classification": target.get("分类号", ""),
                    "status": status,
                    "at": receipt["issued_at"],
                    "operator": operator,
                    "note": reason or basis,
                }
            )

        # 2) 回执台账（独立提交，失败也不影响条目上已保存的内嵌回执）。
        self._save_receipt(receipt)

        # 3) 原迁移申请行项状态。
        effective_app = app_no or str((store.find("catalog", cid) or {}).get("migration", {}).get("application_no") or "")
        if effective_app:
            self._touch_application_item(
                app_no=effective_app, entry=store.find("catalog", cid) or entry,
                receipt=receipt, ctx=ctx,
            )

        updated = store.find("catalog", cid) or entry
        message = receipt["message"]
        return updated, message, receipt

    def verify_entry(self, catalog_id: int | str, raw_ctx: Any = None) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        """馆员对未核实映射做人工核对并绑定实际古籍（冲突裁决入口）。"""
        ctx = normalize_context(raw_ctx)
        ctx.setdefault("force", True)
        ctx.setdefault("upgrade_receipt", True)
        ctx.setdefault("operator", ctx.get("operator") or "馆员")
        if not (_first(ctx, _RECEIPT_KEYS) or _first(ctx, _BOOK_ID_KEYS) or ctx.get("confirm_mapping")):
            return None, "人工核对必须提供登记回执编号、古籍记录ID，或明确确认编号映射", None
        return self.migrate_entry(catalog_id, ctx, strict=True)

    # ------------------------------------------------------------------
    # 稳定引用构造与新客户端提交核对
    # ------------------------------------------------------------------
    def build_citation(self, *, old_no: str, candidate: dict[str, Any], basis: str) -> dict[str, Any]:
        book_id = int(candidate["book_id"])
        return {
            "contract": CONTRACT_STABLE,
            "ref_type": "book_record",
            "stable_ref": candidate.get("stable_ref") or f"book://{book_id}",
            "book_ref": candidate.get("book_ref") or f"BOOK-{book_id:04d}",
            "book_id": book_id,
            "collection_no": old_no,
            "原馆藏编号": old_no,
            "current_collection_no": candidate.get("当前馆藏编号", ""),
            "书名": candidate.get("书名", ""),
            "registration_receipt_no": candidate.get("登记回执编号", ""),
            "identity_verified": True,
            "verification_basis": basis,
            "verified_at": now_text(),
        }

    def extract_stable_ref(self, values: dict[str, Any], payload: Any = None) -> tuple[int | None, dict[str, Any]]:
        """从新客户端载荷中提取稳定古籍引用；返回 ``(book_id, 原始引用块)``。"""
        sources: list[dict[str, Any]] = [values]
        payload_ctx = normalize_context(payload)
        if payload_ctx:
            sources.append(payload_ctx)

        def from_block(raw_block: Any) -> int | None:
            block = _as_dict(raw_block)
            if block:
                bid = parse_book_ref(
                    block.get("book_id")
                    or block.get("ref")
                    or block.get("stable_ref")
                    or block.get("book_ref")
                )
                if bid is not None:
                    return bid
            return parse_book_ref(raw_block)

        for source in sources:
            for key in ("稳定引用", "stable_citation", "citation", "古籍引用", "stable_ref"):
                if key in source and source[key] not in (None, ""):
                    bid = from_block(source[key])
                    if bid is not None:
                        return bid, {"source_key": key, "raw": source[key]}
            bid = parse_book_ref(_first(source, _BOOK_ID_KEYS))
            if bid is not None:
                return bid, {"source_key": "book_id", "raw": bid}
            text_no = str(source.get("古籍编号") or "").strip()
            if text_no.lower().startswith(("book://", "book:", "book-")):
                bid = parse_book_ref(text_no)
                if bid is not None:
                    return bid, {"source_key": "古籍编号", "raw": text_no}
        return None, {}

    def check_stable_submission(
        self, values: dict[str, Any], payload: Any = None
    ) -> tuple[dict[str, Any] | None, list[str]]:
        """新客户端提交稳定引用时核对古籍身份；失败返回错误列表（不建档）。"""
        book_id, ref_block = self.extract_stable_ref(values, payload)
        if book_id is None:
            return None, []  # 非稳定引用提交，走旧文本兼容路径
        book = next((b for b in store.rows("book") if int(b.get("id", 0)) == book_id), None)
        if book is None:
            return None, [f"稳定古籍引用身份核对失败：古籍记录 #{book_id} 不存在，拒绝建档"]
        submitted_no = str(values.get("古籍编号") or "").strip()
        if submitted_no and not parse_book_ref(submitted_no):
            # 只按编号本身解析（不把显式 book_id 当作候选），校验编号与该古籍确有登记链路。
            resolution = registry.resolve_identity(collection_no=submitted_no)
            linked = any(c.get("book_id") == book_id for c in resolution["candidates"])
            if not linked:
                return None, [
                    f"稳定引用指向《{book.get('书名', '')}》(BOOK-{book_id:04d})，"
                    f"但随附馆藏编号 {submitted_no} 与该古籍记录无登记链路，身份核对不一致"
                ]
        candidate = {
            "book_id": book_id,
            "stable_ref": f"book://{book_id}",
            "book_ref": f"BOOK-{book_id:04d}",
            "书名": book.get("书名", ""),
            "当前馆藏编号": book.get("馆藏编号", ""),
            "登记回执编号": registry_receipt(book),
        }
        citation = self.build_citation(
            old_no=submitted_no or str(book.get("馆藏编号") or ""),
            candidate=candidate,
            basis="新客户端稳定古籍引用身份核对通过",
        )
        return citation, []

    # ------------------------------------------------------------------
    # 迁移申请（原申请范围 + 逐条独立审核 + 先办理判定）
    # ------------------------------------------------------------------
    def create_application(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        ctx = normalize_context(payload)
        app_no = str(ctx.get("application_no") or ctx.get("申请编号") or "").strip()
        if not app_no:
            with store.edit(APPLICATIONS_KEY) as apps:
                serial = _serial("CMA", apps, "application_no")
                app_no = f"CMA-{date_tag()}-{serial:04d}"
        existing = self.get_application(app_no)
        if existing is not None:
            return existing, f"迁移申请 {app_no} 已存在，按原申请继续处理"

        allow_partial = bool(ctx.get("allow_partial_confirmation", ctx.get("允许确证条目先办理", True)))
        require_all = bool(ctx.get("require_all_mappings_verified", ctx.get("须整体核对", False)))
        app = {
            "application_no": app_no,
            "申请编号": app_no,
            "kind": "catalog_citation_migration",
            "source_client": str(ctx.get("source_client") or ctx.get("client") or "legacy-registration-window"),
            "source_contract": CONTRACT_LEGACY,
            "confirmation_application_no": str(
                ctx.get("confirmation_application_no") or ctx.get("确认申请号") or ""
            ),
            "allow_partial_confirmation": allow_partial and not require_all,
            "require_all_mappings_verified": require_all,
            "created_at": now_text(),
            "created_by": str(ctx.get("operator") or ""),
            "scope": [],
            "items": [],
            "status": "in_progress",
            "summary": {"total": 0, "verified": 0, "pending": 0, "conflict": 0, "early_confirmable": 0},
        }
        with store.edit(APPLICATIONS_KEY) as apps:
            apps.append(app)

        # items 既可以引用已存在编目条目，也可以直接携带旧客户端提交的 values。
        raw_items = ctx.get("items") or ctx.get("entries") or []
        if isinstance(raw_items, dict):
            raw_items = [raw_items]
        for index, raw_item in enumerate(raw_items, start=1):
            item_ctx = normalize_context(raw_item)
            item_no = item_ctx.get("item_no") or index
            catalog_id = item_ctx.get("catalog_id") or item_ctx.get("catalog_entry_id") or item_ctx.get("id")
            created_entry = None
            if not catalog_id and isinstance(item_ctx.get("values"), dict):
                from app.services.catalog import CatalogService

                values = dict(item_ctx["values"])
                values.setdefault("确认申请号", app.get("confirmation_application_no") or app_no)
                created_entry, errors = CatalogService().create_entry(values, item_ctx)
                if errors or created_entry is None:
                    return app, f"申请第 {index} 条编目条目建档失败：{'；'.join(errors)}"
                catalog_id = created_entry["id"]
            if catalog_id is None:
                continue
            evidence_ctx = dict(item_ctx)
            evidence_ctx.setdefault("application_no", app_no)
            evidence_ctx.setdefault("item_no", item_no)
            evidence_ctx.setdefault("operator", ctx.get("operator"))
            self.migrate_entry(int(catalog_id), evidence_ctx)

        return self.get_application(app_no), ""

    def legacy_submission(self, payload: dict[str, Any]) -> dict[str, Any]:
        """旧登记窗一次性提交含同册多条目的编目申请：建档 + 兼容回执 + 逐条迁移。"""
        ctx = normalize_context(payload)
        entries = ctx.get("entries") or ctx.get("items") or []
        if isinstance(entries, dict):
            entries = [entries]
        if not entries:
            return {"ok": False, "message": "旧客户端提交缺少 entries/items 条目列表"}

        app_payload = {
            "application_no": ctx.get("application_no") or ctx.get("申请编号"),
            "source_client": ctx.get("source_client") or ctx.get("client") or "legacy-registration-window",
            "confirmation_application_no": ctx.get("confirmation_application_no") or ctx.get("确认申请号"),
            "allow_partial_confirmation": ctx.get("allow_partial_confirmation", True),
            "require_all_mappings_verified": ctx.get("require_all_mappings_verified", False),
            "operator": ctx.get("operator"),
            "items": [],
        }
        from app.services.catalog import CatalogService

        catalog_svc = CatalogService()
        created: list[dict[str, Any]] = []
        receipts: list[dict[str, Any]] = []
        for index, raw in enumerate(entries, start=1):
            item = normalize_context(raw)
            values = dict(item.get("values") or item)
            item_no = item.get("item_no") or index
            idem = item.get("idempotency_key") or item.get("提交单号") or f"{app_payload['application_no'] or 'LEGACY'}-{item_no}"
            values.setdefault("idempotency_key", idem)
            values.setdefault("确认申请号", app_payload["confirmation_application_no"] or app_payload["application_no"] or "")
            entry, errors = catalog_svc.create_entry(values, {**item, "idempotency_key": idem})
            if errors or entry is None:
                return {"ok": False, "message": f"第 {item_no} 条编目条目登记失败：{'；'.join(errors)}",
                        "created": created, "receipts": receipts}
            created.append({"catalog_id": entry["id"], "item_no": item_no,
                            "compatibility_receipt": entry.get("compatibility_receipt")})
            app_payload["items"].append(
                {
                    "catalog_id": entry["id"],
                    "item_no": item_no,
                    "evidence": item.get("evidence") or {},
                    **{k: v for k, v in item.items() if k in _RECEIPT_KEYS + _BOOK_ID_KEYS},
                }
            )

        app, err = self.create_application(app_payload)
        if err and app is None:
            return {"ok": False, "message": err, "created": created}
        for item in (app or {}).get("items", []):
            receipt = self.get_receipt(item.get("receipt_no")) if item.get("receipt_no") else None
            if receipt:
                receipts.append(receipt)
        return {
            "ok": True,
            "message": f"旧登记窗提交已受理：{len(created)} 条编目条目取得兼容回执，迁移申请 {app['application_no']} 已逐条处理",
            "application": app,
            "created": created,
            "receipts": receipts,
            "items": (app or {}).get("items", []),
        }

    def get_application(self, app_no: str) -> dict[str, Any] | None:
        app_no = str(app_no or "").strip()
        app = next((a for a in store.rows(APPLICATIONS_KEY) if a.get("application_no") == app_no), None)
        if app is None:
            return None
        return self._refresh_application_view(app)

    def list_applications(self) -> list[dict[str, Any]]:
        return [self._refresh_application_view(a) for a in store.rows(APPLICATIONS_KEY)]

    def process_application(self, app_no: str, *, only_pending: bool = True) -> tuple[dict[str, Any] | None, str]:
        """中断恢复/继续处理：依原申请对未完成行项继续迁移，不改变已核实条目。"""
        app = self.get_application(app_no)
        if app is None:
            return None, f"迁移申请 {app_no} 不存在"
        for item in app.get("items", []):
            state = item.get("state")
            if only_pending and state == ST_VERIFIED:
                continue
            ctx = dict(item.get("evidence") or {})
            ctx.update(
                application_no=app_no,
                item_no=item.get("item_no"),
                operator=app.get("created_by") or "编目员",
                force=not only_pending,
            )
            for key in _RECEIPT_KEYS + _BOOK_ID_KEYS:
                if item.get(key):
                    ctx.setdefault(key, item[key])
            self.migrate_entry(int(item["catalog_id"]), ctx)
        return self.get_application(app_no), f"申请 {app_no} 未完成迁移项已按原申请继续处理"

    def _touch_application_item(
        self, *, app_no: str, entry: dict[str, Any], receipt: dict[str, Any], ctx: dict[str, Any]
    ) -> None:
        with store.edit(APPLICATIONS_KEY) as apps:
            app = next((a for a in apps if a.get("application_no") == app_no), None)
            if app is None:
                app = {
                    "application_no": app_no,
                    "申请编号": app_no,
                    "kind": "catalog_citation_migration",
                    "source_client": str(ctx.get("source_client") or "catalog-workbench"),
                    "source_contract": CONTRACT_LEGACY,
                    "confirmation_application_no": str(ctx.get("confirmation_application_no") or ""),
                    "allow_partial_confirmation": bool(ctx.get("allow_partial_confirmation", True)),
                    "require_all_mappings_verified": bool(ctx.get("require_all_mappings_verified", False)),
                    "created_at": now_text(),
                    "created_by": str(ctx.get("operator") or ""),
                    "scope": [],
                    "items": [],
                    "status": "in_progress",
                    "summary": {},
                }
                apps.append(app)

            cid = int(entry["id"])
            old_no = str(entry.get("原馆藏编号") or entry.get("古籍编号") or receipt.get("original_collection_no") or "")
            scope_entry = next((s for s in app["scope"] if s.get("catalog_id") == cid), None)
            if scope_entry is None:
                app["scope"].append(
                    {
                        "catalog_id": cid,
                        "item_no": receipt.get("item_no"),
                        "old_collection_no": old_no,
                        "原编号": old_no,
                        "classification": entry.get("分类号", ""),
                        "分类号": entry.get("分类号", ""),
                        "subjects": entry.get("主题词", ""),
                        "主题词": entry.get("主题词", ""),
                    }
                )
            item = next((i for i in app["items"] if int(i.get("catalog_id", 0)) == cid), None)
            early = receipt.get("early_confirmation") or self.early_confirmation_verdict(
                status=receipt["verification_status"], app_no=app_no, item_context=ctx
            )
            stable_item_no = receipt.get("item_no") or (item.get("item_no") if item else None) or (len(app["items"]) + 1)
            item_payload = {
                "item_no": stable_item_no,
                "catalog_id": cid,
                "old_collection_no": old_no,
                "原编号": old_no,
                "classification": entry.get("分类号", ""),
                "分类号": entry.get("分类号", ""),
                "state": receipt["verification_status"],
                "state_label": STATUS_LABELS.get(receipt["verification_status"], receipt["verification_status"]),
                "receipt_no": receipt["receipt_no"],
                "resolved_book": receipt.get("resolved_book"),
                "early_confirmation": early,
                "updated_at": receipt["issued_at"],
                "reason": receipt.get("reason", ""),
                "evidence": ctx.get("evidence") if isinstance(ctx.get("evidence"), dict) else {
                    k: ctx.get(k) for k in _RECEIPT_KEYS + _BOOK_ID_KEYS if ctx.get(k)
                },
            }
            if item is None:
                app["items"].append(item_payload)
            else:
                item.update(item_payload)
            self._recompute_app(app)

    def _recompute_app(self, app: dict[str, Any]) -> None:
        items = app.get("items", [])
        verified = sum(1 for i in items if i.get("state") == ST_VERIFIED)
        pending = sum(1 for i in items if i.get("state") in (ST_PENDING, ST_UNRESOLVED))
        conflict = sum(1 for i in items if i.get("state") == ST_CONFLICT)
        early = sum(1 for i in items if (i.get("early_confirmation") or {}).get("allowed"))
        app["summary"] = {
            "total": len(items), "verified": verified,
            "pending": pending, "conflict": conflict, "early_confirmable": early,
        }
        if len(items) and verified == len(items):
            app["status"] = "completed"
        elif verified:
            app["status"] = "partial_completed"
        else:
            app["status"] = "in_progress"

    def _refresh_application_view(self, app: dict[str, Any]) -> dict[str, Any]:
        """用编目条目最新状态刷新申请视图（原编号/范围始终可见）。"""
        for item in app.get("items", []):
            entry = store.find("catalog", int(item["catalog_id"])) if item.get("catalog_id") else None
            if entry is None:
                item["catalog_missing"] = True
                continue
            mig = entry.get("migration") or {}
            item["catalog_status"] = entry.get("status")
            item["citation_status"] = entry.get("citation_status") or "legacy"
            item["原编号"] = entry.get("原馆藏编号") or entry.get("古籍编号") or item.get("原编号")
            item["classification"] = entry.get("分类号") or item.get("classification")
            if mig.get("status"):
                item["state"] = mig["status"]
                item["state_label"] = STATUS_LABELS.get(mig["status"], mig["status"])
                item["receipt_no"] = mig.get("receipt_no") or item.get("receipt_no")
            item["early_confirmation"] = self.early_confirmation_verdict(
                status=item.get("state") or entry.get("citation_status") or "legacy",
                app_no=app["application_no"],
                item_context={"require_all_mappings_verified": app.get("require_all_mappings_verified")},
            )
        self._recompute_app(app)
        return app

    def early_confirmation_verdict(
        self, *, status: str, app_no: str, item_context: dict[str, Any]
    ) -> dict[str, Any]:
        """沿原申请判定该条目能否确证先行办理。"""
        app = next((a for a in store.rows(APPLICATIONS_KEY) if a.get("application_no") == app_no), None)
        allow_partial = True
        require_all = False
        if app is not None:
            allow_partial = bool(app.get("allow_partial_confirmation", True))
            require_all = bool(app.get("require_all_mappings_verified", False))
        if isinstance(item_context, dict):
            allow_partial = bool(item_context.get("allow_partial_confirmation", allow_partial))
            require_all = bool(item_context.get("require_all_mappings_verified", require_all))

        if status == ST_VERIFIED:
            if require_all or not allow_partial:
                return {
                    "allowed": False,
                    "can_confirm_first": False,
                    "reason": "原申请要求整体映射核对完成后才能提交，本条目虽已核实仍须等待申请内全部条目",
                }
            return {
                "allowed": True,
                "can_confirm_first": True,
                "reason": "本条目已有可靠实物身份（迁移回执已核实），且原申请允许确证条目先办理，可先确认并继续编目审核",
            }
        return {
            "allowed": False,
            "can_confirm_first": False,
            "reason": STATUS_LABELS.get(status, status)
            + "：尚无可靠古籍身份，不能按回执确认实际古籍；保留为可办理审核事项，核对映射后再先行确认",
        }

    # ------------------------------------------------------------------
    # 迁移台账看板与存量依赖核对
    # ------------------------------------------------------------------
    def board(self) -> dict[str, Any]:
        entries = store.rows("catalog")
        items: list[dict[str, Any]] = []
        dependency: dict[str, dict[str, Any]] = {}
        counts = {"total": len(entries), "legacy": 0, ST_VERIFIED: 0, ST_PENDING: 0,
                  ST_CONFLICT: 0, ST_UNRESOLVED: 0}
        actionable: list[dict[str, Any]] = []
        for entry in entries:
            status = entry.get("citation_status") or "legacy"
            if status == "legacy":
                counts["legacy"] += 1
            else:
                counts[status] = counts.get(status, 0) + 1
            old_no = str(entry.get("原馆藏编号") or entry.get("古籍编号") or "")
            receipt_no = (entry.get("migration") or {}).get("receipt_no")
            row = {
                "catalog_id": entry["id"],
                "entry_id": entry["id"],
                "编目条目ID": entry["id"],
                "catalog_status": entry.get("status"),
                "原馆藏编号": old_no,
                "original_collection_no": old_no,
                "分类号": entry.get("分类号", ""),
                "classification": entry.get("分类号", ""),
                "主题词": entry.get("主题词", ""),
                "编目员": entry.get("编目员", ""),
                "citation_status": status,
                "citation_status_label": STATUS_LABELS.get(status, status),
                "receipt_no": receipt_no,
                "stable_book_id": entry.get("stable_book_id"),
                "stable_ref": entry.get("stable_ref"),
                "identity_pending_reason": entry.get("identity_pending_reason", ""),
                "confirmation_application_no": entry.get("confirmation_application_no", ""),
            }
            items.append(row)
            if status != ST_VERIFIED:
                actionable.append(
                    {
                        **row,
                        "suggested_action": "核对原馆藏编号与实际古籍记录（提供原书登记回执或指定古籍记录）后签发核实回执",
                        "action_endpoint": f"POST /api/catalog/{entry['id']}/migration/verify",
                    }
                )
            if old_no:
                dep = dependency.setdefault(
                    old_no,
                    {"old_collection_no": old_no, "catalog_ids": [], "classification": set(),
                     "resolution": None},
                )
                dep["catalog_ids"].append(entry["id"])
                if entry.get("分类号"):
                    dep["classification"].add(str(entry["分类号"]))
        dependencies = []
        for old_no, dep in dependency.items():
            resolution = registry.resolve_identity(collection_no=old_no)
            dependencies.append(
                {
                    "old_collection_no": old_no,
                    "catalog_ids": dep["catalog_ids"],
                    "classification": sorted(dep["classification"]),
                    "candidate_count": len(resolution["candidates"]),
                    "candidates": resolution["candidates"],
                    "number_changes": resolution["number_changes"],
                    "conflict": resolution["conflict"],
                    "reliable_identity": resolution["reliable_identity"],
                    "pending_changes": resolution["pending_changes"],
                }
            )
        apps = self.list_applications()
        return {
            "ok": True,
            "counts": counts,
            "summary": {
                "迁移完成": counts[ST_VERIFIED],
                "待核实": counts[ST_PENDING] + counts[ST_UNRESOLVED],
                "冲突": counts[ST_CONFLICT],
                "未迁移旧文本": counts["legacy"],
                "可办理审核事项": len(actionable),
            },
            "items": items,
            "actionable_items": actionable,
            "dependencies": dependencies,
            "applications": [
                {
                    "application_no": a["application_no"],
                    "status": a["status"],
                    "summary": a["summary"],
                    "scope": a["scope"],
                }
                for a in apps
            ],
        }

    # ------------------------------------------------------------------
    # 内部构造辅助
    # ------------------------------------------------------------------
    def _fingerprint(self, ctx: dict[str, Any]) -> str:
        parts = []
        for key in _RECEIPT_KEYS + _BOOK_ID_KEYS + ("confirm_mapping",):
            value = ctx.get(key)
            if value not in (None, ""):
                parts.append(f"{key}={value}")
        return "|".join(parts)

    def _build_receipt(
        self, *, entry: dict[str, Any], cid: int, receipt_no: str, round_no: int,
        app_no: str, item_no: Any, operator: str, status: str,
        candidate: dict[str, Any] | None, basis: str, reason: str,
        resolution: dict[str, Any], stable_citation: dict[str, Any] | None,
        remark: str, evidence: dict[str, Any],
    ) -> dict[str, Any]:
        old_no = str(entry.get("原馆藏编号") or entry.get("古籍编号") or "")
        title = candidate.get("书名") if candidate else None
        if status == ST_VERIFIED:
            message = (
                f"编目引用迁移回执 {receipt_no}：编目条目 {cid}（分类号 {entry.get('分类号', '')}）"
                f"的实物引用已由旧馆藏编号 {old_no} 迁移为稳定古籍引用"
                f"{candidate.get('book_ref') if candidate else ''}《{title or ''}》，"
                f"核对依据：{basis}。审核可按本回执确认实际古籍。"
            )
        elif status == ST_CONFLICT:
            message = (
                f"编目引用迁移回执 {receipt_no}：编目条目 {cid} 原编号 {old_no} 归属存在冲突，"
                f"未自动绑定古籍（{reason}）。请馆员核对后通过迁移核实入口裁决，条目仍可办理审核。"
            )
        else:
            message = (
                f"编目引用迁移回执 {receipt_no}：编目条目 {cid} 已受理迁移，原馆藏编号 {old_no} "
                f"与分类号 {entry.get('分类号', '')}、主题词均原样保留；{reason}。"
                "该条目作为可办理审核事项保留，取得原书登记回执或馆员核对后可完成稳定绑定。"
            )
        return {
            "receipt_no": receipt_no,
            "回执编号": receipt_no,
            "receipt_type": "catalog_citation_migration",
            "类型": "编目引用迁移回执",
            "round": round_no,
            "catalog_id": cid,
            "catalog_entry_id": cid,
            "编目条目ID": cid,
            "application_no": app_no or None,
            "申请编号": app_no or None,
            "item_no": item_no,
            "original_collection_no": old_no,
            "原馆藏编号": old_no,
            "classification": entry.get("分类号", ""),
            "分类号": entry.get("分类号", ""),
            "subjects": entry.get("主题词", ""),
            "主题词": entry.get("主题词", ""),
            "summary": entry.get("摘要", ""),
            "编目员": entry.get("编目员", ""),
            "verification_status": status,
            "核实状态": STATUS_LABELS[status],
            "status_label": STATUS_LABELS[status],
            "verified": status == ST_VERIFIED,
            "basis": basis,
            "reason": reason,
            "resolved_book": _book_brief(candidate),
            "citation": stable_citation,
            "identity_resolution": {
                "candidates": resolution.get("candidates", []),
                "number_changes": [
                    {k: c.get(k) for k in ("change_no", "old_collection_no", "new_collection_no", "status")}
                    for c in resolution.get("number_changes", [])
                ],
                "conflict": resolution.get("conflict"),
                "ambiguous": resolution.get("ambiguous"),
            },
            "evidence": {
                k: v for k, v in evidence.items()
                if k in _RECEIPT_KEYS + _BOOK_ID_KEYS + ("confirm_mapping", "remark", "note")
            },
            "remark": remark,
            "issued_at": now_text(),
            "issued_by": operator,
            "message": message,
        }


def registry_receipt(book: dict[str, Any]) -> str:
    return str(book.get("登记回执编号") or book.get("registration_receipt_no") or "").strip()


migration_service = CatalogMigrationService()


# 模块级语义别名，便于其他服务/测试直接导入调用。
def migrate_citation(catalog_id: int | str, context: dict[str, Any] | None = None):
    """迁移单条编目条目实物引用并返回 ``(entry, message, receipt)``。"""
    return migration_service.migrate_entry(catalog_id, context or {})


def verify_citation(catalog_id: int | str, context: dict[str, Any] | None = None):
    """馆员人工核对并绑定稳定古籍引用。"""
    return migration_service.verify_entry(catalog_id, context or {})


def get_migration_receipt(receipt_no: str) -> dict[str, Any] | None:
    return migration_service.get_receipt(receipt_no)


def migration_board() -> dict[str, Any]:
    return migration_service.board()


def legacy_catalog_submission(payload: dict[str, Any]) -> dict[str, Any]:
    return migration_service.legacy_submission(payload)
