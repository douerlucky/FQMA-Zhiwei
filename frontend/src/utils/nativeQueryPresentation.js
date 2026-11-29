// Current responses attach a database statement to its subquery. Older responses
// have only a converted query and a parallel routing record.
export function databaseLabel(source) {
  const value = typeof source === "string" ? source : "";
  if (/mysql/i.test(value)) return "MySQL";
  if (/postgres(?:ql)?/i.test(value)) return "PostgreSQL";
  if (/neo4j/i.test(value)) return "Neo4j";
  return value;
}

function nativeText(value, language) {
  if (typeof value !== "string") return "";
  const text = value.trim();
  if (!text || /<<SUBQUERY_\d+>>/.test(text)) return "";
  // Legacy slots can contain endpoint status messages, generated SPARQL,
  // or an Ontop algebra tree. Only present a recognizable database query.
  if (language === "Cypher")
    return /^(?:CYPHER|OPTIONAL\s+MATCH|MATCH|CALL|UNWIND|WITH|RETURN)\b/i.test(text) ? text : "";
  if (!/^(?:SELECT|WITH)\b/i.test(text)) return "";
  if (/^SELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?\?[\w]+|\bWHERE\s*\{/i.test(text)) return "";
  return text;
}

export function nativeQueryPresentation(record, converted, source, adapter, status) {
  const db = databaseLabel(record?.engine || source);
  const language = db === "Neo4j" ? "Cypher" : db === "MySQL" || db === "PostgreSQL" ? "SQL" : "";
  const label = language ? db + " " + language : "数据库查询语句";
  const missing = { text: "", label, note: "本步未记录" + (language ? " " + label + "。" : "数据库查询语句。") };
  if (status === "skipped") return { ...missing, note: "上游结果为空，本步已跳过数据库查询。" };
  if (status === "failed") return { ...missing, note: "本步没有取得成功的数据库响应。" };
  if (status === "unavailable") return missing;
  if (record) {
    const valid = record.language?.toLowerCase() === language.toLowerCase()
      && ["executed", "reformulated"].includes(record.provenance);
    const text = valid && language ? nativeText(record.text, language) : "";
    if (!text) return missing;
    return { text, label, note: record.provenance === "reformulated" ? "Ontop 改写" : "执行语句" };
  }
  if (status) return missing;
  const text = language ? nativeText(converted, language) : "";
  return text ? { text, label, note: adapter === "ontop" ? "已保存的 Ontop 改写" : "已保存的转换语句" } : missing;
}
