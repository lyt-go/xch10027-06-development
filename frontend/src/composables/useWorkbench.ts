import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
  loadStationMap,
  loadRedTidePanel,
  loadHandoverContinuation,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

// 需要凭证的续办类动作：确认送达时由值班长选择原班受理号或代理交接回执通道。
const PARAM_ACTIONS: Record<string, { prompt: string; paramKey: string; label: string }[]> = {
  确认送达: [
    { prompt: '原班通道：输入本次上传受理号', paramKey: '受理号', label: '用受理号确认送达（原班旧号）' },
    { prompt: '代理通道：输入停站交接回执编号', paramKey: '交接回执', label: '用交接回执确认送达（代理接续）' },
  ],
}

export function useWorkbench(moduleKey: string) {
  const meta = moduleMeta(moduleKey)
  const rows = ref<EntryRow[]>([])
  const total = ref(0)
  const errorMessage = ref('')
  const filters = ref<Record<string, string>>({})
  const filterFields = meta.fields.slice(0, 3)
  const createFields = meta.createFields ?? meta.fields
  const showCreate = ref(false)
  const creating = ref(false)
  const createValues = ref<Record<string, string>>({})

  // 跨模块面板数据
  const stationMapData = ref<any>(null)
  const redTideData = ref<any>(null)
  const redTideRisk = ref<string>('low')

  // 停站交接接续办理面板
  const handoverReceipt = ref('')
  const continuation = ref<any>(null)

  const stats = computed(() => {
    // 停站交接：待受理 / 已受理（含已关闭）/ 待处理
    if (meta.key === 'station_handover') {
      return [
        { label: meta.metrics[0], value: total.value },
        { label: meta.metrics[1], value: rows.value.filter((row) => row.status === '已受理' || row.status === '已关闭').length },
        { label: meta.metrics[2], value: rows.value.filter((row) => row.status === '待受理').length },
      ]
    }
    // 水质监测：数据总数 / 待上传（含已采集待传）/ 已上传
    if (meta.key === 'water_quality') {
      return [
        { label: meta.metrics[0], value: total.value },
        { label: meta.metrics[1], value: rows.value.filter((row) => ['已采集', '待上传'].includes(String(row.status))).length },
        { label: meta.metrics[2], value: rows.value.filter((row) => row.status === '已上传').length },
      ]
    }
    return [
      { label: meta.metrics[0], value: total.value },
      { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
      {
        label: meta.metrics[2],
        value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
      },
    ]
  })

  const stationChains = computed(() => {
    if (meta.key !== 'station_register' || !rows.value.length) return []
    const qualityCount = rows.value.reduce((sum, r) => sum + (Number(r._link_quality) || 0), 0)
    const nutrientCount = rows.value.reduce((sum, r) => sum + (Number(r._link_nutrient) || 0), 0)
    const redtideCount = rows.value.reduce((sum, r) => sum + (Number(r._link_redtide) || 0), 0)
    return [
      { label: '水质监测', value: qualityCount + '条', detail: '站点→水质→营养盐→赤潮' },
      { label: '营养盐监测', value: nutrientCount + '条', detail: '营养盐富集化分析' },
      { label: '赤潮预警', value: redtideCount + '条', detail: '赤潮风险等级关联' },
      { label: '站点总数', value: rows.value.length + '个', detail: '运行中/已建站/待建站' },
    ]
  })

  const statusSummary = computed(() =>
    meta.statuses.map((status) => ({
      status,
      count: rows.value.filter((row) => String(row.status) === status).length,
    })),
  )

  function extractCrossLinks(row: EntryRow): string[] {
    const links: string[] = []
    const prefix = '_link_'
    for (const key of Object.keys(row)) {
      if (key.startsWith(prefix) && row[key] !== undefined) {
        const label = key.replace(prefix, '')
        links.push(`${label}: ${row[key]}`)
      }
    }
    return links.length ? links : ['—']
  }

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
    createValues.value = Object.fromEntries(createFields.map((field) => [field, '']))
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
      const params = await collectActionParams(action, row)
      if (params === null) return // 值班长取消了凭证输入
      const result = await applyAction(meta.key, Number(row.id), action, params)
      if (!result.ok) throw new Error(result.message)
      await reload()
      if (meta.key === 'water_quality' && continuation.value) {
        await loadContinuation(handoverReceipt.value)
      }
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '操作失败'
    }
  }

  // 确认送达必须带凭证：原班给受理号，代理站给交接回执，二选一。
  async function collectActionParams(
    action: string,
    row: EntryRow,
  ): Promise<Record<string, string> | null> {
    const rules = PARAM_ACTIONS[action]
    if (!rules) return {}
    const channel = window.prompt(
      `请选择「${action}」的办理通道：\n` +
        rules.map((rule, idx) => `${idx + 1}. ${rule.label}`).join('\n') +
        '\n\n输入 1 或 2（取消则不发送）：',
      '1',
    )
    if (channel === null) return null
    const rule = channel.trim() === '2' ? rules[1] : rules[0]
    const credential = window.prompt(
      `${rule.prompt}（水样 ${row['水样编号'] ?? row.id}）：`,
      String(row[rule.paramKey === '受理号' ? '上传受理号' : '交接回执'] ?? ''),
    )
    if (credential === null) return null
    if (!credential.trim()) {
      errorMessage.value = `${rule.paramKey}不能为空，${action}未发送`
      return null
    }
    return { [rule.paramKey]: credential.trim() }
  }

  async function loadContinuation(receipt?: string) {
    const code = (receipt ?? handoverReceipt.value).trim()
    if (!code) {
      errorMessage.value = '请输入停站交接回执编号'
      return
    }
    errorMessage.value = ''
    try {
      handoverReceipt.value = code
      continuation.value = await loadHandoverContinuation(code)
      await reload()
    } catch (error) {
      continuation.value = null
      errorMessage.value = error instanceof Error ? error.message : '接续办理资料读取失败'
    }
  }

  async function loadPanelData() {
    if (meta.key === 'station_register') {
      try {
        stationMapData.value = await loadStationMap()
      } catch { /* 面板数据可选加载 */ }
    }
    if (meta.key === 'red_tide_alert') {
      try {
        redTideData.value = await loadRedTidePanel()
        const risk = redTideData.value?.overall_risk
        redTideRisk.value = risk === '高' ? 'high' : risk === '中' ? 'medium' : 'low'
      } catch { /* 面板数据可选加载 */ }
    }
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

  onMounted(() => {
    reload()
    loadPanelData()
  })

  return {
    meta,
    rows,
    total,
    errorMessage,
    filters,
    filterFields,
    showCreate,
    creating,
    createValues,
    createFields,
    stationMapData,
    redTideData,
    redTideRisk,
    handoverReceipt,
    continuation,
    stats,
    stationChains,
    statusSummary,
    extractCrossLinks,
    resetFilters,
    exportRows,
    openCreate,
    submitCreate,
    runAction,
    loadContinuation,
    reload,
  }
}