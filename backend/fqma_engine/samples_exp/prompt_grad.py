"""按 ``dataset.json.prompt_profile`` 加载提示词，缺省使用 generic。"""

from importlib import import_module

from fqma_engine import config


def _load_profile_module(module_name: str):
    """按 manifest 的可选 prompt_profile 加载；缺省时永远使用 generic。"""
    profile = str(config.DATASET_CONFIG.get("prompt_profile", "generic")).strip()
    # profile 只能是一个 Python 包名，避免管理员配置被当成任意导入路径。
    if not profile.replace("_", "").isalnum():
        raise ValueError("dataset.json 的 prompt_profile 只能包含字母、数字和下划线")
    candidates = [
        f"fqma_engine.samples_exp.{profile}.{module_name}",
    ]
    if profile != "generic":
        candidates.append(f"fqma_engine.samples_exp.generic.{module_name}")
    for path in candidates:
        try:
            return import_module(path)
        except ModuleNotFoundError as exc:
            # 只有“目标模块不存在”才允许回退，模块内部依赖失败必须直接抛出。
            if exc.name != path:
                raise
    raise RuntimeError(f"找不到提示词资料: {module_name}")


def get_templates(*, strict_switch_isolation: bool = False):
    """加载提示词模板。

    ``strict_switch_isolation`` 用于前端的本体/修复对照实验。该模式下，
    生成阶段始终使用不含项目领域词表、案例或修复诀窍的 generic 基线；本体
    ON 时新增的信息只能来自本次实际解析的 OWL，而不能来自 GMQA few-shot。
    这样 OFF/ON 唯一的知识差异才是开关本身。
    """
    if strict_switch_isolation:
        rules = import_module("fqma_engine.samples_exp.generic.prompts_rules")
        samples = import_module("fqma_engine.samples_exp.generic.sample_list")
    else:
        rules = _load_profile_module("prompts_rules")
        samples = _load_profile_module("sample_list")

    planner = rules.QueryPlannerRules
    generator = rules.SparQLGeneratorRules
    checker = rules.QueryCheckerRules
    repairer = rules.QueryRepairRules
    scheduler = rules.SubQuerySchedulerRules
    aggregator = rules.ResultAggregation_template

    # 各类样例独立截取，空类别不影响其他类别。
    planner_examples = list(getattr(samples, "QueryPlannerSamplesList", []))
    generator_examples = list(getattr(samples, "SparQLGeneratorSamplesList", []))
    repair_examples = list(getattr(samples, "SPARQLRepairSampleList", []))

    # Few-shot 必须位于当前任务之前。旧实现把样例追加在
    # ``问题：{question}`` 后面，模型最后看到的反而是某个历史样例，
    # 会偶发续写样例或忽略当前问题。这里只调整排版，不根据
    # 问题 ID、实体或答案选择样例。
    planner_few_shots = "".join(planner_examples[: config.example_use])
    planner_marker = "\n问题：{question}"
    if planner_few_shots and planner_marker in planner:
        planner = planner.replace(
            planner_marker,
            f"\n{planner_few_shots}\n━━━ 当前待规划问题 ━━━{planner_marker}",
            1,
        )
    elif planner_few_shots:
        planner = f"{planner_few_shots}\n{planner}"

    generator_few_shots = "".join(generator_examples[: config.example_use])
    if generator_few_shots:
        # 生成器的规则需要先看到当前 OWL 模式；few-shot 放在规则
        # 之后，再在最后重申当前原子子问题和依赖。因此提示的
        # 最后一个任务始终是本次请求，不是样例。
        generator += (
            generator_few_shots
            + "\n━━━ 当前待生成子问题（以此处为准） ━━━\n"
            + "当前子问题：{sub_question}\n"
            + "当前步骤语境：{root_question}\n"
            + "上游依赖：{dependencies}\n"
            + "只输出这个子问题的完整 SPARQL。\n"
        )
    repair_few_shots = "".join(repair_examples[: config.example_use])
    repair_marker = "\n原问题：{natural_language_query}"
    if repair_few_shots and repair_marker in repairer:
        repairer = repairer.replace(
            repair_marker,
            f"\n{repair_few_shots}\n━━━ 当前待修复查询 ━━━{repair_marker}",
            1,
        )
    elif repair_few_shots:
        repairer += (
            repair_few_shots
            + "\n━━━ 当前待修复查询（以此处为准） ━━━\n"
            + "原问题：{natural_language_query}\n"
            + "当前 SPARQL：{sparql_query}\n"
            + "检测问题：{detected_issues}\n"
            + "当前本体：{ontology_content}\n"
            + "只输出本次修复后的完整 SPARQL。\n"
        )

    return planner, generator, checker, repairer, scheduler, aggregator
