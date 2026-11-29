import re
from collections import Counter
from rdflib import RDF, URIRef, Variable
from fqma_engine.agents.QueryPlanningAndGeneration import SparQLGenerator
from fqma_engine.sparql_lexical import mask_sparql_comments_and_strings
import csv
import io
import json
from langchain_core.prompts import PromptTemplate
from typing import List, Dict, Any, Tuple
from fqma_engine import config
import importlib
from fqma_engine.samples_exp import prompt_grad

class ResultAggregation:
    def __init__(
        self,
        llm,
        *,
        strict_switch_isolation: bool = False,
        allow_llm_result_analysis: bool = False,
    ):
        self.llm = llm
        self.strict_switch_isolation = bool(strict_switch_isolation)
        self.allow_llm_result_analysis = bool(allow_llm_result_analysis)
        # 🔥 修复：每次__init__动态加载，不用模块级缓存变量
        try:
            # prompt_grad 已负责“数据源 profile → generic profile”的安全回退。
            _, _, _, _, _, template = prompt_grad.get_templates(
                strict_switch_isolation=strict_switch_isolation
            )
        except (ImportError, AttributeError, RuntimeError) as e:
            print(f"⚠️ 无法导入ResultAggregation_template: {e}")
            template = None
        self.aggregation_prompt = PromptTemplate(
            input_variables=["sub_question", "converted_queries", "query_results", "merged_table"],
            template=template
        )
        # 联合表的“上下文列”必须可追溯到用户原问题。
        # 这里保留一个通用提示词；真正写入表格前还会经过规则校验，
        # 避免模型凭训练样例臆造某个数据源、宿主或实验条件。
        self.context_prompt = PromptTemplate(
            input_variables=["question"],
            template="""你是联邦查询系统的表格上下文字段抽取器。
请从用户问题中抽取明确出现的全局过滤条件，例如实体、范围、干预、环境、时序、实验或统计条件。

严格规则：
1. 只能使用问题中明确出现的条件；不能根据领域常识、历史样例或查询结果补充条件。
2. 不要把“相关”“关联”误写成“丰度上升/下降”。
3. 若没有明确上下文条件，返回空 JSON 对象 {{}}。
4. 只返回 JSON 对象，不要 Markdown，不要解释。

问题：{question}
返回："""
        )

    def extract_return_fields(self, query_list: List[str], results: Dict[int, List[Any]] = None) -> Dict[
        int, List[str]]:
        result = {}
        for idx, query in enumerate(query_list, 1):
            fields = []
            query = query.strip()

            if "RETURN" in query.upper():
                fields = self._extract_neo4j_fields(query)
            elif "SELECT" in query.upper():
                fields = self._extract_sql_fields(query)

            # 用实际结果校正列数
            if results and idx in results:
                actual_data = results[idx]
                if actual_data:
                    first_row = actual_data[0]
                    actual_col_count = len(first_row) if isinstance(first_row, (list, tuple)) else 1
                    # 字段数不够时补充
                    while len(fields) < actual_col_count:
                        fields.append(f"column_{len(fields) + 1}")
                    # 字段数过多时截断
                    fields = fields[:actual_col_count]

            if not fields:
                fields = ["column_1", "column_2"]

            result[idx] = fields
            print(f"查询 {idx} 提取的字段: {fields}")

        return result

    def _extract_neo4j_fields(self, query: str) -> List[str]:
        """
        提取Neo4j查询的返回字段
        """
        fields = []

        return_pattern = r'RETURN\s+(.*?)(?:$|\s+ORDER|\s+LIMIT)'
        return_match = re.search(return_pattern, query, re.IGNORECASE | re.DOTALL)
        if return_match:
            return_content = return_match.group(1).strip()
            items = [item.strip() for item in return_content.split(',')]
            for item in items:
                alias_match = re.search(r'\s+as\s+([`"\w]+)$', item, re.IGNORECASE)
                if alias_match:
                    fields.append(alias_match.group(1).strip('`"'))
                elif '.' in item:
                    fields.append(item.split('.')[-1].strip('`"'))
                elif item:
                    fields.append(item.strip('`"'))

        # 如果没有找到 as 别名，尝试提取属性名
        if not fields:
            # 匹配 RETURN node.property 的模式
            prop_pattern = r'RETURN\s+[\w\.]+\.(\w+)'
            prop_matches = re.findall(prop_pattern, query, re.IGNORECASE)
            fields.extend(prop_matches)

        # 如果还是没有，尝试简单的 RETURN 模式
        return fields

    def _extract_sql_fields(self, query: str) -> List[str]:
        """
        提取SQL查询的字段名（改进版）
        """
        fields = []

        # 同时支持 SQL 的 ``SELECT ... FROM`` 与 Agent 生成 SPARQL 的
        # ``SELECT ... WHERE``。表头必须取投影变量，不能依赖执行器返回的
        # 匿名列序号。
        select_pattern = r'SELECT\s+(?:DISTINCT\s+)?(.*?)\s+(?:FROM|WHERE)\b'
        select_match = re.search(select_pattern, query, re.IGNORECASE | re.DOTALL)

        if select_match:
            select_content = select_match.group(1).strip()
            print(f"提取的SELECT内容: {select_content}")

            # SPARQL aggregate projections are whitespace-separated, e.g.
            # ``?paper_id (COUNT(?person) AS ?author_count)``.  Splitting
            # only on commas turns the entire projection into a malformed
            # ``?author_count)`` header and loses the dependency key.  Parse
            # this standard projection shape structurally before SQL handling.
            sparql_projection = re.compile(
                r"\(\s*(?:COUNT|SUM|AVG|MIN|MAX|SAMPLE|GROUP_CONCAT)\s*"
                r"\(\s*(?:DISTINCT\s+)?\?[A-Za-z_]\w*\s*\)\s+AS\s+"
                r"\?(?P<aggregate>[A-Za-z_]\w*)\s*\)"
                r"|\?(?P<variable>[A-Za-z_]\w*)",
                re.IGNORECASE,
            )
            sparql_matches = list(sparql_projection.finditer(select_content))
            if sparql_matches:
                residual = sparql_projection.sub("", select_content)
                if re.fullmatch(r"[\s,]*", residual):
                    return [
                        match.group("aggregate") or match.group("variable")
                        for match in sparql_matches
                    ]

            # SPARQL 投影变量以空白分隔（不是 SQL 的逗号分隔）。只有投影
            # 内容完全由变量组成时才走此分支，避免把 COUNT(?gene) 等聚合式
            # 中的内部变量误当成返回列。
            if re.fullmatch(r"(?:\?[A-Za-z_]\w*\s*,?\s*)+", select_content):
                return re.findall(r"\?([A-Za-z_]\w*)", select_content)

            # 分割字段（考虑逗号分隔）
            field_items = [item.strip() for item in select_content.split(',')]

            for item in field_items:
                item = item.strip()
                if not item:
                    continue

                # 处理 AS 别名
                if ' as ' in item.lower():
                    # 提取 AS 后面的别名
                    alias = item.lower().split(' as ')[-1].strip()
                    fields.append(alias)
                elif '.' in item:
                    # 提取表前缀后的字段名（如 hecrbm.gene_symbol -> gene_symbol）
                    field_name = item.split('.')[-1].strip()
                    fields.append(field_name)
                else:
                    # 直接使用字段名
                    fields.append(item)

        return fields

    def table_generate(self, queries: List[str], results: Dict[int, List[Any]]) -> str:
        detected_attr = self.extract_return_fields(queries, results)  # 传入results
        tables = ""
        for key, field_names in detected_attr.items():
            if not field_names:
                continue
            # 执行层可能只展示“(Ontop 改写)”，但表头必须来自 Agent 在
            # SPARQL SELECT 中声明的语义变量，并转换为评委可读的中文。
            headers = " | ".join(self._display_header(field) for field in field_names)
            separator = " | ".join(["---"] * len(field_names))
            result_data = results.get(key, [])
            rows = ""
            for row_data in result_data:
                if isinstance(row_data, (list, tuple)):
                    row_values = list(row_data[:len(field_names)])
                    while len(row_values) < len(field_names):
                        row_values.append("")
                    row_str = " | ".join(map(str, row_values))
                else:
                    row_str = str(row_data)
                rows += f"| {row_str} |\n"  # ← 关键修复
            markdown_table = f"### 查询 {key} 的结果\n\n| {headers} |\n| {separator} |\n{rows}\n"
            tables += markdown_table
        return tables

    def merged_table_generate(
        self,
        sub_question: str,
        queries: List[str],
        results: Dict[int, List[Any]],
        subqueries=None,
    ) -> Tuple[str, str]:
        """生成跨子查询联合汇总表，并同步返回CSV。"""
        detected_attr = self.extract_return_fields(queries, results)
        row_maps_by_query = self._rows_to_dicts(detected_attr, results)
        for step, subquery in enumerate(subqueries or [], 1):
            evidence = subquery.get("source_records") or {}
            if evidence.get("identity_bindings") and row_maps_by_query.get(step):
                row_maps_by_query[step] = self._source_evidence_rows(row_maps_by_query[step], evidence)
        merged_rows = self._merge_query_rows(row_maps_by_query, queries, subqueries)

        if not merged_rows:
            return "", ""

        # The combined table contains database evidence. Question text is not
        # a substitute for missing values or for unprojected source fields.
        display_rows = [self._to_display_row(row) for row in merged_rows]
        headers = self._ordered_headers(display_rows)
        markdown = self._to_markdown_table(headers, display_rows)
        csv_text = self._to_csv(headers, display_rows)
        return markdown, csv_text

    def extract_context_fields(self, question: str) -> Dict[str, str]:
        """从用户问题中抽取适合补充到联合汇总表的全局上下文字段。"""
        # 结果表属于“证据展示”，宁可少一列，也不能出现模型猜出来的假条件。
        # 因此本版本只采用可复现的规则抽取结果；LLM 不再拥有写入权限。
        context_fields = self._rule_extract_context_fields(question)
        print(f"联合汇总表上下文字段（仅使用问题明确条件）: {context_fields}")
        return context_fields

    def _parse_context_json(self, raw_text: str) -> Dict[str, Any]:
        text = raw_text.strip()
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            text = match.group(0)
        return json.loads(text)

    def _sanitize_context_fields(self, fields: Dict[str, Any]) -> Dict[str, str]:
        sanitized = {}
        for key, value in fields.items():
            clean_key = str(key).strip()
            clean_value = str(value).strip()
            if not clean_key or not clean_value or clean_value.lower() in {"null", "none", "无", "未知"}:
                continue
            clean_key = self._canonical_context_header(clean_key)
            clean_value = self._canonical_context_value(clean_key, clean_value)
            if clean_key in {"microbiota_name", "gene_symbol", "pathway", "pathway_name", "metabolite_name"}:
                continue
            sanitized[clean_key] = clean_value
        return sanitized

    def _canonical_context_header(self, header: str) -> str:
        mapping = {
            "丰度变化": "微生物丰度变化",
            "生物群变化": "变化方向",
            "微生物群变化": "变化方向",
            "微生物调控方向": "调控方向",
            "基因调控方向": "调控方向",
        }
        return mapping.get(header, header)

    def _canonical_context_value(self, header: str, value: str) -> str:
        if header == "微生物丰度变化":
            significance = "显著" if "显著" in value or re.search(r"\bsignificant(?:ly)?\b", value, re.IGNORECASE) else ""
            if "下降" in value or "降低" in value or "减少" in value:
                return f"{significance}下降"
            if "上升" in value or "升高" in value or "增加" in value:
                return f"{significance}上升"
        if header == "调控方向":
            if "抑制" in value or "减少" in value:
                return "抑制"
            if "促进" in value or "增加" in value:
                return "促进"
            if "调控" in value:
                return "调控"
        return value

    def _rule_extract_context_fields(self, question: str) -> Dict[str, str]:
        fields = {}

        if re.search(r"人类宿主|人类|human", question, re.IGNORECASE):
            fields["宿主"] = "人类宿主"
        elif re.search(r"小鼠宿主|小鼠|mouse|murine", question, re.IGNORECASE):
            fields["宿主"] = "小鼠宿主"
        elif re.search(r"生猪|猪|swine", question, re.IGNORECASE):
            fields["宿主"] = "生猪"

        # 饲养效率是实验/表型条件，不等于微生物丰度发生变化。
        if re.search(r"饲养效率|feed(?:ing)?\s+efficiency", question, re.IGNORECASE):
            fields["实验条件"] = "饲养效率"

        # 只识别带有明确边界的干预名称。旧的宽泛正则会把英文问题前半句
        # （例如 "which gut microbiota ... Metformin"）误当成药物名，造成汇总表幻觉。
        intervention_patterns = [
            ("药物", r"(?:药物)\s*([A-Za-z0-9][A-Za-z0-9 _/\-+.']*(?:（[^）]+）)?)\s*(?:干预|处理)"),
            ("药物", r"\bafter\s+([A-Za-z0-9][A-Za-z0-9 _/\-+.']*?)\s+(?:drug|medication)\s+(?:intervention|treatment)\b"),
            ("饮食", r"(?:饮食|食物)\s*([A-Za-z0-9][A-Za-z0-9 _/\-+.']*(?:（[^）]+）)?)\s*(?:干预|摄入|处理)"),
            ("饮食", r"\bafter\s+([A-Za-z0-9][A-Za-z0-9 _/\-+.']*?)\s+(?:food|diet)\s+(?:intervention|intake|treatment)\b"),
            ("疾病", r"(?:疾病)\s*([A-Za-z0-9][A-Za-z0-9 _/\-+.']*(?:（[^）]+）)?)\s*(?:状态|条件)"),
        ]
        for field_name, pattern in intervention_patterns:
            match = re.search(pattern, question, re.IGNORECASE)
            if match:
                value = self._clean_context_value(match.group(1))
                if value:
                    fields[field_name] = value

        # 仅提取问题中带引号的任意实验条件；不依赖某个数据集中的固定条件值。
        condition_match = re.search(r"在\s*[“\"']([^“”\"']+)[”\"']\s*条件下", question, re.IGNORECASE)
        if condition_match:
            fields["实验条件"] = condition_match.group(1).strip(" ：:;；\"'“”")

        pvalue_match = re.search(r"P\s*value|Pvalue|P值", question, re.IGNORECASE)
        if pvalue_match:
            range_match = re.search(r"(?:位于|落在|在)\s*([0-9.]+)\s*(?:到|至|–|-)\s*([0-9.]+)", question)
            if range_match:
                fields["Pvalue范围"] = f"{range_match.group(1)}–{range_match.group(2)}"

        abundance_up = re.search(
            r"丰度.{0,8}?(?P<cn_significant>显著)?(?:上升|升高|增加)"
            r"|(?P<en_significant>significantly\s+)?(?:increased?|higher|elevated)\s+abundance",
            question,
            re.IGNORECASE,
        )
        abundance_down = re.search(
            r"丰度.{0,8}?(?P<cn_significant>显著)?(?:下降|降低|减少)"
            r"|(?P<en_significant>significantly\s+)?(?:decreased?|lower|reduced)\s+abundance",
            question,
            re.IGNORECASE,
        )
        if abundance_up:
            significant = any(abundance_up.groupdict().values())
            fields["微生物丰度变化"] = "显著上升" if significant else "上升"
        elif abundance_down:
            significant = any(abundance_down.groupdict().values())
            fields["微生物丰度变化"] = "显著下降" if significant else "下降"

        if re.search(r"抑制.{0,12}(微生物|菌群)|减少这些微生物|减少.{0,12}(微生物|菌群)|宿主基因抑制|基因抑制", question):
            fields["调控方向"] = "抑制"
        elif re.search(r"促进.{0,12}(微生物|菌群)|增加这些微生物|促进这些微生物|宿主基因促进|基因促进", question):
            fields["调控方向"] = "促进"
        elif re.search(r"调控.{0,12}(微生物|菌群)", question):
            fields["调控方向"] = "调控"

        return fields

    def _clean_context_value(self, value: str) -> str:
        value = re.split(r"(?:干预|状态|条件|下|后|，|,|。|\?)", value.strip())[0].strip()
        return value.strip(" ：:;；\"'“”")

    def _with_context_fields(self, row: Dict[str, Any], context_fields: Dict[str, str]) -> Dict[str, Any]:
        merged = {}
        for key, value in context_fields.items():
            merged[key] = value
        merged.update(row)
        return merged

    def _to_display_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        display_row = {}
        for key, value in row.items():
            display_key = self._display_header(key)
            if display_key in display_row:
                disambiguated = f"{display_key} ({key})"
                while disambiguated in display_row:
                    disambiguated += "_"
                display_key = disambiguated
            display_row[display_key] = value
        return display_row

    def _display_header(self, header: str) -> str:
        clean_header = self._clean_header(header)
        normalized = clean_header.lower()
        normalized = re.sub(r"\s+", "", normalized)
        mapping = {
            "microbiota_name": "微生物名称",
            "microbiotaname": "微生物名称",
            "microbiota": "微生物",
            "relationship": "关系",
            "gene_symbol": "基因符号",
            "genesymbol": "基因符号",
            "gene": "基因",
            "pathway": "通路",
            "pathway_name": "通路名称",
            "pathwayname": "通路名称",
            "metabolite_name": "代谢物名称",
            "metabolitename": "代谢物名称",
            "metabolite": "代谢物",
            "pvalue": "Pvalue",
            "p_value": "Pvalue",
            "condition": "实验条件",
            "host_type": "宿主",
            "hosttype": "宿主",
            "alteration": "变化类型",
            "alteration_type": "变化类型",
        }
        return mapping.get(normalized, clean_header)

    def _rows_to_dicts(
        self,
        detected_attr: Dict[int, List[str]],
        results: Dict[int, List[Any]],
    ) -> Dict[int, List[Dict[str, Any]]]:
        row_maps_by_query = {}
        for query_idx, field_names in detected_attr.items():
            rows = []
            for row_data in results.get(query_idx, []):
                values = list(row_data) if isinstance(row_data, (list, tuple)) else [row_data]
                row = {}
                for field_name, value in zip(field_names, values):
                    clean_name = self._clean_header(field_name)
                    row[clean_name] = value
                rows.append(row)
            row_maps_by_query[query_idx] = rows
        return row_maps_by_query

    def _source_evidence_rows(self, projected, evidence):
        """Use richer source records only when their columns cover the primary projection."""
        columns = evidence.get("columns", [])
        bindings = evidence["identity_bindings"]
        if not isinstance(bindings, dict) or not columns or not isinstance(evidence.get("rows"), list):
            return projected
        field_names = [self._clean_header(bindings.get(col, col)) for col in columns]
        original = list(projected[0])
        if len(set(field_names)) != len(columns) or not set(original).issubset(field_names):
            return projected
        returned = Counter(tuple(row[k] for k in original) for row in projected)
        details = []
        for values in evidence["rows"]:
            if not isinstance(values, (list, tuple)) or len(values) != len(columns):
                return projected
            record = dict(zip(field_names, values))
            if tuple(record[k] for k in original) in returned:
                details.append(record)
        covered = Counter(tuple(row[k] for k in original) for row in details)
        if returned - covered:
            return projected
        return details

    @staticmethod
    def _record_predicates(query):
        """Resolve the full IRI for uniquely bound projection variables."""
        bindings = {}
        for _, predicate, target in SparQLGenerator._strict_sparql_bgp_triples(query) or []:
            if isinstance(target, Variable) and isinstance(predicate, URIRef) and predicate != RDF.type:
                bindings.setdefault(str(target), set()).add(predicate)
        return {name: next(iter(values)) for name, values in bindings.items() if len(values) == 1}

    def _merge_query_rows(self, row_maps_by_query, queries=None, subqueries=None):
        """Join on declared upstream variables and preserve each source field."""
        merged = None
        # For each input, keep the original variable, its final public column,
        # and its proved predicate. Later dependencies can reuse an alias even
        # when it was intentionally coalesced into the preceding step's key.
        sources = {}
        for step, rows in sorted(row_maps_by_query.items()):
            if not rows:
                return []
            query = queries[step - 1] if queries and step <= len(queries) else ""
            predicates = self._record_predicates(query)
            fields = list(rows[0])
            if merged is None:
                merged = list(rows)
                sources[step] = {f:(f,predicates.get(f)) for f in fields}
                continue
            if not merged:
                return []
            declared = re.findall(
                r"\bFILTER\s*\(\s*\?([A-Za-z_]\w*)\s+IN\s*\(\s*<<SUBQUERY_(\d+)>>\s*\)\s*\)",
                mask_sparql_comments_and_strings(query), re.IGNORECASE,
            )
            requests = [(field, [int(dep)]) for field, dep in declared] if declared else [
                (field, list(sources)) for field in fields
            ]
            # Correlated VALUES supplies both keys from the study row. The
            # OPTIONAL also binds the study host to a second predicate for
            # comparison, but does not change the origin of the input key.
            input_keys = ()
            dep_ids = {int(dep) for _, dep in declared}
            if subqueries and len(declared) > 1 and len(dep_ids) == 1:
                from fqma_engine.Tools.HostScopedAnnotation import validated_annotation_row_keys
                upstream_id = next(iter(dep_ids))
                if 1 <= upstream_id < step and upstream_id <= len(subqueries):
                    input_keys = validated_annotation_row_keys(query, subqueries[upstream_id - 1])
            pairs = {}
            for field, dependencies in requests:
                if field not in fields:
                    if declared:
                        return []
                    continue
                predicate = predicates.get(field)
                exact, aliases = set(), set()
                for dep in dependencies:
                    for name, (column, other) in sources.get(dep, {}).items():
                        if name == field and (field in input_keys or predicate is None or other is None or predicate == other):
                            exact.add(column)
                        elif predicate is not None and other == predicate:
                            aliases.add(column)
                matches = exact or aliases
                if len(matches) != 1:
                    if declared:
                        return []
                    continue
                column = next(iter(matches))
                if field in pairs and pairs[field] != column:
                    return []
                pairs[field] = column
            if not pairs:
                return []

            # Only the actual join columns have equal values by construction.
            # In particular two non-key measurements with the same variable
            # name are separate data, even when both happen to be null/equal.
            public = dict(pairs)
            occupied = set(merged[0]) | set(fields)
            for field in fields:
                if field in public:
                    continue
                column = field
                if column in merged[0]:
                    column = f"{field}_step_{step}"
                    while column in occupied:
                        column += "_"
                public[field] = column
                occupied.add(column)
            index = {}
            for row in rows:
                key = tuple(row[field] for field in pairs)
                if input_keys:
                    usable = row[input_keys[0]] not in (None, "")
                else:
                    usable = all(value is not None and value != "" for value in key)
                if usable:
                    values = {public[field]: row[field] for field in fields if field not in pairs}
                    index.setdefault(key, []).append(values)
            merged = [
                {**left, **extra} for left in merged
                for extra in index.get(tuple(left[column] for column in pairs.values()), ())
            ]
            sources[step] = {f:(public[f],predicates.get(f)) for f in fields}
        return merged or []


    def _ordered_headers(self, rows: List[Dict[str, Any]]) -> List[str]:
        preferred = [
            "宿主",
            "疾病",
            "饮食",
            "药物",
            "实验条件",
            "Pvalue范围",
            "微生物丰度变化",
            "变化方向",
            "调控方向",
            "微生物名称",
            "微生物",
            "基因符号",
            "基因",
            "通路名称",
            "通路",
            "代谢物名称",
            "代谢物",
            "变化类型",
            "Pvalue",
        ]
        headers = []
        all_keys = []
        for row in rows:
            for key in row:
                if key not in all_keys:
                    all_keys.append(key)
        for key in preferred:
            if key in all_keys:
                headers.append(key)
        for key in all_keys:
            if key not in headers:
                headers.append(key)
        return headers

    def _to_markdown_table(self, headers: List[str], rows: List[Dict[str, Any]]) -> str:
        title = "### 联合汇总表\n\n"
        header_line = "| " + " | ".join(headers) + " |"
        separator = "| " + " | ".join(["---"] * len(headers)) + " |"
        body = []
        for row in rows:
            body.append("| " + " | ".join(self._format_cell(row.get(header, "")) for header in headers) + " |")
        return title + "\n".join([header_line, separator] + body) + "\n\n"

    def _to_csv(self, headers: List[str], rows: List[Dict[str, Any]]) -> str:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([row.get(header, "") for header in headers])
        return output.getvalue()

    def _clean_header(self, header: str) -> str:
        return str(header).strip().strip('"`')

    def _format_cell(self, value: Any) -> str:
        return "—" if value is None else str(value).replace("|", "\\|").replace("\n", "<br>")

    def _normalize_value(self, value: Any) -> str:
        return str(value).strip().lower()

    def _projection_identity_name(self, field: str, query: str) -> str:
        """Canonicalise a projected variable by the predicate that binds it.

        Generators may need ``?entity`` for an RDF resource and therefore bind
        its scalar key as ``?entity_value``.  A neighbouring query can project
        that same key as ``?entity``.  Comparing variable spellings alone then
        reports a false dependency break even though both values come from the
        same OWL datatype property.  Resolve the name from the query triple;
        do not strip suffixes blindly, because unrelated ``*_value`` columns
        must remain distinct.
        """
        clean = self._clean_header(field).lstrip("?")
        if not clean:
            return ""
        predicate_matches = re.findall(
            r"(?P<predicate><[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
            rf"\s+\?{re.escape(clean)}\b",
            query or "",
            re.IGNORECASE,
        )
        canonical_predicates = set()
        for predicate in predicate_matches:
            value = str(predicate).strip("<>")
            if "#" in value:
                value = value.rsplit("#", 1)[-1]
            elif ":" in value and not value.lower().startswith(("http:", "https:")):
                value = value.split(":", 1)[-1]
            elif "/" in value:
                value = value.rstrip("/").rsplit("/", 1)[-1]
            if value and value.casefold() != "type":
                canonical_predicates.add(value.casefold())
        if len(canonical_predicates) == 1:
            return next(iter(canonical_predicates))
        return clean.casefold()

    def generate_explanations(
        self,
        sub_question: str,
        queries: List[str],
        results: Dict[int, List[Any]],
        merged_table: str = "",
    ) -> str:
        """
        生成查询结果的整体分析和解释
        """
        # 只给模型本次真实结果的有界摘要。超长通路字段若整段塞入提示，
        # 容易造成响应超时，最终页面反而只剩“查询完成”的统计句。
        converted_queries = "\n".join(
            [f"查询 {i + 1}: {query}" for i, query in enumerate(queries)]
        )
        query_results = self._prompt_result_summary(results)

        # 使用模板生成提示
        prompt = self.aggregation_prompt.format(
            sub_question=sub_question,
            converted_queries=converted_queries,
            query_results=query_results,
            merged_table=merged_table or "无联合汇总表"
        )

        # 网络抖动或模型偶发空响应不应直接抹掉综合分析；有限重试一次，
        # 不引入无限等待，也不改变严格隔离模式的数据边界。
        last_error = None
        for _attempt in range(2):
            try:
                result = self.llm.invoke(prompt)
                content = str(getattr(result, "content", "") or "").strip()
                if content:
                    return content
                last_error = RuntimeError("模型返回了空的综合分析")
            except Exception as exc:
                last_error = exc
        raise RuntimeError(f"综合分析模型连续两次失败：{last_error}")

    def dependency_projection_warnings(
        self,
        header_queries: List[str],
        results: Dict[int, List[Any]],
        subqueries: List[Dict[str, Any]] | None,
    ) -> List[str]:
        """Detect executed dependency edges that lost their join identity.

        A non-empty upstream list and a non-empty downstream list do not prove
        an association.  Every declared dependency edge must preserve at least
        one projected scalar identity (for example ``microbiota_name`` or
        ``gene_symbol``).  This check is dataset-agnostic and uses only the
        planner dependency graph plus actually executed SELECT projections.
        """
        if not subqueries:
            return []

        fields_by_query = self.extract_return_fields(header_queries, results)
        warnings = []
        for position, subquery in enumerate(subqueries, start=1):
            try:
                current_id = int(subquery.get("id", position))
            except (TypeError, ValueError):
                current_id = position
            current_fields = {
                self._clean_header(field)
                for field in fields_by_query.get(current_id, [])
                if field and not str(field).startswith("column_")
            }
            current_query = (
                header_queries[current_id - 1]
                if 0 < current_id <= len(header_queries)
                else ""
            )
            consumed_dependency_ids = {
                int(match.group("id"))
                for match in re.finditer(
                    r"FILTER\s*\(\s*\?[A-Za-z_]\w*\s+IN\s*\(\s*"
                    r"<<SUBQUERY_(?P<id>\d+)>>\s*\)\s*\)",
                    current_query,
                    re.IGNORECASE,
                )
            }
            for dependency_id in subquery.get("dependencies", []) or []:
                try:
                    upstream_id = int(dependency_id)
                except (TypeError, ValueError):
                    continue
                placeholder = f"<<SUBQUERY_{upstream_id}>>"
                if upstream_id not in consumed_dependency_ids:
                    warnings.append(
                        f"Q{upstream_id}→Q{current_id} 声明了依赖，"
                        f"但下游查询未消费 {placeholder}"
                    )
                    continue
                upstream_fields = {
                    self._clean_header(field)
                    for field in fields_by_query.get(upstream_id, [])
                    if field and not str(field).startswith("column_")
                }
                upstream_query = (
                    header_queries[upstream_id - 1]
                    if 0 < upstream_id <= len(header_queries)
                    else ""
                )
                upstream_identities = {
                    self._projection_identity_name(field, upstream_query)
                    for field in upstream_fields
                }
                current_identities = {
                    self._projection_identity_name(field, current_query)
                    for field in current_fields
                }
                if upstream_identities.intersection(current_identities):
                    continue
                upstream_label = "、".join(
                    self._display_header(field) for field in sorted(upstream_fields)
                ) or "无可识别身份列"
                current_label = "、".join(
                    self._display_header(field) for field in sorted(current_fields)
                ) or "无可识别身份列"
                warnings.append(
                    f"Q{upstream_id}→Q{current_id} 缺少共享身份字段"
                    f"（上游投影：{upstream_label}；下游投影：{current_label}）"
                )
        return warnings

    @staticmethod
    def _dependency_warning_analysis(warnings: List[str]) -> str:
        links = "；".join(warnings)
        return (
            f"跨子查询关联完整性未通过：{links}。"
            "当前保留的分查询记录只能视为独立审计结果，"
            "不能据此判断具体微生物对应哪些基因，也不能判断每个基因对应哪些通路。"
            "在共享身份字段恢复并重新执行前，不应把这些分层结果解释为完整证据链。"
        )

    @staticmethod
    def _prompt_result_summary(
        results: Dict[int, List[Any]],
        *,
        max_rows: int = 12,
        max_cell_chars: int = 900,
    ) -> str:
        """Build a bounded, factual prompt payload from executed rows."""

        lines = []
        for key in sorted(results):
            rows = list(results.get(key) or [])
            safe_rows = []
            for row in rows[:max_rows]:
                values = row if isinstance(row, (list, tuple)) else [row]
                safe_rows.append(
                    [
                        str(value)[:max_cell_chars]
                        + ("…" if len(str(value)) > max_cell_chars else "")
                        for value in values
                    ]
                )
            suffix = f"（仅展示前 {max_rows} 行）" if len(rows) > max_rows else ""
            lines.append(
                f"查询 {key}：共 {len(rows)} 行{suffix}，结果摘要：{safe_rows}"
            )
        return "\n".join(lines)

    @staticmethod
    def _compact_llm_explanation(content: Any, max_chars: int = 460) -> str:
        """Normalize the model paragraph while retaining a useful evidence-chain analysis."""
        text = str(content or "").strip()
        text = re.sub(r"^#{1,6}\s*(?:综合)?分析\s*", "", text)
        text = re.sub(
            r"^查询完成：\s*\d+\s*个子查询，\s*共返回\s*\d+\s*条记录[。.]?\s*",
            "",
            text,
        )
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) <= max_chars:
            return text

        sentence_ends = [
            match.end()
            for match in re.finditer(r"[。！？；]", text[:max_chars])
            if match.end() >= 240
        ]
        if sentence_ends:
            return text[:sentence_ends[-1]].strip()
        return text[: max_chars - 1].rstrip("，、；： ") + "…"

    @staticmethod
    def _fallback_result_analysis(
        results: Dict[int, List[Any]],
        merged_csv: str = "",
    ) -> str:
        """Return a deterministic explanation based only on executed rows.

        The LLM is still the primary explanation path.  This fallback exists so
        a temporary provider timeout never leaves the user with only a row-count
        sentence after the databases have already returned valid evidence.
        """

        counts = {int(key): len(rows or []) for key, rows in results.items()}
        count_text = "、".join(
            f"Q{key} 返回 {counts[key]} 条" for key in sorted(counts)
        ) or "本次没有形成可执行子查询"

        previews = []
        for key in sorted(results):
            values = []
            for row in list(results.get(key) or []):
                if isinstance(row, dict):
                    candidates = list(row.values())
                elif isinstance(row, (list, tuple)):
                    candidates = list(row)
                else:
                    candidates = [row]
                if not candidates:
                    continue
                value = re.sub(r"\s+", " ", str(candidates[0])).strip()
                if value and value not in values:
                    values.append(value[:54] + ("…" if len(value) > 54 else ""))
                if len(values) >= 5:
                    break
            if values:
                previews.append(f"Q{key} 代表值为{'、'.join(values)}")

        merged_rows = 0
        if merged_csv:
            try:
                merged_rows = max(
                    0,
                    len(list(csv.reader(io.StringIO(merged_csv)))) - 1,
                )
            except (csv.Error, TypeError):
                merged_rows = 0

        empty_layers = [f"Q{key}" for key, count in counts.items() if count == 0]
        if empty_layers:
            chain_text = (
                f"其中{'、'.join(empty_layers)}为空，依赖链在该层没有形成可继续传递的实证结果，"
                "因此下游结论需要谨慎解释。"
            )
        elif counts:
            chain_text = (
                "各层均返回记录，说明上游身份值已按依赖关系传递到后续数据源，"
                "并形成了可追溯的跨库证据链。"
            )
        else:
            chain_text = "当前没有可用于形成跨库证据链的执行结果。"

        preview_text = "；".join(previews)
        joined_text = (
            f"联合汇总表进一步连接出 {merged_rows} 条记录。"
            if merged_rows
            else "联合汇总表没有形成额外的可连接记录。"
        )
        return (
            f"本次联邦查询已完成分层验证：{count_text}。{chain_text}"
            + (f"关键结果中，{preview_text}。" if preview_text else "")
            + joined_text
            + "这些结果只支持当前数据库记录中的实体关联与路径对应，"
            "不能单独证明现实因果关系；具体机制仍需结合实验或独立证据验证。"
        )

    def process(
        self,
        sub_question: str,
        queries: List[str],
        results: Dict[int, List[Any]],
        header_queries: List[str] = None,
        subqueries: List[Dict[str, Any]] | None = None,
        degraded_subqueries: List[int] | None = None,
    ) -> tuple:
        """
        主方法：生成表格并让模型生成整体的分析和建议

        返回:
            tuple: (tables, explanation, merged_table, merged_csv,
                    aggregation_warnings, answer_complete,
                    valid_joint_answer_count)
        """
        print("=== 开始处理结果聚合 ===")
        print(f"子问题: {sub_question}")
        print(f"查询数量: {len(queries)}")
        print(f"结果数量: {len(results)}")

        # Ontop 的执行展示串是“(Ontop 改写)”，其中不含 SELECT 投影变量。
        # 因而执行审计仍使用 queries，而表头只从当前 Agent 实际生成的
        # header_queries（原始 SPARQL）提取；两者按子查询序号一一对应。
        header_queries = header_queries or queries

        # 先验证依赖投影，再决定能否生成联合答案。结构性断链与实际行数无关；
        # 即便数据库碰巧返回了若干值，也不能把没有共享身份的名单拼成证据链。
        tables = self.table_generate(header_queries, results).strip()
        aggregation_warnings = self.dependency_projection_warnings(
            header_queries,
            results,
            subqueries,
        )
        for subquery_id in degraded_subqueries or []:
            warning = f"Q{subquery_id} 未通过形式规则并以降级状态执行"
            if warning not in aggregation_warnings:
                aggregation_warnings.append(warning)

        answer_complete = not aggregation_warnings
        if not answer_complete:
            # 分库明细仍保留在执行轨迹和审计日志中，但断链/降级数据不能伪装成
            # 一张联合答案表。有效联合结果明确为 0，不删除任何原始数据库行。
            merged_table = ""
            merged_csv = ""
            valid_joint_answer_count = 0
        else:
            merged_table, merged_csv = self.merged_table_generate(
                sub_question,
                header_queries,
                results,
                subqueries=subqueries,
            )
            try:
                valid_joint_answer_count = max(
                    0,
                    len(list(csv.reader(io.StringIO(merged_csv)))) - 1,
                ) if merged_csv else 0
            except (csv.Error, TypeError):
                valid_joint_answer_count = 0

        # Strict mode is also the benchmark/private-data boundary: questions,
        # formal ontology summaries and SPARQL may be sent to the configured
        # model, but raw database rows must remain local.
        total_rows = sum(len(rows or []) for rows in results.values())
        completion = f"查询完成：{len(results)} 个子查询，共返回 {total_rows} 条底层记录。"
        analysis_allowed = (
            not self.strict_switch_isolation
            or getattr(self, "allow_llm_result_analysis", False)
        )
        if aggregation_warnings:
            # 关联键丢失时禁止 LLM 根据几个独立名单“脑补”连接关系。这是结果
            # 忠实性边界，不属于修复算法，也不会改写任何查询或数据库返回值。
            explanation = (
                f"{completion} 有效联合答案为 0 条。\n\n### 关联完整性警告\n\n"
                f"{self._dependency_warning_analysis(aggregation_warnings)}"
            )
        elif not analysis_allowed:
            explanation = completion
        else:
            try:
                analysis = self._compact_llm_explanation(
                    self.generate_explanations(
                        sub_question,
                        queries,
                        results,
                        merged_table,
                    )
                )
            except Exception as exc:
                # 两次 LLM 请求均失败时仍给出完全由真实返回值构造的解释；
                # 不引入外部知识，也不会只剩一行统计。
                print(f"⚠️ LLM 综合分析生成失败，使用本地事实兜底: {exc}")
                analysis = self._fallback_result_analysis(results, merged_csv)
            explanation = (
                f"{completion}\n\n### 综合分析\n\n{analysis}"
            )

        print("=== 结果聚合完成 ===")

        return (
            tables,
            explanation,
            merged_table,
            merged_csv,
            aggregation_warnings,
            answer_complete,
            valid_joint_answer_count,
        )


def main():
    """手动运行时只验证聚合器初始化；具体查询应来自当前数据源的真实执行结果。"""
    print("结果聚合器已就绪。请通过 QueryWorkflow 传入当前数据源的查询结果进行测试。")


if __name__ == '__main__':
    main()
