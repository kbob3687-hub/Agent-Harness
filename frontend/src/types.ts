export interface ActorInfo {
  label: string;
  member: string[];
  owner: string[];
}

export interface SpaceInfo {
  name: string;
  owner: string;
}

export interface ReleaseInfo {
  seq: number;
  name: string;
  manifest_sha: string;
}

export interface DemoPreset {
  id: string;
  title: string;
  tag: string;
  actor: string;
  workspace: string;
  as_of: string;
  question: string;
  mode?: string;
}

export interface MetaResponse {
  actors: Record<string, ActorInfo>;
  spaces: Record<string, SpaceInfo>;
  releases: ReleaseInfo[];
  available_releases: string[];
  has_api_key: boolean;
  presets: DemoPreset[];
  db_path: string;
}

export interface RawSourceSpan {
  id: number;
  source: string;
  digest: string;
  start_offset: number;
  end_offset: number;
  quote: string;
  approved_by?: string | null;
}

export interface DocumentSource {
  doc_id: string;
  title: string;
  path: string;
  content: string;
  start_offset?: number;
  end_offset?: number;
}

export interface ResolvedCitation {
  ref: string;
  doc: string;
  title: string;
  space: string;
  space_name: string;
  family: string;
  body: string;
  amount: number | null;
  starts: string | null;
  ends: string | null;
  replaces: string | null;
  source_type: string;
  source_weight: number;
  source_label: string;
  feishu_url?: string | null;
  feishu_revision?: number | null;
  visibility: string;
  recorded_on: string;
  digest: string;
  raw_source: RawSourceSpan | null;
  document: DocumentSource | null;
}

export interface TraceEvent {
  step: string;
  [key: string]: unknown;
}

export interface AskResult {
  status: string;
  answer: string;
  citations?: string[];
  decisive_citations?: string[];
  advisory_citations?: string[];
  outdated_feedback_pending?: boolean;
  family?: string;
  amount?: number | null;
  unit?: string | null;
  space?: string;
  renderer?: string;
  model_status?: string;
  ticket?: number;
  owner?: string;
  auto_route?: {
    path?: string;
    reason?: string;
  };
  [key: string]: unknown;
}

export interface AskResponse {
  run_id: string;
  request: Record<string, unknown>;
  result: AskResult;
  events: TraceEvent[];
  resolved_citations: ResolvedCitation[];
  model_scope: ModelScope;
}

interface ModelScope {
  calls: number;
  sent: number;
  unreadable: number;
  outside_project: number | null;
}

export interface TicketItem {
  id: number;
  space: string;
  space_name: string;
  family: string;
  proposal: string;
  owner: string;
  status: string;
  release_name: string | null;
  kind: string;
  is_owner: boolean;
  evidence_refs: string[];
  run_ids: string[];
  evidence?: { ref: string; title: string; body: string }[];
  report_count?: number;
  reports?: { run_id: string; note: string; reported_at: string; reporter: string }[];
}

export interface FeishuChange {
  id: number;
  title: string;
  url: string;
  kind: 'added' | 'modified' | 'deleted';
  before: string | null;
  after: string | null;
  from_revision: number;
  to_revision: number;
  to_observed: string;
  operators: { display: string }[];
  review: {
    candidate: number;
    state: RawCandidate['state'];
    approved_by: string | null;
    published_by: string | null;
    effective_from: string | null;
  }[];
}

export interface FeishuFeed {
  documents: { id: string; title: string; url: string; revision: number }[];
  changes: FeishuChange[];
  pending_events: number;
}

export interface KnowledgeItem {
  ref: string;
  doc: string;
  title: string;
  space: string;
  space_name: string;
  family: string;
  body: string;
  amount: number | null;
  starts: string | null;
  ends: string | null;
  win_starts: string | null;
  win_ends: string | null;
  replaces: string | null;
  source_type: string;
  visibility: string;
  recorded_on: string;
  release_name: string;
  state: 'active' | 'superseded' | 'upcoming' | 'expired' | 'proposal' | 'withdrawn';
}

export interface RawSample {
  name: string;
  default_workspace: string;
  artifact: string;
  content: string;
  claims_count: number;
  claims: Array<{
    ref: string;
    start: number;
    end: number;
    quote: string;
    project?: string | null;
    signal?: string;
    speaker?: string | null;
    proposed_effective_from?: string | null;
    topic_hint?: string | null;
  }>;
}

export interface RawCandidate {
  id: number;
  space: string;
  space_name: string;
  source: string;
  digest: string;
  start_offset: number;
  end_offset: number;
  quote: string;
  extraction: {
    ref?: string;
    signal?: string;
    speaker?: string;
    project?: string;
    proposed_effective_from?: string;
    effective_candidate?: string | null;
    topic_hint?: string;
    question?: string;
    evidence?: string;
    verification?: { status: string; text: string };
    suggested_rule?: string;
    suggested_family?: string;
    target_ref?: string;
    suggested_amount?: number | null;
    suggested_unit?: string;
  };
  imported_by: string;
  state: 'pending' | 'approved' | 'published' | 'rejected';
  revision: number;
  approval: {
    project?: string;
    family?: string;
    effective_from?: string;
    body?: string;
    amount?: number | null;
    unit?: string | null;
    replaces?: string | null;
    operation?: "parallel" | "replace" | "withdraw";
    conditions?: Record<string, string>;
    source_type?: "sop" | "policy" | "minutes" | "chat" | "case";
  } | null;
  approved_by: string | null;
  published_ref: string | null;
  is_owner: boolean;
  full_text: string;
  regression?: { question: string; answer: string; run_id: string };
}

export interface EvalSummaryResponse {
  blind_eval: {
    seal_sha256: string;
    modes: Record<string, Record<string, number>>;
    bare_addendum?: { added_after_original_three_group_run: boolean };
  } | null;
  auto_route: { regressions?: { passed: number; total: number }; auto?: { median_ms: number }; fast_median_ms?: number } | null;
  synonym_ablation: Partial<Record<'scoped_bm25' | 'hybrid', { top3: number; total: number }>> | null;
}

export interface CompareResultItem {
  mode: string;
  run_id?: string;
  result?: AskResult;
  events?: TraceEvent[];
  model_scope?: ModelScope;
  error?: string;
}
