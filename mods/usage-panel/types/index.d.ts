export type Limit = { kind: string; percentUsed: number; resetsAt?: string }

export type Live = {
  limits: Limit[]
  // When a reply last reported the limits, here or in another session; none
  // for the figures the engine had at start.
  limitsAt?: number
  contextTokens?: number
  contextWindow: number
  contextPercent?: number
  costUsd?: number
}

export type Turn = {
  id: string
  prompt: string
  startedAt: number
  startPct?: number
  isRunning: boolean
  durationMs?: number
  read?: number
  write?: number
  // Filled while the turn runs, from each step's usage.
  liveRead?: number
  liveWrite?: number
  liveWeight?: number
  // The model and effort the turn's first step ran with.
  model?: string
  effort?: string
  answerChars?: number
  toolInputChars?: number
  steps?: number
  // Filled when the turn ends.
  endPct?: number
  weight?: number
  cacheWrite?: number
  biggestResult?: number
  helpersSpawned?: number
  level?: Level
}

export type Level = 'ok' | 'warn' | 'high'

export type InsightKind = 'heavy' | 'effort'

export type Insight = {
  turnId: string
  at: number
  level: Level
  kind?: InsightKind
  short: string
  detail: string
  metrics: string
}

export type Tally = { read: number; write: number; weight: number }
export type Day = Tally & { date: string; replies: number; sessions: number }
export type Named = Tally & { name: string }
export type Conversation = Tally & { id: string; title: string; project: string; last: string }

export type History = {
  generatedAt: string
  total: number
  days: Day[]
  projects: Named[]
  models: Named[]
  sessions: Conversation[]
}

export type Recount = { isRunning: boolean; error?: string }

export type Tab = 'now' | 'week'

export type Segment = { text: string; isAnchor: boolean }

export type Helper = { id: string; type: string; description: string; status: string; seenAt: number }

export type Where = {
  segments: Segment[]
  isGit: boolean
  branch?: string
  ahead: number
  behind: number
  staged: number
  unstaged: number
  untracked: number
  conflicted: number
  stashes: number
}

// One reading of a maker's limits and when it was made.
export type Reading = { at: number; limits: Limit[] }

// One reading of Codex's limits: from its server, or from the newest record a Codex run wrote.
export type CodexReading = Reading & { plan?: string }

// What a `codex exec` run's record says of it so far: its totals, the setting
// its last turn started with, and how far its tighter window rose.
export type CodexTotals = {
  read: number
  cached: number
  write: number
  model?: string
  effort?: string
  folder: string
  rise?: number
}

// A finished `codex exec` run, totals for the whole run.
export type CodexRun = CodexTotals & { finishedAt: number }

// A `codex exec` run still at work, its totals up to its newest step.
export type CodexWork = CodexTotals & {
  startedAt: number
  steps: number
  recordId?: string
  reservation?: string
  ownerSessionId?: string
  state?: CodexRunState
  turnId?: string
  // When its latest turn started: a resumed run starts a later turn.
  turnStartedAt?: number
}

// A `codex exec` run whose latest turn finished and whose record is closed.
export type CodexEnded = CodexWork & { finishedAt: number }

// A run's record as the reader found it lately, at work or finished.
export type CodexRunState = 'running' | 'done' | 'stopped' | 'unknown'
export type CodexWorkState = CodexRunState | 'starting'
export type CodexRecord = CodexWork & { finishedAt?: number }

// The model and reasoning effort a run works with, as its tool spells them.
// No `effort` when the tool leaves it to the model's own default.
export type ModelSetting = { model: string; effort?: string }
export type CodexSetting = ModelSetting

// What the reader script reads from the run records alone.
export type CodexLocalOutput = {
  snapshot?: CodexReading
  last?: CodexRun
  // The runs at work that keep a record, the most recently written first.
  working: CodexWork[]
  // The runs that finished within the last two hours, the newest first.
  finished?: CodexEnded[]
  // Processes holding exec records open; invalid when isProcessReadFailed.
  running: number
  records?: CodexRecord[]
  isProcessReadFailed?: boolean
}

// What the reader script asks Codex's server, for one folder.
export type CodexServerOutput = {
  limits?: CodexReading
  // The setting a new `codex exec` in this folder starts with.
  configured?: CodexSetting
  error?: string
}

// One reading the sessions share, when it was made and what it said, and the
// input it was made from when its request named one; an older band writes none.
export type Shared<T> = { at: number; output: T; input?: string }

// A file of shared readings, one per key: the folder a server reading was made
// for, or none (the empty key) for a reading that is the same in every folder.
export type SharedFile<T> = { entries?: Record<string, Shared<T>> }

// Gemini's limits as the band shows them, from `agy usage` through the outside
// review's reader; `readAt` is when the reading this session last took was
// made, here or in another session, or when its own read failed.
export type Gemini = {
  limits: Limit[]
  limitsAt?: number
  readAt?: number
  // The model and thinking level the outside review starts Gemini with.
  setting?: ModelSetting
}

// What the shared Gemini reader prints: the limits as used shares, or why none.
export type GeminiOutput = {
  limits?: Limit[]
  setting?: ModelSetting
  error?: string
}

export type Codex = {
  limits: Limit[]
  limitsAt?: number
  plan?: string
  serverAt?: number
  last?: CodexRun
  working: CodexWork[]
  finished?: CodexEnded[]
  configured?: CodexSetting
  configuredAt?: number
  running: number
  records?: CodexRecord[]
  isProcessReadFailed?: boolean
  error?: string
}

// Only the app's fields needed by the shared state reader.
export interface ListedSession {
  sessionId: string
  title: string
  cwd: string
  isRunning: boolean
  lastActivityAt: string
  link?: string | null
  startedBy?: string | null
}
// Which sessions the app's list returns: this session's family only, and archived ones too.
export type SessionListFilter = { linked?: boolean; include_archived?: boolean }
// What `scripts/session_states.py` prints for every session (version 1): the
// listed fields a dashboard shows, and the state the band counts.
export interface SessionRow {
  title: string
  cwd: string
  link: string | null
  startedBy: string | null
  isRunning: boolean
  lastActivityAt: string
}
export interface SessionState {
  state: 'waiting' | 'working' | 'failed' | 'done' | 'idle' | 'unknown'
  waitingFor: string | null
  isAnswerPending: boolean
  reason: string | null
  since: number | null
  row: SessionRow
}
export interface Unreadable {
  source: string
  reason: string
}
export interface SessionStates {
  version: 1
  at: number
  unread: string[] | null
  sessions: Record<string, SessionState>
  unreadable: Unreadable[]
}
// The mark a band leaves while it makes a new reading of the session states.
export interface SessionStatesClaim {
  at: number
}

// The other sessions in each of the sidebar's states: at work, waiting for the
// person (its yellow dot), finished and unread (its blue dot).
export type SessionCounts = { working: number; waiting: number; done: number }

export type CacheTtl = '1h' | '5m'

// What this session's transcript says of its last reply: when it came and how
// long the cache it wrote lives.
export type CacheOutput = { at?: number; ttl?: CacheTtl }

// The main conversation's prompt cache: renewed by each request, and replaced
// by a summary the engine made while the session sat idle.
export type Cache = { requestAt?: number; ttlMs: number; summaryAt?: number }

export type WorkMaker = 'claude' | 'codex'

// What the session said a piece of work would take, when it said so, and the
// conversation's length then, which each Claude step reads again. Steps only
// for Claude: a session cannot foresee a Codex run's steps.
export type WorkEstimate = { minutes: number; steps?: number; setAt: number; dueAt: number; contextTokens?: number }
// Codex estimates given for a run by its budget reservation, before its record shows.
export type CodexReservations = Record<string, WorkEstimate>

// One piece of work: a reply of this session, or a codex exec run it started.
// `rise` is how far its tool's tighter window rose meanwhile, other sessions'
// use included; a Codex run has one once its record finished.
export type Work = {
  maker: WorkMaker
  id: string
  sessionId: string
  startedAt: number
  finishedAt?: number
  estimate?: WorkEstimate
  firstEstimate?: WorkEstimate
  startContext?: number
  steps: number
  tokens: number
  weight: number
  rise?: number
  // What the estimate came to when the work ended, kept as it was then.
  expected?: WorkLoad
  // A reply the person stopped, left out of the pace and the median miss.
  isAborted?: boolean
  // Set once the session heard it gave no estimate for this work.
  isTold?: boolean
  // Only for relinking legacy work; new runs are identified by recordId.
  recordStartedAt?: number
  recordId?: string
  reservation?: string
  state?: CodexWorkState
  previousState?: CodexWorkState
  turnId?: string
  model?: string
  effort?: string
  isGuessed?: boolean
  commandId?: string
  commandStartedAt?: number
  commandEstimate?: WorkEstimate
  commandFirstEstimate?: WorkEstimate
  canMatchRecord?: boolean
}

// A tool's weekly limit as a session saw it change: when, to what, and when
// that week ends. The steps every session saw make one series per tool.
export type LimitStep = { at: number; maker: WorkMaker; percentUsed: number; resetsAt?: string }

// What a session's file holds: its finished work and the limit steps it saw.
export type WorkFile = { works: Work[]; limitSteps?: LimitStep[] }

// What the estimates are figured with, from the finished work of the last 7
// days: Claude by steps times the conversation's length, Codex by minutes; the
// percent by the weekly window's rise over every session's work since its reset.
export type WorkPace = {
  weightPerStepContext?: number
  tokensPerStepContext?: number
  weightPerMinute?: number
  tokensPerMinute?: number
  percentPerWeight?: number
}

// What a piece of work is expected to cost, or did cost, in tokens, weight and
// points of the 5-hour window.
export type WorkLoad = { tokens: number; weight: number; percent?: number }

declare module 'claude-code' {
  interface PluginState {
    'usage-panel': {
      live: Shaped<Live>
      turns: Shaped<Turn[]>
      history: Shaped<History | null>
      recount: Shaped<Recount>
      tzOffset: Shaped<number>
      tab: Shaped<Tab>
      alerted: Shaped<string[]>
      where: Shaped<Where | null>
      helpers: Shaped<Helper[]>
      codex: Shaped<Codex>
      gemini: Shaped<Gemini>
      codexShown: Shaped<boolean>
      insights: Shaped<Insight[]>
      note: Shaped<Insight | null>
      tick: Shaped<number>
      loaded: Shaped<boolean>
      sessions: Shaped<SessionCounts | null>
      cache: Shaped<Cache>
      cacheTick: Shaped<number>
      works: Shaped<Work[]>
      workHistory: Shaped<Work[]>
      limitSteps: Shaped<LimitStep[]>
      limitHistory: Shaped<LimitStep[]>
      pendingCodexEstimate: Shaped<WorkEstimate | null>
      reservedCodexEstimates: Shaped<CodexReservations>
      workTick: Shaped<number>
      signedIn: Shaped<string>
    }
  }
}
