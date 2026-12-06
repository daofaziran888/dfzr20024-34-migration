# 古籍数字化修复管理平台

图书馆登记古籍、管理修复工序与扫描批次，追踪每册从入库到数字化的全流程。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 古籍登记 | `book` | 古籍 | 书名、著者、版本年代 |
| 修复工序 | `restore` | 修复单 | 古籍编号、损坏描述、修复方案 |
| 纸页检测 | `paper_test` | 检测记录 | 古籍编号、页号、纤维成分 |
| 扫描批次 | `scan_batch` | 扫描批 | 古籍编号、扫描页数、分辨率 |
| 版本比对 | `version_diff` | 比对记录 | 古籍编号、对照版本、异文条数 |
| 库房管理 | `storage` | 库房位置 | 库房编号、架号、层号 |
| 调阅记录 | `lend` | 调阅单 | 古籍编号、调阅人、调阅目的 |
| 专家鉴定 | `expert` | 鉴定单 | 古籍编号、鉴定领域、指派专家 |
| 损坏报告 | `damage` | 损坏记录 | 古籍编号、损坏类型、发现日期 |
| 数字发布 | `publish` | 数字版本 | 古籍编号、文件大小、开放范围 |
| 编目扩展 | `catalog` | 编目条目 | 古籍编号、分类号、主题词 |
| 读者反馈 | `feedback` | 反馈记录 | 古籍编号、反馈内容、反馈人 |
| 经费项目 | `grant` | 项目档案 | 项目名称、经费来源、金额 |
| 展览策划 | `exhibit` | 展览活动 | 展览主题、展品数量、开展日期 |
| 保险登记 | `insurance` | 保险单 | 古籍编号、保险公司、保额 |
| 释读记录 | `transcript` | 释读稿 | 古籍编号、原文段落、释读结果 |
| 温湿度监控 | `temp_monitor` | 环境数据 | 库房编号、记录时间、温度 |
| 缩微拍摄 | `microfilm` | 缩微胶卷 | 古籍编号、胶卷编号、拍摄帧数 |
| 装帧修复 | `bind_repair` | 装帧记录 | 古籍编号、装帧类型、修复材料 |
| 应急方案 | `emergency` | 应急记录 | 方案名称、适用场景、演练日期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 编目引用迁移（旧馆藏编号文本 → 稳定古籍引用）

编目模块的引用契约分两版并存，迁移采用**只增不毁、证据核对、回执可查、逐条续办**：

- 旧契约（v1）：编目条目只保存 `古籍编号` 文本（馆藏编号）。旧登记窗/旧客户端继续
  `POST /api/catalog` 提交原编号时照常建档，响应 `entry.compatibility_receipt`
  给出可读的「旧登记窗兼容回执」，原编号、分类号、主题词全部原样保留。
- 新契约（v2）：稳定引用指向古籍登记的不可变记录主键（`book://{book_id}` /
  `BOOK-{id}`）。新客户端在 `values` 里带 `稳定引用`（或 `book_id`）提交时，
  服务端当场核对古籍身份与随附编号链路；身份不存在或不一致一律拒绝建档。
- 存量迁移：`POST /api/catalog/{id}/citation-migration`（别名
  `/api/catalog/{id}/migrate`、`/api/catalog-migration/entries/{id}/migrate`，
  也可用通用动作 `POST /api/catalog/{id}/actions` 且 `action="迁移实物引用"`）。
  返回 `receipt`（编目引用迁移回执，含 `receipt_no`、核实状态、命中的稳定古籍、
  先行办理判定）。核对依据可以是原书登记回执 `evidence.registration_receipt_no`、
  馆员指定 `evidence.book_id`，或唯一且无受理中变更冲突的编号匹配。
  多候选、受理中的编号迁移冲突、映射缺失时只签发 `pending_verification` /
  `conflict` / `unresolved` 回执，**绝不自动猜测绑定**。
- 冲突裁决：登记端 `POST /api/book/{book_id}/number-change` 受理编号更换，
  `POST /api/book-number-changes/{change_no}/confirm` 确认并把古籍当前编号
  切换为新号、旧号进入 `number_aliases`；馆员用
  `POST /api/catalog/{id}/migration/verify` 凭回执或指定古籍记录完成绑定。
  已核实回执的条目可用动作 `按迁移回执确认`（或
  `POST /api/catalog/{id}/actions`）完成编目审核；无可靠身份的条目仍保留在
  迁移看板的 `actionable_items` 中，常规 `提交确认 / 提交编目条目` 审核不中断。
- 原申请台账：`POST /api/catalog-migration/applications` 登记含多条目的原申请
  （`scope` 始终记录每条的原编号与分类号，`allow_partial_confirmation` 默认
  允许确证条目先办理）；`GET /api/catalog-migration/applications/{no}` 查看
  逐条状态与 `early_confirmation` 判定；
  `POST /api/catalog-migration/applications/{no}/process` 中断后按原申请续办；
  `POST /api/catalog-migration/legacy-submissions` 供旧窗口一次提交同册多条目。
- 核对与看板：`GET /api/catalog-migration/board`（别名 `/api/catalog/migration/board`）
  汇总迁移计数、存量编号依赖核对与可办理事项；
  `GET /api/catalog-migration/identity?collection_no=&receipt_no=` 提供登记侧
  可核对身份；`GET /api/catalog-migration/receipts/{receipt_no}` 回查回执。
- 幂等与持久化：同一 `idempotency_key` 或同一确认申请的同一 `(申请号, item_no)`
  不会生成两份编目记录；迁移状态、回执与申请台账保存在 SQLite 内部集合
  `_mig:catalog_receipts`、`_mig:catalog_applications`、`_mig:number_changes`
  （不计入 20 个业务模块计数），每个条目/行项独立提交，进程重启或客户端回滚后
  原编号与分类信息不丢、未完成项可继续处理，且不会跨古籍误绑定。

前端在编目工作台提供「引用迁移台账」按钮与每行「迁移实物引用」入口，
弹窗中可填登记回执/古籍 ID 完成核对并展示回执。

