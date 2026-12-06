"""编目引用迁移（旧馆藏编号文本契约 -> 稳定古籍引用契约）关键场景测试。

覆盖任务叙事中的验收链路：

* BK-0001 类旧编号与分类 K87 的同册两条目可独立审核；
* 第一条凭原书登记回执核实真实册并可先办理，第二条仅旧编号、映射待核实；
* 登记端编号迁移受理造成冲突时不自动猜测、不跨古籍误绑；
* 迁移回执可查、申请范围与原编号始终可见、中断可按原申请续办；
* 新客户端稳定引用必须核对身份，旧客户端旧编号得到可读兼容回执；
* 同一确认申请同一行项不得生成两份编目记录；
* 内部迁移台账不计入 20 个业务模块，存量 18 个基线测试不受影响。
"""
from __future__ import annotations

import json
import sqlite3
import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.store import store

client = TestClient(app)
SUFFIX = uuid.uuid4().hex[:8]


def post(path: str, payload: dict):
    resp = client.post(path, json=payload)
    assert resp.status_code == 200, (path, resp.status_code, resp.text)
    return resp.json()


def get(path: str):
    resp = client.get(path)
    assert resp.status_code == 200, (path, resp.status_code, resp.text)
    return resp.json()


def create_confirmed_book(collection_no: str) -> dict:
    """登记并确认一册古籍，返回带原书登记回执的记录。"""
    created = post("/api/book", {
        "values": {
            "书名": f"迁移场景古籍-{SUFFIX}",
            "著者": "测试著者",
            "版本年代": "清刻本",
            "馆藏编号": collection_no,
            "登记员": "测试登记员",
        }
    })
    assert created["ok"], created
    book_id = created["entry"]["id"]
    post(f"/api/book/{book_id}/actions", {"action": "提交确认"})
    confirmed = post(f"/api/book/{book_id}/actions", {"action": "提交古籍", "operator": "馆长"})
    assert confirmed["ok"], confirmed
    assert confirmed["entry"].get("登记回执编号"), confirmed["entry"]
    return confirmed["entry"]


def create_catalog_entry(old_no: str, classification: str, *, app_no: str, item_no: int,
                         subject: str = "迁移测试主题") -> dict:
    result = post("/api/catalog", {
        "values": {
            "古籍编号": old_no,
            "分类号": classification,
            "主题词": f"{subject}|{SUFFIX}",
            "摘要": f"迁移场景编目条目 {item_no}",
            "编目员": "刘编辑",
            "编目日期": "2026-12-06",
            "确认申请号": app_no,
            "item_no": item_no,
        },
        "client": "legacy-registration-window",
        "operator": "旧登记窗",
    })
    assert result["ok"], result
    return result["entry"]


def test_legacy_entry_gets_readable_compatibility_receipt():
    """旧客户端只输入旧馆藏编号：建档成功且返回可读兼容回执，原编号保留。"""
    old_no = f"BK-COMPAT-{SUFFIX}"
    result = post("/api/catalog", {
        "values": {"古籍编号": old_no, "分类号": "K87", "主题词": "兼容回执测试"},
        "client": "old-client",
    })
    assert result["ok"], result["message"]
    entry = result["entry"]
    assert entry["古籍编号"] == old_no
    receipt = entry["compatibility_receipt"]
    assert receipt["receipt_no"] and receipt["compatible"] is True
    assert receipt["original_collection_no"] == old_no
    assert "兼容回执" in result["message"] and old_no in result["message"]
    # 未知旧编号不阻断旧客户端受理（映射留给迁移核对）。
    migrated = post(f"/api/catalog/{entry['id']}/citation-migration", {})
    assert migrated["ok"]
    assert migrated["receipt"]["verification_status"] == "unresolved"


def test_new_client_stable_reference_identity_must_match():
    """新客户端提交稳定古籍引用必须核对身份；伪造/不一致均拒绝建档。"""
    good = post("/api/catalog", {
        "values": {"分类号": "K88", "主题词": "新契约测试", "稳定引用": {"book_id": 2}},
        "client": "new-client-v2",
    })
    assert good["ok"], good["message"]
    entry = good["entry"]
    assert entry["citation_status"] == "verified"
    assert entry["stable_ref"] == "book://2"
    assert entry["citation"]["identity_verified"] is True
    assert "身份已核对" in good["message"]

    bad = post("/api/catalog", {
        "values": {"分类号": "K89", "主题词": "伪造身份", "book_id": 999999},
    })
    assert bad["ok"] is False
    assert "不存在" in bad["message"] or "身份" in bad["message"]

    mismatch = post("/api/catalog", {
        "values": {"分类号": "K90", "主题词": "编号不一致", "book_id": 2, "古籍编号": "BK-WRONG-9"},
    })
    assert mismatch["ok"] is False and "不一致" in mismatch["message"]


def test_narrative_conflict_two_same_volume_entries():
    """核心叙事：同册两条目，回执条可先办，无回执条待核实，冲突最终可按回执确认。"""
    old_no = f"BK-0001-SCENE-{SUFFIX}"
    new_no = f"BK-NEW-SCENE-{SUFFIX}"
    app_no = f"CMA-SCENE-{SUFFIX}"

    book = create_confirmed_book(old_no)
    book_id = book["id"]
    receipt_no = book["登记回执编号"]

    # 登记端受理编号迁移（馆员正在确认新编号），形成迁移与审核冲突。
    change = post(f"/api/book/{book_id}/number-change", {
        "old_collection_no": old_no, "new_collection_no": new_no,
        "operator": "馆员周敏", "reason": "确认新登记并更换实际编号",
    })
    assert change["ok"], change
    assert change["change"]["status"] == "已受理"
    change_no = change["change_no"]

    # 老客户端提交同册两份可独立审核的旧编目条目，分类 K87。
    entry1 = create_catalog_entry(old_no, "K87", app_no=app_no, item_no=1, subject="大般若经")
    entry2 = create_catalog_entry(old_no, "K87", app_no=app_no, item_no=2, subject="同册复编")
    assert entry1["id"] != entry2["id"]
    assert entry1["古籍编号"] == old_no and entry1["分类号"] == "K87"

    # 第一条凭原书登记回执证明真实册 -> 已核实、可先确认。
    m1 = post(f"/api/catalog/{entry1['id']}/citation-migration", {
        "application_no": app_no, "item_no": 1, "operator": "刘编辑",
        "evidence": {"registration_receipt_no": receipt_no},
    })
    assert m1["ok"], m1["message"]
    r1 = m1["receipt"]
    assert r1["verification_status"] == "verified", r1
    assert r1["resolved_book"]["book_id"] == book_id
    assert r1["citation"]["stable_ref"] == f"book://{book_id}"
    assert r1["original_collection_no"] == old_no and r1["classification"] == "K87"
    assert r1["early_confirmation"]["allowed"] is True
    # 迁移不毁原字段。
    assert m1["entry"]["古籍编号"] == old_no
    assert m1["entry"]["分类号"] == "K87"
    assert "大般若经" in m1["entry"]["主题词"]

    # 相同请求幂等返回同一回执。
    m1_again = post(f"/api/catalog/{entry1['id']}/citation-migration", {
        "application_no": app_no, "item_no": 1,
        "evidence": {"registration_receipt_no": receipt_no},
    })
    assert m1_again["receipt"]["receipt_no"] == r1["receipt_no"]

    # 第二条只有旧编号且映射在冲突期未核实 -> 待核实，绝不自动绑定。
    m2 = post(f"/api/catalog/{entry2['id']}/citation-migration", {
        "application_no": app_no, "item_no": 2, "operator": "刘编辑",
    })
    assert m2["ok"]
    r2 = m2["receipt"]
    assert r2["verification_status"] == "pending_verification", r2
    assert r2["citation"] is None and m2["entry"].get("citation") is None
    assert r2["early_confirmation"]["allowed"] is False
    assert "受理" in r2["reason"] or "冲突" in r2["reason"]

    # 原申请视图：范围（原编号+分类）始终可见，行项状态独立。
    app_resp = get(f"/api/catalog-migration/applications/{app_no}")
    assert app_resp["ok"], app_resp
    app = app_resp["application"]
    assert len(app["items"]) == 2
    scope = {(s["catalog_id"], s["old_collection_no"], s["classification"]) for s in app["scope"]}
    assert (entry1["id"], old_no, "K87") in scope
    assert (entry2["id"], old_no, "K87") in scope
    states = {i["item_no"]: i["state"] for i in app["items"]}
    assert states[1] == "verified" and states[2] == "pending_verification"
    assert app["summary"]["early_confirmable"] == 1

    # 看板把第二条保留为可办理审核事项，且依赖核对显示冲突。
    board = get("/api/catalog-migration/board")
    actionable = {a["catalog_id"] for a in board["actionable_items"]}
    assert entry2["id"] in actionable
    dep = next(d for d in board["dependencies"] if d["old_collection_no"] == old_no)
    assert dep["conflict"] is True

    # 第一条沿回执先确认并继续编目审核。
    confirm1 = post(f"/api/catalog/{entry1['id']}/actions",
                    {"action": "按迁移回执确认", "operator": "主任编目师"})
    assert confirm1["ok"], confirm1.get("message")
    assert confirm1["entry"]["status"] == "已确认"
    assert confirm1["entry"]["审核依据回执"] == r1["receipt_no"]
    assert len(confirm1["entry"].get("confirmation_history", [])) >= 2

    # 第二条无可靠身份：不能按回执确认，但常规审核事项仍可办理。
    bad_receipt_confirm = post(f"/api/catalog/{entry2['id']}/actions",
                              {"action": "按迁移回执确认", "operator": "主任编目师"})
    assert bad_receipt_confirm["ok"] is False
    assert "回执" in bad_receipt_confirm["message"]
    submit2 = post(f"/api/catalog/{entry2['id']}/actions",
                   {"action": "提交确认", "operator": "刘编辑"})
    assert submit2["ok"] and submit2["entry"]["status"] == "待确认"

    # 登记端确认编号变更并实际换号，原编号进入别名历史。
    confirmed_change = post(f"/api/book-number-changes/{change_no}/confirm",
                           {"operator": "馆员周敏"})
    assert confirmed_change["ok"], confirmed_change.get("message")
    book_now = get(f"/api/book/{book_id}")
    assert book_now["馆藏编号"] == new_no
    assert any(a.get("collection_no") == old_no for a in book_now.get("number_aliases", []))

    # 馆员对第二条做人工核对（指定真实古籍记录），完成绑定。
    verify2 = post(f"/api/catalog/{entry2['id']}/migration/verify", {
        "book_id": book_id, "operator": "主任编目师",
    })
    assert verify2["ok"], verify2.get("message")
    r2b = verify2["receipt"]
    assert r2b["verification_status"] == "verified", r2b
    assert r2b["citation"]["book_id"] == book_id  # 未跨古籍误绑

    # 错误的古籍ID裁决必须失败且不改动既有绑定。
    bad_verify = post(f"/api/catalog/{entry2['id']}/migration/verify",
                      {"book_id": 999999, "operator": "x"})
    assert bad_verify["ok"] is False

    # 第二条最终可按回执确认实际古籍；原编号与分类始终可见。
    confirm2 = post(f"/api/catalog/{entry2['id']}/actions",
                    {"action": "按迁移回执确认", "operator": "主任编目师"})
    assert confirm2["ok"], confirm2.get("message")
    assert confirm2["entry"]["status"] == "已确认"
    assert confirm2["entry"]["古籍编号"] == old_no
    assert confirm2["entry"]["分类号"] == "K87"

    # 回执号可独立回查（模拟重启后凭回执审核）。
    receipt_get = get(f"/api/catalog-migration/receipts/{r2b['receipt_no']}")
    assert receipt_get["ok"] and receipt_get["receipt"]["verification_status"] == "verified"

    # 内部台账确实落 SQLite 文件（进程重启后可读）。
    con = sqlite3.connect(store.path)
    names = {row[0] for row in con.execute("SELECT name FROM modules")}
    con.close()
    assert "_mig:catalog_receipts" in names
    assert "_mig:catalog_applications" in names
    assert "_mig:number_changes" in names
    encoded = None
    con = sqlite3.connect(store.path)
    row = con.execute("SELECT records FROM modules WHERE name='_mig:catalog_receipts'").fetchone()
    con.close()
    ledger = json.loads(row[0])
    assert any(r.get("receipt_no") == r1["receipt_no"] for r in ledger)


def test_generic_action_endpoint_migration_action():
    """通用动作接口也支持“迁移实物引用”动作，证据随动作载荷提交。"""
    entry = create_catalog_entry("BK-0001", "K87", app_no=f"CMA-ACT-{SUFFIX}",
                                 item_no=1, subject="动作接口迁移")
    result = post(f"/api/catalog/{entry['id']}/actions", {
        "action": "迁移实物引用",
        "operator": "刘编辑",
        "evidence": {"registration_receipt_no": "REG-0001-20260501"},
    })
    assert result["ok"], result.get("message")
    assert result["entry"]["citation_status"] == "verified"
    assert result.get("receipt") is not None or result["entry"].get("migration", {}).get("receipt_no")


def test_same_confirmation_application_item_not_duplicated():
    """同一确认申请同一行项（或同一幂等键）重试不得生成两份编目记录。"""
    body = {"values": {
        "古籍编号": f"BK-DUP-{SUFFIX}", "分类号": "K77", "主题词": "幂等",
        "idempotency_key": f"REQ-{SUFFIX}",
    }}
    first = post("/api/catalog", body)
    second = post("/api/catalog", body)
    assert first["ok"] and second["ok"]
    assert first["entry"]["id"] == second["entry"]["id"]
    assert "未重复建档" in second["message"]

    app_no = f"CA-DUP-{SUFFIX}"
    item_body = {"values": {
        "古籍编号": f"BK-DUP2-{SUFFIX}", "分类号": "K78", "主题词": "行项幂等",
        "确认申请号": app_no, "item_no": "9",
    }}
    a = post("/api/catalog", item_body)
    b = post("/api/catalog", item_body)
    assert a["entry"]["id"] == b["entry"]["id"]


def test_legacy_batch_submission_and_resume():
    """旧窗口批量提交：多条目兼容回执 + 逐条迁移；申请可续办。"""
    app_no = f"CMA-BATCH-{SUFFIX}"
    result = post("/api/catalog-migration/legacy-submissions", {
        "application_no": app_no, "operator": "旧窗口",
        "entries": [
            {"item_no": 1, "values": {"古籍编号": "BK-0002", "分类号": "K204", "主题词": "批量一"}},
            {"item_no": 2, "values": {"古籍编号": f"BK-GHOST-{SUFFIX}", "分类号": "K300", "主题词": "批量二"}},
        ],
    })
    assert result["ok"], result.get("message")
    assert len(result["created"]) == 2
    states = {i["item_no"]: i["state"] for i in result["application"]["items"]}
    assert states[1] == "verified"          # BK-0002 与种子登记唯一对应
    assert states[2] == "unresolved"      # 幽灵编号不猜测
    resumed = post(f"/api/catalog-migration/applications/{app_no}/process", {})
    assert resumed["ok"] and resumed["application"]["application_no"] == app_no


def test_internal_ledgers_not_counted_as_modules():
    """迁移台账是内部集合：健康检查与概览仍为 20 个业务模块。"""
    health = get("/api/health")
    assert health["modules"] == 20
    overview = get("/api/overview")
    assert len(overview["modules"]) == 20
    snapshot = get("/api/cross/snapshot")
    assert len(snapshot["modules"]) == 20


def test_application_can_require_whole_mapping_before_early_confirm():
    """原申请若要求整体映射核对，则已核实的首条也不能先行确认（两种裁决都可查）。"""
    app_no = f"CMA-GATE-{SUFFIX}"
    entry = create_catalog_entry("BK-0002", "K204", app_no=app_no, item_no=1, subject="整体核对闸门")
    created = post("/api/catalog-migration/applications", {
        "application_no": app_no,
        "require_all_mappings_verified": True,
        "allow_partial_confirmation": False,
        "items": [{"catalog_id": entry["id"], "item_no": 1}],
    })
    assert created["ok"], created.get("message")
    app = created["application"]
    item = app["items"][0]
    # BK-0002 与种子登记唯一对应，迁移本身已核实绑定。
    assert item["state"] == "verified", item
    verdict = item["early_confirmation"]
    assert verdict["allowed"] is False
    assert "整体映射核对" in verdict["reason"]

    # 默认允许确证条目先办理的申请给出相反裁决。
    open_app_no = f"CMA-OPEN-{SUFFIX}"
    open_entry = create_catalog_entry("BK-0002", "K204", app_no=open_app_no, item_no=1, subject="允许先办")
    opened = post("/api/catalog-migration/applications", {
        "application_no": open_app_no,
        "items": [{"catalog_id": open_entry["id"], "item_no": 1}],
    })
    assert opened["ok"], opened.get("message")
    open_item = opened["application"]["items"][0]
    assert open_item["state"] == "verified"
    assert open_item["early_confirmation"]["allowed"] is True
