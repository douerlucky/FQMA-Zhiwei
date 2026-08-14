export function getEmptyPlanningFailureCopy({
  hasError = false,
  totalSubqueries = 0,
} = {}) {
  if (!hasError || Number(totalSubqueries) > 0) return null;

  return {
    summary: "任务分解未通过校验",
    overview: "任务分解未通过校验",
    empty: "未生成可执行子问题",
  };
}
