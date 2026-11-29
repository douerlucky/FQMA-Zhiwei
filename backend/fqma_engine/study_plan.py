"""Translate natural-language study questions into typed, composable source operations."""
from __future__ import annotations

import json
import re

from . import config

# These are source relations and their field types, not example questions.
INSTRUCTION = """你是联邦数据库查询规划器。只从用户中文题干抽取显式含义，输出一个 JSON 对象，不要 SQL 或 SPARQL。
可用的数据关系：
feed_association 是菌-饲养效率的显著关联。feed_increase 是菌-饲养效率提高关系。phenotype_study 是菌-表型的逐研究关联，可保存实验条件和 p 值。
food_abundance、drug_abundance、disorder_abundance 分别为食物、药物、疾病的菌丰度观察。parenthesized English or quoted names are exact database literals.
gene_expression 表示上一步菌的宿主基因表达观察。题所问“宿主抑制调控/宿主基因降低菌丰度”只能返回相应方向的关联记录，不做反向因果结论；单说调控不限定方向。metabolite_expression 表示菌产生代谢物、代谢物与基因表达的两条关系。
pathways 返回上一步基因的 KEGG 注释。
只支持可由这些关系完整回答的多步链。不支持的比较、计数、否定逻辑、其他数据源返回 {"unsupported":true}。
格式:
{"start":{"relation":"上一组起点关系之一","names":["原文的精确英文菌名（图题）或暴露名称（食物/药物/疾病）"],"target":null,"host":null,"direction":null,"condition":null,"pvalues":[["<",0.01]]},
"follow":{"relation":"gene_expression 或 metabolite_expression","direction":null,"host":null},
"pathways":{"ids":[],"preserve_missing":true,"raw_text":false},"study_records":true}
target 仅显式指定的表型名称，饲养效率关系本身已指定目标时不要额外翻译表型值。pvalues 只填用户明确的数学阈值，未要求用空列表。names 保留原始字符串全部标点，单个完整暴露名称不可因名称含逗号而拆开。若用户要全部微生物且没给名单，names 为空。
direction只能取 increase/decrease/null。分清丰度与表达两个研究所需的方向，要求上调和下调时不加方向过滤。host只能取 human/mouse/pig/null；不同研究可以来自不同宿主。仅过滤该研究明确限定的物种，生猪饲养效率背景不约束后续表达研究。“注明宿主”、“人或小鼠不得解释为猪”不是过滤条件。
study_records 为用户要逐项研究证据（物种、方向、文献）或明确区分研究/缺失宿主时 true，普通的实体和通路提问 false。ids 是用户提供的全部 KEGG 编号；preserve_missing 默认 true，用户明确只要有注释才 false；raw_text 仅显式要求保留库中整栏长字符串或完整原文才 true。
不读取题库。不要猜测用户未给出的样例常量。"""

START = {"food_abundance", "drug_abundance", "disorder_abundance", "feed_association", "feed_increase", "phenotype_study"}
FOLLOW = {"gene_expression", "metabolite_expression"}
KEGG_ID = re.compile(r"(?<![A-Za-z0-9_])[a-z]{2,4}\d{5}(?![A-Za-z0-9_])")
DIRECTION = {None,"increase","decrease"}
HOST = {None,"human","mouse","pig"}
OPS = {"=", ">", "<", "<=", ">="}


def _explicit_expression_host(question, host):
    """Return whether *question* scopes a species to the expression study.

    A species mentioned as part of an upstream microbiota/exposure context is
    not, by itself, a constraint on the independent host-gene study.  The
    planner has one host field on each relation, so retain a follow-host only
    when the wording explicitly attaches the species to genes/expression (or
    says where the expression evidence comes from).  This is a lexical scope
    check, not a dataset-specific exception or an answer shortcut.
    """
    if host not in HOST - {None}:
        return False
    text = str(question or "")
    species = {
        "human": ("人类", "人体", "human", "humans"),
        "mouse": ("小鼠", "mouse", "mice"),
        "pig": ("猪", "生猪", "pig", "swine"),
    }[host]
    # Possessive/source wording is unambiguous: "human genes", "genes from
    # mice", "猪的表达研究", etc.  Keep the window short so a distant
    # upstream phrase such as "生猪饲养效率相关的菌群……宿主基因" does not
    # accidentally constrain the independent expression relation.
    species_re = "(?:" + "|".join(re.escape(x) for x in species) + ")"
    gene_re = r"(?:基因|表达|转录|gene|expression|transcript)"
    patterns = (
        rf"{species_re}\s*(?:的\s*)?(?:宿主\s*)?{gene_re}",
        rf"{gene_re}\s*(?:来自|来源于|在|对应的?)\s*{species_re}",
        rf"{species_re}\s*(?:宿主|host)\s*{gene_re}",
        rf"{gene_re}[^，。；!?！？]{{0,32}}(?:宿主|物种)\s*(?:为|是|来自|限于)\s*{species_re}",
        rf"{gene_re}[^，。；!?！？]{{0,32}}(?:仅|只)(?:考虑|保留|限于|选择)\s*{species_re}",
    )
    for clause in re.split(r"[，。；!?！？]", text):
        # Cross-study permissions and prohibitions explain interpretation.
        # They cannot constrain the host of an expression observation.
        if re.search(r"不要|不能|不将|不把|不受|不限制|不同宿主|允许关联|可以来自", clause):
            continue
        if any(re.search(pattern, clause, flags=re.IGNORECASE) for pattern in patterns):
            return True
    return False


def _explicit_annotation_only(question):
    """Detect an explicit request to omit genes without local annotations."""
    text = str(question or "")
    return bool(re.search(
        r"(?:仅|只|只需|只要)\s*(?:列出|返回|保留|考虑)\s*"
        r"(?:有|存在)?\s*(?:KEGG\s*)?(?:通路|注释|注释记录)"
        r"|(?:没有|无)\s*(?:通路|注释)\s*(?:的)?\s*(?:基因|记录)\s*(?:不需要|无需|不必)",
        text,
        flags=re.IGNORECASE,
    ))

def _exact_names(items, question):
    if not isinstance(items,list) or len(items)>100:
        raise ValueError("实体名单格式不正确")
    if any(not isinstance(s,str) or not s.strip() or s not in question for s in items):
        raise ValueError("实体名单必须使用用户给出的原文")
    return list(dict.fromkeys(items))

def parse_plan(raw, question, repair):
    if not isinstance(raw,dict) or raw.get("unsupported"):
        return None
    start, follow, paths = (raw[name] for name in ("start","follow","pathways"))
    if start["relation"] not in START or follow["relation"] not in FOLLOW:
        raise ValueError("未注册的数据关系")
    for step in (start,follow):
        if step.get("direction") not in DIRECTION or step.get("host") not in HOST:
            raise ValueError("无法识别的方向或宿主")
    start["names"]=_exact_names(start["names"],question)
    if start["relation"].endswith("_abundance") and not start["names"]:
        raise ValueError("缺少暴露名")
    for name in ("condition","target"):
        if start.get(name) is not None:
            _exact_names([start[name]],question)
    conditions=start["pvalues"]
    if not isinstance(conditions,list) or len(conditions)>8:
        raise ValueError("p值条件不合法")
    for op,number in conditions:
        if op not in OPS or type(number) not in (int,float) or not 0<=number<=1:
            raise ValueError("p值条件不合法")
        if re.search(r"(?<![\d.])"+re.escape(str(number))+r"(?![\d.])",question) is None:
            raise ValueError("阈值必须来自题干")
    ids=set(_exact_names(paths["ids"],question))
    stated=set(KEGG_ID.findall(question))
    if ids!=stated and not repair:
        raise ValueError("通路编号与题干不一致")
    if not all(type(x) is bool for x in (raw["study_records"],paths["raw_text"],paths["preserve_missing"])):
        raise ValueError("记录/注释投影格式不合法")
    # Reconcile all identifiers in the user's list, including those omitted by
    # the model. Never add a pathway code or numerical threshold from elsewhere.
    paths["ids"]=sorted(stated if repair else ids)
    if paths["preserve_missing"] is False and not _explicit_annotation_only(question):
        paths["preserve_missing"] = True
    # The model sometimes copies an upstream population qualifier into the
    # independent expression relation (for example, "human gut microbiota"
    # followed by "host genes").  Do not let that silently remove valid
    # cross-host evidence.  An explicitly scoped expression species remains.
    if follow.get("host") and not _explicit_expression_host(question, follow["host"]):
        follow["host"] = None
    if start.get("condition") or conditions:
        if not start["relation"].startswith(("phenotype_","feed_")):
            raise ValueError("条件不属于当前起点")
        start["relation"]="phenotype_study"
    return raw

def plan_question(question, repair):
    if not re.search(r"菌|微生物|microb",question,re.I) or not re.search(r"通路|pathway",question,re.I):
        return None
    if not re.search(r"基因|调控|gene",question,re.I):
        return None
    error=""
    for _ in range(2 if repair else 1):
        reply=config.model.invoke([("system",INSTRUCTION+error),("human",question)]).content.strip()
        if reply.startswith(chr(96)*3):
            reply=re.sub(r"^"+chr(96)*3+r"(?:json)?\s*|\s*"+chr(96)*3+r"$","",reply,flags=re.I)
        try:
            return parse_plan(json.loads(reply),question,repair)
        except (KeyError,TypeError,ValueError) as exc:
            error="\n上一候选格式或条件不可靠。请使用完整类型字段，并核对原题的常量。"
    return None

