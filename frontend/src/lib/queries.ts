import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import {
  api,
  type AgentSessionResponse,
  type AgentSessionsResponse,
  type AgentStatus,
  type AnalyticsSummary,
  type ByDimension,
  type ByRow,
  type CalendarData,
  type DeskDaysResponse,
  type DeskRules,
  type Candle,
  type CandlesParams,
  type CreateSimTradeRequest,
  type CreateTagRequest,
  type CriticResponse,
  type DailyReview,
  type DayCalloutReport,
  type DayFields,
  type DayTradesResponse,
  type Health,
  type ImportResult,
  type DrillPublic,
  type GradeResult,
  type LearnAnswerRequest,
  type LearnBars,
  type LearnLesson,
  type LearnNotConfigured,
  type LearnToday,
  type LearnTopic,
  type LearnTopicDetail,
  type LessonTrades,
  type KnowledgeSearchResponse,
  type KnowledgeStatus,
  type KnowledgeConceptsResponse,
  type KnowledgeConceptDetail,
  type KnowledgeLessonResponse,
  type KnowledgeLessonStatus,
  type KnowledgeModulesResponse,
  type KnowledgeProgressResponse,
  type PatchTradeRequest,
  type ReplayContract,
  type ReplaySeconds,
  type ReplayDaySoFar,
  type ReviewDay,
  type ReplayFills,
  type DeskDayDetail,
  type ReplaySession,
  type ReplayTrade,
  type ReplaySessionParams,
  type SimTrade,
  type Tag,
  type Trade,
  type TradeExcursions,
  type TradeReviewResponse,
  type TradesParams,
} from "@/lib/api";

/** TanStack Query hook for a session's candles (M1 raw chart). */
export function useCandles(params: CandlesParams) {
  const { symbol, date, timeframe = "1m" } = params;
  return useQuery<Candle[]>({
    queryKey: ["candles", symbol, date, timeframe],
    queryFn: () => api.candles({ symbol, date, timeframe }),
    enabled: Boolean(symbol && date),
  });
}

/**
 * M2 replay payload: candles + causal indicator/level series + meta.
 * The whole session is fetched once, then revealed progressively client-side.
 * Timeframe + indicator params (EMA lengths, RSI period, OR minutes) are part of
 * the query key, so changing any of them refetches from the backend.
 */
/** Free replay: one picked contract's premium bars for the day (null spec = nothing picked). */
export function useReplayOptionBars(
  spec: { underlying: string; type: "call" | "put"; strike: number; date: string; timeframe: string } | null,
) {
  return useQuery({
    queryKey: ["replay-option-bars", spec?.underlying, spec?.type, spec?.strike, spec?.date, spec?.timeframe],
    queryFn: () => api.replayOptionBars(spec!),
    enabled: spec !== null,
    staleTime: 5 * 60_000,
  });
}

/** Free replay: the chain strip around `center` for the day (null spec = no chain). */
export function useReplayOptionChain(
  spec: { underlying: string; center: number; date: string; width: number } | null,
) {
  return useQuery({
    queryKey: ["replay-option-chain", spec?.underlying, spec?.center, spec?.date, spec?.width],
    queryFn: () => api.replayOptionChain(spec!),
    enabled: spec !== null,
    staleTime: 5 * 60_000,
    // Moving to the next strip keeps the last one on screen until it lands.
    placeholderData: (prev) => prev,
  });
}

export function useReplaySession(params: ReplaySessionParams) {
  const { symbol, date, timeframe = "1m", emaPeriods, rsiPeriod, orMinutes, enabled = true } = params;
  return useQuery<ReplaySession>({
    queryKey: [
      "replay-session",
      symbol,
      date,
      timeframe,
      emaPeriods?.join(",") ?? "",
      rsiPeriod ?? "",
      orMinutes ?? "",
    ],
    queryFn: () =>
      api.replaySession({ symbol, date, timeframe, emaPeriods, rsiPeriod, orMinutes }),
    enabled: enabled && Boolean(symbol && date),
  });
}

/** 'Replay my trade': the day's session started `lead` minutes before entry. */
export function useReplayTrade(tradeId: number | null, leadMinutes: number) {
  return useQuery<ReplayTrade>({
    queryKey: ["replay-trade", tradeId, leadMinutes],
    queryFn: () => api.replayTrade(tradeId as number, leadMinutes),
    enabled: tradeId !== null,
  });
}

/** Contract mode: the trade's own premium bars + stop line (no fills beyond the start). */
export function useReplayContract(tradeId: number | null, leadMinutes: number, enabled: boolean) {
  return useQuery<ReplayContract>({
    queryKey: ["replay-contract", tradeId, leadMinutes],
    queryFn: () => api.replayTradeContract(tradeId as number, leadMinutes),
    enabled: enabled && tradeId !== null,
  });
}

/**
 * Does this trade have second-level prints? Asks for the lead-start second only (at most one
 * bar), so nothing past the start is fetched. Drives whether the Seconds toggle is offered.
 */
export function useReplaySecondsProbe(tradeId: number | null, lead: number, startTs: string | null) {
  return useQuery<ReplaySeconds>({
    queryKey: ["replay-seconds-probe", tradeId, lead],
    queryFn: () => api.replayTradeSeconds(tradeId as number, { playhead: startTs as string, lead }),
    enabled: tradeId !== null && startTs !== null,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

/**
 * Fills revealed at the playhead. The server only returns fills at or before
 * `playhead`; the UI never filters hidden fills itself.
 */
export function useReplayTradeFills(tradeId: number | null, playhead: string | null) {
  return useQuery<ReplayFills>({
    queryKey: ["replay-trade-fills", tradeId, playhead],
    queryFn: () => api.replayTradeFills(tradeId as number, playhead as string),
    enabled: tradeId !== null && playhead !== null,
    placeholderData: (prev) => prev,
  });
}

/** Log a simulated trade. Returns the server-computed trade (P&L, R). */
export function useCreateSimTrade() {
  return useMutation<SimTrade, unknown, CreateSimTradeRequest>({
    mutationFn: (body) => api.createSimTrade(body),
  });
}

// ---------------------------------------------------------------------------
// M3 — journal / trades / analytics
// ---------------------------------------------------------------------------

/** Query keys that depend on the underlying trade set — refetched after import. */
const JOURNAL_ROOTS = [
  "trades",
  "analytics-summary",
  "analytics-calendar",
  "analytics-by",
  "desk-days",
  "daily-review",
] as const;

/** Import broker fills and (re)build round-trip trades. Invalidates the journal. */
export function useImportFills() {
  const qc = useQueryClient();
  return useMutation<ImportResult, unknown, void>({
    mutationFn: () => api.importFills(),
    onSuccess: () => {
      for (const root of JOURNAL_ROOTS) {
        void qc.invalidateQueries({ queryKey: [root] });
      }
    },
  });
}

/** All built trades, optionally filtered by date range / symbol / tag / sim. */
export function useTrades(params: TradesParams = {}) {
  return useQuery<Trade[]>({
    queryKey: ["trades", params],
    queryFn: () => api.trades(params),
  });
}

/** A single trade with its full enrichment. Enabled only when `id` is set. */
export function useTrade(id: number | string | null) {
  return useQuery<Trade>({
    queryKey: ["trade", id],
    queryFn: () => api.trade(id as number | string),
    enabled: id !== null && id !== undefined,
  });
}

/** PATCH a trade's enrichment. Invalidates the journal so derived stats refresh. */
export function usePatchTrade() {
  const qc = useQueryClient();
  return useMutation<
    Trade,
    unknown,
    { id: number | string; body: PatchTradeRequest }
  >({
    mutationFn: ({ id, body }) => api.patchTrade(id, body),
    onSuccess: (trade) => {
      qc.setQueryData(["trade", trade.id], trade);
      void qc.invalidateQueries({ queryKey: ["trade-review"] });
      for (const root of JOURNAL_ROOTS) {
        void qc.invalidateQueries({ queryKey: [root] });
      }
    },
  });
}

/**
 * One-tap call source (mentor | own) on a trade. After the PUT the review payload, the
 * trade, the excursions and the desk day are refetched so the rule chips and the day
 * tally follow the change.
 */
export function useSetCallSource() {
  const qc = useQueryClient();
  return useMutation<
    Trade,
    unknown,
    { id: number | string; callSource: "mentor" | "own" | null }
  >({
    mutationFn: ({ id, callSource }) => api.setCallSource(id, callSource),
    onSuccess: (trade) => {
      void qc.invalidateQueries({ queryKey: ["trade-review"] });
      void qc.invalidateQueries({ queryKey: ["trade", trade.id] });
      void qc.invalidateQueries({ queryKey: ["review-day"] });
      for (const root of JOURNAL_ROOTS) {
        void qc.invalidateQueries({ queryKey: [root] });
      }
    },
  });
}

/** All tags for the multi-select. */
export function useTags() {
  return useQuery<Tag[]>({
    queryKey: ["tags"],
    queryFn: () => api.tags(),
  });
}

/** Create a tag, then refresh the tag list. */
export function useCreateTag() {
  const qc = useQueryClient();
  return useMutation<Tag, unknown, CreateTagRequest>({
    mutationFn: (body) => api.createTag(body),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["tags"] }),
  });
}

/** Headline analytics for the stat-card row. */
export function useAnalyticsSummary(params: TradesParams = {}) {
  return useQuery<AnalyticsSummary>({
    queryKey: ["analytics-summary", params],
    queryFn: () => api.analyticsSummary(params),
  });
}

/** P&L calendar for a given `YYYY-MM` month. */
export function useAnalyticsCalendar(month: string) {
  return useQuery<CalendarData>({
    queryKey: ["analytics-calendar", month],
    queryFn: () => api.analyticsCalendar(month),
    enabled: Boolean(month),
  });
}

/** Grouped breakdown (by ticker / time-of-day / tag). */
export function useAnalyticsBy(dimension: ByDimension) {
  return useQuery<ByRow[]>({
    queryKey: ["analytics-by", dimension],
    queryFn: () => api.analyticsBy(dimension),
  });
}

/** One session's review payload (trades + summary + prompts). */
export function useDailyReview(date: string) {
  return useQuery<DailyReview>({
    queryKey: ["daily-review", date],
    queryFn: () => api.dailyReview(date),
    enabled: Boolean(date),
  });
}

/** Full review payload for a single trade: trade + fills + underlying descriptor. */
export function useTradeReview(id: number | string | null) {
  return useQuery<TradeReviewResponse>({
    queryKey: ["trade-review", id],
    queryFn: () => api.tradeReview(id as number | string),
    enabled: id !== null && id !== undefined,
  });
}

/** MAE/MFE, stop line and post-exit path for one option trade (#51). */
export function useTradeExcursions(id: number | string | null, enabled = true) {
  return useQuery<TradeExcursions>({
    queryKey: ["trade-excursions", id],
    queryFn: () => api.tradeExcursions(id as number | string),
    enabled: enabled && id !== null && id !== undefined,
  });
}

/** The desk rules (window, stop, target, rule list) for the read-only settings page. */
export function useDeskRules() {
  return useQuery<DeskRules>({
    queryKey: ["desk-rules"],
    queryFn: () => api.deskRules(),
    retry: false,
  });
}

/** Every desk day with its net, rule results and stop state (the Days home). */
export function useDeskDays() {
  return useQuery<DeskDaysResponse>({
    queryKey: ["desk-days"],
    queryFn: () => api.deskDays(),
    retry: false,
  });
}

/** The desk's view of one day: net, stop state, positions with R and rule results. */
export function useDeskDay(date: string | null) {
  return useQuery<DeskDayDetail>({
    queryKey: ["desk-day", date],
    queryFn: () => api.deskDay(date as string),
    enabled: Boolean(date),
    retry: false,
  });
}

/** Each fill next to the nearest captured callout (post-close report). */
export function useDayCallouts(date: string | null) {
  return useQuery<DayCalloutReport>({
    queryKey: ["day-callouts", date],
    queryFn: () => api.dayCallouts(date as string),
    enabled: Boolean(date),
    retry: false,
  });
}

/** The day journal (why / how it felt / notes); null until something is written. */
export function useDayFields(date: string | null) {
  return useQuery<DayFields | null>({
    queryKey: ["day-fields", date],
    queryFn: () => api.dayFields(date as string),
    enabled: Boolean(date),
    retry: false,
  });
}

/**
 * Mark a trade reviewed (or put it back in the queue). Refreshes the trade, its review
 * payload, the desk day rows and the Days home counts.
 */
export function useSetReviewed() {
  const qc = useQueryClient();
  return useMutation<Trade, unknown, { id: number | string; reviewed: boolean }>({
    mutationFn: ({ id, reviewed }) => api.setReviewed(id, reviewed),
    onSuccess: (trade) => {
      qc.setQueryData(["trade", trade.id], trade);
      void qc.invalidateQueries({ queryKey: ["trade-review"] });
      void qc.invalidateQueries({ queryKey: ["desk-day", trade.session_date] });
      void qc.invalidateQueries({ queryKey: ["desk-days"] });
    },
  });
}

/** A session-day's trade cards with sparklines. Enabled only when `date` is set. */
export function useDayTrades(date: string | null) {
  return useQuery<DayTradesResponse>({
    queryKey: ["day-trades", date],
    queryFn: () => api.dayTrades(date as string),
    enabled: Boolean(date),
  });
}

// ---------------------------------------------------------------------------
// M8a — knowledge base search
// ---------------------------------------------------------------------------

/** KB ingestion + embeddings availability (drives the Search view's empty state). */
export function useKnowledgeStatus() {
  return useQuery<KnowledgeStatus>({
    queryKey: ["knowledge-status"],
    queryFn: () => api.knowledgeStatus(),
    staleTime: 60_000,
  });
}

/**
 * Ranked transcript passages for `q`. Disabled until a non-empty query is
 * submitted (the page passes the *submitted* query, not the live input) so we
 * don't fire a request per keystroke.
 */
export function useKnowledgeSearch(q: string, k = 8) {
  return useQuery<KnowledgeSearchResponse>({
    queryKey: ["knowledge-search", q, k],
    queryFn: () => api.knowledgeSearch(q, k),
    enabled: q.trim().length > 0,
  });
}

// ---------------------------------------------------------------------------
// M8b — knowledge base: modules tree + lesson reader + progress
// ---------------------------------------------------------------------------

/** Curriculum tree: modules (ordered) with per-module coverage + lesson rows. */
export function useKnowledgeModules() {
  return useQuery<KnowledgeModulesResponse>({
    queryKey: ["knowledge-modules"],
    queryFn: () => api.knowledgeModules(),
  });
}

/** Full lesson: metadata + raw transcript + chunk anchors + progress + prev/next. */
export function useKnowledgeLesson(id: number | string | null) {
  return useQuery<KnowledgeLessonResponse>({
    queryKey: ["knowledge-lesson", id],
    queryFn: () => api.knowledgeLesson(id as number | string),
    enabled: id !== null && id !== undefined,
  });
}

/**
 * Set a lesson's reading progress (read/starred/unread). Invalidates the
 * modules tree (coverage counts + row status) and that lesson's own query so
 * the reader's toggle reflects immediately.
 */
export function useSetLessonProgress() {
  const qc = useQueryClient();
  return useMutation<
    KnowledgeProgressResponse,
    unknown,
    { id: number | string; status: KnowledgeLessonStatus }
  >({
    mutationFn: ({ id, status }) => api.knowledgeSetLessonProgress(id, status),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ["knowledge-modules"] });
      void qc.invalidateQueries({ queryKey: ["knowledge-lesson", res.lesson_id] });
    },
  });
}

// ---------------------------------------------------------------------------
// M8c — knowledge base: concepts index + concept detail
// ---------------------------------------------------------------------------

/** Concept index (grouped by category on the page). Empty state until the pass runs. */
export function useKnowledgeConcepts() {
  return useQuery<KnowledgeConceptsResponse>({
    queryKey: ["knowledge-concepts"],
    queryFn: () => api.knowledgeConcepts(),
  });
}

/** Concept detail: definition + aliases + related concepts + lessons (by weight desc). */
export function useKnowledgeConcept(slug: string | null | undefined) {
  return useQuery<KnowledgeConceptDetail>({
    queryKey: ["knowledge-concept", slug],
    queryFn: () => api.knowledgeConcept(slug as string),
    enabled: Boolean(slug),
  });
}

/** Backend health/config — exposes the active provider `mode` (mock | webull). */
export function useHealth() {
  return useQuery<Health>({
    queryKey: ["health"],
    queryFn: () => api.health(),
    staleTime: 5 * 60_000, // mode doesn't change within a session
  });
}

// ---------------------------------------------------------------------------
// M9a — Coach agents: status, Trade Critic, session history
// ---------------------------------------------------------------------------

/**
 * Agent-layer availability (drives every Critique affordance). When
 * `available` is false (TRADEDESK_LLM=none) the UI hides/disables the affordance
 * and fires no critic requests (PRD-M9 R1). Cheap + rarely changes → cached.
 */
export function useAgentStatus() {
  return useQuery<AgentStatus>({
    queryKey: ["agent-status"],
    queryFn: () => api.getAgentStatus(),
    staleTime: 5 * 60_000,
  });
}

/**
 * Run the Trade Critic for a trade. Invalidates that trade's session list so a
 * freshly-persisted critique shows up in history (PRD-M9 R4).
 */
export function useRunCritic() {
  const qc = useQueryClient();
  return useMutation<CriticResponse, unknown, number>({
    mutationFn: (tradeId) => api.runCritic(tradeId),
    onSuccess: (_res, tradeId) => {
      void qc.invalidateQueries({
        queryKey: ["agent-sessions", `trade:${tradeId}`],
      });
    },
  });
}

/** Prior critique sessions for a trade (subject_ref `trade:{id}`, kind critic). */
export function useAgentSessionsForTrade(tradeId: number | null) {
  return useQuery<AgentSessionsResponse>({
    queryKey: ["agent-sessions", tradeId != null ? `trade:${tradeId}` : null],
    queryFn: () =>
      api.listAgentSessions({
        subject_ref: `trade:${tradeId}`,
        kind: "critic",
      }),
    enabled: tradeId != null,
  });
}

/** A single agent session with its full message thread. */
export function useAgentSession(id: number | null) {
  return useQuery<AgentSessionResponse>({
    queryKey: ["agent-session", id],
    queryFn: () => api.getAgentSession(id as number),
    enabled: id != null,
  });
}

/**
 * The replayed day before this trade's entry (net so far, stop, target, cutoff,
 * call source), filtered on the server so later trades never reach the browser.
 */
export function useReplayDaySoFar(tradeId: number | null) {
  return useQuery<ReplayDaySoFar>({
    queryKey: ["replay-day-so-far", tradeId],
    queryFn: () => api.replayDaySoFar(tradeId as number),
    enabled: tradeId !== null,
    retry: false,
  });
}

/** The desk day (positions + stop result) behind the Trade review day tally. */
export function useReviewDay(date: string | null) {
  return useQuery<ReviewDay>({
    queryKey: ["review-day", date],
    queryFn: () => api.reviewDay(date as string),
    enabled: Boolean(date),
    retry: false,
  });
}

// ---------------------------------------------------------------------------
// Learn: drills, topic map, lessons
// ---------------------------------------------------------------------------

export function useLearnToday() {
  return useQuery<LearnToday | LearnNotConfigured>({
    queryKey: ["learn-today"],
    queryFn: () => api.learnToday(),
  });
}

export function useLearnTopics() {
  return useQuery<LearnTopic[] | LearnNotConfigured>({
    queryKey: ["learn-topics"],
    queryFn: () => api.learnTopics(),
  });
}

export function useLearnTopic(slug: string | undefined) {
  return useQuery<LearnTopicDetail | LearnNotConfigured>({
    queryKey: ["learn-topic", slug],
    queryFn: () => api.learnTopic(slug as string),
    enabled: Boolean(slug),
  });
}

export function useLessonTrades(id: number | undefined) {
  return useQuery<LessonTrades>({
    queryKey: ["knowledge-lesson-trades", id],
    queryFn: () => api.knowledgeLessonTrades(id as number),
    enabled: id !== undefined && Number.isFinite(id),
  });
}

export function useLearnLessons(q: string) {
  return useQuery<LearnLesson[] | LearnNotConfigured>({
    queryKey: ["learn-lessons", q],
    queryFn: () => api.learnLessons(q),
    placeholderData: (prev) => prev,
  });
}

export function useLearnDrill(id: string | undefined) {
  return useQuery<DrillPublic | LearnNotConfigured>({
    queryKey: ["learn-drill", id],
    queryFn: () => api.learnDrill(id as string),
    enabled: Boolean(id),
  });
}

/** Bars for a drill. `answered` is in the key so the full set is refetched after the answer. */
export function useLearnBars(id: string | undefined, answered: boolean, ready = true) {
  return useQuery<LearnBars | LearnNotConfigured>({
    queryKey: ["learn-bars", id, answered],
    queryFn: () => api.learnBars(id as string),
    enabled: Boolean(id) && ready,
    staleTime: 0,
    gcTime: 0,
    // Keep the pre-answer bars on screen while the full set loads after the answer.
    placeholderData: (prev) => prev,
  });
}

/** The saved grade of an already-answered drill (404 while unanswered). */
export function useLearnResult(id: string | undefined, enabled: boolean) {
  return useQuery<GradeResult>({
    queryKey: ["learn-result", id],
    queryFn: () => api.learnResult(id as string),
    enabled: Boolean(id) && enabled,
    retry: false,
  });
}

export function useLearnAnswer(id: string) {
  const qc = useQueryClient();
  return useMutation<GradeResult, unknown, LearnAnswerRequest>({
    mutationFn: (body) => api.learnAnswer(id, body),
    onSuccess: (res) => {
      qc.setQueryData(["learn-result", id], res);
      void qc.invalidateQueries({ queryKey: ["learn-today"] });
      void qc.invalidateQueries({ queryKey: ["learn-topics"] });
      void qc.invalidateQueries({ queryKey: ["learn-drill", id] });
    },
  });
}
