/** 编目引用迁移接口：稳定古籍引用、迁移回执、原申请台账与身份核对。 */
import { request } from './client'

export type MigrationStatus =
  | 'verified'
  | 'pending_verification'
  | 'conflict'
  | 'unresolved'
  | 'legacy'

export interface MigrationReceipt {
  receipt_no: string
  回执编号?: string
  receipt_type?: string
  类型?: string
  catalog_id: number
  application_no?: string | null
  申请编号?: string | null
  item_no?: number | string | null
  original_collection_no: string
  原馆藏编号?: string
  classification?: string
  分类号?: string
  subjects?: string
  主题词?: string
  verification_status: MigrationStatus
  核实状态?: string
  status_label?: string
  verified: boolean
  basis?: string
  reason?: string
  resolved_book?: {
    book_id: number
    stable_ref: string
    book_ref: string
    书名: string
    当前馆藏编号?: string
    登记回执编号?: string
  } | null
  citation?: Record<string, unknown> | null
  early_confirmation?: {
    allowed: boolean
    can_confirm_first?: boolean
    reason: string
  }
  issued_at?: string
  issued_by?: string
  message: string
  [key: string]: unknown
}

export interface MigrationResult {
  ok: boolean
  message: string
  entry?: Record<string, unknown>
  receipt?: MigrationReceipt | null
  migration_receipt?: MigrationReceipt | null
  receipt_no?: string | null
}

export interface MigrationBoard {
  ok: boolean
  counts: Record<string, number>
  summary: Record<string, number>
  items: Array<Record<string, unknown>>
  actionable_items: Array<Record<string, unknown>>
  dependencies: Array<Record<string, unknown>>
  applications: Array<Record<string, unknown>>
}

async function postJson<T>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) throw new Error(`接口返回 ${response.status}，迁移操作未完成`)
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}，数据读取失败`)
  return (await response.json()) as T
}

/** 迁移单条编目条目实物引用，取得编目引用迁移回执。 */
export function migrateCatalogCitation(
  catalogId: number,
  context: {
    registrationReceiptNo?: string
    bookId?: number | string
    applicationNo?: string
    itemNo?: number | string
    operator?: string
    confirmMapping?: boolean
    note?: string
  } = {},
): Promise<MigrationResult> {
  const body: Record<string, unknown> = { operator: context.operator }
  if (context.applicationNo) body.application_no = context.applicationNo
  if (context.itemNo !== undefined) body.item_no = context.itemNo
  if (context.note) body.remark = context.note
  const evidence: Record<string, unknown> = {}
  if (context.registrationReceiptNo) evidence.registration_receipt_no = context.registrationReceiptNo
  if (context.bookId !== undefined && context.bookId !== '') evidence.book_id = context.bookId
  if (context.confirmMapping) body.confirm_mapping = true
  if (Object.keys(evidence).length) body.evidence = evidence
  return postJson<MigrationResult>(`/api/catalog/${catalogId}/citation-migration`, body)
}

/** 馆员人工核对/裁决映射冲突并完成稳定绑定。 */
export function verifyCatalogCitation(
  catalogId: number,
  context: {
    registrationReceiptNo?: string
    bookId?: number | string
    operator?: string
    note?: string
  } = {},
): Promise<MigrationResult> {
  const body: Record<string, unknown> = { operator: context.operator }
  if (context.note) body.note = context.note
  if (context.registrationReceiptNo) body.registration_receipt_no = context.registrationReceiptNo
  if (context.bookId !== undefined && context.bookId !== '') body.book_id = context.bookId
  return postJson<MigrationResult>(`/api/catalog/${catalogId}/migration/verify`, body)
}

export function fetchMigrationReceipt(receiptNo: string): Promise<{ ok: boolean; receipt: MigrationReceipt }> {
  return getJson(`/api/catalog-migration/receipts/${encodeURIComponent(receiptNo)}`)
}

export function fetchMigrationBoard(): Promise<MigrationBoard> {
  return getJson<MigrationBoard>('/api/catalog-migration/board')
}

export function fetchMigrationApplication(applicationNo: string): Promise<{ ok: boolean; application: Record<string, unknown> }> {
  return getJson(`/api/catalog-migration/applications/${encodeURIComponent(applicationNo)}`)
}
