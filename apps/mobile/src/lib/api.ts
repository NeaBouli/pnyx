/**
 * api.ts — API Client για Ekklesia Mobile
 */
import type { ZkServerStatus } from "./zkSemaphoreCore";

const API_BASE = process.env.EXPO_PUBLIC_API_URL || "https://api.ekklesia.gr";
const API_MIRROR_BASE = process.env.EXPO_PUBLIC_API_MIRROR_URL || "https://mirror.204.168.165.143.nip.io";

export type ApiTransportMode = "primary" | "mirror_readonly";

export interface ApiTransportState {
  mode: ApiTransportMode;
  mirrorUrl: string | null;
}

type ApiTransportListener = (state: ApiTransportState) => void;

let apiTransportState: ApiTransportState = { mode: "primary", mirrorUrl: null };
const apiTransportListeners = new Set<ApiTransportListener>();

function setApiTransportState(next: ApiTransportState): void {
  if (apiTransportState.mode === next.mode && apiTransportState.mirrorUrl === next.mirrorUrl) {
    return;
  }
  apiTransportState = next;
  apiTransportListeners.forEach((listener) => listener(apiTransportState));
}

export function getApiTransportState(): ApiTransportState {
  return apiTransportState;
}

export function subscribeApiTransport(listener: ApiTransportListener): () => void {
  apiTransportListeners.add(listener);
  listener(apiTransportState);
  return () => {
    apiTransportListeners.delete(listener);
  };
}

export function resetApiTransportStateForTests(): void {
  setApiTransportState({ mode: "primary", mirrorUrl: null });
}

function shouldRetryOnMirror(res: Response): boolean {
  return res.status >= 500 || res.status === 408 || res.status === 429;
}

async function request<T>(
  path: string,
  options?: RequestInit,
  opts?: { mirrorFallback?: boolean },
): Promise<T> {
  const method = (options?.method || "GET").toUpperCase();
  const init = {
    headers: { "Content-Type": "application/json", ...options?.headers },
    ...options,
  };
  const allowMirror = opts?.mirrorFallback === true && method === "GET";

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, init);
    if (res.ok) {
      setApiTransportState({ mode: "primary", mirrorUrl: null });
    }
  } catch (primaryError) {
    if (!allowMirror) throw primaryError;
    res = await fetch(`${API_MIRROR_BASE}${path}`, init);
    if (res.ok) {
      setApiTransportState({ mode: "mirror_readonly", mirrorUrl: API_MIRROR_BASE });
    }
  }

  if (!res.ok && allowMirror && shouldRetryOnMirror(res)) {
    res = await fetch(`${API_MIRROR_BASE}${path}`, init);
    if (res.ok) {
      setApiTransportState({ mode: "mirror_readonly", mirrorUrl: API_MIRROR_BASE });
    }
  }

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
  return res.json();
}

// ─── Identity ───────────────────────────────────────────────────────────────

export interface VerifyResponse {
  success: boolean;
  public_key_hex: string;
  private_key_hex: string;
  nullifier_hash: string;
  message: string;
}

export async function verifyIdentity(
  phoneNumber: string,
  ageGroup?: string,
  region?: string,
  genderCode?: string
): Promise<VerifyResponse> {
  return request<VerifyResponse>("/api/v1/identity/verify", {
    method: "POST",
    body: JSON.stringify({
      phone_number: phoneNumber,
      age_group: ageGroup || null,
      region: region || null,
      gender_code: genderCode || null,
    }),
  });
}

export async function checkIdentityStatus(
  nullifierHash: string
): Promise<{
  status: string;
  created_at: string | null;
  region_locked: boolean;
  periferia_id: number | null;
  dimos_id: number | null;
}> {
  return request("/api/v1/identity/status", {
    method: "POST",
    body: JSON.stringify({ nullifier_hash: nullifierHash }),
  });
}

export interface ProfileLocationResponse {
  success: boolean;
  periferia_id: number | null;
  dimos_id: number | null;
  region_locked: boolean;
}

export async function updateIdentityLocation(payload: {
  nullifier_hash: string;
  periferia_id: number | null;
  dimos_id: number | null;
  signature_hex: string;
}): Promise<ProfileLocationResponse> {
  return request<ProfileLocationResponse>("/api/v1/identity/profile/location", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

// ─── Bills ──────────────────────────────────────────────────────────────────

export interface Bill {
  id: string;
  title_el: string;
  pill_el: string | null;
  pill_en?: string | null;
  summary_short_el?: string | null;
  summary_short_en?: string | null;
  summary_long_el?: string | null;
  summary_long_en?: string | null;
  ai_summary_reviewed?: boolean;
  status: string;
  submitted_at: string;
  party_votes_parliament: Record<string, string> | null;
  parliament_url?: string | null;
  official_source_url?: string | null;
  source?: string | null;
  source_last_success?: string | null;
  created_at?: string | null;
  // Official submission date, when the backend supplies it. Not yet
  // serialized by GET /api/v1/bills or /api/v1/bills/{id} as of this fix
  // (apps/api/routers/parliament.py BillSummary/BillDetail) — see
  // ParliamentAttribution.tsx, which prefers this and falls back to
  // created_at (truthfully labelled) until the backend exposes it.
  submitted_date?: string | null;
  source_blocked?: boolean;
  source_stale?: boolean;
  diavgeia_ada?: string | null;
  relevance_score: number;
  governance_level?: string | null;
  periferia_id?: number | null;
  dimos_id?: number | null;
}

export function buildBillsQuery(params?: {
  governance?: string;
  source?: string;
  periferia_id?: number;
  dimos_id?: number;
  status?: string;
  status_any?: string;
  include_institutional?: boolean;
  limit?: number;
  offset?: number;
}): string {
  const qs = new URLSearchParams();
  qs.set("limit", String(params?.limit ?? 200));
  if (params?.offset != null) qs.set("offset", String(params.offset));
  if (params?.status) qs.set("status", params.status);
  if (params?.status_any) qs.set("status_any", params.status_any);
  if (params?.governance) qs.set("governance", params.governance);
  if (params?.source) qs.set("source", params.source);
  if (params?.periferia_id) qs.set("periferia_id", String(params.periferia_id));
  if (params?.dimos_id) qs.set("dimos_id", String(params.dimos_id));
  if (params?.include_institutional != null) {
    qs.set("include_institutional", String(params.include_institutional));
  }
  return qs.toString();
}

export async function fetchBills(params?: {
  governance?: string;
  source?: string;
  periferia_id?: number;
  dimos_id?: number;
  status?: string;
  status_any?: string;
  include_institutional?: boolean;
  limit?: number;
  offset?: number;
}): Promise<Bill[]> {
  return request<Bill[]>(`/api/v1/bills?${buildBillsQuery(params)}`, undefined, { mirrorFallback: true });
}

export async function fetchBill(id: string): Promise<Bill> {
  return request<Bill>(`/api/v1/bills/${id}`, undefined, { mirrorFallback: true });
}

// ─── ZK Semaphore ───────────────────────────────────────────────────────────

export async function fetchZkStatus(): Promise<ZkServerStatus> {
  return request<ZkServerStatus>("/api/v1/zk/status");
}

export interface ZkScopeStatus {
  vote_scope_id: string;
  scope_type: string;
  production_enabled: boolean;
  verifier_enabled: boolean;
  opt_in_enabled: boolean;
  canary_enabled: boolean;
  allowlisted: boolean;
  global_rollout_enabled: boolean;
  root_published: boolean;
  active_commitments: number;
  can_opt_in: boolean;
  can_vote: boolean;
  merkle_tree_depth: number;
  verifier_version: string;
  message_el: string;
}

export async function fetchZkScopeStatus(voteScopeId: string): Promise<ZkScopeStatus> {
  return request<ZkScopeStatus>(`/api/v1/zk/scopes/${encodeURIComponent(voteScopeId)}/status`);
}

export interface ZkOptInResponse {
  status: string;
  vote_scope_id: string;
  commitment_id: number;
  tier_locked: boolean;
  merkle_tree_depth: number;
  message_el: string;
}

export async function submitZkOptIn(params: {
  nullifierHash: string;
  billId: string;
  commitment: string;
  signatureHex: string;
}): Promise<ZkOptInResponse> {
  return request<ZkOptInResponse>("/api/v1/zk/opt-in", {
    method: "POST",
    body: JSON.stringify({
      nullifier_hash: params.nullifierHash,
      bill_id: params.billId,
      commitment: params.commitment,
      signature_hex: params.signatureHex,
    }),
  });
}

export interface ZkRootResponse {
  vote_scope_id: string;
  merkle_root: string;
  merkle_depth: number;
  group_size: number;
  commitment_version: string;
  status: string;
  root_id: number;
}

export interface ZkRootMembersResponse extends ZkRootResponse {
  members: string[];
}

export async function fetchZkRoot(voteScopeId: string): Promise<ZkRootResponse> {
  return request<ZkRootResponse>(`/api/v1/zk/roots/${encodeURIComponent(voteScopeId)}`);
}

export async function fetchZkRootMembers(voteScopeId: string): Promise<ZkRootMembersResponse> {
  return request<ZkRootMembersResponse>(`/api/v1/zk/roots/${encodeURIComponent(voteScopeId)}/members`);
}

export interface ZkVerifyResponse {
  enabled: boolean;
  proof_verified: boolean;
  merkle_tree_depth: number;
  verifier_version: string;
}

export async function verifyZkProof(params: {
  proof: Record<string, unknown>;
  voteScopeId?: string;
}): Promise<ZkVerifyResponse> {
  return request<ZkVerifyResponse>("/api/v1/zk/verify", {
    method: "POST",
    body: JSON.stringify({
      proof: params.proof,
      vote_scope_id: params.voteScopeId,
    }),
  });
}

export interface ZkVoteAcceptResponse {
  accepted: boolean;
  vote_scope_id: string;
  receipt_id: number;
  arweave_pending: boolean;
  merkle_tree_depth: number;
  verifier_version: string;
}

export async function submitZkVote(params: {
  voteScopeId: string;
  voteCommitment: string;
  proof: Record<string, unknown>;
}): Promise<ZkVoteAcceptResponse> {
  return request<ZkVoteAcceptResponse>("/api/v1/zk/vote", {
    method: "POST",
    body: JSON.stringify({
      vote_scope_id: params.voteScopeId,
      vote_commitment: params.voteCommitment,
      proof: params.proof,
    }),
  });
}

// ─── Voting ─────────────────────────────────────────────────────────────────

export interface VoteResponse {
  success: boolean;
  message: string;
  bill_id: string;
  vote: string;
}

export async function submitVote(
  nullifierHash: string,
  billId: string,
  vote: string,
  signatureHex: string
): Promise<VoteResponse> {
  return request<VoteResponse>("/api/v1/vote", {
    method: "POST",
    body: JSON.stringify({
      nullifier_hash: nullifierHash,
      bill_id: billId,
      vote: vote.toUpperCase(),
      signature_hex: signatureHex,
    }),
  });
}

export async function correctVote(
  nullifierHash: string,
  billId: string,
  vote: string,
  signatureHex: string
): Promise<any> {
  return request<any>(`/api/v1/vote/${encodeURIComponent(billId)}/correct`, {
    method: "PUT",
    body: JSON.stringify({
      nullifier_hash: nullifierHash,
      bill_id: billId,
      vote: vote.toUpperCase(),
      signature_hex: signatureHex,
    }),
  });
}

export interface VoteStatus {
  bill_id: string;
  status: string;
  has_voted: boolean;
  vote: string | null;
  is_correction: boolean;
  can_correct: boolean;
}

export interface VoteStatusReadAuth {
  timestampMs: number;
  signatureHex: string;
}

export async function fetchVoteStatus(
  nullifierHash: string,
  billId: string,
  auth: VoteStatusReadAuth
): Promise<VoteStatus> {
  return request<VoteStatus>(
    `/api/v1/vote/${encodeURIComponent(billId)}/status`,
    {
      method: "POST",
      cache: "no-store",
      body: JSON.stringify({
        nullifier_hash: nullifierHash,
        timestamp_ms: auth.timestampMs,
        signature_hex: auth.signatureHex,
      }),
    }
  );
}

export interface BillResults {
  created_at?: string | null;
  source_last_success?: string | null;
  bill_id: string;
  title_el: string;
  status: string;
  source?: string | null;
  pill_el?: string | null;
  summary_short_el?: string | null;
  summary_long_el?: string | null;
  ai_summary_reviewed?: boolean;
  parliament_url?: string | null;
  official_source_url?: string | null;
  analysis_el?: string | null;
  forum_topic_id?: number | null;
  forum_topic_url?: string | null;
  diavgeia_ada?: string | null;
  total_votes: number | null;
  tier1_vote_count?: number | null;
  zk_vote_count?: number | null;
  yes_count: number | null;
  no_count: number | null;
  abstain_count: number | null;
  unknown_count: number | null;
  yes_percent: number | null;
  no_percent: number | null;
  abstain_percent: number | null;
  unknown_percent: number | null;
  divergence: {
    score: number;
    label_el: string;
    citizen_majority: string;
    parliament_result: string | null;
    headline_el: string;
  } | null;
  results_hidden?: boolean;
  parliament_vote_date?: string | null;
  disclaimer_el: string;
  suppressed?: boolean;
  suppression_k?: number;
}

export async function fetchResults(billId: string): Promise<BillResults> {
  return request<BillResults>(`/api/v1/vote/${billId}/results`, undefined, { mirrorFallback: true });
}

export interface ConsensusRepresentationBill {
  bill_id: string;
  title_el: string;
  governance_level: "MUNICIPAL" | "REGIONAL" | "NATIONAL";
  dimos_id: number | null;
  periferia_id: number | null;
  org_label: string | null;
  diavgeia_ada: string | null;
  consensus_score: number;
  consensus_count: number;
  updated_at: string | null;
}

export interface ConsensusRepresentationView {
  view: "municipal" | "regional" | "national";
  available: boolean;
  bill_count: number;
  consensus_vote_count: number;
  weighted_score: number | null;
  bills: ConsensusRepresentationBill[];
}

export interface ConsensusRepresentation {
  source: "DIAVGEIA";
  privacy: "aggregate_only";
  institutional_excluded: boolean;
  unmapped_geographic_excluded: boolean;
  coverage: {
    total_diavgeia_bills: number;
    geographically_represented_bills: number;
    institutional_or_unresolved_bills: number;
    geographic_mapping_gaps: number;
    complete_geographic_representation: boolean;
  };
  dimos_id: number | null;
  periferia_id: number | null;
  views: {
    municipal: ConsensusRepresentationView;
    regional: ConsensusRepresentationView;
    national: ConsensusRepresentationView;
  };
}

export function buildConsensusRepresentationQuery(params?: {
  dimos_id?: number | null;
  periferia_id?: number | null;
  limit?: number;
}): string {
  const qs = new URLSearchParams();
  if (params?.dimos_id) qs.set("dimos_id", String(params.dimos_id));
  if (params?.periferia_id) qs.set("periferia_id", String(params.periferia_id));
  qs.set("limit", String(params?.limit ?? 20));
  return qs.toString();
}

export async function fetchConsensusRepresentation(params?: {
  dimos_id?: number | null;
  periferia_id?: number | null;
  limit?: number;
}): Promise<ConsensusRepresentation> {
  return request<ConsensusRepresentation>(
    `/api/v1/consensus/representation?${buildConsensusRepresentationQuery(params)}`,
  );
}

// ─── Trending + Analytics + MP ──────────────────────────────────────────────

export async function fetchTrending(limit = 10): Promise<Bill[]> {
  return request<Bill[]>(`/api/v1/bills/trending?limit=${limit}`, undefined, { mirrorFallback: true });
}

export async function fetchAnalyticsOverview(): Promise<any> {
  return request<any>("/api/v1/analytics/overview", undefined, { mirrorFallback: true });
}

export async function fetchMPRanking(): Promise<any> {
  return request<any>("/api/v1/mp/ranking", undefined, { mirrorFallback: true });
}

// ─── NEA-189: Politician Evaluation ────────────────────────────────────────

export interface Politician {
  ada_number: string;
  role: string;
  region: string;
  org_label: string;
  governance_level: string;
  avg_score: number | null;
  evaluator_count: number;
  evaluator_count_hidden: boolean;
  scores_hidden: boolean;
  minimum_group_size: number;
}

export interface EvalQuestion {
  id: number;
  question_el: string;
  question_en: string | null;
  category: string;
}

export interface EvalScores {
  ada_number: string;
  org_label: string;
  questions: {
    question_id: number;
    question_el: string;
    category: string;
    avg_score: number | null;
    vote_count: number;
    vote_count_hidden: boolean;
    scores_hidden: boolean;
  }[];
  total_avg: number | null;
  total_evaluations: number;
  scores_hidden: boolean;
  minimum_group_size: number;
}

export async function fetchPoliticians(): Promise<Politician[]> {
  return request<Politician[]>("/api/v1/politicians/", undefined, { mirrorFallback: true });
}

export async function fetchPoliticianQuestions(adaNumber: string): Promise<EvalQuestion[]> {
  return request<EvalQuestion[]>(
    `/api/v1/politicians/${encodeURIComponent(adaNumber)}/questions`,
    undefined,
    { mirrorFallback: true },
  );
}

export async function submitEvaluation(
  adaNumber: string,
  nullifierHash: string,
  scores: { question_id: number; score: number }[],
  signatureHex: string,
  timestampMs: number,
): Promise<{
  ada_number: string;
  scores_submitted: number;
  integrity: "bound" | "legacy";
  payload_version_accepted: 1 | 2;
}> {
  return request(`/api/v1/politicians/${encodeURIComponent(adaNumber)}/evaluate`, {
    method: "POST",
    body: JSON.stringify({
      nullifier_hash: nullifierHash,
      scores,
      signature_hex: signatureHex,
      payload_version: 2,
      timestamp_ms: timestampMs,
    }),
  });
}

export async function fetchPoliticianScores(adaNumber: string): Promise<EvalScores> {
  return request<EvalScores>(
    `/api/v1/politicians/${encodeURIComponent(adaNumber)}/scores`,
    undefined,
    { mirrorFallback: true },
  );
}

export interface MyEvaluation {
  question_id: number;
  score: number;
  updated_at: string | null;
}

export interface EvaluationReadAuth {
  timestampMs: number;
  signatureHex: string;
}

function evaluationReadOptions(auth: EvaluationReadAuth): RequestInit {
  let secureApi = false;
  try {
    secureApi = new URL(API_BASE).protocol === "https:";
  } catch {
    // Fail before constructing credentials for a malformed endpoint.
  }
  if (!secureApi) {
    throw new Error("Personal evaluation reads require an HTTPS API URL");
  }
  return {
    cache: "no-store",
    headers: {
      "X-Evaluation-Read-Timestamp": String(auth.timestampMs),
      "X-Evaluation-Read-Signature": auth.signatureHex,
    },
  };
}

export async function fetchMyEvaluation(
  adaNumber: string,
  nullifierHash: string,
  auth: EvaluationReadAuth,
): Promise<MyEvaluation[]> {
  return request<MyEvaluation[]>(
    `/api/v1/politicians/${encodeURIComponent(adaNumber)}/my-evaluation?nullifier_hash=${encodeURIComponent(nullifierHash)}`,
    evaluationReadOptions(auth),
  );
}

export interface MyEvalBulk {
  ada_number: string;
  last_updated: string | null;
}

export async function fetchMyEvaluationsBulk(
  nullifierHash: string,
  auth: EvaluationReadAuth,
): Promise<MyEvalBulk[]> {
  return request<MyEvalBulk[]>(
    `/api/v1/politicians/my-evaluations/bulk?nullifier_hash=${encodeURIComponent(nullifierHash)}`,
    evaluationReadOptions(auth),
  );
}

// ─── POLIS Tickets ──────────────────────────────────────────────────────────

export interface PolisTicket {
  id: string;
  title: string;
  category: string;
  handle: string;
  status: string;
  up_votes: number;
  down_votes: number;
  created_at: string | null;
}

export async function fetchPolisTickets(category?: string): Promise<{ tickets: PolisTicket[]; total: number }> {
  const params = category ? `?category=${category}` : "";
  return request(`/api/v1/polis/tickets${params}`, undefined, { mirrorFallback: true });
}

export async function registerPolisKey(payload: {
  nullifier_hash: string;
  pk_polis: string;
  identity_signature: string;
  timestamp_ms: number;
}): Promise<{ status: string; handle: string }> {
  return request("/api/v1/polis/register-key", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function createPolisTicket(payload: {
  title: string;
  content: string;
  category: string;
  pk_polis: string;
  ticket_nullifier: string;
  signature: string;
  timestamp_ms: number;
  nullifier_hash: string;
}): Promise<{ id: string; handle: string; status: string }> {
  return request("/api/v1/polis/tickets", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function votePolisTicket(
  ticketId: string,
  payload: {
    vote: string;
    pk_polis: string;
    vote_nullifier: string;
    signature: string;
    timestamp_ms: number;
    nullifier_hash: string;
  },
): Promise<{ vote_id: string; vote: string }> {
  return request(`/api/v1/polis/tickets/${ticketId}/votes`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
