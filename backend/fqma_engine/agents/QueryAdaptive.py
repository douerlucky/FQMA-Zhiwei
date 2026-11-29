#!/usr/bin/env python3
"""Route and execute federated subqueries from declared source contracts.

Relational capabilities come from R2RML; Neo4j capabilities come directly
from ``native_schema``. Predicate coverage filters candidates before the LLM
ranks otherwise compatible sources.
"""

from langchain.prompts import PromptTemplate
from fqma_engine.agents.DatabaseExecutor import Neo4jQueryExecutor, MySQLQueryExecutor, PostgreQueryExecutor
from fqma_engine.Tools.SPARQL2MySQL import SparqlToMySQLConverter
from fqma_engine.Tools.SPARQL2Neo4j import SparqlToCypherConverter
from fqma_engine.Tools.SPARQL2PostgreSQL import SparqlToPostgreSQLConverter
from fqma_engine.Tools.OntopClient import OntopClient, OntopClientError
from fqma_engine.Tools.NativeRelationshipEndpoint import (
    normalize_native_relationship_endpoints,
)

# 导入配置
from fqma_engine import config
import re
import socket
import sys
from dataclasses import dataclass
from typing import List, Dict, Tuple, Any, Set

from rdflib import BNode, Graph, Literal, Namespace, RDF, URIRef
from fqma_engine.sparql_lexical import mask_sparql_comments_and_strings
from rdflib.paths import Path
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql.parser import parseQuery
from rdflib.plugins.sparql.parserutils import CompValue

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


class MappingCoverageError(RuntimeError):
    """No declared physical source can execute one SPARQL predicate set.

    The router raises a structured error instead of a display-only string so
    the workflow can distinguish an actually unmapped predicate from a query
    whose predicates are split across physical sources.  Vocabulary recovery
    belongs to the pre-routing generator/checker boundary; the router never
    rewrites or guesses a plan.  Creating this exception never probes a
    database.
    """

    def __init__(
        self,
        predicates: List[str],
        source_keys: List[str],
        coverage: Dict[str, Set[str]] | None = None,
    ) -> None:
        self.predicates = tuple(dict.fromkeys(str(value) for value in predicates))
        self.source_keys = tuple(dict.fromkeys(str(value) for value in source_keys))
        self.coverage = {
            str(source): frozenset(str(value) for value in values)
            for source, values in (coverage or {}).items()
        }
        covered_predicates = set().union(*self.coverage.values()) if self.coverage else set()
        self.unmapped_predicates = tuple(
            predicate
            for predicate in self.predicates
            if predicate not in covered_predicates
        )

        # Classification is derived solely from the active physical contracts:
        # R2RML for relational sources and native_schema for graph sources.
        # No question text, dataset name or expected answer participates here.
        if self.unmapped_predicates:
            self.error_code = "UNMAPPED_VOCABULARY"
            rendered = "、".join(self.unmapped_predicates)
            message = (
                f"{self.error_code}：谓词（{rendered}）未被任何当前数据源"
                "Mapping 或原生模式覆盖"
            )
        else:
            self.error_code = "FEDERATION_REQUIRED"
            rendered = "、".join(self.predicates) or "未能解析"
            message = (
                f"{self.error_code}：谓词集（{rendered}）分别存在物理源"
                "覆盖，但无单一数据源覆盖全集"
            )

        super().__init__(message)


class TTLContentExtractor:
    """
    将数据源契约格式化为LLM可理解的文本。

    关系数据库契约来自 TTL/R2RML；Neo4j 契约直接来自
    ``dataset.json.native_schema``，不会打开 Neo4j Mapping 文件。
    """

    def __init__(
        self,
        ttl_files: Dict[str, str],
        native_graph_schemas: Dict[str, Dict] | None = None,
    ):
        """
        初始化提取器

        Args:
            ttl_files: {数据库名: TTL文件路径}
        """
        self.ttl_files = ttl_files
        self.ttl_contents = {}  # 存储每个数据库的TTL解析结果
        self.ttl_predicates = {}

        # 只为关系数据库解析 TTL；Neo4j 使用内联物理图模式。
        self._parse_all_ttl_files()
        self._register_native_graph_schemas(native_graph_schemas or {})

    def _register_native_graph_schemas(
        self,
        native_graph_schemas: Dict[str, Dict],
    ) -> None:
        """Register physical Neo4j contracts without opening Mapping files."""
        for source_key, schema in native_graph_schemas.items():
            if not isinstance(schema, dict):
                raise ValueError(
                    f"{source_key} 的 Neo4j native_schema 必须是对象"
                )
            labels = schema.get("labels")
            relationships = schema.get("relationships", [])
            relationship_entities = schema.get("relationship_entities", [])
            if not isinstance(labels, dict) or not labels:
                raise ValueError(
                    f"{source_key} 的 Neo4j native_schema.labels 结构无效"
                )
            if not isinstance(relationships, list) or not isinstance(
                relationship_entities, list
            ):
                raise ValueError(
                    f"{source_key} 的 Neo4j native_schema 关系结构无效"
                )

            predicates = set()
            lines = [
                f"### {source_key} Neo4j 原生物理图模式",
                "",
                "**节点标签：**",
            ]
            for label, spec in labels.items():
                if not isinstance(spec, dict):
                    raise ValueError(
                        f"{source_key} 的节点标签 {label} 配置无效"
                    )
                rdf_classes = spec.get("rdf_classes", [])
                properties = spec.get("properties", {})
                if not isinstance(rdf_classes, list) or not isinstance(
                    properties, dict
                ):
                    raise ValueError(
                        f"{source_key} 的节点标签 {label} 配置无效"
                    )
                predicates.update(properties)
                classes_text = ", ".join(str(item) for item in rdf_classes)
                property_text = ", ".join(
                    f"{rdf_name}->{physical_name}"
                    for rdf_name, physical_name in properties.items()
                )
                lines.append(
                    f"- :{label} identity={spec.get('identity')}; "
                    f"RDF classes=[{classes_text}]; "
                    f"properties=[{property_text}]"
                )

            if relationships:
                lines.extend(["", "**关系类型：**"])
            for relation in relationships:
                if not isinstance(relation, dict):
                    raise ValueError(
                        f"{source_key} 的 Neo4j relationship 配置无效"
                    )
                rdf_predicates = relation.get("rdf_predicates", [])
                relation_types = relation.get("types", [])
                if not isinstance(rdf_predicates, list) or not isinstance(
                    relation_types, list
                ):
                    raise ValueError(
                        f"{source_key} 的 Neo4j relationship 配置无效"
                    )
                predicates.update(rdf_predicates)
                lines.append(
                    f"- (:{relation.get('source_label')})"
                    f"-[:{'|'.join(str(item) for item in relation_types)}]->"
                    f"(:{relation.get('target_label')}); "
                    f"RDF predicates=[{', '.join(str(item) for item in rdf_predicates)}]; "
                    f"semantic direction={relation.get('direction', 'forward')}"
                )

            if relationship_entities:
                lines.extend(["", "**关系实体投影：**"])
            for entity in relationship_entities:
                if not isinstance(entity, dict):
                    raise ValueError(
                        f"{source_key} 的 Neo4j relationship entity 配置无效"
                    )
                rdf_properties = entity.get("rdf_properties", {})
                if not isinstance(rdf_properties, dict):
                    raise ValueError(
                        f"{source_key} 的 Neo4j relationship entity 配置无效"
                    )
                predicates.update(rdf_properties)
                for field in (
                    "incoming_predicates",
                    "source_predicates",
                    "target_predicates",
                ):
                    values = entity.get(field, [])
                    if not isinstance(values, list):
                        raise ValueError(
                            f"{source_key} 的 Neo4j relationship entity "
                            f"{field} 配置无效"
                        )
                    predicates.update(values)
                lines.append(
                    f"- RDF class {entity.get('rdf_class')} projects "
                    f"(:{entity.get('source_label')})"
                    f"-[:{'|'.join(str(item) for item in entity.get('types', []))}]->"
                    f"(:{entity.get('target_label')})"
                )

            self.ttl_contents[source_key] = "\n".join(lines)
            self.ttl_predicates[source_key] = predicates
            print(
                f"  ✓ {source_key}: 加载 Neo4j 原生物理图模式 "
                f"({len(labels)} 个标签，{len(predicates)} 个 RDF 谓词；"
                "未读取 Mapping)"
            )

    def _parse_all_ttl_files(self):
        """解析关系数据库的 TTL/R2RML 文件。"""
        print("\n" + "=" * 60)
        print("📂 加载关系型 R2RML 与 Neo4j 原生图模式（供调度使用）")
        print("=" * 60)

        for db_name, ttl_path in self.ttl_files.items():
            combined_info = []
            combined_predicates = set()
            ttl_paths = ttl_path if isinstance(ttl_path, list) else [ttl_path]

            for path in ttl_paths:
                info, predicates = self._parse_single_ttl(path, db_name)
                if info:
                    combined_info.append(info)
                combined_predicates.update(predicates)

            self.ttl_contents[db_name] = "\n\n".join(combined_info)
            self.ttl_predicates[db_name] = combined_predicates

        print("=" * 60 + "\n")

    def _parse_single_ttl(self, ttl_path: str, db_name: str) -> Tuple[str, Set[str]]:
        """Read R2RML terms independent of prefixes, statement order, or layout."""
        graph = Graph()
        try:
            with open(ttl_path, "rb") as stream:
                graph.parse(file=stream, format="turtle", publicID="https://mapping.invalid/")
        except Exception as exc:
            print(f"  ❌ {db_name}: 无法读取 Mapping: {exc}")
            return self._parse_legacy_ttl(ttl_path, db_name)

        rr = Namespace("http://www.w3.org/ns/r2rml#")

        def local_name(term):
            return re.split(r"[#/:]", str(term))[-1]

        mappings = []
        names = set()
        for triples_map, table in graph.subject_objects(rr.logicalTable):
            properties = []
            for pom in graph.objects(triples_map, rr.predicateObjectMap):
                predicates = list(graph.objects(pom, rr.predicate))
                predicates.extend(
                    fixed for pred_map in graph.objects(pom, rr.predicateMap)
                    for fixed in graph.objects(pred_map, rr.constant)
                )
                objects = list(graph.objects(pom, rr.object))
                object_maps = list(graph.objects(pom, rr.objectMap))
                is_object = any(isinstance(obj, URIRef) for obj in objects)
                for obj in object_maps:
                    term_type = graph.value(obj, rr.termType)
                    if term_type is not None:
                        is_object |= term_type in (rr.IRI, rr.BlankNode)
                    else:
                        is_object |= (
                            graph.value(obj, rr.parentTriplesMap) is not None
                            or graph.value(obj, rr.template) is not None
                            or isinstance(graph.value(obj, rr.constant), URIRef)
                        )
                for predicate in predicates:
                    if isinstance(predicate, URIRef):
                        name = local_name(predicate)
                        names.add(name)
                        properties.append({"name": name, "type": "ObjectProperty" if is_object else "DatatypeProperty"})

            record = {"predicates": properties}
            table_name = graph.value(table, rr.tableName)
            if table_name is not None:
                record["table"] = str(table_name)
            classes = {
                local_name(rdf_class)
                for subject_map in graph.objects(triples_map, rr.subjectMap)
                for rdf_class in graph.objects(subject_map, rr["class"])
            }
            if classes:
                mappings.extend(dict(record, **{"class": cls}) for cls in sorted(classes))
            else:
                mappings.append(record)
        print(f"  ✅ {db_name}: {len(names)} 个有真实映射的谓词")
        return self._format_mappings_for_llm(db_name, mappings), names

    def _parse_legacy_ttl(self, ttl_path: str, db_name: str) -> Tuple[str, Set[str]]:
        """
        解析单个TTL文件，提取结构化映射信息

        Returns:
            格式化的映射信息字符串
        """
        try:
            with open(ttl_path, 'r', encoding='utf-8') as f:
                content = f.read()

            # 提取所有映射块的关键信息
            mappings = []

            # 分割映射块：兼容旧 Mapping 与 MA4ROM 生成的标准 R2RML 写法。
            mapping_sections = self._split_mapping_sections(content)

            for section in mapping_sections:
                if not section.strip():
                    continue

                mapping_info = self._extract_mapping_info(section)
                if mapping_info:
                    mappings.append(mapping_info)

            print(f"  ✅ {db_name}: 加载了 {len(mappings)} 个映射")

            predicates = {
                predicate["name"]
                for mapping in mappings
                for predicate in mapping.get("predicates", [])
                if predicate.get("name")
            }
            return self._format_mappings_for_llm(db_name, mappings), predicates

        except Exception as e:
            print(f"  ❌ {db_name}: 解析失败 - {e}")
            return "", set()

    def _extract_mapping_info(self, section: str) -> Dict:
        """从映射块中提取关键信息"""
        info = {}

        # 提取映射名称
        name_match = re.match(
            r'\s*(?:<#([\w-]+)>|(?:\w+:)?([\w-]+))\s+(?:a\s+rr:TriplesMap\s*;\s*)?rr:logicalTable\b',
            section,
        )
        if name_match:
            info['name'] = name_match.group(1) or name_match.group(2)

        # 提取关联的类（rr:class）
        class_match = re.search(r'rr:class\s+(\w+):(\w+)', section)
        if class_match:
            info['class'] = class_match.group(2)

        # 提取表名（rr:tableName）
        table_match = re.search(r'rr:tableName\s+"?([^"\s\]]+)"?', section)
        if table_match:
            info['table'] = table_match.group(1)

        # Mapping 只服务于关系数据库，因此这里只解析 rr:sqlQuery。
        sql_match = re.search(
            r'rr:sqlQuery\s*(?:"""(.*?)"""|"((?:\\.|[^"\\])*)")',
            section,
            re.DOTALL,
        )
        if sql_match:
            info['sql'] = (sql_match.group(1) or sql_match.group(2) or "").strip()

        # 提取所有谓词（rr:predicate）
        predicates = []
        predicate_blocks = self._extract_predicate_object_blocks(section)

        for block in predicate_blocks:
            pred_match = re.search(r'rr:predicate\s+(\w+):(\w+)', block)
            if pred_match:
                pred_name = pred_match.group(2)

                # 判断是数据属性还是对象属性
                is_object_prop = 'rr:termType rr:IRI' in block or 'rr:template' in block

                # 提取列名或模板
                column_match = re.search(r'rr:column\s+"?([^"\s\]]+)"?', block)
                template_match = re.search(r'rr:template\s+"([^"]+)"', block)

                pred_info = {
                    'name': pred_name,
                    'type': 'ObjectProperty' if is_object_prop else 'DatatypeProperty'
                }

                if column_match:
                    pred_info['column'] = column_match.group(1)
                if template_match:
                    pred_info['template'] = template_match.group(1)

                predicates.append(pred_info)

        sql_text = info.get('sql', '')
        if sql_text:
            known_predicates = {predicate['name'] for predicate in predicates}
            for alias in re.findall(r'\bas\s+([A-Za-z_]\w*)', sql_text, re.IGNORECASE):
                if alias not in known_predicates:
                    predicates.append({
                        'name': alias,
                        'type': 'DatatypeProperty',
                        'column': alias,
                    })
                    known_predicates.add(alias)

        if predicates:
            info['predicates'] = predicates

        return info if info else None

    def _split_mapping_sections(self, content: str) -> List[str]:
        """按 rr:logicalTable 切分映射块，兼容前缀形式和 <#...> 形式的规则名。"""
        starts = [
            match.start()
            for match in re.finditer(
                r'(?m)^\s*(?:<#[^>]+>|\w+:\w+)\s+(?:a\s+rr:TriplesMap\s*;\s*)?rr:logicalTable\b',
                content,
            )
        ]
        if not starts:
            return re.split(r'\n\s*<#', content)

        sections = []
        for idx, start in enumerate(starts):
            end = starts[idx + 1] if idx + 1 < len(starts) else len(content)
            sections.append(content[start:end])
        return sections

    def _extract_predicate_object_blocks(self, section: str) -> List[str]:
        """提取完整 predicateObjectMap 块，支持内部 objectMap 的嵌套方括号。"""
        blocks = []
        for match in re.finditer(r'rr:predicateObjectMap\s*\[', section):
            start = section.find('[', match.start())
            if start == -1:
                continue

            depth = 0
            for pos in range(start, len(section)):
                char = section[pos]
                if char == '[':
                    depth += 1
                elif char == ']':
                    depth -= 1
                    if depth == 0:
                        blocks.append(section[start:pos + 1])
                        break
        return blocks

    def _format_mappings_for_llm(self, db_name: str, mappings: List[Dict]) -> str:
        """将映射信息格式化为LLM可理解的文本"""
        lines = []
        lines.append(f"### {db_name} 数据库映射")
        lines.append("")

        # 按类分组
        classes = {}
        relationships = []

        for mapping in mappings:
            if 'class' in mapping:
                class_name = mapping['class']
                if class_name not in classes:
                    classes[class_name] = {'tables': [], 'predicates': []}

                if 'table' in mapping:
                    classes[class_name]['tables'].append(mapping['table'])
                if 'predicates' in mapping:
                    classes[class_name]['predicates'].extend(mapping['predicates'])
            else:
                # 没有class的是纯关系映射
                if 'predicates' in mapping:
                    relationships.extend(mapping['predicates'])

        # 输出实体类
        if classes:
            lines.append("**实体类及其属性：**")
            for class_name, info in classes.items():
                tables = ', '.join(set(info['tables'])) if info['tables'] else '无'
                lines.append(f"- **{class_name}** (表: {tables})")

                # 数据属性
                data_props = [p for p in info['predicates'] if p['type'] == 'DatatypeProperty']
                if data_props:
                    prop_names = ', '.join(set(p['name'] for p in data_props))
                    lines.append(f"  - 数据属性: {prop_names}")

                # 对象属性
                obj_props = [p for p in info['predicates'] if p['type'] == 'ObjectProperty']
                if obj_props:
                    prop_names = ', '.join(set(p['name'] for p in obj_props))
                    lines.append(f"  - 关系属性: {prop_names}")

        # 输出纯关系
        if relationships:
            lines.append("")
            lines.append("**关系映射：**")
            for rel in relationships:
                lines.append(f"- {rel['name']} ({rel['type']})")

        lines.append("")
        return '\n'.join(lines)

    def get_all_ttl_info_for_llm(self) -> str:
        """
        获取所有数据库的数据源契约摘要，供LLM决策使用。

        关系库摘要来自 R2RML，Neo4j 摘要来自原生物理图模式。
        """
        result = []
        result.append("=" * 60)
        result.append("## 数据库结构契约（关系库 R2RML / Neo4j 原生图模式）")
        result.append("=" * 60)
        result.append("")

        for db_name, info in self.ttl_contents.items():
            if info:
                result.append(info)

        return '\n'.join(result)

    def get_ttl_info_for_database(self, db_name: str) -> str:
        """获取特定数据库的TTL映射信息"""
        return self.ttl_contents.get(db_name, "")

    def get_predicates_for_database(self, db_name: str) -> Set[str]:
        return set(self.ttl_predicates.get(db_name, set()))

class SubQueryScheduler:
    """Filter sources by predicate coverage, then rank compatible sources."""

    def __init__(self, llm, *, strict_switch_isolation: bool = False):
        self.llm = llm
        self.strict_switch_isolation = bool(strict_switch_isolation)

        # Relational sources use R2RML; Neo4j uses an inline native graph
        # contract and never enters the Mapping-file path.
        native_graph_schemas = {
            source_key: database["native_schema"]
            for source_key, database in config.DATASET_CONFIG["databases"].items()
            if database.get("engine") == "Neo4j"
        }
        self.ttl_extractor = TTLContentExtractor(
            config.TTL_FILES,
            native_graph_schemas=native_graph_schemas,
        )

        from fqma_engine.samples_exp import prompt_grad as pg
        _, _, _, _, cur_prompt, _ = pg.get_templates(
            strict_switch_isolation=strict_switch_isolation
        )
        self.selection_prompt_template = cur_prompt

        # 构造提示词模板
        self.selection_prompt = PromptTemplate(
            input_variables=["question", "sparql_query", "ttl_info"],
            template=self.selection_prompt_template
        )

    def _get_database_connection_target(self, source_key: str) -> Tuple[str, int]:
        """从 dataset.json 读取连接目标，只为健康检查，不参与路由决策。"""
        connection = config.get_database_connection(source_key)
        if connection["engine"] == "Neo4j":
            host_port = connection["uri"].split("://", 1)[-1]
            host, _, port = host_port.partition(":")
            return host or "localhost", int(port or 7687)
        return connection.get("host", "localhost"), int(connection.get("port", 0))

    def _get_database_availability(self, source_key: str, timeout: float = 0.8) -> Tuple[bool, str]:
        """检查数据源端口，并返回可直接写入执行轨迹的原因。

        路由阶段只做轻量 TCP 健康检查，不会连接、读取或修改数据库内容。这样当
        某个服务未启动时，日志能说明"为什么跳过"，而不是留下一个无信息的警告。
        """
        host, port = self._get_database_connection_target(source_key)
        if port <= 0:
            return False, "连接配置没有有效端口"

        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, f"TCP 已连通：{host}:{port}"
        except OSError as exc:
            # OSError 不包含账号或密码；只保留端口状态，便于管理员排查服务是否启动。
            reason = exc.strerror or exc.__class__.__name__
            return False, f"无法连接 {host}:{port}（{reason}）"

    def _is_database_available(self, source_key: str, timeout: float = 0.8) -> bool:
        """兼容旧调用方：仅返回健康状态；新日志请使用 _get_database_availability。"""
        available, _ = self._get_database_availability(source_key, timeout)
        return available

    def _get_available_databases(self) -> List[str]:
        """返回 dataset.json 的 source_key，而不是引擎名或项目专用别名。

        多个 MySQL / PostgreSQL 可以并存；只有 source_key 才能唯一指向一份
        Mapping 和真实数据库。这个约定彻底去掉了"同一引擎多个库"的业务特判。

        Ontop 模式的数据源通过 HTTP SPARQL 端点提供数据，不需要本地 TCP 连接；
        健康检查仅对需要使用原生驱动的 Neo4j 生效。
        """
        available_databases = []
        for source_key in config.DATASET_CONFIG["databases"]:
            # Ontop 模式通过 HTTP 端点，跳过 TCP 健康检查
            if config.is_ontop_enabled_for_source(source_key):
                available_databases.append(source_key)
                continue
            # Neo4j 等需要原生连接的数据源做 TCP 健康检查
            available, reason = self._get_database_availability(source_key)
            if available:
                available_databases.append(source_key)
            else:
                print(
                    f"⚠️ 跳过不可用数据库: {config.describe_database_source(source_key)}；"
                    f"原因：{reason}"
                )
        return available_databases

    def _get_ttl_info_for_databases(self, source_keys: List[str]) -> str:
        result = []
        result.append("=" * 60)
        result.append("## 当前可用数据库映射信息")
        result.append("=" * 60)
        result.append("可用数据库:")
        result.extend(f"- {key}: {config.describe_database_source(key)}" for key in source_keys)
        result.append("")

        for source_key in source_keys:
            ttl_info = self.ttl_extractor.get_ttl_info_for_database(source_key)
            if ttl_info:
                result.append(ttl_info)

        return "\n".join(result)

    @staticmethod
    def _legacy_extract_predicates_from_sparql(
        sparql_query: str,
    ) -> List[str]:
        """Compatibility fallback for non-standard, model-generated syntax."""
        query_without_prefixes = re.sub(
            r"PREFIX\s+\w+:\s*<[^>]+>\s*",
            "",
            sparql_query,
            flags=re.IGNORECASE,
        )
        where_match = re.search(
            r"WHERE\s*\{(.*)\}",
            query_without_prefixes,
            flags=re.IGNORECASE | re.DOTALL,
        )
        query_body = where_match.group(1) if where_match else query_without_prefixes
        query_body = re.sub(r"BIND\s*\([^)]*\)", "", query_body, flags=re.IGNORECASE)

        predicates = []
        for statement in re.split(r"\s*\.\s*", query_body):
            statement = statement.strip().strip("{}").strip()
            if not statement:
                continue

            upper_statement = statement.upper()
            if upper_statement.startswith(("FILTER", "OPTIONAL", "BIND", "VALUES")):
                continue

            tokens = statement.split()
            if len(tokens) < 3:
                continue

            predicate = tokens[1]
            if predicate == "a" or ":" not in predicate:
                continue

            prefix, name = predicate.split(":", 1)
            if prefix.lower() == "rdf" and name.lower() == "type":
                continue

            predicates.append(name)

        return sorted(set(predicates))

    def _extract_predicates_from_sparql(self, sparql_query: str) -> List[str]:
        """Extract fixed RDF predicates from standard SPARQL algebra.

        RDFLib expands Turtle property lists (``;`` and ``,``) into ordinary
        BGP triples, so routing sees exactly the same predicate set for compact
        and explicitly repeated triple syntax. Workflow dependency placeholders
        are masked only while parsing; the query sent to execution is untouched.
        """
        masked_query = re.sub(
            r"<<SUBQUERY_(\d+)>>",
            lambda match: f'"__FQMA_SUBQUERY_{match.group(1)}__"',
            sparql_query,
        )
        try:
            algebra = translateQuery(parseQuery(masked_query)).algebra
        except Exception as exc:
            # Preserve compatibility with partially generated legacy queries.
            # Valid SPARQL always takes the standards parser path above.
            print(
                "⚠️ RDFLib 无法解析当前 SPARQL，使用兼容谓词提取；"
                f"原因：{exc}"
            )
            return self._legacy_extract_predicates_from_sparql(sparql_query)

        predicates: Set[str] = set()

        def local_name(predicate: URIRef) -> str:
            text = str(predicate)
            for separator in ("#", "/", ":"):
                if separator in text:
                    text = text.rsplit(separator, 1)[-1]
            if not text:
                raise ValueError(f"RDF predicate IRI has no local name: {predicate}")
            return text

        def visit_path(path: object) -> None:
            if isinstance(path, URIRef):
                if path != RDF.type:
                    predicates.add(local_name(path))
                return
            if not isinstance(path, Path):
                # Variable predicates cannot prove Mapping coverage and are
                # intentionally excluded from fixed-predicate routing.
                return
            if hasattr(path, "args"):
                for item in path.args:
                    visit_path(item)
            elif hasattr(path, "arg"):
                visit_path(path.arg)
            elif hasattr(path, "path"):
                visit_path(path.path)

        def visit(node: object) -> None:
            if isinstance(node, CompValue):
                if node.name == "BGP":
                    for _subject, predicate, _obj in node.get("triples", []):
                        visit_path(predicate)
                    return
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, dict):
                for value in node.values():
                    visit(value)
                return
            if isinstance(node, (list, tuple, set, frozenset)):
                for value in node:
                    visit(value)

        visit(algebra)
        return sorted(predicates)

    def _analyze_predicate_database_coverage(
        self,
        predicates: List[str],
        source_keys: List[str],
    ) -> Dict[str, Set[str]]:
        """分析每个数据库对给定谓词集合的覆盖情况。

        覆盖关系仅来自当前 R2RML 或 Neo4j 原生图模式。

        Returns:
            {source_key: set(covered_predicates)}
        """
        coverage: Dict[str, Set[str]] = {}
        required = set(predicates)
        for source_key in source_keys:
            supported = self.ttl_extractor.get_predicates_for_database(source_key)
            covered = required & supported
            if covered:
                coverage[source_key] = covered
        return coverage

    def _find_cross_domain_predicates(
        self,
        predicates: List[str],
        source_keys: List[str],
    ) -> Dict[str, List[str]]:
        """查找每个谓词所属的数据库域。

        当一个谓词只存在于数据库 A 而不在数据库 B 时，它在 A-B 之间就构成
        "跨域谓词"。此分析完全由 TTL 驱动，不依赖数据集 ID 或硬编码列表。

        Returns:
            {predicate_name: [source_keys_that_have_it]}
        """
        predicate_dbs: Dict[str, List[str]] = {}
        for predicate in predicates:
            dbs = []
            for source_key in source_keys:
                if predicate in self.ttl_extractor.get_predicates_for_database(source_key):
                    dbs.append(source_key)
            predicate_dbs[predicate] = dbs
        return predicate_dbs

    def _clean_cross_domain_sparql(
        self,
        sparql_query: str,
        source_keys: List[str],
        question: str = "",
    ) -> str:
        """Deprecated no-op: routing must never delete graph constraints.

        A query that needs predicates from more than one source must be
        replanned into dependent subqueries or reported as a Mapping gap.
        Removing triples widens meaning and may leave SELECT variables unbound.
        """
        return sparql_query

    def _filter_databases_by_predicates(
        self,
        source_keys: List[str],
        sparql_query: str,
    ) -> List[str]:
        predicates = self._extract_predicates_from_sparql(sparql_query)
        if not predicates:
            return source_keys

        matching_databases = []
        required_predicates = set(predicates)

        for source_key in source_keys:
            supported_predicates = self.ttl_extractor.get_predicates_for_database(source_key)
            if required_predicates.issubset(supported_predicates):
                matching_databases.append(source_key)

        if matching_databases:
            print(
                f"根据SPARQL谓词过滤后的候选数据库: {matching_databases} "
                f"(predicates: {', '.join(predicates)})"
            )
            return matching_databases

        print(f"❌ MAPPING_GAP：没有单一数据源覆盖全部谓词 {predicates}")
        return []

    def select_database(self, sparql_query: str, question: str) -> str:
        """
        让LLM根据TTL映射信息选择最合适的数据库

        Args:
            sparql_query: SPARQL查询语句
            question: 原始自然语言问题

        Returns:
            数据库名称: "Neo4j" / "MySQL" / "PostgreSQL"
        """
        print("\n=== 数据库选择（LLM决策）===")
        print(f"子问题: {question[:80]}...")
        print(f"SPARQL: {sparql_query[:100]}...")

        available_databases = self._get_available_databases()
        if not available_databases:
            raise RuntimeError(
                f"No available databases for dataset {config.CURRENT_DATASET}. "
                f"Expected one of: {config.ENABLED_DATABASES}"
            )

        candidate_databases = self._filter_databases_by_predicates(
            available_databases,
            sparql_query,
        )
        if not candidate_databases:
            predicates = self._extract_predicates_from_sparql(sparql_query)
            raise MappingCoverageError(
                predicates,
                available_databases,
                self._analyze_predicate_database_coverage(
                    predicates,
                    available_databases,
                ),
            )
        if len(candidate_databases) == 1:
            selected_db = candidate_databases[0]
            print(f"✅ 根据谓词约束直接选择数据库: {selected_db}")
            print("=== 数据库选择完成 ===\n")
            return selected_db

        if self.strict_switch_isolation:
            # Strict evaluation/private-data mode keeps R2RML local.  Every
            # candidate already covers the complete predicate set, so retain
            # the dataset manifest order and let the executor's audited
            # fallback test the remaining equally valid sources.
            selected_db = candidate_databases[0]
            print(f"✅ 严格隔离模式按 Mapping 声明顺序选择数据库: {selected_db}")
            print("=== 数据库选择完成 ===\n")
            return selected_db

        # 获取当前可用数据库的TTL映射信息
        ttl_info = self._get_ttl_info_for_databases(candidate_databases)

        # 构造提示词
        prompt = self.selection_prompt.format(
            question=question,
            sparql_query=sparql_query,
            ttl_info=ttl_info
        )

        # 调用LLM获取决策
        result = self.llm.invoke(prompt)

        # 解析LLM返回的数据库名称
        selected_db = self._parse_database_selection(result.content, candidate_databases)

        print(f"✅ LLM选择数据库: {selected_db}")
        print("=== 数据库选择完成 ===\n")

        return selected_db

    def rank_database_candidates(self, sparql_query: str, question: str) -> List[str]:
        """返回可执行数据库的有序候选列表。

        第一项仍是 LLM 结合 Mapping 作出的首选；后续项是同样满足全部
        SPARQL 谓词约束的备选。执行器只会在"依赖上游实体的查询首选返回空集"
        时检查它们，因此这不是按 GMQA/RODI 写死的路由规则，而是对所有
        可扩展数据源都适用的联邦查询兜底机制。
        """
        available_databases = self._get_available_databases()
        if not available_databases:
            raise RuntimeError(
                f"No available databases for dataset {config.CURRENT_DATASET}. "
                f"Expected one of: {config.ENABLED_DATABASES}"
            )

        candidates = self._filter_databases_by_predicates(
            available_databases,
            sparql_query,
        )
        if not candidates:
            predicates = self._extract_predicates_from_sparql(sparql_query)
            raise MappingCoverageError(
                predicates,
                available_databases,
                self._analyze_predicate_database_coverage(
                    predicates,
                    available_databases,
                ),
            )
        # Predicate coverage is the hard gate.  Dataset-declared authority is
        # then a deterministic tie-breaker between complete materialisations
        # (for example, a full relational source and a partial graph mirror).
        # The default keeps manifest order, so existing datasets without this
        # optional metadata are unchanged.
        manifest_order = {key: index for index, key in enumerate(candidates)}
        candidates = sorted(
            candidates,
            key=lambda source_key: (
                int(
                    config.DATASET_CONFIG["databases"]
                    .get(source_key, {})
                    .get("routing_priority", 100)
                ),
                manifest_order[source_key],
            ),
        )
        declared_sources = [
            source_key
            for source_key in candidates
            if re.search(
                r"(?:physical\s+source|物理源)\s*[:=：]\s*"
                # A formal plan is ordinary prose and frequently ends the
                # source clause with a full stop.  Treat punctuation as a
                # delimiter; the previous ``(?![\w.-])`` accidentally made
                # ``physical source: postgresql.`` invisible and sent a
                # schema-proven aggregate through an unrelated graph adapter
                # before falling back.
                rf"{re.escape(source_key)}(?=$|[\s;；,，.。])",
                question or "",
                re.IGNORECASE,
            )
        ]
        if len(declared_sources) == 1:
            # The planner may split one virtual query into atoms whose
            # authoritative source is proven by active Mapping ownership.
            # Honour that source only after the ordinary predicate-coverage
            # gate has proved it can execute the complete SPARQL atom.
            declared = declared_sources[0]
            candidates = [
                declared,
                *[source for source in candidates if source != declared],
            ]
        if len(candidates) == 1:
            return candidates

        if self.strict_switch_isolation:
            # Do not send mapping files to the model.  Candidate order is
            # stable and configuration-driven; all entries have already been
            # proven to cover every predicate in this SPARQL.
            return candidates

        # 复用原有 LLM 决策，再把其余"声明支持全部谓词"的数据源保留为
        # 可审计的后备候选。列表顺序固定，方便日志与复现实验。
        ttl_info = self._get_ttl_info_for_databases(candidates)
        result = self.llm.invoke(
            self.selection_prompt.format(
                question=question,
                sparql_query=sparql_query,
                ttl_info=ttl_info,
            )
        )
        selected = self._parse_database_selection(result.content, candidates)
        return [selected, *[candidate for candidate in candidates if candidate != selected]]

    def _parse_database_selection(self, llm_response: str, available_databases: List[str] | None = None) -> str:
        """把 LLM 输出解析为 source_key。

        提示词会明确要求输出 ``source_key``；为了抵抗模型偶尔输出展示名，
        这里仅做配置驱动的别名匹配，不包含任何项目或谓词特判。
        """
        response = llm_response.strip().lower()
        available_databases = available_databases or list(config.DATASET_CONFIG["databases"])

        # 第一优先级：提示词要求的 source_key。必须先做"精确匹配"，否则
        # ``kegg`` 会错误吞掉更具体的 ``kegg_complete`` 这类数据库键。
        response_lines = {line.strip(" `:-•") for line in response.splitlines() if line.strip()}
        for source_key in available_databases:
            if response == source_key.lower() or source_key.lower() in response_lines:
                return source_key

        # 第二优先级：展示名 / 真实库名。按字符串长度从长到短比较，保证
        # ``KEGG Complete`` 优先于 ``KEGG``；这些名称仍全部来自 dataset.json。
        aliases = []
        for source_key in available_databases:
            database = config.DATASET_CONFIG["databases"][source_key]
            aliases.extend(
                (str(alias).strip().lower(), source_key)
                for alias in (database["display_name"], database["database"])
                if str(alias).strip()
            )
        for alias, source_key in sorted(aliases, key=lambda item: len(item[0]), reverse=True):
            if alias in response:
                return source_key
        raise RuntimeError(
            "无法将 LLM 路由输出解析为当前数据集已声明的数据源: "
            + llm_response.strip()
        )


# ============================================================
# SubQueryExecutor - 查询执行器
# ============================================================
@dataclass(frozen=True)
class ConvertedTargetQuery:
    """分别保存前端展示语句与执行器实际使用的语句。"""
    display_query: str
    execution_query: str
    execution_adapter: str = "native"
    ontop_url: str = ""


class ExecutedRows(list):
    """The logical result and the statement from the same adapter invocation."""

    def __init__(self, rows, engine, statement, provenance="executed"):
        super().__init__(rows)
        self.native_query = {
            "engine": engine.lower(),
            "language": "Cypher" if engine == "Neo4j" else "SQL",
            "text": statement,
            "provenance": provenance,
        } if statement else None


class SubQueryExecutor:
    """
    子查询执行器
    负责：
    1. 将SPARQL转换为目标数据库查询语言
    2. 执行查询
    3. 处理占位符替换
    """

    def __init__(self, llm, *, ontology_path: str | None = None):
        self.llm = llm
        # Request-local switch boundary. Never fall back to the dataset-global
        # path: an ontology-OFF request must not reopen OWL during Neo4j
        # conversion after generation and repair have already been skipped.
        self.ontology_path = ontology_path
        self.placeholder_pattern = r'<<SUBQUERY_(\d+)>>'

    def _mapping_paths(self, source_key: str) -> list[str]:
        """统一取得一个数据库接入绑定的 Mapping 文件列表。"""
        value = config.TTL_FILES[source_key]
        return value if isinstance(value, list) else [value]

    def _convert_sparql_to_native(
        self,
        sparql_query: str,
        source_key: str,
        engine: str,
    ) -> str:
        """Convert through the same configured R2RML without an Ontop service."""
        mapping_paths = self._mapping_paths(source_key)
        if engine == "MySQL":
            return SparqlToMySQLConverter(mapping_paths).convert_sparql_to_mysql(
                sparql_query
            )
        if engine == "PostgreSQL":
            if len(mapping_paths) != 1:
                raise ValueError(
                    "PostgreSQL 原生转换器需要一份 Mapping；请拆分数据源绑定"
                )
            return SparqlToPostgreSQLConverter(mapping_paths[0]).convert(sparql_query)
        raise RuntimeError(f"{engine} 不支持 R2RML 原生转换")

    def convert_to_target_query(self, sparql_query: str, source_key: str) -> ConvertedTargetQuery:
        """按 ``dataset.json`` 的数据库类型和结构契约转换 SPARQL。

        ``source_key`` 是唯一输入；这里没有任何数据集、表名或谓词规则。
        """
        source_key = source_key.strip()
        database = config.DATASET_CONFIG["databases"].get(source_key)
        if not database:
            raise RuntimeError(f"未知数据库键: {source_key}")
        engine = database["engine"]
        print(f"\n=== 转换查询到 {config.describe_database_source(source_key)} ===")

        try:
            if engine == "Neo4j":
                schema = config.get_native_graph_schema(source_key)
                # A reified RDF association is one physical Neo4j edge.  Its
                # native source/target labels therefore take precedence over
                # a narrower, OWL-compatible endpoint type generated in
                # SPARQL.  This normalization reads only the ontology and the
                # native graph contract; Neo4j never enters the Mapping path.
                endpoint_normalization = (
                    normalize_native_relationship_endpoints(
                        sparql_query,
                        schema,
                        self.ontology_path,
                    )
                    if self.ontology_path
                    else None
                )
                cypher_query = SparqlToCypherConverter(schema).convert(
                    endpoint_normalization.sparql
                    if endpoint_normalization is not None
                    else sparql_query
                )
                return ConvertedTargetQuery(cypher_query, cypher_query)

            if config.is_ontop_enabled_for_source(source_key):
                return ConvertedTargetQuery(
                    "(Ontop 改写)", sparql_query, "ontop",
                    ontop_url=config.get_ontop_endpoint(source_key),
                )

            if engine in {"MySQL", "PostgreSQL"}:
                # 原生转换器同样只读取该 source 的 Mapping，不允许按库名分支。
                converted = self._convert_sparql_to_native(
                    sparql_query,
                    source_key,
                    engine,
                )
                return ConvertedTargetQuery(converted, converted)

            raise RuntimeError(f"不支持的数据库类型: {engine}")
        except Exception as exc:
            raise RuntimeError(f"{config.describe_database_source(source_key)} 转换失败: {exc}") from exc

    def relationship_source_records(self, source_key: str, native_query: str):
        """Read source rows for one registered edge in a compiler-generated Cypher BGP."""
        database = config.DATASET_CONFIG["databases"].get(source_key, {})
        if database.get("engine") != "Neo4j":
            return None
        schema = database.get("native_schema", {})
        identifier = r"[A-Za-z_]\w*"
        node = rf"\(({identifier}):({identifier})\)"
        edge_type = rf"({identifier}(?:\|{identifier})*)"
        edge = re.fullmatch(
            rf"MATCH {node}(?P<left><-|-)\[(?P<edge_var>{identifier})?:{edge_type}\](?P<right>->|-){node}"
            rf"(?:\nWHERE (?P<condition>[^\n]+))?\nRETURN (?:DISTINCT )?(?P<projection>[^\n]+)",
            native_query.strip(),
        )
        if not edge:
            return None
        left_var, left_label, left_arrow, edge_var, types, right_arrow, right_var, right_label, where, projection = edge.groups()
        if (left_arrow, right_arrow) == ("-", "->"):
            source, target = (left_var, left_label), (right_var, right_label)
        elif (left_arrow, right_arrow) == ("<-", "-"):
            source, target = (right_var, right_label), (left_var, left_label)
        else:
            return None
        # Only a registered record can widen the audit view of a direct edge.
        attributes = []
        for section, field in (("relationships", "evidence_properties"),
                               ("relationship_entities", "rdf_properties")):
            for spec in schema.get(section, []):
                if (spec.get("source_label") == source[1] and spec.get("target_label") == target[1]
                    and set(spec.get("types", [])) == set(types.split("|"))
                    and isinstance(spec.get(field), dict)):
                    attributes.append(spec[field])
        if not attributes or any(item != attributes[0] for item in attributes[1:]):
            return None
        attrs = attributes[0]
        if any(not re.fullmatch(identifier, key) or not re.fullmatch(identifier, value) for key, value in attrs.items()):
            raise ValueError("Graph evidence requires declared Neo4j property identifiers")
        rel = edge_var or "fqma_record"
        if edge_var in (source[0], target[0]):
            return None
        while rel in (source[0], target[0]):
            rel += "_"
        src_id = schema["labels"][source[1]]["identity"]
        dst_id = schema["labels"][target[1]]["identity"]
        if not re.fullmatch(identifier, src_id) or not re.fullmatch(identifier, dst_id):
            raise ValueError("Graph evidence requires declared endpoint identity properties")
        terms = {
            "source_identity": f"{source[0]}.{src_id}",
            "relationship_type": f"type({rel})",
            "target_identity": f"{target[0]}.{dst_id}",
        }
        if set(attrs) & terms.keys():
            raise ValueError("Graph evidence properties conflict with endpoint columns")
        terms.update({key: f"{rel}.{value}" for key, value in attrs.items()})
        aliases = {}
        for piece in projection.split(","):
            item = re.fullmatch(rf"\s*({identifier}\.{identifier}) AS ({identifier})\s*", piece)
            if not item:
                return None
            for key in ("source_identity", "target_identity"):
                if item[1] == terms[key]:
                    aliases[key] = item[2]
        query = f"MATCH ({source[0]}:{source[1]})-[{rel}:{types}]->({target[0]}:{target[1]})"
        if where:
            query += f"\nWHERE {where}"
        query += "\nRETURN " + ", ".join(f"{value} AS {key}" for key, value in terms.items())
        rows = self.execute_in_database(query, source_key)
        return {"columns": list(terms), "rows": rows, "query": query, "identity_bindings": aliases}

    def display_query_for_execution(
        self,
        execution_query: str,
        source_key: str,
        execution_adapter: str = "native",
    ) -> str:
        """返回本次实际执行链路对应的原生查询，供前端与审计展示。

        Ontop 的执行输入始终是 SPARQL；只有在上游占位符已被真实结果
        替换后，调用 reformulate 端点才能得到最终 SQL。因此这个方法不能
        放在早期的 convert_to_target_query 中。
        """
        query = str(execution_query or "").strip()
        if not query or execution_adapter != "ontop":
            return query

        ontop_query = re.sub(r'\bLOWER\s*\(', 'LCASE(', query, flags=re.IGNORECASE)
        client = OntopClient(
            config.get_ontop_endpoint(source_key),
            min(
                config.ONTOP_REFORMULATION_TIMEOUT_SECONDS,
                config.DB_QUERY_TIMEOUT_SECONDS,
            ),
        )
        try:
            sql = client.reformulate(ontop_query).strip()
            return sql or "(Ontop 未返回 SQL 改写)"
        except OntopClientError as exc:
            # 查询仍可继续从 SPARQL Endpoint 执行；展示接口不可用时
            # 不伪造一条“最终 SQL”，完整原因保留在后台日志中。
            print(f"Ontop({source_key}) SQL 改写展示失败: {exc}")
            return "(Ontop SQL 改写暂不可用)"

    def execute_in_database(
        self,
        converted_query: str,
        source_key: str,
        execution_adapter: str = "native",
        timeout_seconds: float | None = None,
    ) -> List:
        """在指定数据库中执行查询"""
        print(f"\n=== 执行数据库查询 (数据集: {config.CURRENT_DATASET}) ===")
        print(f"数据库: {config.describe_database_source(source_key)}")
        print(f"查询语句: {converted_query}")

        if not converted_query or converted_query.strip() == "":
            print("转换后的查询为空，无法执行")
            return []

        executor = None
        effective_timeout = (
            config.DB_QUERY_TIMEOUT_SECONDS
            if timeout_seconds is None
            else max(0.1, float(timeout_seconds))
        )
        try:
            connection = config.get_database_connection(source_key)
            engine = connection["engine"]
            if engine == "Neo4j":
                executor = Neo4jQueryExecutor(
                    connection['uri'], connection['user'], connection['password'],
                    connection['database'], effective_timeout,
                )
                result = executor.execute_query(converted_query)
                print(f"Neo4j 返回: {len(result)} 条；预览: {result[:5]}")
                return ExecutedRows(result, engine, converted_query)
            if execution_adapter == "ontop":
                # SPARQL 完整保留：语义约束由本体、Mapping 和提示词共同保证，
                # 执行器不针对某个数据集、实体或属性重写查询。
                # Ontop 不支持 LOWER() 但支持 LCASE()，执行前自动替换
                ontop_query = re.sub(r'\bLOWER\s*\(', 'LCASE(', converted_query, flags=re.IGNORECASE)
                ontop_url = config.get_ontop_endpoint(source_key)
                client = OntopClient(
                    ontop_url,
                    min(config.ONTOP_TIMEOUT_SECONDS, effective_timeout),
                )
                try:
                    response = client.execute_select(ontop_query)
                    result = response.rows
                    print(f"Ontop({source_key}) 返回: {len(result)} 条记录")
                    return ExecutedRows(result, engine, getattr(response, "native_sql", None), "reformulated")
                except OntopClientError as ontop_error:
                    # Ontop is an execution adapter, not the semantic source
                    # of truth.  If it is unavailable or times out, compile
                    # the unchanged SPARQL through the same configured R2RML
                    # and execute it natively.  This fallback is entirely
                    # source/engine driven and does not inspect the question,
                    # entities, result values, or benchmark answers.
                    print(
                        f"Ontop({source_key}) 不可用，使用同一 Mapping 的原生执行兜底: "
                        f"{ontop_error}"
                    )
                    converted_query = self._convert_sparql_to_native(
                        ontop_query,
                        source_key,
                        engine,
                    )

            if engine == "MySQL":
                executor = MySQLQueryExecutor(
                    connection['host'], connection['user'], connection['password'],
                    connection['database'], connection['port'],
                    effective_timeout,
                )
                result = executor.execute_query(converted_query)
                print(f"MySQL 返回: {len(result)} 条；预览: {result[:5]}")
                return ExecutedRows(result, engine, converted_query)

            if engine == "PostgreSQL":
                executor = PostgreQueryExecutor(
                    connection['host'], connection['user'], connection['password'],
                    connection['database'], connection['port'],
                    effective_timeout,
                )
                result = executor.execute_query(converted_query)
                print(f"PostgreSQL 返回: {len(result)} 条；预览: {result[:5]}")
                return ExecutedRows(result, engine, converted_query)

            raise RuntimeError(f"无法识别的数据库类型: {engine}")

        except Exception as e:
            print(f"执行数据库查询时出错: {e}")
            import traceback
            traceback.print_exc()
            raise RuntimeError(f"{config.describe_database_source(source_key)} 执行失败: {e}") from e
        finally:
            if executor is not None:
                try:
                    executor.close()
                except Exception:
                    pass

    def has_placeholder(self, query: str) -> bool:
        """判断查询是否包含占位符"""
        has_placeholder = bool(re.search(self.placeholder_pattern, query))
        print("\n=== 占位符检查 ===")
        print(f"查询语句: {query}")
        print(f"包含占位符: {has_placeholder}")
        if has_placeholder:
            placeholders = re.findall(self.placeholder_pattern, query)
            print(f"找到的占位符: {placeholders}")
        print("=== 检查完成 ===\n")
        return has_placeholder

    def extract_placeholders(self, query: str) -> List[Tuple[str, int]]:
        """提取查询中的所有占位符"""
        matches = re.finditer(self.placeholder_pattern, query)
        placeholders = []

        for match in matches:
            placeholder_text = match.group(0)
            subquery_num = int(match.group(1))
            placeholders.append((placeholder_text, subquery_num))

        print(f"提取到的占位符: {placeholders}")
        return placeholders

    def format_subquery_results(
        self,
        results: List[List[Any]],
        as_list_literal: bool = False,
        column_index: int = 0,
    ) -> str:
        """将指定投影列格式化为 SQL IN 子句 / Cypher 列表可用的格式。

        跨子查询传递的是 ``FILTER (?x IN (<<SUBQUERY_n>>))`` 中的 ``?x``，
        不是上游结果行的第一个单元格。调用方会根据上游 SELECT 投影选择
        对应列；默认第 0 列只保留给没有投影元数据的兼容调用。
        """
        print("\n=== 格式化子查询结果 ===")
        print(f"原始结果: {results}")
        print(f"选取列索引: {column_index}")

        values = []
        for result in results:
            if not result or column_index >= len(result):
                continue
            value = result[column_index]
            if isinstance(value, str) and value.strip() == "":
                continue
            values.append(value)
        print(f"提取的值: {values}")

        if not values:
            # Ontop 不接受 IN (NULL) 或 IN ([]) 这类 SQL 非法字面量；
            # 空结果用 IN ('') 替代，让 Ontop / 目标数据库安全地返回空集。
            result = "[]" if as_list_literal else "''"
            print(f"格式化后的结果: {result}")
            print("=== 格式化完成 ===\n")
            return result

        formatted_values = []
        for value in values:
            if isinstance(value, str):
                escaped_value = value.replace("'", "''")
                formatted_values.append(f"'{escaped_value}'")
            elif value is None:
                formatted_values.append('NULL')
            else:
                formatted_values.append(str(value))

        if as_list_literal:
            result = '[' + ', '.join(formatted_values) + ']'
        else:
            result = ', '.join(formatted_values)
        print(f"格式化后的结果: {result}")
        print("=== 格式化完成 ===\n")
        return result

    def _replace_placeholder_in_query(self, query: str, placeholder_text: str, replacement: str) -> str:
        cypher_membership = self._cypher_placeholder_membership_pattern(
            placeholder_text
        )
        if cypher_membership.search(query):
            list_replacement = replacement.strip()
            if not (
                list_replacement.startswith("[")
                and list_replacement.endswith("]")
            ):
                list_replacement = f"[{list_replacement}]"
            query = cypher_membership.sub(
                lambda _match: f"IN {list_replacement}", query
            )
            if placeholder_text not in query:
                return query

        if re.search(r"^\s*MATCH\b", query, re.IGNORECASE):
            in_pattern = re.compile(
                rf"\bIN\s*\(\s*{re.escape(placeholder_text)}\s*\)",
                re.IGNORECASE,
            )
            if in_pattern.search(query):
                return in_pattern.sub(f"IN {replacement}", query)
        return query.replace(placeholder_text, replacement)

    @staticmethod
    def _cypher_placeholder_membership_pattern(
        placeholder_text: str,
    ) -> re.Pattern:
        """Match native Cypher list membership and its projection metadata."""
        escaped = re.escape(placeholder_text)
        annotation = (
            r"(?:\s*/\*\s*fqma:projection\s*=\s*\??[A-Za-z_]\w*\s*\*/)?"
        )
        return re.compile(
            rf"\bIN\s*\[\s*{escaped}\s*\]{annotation}",
            re.IGNORECASE,
        )

    @staticmethod
    def _replace_empty_placeholder_in_query(query: str, placeholder_text: str) -> str:
        """Preserve query semantics when one upstream identity set is empty.

        A fabricated ``IN ('')`` is neither the relational empty set nor safe:
        it can match a real empty string and may force a virtual mapping scan.
        Replace the boolean membership expression itself.  This also preserves
        OPTIONAL/UNION/OR/NOT IN and aggregate semantics when the caller cannot
        short-circuit the complete query.
        """
        escaped = re.escape(placeholder_text)
        rewritten = SubQueryExecutor._cypher_placeholder_membership_pattern(
            placeholder_text
        ).sub("IN []", query)
        if re.search(r"^\s*MATCH\b", query, re.IGNORECASE):
            rewritten = re.sub(
                rf"\bIN\s*\(\s*{escaped}\s*\)",
                "IN []",
                rewritten,
                flags=re.IGNORECASE,
            )

        rewritten = re.sub(
            rf"\?[A-Za-z_]\w*\s+NOT\s+IN\s*\(\s*{escaped}\s*\)",
            "true",
            rewritten,
            flags=re.IGNORECASE,
        )
        rewritten = re.sub(
            rf"\?[A-Za-z_]\w*\s+IN\s*\(\s*{escaped}\s*\)",
            "false",
            rewritten,
            flags=re.IGNORECASE,
        )
        rewritten = re.sub(
            rf"(VALUES\s+\?[A-Za-z_]\w*\s*)\{{\s*{escaped}\s*\}}",
            r"\1{}",
            rewritten,
            flags=re.IGNORECASE,
        )
        # Native SQL conversion happens before placeholder substitution.  Its
        # left-hand side is a quoted/bare column rather than ``?variable``.
        # Preserve relational empty-set semantics without inventing a value.
        sql_identifier = (
            r"(?:(?:\"[^\"]+\"|`[^`]+`|[A-Za-z_]\w*)\s*\.\s*)?"
            r"(?:\"[^\"]+\"|`[^`]+`|[A-Za-z_]\w*)"
        )
        rewritten = re.sub(
            rf"{sql_identifier}\s+NOT\s+IN\s*\(\s*{escaped}\s*\)",
            "1=1",
            rewritten,
            flags=re.IGNORECASE,
        )
        rewritten = re.sub(
            rf"{sql_identifier}\s+IN\s*\(\s*{escaped}\s*\)",
            "1=0",
            rewritten,
            flags=re.IGNORECASE,
        )
        if placeholder_text in rewritten:
            raise ValueError(
                "空上游占位符不在受支持的 IN/NOT IN/VALUES 结构中；拒绝生成伪空字面量"
            )
        return rewritten

    @staticmethod
    def _placeholder_target_variable(query: str, placeholder_text: str) -> str | None:
        """读取 ``IN (<<SUBQUERY_n>>)`` 左侧的语义字段名。

        The placeholder may still be in SPARQL (``?name``), or it may already
        have passed through a native SQL/Cypher converter (``t.name`` or
        ``"t"."name"``).  In every form the final identifier is the declared
        projection name used by the upstream dependency contract.
        """
        escaped = re.escape(placeholder_text)
        annotation_match = re.search(
            rf"\bIN\s*\[\s*{escaped}\s*\]\s*/\*\s*"
            rf"fqma:projection\s*=\s*\??(?P<variable>[A-Za-z_]\w*)\s*\*/",
            query,
            re.IGNORECASE,
        )
        if annotation_match:
            return annotation_match.group("variable")

        membership_rhs = rf"(?:\(\s*{escaped}\s*\)|\[\s*{escaped}\s*\])"
        match = re.search(
            rf"\?([A-Za-z_][A-Za-z0-9_]*)\s+IN\s*{membership_rhs}",
            query,
            re.IGNORECASE,
        )
        if match:
            return match.group(1)

        identifier = (
            r"(?P<lhs>"
            r"(?:(?:\"[^\"]+\"|`[^`]+`|[A-Za-z_]\w*)\s*\.\s*)?"
            r"(?:\"[^\"]+\"|`[^`]+`|[A-Za-z_]\w*)"
            r")"
        )
        match = re.search(
            rf"{identifier}\s+IN\s*{membership_rhs}",
            query,
            re.IGNORECASE,
        )
        if not match:
            return None
        tokens = re.findall(
            r'\"([^\"]+)\"|`([^`]+)`|([A-Za-z_]\w*)',
            match.group("lhs"),
        )
        for token in reversed(tokens):
            value = next((part for part in token if part), "")
            if value:
                return value
        return None

    @classmethod
    def _placeholder_projection_index(
        cls,
        query: str,
        placeholder_text: str,
        projection_columns: List[str] | None,
        handoff_projection_column: str | None = None,
    ) -> int | None:
        """Map a dependency filter variable to its upstream SELECT column.

        Returning ``None`` means a multi-column result has no unambiguous
        shared variable.  The caller then fails closed instead of silently
        passing the first (often unrelated) column downstream.
        """
        if not projection_columns:
            return 0
        if handoff_projection_column:
            canonical_handoff = re.sub(
                r"[^a-z0-9]+",
                "",
                handoff_projection_column.lstrip("?").casefold(),
            )
            handoff_matches = [
                index
                for index, name in enumerate(projection_columns)
                if re.sub(
                    r"[^a-z0-9]+",
                    "",
                    name.lstrip("?").casefold(),
                )
                == canonical_handoff
            ]
            # Once the planner/generator supplies an OWL-key-grounded hand-off
            # column it is authoritative.  A missing/duplicate projection is a
            # broken contract, not permission to use a display column instead.
            return handoff_matches[0] if len(handoff_matches) == 1 else None
        target = cls._placeholder_target_variable(query, placeholder_text)
        if target:
            canonical_target = re.sub(
                r"[^a-z0-9]+",
                "",
                target.lstrip("?").casefold(),
            )
            matches = [
                index
                for index, name in enumerate(projection_columns)
                if re.sub(
                    r"[^a-z0-9]+",
                    "",
                    name.lstrip("?").casefold(),
                )
                == canonical_target
            ]
            if len(matches) == 1:
                return matches[0]
        return 0 if len(projection_columns) == 1 else None

    def _materialize_dependency_values(
        self, query, results_by_id, projections_by_id, handoffs_by_id
    ):
        """Seed OPTIONAL branches and preserve correlations between upstream columns."""
        masked = mask_sparql_comments_and_strings(query)
        where = re.search(r"\bWHERE\s*\{", masked, re.IGNORECASE)
        if not where:
            return query
        pattern = re.compile(
            r"\bFILTER\s*\(\s*\?(\w+)\s+IN\s*\(\s*<<SUBQUERY_(\d+)>>\s*\)\s*\)",
            re.IGNORECASE,
        )
        groups = {}
        for match in pattern.finditer(masked, where.end()):
            before = masked[where.end():match.start()]
            if before.count("{") == before.count("}"):
                groups.setdefault(int(match[2]), []).append(match)

        removals = []
        tables = []
        optional = re.search(r"\bOPTIONAL\s*\{", masked, re.IGNORECASE)
        for subquery_id, matches in groups.items():
            variables = list(dict.fromkeys(match[1] for match in matches))
            if len(variables) == 1 and not optional:
                continue
            columns = projections_by_id.get(subquery_id) or []
            if not columns:
                continue
            keys = [self._binding_name(col) for col in columns]
            identity = handoffs_by_id.get(subquery_id)
            handoff_indices = [i for i, key in enumerate(keys) if identity and key == self._binding_name(identity)]
            handoff_index = handoff_indices[0] if len(handoff_indices) == 1 else None
            indices = []
            for var in variables:
                exact = [i for i, key in enumerate(keys) if key == self._binding_name(var)]
                if len(variables) == 1 and handoff_index is not None:
                    indices.append(handoff_index)
                elif len(exact) == 1:
                    indices.append(exact[0])
                elif not exact and handoff_index is not None:
                    indices.append(handoff_index)
                elif not exact and len(variables) == len(columns) == 1:
                    indices.append(0)
                else:
                    break
            if len(indices) != len(variables) or len(indices) != len(set(indices)):
                raise ValueError(f"子查询 {subquery_id} 的关联列 {variables} 无法唯一匹配上游 SELECT {columns}")

            tuples = {}
            primary = handoff_index if handoff_index in indices else indices[0]
            for row in results_by_id.get(subquery_id, []):
                if len(row) <= max(indices):
                    raise ValueError(f"子查询 {subquery_id} 的结果宽度与 SELECT 投影不一致")
                if row[primary] is None or row[primary] == "":
                    continue
                terms = tuple(self._sparql_value(row[i]) if row[i] is not None else "UNDEF" for i in indices)
                tuples[terms] = None
            header = " ".join("?" + v for v in variables)
            body = " ".join("(" + " ".join(values) + ")" for values in tuples)
            tables.append(f"VALUES ({header}) {{ {body} }}" if tuples else "FILTER (1 = 0)")
            removals.extend((m.start(), m.end()) for m in matches)

        for start, end in sorted(removals, reverse=True):
            query = query[:start] + query[end:]
        if tables:
            query = query[:where.end()] + "\n" + "\n".join(tables) + "\n" + query[where.end():]
        return query

    @staticmethod
    def _binding_name(name):
        return re.sub(r"[^a-z0-9]+", "", str(name).lstrip("?").casefold())

    @staticmethod
    def _sparql_value(value):
        term = getattr(value, "rdf_term", None)
        if isinstance(term, BNode):
            raise ValueError("空白节点不能作为跨数据源绑定传递")
        if term is not None:
            return term.n3()
        if isinstance(value, str):
            escaped = value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
            return "'" + escaped + "'"
        return Literal(value).n3()

    def replace_placeholders(
        self,
        query: str,
        subquery_results: Dict[int, List[List[Any]]],
        subquery_projection_columns: Dict[int, List[str]] | None = None,
        subquery_handoff_projection_columns: Dict[int, str] | None = None,
    ) -> str:
        """替换查询中的所有占位符为实际的上游实体结果。

        ``subquery_projection_columns`` is derived from the actual generated
        upstream SELECT clauses.  When available,
        ``subquery_handoff_projection_columns`` is additionally proved from
        the planner's downstream OWL edge and the upstream class key.  It wins
        over variable-name coincidence and presentation order.
        """
        print("\n=== 开始替换占位符 ===")
        print(f"原始查询: {query}")
        print(f"子查询结果字典: {subquery_results}")

        if not self.has_placeholder(query):
            print("查询中没有占位符，直接返回原查询")
            return query

        is_sparql = bool(re.search(r"\bWHERE\s*\{", mask_sparql_comments_and_strings(query), re.I))
        result_query = (
            self._materialize_dependency_values(
                query, subquery_results, subquery_projection_columns or {}, subquery_handoff_projection_columns or {}
            ) if is_sparql else query
        )
        placeholders = self.extract_placeholders(mask_sparql_comments_and_strings(result_query) if is_sparql else result_query)

        for placeholder_text, subquery_num in placeholders:
            print(f"\n处理占位符: {placeholder_text} (子查询编号: {subquery_num})")

            if subquery_num in subquery_results:
                results = subquery_results[subquery_num] or []
                print(f"找到子查询 {subquery_num} 的结果: {results}")
            else:
                print(f"警告: 未找到子查询 {subquery_num} 的结果，按空结果处理")
                results = []

            projection_columns = (subquery_projection_columns or {}).get(subquery_num)
            column_index = self._placeholder_projection_index(
                result_query,
                placeholder_text,
                projection_columns,
                (subquery_handoff_projection_columns or {}).get(subquery_num),
            )
            if column_index is None:
                print(
                    "警告: 上游多列结果与当前占位符变量无法唯一对齐，"
                    "按空结果处理以避免错误传递第一列。"
                )
                results = []
                column_index = 0

            effective_values = [
                row[column_index]
                for row in results
                if row
                and column_index < len(row)
                and row[column_index] is not None
                and not (
                    isinstance(row[column_index], str)
                    and not row[column_index].strip()
                )
            ]
            if not effective_values:
                old_query = result_query
                result_query = self._replace_empty_placeholder_in_query(
                    result_query,
                    placeholder_text,
                )
                print("上游身份集合为空，已按空集布尔语义改写当前表达式")
                print(f"替换前: {old_query}")
                print(f"替换后: {result_query}")
                continue

            use_list_literal = bool(
                self._cypher_placeholder_membership_pattern(
                    placeholder_text
                ).search(result_query)
            )
            if is_sparql:
                formatted_results = ", ".join(self._sparql_value(value) for value in effective_values)
            else:
                formatted_results = self.format_subquery_results(
                    results, as_list_literal=use_list_literal, column_index=column_index,
                )
            print(f"格式化后的结果: {formatted_results}")

            old_query = result_query
            if is_sparql:
                offsets = [match.start() for match in re.finditer(re.escape(placeholder_text), mask_sparql_comments_and_strings(result_query))]
                for offset in reversed(offsets):
                    result_query = result_query[:offset] + formatted_results + result_query[offset + len(placeholder_text):]
            else:
                result_query = self._replace_placeholder_in_query(result_query, placeholder_text, formatted_results)
            print(f"替换前: {old_query}")
            print(f"替换后: {result_query}")

        print("=== 占位符替换完成 ===")
        print(f"最终查询: {result_query}")
        print("=== 替换结束 ===\n")
        return result_query
