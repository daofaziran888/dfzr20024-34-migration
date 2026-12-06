<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button
          v-if="isCatalog"
          class="btn"
          data-testid="catalog-migration-board"
          type="button"
          @click="openBoard"
        >
          引用迁移台账
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
      <span v-if="isCatalog" class="legend-item migration-legend">
        引用迁移：已核实 {{ migrationCounts.verified }} / 待核实 {{ migrationCounts.pending }} / 冲突 {{ migrationCounts.conflict }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>
            {{ row.status }}
            <span
              v-if="isCatalog && citationBadge(row)"
              class="cite-badge"
              :class="`cite-${String(row.citation_status || 'legacy')}`"
              :data-testid="`cite-badge-${row.id}`"
            >
              {{ citationBadge(row) }}
            </span>
          </td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
            <button
              v-if="isCatalog"
              class="link migration-link"
              type="button"
              :data-testid="`migrate-row-${row.id}`"
              @click="openMigrate(row)"
            >
              迁移实物引用
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 编目引用迁移弹窗：核对实物引用并取得迁移回执 -->
    <div v-if="migrateModal.show" class="modal-backdrop" data-testid="migrate-modal" @click.self="closeMigrate">
      <div class="modal migration-modal">
        <h3>迁移实物引用 · 编目条目 #{{ migrateRow?.id }}</h3>
        <div class="migrate-scope" data-testid="migrate-scope">
          <p><span>原馆藏编号：</span><strong>{{ migrateRow?.['古籍编号'] || '—' }}</strong></p>
          <p><span>分类号：</span>{{ migrateRow?.['分类号'] || '—' }}　<span>主题词：</span>{{ migrateRow?.['主题词'] || '—' }}</p>
          <p v-if="migrateRow?.confirmation_application_no">
            <span>原确认申请：</span>{{ String(migrateRow.confirmation_application_no) }}
          </p>
        </div>

        <label class="create-field">
          <span>原书登记回执编号（有实物回执时填写，可直接核实真实册）</span>
          <input v-model="migrateForm.receiptNo" data-testid="migrate-receipt-no" placeholder="如 REG-0001-20260501" />
        </label>
        <label class="create-field">
          <span>实际古籍记录 ID（馆员核对后指定，如 1）</span>
          <input v-model="migrateForm.bookId" data-testid="migrate-book-id" placeholder="稳定引用 book://ID" />
        </label>
        <label class="check-field">
          <input v-model="migrateForm.confirmMapping" type="checkbox" data-testid="migrate-confirm-mapping" />
          <span>我已核对原编号与古籍登记记录唯一对应（无多候选/受理中变更冲突）</span>
        </label>

        <p v-if="migrateError" class="error-text" data-testid="migrate-error">{{ migrateError }}</p>

        <div v-if="migrateReceipt" class="receipt-panel" data-testid="migration-receipt">
          <h4>编目引用迁移回执 <span class="receipt-no">{{ migrateReceipt.receipt_no }}</span></h4>
          <p class="receipt-status">
            核实状态：
            <span class="cite-badge" :class="`cite-${migrateReceipt.verification_status}`">
              {{ migrateReceipt.核实状态 || migrateReceipt.status_label || migrateReceipt.verification_status }}
            </span>
          </p>
          <p v-if="migrateReceipt.resolved_book">
            实际古籍：{{ migrateReceipt.resolved_book.book_ref }}《{{ migrateReceipt.resolved_book.书名 }}》
            （{{ migrateReceipt.resolved_book.stable_ref }}）
          </p>
          <p v-if="migrateReceipt.basis">核对依据：{{ migrateReceipt.basis }}</p>
          <p v-if="migrateReceipt.reason" class="receipt-reason">{{ migrateReceipt.reason }}</p>
          <p class="receipt-message">{{ migrateReceipt.message }}</p>
          <p v-if="migrateReceipt.early_confirmation">
            先行办理判定：{{ migrateReceipt.early_confirmation.allowed ? '允许确证条目先确认' : '暂不允许先确认' }}
            （{{ migrateReceipt.early_confirmation.reason }}）
          </p>
        </div>

        <div class="page-actions">
          <button class="btn" type="button" @click="closeMigrate">关闭</button>
          <button
            class="btn"
            type="button"
            data-testid="migrate-verify-submit"
            :disabled="migrateLoading"
            @click="submitVerify"
          >
            {{ migrateLoading ? '核对中…' : '馆员核对并绑定' }}
          </button>
          <button
            class="btn primary"
            type="button"
            data-testid="migrate-submit"
            :disabled="migrateLoading"
            @click="submitMigrate"
          >
            {{ migrateLoading ? '迁移中…' : '迁移并取得回执' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 迁移台账看板：新版本核对与存量依赖 -->
    <div v-if="boardModal.show" class="modal-backdrop" data-testid="migration-board-modal" @click.self="closeBoard">
      <div class="modal board-modal">
        <h3>编目引用迁移台账</h3>
        <p v-if="boardLoading">正在核对新版本与存量依赖…</p>
        <p v-if="boardError" class="error-text">{{ boardError }}</p>
        <template v-if="boardData">
          <div class="board-chips">
            <span class="board-chip">编目条目 {{ boardData.counts.total }}</span>
            <span class="board-chip ok">已核实 {{ boardData.counts.verified || 0 }}</span>
            <span class="board-chip warn">待核实 {{ (boardData.counts.pending_verification || 0) + (boardData.counts.unresolved || 0) }}</span>
            <span class="board-chip conflict">冲突 {{ boardData.counts.conflict || 0 }}</span>
            <span class="board-chip">未迁移旧文本 {{ boardData.counts.legacy || 0 }}</span>
          </div>

          <h4>可办理审核事项（无可靠身份的条目保留）</h4>
          <ul class="board-list" data-testid="board-actionable">
            <li v-for="item in boardData.actionable_items" :key="`act-${item.catalog_id}`">
              <span class="board-item-main">
                #{{ item.catalog_id }} 原编号 {{ String(item.原馆藏编号 || item.original_collection_no) }}
                ｜分类号 {{ String(item.分类号) }}
                ｜<span class="cite-badge" :class="`cite-${String(item.citation_status)}`">{{ String(item.citation_status_label) }}</span>
              </span>
              <button class="link" type="button" :data-testid="`board-go-migrate-${item.catalog_id}`"
                @click="goMigrateFromBoard(Number(item.catalog_id))">去迁移核对</button>
            </li>
            <li v-if="!boardData.actionable_items.length" class="empty-state">没有待核实条目</li>
          </ul>

          <h4>存量编号依赖核对</h4>
          <ul class="board-list" data-testid="board-dependencies">
            <li v-for="dep in boardData.dependencies" :key="`dep-${String(dep.old_collection_no)}`">
              <span class="board-item-main">
                {{ String(dep.old_collection_no) }} → {{ dep.candidate_count }} 个候选古籍记录
                <span v-if="dep.conflict" class="cite-badge cite-conflict">存在冲突/受理中变更</span>
                <span v-else-if="dep.reliable_identity" class="cite-badge cite-verified">身份可靠</span>
                ｜关联条目 {{ (dep.catalog_ids as number[]).join(', ') }}
                ｜分类 {{ (dep.classification as string[]).join('、') || '—' }}
              </span>
            </li>
          </ul>

          <h4>原迁移申请</h4>
          <ul class="board-list" data-testid="board-applications">
            <li v-for="app in boardData.applications" :key="`app-${String(app.application_no)}`">
              <span class="board-item-main">
                {{ String(app.application_no) }} ｜状态 {{ String(app.status) }}
                ｜已核实 {{ Number((app.summary as Record<string, number>)?.verified || 0) }}/{{ Number((app.summary as Record<string, number>)?.total || 0) }}
              </span>
            </li>
            <li v-if="!boardData.applications.length" class="empty-state">暂无迁移申请</li>
          </ul>
        </template>
        <div class="page-actions">
          <button class="btn primary" type="button" data-testid="board-close" @click="closeBoard">关闭台账</button>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import {
  fetchMigrationBoard,
  migrateCatalogCitation,
  verifyCatalogCitation,
  type MigrationBoard,
  type MigrationReceipt,
  type MigrationStatus,
} from '@/api/catalog-migration'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const isCatalog = computed(() => props.moduleKey === 'catalog')
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

const CITE_LABELS: Record<string, string> = {
  verified: '稳定引用已核实',
  pending_verification: '映射待核实',
  conflict: '归属冲突',
  unresolved: '无登记记录',
  legacy: '旧编号文本',
}

function citationBadge(row: EntryRow): string {
  if (!isCatalog.value) return ''
  const status = String(row.citation_status || 'legacy')
  return CITE_LABELS[status] || status
}

const migrationCounts = computed(() => {
  const counts = { verified: 0, pending: 0, conflict: 0 }
  for (const row of rows.value) {
    const status = String(row.citation_status || 'legacy')
    if (status === 'verified') counts.verified += 1
    else if (status === 'conflict') counts.conflict += 1
    else if (status === 'pending_verification' || status === 'unresolved') counts.pending += 1
  }
  return counts
})

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

// ---------------- 编目引用迁移 ----------------
const migrateModal = ref({ show: false })
const migrateRow = ref<EntryRow | null>(null)
const migrateForm = ref({ receiptNo: '', bookId: '', confirmMapping: false })
const migrateLoading = ref(false)
const migrateError = ref('')
const migrateReceipt = ref<MigrationReceipt | null>(null)

function openMigrate(row: EntryRow) {
  migrateRow.value = row
  migrateForm.value = { receiptNo: '', bookId: '', confirmMapping: false }
  migrateError.value = ''
  migrateReceipt.value = null
  migrateModal.value.show = true
}

function closeMigrate() {
  migrateModal.value.show = false
  migrateRow.value = null
  migrateReceipt.value = null
  migrateError.value = ''
}

function migrationContext(operator: string) {
  return {
    registrationReceiptNo: migrateForm.value.receiptNo.trim(),
    bookId: migrateForm.value.bookId.trim(),
    confirmMapping: migrateForm.value.confirmMapping,
    operator,
  }
}

async function submitMigrate() {
  if (!migrateRow.value) return
  migrateLoading.value = true
  migrateError.value = ''
  try {
    const result = await migrateCatalogCitation(Number(migrateRow.value.id), migrationContext('编目员'))
    if (!result.ok) throw new Error(result.message)
    migrateReceipt.value = result.receipt ?? result.migration_receipt ?? null
    await reload()
    const refreshed = rows.value.find((item) => Number(item.id) === Number(migrateRow.value?.id))
    if (refreshed) migrateRow.value = refreshed
  } catch (error) {
    migrateError.value = error instanceof Error ? error.message : '迁移失败'
  } finally {
    migrateLoading.value = false
  }
}

async function submitVerify() {
  if (!migrateRow.value) return
  migrateLoading.value = true
  migrateError.value = ''
  try {
    const result = await verifyCatalogCitation(Number(migrateRow.value.id), migrationContext('主任编目师'))
    if (!result.ok) throw new Error(result.message)
    migrateReceipt.value = result.receipt ?? result.migration_receipt ?? null
    await reload()
    const refreshed = rows.value.find((item) => Number(item.id) === Number(migrateRow.value?.id))
    if (refreshed) migrateRow.value = refreshed
  } catch (error) {
    migrateError.value = error instanceof Error ? error.message : '核对绑定失败'
  } finally {
    migrateLoading.value = false
  }
}

const boardModal = ref({ show: false })
const boardData = ref<MigrationBoard | null>(null)
const boardLoading = ref(false)
const boardError = ref('')

async function openBoard() {
  boardModal.value.show = true
  boardLoading.value = true
  boardError.value = ''
  boardData.value = null
  try {
    boardData.value = await fetchMigrationBoard()
  } catch (error) {
    boardError.value = error instanceof Error ? error.message : '迁移台账读取失败'
  } finally {
    boardLoading.value = false
  }
}

function closeBoard() {
  boardModal.value.show = false
}

function goMigrateFromBoard(catalogId: number) {
  const row = rows.value.find((item) => Number(item.id) === catalogId)
  closeBoard()
  if (row) openMigrate(row)
  else errorMessage.value = `编目条目 ${catalogId} 不在当前清单，请刷新后再迁移`
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>

<style scoped>
.migration-legend {
  color: var(--brand, #1d4ed8);
  font-weight: 600;
}
.cite-badge {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.7;
  border: 1px solid var(--border, #d0d5dd);
  background: #f2f4f7;
  color: #475467;
  white-space: nowrap;
}
.cite-verified { background: #ecfdf3; border-color: #abefc6; color: #067647; }
.cite-pending_verification { background: #fffaeb; border-color: #fedf89; color: #b54708; }
.cite-conflict { background: #fef3f2; border-color: #fecdca; color: #b42318; }
.cite-unresolved { background: #f4f3ff; border-color: #d9d6fe; color: #5925dc; }
.cite-legacy { background: #f2f4f7; border-color: #e4e7ec; color: #475467; }
.migration-link { margin-left: 10px; font-weight: 600; }
.migration-modal { width: min(640px, 100%); }
.migrate-scope {
  background: #f8fafc;
  border: 1px solid var(--border, #e4e7ec);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 12px;
  font-size: 13px;
  line-height: 1.8;
}
.migrate-scope p { margin: 0; }
.migrate-scope span { color: var(--muted, #667085); }
.check-field {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  font-size: 13px;
  margin: 10px 0;
}
.check-field input { margin-top: 3px; }
.receipt-panel {
  margin-top: 14px;
  border: 1px solid #abefc6;
  background: #f6fef9;
  border-radius: 8px;
  padding: 12px 14px;
  font-size: 13px;
  line-height: 1.7;
}
.receipt-panel h4 { margin: 0 0 6px; font-size: 14px; }
.receipt-no { color: #067647; font-family: ui-monospace, monospace; }
.receipt-panel p { margin: 4px 0; }
.receipt-reason { color: #b54708; }
.receipt-message { color: #344054; }
.board-modal { width: min(760px, 100%); }
.board-chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 16px; }
.board-chip {
  border: 1px solid var(--border, #e4e7ec);
  border-radius: 999px;
  padding: 3px 12px;
  font-size: 12px;
  background: #fff;
}
.board-chip.ok { background: #ecfdf3; border-color: #abefc6; color: #067647; }
.board-chip.warn { background: #fffaeb; border-color: #fedf89; color: #b54708; }
.board-chip.conflict { background: #fef3f2; border-color: #fecdca; color: #b42318; }
.board-list { list-style: none; margin: 0 0 14px; padding: 0; }
.board-list li {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
  border: 1px solid var(--border, #e4e7ec);
  border-radius: 8px;
  padding: 8px 12px;
  margin-bottom: 6px;
  font-size: 13px;
  background: #fff;
}
.board-item-main { flex: 1; }
</style>
