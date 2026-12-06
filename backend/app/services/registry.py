"""古籍登记身份服务：为编目引用提供可核对的古籍身份与馆藏编号迁移台账。

旧契约里编目条目只保存 ``古籍编号`` 文本（馆藏编号）。编号可能在登记端
被馆员确认更换，因此稳定引用必须指向永不更换的古籍记录主键（book.id），
而旧编号、登记回执与编号变更单共同构成“原编号 -> 实际古籍记录”的可核对链路。

本服务只读取 ``book`` 模块记录，并把编号变更单保存在内部集合
``_mig:number_changes`` 中（不计入 20 个业务模块）。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.store import store

NUMBER_CHANGES_KEY = f"{store.INTERNAL_PREFIX}number_changes"

#: 编号变更单状态
CHANGE_ACCEPTED = "已受理"
CHANGE_CONFIRMED = "已确认"
CHANGE_REJECTED = "已驳回"
ACTIVE_CHANGE_STATUSES = (CHANGE_ACCEPTED, CHANGE_CONFIRMED)


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def date_tag() -> str:
    return datetime.now().strftime("%Y%m%d")


def _next_serial(rows: list[dict[str, Any]], prefix: str) -> int:
    """根据已有单号 ``PREFIX-YYYYMMDD-####`` 计算当日下一个序号。"""
    tag = date_tag()
    pattern = re.compile(rf"^{re.escape(prefix)}-{tag}-(\d+)$")
    best = 0
    for row in rows:
        no = str(row.get("change_no") or row.get("application_no") or row.get("receipt_no") or "")
        match = pattern.match(no)
        if match:
            best = max(best, int(match.group(1)))
    return best + 1


def receipt_no_of(book: dict[str, Any]) -> str:
    return str(
        book.get("登记回执编号")
        or book.get("registration_receipt_no")
        or ""
    ).strip()


class BookRegistryService:
    """古籍登记侧的身份核对与馆藏编号迁移。"""

    # ------------------------------------------------------------------
    # 登记回执
    # ------------------------------------------------------------------
    def find_book_by_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        receipt_no = str(receipt_no or "").strip()
        if not receipt_no:
            return None
        for book in store.rows("book"):
            if receipt_no_of(book) == receipt_no:
                return book
        return None

    def issue_receipt(self, book: dict[str, Any], operator: str = "") -> str:
        """在古籍确认时签发原书登记回执（直接写入当前 book 记录，随模块事务持久化）。"""
        existing = receipt_no_of(book)
        if existing:
            return existing
        receipt_no = f"REG-{int(book.get('id', 0)):04d}-{date_tag()}"
        book["登记回执编号"] = receipt_no
        book["registration_receipt_no"] = receipt_no
        book["登记回执馆藏编号"] = str(book.get("馆藏编号") or "")
        book["登记确认时间"] = now_text()
        if operator:
            book["登记确认员"] = operator
        return receipt_no

    # ------------------------------------------------------------------
    # 馆藏编号变更（编号迁移）
    # ------------------------------------------------------------------
    def list_number_changes(self, status: str | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(NUMBER_CHANGES_KEY))
        if status:
            rows = [r for r in rows if r.get("status") == status]
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return rows

    def get_number_change(self, change_no: str) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows(NUMBER_CHANGES_KEY) if r.get("change_no") == change_no),
            None,
        )

    def create_number_change(
        self,
        *,
        old_collection_no: str,
        new_collection_no: str,
        book_id: int | str | None = None,
        reason: str = "",
        operator: str = "",
        status: str = CHANGE_ACCEPTED,
        confirm: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        """登记一笔馆藏编号迁移申请（登记端受理）。

        返回 ``(变更单, 错误信息)``；成功时错误信息为空。
        """
        old_no = str(old_collection_no or "").strip()
        new_no = str(new_collection_no or "").strip()
        if not old_no:
            return None, "缺少原馆藏编号，无法登记编号迁移"
        if not new_no:
            return None, "缺少更换后的实际编号"
        if old_no == new_no:
            return None, f"新编号与原编号均为 {old_no}，无需迁移"

        book = self._locate_book(old_no=old_no, book_id=book_id)
        if book is None:
            return None, f"原馆藏编号 {old_no} 在古籍登记中没有可核对的古籍记录"
        if book_id not in (None, "") and int(book_id) != int(book["id"]):
            return None, f"指定古籍记录 #{book_id} 与原编号 {old_no} 的登记记录不一致"

        # 新编号不能已被另一册占用。
        for other in store.rows("book"):
            if int(other.get("id", 0)) == int(book["id"]):
                continue
            if str(other.get("馆藏编号") or "").strip() == new_no:
                return None, f"新编号 {new_no} 已被古籍《{other.get('书名', '')}》占用，不能更换"

        with store.edit(NUMBER_CHANGES_KEY) as changes:
            serial = _next_serial(changes, "BNC")
            change_no = f"BNC-{date_tag()}-{serial:04d}"
            record = {
                "change_no": change_no,
                "编号迁移单号": change_no,
                "book_id": int(book["id"]),
                "book_ref": f"BOOK-{int(book['id']):04d}",
                "book_title": book.get("书名", ""),
                "old_collection_no": old_no,
                "原馆藏编号": old_no,
                "new_collection_no": new_no,
                "新馆藏编号": new_no,
                "reason": reason or "馆员确认新登记并更换实际编号",
                "operator": operator or book.get("登记员") or "",
                "status": CHANGE_CONFIRMED if confirm else status or CHANGE_ACCEPTED,
                "created_at": now_text(),
                "confirmed_at": now_text() if confirm else None,
                "applied_to_book": bool(confirm),
            }
            changes.append(record)

        if confirm:
            self._apply_number_to_book(int(book["id"]), old_no, new_no, change_no, operator)
            record["status"] = CHANGE_CONFIRMED
        return record, ""

    def confirm_number_change(self, change_no: str, operator: str = "") -> tuple[dict[str, Any] | None, str]:
        """馆员确认编号变更：把古籍记录的当前馆藏编号切换为新编号并保留别名历史。"""
        change = self.get_number_change(change_no)
        if change is None:
            return None, f"编号迁移单 {change_no} 不存在"
        if change.get("status") == CHANGE_CONFIRMED:
            return change, ""
        book_id = int(change["book_id"])
        self._apply_number_to_book(
            book_id,
            str(change["old_collection_no"]),
            str(change["new_collection_no"]),
            change_no,
            operator or str(change.get("operator") or ""),
        )
        with store.edit(NUMBER_CHANGES_KEY) as changes:
            target = next((r for r in changes if r.get("change_no") == change_no), None)
            if target is not None:
                target["status"] = CHANGE_CONFIRMED
                target["confirmed_at"] = now_text()
                target["applied_to_book"] = True
                if operator:
                    target["confirmed_by"] = operator
        return self.get_number_change(change_no), ""

    def _apply_number_to_book(
        self, book_id: int, old_no: str, new_no: str, change_no: str, operator: str
    ) -> None:
        with store.edit("book") as books:
            book = next((b for b in books if int(b.get("id", 0)) == book_id), None)
            if book is None:
                return
            aliases = book.setdefault("number_aliases", [])
            if old_no and not any(
                isinstance(a, dict) and a.get("collection_no") == old_no for a in aliases
            ):
                aliases.append(
                    {
                        "collection_no": old_no,
                        "changed_to": new_no,
                        "change_no": change_no,
                        "changed_at": now_text(),
                        "operator": operator,
                    }
                )
            history = book.setdefault("馆藏编号历史", [])
            history.append(
                {
                    "from": old_no,
                    "to": new_no,
                    "change_no": change_no,
                    "at": now_text(),
                    "operator": operator,
                }
            )
            book["馆藏编号"] = new_no
            book["原馆藏编号"] = old_no

    def _locate_book(self, *, old_no: str, book_id: int | str | None) -> dict[str, Any] | None:
        books = store.rows("book")
        if book_id not in (None, ""):
            return next((b for b in books if int(b.get("id", 0)) == int(book_id)), None)
        exact = [b for b in books if str(b.get("馆藏编号") or "").strip() == old_no]
        if len(exact) == 1:
            return exact[0]
        # 当前编号已切换时，沿已登记的变更单回查。
        changes = [
            c for c in store.rows(NUMBER_CHANGES_KEY)
            if str(c.get("old_collection_no") or "").strip() == old_no
        ]
        ids = {int(c["book_id"]) for c in changes if c.get("book_id") is not None}
        alias_books = [b for b in books if int(b.get("id", 0)) in ids]
        if len(alias_books) == 1:
            return alias_books[0]
        return exact[0] if exact else (alias_books[0] if alias_books else None)

    # ------------------------------------------------------------------
    # 身份核对：原编号 / 登记回执 -> 稳定古籍记录
    # ------------------------------------------------------------------
    def resolve_identity(
        self,
        collection_no: str = "",
        receipt_no: str = "",
        *,
        book_id: int | str | None = None,
    ) -> dict[str, Any]:
        """核对一个馆藏引用对应的实际古籍记录。

        返回候选列表与可靠性判定；**不会**在多候选/冲突时替调用方猜测。
        """
        no = str(collection_no or "").strip()
        rno = str(receipt_no or "").strip()
        books = list(store.rows("book"))
        changes = [
            c for c in store.rows(NUMBER_CHANGES_KEY)
            if (not no or str(c.get("old_collection_no") or "").strip() == no)
            and c.get("status") in ACTIVE_CHANGE_STATUSES
        ]
        changes_for_no = [c for c in changes if str(c.get("old_collection_no") or "").strip() == no]

        candidates: list[dict[str, Any]] = []
        seen: set[int] = set()

        def add(book: dict[str, Any], reason: str, change: dict[str, Any] | None = None) -> None:
            bid = int(book.get("id", 0))
            if bid in seen:
                return
            seen.add(bid)
            aliases = [
                a.get("collection_no")
                for a in book.get("number_aliases", [])
                if isinstance(a, dict) and a.get("collection_no")
            ]
            candidates.append(
                {
                    "book_id": bid,
                    "stable_ref": f"book://{bid}",
                    "book_ref": f"BOOK-{bid:04d}",
                    "书名": book.get("书名", ""),
                    "著者": book.get("著者", ""),
                    "版本年代": book.get("版本年代", ""),
                    "当前馆藏编号": book.get("馆藏编号", ""),
                    "原馆藏编号": book.get("原馆藏编号", ""),
                    "编号别名": aliases,
                    "登记回执编号": receipt_no_of(book),
                    "match_reason": reason,
                    "number_change_no": change.get("change_no") if change else None,
                    "number_change_status": change.get("status") if change else None,
                    "status": book.get("status", ""),
                }
            )

        receipt_book = self.find_book_by_receipt(rno) if rno else None
        if receipt_book is not None:
            add(receipt_book, "registration_receipt", None)

        if book_id not in (None, ""):
            specified = next(
                (b for b in books if int(b.get("id", 0)) == int(book_id)), None
            )
            if specified is not None:
                add(specified, "explicit_book_id", None)

        if no:
            for book in books:
                if str(book.get("馆藏编号") or "").strip() == no:
                    add(book, "current_collection_no", None)
            for change in changes_for_no:
                book = next(
                    (b for b in books if int(b.get("id", 0)) == int(change["book_id"])),
                    None,
                )
                if book is not None:
                    add(book, "number_change", change)
            # 回执上记录的登记时编号也能把旧编号连到该册。
            for book in books:
                if str(book.get("登记回执馆藏编号") or "").strip() == no:
                    add(book, "registration_receipt_original_no", None)

        pending_changes = [c for c in changes_for_no if c.get("status") == CHANGE_ACCEPTED]
        confirmed_changes = [c for c in changes_for_no if c.get("status") == CHANGE_CONFIRMED]
        receipt_link_ok = False
        if receipt_book is not None and no:
            receipt_orig = str(receipt_book.get("登记回执馆藏编号") or "").strip()
            receipt_link_ok = (
                receipt_orig == no
                or str(receipt_book.get("馆藏编号") or "").strip() == no
                or any(
                    c.get("book_id") == receipt_book.get("id")
                    and str(c.get("old_collection_no") or "").strip() == no
                    for c in changes_for_no
                )
            )

        ambiguous = len(candidates) > 1
        conflict = ambiguous or bool(pending_changes)
        # 仅当存在唯一候选、且没有受理中的编号迁移冲突时，编号文本本身才算可靠身份。
        number_only_reliable = len(candidates) == 1 and not pending_changes
        return {
            "ok": True,
            "query_collection_no": no,
            "query_receipt_no": rno,
            "candidates": candidates,
            "matches": candidates,
            "number_changes": changes_for_no,
            "receipt_match": candidates[0] if receipt_book is not None and candidates else None,
            "receipt_book_id": int(receipt_book["id"]) if receipt_book else None,
            "receipt_link_ok": receipt_link_ok,
            "ambiguous": ambiguous,
            "conflict": conflict,
            "pending_changes": [c.get("change_no") for c in pending_changes],
            "confirmed_changes": [c.get("change_no") for c in confirmed_changes],
            "number_only_reliable": number_only_reliable,
            "reliable_identity": bool(receipt_book is not None and receipt_link_ok)
            or number_only_reliable
            or (len(candidates) == 1 and bool(confirmed_changes) and not pending_changes),
        }


registry = BookRegistryService()
