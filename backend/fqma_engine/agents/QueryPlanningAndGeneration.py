from langchain.prompts import PromptTemplate
from rdflib import Graph, Literal, URIRef, Variable
import logging
import re
import sys
from rdflib import RDF, RDFS, OWL, XSD
from rdflib.collection import Collection
from rdflib.namespace import DCTERMS
from rdflib.paths import Path as RDFPath
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql.parser import parseQuery
from rdflib.plugins.sparql.parserutils import CompValue
from fqma_engine.sparql_lexical import (
    dependency_placeholders_as_sparql_literals,
    mask_sparql_comments_and_strings,
    sparql_iri_refs,
)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

def clean_sparql_output(sparql_text):
    """清理LLM输出的SPARQL查询。

    去除```标记，修复常见的语法问题。
    """
    if not sparql_text or not isinstance(sparql_text, str):
        return ""

    # 移除```标记
    cleaned = sparql_text.strip()
    cleaned = re.sub(r'```(?:sparql)?\s*', '', cleaned)
    cleaned = re.sub(r'```\s*', '', cleaned)

    # 移除首尾空白
    cleaned = cleaned.strip()

    # 修复多余的换行
    cleaned = re.sub(r'\n\s*\n\s*\n', '\n\n', cleaned)

    return cleaned


class QueryGenerationSafetyStop(ValueError, RuntimeError):
    """A controlled fail-closed stop before physical query execution.

    This is distinct from an infrastructure or programming error.  It means
    the generated query could not prove an executable ontology/vocabulary
    contract, so continuing to a database could create a broad false-positive
    result.  Callers may present it as a safe stop while preserving the full
    diagnostic text for audit.
    """

    error_code = "QUERY_VOCABULARY_CONTRACT_STOP"
    user_message = "本体词表校验未通过，已安全停止；未访问数据库，也未生成联合答案。"


class QueryExecutableContractSafetyStop(QueryGenerationSafetyStop):
    """The generated SPARQL is unsafe to route, but the service is healthy."""

    error_code = "QUERY_EXECUTABLE_CONTRACT_STOP"
    user_message = "查询未满足最小可执行合同，已在访问数据库前安全停止。"


def _selected_variables(sparql: str) -> list[str]:
    """Return the ordered variables in a SPARQL SELECT projection.

    This is deliberately query-structure based: it knows neither a dataset nor
    a biomedical term, and is used only to preserve a declared dependency
    contract between two generated subqueries.
    """
    match = re.search(
        r"\bSELECT\s+(?:DISTINCT\s+)?(?P<projection>.*?)\bWHERE\b",
        sparql or "",
        re.IGNORECASE | re.DOTALL,
    )
    return re.findall(r"\?([A-Za-z_]\w*)", match.group("projection")) if match else []


def _normalize_dependency_placeholders(sparql: str, dependencies: list | None) -> str:
    """Repair only an unambiguous upstream-identity placeholder mismatch.

    A dependent query must filter the same identity variable that its upstream
    query selected.  If both variables are already present in the query, this
    mechanical rewrite can restore that contract without guessing a class,
    relation, table, entity, or answer.  It is a repair-stage operation and is
    never invoked while the repair switch is off.
    """
    if not sparql or not dependencies:
        return sparql

    corrected = sparql
    for dependency in dependencies:
        dependency_id = str(dependency.get("id", dependency.get("index", ""))).strip()
        if not dependency_id:
            continue
        placeholder = f"<<SUBQUERY_{dependency_id}>>"
        upstream_vars = _selected_variables(
            dependency.get("generated_sparql", dependency.get("sparql", ""))
        )
        if not upstream_vars:
            continue
        declared_handoff = str(
            dependency.get("handoff_projection_variable", "") or ""
        ).lstrip("?").strip()
        if declared_handoff:
            if declared_handoff not in upstream_vars:
                # A formal hand-off annotation that is absent from the actual
                # projection is a broken contract.  Do not silently fall back
                # to an unrelated display column.
                continue
            expected = declared_handoff
        elif len(upstream_vars) == 1:
            expected = upstream_vars[0]
        else:
            # Multi-column dependencies require an explicit class-grounded
            # hand-off.  Column zero is presentation order, not semantics.
            continue
        pattern = re.compile(
            rf"FILTER\s*\(\s*\?(?P<actual>[A-Za-z_]\w*)\s+IN\s*\(\s*{re.escape(placeholder)}\s*\)\s*\)",
            re.IGNORECASE,
        )
        match = pattern.search(corrected)
        if match and match.group("actual") == expected:
            continue
        # Rewrite/insert only when the expected variable is already present in
        # this query. Otherwise choosing a binding would be semantic invention
        # and the later formal contract must fail closed.
        if not re.search(rf"\?{re.escape(expected)}\b", corrected):
            continue
        if match:
            corrected = pattern.sub(
                f"FILTER (?{expected} IN ({placeholder}))", corrected, count=1
            )
            print(
                "🔧 依赖占位符已按上游 SELECT 投影校正："
                f"?{match.group('actual')} → ?{expected}"
            )
            continue

        # Models sometimes use scalar equality or VALUES syntax for the
        # declared multi-row hand-off.  When the exact placeholder occurs once
        # and the formally declared hand-off variable is already bound, these
        # isolated forms have one lossless executable interpretation: the
        # canonical Rule-6 FILTER IN.  Compound expressions are intentionally
        # excluded and remain fail-closed.
        structural = mask_sparql_comments_and_strings(corrected)
        if structural.count(placeholder) == 1:
            equivalent_patterns = (
                re.compile(
                    rf"FILTER\s*\(\s*\?(?P<actual>[A-Za-z_]\w*)\s*=\s*"
                    rf"\(?\s*{re.escape(placeholder)}\s*\)?\s*\)",
                    re.IGNORECASE,
                ),
                re.compile(
                    rf"FILTER\s*\(\s*\(?\s*{re.escape(placeholder)}\s*\)?"
                    rf"\s*=\s*\?(?P<actual>[A-Za-z_]\w*)\s*\)",
                    re.IGNORECASE,
                ),
                re.compile(
                    rf"VALUES\s+\?(?P<actual>[A-Za-z_]\w*)\s*"
                    rf"\{{\s*{re.escape(placeholder)}\s*\}}",
                    re.IGNORECASE,
                ),
                re.compile(
                    rf"FILTER\s*\(\s*\?(?P<actual>[A-Za-z_]\w*)\s+IN\s+"
                    rf"{re.escape(placeholder)}\s*\)",
                    re.IGNORECASE,
                ),
            )
            for equivalent in equivalent_patterns:
                equivalent_match = equivalent.search(structural)
                if equivalent_match is None:
                    continue
                start, end = equivalent_match.span()
                corrected = (
                    corrected[:start]
                    + f"FILTER (?{expected} IN ({placeholder}))"
                    + corrected[end:]
                )
                print(
                    "🔧 依赖占位符等值/VALUES 形态已按声明身份投影"
                    f"规范为 FILTER IN：?{expected}"
                )
                break
            else:
                equivalent_match = None
            if equivalent_match is not None:
                continue

        # A standalone placeholder is a frequent formatting error, but it is
        # not a SPARQL graph pattern.  When the declared hand-off variable is
        # already bound, its only executable interpretation is the standard
        # Rule-6 FILTER IN.  This is structural repair based on the declared
        # dependency projection; it consults no entity, dataset or answer.
        bare_pattern = re.compile(
            rf"(?:\{{\s*{re.escape(placeholder)}\s*\}}|"
            rf"^[ \t]*{re.escape(placeholder)}[ \t]*$)",
            re.IGNORECASE | re.MULTILINE,
        )
        without_bare, bare_count = bare_pattern.subn("", corrected)
        if not bare_count:
            continue
        structural = mask_sparql_comments_and_strings(without_bare)
        closing_brace = structural.rfind("}")
        filter_line = f"  FILTER (?{expected} IN ({placeholder}))"
        if closing_brace < 0:
            corrected = without_bare.rstrip() + "\n" + filter_line
        else:
            corrected = (
                without_bare[:closing_brace].rstrip()
                + "\n"
                + filter_line
                + "\n"
                + without_bare[closing_brace:]
            )
        print(
            "🔧 裸依赖占位符已按声明的上游身份投影改写为 FILTER IN："
            f"?{expected}"
        )
    return corrected


def _legal_dependency_filter_placeholders(sparql: str) -> set[str]:
    """Return workflow placeholders consumed by an executable ``FILTER IN``.

    A bare ``<<SUBQUERY_n>>`` is neither a graph pattern nor a dependency
    constraint.  Counting that substring as a successful hand-off would let a
    dependent query become wide once values are substituted.  This check is
    purely structural: it uses no dataset, entity, relation or answer value.
    """
    structural_text = mask_sparql_comments_and_strings(sparql or "")
    return {
        match.group("placeholder")
        for match in re.finditer(
            r"\bFILTER\s*\(\s*\?[A-Za-z_]\w*\s+IN\s*"
            r"\(\s*(?P<placeholder><<SUBQUERY_\d+>>)\s*\)\s*\)",
            structural_text,
            re.IGNORECASE,
        )
    }


class PlanContractError(QueryGenerationSafetyStop):
    """Raised when every bounded planning attempt violates the formal contract."""

    error_code = "QUERY_PLAN_CONTRACT_STOP"
    user_message = "任务分解未满足形式合同，已在生成查询和访问数据库前安全停止。"


class QueryPlanner:

    MAX_CONTRACT_RETRIES = 2
    _DISPLAY_LINEAGE_INVALIDATED = "__FQMA_DISPLAY_LINEAGE_INVALIDATED__"

    def __init__(
        self,
        llm,
        ontology_path: str | None = None,
        strict_switch_isolation: bool = False,
        source_contracts: dict[str, dict] | None = None,
        allow_record_direction_repair: bool = True,
    ):
        from fqma_engine.samples_exp import prompt_grad as pg
        planner_tmpl, _, _,_,_,_ = pg.get_templates(
            strict_switch_isolation=strict_switch_isolation
        )
        self.llm = llm
        # Planner grounding is request-local and formal: class/property IRIs,
        # prefix bindings, domain/range and ordinary labels from the active
        # OWL only.  Comments, mappings, data rows and historical vocabularies
        # are deliberately excluded.  With ontology OFF the helper returns
        # before opening any file, so an earlier ON request cannot leak terms.
        self._plan_ontology_path = ontology_path
        self._allow_record_direction_repair = allow_record_direction_repair
        self._plan_schema_summary = self._build_planner_schema_summary(
            ontology_path
        )
        self._plan_qname_by_uri: dict[str, str] = {}
        self._plan_class_parents: dict[str, set[str]] = {}
        self._plan_object_property_aliases: dict[str, set[str]] = {}
        self._plan_datatype_property_aliases: dict[str, set[str]] = {}
        self._plan_datatype_property_domains: dict[str, set[str]] = {}
        self._plan_mapped_record_fields: dict[tuple[str, str], set[str]] = {}
        self._plan_record_columns = {}
        self._plan_reference_properties: set[str] = set()
        self._plan_key_properties: set[str] = set()
        self._plan_class_key_properties: dict[str, set[str]] = {}
        self._plan_object_property_endpoints: dict[str, set[tuple[str, str]]] = {}
        self._plan_object_property_parents: dict[str, set[str]] = {}
        self._plan_object_property_inverses: dict[str, set[str]] = {}
        self._plan_labels: dict[str, list[str]] = {}
        self._plan_class_aliases, self._plan_direct_relations = self._load_plan_schema(
            ontology_path
        )
        # Planning atomicity is a physical execution property, not an OWL
        # edge-count rule.  Relational capabilities may be read from their
        # R2RML mappings; Neo4j capabilities must come exclusively from the
        # manifest's native_schema contract (never from a legacy Mapping).
        self._plan_property_sources: dict[str, set[str]] = {}
        self._plan_datatype_property_sources: dict[str, set[str]] = {}
        self._plan_source_engines: dict[str, str] = {}
        self._plan_source_priorities: dict[str, int] = {}
        self._plan_native_direct_properties: dict[str, set[str]] = {}
        self._plan_native_relationship_entities: dict[str, list[dict]] = {}
        self._load_plan_source_capabilities(source_contracts or {})
        self._plan_source_capability_summary = (
            self._build_planner_source_capability_summary()
        )
        self.plan_prompt = PromptTemplate(
            input_variables=["question", "ontology_schema", "source_capabilities"],
            template=planner_tmpl
        )
        from fqma_engine.samples_exp.generic.prompts_rules import (
            QueryPlannerStructuralRetryRules,
        )
        self.plan_structural_retry_prompt = PromptTemplate(
            input_variables=[
                "question",
                "ontology_schema",
                "source_capabilities",
                "previous_plan",
                "contract_violations",
            ],
            template=QueryPlannerStructuralRetryRules,
        )

    def decompose_query(self, question):
        """生成带依赖关系的子查询计划"""
        chain = self.plan_prompt | self.llm
        result = chain.invoke({
            "question": question,
            "ontology_schema": self._plan_schema_summary,
            "source_capabilities": self._plan_source_capability_summary,
        })
        return result.content

    def _retry_structurally_invalid_plan(
        self,
        question: str,
        previous_plan: str,
    ) -> str:
        """Ask for one request-local replan using only formal diagnostics."""
        chain = self.plan_structural_retry_prompt | self.llm
        result = chain.invoke({
            "question": question,
            "ontology_schema": self._plan_schema_summary,
            "source_capabilities": self._plan_source_capability_summary,
            "previous_plan": previous_plan,
            "contract_violations": "\n".join(
                f"- {item}"
                for item in getattr(
                    self,
                    "_pending_plan_contract_violations",
                    (),
                )
            ) or "- 计划未满足请求级形式契约",
        })
        return result.content

    @staticmethod
    def _parse_subquery_candidate(decomposed_text: str) -> tuple[list[dict], list[str]]:
        """Parse the complete numbered plan and report every discarded line.

        Partial parsing used to turn a three-line malformed response into a
        seemingly valid one- or two-node workflow.  A candidate is now either
        fully represented by the declared format or rejected before SPARQL
        generation.  The parser remains domain-neutral.
        """
        subqueries: list[dict] = []
        errors: list[str] = []
        # A model may wrap fields for readability.  Parse logical numbered
        # records rather than requiring the display/formal fields to remain on
        # the header's physical line.  The dependency header itself stays
        # strict and machine-readable.
        record_pattern = re.compile(
            r"^\s*(?:[-*]\s*)?(?P<id>\d+)[.\)、]\s*"
            r"(?:\*\*\s*)?[\[【]\s*依赖\s*[:：]\s*"
            r"(?P<deps>无|none|\d+(?:\s*[,，、]\s*\d+)*)"
            r"\s*[\]】](?:\s*\*\*)?\s*(?P<body>.*)$",
            re.IGNORECASE,
        )
        field_label = {
            "display": r"(?:展示问题|display\s+question)",
            "formal": r"(?:机器计划|formal\s+plan|machine\s+plan)",
        }
        dual_bracket_pattern = re.compile(
            rf"^\s*(?:\*\*\s*)?[\[【]\s*{field_label['display']}"
            rf"\s*[:：]\s*(?P<display>.*?)[\]】](?:\s*\*\*)?\s*"
            rf"(?:\*\*\s*)?[\[【]\s*{field_label['formal']}"
            rf"\s*[:：]\s*(?P<formal>\S.*?)[\]】](?:\s*\*\*)?\s*$",
            re.IGNORECASE | re.DOTALL,
        )
        dual_label_pattern = re.compile(
            rf"^\s*(?:\*\*\s*)?{field_label['display']}\s*[:：]"
            rf"(?:\s*\*\*)?\s*(?P<display>.*?)\s+"
            rf"(?:\*\*\s*)?{field_label['formal']}\s*[:：]"
            rf"(?:\s*\*\*)?\s*(?P<formal>\S.*?)\s*$",
            re.IGNORECASE | re.DOTALL,
        )
        any_field_marker = re.compile(
            rf"{field_label['display']}\s*[:：]|"
            rf"{field_label['formal']}\s*[:：]",
            re.IGNORECASE,
        )

        records: list[tuple[int, re.Match, list[str]]] = []
        current: tuple[int, re.Match, list[str]] | None = None

        def flush_current() -> None:
            nonlocal current
            if current is not None:
                records.append(current)
                current = None

        for line_number, raw_line in enumerate(
            str(decomposed_text or "").splitlines(), start=1
        ):
            line = raw_line.strip()
            if not line or re.fullmatch(r"```(?:text)?", line, re.IGNORECASE):
                continue
            match = record_pattern.fullmatch(raw_line)
            if match is not None:
                flush_current()
                body_lines = [match.group("body").strip()]
                current = (line_number, match, body_lines)
                continue
            if re.match(r"^\s*(?:[-*]\s*)?\d+[.\)、]", raw_line):
                flush_current()
                errors.append(f"第 {line_number} 行不符合编号/依赖格式")
                continue
            if current is None:
                errors.append(f"第 {line_number} 行不符合编号/依赖格式")
                continue
            current[2].append(line)
        flush_current()

        for line_number, match, body_lines in records:
            dependency_text = match.group("deps").strip()
            dependencies = [] if dependency_text.casefold() in {"无", "none"} else [
                int(value.strip())
                for value in re.split(r"[,，、]", dependency_text)
            ]
            body = "\n".join(value for value in body_lines if value).strip()
            if not body:
                errors.append(f"第 {line_number} 行的子查询内容为空")
                continue
            dual_text = (
                dual_bracket_pattern.fullmatch(body)
                or dual_label_pattern.fullmatch(body)
            )
            formal_question = (
                dual_text.group("formal").strip()
                if dual_text is not None
                else body
            )
            display_question = (
                dual_text.group("display").strip()
                if dual_text is not None
                else ""
            )
            if dual_text is not None and not display_question:
                errors.append(f"第 {line_number} 行的展示问题为空")
                continue
            if dual_text is None and any_field_marker.search(body):
                # One labelled field without its counterpart is not a legacy
                # single-field plan.  Reject it so validation/retry cannot
                # mistake user-facing prose for executable formal text.
                errors.append(f"第 {line_number} 行的展示问题/机器计划字段不完整")
                continue
            subqueries.append({
                "id": int(match.group("id")),
                # ``question`` remains the executable, ontology-grounded plan
                # for backward compatibility with every downstream agent.
                # The UI must render ``display_question`` instead.
                "question": formal_question,
                "formal_question": formal_question,
                "display_question": display_question,
                "dependencies": dependencies,
            })
        return subqueries, errors

    def parse_subqueries(self, decomposed_text):
        """
        解析分解后的文本，提取子查询及其依赖关系

        返回格式:
        [
            {"id": 1, "question": "子查询1", "dependencies": []},
            {"id": 2, "question": "子查询2", "dependencies": [1]},
            ...
        ]
        """
        subqueries, _errors = self._parse_subquery_candidate(decomposed_text)
        return subqueries

    @staticmethod
    def _clean_display_question(value: object) -> str:
        """Normalize planner-authored display text without changing meaning."""
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _display_question_is_user_facing(
        self,
        value: str,
        *,
        root_question: str = "",
    ) -> bool:
        """Reject machine-plan syntax from the public planning view."""
        text = self._clean_display_question(value)
        if not text:
            return False
        if root_question and self._normalized_plan_sentence(text) == (
            self._normalized_plan_sentence(root_question)
        ):
            return False
        if re.search(
            r"(?<![\w.-])[A-Za-z_]\w*:[A-Za-z_]\w*(?![\w.-])|"
            r"(?:->|→)|"
            r"\b(?:return\s+identity\s+values?|traverse|constrain(?:ed)?)\b|"
            r"\bdeclared\s+upstream\s+dependency\b|"
            r"(?:字面量条件|上游依赖合同)|"
            r"(?:物理源|返回类|遍历对象属性|"
            r"physical\s+source|formal\s+plan|object\s+property\s+path)\s*:",
            text,
            re.IGNORECASE,
        ):
            return False
        source_names = {
            source.casefold()
            for sources in getattr(self, "_plan_property_sources", {}).values()
            for source in sources
            if source
        }
        lowered = text.casefold()
        return not any(
            re.search(
                rf"(?<![\w.-]){re.escape(source)}(?![\w.-])",
                lowered,
            )
            for source in source_names
        )

    def _display_datatype_properties(self, value: str) -> set[str]:
        """Resolve only unambiguous OWL attribute names in display prose.

        Natural questions contain many ordinary words, so this intentionally
        does not reuse the permissive machine-plan QName matcher.  A label or
        readable alias must be distinctive, must occur as a complete phrase,
        and must resolve to exactly one active DatatypeProperty.  Generic
        tokens such as ``name``/``value``/``id`` are ignored rather than used
        as evidence that a display question claims an attribute.
        """
        text = self._clean_display_question(value)
        if not text:
            return set()
        generic = {
            "id", "identifier", "code", "name", "value", "type",
            "result", "change", "data", "property", "attribute",
            "编号", "标识", "名称", "值", "类型", "结果", "数据", "属性",
        }

        def normalized_aliases(raw: object) -> set[str]:
            source = str(raw or "").strip().casefold()
            if not source:
                return set()
            if re.search(r"[\u3400-\u9fff]", source):
                compact = re.sub(r"\s+", "", source)
                return {compact} if len(compact) >= 2 and compact not in generic else set()
            normalized = re.sub(r"[-\s]+", " ", source.replace("_", " "))
            normalized = re.sub(r"[^a-z0-9 ]+", "", normalized)
            normalized = re.sub(r"\s+", " ", normalized).strip()
            variants = {normalized}
            stripped = re.sub(
                r"^(?:has|have|is|are|was|were)\s+"
                r"(?:(?:the|a|an)\s+)?",
                "",
                normalized,
            )
            if stripped:
                variants.add(stripped)
            return {
                candidate
                for candidate in variants
                if candidate not in generic
                and (
                    len(candidate) >= 4
                    or len(candidate.split()) >= 2
                )
            }

        aliases: dict[str, set[str]] = {}
        for property_uri in getattr(
            self,
            "_plan_datatype_property_aliases",
            {},
        ):
            raw_values = {
                *getattr(
                    self,
                    "_plan_datatype_property_aliases",
                    {},
                ).get(property_uri, set()),
                *getattr(self, "_plan_labels", {}).get(property_uri, []),
            }
            for raw in raw_values:
                for alias in normalized_aliases(raw):
                    aliases.setdefault(alias, set()).add(property_uri)

        chinese_text = re.sub(r"\s+", "", text.casefold())
        english_text = re.sub(
            r"\s+",
            " ",
            re.sub(
                r"[^a-z0-9 ]+",
                " ",
                text.casefold().replace("_", " ").replace("-", ""),
            ),
        ).strip()
        found: set[str] = set()
        for alias, properties in aliases.items():
            if len(properties) != 1:
                continue
            if re.search(r"[\u3400-\u9fff]", alias):
                matched = alias in chinese_text
            else:
                compact_alias = alias.replace("-", "")
                matched = bool(re.search(
                    rf"(?<![a-z0-9]){re.escape(compact_alias)}"
                    r"(?![a-z0-9])",
                    english_text,
                ))
            if matched:
                found.update(properties)
        return found

    def _display_matches_formal_datatypes(
        self,
        display: str,
        formal: str,
    ) -> bool:
        """Reject a display that explicitly promises absent payload fields."""
        claimed = self._display_datatype_properties(display)
        if not claimed:
            return True
        formal_properties = self._datatype_properties_mentioned_in_plan_line(
            self._mask_quoted_plan_literals(formal)
        )
        keys = getattr(self, "_plan_key_properties", set())
        return not ((claimed - keys) - (formal_properties - keys))

    def _display_return_datatype_properties(self, value: str) -> set[str]:
        """Resolve attributes explicitly requested in a return/output clause.

        Input identifiers often occur earlier in the same sentence (for
        example, an author ID used as a filter).  Treating every mentioned
        attribute as requested output would copy that input key into a
        downstream payload branch.  Only prose after an explicit return verb
        is eligible here; attribute resolution itself remains OWL-derived.
        """
        text = self._clean_display_question(value)
        marker = re.search(
            r"(?:返回|输出|给出|列出)|"
            r"\b(?:return|show|provide|list)\b",
            text,
            re.IGNORECASE,
        )
        if marker is None:
            return set()
        return self._display_datatype_properties(text[marker.end():])

    def _fallback_display_question(
        self,
        formal_question: str,
        *,
        step_id: int,
        dependencies: list[int],
        expected_output_classes: list[str] | None = None,
        dependency_handoff_classes: dict[str, str] | None = None,
    ) -> str:
        """Return a safe compatibility label for legacy one-text plans.

        New prompts provide a separate natural-language question.  Historical
        tests, saved plans and third-party prompt profiles can still emit the
        former one-text format, so they need a non-empty display field without
        another LLM call.  This fallback uses only the current formal sentence:
        it removes execution metadata and QName path notation, but never adds
        a domain entity, relation or answer.
        """
        text = self._clean_display_question(formal_question)
        embedded_prose = re.split(
            r"(?:^|[;；])\s*(?:子查询|natural\s+query)\s*:\s*",
            text,
            maxsplit=1,
            flags=re.IGNORECASE,
        )
        if len(embedded_prose) == 2 and embedded_prose[1].strip():
            text = embedded_prose[1].strip()
        machine_plan = bool(re.search(
            r"(?<![\w.-])[A-Za-z_]\w*:[A-Za-z_]\w*(?![\w.-])|"
            r"(?:->|→)|"
            r"\b(?:return|retrieve|output|traverse|constrain(?:ed)?)\b|"
            r"(?:返回类|遍历对象属性|字面量条件)",
            text,
            re.IGNORECASE,
        ))

        def chinese_label(term_uri: str | None, fallback: str) -> str:
            if not term_uri:
                return fallback
            labels = getattr(self, "_plan_labels", {}).get(str(term_uri), [])
            return next(
                (value for value in labels if re.search(r"[\u3400-\u9fff]", value)),
                fallback,
            )

        def resolve_class(local_name: str | None) -> str | None:
            matches = [
                uri for uri in self._plan_class_aliases
                if self._local_name(uri).casefold() == str(local_name or "").casefold()
            ]
            return matches[0] if len(matches) == 1 else None

        # A plan node created by a deterministic split has no authored prose.
        # Render a Chinese question from its OWL endpoint contract instead of
        # leaking the internal English plan language into the public trace.
        if machine_plan:
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            datatype_properties = (
                self._datatype_properties_mentioned_in_plan_line(
                    self._mask_quoted_plan_literals(text)
                )
            )
            handoff_values = list((dependency_handoff_classes or {}).values())
            answer_values = [
                value for value in (expected_output_classes or [])
                if value not in handoff_values
            ]
            if not dependencies and len(properties) == 1 and len(answer_values) == 1:
                property_uri = next(iter(properties))
                endpoints = self._plan_object_property_endpoints.get(
                    property_uri,
                    set(),
                )
                answer_uri = resolve_class(answer_values[0])
                if len(endpoints) == 1 and answer_uri is not None:
                    source_uri, target_uri = next(iter(endpoints))
                    if answer_uri == target_uri:
                        input_uri = source_uri
                    elif answer_uri == source_uri:
                        input_uri = target_uri
                    else:
                        input_uri = None
                    if input_uri is not None:
                        input_label = chinese_label(input_uri, "起点实体")
                        answer_label = chinese_label(answer_uri, "相关实体")
                        relation_label = chinese_label(property_uri, "当前关系")
                        qname_to_uri = {
                            value: uri
                            for uri, value in getattr(
                                self,
                                "_plan_qname_by_uri",
                                {},
                            ).items()
                        }
                        constraint = re.search(
                            r"\bconstrain\s+(?P<class>[A-Za-z_]\w*:"
                            r"[A-Za-z_]\w*)\s+by\s+"
                            r"(?P<key>[A-Za-z_]\w*:[A-Za-z_]\w*)\s*=\s*"
                            r"(?P<value>[^;.。]+)",
                            text,
                            re.IGNORECASE,
                        )
                        prefix = ""
                        if constraint is not None:
                            constrained_uri = qname_to_uri.get(
                                constraint.group("class")
                            )
                            key_uri = qname_to_uri.get(constraint.group("key"))
                            if constrained_uri == input_uri and key_uri is not None:
                                key_label = chinese_label(key_uri, "标识")
                                if key_label.startswith(input_label):
                                    key_label = key_label[len(input_label):].strip()
                                prefix = (
                                    f"{key_label or '标识'}为"
                                    f"{constraint.group('value').strip()}的"
                                )
                        return (
                            f"{prefix}{input_label}通过“{relation_label}”"
                            f"关联了哪些{answer_label}？"
                        )
            if dependencies and len(properties) == 1 and len(handoff_values) == 1:
                property_uri = next(iter(properties))
                endpoints = self._plan_object_property_endpoints.get(property_uri, set())
                if len(endpoints) == 1:
                    source_uri, target_uri = next(iter(endpoints))
                    handoff_uri = resolve_class(handoff_values[0])
                    answer_uri = resolve_class(answer_values[0]) if len(answer_values) == 1 else None
                    relation = chinese_label(property_uri, "当前关系")
                    dependency_text = "、".join(f"Q{value}" for value in dependencies)
                    if handoff_uri == source_uri and answer_uri == target_uri:
                        return (
                            f"子问题 {dependency_text} 得到的"
                            f"{chinese_label(source_uri, '实体')}"
                            f"通过“{relation}”关联了哪些"
                            f"{chinese_label(target_uri, '下一阶段实体')}？"
                        )
                    if handoff_uri == target_uri and answer_uri == source_uri:
                        return (
                            f"哪些{chinese_label(source_uri, '下一阶段实体')}"
                            f"通过“{relation}”关联子问题 "
                            f"{dependency_text} 得到的"
                            f"{chinese_label(target_uri, '实体')}？"
                        )
            if dependencies and datatype_properties:
                dependency_text = "、".join(f"Q{value}" for value in dependencies)
                handoff_uri = (
                    resolve_class(handoff_values[0])
                    if len(handoff_values) == 1
                    else None
                )
                entity_label = chinese_label(handoff_uri, "实体")
                payload_properties = (
                    datatype_properties
                    - getattr(self, "_plan_key_properties", set())
                )
                visible_properties = payload_properties or datatype_properties
                property_labels = [
                    chinese_label(property_uri, "")
                    for property_uri in sorted(
                        visible_properties,
                        key=self._local_name,
                    )
                ]
                property_labels = [
                    value for value in property_labels if value
                ]
                requested = "、".join(property_labels) or "本阶段属性信息"
                return (
                    f"查询子问题 {dependency_text} 所得"
                    f"{entity_label}的{requested}？"
                )
            if dependencies:
                dependency_text = "、".join(f"Q{value}" for value in dependencies)
                return f"基于子问题 {dependency_text} 的结果，查询下一阶段的相关实体？"
            return "根据原始问题的条件，查询当前阶段的相关实体？"
        # Prefer an explicitly supplied prose clause when a legacy profile put
        # machine metadata before it.
        prose_parts = re.split(
            r"(?:^|[;；])\s*(?:子查询|natural\s+query)\s*:\s*",
            text,
            maxsplit=1,
            flags=re.IGNORECASE,
        )
        if len(prose_parts) == 2 and prose_parts[1].strip():
            text = prose_parts[1].strip()

        text = re.sub(
            r"(?:^|[;；])\s*(?:物理源|physical\s+source)\s*:\s*"
            r"[^;；]*",
            "",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"(?:^|[;；])\s*(?:遍历对象属性|object\s+property\s+path)\s*:\s*"
            r"[^;；]*",
            "",
            text,
            flags=re.IGNORECASE,
        )
        # A full QName edge is implementation detail, not a user-facing
        # subquestion.  Removing it is safer than inventing a translation.
        qname = r"(?:[A-Za-z_]\w*:)[A-Za-z_]\w*"
        text = re.sub(
            rf"{qname}\s*(?:->|→)\s*{qname}\s*(?:->|→)\s*{qname}",
            "上述关系",
            text,
        )
        text = re.sub(rf"(?<![\w.-]){qname}(?![\w.-])", "相关实体", text)
        text = re.sub(r"\s*([;；])\s*", r"\1", text).strip(" ;；")
        text = self._clean_display_question(text)
        if not text:
            relation = (
                f"基于子问题 Q{'、Q'.join(map(str, dependencies))} 的结果"
                if dependencies
                else "根据原始问题的条件"
            )
            text = f"{relation}查询当前步骤所需的信息"
        if text[-1:] not in "？?!！。.":
            text += "？"
        return text

    def _attach_display_questions(
        self,
        normalized: list[dict],
        original: list[dict],
        *,
        root_question: str = "",
    ) -> list[dict]:
        """Attach user-facing questions after all formal plan rewrites.

        Normalizers are intentionally free to split or merge machine plan
        nodes.  Exact surviving formal nodes retain the planner-authored
        natural question; rewritten nodes receive the conservative legacy
        fallback.  The executable ``question`` is never replaced.
        """
        authored_by_formal: dict[str, str] = {}
        authored_by_id: dict[int, str] = {}
        authored_properties_by_id: dict[int, set[str]] = {}
        for item in original:
            formal = str(item.get("question", "") or "").strip()
            display = self._clean_display_question(item.get("display_question"))
            if display and self._display_question_is_user_facing(
                display,
                root_question=root_question,
            ):
                try:
                    authored_id = int(item.get("id"))
                    authored_by_id[authored_id] = display
                    authored_properties_by_id[authored_id] = (
                        self._object_properties_mentioned_in_plan_line(formal)
                    )
                except (TypeError, ValueError):
                    pass
            if formal and display and self._display_question_is_user_facing(
                display,
                root_question=root_question,
            ):
                authored_by_formal[formal] = display

        annotated: list[dict] = []
        for position, item in enumerate(normalized, start=1):
            raw_formal = str(item.get("question", "") or "").strip()
            lineage_invalidated = self._DISPLAY_LINEAGE_INVALIDATED in raw_formal
            formal = raw_formal.replace(
                self._DISPLAY_LINEAGE_INVALIDATED,
                "",
            ).strip(" ;")
            dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            display = None if lineage_invalidated else authored_by_formal.get(formal)
            if display and not self._display_matches_formal_datatypes(
                display,
                formal,
            ):
                display = None
            # Direction refinements and equivalent-edge normalization can
            # rewrite only the formal sentence while preserving the same DAG
            # node.  In a one-to-one plan, its natural question remains valid.
            if not display and not lineage_invalidated:
                item_id = int(item.get("id", position))
                same_node_count = len(normalized) == len(original)
                same_edge_contract = (
                    self._object_properties_mentioned_in_plan_line(formal)
                    == authored_properties_by_id.get(item_id, set())
                )
                if same_node_count or same_edge_contract:
                    display = authored_by_id.get(item_id, "")
            if display and not self._display_matches_formal_datatypes(
                display,
                formal,
            ):
                display = None
            existing_display = self._clean_display_question(
                item.get("display_question")
            )
            if (
                not display
                and not lineage_invalidated
                and self._display_question_is_user_facing(
                    existing_display,
                    root_question=root_question,
                )
                and self._display_matches_formal_datatypes(
                    existing_display,
                    formal,
                )
            ):
                display = existing_display
            if not display:
                display = self._fallback_display_question(
                    formal,
                    step_id=int(item.get("id", position)),
                    dependencies=dependencies,
                    expected_output_classes=item.get("expected_output_classes"),
                    dependency_handoff_classes=item.get("dependency_handoff_classes"),
                )
            annotated.append({
                **item,
                "question": formal,
                "formal_question": formal,
                "display_question": display,
            })
        return annotated

    @staticmethod
    def _local_name(uri: str) -> str:
        return uri.rsplit("#", 1)[-1].rsplit("/", 1)[-1].rsplit(":", 1)[-1]

    @staticmethod
    def _namespace_of_uri(value: object) -> str:
        text = str(value)
        if "#" in text:
            return text.rsplit("#", 1)[0] + "#"
        if "/" in text:
            return text.rsplit("/", 1)[0] + "/"
        return ""

    @classmethod
    def _planner_prefixes(
        cls,
        declared_terms: set[URIRef],
    ) -> dict[str, str]:
        """Return the deterministic namespace prefixes shown to the planner."""
        standard_prefixes = {
            str(RDF): "rdf",
            str(RDFS): "rdfs",
            str(OWL): "owl",
            str(XSD): "xsd",
        }
        namespace_counts: dict[str, int] = {}
        for term in declared_terms:
            namespace = cls._namespace_of_uri(term)
            if namespace and namespace not in standard_prefixes:
                namespace_counts[namespace] = namespace_counts.get(namespace, 0) + 1
        semantic_namespaces = [
            namespace
            for namespace, _count in sorted(
                namespace_counts.items(), key=lambda item: (-item[1], item[0])
            )
        ]
        prefix_by_namespace = dict(standard_prefixes)
        for index, namespace in enumerate(semantic_namespaces):
            prefix_by_namespace[namespace] = "ont" if index == 0 else f"ns{index}"
        return prefix_by_namespace

    @classmethod
    def _planner_qname(
        cls,
        term: object,
        prefix_by_namespace: dict[str, str],
    ) -> str:
        value = str(term)
        for namespace in sorted(prefix_by_namespace, key=len, reverse=True):
            if value.startswith(namespace):
                return f"{prefix_by_namespace[namespace]}:{value[len(namespace):]}"
        return f"<{value}>"

    @classmethod
    def _terms(cls, value: str) -> set[str]:
        split_camel = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", value or "")
        split_camel = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", split_camel)
        terms = {
            token.casefold()
            for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]*", split_camel)
        }
        expanded = set(terms)
        for token in terms:
            if token.endswith("s") and len(token) > 3:
                expanded.add(token[:-1])
        return expanded

    @staticmethod
    def _build_planner_schema_summary(ontology_path: str | None) -> str:
        """Render a compact, formal-only schema for the planning prompt.

        Only OWL declarations, domain/range axioms, namespace IRIs and
        ``rdfs:label`` values are exposed.  In particular, free-form comments
        are not read: they may contain imperative prose or benchmark-shaped
        examples and are not needed to determine a query graph.
        """
        if not ontology_path:
            return (
                "本体未启用；没有可用的领域类、属性或关系方向。"
                "只能依据问题文本规划。"
            )

        graph = Graph()
        try:
            graph.parse(ontology_path)
        except Exception as exc:
            raise RuntimeError(
                f"本体已启用，但规划器无法读取 OWL 文件 {ontology_path}: {exc}"
            ) from exc

        classes = {
            term for term in graph.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
        }
        object_properties = {
            term for term in graph.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(term, URIRef)
        }
        datatype_properties = {
            term for term in graph.subjects(RDF.type, OWL.DatatypeProperty)
            if isinstance(term, URIRef)
        }
        declared_terms = classes | object_properties | datatype_properties

        prefix_by_namespace = QueryPlanner._planner_prefixes(declared_terms)

        def qname(term: object) -> str:
            return QueryPlanner._planner_qname(term, prefix_by_namespace)

        def labels(term: URIRef) -> str:
            values = sorted({
                str(value).strip()
                for value in graph.objects(term, RDFS.label)
                if str(value).strip()
            })
            return f" [label={' | '.join(values)}]" if values else ""

        def endpoints(term: URIRef, predicate: URIRef) -> str:
            values = sorted({qname(value) for value in graph.objects(term, predicate)})
            return " | ".join(values) if values else "?"

        def class_axioms(term: URIRef) -> str:
            parents = sorted({
                qname(value)
                for value in graph.objects(term, RDFS.subClassOf)
                if isinstance(value, URIRef)
            })
            keys: set[str] = set()
            for key_list in graph.objects(term, OWL.hasKey):
                try:
                    keys.update(
                        qname(value)
                        for value in Collection(graph, key_list)
                        if isinstance(value, URIRef)
                    )
                except Exception:
                    continue
            fragments = []
            if parents:
                fragments.append("subClassOf=" + " | ".join(parents))
            if keys:
                fragments.append("key=" + " | ".join(sorted(keys)))
            return f" [{' ; '.join(fragments)}]" if fragments else ""

        def property_axioms(term: URIRef) -> str:
            parents = sorted({
                qname(value)
                for value in graph.objects(term, RDFS.subPropertyOf)
                if isinstance(value, URIRef)
            })
            inverses = sorted({
                qname(value)
                for value in (
                    set(graph.objects(term, OWL.inverseOf))
                    | set(graph.subjects(OWL.inverseOf, term))
                )
                if isinstance(value, URIRef)
            })
            fragments = []
            if parents:
                fragments.append("subPropertyOf=" + " | ".join(parents))
            if inverses:
                fragments.append("inverseOf=" + " | ".join(inverses))
            return f" [{' ; '.join(fragments)}]" if fragments else ""

        prefix_lines = [
            f"{prefix}: <{namespace}>"
            for namespace, prefix in sorted(
                prefix_by_namespace.items(), key=lambda item: item[1]
            )
        ]
        class_lines = [
            f"{qname(term)}{labels(term)}{class_axioms(term)}"
            for term in sorted(classes, key=str)
        ]
        object_lines = [
            f"{endpoints(term, RDFS.domain)} -> "
            f"{qname(term)}{labels(term)}{property_axioms(term)} -> "
            f"{endpoints(term, RDFS.range)}"
            for term in sorted(object_properties, key=str)
        ]
        datatype_lines = [
            f"{endpoints(term, RDFS.domain)} -> {qname(term)}{labels(term)} -> "
            f"{endpoints(term, RDFS.range)}"
            for term in sorted(datatype_properties, key=str)
        ]

        return "\n".join((
            "前缀：" + ("; ".join(prefix_lines) or "无"),
            "类：" + ("; ".join(class_lines) or "无"),
            "对象属性：" + ("; ".join(object_lines) or "无"),
            "数据属性：" + ("; ".join(datatype_lines) or "无"),
        ))

    def _load_plan_schema(
        self,
        ontology_path: str | None,
    ) -> tuple[dict[str, set[str]], set[tuple[str, str]]]:
        if not ontology_path:
            return {}, set()
        graph = Graph()
        try:
            graph.parse(ontology_path)
        except Exception as exc:
            raise RuntimeError(
                f"本体已启用，但规划器无法读取 OWL 文件 {ontology_path}: {exc}"
            ) from exc
        classes = {
            term for term in graph.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
        }
        object_properties = {
            term for term in graph.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(term, URIRef)
        }
        datatype_properties = {
            term for term in graph.subjects(RDF.type, OWL.DatatypeProperty)
            if isinstance(term, URIRef)
        }
        declared_terms = classes | object_properties | datatype_properties
        self._plan_reference_properties = {
            str(prop) for prop in datatype_properties
            if DCTERMS.references in graph.transitive_objects(prop, RDFS.subPropertyOf)
        }
        key_properties: set[str] = set()
        for class_uri in classes:
            class_keys: set[str] = set()
            for key_list in graph.objects(class_uri, OWL.hasKey):
                try:
                    class_keys.update(
                        str(key_property)
                        for key_property in Collection(graph, key_list)
                        if isinstance(key_property, URIRef)
                    )
                except Exception:
                    continue
            self._plan_class_key_properties[str(class_uri)] = class_keys
            key_properties.update(class_keys)
        self._plan_key_properties = key_properties
        prefix_by_namespace = self._planner_prefixes(declared_terms)
        self._plan_qname_by_uri = {
            str(term): self._planner_qname(term, prefix_by_namespace)
            for term in declared_terms
        }
        self._plan_labels = {
            str(term): [
                str(value).strip()
                for value in graph.objects(term, RDFS.label)
                if str(value).strip()
            ]
            for term in declared_terms
        }

        aliases: dict[str, set[str]] = {}
        for cls in classes:
            self._plan_class_parents[str(cls)] = {
                str(parent)
                for parent in graph.objects(cls, RDFS.subClassOf)
                if isinstance(parent, URIRef)
            }
            aliases[str(cls)] = self._terms(self._local_name(str(cls)))
            for label in graph.objects(cls, RDFS.label):
                aliases[str(cls)].update(self._terms(str(label)))
        relations: set[tuple[str, str]] = set()
        for prop in object_properties:
            prop_uri = str(prop)
            self._plan_object_property_aliases[prop_uri] = {
                self._local_name(prop_uri),
                *(
                    str(label).strip()
                    for label in graph.objects(prop, RDFS.label)
                    if str(label).strip()
                ),
            }
            self._plan_object_property_parents[prop_uri] = {
                str(parent)
                for parent in graph.objects(prop, RDFS.subPropertyOf)
                if isinstance(parent, URIRef)
            }
            self._plan_object_property_inverses[prop_uri] = {
                str(inverse)
                for inverse in (
                    set(graph.objects(prop, OWL.inverseOf))
                    | set(graph.subjects(OWL.inverseOf, prop))
                )
                if isinstance(inverse, URIRef)
            }
            endpoints: set[tuple[str, str]] = set()
            for domain in graph.objects(prop, RDFS.domain):
                for range_value in graph.objects(prop, RDFS.range):
                    edge = (str(domain), str(range_value))
                    relations.add(edge)
                    endpoints.add(edge)
            self._plan_object_property_endpoints[prop_uri] = endpoints
        for prop in datatype_properties:
            prop_uri = str(prop)
            self._plan_datatype_property_aliases[prop_uri] = {
                self._local_name(prop_uri),
                *(
                    str(label).strip()
                    for label in graph.objects(prop, RDFS.label)
                    if str(label).strip()
                ),
            }
            domains: set[str] = set()
            for domain in graph.objects(prop, RDFS.domain):
                if isinstance(domain, URIRef):
                    domains.add(str(domain))
                    continue
                # OWL commonly expresses a shared datatype-property domain as
                # an anonymous ``unionOf`` class.  Expanding only that exact
                # list is logically sound (an instance may belong to any
                # member); arbitrary blank-node restrictions remain ignored.
                union_list = graph.value(domain, OWL.unionOf)
                if union_list is None:
                    continue
                try:
                    domains.update(
                        str(member)
                        for member in Collection(graph, union_list)
                        if isinstance(member, URIRef)
                    )
                except Exception:
                    continue
            self._plan_datatype_property_domains[prop_uri] = domains
        # Result/record classes may be present in an ontology for mapping
        # purposes but are not query-graph endpoints.  Restrict planning tags
        # to classes actually connected by an ObjectProperty, which is an OWL
        # structural criterion rather than a dataset-specific denylist.
        relation_classes = {value for relation in relations for value in relation}
        return {
            class_uri: values
            for class_uri, values in aliases.items()
            if class_uri in relation_classes
        }, relations

    def _resolve_plan_object_property(self, value: object) -> str | None:
        """Resolve one physical-contract predicate against this request's OWL.

        R2RML normally carries a complete predicate IRI, while Neo4j
        ``native_schema`` deliberately uses compact local names.  A local name
        is accepted only when it resolves to exactly one declared OWL
        ObjectProperty; ambiguity fails closed.
        """
        token = str(value or "").strip()
        if not token:
            return None
        properties = getattr(self, "_plan_object_property_aliases", {})
        if token in properties:
            return token
        local = self._local_name(token).casefold()
        matches = [
            property_uri
            for property_uri in properties
            if self._local_name(property_uri).casefold() == local
        ]
        return matches[0] if len(matches) == 1 else None

    def _register_plan_source_properties(
        self,
        source_key: str,
        values: set[object],
    ) -> set[str]:
        resolved = {
            property_uri
            for value in values
            if (property_uri := self._resolve_plan_object_property(value))
            is not None
        }
        for property_uri in resolved:
            self._plan_property_sources.setdefault(property_uri, set()).add(
                source_key
            )
        return resolved

    def _resolve_plan_datatype_property(self, value: object) -> str | None:
        """Resolve one Mapping predicate to a current OWL data property."""
        token = str(value or "").strip()
        if not token:
            return None
        properties = getattr(self, "_plan_datatype_property_aliases", {})
        if token in properties:
            return token
        local = self._local_name(token).casefold()
        matches = [
            property_uri
            for property_uri in properties
            if self._local_name(property_uri).casefold() == local
        ]
        return matches[0] if len(matches) == 1 else None

    def _register_plan_source_datatype_properties(
        self,
        source_key: str,
        values: set[object],
    ) -> set[str]:
        """Register data attributes proven by one relational R2RML asset."""
        resolved = {
            property_uri
            for value in values
            if (
                property_uri := self._resolve_plan_datatype_property(value)
            ) is not None
        }
        for property_uri in resolved:
            self._plan_datatype_property_sources.setdefault(
                property_uri,
                set(),
            ).add(source_key)
        return resolved

    def _load_plan_source_capabilities(
        self,
        source_contracts: dict[str, dict],
    ) -> None:
        """Load property-level single-query capabilities from formal assets.

        This method observes a strict storage boundary:

        * Neo4j: read only ``native_schema``.  A stale or accidentally supplied
          ``mappings`` entry is intentionally not inspected.
        * Relational engines: read the configured R2RML mapping files and only
          retain predicates declared as ObjectProperties by the active OWL.

        SQL text, Cypher text, table rows, entity values and benchmark answers
        never enter the planner prompt.
        """
        if (
            not self._plan_object_property_aliases
            and not self._plan_datatype_property_aliases
        ):
            return

        rr_predicate = URIRef("http://www.w3.org/ns/r2rml#predicate")
        rr_predicate_map = URIRef("http://www.w3.org/ns/r2rml#predicateMap")
        rr_constant = URIRef("http://www.w3.org/ns/r2rml#constant")

        for raw_source_key, raw_contract in source_contracts.items():
            if not isinstance(raw_contract, dict):
                continue
            source_key = str(raw_source_key)
            engine = str(raw_contract.get("engine", "")).casefold()
            self._plan_source_engines[source_key] = engine
            try:
                self._plan_source_priorities[source_key] = int(
                    raw_contract.get("routing_priority", 100)
                )
            except (TypeError, ValueError):
                self._plan_source_priorities[source_key] = 100

            if engine == "neo4j":
                # Do not touch raw_contract["mappings"] here.  Neo4j's SPARQL
                # compiler and its planning capability share the same native
                # schema boundary.
                schema = raw_contract.get("native_schema")
                if not isinstance(schema, dict):
                    continue
                direct_values: set[object] = set()
                for relationship in schema.get("relationships", []):
                    if not isinstance(relationship, dict):
                        continue
                    direct_values.update(
                        relationship.get("rdf_predicates", []) or []
                    )
                direct = self._register_plan_source_properties(
                    source_key,
                    direct_values,
                )
                self._plan_native_direct_properties[source_key] = direct
                native_datatype_values: set[object] = set()
                labels = schema.get("labels", {})
                if isinstance(labels, dict):
                    for label_contract in labels.values():
                        if not isinstance(label_contract, dict):
                            continue
                        properties = label_contract.get("properties", {})
                        if isinstance(properties, dict):
                            native_datatype_values.update(properties.keys())
                self._register_plan_source_datatype_properties(
                    source_key,
                    native_datatype_values,
                )

                entity_groups: list[dict] = []
                for relationship_entity in schema.get(
                    "relationship_entities",
                    [],
                ):
                    if not isinstance(relationship_entity, dict):
                        continue
                    edge_values: set[object] = set()
                    for field in (
                        "incoming_predicates",
                        "source_predicates",
                        "target_predicates",
                    ):
                        edge_values.update(
                            relationship_entity.get(field, []) or []
                        )
                    resolved_edges = self._register_plan_source_properties(
                        source_key,
                        edge_values,
                    )
                    qualifiers = {
                        str(value)
                        for value in (
                            relationship_entity.get("rdf_properties", {}) or {}
                        )
                    }
                    # Relationship-entity qualifiers are executable native
                    # fields too.  Omitting them from the datatype capability
                    # index made an otherwise atomic graph query look as if
                    # its edge and qualifier belonged to different sources.
                    # The values still come solely from native_schema; no row
                    # data or benchmark knowledge enters the planner.
                    self._register_plan_source_datatype_properties(
                        source_key,
                        qualifiers,
                    )
                    if resolved_edges:
                        entity_groups.append({
                            "properties": resolved_edges,
                            "qualifiers": qualifiers,
                        })
                self._plan_native_relationship_entities[source_key] = (
                    entity_groups
                )
                continue

            mappings = raw_contract.get("mappings", [])
            if isinstance(mappings, (str, bytes)):
                mappings = [mappings]
            predicates: set[object] = set()
            for mapping_entry in mappings or []:
                mapping_path = (
                    mapping_entry.get("path")
                    if isinstance(mapping_entry, dict)
                    else mapping_entry
                )
                if not mapping_path:
                    continue
                mapping_graph = Graph()
                try:
                    mapping_graph.parse(str(mapping_path), format="turtle")
                except Exception:
                    # Capability evidence is optional and must fail closed: a
                    # missing asset disables a merge instead of taking down an
                    # otherwise usable ontology-only planner.
                    continue
                # R2RML can assign fields to a concrete record class even when
                # OWL leaves the global DatatypeProperty domain unrestricted.
                rr = "http://www.w3.org/ns/r2rml#"
                for triples_map, subject_map in mapping_graph.subject_objects(URIRef(rr + "subjectMap")):
                    owners = set(mapping_graph.objects(subject_map, URIRef(rr + "class")))
                    if not owners:
                        continue
                    from fqma_engine.Tools.record_projection import index_record_columns
                    index_record_columns(self, source_key, mapping_graph, triples_map, subject_map, owners)
                    fields = set()
                    for pom in mapping_graph.objects(triples_map, URIRef(rr + "predicateObjectMap")):
                        fields.update(str(prop) for prop in mapping_graph.objects(pom, rr_predicate))
                        for pm in mapping_graph.objects(pom, rr_predicate_map):
                            fields.update(str(prop) for prop in mapping_graph.objects(pm, rr_constant))
                    fields.intersection_update(self._plan_datatype_property_aliases)
                    for owner in owners:
                        self._plan_mapped_record_fields.setdefault((source_key, str(owner)), set()).update(fields)
                predicates.update(mapping_graph.objects(None, rr_predicate))
                for predicate_map in mapping_graph.objects(
                    None,
                    rr_predicate_map,
                ):
                    predicates.update(
                        mapping_graph.objects(predicate_map, rr_constant)
                    )
            self._register_plan_source_properties(source_key, predicates)
            self._register_plan_source_datatype_properties(
                source_key,
                predicates,
            )

    def _build_planner_source_capability_summary(self) -> str:
        """Render data-free source capabilities for the planner prompt."""
        properties_by_source: dict[str, set[str]] = {}
        for property_uri, sources in self._plan_property_sources.items():
            for source_key in sources:
                properties_by_source.setdefault(source_key, set()).add(
                    property_uri
                )
        datatype_properties_by_source: dict[str, set[str]] = {}
        for property_uri, sources in self._plan_datatype_property_sources.items():
            for source_key in sources:
                datatype_properties_by_source.setdefault(
                    source_key,
                    set(),
                ).add(property_uri)
        source_keys = set(properties_by_source) | set(
            datatype_properties_by_source
        )
        if not source_keys:
            return (
                "未提供可验证的物理源属性集；不能仅凭 OWL 边数猜测"
                "多跳是否可在一次查询中执行。"
            )

        def local_list(values: set[str]) -> str:
            return ", ".join(
                f"`{self._local_name(value)}`"
                for value in sorted(values, key=self._local_name)
            )

        lines: list[str] = []
        for source_key in sorted(source_keys):
            native_direct = self._plan_native_direct_properties.get(source_key)
            if native_direct is not None:
                lines.append(
                    f"- {source_key} (Neo4j/native_schema) 直接边: "
                    + (local_list(native_direct) or "无")
                )
                lines.append(
                    "  可投影的数据属性集: "
                    + (
                        local_list(
                            datatype_properties_by_source.get(
                                source_key,
                                set(),
                            )
                        )
                        or "无"
                    )
                )
                for group in self._plan_native_relationship_entities.get(
                    source_key,
                    [],
                ):
                    qualifiers = ", ".join(
                        f"`{value}`" for value in sorted(group["qualifiers"])
                    ) or "无"
                    lines.append(
                        "  关系实体路径: "
                        f"{local_list(group['properties'])}; "
                        f"可用限定字段: {qualifiers}"
                    )
            else:
                lines.append(
                    f"- {source_key} (关系库/R2RML) 单查询可联结的对象属性集: "
                    f"{local_list(properties_by_source.get(source_key, set())) or '无'}"
                )
                lines.append(
                    "  可投影的数据属性集: "
                    + (
                        local_list(
                            datatype_properties_by_source.get(
                                source_key,
                                set(),
                            )
                        )
                        or "无"
                    )
                )
                # Keep the identity of a relationship record visible. A flat
                # list of predicates cannot tell the planner whether a field
                # describes one participant or the record connecting them.
                qnames = self._plan_qname_by_uri
                outgoing: dict[str, list[tuple[str, str]]] = {}
                for prop in properties_by_source.get(source_key, set()):
                    for domain, target in self._plan_object_property_endpoints.get(prop, ()):
                        if domain in qnames and target in qnames and prop in qnames:
                            outgoing.setdefault(domain, []).append((prop, target))
                for owner, edges in sorted(outgoing.items()):
                    if len({prop for prop, _ in edges}) < 2:
                        continue
                    fields = sorted(
                        qnames[prop]
                        for prop in datatype_properties_by_source.get(source_key, set())
                        if prop in qnames and self._datatype_property_accepts_class(prop, owner)
                    )
                    if not fields:
                        continue
                    paths = [
                        f"{qnames[owner]} -> {qnames[prop]} -> {qnames[target]}"
                        for prop, target in sorted(edges)
                    ]
                    lines.append(
                        f"  同源关联记录 {qnames[owner]}："
                        + "；".join(paths)
                        + "。属于该记录的可投影属性：" + ", ".join(fields)
                    )
        lines.append(
            "同一行物理源中的连通属性路径才可合并为一个原子子查询；"
            "不同物理源必须拆分。同一实体的数据属性若没有一个共同"
            "物理源覆盖，也必须拆成共享同一上游身份的并行子查询。"
        )
        lines.append(
            "若对象属性同时有 Neo4j native_schema 直接边和"
            "R2RML 复制边，以 native_schema 作为规范遍历源；"
            "若非身份数据属性同时出现在图节点和关系库 R2RML，"
            "图字段仅供本地过滤，投影从 R2RML 关系库分片读取。"
        )
        if getattr(self, "_plan_reference_properties", set()):
            lines.append(
                "若要求某项关系的逐条研究事实和证据文献，请从上游参与者沿同源映射路径"
                "取到关系记录及另一参与者，在这一查询中同时返回记录、参与者键以及所要求的"
                "记录属性。后续针对这些记录的注释查询须依赖这一结果，沿用同一行的参与者键"
                "及适用上下文；用实体直连后按单一实体另查文献会混入其他记录。"
            )
        return "\n".join(lines)

    def _properties_share_executable_source(
        self,
        property_uris: set[str],
    ) -> bool:
        """Whether all properties have one formally declared common source."""
        if not property_uris:
            return False
        source_sets = [
            self._object_traversal_sources(property_uri)
            for property_uri in property_uris
        ]
        return bool(source_sets) and bool(set.intersection(*source_sets))

    def _object_traversal_sources(self, property_uri: str) -> set[str]:
        """Return authoritative sources for one object-property traversal.

        A direct edge declared by ``native_schema`` is the graph execution
        contract.  Relational mappings may repeat that edge to materialise a
        broader virtual graph, but must not silently replace a native
        traversal merely because they also expose its endpoint attributes.
        When no native source declares the edge, all R2RML owners remain
        eligible.
        """
        sources = set(
            getattr(self, "_plan_property_sources", {}).get(
                property_uri,
                set(),
            )
        )
        native = {
            source
            for source in sources
            if property_uri in getattr(
                self,
                "_plan_native_direct_properties",
                {},
            ).get(source, set())
        }
        return native or sources

    def _object_sources_for_plan_step(
        self,
        property_uri: str,
        text: str,
        dependencies: list[int],
    ) -> set[str]:
        """Resolve object-edge ownership in one plan-step context.

        Root identity discovery uses a native direct edge whenever available.
        A dependent enrichment may intentionally traverse the same foreign-key
        edge inside a relational R2RML shard to project attributes of the
        upstream identity.  Accept that override only when the step explicitly
        names one relational source which formally owns the edge; source
        atomicity still checks every other predicate in the node.
        """
        raw_sources = set(
            getattr(self, "_plan_property_sources", {}).get(
                property_uri,
                set(),
            )
        )
        # A qualified edge lookup is not merely graph traversal.  If one
        # relational Mapping formally co-exposes the edge and every requested
        # datatype field, it is the authoritative executable atom for that
        # filtered lookup.  This avoids routing to a deliberately partial
        # materialised graph mirror while remaining entirely schema-derived.
        datatype_properties = (
            self._datatype_properties_mentioned_in_plan_line(text or "")
        )
        nonkey_datatypes = datatype_properties - getattr(
            self,
            "_plan_key_properties",
            set(),
        )
        if nonkey_datatypes:
            source_sets = [
                raw_sources,
                *(
                    self._datatype_projection_sources(datatype_uri)
                    for datatype_uri in datatype_properties
                ),
            ]
            if source_sets and all(source_sets):
                relational_common = {
                    source
                    for source in set.intersection(*source_sets)
                    if getattr(self, "_plan_source_engines", {}).get(source)
                    != "neo4j"
                }
                if relational_common:
                    return relational_common
        if dependencies:
            mentioned = [
                source_key
                for source_key, engine in getattr(
                    self,
                    "_plan_source_engines",
                    {},
                ).items()
                if engine != "neo4j"
                and source_key in raw_sources
                and re.search(
                    rf"(?<![\w.-]){re.escape(source_key)}(?![\w.-])",
                    text or "",
                    re.IGNORECASE,
                )
            ]
            if len(mentioned) == 1:
                return {mentioned[0]}
        return self._object_traversal_sources(property_uri)

    def _classes_mentioned_in_plan_line(self, text: str) -> list[str]:
        terms = self._terms(text)
        matches = [
            cls
            for cls, aliases in self._plan_class_aliases.items()
            # Ignore generic ``name``-only overlaps; a class needs at least
            # one substantive lexical alias in the current plan node.
            if any(alias not in {"name", "result", "change"} and alias in terms for alias in aliases)
        ]
        return sorted(matches, key=lambda value: self._local_name(value))

    @staticmethod
    def _has_coordinated_targets(text: str) -> bool:
        """Require an explicit coordination marker before splitting a node."""
        return bool(re.search(
            r"\b(?:and|or|then)\b|以及|并且|并|然后|再",
            text or "",
            re.IGNORECASE,
        ))

    def _explicit_output_positions(
        self,
        text: str,
        class_uri: str,
    ) -> list[int]:
        """Locate output occurrences of one formal class in a plan line."""
        local = self._local_name(class_uri)
        term = (
            rf"(?<![\w-])(?:[A-Za-z_]\w*:)?"
            rf"{re.escape(local)}(?![\w-])"
        )
        # The unbounded-prefix fallbacks below are deliberately restricted to
        # a formal QName.  A planner may describe a complete OWL edge between
        # the output verb and its target (which easily exceeds an arbitrary
        # character window), but an ordinary domain word in that prose must
        # not become an output merely because an identity marker follows.
        qname_term = (
            rf"(?<![\w-])(?:[A-Za-z_]\w*:){re.escape(local)}(?![\w-])"
        )
        patterns = (
            # Structured dual-field plans commonly use key/value notation,
            # e.g. ``返回类=ont:B`` or ``Output classes: ont:B, ont:C``.
            # The QName list is still bounded by the current metadata field,
            # so traversal/input classes later in the machine plan cannot be
            # mistaken for outputs.  ``=`` and full-width punctuation are
            # formatting variants only; they do not relax the QName contract.
            rf"(?:返回类|输出类|结果类|"
            rf"\b(?:return|output|result)\s+classes?\b)\s*"
            rf"(?:=|:|：)\s*"
            rf"(?:(?:[A-Za-z_]\w*:[A-Za-z_]\w*)\s*"
            rf"(?:,|，|、|\band\b|和|及)\s*)*"
            rf"(?P<class>{qname_term})"
            rf"(?:\s*(?:,|，|、|\band\b|和|及)\s*"
            rf"(?:[A-Za-z_]\w*:[A-Za-z_]\w*))*"
            rf"\s*(?=;|；|\]|$)",
            rf"\b(?:retrieve|return|output|list)\b.{{0,55}}?"
            rf"\b(?:identity\s+values?|identities|annotations?)\b"
            rf"\s*(?:of|for)?\s*(?P<class>{term})",
            rf"\b(?:retrieve|return|output|list)\b[^,;\n]{{0,55}}?"
            rf"(?P<class>{term})\s+"
            rf"(?:identity\s+values?|identities|annotations?)\b",
            # Unicode escapes keep this contract stable even when a Windows
            # console renders UTF-8 source using a legacy code page.
            rf"(?:\u67e5\u8be2|\u8fd4\u56de|\u5217\u51fa|\u8f93\u51fa)"
            rf"[^\uff0c\u3002\uff1b;\n]{{0,35}}?(?P<class>{term})"
            rf"[^\uff0c\u3002\uff1b;\n]{{0,18}}?"
            rf"(?:\u8eab\u4efd\u503c|\u8fd4\u56de\u503c|\u6ce8\u91ca)",
            # Long, schema-grounded output clauses: keep the class close to
            # the identity/annotation marker and stay within one punctuation
            # clause, rather than limiting its distance from the output verb.
            rf"\b(?:retrieve|return|output|list)\b[^,;.\n]*?"
            rf"(?P<class>{qname_term})[^,;.\n]{{0,18}}?"
            rf"\b(?:identity\s+values?|identities|annotations?)\b",
            rf"(?:\u67e5\u8be2|\u8fd4\u56de|\u5217\u51fa|\u8f93\u51fa)"
            rf"[^\uff0c\u3002\uff1b;\n]*?(?P<class>{qname_term})"
            rf"[^\uff0c\u3002\uff1b;\n]{{0,18}}?"
            rf"(?:\u8eab\u4efd\u503c|\u8fd4\u56de\u503c|\u6ce8\u91ca)",
            # Some otherwise valid plans use the terse form ``return ns:C.``
            # Require an immediate formal QName at the end of the clause; no
            # intervening prose or unqualified domain word is accepted.
            rf"\b(?:return|output|list)\b\s+(?P<class>{qname_term})"
            rf"\s*(?:[.?!]|$)",
            rf"(?:\u8fd4\u56de|\u5217\u51fa|\u8f93\u51fa)\s*"
            rf"(?P<class>{qname_term})\s*(?:[\u3002\uff01\uff1f]|$)",
            # The compact planner contract separates the output list from
            # the traversal/filter clause with a semicolon, for example
            # ``return ont:A, ont:B; traverse ...``.  Treat every formal
            # QName inside that first clause as an output.  The leading verb,
            # QName requirement and hard clause boundary keep relation/filter
            # classes later in the line out of the output contract.
            rf"\b(?:retrieve|return|output|list)\b\s+"
            rf"(?:(?:[A-Za-z_]\w*:[A-Za-z_]\w*)\s*(?:,|\band\b)\s*)*"
            rf"(?P<class>{qname_term})"
            rf"(?:\s*(?:,|\band\b)\s*(?:[A-Za-z_]\w*:[A-Za-z_]\w*))*"
            rf"\s*(?=;|\.|$)",
            rf"(?:\u67e5\u8be2|\u8fd4\u56de|\u5217\u51fa|\u8f93\u51fa)\s*"
            rf"(?:(?:[A-Za-z_]\w*:[A-Za-z_]\w*)\s*(?:,|\uff0c|\u3001|\u548c|\u53ca)\s*)*"
            rf"(?P<class>{qname_term})"
            rf"(?:\s*(?:,|\uff0c|\u3001|\u548c|\u53ca)\s*(?:[A-Za-z_]\w*:[A-Za-z_]\w*))*"
            rf"\s*(?=\uff1b|;|\u3002|$)",
        )
        return [
            match.start("class")
            for pattern in patterns
            for match in re.finditer(
                pattern,
                text or "",
                re.IGNORECASE,
            )
        ]

    def _classes_explicitly_requested_in_plan_line(self, text: str) -> list[str]:
        """Find formal classes named as outputs, not merely filters/inputs."""
        requested = [
            class_uri
            for class_uri in self._plan_class_aliases
            if self._explicit_output_positions(text, class_uri)
        ]
        return sorted(requested, key=lambda value: self._local_name(value))

    def _ordered_explicit_output_classes(self, text: str) -> list[str]:
        """Return formally requested output classes in their written order.

        The ordinary output-class helper deliberately returns a stable lexical
        ordering.  A dependency hand-off is different: the planner contract
        says that the first requested entity identity is the value exposed to
        the next step.  Preserve that request-local order here instead of
        turning it into a set or deriving it from ontology iteration order.
        """
        requested = set(
            self._classes_explicitly_requested_in_plan_line(text)
        )
        positions: list[tuple[int, str]] = []
        for class_uri in requested:
            output_positions = self._explicit_output_positions(
                text,
                class_uri,
            )
            if output_positions:
                positions.append((min(output_positions), class_uri))
        return [
            class_uri
            for _position, class_uri in sorted(
                positions,
                key=lambda item: (item[0], self._local_name(item[1])),
            )
        ]

    def _plan_line_names_directed_edge(
        self,
        text: str,
        source_class: str,
        property_uri: str,
        target_class: str,
    ) -> bool:
        """Whether a plan line explicitly writes ``source -> property -> target``.

        Only the formal local names already resolved from the active OWL are
        accepted.  This prevents an inverse-refinement fold from assigning a
        dependency endpoint merely from prose order or a remembered domain
        convention.
        """
        def token(uri: str) -> str:
            return (
                rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                # A sentence-ending dot is punctuation, not part of the
                # QName.  Reject identifier continuation, but allow ``C.``.
                rf"{re.escape(self._local_name(uri))}(?![\w-])"
            )
        arrow = r"\s*(?:->|\u2192)\s*"
        return bool(
            re.search(
                token(source_class)
                + arrow
                + token(property_uri)
                + arrow
                + token(target_class),
                text or "",
                re.IGNORECASE,
            )
        )

    def _annotate_expected_output_classes(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Attach output and dependency hand-off contracts from the active OWL.

        A plan node may return multiple entity classes for display/lineage.  A
        downstream placeholder still carries exactly one scalar identity for
        each declared dependency, so its class must be derived from the
        downstream node's explicit ObjectProperty path rather than from the
        upstream output order.
        """
        annotated: list[dict] = []
        outputs_by_id: dict[int, list[str]] = {}
        for item in subqueries:
            item_id = int(item.get("id", len(annotated) + 1))
            output_uris = self._ordered_explicit_output_classes(
                item.get("question", "")
            )
            output_classes = [
                self._local_name(value)
                for value in self._classes_explicitly_requested_in_plan_line(
                    item.get("question", "")
                )
            ]
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(item.get("question", ""))
            )
            handoff_classes: dict[str, str] = {}
            for dependency in item.get("dependencies", []):
                dependency_id = int(dependency)
                candidates = self._dependency_handoff_candidates(
                    outputs_by_id.get(dependency_id, []),
                    output_uris,
                    properties,
                )
                if len(candidates) == 1:
                    handoff_classes[str(dependency_id)] = self._local_name(
                        candidates[0]
                    )
            annotated.append({
                **item,
                "expected_output_classes": output_classes,
                "dependency_handoff_classes": handoff_classes,
            })
            outputs_by_id[item_id] = output_uris
        return annotated

    @staticmethod
    def _annotate_execution_output_classes(subqueries: list[dict]) -> list[dict]:
        """Limit non-leaf execution outputs to identities consumed downstream.

        A planning step may name both endpoints for explanation, while the
        federated boundary must pass the one endpoint selected by each
        downstream OWL edge.  Keeping this as a separate contract preserves
        the auditable plan without turning an unrelated display endpoint into
        an extra result column.  Leaf steps retain all declared answer classes.
        """
        consumed_by_id: dict[int, set[str]] = {}
        for item in subqueries:
            for raw_dependency, class_name in (
                item.get("dependency_handoff_classes", {}) or {}
            ).items():
                try:
                    dependency_id = int(raw_dependency)
                except (TypeError, ValueError):
                    continue
                if str(class_name).strip():
                    consumed_by_id.setdefault(dependency_id, set()).add(
                        str(class_name).strip()
                    )
        return [
            {
                **item,
                "execution_output_classes": (
                    sorted(
                        consumed_by_id.get(int(item.get("id", index)), set())
                    )
                    or [
                        value
                        for value in item.get("expected_output_classes", [])
                        if value not in set(
                            (item.get("dependency_handoff_classes", {}) or {}).values()
                        )
                    ]
                    or list(item.get("expected_output_classes", []))
                ),
            }
            for index, item in enumerate(subqueries, start=1)
        ]

    def _split_requested_clauses(
        self,
        text: str,
        first_class: str,
        second_class: str,
    ) -> tuple[str, str] | None:
        """Split only where two formally requested outputs occupy two clauses."""
        marker = re.compile(
            r"\s*(?:,|，)?\s*(?:"
            r"\b(?:and|or|then)\b\s*|"
            r"(?:以及|并且|并|然后|再)\s*"
            r")",
            re.IGNORECASE,
        )
        for match in marker.finditer(text or ""):
            left = text[:match.start()].strip(" ,，。")
            right = text[match.end():].strip(" ,，。")
            left_classes = self._classes_explicitly_requested_in_plan_line(left)
            right_classes = self._classes_explicitly_requested_in_plan_line(right)
            if first_class in left_classes and second_class in right_classes:
                return left, right
        return None

    def _split_unique_dependency_chain_target(
        self,
        item: dict,
        requested_classes: list[str],
        dependency_outputs: set[str],
    ) -> tuple[str, str] | None:
        """Split one collapsed two-edge OWL chain around its unique bridge.

        Some generated plans put an upstream-to-bridge traversal and a
        bridge-to-answer traversal in one node.  That node is not executable
        when the two edges live in different sources.  OWL proves the chain;
        the request-local physical contracts then decide its atomic boundary.
        A split is allowed only when the active OWL and the plan text prove
        exactly one chain

        ``declared dependency class --property A-- bridge --property B-- target``.

        Both properties must be explicitly named, the node must request
        exactly the bridge and target classes, and no datatype constraint may
        occur before the second edge (where splitting could otherwise lose
        its ownership).  All suffix constraints following the second edge are
        copied verbatim.  Ambiguity fails closed.
        """
        text = str(item.get("question", "") or "")
        requested = list(dict.fromkeys(requested_classes))
        if len(requested) != 2 or not dependency_outputs:
            return None

        mentioned = self._object_properties_mentioned_in_plan_line(text)
        edge_specs: list[tuple[str, str, str]] = []
        for property_uri in mentioned:
            endpoints = self._plan_object_property_endpoints.get(
                property_uri,
                set(),
            )
            if len(endpoints) != 1:
                continue
            source_class, target_class = next(iter(endpoints))
            edge_specs.append((property_uri, source_class, target_class))
        if len(edge_specs) != 2:
            return None
        if self._properties_share_executable_source({
            property_uri for property_uri, _source, _target in edge_specs
        }):
            # A connected path supported by one physical source is one
            # executable atom.  Splitting merely because it contains two OWL
            # ObjectProperties would create an unnecessary materialisation.
            return None

        chains: set[tuple[str, str, str, str, str]] = set()
        for bridge_class in requested:
            answer_class = next(
                value for value in requested if value != bridge_class
            )
            for first_property, first_source, first_target in edge_specs:
                if bridge_class not in {first_source, first_target}:
                    continue
                other_first = (
                    first_target
                    if first_source == bridge_class
                    else first_source
                )
                if other_first not in dependency_outputs:
                    continue
                for second_property, second_source, second_target in edge_specs:
                    if second_property == first_property:
                        continue
                    if {second_source, second_target} != {
                        bridge_class,
                        answer_class,
                    }:
                        continue
                    chains.add((
                        bridge_class,
                        answer_class,
                        first_property,
                        second_property,
                        other_first,
                    ))
        if len(chains) != 1:
            return None
        (
            bridge_class,
            answer_class,
            first_property,
            second_property,
            dependency_class,
        ) = next(iter(chains))

        def first_alias_span(term_uri: str, start: int = 0) -> tuple[int, int] | None:
            aliases: set[str] = {self._local_name(term_uri)}
            aliases.update(
                self._plan_object_property_aliases.get(term_uri, set())
            )
            matches = []
            for alias in aliases:
                if not alias:
                    continue
                match = re.search(
                    rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                    rf"{re.escape(alias)}(?![\w.-])",
                    text[start:],
                    re.IGNORECASE,
                )
                if match:
                    matches.append((start + match.start(), start + match.end()))
            return min(matches) if matches else None

        first_span = first_alias_span(first_property)
        second_span = first_alias_span(second_property)
        if not first_span or not second_span or first_span[0] >= second_span[0]:
            return None

        # A datatype condition before edge B cannot be assigned to one split
        # node without interpreting prose.  Keep the original plan instead.
        for property_uri in self._datatype_properties_mentioned_in_plan_line(text):
            property_span = first_alias_span(property_uri)
            if property_span and property_span[0] < second_span[0]:
                return None

        second_end = second_span[1]
        answer_aliases = self._plan_class_aliases.get(answer_class, set()) | {
            self._local_name(answer_class)
        }
        endpoint_matches = []
        for alias in answer_aliases:
            if not alias:
                continue
            endpoint = re.search(
                rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                rf"{re.escape(alias)}(?![\w.-])",
                text[second_end:],
                re.IGNORECASE,
            )
            if endpoint:
                endpoint_matches.append(second_end + endpoint.end())
        suffix_start = min(endpoint_matches) if endpoint_matches else second_end
        suffix = text[suffix_start:].strip()
        if suffix:
            dependency_ids = {
                int(value) for value in item.get("dependencies", [])
            }
            retained_suffix_parts: list[str] = []
            for raw_part in re.split(r"[;；]", suffix):
                part = raw_part.strip(" ,，。")
                if not part:
                    continue
                references_dependency = any(
                    re.search(
                        rf"\b(?:step|subquery)\s*#?\s*{dependency_id}\b|"
                        rf"<<SUBQUERY_{dependency_id}>>|"
                        rf"第\s*{dependency_id}\s*步",
                        part,
                        re.IGNORECASE,
                    )
                    for dependency_id in dependency_ids
                )
                if references_dependency:
                    # The first split node already owns the original upstream
                    # dependency.  A pure dependency clause must not leak to
                    # the new downstream node.  If it also owns an independent
                    # scalar/datatype condition, the ownership is ambiguous
                    # and the split safely declines.
                    dependency_masked = part
                    for dependency_id in dependency_ids:
                        dependency_masked = re.sub(
                            rf"\b(?:step|subquery)\s*#?\s*{dependency_id}\b|"
                            rf"<<SUBQUERY_{dependency_id}>>|"
                            rf"第\s*{dependency_id}\s*步",
                            " ",
                            dependency_masked,
                            flags=re.IGNORECASE,
                        )
                    if (
                        self._quoted_values(dependency_masked)
                        or self._datatype_properties_mentioned_in_plan_line(
                            dependency_masked
                        )
                        or re.search(
                            r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                            dependency_masked,
                        )
                    ):
                        return None
                    continue
                retained_suffix_parts.append(part)
            suffix = "; ".join(retained_suffix_parts)

        first_source, first_target = next(
            (source, target)
            for prop, source, target in edge_specs
            if prop == first_property
        )
        second_source, second_target = next(
            (source, target)
            for prop, source, target in edge_specs
            if prop == second_property
        )

        def render(term_uri: str) -> str:
            local = self._local_name(term_uri)
            written = re.search(
                rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*):"
                rf"{re.escape(local)}(?![\w.-])",
                text,
                re.IGNORECASE,
            )
            return f"{written.group('prefix')}:{local}" if written else local

        first_question = (
            f"Return identity values of {render(bridge_class)}; "
            f"traverse {render(first_source)} -> "
            f"{render(first_property)} -> "
            f"{render(first_target)}; constrain the "
            f"{render(dependency_class)} identity with the "
            "declared upstream dependency."
        )
        second_question = (
            f"Return identity values of {render(answer_class)}; "
            f"traverse {render(second_source)} -> "
            f"{render(second_property)} -> "
            f"{render(second_target)}; constrain the "
            f"{render(bridge_class)} identity with the declared "
            "upstream dependency"
        )
        if suffix:
            second_question += "; " + suffix.lstrip(" ,;，；。")
        else:
            second_question += "."
        return first_question, second_question

    def _split_collapsed_ontology_targets(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Split only one node that collapses two directly related OWL targets.

        This is a plan-contract repair, not a question-template fallback.  The
        pair and order are derived from an active OWL ObjectProperty domain and
        range.  Existing one-target plans are left exactly as the LLM wrote
        them; this avoids forcing extra nodes for legitimate bridge concepts.
        """
        if not self._plan_class_aliases:
            return subqueries
        # A dependent step commonly names the upstream class again to make the
        # hand-off explicit ("using each Gene, return its Pathway").  That is
        # one graph traversal, not two requested answer stages.  Keep a
        # request-local map of the formal outputs so the splitter does not turn
        # the dependency input into a redundant identity query.
        outputs_by_id = {
            int(item.get("id", index)): set(
                self._classes_explicitly_requested_in_plan_line(
                    item.get("question", "")
                )
            )
            for index, item in enumerate(subqueries, start=1)
        }
        rewritten: list[dict] = []
        next_id = 1
        id_map: dict[int, int] = {}
        for item in subqueries:
            old_id = int(item.get("id", next_id))
            classes = self._classes_explicitly_requested_in_plan_line(
                item.get("question", "")
            )
            ordered_pair = next(
                (
                    (domain, range_value)
                    for domain, range_value in self._plan_direct_relations
                    if domain in classes and range_value in classes
                ),
                None,
            )
            split_clauses = (
                self._split_requested_clauses(
                    item.get("question", ""),
                    ordered_pair[0],
                    ordered_pair[1],
                )
                if ordered_pair is not None
                else None
            )
            dependency_outputs = {
                class_uri
                for dependency in item.get("dependencies", [])
                for class_uri in outputs_by_id.get(int(dependency), set())
            }
            dependency_chain_split = self._split_unique_dependency_chain_target(
                item,
                classes,
                dependency_outputs,
            )
            if dependency_chain_split is not None:
                dependencies = [
                    id_map.get(int(value), int(value))
                    for value in item.get("dependencies", [])
                ]
                first_id = next_id
                rewritten.append({
                    "id": first_id,
                    "question": dependency_chain_split[0],
                    "dependencies": dependencies,
                })
                rewritten.append({
                    "id": first_id + 1,
                    "question": dependency_chain_split[1],
                    "dependencies": [first_id],
                })
                id_map[old_id] = first_id + 1
                next_id += 2
                continue
            if (
                ordered_pair is not None
                and dependency_outputs.intersection(ordered_pair)
            ):
                # One endpoint is already supplied by an actual dependency;
                # preserve the relation and its two-column hand-off contract
                # in this step.  Missing/external dependency IDs provide no
                # such proof and retain the existing fail-closed split.
                split_clauses = None
            if split_clauses is None:
                ordered_pair = None
            dependencies = [id_map.get(int(value), int(value)) for value in item.get("dependencies", [])]
            if ordered_pair is None:
                rewritten.append({
                    "id": next_id,
                    "question": item.get("question", ""),
                    "dependencies": dependencies,
                })
                id_map[old_id] = next_id
                next_id += 1
                continue

            first_class, second_class = ordered_pair
            first_clause, second_clause = split_clauses
            first_id = next_id
            rewritten.append({
                "id": first_id,
                "question": first_clause,
                "dependencies": dependencies,
            })
            second_id = first_id + 1
            rewritten.append({
                "id": second_id,
                "question": second_clause,
                "dependencies": [first_id],
            })
            id_map[old_id] = second_id
            next_id += 2
        return rewritten

    def _collapse_same_source_executable_chain_steps(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Merge a linear two-edge bridge when one source can execute it.

        OWL establishes ``A -> p1 -> B -> p2 -> C`` and the physical source
        contracts establish that ``p1`` and ``p2`` can be joined by one
        adapter.  Only then may two adjacent planner nodes be one atom.  The
        rewrite is intentionally narrow: the first node must be consumed only
        by the second, an actual upstream dependency must expose ``A``, and no
        independent literal/datatype/numeric constraint may be present.

        The merged hand-off returns ``C`` first and the original upstream ``A``
        second, preserving cross-source pair provenance while keeping ``B`` as
        an internal bridge.  No entity value, row, question id or expected
        answer is consulted.
        """
        if not subqueries or not getattr(self, "_plan_property_sources", {}):
            return subqueries

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]

        def has_independent_constraint(text: str) -> bool:
            without_dependency_numbers = re.sub(
                r"\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"\u7b2c\s*\d+\s*\u6b65|<<SUBQUERY_\d+>>",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            return bool(
                self._quoted_values(without_dependency_numbers)
                or re.search(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])|"
                    r"(?:[<>]=?|=)\s*\d",
                    without_dependency_numbers,
                )
            )

        def render(term_uri: str, context: str) -> str:
            local = self._local_name(term_uri)
            for haystack in (context, self._plan_schema_summary):
                written = re.search(
                    rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*):"
                    rf"{re.escape(local)}(?![\w.-])",
                    haystack or "",
                    re.IGNORECASE,
                )
                if written:
                    return f"{written.group('prefix')}:{local}"
            # This fallback remains a complete formal IRI and therefore does
            # not invent a namespace prefix.
            return f"<{term_uri}>"

        reference_redirects: dict[int, int] = {}
        changed = True
        while changed:
            changed = False
            by_id = {item["id"]: item for item in items}
            consumers: dict[int, list[int]] = {}
            for item in items:
                for dependency in item["dependencies"]:
                    consumers.setdefault(dependency, []).append(item["id"])

            for position in range(len(items) - 1):
                first = items[position]
                second = items[position + 1]
                if (
                    not first["dependencies"]
                    or consumers.get(first["id"]) != [second["id"]]
                    or second["dependencies"] != [first["id"]]
                ):
                    continue

                first_properties = self._object_properties_mentioned_in_plan_line(
                    first["question"]
                )
                second_properties = self._object_properties_mentioned_in_plan_line(
                    second["question"]
                )
                if len(first_properties) != 1 or len(second_properties) != 1:
                    continue
                first_property = next(iter(first_properties))
                second_property = next(iter(second_properties))
                first_datatypes = (
                    self._datatype_properties_mentioned_in_plan_line(
                        first["question"]
                    )
                )
                second_datatypes = (
                    self._datatype_properties_mentioned_in_plan_line(
                        second["question"]
                    )
                )
                # For a dependent enrichment chain, a relational source may
                # legitimately materialise an edge that also exists natively
                # in Neo4j.  Merge only when exactly one declared source covers
                # both edges and every projected datatype property.  This is
                # stricter than merely observing that each edge is executable.
                source_sets = [
                    set(getattr(self, "_plan_property_sources", {}).get(
                        first_property,
                        set(),
                    )),
                    set(getattr(self, "_plan_property_sources", {}).get(
                        second_property,
                        set(),
                    )),
                    *(
                        self._datatype_projection_sources(property_uri)
                        for property_uri in first_datatypes | second_datatypes
                    ),
                ]
                if not source_sets or any(not values for values in source_sets):
                    continue
                common_sources = set.intersection(*source_sets)
                if len(common_sources) != 1:
                    continue
                common_source = next(iter(common_sources))

                first_edges = self._plan_object_property_endpoints.get(
                    first_property,
                    set(),
                )
                second_edges = self._plan_object_property_endpoints.get(
                    second_property,
                    set(),
                )
                if len(first_edges) != 1 or len(second_edges) != 1:
                    continue
                source_class, bridge_class = next(iter(first_edges))
                second_source, target_class = next(iter(second_edges))
                if bridge_class != second_source:
                    continue

                upstream_steps = [
                    by_id.get(dependency)
                    for dependency in first["dependencies"]
                ]
                if any(upstream is None for upstream in upstream_steps):
                    continue
                upstream_outputs = {
                    class_uri
                    for upstream in upstream_steps
                    for class_uri in self._classes_explicitly_requested_in_plan_line(
                        upstream["question"]
                    )
                }
                first_outputs = set(
                    self._classes_explicitly_requested_in_plan_line(
                        first["question"]
                    )
                )
                second_outputs = set(
                    self._classes_explicitly_requested_in_plan_line(
                        second["question"]
                    )
                )
                if (
                    source_class not in upstream_outputs
                    or bridge_class not in first_outputs
                    or target_class not in second_outputs
                ):
                    continue
                if has_independent_constraint(
                    first["question"]
                ) or has_independent_constraint(second["question"]):
                    continue

                context = first["question"] + " " + second["question"]
                q_source = render(source_class, context)
                q_bridge = render(bridge_class, context)
                q_target = render(target_class, context)
                q_first_property = render(first_property, context)
                q_second_property = render(second_property, context)
                bridge_keys = self._inherited_plan_key_properties(
                    bridge_class
                )
                projected_datatypes = (
                    first_datatypes | second_datatypes
                ) - bridge_keys
                datatype_qnames = [
                    render(property_uri, context)
                    for property_uri in sorted(
                        projected_datatypes,
                        key=self._local_name,
                    )
                ]
                first["question"] = (
                    f"Return {q_target}, {q_source}; physical source: "
                    f"{common_source}; execute one source-local "
                    f"chain {q_source} -> {q_first_property} -> {q_bridge} -> "
                    f"{q_second_property} -> {q_target}; constrain the "
                    f"{q_source} identity with the declared upstream dependency; "
                    f"use {q_bridge} only as the join bridge and do not project it"
                    + (
                        "; project data properties "
                        + ", ".join(datatype_qnames)
                        if datatype_qnames
                        else ""
                    )
                    + "."
                )

                removed_id = second["id"]
                retained_id = first["id"]
                reference_redirects[removed_id] = retained_id
                del items[position + 1]
                for item in items:
                    item["dependencies"] = [
                        retained_id if value == removed_id else value
                        for value in item["dependencies"]
                    ]
                changed = True
                break

        id_map = {item["id"]: index for index, item in enumerate(items, start=1)}
        def final_reference(value: int) -> int:
            seen: set[int] = set()
            while value in reference_redirects and value not in seen:
                seen.add(value)
                value = reference_redirects[value]
            return id_map.get(value, value)

        reference_map = {
            value: final_reference(value)
            for value in set(id_map) | set(reference_redirects)
        }
        return [
            {
                "id": index,
                "question": self._remap_plan_step_references(
                    item["question"],
                    reference_map,
                ),
                "dependencies": [
                    id_map[value]
                    for value in item["dependencies"]
                    if value in id_map
                ],
            }
            for index, item in enumerate(items, start=1)
        ]

    def _rebalance_cross_source_tail_chain(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Move a source-local prefix out of an unexecutable tail chain.

        A planner can produce three consecutive OWL edges as ``A -> B`` in
        one step and ``B -> C -> D`` in the next.  If the physical contracts
        prove that the first two edges share a source while the tail edge is
        in a different source, the second step is not executable.  This
        normalizer moves the unique source-local prefix into the first step
        and hands ``C`` to the final step:

        ``A -> p1 -> B -> p2 -> C`` (source X), then ``C -> p3 -> D``
        (source Y).

        The rewrite requires a unique directed OWL chain, a real upstream
        dependency for ``A``, one consumer, no independent constraints, and
        exact output contracts.  It reads only the current plan, OWL and
        declared source capabilities; entities, results and benchmark data
        never participate.
        """
        if not subqueries or not getattr(self, "_plan_property_sources", {}):
            return subqueries

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        by_id = {item["id"]: item for item in items}
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item["dependencies"]:
                consumers.setdefault(dependency, []).append(item["id"])

        def has_independent_constraint(text: str) -> bool:
            without_dependency_numbers = re.sub(
                r"\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"\u7b2c\s*\d+\s*\u6b65|<<SUBQUERY_\d+>>",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            return bool(
                self._quoted_values(without_dependency_numbers)
                or self._datatype_properties_mentioned_in_plan_line(
                    without_dependency_numbers
                )
                or re.search(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])|"
                    r"(?:[<>]=?|=)\s*\d",
                    without_dependency_numbers,
                )
            )

        def render(term_uri: str, context: str) -> str:
            local = self._local_name(term_uri)
            for haystack in (context, self._plan_schema_summary):
                written = re.search(
                    rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*):"
                    rf"{re.escape(local)}(?![\w.-])",
                    haystack or "",
                    re.IGNORECASE,
                )
                if written:
                    return f"{written.group('prefix')}:{local}"
            return f"<{term_uri}>"

        changed = False
        for position in range(len(items) - 1):
            first = items[position]
            second = items[position + 1]
            if (
                not first["dependencies"]
                or consumers.get(first["id"]) != [second["id"]]
                or second["dependencies"] != [first["id"]]
                or has_independent_constraint(first["question"])
                or has_independent_constraint(second["question"])
            ):
                continue

            first_properties = self._object_properties_mentioned_in_plan_line(
                first["question"]
            )
            tail_properties = self._object_properties_mentioned_in_plan_line(
                second["question"]
            )
            if len(first_properties) != 1 or len(tail_properties) != 2:
                continue
            first_property = next(iter(first_properties))
            first_edges = self._plan_object_property_endpoints.get(
                first_property,
                set(),
            )
            if len(first_edges) != 1:
                continue
            source_class, bridge_class = next(iter(first_edges))

            chain_candidates: set[tuple[str, str, str, str, str]] = set()
            for prefix_property in tail_properties:
                prefix_edges = self._plan_object_property_endpoints.get(
                    prefix_property,
                    set(),
                )
                if len(prefix_edges) != 1 or not self._properties_share_executable_source({
                    first_property,
                    prefix_property,
                }):
                    continue
                prefix_source, handoff_class = next(iter(prefix_edges))
                if prefix_source != bridge_class:
                    continue
                for tail_property in tail_properties - {prefix_property}:
                    tail_edges = self._plan_object_property_endpoints.get(
                        tail_property,
                        set(),
                    )
                    if (
                        len(tail_edges) != 1
                        or self._properties_share_executable_source({
                            prefix_property,
                            tail_property,
                        })
                    ):
                        continue
                    tail_source, target_class = next(iter(tail_edges))
                    if tail_source != handoff_class:
                        continue
                    chain_candidates.add((
                        prefix_property,
                        tail_property,
                        handoff_class,
                        target_class,
                        source_class,
                    ))
            if len(chain_candidates) != 1:
                continue
            (
                prefix_property,
                tail_property,
                handoff_class,
                target_class,
                _checked_source_class,
            ) = next(iter(chain_candidates))

            upstream_outputs = {
                class_uri
                for dependency in first["dependencies"]
                if dependency in by_id
                for class_uri in self._classes_explicitly_requested_in_plan_line(
                    by_id[dependency]["question"]
                )
            }
            first_outputs = set(
                self._classes_explicitly_requested_in_plan_line(first["question"])
            )
            second_outputs = set(
                self._classes_explicitly_requested_in_plan_line(second["question"])
            )
            if (
                source_class not in upstream_outputs
                or first_outputs != {bridge_class}
                or second_outputs != {target_class}
            ):
                continue

            context = first["question"] + " " + second["question"]
            q_source = render(source_class, context)
            q_bridge = render(bridge_class, context)
            q_handoff = render(handoff_class, context)
            q_target = render(target_class, context)
            q_first = render(first_property, context)
            q_prefix = render(prefix_property, context)
            q_tail = render(tail_property, context)
            first["question"] = (
                f"Return {q_handoff}, {q_source}; execute one source-local "
                f"chain {q_source} -> {q_first} -> {q_bridge} -> "
                f"{q_prefix} -> {q_handoff}; constrain the {q_source} "
                "identity with the declared upstream dependency; use "
                f"{q_bridge} only as the join bridge and do not project it."
            )
            second["question"] = (
                f"Return {q_target}, {q_handoff}; traverse {q_handoff} -> "
                f"{q_tail} -> {q_target}; constrain the {q_handoff} "
                "identity with the declared upstream dependency."
            )
            changed = True

        return items if changed else subqueries

    def _internalize_same_source_bridge_projection(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Keep an already-combined source-local bridge out of the hand-off.

        A planner can correctly put ``A -> p1 -> B -> p2 -> C`` in one
        executable step yet still list both ``B`` and ``C`` as answers.  When
        OWL proves the unique chain, one physical source supports both edges,
        and an upstream dependency already supplies ``A``, the bridge ``B`` is
        an internal join key.  Return ``C`` paired with ``A`` so the next
        federated step receives the answer identity in its first column.

        Independent bridge filters remain untouched.  The rewrite reads no
        entity value, result row, benchmark id or expected answer.
        """
        if not subqueries or not getattr(self, "_plan_property_sources", {}):
            return subqueries

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        by_id = {item["id"]: item for item in items}

        def constrained(text: str) -> bool:
            without_refs = re.sub(
                r"\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"\u7b2c\s*\d+\s*\u6b65|<<SUBQUERY_\d+>>",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            return bool(
                self._quoted_values(without_refs)
                or self._datatype_properties_mentioned_in_plan_line(without_refs)
                or re.search(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])|"
                    r"(?:[<>]=?|=)\s*\d",
                    without_refs,
                )
            )

        def render(term_uri: str, context: str) -> str:
            local = self._local_name(term_uri)
            for haystack in (context, self._plan_schema_summary):
                written = re.search(
                    rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*):"
                    rf"{re.escape(local)}(?![\w.-])",
                    haystack or "",
                    re.IGNORECASE,
                )
                if written:
                    return f"{written.group('prefix')}:{local}"
            return f"<{term_uri}>"

        changed = False
        for item in items:
            if not item["dependencies"] or constrained(item["question"]):
                continue
            properties = self._object_properties_mentioned_in_plan_line(
                item["question"]
            )
            if len(properties) != 2 or not self._properties_share_executable_source(
                properties
            ):
                continue
            edges = {
                property_uri: self._plan_object_property_endpoints.get(
                    property_uri,
                    set(),
                )
                for property_uri in properties
            }
            if any(len(values) != 1 for values in edges.values()):
                continue

            chain_candidates: set[tuple[str, str, str, str, str]] = set()
            for first_property in properties:
                source_class, bridge_class = next(iter(edges[first_property]))
                for second_property in properties - {first_property}:
                    second_source, target_class = next(iter(edges[second_property]))
                    if bridge_class == second_source:
                        chain_candidates.add((
                            source_class,
                            first_property,
                            bridge_class,
                            second_property,
                            target_class,
                        ))
            if len(chain_candidates) != 1:
                continue
            (
                source_class,
                first_property,
                bridge_class,
                second_property,
                target_class,
            ) = next(iter(chain_candidates))

            upstream_outputs = {
                class_uri
                for dependency in item["dependencies"]
                if dependency in by_id
                for class_uri in self._classes_explicitly_requested_in_plan_line(
                    by_id[dependency]["question"]
                )
            }
            outputs = set(
                self._classes_explicitly_requested_in_plan_line(item["question"])
            )
            if (
                source_class not in upstream_outputs
                or bridge_class not in outputs
                or target_class not in outputs
                or outputs - {bridge_class, target_class}
            ):
                continue

            context = item["question"]
            q_source = render(source_class, context)
            q_bridge = render(bridge_class, context)
            q_target = render(target_class, context)
            q_first = render(first_property, context)
            q_second = render(second_property, context)
            item["question"] = (
                f"Return {q_target}, {q_source}; execute one source-local "
                f"chain {q_source} -> {q_first} -> {q_bridge} -> "
                f"{q_second} -> {q_target}; constrain the {q_source} "
                "identity with the declared upstream dependency; use "
                f"{q_bridge} only as the join bridge and do not project it."
            )
            changed = True

        return items if changed else subqueries

    def _trim_redundant_ancestor_path_from_dependency_step(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Reduce a dependency step to its unique upstream-to-answer edge.

        Planner prose can carry an already executed ancestor path into the
        next federated step (``A -> B -> C`` even though the dependency already
        returns ``B``).  If OWL proves exactly one direct ``B -> C`` edge and
        the line has no independent literal/datatype/numeric constraint, keep
        only that edge.  This prevents an accidental cross-source mega-query
        while retaining answer/upstream identity pairing.
        """
        if not subqueries:
            return subqueries
        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        by_id = {item["id"]: item for item in items}

        def constrained(text: str) -> bool:
            without_refs = re.sub(
                r"\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"\u7b2c\s*\d+\s*\u6b65|<<SUBQUERY_\d+>>",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            return bool(
                self._quoted_values(without_refs)
                or self._datatype_properties_mentioned_in_plan_line(without_refs)
                or re.search(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])|"
                    r"(?:[<>]=?|=)\s*\d",
                    without_refs,
                )
            )

        def render(term_uri: str, context: str) -> str:
            local = self._local_name(term_uri)
            for haystack in (context, self._plan_schema_summary):
                written = re.search(
                    rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*):"
                    rf"{re.escape(local)}(?![\w.-])",
                    haystack or "",
                    re.IGNORECASE,
                )
                if written:
                    return f"{written.group('prefix')}:{local}"
            return f"<{term_uri}>"

        changed = False
        for item in items:
            if len(item["dependencies"]) != 1 or constrained(item["question"]):
                continue
            upstream = by_id.get(item["dependencies"][0])
            if upstream is None:
                continue
            upstream_outputs = set(
                self._classes_explicitly_requested_in_plan_line(
                    upstream["question"]
                )
            )
            answer_outputs = set(
                self._classes_explicitly_requested_in_plan_line(item["question"])
            )
            mentioned_properties = self._object_properties_mentioned_in_plan_line(
                item["question"]
            )
            if len(mentioned_properties) < 2:
                continue

            direct_candidates: set[tuple[str, str, str]] = set()
            for property_uri in mentioned_properties:
                endpoints = self._plan_object_property_endpoints.get(
                    property_uri,
                    set(),
                )
                if len(endpoints) != 1:
                    continue
                source_class, target_class = next(iter(endpoints))
                if (
                    source_class in upstream_outputs
                    and target_class in answer_outputs
                ):
                    direct_candidates.add((
                        source_class,
                        property_uri,
                        target_class,
                    ))
            if len(direct_candidates) != 1:
                continue
            source_class, property_uri, target_class = next(
                iter(direct_candidates)
            )
            context = item["question"]
            q_source = render(source_class, context)
            q_property = render(property_uri, context)
            q_target = render(target_class, context)
            item["question"] = (
                f"Return {q_target}, {q_source}; traverse {q_source} -> "
                f"{q_property} -> {q_target}; constrain the {q_source} "
                "identity with the declared upstream dependency."
            )
            changed = True

        return items if changed else subqueries

    def _root_explicitly_links_answer_classes(
        self,
        root_question: str,
        bridge_class: str,
        target_class: str,
    ) -> bool:
        """Whether request grammar explicitly scopes the target to the bridge.

        This is deliberately lexical rather than domain-specific.  Class
        aliases come from the active OWL and the only ordinary-language proof
        accepted is a short linking phrase between the two class mentions.
        """
        root = root_question or ""
        if not root:
            return False

        def spans(class_uri: str) -> list[tuple[int, int]]:
            aliases = set(self._plan_class_aliases.get(class_uri, set()))
            aliases.add(self._local_name(class_uri))
            found: list[tuple[int, int]] = []
            for alias in aliases:
                normalized = str(alias).strip()
                if len(normalized) < 1:
                    continue
                for match in re.finditer(
                    rf"(?<![\w-]){re.escape(normalized)}s?(?![\w-])",
                    root,
                    re.IGNORECASE,
                ):
                    found.append(match.span())
            return sorted(set(found))

        bridge_spans = spans(bridge_class)
        target_spans = spans(target_class)
        link_pattern = re.compile(
            r"\b(?:linked|associated|related|connected|corresponding|"
            r"coupled|mediated)\b|"
            r"相关|关联|连接|对应|耦联|介导",
            re.IGNORECASE,
        )
        for bridge_start, bridge_end in bridge_spans:
            for target_start, _target_end in target_spans:
                if bridge_start >= target_start:
                    continue
                between = root[bridge_end:target_start]
                if len(between) <= 120 and link_pattern.search(between):
                    return True
        return False

    def _collapse_linked_same_source_sibling_steps(
        self,
        root_question: str,
        subqueries: list[dict],
    ) -> list[dict]:
        """Repair a source-local bridge incorrectly planned as two siblings.

        A model may plan ``A->B`` and an unrelated shortcut ``A->C`` as two
        siblings even though the request explicitly says that ``C`` is linked
        to ``B`` and OWL plus one physical source prove ``A->B->C``.  Replace
        that shortcut only when the alternative bridge property is unique and
        all involved steps are free of independent literal/numeric/datatype
        constraints.  This is a request/schema/source proof, never a benchmark
        or entity-specific rewrite.
        """
        if not subqueries or not getattr(self, "_plan_property_sources", {}):
            return subqueries

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]

        def constrained(text: str) -> bool:
            without_refs = re.sub(
                r"\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"\u7b2c\s*\d+\s*\u6b65|<<SUBQUERY_\d+>>",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            return bool(
                self._quoted_values(without_refs)
                or self._datatype_properties_mentioned_in_plan_line(without_refs)
                or re.search(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])|"
                    r"(?:[<>]=?|=)\s*\d",
                    without_refs,
                )
            )

        def render(term_uri: str, context: str) -> str:
            local = self._local_name(term_uri)
            for haystack in (context, self._plan_schema_summary):
                written = re.search(
                    rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*):"
                    rf"{re.escape(local)}(?![\w.-])",
                    haystack or "",
                    re.IGNORECASE,
                )
                if written:
                    return f"{written.group('prefix')}:{local}"
            return f"<{term_uri}>"

        by_id = {item["id"]: item for item in items}
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item["dependencies"]:
                consumers.setdefault(dependency, []).append(item["id"])

        for bridge_step in items:
            if len(bridge_step["dependencies"]) != 1:
                continue
            upstream_id = bridge_step["dependencies"][0]
            bridge_properties = self._object_properties_mentioned_in_plan_line(
                bridge_step["question"]
            )
            if len(bridge_properties) != 1 or consumers.get(bridge_step["id"]):
                continue
            first_property = next(iter(bridge_properties))
            first_edges = self._plan_object_property_endpoints.get(
                first_property,
                set(),
            )
            if len(first_edges) != 1:
                continue
            source_class, bridge_class = next(iter(first_edges))
            if bridge_class not in set(
                self._classes_explicitly_requested_in_plan_line(
                    bridge_step["question"]
                )
            ):
                continue

            upstream = by_id.get(upstream_id)
            if upstream is None or source_class not in set(
                self._classes_explicitly_requested_in_plan_line(
                    upstream["question"]
                )
            ):
                continue

            siblings = [
                item
                for item in items
                if item["id"] != bridge_step["id"]
                and item["dependencies"] == [upstream_id]
            ]
            for shortcut_step in siblings:
                shortcut_properties = (
                    self._object_properties_mentioned_in_plan_line(
                        shortcut_step["question"]
                    )
                )
                if len(shortcut_properties) != 1:
                    continue
                shortcut_property = next(iter(shortcut_properties))
                shortcut_edges = self._plan_object_property_endpoints.get(
                    shortcut_property,
                    set(),
                )
                if len(shortcut_edges) != 1:
                    continue
                shortcut_source, target_class = next(iter(shortcut_edges))
                if shortcut_source != source_class:
                    continue
                if target_class not in set(
                    self._classes_explicitly_requested_in_plan_line(
                        shortcut_step["question"]
                    )
                ):
                    continue
                if not self._root_explicitly_links_answer_classes(
                    root_question,
                    bridge_class,
                    target_class,
                ):
                    continue

                bridge_candidates = [
                    property_uri
                    for property_uri, endpoints in (
                        self._plan_object_property_endpoints.items()
                    )
                    if endpoints == {(bridge_class, target_class)}
                    and self._properties_share_executable_source({
                        first_property,
                        property_uri,
                    })
                ]
                if len(bridge_candidates) != 1:
                    continue
                second_property = bridge_candidates[0]
                if constrained(bridge_step["question"]) or constrained(
                    shortcut_step["question"]
                ):
                    continue

                context = bridge_step["question"] + " " + shortcut_step["question"]
                q_source = render(source_class, context)
                q_bridge = render(bridge_class, context)
                q_target = render(target_class, context)
                q_first = render(first_property, context)
                q_second = render(second_property, context)
                bridge_step["question"] = (
                    f"Return {q_target}, {q_source}; execute one source-local "
                    f"chain {q_source} -> {q_first} -> {q_bridge} -> "
                    f"{q_second} -> {q_target}; constrain the {q_source} "
                    "identity with the declared upstream dependency; use "
                    f"{q_bridge} only as the join bridge and do not project it."
                )
                removed_id = shortcut_step["id"]
                retained_id = bridge_step["id"]
                items = [item for item in items if item["id"] != removed_id]
                for item in items:
                    item["dependencies"] = [
                        retained_id if value == removed_id else value
                        for value in item["dependencies"]
                    ]
                id_map = {
                    item["id"]: index
                    for index, item in enumerate(items, start=1)
                }
                reference_map = {
                    old_id: id_map.get(
                        retained_id if old_id == removed_id else old_id,
                        old_id,
                    )
                    for old_id in set(id_map) | {removed_id}
                }
                return [
                    {
                        "id": index,
                        "question": self._remap_plan_step_references(
                            item["question"],
                            reference_map,
                        ),
                        "dependencies": [
                            id_map[value]
                            for value in item["dependencies"]
                            if value in id_map
                        ],
                    }
                    for index, item in enumerate(items, start=1)
                ]
        return subqueries

    @staticmethod
    def _quoted_values(text: str) -> list[str]:
        """Return explicit quoted values without interpreting their domain."""
        values: list[str] = []
        for match in re.finditer(
            r'"(?P<double>(?:\\.|[^"\\])*)"|'
            r"'(?P<single>(?:\\.|[^'\\])*)'|"
            r"“(?P<curly>[^”]+)”",
            text or "",
        ):
            value = next(
                (part for part in match.groupdict().values() if part is not None),
                "",
            ).strip()
            if value:
                values.append(value)
        return values

    @staticmethod
    def _remap_plan_step_references(
        text: str,
        id_map: dict[int, int],
    ) -> str:
        """Keep human-readable dependency references aligned after rewrites."""
        if not text or not id_map:
            return text

        def subquery_placeholder(match: re.Match) -> str:
            old_id = int(match.group("id"))
            return f"<<SUBQUERY_{id_map.get(old_id, old_id)}>>"

        def english_reference(match: re.Match) -> str:
            old_id = int(match.group("id"))
            return (
                f"{match.group('kind')}{match.group('spacing')}"
                f"{id_map.get(old_id, old_id)}"
            )

        def chinese_reference(match: re.Match) -> str:
            old_id = int(match.group("id"))
            return f"第{match.group('spacing')}{id_map.get(old_id, old_id)}步"

        updated = re.sub(
            r"<<SUBQUERY_(?P<id>\d+)>>",
            subquery_placeholder,
            text,
            flags=re.IGNORECASE,
        )
        updated = re.sub(
            r"(?P<kind>\b(?:step|subquery)\b)(?P<spacing>\s*#?\s*)"
            r"(?P<id>\d+)",
            english_reference,
            updated,
            flags=re.IGNORECASE,
        )
        return re.sub(
            r"第(?P<spacing>\s*)(?P<id>\d+)\s*步",
            chinese_reference,
            updated,
        )

    @staticmethod
    def _known_input_constraint_text(text: str) -> str:
        """Remove only a trailing output instruction from an identity lookup."""
        stripped = (text or "").strip()
        return re.sub(
            r"\s*[,，;；]\s*(?:返回|输出|return(?:ing)?\b|output\b).*$",
            "",
            stripped,
            flags=re.IGNORECASE,
        ).strip(" ,，;；。") or stripped

    def _object_properties_mentioned_in_plan_line(self, text: str) -> set[str]:
        """Return only request-local OWL ObjectProperties named in a plan line."""
        mentioned: set[str] = set()
        for prop_uri, aliases in getattr(
            self,
            "_plan_object_property_aliases",
            {},
        ).items():
            for alias in aliases:
                if not alias:
                    continue
                if re.search(
                    rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                    rf"{re.escape(alias)}(?![\w.-])",
                    text or "",
                    re.IGNORECASE,
                ):
                    mentioned.add(prop_uri)
                    break
        return mentioned

    def _datatype_properties_mentioned_in_plan_line(self, text: str) -> set[str]:
        """Return request-local OWL DatatypeProperties named in a plan line."""
        mentioned: set[str] = set()
        for prop_uri, aliases in getattr(
            self,
            "_plan_datatype_property_aliases",
            {},
        ).items():
            for alias in aliases:
                if not alias:
                    continue
                if re.search(
                    rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                    rf"{re.escape(alias)}(?![\w.-])",
                    text or "",
                    re.IGNORECASE,
                ):
                    mentioned.add(prop_uri)
                    break
        return mentioned

    @staticmethod
    def _mask_quoted_plan_literals(text: str) -> str:
        """Mask quoted literals while preserving character offsets."""
        pattern = re.compile(
            r'"(?:\\.|[^"\\])*"|'
            r"'(?:\\.|[^'\\])*'|"
            r"“[^”]*”",
        )
        return pattern.sub(lambda match: " " * len(match.group(0)), text or "")

    def _canonical_qname_violations(
        self,
        text: str,
        item_id: int,
    ) -> list[str]:
        """Reject wrong prefixes for terms declared by the active OWL.

        A local name is not a QName identity: ``rdf:Gene`` and ``ont:Gene``
        denote different IRIs even though their suffixes match.  Only the
        deterministic prefix bindings shown in the current planner schema are
        accepted.  Quoted business values are not interpreted as QNames.
        """
        expected_by_local: dict[str, set[str]] = {}
        for uri, qname in getattr(self, "_plan_qname_by_uri", {}).items():
            expected_by_local.setdefault(
                self._local_name(uri).casefold(),
                set(),
            ).add(qname)

        violations: list[str] = []
        standard_prefixes = {"rdf", "rdfs", "owl", "xsd"}
        masked = self._mask_quoted_plan_literals(text)
        for match in re.finditer(
            r"(?<![A-Za-z0-9_.-])(?P<prefix>[A-Za-z_][A-Za-z0-9_]*):"
            r"(?P<local>[A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_-])",
            masked,
        ):
            token = match.group(0)
            expected = expected_by_local.get(match.group("local").casefold())
            if expected is not None and token not in expected:
                violations.append(
                    f"PLAN_QNAME_PREFIX Q{item_id}: {token} 应写为 "
                    + " 或 ".join(sorted(expected))
                )
            elif (
                expected is None
                and match.group("prefix").casefold() not in standard_prefixes
            ):
                violations.append(
                    f"PLAN_UNKNOWN_QNAME Q{item_id}: {token} 不属于当前 OWL"
                )
        return violations

    @staticmethod
    def _plan_identifier_tokens(value: str) -> tuple[str, ...]:
        """Split a QName/local identifier into ordered snake/camel tokens."""
        local = str(value or "").rsplit(":", 1)[-1]
        local = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", local)
        local = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", local)
        return tuple(
            token.casefold()
            for token in re.findall(r"[A-Za-z]+|\d+", local)
        )

    def _normalize_unique_owl_datatype_qnames(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Normalize one strongly proven unknown datatype-property QName.

        Some models prefix a real property with its owning class name, e.g.
        ``Class_property_name``.  A correction is safe only when all evidence
        comes from the active OWL: the unknown local token sequence must end in
        a declared DatatypeProperty's complete token sequence, any extra prefix
        tokens must name a compatible current-step class, and the property's
        OWL domain must accept that class.  The longest matching suffix must be
        unique.  Ties, missing domains and weak one-token guesses remain
        untouched for the normal PLAN_UNKNOWN_QNAME failure path.
        """
        datatype_properties = getattr(
            self,
            "_plan_datatype_property_aliases",
            {},
        )
        qnames = getattr(self, "_plan_qname_by_uri", {})
        if not datatype_properties or not qnames:
            return subqueries

        declared_locals = {
            self._local_name(uri).casefold()
            for uri in qnames
        }
        class_uris = (
            set(getattr(self, "_plan_class_key_properties", {}))
            | set(getattr(self, "_plan_class_aliases", {}))
        )
        qname_pattern = re.compile(
            r"(?<![A-Za-z0-9_.-])(?P<prefix>[A-Za-z_][A-Za-z0-9_]*):"
            r"(?P<local>[A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_-])"
        )
        standard_prefixes = {"rdf", "rdfs", "owl", "xsd"}
        normalized: list[dict] = []

        for item in subqueries:
            updated = dict(item)
            text = str(item.get("question", "") or "")
            masked = self._mask_quoted_plan_literals(text)

            current_classes = {
                class_uri
                for class_uri in class_uris
                if (
                    (qname := qnames.get(class_uri))
                    and not qname.startswith("<")
                    and re.search(
                        rf"(?<![A-Za-z0-9_.-]){re.escape(qname)}"
                        rf"(?![A-Za-z0-9_-])",
                        masked,
                    )
                )
            }
            for property_uri in self._object_properties_mentioned_in_plan_line(
                masked
            ):
                for source_class, target_class in getattr(
                    self,
                    "_plan_object_property_endpoints",
                    {},
                ).get(property_uri, set()):
                    current_classes.update((source_class, target_class))

            replacements: list[tuple[int, int, str, str]] = []
            for match in qname_pattern.finditer(masked):
                token = match.group(0)
                local = match.group("local")
                if (
                    match.group("prefix").casefold() in standard_prefixes
                    or local.casefold() in declared_locals
                ):
                    continue
                clause_start = max(
                    masked.rfind(separator, 0, match.start())
                    for separator in (";", "；", "\n")
                ) + 1
                clause_ends = [
                    position
                    for separator in (";", "；", "\n")
                    if (position := masked.find(separator, match.end())) >= 0
                ]
                clause_end = min(clause_ends) if clause_ends else len(masked)
                clause = masked[clause_start:clause_end]
                if not re.search(
                    r"\b(?:data(?:type)?\s+propert(?:y|ies)|"
                    r"project|constrain|filter|condition|group(?:\s+by)?)\b|"
                    r"数据属性|投影|约束|条件|筛选|分组",
                    clause,
                    re.IGNORECASE,
                ):
                    # An unknown QName in Return/traverse position is a class
                    # or object-edge error, not a datatype-property candidate.
                    continue
                unknown_tokens = self._plan_identifier_tokens(local)
                if not unknown_tokens:
                    continue

                candidates: list[tuple[int, str, str]] = []
                for property_uri in datatype_properties:
                    property_qname = qnames.get(property_uri)
                    if not property_qname or property_qname.startswith("<"):
                        continue
                    property_tokens = self._plan_identifier_tokens(
                        self._local_name(property_uri)
                    )
                    if (
                        not property_tokens
                        or len(property_tokens) > len(unknown_tokens)
                        or unknown_tokens[-len(property_tokens):]
                        != property_tokens
                    ):
                        continue
                    extra_tokens = unknown_tokens[:-len(property_tokens)]
                    compatible_classes = {
                        class_uri
                        for class_uri in current_classes
                        if self._datatype_property_accepts_class(
                            property_uri,
                            class_uri,
                        )
                    }
                    if not compatible_classes:
                        continue
                    if extra_tokens and not any(
                        set(extra_tokens).issubset(
                            set(self._plan_identifier_tokens(
                                self._local_name(class_uri)
                            ))
                        )
                        for class_uri in compatible_classes
                    ):
                        continue
                    # With no class-derived prefix, require at least two exact
                    # property tokens; a lone generic ``name``/``id`` is not a
                    # strong enough lexical proof even when its domain fits.
                    if not extra_tokens and len(property_tokens) < 2:
                        continue
                    candidates.append((
                        len(property_tokens),
                        property_uri,
                        property_qname,
                    ))

                if not candidates:
                    continue
                strongest = max(value[0] for value in candidates)
                strongest_candidates = {
                    (property_uri, property_qname)
                    for strength, property_uri, property_qname in candidates
                    if strength == strongest
                }
                if len(strongest_candidates) != 1:
                    continue
                _property_uri, replacement = next(iter(strongest_candidates))
                replacements.append((
                    match.start(),
                    match.end(),
                    token,
                    replacement,
                ))

            for start, end, original, replacement in reversed(replacements):
                text = text[:start] + replacement + text[end:]
                print(
                    "🧬 OWL 计划词汇规范化："
                    f"{original} → {replacement}"
                )
            updated["question"] = text
            if "formal_question" in updated:
                updated["formal_question"] = text
            normalized.append(updated)
        return normalized

    def _output_uses_canonical_qname(
        self,
        text: str,
        class_uri: str,
    ) -> bool:
        """Whether an output occurrence uses the exact schema-bound QName."""
        qname = getattr(self, "_plan_qname_by_uri", {}).get(class_uri)
        if not qname:
            return False
        for position in self._explicit_output_positions(text, class_uri):
            if text.startswith(qname, position):
                end = position + len(qname)
                if end == len(text) or not re.match(r"[\w-]", text[end]):
                    return True
        return False

    def _plan_line_names_canonical_directed_edge(
        self,
        text: str,
        source_class: str,
        property_uri: str,
        target_class: str,
    ) -> bool:
        """Require the exact ``domain QName -> property QName -> range QName``."""
        qnames = getattr(self, "_plan_qname_by_uri", {})
        values = [
            qnames.get(source_class),
            qnames.get(property_uri),
            qnames.get(target_class),
        ]
        if any(not value or value.startswith("<") for value in values):
            return False

        def token(value: str) -> str:
            return rf"(?<![\w.-]){re.escape(value)}(?![\w-])"

        arrow = r"\s*(?:->|\u2192)\s*"
        return bool(re.search(
            token(values[0])
            + arrow
            + token(values[1])
            + arrow
            + token(values[2]),
            self._mask_quoted_plan_literals(text),
        ))

    @staticmethod
    def _normalized_plan_sentence(value: str) -> str:
        """Normalize only spacing/punctuation for structural text comparison."""
        return re.sub(
            r"[\s。，；！？,;.?!]+",
            "",
            str(value or "").casefold(),
        )

    def _classes_connected_by_properties(
        self,
        start: str,
        targets: set[str],
        properties: set[str],
        endpoints: dict[str, set[tuple[str, str]]],
    ) -> bool:
        """Traverse only declared properties; a subclass can use a parent endpoint."""
        if start in targets:
            return True
        adjacency: dict[str, set[str]] = {}
        for property_uri in properties:
            for source_class, target_class in endpoints.get(property_uri, set()):
                adjacency.setdefault(source_class, set()).add(target_class)
                adjacency.setdefault(target_class, set()).add(source_class)
        pending = [start]
        visited: set[str] = set()
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            if current in targets:
                return True
            # The known instance may use a property declared for a superclass.
            # Never descend into a subclass: sharing a parent does not prove
            # that the instance is a member of a sibling class.
            for declared_class, neighbours in adjacency.items():
                if self._plan_class_is_subclass_of(current, declared_class):
                    pending.extend(neighbours - visited)
        return False

    def _dependency_handoff_candidates(
        self,
        dependency_outputs: list[str],
        current_outputs: list[str],
        properties: set[str],
    ) -> list[str]:
        """Return upstream classes that can legally feed one dependency edge.

        Prefer connectivity to a newly produced current output.  Merely
        repeating an upstream class in the current SELECT must not make an
        unrelated upstream display column look like a valid hand-off.  A
        same-class datatype enrichment has no ObjectProperty and therefore
        falls back to the shared output class itself.  Candidate order follows
        the upstream plan text only for deterministic diagnostics; callers
        require a unique candidate before attaching executable metadata.
        """
        if not dependency_outputs or not current_outputs:
            return []
        dependency_set = set(dependency_outputs)
        new_outputs = set(current_outputs) - dependency_set
        targets = new_outputs or set(current_outputs)
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        return [
            class_uri
            for class_uri in dependency_outputs
            if self._classes_connected_by_properties(
                class_uri,
                targets,
                properties,
                endpoints,
            )
        ]

    def _repair_dependency_handoff_exports(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """补回下游明示 OWL 边唯一需要的上游交接类。

        模型偶尔会在上游步骤遍历 ``A -> p -> B`` 后只声明
        返回 B，而下游的 ``C -> q -> A`` 需要 A 作为交接键。
        只有当 A 同时是上游已明示边的端点、当前边的端点，且
        全部候选唯一时才补回输出。所有词项来自当前 OWL 和当次
        计划，不读 Mapping、数据行、问题 ID 或答案。
        """

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "display_question": str(item.get("display_question", "") or ""),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        by_id = {item["id"]: item for item in items}
        endpoints = getattr(self, "_plan_object_property_endpoints", {})

        def output_classes(item: dict) -> list[str]:
            return self._ordered_explicit_output_classes(item["question"])

        def path_classes(item: dict) -> set[str]:
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(item["question"])
            )
            return {
                class_uri
                for property_uri in properties
                for edge in endpoints.get(property_uri, set())
                for class_uri in edge
            }

        for item in items:
            current_outputs = output_classes(item)
            current_properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(item["question"])
            )
            if not current_outputs or not current_properties:
                continue
            current_endpoint_classes = {
                class_uri
                for property_uri in current_properties
                for edge in endpoints.get(property_uri, set())
                for class_uri in edge
            }
            for dependency_id in item["dependencies"]:
                upstream = by_id.get(dependency_id)
                if upstream is None:
                    continue
                upstream_outputs = output_classes(upstream)
                if self._dependency_handoff_candidates(
                    upstream_outputs,
                    current_outputs,
                    current_properties,
                ):
                    continue
                candidates = (
                    path_classes(upstream)
                    & current_endpoint_classes
                    - set(upstream_outputs)
                )
                candidates = {
                    class_uri
                    for class_uri in candidates
                    if self._classes_connected_by_properties(
                        class_uri,
                        set(current_outputs),
                        current_properties,
                        endpoints,
                    )
                }
                if len(candidates) != 1:
                    continue
                handoff_class = next(iter(candidates))
                qname = getattr(self, "_plan_qname_by_uri", {}).get(handoff_class)
                if not qname or qname.startswith("<"):
                    continue
                upstream["question"] = (
                    upstream["question"].rstrip(" .。!?！？")
                    + f"; return identity values of {qname}."
                )
                print(
                    "🧬 联邦计划契约：已从上游明示 OWL 边补回唯一交接类 "
                    + qname
                )

        return items

    @staticmethod
    def _datatype_property_looks_like_auxiliary_identifier(
        aliases: set[str],
    ) -> bool:
        """Recognise only explicit identifier/code words in schema aliases.

        Substring matching would misclassify ordinary words such as ``acid``
        as an ``id`` field.  Split snake/kebab/camel case first and require a
        complete English marker, or one of the corresponding Chinese marker
        phrases.  The aliases themselves come only from the active OWL local
        name and ``rdfs:label`` values.
        """
        for raw_alias in aliases:
            alias = str(raw_alias or "").strip()
            if not alias:
                continue
            if re.search(r"(?:编号|标识|代码)", alias):
                return True
            separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", alias)
            tokens = {
                value.casefold()
                for value in re.findall(r"[A-Za-z0-9]+", separated)
            }
            if tokens & {"id", "identifier", "code"}:
                return True
        return False

    def _prune_unrequested_auxiliary_identifier_projections(
        self,
        subqueries: list[dict],
        root_question: str,
    ) -> list[dict]:
        """Remove a schema-proven, unrequested auxiliary ID projection.

        This is deliberately narrower than general payload pruning.  It only
        rewrites the explicit planner ``project data properties`` / ``数据属性``
        clause, and only for a canonical DatatypeProperty whose OWL name or
        label explicitly says ID/identifier/code.  Real ``owl:hasKey`` fields,
        properties requested in the user-facing question, and properties used
        by a condition, filter, grouping, ordering or aggregate are immutable.

        Keeping the graph plan clean here is important: deleting only a later
        SPARQL SELECT variable would leave its triple pattern in place and can
        still multiply relational rows.  Ambiguous or non-canonical clauses
        fail closed and remain unchanged.
        """
        if not subqueries or not getattr(
            self,
            "_plan_datatype_property_aliases",
            {},
        ):
            return subqueries

        qnames = getattr(self, "_plan_qname_by_uri", {})
        uri_by_qname = {
            qname: property_uri
            for property_uri, qname in qnames.items()
            if property_uri in getattr(
                self,
                "_plan_datatype_property_aliases",
                {},
            )
        }
        if not uri_by_qname:
            return subqueries

        # Every formal OWL key is protected, including inherited/downstream
        # hand-off identities.  This is intentionally broader than the current
        # node's output classes and therefore cannot break a federated join.
        protected_keys = set(getattr(self, "_plan_key_properties", set()))
        root_requested = self._display_datatype_properties(root_question)
        generic_identifier_request = re.compile(
            r"(?<![A-Za-z0-9])(?:id|identifier|code)(?![A-Za-z0-9])|"
            r"(?:编号|标识|代码)",
            re.IGNORECASE,
        )
        role_marker = re.compile(
            r"\b(?:condition|constraint|constrain|filter|where|group(?:\s+by)?|"
            r"order(?:\s+by)?|sort|aggregate|aggregation|having)\b|"
            r"(?:条件|筛选|过滤|分组|排序|聚合)",
            re.IGNORECASE,
        )
        qname_token = r"[A-Za-z_]\w*:[A-Za-z_]\w*"
        projection_clause = re.compile(
            r"(?P<prefix>(?<![\w.-])(?:"
            r"project(?:\s+data\s+propert(?:y|ies))?\s*:?|"
            r"数据属性\s*[:：])\s*)"
            r"(?P<body>.*?)(?=(?:[;；.。]|$))",
            re.IGNORECASE,
        )
        owner_suffix = re.compile(
            rf"(?P<suffix>\s+\b(?:of|for)\b\s+{qname_token}\s*)$",
            re.IGNORECASE,
        )
        pure_property_list = re.compile(
            rf"\s*{qname_token}(?:\s*,\s*{qname_token})*\s*"
        )

        items = [dict(item) for item in subqueries]
        changed = False
        for item in items:
            text = str(item.get("question", "") or "")
            display = str(item.get("display_question", "") or "")
            explicitly_requested = (
                root_requested | self._display_datatype_properties(display)
            )
            # If natural language contains a generic identifier request that
            # cannot be aligned because the ontology lacks a matching label,
            # preserve every auxiliary identifier rather than guessing which
            # one it denotes.
            asks_for_some_identifier = bool(generic_identifier_request.search(
                " ".join((root_question or "", display))
            ))

            role_properties: set[str] = set()
            for clause in re.split(r"[;；.。]", text):
                if role_marker.search(clause):
                    role_properties.update(
                        self._datatype_properties_mentioned_in_plan_line(clause)
                    )

            def rewrite_projection(match: re.Match) -> str:
                nonlocal changed
                body = match.group("body")
                suffix_match = owner_suffix.search(body)
                if suffix_match:
                    values_text = body[:suffix_match.start()]
                    suffix = suffix_match.group("suffix")
                else:
                    values_text = body
                    suffix = ""
                if not pure_property_list.fullmatch(values_text):
                    return match.group(0)
                tokens = re.findall(qname_token, values_text)
                property_uris = [uri_by_qname.get(token) for token in tokens]
                # A class QName, a non-canonical prefix or any unknown token
                # makes ownership ambiguous, so the complete clause survives.
                if any(property_uri is None for property_uri in property_uris):
                    return match.group(0)

                removable: set[str] = set()
                for property_uri in property_uris:
                    aliases = {
                        self._local_name(property_uri),
                        *getattr(
                            self,
                            "_plan_datatype_property_aliases",
                            {},
                        ).get(property_uri, set()),
                        *getattr(self, "_plan_labels", {}).get(
                            property_uri,
                            [],
                        ),
                    }
                    if (
                        property_uri not in protected_keys
                        and property_uri not in explicitly_requested
                        and property_uri not in role_properties
                        and not asks_for_some_identifier
                        and self._datatype_property_looks_like_auxiliary_identifier(
                            aliases
                        )
                    ):
                        removable.add(property_uri)
                if not removable:
                    return match.group(0)

                kept = [
                    token
                    for token, property_uri in zip(tokens, property_uris)
                    if property_uri not in removable
                ]
                changed = True
                if not kept:
                    return ""
                return match.group("prefix") + ", ".join(kept) + suffix

            rewritten = projection_clause.sub(rewrite_projection, text)
            if rewritten != text:
                # Removing a whole projection clause may leave two separators;
                # normalise only those adjacent separators, not plan prose.
                rewritten = re.sub(r"([;；])\s*[;；]", r"\1", rewritten)
                item["question"] = rewritten.strip()

        if changed:
            print(
                "🧬 投影契约：已移除用户未请求且非 OWL 交接 key "
                "的辅助标识字段"
            )
        return items

    def _repair_unique_missing_output_classes(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Recover an omitted output QName only when the DAG proves one class.

        Some otherwise structured planner responses spell every canonical OWL
        edge but omit the ``Return ont:Class`` field.  Retrying the model does
        not make that formatting omission reliable.  A non-leaf step must
        export the one endpoint shared with its consumer; a leaf dependency
        step must return the one endpoint not supplied by its upstream path.
        A dependent data-only enrichment may reuse the unique upstream class
        compatible with all mentioned data-property domains.  Compatibility
        is proved only by ``rdfs:subClassOf`` closure.  Every intersection and
        remainder must be unique.  Ambiguous or isolated edge-free steps
        remain untouched and fail the ordinary contract.
        """

        items = [
            {
                **item,
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "") or ""),
                "display_question": str(
                    item.get("display_question", "") or ""
                ),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        qnames = getattr(self, "_plan_qname_by_uri", {})

        def is_subclass_of(candidate: str, parent: str) -> bool:
            if candidate == parent:
                return True
            visited: set[str] = set()
            pending = [candidate]
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                direct = getattr(
                    self,
                    "_plan_class_parents",
                    {},
                ).get(current, set())
                if parent in direct:
                    return True
                pending.extend(direct - visited)
            return False

        def path_classes(item: dict) -> set[str]:
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(item["question"])
            )
            return {
                class_uri
                for property_uri in properties
                for edge in endpoints.get(property_uri, set())
                for class_uri in edge
            }

        def datatype_domains(item: dict) -> list[set[str]]:
            properties = self._datatype_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(item["question"])
            )
            return [
                set(
                    getattr(
                        self,
                        "_plan_datatype_property_domains",
                        {},
                    ).get(property_uri, set())
                )
                for property_uri in properties
            ]

        def supports_every_datatype_domain(
            class_uri: str,
            domains: list[set[str]],
        ) -> bool:
            return bool(domains) and all(
                domain_set
                and any(
                    is_subclass_of(class_uri, domain)
                    for domain in domain_set
                )
                for domain_set in domains
            )

        paths_by_id = {
            item["id"]: path_classes(item)
            for item in items
        }
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item["dependencies"]:
                consumers.setdefault(dependency, []).append(item["id"])

        # A root edge may need a consumer's data-property domain to identify
        # its exported endpoint, while the consumer in turn uses that repaired
        # output.  Iterate to a strict fixed point: every node is modified at
        # most once.
        for _round in range(len(items) + 1):
            changed = False
            outputs_by_id = {
                item["id"]: self._ordered_explicit_output_classes(
                    item["question"]
                )
                for item in items
            }
            by_id = {item["id"]: item for item in items}

            for item in items:
                if outputs_by_id.get(item["id"]):
                    continue
                current_path = paths_by_id.get(item["id"], set())
                current_domains = datatype_domains(item)

                # Same-entity annotations legitimately have no ObjectProperty.
                # The upstream entity class is reusable only when it is the
                # sole class satisfying every requested datatype domain.
                if item["dependencies"] and not current_path and current_domains:
                    upstream_candidates = {
                        class_uri
                        for dependency in item["dependencies"]
                        for class_uri in outputs_by_id.get(dependency, [])
                        if supports_every_datatype_domain(
                            class_uri,
                            current_domains,
                        )
                    }
                    if len(upstream_candidates) == 1:
                        class_uri = next(iter(upstream_candidates))
                        qname = qnames.get(class_uri)
                        if qname and not qname.startswith("<"):
                            item["question"] = (
                                f"Return {qname}; "
                                + item["question"].lstrip()
                            )
                            print(
                                "🧬 本体 DAG 计划契约：已从上游类与"
                                "数据属性 domain 补回唯一返回类 "
                                + qname
                            )
                            changed = True
                    continue

                if len(current_path) < 2:
                    continue

                dependency_inputs: set[str] = set()
                dependency_proven = True
                for dependency in item["dependencies"]:
                    shared = current_path & paths_by_id.get(dependency, set())
                    if len(shared) != 1:
                        dependency_proven = False
                        break
                    dependency_inputs.update(shared)
                if not dependency_proven:
                    continue

                inferred: set[str] = set()
                consumer_ids = consumers.get(item["id"], [])
                if consumer_ids:
                    consumer_proven = True
                    for consumer_id in consumer_ids:
                        consumer = by_id.get(consumer_id)
                        if consumer is None:
                            consumer_proven = False
                            break
                        consumer_path = paths_by_id.get(consumer_id, set())
                        consumer_domains = datatype_domains(consumer)
                        if consumer_path:
                            shared = current_path & consumer_path
                        elif consumer_domains:
                            shared = {
                                class_uri
                                for class_uri in current_path
                                if supports_every_datatype_domain(
                                    class_uri,
                                    consumer_domains,
                                )
                            }
                        else:
                            shared = set()
                        if len(shared) != 1:
                            consumer_proven = False
                            break
                        inferred.update(shared)
                    if not consumer_proven:
                        continue
                elif item["dependencies"]:
                    inferred = current_path - dependency_inputs
                else:
                    # An isolated root has no DAG evidence identifying which
                    # edge endpoint is the answer.  Keep failing closed.
                    continue

                if len(inferred) != 1:
                    continue
                class_uri = next(iter(inferred))
                qname = qnames.get(class_uri)
                if not qname or qname.startswith("<"):
                    continue
                item["question"] = (
                    f"Return {qname}; {item['question'].lstrip()}"
                )
                print(
                    "🧬 本体 DAG 计划契约：已补回唯一可证明的返回类 "
                    + qname
                )
                changed = True

            if not changed:
                break

        return items

    def _repair_unique_missing_directed_paths(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Append the canonical OWL path for uniquely directed properties.

        Planner responses sometimes use SPARQL-like variable notation inside
        the machine plan (``?a ont:p ?b``) instead of the required formal
        ``domain -> property -> range`` declaration.  When the active OWL gives
        the mentioned ObjectProperty exactly one URI domain/range pair, the
        canonical path is formatting evidence, not a semantic guess.  Missing
        or multiple endpoint pairs still fail closed.
        """

        repaired = [dict(item) for item in subqueries]
        qnames = getattr(self, "_plan_qname_by_uri", {})
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        for item in repaired:
            text = str(item.get("question", "") or "")
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            additions: list[str] = []
            for property_uri in sorted(properties):
                endpoint_pairs = endpoints.get(property_uri, set())
                if len(endpoint_pairs) != 1:
                    continue
                source_class, target_class = next(iter(endpoint_pairs))
                if self._plan_line_names_canonical_directed_edge(
                    text,
                    source_class,
                    property_uri,
                    target_class,
                ):
                    continue
                values = [
                    qnames.get(source_class),
                    qnames.get(property_uri),
                    qnames.get(target_class),
                ]
                if any(
                    not value or str(value).startswith("<")
                    for value in values
                ):
                    continue
                additions.append(
                    "traverse " + " -> ".join(str(value) for value in values)
                )
            if additions:
                item["question"] = (
                    text.rstrip(" .。!?！？;；")
                    + "; "
                    + "; ".join(additions)
                    + "."
                )
                print(
                    "🧬 本体计划契约：已按唯一 domain/range "
                    "补回规范正向路径"
                )
        return repaired

    def _choose_minimal_datatype_source_groups(
        self,
        properties: set[str],
    ) -> list[tuple[str, set[str]]] | None:
        """Assign projected data properties to the fewest proven sources.

        A native graph often repeats display fields that are canonically
        exposed by one of the relational R2RML shards.  Those graph fields are
        useful for local filters and identity bridges, but treating them as
        equivalent projection owners collapses a federated attribute query
        back into Neo4j.  Prefer a formally declared relational owner whenever
        one exists; fall back to native ownership only for graph-only fields.
        Key properties keep every proven owner because they are hand-off
        identities rather than payload attributes.
        """
        from itertools import combinations

        source_sets = {
            property_uri: self._datatype_projection_sources(property_uri)
            for property_uri in properties
        }
        if not source_sets or any(not values for values in source_sets.values()):
            return None
        common = set.intersection(*source_sets.values())
        if common:
            return [(sorted(common)[0], set(properties))]

        all_sources = sorted(set().union(*source_sets.values()))
        chosen: tuple[str, ...] | None = None
        for count in range(2, len(all_sources) + 1):
            chosen = next(
                (
                    candidate
                    for candidate in combinations(all_sources, count)
                    if all(
                        set(candidate) & supported
                        for supported in source_sets.values()
                    )
                ),
                None,
            )
            if chosen is not None:
                break
        if chosen is None:
            return None

        grouped: dict[str, set[str]] = {}
        for property_uri in sorted(properties):
            source_key = next(
                source
                for source in chosen
                if source in source_sets[property_uri]
            )
            grouped.setdefault(source_key, set()).add(property_uri)
        return [(source, grouped[source]) for source in sorted(grouped)]

    def _datatype_projection_sources(self, property_uri: str) -> set[str]:
        """Return authoritative sources for one projected data property.

        The choice is entirely schema-derived: R2RML ownership denotes a
        relational projection contract, while ``native_schema`` ownership is
        retained only when no relational mapping exposes the property.  OWL
        key fields are exempt so an object-edge source can still constrain or
        return its native identity without an unnecessary lookup.
        """
        sources = set(
            getattr(
                self,
                "_plan_datatype_property_sources",
                {},
            ).get(property_uri, set())
        )
        if property_uri in getattr(self, "_plan_key_properties", set()):
            return sources
        relational = {
            source
            for source in sources
            if getattr(self, "_plan_source_engines", {}).get(source) != "neo4j"
        }
        return relational or sources

    def _plan_class_is_subclass_of(
        self,
        candidate: str,
        parent: str,
    ) -> bool:
        """Return subclass compatibility using the active OWL closure."""
        if candidate == parent:
            return True
        visited: set[str] = set()
        pending = [candidate]
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            direct = getattr(self, "_plan_class_parents", {}).get(
                current,
                set(),
            )
            if parent in direct:
                return True
            pending.extend(direct - visited)
        return False

    def _datatype_property_accepts_class(
        self,
        property_uri: str,
        class_uri: str,
    ) -> bool:
        """Whether an OWL data-property domain accepts the given class."""
        domains = getattr(
            self,
            "_plan_datatype_property_domains",
            {},
        ).get(property_uri, set())
        return bool(domains) and any(
            self._plan_class_is_subclass_of(class_uri, domain)
            for domain in domains
        )

    @staticmethod
    def _plan_limit_modifier(*values: str) -> str | None:
        """Return one request-local LIMIT, ``""`` for none, or None on conflict."""
        limits: set[int] = set()
        for value in values:
            text = str(value or "")
            limits.update(
                int(match.group("value"))
                for pattern in (
                    r"\bLIMIT\s+(?P<value>\d+)\b",
                    r"(?:前|最前)\s*(?P<value>\d+)\s*(?:个|条|篇|份|名|项|组)?",
                    r"\b(?:first|top)\s+(?P<value>\d+)\b",
                )
                for match in re.finditer(pattern, text, re.IGNORECASE)
            )
        if len(limits) > 1:
            return None
        return f"LIMIT {next(iter(limits))}" if limits else ""

    def _normalize_unique_endpoint_filters(
        self,
        text: str,
        object_properties: set[str],
        display_text: str = "",
    ) -> list[str] | None:
        """Ground simple endpoint equality filters through an OWL key.

        This accepts only a SPARQL-like variable triple for a uniquely directed
        ObjectProperty and a simple equality FILTER on one of its endpoint
        variables.  The endpoint class must have exactly one ``owl:hasKey``
        property (including inherited keys).  Anything less explicit returns
        ``None`` so a source split cannot turn ``?entity = 42`` into an
        invented identity predicate.
        """

        raw_filters = re.findall(
            r"FILTER\s*\([^)]*\)",
            text or "",
            re.IGNORECASE,
        )

        variable_classes: dict[str, set[str]] = {}
        qnames = getattr(self, "_plan_qname_by_uri", {})
        for property_uri in object_properties:
            endpoint_pairs = getattr(
                self,
                "_plan_object_property_endpoints",
                {},
            ).get(property_uri, set())
            if len(endpoint_pairs) != 1:
                return None
            source_class, target_class = next(iter(endpoint_pairs))
            aliases = {
                self._local_name(property_uri),
                qnames.get(property_uri, ""),
                *getattr(
                    self,
                    "_plan_object_property_aliases",
                    {},
                ).get(property_uri, set()),
            }
            predicate_pattern = "(?:" + "|".join(
                re.escape(value)
                for value in sorted(aliases, key=len, reverse=True)
                if value
            ) + ")"
            for match in re.finditer(
                rf"(?P<subject>\?[A-Za-z_]\w*)\s+{predicate_pattern}\s+"
                rf"(?P<object>\?[A-Za-z_]\w*)",
                self._mask_quoted_plan_literals(text),
                re.IGNORECASE,
            ):
                variable_classes.setdefault(
                    match.group("subject"),
                    set(),
                ).add(source_class)
                variable_classes.setdefault(
                    match.group("object"),
                    set(),
                ).add(target_class)

        def inherited_keys(class_uri: str) -> set[str]:
            keys: set[str] = set()
            visited: set[str] = set()
            pending = [class_uri]
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                keys.update(
                    getattr(
                        self,
                        "_plan_class_key_properties",
                        {},
                    ).get(current, set())
                )
                pending.extend(
                    getattr(self, "_plan_class_parents", {}).get(
                        current,
                        set(),
                    )
                    - visited
                )
            return keys

        literal = (
            r'(?:"(?:\\.|[^"\\])*"|'
            r"'(?:\\.|[^'\\])*'|"
            r"[-+]?\d+(?:\.\d+)?)"
        )
        normalized: list[str] = []
        for raw_filter in raw_filters:
            match = re.fullmatch(
                rf"FILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s*=\s*"
                rf"(?P<value>{literal})\s*\)",
                raw_filter,
                re.IGNORECASE,
            )
            if match is None:
                match = re.fullmatch(
                    rf"FILTER\s*\(\s*(?P<value>{literal})\s*=\s*"
                    rf"(?P<variable>\?[A-Za-z_]\w*)\s*\)",
                    raw_filter,
                    re.IGNORECASE,
                )
            if match is None:
                return None
            classes = variable_classes.get(match.group("variable"), set())
            if len(classes) != 1:
                return None
            class_uri = next(iter(classes))
            keys = inherited_keys(class_uri)
            if len(keys) != 1:
                return None
            key_uri = next(iter(keys))
            class_qname = qnames.get(class_uri)
            key_qname = qnames.get(key_uri)
            if (
                not class_qname
                or not key_qname
                or class_qname.startswith("<")
                or key_qname.startswith("<")
            ):
                return None
            normalized.append(
                f"constrain {class_qname} by {key_qname} = "
                + match.group("value")
            )
        if raw_filters:
            return normalized

        endpoint_classes = {
            class_uri
            for property_uri in object_properties
            for edge in getattr(
                self,
                "_plan_object_property_endpoints",
                {},
            ).get(property_uri, set())
            for class_uri in edge
        }

        # Preserve an already formal key constraint verbatim after verifying
        # that its class/key pair is one of the current edge endpoints.
        explicit_constraints = list(re.finditer(
            r"\bconstrain\s+(?P<class>[A-Za-z_]\w*:"
            r"[A-Za-z_]\w*)\s+by\s+"
            r"(?P<key>[A-Za-z_]\w*:[A-Za-z_]\w*)\s*=\s*"
            rf"(?P<value>{literal})",
            text or "",
            re.IGNORECASE,
        ))
        if explicit_constraints:
            uri_by_qname = {
                qname: uri
                for uri, qname in qnames.items()
            }
            for match in explicit_constraints:
                class_uri = uri_by_qname.get(match.group("class"))
                key_uri = uri_by_qname.get(match.group("key"))
                if (
                    class_uri not in endpoint_classes
                    or key_uri not in inherited_keys(class_uri)
                ):
                    return None
                normalized.append(
                    f"constrain {match.group('class')} by "
                    f"{match.group('key')} = {match.group('value')}"
                )
            return normalized

        # Compact plans may render a value as ``条件: 42`` while listing
        # both endpoint keys in the data-property field.  Resolve that value
        # only when the accompanying natural question uniquely names one key
        # (or the edge has only one mentioned key).  Ambiguity fails closed.
        condition_fields = list(re.finditer(
            r"(?:字面量条件|条件|literal\s+conditions?|condition)"
            r"\s*[:：=]\s*(?P<value>[^;；.。]+)",
            text or "",
            re.IGNORECASE,
        ))
        if not condition_fields:
            return []
        if len(condition_fields) != 1:
            return None
        raw_value = condition_fields[0].group("value").strip()
        if raw_value.casefold() in {"无", "none", "null", "n/a"}:
            return []
        assigned = re.fullmatch(
            rf"(?P<key>(?:[A-Za-z_]\w*:)?[A-Za-z_]\w*)\s*=\s*"
            rf"(?P<literal>{literal})"
            r"(?:\s*[,，]\s*LIMIT\s+\d+)?",
            raw_value,
            re.IGNORECASE,
        )
        if assigned is not None:
            key_uri = self._resolve_plan_datatype_property(
                assigned.group("key")
            )
            keyed_classes = [
                class_uri
                for class_uri in endpoint_classes
                if key_uri in inherited_keys(class_uri)
            ]
            if key_uri is None or len(keyed_classes) != 1:
                return None
            class_uri = keyed_classes[0]
            class_qname = qnames.get(class_uri)
            key_qname = qnames.get(key_uri)
            if (
                not class_qname
                or not key_qname
                or class_qname.startswith("<")
                or key_qname.startswith("<")
            ):
                return None
            return [
                f"constrain {class_qname} by {key_qname} = "
                f"{assigned.group('literal')}"
            ]
        value_match = re.fullmatch(
            rf"(?P<literal>{literal})"
            r"(?:\s*[,，]\s*LIMIT\s+\d+)?",
            raw_value,
            re.IGNORECASE,
        )
        if value_match is None:
            return None
        raw_value = value_match.group("literal")

        # A bare value on a root relationship normally constrains its known
        # input endpoint, not the entity being returned.  Output identity
        # fields may legitimately be listed for projection, so their mere
        # presence in ``数据属性`` is not evidence that the value belongs
        # to them.  Prefer the sole non-output endpoint's unique OWL key.  An
        # authored display may override this only by naming the output key
        # immediately around the literal; every structural ambiguity fails
        # closed.
        output_classes = self._ordered_explicit_output_classes(text)
        if (
            len(endpoint_classes) == 2
            and len(output_classes) == 1
            and output_classes[0] in endpoint_classes
        ):
            output_class = output_classes[0]
            input_class = next(iter(endpoint_classes - {output_class}))
            input_keys = inherited_keys(input_class)
            if len(input_keys) != 1:
                return None
            selected_class = input_class
            selected_key = next(iter(input_keys))

            def adjacent_key_score(key_uri: str) -> int:
                if not display_text:
                    return 0
                lowered = display_text.casefold()
                literal_text = raw_value.strip("\"'").casefold()
                value_positions = [
                    match.start()
                    for match in re.finditer(
                        re.escape(literal_text),
                        lowered,
                    )
                ]
                aliases = {
                    *getattr(
                        self,
                        "_plan_datatype_property_aliases",
                        {},
                    ).get(key_uri, set()),
                    *getattr(self, "_plan_labels", {}).get(key_uri, []),
                }
                distances = [
                    abs(value_position - (match.start() + len(alias)))
                    for alias in aliases
                    if alias
                    for match in re.finditer(
                        re.escape(alias.casefold()),
                        lowered,
                    )
                    for value_position in value_positions
                ]
                return 10_000 - min(distances, default=10_000)

            output_keys = inherited_keys(output_class)
            if len(output_keys) == 1:
                output_key = next(iter(output_keys))
                input_score = adjacent_key_score(selected_key)
                output_score = adjacent_key_score(output_key)
                # Distance <= 24 characters is a local key/value phrase, not
                # a later request to project that key as an answer column.
                if output_score >= 9_976 and output_score > input_score:
                    selected_class = output_class
                    selected_key = output_key
            class_qname = qnames.get(selected_class)
            key_qname = qnames.get(selected_key)
            if (
                not class_qname
                or not key_qname
                or class_qname.startswith("<")
                or key_qname.startswith("<")
            ):
                return None
            return [
                f"constrain {class_qname} by {key_qname} = {raw_value}"
            ]

        mentioned_datatypes = self._datatype_properties_mentioned_in_plan_line(
            self._mask_quoted_plan_literals(text)
        )
        candidates: list[tuple[str, str]] = []
        for class_uri in endpoint_classes:
            for key_uri in inherited_keys(class_uri):
                if key_uri in mentioned_datatypes:
                    candidates.append((class_uri, key_uri))
        if not candidates:
            return None

        context = display_text or text

        def alias_score(class_uri: str, key_uri: str) -> int:
            aliases = {
                *getattr(
                    self,
                    "_plan_datatype_property_aliases",
                    {},
                ).get(key_uri, set()),
                *getattr(self, "_plan_labels", {}).get(key_uri, []),
            }
            lowered = context.casefold()
            literal_text = raw_value.strip("\"'").casefold()
            value_positions = [
                match.start()
                for match in re.finditer(
                    re.escape(literal_text),
                    lowered,
                )
            ]
            alias_positions = [
                (match.start(), len(alias))
                for alias in aliases
                if alias
                for match in re.finditer(
                    re.escape(alias.casefold()),
                    lowered,
                )
            ]
            if alias_positions:
                distance = min(
                    abs(value_position - (alias_position + alias_length))
                    for alias_position, alias_length in alias_positions
                    for value_position in (value_positions or [alias_position])
                )
                # A key label immediately adjacent to the condition value is
                # stronger evidence than another requested output key later
                # in the same display sentence.
                return 10_000 - min(distance, 9_000)
            class_aliases = getattr(
                self,
                "_plan_class_aliases",
                {},
            ).get(class_uri, set())
            class_named = any(
                alias and alias.casefold() in lowered
                for alias in class_aliases
            )
            identity_named = bool(re.search(
                r"\b(?:id|identifier|code)\b|编号|标识符|代码",
                context,
                re.IGNORECASE,
            ))
            return 1 if class_named and identity_named else 0

        scored = [
            (alias_score(class_uri, key_uri), class_uri, key_uri)
            for class_uri, key_uri in candidates
        ]
        best = max(score for score, _class, _key in scored)
        winners = [
            (class_uri, key_uri)
            for score, class_uri, key_uri in scored
            if score == best
        ]
        if len(winners) != 1 or (best == 0 and len(candidates) != 1):
            return None
        class_uri, key_uri = winners[0]
        class_qname = qnames.get(class_uri)
        key_qname = qnames.get(key_uri)
        if (
            not class_qname
            or not key_qname
            or class_qname.startswith("<")
            or key_qname.startswith("<")
        ):
            return None
        return [
            f"constrain {class_qname} by {key_qname} = {raw_value}"
        ]

    def _normalize_root_identity_conditions(
        self,
        subqueries: list[dict],
        root_question: str,
    ) -> list[dict]:
        """Bind a root ID/code literal to the unique OWL edge endpoint key.

        A compact model plan may say only ``condition: 3``.  The user's own
        question, rather than the model-authored display, is the authority for
        deciding which relationship endpoint that identifier names.  Only an
        explicit ID/code phrase and a unique OWL-key normalisation are
        accepted; ordinary thresholds and enum conditions are untouched.
        """
        if not subqueries or not root_question:
            return subqueries
        items = [dict(item) for item in subqueries]
        literal = (
            r'(?P<literal>"(?:\\.|[^"\\])*"|'
            r"'(?:\\.|[^'\\])*'|"
            r"[-+]?\d+(?:\.\d+)?)"
        )
        for item in items:
            if item.get("dependencies"):
                continue
            text = str(item.get("question", "") or "")
            if re.search(r"\bconstrain\s+\S+\s+by\s+\S+\s*=", text, re.IGNORECASE):
                continue
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            if not properties:
                continue
            condition = re.search(
                r"(?:字面量条件|条件|literal\s+conditions?|condition)"
                r"\s*[:：=]\s*(?P<value>[^;；.。]+)",
                text,
                re.IGNORECASE,
            )
            if condition is None:
                continue
            raw_value = condition.group("value").strip()
            assigned = re.fullmatch(
                r"(?:[A-Za-z_]\w*:)?[A-Za-z_]\w*\s*=\s*"
                + literal
                + r"(?:\s*[,，]\s*LIMIT\s+\d+)?",
                raw_value,
                re.IGNORECASE,
            )
            bare = re.fullmatch(
                literal + r"(?:\s*[,，]\s*LIMIT\s+\d+)?",
                raw_value,
                re.IGNORECASE,
            )
            value_match = assigned or bare
            if value_match is None:
                continue
            value = value_match.group("literal")
            plain_value = value.strip("\"'")
            identity_phrase = re.search(
                r"(?:\b(?:id|identifier|code)\b|编号|标识符|代码)"
                r"\s*(?:为|是|=|:|：|#)?\s*"
                + re.escape(plain_value)
                + r"(?![\w.-])",
                root_question,
                re.IGNORECASE,
            )
            if identity_phrase is None:
                continue
            constraints = self._normalize_unique_endpoint_filters(
                text,
                properties,
                root_question,
            )
            if constraints is None or len(constraints) != 1:
                continue
            replacement = constraints[0]
            rewritten = (
                text[:condition.start()]
                + replacement
                + text[condition.end():]
            )
            limit = self._plan_limit_modifier(text, root_question)
            if limit is None:
                continue
            if limit and not re.search(
                rf"\b{re.escape(limit)}\b",
                rewritten,
                re.IGNORECASE,
            ):
                rewritten = rewritten.rstrip(" .。!?！？;；") + f"; {limit}."
            item["question"] = rewritten
            print("🧬 本体条件契约：已将根步骤 ID/code 绑定到唯一端点 key")
        return items

    def _order_parallel_datatype_leaves(
        self,
        subqueries: list[dict],
        root_question: str,
    ) -> list[dict]:
        """Order independent attribute leaves by their request appearance.

        A deterministic source split can extract an attribute from an earlier
        relationship node even though another already-authored sibling should
        appear first in the result contract.  Reorder only unconsumed,
        data-only siblings sharing the same single parent, and only when every
        sibling's non-key properties have an unambiguous lexical occurrence in
        the user's current question.  Otherwise retain the authored order.
        """
        if not root_question or len(subqueries) < 2:
            return subqueries
        items = [dict(item) for item in subqueries]
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(
                    int(item.get("id", 0))
                )

        groups: dict[int, list[int]] = {}
        for index, item in enumerate(items):
            dependencies = [
                int(value) for value in item.get("dependencies", [])
            ]
            item_id = int(item.get("id", index + 1))
            text = str(item.get("question", "") or "")
            if (
                len(dependencies) != 1
                or consumers.get(item_id)
                or self._object_properties_mentioned_in_plan_line(text)
                or not self._datatype_properties_mentioned_in_plan_line(text)
            ):
                continue
            groups.setdefault(dependencies[0], []).append(index)

        lowered = root_question.casefold()

        def requested_position(item: dict) -> int | None:
            properties = self._datatype_properties_mentioned_in_plan_line(
                str(item.get("question", "") or "")
            )
            payload = properties - getattr(self, "_plan_key_properties", set())
            properties = payload or properties
            positions: list[int] = []
            for property_uri in properties:
                aliases = {
                    *getattr(
                        self,
                        "_plan_datatype_property_aliases",
                        {},
                    ).get(property_uri, set()),
                    *getattr(self, "_plan_labels", {}).get(property_uri, []),
                }
                matches = [
                    lowered.find(alias.casefold())
                    for alias in aliases
                    if alias and lowered.find(alias.casefold()) >= 0
                ]
                if matches:
                    positions.append(min(matches))
            return min(positions) if positions else None

        changed = False
        reordered_item_ids: set[int] = set()
        for indexes in groups.values():
            if len(indexes) < 2:
                continue
            positions = [requested_position(items[index]) for index in indexes]
            if any(position is None for position in positions):
                continue
            ordered = [
                index
                for _position, index in sorted(
                    zip(positions, indexes),
                    key=lambda pair: (pair[0], pair[1]),
                )
            ]
            if ordered == indexes:
                continue
            values = [items[index] for index in ordered]
            reordered_item_ids.update(
                int(value.get("id", index + 1))
                for index, value in zip(indexes, values)
            )
            for target_index, value in zip(indexes, values):
                items[target_index] = value
            changed = True

        if not changed:
            return subqueries
        id_map = {
            int(item.get("id", index)): index
            for index, item in enumerate(items, start=1)
        }
        return [
            {
                **item,
                "id": index,
                "question": self._remap_plan_step_references(
                    (
                        str(item.get("question", "") or "").rstrip(" ;")
                        + (
                            " " + self._DISPLAY_LINEAGE_INVALIDATED
                            if int(item.get("id", index)) in reordered_item_ids
                            and self._DISPLAY_LINEAGE_INVALIDATED
                            not in str(item.get("question", "") or "")
                            else ""
                        )
                    ),
                    id_map,
                ),
                "display_question": (
                    ""
                    if int(item.get("id", index)) in reordered_item_ids
                    else self._remap_plan_step_references(
                        str(item.get("display_question", "") or ""),
                        id_map,
                    )
                ),
                "dependencies": [
                    id_map[int(value)]
                    for value in item.get("dependencies", [])
                    if int(value) in id_map
                ],
            }
            for index, item in enumerate(items, start=1)
        ]

    def _rewrite_unique_dependent_inverse_enrichments(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Use the uniquely executable inverse edge for a payload shard.

        An ontology may present a convenient forward relation while the
        active relational mapping materialises only its ``owl:inverseOf``
        direction.  For a dependent enrichment, the upstream identity already
        fixes one endpoint.  When exactly one inverse edge and one relational
        source cover that edge plus every property of the newly returned
        endpoint, rebuild the atom in the mapped direction.  Independent
        literals fail closed; no table, row, question id or answer is read.
        """
        if not subqueries:
            return subqueries
        items = [dict(item) for item in subqueries]
        by_id = {
            int(item.get("id", index)): item
            for index, item in enumerate(items, start=1)
        }
        qnames = getattr(self, "_plan_qname_by_uri", {})
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        engines = getattr(self, "_plan_source_engines", {})
        changed = False

        for item in items:
            dependencies = [
                int(value) for value in item.get("dependencies", [])
            ]
            if len(dependencies) != 1:
                continue
            upstream = by_id.get(dependencies[0])
            if upstream is None:
                continue
            text = str(item.get("question", "") or "")
            formal = self._mask_quoted_plan_literals(text)
            properties = self._object_properties_mentioned_in_plan_line(formal)
            if len(properties) != 1:
                continue
            property_uri = next(iter(properties))
            property_edges = endpoints.get(property_uri, set())
            if len(property_edges) != 1:
                continue
            source_class, target_class = next(iter(property_edges))
            upstream_outputs = set(self._ordered_explicit_output_classes(
                str(upstream.get("question", "") or "")
            ))
            current_outputs = set(self._ordered_explicit_output_classes(text))
            new_outputs = current_outputs - upstream_outputs
            if len(new_outputs) != 1:
                continue
            output_class = next(iter(new_outputs))
            if (
                output_class not in {source_class, target_class}
                or not (upstream_outputs & {source_class, target_class})
            ):
                continue

            # A dependent atom must not acquire or discard an independent
            # value while being reversed.  Step references are metadata, not
            # literals, so mask them before this conservative check.
            without_refs = re.sub(
                r"<<SUBQUERY_\d+>>|\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"第\s*\d+\s*步",
                " ",
                formal,
                flags=re.IGNORECASE,
            )
            if (
                self._quoted_values(without_refs)
                or re.search(
                    r"(?:[<>]=?|=)\s*[-+]?\d|"
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                    without_refs,
                )
            ):
                continue

            datatypes = self._datatype_properties_mentioned_in_plan_line(formal)
            output_datatypes = {
                datatype_uri
                for datatype_uri in datatypes
                if self._datatype_property_accepts_class(
                    datatype_uri,
                    output_class,
                )
            }
            if not output_datatypes:
                continue
            current_sources = self._object_traversal_sources(property_uri)
            if current_sources and all(
                current_sources & self._datatype_projection_sources(value)
                for value in output_datatypes
            ) and set.intersection(
                current_sources,
                *(self._datatype_projection_sources(value)
                  for value in output_datatypes),
            ):
                continue

            candidates: list[tuple[str, str, str, str]] = []
            for inverse_uri in getattr(
                self,
                "_plan_object_property_inverses",
                {},
            ).get(property_uri, set()):
                inverse_edges = endpoints.get(inverse_uri, set())
                if len(inverse_edges) != 1:
                    continue
                inverse_source, inverse_target = next(iter(inverse_edges))
                if (inverse_source, inverse_target) != (
                    target_class,
                    source_class,
                ):
                    continue
                sources = set(
                    getattr(self, "_plan_property_sources", {}).get(
                        inverse_uri,
                        set(),
                    )
                )
                sources &= set.intersection(*(
                    self._datatype_projection_sources(value)
                    for value in output_datatypes
                ))
                sources = {
                    source
                    for source in sources
                    if engines.get(source) != "neo4j"
                }
                for source in sources:
                    candidates.append((
                        inverse_uri,
                        inverse_source,
                        inverse_target,
                        source,
                    ))
            if len(candidates) != 1:
                continue
            inverse_uri, inverse_source, inverse_target, source_key = candidates[0]
            for key_uri in getattr(
                self,
                "_plan_class_key_properties",
                {},
            ).get(output_class, set()):
                if source_key in getattr(
                    self,
                    "_plan_datatype_property_sources",
                    {},
                ).get(key_uri, set()):
                    output_datatypes.add(key_uri)
            rendered = [
                qnames.get(output_class),
                qnames.get(next(iter(
                    upstream_outputs & {inverse_source, inverse_target}
                ))),
                qnames.get(inverse_source),
                qnames.get(inverse_uri),
                qnames.get(inverse_target),
            ]
            datatype_qnames = [
                qnames.get(value)
                for value in sorted(
                    output_datatypes,
                    key=lambda value: (
                        value not in getattr(self, "_plan_key_properties", set()),
                        self._local_name(value),
                    ),
                )
            ]
            if any(
                not value or str(value).startswith("<")
                for value in rendered + datatype_qnames
            ):
                continue
            item["question"] = (
                f"Return {rendered[0]}, {rendered[1]}; physical source: "
                f"{source_key}; traverse {rendered[2]} -> {rendered[3]} -> "
                f"{rendered[4]}; project data properties "
                f"{', '.join(str(value) for value in datatype_qnames)} of "
                f"{rendered[0]}; constrain the {rendered[1]} identity with "
                "the declared upstream dependency. "
                + self._DISPLAY_LINEAGE_INVALIDATED
            )
            item["display_question"] = ""
            changed = True
        return items if changed else subqueries

    def _partition_dependent_relational_branches(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Split one dependent mixed-source node into relational siblings.

        The upstream identity may anchor two independent object edges whose
        payloads live in different R2RML shards.  Split only when every edge
        (considering its OWL inverse) has exactly one relational owner and
        every non-key payload property belongs to exactly one resulting
        branch.  Nodes with consumers, aggregates, or independent conditions
        remain untouched.
        """
        if len(subqueries) < 2:
            return subqueries
        items = [dict(item) for item in subqueries]
        by_id = {
            int(item.get("id", index)): item
            for index, item in enumerate(items, start=1)
        }
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(
                    int(item.get("id", 0))
                )
        qnames = getattr(self, "_plan_qname_by_uri", {})
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        engines = getattr(self, "_plan_source_engines", {})
        replacements: dict[int, list[dict]] = {}

        for index, item in enumerate(items, start=1):
            item_id = int(item.get("id", index))
            dependencies = [int(value) for value in item.get("dependencies", [])]
            if len(dependencies) != 1 or consumers.get(item_id):
                continue
            upstream = by_id.get(dependencies[0])
            if upstream is None:
                continue
            text = str(item.get("question", "") or "")
            if self._count_aggregation_fields(text) is not None:
                continue
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            if len(properties) < 2:
                continue
            without_refs = re.sub(
                r"<<SUBQUERY_\d+>>|\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"第\s*\d+\s*步",
                " ",
                self._mask_quoted_plan_literals(text),
                flags=re.IGNORECASE,
            )
            if (
                self._quoted_values(text)
                or re.search(
                    r"(?:条件|condition)\s*[:：]\s*(?!无\b|none\b)\S|"
                    r"\b(?:FILTER|HAVING)\b|"
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                    without_refs,
                    re.IGNORECASE,
                )
            ):
                continue
            upstream_outputs = set(self._ordered_explicit_output_classes(
                str(upstream.get("question", "") or "")
            ))
            branch_specs: list[dict] = []
            valid = True
            for property_uri in sorted(properties):
                edge_values = endpoints.get(property_uri, set())
                if len(edge_values) != 1:
                    valid = False
                    break
                original_edge = next(iter(edge_values))
                shared = upstream_outputs & set(original_edge)
                if len(shared) != 1:
                    valid = False
                    break
                upstream_class = next(iter(shared))
                new_class = next(iter(set(original_edge) - {upstream_class}))
                related = {
                    property_uri,
                    *getattr(
                        self,
                        "_plan_object_property_inverses",
                        {},
                    ).get(property_uri, set()),
                }
                candidates: set[tuple[str, str, str, str]] = set()
                for candidate_property in related:
                    candidate_edges = endpoints.get(candidate_property, set())
                    if len(candidate_edges) != 1:
                        continue
                    source_class, target_class = next(iter(candidate_edges))
                    if {source_class, target_class} != {
                        upstream_class,
                        new_class,
                    }:
                        continue
                    for source in getattr(
                        self,
                        "_plan_property_sources",
                        {},
                    ).get(candidate_property, set()):
                        if engines.get(source) == "neo4j":
                            continue
                        candidates.add((
                            source,
                            candidate_property,
                            source_class,
                            target_class,
                        ))
                if len(candidates) != 1:
                    valid = False
                    break
                source, candidate_property, source_class, target_class = next(
                    iter(candidates)
                )
                branch_specs.append({
                    "source": source,
                    "property": candidate_property,
                    "source_class": source_class,
                    "target_class": target_class,
                    "upstream_class": upstream_class,
                    "new_class": new_class,
                    "datatypes": set(),
                })
            if not valid:
                continue

            datatypes = self._datatype_properties_mentioned_in_plan_line(text)
            payload = datatypes - getattr(self, "_plan_key_properties", set())
            for datatype_uri in payload:
                owners = [
                    spec
                    for spec in branch_specs
                    if spec["source"] in self._datatype_projection_sources(
                        datatype_uri
                    )
                    and any(
                        self._datatype_property_accepts_class(
                            datatype_uri,
                            class_uri,
                        )
                        for class_uri in {
                            spec["upstream_class"],
                            spec["new_class"],
                        }
                    )
                ]
                if len(owners) != 1:
                    valid = False
                    break
                owners[0]["datatypes"].add(datatype_uri)
            if not valid or not all(spec["datatypes"] for spec in branch_specs):
                continue

            rendered_branches: list[dict] = []
            for spec in branch_specs:
                for class_uri in {
                    spec["upstream_class"],
                    spec["new_class"],
                }:
                    for key_uri in self._inherited_plan_key_properties(class_uri):
                        if spec["source"] in getattr(
                            self,
                            "_plan_datatype_property_sources",
                            {},
                        ).get(key_uri, set()):
                            spec["datatypes"].add(key_uri)
                values = [
                    qnames.get(spec["new_class"]),
                    qnames.get(spec["upstream_class"]),
                    qnames.get(spec["source_class"]),
                    qnames.get(spec["property"]),
                    qnames.get(spec["target_class"]),
                ]
                datatype_qnames = [
                    qnames.get(value)
                    for value in sorted(
                        spec["datatypes"],
                        key=lambda value: (
                            value not in getattr(
                                self,
                                "_plan_key_properties",
                                set(),
                            ),
                            self._local_name(value),
                        ),
                    )
                ]
                if any(
                    not value or str(value).startswith("<")
                    for value in values + datatype_qnames
                ):
                    valid = False
                    break
                rendered_branches.append({
                    "id": item_id,
                    "question": (
                        f"Return {values[0]}, {values[1]}; physical source: "
                        f"{spec['source']}; traverse {values[2]} -> {values[3]} "
                        f"-> {values[4]}; project data properties "
                        f"{', '.join(str(value) for value in datatype_qnames)}; "
                        f"constrain the {values[1]} identity with the declared "
                        "upstream dependency. "
                        + self._DISPLAY_LINEAGE_INVALIDATED
                    ),
                    "display_question": "",
                    "dependencies": dependencies,
                })
            if valid:
                replacements[item_id] = rendered_branches

        if not replacements:
            return subqueries
        expanded: list[tuple[int, dict]] = []
        for index, item in enumerate(items, start=1):
            old_id = int(item.get("id", index))
            branches = replacements.get(old_id)
            if branches is None:
                expanded.append((old_id, item))
            else:
                expanded.extend((old_id, branch) for branch in branches)
        first_new_id: dict[int, int] = {}
        for new_id, (old_id, _item) in enumerate(expanded, start=1):
            first_new_id.setdefault(old_id, new_id)
        print("🧬 物理源计划契约：已将依赖步骤中的跨库关系分支拆为并行原子查询")
        return [
            {
                **item,
                "id": new_id,
                "question": self._remap_plan_step_references(
                    str(item.get("question", "") or ""),
                    first_new_id,
                ),
                "dependencies": [
                    first_new_id[int(value)]
                    for value in item.get("dependencies", [])
                    if int(value) in first_new_id
                ],
            }
            for new_id, (_old_id, item) in enumerate(expanded, start=1)
        ]

    def _partition_complex_native_identity_payloads(
        self,
        subqueries: list[dict],
        root_question: str,
    ) -> list[dict]:
        """Separate a native identity path from relational payload branches.

        This handles only a structurally unique case: a root atom mixes at
        least two OWL edges or output classes, has one OWL-key equality, and a
        unique shortest native path from that constrained endpoint to the
        identity consumed downstream.  Requested attributes are then grouped
        by active R2RML ownership.  A branch on the opposite endpoint may use
        the uniquely mapped OWL inverse.  Every ambiguity leaves the candidate
        untouched so the ordinary contract can request a fresh plan.
        """
        if not subqueries:
            return subqueries
        items = [dict(item) for item in subqueries]
        qnames = getattr(self, "_plan_qname_by_uri", {})
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        engines = getattr(self, "_plan_source_engines", {})
        key_properties = getattr(self, "_plan_key_properties", set())
        consumers: dict[int, list[dict]] = {}
        for item in items:
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(item)
        generated: list[tuple[int, int, dict]] = []
        changed = False

        def class_keys(class_uri: str) -> set[str]:
            keys: set[str] = set()
            pending = [class_uri]
            visited: set[str] = set()
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                keys.update(getattr(
                    self,
                    "_plan_class_key_properties",
                    {},
                ).get(current, set()))
                pending.extend(getattr(
                    self,
                    "_plan_class_parents",
                    {},
                ).get(current, set()) - visited)
            return keys

        def property_position(text: str, property_uri: str) -> int:
            positions = [
                match.start()
                for alias in {
                    self._local_name(property_uri),
                    *getattr(
                        self,
                        "_plan_datatype_property_aliases",
                        {},
                    ).get(property_uri, set()),
                    *getattr(self, "_plan_labels", {}).get(property_uri, []),
                }
                if alias
                for match in re.finditer(
                    rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                    rf"{re.escape(alias)}(?![\w.-])",
                    text or "",
                    re.IGNORECASE,
                )
            ]
            return min(positions) if positions else len(text or "") + 10_000

        def shortest_paths(
            start: str,
            target: str,
            properties: set[str],
        ) -> list[list[str]]:
            adjacency: dict[str, list[tuple[str, str]]] = {}
            for property_uri in properties:
                values = endpoints.get(property_uri, set())
                if len(values) != 1:
                    continue
                source_class, target_class = next(iter(values))
                adjacency.setdefault(source_class, []).append((target_class, property_uri))
                adjacency.setdefault(target_class, []).append((source_class, property_uri))
            pending: list[tuple[str, list[str], set[str]]] = [
                (start, [], {start})
            ]
            found: list[list[str]] = []
            best: int | None = None
            while pending:
                current, path, visited = pending.pop(0)
                if best is not None and len(path) >= best:
                    continue
                for neighbor, property_uri in adjacency.get(current, []):
                    if neighbor in visited:
                        continue
                    next_path = path + [property_uri]
                    if neighbor == target:
                        if best is None:
                            best = len(next_path)
                        if len(next_path) == best:
                            found.append(next_path)
                        continue
                    pending.append((neighbor, next_path, visited | {neighbor}))
            return found

        def executable_edge(
            property_uri: str,
            answer_class: str,
            payload_class: str,
            datatype_uri: str,
        ) -> list[tuple[str, str]]:
            candidates: set[tuple[str, str]] = set()
            related = {property_uri} | set(getattr(
                self,
                "_plan_object_property_inverses",
                {},
            ).get(property_uri, set()))
            for candidate in related:
                values = endpoints.get(candidate, set())
                if len(values) != 1:
                    continue
                source_class, target_class = next(iter(values))
                if {source_class, target_class} != {
                    answer_class,
                    payload_class,
                }:
                    continue
                relational = {
                    source
                    for source in getattr(
                        self,
                        "_plan_property_sources",
                        {},
                    ).get(candidate, set())
                    if engines.get(source) != "neo4j"
                }
                relational &= self._datatype_projection_sources(datatype_uri)
                candidates.update((source, candidate) for source in relational)
            return sorted(candidates)

        for position, item in enumerate(items, start=1):
            if item.get("dependencies"):
                continue
            item_id = int(item.get("id", position))
            text = str(item.get("question", "") or "")
            formal = self._mask_quoted_plan_literals(text)
            properties = self._object_properties_mentioned_in_plan_line(formal)
            outputs = self._ordered_explicit_output_classes(text)
            datatypes = self._datatype_properties_mentioned_in_plan_line(formal)
            has_relational_payload = any(
                datatype_uri not in key_properties
                and any(
                    engines.get(source) != "neo4j"
                    for source in self._datatype_projection_sources(
                        datatype_uri
                    )
                )
                for datatype_uri in datatypes
            )
            if (
                len(properties) < 2
                and len(outputs) < 2
                and not (
                    consumers.get(item_id)
                    and has_relational_payload
                )
            ):
                continue
            constraints = self._normalize_unique_endpoint_filters(
                text,
                properties,
                str(item.get("display_question", "") or ""),
            )
            if constraints is None or len(constraints) != 1:
                continue
            constraint = re.fullmatch(
                r"constrain\s+(?P<class>\S+)\s+by\s+"
                r"(?P<key>\S+)\s*=\s*(?P<value>.+)",
                constraints[0],
                re.IGNORECASE,
            )
            if constraint is None:
                continue
            uri_by_qname = {value: key for key, value in qnames.items()}
            constrained_class = uri_by_qname.get(constraint.group("class"))
            constrained_key = uri_by_qname.get(constraint.group("key"))
            if constrained_class is None or constrained_key is None:
                continue
            path_classes = {
                class_uri
                for property_uri in properties
                for edge in endpoints.get(property_uri, set())
                for class_uri in edge
            }

            consumer_classes = {
                class_uri
                for consumer in consumers.get(item_id, [])
                for property_uri in self._object_properties_mentioned_in_plan_line(
                    self._mask_quoted_plan_literals(str(
                        consumer.get("question", "") or ""
                    ))
                )
                for edge in endpoints.get(property_uri, set())
                for class_uri in edge
            }
            candidates = (
                path_classes & consumer_classes - {constrained_class}
            )
            if len(candidates) == 1:
                answer_class = next(iter(candidates))
            elif len(outputs) == 1 and outputs[0] != constrained_class:
                answer_class = outputs[0]
            elif not consumers.get(item_id):
                datatypes = self._datatype_properties_mentioned_in_plan_line(formal)
                payload_classes = {
                    class_uri
                    for class_uri in path_classes - {constrained_class}
                    if any(
                        datatype_uri not in key_properties
                        and self._datatype_property_accepts_class(
                            datatype_uri,
                            class_uri,
                        )
                        for datatype_uri in datatypes
                    )
                }
                ranked: list[tuple[int, str]] = []
                for class_uri in payload_classes:
                    paths = shortest_paths(
                        constrained_class,
                        class_uri,
                        properties,
                    )
                    if paths:
                        ranked.append((len(paths[0]), class_uri))
                if not ranked:
                    continue
                distance = min(value for value, _class in ranked)
                nearest = [
                    class_uri
                    for value, class_uri in ranked
                    if value == distance
                ]
                if len(nearest) != 1:
                    continue
                answer_class = nearest[0]
            else:
                continue

            identity_paths = shortest_paths(
                constrained_class,
                answer_class,
                properties,
            )
            if len(identity_paths) != 1:
                continue
            identity_properties = identity_paths[0]
            native_sources = {
                source
                for source, direct in getattr(
                    self,
                    "_plan_native_direct_properties",
                    {},
                ).items()
                if all(value in direct for value in identity_properties)
            }
            if len(native_sources) != 1:
                continue
            native_source = next(iter(native_sources))
            answer_qname = qnames.get(answer_class)
            if not answer_qname or answer_qname.startswith("<"):
                continue

            explicitly_requested_datatypes = (
                self._display_return_datatype_properties(root_question)
                | self._display_return_datatype_properties(str(
                    item.get("display_question", "") or ""
                ))
            )
            branches: dict[str, dict[str, set[str]]] = {}
            unresolved = False
            for datatype_uri in datatypes:
                domains = {
                    class_uri
                    for class_uri in path_classes
                    if self._datatype_property_accepts_class(
                        datatype_uri,
                        class_uri,
                    )
                }
                if len(domains) != 1:
                    unresolved = True
                    break
                domain_class = next(iter(domains))
                if (
                    datatype_uri == constrained_key
                    and constrained_class not in outputs
                    and datatype_uri not in explicitly_requested_datatypes
                ):
                    continue
                if (
                    domain_class == constrained_class
                    and domain_class != answer_class
                    and datatype_uri not in key_properties
                ):
                    # This is an input-side qualifier, not answer payload.
                    # Rebuilding it without its literal would weaken the
                    # query, while guessing that literal is unsafe.
                    unresolved = True
                    break
                if domain_class == answer_class:
                    if datatype_uri in key_properties:
                        # The answer key is a bridge field.  Attach it after a
                        # payload branch has proved its relational source.
                        continue
                    sources = {
                        source
                        for source in self._datatype_projection_sources(
                            datatype_uri
                        )
                        if engines.get(source) != "neo4j"
                    }
                    if len(sources) != 1:
                        unresolved = True
                        break
                    source = next(iter(sources))
                    branches.setdefault(source, {
                        "datatypes": set(),
                        "properties": set(),
                        "classes": set(),
                    })["datatypes"].add(datatype_uri)
                    continue
                paths = shortest_paths(answer_class, domain_class, properties)
                if len(paths) != 1 or len(paths[0]) != 1:
                    unresolved = True
                    break
                edge_candidates = executable_edge(
                    paths[0][0],
                    answer_class,
                    domain_class,
                    datatype_uri,
                )
                if len(edge_candidates) != 1:
                    unresolved = True
                    break
                source, executable_property = edge_candidates[0]
                branch = branches.setdefault(source, {
                    "datatypes": set(),
                    "properties": set(),
                    "classes": set(),
                })
                branch["datatypes"].add(datatype_uri)
                branch["properties"].add(executable_property)
                branch["classes"].add(domain_class)
            if unresolved or not branches:
                continue

            # The answer key is projected where the relation store formally
            # exposes it.  Remote entity keys are added for the same reason.
            for source, branch in branches.items():
                for key_uri in class_keys(answer_class):
                    if source in getattr(
                        self,
                        "_plan_datatype_property_sources",
                        {},
                    ).get(key_uri, set()):
                        branch["datatypes"].add(key_uri)
                for class_uri in branch["classes"]:
                    for key_uri in class_keys(class_uri):
                        if source in getattr(
                            self,
                            "_plan_datatype_property_sources",
                            {},
                        ).get(key_uri, set()):
                            branch["datatypes"].add(key_uri)

            identity_paths_rendered: list[str] = []
            for property_uri in identity_properties:
                edge = endpoints.get(property_uri, set())
                if len(edge) != 1:
                    identity_paths_rendered = []
                    break
                source_class, target_class = next(iter(edge))
                rendered = [
                    qnames.get(source_class),
                    qnames.get(property_uri),
                    qnames.get(target_class),
                ]
                if any(
                    not value or str(value).startswith("<")
                    for value in rendered
                ):
                    identity_paths_rendered = []
                    break
                identity_paths_rendered.append(
                    " -> ".join(str(value) for value in rendered)
                )
            if not identity_paths_rendered:
                continue
            limit_modifier = self._plan_limit_modifier(
                text,
                str(item.get("display_question", "") or ""),
                root_question,
            )
            if limit_modifier is None:
                continue
            relation_question = (
                f"Return {answer_qname}; physical source: {native_source}; "
                + "; ".join(
                    f"traverse {value}" for value in identity_paths_rendered
                )
                + "; "
                + constraints[0]
            )
            if limit_modifier:
                relation_question += f"; {limit_modifier}"
            branch_items: list[tuple[int, dict]] = []
            for source, branch in branches.items():
                property_paths: list[str] = []
                output_classes = [answer_class]
                for property_uri in sorted(
                    branch["properties"],
                    key=lambda value: property_position(text, value),
                ):
                    edge = endpoints.get(property_uri, set())
                    if len(edge) != 1:
                        property_paths = []
                        break
                    source_class, target_class = next(iter(edge))
                    rendered = [
                        qnames.get(source_class),
                        qnames.get(property_uri),
                        qnames.get(target_class),
                    ]
                    if any(
                        not value or str(value).startswith("<")
                        for value in rendered
                    ):
                        property_paths = []
                        break
                    property_paths.append(
                        " -> ".join(str(value) for value in rendered)
                    )
                    remote_class = (
                        target_class
                        if source_class == answer_class
                        else source_class
                    )
                    if remote_class not in output_classes:
                        if source_class == answer_class:
                            output_classes.append(remote_class)
                        else:
                            output_classes.insert(0, remote_class)
                if branch["properties"] and not property_paths:
                    unresolved = True
                    break
                datatype_qnames = [
                    qnames.get(value)
                    for value in sorted(
                        branch["datatypes"],
                        key=lambda value: (
                            value not in key_properties,
                            property_position(text, value),
                            self._local_name(value),
                        ),
                    )
                ]
                output_qnames = [qnames.get(value) for value in output_classes]
                if any(
                    not value or str(value).startswith("<")
                    for value in datatype_qnames + output_qnames
                ):
                    unresolved = True
                    break
                question = (
                    f"Return {', '.join(str(value) for value in output_qnames)}; "
                    f"physical source: {source}; "
                )
                if property_paths:
                    question += "; ".join(
                        f"traverse {value}" for value in property_paths
                    ) + "; "
                question += (
                    "project data properties "
                    f"{', '.join(str(value) for value in datatype_qnames)}; "
                    f"constrain the {answer_qname} identity with the declared "
                    "upstream dependency. " + self._DISPLAY_LINEAGE_INVALIDATED
                )
                payload = branch["datatypes"] - key_properties
                order = min(
                    (property_position(root_question, value) for value in payload),
                    default=len(root_question or "") + 10_000,
                )
                if order >= len(root_question or "") + 10_000:
                    # The natural question may use a paraphrase absent from
                    # OWL labels.  The authored formal property order is then
                    # the only request-local deterministic ordering evidence.
                    order = min(
                        (property_position(text, value) for value in payload),
                        default=len(text) + 10_000,
                    )
                branch_items.append((order, {
                    "question": question,
                    "display_question": "",
                    "dependencies": [item_id],
                }))
            if unresolved:
                continue
            item["question"] = (
                relation_question + ". " + self._DISPLAY_LINEAGE_INVALIDATED
            )
            for order, branch_item in branch_items:
                generated.append((item_id, order, branch_item))
            changed = True

        if not changed:
            return subqueries
        next_id = len(items) + 1
        for _parent, _order, branch in sorted(
            generated,
            key=lambda value: (value[0], value[1]),
        ):
            branch["id"] = next_id
            next_id += 1
            items.append(branch)
        return items

    def _partition_root_cross_source_relation_paths(
        self,
        subqueries: list[dict],
        root_question: str = "",
    ) -> list[dict]:
        """Split one root mega-query at formally proven source boundaries.

        A planner occasionally compresses a whole federated relation path into
        one root node.  Retrying the model is not necessary when four pieces of
        request-local evidence are complete: every mentioned ObjectProperty has
        one OWL endpoint pair, those pairs form one simple path, one OWL-key
        literal anchors that path, and each edge/data property has a declared
        native/R2RML owner.  In that case the path can be materialised as a
        dependency chain whose boundary identity is the class shared by two
        consecutive edges.

        This rewrite is deliberately schema-only.  It never observes dataset
        names, question IDs, entity values (the literal is copied opaquely),
        table rows or expected answers.  Branching/ambiguous graphs and roots
        consumed by an existing node remain unchanged and fail through the
        ordinary contract validator.
        """
        if not subqueries or not getattr(self, "_plan_property_sources", {}):
            return subqueries

        items = [dict(item) for item in subqueries]
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(
                    int(item.get("id", 0))
                )
        qnames = getattr(self, "_plan_qname_by_uri", {})
        uri_by_qname = {value: key for key, value in qnames.items()}
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        priorities = getattr(self, "_plan_source_priorities", {})

        def property_position(text: str, property_uri: str) -> int:
            aliases = {
                self._local_name(property_uri),
                *getattr(
                    self,
                    "_plan_object_property_aliases",
                    {},
                ).get(property_uri, set()),
            }
            positions = [
                match.start()
                for alias in aliases
                if alias
                for match in re.finditer(
                    rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                    rf"{re.escape(alias)}(?![\w.-])",
                    text or "",
                    re.IGNORECASE,
                )
            ]
            return min(positions) if positions else len(text or "") + 10_000

        def source_key(value: str) -> tuple[int, str]:
            return int(priorities.get(value, 100)), str(value)

        def has_only_partitionable_clauses(value: str) -> bool:
            """Accept only the losslessly renderable root-plan grammar."""
            qname = r"[A-Za-z_]\w*:[A-Za-z_]\w*"
            qname_list = rf"{qname}(?:\s*,\s*{qname})*"
            edge = rf"{qname}\s*(?:->|\u2192)\s*{qname}\s*(?:->|\u2192)\s*{qname}"
            edge_list = rf"{edge}(?:\s*,\s*(?:then\s+)?{edge})*"
            quoted = r'(?:"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')'
            allowed = (
                re.compile(rf"(?:Return|\u8fd4\u56de\u7c7b\s*[:\uff1a])\s*{qname_list}", re.I),
                re.compile(rf"(?:traverse|\u8def\u5f84\s*[:\uff1a])\s*{edge_list}", re.I),
                re.compile(
                    rf"(?:project(?:\s+data\s+propert(?:y|ies))?|"
                    rf"\u6570\u636e\u5c5e\u6027\s*[:\uff1a])\s*{qname_list}",
                    re.I,
                ),
                re.compile(
                    rf"constrain\s+{qname}\s+by\s+{qname}\s*=\s*{quoted}",
                    re.I,
                ),
                re.compile(
                    rf"\u6761\u4ef6\s*[:\uff1a]\s*{qname}\s*=\s*{quoted}",
                    re.I,
                ),
            )
            clauses = [
                clause.strip().rstrip(".\u3002")
                for clause in re.split(r"[;\uff1b]", value or "")
                if clause.strip().replace(self._DISPLAY_LINEAGE_INVALIDATED, "").strip()
            ]
            clauses = [
                clause.replace(self._DISPLAY_LINEAGE_INVALIDATED, "").strip()
                for clause in clauses
            ]
            if not clauses:
                return False
            matched_kinds: list[int] = []
            for clause in clauses:
                matches = [
                    index
                    for index, pattern in enumerate(allowed)
                    if pattern.fullmatch(clause)
                ]
                if len(matches) != 1:
                    return False
                matched_kinds.append(matches[0])
            # Exactly one output, path and anchor equality are mandatory;
            # projection is optional, but duplicate formal sections are not.
            condition_count = matched_kinds.count(3) + matched_kinds.count(4)
            return (
                matched_kinds.count(0) == 1
                and matched_kinds.count(1) == 1
                and matched_kinds.count(2) <= 1
                and condition_count == 1
            )

        replacements: dict[int, list[dict]] = {}
        for position, item in enumerate(items, start=1):
            item_id = int(item.get("id", position))
            if item.get("dependencies") or consumers.get(item_id):
                continue
            text = str(item.get("question", "") or "")
            if not has_only_partitionable_clauses(text):
                continue
            formal = self._mask_quoted_plan_literals(text)
            properties = self._object_properties_mentioned_in_plan_line(formal)
            if len(properties) < 2 or self._properties_share_executable_source(
                properties
            ):
                continue
            if self._count_aggregation_fields(text) is not None or re.search(
                r"\b(?:LIMIT|TOP)\s+\d+\b",
                formal,
                re.IGNORECASE,
            ):
                continue

            edge_specs: list[dict] = []
            graph: dict[str, set[str]] = {}
            valid = True
            for property_uri in properties:
                edge = endpoints.get(property_uri, set())
                sources = self._object_traversal_sources(property_uri)
                if len(edge) != 1 or not sources:
                    valid = False
                    break
                source_class, target_class = next(iter(edge))
                if source_class == target_class:
                    valid = False
                    break
                edge_specs.append({
                    "property": property_uri,
                    "source": source_class,
                    "target": target_class,
                    "sources": set(sources),
                    "position": property_position(text, property_uri),
                })
                graph.setdefault(source_class, set()).add(target_class)
                graph.setdefault(target_class, set()).add(source_class)
            if not valid:
                continue
            # Only a connected, acyclic, non-branching relation graph admits a
            # unique scalar hand-off at every materialisation boundary.
            if (
                len(graph) != len(edge_specs) + 1
                or any(len(neighbors) > 2 for neighbors in graph.values())
            ):
                continue
            visited: set[str] = set()
            pending = [next(iter(graph))]
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                pending.extend(graph[current] - visited)
            if visited != set(graph):
                continue

            constraints = self._normalize_unique_endpoint_filters(
                text,
                properties,
                str(item.get("display_question", "") or ""),
            )
            if constraints is None or len(constraints) != 1:
                continue
            constraint = re.fullmatch(
                r"constrain\s+(?P<class>\S+)\s+by\s+"
                r"(?P<key>\S+)\s*=\s*(?P<value>.+)",
                constraints[0],
                re.IGNORECASE,
            )
            if constraint is None:
                continue
            anchor_class = uri_by_qname.get(constraint.group("class"))
            anchor_key = uri_by_qname.get(constraint.group("key"))
            if (
                anchor_class not in graph
                or anchor_key is None
                or not self._datatype_property_accepts_class(
                    anchor_key,
                    anchor_class,
                )
            ):
                continue
            # Do not discard an unrelated literal while partitioning.  The
            # normalized key equality must account for every literal in this
            # root atom.
            if set(self._quoted_values(text)) != set(
                self._quoted_values(constraints[0])
            ):
                continue

            # Find a property-order-stable walk through the line graph.  Every
            # consecutive pair must share exactly one OWL class; that class is
            # the dependency identity passed between the generated atoms.
            def ordered_walk(
                remaining: tuple[int, ...],
                current_class: str,
            ) -> list[int] | None:
                if not remaining:
                    return []
                candidates = sorted(
                    (
                        edge_index
                        for edge_index in remaining
                        if current_class
                        in {
                            edge_specs[edge_index]["source"],
                            edge_specs[edge_index]["target"],
                        }
                    ),
                    key=lambda edge_index: (
                        edge_specs[edge_index]["position"],
                        self._local_name(
                            edge_specs[edge_index]["property"]
                        ),
                    ),
                )
                for edge_index in candidates:
                    rest = tuple(
                        value for value in remaining if value != edge_index
                    )
                    if not rest:
                        return [edge_index]
                    current_edge_classes = {
                        edge_specs[edge_index]["source"],
                        edge_specs[edge_index]["target"],
                    }
                    next_classes = {
                        class_uri
                        for other_index in rest
                        for class_uri in current_edge_classes
                        if class_uri
                        in {
                            edge_specs[other_index]["source"],
                            edge_specs[other_index]["target"],
                        }
                    }
                    for next_class in sorted(
                        next_classes,
                        key=self._local_name,
                    ):
                        suffix = ordered_walk(rest, next_class)
                        if suffix is not None:
                            return [edge_index, *suffix]
                return None

            order = ordered_walk(tuple(range(len(edge_specs))), anchor_class)
            if order is None:
                continue
            ordered_edges = [edge_specs[index] for index in order]
            step_classes: list[tuple[str, str]] = []
            for edge_index, edge in enumerate(ordered_edges):
                edge_classes = {edge["source"], edge["target"]}
                input_class = (
                    anchor_class
                    if edge_index == 0
                    else next(iter(
                        edge_classes
                        & {
                            ordered_edges[edge_index - 1]["source"],
                            ordered_edges[edge_index - 1]["target"],
                        }
                    ))
                )
                if edge_index + 1 < len(ordered_edges):
                    output_candidates = edge_classes & {
                        ordered_edges[edge_index + 1]["source"],
                        ordered_edges[edge_index + 1]["target"],
                    }
                    if len(output_candidates) != 1:
                        valid = False
                        break
                    output_class = next(iter(output_candidates))
                else:
                    output_candidates = edge_classes - {input_class}
                    if len(output_candidates) != 1:
                        valid = False
                        break
                    output_class = next(iter(output_candidates))
                step_classes.append((input_class, output_class))
            if not valid:
                continue

            # ``Return`` order is the planner's explicit primary-answer
            # contract.  Starting from an internal anchor can otherwise turn
            # a requested dead-end entity into a mere traversal endpoint.  We
            # only materialise the chain when the first atom preserves that
            # primary output class exactly; ambiguous cases go back through
            # the normal bounded planner retry instead of narrowing answers.
            original_outputs = self._ordered_explicit_output_classes(text)
            if (
                not original_outputs
                or original_outputs[0] != step_classes[0][1]
            ):
                continue

            datatype_properties = list(
                self._datatype_properties_mentioned_in_plan_line(formal)
            )
            datatype_properties.sort(
                key=lambda value: property_position(text, value)
            )

            # Assign payload fields and their source jointly.  This avoids the
            # tempting but invalid shortcut "the field exists somewhere", and
            # also lets a shared identity field follow the earliest atom that
            # actually returns its OWL domain class.
            initial_sources = [set(edge["sources"]) for edge in ordered_edges]
            assignment: dict[str, int] = {}

            def assign_datatype(
                offset: int,
                allowed_sources: list[set[str]],
            ) -> tuple[dict[str, int], list[set[str]]] | None:
                if offset >= len(datatype_properties):
                    return dict(assignment), allowed_sources
                property_uri = datatype_properties[offset]
                property_sources = self._datatype_projection_sources(
                    property_uri
                )
                candidates: list[tuple[tuple, int, set[str]]] = []
                for step_index, (input_class, output_class) in enumerate(
                    step_classes
                ):
                    if property_uri == anchor_key and step_index != 0:
                        continue
                    compatible_output = self._datatype_property_accepts_class(
                        property_uri,
                        output_class,
                    )
                    compatible_input = self._datatype_property_accepts_class(
                        property_uri,
                        input_class,
                    )
                    if not (compatible_output or compatible_input):
                        continue
                    common = allowed_sources[step_index] & property_sources
                    if not common:
                        continue
                    rank = (
                        0 if property_uri == anchor_key else 1,
                        0 if compatible_output else 1,
                        step_index,
                        min(source_key(value) for value in common),
                    )
                    candidates.append((rank, step_index, common))
                for _rank, step_index, common in sorted(candidates):
                    assignment[property_uri] = step_index
                    narrowed = [set(value) for value in allowed_sources]
                    narrowed[step_index] = set(common)
                    resolved = assign_datatype(offset + 1, narrowed)
                    if resolved is not None:
                        return resolved
                    assignment.pop(property_uri, None)
                return None

            assigned = assign_datatype(0, initial_sources)
            if assigned is None:
                continue
            datatype_assignment, allowed_sources = assigned
            selected_sources = [
                sorted(values, key=source_key)[0]
                for values in allowed_sources
                if values
            ]
            if len(selected_sources) != len(ordered_edges):
                continue

            generated: list[dict] = []
            for step_index, edge in enumerate(ordered_edges):
                input_class, output_class = step_classes[step_index]
                secondary_class = next(iter(
                    {edge["source"], edge["target"]} - {output_class}
                ))
                rendered = [
                    qnames.get(output_class),
                    qnames.get(secondary_class),
                    qnames.get(edge["source"]),
                    qnames.get(edge["property"]),
                    qnames.get(edge["target"]),
                ]
                step_datatypes = [
                    property_uri
                    for property_uri in datatype_properties
                    if datatype_assignment.get(property_uri) == step_index
                ]
                datatype_qnames = [qnames.get(value) for value in step_datatypes]
                if any(
                    not value or str(value).startswith("<")
                    for value in rendered + datatype_qnames
                ):
                    valid = False
                    break
                formal_step = (
                    f"Return {rendered[0]}, {rendered[1]}; physical source: "
                    f"{selected_sources[step_index]}; traverse {rendered[2]} "
                    f"-> {rendered[3]} -> {rendered[4]}"
                )
                if datatype_qnames:
                    formal_step += (
                        "; project data properties "
                        + ", ".join(str(value) for value in datatype_qnames)
                    )
                if step_index == 0:
                    formal_step += "; " + constraints[0]
                else:
                    input_qname = qnames.get(input_class)
                    formal_step += (
                        f"; constrain the {input_qname} identity with the "
                        "declared upstream dependency"
                    )
                formal_step += ". " + self._DISPLAY_LINEAGE_INVALIDATED
                generated.append({
                    "question": formal_step,
                    "display_question": "",
                    "dependencies": [],
                })
            if not valid:
                continue
            replacements[item_id] = generated

        if not replacements:
            return subqueries

        expanded: list[tuple[int, int, dict]] = []
        for position, item in enumerate(items, start=1):
            old_id = int(item.get("id", position))
            generated = replacements.get(old_id)
            if generated is None:
                expanded.append((old_id, 0, item))
                continue
            expanded.extend(
                (old_id, chain_index, generated_item)
                for chain_index, generated_item in enumerate(generated)
            )
        positions = {
            (old_id, chain_index): new_id
            for new_id, (old_id, chain_index, _item) in enumerate(
                expanded,
                start=1,
            )
        }
        old_to_new = {
            old_id: max(
                new_id
                for (candidate_id, _chain_index), new_id in positions.items()
                if candidate_id == old_id
            )
            for old_id, _chain_index, _item in expanded
        }
        rewritten: list[dict] = []
        for new_id, (old_id, chain_index, item) in enumerate(expanded, start=1):
            if old_id in replacements and chain_index > 0:
                dependencies = [new_id - 1]
            else:
                dependencies = [
                    old_to_new[int(value)]
                    for value in item.get("dependencies", [])
                    if int(value) in old_to_new
                ]
            rewritten.append({
                **item,
                "id": new_id,
                "question": self._remap_plan_step_references(
                    str(item.get("question", "") or ""),
                    old_to_new,
                ),
                "dependencies": dependencies,
            })
        print(
            "🧬 物理源计划契约：已将跨源根关系路径按 "
            "OWL 共享身份拆成原子依赖链"
        )
        return rewritten

    def _datatype_property_is_explicit_condition(
        self,
        text: str,
        property_uri: str,
    ) -> bool:
        """Whether a data property is explicitly used as a scalar filter.

        Merely listing a QName in ``project data properties`` is not a filter.
        The same clause must bind it through a comparison/IN predicate and use
        ordinary condition syntax.  This distinction is what lets the planner
        accept a qualifier on the other endpoint of an edge without silently
        treating a foreign payload field as an answer attribute.
        """
        aliases = {
            self._local_name(property_uri),
            *getattr(
                self,
                "_plan_datatype_property_aliases",
                {},
            ).get(property_uri, set()),
        }
        for clause in re.split(r"[;；]", text or ""):
            condition_syntax = bool(re.search(
                r"(?:条件|筛选|过滤|where|filter|constraint|constrain)",
                clause,
                re.IGNORECASE,
            ))
            if not condition_syntax:
                continue
            for alias in aliases:
                if not alias:
                    continue
                token = (
                    rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                    rf"{re.escape(alias)}(?![\w.-])"
                )
                if re.search(
                    token
                    + r"\s*(?:=|!=|<>|<=|>=|<|>|\bIN\b|\bLIKE\b)",
                    clause,
                    re.IGNORECASE,
                ):
                    return True
        return False

    def _datatype_property_is_endpoint_condition(
        self,
        text: str,
        display_question: str,
        object_properties: set[str],
        property_uri: str,
    ) -> bool:
        """Accept either an explicit or uniquely normalised endpoint filter."""
        if self._datatype_property_is_explicit_condition(text, property_uri):
            return True
        normalized = self._normalize_unique_endpoint_filters(
            text,
            object_properties,
            display_question,
        )
        if not normalized:
            normalized_properties: set[str] = set()
        else:
            normalized_properties = (
                self._datatype_properties_mentioned_in_plan_line(
                    " ; ".join(normalized)
                )
            )
        if property_uri in normalized_properties:
            return True

        # Legacy plans can pair one endpoint attribute with an unlabeled
        # ``条件: "literal"`` clause.  Treat it as a filter only when OWL makes
        # that attribute the sole mentioned field applicable to either endpoint.
        condition_parts = re.split(
            r"(?:条件|筛选|过滤|where|filters?|constraints?)\s*[:\uff1a]",
            text or "",
            maxsplit=1,
            flags=re.IGNORECASE,
        )
        if len(condition_parts) != 2 or not (
            self._quoted_values(condition_parts[1])
            or re.search(r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])", condition_parts[1])
        ):
            return False
        endpoint_classes = {
            class_uri
            for object_uri in object_properties
            for edge in getattr(
                self,
                "_plan_object_property_endpoints",
                {},
            ).get(object_uri, set())
            for class_uri in edge
        }
        compatible = {
            datatype_uri
            for datatype_uri in self._datatype_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(condition_parts[0])
            )
            if any(
                self._datatype_property_accepts_class(
                    datatype_uri,
                    endpoint_class,
                )
                for endpoint_class in endpoint_classes
            )
        }
        return compatible == {property_uri}

    def _repair_descendant_owned_datatype_payloads(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Move a foreign payload field to its unique compatible descendant.

        Physical co-location is not semantic ownership: a graph node may carry
        a copied ``gene_symbol`` field even when the current answer is a
        microbiota.  For each non-key projected data property whose OWL domain
        is incompatible with the current output, locate the nearest unique DAG
        descendant that returns a compatible class.  Move the projection only
        when that descendant's complete predicate set and the data property
        share an executable source.  Otherwise leave the plan untouched so the
        explicit ``PLAN_DATATYPE_SCOPE`` validator fails closed.
        """
        if (
            not subqueries
            or not getattr(self, "_plan_source_engines", {})
        ):
            return subqueries
        items = [dict(item) for item in subqueries]
        by_id = {
            int(item.get("id", index)): item
            for index, item in enumerate(items, start=1)
        }
        children: dict[int, list[int]] = {}
        for item_id, item in by_id.items():
            for dependency in item.get("dependencies", []):
                children.setdefault(int(dependency), []).append(item_id)
        qnames = getattr(self, "_plan_qname_by_uri", {})
        key_properties = getattr(self, "_plan_key_properties", set())
        changed = False

        def descendants(origin_id: int) -> dict[int, int]:
            distances: dict[int, int] = {}
            pending = [(value, 1) for value in children.get(origin_id, [])]
            while pending:
                candidate, distance = pending.pop(0)
                if candidate in distances and distances[candidate] <= distance:
                    continue
                distances[candidate] = distance
                pending.extend(
                    (value, distance + 1)
                    for value in children.get(candidate, [])
                )
            return distances

        def remove_property(text: str, property_uri: str) -> str | None:
            aliases = {
                self._local_name(property_uri),
                *getattr(
                    self,
                    "_plan_datatype_property_aliases",
                    {},
                ).get(property_uri, set()),
            }
            token = re.compile(
                rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?(?:"
                + "|".join(
                    re.escape(alias)
                    for alias in sorted(aliases, key=len, reverse=True)
                    if alias
                )
                + r")(?![\w.-])",
                re.IGNORECASE,
            )
            projection_prefix = re.compile(
                r"^\s*(?:project(?:\s+data\s+propert(?:y|ies))?|"
                r"\u6570\u636e\u5c5e\u6027\s*[:\uff1a])\s*",
                re.IGNORECASE,
            )
            parts = re.split(r"([;\uff1b])", text or "")
            found_projection = False
            for index in range(0, len(parts), 2):
                clause = parts[index]
                if not token.search(clause):
                    continue
                prefix = projection_prefix.match(clause)
                if prefix is None:
                    # A filter, aggregate, ordering clause or explanatory use
                    # owns this property too.  Moving only its projection would
                    # alter semantics, so the whole repair must fail closed.
                    return None
                payload = clause[prefix.end():]
                payload = token.sub("", payload)
                payload = re.sub(r",\s*,", ", ", payload)
                payload = re.sub(r"^\s*,\s*|\s*,\s*$", "", payload)
                if self._datatype_properties_mentioned_in_plan_line(payload):
                    parts[index] = clause[:prefix.end()] + payload.strip()
                else:
                    parts[index] = ""
                    if index + 1 < len(parts):
                        parts[index + 1] = ""
                found_projection = True
            if not found_projection:
                return None
            updated = "".join(parts)
            updated = re.sub(r"[;\uff1b]\s*[;\uff1b]", "; ", updated)
            return re.sub(r"\s+", " ", updated).strip()

        def append_property(text: str, property_uri: str) -> str | None:
            qname = qnames.get(property_uri)
            if not qname or str(qname).startswith("<"):
                return None
            marker = self._DISPLAY_LINEAGE_INVALIDATED
            has_marker = marker in text
            base = text.replace(marker, "").strip().rstrip(" ;；.。")
            base += f"; project data properties {qname}."
            return base + (f" {marker}" if has_marker else "")

        def target_supports(item: dict, property_uri: str) -> bool:
            text = str(item.get("question", "") or "")
            formal = self._mask_quoted_plan_literals(text)
            properties = self._object_properties_mentioned_in_plan_line(formal)
            property_sources = self._datatype_projection_sources(property_uri)
            if not property_sources:
                return False
            source_sets = [
                self._object_sources_for_plan_step(
                    object_uri,
                    formal,
                    [int(value) for value in item.get("dependencies", [])],
                )
                for object_uri in properties
            ]
            common = (
                set.intersection(*source_sets, property_sources)
                if source_sets and all(source_sets)
                else set(property_sources)
            )
            if not common:
                return False
            mentioned_sources = {
                source
                for source in getattr(self, "_plan_source_engines", {})
                if re.search(
                    rf"(?<![\w.-]){re.escape(source)}(?![\w.-])",
                    formal,
                    re.IGNORECASE,
                )
            }
            return not mentioned_sources or bool(common & mentioned_sources)

        for item_id, item in by_id.items():
            text = str(item.get("question", "") or "")
            outputs = set(self._ordered_explicit_output_classes(text))
            object_properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            endpoint_classes = {
                class_uri
                for property_uri in object_properties
                for edge in getattr(
                    self,
                    "_plan_object_property_endpoints",
                    {},
                ).get(property_uri, set())
                for class_uri in edge
            }
            foreign = [
                property_uri
                for property_uri in self._datatype_properties_mentioned_in_plan_line(
                    self._mask_quoted_plan_literals(text)
                )
                if getattr(
                    self,
                    "_plan_datatype_property_domains",
                    {},
                ).get(property_uri)
                and not any(
                    self._datatype_property_accepts_class(
                        property_uri,
                        output_class,
                    )
                    for output_class in outputs
                )
                and not (
                    property_uri in key_properties
                    and any(
                        self._datatype_property_accepts_class(
                            property_uri,
                            endpoint_class,
                        )
                        for endpoint_class in endpoint_classes
                    )
                )
                and not (
                    self._datatype_property_is_endpoint_condition(
                        text,
                        str(item.get("display_question", "") or ""),
                        object_properties,
                        property_uri,
                    )
                    and any(
                        self._datatype_property_accepts_class(
                            property_uri,
                            endpoint_class,
                        )
                        for endpoint_class in endpoint_classes
                    )
                )
            ]
            if not foreign:
                continue
            distances = descendants(item_id)
            for property_uri in foreign:
                candidates = [
                    (distance, descendant_id)
                    for descendant_id, distance in distances.items()
                    if any(
                        self._datatype_property_accepts_class(
                            property_uri,
                            output_class,
                        )
                        for output_class in self._ordered_explicit_output_classes(
                            str(by_id[descendant_id].get("question", "") or "")
                        )
                    )
                    and target_supports(by_id[descendant_id], property_uri)
                ]
                if not candidates:
                    continue
                nearest_distance = min(value for value, _item_id in candidates)
                nearest = [
                    descendant_id
                    for distance, descendant_id in candidates
                    if distance == nearest_distance
                ]
                if len(nearest) != 1:
                    continue
                target = by_id[nearest[0]]
                target_text = str(target.get("question", "") or "")
                updated_source = remove_property(
                    str(item.get("question", "") or ""),
                    property_uri,
                )
                if updated_source is None:
                    continue
                if property_uri not in self._datatype_properties_mentioned_in_plan_line(
                    self._mask_quoted_plan_literals(target_text)
                ):
                    updated_target = append_property(target_text, property_uri)
                    if updated_target is None:
                        continue
                    target["question"] = updated_target
                item["question"] = updated_source
                changed = True
                print(
                    "🧬 数据属性范围契约：已将 "
                    f"{qnames.get(property_uri, self._local_name(property_uri))} "
                    "归位到唯一兼容的后代输出步骤"
                )
        return items if changed else subqueries

    def _trim_repeated_relation_attribute_steps(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Turn a repeated dependency path into same-identity enrichment.

        A planner may repeat the complete root relationship and its literal
        condition in a dependent node merely to request one additional field.
        The dependency already supplies the answer identity, so executing the
        edge again creates a redundant graph stage.  Trim only when both nodes
        have the same sole output class and exact ObjectProperty set, every
        child literal is already present upstream, and the child's genuinely
        new data properties belong to that output class.  Source selection is
        then proved by the same R2RML ownership contract used elsewhere.
        """
        if not subqueries:
            return subqueries
        items = [dict(item) for item in subqueries]
        by_id = {
            int(item.get("id", index)): item
            for index, item in enumerate(items, start=1)
        }

        def literals(text: str) -> set[str]:
            without_refs = re.sub(
                r"<<SUBQUERY_\d+>>|\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"第\s*\d+\s*步",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            values = {
                value.casefold()
                for value in self._quoted_values(without_refs)
            }
            values.update(
                match.group(0).casefold()
                for match in re.finditer(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                    self._mask_quoted_plan_literals(without_refs),
                )
            )
            return values

        changed = False
        qnames = getattr(self, "_plan_qname_by_uri", {})
        for item in items:
            dependencies = [
                int(value) for value in item.get("dependencies", [])
            ]
            if len(dependencies) != 1:
                continue
            upstream = by_id.get(dependencies[0])
            if upstream is None:
                continue
            upstream_text = str(upstream.get("question", "") or "")
            child_text = str(item.get("question", "") or "")
            upstream_outputs = self._ordered_explicit_output_classes(
                upstream_text
            )
            child_outputs = self._ordered_explicit_output_classes(child_text)
            if (
                len(upstream_outputs) != 1
                or child_outputs != upstream_outputs
            ):
                continue
            output_class = upstream_outputs[0]
            upstream_edges = self._object_properties_mentioned_in_plan_line(
                upstream_text
            )
            child_edges = self._object_properties_mentioned_in_plan_line(
                child_text
            )
            if not upstream_edges or child_edges != upstream_edges:
                continue
            child_literals = literals(child_text)
            if not child_literals.issubset(literals(upstream_text)):
                continue

            upstream_datatypes = (
                self._datatype_properties_mentioned_in_plan_line(upstream_text)
            )
            child_datatypes = (
                self._datatype_properties_mentioned_in_plan_line(child_text)
            )
            output_datatypes = {
                property_uri
                for property_uri in child_datatypes
                if self._datatype_property_accepts_class(
                    property_uri,
                    output_class,
                )
            }
            new_payload = {
                property_uri
                for property_uri in output_datatypes - upstream_datatypes
                if property_uri
                not in getattr(self, "_plan_key_properties", set())
            }
            if not new_payload:
                continue
            groups = self._choose_minimal_datatype_source_groups(
                output_datatypes
            )
            if groups is None or len(groups) != 1:
                continue
            source_key, projected = groups[0]
            output_qname = qnames.get(output_class)
            property_qnames = [
                qnames.get(property_uri)
                for property_uri in sorted(projected, key=self._local_name)
            ]
            if (
                not output_qname
                or output_qname.startswith("<")
                or any(
                    not value or str(value).startswith("<")
                    for value in property_qnames
                )
            ):
                continue
            item["question"] = (
                f"Return {output_qname}; physical source: {source_key}; "
                "project data properties "
                f"{', '.join(str(value) for value in property_qnames)} "
                f"of {output_qname}; constrain the {output_qname} identity "
                "with the declared upstream dependency."
            )
            changed = True
        return items if changed else subqueries

    def _split_cross_source_datatype_enrichments(
        self,
        subqueries: list[dict],
        root_question: str = "",
    ) -> list[dict]:
        """Split an impossible mixed-source attribute plan into safe atoms.

        A relationship lookup and attributes of its answer may be authored in
        one node even though no physical source covers every predicate.  R2RML
        proves which relational source owns each data property, OWL proves the
        unique relationship endpoints, and the already-repaired output QName
        proves the enriched entity.  Those three facts are sufficient to
        create one relationship atom plus parallel same-identity attribute
        atoms.  No table, row, entity value, question ID or benchmark answer is
        consulted.  Nodes with downstream consumers or unowned constraints
        remain unchanged.
        """

        if not subqueries:
            return subqueries
        consumers: dict[int, list[int]] = {}
        for item in subqueries:
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(
                    int(item.get("id", 0))
                )

        rewritten: list[dict] = []
        id_map: dict[int, int] = {}
        next_id = 1
        qnames = getattr(self, "_plan_qname_by_uri", {})

        def canonical_path(property_uri: str) -> str | None:
            endpoints = getattr(
                self,
                "_plan_object_property_endpoints",
                {},
            ).get(property_uri, set())
            if len(endpoints) != 1:
                return None
            source_class, target_class = next(iter(endpoints))
            values = [
                qnames.get(source_class),
                qnames.get(property_uri),
                qnames.get(target_class),
            ]
            if any(not value or str(value).startswith("<") for value in values):
                return None
            return " -> ".join(str(value) for value in values)

        for position, raw_item in enumerate(subqueries, start=1):
            item = dict(raw_item)
            old_id = int(item.get("id", position))
            dependencies = [
                id_map.get(int(value), int(value))
                for value in item.get("dependencies", [])
            ]
            text = str(item.get("question", "") or "")
            formal_text = self._mask_quoted_plan_literals(text)
            outputs = self._ordered_explicit_output_classes(text)
            object_properties = self._object_properties_mentioned_in_plan_line(
                formal_text
            )
            datatype_properties = (
                self._datatype_properties_mentioned_in_plan_line(formal_text)
            )
            output_class = outputs[0] if len(outputs) == 1 else None
            # Endpoint keys belong to the relationship atom: they constrain
            # its input or carry the output identity.  Only non-key payload
            # fields need a separate projection atom when the graph repeats a
            # relational attribute.
            non_key_properties = (
                datatype_properties
                - getattr(self, "_plan_key_properties", set())
            )
            if object_properties and output_class is not None:
                unknown_domains = {
                    property_uri
                    for property_uri in non_key_properties
                    if not getattr(
                        self,
                        "_plan_datatype_property_domains",
                        {},
                    ).get(property_uri, set())
                }
                enrichment_properties = {
                    property_uri
                    for property_uri in non_key_properties
                    if self._datatype_property_accepts_class(
                        property_uri,
                        output_class,
                    )
                }
                relation_bound_properties = (
                    non_key_properties
                    - enrichment_properties
                    - unknown_domains
                )
                # Rebuilding a relation atom while it also contains a
                # non-key condition on the other endpoint could discard that
                # filter.  Leave the whole candidate intact and let the
                # ordinary contract retry instead of weakening its semantics.
                unsafe_mixed_roles = bool(
                    enrichment_properties
                    and (relation_bound_properties or unknown_domains)
                )
            else:
                enrichment_properties = datatype_properties
                unsafe_mixed_roles = False
            datatype_groups = self._choose_minimal_datatype_source_groups(
                enrichment_properties
            )

            # A consumed enrichment may affect downstream cardinality.  Only
            # relationship atoms have an independently proven base identity
            # to which descendants can safely remain attached.
            if (
                len(outputs) != 1
                or unsafe_mixed_roles
                or not enrichment_properties
                or datatype_groups is None
                or (
                    not object_properties
                    and not dependencies
                )
                or (
                    not object_properties
                    and consumers.get(old_id)
                )
            ):
                item["id"] = next_id
                item["dependencies"] = dependencies
                rewritten.append(item)
                id_map[old_id] = next_id
                next_id += 1
                continue

            output_class = outputs[0]
            output_qname = qnames.get(output_class)
            if not output_qname or output_qname.startswith("<"):
                item["id"] = next_id
                item["dependencies"] = dependencies
                rewritten.append(item)
                id_map[old_id] = next_id
                next_id += 1
                continue

            object_sources = [
                self._object_sources_for_plan_step(
                    property_uri,
                    formal_text,
                    dependencies,
                )
                for property_uri in object_properties
            ]
            common_object_sources = (
                set.intersection(*object_sources)
                if object_sources and all(object_sources)
                else set()
            )
            common_all_sources = (
                common_object_sources
                & set.intersection(*(
                    set(
                        self._datatype_projection_sources(property_uri)
                    )
                    for property_uri in enrichment_properties
                ))
                if object_properties
                else set()
            )

            # One physical source already covers the complete node.
            if common_all_sources or (
                not object_properties and len(datatype_groups) == 1
            ):
                item["id"] = next_id
                item["dependencies"] = dependencies
                rewritten.append(item)
                id_map[old_id] = next_id
                next_id += 1
                continue

            if object_properties:
                paths = [
                    canonical_path(property_uri)
                    for property_uri in sorted(object_properties)
                ]
                if not common_object_sources or any(path is None for path in paths):
                    item["id"] = next_id
                    item["dependencies"] = dependencies
                    rewritten.append(item)
                    id_map[old_id] = next_id
                    next_id += 1
                    continue
                native_sources = [
                    source
                    for source in sorted(common_object_sources)
                    if all(
                        property_uri
                        in getattr(
                            self,
                            "_plan_native_direct_properties",
                            {},
                        ).get(source, set())
                        for property_uri in object_properties
                    )
                ]
                relation_source = (
                    native_sources[0]
                    if native_sources
                    else sorted(common_object_sources)[0]
                )
                # Attribute atoms receive only upstream identities.  A filter
                # remains on the relationship atom only after its variable is
                # grounded to the unique endpoint class and OWL key.
                constraints = self._normalize_unique_endpoint_filters(
                    text,
                    object_properties,
                    str(item.get("display_question", "") or ""),
                )
                if constraints is None:
                    return subqueries
                relation_question = (
                    f"Return {output_qname}; physical source: "
                    f"{relation_source}; "
                    + "; ".join(f"traverse {path}" for path in paths)
                )
                if constraints:
                    relation_question += "; " + "; ".join(constraints)
                limit_modifier = self._plan_limit_modifier(
                    text,
                    str(item.get("display_question", "") or ""),
                    root_question,
                )
                if limit_modifier is None:
                    return subqueries
                if limit_modifier:
                    relation_question += f"; {limit_modifier}"
                relation_question += (
                    ". " + self._DISPLAY_LINEAGE_INVALIDATED
                )
                base_id = next_id
                rewritten.append({
                    "id": base_id,
                    "question": relation_question,
                    "display_question": str(
                        item.get("display_question", "") or ""
                    ),
                    "dependencies": dependencies,
                })
                id_map[old_id] = base_id
                next_id += 1
                enrichment_dependencies = [base_id]
            else:
                enrichment_dependencies = dependencies
                id_map[old_id] = next_id

            for source_key, properties in datatype_groups:
                property_qnames = [
                    qnames.get(property_uri)
                    for property_uri in sorted(properties)
                ]
                if any(
                    not value or str(value).startswith("<")
                    for value in property_qnames
                ):
                    # The ownership proof is incomplete; retain the original
                    # atom instead of emitting a partial query.
                    return subqueries
                rewritten.append({
                    "id": next_id,
                    "question": (
                        f"Return {output_qname}; physical source: {source_key}; "
                        f"project data properties "
                        f"{', '.join(str(value) for value in property_qnames)} "
                        f"of {output_qname}; constrain the {output_qname} "
                        "identity with the declared upstream dependency. "
                        + self._DISPLAY_LINEAGE_INVALIDATED
                    ),
                    "display_question": "",
                    "dependencies": list(enrichment_dependencies),
                })
                next_id += 1

            print(
                "🧬 物理源计划契约：已将跨源对象边与"
                "数据属性拆成共享身份的原子子查询"
            )

        return self._order_parallel_datatype_leaves(
            rewritten,
            root_question,
        )

    def _merge_same_source_data_relation_siblings(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Merge same-parent relational payload and edge atoms by capability.

        A split root can leave ``A`` attributes in one relational leaf and an
        ``A -> B`` lookup in another, even when one R2RML source uniquely
        covers both.  They are one physical query regardless of an unrelated
        sibling between them.  Merge only data-only, unconsumed payload leaves
        with a uniquely source-covered direct relation sibling; ambiguity and
        independent conditions fail closed.
        """
        if len(subqueries) < 2:
            return subqueries
        items = [
            {
                **item,
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "") or ""),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        qnames = getattr(self, "_plan_qname_by_uri", {})
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        engines = getattr(self, "_plan_source_engines", {})
        changed = True
        merged_any = False

        while changed:
            changed = False
            by_id = {item["id"]: item for item in items}
            consumers: dict[int, list[int]] = {}
            for item in items:
                for dependency in item["dependencies"]:
                    consumers.setdefault(dependency, []).append(item["id"])

            for data_item in list(items):
                if (
                    len(data_item["dependencies"]) != 1
                    or consumers.get(data_item["id"])
                ):
                    continue
                data_text = data_item["question"]
                if self._object_properties_mentioned_in_plan_line(data_text):
                    continue
                data_properties = (
                    self._datatype_properties_mentioned_in_plan_line(data_text)
                )
                payload_properties = (
                    data_properties
                    - getattr(self, "_plan_key_properties", set())
                )
                if not payload_properties:
                    continue
                parent_id = data_item["dependencies"][0]
                parent = by_id.get(parent_id)
                if parent is None:
                    continue
                parent_outputs = set(self._ordered_explicit_output_classes(
                    parent["question"]
                ))
                data_outputs = set(self._ordered_explicit_output_classes(data_text))
                shared_outputs = parent_outputs & data_outputs
                if len(shared_outputs) != 1 or data_outputs - parent_outputs:
                    continue
                upstream_class = next(iter(shared_outputs))
                if any(
                    not self._datatype_property_accepts_class(
                        property_uri,
                        upstream_class,
                    )
                    for property_uri in data_properties
                ):
                    continue

                relation_siblings = [
                    item
                    for item in items
                    if item["id"] != data_item["id"]
                    and item["dependencies"] == [parent_id]
                    and self._object_properties_mentioned_in_plan_line(
                        item["question"]
                    )
                ]
                for relation_item in relation_siblings:
                    relation_text = relation_item["question"]
                    if re.search(
                        r"\b(?:COUNT|GROUP\s+BY|HAVING)\b|聚合|分组",
                        relation_text,
                        re.IGNORECASE,
                    ):
                        continue
                    without_refs = re.sub(
                        r"<<SUBQUERY_\d+>>|\b(?:step|subquery)\s*#?\s*\d+\b|"
                        r"第\s*\d+\s*步",
                        " ",
                        self._mask_quoted_plan_literals(relation_text),
                        flags=re.IGNORECASE,
                    )
                    if (
                        self._quoted_values(without_refs)
                        or re.search(
                            r"(?:[<>]=?|=)\s*[-+]?\d|"
                            r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                            without_refs,
                        )
                    ):
                        continue
                    relation_properties = (
                        self._object_properties_mentioned_in_plan_line(
                            relation_text
                        )
                    )
                    if len(relation_properties) != 1:
                        continue
                    property_uri = next(iter(relation_properties))
                    edge_values = endpoints.get(property_uri, set())
                    if len(edge_values) != 1:
                        continue
                    source_class, target_class = next(iter(edge_values))
                    if upstream_class not in {source_class, target_class}:
                        continue
                    new_class = (
                        target_class
                        if source_class == upstream_class
                        else source_class
                    )
                    relation_outputs = set(
                        self._ordered_explicit_output_classes(relation_text)
                    )
                    if new_class not in relation_outputs:
                        continue
                    relation_datatypes = (
                        self._datatype_properties_mentioned_in_plan_line(
                            relation_text
                        )
                    )
                    source_sets = [
                        {
                            source
                            for source in getattr(
                                self,
                                "_plan_property_sources",
                                {},
                            ).get(property_uri, set())
                            if engines.get(source) != "neo4j"
                        },
                        *(self._datatype_projection_sources(value)
                          for value in data_properties | relation_datatypes),
                    ]
                    if not source_sets or any(not values for values in source_sets):
                        continue
                    common_sources = set.intersection(*source_sets)
                    common_sources = {
                        source
                        for source in common_sources
                        if engines.get(source) != "neo4j"
                    }
                    if len(common_sources) != 1:
                        continue
                    source_key = next(iter(common_sources))

                    all_datatypes = data_properties | relation_datatypes
                    for class_uri in {upstream_class, new_class}:
                        for key_uri in getattr(
                            self,
                            "_plan_class_key_properties",
                            {},
                        ).get(class_uri, set()):
                            if source_key in getattr(
                                self,
                                "_plan_datatype_property_sources",
                                {},
                            ).get(key_uri, set()):
                                all_datatypes.add(key_uri)
                    rendered = [
                        qnames.get(upstream_class),
                        qnames.get(new_class),
                        qnames.get(source_class),
                        qnames.get(property_uri),
                        qnames.get(target_class),
                    ]
                    datatype_qnames = [
                        qnames.get(value)
                        for value in sorted(
                            all_datatypes,
                            key=lambda value: (
                                value not in getattr(
                                    self,
                                    "_plan_key_properties",
                                    set(),
                                ),
                                self._local_name(value),
                            ),
                        )
                    ]
                    if any(
                        not value or str(value).startswith("<")
                        for value in rendered + datatype_qnames
                    ):
                        continue
                    relation_item["question"] = (
                        f"Return {rendered[0]}, {rendered[1]}; physical source: "
                        f"{source_key}; traverse {rendered[2]} -> {rendered[3]} "
                        f"-> {rendered[4]}; project data properties "
                        f"{', '.join(str(value) for value in datatype_qnames)}; "
                        f"constrain the {rendered[0]} identity with the declared "
                        "upstream dependency. " + self._DISPLAY_LINEAGE_INVALIDATED
                    )
                    items.remove(data_item)
                    changed = True
                    merged_any = True
                    break
                if changed:
                    break

        if not merged_any:
            return subqueries
        id_map = {
            item["id"]: index
            for index, item in enumerate(items, start=1)
        }
        return [
            {
                **item,
                "id": index,
                "question": self._remap_plan_step_references(
                    item["question"],
                    id_map,
                ),
                "display_question": "",
                "dependencies": [
                    id_map[value]
                    for value in item["dependencies"]
                    if value in id_map
                ],
            }
            for index, item in enumerate(items, start=1)
        ]

    def _merge_same_source_identity_enrichment_children(
        self,
        subqueries: list[dict],
        root_question: str = "",
    ) -> list[dict]:
        """Fold a leaf attribute lookup into its same-source parent relation.

        LLM plans sometimes emit ``A -> B`` first and then add a leaf that
        fetches one more datatype property of the *same* ``B`` identity.  If
        OWL proves the shared output class/key and Mapping proves that the
        relation plus every requested payload property have exactly one
        relational owner, the two nodes are one physical query.  Keeping both
        creates a redundant intermediate result and makes the plan shape
        stochastic.

        This deliberately handles only unconsumed data-only leaves without
        literal filters or aggregation.  It never inspects entity values,
        benchmark IDs, rows, or expected answers.
        """
        if len(subqueries) < 2:
            return subqueries
        items = [
            {
                **item,
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "") or ""),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        qnames = getattr(self, "_plan_qname_by_uri", {})
        source_engines = getattr(self, "_plan_source_engines", {})
        key_properties = getattr(self, "_plan_key_properties", set())
        merged_any = False

        while True:
            by_id = {item["id"]: item for item in items}
            consumers: dict[int, list[int]] = {}
            for item in items:
                for dependency in item["dependencies"]:
                    consumers.setdefault(dependency, []).append(item["id"])

            merged = False
            for child in list(items):
                if (
                    len(child["dependencies"]) != 1
                    or consumers.get(child["id"])
                ):
                    continue
                child_text = child["question"]
                if (
                    self._object_properties_mentioned_in_plan_line(child_text)
                    or re.search(
                        r"\b(?:COUNT|GROUP\s+BY|HAVING)\b|聚合|分组",
                        child_text,
                        re.IGNORECASE,
                    )
                ):
                    continue
                # A quoted/numeric business value makes the leaf a real
                # filter, not a projection that can be folded away.  Remove
                # dependency references before checking numeric literals.
                without_refs = re.sub(
                    r"<<SUBQUERY_\d+>>|\b(?:step|subquery)\s*#?\s*\d+\b|"
                    r"第\s*\d+\s*步|\bQ\s*\d+\b",
                    " ",
                    self._mask_quoted_plan_literals(child_text),
                    flags=re.IGNORECASE,
                )
                if self._quoted_values(child_text) or re.search(
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                    without_refs,
                ):
                    continue

                parent = by_id.get(child["dependencies"][0])
                if parent is None:
                    continue
                parent_text = parent["question"]
                if re.search(
                    r"\b(?:COUNT|GROUP\s+BY|HAVING)\b|聚合|分组",
                    parent_text,
                    re.IGNORECASE,
                ):
                    continue
                parent_edges = self._object_properties_mentioned_in_plan_line(
                    self._mask_quoted_plan_literals(parent_text)
                )
                if not parent_edges:
                    continue
                parent_outputs = self._ordered_explicit_output_classes(
                    parent_text
                )
                child_outputs = self._ordered_explicit_output_classes(
                    child_text
                )
                if (
                    len(parent_outputs) != 1
                    or child_outputs != parent_outputs
                ):
                    continue
                output_class = parent_outputs[0]
                child_datatypes = (
                    self._datatype_properties_mentioned_in_plan_line(child_text)
                )
                class_keys = self._inherited_plan_key_properties(output_class)
                if not (child_datatypes & class_keys):
                    continue
                payload = {
                    property_uri
                    for property_uri in child_datatypes - key_properties
                    if self._datatype_property_accepts_class(
                        property_uri,
                        output_class,
                    )
                }
                root_text = str(root_question or "").casefold()
                class_aliases = {
                    self._local_name(output_class),
                    *getattr(self, "_plan_labels", {}).get(output_class, []),
                }
                root_mentions_output_class = any(
                    (
                        str(alias).casefold() in root_text
                        if re.search(r"[\u3400-\u9fff]", str(alias))
                        else bool(re.search(
                            rf"(?<![A-Za-z0-9]){re.escape(str(alias))}s?"
                            rf"(?![A-Za-z0-9])",
                            root_question or "",
                            re.IGNORECASE,
                        ))
                    )
                    for alias in class_aliases
                    if len(str(alias).strip()) >= 2
                )
                mapped_class_payloads = {
                    property_uri
                    for property_uri in getattr(
                        self,
                        "_plan_datatype_property_domains",
                        {},
                    )
                    if property_uri not in key_properties
                    and self._datatype_property_accepts_class(
                        property_uri,
                        output_class,
                    )
                    and self._datatype_projection_sources(property_uri)
                }
                requested_payload = all(
                    self._root_requests_same_class_payload(
                        property_uri,
                        root_question,
                    )
                    or (
                        root_mentions_output_class
                        and mapped_class_payloads == {property_uri}
                    )
                    for property_uri in payload
                )
                if (
                    not payload
                    or payload != child_datatypes - key_properties
                    or not requested_payload
                ):
                    continue

                source_sets = [
                    self._object_sources_for_plan_step(
                        property_uri,
                        parent_text,
                        parent["dependencies"],
                    )
                    for property_uri in parent_edges
                ] + [
                    self._datatype_projection_sources(property_uri)
                    for property_uri in payload
                ]
                if not source_sets or any(not values for values in source_sets):
                    continue
                common_sources = set.intersection(*map(set, source_sets))
                common_sources = {
                    source
                    for source in common_sources
                    if source_engines.get(source) != "neo4j"
                }
                mentioned_sources = {
                    source
                    for source in source_engines
                    if re.search(
                        rf"(?<![\w.-]){re.escape(source)}(?![\w.-])",
                        parent_text + " " + child_text,
                        re.IGNORECASE,
                    )
                }
                if mentioned_sources:
                    common_sources &= mentioned_sources
                if len(common_sources) != 1:
                    continue

                output_qname = qnames.get(output_class)
                payload_qnames = [
                    qnames.get(property_uri)
                    for property_uri in sorted(payload, key=self._local_name)
                ]
                if (
                    not output_qname
                    or str(output_qname).startswith("<")
                    or any(
                        not value or str(value).startswith("<")
                        for value in payload_qnames
                    )
                ):
                    continue
                parent["question"] = (
                    parent_text.rstrip(" .。!?！？;；")
                    + "; project data properties "
                    + ", ".join(str(value) for value in payload_qnames)
                    + f" of {output_qname}. "
                    + self._DISPLAY_LINEAGE_INVALIDATED
                )
                if not str(parent.get("display_question", "") or "").strip():
                    parent["display_question"] = str(
                        child.get("display_question", "") or ""
                    )
                items.remove(child)
                merged = True
                merged_any = True
                print(
                    "🧬 物理源计划契约：已合并同源同身份的叶子属性查询"
                )
                break
            if not merged:
                break

        if not merged_any:
            return subqueries
        id_map = {
            item["id"]: index
            for index, item in enumerate(items, start=1)
        }
        return [
            {
                **item,
                "id": index,
                "question": self._remap_plan_step_references(
                    item["question"],
                    id_map,
                ),
                "dependencies": [
                    id_map[value]
                    for value in item["dependencies"]
                    if value in id_map
                ],
            }
            for index, item in enumerate(items, start=1)
        ]

    def _root_requests_same_class_payload(
        self,
        property_uri: str,
        root_question: str,
    ) -> bool:
        """Match an enrichment field by its OWL-derived distinctive label."""
        root = str(root_question or "").casefold()
        if not root:
            return False
        aliases = {
            self._local_name(property_uri),
            *getattr(
                self,
                "_plan_datatype_property_aliases",
                {},
            ).get(property_uri, set()),
            *getattr(self, "_plan_labels", {}).get(property_uri, []),
        }
        domains = getattr(
            self,
            "_plan_datatype_property_domains",
            {},
        ).get(property_uri, set())
        domain_aliases = {
            self._local_name(domain)
            for domain in domains
        }
        for domain in domains:
            domain_aliases.update(
                getattr(self, "_plan_labels", {}).get(domain, [])
            )

        for raw_alias in aliases:
            alias = str(raw_alias or "").strip().casefold()
            if len(alias) < 2:
                continue
            if alias in root:
                return True
            distinctive = alias
            for raw_domain_alias in sorted(domain_aliases, key=len, reverse=True):
                domain_alias = str(raw_domain_alias or "").strip().casefold()
                if len(domain_alias) >= 2:
                    distinctive = distinctive.replace(domain_alias, " ")
            tokens = [
                token
                for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", distinctive)
                if token not in {"has", "the", "a", "an", "of", "value"}
                and len(token) >= 2
            ]
            if any(token in root for token in tokens):
                return True
        return False

    def _prune_unrequested_same_class_payload_leaves(
        self,
        subqueries: list[dict],
        root_question: str,
    ) -> list[dict]:
        """Drop an unrequested, data-only enrichment invented by a plan.

        This applies only to an unconsumed leaf that re-queries exactly the
        same upstream entity and has no edge or independent condition.  New
        endpoint payloads (for example an abstract reached from a paper) are
        deliberately outside this rule.  The requested-field proof uses only
        the active OWL labels and the current user question.
        """
        if len(subqueries) < 2 or not root_question:
            return subqueries
        items = [dict(item) for item in subqueries]
        by_id = {
            int(item.get("id", index)): item
            for index, item in enumerate(items, start=1)
        }
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(
                    int(item.get("id", 0))
                )
        removable: set[int] = set()
        for index, item in enumerate(items, start=1):
            item_id = int(item.get("id", index))
            dependencies = [int(value) for value in item.get("dependencies", [])]
            if len(dependencies) != 1 or consumers.get(item_id):
                continue
            text = str(item.get("question", "") or "")
            if self._object_properties_mentioned_in_plan_line(text):
                continue
            parent = by_id.get(dependencies[0])
            if parent is None:
                continue
            outputs = set(self._ordered_explicit_output_classes(text))
            parent_outputs = set(self._ordered_explicit_output_classes(
                str(parent.get("question", "") or "")
            ))
            if len(outputs) != 1 or outputs != parent_outputs:
                continue
            payload = (
                self._datatype_properties_mentioned_in_plan_line(text)
                - getattr(self, "_plan_key_properties", set())
            )
            if not payload:
                continue
            without_refs = re.sub(
                r"<<SUBQUERY_\d+>>|\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"第\s*\d+\s*步",
                " ",
                self._mask_quoted_plan_literals(text),
                flags=re.IGNORECASE,
            )
            if (
                self._quoted_values(text)
                or re.search(
                    r"(?:条件|condition)\s*[:：]\s*(?!无\b|none\b)\S|"
                    r"\b(?:FILTER|HAVING)\b|"
                    r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                    without_refs,
                    re.IGNORECASE,
                )
            ):
                continue
            if any(
                self._root_requests_same_class_payload(
                    property_uri,
                    root_question,
                )
                for property_uri in payload
            ):
                continue
            removable.add(item_id)

        if not removable:
            return subqueries
        retained = [
            item
            for index, item in enumerate(items, start=1)
            if int(item.get("id", index)) not in removable
        ]
        id_map = {
            int(item.get("id", index)): new_id
            for new_id, (index, item) in enumerate(
                enumerate(retained, start=1),
                start=1,
            )
        }
        print("🧬 请求范围契约：已移除未被用户请求的同实体属性叶步骤")
        return [
            {
                **item,
                "id": new_id,
                "question": self._remap_plan_step_references(
                    str(item.get("question", "") or ""),
                    id_map,
                ),
                "display_question": "",
                "dependencies": [
                    id_map[int(value)]
                    for value in item.get("dependencies", [])
                    if int(value) in id_map
                ],
            }
            for new_id, item in enumerate(retained, start=1)
        ]

    def _order_parallel_requested_leaves(
        self,
        subqueries: list[dict],
        root_question: str,
    ) -> list[dict]:
        """Order independent result leaves by their appearance in the request.

        Physical splitting may emit parallel MySQL/PostgreSQL leaves in source
        order rather than user order.  Reordering is safe only for unconsumed
        siblings with the same single parent and when every leaf has one
        unambiguous OWL-derived lexical position in the current question.
        """
        if len(subqueries) < 3 or not root_question:
            return subqueries
        items = [dict(item) for item in subqueries]
        root = root_question.casefold()
        by_id = {
            int(item.get("id", index)): item
            for index, item in enumerate(items, start=1)
        }
        consumers: dict[int, list[int]] = {}
        groups: dict[int, list[int]] = {}
        for index, item in enumerate(items, start=1):
            item_id = int(item.get("id", index))
            dependencies = [int(value) for value in item.get("dependencies", [])]
            for dependency in dependencies:
                consumers.setdefault(dependency, []).append(item_id)
            if len(dependencies) == 1:
                groups.setdefault(dependencies[0], []).append(item_id)

        def positions_for_aliases(
            aliases: set[str],
            *,
            remove_aliases: set[str] | None = None,
            allow_ngrams: bool = False,
        ) -> set[int]:
            positions: set[int] = set()
            removable = {
                str(value or "").strip().casefold()
                for value in (remove_aliases or set())
                if len(str(value or "").strip()) >= 2
            }
            for raw_alias in aliases:
                alias = str(raw_alias or "").strip().casefold()
                if len(alias) < 2:
                    continue
                distinctive = alias
                for removable_alias in sorted(removable, key=len, reverse=True):
                    distinctive = distinctive.replace(removable_alias, " ")
                candidates = {distinctive.strip()}
                candidates.update(
                    token
                    for token in re.findall(
                        r"[a-z0-9]+|[\u4e00-\u9fff]{2,}",
                        distinctive,
                    )
                    if token not in {
                        "has", "the", "a", "an", "of", "value", "id",
                    }
                    and len(token) >= 2
                )
                if allow_ngrams:
                    for token in list(candidates):
                        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", token):
                            candidates.update(
                                token[start:end]
                                for start in range(len(token))
                                for end in range(start + 2, len(token) + 1)
                            )
                for candidate in candidates:
                    if not candidate:
                        continue
                    start = root.find(candidate)
                    if start >= 0:
                        positions.add(start)
            return positions

        def leaf_position(item: dict, parent: dict) -> int | None:
            text = str(item.get("question", "") or "")
            parent_outputs = set(self._ordered_explicit_output_classes(
                str(parent.get("question", "") or "")
            ))
            outputs = set(self._ordered_explicit_output_classes(text))
            payload_positions: set[int] = set()

            for property_uri in (
                self._datatype_properties_mentioned_in_plan_line(text)
                - getattr(self, "_plan_key_properties", set())
            ):
                domains = getattr(
                    self,
                    "_plan_datatype_property_domains",
                    {},
                ).get(property_uri, set())
                domain_aliases = {
                    self._local_name(domain)
                    for domain in domains
                }
                for domain in domains:
                    domain_aliases.update(
                        getattr(self, "_plan_labels", {}).get(domain, [])
                    )
                payload_positions.update(positions_for_aliases(
                    {
                        self._local_name(property_uri),
                        *getattr(
                            self,
                            "_plan_datatype_property_aliases",
                            {},
                        ).get(property_uri, set()),
                    },
                    remove_aliases=domain_aliases,
                ))

            positions = set(payload_positions)
            is_aggregate = self._count_aggregation_fields(text) is not None
            if not positions and not is_aggregate:
                for class_uri in outputs - parent_outputs:
                    positions.update(positions_for_aliases({
                        self._local_name(class_uri),
                        *getattr(self, "_plan_labels", {}).get(class_uri, []),
                    }))

            if is_aggregate:
                for property_uri in self._object_properties_mentioned_in_plan_line(
                    text
                ):
                    positions.update(positions_for_aliases(
                        {
                            self._local_name(property_uri),
                            *getattr(
                                self,
                                "_plan_object_property_aliases",
                                {},
                            ).get(property_uri, set()),
                        },
                        allow_ngrams=True,
                    ))
            return min(positions) if positions else None

        changed = False
        for parent_id, child_ids in groups.items():
            leaf_ids = [
                child_id
                for child_id in child_ids
                if not consumers.get(child_id)
            ]
            if len(leaf_ids) < 2:
                continue
            parent = by_id.get(parent_id)
            if parent is None:
                continue
            scored = [
                (leaf_position(by_id[child_id], parent), child_id)
                for child_id in leaf_ids
            ]
            if any(position is None for position, _child_id in scored):
                continue
            positions = [int(position) for position, _child_id in scored]
            if len(positions) != len(set(positions)):
                continue
            ordered_ids = [
                child_id
                for _position, child_id in sorted(scored)
            ]
            current_slots = [
                index
                for index, item in enumerate(items)
                if int(item.get("id", index + 1)) in leaf_ids
            ]
            current_ids = [
                int(items[index].get("id", index + 1))
                for index in current_slots
            ]
            if current_ids == ordered_ids:
                continue
            replacements = [by_id[child_id] for child_id in ordered_ids]
            for slot, replacement in zip(current_slots, replacements):
                replacement = dict(replacement)
                replacement["question"] = (
                    str(replacement.get("question", "") or "").rstrip()
                    + " "
                    + self._DISPLAY_LINEAGE_INVALIDATED
                )
                replacement["display_question"] = ""
                items[slot] = replacement
            changed = True

        if not changed:
            return subqueries
        id_map = {
            int(item.get("id", index)): new_id
            for new_id, (index, item) in enumerate(
                enumerate(items, start=1),
                start=1,
            )
        }
        print("🧬 结果顺序契约：已按用户请求中的属性/关系顺序重排并行叶步骤")
        return [
            {
                **item,
                "id": new_id,
                "question": self._remap_plan_step_references(
                    str(item.get("question", "") or ""),
                    id_map,
                ),
                "dependencies": [
                    id_map[int(value)]
                    for value in item.get("dependencies", [])
                    if int(value) in id_map
                ],
            }
            for new_id, item in enumerate(items, start=1)
        ]

    @staticmethod
    def _has_count_aggregation_intent(value: str) -> bool:
        """Whether one atomic question explicitly asks for a cardinality.

        This intentionally recognises only ordinary count wording.  It does
        not infer an aggregate from plural nouns, identifiers, or the shape of
        an OWL relation, because those signals also occur in entity listings.
        """
        return bool(re.search(
            r"(?:数量|数目|个数|总数|计数|多少)|"
            r"\b(?:count|number\s+of|how\s+many|cardinality)\b",
            str(value or ""),
            re.IGNORECASE,
        ))

    def _inherited_plan_key_properties(self, class_uri: str) -> set[str]:
        """Return all OWL ``hasKey`` properties inherited by one class."""
        keys: set[str] = set()
        visited: set[str] = set()
        pending = [class_uri]
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            keys.update(
                getattr(
                    self,
                    "_plan_class_key_properties",
                    {},
                ).get(current, set())
            )
            pending.extend(
                getattr(self, "_plan_class_parents", {}).get(current, set())
                - visited
            )
        return keys

    @staticmethod
    def _count_aggregation_fields(
        text: str,
    ) -> tuple[str, str, str] | None:
        """Parse the strict planner ``COUNT``/group fields.

        ``None`` means no complete declaration.  A half declaration is
        rejected later by the plan validator rather than guessed here.
        """
        aggregate = re.findall(
            r"(?:聚合|aggregation)\s*[:：]\s*COUNT\s*\(\s*"
            r"(?P<class>[A-Za-z_]\w*:[A-Za-z_]\w*)\s*\)\s*"
            r"AS\s*(?P<alias>\?[A-Za-z_]\w*)",
            text or "",
            re.IGNORECASE,
        )
        group = re.findall(
            r"(?:分组|group(?:\s+by)?)\s*[:：]\s*"
            r"(?P<property>[A-Za-z_]\w*:[A-Za-z_]\w*)",
            text or "",
            re.IGNORECASE,
        )
        if len(aggregate) != 1 or len(group) != 1:
            return None
        aggregate_class, alias = aggregate[0]
        return aggregate_class, alias, group[0]

    def _repair_unique_count_aggregations(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Materialise one schema-proven ``COUNT`` request in the formal plan.

        Models sometimes put "how many" only in the display question.  A
        dependent direct-edge step nevertheless has one unambiguous grouping
        endpoint when its upstream output intersects that edge in exactly one
        class.  In that narrow case OWL keys define the group value and the
        other endpoint is the counted class.  A unique relational owner is
        also written into the plan so a copied native edge cannot swallow the
        intended federated aggregation.  Every ambiguous shape is retained
        for ordinary contract rejection/replanning.
        """
        if not subqueries:
            return subqueries
        items = [dict(item) for item in subqueries]
        outputs_by_id: dict[int, list[str]] = {}
        qnames = getattr(self, "_plan_qname_by_uri", {})
        engines = getattr(self, "_plan_source_engines", {})

        for position, item in enumerate(items, start=1):
            item_id = int(item.get("id", position))
            text = str(item.get("question", "") or "")
            outputs = self._ordered_explicit_output_classes(text)
            outputs_by_id[item_id] = outputs
            display = str(item.get("display_question", "") or "")
            if not self._has_count_aggregation_intent(display or text):
                continue
            has_aggregation_marker = bool(re.search(
                r"(?:聚合|aggregation)\s*[:：]",
                text,
                re.IGNORECASE,
            ))
            existing_aggregation = self._count_aggregation_fields(text)
            if has_aggregation_marker and existing_aggregation is None:
                continue
            dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            if len(dependencies) != 1 or len(properties) != 1:
                continue
            property_uri = next(iter(properties))
            endpoint_pairs = getattr(
                self,
                "_plan_object_property_endpoints",
                {},
            ).get(property_uri, set())
            if len(endpoint_pairs) != 1:
                continue
            source_class, target_class = next(iter(endpoint_pairs))
            endpoints = {source_class, target_class}
            upstream_outputs = set(outputs_by_id.get(dependencies[0], []))
            group_candidates = upstream_outputs & endpoints
            if len(group_candidates) != 1:
                continue
            group_class = next(iter(group_candidates))
            counted_class = next(iter(endpoints - {group_class}))
            if outputs and not set(outputs).issubset(endpoints):
                continue
            group_keys = self._inherited_plan_key_properties(group_class)
            counted_keys = self._inherited_plan_key_properties(counted_class)
            if len(group_keys) != 1 or len(counted_keys) != 1:
                continue
            group_key = next(iter(group_keys))
            counted_key = next(iter(counted_keys))
            values = [
                qnames.get(counted_class),
                qnames.get(group_key),
            ]
            if any(not value or str(value).startswith("<") for value in values):
                continue
            if existing_aggregation is not None and (
                existing_aggregation[0] != values[0]
                or existing_aggregation[2] != values[1]
            ):
                continue

            # A dependent aggregate over a copied graph edge belongs to the
            # unique relational shard that can bind the edge and both entity
            # keys.  If no such unique shard exists, leave source selection to
            # the ordinary fail-closed atomicity contract.
            source_sets = [
                set(getattr(self, "_plan_property_sources", {}).get(
                    property_uri,
                    set(),
                )),
                set(getattr(self, "_plan_datatype_property_sources", {}).get(
                    group_key,
                    set(),
                )),
                set(getattr(self, "_plan_datatype_property_sources", {}).get(
                    counted_key,
                    set(),
                )),
            ]
            relational_sources = (
                set.intersection(*source_sets)
                if all(source_sets)
                else set()
            )
            relational_sources = {
                source
                for source in relational_sources
                if engines.get(source) != "neo4j"
            }
            source_clause = ""
            if len(relational_sources) == 1:
                source = next(iter(relational_sources))
                mentioned_sources = {
                    source_key
                    for source_key in engines
                    if re.search(
                        rf"(?<![\w.-]){re.escape(source_key)}(?![\w.-])",
                        text,
                        re.IGNORECASE,
                    )
                }
                if mentioned_sources and mentioned_sources != {source}:
                    continue
                if not mentioned_sources:
                    source_clause = f"; physical source: {source}"

            if existing_aggregation is None:
                alias_base = re.sub(
                    r"(?<!^)(?=[A-Z])",
                    "_",
                    self._local_name(counted_class),
                ).casefold()
                alias_base = re.sub(
                    r"[^a-z0-9_]+",
                    "_",
                    alias_base,
                ).strip("_")
                alias = f"?{alias_base or 'entity'}_count"
                item["question"] = (
                    text.rstrip(" .。!?！？;；")
                    + source_clause
                    + f"; 聚合: COUNT({values[0]}) AS {alias}"
                    + f"; 分组: {values[1]}."
                )
                print(
                    "🧬 聚合计划契约：已按上游身份与 OWL key "
                    "补回 COUNT/GROUP BY"
                )
            elif source_clause:
                item["question"] = (
                    text.rstrip(" .。!?！？;；")
                    + source_clause
                    + "."
                )
                print("🧬 聚合计划契约：已补回唯一关系库执行源")
        return items

    @staticmethod
    def _scoped_display_direction(
        display_question: str,
        inherited_directions: set[str] | tuple[str, ...] = (),
    ) -> str | None:
        """Resolve the current action in a dependent display question.

        A dependent question can repeat an upstream result as a noun phrase
        (``the increased entities``) before requesting an opposite downstream
        action (``genes that suppress them``).  When the formal dependency DAG
        proves exactly one inherited polarity, the other ordinary-language
        polarity belongs to the current step.  Explicit alternatives remain
        ambiguous and are never collapsed.

        This uses no entity value, question ID, mapping row, or expected
        answer.  The only non-text evidence is the direction already grounded
        by an earlier formal-plan node.
        """
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        signals = MappingGroundedRepair._direction_signals(display_question)
        if len(signals) == 1:
            signal = next(iter(signals))
            inherited = {value for value in inherited_directions if value}
            # In a dependent step, a lone repetition of the already grounded
            # upstream polarity is only an entity descriptor (for example,
            # "those increased microbes").  It is not sufficient evidence
            # that the new edge has the same polarity.
            return None if inherited == {signal} else signal
        if len(signals) != 2:
            return None
        if re.search(
            r"\b(?:or|and/or)\b|(?:或者|或是|还是|抑或)",
            display_question or "",
            re.IGNORECASE,
        ):
            return None
        inherited = {value for value in inherited_directions if value}
        remaining = signals - inherited
        if len(inherited) == 1 and len(remaining) == 1:
            return next(iter(remaining))
        return None

    def _formal_plan_direction(self, text: str) -> str | None:
        """Return one polarity scoped to the OWL edge in a formal plan line."""
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        properties = self._object_properties_mentioned_in_plan_line(
            self._mask_quoted_plan_literals(text)
        )
        property_directions = {
            direction
            for property_uri in properties
            if (
                direction := MappingGroundedRepair._direction_signal(
                    " ".join(sorted(
                        getattr(
                            self,
                            "_plan_object_property_aliases",
                            {},
                        ).get(property_uri, set())
                    ))
                )
            ) is not None
        }
        if len(property_directions) == 1:
            return next(iter(property_directions))
        return MappingGroundedRepair._direction_signal(text)

    def _repair_unique_display_direction_property(
        self,
        subqueries: list[dict],
        root_question: str = "",
    ) -> list[dict]:
        """将展示问题的明确方向收敛到唯一 OWL 子属性。

        该修复只处理“当前计划明示一条中性属性，其端点与某个
        方向子属性（或逆属性的子属性）严格对应”的唯一情况。
        方向词来自当前展示问题，候选边来自当前 OWL。
        """

        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        repaired = [dict(item) for item in subqueries]
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        aliases_by_property = getattr(self, "_plan_object_property_aliases", {})
        qnames = getattr(self, "_plan_qname_by_uri", {})

        def term(uri: str) -> str:
            return (
                rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                rf"{re.escape(self._local_name(uri))}(?![\w-])"
            )

        arrow = r"\s*(?:->|\u2192)\s*"
        formal_direction_by_id: dict[int, str | None] = {}
        for position, item in enumerate(repaired, start=1):
            item_id = int(item.get("id", position))
            dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            formal_direction_by_id[item_id] = self._formal_plan_direction(
                str(item.get("question", "") or "")
            )
            inherited_directions = {
                formal_direction_by_id.get(dependency)
                for dependency in dependencies
                if formal_direction_by_id.get(dependency) is not None
            }
            requested_direction = self._scoped_display_direction(
                str(item.get("display_question", "") or ""),
                inherited_directions,
            )
            text = str(item.get("question", "") or "")
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            if len(properties) != 1:
                continue
            broad_property = next(iter(properties))
            broad_edges = endpoints.get(broad_property, set())
            broad_direction = MappingGroundedRepair._direction_signal(
                " ".join(sorted(aliases_by_property.get(broad_property, set())))
            )
            if len(broad_edges) != 1 or broad_direction is not None:
                continue
            broad_source, broad_target = next(iter(broad_edges))
            if requested_direction is None:
                display_signals = MappingGroundedRepair._direction_signals(
                    str(item.get("display_question", "") or "")
                )
                root_remaining = (
                    MappingGroundedRepair._direction_signals(root_question)
                    - inherited_directions
                )
                explicit_alternative = bool(re.search(
                    r"\b(?:or|and/or)\b|(?:或者|或是|还是|抑或)",
                    root_question or "",
                    re.IGNORECASE,
                ))
                if (
                    display_signals
                    and display_signals.issubset(inherited_directions)
                    and len(root_remaining) == 1
                    and not explicit_alternative
                ):
                    requested_direction = next(iter(root_remaining))
            if requested_direction is None:
                continue
            refinements = []
            for candidate, aliases in aliases_by_property.items():
                candidate_edges = endpoints.get(candidate, set())
                if candidate == broad_property or len(candidate_edges) != 1:
                    continue
                source_class, target_class = next(iter(candidate_edges))
                same_endpoints = (source_class, target_class) == (
                    broad_source,
                    broad_target,
                )
                reverse_endpoints = (source_class, target_class) == (
                    broad_target,
                    broad_source,
                )
                formally_refines = (
                    same_endpoints
                    and self._property_refines_direct(candidate, broad_property)
                ) or (
                    reverse_endpoints
                    and self._property_refines_inverse(candidate, broad_property)
                )
                if not formally_refines:
                    continue
                if MappingGroundedRepair._direction_signal(
                    " ".join(sorted(aliases))
                ) == requested_direction:
                    refinements.append((candidate, source_class, target_class))
            if len(refinements) != 1:
                continue
            candidate, source_class, target_class = refinements[0]
            values = [qnames.get(value) for value in (
                source_class,
                candidate,
                target_class,
            )]
            if any(not value or value.startswith("<") for value in values):
                continue
            edge_pattern = re.compile(
                term(broad_source)
                + arrow
                + term(broad_property)
                + arrow
                + term(broad_target),
                re.IGNORECASE,
            )
            if not edge_pattern.search(text):
                continue
            item["question"] = edge_pattern.sub(
                f"{values[0]} -> {values[1]} -> {values[2]}",
                text,
                count=1,
            )
            print(
                "🧬 本体计划契约：已将中性边收敛为唯一定向子属性 "
                + values[1]
            )
            formal_direction_by_id[item_id] = requested_direction
        return repaired

    def _repair_unrequested_directional_property(
        self,
        subqueries: list[dict],
        root_question: str = "",
    ) -> list[dict]:
        """Generalize an invented directional edge to its unique OWL parent.

        A model may turn a neutral request such as "genes that regulate these
        entities" into an increase/decrease subset.  The narrower predicate is
        not justified when the current display question has no direction.  We
        replace it only when RDFS exposes exactly one direct, non-directional
        parent with identical endpoints and the active mapping metadata (when
        present) shows a common physical source.  No entity value or benchmark
        answer participates in the decision.
        """
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        repaired = [dict(item) for item in subqueries]
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        parents = getattr(self, "_plan_object_property_parents", {})
        aliases_by_property = getattr(self, "_plan_object_property_aliases", {})
        property_sources = getattr(self, "_plan_property_sources", {})
        qnames = getattr(self, "_plan_qname_by_uri", {})

        def term(uri: str) -> str:
            return (
                rf"(?<![\w.-])(?:[A-Za-z_]\w*:)?"
                rf"{re.escape(self._local_name(uri))}(?![\w-])"
            )

        arrow = r"\s*(?:->|\u2192)\s*"

        def clause_mentions_class(clause: str, class_uri: str) -> bool:
            """Match only OWL-derived class aliases in one request clause."""
            aliases = set(
                getattr(self, "_plan_class_aliases", {}).get(
                    class_uri,
                    set(),
                )
            )
            # ``_plan_class_aliases`` is tokenised for formal-plan parsing and
            # intentionally drops non-Latin tokens.  Request-clause matching
            # also needs the untouched RDFS labels (for example Chinese class
            # labels), which are already loaded from the same active OWL.
            aliases.update(
                getattr(self, "_plan_labels", {}).get(class_uri, [])
            )
            aliases.add(self._local_name(class_uri))
            for alias in aliases:
                surface = str(alias or "").strip()
                if not surface:
                    continue
                if re.search(r"[\u3400-\u9fff]", surface):
                    # Chinese OWL labels are often compounds (``宿主基因``)
                    # while a request uses the head noun (``基因``).  Derive
                    # only trailing 2--4 character heads from the active RDFS
                    # label; no multilingual synonym dictionary is involved.
                    chinese_heads = {surface}
                    if re.fullmatch(r"[\u3400-\u9fff]+", surface):
                        chinese_heads.update(
                            surface[-width:]
                            for width in range(2, min(4, len(surface)) + 1)
                        )
                    if any(value in clause for value in chinese_heads):
                        return True
                    continue
                expanded = re.sub(
                    r"(?<=[A-Z])(?=[A-Z][a-z])",
                    " ",
                    surface,
                )
                expanded = re.sub(
                    r"(?<=[a-z0-9])(?=[A-Z])",
                    " ",
                    expanded,
                ).replace("_", " ")
                words = re.findall(r"[A-Za-z0-9]+", expanded)
                if not words:
                    continue
                candidates = {" ".join(words), words[-1]}
                if any(
                    re.search(
                        rf"(?<![A-Za-z0-9]){re.escape(value)}s?"
                        rf"(?![A-Za-z0-9])",
                        clause,
                        re.IGNORECASE,
                    )
                    for value in candidates
                    if len(value) >= 3
                ):
                    return True
            return False

        def root_clause_edge_direction(
            source_class: str,
            target_class: str,
            inherited_directions: set[str],
        ) -> str | None:
            """Return one root-clause polarity scoped to both OWL endpoints.

            The planner's display summary can omit an action that is still
            explicit in the user's compound question.  A clause contributes
            only when it mentions aliases of *both* endpoint classes.  Formal
            upstream polarity can then remove an inherited noun descriptor.
            """
            directions: set[str] = set()
            for clause in re.split(r"[,.!?;，。！？；]+", root_question or ""):
                if clause_mentions_class(
                    clause,
                    source_class,
                ) and clause_mentions_class(clause, target_class):
                    direction = self._scoped_display_direction(
                        clause,
                        inherited_directions,
                    )
                    if direction is not None:
                        directions.add(direction)
            return next(iter(directions)) if len(directions) == 1 else None

        formal_direction_by_id: dict[int, str | None] = {}
        for position, item in enumerate(repaired, start=1):
            item_id = int(item.get("id", position))
            dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            formal_direction_by_id[item_id] = self._formal_plan_direction(
                str(item.get("question", "") or "")
            )
            inherited_directions = {
                formal_direction_by_id.get(dependency)
                for dependency in dependencies
                if formal_direction_by_id.get(dependency) is not None
            }
            display_text = str(item.get("display_question", "") or "")
            requested_direction = self._scoped_display_direction(
                display_text,
                inherited_directions,
            )
            text = str(item.get("question", "") or "")
            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            if len(properties) != 1:
                continue
            specific = next(iter(properties))
            specific_direction = MappingGroundedRepair._direction_signal(
                " ".join(sorted(aliases_by_property.get(specific, set())))
            )
            specific_edges = endpoints.get(specific, set())
            if specific_direction is None or len(specific_edges) != 1:
                continue
            specific_edge = next(iter(specific_edges))
            root_direction = root_clause_edge_direction(
                specific_edge[0],
                specific_edge[1],
                inherited_directions,
            )
            if requested_direction is None:
                requested_direction = root_direction
            if requested_direction is None:
                display_signals = MappingGroundedRepair._direction_signals(
                    display_text
                )
                root_remaining = (
                    MappingGroundedRepair._direction_signals(root_question)
                    - inherited_directions
                )
                if (
                    display_signals
                    and display_signals.issubset(inherited_directions)
                    and clause_mentions_class(display_text, specific_edge[0])
                    and clause_mentions_class(display_text, specific_edge[1])
                    and len(root_remaining) == 1
                    and not re.search(
                        r"\b(?:or|and/or)\b|(?:或者|或是|还是|抑或)",
                        root_question or "",
                        re.IGNORECASE,
                    )
                ):
                    requested_direction = next(iter(root_remaining))
            if requested_direction == specific_direction:
                continue
            specific_sources = set(property_sources.get(specific, set()))
            broad_candidates = []
            for parent in parents.get(specific, set()):
                if endpoints.get(parent, set()) != {specific_edge}:
                    continue
                if MappingGroundedRepair._direction_signal(
                    " ".join(sorted(aliases_by_property.get(parent, set())))
                ) is not None:
                    continue
                parent_sources = set(property_sources.get(parent, set()))
                if (
                    specific_sources
                    and parent_sources
                    and not (specific_sources & parent_sources)
                ):
                    continue
                broad_candidates.append(parent)
            broad_candidates = list(dict.fromkeys(broad_candidates))
            if len(broad_candidates) != 1:
                continue
            broad = broad_candidates[0]
            source_class, target_class = specific_edge
            replacement = broad
            if requested_direction is not None:
                alternatives = []
                for candidate, aliases in aliases_by_property.items():
                    if (
                        candidate == specific
                        or endpoints.get(candidate, set()) != {specific_edge}
                        or broad not in parents.get(candidate, set())
                        or MappingGroundedRepair._direction_signal(
                            " ".join(sorted(aliases))
                        ) != requested_direction
                    ):
                        continue
                    candidate_sources = set(property_sources.get(candidate, set()))
                    if (
                        specific_sources
                        and candidate_sources
                        and not (specific_sources & candidate_sources)
                    ):
                        continue
                    alternatives.append(candidate)
                alternatives = list(dict.fromkeys(alternatives))
                if len(alternatives) != 1:
                    # An explicit opposite direction without one OWL-proven
                    # sibling cannot safely be weakened to the broad parent.
                    continue
                replacement = alternatives[0]
            values = [qnames.get(value) for value in (
                source_class,
                replacement,
                target_class,
            )]
            if any(not value or str(value).startswith("<") for value in values):
                continue
            edge_pattern = re.compile(
                term(source_class)
                + arrow
                + term(specific)
                + arrow
                + term(target_class),
                re.IGNORECASE,
            )
            if not edge_pattern.search(text):
                continue
            item["question"] = edge_pattern.sub(
                f"{values[0]} -> {values[1]} -> {values[2]}",
                text,
                count=1,
            )
            if replacement == broad:
                print(
                    "🧬 本体计划契约：已将未被展示问题请求的定向子属性"
                    "泛化为唯一中性父属性 " + str(values[1])
                )
                formal_direction_by_id[item_id] = None
            else:
                print(
                    "🧬 本体计划契约：已将方向冲突子属性收敛为"
                    "唯一同级 OWL 子属性 " + str(values[1])
                )
                formal_direction_by_id[item_id] = requested_direction
        return repaired

    def _record_direction_field(self, text: str) -> str | None:
        """Find one declared qualifier on the mapped intermediate record."""
        plan = self._mask_quoted_plan_literals(text)
        relations = self._object_properties_mentioned_in_plan_line(plan)
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        if len(relations) < 2:
            return None
        aliases = getattr(self, "_plan_object_property_aliases", {})
        if any(MappingGroundedRepair._direction_signals(" ".join(aliases.get(r, ()))) for r in relations):
            return None
        sources = getattr(self, "_plan_property_sources", {})
        shared_sources = set.intersection(*(set(sources.get(r, ())) for r in relations))
        fields = self._datatype_properties_mentioned_in_plan_line(plan)
        outputs = set(self._ordered_explicit_output_classes(plan))
        endpoints = getattr(self, "_plan_object_property_endpoints", {})
        edge_owners = [
            {owner for pair in endpoints.get(r, ()) for owner in pair}
            for r in relations
        ]
        record_owners = {
            owner for owner in outputs
            if sum(any(self._plan_class_is_subclass_of(owner, c) for c in ends)
                   for ends in edge_owners) >= 2
        }
        mapped = getattr(self, "_plan_mapped_record_fields", {})
        candidates = {
            field for source in shared_sources for record in record_owners
            for field in fields & set(mapped.get((source, record), ()))
            if re.search(r"(?:^|_)(?:alteration|direction|polarity|trend)(?:_|$)",
                         self._local_name(field), re.IGNORECASE)
        }
        return next(iter(candidates)) if len(candidates) == 1 else None

    def _current_record_direction(self, display: str) -> str | None:
        """An upstream adjective before the question does not constrain the record."""
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        interrogative = re.search(r"哪些|什么|何种|哪种|\b(?:which|what)\b", display or "", re.I)
        if not interrogative:
            return None
        before = MappingGroundedRepair._direction_signals(display[:interrogative.start()])
        after = MappingGroundedRepair._direction_signals(display[interrogative.end():])
        if len(after) != 1 or before or re.search(r"或者|或是|还是|抑或|\bor\b", display, re.I):
            return None
        return next(iter(after))

    @staticmethod
    def _nonaffirmative_record_direction(display: str) -> bool:
        return bool(re.search(
            r"(?i)(?:不(?:考虑|包括|是|呈|出现|伴随)|排除|并非|未(?:见|发生)|"
            r"\b(?:not|without|excluding)\b)[^；;。.!?？]{0,8}"
            r"(?:上调|下调|升高|降低|上升|下降|increase|decrease|upregulat|downregulat)",
            display or "",
        ))

    def _record_direction_constraints(self, text: str, field: str) -> list[str | None]:
        """Read only positive scalar equality on the scoped RDF property."""
        from fqma_engine.Tools.mapped_direction import literal_direction

        name = getattr(self, "_plan_qname_by_uri", {}).get(field)
        if not name:
            return []
        exact = re.escape(name) + r"""\s*=\s*(?:"([^"\\]+)"|'([^'\\]+)'|([\w-]+))"""
        values = []
        for clause in re.split(r"[;；]", text):
            condition = re.match(r"\s*(?:条件|筛选|过滤|where|filter|constraint|constrain)\s*[:：]?\s*(.*)",
                                 clause, re.I)
            if not condition or re.search(r"\b(?:OR|NOT)\b|或者|或是|不等于", condition[1], re.I):
                continue
            for atom in re.split(r"\s+AND\s+|\s*且\s*", condition[1], flags=re.I):
                match = re.fullmatch(exact + r"\s*[.。]?\s*", atom.strip(), re.I)
                if match:
                    values.append(literal_direction(next(v for v in match.groups() if v is not None)))
        return values

    def project_requested_record_fields(self, query: str, formal: str, display: str) -> str:
        """Project already-bound payload variables on the step's observation subject."""
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        central_field = self._record_direction_field(formal)
        if not central_field:
            return query
        select = re.search(r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?(?P<vars>(?:\?\w+\s+)+)WHERE\b", query, re.I)
        if not select or re.search(r"\b(?:GROUP|HAVING|UNION|MINUS|EXISTS)\b", query, re.I):
            return query
        plan = self._mask_quoted_plan_literals(formal)
        allowed = self._datatype_properties_mentioned_in_plan_line(plan)
        outputs = set(self._ordered_explicit_output_classes(plan))
        relations = self._object_properties_mentioned_in_plan_line(plan)
        shared = set.intersection(*(set(self._plan_property_sources.get(r, ())) for r in relations))
        prefixes = MappingGroundedRepair._prefixes(query)
        mapped = self._plan_mapped_record_fields
        roles = (
            (r"direction|alteration|polarity|trend", r"变化方向|表达方向|变化趋势|(?:direction|polarity) of|(?:change|expression) direction"),
            (r"host", r"宿主物种|研究宿主|host species|study host"),
            (r"evidence|reference", r"文献编号|证据文献|参考文献|references?|publication (?:id|number)"),
            (r"index|id", r"记录(?:号|编号)|(?:record|observation) (?:id|index|number)"),
        )
        # Pairs must be RDF terms in actual triple patterns. A SELECT, a
        # free-text label, or an object variable on another subject is insufficient.
        token = r"(?:[A-Za-z_]\w*:[\w.-]+|<[^<>\s]+>)"
        triples = list(re.finditer(
            rf"(?m)^\s*(?:OPTIONAL\s*\{{\s*)?(\?\w+)\s+(a|{token})\s+({token}|\?\w+)\s*\.", query
        ))
        owners = {}
        for triple in triples:
            subject, pred, obj = triple.groups()
            pred_uri = str(MappingGroundedRepair._expand_term(pred, prefixes))
            owner = str(MappingGroundedRepair._expand_term(obj, prefixes))
            if (pred == "a" or pred_uri == str(RDF.type)) and owner in outputs:
                owners.setdefault(subject, set()).add(owner)

        record_owners = {
            owner for owner in outputs for source in shared
            if central_field in mapped.get((source, owner), ())
        }
        projected = select["vars"].split()
        additions = []
        aliases = set(re.findall(r"\bAS\s+(\?\w+)\s*\)", query, re.I))
        for tokens, cue in roles:
            if not re.search(cue, display, re.I):
                continue
            candidates = set()
            for triple in triples:
                subject, pred, obj = triple.groups()
                prop = str(MappingGroundedRepair._expand_term(pred, prefixes))
                if prop not in allowed or not obj.startswith("?") or obj in aliases:
                    continue
                words = self._local_name(prop).casefold().split("_")
                if not any(re.fullmatch(tokens, word) for word in words):
                    continue
                if any(prop in mapped.get((source, owner), ()) for source in shared
                       for owner in owners.get(subject, ()) if owner in record_owners):
                    candidates.add(obj)
            if len(candidates) == 1:
                value = next(iter(candidates))
                if value not in projected and value not in additions:
                    additions.append(value)
        if not additions:
            return query
        return query[:select.end("vars")] + " ".join(additions) + " " + query[select.end("vars"):]

    def _repair_unique_display_direction_qualifier(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Ground an explicit direction in the sole mapped qualifier field.

        Some OWL relations are intentionally neutral while their R2RML source
        stores increase/decrease in a datatype qualifier.  When the current
        plan has exactly one relation and exactly one non-key direction-like
        datatype property on the same physical source, the OWL/Mapping pair
        uniquely proves where the user's direction belongs.  No source value,
        dataset term, question id or expected answer is consulted.
        """
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        repaired = [dict(item) for item in subqueries]
        direction_by_id: dict[int, str | None] = {}
        property_sources = getattr(self, "_plan_property_sources", {})
        datatype_sources = getattr(self, "_plan_datatype_property_sources", {})
        datatype_aliases = getattr(self, "_plan_datatype_property_aliases", {})
        qnames = getattr(self, "_plan_qname_by_uri", {})
        direction_tokens = {"direction", "alteration", "polarity", "trend"}

        for position, item in enumerate(repaired, start=1):
            item_id = int(item.get("id", position))
            text = str(item.get("question", "") or "")
            dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            requested = self._scoped_display_direction(
                str(item.get("display_question", "") or ""),
                {
                    direction_by_id.get(dependency)
                    for dependency in dependencies
                    if direction_by_id.get(dependency) is not None
                },
            )
            field = self._record_direction_field(text)
            if field:
                display = item.get("display_question", "")
                requested = None if self._nonaffirmative_record_direction(display) else (
                    requested or self._current_record_direction(display)
                )
                constraints = self._record_direction_constraints(text, field)
                if (requested and not constraints and getattr(self, "_allow_record_direction_repair", False)
                        and not self._datatype_property_is_explicit_condition(text, field)):
                    qname = qnames[field]
                    text = text.rstrip(" .。") + f'; constrain {qname} = "{requested}".'
                    item["question"] = text
                    constraints = [requested]
                direction_by_id[item_id] = constraints[0] if len(constraints) == 1 else None
                continue
            existing = self._formal_plan_direction(text)
            inherited = requested is not None and any(
                direction_by_id.get(dependency) == requested
                for dependency in dependencies
            )
            if requested is None or existing == requested or inherited:
                direction_by_id[item_id] = existing or (requested if inherited else None)
                continue

            properties = self._object_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(text)
            )
            if len(properties) != 1:
                direction_by_id[item_id] = existing
                continue
            relation_property = next(iter(properties))
            relation_sources = set(property_sources.get(relation_property, set()))
            if not relation_sources:
                direction_by_id[item_id] = existing
                continue

            candidates = []
            for property_uri, sources in datatype_sources.items():
                if (
                    property_uri in getattr(self, "_plan_key_properties", set())
                    or not (relation_sources & set(sources))
                ):
                    continue
                descriptors = {
                    self._local_name(property_uri).casefold(),
                    *(str(value).casefold() for value in datatype_aliases.get(property_uri, set())),
                }
                descriptor_tokens = {
                    token
                    for descriptor in descriptors
                    for token in re.findall(r"[a-z]+", descriptor)
                }
                if descriptor_tokens & direction_tokens:
                    candidates.append(property_uri)
            candidates = list(dict.fromkeys(candidates))
            if len(candidates) != 1:
                direction_by_id[item_id] = existing
                continue

            qualifier = candidates[0]
            qualifier_qname = qnames.get(qualifier)
            if not qualifier_qname or str(qualifier_qname).startswith("<"):
                direction_by_id[item_id] = existing
                continue
            item["question"] = (
                text.rstrip(" .。!?！？;；")
                + f'; data property {qualifier_qname}; constrain '
                + f'{qualifier_qname} = "{requested}".'
            )
            direction_by_id[item_id] = requested
            print(
                "🧬 本体计划契约：已按唯一同源方向字段补全 "
                + str(qualifier_qname)
            )
        return repaired

    def _detached_record_violations(
        self, steps, outputs_by_id, properties_by_id, datatype_by_id
    ) -> list[str]:
        """Detect when an endpoint-only fork drops the original record participant."""
        references = getattr(self, "_plan_reference_properties", set())
        if not references:
            return []
        endpoints = self._plan_object_property_endpoints
        children = {}
        dependencies = {}
        for step in steps:
            raw_id = step.get("id")
            raw_deps = step.get("dependencies", [])
            if not str(raw_id).isdigit() or not isinstance(raw_deps, list):
                continue
            step_id = int(raw_id)
            deps = [int(dep) for dep in raw_deps if str(dep).isdigit()]
            dependencies[step_id] = deps
            for dep in deps:
                children.setdefault(dep, set()).add(step_id)

        violations = []
        for node, fields in datatype_by_id.items():
            if not fields & references or len(dependencies.get(node, [])) != 1:
                continue
            parent = dependencies[node][0]
            if len(children.get(parent, ())) < 2 or len(outputs_by_id.get(parent, ())) != 1:
                continue
            endpoint = outputs_by_id[parent][0]
            origins = {
                cls for dep in dependencies.get(parent, ()) for cls in outputs_by_id.get(dep, ())
            } - {endpoint}
            for record in set(outputs_by_id[node]) - origins - {endpoint}:
                mapped = {
                    field for (_, cls), props in self._plan_mapped_record_fields.items()
                    if cls == record for field in props
                }
                owned = {field for field in fields if field in mapped or self._datatype_property_accepts_class(field, record)}
                if not (owned & references and owned - references):
                    continue
                edges = properties_by_id[node]
                def participant_edges(cls):
                    result = set()
                    for prop in edges:
                        for left, right in endpoints.get(prop, ()):
                            if (
                                self._plan_class_is_subclass_of(record, left)
                                and self._plan_class_is_subclass_of(cls, right)
                            ) or (
                                self._plan_class_is_subclass_of(record, right)
                                and self._plan_class_is_subclass_of(cls, left)
                            ):
                                result.add(prop)
                    return result
                target_edges = participant_edges(endpoint)
                field_sources = [self._datatype_projection_sources(field) for field in owned]
                for origin in sorted(origins):
                    origin_edges = participant_edges(origin)
                    if not any(
                        origin_edge != target_edge and set.intersection(
                            self._object_traversal_sources(origin_edge),
                            self._object_traversal_sources(target_edge), *field_sources,
                        )
                        for origin_edge in origin_edges for target_edge in target_edges
                    ):
                        continue
                    q = self._plan_qname_by_uri
                    fields_text = ", ".join(sorted(q[field] for field in owned))
                    violations.append(
                        f"PLAN_DETACHED_RECORD Q{node}: Q{parent}只返回{q[endpoint]}，"
                        f"按该键回查文献丢失原参与者{q[origin]}。请在Q{parent}从原参与者"
                        f"沿已映射路径取{q[record]}及{q[endpoint]}，同一步返回该记录、"
                        f"参与者键及{fields_text}。后续关联使用这一步同一行的键和上下文。"
                    )
        return violations

    def _validate_plan_contract(
        self,
        question: str,
        subqueries: list[dict],
        parse_errors: list[str] | tuple[str, ...] = (),
    ) -> list[str]:
        """Return domain-neutral violations of the planner-to-generator contract.

        The validator reads only the current question, active OWL schema and
        declared plan DAG.  It never sees mappings, database rows, question
        IDs or expected answers.  Therefore it can reject an ungrounded plan
        without turning benchmark knowledge into runtime inference logic.
        """
        violations = [f"PLAN_PARSE: {item}" for item in parse_errors]
        if not subqueries:
            violations.append("PLAN_EMPTY: 没有可执行的子查询")
            return violations

        ids: list[int] = []
        for position, item in enumerate(subqueries, start=1):
            try:
                ids.append(int(item.get("id")))
            except (TypeError, ValueError):
                violations.append(f"PLAN_ID: 第 {position} 个节点没有整数 ID")
        expected_ids = list(range(1, len(subqueries) + 1))
        if ids != expected_ids:
            violations.append(
                "PLAN_ID_SEQUENCE: 子查询 ID 必须按 1..n 连续、唯一且与输出顺序一致"
            )

        seen_ids: set[int] = set()
        for position, item in enumerate(subqueries, start=1):
            item_id = ids[position - 1] if position - 1 < len(ids) else position
            text = str(item.get("question", "") or "").strip()
            if not text:
                violations.append(f"PLAN_TEXT Q{item_id}: 子查询文本为空")
            raw_dependencies = item.get("dependencies", [])
            if not isinstance(raw_dependencies, list):
                violations.append(f"PLAN_DEPENDENCY Q{item_id}: 依赖必须是编号列表")
                raw_dependencies = []
            dependencies: list[int] = []
            for raw_dependency in raw_dependencies:
                try:
                    dependencies.append(int(raw_dependency))
                except (TypeError, ValueError):
                    violations.append(
                        f"PLAN_DEPENDENCY Q{item_id}: 依赖 {raw_dependency!r} 不是整数 ID"
                    )
            if len(dependencies) != len(set(dependencies)):
                violations.append(f"PLAN_DEPENDENCY Q{item_id}: 存在重复依赖")
            for dependency in dependencies:
                if dependency not in seen_ids:
                    violations.append(
                        f"PLAN_DEPENDENCY Q{item_id}: 依赖 Q{dependency} 不是已定义的更早节点"
                    )
            seen_ids.add(item_id)

        # Ontology OFF intentionally has no vocabulary proof.  The complete
        # parse and DAG checks above still apply, while QName/edge checks do not.
        if not getattr(self, "_plan_class_aliases", {}):
            return list(dict.fromkeys(violations))

        outputs_by_id: dict[int, list[str]] = {}
        properties_by_id: dict[int, set[str]] = {}
        datatype_by_id: dict[int, set[str]] = {}
        formal_direction_by_id: dict[int, str | None] = {}

        # The display question is the planner's own natural-language account
        # of one atomic step.  Comparing its polarity with the hidden formal
        # plan is safer than comparing against the whole compound question,
        # which can legitimately contain an upstream increase and a downstream
        # decrease.  The classifier contains only ordinary direction words;
        # predicates and data properties still have to come from this request's
        # active OWL.
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        for position, item in enumerate(subqueries, start=1):
            item_id = int(item.get("id", position))
            text = str(item.get("question", "") or "")
            formal_text = self._mask_quoted_plan_literals(text)
            outputs = self._ordered_explicit_output_classes(text)
            properties = self._object_properties_mentioned_in_plan_line(formal_text)
            datatype_properties = self._datatype_properties_mentioned_in_plan_line(
                formal_text
            )
            step_dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            outputs_by_id[item_id] = outputs
            properties_by_id[item_id] = properties
            datatype_by_id[item_id] = datatype_properties

            aggregate_marker = bool(re.search(
                r"(?:聚合|aggregation)\s*[:：]",
                formal_text,
                re.IGNORECASE,
            ))
            group_marker = bool(re.search(
                r"(?:分组|group(?:\s+by)?)\s*[:：]",
                formal_text,
                re.IGNORECASE,
            ))
            aggregation = self._count_aggregation_fields(formal_text)
            display_has_count = self._has_count_aggregation_intent(
                str(item.get("display_question", "") or "") or formal_text
            )
            if aggregate_marker != group_marker or (
                (aggregate_marker or group_marker) and aggregation is None
            ):
                violations.append(
                    f"PLAN_AGGREGATION_FORMAT Q{item_id}: COUNT 必须同时使用"
                    "聚合: COUNT(ClassQName) AS ?alias 与分组: DatatypePropertyQName"
                )
            elif aggregation is not None:
                counted_qname, _alias, group_qname = aggregation
                uri_by_qname = {
                    value: key
                    for key, value in getattr(
                        self,
                        "_plan_qname_by_uri",
                        {},
                    ).items()
                }
                counted_class = uri_by_qname.get(counted_qname)
                group_property = uri_by_qname.get(group_qname)
                endpoint_classes = {
                    class_uri
                    for property_uri in properties
                    for edge in getattr(
                        self,
                        "_plan_object_property_endpoints",
                        {},
                    ).get(property_uri, set())
                    for class_uri in edge
                }
                upstream_outputs = {
                    class_uri
                    for dependency in step_dependencies
                    for class_uri in outputs_by_id.get(dependency, [])
                }
                group_classes = [
                    class_uri
                    for class_uri in upstream_outputs & endpoint_classes
                    if group_property
                    in self._inherited_plan_key_properties(class_uri)
                ]
                if (
                    len(properties) != 1
                    or counted_class not in endpoint_classes
                    or len(group_classes) != 1
                    or counted_class == group_classes[0]
                ):
                    violations.append(
                        f"PLAN_AGGREGATION_GROUNDING Q{item_id}: 聚合类必须是"
                        "本步唯一对象边的新端点，分组属性必须是"
                        "上游交接类的唯一 OWL key"
                    )
            elif display_has_count and properties and step_dependencies:
                violations.append(
                    f"PLAN_AGGREGATION_MISSING Q{item_id}: 展示问题要求数量，"
                    "但机器计划未明示 COUNT 聚合与分组 key"
                )

            def datatype_sources(property_uri: str) -> set[str]:
                raw_sources = set(
                    getattr(
                        self,
                        "_plan_datatype_property_sources",
                        {},
                    ).get(property_uri, set())
                )
                domains = getattr(
                    self,
                    "_plan_datatype_property_domains",
                    {},
                ).get(property_uri, set())
                display_datatypes = self._display_datatype_properties(
                    str(item.get("display_question", "") or "")
                )
                condition_parts = re.split(
                    r"(?:条件|constraints?|filters?)\s*[:：]",
                    formal_text,
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )
                condition_datatypes = (
                    self._datatype_properties_mentioned_in_plan_line(
                        condition_parts[1]
                    )
                    if len(condition_parts) == 2
                    else set()
                )
                endpoint_classes = {
                    class_uri
                    for object_uri in properties
                    for edge in getattr(
                        self,
                        "_plan_object_property_endpoints",
                        {},
                    ).get(object_uri, set())
                    for class_uri in edge
                }
                endpoint_condition = (
                    bool(properties)
                    and self._datatype_property_is_endpoint_condition(
                        text,
                        str(item.get("display_question", "") or ""),
                        properties,
                        property_uri,
                    )
                    and any(
                        self._datatype_property_accepts_class(
                            property_uri,
                            endpoint_class,
                        )
                        for endpoint_class in endpoint_classes
                    )
                )
                if endpoint_condition:
                    # A dependency key such as ``paper_id IN (Q1)`` constrains
                    # the relation endpoint; it is not payload that must be
                    # projected from the key property's preferred source.
                    # The object mapping already carries that endpoint IRI/key,
                    # even when the same source has no standalone datatype map
                    # for the key.  Include only relations whose OWL endpoint
                    # accepts this property's domain.
                    relation_sources: set[str] = set()
                    for object_uri in properties:
                        endpoints = getattr(
                            self,
                            "_plan_object_property_endpoints",
                            {},
                        ).get(object_uri, set())
                        if not any(
                            self._datatype_property_accepts_class(
                                property_uri,
                                endpoint_class,
                            )
                            for edge in endpoints
                            for endpoint_class in edge
                        ):
                            continue
                        relation_sources.update(
                            self._object_sources_for_plan_step(
                                object_uri,
                                formal_text,
                                step_dependencies,
                            )
                        )
                    return raw_sources | relation_sources
                if (
                    properties
                    and len(outputs) == 1
                    and property_uri
                    not in getattr(self, "_plan_key_properties", set())
                    and (
                        property_uri in condition_datatypes
                        or
                        (
                            domains
                            and not self._datatype_property_accepts_class(
                                property_uri,
                                outputs[0],
                            )
                        )
                        or (
                            not domains
                            and bool(self._quoted_values(text))
                        )
                        or (
                            property_uri not in display_datatypes
                            and bool(self._quoted_values(text))
                        )
                    )
                ):
                    # A property of the other edge endpoint is a native
                    # filter/qualifier, not payload projected from the answer.
                    return raw_sources
                return self._datatype_projection_sources(property_uri)

            physical_source_sets = [
                self._object_sources_for_plan_step(
                    property_uri,
                    formal_text,
                    step_dependencies,
                )
                for property_uri in properties
            ] + [
                datatype_sources(property_uri)
                for property_uri in datatype_properties
            ]
            if physical_source_sets and all(physical_source_sets):
                common_sources = set.intersection(*physical_source_sets)
                if not common_sources:
                    violations.append(
                        f"PLAN_SOURCE_ATOMICITY Q{item_id}: 没有单一物理源"
                        "覆盖本步全部对象属性与数据属性"
                    )
                mentioned_sources = {
                    source_key
                    for source_key in getattr(
                        self,
                        "_plan_source_engines",
                        {},
                    )
                    if re.search(
                        rf"(?<![\w.-]){re.escape(source_key)}(?![\w.-])",
                        formal_text,
                        re.IGNORECASE,
                    )
                }
                if mentioned_sources and not (
                    mentioned_sources & common_sources
                ):
                    violations.append(
                        f"PLAN_SOURCE_ASSIGNMENT Q{item_id}: 明示物理源不覆盖"
                        "本步全部谓词"
                    )

            endpoint_classes = {
                class_uri
                for property_uri in properties
                for edge in getattr(
                    self,
                    "_plan_object_property_endpoints",
                    {},
                ).get(property_uri, set())
                for class_uri in edge
            }
            scoped_datatypes = (
                datatype_properties
                if getattr(self, "_plan_source_engines", {})
                else set()
            )
            for datatype_uri in scoped_datatypes:
                if not getattr(
                    self,
                    "_plan_datatype_property_domains",
                    {},
                ).get(datatype_uri):
                    # Without an OWL domain there is no formal scope proof.
                    # Preserve the legacy ontology-only/fail-closed boundary
                    # rather than guessing an owner from a source column.
                    continue
                if any(
                    self._datatype_property_accepts_class(
                        datatype_uri,
                        output_class,
                    )
                    for output_class in outputs
                ):
                    continue
                if (
                    datatype_uri
                    in getattr(self, "_plan_key_properties", set())
                    and any(
                        self._datatype_property_accepts_class(
                            datatype_uri,
                            endpoint_class,
                        )
                        for endpoint_class in endpoint_classes
                    )
                ):
                    # A key of either edge endpoint is a legitimate source-local
                    # join/identity field.  Keys from unrelated classes are not
                    # globally exempt and still fail this scope contract.
                    continue
                if (
                    self._datatype_property_is_endpoint_condition(
                        text,
                        str(item.get("display_question", "") or ""),
                        properties,
                        datatype_uri,
                    )
                    and any(
                        self._datatype_property_accepts_class(
                            datatype_uri,
                            endpoint_class,
                        )
                        for endpoint_class in endpoint_classes
                    )
                ):
                    continue
                violations.append(
                    f"PLAN_DATATYPE_SCOPE Q{item_id}: 数据属性 "
                    f"{self._plan_qname_by_uri.get(datatype_uri, self._local_name(datatype_uri))} "
                    "既不属于本步输出类，也未作为对象边另一端的明示条件。"
                    "其 OWL domain 为 "
                    + ", ".join(self._plan_qname_by_uri.get(uri, uri) for uri in sorted(
                        self._plan_datatype_property_domains[datatype_uri]
                    ))
                    + "；当前输出为 "
                    + ", ".join(self._plan_qname_by_uri.get(uri, uri) for uri in outputs)
                )

            display_direction = self._scoped_display_direction(
                str(item.get("display_question", "") or ""),
                {
                    formal_direction_by_id.get(dependency)
                    for dependency in step_dependencies
                    if formal_direction_by_id.get(dependency) is not None
                },
            )
            formal_direction = MappingGroundedRepair._direction_signal(text)
            # The complete machine-plan text may legitimately mention an
            # upstream polarity and a different polarity on the current edge
            # (for example: microbes increased by a diet, then genes that
            # decrease those microbes).  In that case the ordinary-language
            # classifier is intentionally ambiguous.  Preserve the current
            # step's polarity from its OWL ObjectProperty instead: unlike the
            # surrounding prose, the property's direction is scoped to this
            # exact edge.  This lets a downstream display question refer to
            # the already-established relation without forcing an unrelated
            # Gene -> Pathway step to repeat the direction.
            property_directions = {
                direction
                for property_uri in properties
                if (
                    direction := MappingGroundedRepair._direction_signal(
                        " ".join(sorted(
                            getattr(
                                self,
                                "_plan_object_property_aliases",
                                {},
                            ).get(property_uri, set())
                        ))
                    )
                ) is not None
            }
            scoped_property_direction = (
                next(iter(property_directions))
                if len(property_directions) == 1
                else None
            )
            formal_direction_by_id[item_id] = (
                scoped_property_direction or formal_direction
            )
            field = self._record_direction_field(text)
            if field:
                requested = display_direction or self._current_record_direction(item.get("display_question", ""))
                constraints = self._record_direction_constraints(text, field)
                observed = constraints[0] if len(constraints) == 1 else None
                formal_direction_by_id[item_id] = observed
                if requested and (observed != requested or
                                  self._nonaffirmative_record_direction(item.get("display_question", ""))):
                    violations.append(
                        f"PLAN_DIRECTION_PRESERVATION Q{item_id}: 观察记录的方向字段"
                        f"缺少与当前问题 {requested} 一致的明确等值条件"
                    )
            elif display_direction is not None:
                # A dependent display question may repeat the upstream
                # direction merely to identify "those entities".  That
                # polarity belongs to the earlier relation and must not be
                # forced onto the new relation of this atomic step.  Only an
                # upstream machine plan (not free-form root text) can prove
                # that the direction has already been scoped and preserved.
                inherited_direction = any(
                    formal_direction_by_id.get(dependency) == display_direction
                    for dependency in step_dependencies
                )
                directional_object_property = any(
                    MappingGroundedRepair._direction_signal(
                        " ".join(sorted(
                            getattr(
                                self,
                                "_plan_object_property_aliases",
                                {},
                            ).get(property_uri, set())
                        ))
                    ) == display_direction
                    for property_uri in properties
                )
                explicit_direction_constraint = bool(
                    (
                        datatype_properties
                        - getattr(self, "_plan_key_properties", set())
                    )
                    and formal_direction == display_direction
                )
                if (
                    not inherited_direction
                    and (
                        formal_direction != display_direction
                        or not (
                            directional_object_property
                            or explicit_direction_constraint
                        )
                    )
                ):
                    violations.append(
                        f"PLAN_DIRECTION_PRESERVATION Q{item_id}: 展示问题中的"
                        f"{display_direction}方向未由同方向 ObjectProperty 或"
                        "DatatypeProperty 条件写入机器计划"
                    )

            if not outputs:
                violations.append(
                    f"PLAN_OUTPUT_CLASS Q{item_id}: 未用返回语句明示写出本体类 QName"
                )
            for output_class in outputs:
                if not self._output_uses_canonical_qname(text, output_class):
                    violations.append(
                        f"PLAN_OUTPUT_QNAME Q{item_id}: 返回类 "
                        f"{self._local_name(output_class)} 未使用当前 OWL 的规范 QName"
                    )
            violations.extend(self._canonical_qname_violations(text, item_id))

            dependencies = [
                int(value)
                for value in item.get("dependencies", [])
                if str(value).lstrip("-").isdigit()
            ]
            upstream_outputs = {
                class_uri
                for dependency in dependencies
                for class_uri in outputs_by_id.get(dependency, [])
            }
            same_class_data_step = bool(
                dependencies
                and outputs
                and set(outputs).issubset(upstream_outputs)
                and datatype_properties
            )
            if dependencies and not properties and not same_class_data_step:
                violations.append(
                    f"PLAN_OBJECT_PROPERTY Q{item_id}: 依赖步骤未明示写出 ObjectProperty QName"
                )

            endpoint_classes = {
                class_uri
                for property_uri in properties
                for endpoint in getattr(
                    self,
                    "_plan_object_property_endpoints",
                    {},
                ).get(property_uri, set())
                for class_uri in endpoint
            }
            for output_class in outputs:
                if properties and output_class not in endpoint_classes:
                    violations.append(
                        f"PLAN_OUTPUT_ENDPOINT Q{item_id}: 返回类 "
                        f"{self._local_name(output_class)} 不在本步明示对象属性路径上"
                    )

            for property_uri in properties:
                local = self._local_name(property_uri)
                if not any(
                    self._plan_line_names_canonical_directed_edge(
                        text,
                        source_class,
                        property_uri,
                        target_class,
                    )
                    for source_class, target_class in getattr(
                        self,
                        "_plan_object_property_endpoints",
                        {},
                    ).get(property_uri, set())
                ):
                    violations.append(
                        f"PLAN_EDGE_DIRECTION Q{item_id}: {local} 未以规范 QName "
                        "写出 OWL domain -> property -> range 正向路径"
                    )

            for dependency in dependencies:
                dependency_outputs = outputs_by_id.get(dependency, [])
                if not dependency_outputs or not outputs:
                    continue
                handoff_candidates = self._dependency_handoff_candidates(
                    dependency_outputs,
                    outputs,
                    properties,
                )
                if not handoff_candidates:
                    violations.append(
                        f"PLAN_HANDOFF Q{item_id}: Q{dependency} 的所有返回类均无法"
                        "通过本步明示边连到当前新返回类。上游返回："
                        + ", ".join(self._plan_qname_by_uri.get(uri, uri) for uri in dependency_outputs)
                        + "；本步返回："
                        + ", ".join(self._plan_qname_by_uri.get(uri, uri) for uri in outputs)
                        + "；已声明边："
                        + (", ".join(self._plan_qname_by_uri.get(uri, uri) for uri in sorted(properties)) or "无")
                    )
                elif len(handoff_candidates) > 1:
                    violations.append(
                        f"PLAN_HANDOFF_AMBIGUOUS Q{item_id}: Q{dependency} 有多个可传递"
                        "返回类，单值依赖占位符无法唯一选择："
                        + ", ".join(
                            self._local_name(value)
                            for value in handoff_candidates
                        )
                    )

            if re.search(
                r"(?:完成|执行|处理).{0,12}(?:子任务|子查询|任务)"
                r".{0,12}(?:领域查询|查询)|"
                r"\b(?:complete|execute|perform)\b.{0,30}\b(?:domain query|subquery|task)\b",
                text,
                re.IGNORECASE,
            ):
                violations.append(f"PLAN_PLACEHOLDER Q{item_id}: 子查询是空占位句")

        violations.extend(self._detached_record_violations(
            subqueries, outputs_by_id, properties_by_id, datatype_by_id
        ))
        if len(subqueries) > 1:
            root_normalized = self._normalized_plan_sentence(question)
            for item in subqueries:
                if self._normalized_plan_sentence(item.get("question", "")) == root_normalized:
                    violations.append(
                        f"PLAN_ROOT_REPLAY Q{item.get('id')}: 多步计划的子查询不得整句复读原问题"
                    )

        # A per-node aggregate check cannot detect a more serious omission:
        # the model may silently drop the complete "how many" branch.  When
        # the user's root question explicitly requests a cardinality, at least
        # one planned node must retain that count intent in either its public
        # wording or its formal COUNT declaration.  This is request-local and
        # schema-neutral; it knows no benchmark question, relation, table or
        # expected value.  Rejecting the partial plan forces the existing
        # bounded structural replan instead of returning a plausible but
        # incomplete answer.
        if self._has_count_aggregation_intent(question):
            planned_count_intent = any(
                self._has_count_aggregation_intent(
                    str(item.get("display_question", "") or "")
                )
                or self._count_aggregation_fields(
                    str(item.get("question", "") or "")
                ) is not None
                for item in subqueries
            )
            if not planned_count_intent:
                violations.append(
                    "PLAN_REQUEST_COUNT_COVERAGE: 原问题明示要求数量，"
                    "但计划中没有任何 COUNT/GROUP BY 子任务"
                )

        # Explicit entity strings are extracted only from this request.  This
        # catches plans that silently drop a supplied name/code without using
        # any benchmark-specific vocabulary.
        # Only syntactically explicit literals are mandatory here.  A broad
        # capitalised-token heuristic mistakes sentence openers such as
        # ``After`` or ``Which`` for entity names.  Parentheses, quotation
        # marks and identifier-like codes provide request-local evidence
        # without a domain vocabulary.
        explicit_entities = list(self._quoted_values(question))
        for match in re.finditer(
            r"(?:\(|（)(?P<value>[^()（）]{2,80})(?:\)|）)",
            question or "",
        ):
            value = match.group("value").strip()
            if not re.search(r"[A-Za-z0-9]", value):
                continue
            # Parenthesised ranges/comparisons are formal numeric constraints,
            # not identity literals. Their numbers are preserved by the
            # numeric-condition contract instead of PLAN_ENTITY_PRESERVATION.
            numeric_condition = bool(
                re.search(
                    r"(?:[<>≤≥]=?\s*)?[+-]?\d+(?:\.\d+)?\s*"
                    r"(?:-|–|—|~|to\b|至|到)\s*"
                    r"[+-]?\d+(?:\.\d+)?",
                    value,
                    re.IGNORECASE,
                )
                # Chained comparisons such as ``0.2<p<0.21`` and labelled
                # scalar constraints such as ``P=0.19`` are numeric
                # conditions too.  They are checked by the numeric-condition
                # contract; treating the whole expression as an entity makes
                # a valid plan fail merely because it normalises the syntax.
                or re.fullmatch(
                    r"\s*(?:[A-Za-z][\w.-]*\s*)?"
                    r"(?:[<>≤≥]=?|=)\s*[+-]?\d+(?:\.\d+)?\s*",
                    value,
                    re.IGNORECASE,
                )
                or re.fullmatch(
                    r"\s*[+-]?\d+(?:\.\d+)?\s*"
                    r"(?:[<>≤≥]=?\s*[A-Za-z][\w.-]*\s*)+"
                    r"(?:[<>≤≥]=?\s*[+-]?\d+(?:\.\d+)?)?\s*",
                    value,
                    re.IGNORECASE,
                )
            )
            if numeric_condition:
                continue
            explicit_entities.append(value)
        explicit_entities.extend(
            match.group(0)
            for match in re.finditer(
                r"(?<![\w.-])[A-Za-z]{1,12}\d{3,}[A-Za-z0-9_-]*(?![\w.-])",
                question or "",
            )
        )
        # A bare number is not automatically an entity.  It becomes a
        # mandatory request literal only when the user's own syntax gives it
        # an identifier role (ID/identifier/code/编号/标识符).  This keeps
        # ordinary counts and thresholds out of entity preservation while
        # preventing retries from silently dropping inputs such as ``ID 42``.
        explicit_entities.extend(
            match.group("value")
            for match in re.finditer(
                r"(?:\b(?:id|identifier|code)\b|(?:编号|标识符|代码))"
                r"\s*(?:为|是|=|:|：|#)?\s*"
                r"(?P<value>\d+)(?![\w.-])",
                question or "",
                re.IGNORECASE,
            )
        )
        explicit_entities = list(dict.fromkeys(explicit_entities))
        combined_plan = "\n".join(
            str(item.get("question", "")) for item in subqueries
        ).casefold()
        for entity in explicit_entities:
            if entity.casefold() not in combined_plan:
                violations.append(
                    f"PLAN_ENTITY_PRESERVATION: 原问题明示实体 {entity!r} 未出现在计划中"
                )

        return list(dict.fromkeys(violations))

    def _plan_schema_words(self) -> set[str]:
        """Build a request-local exclusion lexicon for known input detection."""
        words: set[str] = set()
        for aliases in self._plan_class_aliases.values():
            words.update(aliases)
        for aliases in getattr(
            self,
            "_plan_object_property_aliases",
            {},
        ).values():
            for alias in aliases:
                words.add(alias.casefold())
                words.update(self._terms(alias))
        return words

    def _explicit_lookup_values(
        self,
        lookup_text: str,
        root_question: str,
    ) -> list[str]:
        """Find explicit instance text shared by a lookup and the root question.

        Values come only from the two request-local strings.  The OWL lexicon
        is used as an exclusion list, never as a source of instance values.
        """
        candidates = list(self._quoted_values(lookup_text))

        for match in re.finditer(
            r"(?:名为|名称为|称为|叫做|叫作)\s*[“\"']?"
            r"(?P<value>[^”\"'，。；;]{1,80})",
            lookup_text or "",
        ):
            value = re.split(
                r"(?:的(?:实体|身份|标识)|并(?:返回|输出)|且(?:返回|输出))",
                match.group("value"),
                maxsplit=1,
            )[0].strip()
            if value:
                candidates.append(value)

        for match in re.finditer(
            r"\b(?:named|called)\s+"
            r"(?P<value>[^,.;，。；]{1,80})",
            lookup_text or "",
            re.IGNORECASE,
        ):
            value = re.split(
                r"\b(?:in|under|with|for|from|by|during|after|before|"
                r"whose|that|which|returning|and\s+return)\b",
                match.group("value"),
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip(" \"'“”")
            if value:
                candidates.append(value)

        candidates.extend(
            SparQLGenerator._extract_explicit_entities(
                lookup_text,
                schema_words=self._plan_schema_words(),
            )
        )

        root = (root_question or "").casefold()
        schema_words = self._plan_schema_words()
        shared: list[str] = []
        for value in candidates:
            normalized = value.strip().casefold()
            if (
                len(normalized) < 2
                or normalized in schema_words
                or normalized not in root
            ):
                continue
            shared.append(value.strip())
        return list(dict.fromkeys(shared))

    @staticmethod
    def _is_causal_or_prepositional_input(
        question: str,
        value: str,
    ) -> bool:
        """Whether an explicit value is grammatically an input, not an answer."""
        root = (question or "").casefold()
        needle = (value or "").casefold()
        if not root or not needle:
            return False

        for occurrence in re.finditer(re.escape(needle), root):
            prefix = root[max(0, occurrence.start() - 90):occurrence.start()]
            suffix = root[occurrence.end():occurrence.end() + 50]
            if re.search(
                r"\b(?:by|after|following|under|with|from|through|via|using|for|"
                r"due\s+to|because\s+of|caused\s+by|induced\s+by|treated\s+with|"
                r"exposed\s+to|in\s+response\s+to|upon)\b"
                r"[^,.;?!，。；？！]{0,65}$",
                prefix,
                re.IGNORECASE,
            ):
                return True
            if re.search(
                r"(?:由|被|经|在|因|随|通过|由于|接受|给予|采用|使用|"
                r"作用于|暴露于)[^，。；？！]{0,36}$",
                prefix,
            ):
                return True
            if re.match(
                r"\s*(?:intervention|treatment|exposure|administration|"
                r"intake|condition|stimulation|perturbation|"
                r"[- ]?(?:induced|mediated|driven|caused))\b",
                suffix,
                re.IGNORECASE,
            ):
                return True
            if re.match(
                r"\s*(?:干预|处理|治疗|作用|暴露|摄入|给药|条件|刺激)"
                r"(?:后|下|中|引起|导致)?",
                suffix,
            ):
                return True
        return False

    def _class_is_causal_target_of_literal(
        self,
        question: str,
        class_uri: str,
        value: str,
    ) -> bool:
        """Whether ``class_uri`` is the target immediately before a cause.

        A phrase such as ``B entities induced by Known`` names ``Known`` as
        the source of a relation whose requested/intermediate target is B.
        Occasionally a plan instead filters B's own identity by ``Known``.
        Folding that lookup into the next B-to-C hop would erase the B answer
        stage and make the mistaken identity interpretation permanent.

        This guard uses only the current question and active OWL class aliases.
        It deliberately requires the class before a causal connector and the
        literal after it; a source class written after the literal (for example
        ``after Known A intervention``) is not protected and can still be
        folded normally.
        """
        root = question or ""
        needle = (value or "").strip()
        if not root or not needle:
            return False

        aliases = set(self._plan_class_aliases.get(class_uri, set()))
        aliases.update(self._terms(self._local_name(class_uri)))
        substantive = {
            alias.casefold()
            for alias in aliases
            if alias and alias.casefold() not in {"name", "result", "change"}
        }
        if not substantive:
            return False

        for occurrence in re.finditer(
            re.escape(needle),
            root,
            re.IGNORECASE,
        ):
            prefix = root[max(0, occurrence.start() - 180):occurrence.start()]
            connector = re.search(
                r"\b(?:induced\s+by|caused\s+by|driven\s+by|mediated\s+by|"
                r"following|after|under|in\s+response\s+to)\b"
                r"(?:\s+[A-Za-z][A-Za-z-]*){0,3}\s*$",
                prefix,
                re.IGNORECASE,
            )
            if connector is None:
                continue
            target_clause = prefix[:connector.start()]
            target_clause = re.split(
                r"[,.;?!\u3002\uff0c\uff1b\uff01\uff1f]",
                target_clause,
            )[-1]
            target_terms = self._terms(target_clause[-100:])
            if substantive & target_terms:
                return True
        return False

    def _find_known_input_identity_plan_violation(
        self,
        question: str,
        subqueries: list[dict],
    ) -> dict | None:
        """Prove the narrow multi-step shape that warrants one replan.

        Fail closed unless the active OWL proves a direct edge from the
        independently queried class to a new class in its sole consumer.
        """
        if (
            len(subqueries) < 2
            or not self._plan_class_aliases
            or not self._plan_direct_relations
        ):
            return None

        consumers: dict[int, list[int]] = {}
        for position, item in enumerate(subqueries):
            for dependency in item.get("dependencies", []):
                consumers.setdefault(int(dependency), []).append(position)

        for position in range(len(subqueries) - 1):
            lookup = subqueries[position]
            relation = subqueries[position + 1]
            lookup_id = int(lookup.get("id", position + 1))
            if lookup.get("dependencies") or consumers.get(lookup_id) != [position + 1]:
                continue
            if [int(value) for value in relation.get("dependencies", [])] != [lookup_id]:
                continue

            lookup_text = str(lookup.get("question", ""))
            if not re.search(
                r"(?:身份(?:值)?|标识(?:符)?|identity|identifier|\bkey\b)",
                lookup_text,
                re.IGNORECASE,
            ):
                continue
            if self._object_properties_mentioned_in_plan_line(lookup_text):
                continue

            lookup_classes = self._classes_mentioned_in_plan_line(lookup_text)
            if len(lookup_classes) != 1:
                continue
            source_class = lookup_classes[0]

            explicit_values = self._explicit_lookup_values(
                lookup_text,
                question,
            )
            if not any(
                self._is_causal_or_prepositional_input(question, value)
                for value in explicit_values
            ):
                continue
            if any(
                self._class_is_causal_target_of_literal(
                    question,
                    source_class,
                    value,
                )
                for value in explicit_values
            ):
                # The literal supplies the other endpoint of a missing
                # relation; this class remains a real answer/intermediate
                # stage and must not be replanned away as a known input.
                continue

            relation_text = str(relation.get("question", ""))
            relation_classes = set(
                self._classes_mentioned_in_plan_line(relation_text)
            )
            relation_classes.update(
                self._classes_explicitly_requested_in_plan_line(relation_text)
            )
            new_classes = relation_classes - {source_class}
            if not new_classes:
                continue

            named_properties = self._object_properties_mentioned_in_plan_line(
                relation_text
            )
            if named_properties:
                possible_edges = {
                    edge
                    for prop_uri in named_properties
                    for edge in self._plan_object_property_endpoints.get(
                        prop_uri,
                        set(),
                    )
                }
            else:
                possible_edges = self._plan_direct_relations
            if not any(
                (
                    (source_class == left and target == right)
                    or (source_class == right and target == left)
                )
                for left, right in possible_edges
                for target in new_classes
            ):
                continue

            return {
                "lookup_id": lookup_id,
                "consumer_id": int(relation.get("id", position + 2)),
            }
        return None

    def _identity_lookup_key_constraint(
        self,
        lookup_text: str,
        source_class: str,
        root_question: str,
    ) -> tuple[str, str] | None:
        """Recover a unique OWL-key condition from a data-only root lookup.

        This is the structured counterpart of the legacy quoted-name lookup
        collapse.  It accepts only one mentioned ``owl:hasKey`` property of
        the returned class and one literal explicitly present in the user's
        question.  Numeric values additionally require ID/code wording in the
        user question, so counts and thresholds cannot be reinterpreted as
        identities.
        """
        keys: set[str] = set()
        visited: set[str] = set()
        pending = [source_class]
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            keys.update(
                getattr(
                    self,
                    "_plan_class_key_properties",
                    {},
                ).get(current, set())
            )
            pending.extend(
                getattr(self, "_plan_class_parents", {}).get(
                    current,
                    set(),
                )
                - visited
            )
        mentioned = (
            self._datatype_properties_mentioned_in_plan_line(
                self._mask_quoted_plan_literals(lookup_text)
            )
            & keys
        )
        all_datatypes = self._datatype_properties_mentioned_in_plan_line(
            self._mask_quoted_plan_literals(lookup_text)
        )
        if len(mentioned) != 1 or all_datatypes != mentioned:
            return None
        key_uri = next(iter(mentioned))

        literal = (
            r'(?P<value>"(?:\\.|[^"\\])*"|'
            r"'(?:\\.|[^'\\])*'|"
            r"[-+]?\d+(?:\.\d+)?)"
        )
        key_qname = getattr(self, "_plan_qname_by_uri", {}).get(key_uri)
        class_qname = getattr(self, "_plan_qname_by_uri", {}).get(source_class)
        if (
            not key_qname
            or not class_qname
            or key_qname.startswith("<")
            or class_qname.startswith("<")
        ):
            return None

        assignment = re.search(
            rf"(?<![\w.-]){re.escape(key_qname)}(?![\w.-])\s*=\s*"
            + literal,
            lookup_text or "",
            re.IGNORECASE,
        )
        if assignment is None:
            condition = re.search(
                r"(?:字面量条件|条件|literal\s+conditions?|condition)"
                r"\s*[:：=]\s*"
                + literal
                + r"\s*(?=;；|[.。]|$)",
                lookup_text or "",
                re.IGNORECASE,
            )
            if condition is None:
                return None
            value = condition.group("value")
        else:
            value = assignment.group("value")

        plain_value = value.strip("\"'")
        root = root_question or ""
        if plain_value.casefold() not in root.casefold():
            return None
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", plain_value):
            identity_pattern = (
                r"(?:\b(?:id|identifier|code)\b|编号|标识符|代码)"
                r"\s*(?:为|是|=|:|：|#)?\s*"
                + re.escape(plain_value)
                + r"(?![\w.-])"
            )
            if not re.search(identity_pattern, root, re.IGNORECASE):
                return None
        return (
            f"constrain {class_qname} by {key_qname} = {value}",
            plain_value,
        )

    def _collapse_known_input_identity_steps(
        self,
        question: str,
        subqueries: list[dict],
    ) -> list[dict]:
        """Fold a redundant lookup of an explicitly supplied relation source.

        Some model responses turn a named input into an extra query (look up
        A's identity, then traverse A→B).  A supplied literal is already the
        scalar identity filter; querying it first changes neither the graph
        path nor the answer.  Collapse only when OWL proves that the following
        step connects A and B, the lookup has no dependencies, and no other
        step consumes it.  The rule reads no mappings, rows, question IDs or
        expected answers and fails closed whenever the structure is unclear.
        """
        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [int(value) for value in item.get("dependencies", [])],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        root = (question or "").casefold()
        changed = True
        while changed:
            changed = False
            consumers: dict[int, list[int]] = {}
            for position, item in enumerate(items):
                for dependency in item["dependencies"]:
                    consumers.setdefault(dependency, []).append(position)

            for index in range(len(items) - 1):
                lookup = items[index]
                relation = items[index + 1]
                lookup_id = lookup["id"]
                if lookup["dependencies"] or consumers.get(lookup_id) != [index + 1]:
                    continue
                if relation["dependencies"] != [lookup_id]:
                    continue
                lookup_text = lookup["question"]
                has_identity_word = bool(re.search(
                    r"(?:身份(?:值)?|标识(?:符)?|identity|identifier|\bkey\b)",
                    lookup_text,
                    re.IGNORECASE,
                ))
                if self._object_properties_mentioned_in_plan_line(lookup_text):
                    # A node that already traverses a business edge is a real
                    # answer/intermediate stage, never a data-only identity
                    # lookup that can be folded away.
                    continue

                mentioned_lookup_classes = (
                    self._classes_mentioned_in_plan_line(lookup_text)
                )
                explicit_lookup_classes = (
                    self._ordered_explicit_output_classes(lookup_text)
                )
                output_classes = self._classes_explicitly_requested_in_plan_line(
                    relation["question"]
                )
                relation_classes = set(
                    self._classes_mentioned_in_plan_line(relation["question"])
                )
                if len(output_classes) != 1:
                    continue
                output_class = output_classes[0]
                quoted = self._quoted_values(lookup_text)
                quoted_input = bool(
                    has_identity_word
                    and quoted
                    and any(value.casefold() in root for value in quoted)
                )
                # Keep the legacy named-entity collapse's stricter class
                # reading: after one fold, the merged relation text mentions
                # both endpoints and must not be folded into its own consumer
                # a second time.  Structured key lookups instead use their one
                # explicit returned class, because subclass labels can create
                # harmless lexical aliases in the same line.
                if quoted_input:
                    if len(mentioned_lookup_classes) != 1:
                        continue
                    source_class = mentioned_lookup_classes[0]
                    key_constraint = None
                else:
                    if len(explicit_lookup_classes) != 1:
                        continue
                    source_class = explicit_lookup_classes[0]
                    key_constraint = self._identity_lookup_key_constraint(
                        lookup_text,
                        source_class,
                        question,
                    )
                if key_constraint is None and not quoted_input:
                    continue
                if any(
                    self._class_is_causal_target_of_literal(
                        question,
                        source_class,
                        value,
                    )
                    for value in (
                        quoted
                        if key_constraint is None
                        else [key_constraint[1]]
                    )
                ):
                    continue
                if output_class not in relation_classes:
                    continue
                if source_class in relation_classes:
                    if (
                        (source_class, output_class)
                        not in self._plan_direct_relations
                        and (output_class, source_class)
                        not in self._plan_direct_relations
                    ):
                        continue
                else:
                    # Splitting a collapsed two-hop plan can leave the
                    # relation clause without spelling its known source class
                    # again.  Accept that omission only when the clause names
                    # one or more current OWL ObjectProperties and every
                    # declared endpoint pair uniquely proves the same
                    # source/output class pair.  Missing or competing endpoint
                    # evidence fails closed.
                    named_properties = self._object_properties_mentioned_in_plan_line(
                        relation["question"]
                    )
                    endpoint_pairs = {
                        frozenset((left, right))
                        for property_uri in named_properties
                        for left, right in self._plan_object_property_endpoints.get(
                            property_uri,
                            set(),
                        )
                    }
                    if endpoint_pairs != {
                        frozenset((source_class, output_class))
                    }:
                        continue

                constraints = (
                    key_constraint[0]
                    if key_constraint is not None
                    else self._known_input_constraint_text(lookup_text)
                )
                relation["question"] = (
                    "将下列已知实体条件仅作为本步关系的筛选起点，不单独返回该实体："
                    f"{constraints}。{relation['question']}"
                )
                relation["dependencies"] = []
                del items[index]
                changed = True
                break

        id_map = {item["id"]: index for index, item in enumerate(items, start=1)}
        return [
            {
                "id": index,
                "question": item["question"],
                "dependencies": [
                    id_map[value]
                    for value in item["dependencies"]
                    if value in id_map
                ],
            }
            for index, item in enumerate(items, start=1)
        ]

    def _property_refines_inverse(
        self,
        specific_property: str,
        broad_property: str,
    ) -> bool:
        """Whether OWL proves ``specific`` entails the inverse of ``broad``."""
        parents = getattr(self, "_plan_object_property_parents", {})
        inverses = set(
            getattr(self, "_plan_object_property_inverses", {}).get(
                broad_property,
                set(),
            )
        )
        if not inverses:
            return False

        closure: set[str] = set()
        pending = [specific_property]
        while pending:
            current = pending.pop()
            if current in closure:
                continue
            closure.add(current)
            pending.extend(parents.get(current, set()) - closure)
        return bool(closure & inverses)

    def _property_refines_direct(
        self,
        specific_property: str,
        broad_property: str,
    ) -> bool:
        """Whether ``specific`` is formally below ``broad`` in RDFS."""
        parents = getattr(self, "_plan_object_property_parents", {})
        closure: set[str] = set()
        pending = [specific_property]
        while pending:
            current = pending.pop()
            if current in closure:
                continue
            closure.add(current)
            pending.extend(parents.get(current, set()) - closure)
        return broad_property in closure

    def _collapse_entailed_inverse_refinement_steps(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Remove a broad edge immediately superseded by its OWL refinement.

        The rewrite requires a linear dependency, reversed domain/range pairs,
        an ``owl:inverseOf`` plus ``rdfs:subPropertyOf`` entailment, identical
        endpoint outputs, and an upstream step exposing exactly the broad
        edge's source class.  The broad step must also expose that source as
        its first requested identity (the dependency hand-off contract), while
        the specific step must spell out its directed OWL edge.  Thus the
        directional edge can consume the original upstream identity without
        guessing any entity or answer.
        """
        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        changed = True
        while changed:
            changed = False
            consumers: dict[int, list[int]] = {}
            by_id = {item["id"]: item for item in items}
            for position, item in enumerate(items):
                for dependency in item["dependencies"]:
                    consumers.setdefault(dependency, []).append(position)

            for position in range(len(items) - 1):
                broad_step = items[position]
                specific_step = items[position + 1]
                broad_id = broad_step["id"]
                if (
                    not broad_step["dependencies"]
                    or consumers.get(broad_id) != [position + 1]
                    or specific_step["dependencies"] != [broad_id]
                ):
                    continue

                broad_properties = self._object_properties_mentioned_in_plan_line(
                    broad_step["question"]
                )
                specific_properties = self._object_properties_mentioned_in_plan_line(
                    specific_step["question"]
                )
                if len(broad_properties) != 1 or len(specific_properties) != 1:
                    continue
                broad_property = next(iter(broad_properties))
                specific_property = next(iter(specific_properties))
                if not self._property_refines_inverse(
                    specific_property,
                    broad_property,
                ):
                    continue

                endpoints = getattr(
                    self,
                    "_plan_object_property_endpoints",
                    {},
                )
                broad_edges = endpoints.get(broad_property, set())
                specific_edges = endpoints.get(specific_property, set())
                if len(broad_edges) != 1 or len(specific_edges) != 1:
                    continue
                broad_source, broad_target = next(iter(broad_edges))
                specific_source, specific_target = next(iter(specific_edges))
                if (specific_source, specific_target) != (
                    broad_target,
                    broad_source,
                ):
                    continue
                if not self._plan_line_names_directed_edge(
                    specific_step["question"],
                    specific_source,
                    specific_property,
                    specific_target,
                ):
                    continue

                endpoint_classes = {broad_source, broad_target}
                broad_outputs = set(
                    self._classes_explicitly_requested_in_plan_line(
                        broad_step["question"]
                    )
                )
                specific_outputs = set(
                    self._classes_explicitly_requested_in_plan_line(
                        specific_step["question"]
                    )
                )
                if (
                    broad_outputs != endpoint_classes
                    or specific_outputs != endpoint_classes
                ):
                    continue

                # The first entity output is the only value transferred to a
                # dependent step.  If the broad step puts broad_target first,
                # the specific step consumes that newly discovered endpoint;
                # removing the broad step would silently replace it with the
                # upstream broad_source identity.  Preserve the plan in that
                # case even though the two properties are OWL inverses.
                ordered_broad_outputs = [
                    class_uri
                    for class_uri in self._ordered_explicit_output_classes(
                        broad_step["question"]
                    )
                    if class_uri in endpoint_classes
                ]
                if (
                    not ordered_broad_outputs
                    or ordered_broad_outputs[0] != broad_source
                ):
                    continue

                upstream_steps = [
                    by_id.get(dependency)
                    for dependency in broad_step["dependencies"]
                ]
                if any(item is None for item in upstream_steps):
                    continue
                upstream_outputs = {
                    class_uri
                    for upstream in upstream_steps
                    for class_uri in self._classes_explicitly_requested_in_plan_line(
                        upstream["question"]
                    )
                }
                if upstream_outputs & endpoint_classes != {broad_source}:
                    continue

                specific_step["dependencies"] = list(
                    broad_step["dependencies"]
                )
                del items[position]
                changed = True
                break

        id_map = {item["id"]: index for index, item in enumerate(items, start=1)}
        return [
            {
                "id": index,
                "question": item["question"],
                "dependencies": [
                    id_map[value]
                    for value in item["dependencies"]
                    if value in id_map
                ],
            }
            for index, item in enumerate(items, start=1)
        ]

    def _refine_directional_inverse_relation_steps(
        self,
        root_question: str,
        subqueries: list[dict],
    ) -> list[dict]:
        """Refine one neutral inverse relation from formal OWL and request text.

        A planner can select a neutral ``A -> broad -> B`` property even when
        the root question explicitly asks for an increase/decrease refinement
        represented in OWL in the reverse direction.  Rewriting is permitted
        only when the current step has one upstream endpoint, one requested
        output endpoint, and exactly one direction-matching subproperty of an
        ``owl:inverseOf`` property.  Numeric conditions fail closed.  Quoted
        values are absorbable only when every value has the same unambiguous
        direction as the request and the selected OWL refinement; any other
        explicit literal also fails closed.  All classes and predicates come
        from this request's OWL; no data row, entity name, question id or
        expected answer participates.
        """
        if not root_question or not subqueries:
            return subqueries

        # Reuse the one schema-neutral direction classifier used by mapping
        # repair so planning and execution cannot silently disagree about
        # ordinary increase/decrease language.
        from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        by_id = {item["id"]: item for item in items}
        endpoints = getattr(self, "_plan_object_property_endpoints", {})

        def direction_near_class(class_uri: str) -> str | None:
            """Read polarity from a small request-local window near a class.

            A compound question can mention an upstream increase and a
            downstream decrease in the same comma clause.  When the whole
            question is therefore ambiguous, the newly returned OWL class is
            a formal anchor for the downstream relation.  Aliases come only
            from this request's active OWL and the window contains ordinary
            surrounding words; no entity or benchmark vocabulary is used.
            """
            aliases = {
                alias.casefold()
                for alias in getattr(self, "_plan_class_aliases", {}).get(
                    class_uri,
                    set(),
                )
                if len(alias) >= 3
                and alias.casefold() not in {"name", "result", "change"}
            }
            if not aliases:
                return None
            words = list(re.finditer(
                r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*|[\u3400-\u9fff]+",
                root_question,
            ))
            signals: set[str] = set()
            for index, word in enumerate(words):
                token = word.group(0).casefold()
                ordinary_forms = {token}
                if token.endswith("s") and len(token) > 3:
                    ordinary_forms.add(token[:-1])
                if aliases.isdisjoint(ordinary_forms):
                    continue
                start = words[max(0, index - 6)].start()
                end = words[min(len(words) - 1, index + 4)].end()
                signal = MappingGroundedRepair._direction_signal(
                    root_question[start:end]
                )
                if signal is not None:
                    signals.add(signal)
            return next(iter(signals)) if len(signals) == 1 else None

        for item in items:
            if not item["dependencies"]:
                continue
            text = item["question"]
            # Rebuilding a clean formal edge must never erase an ordinary
            # numeric condition.  A directional quoted phrase is considered
            # later, only after the OWL refinement direction is proved.
            if re.search(
                r"(?:[<>]=?|=)\s*\d|(?<![\w:])\d+(?:\.\d+)?(?!\w)",
                text,
            ):
                continue
            quoted_values = self._quoted_values(text)

            named_properties = self._object_properties_mentioned_in_plan_line(
                text
            )
            if len(named_properties) == 1:
                broad_property = next(iter(named_properties))
            elif len(named_properties) == 2:
                first_property, second_property = sorted(named_properties)
                first_edges = endpoints.get(first_property, set())
                second_edges = endpoints.get(second_property, set())
                formally_inverse = (
                    second_property
                    in getattr(
                        self,
                        "_plan_object_property_inverses",
                        {},
                    ).get(first_property, set())
                )
                reversed_endpoints = (
                    len(first_edges) == 1
                    and len(second_edges) == 1
                    and next(iter(first_edges))
                    == tuple(reversed(next(iter(second_edges))))
                )
                if not (formally_inverse and reversed_endpoints):
                    continue
                # The two names describe one traversal in opposite lexical
                # directions (often "P inverse, i.e. inverseOf(P)").  Either
                # formal representative yields the same directional child;
                # choose a stable one and continue with the ordinary proof.
                broad_property = first_property
            else:
                continue
            broad_edges = endpoints.get(broad_property, set())
            if len(broad_edges) != 1:
                continue
            broad_source, broad_target = next(iter(broad_edges))

            outputs = set(
                self._classes_explicitly_requested_in_plan_line(text)
            )
            upstream_steps = [
                by_id.get(dependency) for dependency in item["dependencies"]
            ]
            if any(upstream is None for upstream in upstream_steps):
                continue
            upstream_outputs = {
                class_uri
                for upstream in upstream_steps
                for class_uri in self._classes_explicitly_requested_in_plan_line(
                    upstream["question"]
                )
            }
            endpoint_upstream = upstream_outputs & {broad_source, broad_target}
            new_endpoint_outputs = (
                outputs - upstream_outputs
            ) & {broad_source, broad_target}
            if (
                len(endpoint_upstream) != 1
                or len(new_endpoint_outputs) != 1
            ):
                continue
            upstream_class = next(iter(endpoint_upstream))
            output_class = next(iter(new_endpoint_outputs))
            if upstream_class == output_class:
                continue

            direction_context = (
                MappingGroundedRepair.direction_context_without_upstream_literals(
                    root_question,
                    [upstream["question"] for upstream in upstream_steps],
                )
            )
            # A colon commonly introduces a list of pathway/product titles.
            # Direction words inside such proper names (for example,
            # "inhibitor resistance") do not describe the preceding
            # gene—microbiota edge.  Scope the fallback polarity to the request
            # clause before that list; endpoint-local evidence below can still
            # refine a relation when the current clause truly states a
            # direction.
            direction_context = (
                MappingGroundedRepair.direction_context_before_enumeration(
                    direction_context
                )
            )
            requested_direction = MappingGroundedRepair._direction_signal(
                direction_context
            )
            anchored_direction = direction_near_class(output_class)
            if requested_direction is None:
                requested_direction = anchored_direction
            elif (
                anchored_direction is not None
                and anchored_direction != requested_direction
            ):
                # Conflicting whole-question and endpoint-local evidence is
                # genuinely ambiguous, so keep the neutral relation.
                continue
            broad_direction = MappingGroundedRepair._direction_signal(
                " ".join(sorted(
                    getattr(self, "_plan_object_property_aliases", {}).get(
                        broad_property,
                        set(),
                    )
                ))
            )
            if requested_direction is None or broad_direction is not None:
                continue

            # A direction explicitly local to this step outranks the broader
            # root wording.  Mask any repeated upstream literal clause first;
            # then an opposite local direction makes the rewrite ambiguous
            # and therefore leaves the plan untouched.
            local_direction = MappingGroundedRepair._direction_signal(
                MappingGroundedRepair.direction_context_without_upstream_literals(
                    text,
                    [upstream["question"] for upstream in upstream_steps],
                )
            )
            if (
                local_direction is not None
                and local_direction != requested_direction
            ):
                continue

            refinements: list[tuple[str, str, str]] = []
            for candidate, aliases in getattr(
                self,
                "_plan_object_property_aliases",
                {},
            ).items():
                candidate_edges = endpoints.get(candidate, set())
                if candidate == broad_property or len(candidate_edges) != 1:
                    continue
                candidate_source, candidate_target = next(iter(candidate_edges))
                same_endpoints = (candidate_source, candidate_target) == (
                    broad_source,
                    broad_target,
                )
                reverse_endpoints = (candidate_source, candidate_target) == (
                    broad_target,
                    broad_source,
                )
                if not (
                    (
                        same_endpoints
                        and self._property_refines_direct(candidate, broad_property)
                    )
                    or (
                        reverse_endpoints
                        and self._property_refines_inverse(candidate, broad_property)
                    )
                ):
                    continue
                if {candidate_source, candidate_target} != {
                    output_class,
                    upstream_class,
                }:
                    continue
                if MappingGroundedRepair._direction_signal(
                    " ".join(sorted(aliases))
                ) == requested_direction:
                    refinements.append(
                        (candidate, candidate_source, candidate_target)
                    )
            if len(refinements) != 1:
                continue

            specific_property, specific_source, specific_target = refinements[0]
            quoted_directions = [
                MappingGroundedRepair._direction_signal(value)
                for value in quoted_values
            ]
            if quoted_values and any(
                direction != requested_direction
                for direction in quoted_directions
            ):
                # A non-direction literal (None), an ambiguous phrase (None),
                # or an opposite direction is an independent condition.  It
                # cannot be discarded merely because a narrower edge exists.
                continue
            broad_local = self._local_name(broad_property)
            occurrence = re.search(
                rf"(?<![\w.-])(?P<prefix>[A-Za-z_]\w*:)?"
                rf"{re.escape(broad_local)}(?![\w.-])",
                text,
                re.IGNORECASE,
            )
            # The relation may have been recognized through an RDFS label.
            # Without an exact local-name token there is no lossless textual
            # substitution, so fail closed instead of adding a second edge.
            if occurrence is None:
                continue
            prefix = occurrence.group("prefix") or "ont:"

            def qname(uri: str) -> str:
                return f"{prefix}{self._local_name(uri)}"

            item["question"] = (
                f"Return identity values of {qname(output_class)}; traverse "
                f"{qname(specific_source)} -> {qname(specific_property)} -> "
                f"{qname(specific_target)}; constrain the {qname(upstream_class)} "
                "identity with the declared upstream dependency."
            )
        return items

    def _prune_redundant_ancestor_identity_roundtrip_leaves(
        self,
        subqueries: list[dict],
    ) -> list[dict]:
        """Remove a constraint-free leaf that only replays an ancestor identity.

        Direction refinement can make a parent step consume an already known
        endpoint ``A`` through a directed OWL edge and return the newly found
        endpoint ``B``.  A model may then emit a leaf that traverses the exact
        same directed edge from ``B`` merely to return ``A`` again.  That leaf
        adds neither an answer identity nor a restriction to the parent; it is
        a redundant round trip through an identity that an ancestor already
        exposed.

        The proof deliberately uses only the request-local plan and OWL:

        * both steps explicitly spell the same uniquely directed ObjectProperty;
        * the parent introduces one endpoint while its ancestors expose the other;
        * the leaf returns only that ancestor endpoint and has no consumers;
        * the leaf names no datatype property, literal, numeric/comparison value,
          or independent condition marker.

        Any ambiguity fails closed.  In particular, a parallel leaf that returns
        a genuinely new class, or a linear step that carries a new condition, is
        preserved.  No mapping row, entity value, question id, or expected answer
        participates in this rewrite.
        """
        if not subqueries or not getattr(
            self,
            "_plan_object_property_endpoints",
            {},
        ):
            return subqueries

        items = [
            {
                "id": int(item.get("id", index)),
                "question": str(item.get("question", "")),
                "dependencies": [
                    int(value) for value in item.get("dependencies", [])
                ],
            }
            for index, item in enumerate(subqueries, start=1)
        ]
        by_id = {item["id"]: item for item in items}
        consumers: dict[int, list[int]] = {}
        for item in items:
            for dependency in item["dependencies"]:
                consumers.setdefault(dependency, []).append(item["id"])

        output_cache: dict[int, set[str]] = {}

        def outputs(item: dict) -> set[str]:
            item_id = int(item["id"])
            if item_id not in output_cache:
                output_cache[item_id] = set(
                    self._classes_explicitly_requested_in_plan_line(
                        item["question"]
                    )
                )
            return output_cache[item_id]

        def ancestor_outputs(dependency_ids: list[int]) -> set[str]:
            found: set[str] = set()
            pending = list(dependency_ids)
            visited: set[int] = set()
            while pending:
                dependency_id = pending.pop()
                if dependency_id in visited:
                    continue
                visited.add(dependency_id)
                dependency = by_id.get(dependency_id)
                if dependency is None:
                    continue
                found.update(outputs(dependency))
                pending.extend(dependency["dependencies"])
            return found

        def has_independent_constraint(
            text: str,
            output_classes: set[str],
        ) -> bool:
            # Step-number references are dependency syntax, not numeric query
            # conditions.  Remove them before checking for actual numbers.
            without_step_refs = re.sub(
                r"\b(?:step|subquery)\s*#?\s*\d+\b|"
                r"\u7b2c\s*\d+\s*\u6b65|<<SUBQUERY_\d+>>",
                " ",
                text or "",
                flags=re.IGNORECASE,
            )
            if self._quoted_values(without_step_refs):
                return True
            mentioned_datatypes = (
                self._datatype_properties_mentioned_in_plan_line(
                    without_step_refs
                )
            )
            identity_keys: set[str] = set()
            for class_uri in output_classes:
                identity_keys.update(
                    self._inherited_plan_key_properties(class_uri)
                )
            # Re-projecting the declared owl:hasKey of the replayed class is
            # dependency plumbing, not an independent business constraint.
            # Any non-key datatype property still makes the step meaningful
            # and therefore prevents pruning.
            if mentioned_datatypes - identity_keys:
                return True
            if re.search(
                r"(?<![\w:])[-+]?\d+(?:\.\d+)?(?![\w])",
                without_step_refs,
            ):
                return True
            return bool(re.search(
                r"\b(?:filter|where|having|condition|constraint|qualifier|"
                r"threshold|range|except|without|unless|before|after|during)\b|"
                r"\u7b5b\u9009|\u6761\u4ef6|\u9650\u5b9a|\u9608\u503c|"
                r"\u8303\u56f4|\u6bd4\u8f83|\u9664\u5916|\u4e0d\u542b|"
                r"\u4e4b\u524d|\u4e4b\u540e|\u671f\u95f4",
                without_step_refs,
                re.IGNORECASE,
            ))

        removable_ids: set[int] = set()
        for replay in items:
            replay_id = replay["id"]
            if len(replay["dependencies"]) != 1 or consumers.get(replay_id):
                continue
            parent = by_id.get(replay["dependencies"][0])
            if parent is None or not parent["dependencies"]:
                continue

            parent_properties = self._object_properties_mentioned_in_plan_line(
                parent["question"]
            )
            replay_properties = self._object_properties_mentioned_in_plan_line(
                replay["question"]
            )
            if (
                len(parent_properties) != 1
                or replay_properties != parent_properties
            ):
                continue
            property_uri = next(iter(parent_properties))
            endpoint_pairs = getattr(
                self,
                "_plan_object_property_endpoints",
                {},
            ).get(property_uri, set())
            if len(endpoint_pairs) != 1:
                continue
            source_class, target_class = next(iter(endpoint_pairs))
            if not self._plan_line_names_directed_edge(
                parent["question"].rstrip(" .\u3002!?\uff01\uff1f"),
                source_class,
                property_uri,
                target_class,
            ) or not self._plan_line_names_directed_edge(
                replay["question"].rstrip(" .\u3002!?\uff01\uff1f"),
                source_class,
                property_uri,
                target_class,
            ):
                continue

            parent_outputs = outputs(parent)
            replay_outputs = outputs(replay)
            if len(parent_outputs) != 1 or len(replay_outputs) != 1:
                continue
            introduced_class = next(iter(parent_outputs))
            replayed_class = next(iter(replay_outputs))
            if (
                introduced_class == replayed_class
                or {introduced_class, replayed_class}
                != {source_class, target_class}
            ):
                continue

            available_before_parent = ancestor_outputs(parent["dependencies"])
            if (
                replayed_class not in available_before_parent
                or introduced_class in available_before_parent
            ):
                continue
            if has_independent_constraint(
                replay["question"],
                replay_outputs,
            ):
                continue
            removable_ids.add(replay_id)

        if not removable_ids:
            return subqueries

        retained = [item for item in items if item["id"] not in removable_ids]
        id_map = {item["id"]: index for index, item in enumerate(retained, start=1)}
        return [
            {
                "id": index,
                "question": item["question"],
                "dependencies": [
                    id_map[value]
                    for value in item["dependencies"]
                    if value in id_map
                ],
            }
            for index, item in enumerate(retained, start=1)
        ]

    def _normalize_plan(self, question: str, subqueries: list[dict]) -> list[dict]:
        """Apply formally proven plan rewrites after the candidate is admitted."""
        normalized = self._split_collapsed_ontology_targets(subqueries)
        collapsed = self._collapse_known_input_identity_steps(question, normalized)
        inverse_collapsed = self._collapse_entailed_inverse_refinement_steps(
            collapsed
        )
        refined = self._refine_directional_inverse_relation_steps(
            question,
            inverse_collapsed,
        )
        roundtrip_pruned = (
            self._prune_redundant_ancestor_identity_roundtrip_leaves(refined)
        )
        linked_atomic = self._collapse_linked_same_source_sibling_steps(
            question,
            roundtrip_pruned
        )
        source_atomic = self._collapse_same_source_executable_chain_steps(
            linked_atomic
        )
        tail_rebalanced = self._rebalance_cross_source_tail_chain(
            source_atomic
        )
        bridge_internalized = self._internalize_same_source_bridge_projection(
            tail_rebalanced
        )
        dependency_trimmed = (
            self._trim_redundant_ancestor_path_from_dependency_step(
                bridge_internalized
            )
        )
        if len(normalized) != len(subqueries):
            print("🧬 本体计划契约：已拆分一个包含多个直接相关输出类的子查询")
        if len(collapsed) != len(normalized):
            print("🧬 本体计划契约：已合并一个由问题显式给出的冗余身份查询")
        if len(roundtrip_pruned) != len(refined):
            print("🧬 本体计划契约：已删除一个无新条件的祖先身份往返叶步骤")
        if len(source_atomic) != len(roundtrip_pruned):
            print("🧬 物理源计划契约：已合并一条同源可执行的多跳桥接链")
        if tail_rebalanced != source_atomic:
            print("🧬 物理源计划契约：已将跨源尾链在唯一可执行桥接处重新分段")
        if bridge_internalized != tail_rebalanced:
            print("🧬 物理源计划契约：已将同源链中间类限定为内部桥接，不作为跨源输出")
        if dependency_trimmed != bridge_internalized:
            print("🧬 联邦计划契约：已删除上游已完成的祖先路径，仅保留当前直接边")
        return dependency_trimmed

    def _plan_log_structure(self, steps: list[dict]) -> list[dict]:
        """Log only schema terms and dependencies, never prompts, literals or data."""
        def labels(uris):
            return [self._plan_qname_by_uri.get(uri, uri) for uri in uris]

        structure = []
        for step in steps:
            text = self._mask_quoted_plan_literals(str(step.get("question", "")))
            structure.append({
                "step": step.get("id"),
                "requires": step.get("dependencies", []),
                "outputs": labels(self._ordered_explicit_output_classes(text)),
                "object_properties": labels(sorted(self._object_properties_mentioned_in_plan_line(text))),
                "data_properties": labels(sorted(self._datatype_properties_mentioned_in_plan_line(text))),
            })
        return structure

    def get_subqueries(self, question):
        """Return a fully validated and normalized dependency plan.

        A bad model response is never treated as an executable empty-result
        query.  Each bounded retry is parsed and checked from scratch; after
        the retry budget, the workflow fails before SPARQL generation or any
        database access.
        """
        candidate_text = self.decompose_query(question)
        retry_limit = max(0, int(getattr(self, "MAX_CONTRACT_RETRIES", 2)))

        for attempt in range(retry_limit + 1):
            subqueries, parse_errors = self._parse_subquery_candidate(
                candidate_text
            )
            diagnostics = logging.getLogger(__name__)
            if diagnostics.isEnabledFor(logging.INFO):
                candidate_structure = self._plan_log_structure(subqueries)
            if not parse_errors:
                subqueries = self._normalize_unique_owl_datatype_qnames(
                    subqueries
                )
            display_candidate = subqueries
            # 这两项改写都有当前 OWL 的唯一性证明，且本身就是
            # 形式契约修复。在终检之前执行，避免“只有先通过才能
            # 修复”的死循环；解析失败时仍直接重试，不猜测结构。
            if not parse_errors:
                display_by_id = {
                    int(item.get("id", index)): str(
                        item.get("display_question", "") or ""
                    )
                    for index, item in enumerate(subqueries, start=1)
                }
                subqueries = self._repair_unique_display_direction_property(
                    subqueries,
                    question,
                )
                subqueries = self._repair_unrequested_directional_property(
                    subqueries,
                    question,
                )
                subqueries = self._repair_unique_display_direction_qualifier(
                    subqueries
                )
                subqueries = self._refine_directional_inverse_relation_steps(
                    question,
                    subqueries,
                )
                for index, item in enumerate(subqueries, start=1):
                    item["display_question"] = display_by_id.get(
                        int(item.get("id", index)),
                        "",
                    )
                subqueries = self._repair_unique_missing_directed_paths(
                    subqueries
                )
                subqueries = self._repair_unique_missing_output_classes(
                    subqueries
                )
                subqueries = self._normalize_root_identity_conditions(
                    subqueries,
                    question,
                )
                subqueries = self._partition_root_cross_source_relation_paths(
                    subqueries,
                    question,
                )
                subqueries = self._repair_descendant_owned_datatype_payloads(
                    subqueries
                )
                subqueries = self._partition_complex_native_identity_payloads(
                    subqueries,
                    question,
                )
                subqueries = self._repair_unique_count_aggregations(
                    subqueries
                )
                subqueries = self._partition_dependent_relational_branches(
                    subqueries
                )
                subqueries = self._rewrite_unique_dependent_inverse_enrichments(
                    subqueries
                )
                subqueries = self._trim_repeated_relation_attribute_steps(
                    subqueries
                )
                subqueries = self._split_cross_source_datatype_enrichments(
                    subqueries,
                    question,
                )
                subqueries = self._merge_same_source_data_relation_siblings(
                    subqueries
                )
                subqueries = self._merge_same_source_identity_enrichment_children(
                    subqueries,
                    question,
                )
                subqueries = self._prune_unrequested_same_class_payload_leaves(
                    subqueries,
                    question,
                )
                subqueries = self._order_parallel_requested_leaves(
                    subqueries,
                    question,
                )
                subqueries = self._repair_dependency_handoff_exports(
                    subqueries
                )
                subqueries = (
                    self._prune_unrequested_auxiliary_identifier_projections(
                        subqueries,
                        question,
                    )
                )
            violations = self._validate_plan_contract(
                question,
                subqueries,
                parse_errors=parse_errors,
            )
            identity_violation = self._find_known_input_identity_plan_violation(
                question,
                subqueries,
            )
            if identity_violation is not None:
                violations.append(
                    "PLAN_KNOWN_INPUT_IDENTITY: 已知输入被误建为无边身份步骤"
                )

            normalized: list[dict] | None = None
            if not violations:
                normalized = self._normalize_plan(question, subqueries)
                # Normalization may split one cross-source node into new
                # dependency steps.  Re-run the same OWL-unique export repair
                # on that final DAG, otherwise a newly introduced consumer can
                # request an identity the upstream step does not project.
                normalized = self._repair_dependency_handoff_exports(normalized)
                normalized = (
                    self._prune_unrequested_auxiliary_identifier_projections(
                        normalized,
                        question,
                    )
                )
                violations = self._validate_plan_contract(
                    question,
                    normalized,
                )
            if diagnostics.isEnabledFor(logging.INFO):
                diagnostics.info(
                    "plan_contract attempt=%s candidate=%s checked=%s violations=%s",
                    attempt + 1, candidate_structure,
                    self._plan_log_structure(normalized if normalized is not None else subqueries),
                    [self._mask_quoted_plan_literals(str(error)) for error in violations],
                )
            if not violations and normalized is not None:
                contracted_plan = self._annotate_execution_output_classes(
                    self._annotate_expected_output_classes(normalized)
                )
                visible_plan = self._attach_display_questions(
                    contracted_plan,
                    display_candidate,
                    root_question=question,
                )
                return visible_plan

            violations = list(dict.fromkeys(violations))
            if attempt >= retry_limit:
                detail = "；".join(violations[:8])
                raise PlanContractError(
                    f"查询规划在 {attempt + 1} 次尝试后仍未通过形式契约：{detail}"
                )

            self._pending_plan_contract_violations = tuple(violations)
            print(
                "🧬 查询规划契约未通过，已拦截本次 SPARQL 生成；"
                f"正在进行第 {attempt + 1} 次重规划"
            )
            for violation in violations:
                print(f"  - {violation}")
            candidate_text = self._retry_structurally_invalid_plan(
                question,
                candidate_text,
            )

        raise PlanContractError("查询规划未通过形式契约")


class SparQLGenerator:
    # This is a generation transport contract, not semantic Rule 1--6 repair.
    # Every mode receives at most two fresh model attempts before the query is
    # rejected prior to physical routing.
    MAX_EXECUTABLE_GENERATION_RETRIES = 2

    def __init__(
        self,
        llm,
        ontology_path=None,
        *,
        allow_generation_repair: bool = True,
        strict_switch_isolation: bool = False,
    ):
        self.llm = llm
        self.ontology = Graph()
        self.has_ontology = ontology_path is not None
        self.allow_generation_repair = allow_generation_repair
        if self.has_ontology:
            try:
                self.ontology.parse(ontology_path)
                print(f"✅ 成功加载本体文件: {ontology_path}")
            except Exception as e:
                raise RuntimeError(f"本体已启用，但无法加载 OWL 文件 {ontology_path}: {e}") from e
        else:
            print("ℹ️ 未提供本体文件，将在无本体模式下运行（不读取 OWL、Mapping 术语或历史缓存）")

        from fqma_engine.samples_exp import prompt_grad as pg
        _, generator_tmpl, _ ,_,_,_= pg.get_templates(
            strict_switch_isolation=strict_switch_isolation
        )
        template = (
            generator_tmpl
            .replace("{ontology[classes]}", "{ontology_classes}")
            .replace("{ontology[properties]}", "{ontology_properties}")
            .replace("{ontology[example_triples]}", "{ontology_example_triples}")
        )
        self.sparql_prompt = PromptTemplate(
            input_variables=[
                "sub_question",
                "ontology_prefixes",
                "ontology_classes",
                "ontology_properties",
                "ontology_example_triples",
                "dependencies",
                "root_question",
            ],
            template=template
        )

    def _extract_ontology_info(self):
        """从OWL本体中提取关键信息（类、属性、关系）

        OWL 未加载时，优先使用从 R2RML TTL 中提取的备用术语表，
        确保无本体模式下 LLM 仍然知道合法的类名和谓词名。
        """
        if not self.has_ontology:
            return {
                "prefixes": "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>",
                "classes": "本体未加载；没有可用的领域类名。",
                "properties": "本体未加载；没有可用的领域谓词或字段。",
                "example_triples": "本体未加载，无法提供示例三元组。",
            }

        classes = []
        object_properties = []  # 对象属性
        datatype_properties = []  # 数据属性

        # 提取类信息。只加入形式化 subclass/key 公理，不读取 comment；
        # 这样模型能把父类数据属性放到正确实体，并选择可联邦传递的键。
        for cls in self.ontology.subjects(RDF.type, OWL.Class):
            cls_name = self._uri_to_short_name(str(cls))
            if cls_name:
                parents = sorted({
                    self._uri_to_short_name(str(value))
                    for value in self.ontology.objects(cls, RDFS.subClassOf)
                    if isinstance(value, URIRef)
                })
                keys: set[str] = set()
                for key_list in self.ontology.objects(cls, OWL.hasKey):
                    try:
                        keys.update(
                            self._uri_to_short_name(str(value))
                            for value in Collection(self.ontology, key_list)
                            if isinstance(value, URIRef)
                        )
                    except Exception:
                        continue
                fragments = []
                if parents:
                    fragments.append("subClassOf=" + " | ".join(parents))
                if keys:
                    fragments.append("key=" + " | ".join(sorted(keys)))
                suffix = f" [{' ; '.join(fragments)}]" if fragments else ""
                classes.append(cls_name + suffix)

        # 提取对象属性（关系）
        for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty):
            prop_name = self._uri_to_short_name(str(prop))
            if prop_name:
                object_properties.append(prop_name)

        # 提取数据属性。与对象属性相同，保留 domain/range；否则模型只能看到
        # 一长串字段名，容易把筛选字段或附加注释字段误投影到 SELECT 中。
        datatype_property_lines = []
        for prop in self.ontology.subjects(RDF.type, OWL.DatatypeProperty):
            prop_uri = str(prop)
            prop_name = self._uri_to_short_name(prop_uri)
            if prop_name:
                datatype_properties.append(prop_name)
                domains = [
                    self._uri_to_short_name(str(value))
                    for value in self.ontology.objects(prop, RDFS.domain)
                ]
                ranges = [
                    self._uri_to_short_name(str(value))
                    for value in self.ontology.objects(prop, RDFS.range)
                ]
                datatype_property_lines.append(
                    f"{', '.join(domains) or '?'} -> {prop_name} -> {', '.join(ranges) or 'literal'}"
                )

        # 如果没有明确的对象属性和数据属性，回退到通用属性
        if not object_properties and not datatype_properties:
            for prop in self.ontology.subjects(RDF.type, RDF.Property):
                prop_name = self._uri_to_short_name(str(prop))
                if prop_name:
                    datatype_properties.append(prop_name)

        # 不能只把类名丢给模型：SPARQL 还必须知道真实命名空间。
        # 这里从当前 OWL 动态读取，任何新数据源都无需在 Agent 里补 PREFIX。
        standard_namespaces = {
            str(RDF), str(RDFS), str(OWL), "http://www.w3.org/2001/XMLSchema#",
        }
        declared_terms = set(self.ontology.subjects(RDF.type, OWL.Class))
        declared_terms.update(self.ontology.subjects(RDF.type, OWL.ObjectProperty))
        declared_terms.update(self.ontology.subjects(RDF.type, OWL.DatatypeProperty))
        # RDF/XML 允许所有业务 IRI 都写成完整 URI 而不声明 xmlns。本体文件
        # 若采用这种写法，Graph.namespaces() 不会返回业务 namespace，旧逻辑
        # 就只给模型 rdf:，诱导它把业务类拼成 owl:Class。这里直接从已声明
        # 的类/属性 IRI 推导 namespace，是对任意 OWL 的通用解析而非 GMQA 特判。
        def namespace_of(term: object) -> str:
            value = str(term)
            if "#" in value:
                return value.rsplit("#", 1)[0] + "#"
            if "/" in value:
                return value.rsplit("/", 1)[0] + "/"
            return ""

        namespace_counts: dict[str, int] = {}
        for term in declared_terms:
            namespace = namespace_of(term)
            if namespace and namespace not in standard_namespaces:
                namespace_counts[namespace] = namespace_counts.get(namespace, 0) + 1
        # The main namespace gets the stable ``ont`` prefix. Secondary semantic
        # namespaces remain available with deterministic generated aliases.
        semantic_namespaces = [
            namespace
            for namespace, _count in sorted(
                namespace_counts.items(), key=lambda item: (-item[1], item[0])
            )
        ]
        prefix_lines = ["PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>"]
        if semantic_namespaces:
            for index, namespace in enumerate(semantic_namespaces):
                safe_prefix = "ont" if index == 0 else f"ns{index}"
                prefix_lines.append(f"PREFIX {safe_prefix}: <{namespace}>")

        # 构造清晰的属性说明。对象属性不能只给名称；把 OWL 动态读取到的
        # domain -> predicate -> range 一并交给模型，能避免生成时把关系方向写反。
        # 只暴露机器可验证的 OWL 结构和普通 label。任意 rdfs:comment 都可能
        # 混入“必须使用某谓词”一类命令式提示，不能作为本体开关的隐性答案表。
        object_property_lines = []
        for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty):
            prop_uri = str(prop)
            domains = [self._uri_to_short_name(str(value)) for value in self.ontology.objects(prop, RDFS.domain)]
            ranges = [self._uri_to_short_name(str(value)) for value in self.ontology.objects(prop, RDFS.range)]
            direction = f"{', '.join(domains) or '?'} -> {self._uri_to_short_name(prop_uri)} -> {', '.join(ranges) or '?'}"
            label = self.ontology.value(prop, RDFS.label)
            if label:
                direction += f" [标签: {str(label)}]"
            superproperties = sorted({
                self._uri_to_short_name(str(value))
                for value in self.ontology.objects(prop, RDFS.subPropertyOf)
                if isinstance(value, URIRef)
            })
            if superproperties:
                direction += (
                    " [subPropertyOf: "
                    + ", ".join(superproperties)
                    + "]"
                )
            object_property_lines.append(direction)

        properties_info = []
        if object_properties:
            properties_info.append("对象属性（关系，必须遵守左侧 domain 到右侧 range）: " + "; ".join(object_property_lines))
        if datatype_properties:
            properties_info.append(
                "数据属性（左侧为所属类；? 表示本体未声明 domain）: "
                + "; ".join(datatype_property_lines)
            )

        return {
            "prefixes": "\n".join(prefix_lines),
            "classes": classes,
            "properties": "\n".join(properties_info) if properties_info else "无本体属性信息",
            "example_triples": []  # 不再需要示例三元组，已经有完整的谓词映射表
        }

    def _uri_to_short_name(self, uri: str) -> str:
        """将完整的URI转换为简短的名称（提取#或/后的部分）"""
        if '#' in uri:
            return uri.split('#')[-1]
        elif '/' in uri:
            return uri.split('/')[-1]
        return uri.rsplit(':', 1)[-1]

    @staticmethod
    def _is_absolute_iri(value: str) -> bool:
        """Return whether an IRIREF has an RFC-3986 scheme.

        ``<Bacteroides>`` is legal *relative* SPARQL syntax, but it cannot
        identify a term in an independently loaded OWL file.  Treating it as
        executable lets the router see an unrelated predicate and report a
        misleading Mapping gap.  This check is standards-only and contains no
        dataset vocabulary.
        """
        return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value or ""))

    def _sparql_ontology_vocabulary_violations(self, sparql: str) -> list[str]:
        """Validate executable class/property terms against the active OWL.

        The normal Rule 1--6 checker performs a richer validation later.  This
        narrower generator boundary exists so a syntactically valid relative
        IRI or an invented term can never be mistaken for a physical Mapping
        gap.  It inspects only query syntax and the request-local OWL graph.
        """
        if not self.has_ontology or not sparql:
            return []

        violations: list[str] = []
        syntax_sparql = re.sub(
            r"<<SUBQUERY_\d+>>",
            '"__FQMA_SUBQUERY__"',
            sparql,
            flags=re.IGNORECASE,
        )
        relative_iris = sorted({
            value
            for value in sparql_iri_refs(syntax_sparql)
            if not self._is_absolute_iri(value)
        })
        if relative_iris:
            violations.append(
                "非绝对 IRI：" + ", ".join(f"<{value}>" for value in relative_iris)
            )

        declared_classes = {
            term for term in self.ontology.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
        }
        declared_properties = {
            term for kind in (OWL.ObjectProperty, OWL.DatatypeProperty)
            for term in self.ontology.subjects(RDF.type, kind)
            if isinstance(term, URIRef)
        }
        declared_properties.update({
            term for term in self.ontology.subjects(RDF.type, RDF.Property)
            if isinstance(term, URIRef)
        })

        # RDFLib expands PREFIX declarations and Turtle property lists into
        # BGP triples, and preserves every fixed predicate inside property
        # paths.  Using the parsed algebra here is essential: a line-oriented
        # regex can miss ``;`` continuations or ``ex:p/ex:q`` and accidentally
        # let an undeclared predicate reach the physical router when repair is
        # OFF.  Workflow placeholders are masked only for parsing.
        masked = dependency_placeholders_as_sparql_literals(sparql)
        try:
            algebra = translateQuery(parseQuery(masked)).algebra
        except Exception as exc:
            violations.append(
                "SPARQL 无法解析：" + re.sub(r"\s+", " ", str(exc)).strip()[:180]
            )
            return violations

        unknown_classes: set[str] = set()
        unknown_properties: set[str] = set()
        unsupported_predicates: set[str] = set()

        def inspect_path(path: object) -> None:
            if isinstance(path, URIRef):
                if path != RDF.type and path not in declared_properties:
                    unknown_properties.add(f"<{path}>")
                return
            if isinstance(path, RDFPath):
                values = None
                for attribute in ("args", "arg", "path"):
                    if hasattr(path, attribute):
                        values = getattr(path, attribute)
                        break
                if values is None:
                    unsupported_predicates.add(type(path).__name__)
                    return
                if not isinstance(values, (list, tuple, set)):
                    values = (values,)
                for value in values:
                    inspect_path(value)
                return
            # Variable predicates and unknown algebra terms cannot prove a
            # fixed OWL/Mapping contract.  Fail closed before routing.
            unsupported_predicates.add(str(path))

        def visit(node: object) -> None:
            if isinstance(node, CompValue):
                if node.name == "BGP":
                    for _subject, predicate, obj in node.get("triples", []):
                        if predicate == RDF.type:
                            if isinstance(obj, URIRef) and obj not in declared_classes:
                                unknown_classes.add(f"<{obj}>")
                        else:
                            inspect_path(predicate)
                    return
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, dict):
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, (list, tuple, set)):
                for value in node:
                    visit(value)

        visit(algebra)

        if unknown_classes:
            violations.append(
                "OWL 未声明类：" + ", ".join(sorted(unknown_classes))
            )
        if unknown_properties:
            violations.append(
                "OWL 未声明谓词：" + ", ".join(sorted(unknown_properties))
            )
        if unsupported_predicates:
            violations.append(
                "无法证明的谓词表达式：" + ", ".join(sorted(unsupported_predicates))
            )
        return violations

    def executable_ontology_vocabulary_violations(self, sparql: str) -> list[str]:
        """Public workflow hook for the pre-routing execution boundary."""
        return self._sparql_ontology_vocabulary_violations(sparql)

    def generation_executable_contract_violations(
        self,
        sparql: str,
        dependencies: list | None,
        expected_output_classes: list[str] | None = None,
    ) -> list[str]:
        """Return reasons a generated query cannot reach a physical router.

        This gate is deliberately smaller than semantic Rule 1--6. It does
        not correct projection choices, edge direction, literal meaning or
        dependency types. It only guarantees the minimum transport shape: a
        non-empty BGP, fixed absolute predicates and rdf:type classes, plus
        fixed query form.  Cross-subquery dependency consumption is Rule 6's
        responsibility: the generator invokes this gate with no runtime
        placeholder contract, then QueryWorkflow injects/validates dependency
        filters only when repair is enabled.  It therefore remains safe in the
        repair-OFF ablation without silently doing repair work.
        """
        if not str(sparql or "").strip():
            return ["查询文本为空"]

        expected_placeholders = self._dependency_placeholder_set(dependencies)
        structural_text = mask_sparql_comments_and_strings(sparql)
        all_raw_placeholders = re.findall(r"<<SUBQUERY_\d+>>", sparql)
        raw_placeholders = re.findall(r"<<SUBQUERY_\d+>>", structural_text)
        actual_placeholders = set(raw_placeholders)
        violations: list[str] = []
        hidden_placeholders = sorted({
            placeholder
            for placeholder in set(all_raw_placeholders + raw_placeholders)
            if all_raw_placeholders.count(placeholder)
            != raw_placeholders.count(placeholder)
        })
        if hidden_placeholders:
            violations.append(
                "注释或字符串中隐藏了依赖占位符："
                + ", ".join(hidden_placeholders)
            )
        if actual_placeholders != expected_placeholders:
            missing = sorted(expected_placeholders - actual_placeholders)
            unexpected = sorted(actual_placeholders - expected_placeholders)
            if missing:
                violations.append("缺少依赖占位符：" + ", ".join(missing))
            if unexpected:
                violations.append("引用了未声明占位符：" + ", ".join(unexpected))
        # A correlated VALUES input has one outer filter per column. Only a
        # locally verified annotation contract can authorize this expansion.
        tuple_inputs = {}
        for dependency in dependencies or []:
            raw_id = dependency.get("id", dependency.get("index"))
            token = f"<<SUBQUERY_{raw_id}>>"
            if raw_placeholders.count(token) < 2:
                continue
            from fqma_engine.Tools.HostScopedAnnotation import validated_annotation_row_keys
            fields = validated_annotation_row_keys(sparql, dependency)
            if fields and len(fields) == raw_placeholders.count(token):
                tuple_inputs[token] = fields
        repeated = sorted(
            placeholder
            for placeholder in expected_placeholders - tuple_inputs.keys()
            if raw_placeholders.count(placeholder) > 1
        )
        if repeated:
            violations.append("依赖占位符必须恰好出现一次：" + ", ".join(repeated))

        filter_matches = list(re.finditer(
                r"\bFILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s+IN\s*"
                r"\(\s*(?P<placeholder><<SUBQUERY_\d+>>)\s*\)\s*\)",
                structural_text,
                re.IGNORECASE,
            ))
        dependency_filters = {}
        for match in filter_matches:
            dependency_filters.setdefault(match.group("placeholder"), []).append(
                match.group("variable")[1:]
            )
        missing_filters = sorted(expected_placeholders - set(dependency_filters))
        if missing_filters:
            violations.append(
                "依赖占位符未写入受约束变量的 FILTER IN："
                + ", ".join(missing_filters)
            )
        repeated_filters = sorted(
            placeholder
            for placeholder in expected_placeholders - tuple_inputs.keys()
            if sum(
                match.group("placeholder") == placeholder
                for match in filter_matches
            ) > 1
        )
        if repeated_filters:
            violations.append(
                "依赖占位符必须恰好被一个 FILTER IN 消费："
                + ", ".join(repeated_filters)
            )

        masked = dependency_placeholders_as_sparql_literals(sparql)
        try:
            algebra = translateQuery(parseQuery(masked)).algebra
        except Exception as exc:
            violations.append(
                "SPARQL 无法解析："
                + re.sub(r"\s+", " ", str(exc)).strip()[:180]
            )
            return list(dict.fromkeys(violations))

        query_form = str(getattr(algebra, "name", "") or "")
        if query_form != "SelectQuery":
            rendered_form = query_form.removesuffix("Query").upper() or "UNKNOWN"
            violations.append(
                "查询结果管线仅支持 SELECT 查询形式，实际为 "
                + rendered_form
            )

        triples: list[tuple[object, object, object]] = []
        bound_variables: set[str] = set()
        unfixed_predicates: set[str] = set()
        unfixed_classes: set[str] = set()

        def inspect_path(path: object) -> None:
            if isinstance(path, URIRef):
                if not self._is_absolute_iri(str(path)):
                    unfixed_predicates.add(f"<{path}>")
                return
            if isinstance(path, RDFPath):
                values = None
                for attribute in ("args", "arg", "path"):
                    if hasattr(path, attribute):
                        values = getattr(path, attribute)
                        break
                if values is None:
                    unfixed_predicates.add(type(path).__name__)
                    return
                if not isinstance(values, (list, tuple, set)):
                    values = (values,)
                for value in values:
                    inspect_path(value)
                return
            unfixed_predicates.add(str(path))

        def visit(node: object) -> None:
            if isinstance(node, CompValue):
                if node.name == "BGP":
                    for subject, predicate, obj in node.get("triples", []):
                        triples.append((subject, predicate, obj))
                        for term in (subject, obj):
                            if isinstance(term, Variable):
                                bound_variables.add(str(term))
                        if predicate == RDF.type:
                            if (
                                not isinstance(obj, URIRef)
                                or not self._is_absolute_iri(str(obj))
                            ):
                                unfixed_classes.add(str(obj))
                        else:
                            inspect_path(predicate)
                    return
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, dict):
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, (list, tuple, set)):
                for value in node:
                    visit(value)

        visit(algebra)
        projected_variables = {
            str(value)
            for value in (algebra.get("PV") or [])
            if isinstance(value, Variable)
        }
        if not triples:
            violations.append("WHERE 中没有可执行的三元组图模式")
        if unfixed_predicates:
            violations.append(
                "谓词必须是固定绝对 IRI：" + ", ".join(sorted(unfixed_predicates))
            )
        if unfixed_classes:
            violations.append(
                "rdf:type 的类词项必须是固定绝对 IRI："
                + ", ".join(sorted(unfixed_classes))
            )
        unbound_filters = sorted({
            placeholder
            for placeholder, variables in dependency_filters.items()
            for variable in variables
            if variable not in bound_variables
        })
        if unbound_filters:
            violations.append(
                "依赖 FILTER 约束的变量未在 BGP 中绑定："
                + ", ".join(unbound_filters)
            )

        aggregate_query = bool(re.search(
            r"\b(?:COUNT|SUM|AVG|MIN|MAX|SAMPLE|GROUP_CONCAT)\s*\(",
            structural_text,
            re.IGNORECASE,
        ))
        grouped_variables = set()
        group_match = re.search(
            r"\bGROUP\s+BY\b(?P<group>.*?)(?:\bHAVING\b|\bORDER\s+BY\b|"
            r"\bLIMIT\b|\bOFFSET\b|$)",
            structural_text,
            re.IGNORECASE | re.DOTALL,
        )
        if group_match:
            grouped_variables = {
                value[1:]
                for value in re.findall(
                    r"\?[A-Za-z_]\w*",
                    group_match.group("group"),
                )
            }

        for dependency in dependencies or []:
            raw_id = dependency.get("id", dependency.get("index"))
            handoff_variable = str(
                dependency.get("handoff_projection_variable", "") or ""
            ).lstrip("?").strip()
            if raw_id is None or not handoff_variable:
                continue
            placeholder = f"<<SUBQUERY_{raw_id}>>"
            actual_filter_variables = dependency_filters.get(placeholder, [])
            if actual_filter_variables and handoff_variable not in actual_filter_variables:
                violations.append(
                    f"{placeholder} 必须约束声明的交接变量 "
                    f"?{handoff_variable}，实际为 " + ", ".join("?" + v for v in actual_filter_variables)
                )
            if handoff_variable not in bound_variables:
                violations.append(
                    f"交接变量 ?{handoff_variable} 未在 BGP 中绑定"
                )
            if handoff_variable not in projected_variables:
                violations.append(
                    f"交接变量 ?{handoff_variable} 未写入 SELECT 投影"
                )
            elif aggregate_query and handoff_variable not in grouped_variables:
                violations.append(
                    f"聚合查询的交接变量 ?{handoff_variable} "
                    "必须同时写入 GROUP BY"
                )

        if self.has_ontology and not aggregate_query:
            for output_class in expected_output_classes or []:
                class_uri = self._resolve_unique_ontology_class(
                    str(output_class)
                )
                if class_uri is None or self._class_identity_key(class_uri) is None:
                    continue
                if not self.dependency_handoff_projection_variable(
                    sparql,
                    str(output_class),
                ):
                    violations.append(
                        f"输出类 {self._uri_to_short_name(str(class_uri))} "
                        "的唯一 owl:hasKey 未在 BGP 绑定并写入 SELECT"
                    )

        # Ontology ON additionally requires request-local OWL terms. Ontology
        # OFF keeps only the transport contract, so wrong guesses remain
        # visible in the ablation instead of being silently made correct.
        if self.has_ontology:
            violations.extend(self._sparql_ontology_vocabulary_violations(sparql))
        return list(dict.fromkeys(violations))

    @staticmethod
    def _strip_generator_workflow_dependency_filters(sparql: str) -> str:
        """Remove runtime dependency filters accidentally emitted by the LLM.

        The generator is deliberately not told the workflow token syntax, but
        a model may reproduce it from prior training or stale prompt context.
        A canonical ``FILTER (?v IN (token))`` carries no business condition;
        Rule 6 will later reconstruct it from the declared DAG contract.  We
        therefore remove only that exact structural clause. Hidden, bare or
        otherwise malformed tokens fail closed instead of being interpreted.
        """
        text = str(sparql or "")
        structural = mask_sparql_comments_and_strings(text)
        pattern = re.compile(
            r"\bFILTER\s*\(\s*\?[A-Za-z_]\w*\s+IN\s*"
            r"\(\s*<<SUBQUERY_\d+>>\s*\)\s*\)\s*\.?",
            re.IGNORECASE,
        )
        ranges = [match.span() for match in pattern.finditer(structural)]
        cleaned = text
        for start, end in reversed(ranges):
            cleaned = cleaned[:start] + cleaned[end:]

        remaining_structural = mask_sparql_comments_and_strings(cleaned)
        structural_tokens = re.findall(r"<<SUBQUERY_\d+>>", remaining_structural)
        all_tokens = re.findall(r"<<SUBQUERY_\d+>>", cleaned)
        if structural_tokens or len(all_tokens) != len(structural_tokens):
            raise QueryExecutableContractSafetyStop(
                "SPARQL 生成器输出了非法工作流依赖占位符；"
                "生成阶段已拒绝该查询，未访问路由或数据源。"
            )
        return cleaned

    def _complete_plain_dependency_handoff_projections(
        self,
        sparql: str,
        dependencies: list | None,
    ) -> str:
        """Add already-bound declared handoff variables to a plain SELECT.

        This is a transport completion, not semantic repair: the dependency
        record already names the exact scalar variable, the current FILTER
        already consumes the matching placeholder with that variable, and the
        BGP already binds it.  No class, property, direction or value is
        invented. Aggregates and expression projections are intentionally
        excluded and must regenerate or fail closed.
        """
        required: list[tuple[str, str]] = []
        for dependency in dependencies or []:
            raw_id = dependency.get("id", dependency.get("index"))
            variable = str(
                dependency.get("handoff_projection_variable", "") or ""
            ).lstrip("?").strip()
            if raw_id is not None and variable:
                required.append((f"<<SUBQUERY_{raw_id}>>", variable))
        if not required:
            return sparql
        structural_text = mask_sparql_comments_and_strings(sparql or "")
        if re.search(
            r"\b(?:COUNT|SUM|AVG|MIN|MAX|SAMPLE|GROUP_CONCAT)\s*\(|"
            r"\b(?:GROUP\s+BY|HAVING)\b",
            structural_text,
            re.IGNORECASE,
        ):
            return sparql

        select = re.search(
            r"\bSELECT\b(?P<modifier>\s+(?:DISTINCT|REDUCED))?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select or not re.fullmatch(
            r"(?:\s*\?[A-Za-z_]\w*\s*)+",
            select.group("projection"),
        ):
            return sparql
        projected = [
            value[1:]
            for value in re.findall(
                r"\?[A-Za-z_]\w*",
                select.group("projection"),
            )
        ]
        missing = [
            variable
            for _placeholder, variable in required
            if variable not in projected
        ]
        if not missing:
            return sparql

        structural_text = mask_sparql_comments_and_strings(sparql or "")
        masked = re.sub(
            r"<<SUBQUERY_(\d+)>>",
            lambda match: f'"__FQMA_SUBQUERY_{match.group(1)}__"',
            sparql,
        )
        try:
            algebra = translateQuery(parseQuery(masked)).algebra
        except Exception:
            return sparql
        bound_variables: set[str] = set()

        def visit(node: object) -> None:
            if isinstance(node, CompValue):
                if node.name == "BGP":
                    for subject, _predicate, obj in node.get("triples", []):
                        for term in (subject, obj):
                            if isinstance(term, Variable):
                                bound_variables.add(str(term))
                    return
                for value in node.values():
                    visit(value)
            elif isinstance(node, dict):
                for value in node.values():
                    visit(value)
            elif isinstance(node, (list, tuple, set)):
                for value in node:
                    visit(value)

        visit(algebra)
        for placeholder, variable in required:
            if variable not in bound_variables or not re.search(
                rf"\bFILTER\s*\(\s*\?{re.escape(variable)}\s+IN\s*"
                rf"\(\s*{re.escape(placeholder)}\s*\)\s*\)",
                structural_text,
                re.IGNORECASE,
            ):
                return sparql

        completed_projection = " ".join(
            [*(f"?{value}" for value in projected),
             *(f"?{value}" for value in dict.fromkeys(missing))]
        )
        replacement = "SELECT"
        if select.group("modifier"):
            replacement += select.group("modifier")
        replacement += f" {completed_projection} WHERE"
        completed = sparql[:select.start()] + replacement + sparql[select.end():]
        print(
            "🔧 生成可执行合同：已将已绑定的依赖交接变量补入 SELECT："
            + "、".join(f"?{value}" for value in dict.fromkeys(missing))
        )
        return completed

    def _complete_proven_dependency_filters(
        self,
        sparql: str,
        dependencies: list | None,
    ) -> str:
        """Insert only wholly proven missing workflow FILTERs.

        The exact placeholder and scalar variable are already declared by the
        dependency contract. If that variable is present in the current BGP,
        inserting the canonical FILTER cannot invent a class, edge, literal
        or answer. Every other byte (including FILTER/VALUES/ORDER/LIMIT) is
        preserved. Ambiguous variables and malformed/duplicate placeholders
        are left to bounded regeneration or fail-closed handling.
        """
        declared: list[tuple[str, str]] = []
        for dependency in dependencies or []:
            raw_id = dependency.get("id", dependency.get("index"))
            variable = str(
                dependency.get("handoff_projection_variable", "") or ""
            ).lstrip("?").strip()
            if raw_id is None or not variable:
                continue
            declared.append((f"<<SUBQUERY_{raw_id}>>", variable))
        if not declared:
            return sparql

        expected = {placeholder for placeholder, _variable in declared}
        structural_text = mask_sparql_comments_and_strings(sparql or "")
        all_raw_placeholders = re.findall(r"<<SUBQUERY_\d+>>", sparql or "")
        raw_placeholders = re.findall(r"<<SUBQUERY_\d+>>", structural_text)
        if any(
            all_raw_placeholders.count(placeholder)
            != raw_placeholders.count(placeholder)
            for placeholder in set(all_raw_placeholders + raw_placeholders)
        ):
            # Runtime substitution operates on the original text. A hidden
            # occurrence would also be replaced, so adding a second real
            # FILTER is unsafe; regenerate or fail closed instead.
            return sparql
        if set(raw_placeholders) - expected or any(
            raw_placeholders.count(placeholder) > 1 for placeholder in expected
        ):
            return sparql
        missing = [
            (placeholder, variable)
            for placeholder, variable in declared
            if placeholder not in raw_placeholders
        ]
        if not missing:
            return sparql

        masked = dependency_placeholders_as_sparql_literals(sparql or "")
        try:
            algebra = translateQuery(parseQuery(masked)).algebra
        except Exception:
            return sparql
        bound_variables: set[str] = set()

        def visit(node: object) -> None:
            if isinstance(node, CompValue):
                if node.name == "BGP":
                    for subject, _predicate, obj in node.get("triples", []):
                        for term in (subject, obj):
                            if isinstance(term, Variable):
                                bound_variables.add(str(term))
                    return
                for value in node.values():
                    visit(value)
            elif isinstance(node, dict):
                for value in node.values():
                    visit(value)
            elif isinstance(node, (list, tuple, set)):
                for value in node:
                    visit(value)

        visit(algebra)
        if any(variable not in bound_variables for _placeholder, variable in missing):
            return sparql
        # ``structural_text`` is offset-preserving, so a brace inside a tail
        # comment or quoted literal cannot steal the insertion point.
        closing = structural_text.rfind("}")
        if closing < 0:
            return sparql
        filters = "\n".join(
            f"  FILTER (?{variable} IN ({placeholder}))"
            for placeholder, variable in missing
        )
        completed = (
            sparql[:closing].rstrip()
            + "\n"
            + filters
            + "\n"
            + sparql[closing:]
        )
        print(
            "🔧 生成可执行合同：已按声明身份变量补入依赖 FILTER："
            + "、".join(placeholder for placeholder, _variable in missing)
        )
        return completed

    @staticmethod
    def _generation_transport_preservation_signature(sparql: str) -> dict:
        """Capture widening-sensitive syntax before a structural regeneration.

        This is deliberately not a semantic check: it knows no property
        direction, class meaning, dataset or answer.  It only records RDF
        literal terms and solution modifiers already present in the model's
        candidate so a retry cannot become executable by silently widening
        the query.
        """
        text = sparql or ""
        literal_signatures: list[tuple[str, str, str]] = []
        filter_signatures: list[object] = []
        values_signatures: list[object] = []

        def canonical(node: object) -> object:
            if isinstance(node, Variable):
                return ("Variable", str(node))
            if isinstance(node, URIRef):
                return ("URIRef", str(node))
            if isinstance(node, Literal):
                value = str(node)
                if value.startswith("__FQMA_SUBQUERY_"):
                    return ("DependencyPlaceholder", value)
                return (
                    "Literal",
                    value,
                    str(node.datatype or ""),
                    str(node.language or ""),
                )
            if isinstance(node, CompValue):
                items = [
                    (str(key), canonical(value))
                    for key, value in node.items()
                    if key != "_vars"
                ]
                return (
                    "CompValue",
                    node.name,
                    tuple(sorted(items, key=repr)),
                )
            if isinstance(node, dict):
                return (
                    "dict",
                    tuple(sorted(
                        ((canonical(key), canonical(value))
                         for key, value in node.items()),
                        key=repr,
                    )),
                )
            if isinstance(node, (list, tuple)):
                return (type(node).__name__, tuple(canonical(value) for value in node))
            if isinstance(node, set):
                return ("set", tuple(sorted((canonical(value) for value in node), key=repr)))
            return (type(node).__name__, repr(node))

        try:
            algebra = translateQuery(parseQuery(
                dependency_placeholders_as_sparql_literals(text)
            )).algebra

            def visit(node: object) -> None:
                if isinstance(node, Literal):
                    value = str(node)
                    if (
                        not value.startswith("__FQMA_SUBQUERY_")
                        and "<<SUBQUERY_" not in value
                    ):
                        literal_signatures.append((
                            value,
                            str(node.datatype or ""),
                            str(node.language or ""),
                        ))
                    return
                if isinstance(node, CompValue):
                    if node.name == "Filter":
                        def filter_atoms(expression: object) -> list[object]:
                            if (
                                isinstance(expression, CompValue)
                                and expression.name == "ConditionalAndExpression"
                            ):
                                values = [expression.get("expr")]
                                other = expression.get("other") or []
                                values.extend(
                                    other if isinstance(other, list) else [other]
                                )
                                atoms: list[object] = []
                                for value in values:
                                    atoms.extend(filter_atoms(value))
                                return atoms
                            return [expression]

                        filter_signatures.extend(
                            canonical(value)
                            for value in filter_atoms(node.get("expr"))
                        )
                    elif node.name.casefold() == "values":
                        values_signatures.append(canonical(node.get("res")))
                    for value in node.values():
                        visit(value)
                    return
                if isinstance(node, dict):
                    for value in node.values():
                        visit(value)
                    return
                if isinstance(node, (list, tuple, set)):
                    for value in node:
                        visit(value)

            visit(algebra)
        except Exception:
            # Syntax-invalid candidates remain blocked by the executable
            # contract.  Do not invent a partial literal interpretation here.
            literal_signatures = []

        structural = mask_sparql_comments_and_strings(text)

        def normalized(value: str) -> str:
            return re.sub(r"\s+", " ", value).strip()

        modifiers: list[str] = []
        clause_specs = (
            (
                "GROUP BY",
                r"\bGROUP\s+BY\b(?P<body>.*?)(?=\bHAVING\b|"
                r"\bORDER\s+BY\b|\bLIMIT\b|\bOFFSET\b|$)",
            ),
            (
                "HAVING",
                r"\bHAVING\b(?P<body>.*?)(?=\bORDER\s+BY\b|"
                r"\bLIMIT\b|\bOFFSET\b|$)",
            ),
            (
                "ORDER BY",
                r"\bORDER\s+BY\b(?P<body>.*?)(?=\bLIMIT\b|"
                r"\bOFFSET\b|$)",
            ),
        )
        for label, pattern in clause_specs:
            for match in re.finditer(
                pattern,
                structural,
                re.IGNORECASE | re.DOTALL,
            ):
                modifiers.append(f"{label} {normalized(match.group('body'))}")
        for label in ("LIMIT", "OFFSET"):
            modifiers.extend(
                f"{label} {match.group('value')}"
                for match in re.finditer(
                    rf"\b{label}\s+(?P<value>\d+)\b",
                    structural,
                    re.IGNORECASE,
                )
            )
        return {
            "literals": tuple(sorted(literal_signatures)),
            "filters": tuple(sorted(filter_signatures, key=repr)),
            "values": tuple(sorted(values_signatures, key=repr)),
            "modifiers": tuple(sorted(modifiers)),
        }

    @classmethod
    def _generation_transport_preservation_violations(
        cls,
        sparql: str,
        required_signature: dict,
    ) -> list[str]:
        actual = cls._generation_transport_preservation_signature(sparql)

        def missing_multiset(required: tuple, observed: tuple) -> list:
            remaining = list(observed)
            missing: list = []
            for value in required:
                if value in remaining:
                    remaining.remove(value)
                else:
                    missing.append(value)
            return missing

        missing_literals = missing_multiset(
            tuple(required_signature.get("literals", ())),
            tuple(actual.get("literals", ())),
        )
        missing_modifiers = missing_multiset(
            tuple(required_signature.get("modifiers", ())),
            tuple(actual.get("modifiers", ())),
        )
        missing_filters = missing_multiset(
            tuple(required_signature.get("filters", ())),
            tuple(actual.get("filters", ())),
        )
        missing_values = missing_multiset(
            tuple(required_signature.get("values", ())),
            tuple(actual.get("values", ())),
        )
        violations: list[str] = []
        if missing_literals:
            rendered = [repr(value[0]) for value in missing_literals]
            violations.append(
                "结构重生成丢失 RDF literal：" + ", ".join(rendered)
            )
        if missing_modifiers:
            violations.append(
                "结构重生成丢失 solution modifier："
                + ", ".join(str(value) for value in missing_modifiers)
            )
        if missing_filters:
            violations.append(
                "结构重生成丢失 FILTER 约束："
                + ", ".join(repr(value) for value in missing_filters)
            )
        if missing_values:
            violations.append(
                "结构重生成丢失 VALUES 约束："
                + ", ".join(repr(value) for value in missing_values)
            )
        return violations

    def _enforce_generation_executable_contract(
        self,
        sparql: str,
        sub_question: str,
        dependencies: list | None,
        ontology_info: dict,
        expected_output_classes: list[str] | None,
    ) -> str:
        """Boundedly regenerate a placeholder-free atomic query in every mode.

        ``dependencies`` are shown only as semantic handoff context. Runtime
        dependency tokens belong to workflow Rule 6 and are neither required
        nor synthesized at this generation boundary.
        """
        candidate = sparql
        preservation_signature = self._generation_transport_preservation_signature(
            sparql
        )
        for attempt in range(self.MAX_EXECUTABLE_GENERATION_RETRIES + 1):
            candidate = self._complete_expected_output_identity_projections(
                candidate,
                expected_output_classes,
            )
            violations = self.generation_executable_contract_violations(
                candidate,
                [],
                expected_output_classes,
            )
            violations.extend(
                self._generation_transport_preservation_violations(
                    candidate,
                    preservation_signature,
                )
            )
            violations = list(dict.fromkeys(violations))
            if not violations:
                return candidate
            if attempt >= self.MAX_EXECUTABLE_GENERATION_RETRIES:
                raise QueryExecutableContractSafetyStop(
                    "SPARQL 生成可执行合同失败："
                    + "；".join(violations)
                    + "；已在访问数据库前停止。"
                )

            retry_prompt = f"""你上次生成的 SPARQL 无法交给 Mapping/原生图路由器执行。
这是生成器的最小可执行合同，不是语义 Rule 1--6 修复。

当前原子步骤：
{sub_question}

确定性合同错误：
{'; '.join(violations)}

当前请求可用的形式词汇（本体 OFF 时可为空）：
前缀：
{ontology_info['prefixes']}
类：
{ontology_info['classes']}
属性：
{ontology_info['properties']}

上游依赖合同：
{self._format_dependencies(dependencies)}

上次 SPARQL：
{candidate}

结构重生成必须保留的 RDF literal 签名：
{preservation_signature['literals'] or '无'}
结构重生成必须保留的 solution modifier 签名：
{preservation_signature['modifiers'] or '无'}
结构重生成必须保留的 FILTER 签名：
{preservation_signature['filters'] or '无'}
结构重生成必须保留的 VALUES 签名：
{preservation_signature['values'] or '无'}

只返回修正后的完整 SPARQL，不要解释：
1. WHERE 至少包含一个三元组图模式，不得返回空 WHERE。
2. 谓词和 rdf:type 类词项必须是固定的绝对 IRI 或已声明 QName；不得使用变量谓词/变量类。
3. 本体 ON 时只能使用上面 OWL 已声明的类和属性。
4. 不得输出、复制或自行合成工作流依赖占位符；跨子查询约束由后续 Rule 6 注入。
5. 不得复制上游查询路径。
6. 不得删除或放宽上面列出的 literal、GROUP/HAVING/ORDER/LIMIT/OFFSET。
"""
            candidate = clean_sparql_output(
                self.llm.invoke(retry_prompt).content
            )
            candidate = self._strip_generator_workflow_dependency_filters(
                candidate
            )
            print(
                "🔧 SPARQL 生成可执行合同未通过，"
                f"已完成第 {attempt + 1} 次受限重生成"
            )

    def _resolve_unique_ontology_class(self, value: str) -> URIRef | None:
        local = self._uri_to_short_name(str(value)).casefold()
        matches = [
            term for term in self.ontology.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
            and self._uri_to_short_name(str(term)).casefold() == local
        ]
        return matches[0] if len(matches) == 1 else None

    def _class_identity_key(self, class_uri: URIRef) -> URIRef | None:
        keys: set[URIRef] = set()
        for key_list in self.ontology.objects(class_uri, OWL.hasKey):
            try:
                keys.update(
                    value for value in Collection(self.ontology, key_list)
                    if isinstance(value, URIRef)
                )
            except Exception:
                return None
        keys = {
            key for key in keys
            if (key, RDF.type, OWL.DatatypeProperty) in self.ontology
        }
        return next(iter(keys)) if len(keys) == 1 else None

    def _declared_datatype_properties(self, sub_question: str) -> set[URIRef]:
        """Resolve uniquely named DatatypeProperties from one formal step."""
        if not self.has_ontology or not sub_question:
            return set()
        masked = re.sub(
            r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''',
            " ",
            sub_question,
            flags=re.VERBOSE,
        )
        properties = {
            term for term in self.ontology.subjects(RDF.type, OWL.DatatypeProperty)
            if isinstance(term, URIRef)
        }
        by_local: dict[str, list[URIRef]] = {}
        for prop in properties:
            by_local.setdefault(
                self._uri_to_short_name(str(prop)).casefold(), []
            ).append(prop)
        declared: set[URIRef] = set()
        for prop in properties:
            if f"<{prop}>" in masked:
                declared.add(prop)
                continue
            local = self._uri_to_short_name(str(prop))
            if len(by_local.get(local.casefold(), [])) != 1:
                continue
            if re.search(
                rf"(?<![A-Za-z0-9_.-])(?:[A-Za-z_]\w*:)?"
                rf"{re.escape(local)}(?![A-Za-z0-9_.-])",
                masked,
                re.IGNORECASE,
            ):
                declared.add(prop)
        return declared

    def _deterministic_atomic_sparql_from_plan(
        self,
        sub_question: str,
        dependencies: list | None,
        expected_output_classes: list[str] | None,
        required_entities: list[str],
    ) -> str | None:
        """Build the unambiguous one-edge subset of a formal machine plan.

        This fallback is intentionally small: one OWL ObjectProperty with one
        domain/range, unique ``owl:hasKey`` identities, explicit equality
        literals.  Dependency metadata may help identify the handoff class,
        but this generator-side compiler never emits workflow placeholders;
        Rule 6 owns their injection. Anything ambiguous fails closed instead
        of guessing a benchmark entity or answer.
        """
        if not self.has_ontology:
            return None

        # The small compiler below intentionally supports only a plain atomic
        # SELECT with equality/dependency filters.  Never "recover" a query by
        # silently dropping a modifier or a non-equality condition that the
        # formal plan asked for.  More expressive plans remain the job of the
        # normal generator + Rule 1--6 repair path and fail closed if that path
        # cannot converge.
        formal_without_literals = re.sub(
            r'''(?s)(?:"""(?:\\.|(?!""").)*"""|'''
            + r"'''(?:\\.|(?!''').)*'''"
            + r'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''',
            " ",
            sub_question or "",
        )
        if re.search(
            r"\b(?:COUNT|SUM|AVG|MIN|MAX|SAMPLE|GROUP_CONCAT|GROUP\s+BY|"
            r"ORDER\s+BY|LIMIT|OFFSET|HAVING|OPTIONAL|UNION|MINUS|BIND|"
            r"VALUES)\b|聚合\s*:|分组\s*:|排序\s*:",
            formal_without_literals,
            re.IGNORECASE,
        ):
            return None
        condition_fragments = re.findall(
            r"(?:条件|condition|filter|constrain)\s*:?\s*([^;\n]+)",
            formal_without_literals,
            re.IGNORECASE,
        )
        if any(
            re.search(
                r"!=|>=|<=|(?<!-)>(?!=)|(?<!<)<(?!=)|"
                r"\b(?:NOT|IN|BETWEEN|LIKE|REGEX|EXISTS)\b",
                fragment,
                re.IGNORECASE,
            )
            for fragment in condition_fragments
        ):
            return None
        edges = self._declared_object_properties(sub_question)
        if len(edges) != 1:
            return None
        edge = next(iter(edges))
        domains = {
            value for value in self.ontology.objects(edge, RDFS.domain)
            if isinstance(value, URIRef)
        }
        ranges = {
            value for value in self.ontology.objects(edge, RDFS.range)
            if isinstance(value, URIRef)
        }
        if len(domains) != 1 or len(ranges) != 1:
            return None
        domain, range_uri = next(iter(domains)), next(iter(ranges))
        endpoint_classes = {domain, range_uri}

        def namespace_of(term: URIRef) -> str | None:
            value = str(term)
            if "#" in value:
                return value.rsplit("#", 1)[0] + "#"
            if "/" in value:
                return value.rsplit("/", 1)[0] + "/"
            return None

        namespace = namespace_of(domain)
        use_local_prefix = bool(namespace) and all(
            namespace_of(term) == namespace
            for term in (domain, range_uri, edge)
        )

        def render(term: URIRef) -> str:
            value = str(term)
            if use_local_prefix and namespace and value.startswith(namespace):
                return "ont:" + value[len(namespace):]
            return f"<{value}>"

        occupied: set[str] = set()

        def unique_variable(base: str) -> str:
            stem = re.sub(r"[^A-Za-z0-9_]+", "_", base).strip("_").lower()
            stem = stem or "entity"
            if stem[0].isdigit():
                stem = "v_" + stem
            candidate = "?" + stem
            suffix = 2
            while candidate in occupied:
                candidate = f"?{stem}_{suffix}"
                suffix += 1
            occupied.add(candidate)
            return candidate

        entity_vars = {
            class_uri: unique_variable(
                self._uri_to_short_name(str(class_uri)) + "_entity"
            )
            for class_uri in (domain, range_uri)
        }
        triples = [
            f"  {entity_vars[domain]} rdf:type {render(domain)} .",
            f"  {entity_vars[range_uri]} rdf:type {render(range_uri)} .",
            f"  {entity_vars[domain]} {render(edge)} {entity_vars[range_uri]} .",
        ]
        bindings: dict[tuple[URIRef, URIRef], str] = {}

        def bind(class_uri: URIRef, prop: URIRef) -> str | None:
            domains_for_prop = {
                value for value in self.ontology.objects(prop, RDFS.domain)
                if isinstance(value, URIRef)
            }
            if class_uri not in domains_for_prop or class_uri not in entity_vars:
                return None
            key = (class_uri, prop)
            if key in bindings:
                return bindings[key]
            variable = unique_variable(self._uri_to_short_name(str(prop)))
            bindings[key] = variable
            triples.append(
                f"  {entity_vars[class_uri]} {render(prop)} {variable} ."
            )
            return variable

        expected_uris: list[URIRef] = []
        for expected in expected_output_classes or []:
            resolved = self._resolve_unique_ontology_class(str(expected))
            if resolved is None or resolved not in endpoint_classes:
                return None
            if resolved not in expected_uris:
                expected_uris.append(resolved)
        if not expected_uris:
            return None

        declared_datatypes = self._declared_datatype_properties(sub_question)
        projection: list[str] = []
        for class_uri in expected_uris:
            key = self._class_identity_key(class_uri)
            if key is None:
                return None
            variable = bind(class_uri, key)
            if variable is None:
                return None
            projection.append(variable)
            # Explicitly requested scalar attributes of an output endpoint are
            # also projected; constraint-only fields on the other endpoint are
            # kept internal.
            for prop in sorted(declared_datatypes, key=str):
                if class_uri not in set(self.ontology.objects(prop, RDFS.domain)):
                    continue
                attribute = bind(class_uri, prop)
                if attribute and attribute not in projection:
                    projection.append(attribute)

        filters: list[str] = []
        consumed_entities: set[str] = set()
        literal_pattern = r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[-+]?\d+(?:\.\d+)?|true|false)'
        for prop in sorted(declared_datatypes, key=str):
            local = self._uri_to_short_name(str(prop))
            match = re.search(
                rf"(?:<{re.escape(str(prop))}>|(?:[A-Za-z_]\w*:)?{re.escape(local)})"
                rf"\s*=\s*(?P<literal>{literal_pattern})",
                sub_question,
                re.IGNORECASE,
            )
            if match is None:
                continue
            prop_domains = {
                value for value in self.ontology.objects(prop, RDFS.domain)
                if isinstance(value, URIRef) and value in endpoint_classes
            }
            if len(prop_domains) != 1:
                return None
            variable = bind(next(iter(prop_domains)), prop)
            if variable is None:
                return None
            literal = match.group("literal")
            filters.append(f"  FILTER ({variable} = {literal})")
            consumed_entities.update(
                entity for entity in required_entities
                if entity.casefold() in literal.casefold()
            )

        remaining_entities = [
            value for value in required_entities if value not in consumed_entities
        ]
        if remaining_entities:
            # A single explicit entity may be grounded only when the formal
            # plan names one unique endpoint datatype property.  This supports
            # natural-language aliases while remaining schema-derived.
            candidates: list[tuple[URIRef, URIRef]] = []
            for prop in declared_datatypes:
                prop_domains = {
                    value for value in self.ontology.objects(prop, RDFS.domain)
                    if isinstance(value, URIRef) and value in endpoint_classes
                }
                if len(prop_domains) == 1:
                    candidates.append((next(iter(prop_domains)), prop))
            candidates = list(dict.fromkeys(candidates))
            if len(remaining_entities) != 1 or len(candidates) != 1:
                return None
            class_uri, prop = candidates[0]
            variable = bind(class_uri, prop)
            if variable is None:
                return None
            escaped = remaining_entities[0].replace("\\", "\\\\").replace('"', '\\"')
            filters.append(f'  FILTER ({variable} = "{escaped}")')

        if not projection:
            return None
        body = "\n".join(triples + filters)
        prefix_lines = f"PREFIX rdf: <{RDF}>\n"
        if use_local_prefix and namespace:
            prefix_lines += f"PREFIX ont: <{namespace}>\n"
        return (
            prefix_lines + "\n"
            f"SELECT DISTINCT {' '.join(projection)}\n"
            "WHERE {\n"
            f"{body}\n"
            "}"
        )

    def _enforce_executable_ontology_vocabulary_contract(
        self,
        sparql: str,
        sub_question: str,
        dependencies: list | None,
        ontology_info: dict,
        required_entities: list[str],
        expected_output_classes: list[str] | None,
    ) -> str:
        """Converge malformed vocabulary before routing, then fail closed."""
        violations = self._sparql_ontology_vocabulary_violations(sparql)
        missing_entities = self._missing_entity_literals(sparql, required_entities)
        if not violations and not missing_entities:
            return sparql

        declared_edges = self._declared_object_properties(sub_question)
        expected_placeholders: set[str] = set()

        def acceptable(candidate: str) -> bool:
            if not candidate or self._sparql_ontology_vocabulary_violations(candidate):
                return False
            if declared_edges and self._used_object_properties(candidate) != declared_edges:
                return False
            if set(re.findall(r"<<SUBQUERY_\d+>>", candidate)) != expected_placeholders:
                return False
            return not self._missing_entity_literals(candidate, required_entities)

        retry_prompt = f"""你上次生成的 SPARQL 不能由当前请求的 OWL 词表执行。
形式机器计划：
{sub_question}

检测到的确定性问题：
{'; '.join(violations) or '缺少显式实体约束: ' + ', '.join(missing_entities)}

当前请求的形式本体：
前缀：
{ontology_info['prefixes']}
类：
{ontology_info['classes']}
属性：
{ontology_info['properties']}

上游依赖合同：
{self._format_dependencies(dependencies)}

只返回修正后的完整 SPARQL，不要解释。所有 IRI 必须是完整绝对 IRI 或已声明前缀的 QName；
类、谓词、domain/range 和实体条件必须严格遵守上述形式合同；
不得输出工作流依赖占位符，跨子查询约束由后续 Rule 6 注入。
"""
        candidate = clean_sparql_output(self.llm.invoke(retry_prompt).content)
        candidate = self._strip_generator_workflow_dependency_filters(candidate)
        candidate = self._ensure_distinct_entity_rows(candidate)
        if acceptable(candidate):
            print("🔧 SPARQL 已通过 OWL 可执行词表合同的受限重生成")
            return candidate

        deterministic = self._deterministic_atomic_sparql_from_plan(
            sub_question,
            [],
            expected_output_classes,
            required_entities,
        )
        if acceptable(deterministic or ""):
            print("🔧 LLM 重生成仍不合规；已从形式计划和 OWL 确定性重建原子 SPARQL")
            return deterministic or sparql
        raise QueryGenerationSafetyStop(
            "SPARQL 可执行词表合同失败："
            + "; ".join(violations or [
                "缺少实体约束 " + ", ".join(missing_entities)
            ])
            + "；LLM 受限重生成与形式计划重建均未通过，已阻止路由。"
        )

    def _declared_object_properties(
        self,
        sub_question: str,
    ) -> set[URIRef]:
        """Resolve ObjectProperties explicitly named by the atomic plan.

        The planner contract requires every traversed ObjectProperty to appear
        as a QName (or full IRI) in the current step.  Local-name matching is
        accepted only when it identifies one unique property in this request's
        OWL; ambiguous names fail closed.
        """
        if not self.has_ontology or not sub_question:
            return set()
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        by_local: dict[str, list[URIRef]] = {}
        for prop in object_properties:
            by_local.setdefault(
                self._uri_to_short_name(str(prop)).casefold(),
                [],
            ).append(prop)

        declared: set[URIRef] = set()
        for prop in object_properties:
            if f"<{prop}>" in sub_question:
                declared.add(prop)
                continue
            local = self._uri_to_short_name(str(prop))
            if len(by_local.get(local.casefold(), [])) != 1:
                continue
            if re.search(
                rf"(?<![A-Za-z0-9_.-])(?:[A-Za-z_]\w*:)?"
                rf"{re.escape(local)}(?![A-Za-z0-9_.-])",
                sub_question,
                re.IGNORECASE,
            ):
                declared.add(prop)
        return declared

    def _used_object_properties(self, sparql: str) -> set[URIRef]:
        """Return request-local OWL ObjectProperties used as SPARQL edges."""
        if not self.has_ontology or not sparql:
            return set()
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        if not object_properties:
            return set()
        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"\bPREFIX\s+([A-Za-z_]\w*):\s*<([^>]+)>",
                sparql,
                re.IGNORECASE,
            )
        }

        def expand(token: str) -> URIRef | None:
            if token.startswith("<") and token.endswith(">"):
                return URIRef(token[1:-1])
            if ":" not in token:
                return None
            prefix, local = token.split(":", 1)
            namespace = prefixes.get(prefix)
            return URIRef(namespace + local) if namespace else None

        # Scan complete IRI/QName tokens after masking literals.  This also
        # catches property paths and constant endpoints, while a class or
        # datatype token is harmless because it is absent from the formal
        # ObjectProperty set.
        query_without_literals = re.sub(
            r'''(?s)(?:"""(?:\\.|(?!""").)*"""|'''
            + r"'''(?:\\.|(?!''').)*'''"
            + r'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''',
            " ",
            sparql,
        )
        query_without_literals = re.sub(
            r"<<SUBQUERY_\d+>>",
            " ",
            query_without_literals,
            flags=re.IGNORECASE,
        )
        used: set[URIRef] = set()
        for token in re.findall(
            r"<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*",
            query_without_literals,
        ):
            resolved = expand(token)
            if resolved in object_properties:
                used.add(resolved)
        return used

    @staticmethod
    def _dependency_placeholder_set(dependencies: list | None) -> set[str]:
        placeholders: set[str] = set()
        for dependency in dependencies or []:
            raw_id = dependency.get("id", dependency.get("index"))
            if raw_id is None:
                continue
            dependency_id = str(raw_id).strip()
            if dependency_id:
                placeholders.add(f"<<SUBQUERY_{dependency_id}>>")
        return placeholders

    @staticmethod
    def _balanced_constraint_clauses(sparql: str) -> list[str]:
        """Extract complete FILTER/VALUES clauses without parsing graph data."""
        clauses: list[str] = []
        for keyword, opener, closer in (
            ("FILTER", "(", ")"),
            ("VALUES", "{", "}"),
        ):
            for marker in re.finditer(rf"\b{keyword}\b", sparql or "", re.IGNORECASE):
                open_at = sparql.find(opener, marker.end())
                if open_at < 0:
                    continue
                if keyword == "FILTER" and sparql[marker.end():open_at].strip():
                    continue
                depth = 0
                quote = ""
                escaped = False
                for index in range(open_at, len(sparql)):
                    char = sparql[index]
                    if quote:
                        if escaped:
                            escaped = False
                        elif char == "\\":
                            escaped = True
                        elif char == quote:
                            quote = ""
                        continue
                    if char in {'"', "'"}:
                        quote = char
                        continue
                    if char == opener:
                        depth += 1
                    elif char == closer:
                        depth -= 1
                        if depth == 0:
                            clauses.append(sparql[marker.start():index + 1])
                            break
        return clauses

    @classmethod
    def _current_step_proven_constraint_clauses(
        cls,
        sparql: str,
        sub_question: str,
    ) -> list[str]:
        """Keep only constraints whose scalar values occur in this plan step.

        An over-wide generated query may contain filters copied from an ancestor.
        Such filters must not become protected merely because the model emitted
        them.  A FILTER/VALUES clause is therefore protected only when it has at
        least one literal/number/boolean and every such scalar is explicitly
        present in the current atomic sub-question.
        """
        question = sub_question or ""
        question_folded = question.casefold()
        number_pattern = re.compile(
            # A final full stop is ordinary sentence punctuation.  Reject a
            # following dot only when another digit proves it is still part of
            # a malformed/longer numeric token (for example ``1.2.3``).
            r"(?<![\w:.])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?!\w|\.\d)"
        )

        def numbers(text: str) -> set[str]:
            return {match.group(0).lstrip("+") for match in number_pattern.finditer(text)}

        question_numbers = numbers(question)
        protected: list[str] = []
        literal_pattern = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.VERBOSE)
        for clause in cls._balanced_constraint_clauses(sparql):
            literals = [
                token[1:-1]
                for token in literal_pattern.findall(clause)
            ]
            without_literals = literal_pattern.sub(" ", clause)
            without_placeholders = re.sub(
                r"<<SUBQUERY_\d+>>",
                " ",
                without_literals,
                flags=re.IGNORECASE,
            )
            numeric_values = numbers(without_placeholders)
            boolean_values = {
                value.casefold()
                for value in re.findall(
                    r"(?<![\w])(?:true|false)(?![\w])",
                    without_placeholders,
                    re.IGNORECASE,
                )
            }
            has_scalar = bool(literals or numeric_values or boolean_values)
            if not has_scalar:
                continue
            if any(value.casefold() not in question_folded for value in literals):
                continue
            if not numeric_values.issubset(question_numbers):
                continue
            if any(value not in question_folded for value in boolean_values):
                continue
            protected.append(re.sub(r"\s+", " ", clause).strip())
        return protected

    def _enforce_declared_object_property_contract(
        self,
        sparql: str,
        sub_question: str,
        dependencies: list | None,
        ontology_info: dict,
        required_entities: list[str],
    ) -> str:
        """Regenerate once when a query crosses its formal atomic-plan edge set.

        Physical-source splitting is already decided by the planner from the
        request-local source contracts.  The generator therefore treats the
        ObjectProperties written in the normalized plan step as its complete
        business-edge contract.  RDF typing, datatype identity bindings and
        dependency identity bindings remain free to support those declared
        edges; runtime FILTER placeholders are added later by Rule 6.
        """
        declared = self._declared_object_properties(sub_question)
        if not declared:
            return sparql
        used = self._used_object_properties(sparql)
        if used == declared:
            return sparql

        def names(values: set[URIRef]) -> str:
            return ", ".join(
                sorted(self._uri_to_short_name(str(value)) for value in values)
            ) or "无"

        expected_placeholders: set[str] = set()
        dependency_contract = self._format_dependencies(dependencies)
        required_constraints = self._current_step_proven_constraint_clauses(
            sparql,
            sub_question,
        )
        rendered_constraints = (
            "\n".join(f"- {clause}" for clause in required_constraints)
            if required_constraints
            else "- 无"
        )
        retry_prompt = f"""你上次生成的 SPARQL 超出了当前原子计划步骤声明的业务边集。

当前原子问题：
{sub_question}

本步唯一允许的 OWL ObjectProperty 集合：{names(declared)}
上次查询实际使用的 OWL ObjectProperty 集合：{names(used)}
上游依赖合同：
{dependency_contract}
由当前原子问题可证、必须保留的约束：
{rendered_constraints}

当前请求的形式本体：
前缀：
{ontology_info["prefixes"]}
类：
{ontology_info["classes"]}
属性：
{ontology_info["properties"]}

上次 SPARQL：
{sparql}

只返回修正后的完整 SPARQL，不要解释：
1. 业务对象边必须恰好是本步允许的 ObjectProperty 集合，不得重复上游查询路径。
2. 保留必要的 rdf:type、身份数据属性以及当前步骤明示的 FILTER/VALUES。
3. SELECT 只返回当前步骤的答案身份和依赖配对所需身份。
4. 不得输出工作流依赖占位符；跨子查询约束由后续 Rule 6 注入。
"""
        repaired = clean_sparql_output(self.llm.invoke(retry_prompt).content)
        repaired = self._strip_generator_workflow_dependency_filters(repaired)
        repaired = self._ensure_distinct_entity_rows(repaired)
        repaired = self._prune_unrequested_parallel_relation_union(
            repaired,
            sub_question,
        )

        repaired_used = self._used_object_properties(repaired)
        repaired_placeholders = set(re.findall(r"<<SUBQUERY_\d+>>", repaired))
        missing_entities = self._missing_entity_literals(
            repaired,
            required_entities,
        )
        repaired_constraints = {
            re.sub(r"\s+", " ", clause).strip()
            for clause in self._balanced_constraint_clauses(repaired)
        }
        missing_constraints = [
            clause
            for clause in required_constraints
            if clause not in repaired_constraints
        ]
        if (
            not repaired
            or repaired_used != declared
            or repaired_placeholders != expected_placeholders
            or missing_entities
            or missing_constraints
        ):
            raise QueryExecutableContractSafetyStop(
                "SPARQL 受限重生成未通过原子计划谓词合同："
                f"声明={names(declared)}，实际={names(repaired_used)}，"
                f"丢失依赖={sorted(expected_placeholders - repaired_placeholders) or '无'}，"
                f"丢失实体={missing_entities or '无'}，"
                f"丢失约束={missing_constraints or '无'}"
            )
        print(
            "🔧 SPARQL 已按原子计划谓词合同收敛："
            f"{names(used)} → {names(repaired_used)}"
        )
        return repaired

    @staticmethod
    def _declared_count_aggregation(
        sub_question: str,
    ) -> tuple[str, str, str] | None:
        """Read the planner's strict COUNT/group declaration, if present."""
        aggregate = re.findall(
            r"(?:聚合|aggregation)\s*[:：]\s*COUNT\s*\(\s*"
            r"(?P<class>[A-Za-z_]\w*:[A-Za-z_]\w*)\s*\)\s*"
            r"AS\s*(?P<alias>\?[A-Za-z_]\w*)",
            sub_question or "",
            re.IGNORECASE,
        )
        group = re.findall(
            r"(?:分组|group(?:\s+by)?)\s*[:：]\s*"
            r"(?P<property>[A-Za-z_]\w*:[A-Za-z_]\w*)",
            sub_question or "",
            re.IGNORECASE,
        )
        if len(aggregate) != 1 or len(group) != 1:
            return None
        counted_class, alias = aggregate[0]
        return counted_class, alias, group[0]

    def _count_aggregation_matches(
        self,
        sparql: str,
        declaration: tuple[str, str, str],
    ) -> bool:
        """Validate COUNT variables against the current OWL declaration."""
        if not sparql or not self.has_ontology:
            return False
        counted_token, alias, group_token = declaration
        structural_text = mask_sparql_comments_and_strings(sparql)

        def unique_term(local_token: str, rdf_type: URIRef) -> URIRef | None:
            local = local_token.split(":", 1)[-1].casefold()
            matches = [
                term
                for term in self.ontology.subjects(RDF.type, rdf_type)
                if isinstance(term, URIRef)
                and self._uri_to_short_name(str(term)).casefold() == local
            ]
            return matches[0] if len(matches) == 1 else None

        counted_class = unique_term(counted_token, OWL.Class)
        group_property = unique_term(group_token, OWL.DatatypeProperty)
        if counted_class is None or group_property is None:
            return False
        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"\bPREFIX\s+([A-Za-z_]\w*):\s*<([^>]+)>",
                structural_text,
                re.IGNORECASE,
            )
        }

        def expand(token: str) -> URIRef | None:
            if token.startswith("<") and token.endswith(">"):
                return URIRef(token[1:-1])
            if ":" not in token:
                return None
            prefix, local = token.split(":", 1)
            namespace = prefixes.get(prefix)
            return URIRef(namespace + local) if namespace else None

        iri = r"(?:<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        variable = r"\?[A-Za-z_]\w*"
        counted_variables = {
            match.group("subject")
            for match in re.finditer(
                rf"(?P<subject>{variable})\s+(?:a|rdf:type)\s+"
                rf"(?P<class>{iri})\s*[.;]",
                structural_text,
                re.IGNORECASE,
            )
            if expand(match.group("class")) == counted_class
        }
        group_variables = {
            match.group("object")
            for match in re.finditer(
                rf"(?P<subject>{variable})\s+(?P<property>{iri})\s+"
                rf"(?P<object>{variable})\s*[.;]",
                structural_text,
                re.IGNORECASE,
            )
            if expand(match.group("property")) == group_property
        }
        if len(counted_variables) != 1 or len(group_variables) != 1:
            return False
        counted_variable = next(iter(counted_variables))
        group_variable = next(iter(group_variables))
        # The GROUP BY value is a scalar bound by the declared datatype
        # property.  Reusing it as a triple subject is a malformed LLM repair
        # that invents a second entity path; reject it so the schema compiler
        # can rebuild the one-hop aggregate instead of executing that shape.
        if re.search(
            rf"(?:^|[{{\n.])\s*{re.escape(group_variable)}\s+{iri}\s+",
            structural_text,
            re.IGNORECASE,
        ):
            return False
        alias_name = alias.lstrip("?")
        select = re.search(
            r"\bSELECT\b(?P<projection>.*?)\bWHERE\b",
            structural_text,
            re.IGNORECASE | re.DOTALL,
        )
        if select is None:
            return False
        projection = select.group("projection")
        aggregate = re.search(
            r"COUNT\s*\(\s*(?:DISTINCT\s+)?(?P<variable>\?[A-Za-z_]\w*)"
            r"\s*\)\s+AS\s+(?P<alias>\?[A-Za-z_]\w*)",
            projection,
            re.IGNORECASE,
        )
        grouped = set(re.findall(
            r"\?[A-Za-z_]\w*",
            re.search(
                r"\bGROUP\s+BY\b(?P<group>.*?)(?:\bHAVING\b|\bORDER\s+BY\b|"
                r"\bLIMIT\b|$)",
                structural_text,
                re.IGNORECASE | re.DOTALL,
            ).group("group"),
        )) if re.search(r"\bGROUP\s+BY\b", structural_text, re.IGNORECASE) else set()
        projected_variables = set(re.findall(variable, projection))
        return bool(
            aggregate
            and aggregate.group("variable") == counted_variable
            and aggregate.group("alias").lstrip("?").casefold()
            == alias_name.casefold()
            and group_variable in projected_variables
            and group_variable in grouped
        )

    def _deterministic_count_aggregation_sparql_from_plan(
        self,
        sub_question: str,
        dependencies: list | None,
        required_entities: list[str],
    ) -> str | None:
        """Compile one unambiguous COUNT/GROUP BY atom from the formal plan.

        The planner has already established the semantic work here: it names
        one counted OWL class, one grouping key and the object's one-hop
        relation.  If a model drops that contract twice, asking it again adds
        randomness without adding knowledge.  This compiler therefore uses
        only the active OWL and the request-local formal plan; it never reads
        mappings, tables, question IDs or answer values.

        It deliberately accepts a narrow shape: one ObjectProperty, unique
        domain/range, a group key on the opposite endpoint and dependency
        filters that resolve to one of those endpoints.  More complex
        aggregates still fail closed rather than silently dropping a clause.
        """
        if not self.has_ontology or required_entities:
            return None
        declaration = self._declared_count_aggregation(sub_question)
        if declaration is None:
            return None
        counted_token, alias, group_token = declaration

        # A literal/comparison in an aggregate node is a real user constraint.
        # The tiny compiler below has no place to preserve an arbitrary one,
        # so leave those nodes to the normal repair path.
        unquoted = re.sub(
            r'''(?s)(?:"""(?:\\.|(?!""").)*"""|'''
            + r"'''(?:\\.|(?!''').)*'''"
            + r'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''',
            " ",
            sub_question or "",
        )
        if re.search(
            r"(?:条件|condition|filter|where)\s*[:：]|"
            r"(?:!=|>=|<=|(?<!-)>(?!=)|(?<!<)<(?!=)|\b(?:IN|LIKE|BETWEEN)\b)|"
            r"\b(?:ORDER\s+BY|LIMIT|OFFSET|HAVING|OPTIONAL|UNION|MINUS|"
            r"BIND|VALUES|SERVICE)\b",
            unquoted,
            re.IGNORECASE,
        ):
            return None

        def unique_term(token: str, rdf_type: URIRef) -> URIRef | None:
            local = token.split(":", 1)[-1].casefold()
            matches = [
                term
                for term in self.ontology.subjects(RDF.type, rdf_type)
                if isinstance(term, URIRef)
                and self._uri_to_short_name(str(term)).casefold() == local
            ]
            return matches[0] if len(matches) == 1 else None

        counted_class = unique_term(counted_token, OWL.Class)
        group_property = unique_term(group_token, OWL.DatatypeProperty)
        edges = self._declared_object_properties(sub_question)
        if counted_class is None or group_property is None or len(edges) != 1:
            return None
        edge = next(iter(edges))
        edge_domains = {
            value for value in self.ontology.objects(edge, RDFS.domain)
            if isinstance(value, URIRef)
        }
        edge_ranges = {
            value for value in self.ontology.objects(edge, RDFS.range)
            if isinstance(value, URIRef)
        }
        group_domains = {
            value for value in self.ontology.objects(group_property, RDFS.domain)
            if isinstance(value, URIRef)
        }
        if (
            len(edge_domains) != 1
            or len(edge_ranges) != 1
            or len(group_domains) != 1
        ):
            return None
        source_class, target_class = next(iter(edge_domains)), next(iter(edge_ranges))
        group_class = next(iter(group_domains))
        endpoints = {source_class, target_class}
        if counted_class not in endpoints or group_class not in endpoints:
            return None
        if counted_class == group_class:
            return None

        def namespace_of(term: URIRef) -> str | None:
            value = str(term)
            if "#" in value:
                return value.rsplit("#", 1)[0] + "#"
            if "/" in value:
                return value.rsplit("/", 1)[0] + "/"
            return None

        # Legacy Mapping adapters can consume QNames more reliably than full
        # IRIREFs.  This local prefix is derived from the active OWL terms,
        # never from a dataset or a hand-written query pattern.
        namespace = namespace_of(counted_class)
        required_terms = {
            source_class,
            target_class,
            group_class,
            group_property,
            edge,
        }
        use_local_prefix = bool(namespace) and all(
            namespace_of(term) == namespace for term in required_terms
        )

        def render(term: URIRef) -> str:
            value = str(term)
            if use_local_prefix and namespace and value.startswith(namespace):
                return "ont:" + value[len(namespace):]
            return f"<{value}>"

        def variable_name(
            value: str,
            fallback: str,
            *,
            preserve_camel_boundaries: bool = False,
        ) -> str:
            if preserve_camel_boundaries:
                value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
            candidate = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_").lower()
            if not candidate:
                candidate = fallback
            if candidate[0].isdigit():
                candidate = "v_" + candidate
            return "?" + candidate

        group_entity = variable_name(
            self._uri_to_short_name(str(group_class)), "group_entity"
        )
        counted_entity = variable_name(
            self._uri_to_short_name(str(counted_class)), "counted_entity"
        )
        if group_entity == counted_entity:
            return None
        group_variable = variable_name(
            self._uri_to_short_name(str(group_property)),
            "group_key",
            preserve_camel_boundaries=True,
        )
        triples = [
            f"  {group_entity} rdf:type {render(group_class)} .",
            f"  {counted_entity} rdf:type {render(counted_class)} .",
            f"  {group_entity} {render(group_property)} {group_variable} .",
        ]
        if source_class == group_class and target_class == counted_class:
            triples.append(f"  {group_entity} {render(edge)} {counted_entity} .")
        elif source_class == counted_class and target_class == group_class:
            triples.append(f"  {counted_entity} {render(edge)} {group_entity} .")
        else:
            return None

        prefix_lines = f"PREFIX rdf: <{RDF}>\n"
        if use_local_prefix and namespace:
            prefix_lines += f"PREFIX ont: <{namespace}>\n"
        return (
            prefix_lines + "\n"
            f"SELECT {group_variable} (COUNT({counted_entity}) AS {alias}) WHERE {{\n"
            + "\n".join(triples)
            + f"\n}}\nGROUP BY {group_variable}"
        )

    def _enforce_declared_count_aggregation_contract(
        self,
        sparql: str,
        sub_question: str,
        dependencies: list | None,
        ontology_info: dict,
        required_entities: list[str],
    ) -> str:
        """Regenerate once if a declared COUNT/GROUP BY was dropped."""
        declaration = self._declared_count_aggregation(sub_question)
        if declaration is None:
            return sparql
        expected_placeholders: set[str] = set()
        actual_placeholders = set(re.findall(r"<<SUBQUERY_\d+>>", sparql))
        if (
            self._count_aggregation_matches(sparql, declaration)
            and actual_placeholders == expected_placeholders
            and _legal_dependency_filter_placeholders(sparql)
            == expected_placeholders
        ):
            return sparql

        counted_class, alias, group_property = declaration
        dependency_contract = self._format_dependencies(dependencies)
        retry_prompt = f"""你上次生成的 SPARQL 丢失了当前原子计划已明示的聚合契约。

当前原子问题：
{sub_question}

必须计数的类：{counted_class}
聚合别名：{alias}
必须分组的 key 属性：{group_property}
上游依赖契约：
{dependency_contract}

当前请求的形式本体：
前缀：
{ontology_info["prefixes"]}
类：
{ontology_info["classes"]}
属性：
{ontology_info["properties"]}

上次 SPARQL：
{sparql}

只返回修正后的完整 SPARQL，不要解释：
1. SELECT 只投影分组 key 变量与 `(COUNT(?counted_entity) AS {alias})`。
2. ?counted_entity 必须绑定为 {counted_class}，并通过当前计划声明的对象边连接分组实体。
3. 查询末尾写出 `GROUP BY ?group_key`，?group_key 由 {group_property} 绑定。
4. 保留原子步骤的对象属性，不要复写上游路径。
5. 不得输出工作流依赖占位符；跨子查询约束由后续 Rule 6 注入。
"""
        repaired = clean_sparql_output(self.llm.invoke(retry_prompt).content)
        repaired = self._strip_generator_workflow_dependency_filters(repaired)
        repaired_placeholders = set(re.findall(r"<<SUBQUERY_\d+>>", repaired))
        repaired_filter_placeholders = _legal_dependency_filter_placeholders(
            repaired
        )
        missing_entities = self._missing_entity_literals(
            repaired,
            required_entities,
        )
        if (
            not self._count_aggregation_matches(repaired, declaration)
            or repaired_placeholders != expected_placeholders
            or repaired_filter_placeholders != expected_placeholders
            or missing_entities
            or self._used_object_properties(repaired)
            != self._declared_object_properties(sub_question)
        ):
            deterministic = self._deterministic_count_aggregation_sparql_from_plan(
                sub_question,
                [],
                required_entities,
            )
            if (
                deterministic
                and self._count_aggregation_matches(deterministic, declaration)
                and set(re.findall(r"<<SUBQUERY_\d+>>", deterministic))
                == expected_placeholders
                and _legal_dependency_filter_placeholders(deterministic)
                == expected_placeholders
                and not self._missing_entity_literals(
                    deterministic,
                    required_entities,
                )
                and self._used_object_properties(deterministic)
                == self._declared_object_properties(sub_question)
            ):
                print(
                    "🔧 LLM 受限重生成仍未通过聚合契约；"
                    "已从本体与形式计划确定性重建 COUNT/GROUP BY"
                )
                return deterministic
            raise QueryExecutableContractSafetyStop(
                "SPARQL 受限重生成未通过 COUNT/GROUP BY 聚合契约"
            )
        print("🔧 SPARQL 已按原子计划补回 COUNT/GROUP BY 聚合")
        return repaired

    def _prune_unrequested_parallel_relation_union(
        self,
        sparql: str,
        sub_question: str,
    ) -> str:
        """Keep the one formally requested relation in a simple UNION.

        A model sometimes emits ``specific_relation UNION broad_relation``
        even though the atomic plan names exactly one OWL ObjectProperty.  For
        two simple branches over the same endpoint variables and properties
        with identical formal domain/range, the extra branch widens the answer
        beyond the declared step.  Remove it only under that complete proof;
        complex/nested UNIONs and ambiguous requests are left unchanged.
        """
        if not self.has_ontology or "UNION" not in (sparql or "").upper():
            return sparql
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        requested = self._declared_object_properties(sub_question)
        if len(requested) != 1:
            return sparql
        requested_property = next(iter(requested))

        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"PREFIX\s+(\w+):\s*<([^>]+)>", sparql or "", re.IGNORECASE
            )
        }

        def expand(token: str) -> URIRef | None:
            if token.startswith("<") and token.endswith(">"):
                return URIRef(token[1:-1])
            if ":" not in token:
                return None
            prefix, local = token.split(":", 1)
            namespace = prefixes.get(prefix)
            return URIRef(namespace + local) if namespace else None

        triple = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.",
            re.IGNORECASE,
        )
        union = re.compile(
            r"\{\s*(?P<left>[^{}]+?)\s*\}\s*UNION\s*"
            r"\{\s*(?P<right>[^{}]+?)\s*\}",
            re.IGNORECASE | re.DOTALL,
        )

        def branch_relation(body: str):
            matches = []
            for item in triple.finditer(body):
                predicate = expand(item.group("predicate"))
                if predicate in object_properties:
                    matches.append((item, predicate))
            return matches[0] if len(matches) == 1 else None

        def endpoints(prop: URIRef) -> tuple[frozenset, frozenset]:
            return (
                frozenset(self.ontology.objects(prop, RDFS.domain)),
                frozenset(self.ontology.objects(prop, RDFS.range)),
            )

        def is_subproperty(child: URIRef, parent: URIRef) -> bool:
            if child == parent:
                return True
            pending = [child]
            visited: set[URIRef] = set()
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                for ancestor in self.ontology.objects(
                    current,
                    RDFS.subPropertyOf,
                ):
                    if not isinstance(ancestor, URIRef):
                        continue
                    if ancestor == parent:
                        return True
                    pending.append(ancestor)
            return False

        def replace(match: re.Match) -> str:
            left = branch_relation(match.group("left"))
            right = branch_relation(match.group("right"))
            if left is None or right is None:
                return match.group(0)
            left_match, left_property = left
            right_match, right_property = right
            if (
                left_match.group("subject") != right_match.group("subject")
                or left_match.group("object") != right_match.group("object")
                or endpoints(left_property) != endpoints(right_property)
            ):
                return match.group(0)
            if (
                left_property == requested_property
                and right_property != requested_property
                and is_subproperty(left_property, right_property)
            ):
                return match.group("left").strip()
            if (
                right_property == requested_property
                and left_property != requested_property
                and is_subproperty(right_property, left_property)
            ):
                return match.group("right").strip()
            return match.group(0)

        return union.sub(replace, sparql)

    def _prune_unrequested_output_projections(
        self,
        sparql: str,
        dependencies: list | None,
        expected_output_classes: list[str] | None,
    ) -> str:
        """Remove only formally proven extra columns from an independent step.

        A projected variable is removable only when all of these conditions
        hold: the step has no dependency, its plan names at least one explicit
        OWL output class, the SELECT list consists only of plain variables, and
        the variable is tied through an OWL DatatypeProperty (or directly via
        ``rdf:type``) to an explicitly typed non-output class.  Unknown
        variables are preserved, as are all columns of dependent steps because
        they may be required as downstream join keys.
        """
        if (
            not sparql
            or dependencies
            or not expected_output_classes
            or not self.has_ontology
        ):
            return sparql

        select = re.search(
            r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return sparql
        projection = select.group("projection")
        if not re.fullmatch(
            r"(?:\s*\?[A-Za-z_][A-Za-z0-9_]*\s*)+",
            projection,
        ):
            # Expressions, aliases, aggregates and SELECT * require an
            # algebra-aware rewrite; leave them untouched.
            return sparql
        projected = re.findall(r"\?([A-Za-z_][A-Za-z0-9_]*)", projection)
        if len(projected) < 2:
            return sparql

        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"\bPREFIX\s+([A-Za-z_][\w.-]*):\s*<([^>]+)>",
                sparql,
                re.IGNORECASE,
            )
        }

        def expand(token: str) -> URIRef | None:
            token = token.strip()
            if token.startswith("<") and token.endswith(">"):
                return URIRef(token[1:-1])
            if ":" not in token:
                return None
            prefix, local = token.split(":", 1)
            namespace = prefixes.get(prefix)
            return URIRef(namespace + local) if namespace else None

        declared_classes = {
            term
            for term in self.ontology.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
        }
        datatype_properties = {
            term
            for term in self.ontology.subjects(RDF.type, OWL.DatatypeProperty)
            if isinstance(term, URIRef)
        }
        if not declared_classes or not datatype_properties:
            return sparql

        iri_token = r"(?:<[^>]+>|[A-Za-z_][\w.-]*:[A-Za-z_][\w.-]*)"
        variable = r"\?[A-Za-z_][A-Za-z0-9_]*"
        classes_by_subject: dict[str, set[URIRef]] = {}
        for match in re.finditer(
            rf"(?P<subject>{variable})\s+(?:a|rdf:type)\s+"
            rf"(?P<class>{iri_token})\s*[.;]",
            sparql,
            re.IGNORECASE,
        ):
            class_uri = expand(match.group("class"))
            if class_uri in declared_classes:
                classes_by_subject.setdefault(
                    match.group("subject")[1:],
                    set(),
                ).add(class_uri)

        classes_by_projection: dict[str, set[URIRef]] = {
            name: set(classes_by_subject.get(name, set()))
            for name in projected
        }
        for match in re.finditer(
            rf"(?P<subject>{variable})\s+(?P<predicate>{iri_token})\s+"
            rf"(?P<object>{variable})\s*[.;]",
            sparql,
            re.IGNORECASE,
        ):
            object_name = match.group("object")[1:]
            if object_name not in classes_by_projection:
                continue
            predicate = expand(match.group("predicate"))
            if predicate not in datatype_properties:
                continue
            subject_name = match.group("subject")[1:]
            classes_by_projection[object_name].update(
                classes_by_subject.get(subject_name, set())
            )

        expected_locals = {
            self._uri_to_short_name(value).casefold()
            for value in expected_output_classes
            if str(value).strip()
        }

        def related_to_expected(class_uri: URIRef) -> bool:
            if self._uri_to_short_name(str(class_uri)).casefold() in expected_locals:
                return True
            # A subclass/superclass projection is not a proven extra output.
            # Preserve it rather than narrowing a legitimate class hierarchy.
            pending = [class_uri]
            visited: set[URIRef] = set()
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                for parent in self.ontology.objects(current, RDFS.subClassOf):
                    if not isinstance(parent, URIRef):
                        continue
                    if self._uri_to_short_name(str(parent)).casefold() in expected_locals:
                        return True
                    pending.append(parent)
            for expected in declared_classes:
                if self._uri_to_short_name(str(expected)).casefold() not in expected_locals:
                    continue
                pending = [expected]
                visited = set()
                while pending:
                    current = pending.pop()
                    if current in visited:
                        continue
                    visited.add(current)
                    for parent in self.ontology.objects(current, RDFS.subClassOf):
                        if not isinstance(parent, URIRef):
                            continue
                        if parent == class_uri:
                            return True
                        pending.append(parent)
            return False

        kept: list[str] = []
        removed: list[str] = []
        for name in projected:
            proved_classes = classes_by_projection.get(name, set())
            if proved_classes and not any(
                related_to_expected(class_uri)
                for class_uri in proved_classes
            ):
                removed.append(name)
            else:
                # No formal ownership proof means the variable is unknown and
                # therefore must survive this fail-closed rewrite.
                kept.append(name)

        if not removed or not kept:
            return sparql
        rewritten_projection = " ".join(f"?{name}" for name in kept) + "\n"
        return (
            sparql[:select.start("projection")]
            + rewritten_projection
            + sparql[select.end("projection"):]
        )

    @staticmethod
    def _strict_sparql_bgp_triples(
        sparql: str,
    ) -> list[tuple[object, object, object]] | None:
        """Return RDFLib-expanded BGP triples, or ``None`` on invalid SPARQL.

        RDFLib expands Turtle property lists (``;``/``,``) and QName terms
        before producing the algebra.  Identity completion and dependency
        hand-off selection must use that structural view: matching source text
        line-by-line can miss an omitted repeated subject and create a second
        binding for an OWL key that is already present.  Parse failures remain
        fail-closed; a partial textual interpretation is never used.
        """
        try:
            algebra = translateQuery(parseQuery(
                dependency_placeholders_as_sparql_literals(sparql or "")
            )).algebra
        except Exception:
            return None

        triples: list[tuple[object, object, object]] = []

        def visit(node: object) -> None:
            if isinstance(node, CompValue):
                if node.name == "BGP":
                    triples.extend(node.get("triples", []))
                    return
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, dict):
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, (list, tuple, set)):
                for value in node:
                    visit(value)

        visit(algebra)
        return triples

    def _complete_expected_output_identity_projections(
        self,
        sparql: str,
        expected_output_classes: list[str] | None,
    ) -> str:
        """Project the unique OWL key of every declared output endpoint.

        The planner's output-class contract is formal and request-local.  If
        the generated graph already contains exactly one explicitly typed
        endpoint of such a class, and OWL declares exactly one datatype key
        for that class, its key is the entity value that must cross the query
        boundary.  This helper binds/projects only that proven key.  Ambiguous
        classes, subjects, keys, SELECT expressions and missing prefixes all
        fail closed; no table, field value, entity or benchmark id is known.
        """
        if not sparql or not expected_output_classes or not self.has_ontology:
            return sparql
        select = re.search(
            r"\bSELECT\b(?P<distinct>\s+DISTINCT)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return sparql
        projection = select.group("projection")
        projected = re.findall(r"\?[A-Za-z_]\w*", projection)
        if (
            not projected
            or re.sub(r"\?[A-Za-z_]\w*", "", projection).strip()
        ):
            return sparql

        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"\bPREFIX\s+([A-Za-z_]\w*):\s*<([^>]+)>",
                sparql,
                re.IGNORECASE,
            )
        }

        def render(term: URIRef) -> str:
            value = str(term)
            matches = [
                (len(namespace), prefix, namespace)
                for prefix, namespace in prefixes.items()
                if value.startswith(namespace)
            ]
            if not matches:
                return f"<{value}>"
            _length, prefix, namespace = max(matches)
            return f"{prefix}:{value[len(namespace):]}"

        declared_classes = {
            term
            for term in self.ontology.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
        }
        expected_uris: list[URIRef] = []
        for expected in expected_output_classes:
            matches = [
                term
                for term in declared_classes
                if self._uri_to_short_name(str(term)).casefold()
                == self._uri_to_short_name(str(expected)).casefold()
            ]
            if len(matches) != 1:
                continue
            expected_uris.append(matches[0])

        triples = self._strict_sparql_bgp_triples(sparql)
        if triples is None:
            return sparql
        typed_subjects: dict[URIRef, set[Variable]] = {}
        for subject, predicate, obj in triples:
            if (
                isinstance(subject, Variable)
                and predicate == RDF.type
                and isinstance(obj, URIRef)
                and obj in declared_classes
            ):
                typed_subjects.setdefault(obj, set()).add(subject)

        # A selected citation and a fact from the same record describe a
        # source observation. Include its OWL key even when the next step
        # consumes a different entity. DISTINCT must not merge two such
        # observations just because their requested attributes are identical.
        # Only extend a flat SELECT: lifting a key from a nested OPTIONAL
        # would force records to exist for otherwise unbound inputs.
        structural = mask_sparql_comments_and_strings(sparql)
        if self.allow_generation_repair and structural.count("{") == 1:
            citation_properties = set(self.ontology.subjects(RDFS.subPropertyOf, DCTERMS.references))
            if citation_properties:
                projected_terms = {Variable(name[1:]) for name in projected}
                for class_uri, subjects in typed_subjects.items():
                    if len(subjects) != 1 or class_uri in expected_uris:
                        continue
                    subject = next(iter(subjects))
                    record_fields = {
                        predicate for owner, predicate, value in triples
                        if owner == subject and value in projected_terms
                        and (predicate, RDF.type, OWL.DatatypeProperty) in self.ontology
                    }
                    if record_fields & citation_properties and record_fields - citation_properties:
                        expected_uris.append(class_uri)

        additions: list[str] = []
        added_variables: list[str] = []
        rewritten_projected = list(projected)
        occupied = set(re.findall(r"\?[A-Za-z_]\w*", sparql))
        for class_uri in dict.fromkeys(expected_uris):
            subjects = typed_subjects.get(class_uri, set())
            if len(subjects) != 1:
                continue
            keys: set[URIRef] = set()
            for key_list in self.ontology.objects(class_uri, OWL.hasKey):
                try:
                    keys.update(
                        value
                        for value in Collection(self.ontology, key_list)
                        if isinstance(value, URIRef)
                    )
                except Exception:
                    keys.clear()
                    break
            if len(keys) != 1:
                continue
            key = next(iter(keys))
            if (key, RDF.type, OWL.DatatypeProperty) not in self.ontology:
                continue
            subject_term = next(iter(subjects))
            subject = f"?{subject_term}"
            key_token = render(key)
            bindings = {
                obj
                for triple_subject, predicate, obj in triples
                if triple_subject == subject_term
                and predicate == key
                and isinstance(obj, Variable)
            }
            if len(bindings) == 1:
                variable = f"?{next(iter(bindings))}"
            elif bindings:
                continue
            else:
                base = "?" + re.sub(
                    r"\W+",
                    "_",
                    self._uri_to_short_name(str(key)),
                ).strip("_")
                variable = base or "?identity_value"
                suffix = 2
                while variable in occupied:
                    variable = f"{base}_{suffix}"
                    suffix += 1
                occupied.add(variable)
                additions.append(f"  {subject} {key_token} {variable} .")
            # A projected resource node is not a stable cross-source value.
            # When the same typed endpoint has one OWL key, replace that node
            # with its key instead of returning both duplicate representations.
            # This is schema-derived and keeps the public result shape honest.
            if subject in rewritten_projected:
                rewritten_projected = [
                    variable if item == subject else item
                    for item in rewritten_projected
                ]
            elif variable not in rewritten_projected and variable not in added_variables:
                added_variables.append(variable)

        if not added_variables and rewritten_projected == projected:
            return sparql
        rewritten_projection = " ".join(
            list(dict.fromkeys(rewritten_projected + added_variables))
        )
        replacement = "SELECT"
        if select.group("distinct"):
            replacement += " DISTINCT"
        replacement += " " + rewritten_projection + " WHERE"
        rewritten = sparql[:select.start()] + replacement + sparql[select.end():]
        if additions:
            # Keep the source offset while ignoring braces embedded in a
            # string or trailing comment; those are not the outer WHERE end.
            closing = mask_sparql_comments_and_strings(rewritten).rfind("}")
            if closing < 0:
                return sparql
            rewritten = (
                rewritten[:closing].rstrip()
                + "\n"
                + "\n".join(additions)
                + "\n"
                + rewritten[closing:]
            )
        return rewritten

    def _project_explicit_root_constraint_identity(
        self,
        sparql: str,
        expected_output_classes: list[str] | None,
        dependencies: list | None,
    ) -> str:
        """Keep the explicit root entity key beside a one-hop answer key.

        For a root relation query such as "ID=… authored which papers", the
        input identity is useful result context and is already a literal
        constraint in the current query.  Add it only when OWL proves a
        unique typed key on exactly one non-output endpoint.  This improves
        traceability without consulting a database, benchmark, or question
        wording; dependent subqueries deliberately skip the rewrite because
        their upstream key is the authoritative join context.
        """
        if (
            not sparql
            or dependencies
            or not expected_output_classes
            or not self.has_ontology
        ):
            return sparql
        select = re.search(
            r"\bSELECT\b(?P<distinct>\s+DISTINCT)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return sparql
        projection = select.group("projection")
        projected = re.findall(r"\?([A-Za-z_]\w*)", projection)
        if not projected or re.sub(r"\?[A-Za-z_]\w*", "", projection).strip():
            return sparql

        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"\bPREFIX\s+([A-Za-z_]\w*):\s*<([^>]+)>",
                sparql,
                re.IGNORECASE,
            )
        }

        def expand(token: str) -> URIRef | None:
            if token.startswith("<") and token.endswith(">"):
                return URIRef(token[1:-1])
            if ":" not in token:
                return None
            prefix, local = token.split(":", 1)
            namespace = prefixes.get(prefix)
            return URIRef(namespace + local) if namespace else None

        declared_classes = {
            term for term in self.ontology.subjects(RDF.type, OWL.Class)
            if isinstance(term, URIRef)
        }
        expected_locals = {
            self._uri_to_short_name(str(value)).casefold()
            for value in expected_output_classes
            if str(value).strip()
        }
        iri = r"(?:<[^>]+>|[A-Za-z_][\w.-]*:[A-Za-z_][\w.-]*)"
        typed: list[tuple[str, URIRef]] = []
        for match in re.finditer(
            rf"(?P<subject>\?[A-Za-z_]\w*)\s+(?:a|rdf:type)\s+"
            rf"(?P<class>{iri})\s*[.;]",
            sparql,
            re.IGNORECASE,
        ):
            class_uri = expand(match.group("class"))
            if class_uri in declared_classes:
                typed.append((match.group("subject"), class_uri))

        expected_subjects = {
            subject
            for subject, class_uri in typed
            if self._uri_to_short_name(str(class_uri)).casefold()
            in expected_locals
        }
        input_sources_to_expected: set[str] = set()
        for match in re.finditer(
            rf"(?P<source>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{iri})\s+"
            r"(?P<target>\?[A-Za-z_]\w*)\s*[.;]",
            sparql,
            re.IGNORECASE,
        ):
            predicate_uri = expand(match.group("predicate"))
            if (
                predicate_uri is not None
                and (
                    predicate_uri,
                    RDF.type,
                    OWL.ObjectProperty,
                ) in self.ontology
                and match.group("target") in expected_subjects
            ):
                input_sources_to_expected.add(match.group("source"))

        candidates: list[tuple[str, str | None]] = []
        occupied = set(re.findall(r"\?[A-Za-z_]\w*", sparql))
        for subject, class_uri in typed:
            if self._uri_to_short_name(str(class_uri)).casefold() in expected_locals:
                continue
            # Preserve an explicit root identity only when OWL proves it is
            # the subject of the one-hop relation that produces the answer.
            # A target-side input (for example paper -> conference ID=7) is a
            # filter context, not an extra answer column.
            if subject not in input_sources_to_expected:
                continue
            key = self._class_identity_key(class_uri)
            if key is None:
                continue
            key_token = next((
                f"{prefix}:{str(key)[len(namespace):]}"
                for prefix, namespace in prefixes.items()
                if str(key).startswith(namespace)
            ), f"<{key}>")
            match = re.search(
                rf"{re.escape(subject)}\s+{re.escape(key_token)}\s+"
                r"(?P<object>\?[A-Za-z_]\w*|\"(?:\\.|[^\"\\])*\"|"
                r"'(?:\\.|[^'\\])*'|[-+]?\d+(?:\.\d+)?)\s*[.;]",
                sparql,
                re.IGNORECASE,
            )
            if match is None:
                continue
            value = match.group("object")
            if value.startswith("?"):
                candidates.append((value[1:], None))
            else:
                # The key is constrained by a literal, so bind a second copy
                # solely for the result projection.  The original literal
                # constraint remains intact; no filter is relaxed.
                base = "?" + re.sub(
                    r"\W+", "_", self._uri_to_short_name(str(key))
                ).strip("_")
                variable = base or "?root_identity"
                suffix = 2
                while variable in occupied:
                    variable = f"{base}_{suffix}"
                    suffix += 1
                candidates.append((variable[1:], f"  {subject} {key_token} {variable} ."))

        candidates = list(dict.fromkeys(candidates))
        if len(candidates) != 1 or candidates[0][0] in projected:
            return sparql
        variable, addition = candidates[0]
        new_projection = " ".join(
            f"?{name}" for name in projected + [variable]
        )
        replacement = "SELECT"
        if select.group("distinct"):
            replacement += " DISTINCT"
        replacement += f" {new_projection} WHERE"
        rewritten = sparql[:select.start()] + replacement + sparql[select.end():]
        if addition:
            closing = mask_sparql_comments_and_strings(rewritten).rfind("}")
            if closing < 0:
                return sparql
            rewritten = (
                rewritten[:closing].rstrip()
                + "\n"
                + addition
                + "\n"
                + rewritten[closing:]
            )
        return rewritten

    def dependency_handoff_projection_variable(
        self,
        sparql: str,
        handoff_output_class: str | None,
    ) -> str | None:
        """Resolve one class-grounded scalar hand-off in an upstream SELECT.

        The result is proved only when the active OWL uniquely resolves the
        declared class, that class has one ``owl:hasKey`` datatype property,
        the SPARQL has one explicitly typed subject of the class, and the key's
        object is a plain projected variable.  Presentation order and variable
        spelling never select a hand-off column.
        """
        if not sparql or not handoff_output_class or not self.has_ontology:
            return None
        projection = _selected_variables(sparql)
        if not projection:
            return None
        select_match = re.search(
            r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if (
            not select_match
            or re.sub(
                r"\?[A-Za-z_]\w*",
                "",
                select_match.group("projection"),
            ).strip()
        ):
            return None

        declared_classes = {
            value
            for value in self.ontology.subjects(RDF.type, OWL.Class)
            if isinstance(value, URIRef)
        }
        requested_local = self._uri_to_short_name(
            str(handoff_output_class)
        ).casefold()
        matching_classes = [
            value
            for value in declared_classes
            if self._uri_to_short_name(str(value)).casefold() == requested_local
        ]
        if len(matching_classes) != 1:
            return None
        class_uri = matching_classes[0]

        keys: set[URIRef] = set()
        for key_list in self.ontology.objects(class_uri, OWL.hasKey):
            try:
                keys.update(
                    value
                    for value in Collection(self.ontology, key_list)
                    if isinstance(value, URIRef)
                )
            except Exception:
                return None
        if len(keys) != 1:
            return None
        key_uri = next(iter(keys))
        if (key_uri, RDF.type, OWL.DatatypeProperty) not in self.ontology:
            return None

        triples = self._strict_sparql_bgp_triples(sparql)
        if triples is None:
            return None
        typed_subjects = {
            subject
            for subject, predicate, obj in triples
            if isinstance(subject, Variable)
            and predicate == RDF.type
            and obj == class_uri
        }
        if len(typed_subjects) != 1:
            return None
        subject = next(iter(typed_subjects))
        candidates = {
            str(obj)
            for triple_subject, predicate, obj in triples
            if triple_subject == subject
            and predicate == key_uri
            and isinstance(obj, Variable)
        }
        if len(candidates) != 1:
            return None
        candidate = next(iter(candidates))
        return candidate if candidate in projection else None

    def _annotate_dependency_handoff_projections(
        self,
        dependencies: list | None,
    ) -> list:
        """Copy dependency records and attach their formally selected column."""
        annotated = []
        for dependency in dependencies or []:
            item = dict(dependency)
            if str(item.get("handoff_projection_variable", "") or "").strip():
                # Already proved by the workflow/generator boundary. Preserve
                # it verbatim; this also keeps lightweight callers that only
                # format an audited dependency independent of ontology state.
                annotated.append(item)
                continue
            handoff_class = item.get("handoff_output_class")
            if not handoff_class:
                # Backward-compatible formal proof: an older caller may not
                # carry consumer-scoped metadata, but a dependency declaring
                # exactly one OWL output class has only one possible hand-off.
                # Multi-output dependencies still require the new explicit
                # handoff_output_class and never fall back to column zero.
                declared_outputs = [
                    str(value).strip()
                    for value in item.get("expected_output_classes", [])
                    if str(value).strip()
                ]
                if len(declared_outputs) == 1:
                    handoff_class = declared_outputs[0]
                    item["handoff_output_class"] = handoff_class
            handoff_variable = self.dependency_handoff_projection_variable(
                item.get("generated_sparql", item.get("sparql", "")),
                handoff_class,
            )
            if handoff_variable:
                item["handoff_projection_variable"] = handoff_variable
            annotated.append(item)
        return annotated

    def generate_sparql(
        self,
        sub_question,
        dependencies=None,
        root_question: str | None = None,
        expected_output_classes: list[str] | None = None,
    ):
        """生成SPARQL查询，支持依赖关系"""
        ontology_info = self._extract_ontology_info()

        dependencies = self._annotate_dependency_handoff_projections(
            dependencies
        )

        # 构建依赖信息字符串
        dependencies_str = self._format_dependencies(
            dependencies,
            expose_placeholder=False,
        )

        sparql_query = self.sparql_prompt.format(
            sub_question=sub_question,
            ontology_prefixes=ontology_info["prefixes"],
            ontology_classes=ontology_info["classes"],
            ontology_properties=ontology_info["properties"],
            ontology_example_triples=ontology_info["example_triples"],
            dependencies=dependencies_str,
            root_question=root_question or sub_question,
        )

        result = self.llm.invoke(sparql_query)
        # Query annotations declare correlated inputs; actual values are supplied only by the executor.
        self.input_row_keys = {}
        if self.allow_generation_repair:
            for dep_id, variables in re.findall(
                r"(?im)^\s*#\s*@input-row\s+(\d+)\s+((?:\?[A-Za-z_]\w*[ \t]*)+)\s*$",
                result.content,
            ):
                self.input_row_keys[int(dep_id)] = re.findall(r"\?([A-Za-z_]\w*)", variables)

        print(f"\n🔍 LLM原始输出:\n{result.content[:800]}")

        cleaned_sparql = clean_sparql_output(result.content)
        # 保存模型未经任何生成后校正的查询，供 UI 和消融审计展示。该值只
        # 描述本次调用，不参与后续依赖解析、路由或执行。
        self.last_raw_sparql = cleaned_sparql
        cleaned_sparql = self._strip_generator_workflow_dependency_filters(
            cleaned_sparql
        )
        # DISTINCT 补写会改变模型原始 SPARQL；它属于生成后质量修复，必须和
        # 其他修复能力一起受 repair 开关控制。
        if self.allow_generation_repair:
            cleaned_sparql = self._ensure_distinct_entity_rows(cleaned_sparql)
        # 跨子查询占位符不属于生成器输出。生成器只处理当前
        # 原子 BGP；QueryWorkflow 在 repair ON 时由 Rule 6 统一注入依赖。
        if self.allow_generation_repair:
            cleaned_sparql = self._prune_unrequested_parallel_relation_union(
                cleaned_sparql,
                sub_question,
            )

        # 保护"用户点名的实体"不被模型悄悄丢掉。
        # 例如问题明确点名 Entity-A，若生成的查询没有这个字面量，
        # 查询就会退化成"所有与饲养效率相关的微生物"，下游结果必然爆炸。
        # 这是通用的输入约束守恒，不依赖 GMQA/RODI 或任何固定数据库名。
        #
        required_entities = self._extract_explicit_entities(
            sub_question,
            schema_words=self._schema_lexicon(),
        )
        if self.allow_generation_repair:
            # A COUNT/GROUP BY node can arrive with a bare dependency
            # placeholder.  That text is not parseable SPARQL, but the formal
            # aggregate declaration plus OWL can still determine the exact
            # one-hop query.  Repair the aggregate contract before the general
            # vocabulary/parser gate, otherwise the gate prevents the schema
            # compiler from ever seeing this recoverable structural error.
            cleaned_sparql = self._enforce_declared_count_aggregation_contract(
                cleaned_sparql,
                sub_question,
                dependencies,
                ontology_info,
                required_entities,
            )
            # A relative IRI is syntactically legal SPARQL, but it is not a
            # term in the active OWL.  Converge the complete vocabulary before
            # the older entity/object-edge quality passes so neither the
            # scheduler nor a physical adapter can misreport it as a Mapping
            # gap.  The bounded retry is followed by a formal-plan/OWL-only
            # deterministic fallback for simple atomic steps.
            cleaned_sparql = self._enforce_executable_ontology_vocabulary_contract(
                cleaned_sparql,
                sub_question,
                dependencies,
                ontology_info,
                required_entities,
                expected_output_classes,
            )
        # Empty BGPs and variable/unrouteable predicates are not executable
        # generator outputs. Dependency consumption is deliberately excluded:
        # Rule 6 owns it when repair is ON, while repair OFF is stopped by the
        # workflow dependency gate before routing or database access.
        cleaned_sparql = self._enforce_generation_executable_contract(
            cleaned_sparql,
            sub_question,
            dependencies,
            ontology_info,
            expected_output_classes,
        )
        missing_entities = self._missing_entity_literals(cleaned_sparql, required_entities)
        if missing_entities and self.allow_generation_repair:
            print(f"⚠️ SPARQL遗漏了问题中点名的实体: {missing_entities}，正在要求模型重生成")
            retry_prompt = f"""你刚生成的 SPARQL 丢失了用户明确指定的实体条件：{', '.join(missing_entities)}。
这会把查询扩大为全量查询，是错误的。

原子问题：{sub_question}
原 SPARQL：
{cleaned_sparql}

当前请求的形式本体结构（只含类、属性、domain/range 与普通 label）：
前缀：
{ontology_info["prefixes"]}
类：
{ontology_info["classes"]}
属性：
{ontology_info["properties"]}

请只返回修正后的完整 SPARQL：
1. 必须保留全部原有合法语义；
2. 必须通过合适的数据属性和 FILTER/VALUES，将以下实体作为精确字符串条件写入：{', '.join(missing_entities)}；
3. 不要改成查询所有实体，不要解释。
"""
            repaired = self._ensure_distinct_entity_rows(
                clean_sparql_output(self.llm.invoke(retry_prompt).content)
            )
            repaired = self._strip_generator_workflow_dependency_filters(
                repaired
            )
            still_missing = self._missing_entity_literals(repaired, required_entities)
            if repaired and not still_missing:
                cleaned_sparql = repaired
                print("✅ 已补回命名实体约束")
            else:
                # 安全失败比执行一个范围被放大的查询更好：后者会产生看似合理的假答案。
                raise QueryExecutableContractSafetyStop(
                    "SPARQL 生成遗漏了问题中指定的实体条件，已拒绝执行宽查询："
                    + ", ".join(missing_entities)
                )
        if self.allow_generation_repair:
            cleaned_sparql = self._enforce_declared_object_property_contract(
                cleaned_sparql,
                sub_question,
                dependencies,
                ontology_info,
                required_entities,
            )
            cleaned_sparql = self._enforce_declared_count_aggregation_contract(
                cleaned_sparql,
                sub_question,
                dependencies,
                ontology_info,
                required_entities,
            )
        # 这里不再按"作者/论文/邮箱"等业务概念重写任何数据集的查询。
        # 正确性统一由当前本体的 QueryChecker 与当前 Mapping 的调度器保证。
        if self.allow_generation_repair:
            cleaned_sparql = self._complete_expected_output_identity_projections(
                cleaned_sparql,
                expected_output_classes,
            )
            cleaned_sparql = self._prune_unrequested_output_projections(
                cleaned_sparql,
                dependencies,
                expected_output_classes,
            )
            cleaned_sparql = self._project_explicit_root_constraint_identity(
                cleaned_sparql,
                expected_output_classes,
                dependencies,
            )

        # Every generator-side rewrite above can change SELECT/BGP shape.
        # Perform one final placeholder-free read-only gate; no Rule 6 work and
        # no additional model call are allowed here.
        cleaned_sparql = self._complete_expected_output_identity_projections(
            cleaned_sparql,
            expected_output_classes,
        )
        final_contract_errors = self.generation_executable_contract_violations(
            cleaned_sparql,
            [],
            expected_output_classes,
        )
        if final_contract_errors:
            raise QueryExecutableContractSafetyStop(
                "SPARQL 最终生成可执行合同失败："
                + "；".join(final_contract_errors)
                + "；已在访问数据库前停止。"
            )
        # UI/audit must show exactly the query returned to the workflow, not
        # the earlier candidate that crossed only the first contract pass.
        self.last_contract_sparql = cleaned_sparql

        print(f"\n📝 子问题: {sub_question}")
        print(f"✅ SPARQL长度: {len(cleaned_sparql)} 字符")
        print(f"📄 完整SPARQL:\n{cleaned_sparql}")
        print(f"{'=' * 60}")

        if len(cleaned_sparql) < 100:
            print("⚠️ 警告：SPARQL过短，可能生成失败")
            print(f"原始输出前500字符: {result.content[:500]}")

        return cleaned_sparql

    @staticmethod
    def _ensure_distinct_entity_rows(sparql: str) -> str:
        """为普通实体检索补上 ``DISTINCT``，避免数据库连接产生重复展示行。

        这里不依赖任何本体、数据源或字段名：只根据查询本身判断。COUNT/SUM 等聚合
        需要保留原始多重集语义，因此不会被改写。
        """
        # SPARQL 通常会先声明若干 PREFIX，所以 SELECT 不一定在文本第一行。
        select_pattern = r"^\s*SELECT\b"
        line_flags = re.IGNORECASE | re.MULTILINE
        if not sparql or not re.search(select_pattern, sparql, line_flags):
            return sparql
        if re.search(r"^\s*SELECT\s+DISTINCT\b", sparql, line_flags):
            return sparql
        if re.search(
            r"\b(?:COUNT|SUM|AVG|MIN|MAX|SAMPLE|GROUP_CONCAT)\s*\(",
            mask_sparql_comments_and_strings(sparql),
            re.IGNORECASE,
        ):
            return sparql
        return re.sub(
            r"^(\s*SELECT)\b",
            r"\1 DISTINCT",
            sparql,
            count=1,
            flags=line_flags,
        )

    def _schema_lexicon(self) -> set[str]:
        """Build a request-local vocabulary of OWL class/property names.

        It is used solely to avoid treating a schema field as a user-supplied
        entity.  No instance values, question IDs, tables, or answers are read.
        """
        if not self.has_ontology:
            return set()
        terms = set(self.ontology.subjects(RDF.type, OWL.Class))
        terms.update(self.ontology.subjects(RDF.type, OWL.ObjectProperty))
        terms.update(self.ontology.subjects(RDF.type, OWL.DatatypeProperty))
        lexicon: set[str] = set()
        for term in terms:
            local = self._uri_to_short_name(str(term)).casefold()
            lexicon.add(local)
            lexicon.update(token.casefold() for token in re.findall(r"[A-Za-z]+|\d+", local))
        return lexicon

    @staticmethod
    def _extract_explicit_entities(
        sub_question: str,
        *,
        schema_words: set[str] | None = None,
    ) -> list[str]:
        """Conservatively retain user-supplied entity-like literals.

        The heuristic is language and schema agnostic: quoted/parenthesized
        strings, title-case identifiers and compact alphanumeric identifiers
        are candidates.  OWL-derived field names are excluded dynamically.
        This protects against widened queries without encoding any GMQA term,
        biomedical entity, database field, or expected answer.
        """
        text = (sub_question or "").strip()
        # Formal plans carry the selected physical source for the router.  It
        # is execution metadata, not a user-supplied entity, so lexical entity
        # preservation must never turn a source key into a business FILTER.
        text = re.sub(
            r"(?:^|[;；\n])\s*(?:physical\s+source|物理源)\s*[:：]"
            r"\s*[^;；\n]+",
            " ",
            text,
            flags=re.IGNORECASE,
        ).strip()
        schema_words = schema_words or set()
        candidates: list[str] = []

        # Namespace prefixes containing uppercase letters or digits can look
        # like named entities to the lexical fallback below.  Mask complete
        # QNames whose local part belongs to this request's formal schema, so
        # neither half becomes a fabricated literal constraint.
        lexical_text = text
        qname_spans: list[tuple[int, int]] = []
        for qname in re.finditer(r"\b[A-Za-z_]\w*:(?P<local>[A-Za-z_]\w*)\b", text):
            if qname.group("local").casefold() in schema_words:
                qname_spans.append(qname.span())
        if qname_spans:
            characters = list(text)
            for start, end in qname_spans:
                characters[start:end] = " " * (end - start)
            lexical_text = "".join(characters)

        for match in re.finditer(r"[\"'（(]\s*([A-Za-z][A-Za-z0-9_ .-]{1,80}?)\s*[\"'）)]", text):
            value = match.group(1).strip()
            # A short acronym in parentheses is an alias for the preceding
            # long form, not an independent condition.  Keep the long form
            # and avoid turning an explanatory abbreviation into an extra
            # exact filter.  A standalone acronym remains eligible below.
            preceding_long_form = re.search(
                rf"\b[A-Za-z][A-Za-z0-9 .-]{{2,}}\s*[（(]\s*{re.escape(value)}\s*[）)]",
                text,
            )
            if value.isupper() and len(value) <= 5 and preceding_long_form:
                # Preserve a conservative suffix of the written-out name.
                # The full prefix can include a verb phrase ("retrieve ...");
                # its final two lexical tokens are the least speculative
                # identity literal and work for any parenthesised acronym.
                long_form = text[:match.start()].strip()
                long_tokens = re.findall(r"[A-Za-z][A-Za-z0-9-]*", long_form)
                if len(long_tokens) >= 2:
                    alias_target = " ".join(long_tokens[-2:])
                    if alias_target.casefold() not in schema_words:
                        candidates.append(alias_target)
                continue
            # Parenthesized numeric ranges and comparison descriptions are
            # constraints, not named entities.  Requiring the model to quote
            # them as an entity literal would turn a valid numeric FILTER into
            # a false "missing entity" error.
            if re.search(r"\b(?:range|between|from|to)\b", value, re.IGNORECASE) and re.search(r"\d", value):
                continue
            if value and value.casefold() not in schema_words:
                candidates.append(value)

        # These are ordinary grammatical words rather than dataset vocabulary.
        function_words = {
            "which", "what", "when", "where", "who", "whom", "whose", "why", "how",
            "is", "are", "was", "were", "do", "does", "did", "can", "could", "will", "would",
            "the", "a", "an", "this", "these", "those", "and", "or", "with", "without",
            "from", "into", "onto", "over", "under", "between", "within", "through", "via",
            "for", "of", "in", "on", "at", "by", "as", "than", "then", "if", "so",
            "retrieve", "list", "find", "show", "identify", "return", "determine", "query",
            "search", "get", "give", "using", "based", "following", "given", "considering",
            "according", "comparing", "compared", "including", "excluding", "assuming",
            "constrain", "constrained", "requested", "clause", "identity", "identities",
            "annotation", "annotations", "value", "values", "step", "upstream", "downstream",
        }
        for value in re.findall(r"\b[A-Za-z][A-Za-z0-9_-]*\b", lexical_text):
            normalized = value.casefold()
            if normalized in function_words or normalized in schema_words:
                continue
            # A near miss of a request-local formal term is a schema spelling
            # issue, not an entity literal to inject into FILTER.  Candidates
            # still come only from this request's OWL vocabulary.
            from difflib import get_close_matches
            if get_close_matches(normalized, list(schema_words), n=1, cutoff=0.86):
                continue
            is_title_identifier = value[0].isupper() and not value.isupper() and len(value) >= 3
            is_compact_identifier = bool(re.search(r"\d", value)) and len(value) >= 2
            # A single-letter technical field prefix (for example ``X-axis``)
            # is a measurement label, not a data entity.  Keep codes that
            # include digits, because they may be legitimate identifiers.
            is_single_letter_field = bool(re.fullmatch(r"[A-Za-z]-[a-z][A-Za-z-]*", value))
            if (is_title_identifier or is_compact_identifier) and not is_single_letter_field:
                candidates.append(value)
        return list(dict.fromkeys(candidates))

    @staticmethod
    def _missing_entity_literals(sparql: str, entities) -> list[str]:
        """Return explicit entities absent from every quoted SPARQL literal."""
        missing = []
        quoted_literals = re.findall(r"(?:\"([^\"]*)\"|'([^']*)')", sparql or "")
        literal_texts = [left or right for left, right in quoted_literals]
        for entity in entities:
            if any(entity.casefold() in literal.casefold() for literal in literal_texts):
                continue
            missing.append(entity)
        return missing

    def _format_dependencies(
        self,
        dependencies,
        *,
        expose_placeholder: bool = False,
    ):
        if not dependencies:
            return "无"

        # Direct callers (including older integrations) may bypass
        # generate_sparql(). Apply the same class/key annotation here so the
        # prompt contract remains complete without trusting projection order.
        dependencies = self._annotate_dependency_handoff_projections(
            dependencies
        )

        formatted = []
        for dep in dependencies:
            placeholder = f"<<SUBQUERY_{dep['id']}>>"
            handoff_class = str(
                dep.get("handoff_output_class", "") or ""
            ).strip() or "未声明"
            handoff_variable = str(
                dep.get("handoff_projection_variable", "") or ""
            ).lstrip("?").strip()
            handoff_identity = (
                f"?{handoff_variable}" if handoff_variable else "未能唯一解析"
            )
            output_classes = ", ".join(
                str(value)
                for value in dep.get("expected_output_classes", [])
                if str(value).strip()
            ) or "未声明"
            dependency_header = (
                f"依赖子查询 {dep['id']} (占位符: {placeholder})"
                if expose_placeholder
                else f"依赖子查询 {dep['id']}"
            )
            upstream_columns = _selected_variables(dep.get("generated_sparql") or dep.get("sparql") or "")
            execution_rule = (
                f"  - 规则: {placeholder} 传递已声明的行交接键。"
                if expose_placeholder
                else "  - 规则: 生成阶段不写工作流占位符；后续 Rule 6 "
                "将根据交接身份及明确声明的同行限定列从上游实查行构造约束。"
            )
            formatted.append(
                f"{dependency_header}\n"
                f"  - 上游形式输出类: {output_classes}\n"
                f"  - 本步 OWL 边选定的交接类: {handoff_class}\n"
                f"  - 上游交接身份变量: {handoff_identity}\n"
                f"  - 上游实际投影列: {', '.join('?' + column for column in upstream_columns)}\n"
                f"{execution_rule}"
                f"不要复写上游查询路径，也不要自动继承宿主、干预、"
                f"实验条件、P 值或方向；"
                f"只有当前子问题明确写出某条件时，才在当前 SPARQL 中使用该条件。"
            )

        return "\n".join(formatted)
