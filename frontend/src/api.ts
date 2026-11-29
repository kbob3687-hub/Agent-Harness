import type {
  AskResponse,
  CompareResultItem,
  EvalSummaryResponse,
  FeishuFeed,
  KnowledgeItem,
  MetaResponse,
  RawCandidate,
  RawSample,
  TicketItem,
} from './types';

let sessionApiKey = '';

export function setSessionApiKey(key: string) {
  sessionApiKey = key.trim();
}

export function getSessionApiKey(): string {
  return sessionApiKey;
}

async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (!headers.has('Content-Type') && options.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (sessionApiKey) {
    headers.set('X-DeepSeek-Key', sessionApiKey);
  }
  const resp = await fetch(url, { ...options, headers });
  const data = await resp.json().catch(() => null);
  if (!resp.ok) {
    throw new Error(typeof data?.detail === 'string' ? data.detail : `请求失败 (${resp.status})`);
  }
  if (!data) throw new Error('后端未返回 JSON，请检查本地服务。');
  return data as T;
}

export const api = {
  getMeta: () => request<MetaResponse>('/api/meta'),

  getFeishuChanges: (actor: string, workspace: string, change?: number) =>
    request<FeishuFeed>('/api/feishu/changes?' + new URLSearchParams(
      change === undefined ? { actor, workspace } : { actor, workspace, change: String(change) },
    )),

  bindFeishuDocument: (actor: string, workspace: string, url: string) =>
    request<{ document: string; title: string; revision: number; indexed_blocks: number; subscribed: boolean }>('/api/feishu/documents', {
      method: 'POST', body: JSON.stringify({ actor, workspace, url }),
    }),

  stageFeishuChange: (actor: string, workspace: string, change: number) =>
    request<{ result: { candidates: number[] } }>(`/api/feishu/changes/${change}/stage`, {
      method: 'POST', body: JSON.stringify({ actor, workspace }),
    }),

  ask: (payload: {
    actor: string;
    workspace: string | null;
    question: string;
    as_of: string;
    release: string | null;
    mode: string;
    continue_from: string | null;
  }) =>
    request<AskResponse>('/api/ask', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  feedback: (payload: { actor: string; run_id: string; proposal?: string; kind?: 'outdated' }) =>
    request<{ run_id: string; result: Record<string, unknown> }>('/api/feedback', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getTickets: (actor: string) =>
    request<{ tickets: TicketItem[] }>(`/api/tickets?actor=${encodeURIComponent(actor)}`),

  dismissFeedback: (actor: string, ticketId: number) =>
    request<{ status: string }>(`/api/tickets/${ticketId}/dismiss`, {
      method: 'POST',
      body: JSON.stringify({ actor }),
    }),

  publishTicket: (payload: { actor: string; ticket_id: number; release: string }) =>
    request<{ run_id: string; result: Record<string, unknown> }>('/api/publish', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getKnowledge: (actor: string, as_of: string, release: string | null) => {
    const params = new URLSearchParams({ actor, as_of });
    if (release) params.set('release', release);
    return request<{ release: { seq: number; name: string }; as_of: string; items: KnowledgeItem[] }>(
      `/api/knowledge?${params.toString()}`
    );
  },

  getReviewSamples: () => request<{ samples: RawSample[] }>('/api/review/samples'),

  getReviewCandidates: (actor: string, workspace?: string) => {
    const params = new URLSearchParams({ actor });
    if (workspace) params.set('workspace', workspace);
    return request<{ candidates: RawCandidate[]; status: string }>(
      `/api/review/candidates?${params.toString()}`
    );
  },

  stageSample: (payload: { actor: string; workspace: string; sample_name: string }) =>
    request<{ run_id: string; result: Record<string, unknown> }>('/api/review/stage-sample', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  stageSource: (payload: { actor: string; workspace: string; filename: string; content: string }) =>
    request<{ run_id: string; result: Record<string, unknown> }>('/api/review/stage-source', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  approveCandidate: (payload: {
    actor: string;
    candidate: number;
    family: string;
    effective_from: string;
    rule_text?: string;
    project?: string;
    replaces?: string;
    amount?: number | null;
    unit?: string;
  }) =>
    request<{ run_id: string; result: Record<string, unknown> }>('/api/review/approve', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  decideFeedback: (payload: { actor: string; candidate: number; revision: number; decision: 'approve' | 'reject' }) =>
    request<{ result: Record<string, unknown> }>('/api/review/feedback-decision', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  publishCandidate: (payload: { actor: string; candidate: number; revision: number }) =>
    request<{ run_id: string; result: Record<string, unknown> }>('/api/review/publish', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getEvalSummary: () => request<EvalSummaryResponse>('/api/eval/summary'),

  runCompare: (payload: {
    actor: string;
    workspace: string;
    as_of: string;
    release: string | null;
    question: string;
    modes: string[];
  }) =>
    request<{ comparisons: CompareResultItem[] }>('/api/eval/compare', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};
