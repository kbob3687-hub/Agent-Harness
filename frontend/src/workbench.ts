export const families: Record<string, string> = {
  kit: '现场物料', meal: '驻场午餐', ride: '夜间返程', venue: '场地押金',
  print: '印刷', receipt: '电子回执', shipping: '寄件', mail: '寄件',
}

export const modeNames: Record<string, string> = {
  template: '补贴离线演示', auto: '自动路由', tool_agent: '多步追证',
  hybrid: '混合检索', scoped_bm25: '限域 BM25', scoped_rag: '限域公平 RAG',
  flat_rag: '扁平 RAG', rag: '普通 RAG', bare: '裸模型',
}

export const blindModes = ['bare', 'rag', 'scoped_bm25', 'hybrid'] as const

export const errorMessage = (error: unknown) => error instanceof Error ? error.message : '操作失败'
export const timestamp = (value?: string | null) => value ? value.replace('T', ' ') : '-'
export const chinaTime = (value: string) => value ? (value.length === 16 ? value + ':00' : value) + '+08:00' : ''

export function clockInput(value?: string | null) {
  if (!value || !/(Z|[+-]\d{2}:\d{2})$/.test(value)) return ''
  const ms = Date.parse(value)
  return Number.isFinite(ms) ? new Date(ms + 8 * 3600000).toISOString().slice(0, 19) : ''
}

export function queryDateLabel(value: string) {
  const local = clockInput(value)
  if (!local) return '设置日期'
  const date = local.slice(0, 10).replaceAll('-', '/')
  return local === '2026-11-22T10:00:00' ? date : date + ' ' + local.slice(11)
}
