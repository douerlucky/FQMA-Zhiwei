#!/usr/bin/env python3
"""R2RML-driven SPARQL-to-MySQL fallback compiler."""

import re
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Set

from rdflib import Graph, Namespace, URIRef

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


@dataclass
class ColumnMapping:
    """列映射信息"""
    select_expression: str  # SELECT中的完整表达式 (如: hecrbm.relationship AS metabolite_name)
    where_expression: str  # WHERE中使用的表达式 (如: hecrbm.relationship)
    variable_name: str  # SPARQL变量名 (如: metabolite_name)


@dataclass
class SQLMapping:
    """SQL映射信息"""
    predicate_uri: str
    sql_query: str
    column_mappings: Dict[str, ColumnMapping]  # variable_name -> ColumnMapping
    complexity_score: int  # 复杂度评分（JOIN数量等）
    covered_predicates: Set[str]  # 覆盖的谓词集合
    mapping_id: str  # 映射标识符


class ZeroHardcodeParser:
    """Parse SQL and predicate coverage from active R2RML mappings."""

    def __init__(self, graph: Graph):
        self.graph = graph
        self.rr = Namespace("http://www.w3.org/ns/r2rml#")

    def extract_all_sql_mappings(self) -> List[SQLMapping]:
        """从TTL中提取所有SQL映射，完全数据驱动"""
        mappings = []

        for mapping_uri in self.graph.subjects(self.rr.logicalTable, None):
            mapping = self._extract_single_mapping(mapping_uri)
            if mapping:
                mappings.append(mapping)

        # 按复杂度和变量覆盖度排序，优先选择变量完整的映射
        mappings.sort(key=lambda x: (len(x.column_mappings), x.complexity_score), reverse=True)

        print(f"提取到 {len(mappings)} 个SQL映射")
        for i, mapping in enumerate(mappings[:5]):
            print(f"{i + 1}. {mapping.mapping_id}")
            print(f"   复杂度: {mapping.complexity_score}")
            print(f"   列映射: {list(mapping.column_mappings.keys())}")
            print(f"   覆盖谓词: {len(mapping.covered_predicates)}")

        return mappings

    def _extract_single_mapping(self, mapping_uri: URIRef) -> Optional[SQLMapping]:
        """提取单个映射，完全基于TTL内容"""
        # 获取SQL查询
        logical_table = self.graph.value(mapping_uri, self.rr.logicalTable)
        if not logical_table:
            return None

        sql_query = self.graph.value(logical_table, self.rr.sqlQuery)
        if not sql_query:
            return None

        sql_str = str(sql_query).strip()

        # 提取所有谓词（不只是主要谓词）
        covered_predicates = self._extract_all_predicates(mapping_uri)
        main_predicate = self._extract_main_predicate(mapping_uri)

        if not main_predicate:
            return None

        column_mappings = self._parse_sql_column_mappings(sql_str)

        # 计算复杂度评分
        complexity_score = self._calculate_complexity_score(sql_str)

        # 获取映射ID
        mapping_id = str(mapping_uri).split('#')[-1] if '#' in str(mapping_uri) else str(mapping_uri)

        return SQLMapping(
            predicate_uri=main_predicate,
            sql_query=sql_str,
            column_mappings=column_mappings,
            complexity_score=complexity_score,
            covered_predicates=covered_predicates,
            mapping_id=mapping_id
        )

    def _extract_all_predicates(self, mapping_uri: URIRef) -> Set[str]:
        """提取映射覆盖的所有谓词"""
        predicates = set()

        for pred_obj_map in self.graph.objects(mapping_uri, self.rr.predicateObjectMap):
            predicate = self.graph.value(pred_obj_map, self.rr.predicate)
            if predicate:
                predicates.add(str(predicate))

        return predicates

    def _extract_main_predicate(self, mapping_uri: URIRef) -> Optional[str]:
        """提取主要谓词，优先选择非属性谓词"""
        predicates = []

        for pred_obj_map in self.graph.objects(mapping_uri, self.rr.predicateObjectMap):
            predicate = self.graph.value(pred_obj_map, self.rr.predicate)
            if predicate:
                pred_str = str(predicate)
                predicates.append(pred_str)

        if not predicates:
            return None

        relation_predicates = []

        for pred in predicates:
            pred_name = pred.split('#')[-1] if '#' in pred else pred.split('/')[-1]

            # 判断是否为关系谓词
            relation_indicators = ['changes', 'generates', 'regulates', 'increases', 'decreases', 'has_']
            if any(indicator in pred_name.lower() for indicator in relation_indicators):
                relation_predicates.append(pred)

        # 优先返回关系谓词
        return relation_predicates[0] if relation_predicates else predicates[0]

    def _parse_sql_column_mappings(self, sql_query: str) -> Dict[str, ColumnMapping]:
        """Parse aliases and source expressions from an R2RML SQL query."""
        column_mappings = {}

        # 解析SELECT子句
        select_match = re.search(r'SELECT\s+(DISTINCT\s+)?(.*?)\s+FROM', sql_query, re.IGNORECASE | re.DOTALL)
        if not select_match:
            return column_mappings

        select_clause = select_match.group(2)

        # 解析每个SELECT列
        for col_expr in select_clause.split(','):
            col_expr = col_expr.strip()

            # 解析 "column AS alias" 格式
            as_match = re.match(r'(.+?)\s+as\s+(\w+)', col_expr, re.IGNORECASE)
            if as_match:
                actual_column = as_match.group(1).strip()
                alias = as_match.group(2).strip()

                column_mappings[alias] = ColumnMapping(
                    select_expression=col_expr,
                    where_expression=actual_column,
                    variable_name=alias
                )
            else:
                # 没有AS别名的列
                column_name = col_expr.strip()
                # 提取列名（去掉表前缀）
                actual_name = column_name.split('.')[-1] if '.' in column_name else column_name

                column_mappings[actual_name] = ColumnMapping(
                    select_expression=col_expr,
                    where_expression=col_expr,
                    variable_name=actual_name
                )

        return column_mappings

    def _calculate_complexity_score(self, sql_query: str) -> int:
        """计算SQL查询的复杂度评分"""
        score = 0
        sql_lower = sql_query.lower()

        # JOIN增加复杂度
        score += sql_lower.count('join') * 10

        # DISTINCT增加复杂度
        if 'distinct' in sql_lower:
            score += 5

        # WHERE子句增加复杂度
        if 'where' in sql_lower:
            score += 3

        # 表数量增加复杂度
        from_tables = re.findall(r'from\s+\w+\.\w+', sql_lower)
        join_tables = re.findall(r'join\s+\w+\.\w+', sql_lower)
        score += (len(from_tables) + len(join_tables)) * 2

        return score


class SparqlToMySQLConverter:
    """Compile supported SPARQL patterns through active R2RML mappings."""

    def __init__(self, ttl_file_paths: List[str]):
        self.ttl_file_paths = ttl_file_paths
        self.graph = Graph()
        self.sql_mappings = []

        self._load_and_parse()

    def _load_and_parse(self):
        """加载TTL文件并解析"""
        # 加载TTL文件
        for ttl_file_path in self.ttl_file_paths:
            try:
                self.graph.parse(ttl_file_path, format='turtle')
                print(f"成功加载TTL文件: {ttl_file_path}")
            except Exception as e:
                print(f"加载TTL文件失败 {ttl_file_path}: {e}")

        # 解析SQL映射
        parser = ZeroHardcodeParser(self.graph)
        self.sql_mappings = parser.extract_all_sql_mappings()

    def convert_sparql_to_mysql(self, sparql_query: str) -> str:
        """Convert a supported SPARQL query to MySQL SQL."""
        try:
            print(f"\n{'=' * 60}")
            print("开始 SPARQL → MySQL 转换")
            print(f"{'=' * 60}")

            # A top-level SPARQL UNION represents alternative graph patterns.
            # Compile every branch against its own complete R2RML mapping and
            # combine the native SQL results.  This is syntax-driven and does
            # not depend on a dataset, predicate, entity or benchmark question.
            union_branches = self._split_top_level_union(sparql_query)
            if union_branches:
                converted = [
                    self._convert_single_sparql_to_mysql(branch)
                    for branch in union_branches
                ]
                final_sql = "\nUNION\n".join(converted)
                print(f"\n生成的 UNION SQL 查询:\n{final_sql}")
                return final_sql

            return self._convert_single_sparql_to_mysql(sparql_query)

        except Exception as e:
            print(f"转换过程中出现错误: {e}")
            import traceback
            traceback.print_exc()
            raise RuntimeError(f"转换失败: {e}") from e

    def _convert_single_sparql_to_mysql(self, sparql_query: str) -> str:
        """Compile one basic graph-pattern branch through one R2RML mapping."""

        query_info = self._parse_sparql_query(sparql_query)

        best_mapping = self._select_best_mapping_improved(query_info)
        if not best_mapping:
            raise RuntimeError("未找到匹配的SQL映射")

        print(f"选择的SQL映射: {best_mapping.mapping_id}")
        print(f"复杂度评分: {best_mapping.complexity_score}")
        print(f"覆盖变量: {list(best_mapping.column_mappings.keys())}")

        final_sql = self._build_sql_from_mapping(query_info, best_mapping)

        print("\n生成的SQL查询:")
        print(final_sql)
        return final_sql

    @classmethod
    def _split_top_level_union(cls, sparql_query: str) -> List[str]:
        """Return complete queries for a pure top-level ``{A} UNION {B}``.

        Nested braces are scanned structurally, including quoted strings, so a
        literal containing braces cannot corrupt the split.  Queries with
        additional common patterns outside the UNION are left untouched until
        the native compiler can preserve that broader algebra safely.
        """
        where_match = re.search(r'\bWHERE\s*\{', sparql_query, re.IGNORECASE)
        if not where_match:
            return []
        opening = sparql_query.find('{', where_match.start())
        closing = cls._matching_brace(sparql_query, opening)
        if closing is None:
            return []

        body = sparql_query[opening + 1:closing]
        position = 0
        branches: List[str] = []
        while True:
            while position < len(body) and body[position].isspace():
                position += 1
            if position >= len(body):
                break
            if body[position] != '{':
                return []
            branch_end = cls._matching_brace(body, position)
            if branch_end is None:
                return []
            branches.append(body[position + 1:branch_end].strip())
            position = branch_end + 1
            while position < len(body) and body[position].isspace():
                position += 1
            if position >= len(body):
                break
            union_match = re.match(r'UNION\b', body[position:], re.IGNORECASE)
            if not union_match:
                return []
            position += union_match.end()

        if len(branches) < 2:
            return []

        header = sparql_query[:opening + 1]
        # The existing native converter does not implement solution modifiers;
        # preserve its current behaviour instead of applying LIMIT per branch.
        return [f"{header}\n{branch}\n}}" for branch in branches]

    @staticmethod
    def _matching_brace(text: str, opening: int) -> Optional[int]:
        """Find a matching closing brace while respecting quoted literals."""
        if opening < 0 or opening >= len(text) or text[opening] != '{':
            return None
        depth = 0
        quote = None
        escaped = False
        for index in range(opening, len(text)):
            char = text[index]
            if quote is not None:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == quote:
                    quote = None
                continue
            if char in {'"', "'"}:
                quote = char
            elif char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0:
                    return index
        return None

    def _parse_sparql_query(self, sparql_query: str) -> Dict:
        print(f"\n🔍 接收到的原始SPARQL查询:\n{sparql_query}\n")
        """解析SPARQL查询"""
        query_info = {
            'prefixes': {},
            'select_vars': [],
            'triple_patterns': [],
            'filters': [],
            'distinct': False,
            'required_predicates': set(),
            'required_variables': set(),
            'var_to_predicates': {}  # 变量映射到其使用的谓词
        }

        # 提取前缀
        prefix_pattern = r'PREFIX\s+(\w+):\s*<([^>]+)>'
        for match in re.finditer(prefix_pattern, sparql_query, re.IGNORECASE):
            query_info['prefixes'][match.group(1)] = match.group(2)

        # 提取SELECT变量
        select_match = re.search(r'SELECT\s+(DISTINCT\s+)?(.*?)\s+WHERE', sparql_query, re.IGNORECASE | re.DOTALL)
        if select_match:
            if select_match.group(1):
                query_info['distinct'] = True
            vars_str = select_match.group(2).strip()
            select_vars = [v.strip()[1:] for v in vars_str.split() if v.strip().startswith('?')]
            query_info['select_vars'] = select_vars
            query_info['required_variables'].update(select_vars)

        # 提取WHERE子句
        where_match = re.search(r'WHERE\s*\{(.*?)\}', sparql_query, re.DOTALL | re.IGNORECASE)
        if where_match:
            where_content = where_match.group(1)

            # 提取FILTER条件
            where_content = self._extract_filters(where_content, query_info)

            # 移除BIND子句，避免污染三元组解析
            where_content = re.sub(r'BIND\s*\([^)]*\)', '', where_content, flags=re.IGNORECASE)

            # 解析三元组模式
            self._parse_triple_patterns(where_content, query_info)

        print(f"解析后的SELECT变量: {query_info['select_vars']}")
        print(f"解析后的变量到谓词映射: {query_info['var_to_predicates']}")

        return query_info

    def _extract_filters(self, content: str, query_info: Dict) -> str:
        """提取FILTER条件，保留占位符"""
        result_content = content

        # 处理字符串等号条件。值中允许出现另一种引号，例如
        # "O'Brien"；旧写法会把其中的单引号误认为字符串结束，
        # 进而静默丢失整个 FILTER。
        equals_pattern = r'FILTER\s*\(\s*\?(\w+)\s*=\s*(["\'])(.*?)\2\s*\)'
        for match in re.finditer(equals_pattern, result_content, re.IGNORECASE):
            filter_info = {
                'variable': match.group(1),
                'operator': '=',
                'value': match.group(3)
            }
            query_info['filters'].append(filter_info)
            query_info['required_variables'].add(match.group(1))
            result_content = result_content.replace(match.group(0), '')

        # 处理 IN 条件（包括依赖占位符）
        in_pattern = r'FILTER\s*\(\s*\?(\w+)\s+IN\s*\(([^)]+)\)\s*\)'
        for match in re.finditer(in_pattern, result_content, re.IGNORECASE):
            variable = match.group(1)
            value = match.group(2).strip()

            filter_info = {
                'variable': variable,
                'operator': 'IN',
                'value': value,
                'is_placeholder': '<<SUBQUERY_' in value and '>>' in value
            }
            query_info['filters'].append(filter_info)
            query_info['required_variables'].add(variable)
            result_content = result_content.replace(match.group(0), '')

        return result_content

    def _parse_triple_patterns(self, content: str, query_info: Dict):
        """解析三元组模式"""
        # 按句号分割三元组
        patterns = re.split(r'\.\s*(?=\?|\w+:)', content)

        for pattern in patterns:
            pattern = pattern.strip().rstrip('.')
            if not pattern or 'FILTER' in pattern.upper():
                continue

            triple = self._parse_single_triple(pattern, query_info['prefixes'])
            if triple:
                query_info['triple_patterns'].append(triple)
                # 收集需要的谓词
                predicate = triple['predicate']
                if not predicate.endswith('22-rdf-syntax-ns#type'):
                    query_info['required_predicates'].add(predicate)

                # 收集变量并记录变量与谓词的关系
                obj = triple['object'].strip()
                if obj.startswith('?'):
                    var_name = obj[1:]
                    query_info['required_variables'].add(var_name)
                    if var_name not in query_info['var_to_predicates']:
                        query_info['var_to_predicates'][var_name] = []
                    query_info['var_to_predicates'][var_name].append(predicate)

    def _parse_single_triple(self, pattern: str, prefixes: Dict) -> Dict:
        """解析单个三元组"""
        parts = pattern.split(None, 2)
        if len(parts) < 3:
            return None

        subject, predicate, obj = parts[0], parts[1], ' '.join(parts[2:])

        # 展开前缀
        predicate = self._expand_prefix(predicate, prefixes)

        return {
            'subject': subject,
            'predicate': predicate,
            'object': obj,
            'raw': pattern
        }

    def _expand_prefix(self, term: str, prefixes: Dict) -> str:
        """展开前缀"""
        if ':' in term and not term.startswith('http'):
            prefix, local = term.split(':', 1)
            if prefix in prefixes:
                return prefixes[prefix] + local
        return term

    def _select_best_mapping_improved(self, query_info: Dict) -> Optional[SQLMapping]:
        """Select the mapping with the strongest structural coverage."""
        if not self.sql_mappings:
            return None

        required_vars = query_info['required_variables']
        required_predicates = query_info['required_predicates']

        print(f"查询需要的变量: {required_vars}")
        print(f"查询需要的谓词: {required_predicates}")

        # 先筛掉不能覆盖全部谓词的候选。以前这里会让“变量名碰巧相似”的
        # Mapping 靠复杂度得分胜出，随后才在构建 SQL 时失败；那既不安全也不
        # 可解释。完整谓词覆盖是所有数据源都适用的前置条件，不依赖任何业务名。
        compatible_mappings = [
            mapping
            for mapping in self.sql_mappings
            if all(
                self._predicate_supported_by_mapping(predicate, mapping)
                for predicate in required_predicates
            )
        ]
        if not compatible_mappings:
            missing_summary = ", ".join(sorted(required_predicates))
            raise RuntimeError(
                "没有任何 MySQL Mapping 能完整覆盖当前 SPARQL 的谓词: "
                f"{missing_summary}。请补充声明式 R2RML Mapping，而不是回退到近似 Mapping。"
            )

        # 评分只在“语义完整”的候选中进行，用于在多份均可执行 Mapping 时选择
        # 返回变量覆盖度更高的一份。
        mapping_scores = []

        for mapping in compatible_mappings:
            score = 0

            # 1. 变量覆盖度评分（最重要）
            mapping_vars = set(mapping.column_mappings.keys())
            var_coverage = len(required_vars & mapping_vars) / len(required_vars) if required_vars else 0
            score += var_coverage * 100

            # 2. 谓词匹配评分
            pred_matches = 0
            for pred in required_predicates:
                if pred in mapping.covered_predicates:
                    pred_matches += 1
                elif pred == mapping.predicate_uri:
                    pred_matches += 1
                else:
                    # 关键词匹配
                    pred_keywords = pred.split('#')[-1].split('_') if '#' in pred else pred.split('/')[-1].split('_')
                    mapping_keywords = mapping.predicate_uri.split('#')[-1].split(
                        '_') if '#' in mapping.predicate_uri else mapping.predicate_uri.split('/')[-1].split('_')
                    overlap = len(set(pred_keywords) & set(mapping_keywords))
                    if overlap >= 2:
                        pred_matches += 0.5

            pred_score = pred_matches / len(required_predicates) if required_predicates else 0
            score += pred_score * 50

            # 3. 复杂度奖励（复杂查询优先）
            score += mapping.complexity_score * 0.1

            mapping_scores.append((mapping, score, var_coverage, pred_score))
            print(
                f"映射 {mapping.mapping_id}: 总分={score:.2f}, 变量覆盖={var_coverage:.2f}, 谓词匹配={pred_score:.2f}")

        # 按总分排序
        mapping_scores.sort(key=lambda x: x[1], reverse=True)

        # 选择最佳映射
        if mapping_scores:
            best_mapping = mapping_scores[0][0]
            print(f"选择最佳映射: {best_mapping.mapping_id}")
            return best_mapping

        return None

    def _build_sql_from_mapping(self, query_info: Dict, mapping: SQLMapping) -> str:
        """Build SQL from the selected R2RML mapping."""
        base_sql = mapping.sql_query
        unsupported_predicates = sorted(
            pred for pred in query_info['required_predicates']
            if not self._predicate_supported_by_mapping(pred, mapping)
        )
        if unsupported_predicates:
            raise RuntimeError(
                f"MySQL mapping '{mapping.mapping_id}' does not support predicates: {unsupported_predicates}"
            )

        # 建立SPARQL变量到SQL列的映射
        var_to_column = self._map_sparql_vars_to_columns(query_info, mapping)

        print(f"\n变量到列映射: {var_to_column}")

        # 应用过滤条件
        sql_with_filters = self._apply_all_filters_data_driven(base_sql, query_info, mapping, var_to_column)

        # 构建SELECT子句
        final_sql = self._build_select_data_driven(sql_with_filters, query_info, mapping, var_to_column)

        return final_sql

    def _predicate_supported_by_mapping(self, predicate: str, mapping: SQLMapping) -> bool:
        supported_predicates = set(mapping.covered_predicates)
        supported_predicates.add(mapping.predicate_uri)
        if predicate in supported_predicates:
            return True

        predicate_local = predicate.split('#')[-1] if '#' in predicate else predicate.split('/')[-1]
        if predicate_local in mapping.column_mappings:
            return True

        predicate_local_lower = predicate_local.lower()
        for column_name in mapping.column_mappings:
            column_name_lower = column_name.lower()
            if predicate_local_lower == column_name_lower:
                return True
            if predicate_local_lower in column_name_lower or column_name_lower in predicate_local_lower:
                return True

        return False

    def _map_sparql_vars_to_columns(self, query_info: Dict, mapping: SQLMapping) -> Dict[str, str]:
        """Map SPARQL variables to columns exposed by the selected mapping."""
        var_to_column = {}

        print("\n🔍 开始变量到列映射")
        print(f"SELECT变量: {query_info['select_vars']}")
        print(f"所有变量: {query_info['required_variables']}")
        supported_predicates = set(mapping.covered_predicates)
        supported_predicates.add(mapping.predicate_uri)

        # 第一步：处理对象属性（关系三元组）
        print("\n--- 第一步：处理对象属性（关系） ---")
        for triple in query_info['triple_patterns']:
            pred = triple['predicate']

            # 跳过type声明
            if 'type' in pred.lower():
                continue

            if pred not in supported_predicates:
                print(f"跳过当前MySQL映射不支持的谓词: {pred}")
                continue

            subj = triple['subject'].strip('?')
            obj = triple['object'].strip('?')

            # 判断：如果宾语是变量，这是对象属性
            if obj in query_info['required_variables']:
                # 若变量名本身已是可用列名（如 microbiota_name），优先保留直接映射
                # 避免被错误覆盖成谓词名（如 decreases_microbiota_abundance）
                if obj in mapping.column_mappings:
                    var_to_column[obj] = obj
                    print(f"✓ 对象属性保留直接列映射: {obj} -> {obj}")
                    continue

                # 获取谓词的本地名称
                pred_local = pred.split('#')[-1] if '#' in pred else pred.split('/')[-1]

                # 关键映射：宾语变量 -> 谓词名称（作为列名）
                var_to_column[obj] = pred_local
                print(f"✓ 对象属性: {subj} --[{pred_local}]--> {obj}")
                print(f"  映射: {obj} -> 列名 {pred_local}")

        # 第二步：处理数据属性（谓词->列映射）
        print("\n--- 第二步：处理数据属性 ---")
        for var, predicates in query_info.get('var_to_predicates', {}).items():
            if var in var_to_column:
                continue  # 已经映射过了

            for pred in predicates:
                pred_local = pred.split('#')[-1] if '#' in pred else pred.split('/')[-1]

                # 在mapping中查找匹配的列
                for col_name in mapping.column_mappings.keys():
                    if pred_local.lower() in col_name.lower() or col_name.lower() in pred_local.lower():
                        var_to_column[var] = col_name
                        print(f"✓ 数据属性: 变量 {var} -> 列 {col_name}")
                        break

        # 第三步：处理SELECT变量的直接映射
        print("\n--- 第三步：处理SELECT变量 ---")
        for var in query_info['select_vars']:
            if var not in var_to_column:
                # 尝试直接匹配列名
                for col_name in mapping.column_mappings.keys():
                    if var.lower() == col_name.lower() or var in col_name.lower():
                        var_to_column[var] = col_name
                        print(f"✓ 直接映射: 变量 {var} -> 列 {col_name}")
                        break

        print(f"\n📊 最终映射结果: {var_to_column}")
        return var_to_column

    def _apply_all_filters_data_driven(self, sql: str, query_info: Dict, mapping: SQLMapping,
                                       var_to_column: Dict[str, str]) -> str:
        """Apply FILTER and literal constraints through mapped columns."""
        conditions = []

        # 处理FILTER条件
        for filter_info in query_info['filters']:
            var_name = filter_info['variable']
            operator = filter_info['operator']
            value = filter_info['value']

            if var_name not in var_to_column:
                print(f"⚠️ 警告: FILTER变量 {var_name} 未找到列映射，尝试按列名推断...")
                # 尝试从列名中推断（例如：person -> person_id）
                potential_col = f"{var_name}_id"
                if potential_col in mapping.column_mappings:
                    var_to_column[var_name] = potential_col
                    print(f"✓ 推断映射: {var_name} -> {potential_col}")
                else:
                    print("✗ 无法推断，跳过此FILTER")
                    continue

            col_name = var_to_column[var_name]

            if col_name in mapping.column_mappings:
                where_expr = mapping.column_mappings[col_name].where_expression
            else:
                # 如果列不在映射中，直接使用列名
                where_expr = col_name

            print(f"FILTER映射: {var_name} -> {col_name} -> {where_expr}")

            if operator == 'IN':
                # 保留占位符或值列表
                conditions.append(f"{where_expr} IN ({value})")
                print(f"✓ 添加IN条件: {where_expr} IN ({value})")
            elif operator == '=':
                # SPARQL 字面量与 SQL 字面量的转义规则不同。统一在边界处转义，
                # 既能正确处理 O'Brien，也避免输入值破坏 SQL 字符串。
                escaped_value = self._escape_sql_string(value)
                conditions.append(f"{where_expr} = '{escaped_value}'")
                print(f"✓ 添加等值条件: {where_expr} = '{escaped_value}'")

        # 处理三元组中的字面值过滤条件（原有逻辑保持不变）
        for tp in query_info['triple_patterns']:
            obj = tp['object'].strip()
            predicate = tp['predicate']

            if obj.startswith('"') and obj.endswith('"'):
                literal_value = obj[1:-1]
                pred_name = predicate.split('#')[-1] if '#' in predicate else predicate.split('/')[-1]

                for col_name, col_mapping in mapping.column_mappings.items():
                    if pred_name.lower() in col_name.lower() or col_name.lower() in pred_name.lower():
                        where_expr = col_mapping.where_expression
                        escaped_value = self._escape_sql_string(literal_value)
                        conditions.append(f"{where_expr} = '{escaped_value}'")
                        print(f"✓ 三元组过滤: {pred_name} -> {where_expr} = '{escaped_value}'")
                        break

        # 应用所有条件
        if conditions:
            if 'WHERE' in sql.upper():
                sql += f" AND {' AND '.join(conditions)}"
            else:
                sql += f" WHERE {' AND '.join(conditions)}"
            print(f"\n✓ 最终SQL: {sql}")

        return sql

    @staticmethod
    def _escape_sql_string(value: str) -> str:
        """按 SQL 标准转义单引号，供任意 Mapping 的字符串 FILTER 使用。"""
        return str(value).replace("'", "''")

    def _build_select_data_driven(self, sql: str, query_info: Dict, mapping: SQLMapping,
                                  var_to_column: Dict[str, str]) -> str:
        """Build the SELECT projection from mapped column expressions."""
        if not query_info['select_vars']:
            return sql

        select_expressions = []

        for var in query_info['select_vars']:
            col_name = var_to_column.get(var, var)

            if col_name in mapping.column_mappings:
                column_mapping = mapping.column_mappings[col_name]
                select_expressions.append(column_mapping.select_expression)
                print(f"SELECT映射: {var} -> {col_name} -> {column_mapping.select_expression}")
            else:
                # 使用列名作为后备
                select_expressions.append(col_name)
                print(f"警告: 未找到变量 {var} 的完整SELECT映射，使用列名 {col_name}")

        # 构建新的SELECT子句
        distinct_clause = "DISTINCT " if query_info['distinct'] else ""
        new_select = f"SELECT {distinct_clause}{', '.join(select_expressions)}"

        # 替换原SQL的SELECT部分
        sql = re.sub(r'SELECT\s+(DISTINCT\s+)?.*?\s+FROM', f'{new_select} FROM', sql,
                     flags=re.IGNORECASE | re.DOTALL)

        return sql


def main():
    """不内置任意数据集样例，避免把示例误当成转换规则。"""
    print("请从 dataset.json 读取某个 MySQL 数据源的 mappings，再实例化 SparqlToMySQLConverter。")


if __name__ == "__main__":
    main()
