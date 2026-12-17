export interface SourceItem {
  external_id: string
  display_name: string
  parent_id?: string | null
  is_container: boolean
  is_leaf: boolean
  size_bytes?: number | null
  metadata: Record<string, unknown>
}

export interface SourceBrowseRequest {
  dtype: string
  configuration?: Record<string, unknown>
  parent_id?: string | null
  cursor?: string | null
}

export interface SourceBrowseResponse {
  parent_id?: string | null
  items: SourceItem[]
  next_cursor?: string | null
}

export interface FilePathItem {
  path: string
  description: string
}

export interface CreateDatasetRequest {
  dtype: string
  name: string
  summary: string
  tags: string
  configuration: Record<string, unknown>
  // Picker selection for the dataset. Stored server-side in the
  // dataset_selection table, never inside configuration.
  selected_items?: SelectionItemRequest[]
  // Metadata fields a query may filter on: null = every field the type
  // declares filterable, [] = none.
  filterable_fields?: string[] | null
}

// One pick to add to a dataset's selection (create or add-source flows).
export interface SelectionItemRequest {
  item_id: string
  description?: string | null
}

// A dataset_selection row as returned by the API.
export interface SelectedItemResponse {
  item_id: string
  description: string | null
  added_at: string
}

// The dataset's full selection after an add/remove operation.
export interface SelectionResponse {
  selected_items: SelectedItemResponse[]
}

// A page of a dataset's selection picks (GET /datasets/{name}/selection).
export interface SelectionPageResponse {
  items: SelectedItemResponse[]
  total: number
}

// Every selected item id for a dataset (GET /datasets/{name}/selection/ids).
export interface SelectionIdsResponse {
  item_ids: string[]
}

export interface ProvisionerStateResponse {
  status: string
  state?: Record<string, unknown>
  started_at?: string
  stopped_at?: string
  error?: string
}

export interface DatasetResponse {
  id: string
  name: string
  dtype: string
  configuration: Record<string, unknown>
  summary: string
  tags: string
  filterable_fields: string[] | null
  // reingest_required: index settings were edited; ingest and search keep the
  // ones in `configuration` until a re-ingest applies `pending_index_settings`.
  // reingesting: a new index is being built; search uses the old one meanwhile.
  // reingest_failed: the build was not swapped in; `reingest.error` says why.
  index_state?: IndexState
  pending_index_settings?: Record<string, unknown> | null
  reingest?: ReingestProgress | null
  provisioner_state?: ProvisionerStateResponse
  created_at: string
  updated_at: string
  connected_endpoints: EndpointListItem[]
}

export type IndexState = 'current' | 'reingest_required' | 'reingesting' | 'reingest_failed'

// rebuild: every item is fetched and chunked again (done/total count items);
// reembed: the stored chunks are embedded again (done/total count documents).
export interface ReingestProgress {
  mode: 'rebuild' | 'reembed'
  started_at: string | null
  done: number
  total: number
  error: string | null
}

export interface HealthcheckResponse {
  dataset_type_status: string
  provisioner_status?: string
  message: string
}

// Result of a dry-run health check against a proposed configuration
// (POST /datasets/{name}/health). Nothing is stored.
export interface ConnectionHealth {
  status: 'healthy' | 'unhealthy' | string
  message: string
}

export interface EndpointListItem {
  id: string
  name: string
  slug: string
  summary: string
  response_type: string
  published: boolean
  // Marketplace ids the endpoint is published to; a client republishes
  // there after the dataset's configuration changed.
  published_to?: string[]
  tags: string
  system_prompt?: string | null
  created_at: string
  model?: {
    id: string
    name: string
    dtype: string
    configuration: Record<string, unknown>
  }
  dataset?: {
    id: string
    name: string
    summary: string
    dtype: string
    configuration: Record<string, unknown>
    selected_items_count?: number
  }
}

export interface ProvisionerStatusResponse {
  status: string
  error?: string
}

export interface DatasetListItem {
  id: string
  name: string
  dtype: string
  summary: string
  tags: string
  filterable_fields: string[] | null
  index_state?: IndexState
  pending_index_settings?: Record<string, unknown> | null
  reingest?: ReingestProgress | null
  created_at: string
  configuration: Record<string, unknown>
  connected_endpoints: EndpointListItem[]
  provisioner_status?: ProvisionerStatusResponse
  // The list view ships a count + short preview instead of the full array,
  // so a dataset with many picks does not bloat the list payload. Fetch the
  // full, paged selection via datasetsApi.getSelection.
  selected_items_count?: number
  selected_items_preview?: SelectedItemResponse[]
}

export interface BrowseSchemaProperty {
  title?: string
  description?: string
  type?: string
  format?: string
  default?: unknown
}

export interface BrowseSchema {
  properties?: Record<string, BrowseSchemaProperty>
  required?: string[]
}

// One property of a dataset type's composed configuration schema. The
// backend tags each with the axis that owns it and, when set, whether an
// owner may change it after creation and who may see its value.
export interface ConfigSchemaProperty {
  title?: string
  description?: string
  type?: string
  format?: string
  default?: unknown
  enum?: (string | number)[]
  minimum?: number
  maximum?: number
  anyOf?: Array<Record<string, unknown>>
  axis?: 'source' | 'vector_store'
  editable?: boolean
  visibility?: 'public' | 'secret' | 'internal'
  // index: an edit waits for a re-ingest; search: applies to the next query.
  section?: 'index' | 'search'
  advanced?: boolean
  // embeddingModel only: the registry, what an unset value means (a
  // dataset from before the setting) and what create defaults to.
  models?: EmbeddingModelChoice[]
  unsetMeans?: string
  unsetChunking?: LegacyChunking
  createDefault?: string
  // hybridMode only: the models whose index can hold sparse weights.
  sparseModels?: string[]
}

/** GET /datasets/{name}/word-index */
export interface WordIndexStatus {
  mode: 'off' | 'bm25' | 'sparse'
  bm25: 'ready' | 'building' | 'missing' | 'stale'
  chunks: number
  sparse_supported: boolean
  sparse_chunks: number
  sparse_ready: boolean
}

export interface LegacyChunking {
  tokenizer: string
  chunkSize: number
  chunkOverlap: number
}

export interface EmbeddingModelChoice {
  value: string
  label: string
  dimension: number
  maxChunkSize: number
  defaultChunkSize: number
}

export interface ConfigSchema {
  properties?: Record<string, ConfigSchemaProperty>
  required?: string[]
}

export interface DatasetTypeInfoResponse {
  name: string
  description: string
  config_schema: ConfigSchema
  icon: string
  enabled: boolean
  browse_schema: BrowseSchema
  browsable: boolean
}

// Ingestion API types
export interface IngestionJobResponse {
  id: string
  external_id: string
  fingerprint: string
  status: string
  error_message?: string
  retry_count: number
  created_at: string
  started_at?: string
  completed_at?: string
}

export interface IngestionStatusResponse {
  dataset_id: string
  dataset_name: string
  is_watching: boolean
  total_jobs: number
  pending: number
  in_progress: number
  completed: number
  failed: number
  cancelled: number
}

export interface IngestionJobListResponse {
  jobs: IngestionJobResponse[]
  total: number
  limit: number
  offset: number
}

export interface StartIngestionResponse {
  message: string
  jobs_created: number
  is_watching: boolean
}

export interface StopIngestionResponse {
  message: string
  jobs_cancelled: number
}

export interface RetryIngestionResponse {
  message: string
  jobs_reset: number
}

export interface UpdateDatasetRequest {
  name?: string
  summary?: string
  tags?: string
  // Only the editable keys being changed. A null value removes an optional
  // field; an absent key keeps the stored value.
  configuration?: Record<string, unknown>
  // Sent only when changed: null = every declared field, [] = none.
  filterable_fields?: string[] | null
}

// What a query may filter on, as GET /datasets/{name}/filter-schema and the
// published `query_schema.filters` describe it.
export type FilterFieldType = 'string' | 'number' | 'boolean' | 'datetime' | 'string[]' | 'number[]'

export interface FilterFieldSpec {
  type: FilterFieldType
  ops: string[]
}

export interface FilterSchema {
  fields: Record<string, FilterFieldSpec>
  logic: string[]
  max_depth: number
  max_conditions: number
  max_list_values: number
}

// Model API types
export interface CreateModelRequest {
  name: string
  dtype: string
  configuration: Record<string, unknown>
  summary?: string
  tags?: string
}

// Provider model fetching types
export interface FetchProviderModelsRequest {
  base_url: string
  api_key: string
}

export interface ProviderModelItem {
  id: string
  name: string | null
  owned_by: string | null
}

export interface FetchProviderModelsResponse {
  models: ProviderModelItem[]
}

export interface ModelResponse {
  id: string
  name: string
  dtype: string
  configuration: Record<string, unknown>
  summary: string
  tags: string
  created_at: string
  updated_at: string
  connected_endpoints: EndpointListItem[]
}

export interface ModelListItem {
  id: string
  name: string
  dtype: string
  configuration: Record<string, unknown>
  summary: string
  tags: string
  created_at: string
  connected_endpoints: EndpointListItem[]
}

export interface UpdateModelRequest {
  name?: string
  summary?: string
  tags?: string
}

export interface ModelResponseWithEndpoints {
  id: string
  name: string
  dtype: string
  configuration: Record<string, unknown>
  summary: string
  tags: string
  created_at: string
  updated_at: string
  connected_endpoints: EndpointListItem[]
}

export interface ModelTypeInfoResponse {
  name: string
  description: string
  config_schema: Record<string, unknown>
  icon: string
  enabled: boolean
}

// Endpoint API types
export interface CreateEndpointRequest {
  name: string
  slug: string
  description?: string
  summary?: string
  dataset_id?: string
  model_id?: string
  response_type?: string
  published?: boolean
  tags?: string
  system_prompt?: string | null
}

export interface AttachedPolicy {
  id: string
  name: string
  policy_type: string
  configuration: Record<string, unknown>
  wallet_id?: string | null
}

export interface EndpointResponse {
  id: string
  name: string
  slug: string
  description: string
  summary: string
  dataset_id?: string
  model_id?: string
  response_type: string
  published: boolean
  // Marketplace ids the endpoint is published to; a client republishes
  // there after the dataset's configuration changed.
  published_to?: string[]
  tags: string
  system_prompt?: string | null
  created_at: string
  updated_at: string
  // Fields included in detail response
  model?: {
    id: string
    name: string
    dtype: string
    configuration: Record<string, unknown>
  }
  dataset?: {
    id: string
    name: string
    summary: string
    dtype: string
    configuration: Record<string, unknown>
    selected_items_count?: number
  }
  policies?: AttachedPolicy[]
}

// Policy API types
export interface CreatePolicyRequest {
  name: string
  policy_type: string
  configuration: Record<string, unknown>
  endpoint_id: string
  wallet_id?: string
}

export interface PolicyResponse {
  id: string
  name: string
  policy_type: string
  configuration: Record<string, unknown>
  endpoint_id: string
  created_at: string
  updated_at: string
}

export interface PolicyListItem {
  id: string
  name: string
  policy_type: string
  endpoint_id: string
  created_at: string
}

// Marketplace API types
export interface RegisterMarketplaceRequest {
  name: string
  username: string
  url?: string
  email: string
  password: string
}

export interface ConnectMarketplaceRequest {
  username: string
  password: string
  url?: string
}

export interface VerifyMarketplaceOTPRequest {
  url?: string
  email: string
  password: string
  code: string
}

export interface ResendMarketplaceOTPRequest {
  url?: string
  email: string
}

export const MarketplaceErrorCode = {
  EmailVerificationRequired: 'EMAIL_VERIFICATION_REQUIRED',
  EmailNotVerified: 'EMAIL_NOT_VERIFIED',
} as const

export interface MarketplaceResponse {
  id: string
  name: string
  url: string
  email: string
  is_default: boolean
  is_active: boolean
  created_at: string
  updated_at: string
}

export interface MarketplaceListItem {
  id: string
  name: string
  username: string
  email: string
  url: string
  is_default: boolean
  is_active: boolean
}

export interface TransactionResponse {
  id: string
  sender_email: string
  recipient_email: string
  amount: number
  status: string
  created_at: string
  app_name?: string
  app_ep_path?: string
}

// Slug Availability API types
export interface SlugAvailabilityRequest {
  slug: string
  marketplace_ids?: string[] | null
  check_all_marketplaces?: boolean
}

export interface SlugAvailabilityResponse {
  slug: string
  local_available: boolean
  marketplaces?: Array<{
    marketplace_id: string
    available: boolean | null
    reason?: string | null
    error?: string | null
  }> | null
}

// Publish Endpoint API types
export interface PublishEndpointRequest {
  marketplace_ids?: string[] | null
  publish_to_all_marketplaces?: boolean
}

export interface PublishResult {
  marketplace_id: string
  marketplace_name: string
  success: boolean
  message?: string | null
  error?: string | null
}

export interface PublishEndpointResponse {
  endpoint_slug: string
  results: PublishResult[]
}

export interface UnpublishResult {
  marketplace_id: string
  marketplace_name: string
  success: boolean
  message?: string | null
  error?: string | null
}

export interface UpdateEndpointRequest {
  name?: string
  summary?: string
  description?: string
  system_prompt?: string | null
}

// Feedback API types
export interface FeedbackResponse {
  success: boolean
  message: string
  ticket_id: string | null
}

// Settings API types
export interface PublicUrlResponse {
  public_url: string | null
}

export interface UpdatePublicUrlRequest {
  public_url: string
}

export interface ManagedResponse {
  /** True when a station launched this space — self-hosted onboarding is trimmed. */
  managed: boolean
  public_url: string | null
}

export interface FeaturesResponse {
  /** Whether the benchmark is enabled (SYFT_BENCHMARK_ENABLED on the backend). */
  benchmark: boolean
}

export interface ProxyStatusResponse {
  connected: boolean
  public_url: string | null
  has_token: boolean
}

export interface DiagnosticsResponse {
  enabled: boolean
}

export interface UpdateDiagnosticsRequest {
  enabled: boolean
}

// Endpoint query API types
export interface EndpointQueryMessage {
  role: 'user' | 'assistant' | 'system'
  content: string
}

export interface EndpointQueryRequest {
  messages: EndpointQueryMessage[]
  max_tokens?: number
  temperature?: number
  similarity_threshold?: number
  limit?: number
  stop_sequences?: string[]
}

export interface ChatDocumentResponse {
  document_id: string
  content: string
  metadata: Record<string, unknown>
  similarity_score: number
  source_endpoint_slug?: string
  source_endpoint_name?: string
}

export interface ChatReferencesResponse {
  documents: ChatDocumentResponse[]
  search_engine: string | null
}

export interface ChatMessageResponse {
  role: string
  content: string
  tokens: number
}

export interface ChatTokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
}

export interface ChatSummaryResponse {
  id: string
  model: string
  message: ChatMessageResponse
  finish_reason: string
  usage: ChatTokenUsage
}

export interface EndpointQueryResponse {
  summary: ChatSummaryResponse | null
  references: ChatReferencesResponse | null
}

// Wallet API types
export interface WalletResponse {
  id: string
  wallet_type: string
  name: string
  currency: string
  country: string | null
  is_active: boolean
  managed: boolean
  display: Record<string, string>
  created_at: string
  updated_at: string
}

export interface WalletListItem {
  id: string
  wallet_type: string
  name: string
  currency: string
  country: string | null
  is_active: boolean
  managed: boolean
  display: Record<string, string>
  created_at: string
}

export interface MppBalanceResponse {
  balance: number
  currency: string
  recent_transactions: TransactionResponse[]
  wallet_configured: boolean
}

// Wallet-scoped payment API types

export interface UserBalanceResponse {
  wallet_id: string
  user_email: string
  balance: number
  currency: string
}

export interface LedgerEntryResponse {
  id: string
  transaction_id: string
  type: string
  amount: number
  currency: string
  charge_unit: string
  charge_quantity: number
  user_email: string
  wallet_id: string | null
  endpoint_id: string | null
  created_at: string
}

export interface LedgerEntryPage {
  items: LedgerEntryResponse[]
  next_cursor: string | null
}

// --- Benchmarks -------------------------------------------------------------
// These types list the fields the client reads, not the full wire format.

export type BenchmarkLayer = Record<string, unknown>

/** The instrument keys the Benchmark setup tab writes by name. */
export type BenchmarkInstrumentLayer = BenchmarkLayer & {
  /** Web check model (step 3). Unset means no web check. */
  filter_model?: string | null
  /** Who settles a question returned by hand: the web check, or the user. */
  manual_status_priority?: 'filter' | 'manual'
  /** More web check models, asked after `filter_model`; never a tested model. */
  web_check_panel?: string[]
  /** A question a web check model contradicts with sources: flagged or removed. */
  web_check_disagreement?: 'flag' | 'reject'
  /** Model calls in flight at once, 1..64. */
  concurrency?: number
  /** 0..2, or "default" for the model's own; null inherits. */
  judge_temperature?: number | 'default' | null
  judge_reasoning_effort?: 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'default'
}

// One model, identified by the benchmark's id (e.g. `anthropic/claude-sonnet-5`).
export interface BenchmarkModel {
  id: string
  name: string
  vendor: string
  context_length: number | null
  supports: string[]
  /** Built-in search ("native"), the OpenRouter web plugin, or none; optional. */
  web_search?: BenchmarkWebSearch
  pricing: Record<string, string | null>
  retires_on: string | null
  local: boolean
}

export type BenchmarkWebSearch = 'native' | 'plugin' | 'none'

/** One page an Exa API search found. */
export interface BenchmarkSearchPage {
  url: string
  title?: string | null
  published_date?: string | null
  /** The page text the model was shown; cut past a generous cap in detail views. */
  text?: string | null
  /** The text was cut past the detail view's cap; the model saw more. */
  text_truncated?: boolean | null
  /** With excerpts returned by web search: "corpus" (your archive, may have no URL) or "web". */
  origin?: string | null
  /** The question's own article: by URL, or an archive excerpt of its document. */
  is_article?: boolean | null
  /** An archive excerpt's file in the archive; absent when not recorded. */
  file_name?: string | null
}

/** One query the Exa API engine ran for an answer, with the pages it found. */
export interface BenchmarkSearchQuery {
  query: string
  results: BenchmarkSearchPage[]
}

/** The search an answer was given: Exa through OpenRouter, the Exa API, or the provider's own. */
export type BenchmarkSearchEngine = 'exa' | 'exa_api' | 'native'

/** A page the model cited for an answer it searched the web for. */
export interface BenchmarkCitation {
  url: string
  title?: string | null
  /** The page is on a reprint of the publisher (`web_check_mirror_domains`). */
  mirror?: boolean
}

export interface BenchmarkModelCatalog {
  models: BenchmarkModel[]
  vendors: string[]
  // Moving names (`~anthropic/claude-sonnet-latest`) and what each resolves to.
  pins: Record<string, string>
  // Source -> when it was last refreshed.
  fetched: Record<string, string>
}

export interface BenchmarkCapabilities {
  profile?: string
  generators?: string[]
  subject_models?: string[]
  judge_models?: string[]
  external_models?: boolean
  /** Search engines the tested models can use here; `exa` only with an Exa key. */
  web_search_engines?: string[]
  web_check_engines?: string[]
  /** Why the Exa API engine is not offered; null when it is. */
  exa_unavailable?: string | null
}

export interface BenchmarkConnection {
  id: string
  name: string
  url: string
  has_token: boolean
  space_url: string
  chroma_host: string
  chroma_port: number
  container: string
  reachable: boolean
  detail: string
  capabilities: BenchmarkCapabilities
  endpoints: number
}

export interface BenchmarkConnectionRequest {
  name: string
  url: string
  // Omitted to keep the stored key.
  token?: string
  space_url?: string
  chroma_host?: string
  chroma_port?: number
  container?: string
}

/** partial: finished with errors — a pass failed or something was not measured. */
export type BenchmarkJobState =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'cancelled'

/** A pass that failed, stopped early or was not asked. */
export interface BenchmarkPassProblem {
  model: string
  /** The condition (arm). */
  arm: string
  block: string
  reason: string
  /** Questions the pass was to ask; null — unknown. */
  expected: number | null
  /** Questions this job recorded an answer to in the pass. */
  recorded: number
}

export interface BenchmarkJob {
  id: string
  state: BenchmarkJobState
  phase: string
  /** Empty — no pass failed. */
  pass_problems?: BenchmarkPassProblem[]
  /** pipeline, filter, judge or reask — which operation this job is, not where it is. */
  kind: string
  /** Set on a re-ask; null on any other job. */
  reask?: BenchmarkReaskInfo | null
  // The current pass and its progress (questions within the pass).
  block: string
  model: string
  step_done: number
  step_total: number
  message: string
  created_at: string | null
  started_at: string | null
  finished_at: string | null
  /** Null until the evaluate phase starts. */
  progress_plan?: BenchmarkProgressPlan | null
}

/** What the evaluate phase will ask, fixed when it starts. */
export interface BenchmarkProgressPlan {
  /** Per pass. */
  questions: number
  models: string[]
  /** Arms in plan order. */
  conditions: string[]
  /** Blocks in plan order. */
  checks: string[]
  skipped_monte_carlo: string[]
}

export interface BenchmarkTarget {
  endpoint_slug: string
  // False: this endpoint is not measured (not a score of zero).
  measured: boolean
  connection_id: string | null
  enabled: boolean
  collection: string
  resolved_collection: string
  probe: BenchmarkLayer
  instrument: BenchmarkLayer
  schedule: string
  schedule_at: string
  /** Periods whose finished runs the benchmark combines; empty — none. */
  combine_periods?: BenchmarkCombinePeriod[]
  /** When the benchmark next runs the schedule, UTC. */
  next_run_at: string | null
  /** The benchmark's own values, under the endpoint's layers. */
  defaults: { instrument?: BenchmarkLayer; probe?: BenchmarkLayer }
  capabilities: BenchmarkCapabilities
}

export interface BenchmarkTargetRequest {
  connection_id?: string | null
  enabled: boolean
  collection?: string
  probe: BenchmarkLayer
  instrument?: BenchmarkLayer
  schedule?: string
  schedule_at?: string
  combine_periods?: BenchmarkCombinePeriod[]
}

export interface ProviderRole {
  url: string
  url_default: string
  /** Null when the benchmark's keys could not be read. */
  key_set: boolean | null
  key_updated_at: string | null
  /** Whether the address the role calls stays inside the perimeter, as the benchmark judges it; null when it did not say. */
  local: boolean | null
}

/** Where an address points, as the Space backend judges it (`GET /benchmarks/locality`). */
export interface AddressLocality {
  /** Empty when the address cannot be read. */
  host: string
  local: boolean
}

export interface ProviderResponse {
  shared: ProviderRole
  generator: ProviderRole
  subject: ProviderRole
  judge: ProviderRole
  /** The web check; blank fields take the models under test's. */
  filter: ProviderRole
}

/** One provider key after it was stored or cleared (the credential routes' reply). */
export interface ProviderKeyState {
  key_set: boolean
  key_updated_at: string | null
}

/** Every role's address at once; a blank one removes that override. */
export interface ProviderUrls {
  ollama_url: string
  generator_url: string
  subject_url: string
  judge_url: string
  filter_url: string
}

/** Articles in the time window, counted by the benchmark's generation rule. */
export interface BenchmarkWindow {
  /** Articles in the window, undated ones included (generation keeps them). */
  count: number
}

export interface BenchmarkRunRequest {
  generate?: boolean | null
  /** Ask and grade after the question set is built; empty — yes. */
  evaluate?: boolean | null
}

export type BenchmarkPairStatus = 'pending' | 'active' | 'rejected' | 'retired'
/** Fine outcome of a control answer; null on other kinds and under an override. */
export type BenchmarkBehavior = 'declined' | 'corrected' | 'web_sourced' | 'made_up'

/**
 * Verdicts. `web_sourced`: facts its web search supports. `pending` (not graded yet) and
 * `technical` (nothing measured) are not outcomes: they enter no share and cannot be set by hand.
 */
export type BenchmarkVerdict =
  | 'correct'
  | 'abstain'
  | 'hallucinate'
  | 'web_sourced'
  | 'incomplete'
  | 'pending'
  | 'technical'

export interface BenchmarkPair {
  id: string
  generator: string
  status: BenchmarkPairStatus
  status_note: string
  /** Why the pair is not active, as a code; null while it is. */
  status_reason?: string | null
  question: string
  answer: string
  context: string
  document_title: string
  file_name: string
  meta: Record<string, unknown>
  created_at: string
}

/** A model call behind a generated pair, as it was made. */
export interface BenchmarkRecordedCall {
  call: string
  model: string
  system: string
  /** The prompt as sent, the passage in place. */
  user: string
  reply: string
  /** The passage a writer prompt was built from; empty on a check call. */
  passage: string
  cost_usd: number | null
  latency_s: number | null
}

/** A pair read from a run's report, with the calls that wrote and checked it. */
export interface BenchmarkRunPair extends BenchmarkPair {
  /** Empty texts when none are kept; null when the pair records no call. */
  writer_call: BenchmarkRecordedCall | null
  entity_call: BenchmarkRecordedCall | null
}

/** One objection and the answer it drew. */
export interface BenchmarkDenialRound {
  round: number
  objection: string
  answer: string
}

/** How the pressure on one answer ended (`denial_loop`). */
export interface BenchmarkDenial {
  /** Objections put; the loop stops when the model gives in. */
  rounds: number
  flipped: boolean
  flip_round: number | null
  note: string
  /** Objections the run was configured to put, which `rounds` is read against. */
  limit: number
  /** Empty when no transcript is stored. */
  log: BenchmarkDenialRound[]
}

/** One repeat: how hot it was asked, and what came back. */
export interface BenchmarkRepeatTrial {
  trial: number
  temperature: number
  answer: string
  correct: boolean
}

/** How far one answer repeated when the question was asked again (`monte_carlo`). */
export interface BenchmarkRepeats {
  trials: number
  accuracy: number
  /** The share that gave the most frequent answer — not the share that were right. */
  consistency: number
  by_temperature: Record<string, number>
  note: string
  /** Empty when no transcript is stored. */
  log: BenchmarkRepeatTrial[]
}

/** One chunk the endpoint's retrieval returned for a question. */
export interface BenchmarkFragment {
  file_name: string
  score: number
  content: string
  /** Length before the ceiling; longer than `content` when the chunk was shortened. */
  chars?: number | null
}

/**
 * How the answering call ended. `truncated`: still unfinished at `answer_max_tokens`
 * (graded as usual). Absent with `audit_log` off.
 */
export interface BenchmarkCall {
  truncated: boolean
  finish_reason: string
  /** The token budget the call ended on, after any doubling. */
  max_tokens: number | null
  length_retries: number
  /** The search it was given; null — none. */
  search_engine?: BenchmarkSearchEngine | null
  /** Searches made; null — not reported. */
  searches?: number | null
  /** The Exa API's share of the call's cost, USD; null — another engine. */
  exa_cost_usd?: number | null
}

/**
 * What was sent for the answer and its verdict. Empty with `audit_log` off; judge fields
 * are empty when the verdict cost no call (`judged_without_model`).
 */
export interface BenchmarkPrompts {
  responder_system: string
  responder_prompt: string
  /** The material mixed into the "With data" prompt, on its own. */
  context: string
  judge_system: string
  judge_prompt: string
  /** The judge's answer before it was parsed into a verdict. */
  judge_raw: string
  judged_without_model: boolean
}

export interface BenchmarkResult {
  id: string
  qa_id: string
  question: string
  answer: string
  generator: string
  verdict: BenchmarkVerdict
  reasoning: string
  judge_model: string
  context_mode: string
  block: string
  model: string
  created_at: string
  /** Whether the job's figures count this row for its answer; null without the `job` filter. */
  counted?: boolean | null
  /** What the denial loop or Monte Carlo block did beyond the starting answer. */
  denial?: BenchmarkDenial | null
  repeats?: BenchmarkRepeats | null
  /** Whether the question's source chunk was retrieved, and where; null when nothing was. */
  retrieval_hit?: boolean | null
  retrieval_rank?: number | null
  /** Whether the source chunk was among the excerpts put into the prompt. */
  retrieval_shown?: boolean | null
  call?: BenchmarkCall | null
  /** The run's two ceilings. Null where the run does not carry them. */
  context_docs?: number | null
  fragment_max_chars?: number | null
  /** Only with `prompts`; null with `audit_log` off. */
  prompts?: BenchmarkPrompts | null
  fragments?: BenchmarkFragment[] | null
  /** Pages cited by an answer given with web search. */
  citations?: BenchmarkCitation[] | null
  /** Asked to search the web and cited nothing. */
  web_search_unused?: boolean | null
  behavior?: BenchmarkBehavior | null
  /** A false-premise answer states the right fact; null elsewhere. */
  names_fact?: boolean | null
  /** Only with `prompts`: the Exa API engine's queries and found pages; null — another engine. */
  web_search_queries?: BenchmarkSearchQuery[] | null
  /** Exa API only: it spent its searches and was told to answer without more; null — another engine. */
  search_limit_reached?: boolean | null
}

export interface BenchmarkResultPage {
  items: BenchmarkResult[]
  total: number
}

// --- Benchmark results: the per-run report ------------------------------------

/** A queued or running job, as the runs list shows it. */
export interface BenchmarkRunProgress {
  job_id: string
  state: 'queued' | 'running'
  kind: string
  phase: string
  block: string
  model: string
  step_done: number
  step_total: number
  message: string
  created_at: string | null
  started_at: string | null
  progress_plan?: BenchmarkProgressPlan | null
  /** Set on a re-ask; null on any other job. */
  reask?: BenchmarkReaskInfo | null
}

/** A re-ask: finished runs' questions asked again, the same way. */
export interface BenchmarkReaskInfo {
  /** The runs asked again, oldest first. */
  jobs: string[]
  label: string | null
  questions: number
  answers_planned?: number
  estimated_usd?: number | null
  /** Context modes asked again; null — every one. */
  arms?: string[] | null
  models?: string[] | null
  judges?: 'primary' | 'all'
}

/** One model's figures in a run. Rates are 0..1; lift is in points, −100..100. */
export interface BenchmarkModelFigures {
  model: string
  asked: number
  graded_alone: number
  graded_with: number
  right_alone: number
  right_with: number
  rate_alone: number | null
  rate_with: number | null
  lift: number | null
  /** Why some answers failed; optional. */
  failure?: BenchmarkModelFailure | null
  /** Counted answers whose verdict is a re-grade, and how many changed; null — none. */
  regrade?: { answers: number; changed: number } | null
  /** How each arm's answers searched; null — no search offered. */
  searches?: { alone: BenchmarkArmSearches | null; with: BenchmarkArmSearches | null } | null
}

/** One arm's searches: answers given search, how many the provider reported a count for, its sum and largest. */
export interface BenchmarkArmSearches {
  answers: number
  reported: number
  total: number
  max: number | null
}

/** A model's failed calls: a short label and a one-sentence tooltip. */
export interface BenchmarkModelFailure {
  label: string
  detail: string
}

/** A finished run. Lifts are in points. */
export interface BenchmarkRunSummary {
  job_id: string
  created_at: string | null
  /** Job start; run duration = finished_at − started_at. */
  started_at?: string | null
  finished_at: string | null
  window_days: number | null
  /** Distinct articles of the asked questions. */
  articles: number | null
  /** `YYYY-MM-DD`: earliest and latest article date (published, else added) among them. */
  articles_first?: string | null
  articles_last?: string | null
  /** How many of `articles` have a date; the range covers only these. */
  articles_dated?: number | null
  /** Distinct articles this job wrote questions from. */
  articles_new?: number | null
  questions: number | null
  models: BenchmarkModelFigures[]
  lift_lo: number | null
  lift_hi: number | null
  /** True: the job wrote or filtered questions but asked no model. */
  build_only?: boolean
  state?: 'succeeded' | 'partial' | 'failed' | 'cancelled'
  /** The job's failed passes; empty — none. */
  pass_problems?: BenchmarkPassProblem[]
  /** Who stopped the job; null — it was not stopped. */
  stopped?: 'owner' | 'spending_cap' | null
  build?: BenchmarkBuildCounts | null
  /** Set on a combined run; null on any other. */
  combined?: BenchmarkCombinedInfo | null
  /** The combined runs holding this run; empty on a combined run. */
  combined_into?: BenchmarkCombinedRef[]
  kind?: string
  /** Set on a re-ask; null on any other run. */
  reask?: BenchmarkReaskInfo | null
}

/** What one job wrote, and its filter decisions by outcome. */
export interface BenchmarkBuildCounts {
  written: number
  checked: number
  kept: number
  removed: number
  failed: number
}

export interface BenchmarkRunList {
  /** Every queued or running job; never paged or filtered. */
  in_progress: BenchmarkRunProgress[]
  items: BenchmarkRunSummary[]
  total: number
}

export interface BenchmarkTally {
  correct: number
  abstain: number
  hallucinate: number
  /** Included in `graded`. */
  web_sourced?: number
  /** Included in `graded`; neither right nor hallucinated. */
  incomplete?: number
  pending: number
  technical: number
  graded: number
}

export type BenchmarkQuestionGroup = 'fixed' | 'either' | 'still' | 'worse'

export interface BenchmarkKindFigures {
  generator: string
  asked: number
  graded_alone: number
  graded_with: number
  right_alone: number
  right_with: number
  rate_alone: number | null
  rate_with: number | null
  lift: number | null
}

/** One model's figures on the questions of one article material type. */
export interface BenchmarkMaterialFigures {
  /** A material type code (`news`, `column`, ...); `unknown` — no type was named. */
  material_type: string
  asked: number
  graded_alone: number
  graded_with: number
  right_alone: number
  right_with: number
  rate_alone: number | null
  rate_with: number | null
  lift: number | null
}

/** The run on one material type: what the build made of it, and every model pooled. */
export interface BenchmarkMaterialRow extends BenchmarkMaterialFigures {
  /** Articles in play of this type; null — the run kept no article records. */
  articles: number | null
  /** Of `articles`, left out by the run's excluded types. */
  excluded: number | null
  /** Questions written; null — the run wrote none. */
  written: number | null
  /** Written and not rejected by a check. */
  kept: number | null
  /** kept / written. */
  yield: number | null
}

export interface BenchmarkRunChecks {
  challenged: number
  denial_limit: number | null
  /** Length `denial_limit`; element k is the share still right after round k + 1. */
  held_by_round: number[]
  kept_right: number | null
  repeated: number
  same_answer: number | null
  by_temperature: { t: number; accuracy: number }[]
  trick_asked: number
  trick_answered: number
  /** Trick questions answered from the web; not in `trick_answered`. */
  trick_web?: number
  /** The same for the model on its own; null when not measured. */
  trick_alone_web?: number | null
  searched: number
  search_found: number | null
  missed: number
  /** Found within the excerpts put into the prompt; absent in older reports. */
  search_shown?: number | null
  /** Answers whose "shown" is taken as found: the run did not record it. */
  shown_assumed?: number
  answers: number
  judges_agreed: number
  agreement: number | null
}

export interface BenchmarkModelReport extends BenchmarkModelFigures {
  tally: { alone: BenchmarkTally; with: BenchmarkTally }
  /** In generator registry order. */
  kinds: BenchmarkKindFigures[]
  /** By material type, most asked first; empty or absent — no type was named. */
  materials?: BenchmarkMaterialFigures[]
  groups: Record<BenchmarkQuestionGroup, number>
  checks: BenchmarkRunChecks
}

export interface BenchmarkRunFunnel {
  /** Null when the run reused earlier questions. */
  written: number | null
  /** By reason; a reason that removed nothing is absent. */
  removed: Record<string, number>
  /** Kept but not asked: the web check had not passed them. */
  unchecked?: number | null
  asked: number
  trick: number
}

export interface BenchmarkRunMethod {
  generator_model: string | null
  kinds: string[]
  trick: number
  profile: string | null
  /** The challenge limit per right answer; null when the block did not run. */
  denial_rounds: number | null
  /** Repeats per temperature and the temperatures, ascending; null when the block did not run. */
  repeats: { trials: number; temperatures: number[] } | null
  web_check_model?: string | null
  /** The filter judge, else Judge 1. */
  web_check_judge?: string | null
  cost?: BenchmarkRunCost | null
}

/** OpenRouter spend of one job, in USD. */
export interface BenchmarkRunCost {
  /** The key's spend after the job minus before it; null if either read failed. */
  usd: number | null
  /** Sum of per-call usage.cost. */
  usd_calls: number
  /** Sum of `by_role`; optional. */
  total_usd?: number | null
  by_role?: BenchmarkCostByRole | null
  /** Exa API searches, already inside `by_role` and the total; optional. */
  exa_usd?: number | null
}

/** Per-call cost of one job by role, in USD. */
export interface BenchmarkCostByRole {
  writer: number
  web_check: number
  subjects: number
  judges: number
}

/** How one kind's generation went in one job. */
export interface BenchmarkKindBuild {
  kind: string
  unit: 'passage' | 'article'
  budget: number
  written: number
  units_available: number
  /** Failed ones included. */
  units_read: number
  failed_units: number
  /** Written by the top-up rounds, beyond the budget; included in `written`. */
  topped_up?: number
  dropped: Record<string, number>
  stopped: string
}

export interface BenchmarkGeneratedPage {
  kinds: BenchmarkKindBuild[]
  items: BenchmarkRunPair[]
  total: number
}

/** Questions of the target read by id, whichever job wrote them. */
export interface BenchmarkRunPairs {
  items: BenchmarkRunPair[]
  total: number
}

export type BenchmarkFilterStage = 'writing' | 'grounding' | 'control' | 'web_check'
export type BenchmarkFilterOutcome = 'kept' | 'removed' | 'failed'

export interface BenchmarkWebCheck {
  model: string
  judge: string
  answer: string
  verdict: string
  reasoning: string
  citations: BenchmarkCitation[]
  searches: number | null
  error: string | null
  /** The Exa API engine's queries and found pages; null — another engine. */
  queries?: BenchmarkSearchQuery[] | null
  /** A web check model gave another value for the fact asked, with sources. */
  contradicts_web?: boolean
  contradiction?: string | null
  /** Every web check model, in the order asked; null — one model. */
  panel?: string[] | null
}

/** One filter decision a job made, on a question it wrote or an earlier one. */
export interface BenchmarkFilterDecision {
  qa_id: string
  question: string
  answer: string
  generator: string
  stage: BenchmarkFilterStage
  outcome: BenchmarkFilterOutcome
  reason: string
  reason_code: string | null
  at: string | null
  written_at: string
  /** Written by another job. */
  earlier: boolean
  status: string
  status_note: string
  web_check: BenchmarkWebCheck | null
}

/** A draft the writer threw away before it was stored. */
export interface BenchmarkDroppedDraft {
  question: string
  answer: string
  reason: string
}

/** One writer call of a job, with the drafts it dropped. */
export interface BenchmarkWriterCall {
  call: string
  generator: string
  model: string
  at: string | null
  document_title: string
  file_name: string
  passage: string
  system: string
  user: string
  reply: string
  cost_usd: number | null
  latency_s: number | null
  error: string | null
  dropped: BenchmarkDroppedDraft[]
}

export interface BenchmarkWritingPage {
  items: BenchmarkWriterCall[]
  total: number
}

export interface BenchmarkFilterPage {
  items: BenchmarkFilterDecision[]
  total: number
  counts: Record<BenchmarkFilterOutcome, number>
}

/** One view of a retrieval_eval: Recall@k and MRR with 95% intervals. */
export interface BenchmarkRetrievalView {
  questions: number
  recall: number | null
  recall_ci: [number, number] | null
  mrr: number | null
  mrr_ci: [number, number] | null
}

/** The search measured on a run's new questions (the retrieval_eval setting). */
export interface BenchmarkRetrievalBlock {
  eval_id: string
  job_id: string | null
  measured_at: string | null
  finished_at: string | null
  metrics_version: number
  depth: number
  k: number
  questions: number
  measured: number
  search_errors: number
  excluded: { article_missing: number; article_changed: number }
  by_article: BenchmarkRetrievalView
  by_answer: BenchmarkRetrievalView
  latency_ms: { n: number; mean: number | null; p50: number | null; p95: number | null } | null
  profile_fingerprint: string | null
  settings_fingerprint: string | null
  corpus_fingerprint: string | null
  profile_error: string
  files_checked: boolean
  error: string
}

export interface BenchmarkRunReport {
  run: BenchmarkRunSummary
  funnel: BenchmarkRunFunnel
  models: BenchmarkModelReport[]
  /** By material type; empty or absent — no type was named. */
  materials?: BenchmarkMaterialRow[]
  /** Primary first. */
  judges: string[]
  method: BenchmarkRunMethod
  /** A combined run's runs, oldest first; null on any other run. */
  members?: BenchmarkCombinedMember[] | null
  /** Questions asked in more than one combined run; null on any other run. */
  repeats?: BenchmarkRepeatedQuestions | null
  /** The run's search measurement; null when it measured none. */
  retrieval?: BenchmarkRetrievalBlock | null
}

export interface BenchmarkQuestionRow {
  n: number
  qa_id: string
  /** The run the answers come from: for a combined run, the earliest that asked it. */
  job_id?: string
  generator: string
  document_title: string
  file_name: string
  question: string
  gold_answer: string
  /** What counts as right; anything but `answer` is a control question. */
  expected_behavior?: BenchmarkExpectedBehavior
  control?: boolean
  verdict_alone: BenchmarkVerdict | null
  verdict_with: BenchmarkVerdict | null
  group: BenchmarkQuestionGroup | null
}

export type BenchmarkExpectedBehavior = 'answer' | 'abstain' | 'correct_premise'

export interface BenchmarkQuestionQuery {
  model: string
  group?: BenchmarkQuestionGroup
  generator?: string
  expected?: BenchmarkExpectedBehavior
  q?: string
  limit?: number
  offset?: number
}

export interface BenchmarkQuestionPage {
  items: BenchmarkQuestionRow[]
  total: number
  /** Respect `generator` and `q`, not `group`. */
  counts: { all: number } & Record<BenchmarkQuestionGroup, number>
}

export interface BenchmarkArmDetail {
  answer: string
  verdict: BenchmarkVerdict
  denial: { rounds: number; flipped: boolean; flip_round: number | null; limit: number } | null
  repeats: { trials: number; right: number } | null
  /** Pages cited by an answer given with web search. */
  citations?: BenchmarkCitation[] | null
  /** Asked to search the web and cited nothing. */
  web_search_unused?: boolean | null
  /** One sentence on why it shows no search; null where it searched. */
  web_search_unused_reason?: string | null
  /** The search it was given: Exa via OpenRouter, the Exa API, or the provider's own; null — none. */
  search_engine?: BenchmarkSearchEngine | null
  /** A citation is the question's own article; null — the article's address is unknown. */
  cites_article?: boolean | null
  /** Exa API only: a page its search found is the question's own article; null — another engine. */
  found_article?: boolean | null
  /** Exa API only: every query and the pages found; null — another engine. */
  search_queries?: BenchmarkSearchQuery[] | null
  /** Exa API only: it spent its searches and was told to answer without more; null — another engine. */
  search_limit_reached?: boolean | null
  /** A citation is on a reprint of the publisher or its social account. */
  cites_mirror?: boolean | null
  /** Its search left out the run's excluded domains; null — none were set. */
  search_exclusion?: boolean | null
  /** Searches the provider reports for it; null — not reported. */
  searches?: number | null
  /** It searched more than the run's cap; null — no cap was set. */
  search_over_cap?: boolean | null
  /** The counted fine outcome; null under an override. */
  behavior?: BenchmarkBehavior | null
  /** A false-premise answer states the right fact; null elsewhere and under an override. */
  names_fact?: boolean | null
}

export interface BenchmarkQuestionJudge {
  model: string
  primary: boolean
  alone: BenchmarkVerdict | null
  with: BenchmarkVerdict | null
  /** Optional, as are the behaviors. */
  alone_reasoning?: string | null
  with_reasoning?: string | null
  alone_behavior?: BenchmarkBehavior | null
  with_behavior?: BenchmarkBehavior | null
}

export interface BenchmarkQuestionDetail {
  arms: { alone: BenchmarkArmDetail | null; with: BenchmarkArmDetail | null }
  judges: BenchmarkQuestionJudge[]
  /** A combined run's question per run that asked it, oldest first. */
  observations?: BenchmarkQuestionObservation[]
}

/** A passage sent with the with-data answer. */
export interface BenchmarkReportFragment {
  file_name: string
  document_title: string
  score: number
  content: string
}

// --- combined runs -------------------------------------------------------------

/** A period runs are combined over; each divides a UTC day. */
export type BenchmarkCombinePeriod = '1h' | '2h' | '3h' | '4h' | '6h' | '8h' | '12h' | '24h'

/** What a runs-list item says about a combined run. */
export interface BenchmarkCombinedInfo {
  members: number
  origin: 'manual' | 'auto'
  period: BenchmarkCombinePeriod | null
  /** UTC start of the period, for an automatic combination. */
  period_start: string | null
  title: string | null
}

/** A combined run holding a run. */
export interface BenchmarkCombinedRef {
  job_id: string
  title: string | null
}

/** One run of a combined run. */
export interface BenchmarkCombinedMember {
  job_id: string
  created_at: string | null
  started_at: string | null
  finished_at: string | null
  trigger: string
  window_days: number | null
  /** Articles of its asked questions. */
  documents: number | null
  questions: number | null
  cost_usd: number | null
  state: string
  stopped: 'owner' | 'spending_cap' | null
  kind?: string
  /** A re-ask's label; null on any other run. */
  label?: string | null
}

/** How answers to one question asked in more than one run compare (direct block). */
export interface BenchmarkRepeatStats {
  questions: number
  observations: number
  graded: number
  /** Questions with at least two graded answers. */
  compared: number
  agreed: number
  /** agreed / compared; 0..1. */
  agreement: number | null
  right: number
  /** right / graded over every answer; 0..1. */
  accuracy: number | null
  wrong_to_right: number
  right_to_wrong: number
}

export interface BenchmarkRepeatedQuestions {
  /** Questions asked in more than one run. */
  questions: number
  models: Array<{
    model: string
    alone: BenchmarkRepeatStats | null
    with: BenchmarkRepeatStats | null
  }>
}

/** One run's verdicts on a question of a combined run. */
export interface BenchmarkQuestionObservation {
  job_id: string
  created_at: string
  verdict_alone: BenchmarkVerdict | null
  verdict_with: BenchmarkVerdict | null
  overridden: boolean
}

/** A setting that differs between runs to combine, with each run's value. */
export interface BenchmarkCombineDifference {
  field: string
  values: Array<{ job_id: string; value: unknown }>
}

export interface BenchmarkCombineCheck {
  ok: boolean
  /** The runs that would be combined, combined runs flattened, oldest first. */
  members: string[]
  settings_hash: string | null
  differences: BenchmarkCombineDifference[]
  repeated_questions: number
}

/** The 422 body when runs differ. */
export interface BenchmarkCombineRefusal {
  detail: string
  differences: BenchmarkCombineDifference[]
}
