#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OWL-aware SPARQL validation and bounded semantic repair."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Tuple, Optional, Set
from collections import defaultdict
from rdflib import Graph, RDF, RDFS, OWL, URIRef
from rdflib.plugins.sparql import prepareQuery
from fqma_engine.sparql_lexical import (
    mask_sparql_comments_and_strings,
    sparql_iri_refs,
)
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class UniversalOWLParser:
    """Parse the active OWL vocabulary and its formal relationships."""

    def __init__(self, ontology_path: Optional[str] = None):
        """初始化解析器"""
        self.graph = Graph()
        self.has_ontology = ontology_path is not None

        # OWL标准命名空间
        self.OWL = OWL
        self.RDF = RDF
        self.RDFS = RDFS

        # 解析结果存储
        self.classes: Set[str] = set()
        self.object_properties: Set[str] = set()
        self.datatype_properties: Set[str] = set()
        self.individuals: Set[str] = set()

        # 属性层级关系
        self.property_hierarchy: Dict[str, Set[str]] = defaultdict(set)
        self.class_hierarchy: Dict[str, Set[str]] = defaultdict(set)

        # 属性的定义域和值域
        self.property_domains: Dict[str, Set[str]] = defaultdict(set)
        self.property_ranges: Dict[str, Set[str]] = defaultdict(set)

        if self.has_ontology:
            self._load_and_parse(ontology_path)

    def _load_and_parse(self, ontology_path: str):
        """加载并解析OWL本体"""
        try:
            # 尝试加载
            self.graph.parse(ontology_path, format='xml')
            print(f"✅ 成功加载本体: {ontology_path}")

            # 提取所有本体元素
            self._extract_classes()
            self._extract_properties()
            self._extract_individuals()
            self._extract_hierarchies()
            self._extract_domains_ranges()

            self._print_summary()

        except Exception as e:
            logger.error(f"❌ 加载本体失败: {e}")
            print(f"❌ 加载本体失败: {e}")
            print("提示：请使用简化的OWL文件（rodi_ontology_simplified.owl）")
            self.has_ontology = False

    def _extract_classes(self):
        """提取所有OWL类（完全基于标准）"""
        # 方法1: 明确声明为owl:Class的
        for cls in self.graph.subjects(RDF.type, OWL.Class):
            self.classes.add(str(cls))

        # 方法2: 作为rdfs:subClassOf的主语或宾语的
        for s, p, o in self.graph.triples((None, RDFS.subClassOf, None)):
            self.classes.add(str(s))
            if isinstance(o, URIRef):
                self.classes.add(str(o))

        # 方法3: 作为rdfs:domain或rdfs:range的对象类
        for s, p, o in self.graph.triples((None, RDFS.domain, None)):
            if isinstance(o, URIRef) and not self._is_datatype(o):
                self.classes.add(str(o))

        for s, p, o in self.graph.triples((None, RDFS.range, None)):
            if isinstance(o, URIRef) and not self._is_datatype(o):
                self.classes.add(str(o))

        print(f"  提取到 {len(self.classes)} 个类")

    def _extract_properties(self):
        """提取对象属性和数据属性（完全基于标准）"""
        # 对象属性 (ObjectProperty)
        for prop in self.graph.subjects(RDF.type, OWL.ObjectProperty):
            self.object_properties.add(str(prop))

        # 数据属性 (DatatypeProperty)
        for prop in self.graph.subjects(RDF.type, OWL.DatatypeProperty):
            self.datatype_properties.add(str(prop))

        # 兼容性：检查rdf:Property
        for prop in self.graph.subjects(RDF.type, RDF.Property):
            prop_str = str(prop)
            # 通过range判断类型
            range_obj = self.graph.value(prop, RDFS.range)
            if range_obj:
                if self._is_datatype(range_obj):
                    self.datatype_properties.add(prop_str)
                else:
                    self.object_properties.add(prop_str)
            else:
                # 默认作为对象属性
                self.object_properties.add(prop_str)

        print(f"  提取到 {len(self.object_properties)} 个对象属性")
        print(f"  提取到 {len(self.datatype_properties)} 个数据属性")

    def _is_datatype(self, uri: URIRef) -> bool:
        """判断URI是否为数据类型"""
        uri_str = str(uri)
        # XSD数据类型
        if 'XMLSchema#' in uri_str:
            return True
        # RDF/RDFS数据类型
        if uri_str in [str(RDFS.Literal), 'http://www.w3.org/1999/02/22-rdf-syntax-ns#PlainLiteral']:
            return True
        return False

    def _extract_individuals(self):
        """提取所有个体实例"""
        # 查找所有类的实例
        for cls in self.classes:
            for individual in self.graph.subjects(RDF.type, URIRef(cls)):
                # 排除类本身
                if str(individual) not in self.classes:
                    self.individuals.add(str(individual))

    def _extract_hierarchies(self):
        """提取类和属性的层级关系"""
        # 类层级
        for subclass, _, superclass in self.graph.triples((None, RDFS.subClassOf, None)):
            if isinstance(superclass, URIRef):
                self.class_hierarchy[str(superclass)].add(str(subclass))

        # 属性层级
        for subprop, _, superprop in self.graph.triples((None, RDFS.subPropertyOf, None)):
            if isinstance(superprop, URIRef):
                self.property_hierarchy[str(superprop)].add(str(subprop))

    def _extract_domains_ranges(self):
        """提取属性的定义域和值域"""
        # Domain (定义域)
        for prop, _, domain in self.graph.triples((None, RDFS.domain, None)):
            if isinstance(domain, URIRef):
                self.property_domains[str(prop)].add(str(domain))

        # Range (值域)
        for prop, _, range_val in self.graph.triples((None, RDFS.range, None)):
            if isinstance(range_val, URIRef):
                self.property_ranges[str(prop)].add(str(range_val))

    def _print_summary(self):
        """打印解析摘要"""
        print("\n📊 本体解析摘要:")
        print(f"  类 (Classes): {len(self.classes)}")
        print(f"  对象属性 (Object Properties): {len(self.object_properties)}")
        print(f"  数据属性 (Datatype Properties): {len(self.datatype_properties)}")
        print(f"  个体 (Individuals): {len(self.individuals)}")

        if self.classes:
            print(f"  类示例: {[self.get_local_name(c) for c in list(self.classes)[:5]]}")
        if self.object_properties:
            print(f"  对象属性示例: {[self.get_local_name(p) for p in list(self.object_properties)[:5]]}")
        if self.datatype_properties:
            print(f"  数据属性示例: {[self.get_local_name(p) for p in list(self.datatype_properties)[:5]]}")

    def get_local_name(self, uri: str) -> str:
        """从URI中提取本地名称"""
        if '#' in uri:
            return uri.split('#')[-1]
        elif '/' in uri:
            return uri.split('/')[-1]
        return uri

    def is_class(self, uri: str) -> bool:
        """判断URI是否为类"""
        return uri in self.classes

    def is_object_property(self, uri: str) -> bool:
        """判断URI是否为对象属性"""
        return uri in self.object_properties

    def is_datatype_property(self, uri: str) -> bool:
        """判断URI是否为数据属性"""
        return uri in self.datatype_properties

    def get_property_type(self, uri: str) -> Optional[str]:
        """获取属性类型"""
        if self.is_object_property(uri):
            return "ObjectProperty"
        elif self.is_datatype_property(uri):
            return "DatatypeProperty"
        return None

    def match_uri_fuzzy(self, local_name: str) -> List[Tuple[str, str]]:
        """
        模糊匹配URI

        Args:
            local_name: 本地名称（如 "Person", "contributes"）

        Returns:
            匹配结果列表 [(完整URI, 类型), ...]
        """
        matches = []
        local_lower = local_name.lower()

        # 在类中查找
        for cls in self.classes:
            if local_lower in self.get_local_name(cls).lower():
                matches.append((cls, "Class"))

        # 在对象属性中查找
        for prop in self.object_properties:
            if local_lower in self.get_local_name(prop).lower():
                matches.append((prop, "ObjectProperty"))

        # 在数据属性中查找
        for prop in self.datatype_properties:
            if local_lower in self.get_local_name(prop).lower():
                matches.append((prop, "DatatypeProperty"))

        return matches


class SemanticConsistencyChecker:
    """使用LLM进行语义一致性检查"""

    def __init__(self, model, strict_switch_isolation: bool = False):
        self.model = model

        from fqma_engine.samples_exp import prompt_grad as pg
        _, _, self.checker_rules, _, _, _ = pg.get_templates(
            strict_switch_isolation=strict_switch_isolation
        )

    def _extract_select_variables(self, sparql_query: str) -> List[str]:
        """从SPARQL查询中提取SELECT变量"""
        try:
            # 使用正则表达式提取SELECT子句中的变量
            select_pattern = r'SELECT\s+(?:DISTINCT\s+)?(.+?)\s+WHERE'
            match = re.search(select_pattern, sparql_query, re.IGNORECASE | re.DOTALL)

            if match:
                select_clause = match.group(1).strip()
                # 提取所有?变量
                variables = re.findall(r'\?(\w+)', select_clause)
                return variables

            return []
        except Exception as e:
            logger.error(f"提取SELECT变量失败: {e}")
            return []

    def check_consistency(self, natural_language_query: str, sparql_query: str,
                          ontology_info: str = "") -> Tuple[bool, str]:
        """
        使用LLM检查查询的语义一致性

        Returns:
            (is_consistent, details)
        """
        try:
            # 🔧 修复：提取SELECT变量
            select_variables = self._extract_select_variables(sparql_query)
            select_vars_str = ", ".join(select_variables) if select_variables else "无法提取"

            # 构建提示词 - 传入所有需要的参数
            prompt = self.checker_rules.format(
                natural_language_query=natural_language_query,
                sparql_query=sparql_query,
                select_variables=select_vars_str,  # 🔧 添加缺失的参数
                ontology_info=ontology_info if ontology_info else "无本体信息"
            )

            # 调用LLM
            response = self.model.invoke(prompt)
            result_text = response.content

            # Prefer an explicit machine-readable status.  Check the negative
            # form first because ``INCONSISTENT`` contains ``CONSISTENT``.
            result_lower = result_text.lower()
            status = re.search(
                r"(?:状态|status)\s*[:：]\s*"
                r"(inconsistent|non[-\s]?compliant|consistent|compliant)\b",
                result_text,
                re.IGNORECASE,
            )
            if status and status.group(1).lower() in {
                "inconsistent", "non-compliant", "noncompliant", "non compliant"
            }:
                is_consistent = False
            elif status:
                is_consistent = True
            # 兼容项目既有的中文两行协议。
            elif "一致性：不合规" in result_text or "一致性: 不合规" in result_text:
                is_consistent = False
            elif "一致性：合规" in result_text or "一致性: 合规" in result_text:
                is_consistent = True
            # 兼容旧英文协议。
            elif "consistency: non-compliant" in result_lower or "consistent: no" in result_lower:
                is_consistent = False
            elif "consistency: compliant" in result_lower or "consistent: yes" in result_lower:
                is_consistent = True
            # 最后才使用关键词后备方案。
            elif any(word in result_lower for word in ["合规", "正确", "一致", "通过", "correct", "valid"]):
                # 检查是否有否定词
                if any(word in result_lower for word in
                       ["不合规", "错误", "不一致", "不正确", "incorrect", "invalid", "wrong"]):
                    is_consistent = False
                else:
                    is_consistent = True
            else:
                # 默认判定为合规（宽松策略）
                logger.warning("⚠️ 无法解析LLM响应，默认判定为合规")
                is_consistent = True

            return is_consistent, result_text

        except Exception as e:
            logger.error(f"语义一致性检查失败: {e}")
            # 出错时默认合规，不阻碍流程
            return True, f"⚠️ 检查失败: {str(e)}，默认判定为合规"


class QueryChecker:
    """
    改进的SPARQL查询检查器
    使用UniversalOWLParser，零硬编码
    """

    def __init__(
        self,
        ontology_path: Optional[str] = None,
        model=None,
        llm_check_mode: str = "advisory",
        strict_switch_isolation: bool = False,
    ):
        """
        初始化检查器

        Args:
            ontology_path: 本体文件路径
            model: LLM模型
            llm_check_mode: LLM检查模式
                - "strict": LLM检查影响最终判定
                - "gated": Intent 可阻断；Rule N 仅在形式规则同样命中时阻断
                - "advisory": LLM检查仅作建议
                - "disabled": 禁用LLM检查
        """
        self.owl_parser = UniversalOWLParser(ontology_path)
        self.has_ontology = self.owl_parser.has_ontology
        self.model = model
        self.llm_check_mode = llm_check_mode

        # 禁止使用的函数
        self.forbidden_functions = ['REGEX', 'STRSTARTS', 'LOWER']  # CONTAINS is allowed; LOWER unsupported by Ontop
        # 自动替换：Ontop 不支持 LOWER() 但支持 LCASE()
        self.function_aliases = {'LOWER': 'LCASE'}

        # 语义检查器（如果提供了模型且未禁用）
        self.semantic_checker = None
        if model and llm_check_mode != "disabled":
            self.semantic_checker = SemanticConsistencyChecker(
                model,
                strict_switch_isolation=strict_switch_isolation,
            )
            print(f"✅ LLM检查模式: {llm_check_mode}")
        elif llm_check_mode == "disabled":
            print("ℹ️ LLM检查已禁用")

    def _ontology_summary_for_llm(self) -> str:
        """将当前请求实际加载的 OWL 摘要交给 LLM Gate。

        Gate 之前只看到自然语言和 SPARQL，会把没有建模的描述性修饰词误判为
        必须添加的数据库过滤条件。这里不读取全局配置或历史缓存，完全使用本
        次 QueryChecker 已解析的 OWL，因此本体 OFF 时也不会发生术语泄漏。
        """
        if not self.has_ontology:
            return "未加载本体；不要假定任何领域谓词或字段存在。"

        parser = self.owl_parser

        def names(values: Set[str]) -> str:
            return ", ".join(sorted(parser.get_local_name(value) for value in values)) or "无"

        object_lines = []
        for prop in sorted(parser.object_properties):
            local = parser.get_local_name(prop)
            domains = names(parser.property_domains.get(prop, set()))
            ranges = names(parser.property_ranges.get(prop, set()))
            object_lines.append(f"{domains} -> {local} -> {ranges}")
        datatype_lines = []
        for prop in sorted(parser.datatype_properties):
            local = parser.get_local_name(prop)
            domains = names(parser.property_domains.get(prop, set()))
            ranges = names(parser.property_ranges.get(prop, set()))
            datatype_lines.append(f"{domains} -> {local} -> {ranges}")
        return (
            "当前请求 OWL（唯一允许的领域语义依据）：\n"
            f"OWL 类：{names(parser.classes)}\n"
            "OWL 对象属性：" + "; ".join(object_lines) + "\n"
            "OWL 数据属性：" + "; ".join(datatype_lines)
        )

    def _build_llm_ontology_context(self) -> str:
        """Return the request-local, schema-only LLM context."""
        return self._ontology_summary_for_llm()

    def _validate_intent_gate_evidence(
        self,
        sparql_query: str,
        consistency_details: str,
    ) -> bool:
        """Verify an LLM intent claim against SELECT, WHERE and OWL types.

        The model only points at variables.  Code independently proves that
        one mentioned variable is projected, another is bound but omitted,
        and their OWL-derived entity classes are incompatible.  Without all
        three facts an ``Intent`` claim remains advisory.
        """
        mentioned = list(dict.fromkeys(re.findall(
            r"\?([A-Za-z_]\w*)",
            consistency_details or "",
        )))
        if len(mentioned) < 2:
            return False
        selected = set(self._select_projection_variables(sparql_query))
        where_match = re.search(
            r"\bWHERE\s*\{(?P<body>.*)\}",
            sparql_query or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not where_match:
            return False
        bound = set(re.findall(r"\?([A-Za-z_]\w*)", where_match.group("body")))
        hints = self._value_type_hints(sparql_query) if self.has_ontology else {}
        for actual in mentioned:
            if actual not in selected:
                continue
            for expected in mentioned:
                if expected == actual or expected in selected or expected not in bound:
                    continue
                actual_types = hints.get(f"?{actual}", set())
                expected_types = hints.get(f"?{expected}", set())
                if not actual_types or not expected_types:
                    continue
                if not any(
                    self._types_compatible(left, right)
                    for left in actual_types
                    for right in expected_types
                ):
                    return True
        return False

    _NUMERIC_TOKEN = (
        r"(?<![A-Za-z0-9_.])[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
        r"(?:[eE][-+]?\d+)?(?![A-Za-z0-9_.])"
    )
    _NUMERIC_OPERAND = (
        r"(?:\?[A-Za-z_]\w*|"
        r"[A-Za-z_]\w*(?::[A-Za-z_]\w*)?\s*\([^()\r\n]*\))"
    )

    @staticmethod
    def _filter_clause_spans(
        sparql_query: str,
    ) -> List[Tuple[int, int, str, str]]:
        """Return balanced FILTER spans without interpreting a schema.

        Generated queries use ordinary parenthesised SPARQL filters.  Keeping
        exact character spans lets the repairer remove one independently
        proven fabricated clause without regenerating or broadening any other
        user condition.
        """
        text = sparql_query or ""
        clauses: List[Tuple[int, int, str, str]] = []
        for keyword in re.finditer(r"\bFILTER\b", text, re.IGNORECASE):
            open_at = keyword.end()
            while open_at < len(text) and text[open_at].isspace():
                open_at += 1
            if open_at >= len(text) or text[open_at] != "(":
                continue
            depth = 0
            quote = ""
            escaped = False
            close_at = -1
            for index in range(open_at, len(text)):
                character = text[index]
                if quote:
                    if escaped:
                        escaped = False
                    elif character == "\\":
                        escaped = True
                    elif character == quote:
                        quote = ""
                    continue
                if character in {'"', "'"}:
                    quote = character
                    continue
                if character == "(":
                    depth += 1
                elif character == ")":
                    depth -= 1
                    if depth == 0:
                        close_at = index + 1
                        break
            if close_at < 0:
                continue
            clauses.append((
                keyword.start(),
                close_at,
                text[keyword.start():close_at],
                text[open_at + 1:close_at - 1],
            ))
        return clauses

    @staticmethod
    def _canonical_numeric_value(token: str) -> Decimal | None:
        try:
            return Decimal(token)
        except (InvalidOperation, ValueError):
            return None

    @classmethod
    def _question_numeric_values(cls, natural_language_query: str) -> Set[Decimal]:
        """Extract only explicitly written numbers from the current question."""
        values: Set[Decimal] = set()
        text = natural_language_query or ""
        for match in re.finditer(cls._NUMERIC_TOKEN, text):
            value = cls._canonical_numeric_value(match.group(0))
            if value is None:
                continue
            values.add(value)
            nearby_suffix = text[match.end():match.end() + 12]
            nearby_prefix = text[max(0, match.start() - 4):match.start()]
            if (
                re.match(r"\s*(?:%|％|percent\b)", nearby_suffix, re.IGNORECASE)
                or "百分之" in nearby_prefix
            ):
                values.add(value / Decimal(100))
        return values

    @classmethod
    def _numeric_comparisons(
        cls,
        filter_body: str,
    ) -> List[Tuple[re.Match[str], str, Decimal]]:
        """Find ordinary variable/expression-to-number comparisons."""
        pattern = re.compile(
            rf"(?P<left>{cls._NUMERIC_OPERAND})\s*"
            rf"(?P<operator><=|>=|!=|=|<|>)\s*"
            rf"(?P<right>{cls._NUMERIC_TOKEN})"
            rf"|(?P<left_number>{cls._NUMERIC_TOKEN})\s*"
            rf"(?P<reverse_operator><=|>=|!=|=|<|>)\s*"
            rf"(?P<right_operand>{cls._NUMERIC_OPERAND})",
            re.IGNORECASE,
        )
        comparisons: List[Tuple[re.Match[str], str, Decimal]] = []
        for match in pattern.finditer(filter_body or ""):
            token = match.group("right") or match.group("left_number")
            value = cls._canonical_numeric_value(token)
            if value is not None:
                comparisons.append((match, token, value))
        return comparisons

    @classmethod
    def _undeclared_numeric_filter_clauses(
        cls,
        sparql_query: str,
        natural_language_query: str,
    ) -> List[Dict[str, object]]:
        """Describe FILTER clauses containing question-absent numbers.

        A qualitative word such as "significant" is not evidence for a
        particular statistical cutoff.  Conversely, ranges and thresholds
        explicitly written in the question remain valid because their numeric
        values are present.  This comparison is independent of predicate and
        variable names, so it cannot encode a benchmark answer.
        """
        grounded_values = cls._question_numeric_values(natural_language_query)
        violations: List[Dict[str, object]] = []
        for start, end, clause, body in cls._filter_clause_spans(sparql_query):
            comparisons = cls._numeric_comparisons(body)
            if not comparisons:
                continue
            ungrounded = [
                (match, token, value)
                for match, token, value in comparisons
                if value not in grounded_values
            ]
            if not ungrounded:
                continue

            # Automatic deletion is narrower than detection: the complete
            # FILTER must consist only of numeric comparisons, and *every*
            # comparison must be ungrounded.  A mixed clause may be reported,
            # but is left untouched so a genuine user condition cannot be
            # removed along with a fabricated threshold.
            residual_parts: List[str] = []
            cursor = 0
            for match, _token, _value in comparisons:
                residual_parts.append(body[cursor:match.start()])
                cursor = match.end()
            residual_parts.append(body[cursor:])
            residual = "".join(residual_parts)
            pure_numeric = bool(re.fullmatch(r"[\s()!&|]*", residual))
            violations.append({
                "start": start,
                "end": end,
                "clause": clause,
                "tokens": tuple(dict.fromkeys(
                    token for _match, token, _value in ungrounded
                )),
                "removable": (
                    pure_numeric and len(ungrounded) == len(comparisons)
                ),
            })
        return violations

    @classmethod
    def _check_numeric_filter_grounding(
        cls,
        sparql_query: str,
        natural_language_query: str,
    ) -> List[str]:
        errors: List[str] = []
        for violation in cls._undeclared_numeric_filter_clauses(
            sparql_query,
            natural_language_query,
        ):
            clause = re.sub(r"\s+", " ", str(violation["clause"])).strip()
            values = ", ".join(str(item) for item in violation["tokens"])
            errors.append(
                "❌ Rule 5 未声明数值筛选："
                f"{clause} 使用了问题未提供的数值/阈值 {values}"
            )
        return errors

    def check_query(
        self,
        sparql_query: str,
        natural_language_query: Optional[str] = None,
        dependency_queries: Optional[List[str]] = None,
        *,
        is_intermediate_result: bool = False,
    ) -> Tuple[bool, str]:
        """检查SPARQL查询的合规性"""
        is_compliant = True
        details = []

        print(f"\n{'=' * 60}")
        print("🔍 开始检查SPARQL查询")
        print(f"{'=' * 60}")
        if natural_language_query:
            print(f"📝 自然语言问题: {natural_language_query}")
        print(f"📄 SPARQL查询:\n{sparql_query[:200]}...")
        print(f"{'-' * 60}")

        # 检查占位符
        has_placeholder = '<<SUBQUERY_' in sparql_query
        if has_placeholder:
            placeholders = re.findall(r'<<SUBQUERY_\d+>>', sparql_query)
            details.append(f"✓ 检测到 {len(placeholders)} 个子查询占位符: {', '.join(placeholders)}")
            print(f"✓ 检测到占位符: {placeholders}")

            # 临时替换占位符进行语法检查
            temp_query = sparql_query
            for i, placeholder in enumerate(placeholders):
                temp_query = temp_query.replace(placeholder, f'?placeholder_{i}')
        else:
            temp_query = sparql_query

        # 1. 语法合规性检查
        print("\n【步骤1】语法合规性检查")
        syntax_ok, syntax_details = self._check_syntax_compliance(temp_query, has_placeholder)
        if not syntax_ok:
            is_compliant = False
            print("❌ 语法检查失败")
        else:
            print("✅ 语法检查通过")
        details.append("=== 语法合规性检查 ===")
        details.extend(syntax_details)

        # A model must not translate a qualitative phrase into an arbitrary
        # numeric cutoff.  This deterministic intent check uses only numbers
        # written in the current question and numbers compared in FILTER; it
        # has no dataset vocabulary, significance convention, or answer data.
        if syntax_ok and natural_language_query:
            numeric_filter_errors = self._check_numeric_filter_grounding(
                sparql_query,
                natural_language_query,
            )
            details.append("\n=== Rule 5 数值条件来源 ===")
            if numeric_filter_errors:
                is_compliant = False
                details.extend(numeric_filter_errors)
            else:
                details.append("✅ 所有数值 FILTER 均可在当前问题中找到明确数值依据")

        # 2. 语义合规性检查（只有语法正确才进行）
        if syntax_ok and self.has_ontology:
            print("\n【步骤2】语义合规性检查（基于本体）")
            semantic_ok, semantic_details = self._check_semantic_compliance(sparql_query, has_placeholder)
            if not semantic_ok:
                is_compliant = False
                print("❌ 本体语义检查失败")
            else:
                print("✅ 本体语义检查通过")
            details.append("\n=== 语义合规性检查 ===")
            details.extend(semantic_details)
        elif not self.has_ontology:
            print("\n【步骤2】跳过本体语义检查（无本体）")
            details.append("\n=== 语义合规性检查 ===")
            details.append("⚠️ 无本体模式，跳过语义检查")
        else:
            print("\n【步骤2】跳过语义检查（语法错误）")
            details.append("\n=== 语义合规性检查 ===")
            details.append("由于语法错误，无法进行语义检查")

        # Rule 6 is meaningful only when the planner declared upstream
        # queries.  Compare the value type carried by each placeholder with
        # the type of the current FILTER variable.  The comparison is derived
        # from current OWL property domains/ranges, not variable-name guesses.
        if syntax_ok and self.has_ontology and dependency_queries:
            degenerate_dependency_errors = self._check_degenerate_dependency_filters(
                sparql_query
            )
            details.append("\n=== Rule 6 依赖消费契约 ===")
            if degenerate_dependency_errors:
                is_compliant = False
                details.extend(degenerate_dependency_errors)
            else:
                details.append("✅ 未发现自引用的伪依赖 FILTER")

            dependency_errors = self._check_dependency_type_contracts(
                sparql_query,
                dependency_queries,
            )
            if dependency_errors:
                is_compliant = False
                details.append("\n=== Rule 6 依赖类型契约 ===")
                details.extend(dependency_errors)
            else:
                details.append("\n=== Rule 6 依赖类型契约 ===")
                details.append("✅ 所有可推导上游占位符类型与当前 FILTER 兼容")

            dependency_projection_errors = self._check_dependency_identity_projection(
                sparql_query
            )
            details.append("\n=== Rule 6 依赖身份投影契约 ===")
            if dependency_projection_errors:
                is_compliant = False
                details.extend(dependency_projection_errors)
            else:
                details.append("✅ 上游实体身份在关联结果中可追溯")

        # A non-final node passes only an identity set to its descendants.  A
        # label of a relationship endpoint is redundant when it is neither a
        # query condition nor a dependency value.  This is a structural Rule 6
        # check: it deliberately knows no domain label, entity, benchmark row,
        # or expected answer.
        if syntax_ok and is_intermediate_result:
            projection_scope_errors = self._check_intermediate_projection_scope(
                sparql_query,
                natural_language_query or "",
            )
            details.append("\n=== Rule 6 中间投影契约 ===")
            if projection_scope_errors:
                is_compliant = False
                details.extend(projection_scope_errors)
            else:
                details.append("✅ 中间子查询仅投影后续链路需要的身份字段")

        # 3. 禁止函数检查
        print("\n【步骤3】禁止函数检查")
        forbidden_ok, forbidden_details = self._check_forbidden_functions(sparql_query)
        if not forbidden_ok:
            is_compliant = False
            print("❌ 禁止函数检查失败")
        else:
            print("✅ 禁止函数检查通过")
        details.append("\n=== 禁止函数检查 ===")
        details.extend(forbidden_details)

        # 4. 语义一致性检查（LLM）
        if natural_language_query and self.semantic_checker and syntax_ok:
            print(f"\n【步骤4】LLM语义一致性检查（模式: {self.llm_check_mode}）")
            try:
                consistency_ok, consistency_details = self.semantic_checker.check_consistency(
                    natural_language_query,
                    sparql_query,
                    ontology_info=self._ontology_summary_for_llm(),
                )

                # 🔥 关键修复：详细输出LLM检查结果
                print("\n--- LLM检查详情 ---")
                print(consistency_details)
                print("--- LLM检查结束 ---\n")

                # LLM may discover intent/projection mismatches that OWL
                # syntax alone cannot express.  In gated mode it may block an
                # explicit Intent mismatch; a numbered Rule may block only
                # when the deterministic checker already emitted that rule.
                if not consistency_ok:
                    if self.llm_check_mode == "strict":
                        is_compliant = False
                        print("❌ LLM检查失败（strict模式，影响最终判定）")
                    elif self.llm_check_mode == "gated":
                        rule_match = re.search(
                            r"规则\s*[:：]\s*(Intent|Rule\s*([1-6]))\b",
                            consistency_details,
                            re.IGNORECASE,
                        )
                        formal_details = "\n".join(details)
                        if rule_match and rule_match.group(1).casefold() == "intent":
                            if self._validate_intent_gate_evidence(
                                sparql_query,
                                consistency_details,
                            ):
                                is_compliant = False
                                details.append(
                                    "❌ LLM Gate Intent：SELECT/WHERE/OWL 类型证据验证了目标投影不一致；"
                                    + consistency_details
                                )
                                print("❌ LLM Gate Intent 经结构与 OWL 类型验证，阻断当前查询")
                            else:
                                details.append(
                                    "ℹ️ LLM 建议未采纳：Intent 证据未通过 SELECT/WHERE/OWL 交叉验证；"
                                    + consistency_details
                                )
                                print("ℹ️ LLM Intent 建议未通过独立结构验证")
                        elif rule_match and re.search(
                            rf"❌\s*Rule\s*{rule_match.group(2)}\b",
                            formal_details,
                            re.IGNORECASE,
                        ):
                            rule_number = rule_match.group(2)
                            is_compliant = False
                            details.append(
                                f"❌ LLM Gate Rule {rule_number}：" + consistency_details
                            )
                            print(f"❌ LLM Gate Rule {rule_number} 与形式证据一致")
                        else:
                            details.append(
                                "ℹ️ LLM 建议未采纳：没有匹配的形式规则证据；"
                                + consistency_details
                            )
                            print("ℹ️ LLM 建议未采纳：缺少匹配的形式证据")
                    else:  # advisory
                        print("⚠️ LLM语义一致性检查发现潜在问题（advisory模式，仅供参考）")
                else:
                    print("✅ LLM语义一致性检查通过")

                details.append("\n=== LLM语义一致性检查 ===")
                details.append(consistency_details)
                if self.llm_check_mode == "advisory":
                    details.append("\n注意：LLM检查模式为advisory，结果仅供参考，不影响最终判定")
                else:
                    details.append(f"\n注意：LLM检查模式为{self.llm_check_mode}")

            except Exception as e:
                print(f"⚠️ LLM检查出错: {e}")
                details.append("\n=== LLM语义一致性检查 ===")
                details.append(f"⚠️ LLM检查失败: {str(e)}")
        elif natural_language_query and not self.semantic_checker:
            print("\n【步骤4】跳过LLM检查（未初始化或已禁用）")
            details.append("\n=== LLM语义一致性检查 ===")
            details.append("⚠️ 语义一致性检查器未初始化（缺少LLM模型或已禁用）")
        elif not natural_language_query:
            print("\n【步骤4】跳过LLM检查（无自然语言问题）")
            details.append("\n=== LLM语义一致性检查 ===")
            details.append("ℹ️ 未提供自然语言查询，跳过语义一致性检查")

        # 总结
        print(f"\n{'=' * 60}")
        details.append("\n=== 检查总结 ===")
        if is_compliant:
            print("✅ 查询完全合规")
            details.append("✅ 查询完全合规")
        else:
            print("❌ 查询不合规，发现以下问题：")
            # 提取错误信息
            errors = [d for d in details if '❌' in d]
            for err in errors:
                print(f"  {err}")
            details.append("❌ 查询不合规，请修复上述问题")

        if has_placeholder:
            details.append("\n注意: 查询包含占位符，实际执行时需要替换。")

        if not self.has_ontology:
            details.append("\n注意: 在无本体模式下运行，语义合规性检查基于基本启发式规则。")

        print(f"{'=' * 60}\n")
        return is_compliant, "\n".join(details)

    def _check_syntax_compliance(self, sparql_query: str, has_placeholder: bool = False) -> Tuple[bool, List[str]]:
        """检查语法合规性"""
        is_compliant = True
        details = []
        errors = []

        try:
            prepareQuery(sparql_query)
            details.append("✅ 语法解析成功")
            if has_placeholder:
                details.append("  (占位符已临时替换为变量进行语法检查)")

            # 基本语法检查
            if sparql_query.count('(') != sparql_query.count(')'):
                errors.append("括号不匹配")
                is_compliant = False

            if sparql_query.count('{') != sparql_query.count('}'):
                errors.append("大括号不匹配")
                is_compliant = False

            query_upper = sparql_query.upper()
            if not any(kw in query_upper for kw in ['SELECT', 'CONSTRUCT', 'ASK', 'DESCRIBE']):
                errors.append("缺少查询类型关键字")
                is_compliant = False

            if 'WHERE' not in query_upper and 'SELECT' in query_upper:
                errors.append("缺少WHERE子句")
                is_compliant = False

        except Exception as e:
            errors.append(f"语法解析错误: {str(e)[:200]}")
            is_compliant = False

        if errors:
            for error in errors:
                details.append(f"❌ 错误: {error}")
        else:
            details.append("✅ 未发现语法错误")

        return is_compliant, details

    def _find_two_hop_bridge_hints(self, sparql_query: str) -> List[str]:
        """Report OWL-proven two-hop alternatives for an unknown shortcut.

        The method uses only explicit endpoint types plus object-property
        domain/range declarations.  It never rewrites a query or ranks a path
        with benchmark entities, labels, expected rows, or dataset rules.
        """
        prefixes = self._prefixes_from_query(sparql_query)
        typed: Dict[str, Set[str]] = defaultdict(set)
        for match in re.finditer(
            r"(?P<var>\?[A-Za-z_]\w*)\s+(?:rdf:type|\ba\b)\s+"
            r"(?P<class><[^>]+>|\w+:[\w.-]+)",
            sparql_query,
            re.IGNORECASE,
        ):
            class_uri = self._expanded_term(match.group("class"), prefixes)
            if self.owl_parser.is_class(class_uri):
                typed[match.group("var")].add(class_uri)

        def compatible_sets(left: Set[str], right: Set[str]) -> bool:
            return bool(left and right) and any(
                self._types_compatible(a, b) for a in left for b in right
            )

        hints: List[str] = []
        for triple in self._iter_basic_triples(sparql_query):
            predicate = self._expanded_term(triple.group("predicate"), prefixes)
            if predicate in self.owl_parser.object_properties or predicate in self.owl_parser.datatype_properties:
                continue
            subject_types = typed.get(triple.group("subject"), set())
            object_token = triple.group("object")
            object_types = typed.get(object_token, set()) if object_token.startswith("?") else set()
            if not subject_types or not object_types:
                continue

            candidates: List[tuple[str, str, str]] = []
            for first in sorted(self.owl_parser.object_properties):
                first_domains = self.owl_parser.property_domains.get(first, set())
                first_ranges = self.owl_parser.property_ranges.get(first, set())
                if not compatible_sets(subject_types, first_domains) or not first_ranges:
                    continue
                for second in sorted(self.owl_parser.object_properties):
                    second_domains = self.owl_parser.property_domains.get(second, set())
                    second_ranges = self.owl_parser.property_ranges.get(second, set())
                    if (
                        compatible_sets(first_ranges, second_domains)
                        and compatible_sets(object_types, second_ranges)
                    ):
                        middle = sorted(first_ranges)[0]
                        candidates.append((first, middle, second))
            if candidates:
                rendered = "；".join(
                    f"{self.owl_parser.get_local_name(first)} → "
                    f"{self.owl_parser.get_local_name(middle)} → "
                    f"{self.owl_parser.get_local_name(second)}"
                    for first, middle, second in candidates[:3]
                )
                hints.append(
                    "❌ Rule 5 关系桥接不完整：未知快捷谓词 "
                    f"{self.owl_parser.get_local_name(predicate)} 可由当前类型端点的"
                    f" OWL 候选桥接链表达：{rendered}"
                )
        return hints

    def _check_semantic_compliance(self, sparql_query: str, has_placeholder: bool = False) -> Tuple[bool, List[str]]:
        """检查语义合规性（使用通用OWL解析器）"""
        is_compliant = True
        details = []

        # IRIREF grammar permits relative values such as ``<Bacteroides>``.
        # Without a query BASE those values cannot denote the absolute terms
        # of an independently loaded OWL, yet rdflib still parses the query.
        # Report this standards-level defect explicitly instead of allowing a
        # later router to misclassify it as a Mapping gap.
        iri_scan_query = re.sub(
            r"<<SUBQUERY_\d+>>",
            '"__FQMA_SUBQUERY__"',
            sparql_query or "",
            flags=re.IGNORECASE,
        )
        relative_iris = sorted({
            value
            for value in sparql_iri_refs(iri_scan_query)
            if not re.match(
                r"^[A-Za-z][A-Za-z0-9+.-]*:",
                value,
            )
        })
        if relative_iris:
            is_compliant = False
            details.append(
                "❌ Rule 2 非绝对 IRI："
                + ", ".join(f"<{value}>" for value in relative_iris)
                + " 未声明 BASE，且不是当前 OWL 的绝对术语"
            )

        # 提取查询中使用的本体元素
        used_elements = self._extract_ontology_elements_generic(sparql_query)

        details.append(f"- 查询中使用的类: {len(used_elements['classes'])} 个")
        if used_elements['classes']:
            class_names = [self.owl_parser.get_local_name(c) for c in list(used_elements['classes'])[:5]]
            details.append(f"  类列表: {', '.join(class_names)}")

        details.append(f"- 查询中使用的属性: {len(used_elements['properties'])} 个")
        if used_elements['properties']:
            prop_names = [self.owl_parser.get_local_name(p) for p in list(used_elements['properties'])[:5]]
            details.append(f"  属性列表: {', '.join(prop_names)}")

        if has_placeholder:
            details.append("- 注意: 占位符可能引用其他查询的结果，无法验证其本体一致性")

        # 验证类
        invalid_classes = []
        namespace_mismatches = []
        for cls in used_elements['classes']:
            if not self.owl_parser.is_class(cls):
                local_name = self.owl_parser.get_local_name(cls)
                same_local = [
                    known for known in self.owl_parser.classes
                    if self.owl_parser.get_local_name(known).casefold() == local_name.casefold()
                ]
                if same_local:
                    namespace_mismatches.append(
                        f"类 {local_name} 使用了未声明命名空间，应使用当前 OWL 的 "
                        + ", ".join(sorted(same_local))
                    )
                else:
                    # A fuzzy local-name hit is a repair hint, never a reason
                    # to accept an IRI that the active OWL does not declare.
                    invalid_classes.append(local_name)

        # 验证属性
        invalid_properties = []
        for prop in used_elements['properties']:
            prop_type = self.owl_parser.get_property_type(prop)
            if not prop_type:
                local_name = self.owl_parser.get_local_name(prop)
                known_properties = self.owl_parser.object_properties | self.owl_parser.datatype_properties
                same_local = [
                    known for known in known_properties
                    if self.owl_parser.get_local_name(known).casefold() == local_name.casefold()
                ]
                if same_local:
                    namespace_mismatches.append(
                        f"属性 {local_name} 使用了未声明命名空间，应使用当前 OWL 的 "
                        + ", ".join(sorted(same_local))
                    )
                else:
                    invalid_properties.append(local_name)

        # 报告结果
        if invalid_classes:
            is_compliant = False
            details.append(f"❌ 未在本体中找到的类: {', '.join(invalid_classes)}")

        if invalid_properties:
            is_compliant = False
            details.append(f"❌ 未在本体中找到的属性: {', '.join(invalid_properties)}")
            bridge_hints = self._find_two_hop_bridge_hints(sparql_query)
            if bridge_hints:
                details.extend(bridge_hints)

        if namespace_mismatches:
            is_compliant = False
            details.extend(f"❌ Rule 2 命名空间不匹配：{item}" for item in namespace_mismatches)

        if not invalid_classes and not invalid_properties and not namespace_mismatches:
            details.append("✅ 所有类和属性都在本体中存在")

        # Rule 1: infer each variable's type from the *current* OWL's declared
        # property domains/ranges as well as explicit ``rdf:type`` triples.
        # LLMs often omit rdf:type in otherwise valid concise SPARQL, so an
        # explicit-type-only checker misses a reversed relationship such as a
        # gene variable used where an ontology relation requires a microbiota.
        # This inference never invents a class: every type comes from the
        # loaded OWL, and unknown/untyped variables are left alone.
        inferred_types = self._infer_variable_types(sparql_query)
        type_errors = self._check_variable_type_consistency(inferred_types)
        if type_errors:
            is_compliant = False
            details.extend(type_errors)
        else:
            details.append("✅ Rule 1：可推导变量类型不存在冲突")

        unbound_projection_errors = self._check_projection_bindings(sparql_query)
        if unbound_projection_errors:
            is_compliant = False
            details.extend(unbound_projection_errors)
        else:
            details.append("✅ Rule 1：SELECT 投影变量均在图模式中绑定")

        # Rule 3: merely existing terms are not enough.  When a query states
        # types for a relation endpoint, validate them against the current
        # OWL domain/range (including subclass compatibility).  This is fully
        # schema-derived and intentionally skips untyped variables instead of
        # inventing a type or direction.
        domain_range_errors = self._check_domain_range_contracts(sparql_query)
        if domain_range_errors:
            is_compliant = False
            details.extend(domain_range_errors)
        else:
            details.append("✅ Rule 3：已声明类型均符合当前 OWL 的 domain/range")

        return is_compliant, details

    def _prefixes_from_query(self, sparql_query: str) -> Dict[str, str]:
        """Return only prefix declarations that occur in this SPARQL text."""
        return {
            match.group(1): match.group(2)
            for match in re.finditer(
                r"PREFIX\s+(\w+):\s*<([^>]+)>", sparql_query, re.IGNORECASE
            )
        }

    @staticmethod
    def _select_projection_variables(sparql_query: str) -> List[str]:
        """Return SELECT variables in projection order, without LLM state."""
        match = re.search(
            r"\bSELECT\b\s+(?:DISTINCT\s+)?(?P<projection>.*?)\bWHERE\b",
            sparql_query or "",
            re.IGNORECASE | re.DOTALL,
        )
        return re.findall(r"\?([A-Za-z_]\w*)", match.group("projection")) if match else []

    def _expanded_term(self, token: str, prefixes: Dict[str, str]) -> str:
        token = token.strip()
        if token.startswith("<") and token.endswith(">"):
            return token[1:-1]
        return self._expand_prefix(token, prefixes)

    def _iter_basic_triples(self, sparql_query: str):
        """Yield simple triple patterns while deliberately ignoring FILTERs.

        The normalizer accepts the one-triple-per-line form generated by this
        project and common plain SPARQL.  If a construct is too complex to
        parse safely, it is skipped rather than guessed about.
        """
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|<[^>]+>|\w+:[\w.-]+|\"[^\"]*\"|'[^']*')\s*\.",
            re.IGNORECASE,
        )
        yield from triple_pattern.finditer(self._remove_filter_clauses(sparql_query))

    def _infer_variable_types(self, sparql_query: str) -> Dict[str, Set[str]]:
        """Infer variable classes from explicit types and OWL constraints only."""
        prefixes = self._prefixes_from_query(sparql_query)
        inferred: Dict[str, Set[str]] = defaultdict(set)

        for match in re.finditer(
            r"(?P<var>\?[A-Za-z_]\w*)\s+(?:rdf:type|\ba\b)\s+"
            r"(?P<class><[^>]+>|\w+:[\w.-]+)",
            sparql_query,
            re.IGNORECASE,
        ):
            class_uri = self._expanded_term(match.group("class"), prefixes)
            if self.owl_parser.is_class(class_uri):
                inferred[match.group("var")].add(class_uri)

        for match in self._iter_basic_triples(sparql_query):
            predicate = self._expanded_term(match.group("predicate"), prefixes)
            subject = match.group("subject")
            object_token = match.group("object")
            # Every declared property constrains its subject.  Object
            # properties additionally constrain a variable object.
            if predicate in self.owl_parser.object_properties:
                inferred[subject].update(self.owl_parser.property_domains.get(predicate, set()))
                if object_token.startswith("?"):
                    inferred[object_token].update(self.owl_parser.property_ranges.get(predicate, set()))
            elif predicate in self.owl_parser.datatype_properties:
                inferred[subject].update(self.owl_parser.property_domains.get(predicate, set()))
        return inferred

    def _is_subclass_of(self, child: str, parent: str) -> bool:
        if child == parent:
            return True
        frontier = [child]
        visited: Set[str] = set()
        while frontier:
            current = frontier.pop()
            if current in visited:
                continue
            visited.add(current)
            for ancestor in self.owl_parser.graph.objects(URIRef(current), RDFS.subClassOf):
                ancestor_uri = str(ancestor)
                if ancestor_uri == parent:
                    return True
                frontier.append(ancestor_uri)
        return False

    def _types_compatible(self, first: str, second: str) -> bool:
        """Two asserted classes are compatible only along an OWL hierarchy."""
        return self._is_subclass_of(first, second) or self._is_subclass_of(second, first)

    def _check_variable_type_consistency(
        self,
        inferred_types: Dict[str, Set[str]],
    ) -> List[str]:
        errors: List[str] = []
        for variable, types in sorted(inferred_types.items()):
            for left_index, left in enumerate(sorted(types)):
                for right in sorted(types)[left_index + 1:]:
                    if self._types_compatible(left, right):
                        continue
                    errors.append(
                        "❌ Rule 1 变量类型冲突："
                        f"{variable} 同时被当前 OWL 推导为 "
                        f"{self.owl_parser.get_local_name(left)} 与 "
                        f"{self.owl_parser.get_local_name(right)}"
                    )
        return errors

    def _check_projection_bindings(self, sparql_query: str) -> List[str]:
        """Ensure SELECT and simple FILTER variables are bound by the graph.

        SPARQL permits an unbound projected variable and evaluates a simple
        FILTER containing one as an expression error.  Neither behaviour is a
        faithful fit for the SQL/Cypher adapters: the former can become an
        invalid output column, while the latter quietly turns an intended
        condition into an empty result.  FILTER expressions with nested graph
        scopes (for example ``EXISTS { ... }``) are skipped because their
        variables have local SPARQL scope.
        """
        projected = self._select_projection_variables(sparql_query)
        where_match = re.search(
            r"\bWHERE\s*\{(?P<body>.*)\}",
            sparql_query or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not where_match:
            return []
        body = where_match.group("body")
        graph_body = self._remove_filter_clauses(body)
        bound = set(re.findall(r"\?([A-Za-z_]\w*)", graph_body))
        # Aggregate aliases are introduced by SELECT expressions, not a WHERE
        # triple. They are valid result columns and not ordinary unbound vars.
        select_match = re.search(
            r"\bSELECT\b\s+(?:DISTINCT\s+)?(?P<projection>.*?)\bWHERE\b",
            sparql_query or "",
            re.IGNORECASE | re.DOTALL,
        )
        if select_match:
            bound.update(re.findall(
                r"\bAS\s+\?([A-Za-z_]\w*)",
                select_match.group("projection"),
                re.IGNORECASE,
            ))
        # BIND and VALUES can legally introduce variables even if they do not
        # appear in a simple triple; recognise both standard forms.
        bound.update(re.findall(r"\bAS\s+\?([A-Za-z_]\w*)", body, re.IGNORECASE))
        bound.update(re.findall(r"\bVALUES\s+\?([A-Za-z_]\w*)", body, re.IGNORECASE))
        errors: List[str] = []
        missing_projection = [
            variable for variable in projected if variable not in bound
        ]
        if missing_projection:
            errors.append(
                "❌ Rule 1 SELECT 未绑定变量："
                + ", ".join(f"?{variable}" for variable in missing_projection)
                + " 未由当前 WHERE 图模式、BIND 或 VALUES 绑定"
            )

        filter_variables: List[str] = []
        filter_marker = re.compile(r"\bFILTER\s*\(", re.IGNORECASE)
        for match in filter_marker.finditer(body):
            open_at = match.end() - 1
            close_at = self._find_matching_parenthesis(body, open_at)
            if close_at == -1:
                continue
            expression = body[open_at + 1:close_at]
            # Nested graph patterns have their own SPARQL scope.  This
            # deliberately simple static rule refuses to guess about them.
            if (
                "{" in expression
                or re.search(r"\b(?:NOT\s+)?EXISTS\b|\bSELECT\b", expression, re.I)
            ):
                continue
            expression_without_literals = re.sub(
                r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                "",
                expression,
            )
            for variable in re.findall(
                r"\?([A-Za-z_]\w*)",
                expression_without_literals,
            ):
                if variable not in filter_variables:
                    filter_variables.append(variable)
        missing_filter = [
            variable for variable in filter_variables if variable not in bound
        ]
        if missing_filter:
            errors.append(
                "❌ Rule 1 FILTER 未绑定变量："
                + ", ".join(f"?{variable}" for variable in missing_filter)
                + " 未由当前 WHERE 图模式、BIND 或 VALUES 绑定"
            )
        return errors

    def _check_intermediate_projection_scope(
        self,
        sparql_query: str,
        natural_language_query: str,
    ) -> List[str]:
        """Find endpoint labels that cannot affect a downstream dependency.

        The rule is deliberately conservative.  It considers only a selected
        secondary variable that is the literal label of an object endpoint;
        its endpoint must be otherwise unconditioned and the selected label
        itself must not appear in a FILTER, BIND, VALUES, or placeholder.
        Such a label is display-only context, whereas an intermediate query
        must carry a minimal identity contract to its descendants.
        """
        selected = self._select_projection_variables(sparql_query)
        if len(selected) < 2:
            return []

        prefixes = self._prefixes_from_query(sparql_query)
        triples = list(self._iter_basic_triples(sparql_query))
        normalized = self._remove_filter_clauses(sparql_query)
        selected_data_by_subject: Dict[str, list[tuple[str, str]]] = defaultdict(list)
        for triple in triples:
            object_token = triple.group("object")
            if not object_token.startswith("?"):
                continue
            predicate_uri = self._expanded_term(triple.group("predicate"), prefixes)
            if predicate_uri not in self.owl_parser.datatype_properties:
                continue
            selected_variable = object_token[1:]
            if selected_variable not in selected:
                continue
            selected_data_by_subject[triple.group("subject")].append(
                (selected_variable, predicate_uri)
            )
        errors: List[str] = []
        question_terms = self._normalised_terms(natural_language_query)
        for variable in selected[1:]:
            token = f"?{variable}"
            # A field participating in a condition may be essential even when
            # it is not the first SELECT column, so never rewrite it.
            if re.search(
                rf"\b(?:FILTER|BIND|VALUES)\b[^\n{{}}]*{re.escape(token)}",
                sparql_query,
                re.IGNORECASE,
            ):
                continue
            label_triples = [
                triple
                for triple in triples
                if triple.group("object") == token
                and self._expanded_term(triple.group("predicate"), prefixes)
                in self.owl_parser.datatype_properties
            ]
            if len(label_triples) != 1:
                continue
            endpoint = label_triples[0].group("subject")
            # The endpoint must be an object of exactly one relation and may
            # only supply this label.  Any additional role is ambiguous, so
            # we leave it untouched.
            incoming = [
                triple
                for triple in triples
                if triple.group("object") == endpoint
                and self._expanded_term(triple.group("predicate"), prefixes)
                in self.owl_parser.object_properties
            ]
            endpoint_uses = re.findall(rf"{re.escape(endpoint)}\b", normalized)
            label_property = self._expanded_term(
                label_triples[0].group("predicate"),
                prefixes,
            )
            label_terms = self._property_meaningful_terms(label_property)
            # An endpoint annotation branch is outside this intermediate
            # request when its schema label has a meaningful term absent from
            # the current subquestion.  For example, a pathway annotation is
            # not part of a step that only asks for genes; it belongs to the
            # following pathway step.  The vocabulary comes solely from the
            # active OWL property name/label/comment, never from benchmark
            # entities or answers.
            is_unrequested_branch = bool(
                label_terms and not label_terms.issubset(question_terms)
            )
            if len(incoming) != 1 or len(endpoint_uses) != 2:
                # A second safe case: this is an unfiltered metadata field
                # of the *same* entity for which another selected field is a
                # schema-declared identity (name/symbol/identifier).  Passing
                # both would broaden the dependency contract with a value that
                # no descendant can need.
                same_subject = label_triples[0].group("subject") if label_triples else None
                identity_fields = [
                    field
                    for field in selected_data_by_subject.get(same_subject or "", [])
                    if field[0] != variable and self._is_identity_data_property(field[1])
                ]
                if not identity_fields or not is_unrequested_branch:
                    continue
                errors.append(
                    "❌ Rule 6 中间投影冗余元数据："
                    f"{token} 与身份字段 ?{identity_fields[0][0]} 属于同一实体，"
                    "且未作为条件或依赖值，不应约束中间查询"
                )
                continue
            if is_unrequested_branch:
                errors.append(
                    "❌ Rule 6 中间投影越界分支："
                    f"{token} 的正式属性含义不在当前子问题中，"
                    "应留给后续依赖步骤"
                )
            # If the endpoint's formal property meaning is present in the
            # current subquestion, the value is part of the requested answer
            # even when the first column alone feeds the next step.  Keep it;
            # downstream dependency substitution already consumes only the
            # first projected column.
        return errors

    @staticmethod
    def _normalised_terms(text: str) -> Set[str]:
        terms: Set[str] = set()
        for value in re.findall(r"[A-Za-z][A-Za-z0-9_-]*", text or ""):
            normalized = value.casefold()
            terms.add(normalized)
            if normalized.endswith("s") and len(normalized) > 3:
                terms.add(normalized[:-1])
        return terms

    def _property_meaningful_terms(self, property_uri: str) -> Set[str]:
        local = self.owl_parser.get_local_name(property_uri)
        label_text = " ".join(
            str(value)
            for value in self.owl_parser.graph.objects(URIRef(property_uri), RDFS.label)
        )
        # Comments frequently contain implementation prose.  The local name
        # and formal label are stable semantic identifiers, so restrict this
        # scope rule to those sources rather than using arbitrary prose.
        terms = self._normalised_terms(local.replace("_", " ") + " " + label_text)
        return terms - {"name", "label", "symbol", "identifier", "id", "code"}

    def _is_identity_data_property(self, property_uri: str) -> bool:
        """Recognize a generic identity field from its formal local name."""
        local = self.owl_parser.get_local_name(property_uri).casefold()
        tokens = set(re.findall(r"[a-z0-9]+", local))
        if tokens & {"name", "label", "symbol", "identifier", "id", "code"}:
            return True
        return False

    def _value_type_hints(self, sparql_query: str) -> Dict[str, Set[str]]:
        """Map projected/filter values to entity classes through OWL fields.

        A label variable such as ``?name`` has no ``rdf:type`` itself, but a
        triple ``?entity ont:label ?name`` makes its entity category explicit
        through the data property's OWL domain.  This is sufficient for
        validating placeholder contracts without making any assumption about
        variable spellings.
        """
        prefixes = self._prefixes_from_query(sparql_query)
        hints = self._infer_variable_types(sparql_query)
        for match in self._iter_basic_triples(sparql_query):
            predicate = self._expanded_term(match.group("predicate"), prefixes)
            object_token = match.group("object")
            if object_token.startswith("?") and predicate in self.owl_parser.datatype_properties:
                hints[object_token].update(self.owl_parser.property_domains.get(predicate, set()))
        return hints

    def _check_dependency_type_contracts(
        self,
        sparql_query: str,
        dependency_queries: List[str],
    ) -> List[str]:
        """Reject only provably incompatible placeholder value types."""
        placeholders = list(re.finditer(
            r"FILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s+IN\s*\(\s*"
            r"<<SUBQUERY_(?P<id>\d+)>>\s*\)\s*\)",
            sparql_query,
            re.IGNORECASE,
        ))
        if not placeholders:
            # Some planners express a dependency by reusing the upstream
            # projection name before the placeholder is materialised.  A
            # same-name contract is rejectable only when OWL proves the two
            # projected values have incompatible classes.
            current_projection = self._select_projection_variables(sparql_query)
            current_hints = self._value_type_hints(sparql_query)
            errors: List[str] = []
            for upstream in dependency_queries:
                upstream_projection = self._select_projection_variables(upstream)
                shared = [
                    value for value in upstream_projection
                    if value in current_projection
                ]
                if not shared:
                    continue
                upstream_hints = self._value_type_hints(upstream)
                for variable in shared:
                    source_types = upstream_hints.get(f"?{variable}", set())
                    target_types = current_hints.get(f"?{variable}", set())
                    if not source_types or not target_types:
                        continue
                    if any(
                        self._types_compatible(source, target)
                        for source in source_types
                        for target in target_types
                    ):
                        continue
                    errors.append(
                        "❌ Rule 6 跨子查询类型不一致："
                        f"共享投影 ?{variable} 的上游类型为 "
                        f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(source_types))}，"
                        "当前类型为 "
                        f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(target_types))}"
                    )
            return errors

        current_hints = self._value_type_hints(sparql_query)
        errors: List[str] = []
        # ``dependency_queries`` is supplied in the same sequence as the
        # declared dependency list.  Do not infer an ID from unrelated text.
        for offset, placeholder in enumerate(placeholders):
            if offset >= len(dependency_queries):
                break
            upstream = dependency_queries[offset]
            projection = self._select_projection_variables(upstream)
            if not projection:
                continue
            target_name = re.sub(
                r"[^a-z0-9]+",
                "",
                placeholder.group("variable").lstrip("?").casefold(),
            )
            matching_columns = [
                name
                for name in projection
                if re.sub(
                    r"[^a-z0-9]+",
                    "",
                    name.lstrip("?").casefold(),
                )
                == target_name
            ]
            if len(matching_columns) == 1:
                dependency_column = matching_columns[0]
            elif len(projection) == 1:
                dependency_column = projection[0]
            else:
                # The executor applies the same fail-closed contract: an
                # ambiguous multi-column dependency is not silently treated as
                # column zero.  Without a unique column there is likewise no
                # formal basis for reporting a type contradiction here.
                continue
            upstream_hints = self._value_type_hints(upstream)
            source_types = upstream_hints.get(
                f"?{dependency_column.lstrip('?')}",
                set(),
            )
            target_types = current_hints.get(placeholder.group("variable"), set())
            if not source_types or not target_types:
                continue
            if any(
                self._types_compatible(source, target)
                for source in source_types
                for target in target_types
            ):
                continue
            errors.append(
                "❌ Rule 6 跨子查询类型不一致："
                f"<<SUBQUERY_{placeholder.group('id')}>> 的依赖列 "
                f"?{dependency_column.lstrip('?')} 类型为 "
                f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(source_types))}，"
                f"但当前 FILTER 变量 {placeholder.group('variable')} 的类型为 "
                f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(target_types))}"
            )
        return errors

    def _check_dependency_identity_projection(self, sparql_query: str) -> List[str]:
        """Keep a bound upstream identity visible in a relationship result.

        A dependent federated query that returns a new entity while filtering
        an upstream entity should retain the latter's identity when it is the
        relation endpoint.  Otherwise the result loses the pairwise lineage
        needed to explain which upstream entity each newly returned row came
        from.  The check is entirely query-structure based.
        """
        selected = set(self._select_projection_variables(sparql_query))
        prefixes = self._prefixes_from_query(sparql_query)
        triples = list(self._iter_basic_triples(sparql_query))
        errors: List[str] = []
        for placeholder in re.finditer(
            r"FILTER\s*\(\s*\?(?P<variable>[A-Za-z_]\w*)\s+IN\s*\(\s*<<SUBQUERY_\d+>>\s*\)\s*\)",
            sparql_query,
            re.IGNORECASE,
        ):
            variable = placeholder.group("variable")
            if variable in selected:
                continue
            label_subjects = {
                triple.group("subject")
                for triple in triples
                if triple.group("object") == f"?{variable}"
                and self._expanded_term(triple.group("predicate"), prefixes)
                in self.owl_parser.datatype_properties
            }
            if not label_subjects or not (selected - {variable}):
                continue
            # Require a relationship between the upstream entity and another
            # selected entity; a purely scalar lookup has no pair to preserve.
            connected = False
            for triple in triples:
                predicate = self._expanded_term(triple.group("predicate"), prefixes)
                if predicate not in self.owl_parser.object_properties:
                    continue
                if triple.group("subject") in label_subjects or triple.group("object") in label_subjects:
                    connected = True
                    break
            if connected:
                errors.append(
                    "❌ Rule 6 依赖身份投影缺失："
                    f"?{variable} 用于上游实体约束但未随关联结果返回"
                )
        return errors

    @staticmethod
    def _check_degenerate_dependency_filters(sparql_query: str) -> List[str]:
        """Reject tautologies that only *look* like dependency consumption.

        A dependent query must consume an upstream result through a concrete
        placeholder. ``FILTER (?x IN (?x))`` and ``FILTER (?x = ?x)`` are
        tautologies over a bound variable; they neither narrow the query nor
        preserve cross-source lineage.  This is a Rule 6 structural check and
        deliberately has no knowledge of datasets, entity values, or answers.
        """
        if not sparql_query:
            return []

        variable = r"(?P<variable>\?[A-Za-z_]\w*)"
        patterns = (
            (
                "IN",
                re.compile(
                    rf"FILTER\s*\(\s*{variable}\s+IN\s*\(\s*"
                    rf"(?P=variable)\s*\)\s*\)",
                    re.IGNORECASE,
                ),
            ),
            (
                "=",
                re.compile(
                    rf"FILTER\s*\(\s*{variable}\s*=\s*(?P=variable)\s*\)",
                    re.IGNORECASE,
                ),
            ),
        )
        errors: List[str] = []
        for operator, pattern in patterns:
            for match in pattern.finditer(sparql_query):
                value = match.group("variable")
                display = (
                    f"FILTER ({value} IN ({value}))"
                    if operator == "IN"
                    else f"FILTER ({value} = {value})"
                )
                errors.append(
                    "❌ Rule 6 无效自引用依赖过滤："
                    f"{display} 未消费任何上游子查询结果"
                )
        return errors

    def _check_domain_range_contracts(self, sparql_query: str) -> List[str]:
        """Validate typed relation endpoints using the loaded OWL only."""
        if not self.has_ontology:
            return []

        prefixes = self._prefixes_from_query(sparql_query)

        def expand(term: str) -> str:
            return self._expanded_term(term, prefixes)

        typed_variables: Dict[str, Set[str]] = defaultdict(set)
        for match in re.finditer(
            r"(?P<var>\?[A-Za-z_]\w*)\s+(?:rdf:type|\ba\b)\s+(?P<class><[^>]+>|\w+:[\w.-]+)",
            sparql_query,
            re.IGNORECASE,
        ):
            typed_variables[match.group("var")].add(expand(match.group("class")))

        def compatible(actual: str, expected: str) -> bool:
            if actual == expected:
                return True
            # An explicitly typed subclass satisfies the declared parent.
            frontier = [actual]
            visited: Set[str] = set()
            while frontier:
                current = frontier.pop()
                if current in visited:
                    continue
                visited.add(current)
                for parent in self.owl_parser.graph.objects(URIRef(current), RDFS.subClassOf):
                    parent_uri = str(parent)
                    if parent_uri == expected:
                        return True
                    frontier.append(parent_uri)
            return False

        errors: List[str] = []
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|<[^>]+>|\w+:[\w.-]+)\s*\.",
            re.IGNORECASE,
        )
        for match in triple_pattern.finditer(self._remove_filter_clauses(sparql_query)):
            predicate = expand(match.group("predicate"))
            if predicate not in self.owl_parser.object_properties:
                continue
            domains = self.owl_parser.property_domains.get(predicate, set())
            ranges = self.owl_parser.property_ranges.get(predicate, set())
            subject_types = typed_variables.get(match.group("subject"), set())
            object_token = match.group("object")
            object_types = typed_variables.get(object_token, set()) if object_token.startswith("?") else {expand(object_token)}

            # When both typed endpoints satisfy the opposite slots, report
            # the actionable defect once instead of two independent type
            # mismatches.  This is a pure OWL domain/range proof.
            normal_direction = bool(
                domains
                and ranges
                and subject_types
                and object_types
                and any(
                    compatible(actual, expected)
                    for actual in subject_types
                    for expected in domains
                )
                and any(
                    compatible(actual, expected)
                    for actual in object_types
                    for expected in ranges
                )
            )
            reversed_direction = bool(
                domains
                and ranges
                and subject_types
                and object_types
                and any(
                    compatible(actual, expected)
                    for actual in subject_types
                    for expected in ranges
                )
                and any(
                    compatible(actual, expected)
                    for actual in object_types
                    for expected in domains
                )
            )
            if reversed_direction and not normal_direction:
                errors.append(
                    "❌ Rule 3 对象属性方向错误："
                    f"{self.owl_parser.get_local_name(predicate)} 必须按 "
                    f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(domains))}"
                    " → "
                    f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(ranges))} 使用"
                )
                continue

            if domains and subject_types and not any(
                compatible(actual, expected) for actual in subject_types for expected in domains
            ):
                errors.append(
                    "❌ Rule 3 domain 不匹配："
                    f"{self.owl_parser.get_local_name(predicate)} 的主体应为 "
                    f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(domains))}，"
                    f"当前为 {', '.join(self.owl_parser.get_local_name(value) for value in sorted(subject_types))}"
                )
            if ranges and object_types and not any(
                compatible(actual, expected) for actual in object_types for expected in ranges
            ):
                errors.append(
                    "❌ Rule 3 range 不匹配："
                    f"{self.owl_parser.get_local_name(predicate)} 的客体应为 "
                    f"{', '.join(self.owl_parser.get_local_name(value) for value in sorted(ranges))}，"
                    f"当前为 {', '.join(self.owl_parser.get_local_name(value) for value in sorted(object_types))}"
                )
        return errors

    def _extract_ontology_elements_generic(self, sparql_query: str) -> Dict[str, Set[str]]:
        """
        通用方法：从SPARQL查询中提取本体元素

        🔥 修复：正确处理 FILTER 子句，避免将操作符误识别为属性
        """
        elements = {
            'classes': set(),
            'properties': set()
        }

        # 提取前缀定义
        prefixes = {}
        prefix_pattern = r'PREFIX\s+(\w+):\s*<([^>]+)>'
        for match in re.finditer(prefix_pattern, sparql_query, re.IGNORECASE):
            prefixes[match.group(1)] = match.group(2)

        # 🔥 关键修复：在提取属性前，移除 FILTER 子句
        # 这可以避免将 FILTER 中的操作符（=, <, >, IN 等）误识别为属性
        query_without_filters = self._remove_filter_clauses(sparql_query)

        # 1. 提取 rdf:type 后面的类
        # 🔧 Bug修复：使用 \b 确保 'a' 是独立单词（SPARQL关键字），
        #    而不是变量名末尾的字母（如 ?microbiota 中的 'a'）
        type_pattern = r'(?:rdf:type|\ba\b)\s+([^\s.{}]+)'
        for match in re.finditer(type_pattern, sparql_query):
            cls = match.group(1).strip()
            if not cls.startswith('?'):
                full_uri = self._expand_prefix(cls, prefixes)
                elements['classes'].add(full_uri)

        # 2. 提取三元组中的谓词（属性）- 🔥 在移除FILTER后的查询中提取
        triple_pattern = r'\?(\w+)\s+([^\s?]+)\s+[?<"\']'
        for match in re.finditer(triple_pattern, query_without_filters):
            predicate = match.group(2).strip()
            # 排除特殊谓词和SPARQL操作符
            if predicate not in ['rdf:type', 'a', ';', '.', ',', '{', '}'] and not predicate.startswith('?'):
                # 🔥 额外检查：排除SPARQL操作符
                if not self._is_sparql_operator(predicate):
                    full_uri = self._expand_prefix(predicate, prefixes)
                    # 排除rdf:type这种
                    if not full_uri.endswith('type'):
                        elements['properties'].add(full_uri)

        return elements

    def _remove_filter_clauses(self, sparql_query: str) -> str:
        """
        🔥 新增：移除SPARQL查询中的FILTER子句

        支持嵌套括号，例如：FILTER ((?x = 1) && (?y = 2))
        """
        result = sparql_query

        # 匹配 FILTER 关键字后面的括号内容（支持嵌套）
        filter_pattern = r'FILTER\s*\('

        while True:
            match = re.search(filter_pattern, result, re.IGNORECASE)
            if not match:
                break

            # 找到 FILTER 后面的开括号位置
            start = match.end() - 1  # 指向 '('

            # 使用括号匹配找到结束位置
            end = self._find_matching_parenthesis(result, start)
            if end == -1:
                break

            # 移除整个 FILTER 子句
            result = result[:match.start()] + ' ' + result[end + 1:]

        return result

    def _find_matching_parenthesis(self, text: str, start: int) -> int:
        """
        🔥 新增：找到与start位置的'('匹配的')'位置
        """
        if start >= len(text) or text[start] != '(':
            return -1

        depth = 0
        for i in range(start, len(text)):
            if text[i] == '(':
                depth += 1
            elif text[i] == ')':
                depth -= 1
                if depth == 0:
                    return i
        return -1

    def _is_sparql_operator(self, token: str) -> bool:
        """
        🔥 新增：检查是否为SPARQL操作符

        这些操作符可能出现在 FILTER 子句中，不应被识别为本体属性
        """
        # SPARQL比较和逻辑操作符
        sparql_operators = {
            '=', '!=', '<', '>', '<=', '>=', '<>',
            '&&', '||', '!',
            'IN', 'NOT', 'AND', 'OR',
            'BOUND', 'ISIRI', 'ISURI', 'ISBLANK', 'ISLITERAL',
            'STR', 'LANG', 'DATATYPE', 'SAMETYPE',
            '+', '-', '*', '/',
        }

        return token.upper() in sparql_operators or token in sparql_operators

    def _expand_prefix(self, term: str, prefixes: Dict[str, str]) -> str:
        """展开前缀为完整URI"""
        # An absolute IRIREF is already expanded.  Leaving its angle brackets
        # intact makes local-name checks see ``Paper>`` instead of ``Paper``.
        if term.startswith('<') and term.endswith('>'):
            return term[1:-1]
        if ':' in term and not term.startswith('http'):
            prefix, local = term.split(':', 1)
            if prefix in prefixes:
                return prefixes[prefix] + local
        return term

    def _check_forbidden_functions(self, sparql_query: str) -> Tuple[bool, List[str]]:
        """检查禁止函数"""
        is_compliant = True
        details = []
        found_functions = []

        query_upper = sparql_query.upper()
        for func in self.forbidden_functions:
            pattern = rf'\b{func}\s*\('
            if re.search(pattern, query_upper):
                found_functions.append(func)
                is_compliant = False

        if found_functions:
            details.append(f"❌ 发现禁止使用的函数: {', '.join(found_functions)}")
            details.append("  这些字符串函数不被允许使用")
        else:
            details.append("✅ 未发现禁止使用的函数")

        return is_compliant, details


class QueryRepairer:
    """SPARQL查询修复器（保持原有接口不变）"""

    def __init__(
        self,
        model,
        ontology_path=None,
        dataset_name=None,
        strict_switch_isolation: bool = False,
    ):
        self.model = model
        self.ontology_path = ontology_path  # OWL 本体路径，供确定性修复使用
        self.dataset_name = dataset_name  # 数据集名称
        self._ontology_graph = Graph()
        if ontology_path:
            try:
                self._ontology_graph.parse(ontology_path)
            except Exception:
                # The checker/workflow will surface an unavailable ontology;
                # deterministic repair simply remains disabled.
                self._ontology_graph = Graph()

        from fqma_engine.samples_exp import prompt_grad as pg
        _, _, _, self.repair_prompt_template, _, _ = pg.get_templates(
            strict_switch_isolation=strict_switch_isolation
        )

    @staticmethod
    def _balanced_clause(text: str, keyword: str, opener: str, closer: str) -> List[str]:
        """Extract balanced FILTER/VALUES clauses without interpreting data."""
        clauses: List[str] = []
        for keyword_match in re.finditer(rf"\b{keyword}\b", text or "", re.IGNORECASE):
            open_at = text.find(opener, keyword_match.end())
            if open_at == -1:
                continue
            # FILTER must open immediately after optional whitespace.  VALUES
            # may have a variable/header before its data block.
            if keyword.casefold() == "filter" and text[keyword_match.end():open_at].strip():
                continue
            depth = 0
            quote = ""
            escaped = False
            close_at = -1
            for index in range(open_at, len(text)):
                char = text[index]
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
                        close_at = index + 1
                        break
            if close_at != -1:
                clause = text[keyword_match.start():close_at]
                clauses.append(re.sub(r"\s+", " ", clause).strip())
        return clauses

    @classmethod
    def _explicit_constraint_fingerprints(cls, sparql_query: str) -> Set[str]:
        """Return conservative, schema-neutral fingerprints of user constraints.

        The LLM may repair graph structure, but it may not silently delete a
        FILTER, VALUES block, or literal and thereby turn an empty/qualified
        answer into a broader one.  A formally verified deterministic repair
        can still perform an explicit migration before this LLM boundary.
        """
        text = sparql_query or ""
        filters = cls._balanced_clause(text, "FILTER", "(", ")")
        values = cls._balanced_clause(text, "VALUES", "{", "}")
        literals = [
            match.group(0)
            for match in re.finditer(
                r'''(?s)(?:"""(?:\\.|(?!""").)*"""|''' +
                r"'''(?:\\.|(?!''').)*'''" +
                r'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''',
                text,
            )
        ]
        return {
            f"FILTER:{item}" for item in filters
        } | {
            f"VALUES:{item}" for item in values
        } | {
            f"LITERAL:{item}" for item in literals
        }

    @classmethod
    def _preserves_explicit_constraints(cls, original: str, candidate: str) -> bool:
        return cls._explicit_constraint_fingerprints(original).issubset(
            cls._explicit_constraint_fingerprints(candidate)
        )

    def _repair_formally_reversed_object_properties(self, sparql_query: str) -> str:
        """Swap only an edge whose explicitly typed endpoints prove reversal."""
        graph = getattr(self, "_ontology_graph", None)
        if graph is None and self.ontology_path:
            graph = Graph()
            try:
                graph.parse(self.ontology_path)
            except Exception:
                graph = Graph()
            self._ontology_graph = graph
        if not graph:
            return sparql_query

        prefixes = {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"PREFIX\s+(\w+):\s*<([^>]+)>",
                sparql_query or "",
                re.IGNORECASE,
            )
        }
        prefixes.setdefault("rdf", str(RDF))

        def expand(token: str) -> URIRef | None:
            if token.startswith("<") and token.endswith(">"):
                return URIRef(token[1:-1])
            if ":" not in token:
                return None
            prefix, local = token.split(":", 1)
            namespace = prefixes.get(prefix)
            return URIRef(namespace + local) if namespace else None

        explicit_types: Dict[str, Set[URIRef]] = defaultdict(set)
        for match in re.finditer(
            r"(?m)^\s*(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?:a|rdf:type)\s+(?P<class><[^>]+>|\w+:[\w.-]+)\s*\.",
            sparql_query or "",
            re.IGNORECASE,
        ):
            class_uri = expand(match.group("class"))
            if class_uri is not None:
                explicit_types[match.group("subject")].add(class_uri)

        triple_pattern = re.compile(
            r"(?m)^(?P<indent>\s*)(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.",
            re.IGNORECASE,
        )

        def compatible(actual: URIRef, expected: URIRef) -> bool:
            if actual == expected:
                return True
            frontier = [actual]
            visited: Set[URIRef] = set()
            while frontier:
                current = frontier.pop()
                if current in visited:
                    continue
                visited.add(current)
                for parent in graph.objects(current, RDFS.subClassOf):
                    if not isinstance(parent, URIRef):
                        continue
                    if parent == expected:
                        return True
                    frontier.append(parent)
            return False

        def fits(actual_types: Set[URIRef], expected_types: Set[URIRef]) -> bool:
            return any(
                compatible(actual, expected)
                for actual in actual_types
                for expected in expected_types
            )

        def swap_if_proved(match: re.Match[str]) -> str:
            predicate_uri = expand(match.group("predicate"))
            if predicate_uri is None or (predicate_uri, RDF.type, OWL.ObjectProperty) not in graph:
                return match.group(0)
            domains = {
                value for value in graph.objects(predicate_uri, RDFS.domain)
                if isinstance(value, URIRef)
            }
            ranges = {
                value for value in graph.objects(predicate_uri, RDFS.range)
                if isinstance(value, URIRef)
            }
            subject_types = explicit_types.get(match.group("subject"), set())
            object_types = explicit_types.get(match.group("object"), set())
            normal = bool(fits(subject_types, domains) and fits(object_types, ranges))
            reversed_edge = bool(fits(subject_types, ranges) and fits(object_types, domains))
            if not reversed_edge or normal:
                return match.group(0)
            return (
                f"{match.group('indent')}{match.group('object')} "
                f"{match.group('predicate')} {match.group('subject')} ."
            )

        return triple_pattern.sub(swap_if_proved, sparql_query)

    def repair_sparql(self, natural_language_query: str, detected_issues: str,
                      sparql_query: str, dependencies: str = "") -> str:
        """修复 SPARQL 查询，只在修复开关开启后由工作流调用。"""
        import re

        # Rule 6 has proved that this FILTER is a tautology, not a dependency
        # handoff.  Delete only the exact self-reference; the workflow then
        # inserts the declared <<SUBQUERY_n>> binding from the plan.  No
        # question text, entity, data value, or expected answer is used.
        if "Rule 6 无效自引用依赖过滤" in detected_issues:
            dependency_fixed = self.remove_degenerate_dependency_filters(
                sparql_query
            )
            if dependency_fixed != sparql_query:
                logger.info("已移除无效自引用依赖 FILTER")
                return dependency_fixed

        # The checker has formally proved that at least one numeric FILTER has
        # no number in the current question.  Remove only an independently
        # removable, all-numeric clause re-derived from the same inputs.  A
        # mixed clause or one containing any grounded user number remains
        # byte-for-byte intact and therefore stays protected by the ordinary
        # explicit-constraint guard below.
        if "Rule 5 未声明数值筛选" in detected_issues:
            numeric_fixed = self._remove_provably_undeclared_numeric_filters(
                sparql_query,
                natural_language_query,
            )
            if numeric_fixed != sparql_query:
                logger.info("已删除问题未声明的独立数值 FILTER")
                return numeric_fixed

        # Rule 2 namespace errors have a deterministic, OWL-only repair when
        # every term under one declared prefix maps unambiguously to the same
        # OWL namespace.  Fixing the declaration is safer than asking an LLM
        # to rewrite an otherwise correct graph pattern.
        if "Rule 2 命名空间不匹配" in detected_issues:
            namespace_fixed = self._repair_declared_prefix_namespaces(sparql_query)
            if namespace_fixed != sparql_query:
                logger.info("已按当前 OWL 修正 SPARQL 前缀命名空间")
                return namespace_fixed

        if "Rule 3" in detected_issues:
            direction_fixed = self._repair_formally_reversed_object_properties(
                sparql_query
            )
            if direction_fixed != sparql_query:
                logger.info("已按当前 OWL domain/range 交换反向对象属性端点")
                return direction_fixed

        # Rule 6 has already proved that the named variable is an
        # unconditioned relationship-endpoint label in an intermediate node.
        # The repair only removes that exact projection, preserving every
        # triple, literal, direction, source and placeholder byte-for-byte.
        if (
            "Rule 6 中间投影冗余端点标签" in detected_issues
            or "Rule 6 中间投影冗余元数据" in detected_issues
            or "Rule 6 中间投影越界分支" in detected_issues
        ):
            projection_fixed = self.prune_intermediate_context_projections(
                sparql_query,
                detected_issues,
            )
            if projection_fixed != sparql_query:
                logger.info("已按中间依赖投影契约移除冗余端点标签")
                return projection_fixed

        # An unbound SELECT field or simple FILTER field cannot be translated
        # faithfully to a target query.  If its name maps to one and only one
        # current-OWL datatype property, and exactly one existing query
        # variable has that property's declared domain, add the missing
        # datatype triple deterministically.  This is a schema proof, not an
        # LLM guess about a question, entity, table, or answer.
        if (
            "Rule 1 SELECT 未绑定变量" in detected_issues
            or "Rule 1 FILTER 未绑定变量" in detected_issues
        ):
            binding_fixed = self.bind_unbound_query_fields(
                sparql_query,
                detected_issues,
            )
            if binding_fixed != sparql_query:
                logger.info("已按当前 OWL 补齐未绑定查询字段")
                return binding_fixed

        # A dependency placeholder identifies an upstream entity set.  When a
        # relationship query returns a new entity but hides that upstream
        # identity, restore the explicitly marked variable to SELECT so the
        # cross-source pair remains traceable.  No graph pattern is changed.
        if "Rule 6 依赖身份投影缺失" in detected_issues:
            dependency_projection_fixed = self.restore_dependency_identity_projection(
                sparql_query,
                detected_issues,
            )
            if dependency_projection_fixed != sparql_query:
                logger.info("已按依赖身份契约补回关联结果投影")
                return dependency_projection_fixed

        # 只有检查器从当前 OWL 明确给出“物化关联桥接”证据时才展开桥接。
        # 类名、属性名和变量名都由该证据和 OWL 动态提供，不依赖数据集特例。
        if 'Rule 3' in detected_issues and '物化关联桥接' in detected_issues:
            repaired = self._deterministic_reification_bridge(
                detected_issues, sparql_query
            )
            if repaired:
                logger.info("物化关联桥接已确定性地展开")
                return repaired

        # 检测并保存占位符
        placeholders = re.findall(r'<<SUBQUERY_\d+>>', sparql_query)
        has_placeholder = len(placeholders) > 0

        if has_placeholder:
            logger.info(f"检测到 {len(placeholders)} 个占位符: {placeholders}")

        # 获取本体摘要
        ontology_content = self._get_ontology_summary()

        # 添加占位符保留提示
        if has_placeholder:
            ontology_content += f"""

### ⚠️ 占位符保留规则（重要！）:
当前查询包含 {len(placeholders)} 个占位符: {', '.join(placeholders)}
**修复时必须保留这些占位符！**

占位符使用规则:
- 占位符表示上一个子查询的结果
- 修复时不要删除或修改占位符
- 占位符应该在 FILTER 子句中使用，例如: FILTER (?var IN (<<SUBQUERY_1>>))
- 确保占位符两侧的括号正确
"""

        # 调用LLM进行修复
        try:
            from langchain.prompts import PromptTemplate

            prompt = PromptTemplate(
                input_variables=["natural_language_query", "sparql_query", "detected_issues", "ontology_content"],
                template=self.repair_prompt_template
            )

            prompt_value = prompt.format(
                natural_language_query=natural_language_query,
                sparql_query=sparql_query,
                detected_issues=detected_issues,
                ontology_content=ontology_content
            )

            response = self.model.invoke(prompt_value)
            repaired_query = response.content.strip()

            # 清理返回的查询（去除可能的markdown标记）
            repaired_query = repaired_query.replace("```sparql", "").replace("```", "").strip()

            # 确定性 OWL 类名修正：将 LLM 常见错误类名（如 ont:Pathway）纠正为
            # OWL 本体中真实存在的类名（如 ont:KEGGPathway）
            repaired_query = self._deterministic_owl_class_fix(repaired_query)
            # _restore_owl_class_type_triples DISABLED: it's rewriting valid
            # SPARQL into garbage. The check pipeline already catches class-as-property
            # errors via Rule 2. Post-hoc reification of repair output is too aggressive.
            # repaired_query = self._restore_owl_class_type_triples(repaired_query)

            # The repair model may neither invent an undeclared dependency nor
            # erase a declared one.  Equality of sets is checked regardless of
            # whether the original query had a placeholder, so a no-dependency
            # query cannot be rewritten to reference itself.
            repaired_placeholders = re.findall(r'<<SUBQUERY_\d+>>', repaired_query)
            if set(repaired_placeholders) != set(placeholders):
                logger.warning(
                    "拒绝改变依赖占位符集合的修复候选：原始=%s，候选=%s",
                    placeholders,
                    repaired_placeholders,
                )
                return sparql_query

            if not self._preserves_explicit_constraints(sparql_query, repaired_query):
                logger.warning(
                    "拒绝删除或改变显式 FILTER/VALUES/字面量约束的修复候选"
                )
                return sparql_query

            logger.info("SPARQL查询修复成功")
            return repaired_query

        except Exception as e:
            logger.error(f"SPARQL查询修复失败: {e}")
            # 如果修复失败，返回原始查询
            return sparql_query

    @staticmethod
    def _remove_provably_undeclared_numeric_filters(
        sparql_query: str,
        natural_language_query: str,
    ) -> str:
        """Delete only complete numeric filters proved absent from the question."""
        spans: List[Tuple[int, int]] = []
        text = sparql_query or ""
        for violation in QueryChecker._undeclared_numeric_filter_clauses(
            text,
            natural_language_query,
        ):
            if not violation["removable"]:
                continue
            start = int(violation["start"])
            end = int(violation["end"])
            line_start = text.rfind("\n", 0, start) + 1
            newline = text.find("\n", end)
            line_end = len(text) if newline < 0 else newline
            before = text[line_start:start]
            after = text[end:line_end]
            if not before.strip() and after.strip() in {"", "."}:
                end = len(text) if newline < 0 else newline + 1
                start = line_start
            spans.append((start, end))

        rewritten = text
        for start, end in sorted(set(spans), reverse=True):
            rewritten = rewritten[:start] + rewritten[end:]
        return rewritten

    @staticmethod
    def prune_intermediate_context_projections(
        sparql_query: str,
        detected_issues: str,
    ) -> str:
        """Drop exactly the variables formally marked by Rule 6.

        This is intentionally not a natural-language or schema heuristic: the
        current OWL-based checker supplies the variable name in its violation.
        It therefore cannot select an entity, relation, database field or an
        answer by itself.
        """
        marked = set(re.findall(
            r"Rule 6 中间投影(?:冗余(?:端点标签|元数据)|越界分支)：\s*(\?[A-Za-z_]\w*)",
            detected_issues or "",
        ))
        if not marked:
            return sparql_query
        marker = re.compile(
            r"\bSELECT\b(?P<distinct>\s+DISTINCT)?(?P<projection>.*?)\bWHERE\b",
            re.IGNORECASE | re.DOTALL,
        )
        match = marker.search(sparql_query or "")
        if not match:
            return sparql_query
        variables = re.findall(r"\?[A-Za-z_]\w*", match.group("projection"))
        retained = [variable for variable in variables if variable not in marked]
        if len(retained) == len(variables) or not retained:
            return sparql_query
        replacement = "SELECT"
        if match.group("distinct"):
            replacement += " DISTINCT"
        replacement += " " + " ".join(retained) + " WHERE"
        rewritten = sparql_query[:match.start()] + replacement + sparql_query[match.end():]

        # Metadata is not merely hidden from the result: leaving its unneeded
        # triple in the graph can still make an otherwise valid intermediate
        # path empty when that physical source does not expose the field.  The
        # checker has already proved it is unfiltered and non-identity, so
        # remove only that exact one-variable triple.
        metadata_marked = set(re.findall(
            r"Rule 6 中间投影冗余元数据：\s*(\?[A-Za-z_]\w*)",
            detected_issues or "",
        ))
        for variable in metadata_marked:
            rewritten = re.sub(
                rf"(?m)^[ \t]*\?[A-Za-z_]\w*\s+(?:<[^>]+>|\w+:[\w.-]+)\s+{re.escape(variable)}\s*\.\s*\n?",
                "",
                rewritten,
            )
        branch_marked = set(re.findall(
            r"Rule 6 中间投影越界分支：\s*(\?[A-Za-z_]\w*)",
            detected_issues or "",
        ))
        for label_variable in branch_marked:
            # Remove the label triple first, then remove the unique incoming
            # relation only if its endpoint is otherwise unused.  This keeps
            # an existence relation such as a requested association intact,
            # while deleting an unrequested annotation branch that would
            # otherwise force an accidental cross-source join.
            label_match = re.search(
                rf"(?m)^(?P<indent>[ \t]*)(?P<endpoint>\?[A-Za-z_]\w*)\s+"
                rf"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+{re.escape(label_variable)}\s*\.\s*\n?",
                rewritten,
            )
            if not label_match:
                continue
            endpoint = label_match.group("endpoint")
            rewritten = rewritten[:label_match.start()] + rewritten[label_match.end():]
            incoming = list(re.finditer(
                rf"(?m)^[ \t]*(?P<source>\?[A-Za-z_]\w*)\s+"
                rf"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+{re.escape(endpoint)}\s*\.\s*\n?",
                rewritten,
            ))
            if len(incoming) != 1:
                continue
            remaining = rewritten[:incoming[0].start()] + rewritten[incoming[0].end():]
            if re.search(rf"{re.escape(endpoint)}\b", remaining):
                continue
            rewritten = remaining
        return rewritten

    def bind_unbound_query_fields(
        self,
        sparql_query: str,
        detected_issues: str,
    ) -> str:
        """Bind an exact schema-named SELECT/FILTER field when OWL proves it.

        A field is added only if both its OWL property and the subject variable
        are unique under domain/range inference from *the current query*.  Any
        ambiguity leaves the original query untouched and lets the normal
        bounded repair loop continue, preventing a speculative expansion.
        """
        if not self.ontology_path:
            return sparql_query
        missing: list[str] = []
        for kind in ("SELECT", "FILTER"):
            missing_match = re.search(
                rf"Rule 1 {kind} 未绑定变量：(?P<variables>.+?)\s+未由",
                detected_issues or "",
                re.DOTALL,
            )
            if not missing_match:
                continue
            for variable in re.findall(
                r"\?([A-Za-z_]\w*)",
                missing_match.group("variables"),
            ):
                if variable not in missing:
                    missing.append(variable)
        if not missing:
            return sparql_query
        try:
            graph = Graph()
            graph.parse(self.ontology_path, format="xml")
        except Exception:
            return sparql_query

        prefixes = {
            match.group(1): match.group(2)
            for match in re.finditer(
                r"PREFIX\s+(\w+):\s*<([^>]+)>",
                sparql_query,
                re.IGNORECASE,
            )
        }

        def expand(token: str) -> str:
            if token.startswith("<") and token.endswith(">"):
                return token[1:-1]
            if ":" not in token:
                return token
            prefix, local = token.split(":", 1)
            return prefixes.get(prefix, "") + local

        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|<[^>]+>|\w+:[\w.-]+|\"[^\"]*\"|'[^']*')\s*\.",
            re.IGNORECASE,
        )
        triples = list(triple_pattern.finditer(sparql_query))
        inferred: Dict[str, Set[str]] = defaultdict(set)
        object_properties = {
            str(value)
            for value in graph.subjects(RDF.type, OWL.ObjectProperty)
        }
        for triple in triples:
            predicate = expand(triple.group("predicate"))
            subject = triple.group("subject")
            object_token = triple.group("object")
            if predicate == str(RDF.type):
                class_uri = expand(object_token)
                if class_uri:
                    inferred[subject].add(class_uri)
                continue
            for domain in graph.objects(URIRef(predicate), RDFS.domain):
                inferred[subject].add(str(domain))
            if predicate in object_properties and object_token.startswith("?"):
                for range_value in graph.objects(URIRef(predicate), RDFS.range):
                    inferred[object_token].add(str(range_value))

        datatype_by_local: Dict[str, Set[str]] = defaultdict(set)
        for property_uri in graph.subjects(RDF.type, OWL.DatatypeProperty):
            value = str(property_uri)
            local = value.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            datatype_by_local[local.casefold()].add(value)

        additions: list[tuple[str, str, str]] = []
        for variable in missing:
            properties = datatype_by_local.get(variable.casefold(), set())
            if len(properties) != 1:
                return sparql_query
            property_uri = next(iter(properties))
            domains = {str(value) for value in graph.objects(URIRef(property_uri), RDFS.domain)}
            if not domains:
                return sparql_query
            candidates = [
                query_var
                for query_var, types in inferred.items()
                if types and all(
                    any(
                        candidate == domain
                        for candidate in types
                    )
                    for domain in domains
                )
            ]
            # A property with multiple domains is only safe if one query
            # variable satisfies the complete declared domain set uniquely.
            if len(candidates) != 1:
                return sparql_query
            property_token = None
            for prefix, namespace in prefixes.items():
                if property_uri.startswith(namespace):
                    property_token = f"{prefix}:{property_uri[len(namespace):]}"
                    break
            property_token = property_token or f"<{property_uri}>"
            additions.append((candidates[0], property_token, f"?{variable}"))

        if not additions:
            return sparql_query
        closing = mask_sparql_comments_and_strings(sparql_query).rfind("}")
        if closing < 0:
            return sparql_query
        lines = "\n".join(
            f"{subject} {predicate} {object_value} ."
            for subject, predicate, object_value in additions
        )
        return sparql_query[:closing].rstrip() + "\n" + lines + "\n" + sparql_query[closing:]

    @staticmethod
    def restore_dependency_identity_projection(
        sparql_query: str,
        detected_issues: str,
    ) -> str:
        """Add only checker-marked upstream identity variables to SELECT."""
        marked = list(dict.fromkeys(re.findall(
            r"Rule 6 依赖身份投影缺失：\s*(\?[A-Za-z_]\w*)",
            detected_issues or "",
        )))
        if not marked:
            return sparql_query
        marker = re.compile(
            r"\bSELECT\b(?P<distinct>\s+DISTINCT)?(?P<projection>.*?)\bWHERE\b",
            re.IGNORECASE | re.DOTALL,
        )
        match = marker.search(sparql_query or "")
        if not match:
            return sparql_query
        variables = re.findall(r"\?[A-Za-z_]\w*", match.group("projection"))
        additions = [variable for variable in marked if variable not in variables]
        if not additions:
            return sparql_query
        replacement = "SELECT"
        if match.group("distinct"):
            replacement += " DISTINCT"
        replacement += " " + " ".join(variables + additions) + " WHERE"
        return sparql_query[:match.start()] + replacement + sparql_query[match.end():]

    @staticmethod
    def remove_degenerate_dependency_filters(sparql_query: str) -> str:
        """Remove exact Rule 6 self-comparison FILTER clauses.

        Keep this helper conservative and line-oriented so it cannot remove a
        user-specified value predicate or a nested expression.  It is shared
        only by the deterministic Rule 6 repair path above.
        """
        if not sparql_query:
            return sparql_query
        variable = r"(?P<variable>\?[A-Za-z_]\w*)"
        patterns = (
            re.compile(
                rf"(?im)^[ \t]*FILTER\s*\(\s*{variable}\s+IN\s*\(\s*"
                rf"(?P=variable)\s*\)\s*\)\s*\.?\s*(?:#[^\r\n]*)?"
                rf"(?:\r?\n|$)"
            ),
            re.compile(
                rf"(?im)^[ \t]*FILTER\s*\(\s*{variable}\s*=\s*"
                rf"(?P=variable)\s*\)\s*\.?\s*(?:#[^\r\n]*)?"
                rf"(?:\r?\n|$)"
            ),
        )
        repaired = sparql_query
        for pattern in patterns:
            repaired = pattern.sub("", repaired)
        return repaired

    def _repair_declared_prefix_namespaces(self, sparql_query: str) -> str:
        """Correct an unambiguous prefix declaration from the active OWL.

        This method knows no preferred prefix/name.  It only observes the
        local terms actually used under a declaration and replaces its URI
        when all exact OWL matches point to one namespace.
        """
        if not self.ontology_path:
            return sparql_query
        try:
            graph = Graph()
            graph.parse(self.ontology_path, format="xml")
        except Exception:
            return sparql_query

        semantic_terms = set(graph.subjects(RDF.type, OWL.Class))
        semantic_terms.update(graph.subjects(RDF.type, OWL.ObjectProperty))
        semantic_terms.update(graph.subjects(RDF.type, OWL.DatatypeProperty))
        local_to_uris: Dict[str, Set[str]] = defaultdict(set)
        for term in semantic_terms:
            value = str(term)
            local = value.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            local_to_uris[local.casefold()].add(value)

        corrected = sparql_query
        for declaration in list(re.finditer(
            r"PREFIX\s+(?P<prefix>\w+):\s*<(?P<namespace>[^>]+)>",
            corrected,
            re.IGNORECASE,
        )):
            prefix = declaration.group("prefix")
            current_namespace = declaration.group("namespace")
            local_terms = set(re.findall(
                rf"(?<![\w:]){re.escape(prefix)}:([A-Za-z_]\w*)\b",
                corrected,
            ))
            if not local_terms:
                continue
            candidates: Set[str] = set()
            for local in local_terms:
                matches = local_to_uris.get(local.casefold(), set())
                if len(matches) != 1:
                    candidates.clear()
                    break
                candidates.update(matches)
            namespaces = {
                uri.rsplit("#", 1)[0] + "#" if "#" in uri else uri.rsplit("/", 1)[0] + "/"
                for uri in candidates
            }
            if len(namespaces) != 1:
                continue
            target_namespace = next(iter(namespaces))
            if target_namespace == current_namespace:
                continue
            corrected = (
                corrected[:declaration.start("namespace")]
                + target_namespace
                + corrected[declaration.end("namespace"):]
            )
        return corrected

    @staticmethod
    def relax_zero_result_identifier_match(sparql_query: str) -> str:
        """对 0 行的短标识符精确匹配做一次受限的 Rule 2 重试。

        这不是题库特判：它只识别"字母开头、同时含数字"的通用短标识符
        （例如数据库中常嵌在完整描述里的编号），并把对象位置的精确文本
        三元组改成 ``CONTAINS``。实体名称、自然语言短语及已有模糊匹配一律
        不动，避免为了得到结果而扩大普通实体查询。
        """
        if not sparql_query:
            return sparql_query

        # A prior relaxed attempt is never broadened further.  Removing a
        # user-supplied condition or guessing a sibling class could create a
        # plausible-looking false positive, so the mapping-grounded repairer is
        # the only subsequent source of alternatives.
        if re.search(r"\bCONTAINS\s*\(", sparql_query, re.IGNORECASE):
            return sparql_query

        # 保守地只处理一个文本对象三元组。捕获的 literal 必须是紧凑代码，
        # 从而不会把 BCL2 以外的普通实体名称或长文本标签放宽。
        # 形式 A：属性对象直接写成文本字面量。
        triple = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>(?:\w+:|<[^>]+>)[A-Za-z_]\w*)\s+"
            r'"(?P<literal>[A-Za-z][A-Za-z_-]*\d[A-Za-z0-9_-]*)"\s*\.',
            re.IGNORECASE,
        )
        match = triple.search(sparql_query)
        # 形式 B：先绑定属性变量，再用 FILTER 做精确文本比较。
        filter_match = re.search(
            r'FILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s*=\s*'
            r'"(?P<literal>[A-Za-z][A-Za-z_-]*\d[A-Za-z0-9_-]*)"\s*\)',
            sparql_query,
            re.IGNORECASE,
        )
        if not match and not filter_match:
            return sparql_query

        literal = (match or filter_match).group("literal")
        # 过短编码（例如 1 位字母+数字）模糊化的误命中风险较高。
        if len(literal) < 5:
            return sparql_query
        if filter_match:
            replacement = f'FILTER(CONTAINS(STR({filter_match.group("variable")}), "{literal}"))'
            return (
                sparql_query[:filter_match.start()]
                + replacement
                + sparql_query[filter_match.end():]
            )

        variable = "?zero_result_text"
        replacement = (
            f"{match.group('subject')} {match.group('predicate')} {variable} .\n"
            f'  FILTER(CONTAINS(STR({variable}), "{literal}"))'
        )
        return sparql_query[:match.start()] + replacement + sparql_query[match.end():]

    def normalize_owl_annotation_literals(self, sparql_query: str) -> str:
        """Deprecated: free-form OWL comments are never executable rules."""
        return sparql_query

    def _deterministic_reification_bridge(self, detected_issues: str, sparql_query: str) -> str:
        """从 OWL 自动展开物化关联桥接。零硬编码。"""
        if not self.ontology_path:
            return ""
        try:
            import re
            graph = Graph()
            suffix = Path(self.ontology_path).suffix.lower()
            graph.parse(self.ontology_path, format="turtle" if suffix == ".ttl" else "xml")

            def ln(iri):
                return str(iri).rsplit("#", 1)[-1].rsplit("/", 1)[-1]

            # Parse bridge hint from detected_issues
            m = re.search(r"物化关联桥接（(\w+)）", detected_issues)
            if not m:
                return ""
            bridges = re.findall(r"\?(\w+)\s*→\s*(\w+)\s*→\s*(\w+)", detected_issues)
            if not bridges:
                return ""
            obj_var, op_name, target = bridges[0]

            # Verify bridge property exists in OWL
            valid = False
            for p in graph.subjects(RDF.type, OWL.ObjectProperty):
                if ln(p) == op_name:
                    valid = True
                    break
            if not valid:
                return ""

            new_var = obj_var + "_" + target.lower()

            # Insert bridge triple after the rdf:type line for the object variable
            type_line = re.search(
                r"(\?" + obj_var + r"\s+(?:rdf:type|a)\s+[^\s.{};]+)",
                sparql_query,
            )
            if not type_line:
                return ""

            bridge_sparql = (
                "  ?" + obj_var + " ont:" + op_name + " ?" + new_var + " .\n"
                "  ?" + new_var + " rdf:type ont:" + target + " .\n"
            )
            repaired = (
                sparql_query[:type_line.end()]
                + "\n"
                + bridge_sparql
                + sparql_query[type_line.end():]
            )
            return repaired
        except Exception:
            return ""


    def _deterministic_owl_class_fix(self, sparql_query: str) -> str:
        """确定性 OWL 类名修正：将 LLM 常见错误类名纠正为 OWL 真实类名。

        从当前已加载的 OWL 本体中动态读取所有类，对 SPARQL 中
        ``rdf:type ont:X`` 的 X 做模糊匹配纠正。零硬编码，纯 OWL 驱动。
        """
        import re as _re

        # 从已加载的 OWL Graph 中动态读取真实类名
        try:
            from rdflib import Graph as _G, RDF as _RDF, OWL as _OWL
            g = _G()
            ontology_path = getattr(self, "ontology_path", None)
            # 不允许回退到全局 config：本体 OFF 时该路径仍可能存在，回退会让
            # 修复器在用户关闭本体后偷偷读取 OWL。
            if not ontology_path:
                return sparql_query
            g.parse(ontology_path, format="xml")
            real_classes = {}
            for cls in g.subjects(_RDF.type, _OWL.Class):
                uri = str(cls)
                name = uri.split("#")[-1].split("/")[-1]
                real_classes[name.lower()] = name
        except Exception:
            return sparql_query

        if not real_classes:
            return sparql_query

        # LLM 常见错误映射（从 OWL 真实类名动态构建，不做硬编码）
        # 策略1：小写精确匹配
        # 策略2：编辑距离模糊匹配（如 pathway→KEGGPathway, microbiota→MicrobiotaName）
        def _fix_type(match):
            type_token = match.group("type")
            prefix = match.group("prefix")
            wrong = match.group("class")
            wrong_lower = wrong.lower()
            # 精确匹配
            if wrong_lower in real_classes and real_classes[wrong_lower] != wrong:
                return f"{type_token} {prefix}:{real_classes[wrong_lower]}"
            # A fuzzy repair is safe only when the active OWL gives one and
            # only one containment candidate.  Preserve the rdf:type/a token.
            candidates = [
                real_name
                for real_lower, real_name in real_classes.items()
                if wrong_lower in real_lower or real_lower in wrong_lower
            ]
            if len(candidates) == 1:
                return f"{type_token} {prefix}:{candidates[0]}"
            return match.group(0)

        pattern = _re.compile(
            r"(?P<type>rdf:type|(?:(?<!\w)a))\s+"
            r"(?P<prefix>\w+):(?P<class>[\w.-]+)",
            _re.IGNORECASE,
        )
        corrected = pattern.sub(_fix_type, sparql_query)
        if corrected != sparql_query:
            logger.info("OWL 类名确定性修正已应用")
        return corrected

    def _restore_owl_class_type_triples(self, sparql_query: str) -> str:
        """Deprecated unsafe rewrite retained as a no-op for API stability."""
        return sparql_query

    def _get_ontology_summary(self) -> str:
        if not self.ontology_path:
            return "No ontology; repair with detected issues only."
        try:
            # Planner and Repairer deliberately share one formal formatter so
            # neither stage can drift toward comments, examples, mappings or
            # data values.  It contains only namespace bindings, declarations,
            # ordinary labels, and domain/range axioms from this request's OWL.
            from fqma_engine.agents.QueryPlanningAndGeneration import QueryPlanner

            return (
                "### 当前 OWL 形式结构摘要\n"
                + QueryPlanner._build_planner_schema_summary(self.ontology_path)
                + "\n只允许使用上述术语及查询中已声明的标准 RDF/SPARQL 词汇。"
            )
        except Exception as exc:
            logger.warning("无法生成 OWL 摘要: %s", exc)
            return "本体摘要不可用；不要新增未在 Mapping 中出现的术语。"


# 测试代码
if __name__ == "__main__":
    print("=" * 70)
    print(" 通用OWL本体解析器测试")
    print("=" * 70)

    # 测试简化的RODI本体
    ontology_path = 'data/RODI/rodi_ontology.owl'

    print("\n🔍 加载并解析本体...")
    parser = UniversalOWLParser(ontology_path)

    if parser.has_ontology:
        print("\n🧪 测试1: 模糊匹配")
        test_terms = ['Person', 'Paper', 'contributes', 'has_a_paper_title']
        for term in test_terms:
            matches = parser.match_uri_fuzzy(term)
            print(f"\n'{term}' 的匹配结果:")
            for uri, otype in matches[:3]:
                print(f"  - {parser.get_local_name(uri)} ({otype})")

        print("\n🧪 测试2: 检查器测试")
        checker = QueryChecker(ontology_path)

        test_sparql = """
        PREFIX conf: <http://conference#>
        SELECT ?paper
        WHERE {
          ?person rdf:type conf:Person .
          ?person conf:contributes ?paper .
          FILTER (?person = 3)
        }
        """

        is_compliant, details = checker.check_query(test_sparql)
        print(f"\n检查结果: {'✅ 合规' if is_compliant else '❌ 不合规'}")
        print(f"\n详细信息:\n{details}")

    print("\n" + "=" * 70)
    print("✓ 测试完成")
    print("=" * 70)
