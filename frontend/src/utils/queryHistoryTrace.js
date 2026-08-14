function normalizeCode(value) {
  return String(value || "")
    .replace(/^```(?:sparql|sql|cypher)?\s*/i, "")
    .replace(/```\s*$/i, "")
    .trim();
}

export function normalizeThinkingSteps(steps) {
  if (!Array.isArray(steps)) return [];

  return steps
    .map((step) => {
      if (typeof step === "string") {
        return { type: "thinking", content: step };
      }
      if (!step || typeof step !== "object") return null;
      return {
        ...step,
        type: step.type || "thinking",
        content: String(step.content ?? step.data ?? ""),
      };
    })
    .filter((step) => step && step.content.trim());
}

export function hasCanonicalExecutionTrace(result) {
  return Array.isArray(result?.execution_trace) && result.execution_trace.length > 0;
}

export function resolveThinkingTrace(result, liveThinking = []) {
  // execution_trace is produced only after the backend has collected the full
  // run.  Prefer it over an in-flight Socket snapshot: HTTP and Socket.IO use
  // different transports, so the HTTP response can otherwise archive a
  // partially delivered live trace.
  const executionSteps = normalizeThinkingSteps(result?.execution_trace);
  if (executionSteps.length) return executionSteps;

  const liveSteps = normalizeThinkingSteps(liveThinking);
  if (liveSteps.length) return liveSteps;

  // `thinking` is the compatibility field used by browser histories created
  // before the backend started persisting execution_trace.
  return normalizeThinkingSteps(result?.thinking);
}

/**
 * Build the immutable response snapshot stored in the browser history.
 *
 * Keep the final result and its trace together so reopening a query can
 * reproduce the same validation/repair timeline that the user saw live.
 */
export function withThinkingTrace(result, liveThinking) {
  if (!result || typeof result !== "object" || Array.isArray(result)) return result;

  return {
    ...result,
    thinking: resolveThinkingTrace(result, liveThinking),
  };
}

/**
 * Older browser records did not persist Socket.IO events.  They still retain
 * the model's initial SPARQL and the final executed SPARQL, which is enough to
 * avoid falsely presenting a changed query as “passed without repair”.
 */
export function inferHistoricalRewrite(rawSubquery) {
  if (!rawSubquery || typeof rawSubquery !== "object") {
    return null;
  }

  const initialSparql = normalizeCode(
    rawSubquery.initial_sparql || rawSubquery.initialSparql,
  );
  const finalSparql = normalizeCode(
    rawSubquery.final_sparql ||
      rawSubquery.generated_sparql ||
      rawSubquery.finalSparql,
  );
  if (!initialSparql || !finalSparql || initialSparql === finalSparql) return null;

  return {
    action:
      "执行前查询发生过改写，但旧记录未保存逐步校验日志，无法确认修复轮次或具体冲突。",
    finalSparql,
  };
}
