#!/usr/bin/env python3
"""Direct SPARQL -> Neo4j Cypher compiler.

RDFLib owns SPARQL 1.1 parsing and algebra construction.  This module only
compiles the resulting standard algebra against an explicit Neo4j property-
graph schema contract.  R2RML/TTL is reserved for relational sources and is
never read by the Neo4j runtime path.
"""
import json
import re
from decimal import Decimal
from typing import Dict, List

from rdflib import BNode, Literal, RDF, URIRef, Variable
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql.parser import parseQuery
from rdflib.plugins.sparql.parserutils import CompValue


class SparqlToCypherConverter:
    """Compile SPARQL through a declared Neo4j property-graph contract."""

    _CYPHER_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    _CYPHER_RELATION_UNION = re.compile(
        r"^[A-Za-z_][A-Za-z0-9_]*(?:\|[A-Za-z_][A-Za-z0-9_]*)*$"
    )
    _DEPENDENCY_PLACEHOLDER = re.compile(r"<<SUBQUERY_(\d+)>>")
    _MASKED_DEPENDENCY = re.compile(r"^__FQMA_SUBQUERY_(\d+)__$")
    # Distributing joins over UNION is exact for the supported basic graph
    # pattern subset, but an adversarial query could otherwise create an
    # exponential number of Cypher branches.
    _MAX_UNION_BRANCHES = 64

    def __init__(self, schema_contract: Dict):
        if not isinstance(schema_contract, dict):
            raise TypeError(
                "Neo4j conversion requires a native schema contract dictionary; "
                "R2RML/TTL paths are not accepted"
            )
        self.schema_contract = schema_contract

        # Core contract indexes.
        self.class_to_label = {}  # RDF类 -> Neo4j标签
        self.class_to_identifier_attribute = {}
        self.label_to_identifier_attribute = {}
        self.label_to_rdf_classes = {}
        self.property_to_attribute = {}  # 数据属性 -> 节点属性
        self.property_to_classes = {}  # 数据属性 -> 所属 RDF 类
        self.property_to_relation = {}  # 对象属性 -> 关系类型
        self.relation_directions = {}  # 关系方向信息
        self.relationship_class_mappings = {}  # RDF关联类 -> Neo4j关系及关系属性
        self.property_based_relations = {}
        # A relationship entity may be written either with an explicit RDF
        # type or only through one of its structural predicates. These indexes
        # keep the latter inference schema-driven and fail closed when a
        # predicate could describe more than one physical relationship entity.
        self.relationship_entity_predicate_roles = {
            "incoming": {},
            "source": {},
            "target": {},
        }

        self._load_native_schema()

    @classmethod
    def _require_identifier(cls, value: object, field: str) -> str:
        text = str(value or "").strip()
        if not cls._CYPHER_IDENTIFIER.fullmatch(text):
            raise ValueError(f"invalid Neo4j schema {field}: {text!r}")
        return text

    @classmethod
    def _require_relation_type(cls, value: object, field: str) -> str:
        text = str(value or "").strip()
        if not cls._CYPHER_RELATION_UNION.fullmatch(text):
            raise ValueError(f"invalid Neo4j schema {field}: {text!r}")
        return text

    def _load_native_schema(self) -> None:
        """Validate and index a physical Neo4j graph-schema contract.

        The contract is centred on physical labels, relationship types and
        property names. RDF terms are aliases used by the SPARQL compiler;
        they are not R2RML triples maps.
        """
        labels = self.schema_contract.get("labels")
        relationships = self.schema_contract.get("relationships", [])
        relationship_entities = self.schema_contract.get(
            "relationship_entities", []
        )
        if not isinstance(labels, dict) or not labels:
            raise ValueError("Neo4j native_schema.labels must be a non-empty object")
        if not isinstance(relationships, list):
            raise ValueError("Neo4j native_schema.relationships must be a list")
        if not isinstance(relationship_entities, list):
            raise ValueError(
                "Neo4j native_schema.relationship_entities must be a list"
            )

        def identifier_list(
            raw_values: object,
            field: str,
            *,
            required: bool = False,
        ) -> List[str]:
            if not isinstance(raw_values, list):
                raise ValueError(f"Neo4j native_schema.{field} must be a list")
            values = [
                self._require_identifier(value, field) for value in raw_values
            ]
            if required and not values:
                raise ValueError(
                    f"Neo4j native_schema.{field} must not be empty"
                )
            if len(values) != len(set(values)):
                raise ValueError(
                    f"Neo4j native_schema.{field} contains duplicates"
                )
            return values

        def physical_label(raw_value: object, field: str) -> str:
            label = self._require_identifier(raw_value, field)
            if label not in self.label_to_identifier_attribute:
                raise ValueError(
                    f"Neo4j native_schema.{field} references "
                    f"undeclared physical label {label!r}"
                )
            return label

        def relation_union(raw_values: object, field: str) -> str:
            types = identifier_list(raw_values, field, required=True)
            return self._require_relation_type("|".join(types), field)

        def register_relation_predicate(
            predicate: str,
            *,
            relation_type: str,
            source_label: str,
            target_label: str,
            direction: str,
            field: str,
        ) -> None:
            relation_info = {
                "source_label": source_label,
                "target_label": target_label,
                "relation": relation_type,
                "direction": direction,
            }
            existing_type = self.property_to_relation.get(predicate)
            existing_info = self.relation_directions.get(predicate)
            if (
                existing_type is not None
                and (
                    existing_type != relation_type
                    or existing_info != relation_info
                )
            ):
                raise ValueError(
                    f"Neo4j native_schema.{field} conflicts with another "
                    f"declaration for RDF predicate {predicate!r}"
                )
            self.property_to_relation[predicate] = relation_type
            self.relation_directions[predicate] = relation_info

        # Physical labels are primary. RDF classes and property aliases are
        # declared inside their physical label definitions.
        for raw_label, raw_spec in labels.items():
            label = self._require_identifier(raw_label, "labels")
            if not isinstance(raw_spec, dict):
                raise ValueError(
                    f"Neo4j native_schema.labels.{label} must be an object"
                )
            identity = self._require_identifier(
                raw_spec.get("identity"), f"labels.{label}.identity"
            )
            rdf_classes = identifier_list(
                raw_spec.get("rdf_classes"),
                f"labels.{label}.rdf_classes",
                required=True,
            )
            properties = raw_spec.get("properties", {})
            if not isinstance(properties, dict):
                raise ValueError(
                    f"Neo4j native_schema.labels.{label}.properties "
                    "must be an object"
                )

            self.label_to_identifier_attribute[label] = identity
            self.label_to_rdf_classes[label] = set(rdf_classes)
            for class_name in rdf_classes:
                existing_label = self.class_to_label.get(class_name)
                if existing_label and existing_label != label:
                    raise ValueError(
                        f"RDF class {class_name!r} maps to conflicting "
                        "physical labels"
                    )
                self.class_to_label[class_name] = label
                self.class_to_identifier_attribute[class_name] = identity

            for raw_property, raw_attribute in properties.items():
                property_name = self._require_identifier(
                    raw_property, f"labels.{label}.properties"
                )
                attribute = self._require_identifier(
                    raw_attribute, f"labels.{label}.properties.{property_name}"
                )
                existing_attribute = self.property_to_attribute.get(property_name)
                if (
                    existing_attribute is not None
                    and existing_attribute != attribute
                ):
                    raise ValueError(
                        f"RDF property {property_name!r} maps to conflicting "
                        "physical properties"
                    )
                self.property_to_attribute[property_name] = attribute
                self.property_to_classes.setdefault(property_name, set()).update(
                    rdf_classes
                )

        for index, raw_spec in enumerate(relationships):
            field = f"relationships[{index}]"
            if not isinstance(raw_spec, dict):
                raise ValueError(f"Neo4j native_schema.{field} must be an object")
            relation_type = relation_union(raw_spec.get("types"), f"{field}.types")
            source_label = physical_label(
                raw_spec.get("source_label"), f"{field}.source_label"
            )
            target_label = physical_label(
                raw_spec.get("target_label"), f"{field}.target_label"
            )
            predicates = identifier_list(
                raw_spec.get("rdf_predicates"),
                f"{field}.rdf_predicates",
                required=True,
            )
            direction = str(raw_spec.get("direction", "forward")).strip().lower()
            if direction not in {"forward", "backward"}:
                raise ValueError(
                    f"Neo4j native_schema.{field}.direction must be "
                    "forward or backward"
                )
            for predicate in predicates:
                register_relation_predicate(
                    predicate,
                    relation_type=relation_type,
                    source_label=source_label,
                    target_label=target_label,
                    direction=direction,
                    field=field,
                )

        for index, raw_spec in enumerate(relationship_entities):
            field = f"relationship_entities[{index}]"
            if not isinstance(raw_spec, dict):
                raise ValueError(f"Neo4j native_schema.{field} must be an object")
            relation_type = relation_union(raw_spec.get("types"), f"{field}.types")
            source_label = physical_label(
                raw_spec.get("source_label"), f"{field}.source_label"
            )
            target_label = physical_label(
                raw_spec.get("target_label"), f"{field}.target_label"
            )
            class_names: List[str] = []
            if raw_spec.get("rdf_class") is not None:
                class_names.append(self._require_identifier(
                    raw_spec.get("rdf_class"), f"{field}.rdf_class"
                ))
            if "rdf_classes" in raw_spec:
                class_names.extend(identifier_list(
                    raw_spec.get("rdf_classes"),
                    f"{field}.rdf_classes",
                    required=True,
                ))
            class_names = list(dict.fromkeys(class_names))
            if not class_names:
                raise ValueError(
                    f"Neo4j native_schema.{field} must declare rdf_class "
                    "or rdf_classes"
                )
            canonical_class = class_names[0]
            for class_name in class_names:
                if class_name in self.class_to_label:
                    raise ValueError(
                        f"RDF class {class_name!r} cannot be both a node and "
                        "a relationship entity"
                    )
                if class_name in self.relationship_class_mappings:
                    raise ValueError(
                        f"Neo4j native_schema declares relationship entity "
                        f"{class_name!r} more than once"
                    )

            raw_properties = raw_spec.get("rdf_properties", {})
            if not isinstance(raw_properties, dict):
                raise ValueError(
                    f"Neo4j native_schema.{field}.rdf_properties must be an object"
                )
            rel_attributes = {
                self._require_identifier(key, f"{field}.rdf_properties"): (
                    self._require_identifier(
                        value, f"{field}.rdf_properties.{key}"
                    )
                )
                for key, value in raw_properties.items()
            }
            incoming_predicates = set(
                identifier_list(
                    raw_spec.get("incoming_predicates", []),
                    f"{field}.incoming_predicates",
                )
            )
            source_predicates = set(
                identifier_list(
                    raw_spec.get("source_predicates", []),
                    f"{field}.source_predicates",
                )
            )
            target_predicates = set(
                identifier_list(
                    raw_spec.get("target_predicates", []),
                    f"{field}.target_predicates",
                )
            )

            # Incoming semantic predicates denote the same physical edge.
            for predicate in incoming_predicates:
                register_relation_predicate(
                    predicate,
                    relation_type=relation_type,
                    source_label=source_label,
                    target_label=target_label,
                    direction="forward",
                    field=field,
                )

            relationship_mapping = {
                "canonical_class": canonical_class,
                "source_label": source_label,
                "target_label": target_label,
                "relation": relation_type,
                "relationship_var": "relationship",
                "rel_attributes": rel_attributes,
                "node_attributes": {},
                "incoming_predicates": incoming_predicates,
                "association_to_source_predicates": source_predicates,
                "association_to_target_predicates": target_predicates,
            }
            for class_name in class_names:
                self.relationship_class_mappings[class_name] = relationship_mapping

            for role, predicates in (
                ("incoming", incoming_predicates),
                ("source", source_predicates),
                ("target", target_predicates),
            ):
                role_index = self.relationship_entity_predicate_roles[role]
                for predicate in predicates:
                    role_index.setdefault(predicate, set()).add(canonical_class)

        print("Neo4j native schema loaded:")
        print(
            f"  - {len(self.class_to_label)} RDF node classes: "
            f"{list(self.class_to_label.keys())}"
        )
        print(
            f"  - {len(self.property_to_attribute)} RDF property aliases: "
            f"{self.property_to_attribute}"
        )
        print(
            f"  - {len(self.property_to_relation)} RDF relation aliases: "
            f"{self.property_to_relation}"
        )

    def _identity_attribute_for_node(self, node_var: str, pattern: Dict) -> str:
        """Return the identifier field declared by the native graph schema."""
        label = pattern.get('nodes', {}).get(node_var, '')
        identifier = self.label_to_identifier_attribute.get(label)
        if not identifier:
            raise ValueError(f"Neo4j native_schema 未声明节点标签 {label!r} 的标识属性")
        return identifier

    def convert(self, sparql_query: str) -> str:
        """
        将SPARQL查询转换为Cypher

        Args:
            sparql_query: SPARQL查询字符串

        Returns:
            Cypher查询字符串
        """
        try:
            # Step 1: 解析SPARQL
            parsed = self._parse_sparql(sparql_query)

            # Step 2: 构建Cypher
            cypher = self._build_cypher(parsed)

            return cypher

        except Exception as e:
            raise RuntimeError(f"SPARQL 到 Neo4j Cypher 转换失败: {e}") from e

    @staticmethod
    def _rdf_local_name(term: URIRef) -> str:
        """Return the contract alias for an RDF IRI."""
        if term == RDF.type:
            return "rdf:type"
        text = str(term)
        for separator in ("#", "/", ":"):
            if separator in text:
                text = text.rsplit(separator, 1)[-1]
        if not text:
            raise ValueError(f"RDF IRI has no local name: {term}")
        return text

    @classmethod
    def _mask_dependency_placeholders(cls, query: str) -> str:
        """Turn workflow placeholders into legal SPARQL literals for RDFLib."""
        return cls._DEPENDENCY_PLACEHOLDER.sub(
            lambda match: f'"__FQMA_SUBQUERY_{match.group(1)}__"',
            query,
        )

    @staticmethod
    def _as_triple_term(term: object, *, position: str) -> Dict:
        if isinstance(term, Variable):
            return {"kind": "variable", "value": str(term)}
        if isinstance(term, Literal):
            return {"kind": "literal", "value": term}
        if isinstance(term, URIRef):
            return {"kind": "iri", "value": term}
        if isinstance(term, BNode):
            raise ValueError(
                f"Neo4j native compiler does not support blank {position} terms"
            )
        raise ValueError(f"Unsupported SPARQL {position} term: {term!r}")

    def _parse_sparql(self, query: str) -> Dict:
        """Parse SPARQL with RDFLib and collect the supported algebra subset."""
        masked_query = self._mask_dependency_placeholders(query)
        try:
            algebra = translateQuery(parseQuery(masked_query)).algebra
        except Exception as exc:
            raise ValueError(f"RDFLib rejected SPARQL syntax: {exc}") from exc

        state = {
            "select_vars": [],
            "is_distinct": False,
            "limit": None,
            "offset": None,
            "has_union": False,
        }

        def expression_variables(value: object) -> set[str]:
            """Collect variables used by a normalized RDFLib expression."""
            if isinstance(value, Variable):
                return {str(value)}
            if isinstance(value, CompValue):
                variables = set()
                for key, child in value.items():
                    if key != "_vars":
                        variables.update(expression_variables(child))
                return variables
            if isinstance(value, (list, tuple, set)):
                variables = set()
                for child in value:
                    variables.update(expression_variables(child))
                return variables
            if isinstance(value, dict):
                variables = set()
                for child in value.values():
                    variables.update(expression_variables(child))
                return variables
            return set()

        def branch_variables(branch: Dict) -> set[str]:
            variables = set()
            for triple in branch["triples"]:
                variables.add(triple["subject"])
                if triple.get("object_kind") == "variable":
                    variables.add(triple["object"])
            return variables

        def combine_branches(left: List[Dict], right: List[Dict]) -> List[Dict]:
            combined = [
                {
                    "triples": [*left_branch["triples"], *right_branch["triples"]],
                    "filters": [*left_branch["filters"], *right_branch["filters"]],
                }
                for left_branch in left
                for right_branch in right
            ]
            if len(combined) > self._MAX_UNION_BRANCHES:
                raise ValueError(
                    "Native Neo4j UNION expansion exceeds the safe branch limit "
                    f"of {self._MAX_UNION_BRANCHES}"
                )
            return combined

        def graph_branches(operator: object) -> List[Dict]:
            """Normalize the supported graph algebra to UNION-of-BGP branches.

            A Join of unions is distributed into a list of independent basic
            graph patterns.  Cypher can then execute those patterns in a CALL
            subquery joined with UNION ALL, which preserves SPARQL bag-union
            semantics until an optional outer DISTINCT is applied.
            """
            if not isinstance(operator, CompValue):
                raise ValueError(
                    f"Unexpected RDFLib algebra node: {operator!r}"
                )

            name = operator.name

            if name == "Filter":
                branches = graph_branches(operator["p"])
                filter_variables = expression_variables(operator["expr"])
                for branch in branches:
                    missing = filter_variables - branch_variables(branch)
                    if missing:
                        missing_text = ", ".join(f"?{name}" for name in sorted(missing))
                        raise ValueError(
                            "Native Neo4j UNION compilation does not support a "
                            "FILTER whose variables can be unbound at its algebra "
                            f"scope: {missing_text}"
                        )
                    branch["filters"].append(operator["expr"])
                return branches

            if name == "BGP":
                triples = []
                for subject, predicate, obj in operator.get("triples", []):
                    subject_term = self._as_triple_term(
                        subject, position="subject"
                    )
                    predicate_term = self._as_triple_term(
                        predicate, position="predicate"
                    )
                    object_term = self._as_triple_term(
                        obj, position="object"
                    )
                    if subject_term["kind"] != "variable":
                        raise ValueError(
                            "Native Neo4j compilation requires variable subjects"
                        )
                    if predicate_term["kind"] != "iri":
                        raise ValueError(
                            "Native Neo4j compilation requires fixed predicates"
                        )
                    triples.append({
                        "subject": subject_term["value"],
                        "predicate": self._rdf_local_name(
                            predicate_term["value"]
                        ),
                        "object": object_term["value"],
                        "object_kind": object_term["kind"],
                    })
                return [{"triples": triples, "filters": []}]

            if name == "Join":
                return combine_branches(
                    graph_branches(operator["p1"]),
                    graph_branches(operator["p2"]),
                )

            if name == "Sequence":
                branches = [{"triples": [], "filters": []}]
                for child in operator.get("p", []):
                    branches = combine_branches(branches, graph_branches(child))
                return branches

            if name == "Union":
                state["has_union"] = True
                branches = [
                    *graph_branches(operator["p1"]),
                    *graph_branches(operator["p2"]),
                ]
                if len(branches) > self._MAX_UNION_BRANCHES:
                    raise ValueError(
                        "Native Neo4j UNION expansion exceeds the safe branch "
                        f"limit of {self._MAX_UNION_BRANCHES}"
                    )
                return branches

            if name == "OrderBy":
                raise ValueError(
                    "ORDER BY is not yet supported by the native Neo4j compiler"
                )

            raise ValueError(
                f"Unsupported RDFLib SPARQL algebra operator: {name}"
            )

        def query_branches(operator: object) -> List[Dict]:
            """Read query-level modifiers, leaving graph operators to RDFLib."""
            if not isinstance(operator, CompValue):
                raise ValueError(
                    f"Unexpected RDFLib algebra node: {operator!r}"
                )

            name = operator.name
            if name == "SelectQuery":
                if operator.get("datasetClause"):
                    raise ValueError(
                        "FROM/FROM NAMED is not supported for native Neo4j"
                    )
                return query_branches(operator["p"])

            if name == "Project":
                if state["select_vars"]:
                    raise ValueError(
                        "Nested SELECT projection is not supported for native Neo4j"
                    )
                state["select_vars"] = [
                    str(value)
                    for value in operator.get("PV", [])
                    if isinstance(value, Variable)
                ]
                return query_branches(operator["p"])

            if name == "Distinct":
                state["is_distinct"] = True
                return query_branches(operator["p"])

            if name == "Reduced":
                # REDUCED permits, but does not require, duplicate elimination.
                return query_branches(operator["p"])

            if name == "Slice":
                start = operator.get("start")
                length = operator.get("length")
                state["offset"] = int(start) if start not in (None, 0) else None
                state["limit"] = int(length) if length is not None else None
                return query_branches(operator["p"])

            return graph_branches(operator)

        state["branches"] = query_branches(algebra)
        if not state["select_vars"]:
            raise ValueError(
                "Native Neo4j compilation requires explicit SELECT variables"
            )
        if len(state["branches"]) == 1:
            # Preserve the legacy private parse shape for diagnostics and
            # callers that inspect a non-UNION query before compilation.
            state["triples"] = state["branches"][0]["triples"]
            state["filters"] = state["branches"][0]["filters"]
        return state

    def _build_cypher(self, parsed: Dict) -> str:
        """构建Cypher查询"""
        branches = parsed.get("branches")
        if branches is None:
            # Compatibility for callers of this private method that still pass
            # the pre-UNION parsed shape.
            branches = [{
                "triples": parsed.get("triples", []),
                "filters": parsed.get("filters", []),
            }]

        if parsed.get("has_union"):
            return self._build_union_cypher(parsed, branches)

        if len(branches) != 1:
            raise ValueError(
                "Native Neo4j compiler produced multiple graph branches without "
                "a SPARQL UNION"
            )
        return self._build_single_branch_cypher(parsed, branches[0])

    def _build_single_branch_cypher(self, parsed: Dict, branch: Dict) -> str:
        """Build one BGP branch, optionally followed by query modifiers."""
        # 分析查询模式
        pattern = self._analyze_pattern(branch['triples'])

        # 构建MATCH子句
        match_clauses = self._build_match(pattern)

        # 关键修复：传入properties用于处理属性变量的过滤
        where_clauses = self._build_where(branch['filters'], pattern)

        # 构建RETURN子句
        return_clause = self._build_return(parsed['select_vars'], pattern)

        # 组装
        cypher_parts = []

        if match_clauses:
            cypher_parts.append('MATCH ' + ', '.join(match_clauses))

        if where_clauses:
            cypher_parts.append('WHERE ' + ' AND '.join(where_clauses))

        if return_clause:
            distinct = 'DISTINCT ' if parsed['is_distinct'] else ''
            cypher_parts.append(f'RETURN {distinct}{return_clause}')

        if parsed.get('offset'):
            cypher_parts.append(f'SKIP {parsed["offset"]}')

        if parsed['limit'] is not None:
            cypher_parts.append(f'LIMIT {parsed["limit"]}')

        return '\n'.join(cypher_parts)

    @staticmethod
    def _projection_is_bound(var: str, pattern: Dict) -> bool:
        """Whether a SPARQL projection has a physical value in this branch."""
        relationship_properties = pattern.get('relationship_properties', {})
        relationship_var_mapping = pattern.get('relationship_var_mapping', {})
        if var in relationship_properties:
            assoc_var, _ = relationship_properties[var]
            return assoc_var in relationship_var_mapping

        properties = pattern.get('properties', {})
        var_mapping = pattern.get('var_mapping', {})
        if var in properties:
            node_var, _ = properties[var]
            return node_var in var_mapping
        if var in var_mapping:
            return True
        if '_id' in var:
            return var.replace('_id', '') in var_mapping
        return False

    def _build_union_cypher(self, parsed: Dict, branches: List[Dict]) -> str:
        """Build a bag-preserving Cypher union with global SPARQL modifiers."""
        if len(branches) < 2:
            raise ValueError("SPARQL UNION must contain at least two branches")

        select_vars = parsed['select_vars']
        for var in select_vars:
            if not self._CYPHER_IDENTIFIER.fullmatch(var):
                raise ValueError(
                    f"SPARQL projection ?{var} is not a safe Cypher column name"
                )

        patterns = [
            self._analyze_pattern(branch['triples']) for branch in branches
        ]
        for var in select_vars:
            if not any(
                self._projection_is_bound(var, pattern) for pattern in patterns
            ):
                raise ValueError(
                    f"SELECT variable ?{var} is not bound by any UNION branch"
                )

        branch_queries = []
        for branch, pattern in zip(branches, patterns):
            parts = []
            match_clauses = self._build_match(pattern)
            if match_clauses:
                parts.append('MATCH ' + ', '.join(match_clauses))
            where_clauses = self._build_where(branch['filters'], pattern)
            if where_clauses:
                parts.append('WHERE ' + ' AND '.join(where_clauses))
            parts.append(
                'RETURN ' + self._build_return(
                    select_vars,
                    pattern,
                    allow_unbound=True,
                )
            )
            branch_queries.append('\n'.join(parts))

        # Neo4j 5's scoped subquery syntax makes the empty outer-variable
        # dependency explicit and avoids the deprecated unscoped CALL form.
        cypher_parts = ['CALL () {']
        for index, branch_query in enumerate(branch_queries):
            if index:
                cypher_parts.append('  UNION ALL')
            cypher_parts.extend(
                f'  {line}' for line in branch_query.splitlines()
            )
        cypher_parts.append('}')

        distinct = 'DISTINCT ' if parsed['is_distinct'] else ''
        outer_projection = ', '.join(
            f'{var} AS {var}' for var in select_vars
        )
        cypher_parts.append(f'RETURN {distinct}{outer_projection}')
        if parsed.get('offset'):
            cypher_parts.append(f'SKIP {parsed["offset"]}')
        if parsed['limit'] is not None:
            cypher_parts.append(f'LIMIT {parsed["limit"]}')
        return '\n'.join(cypher_parts)

    def _analyze_pattern(self, triples: List[Dict]) -> Dict:
        """
        分析三元组模式

        Returns:
            {
                'nodes': {var: label},
                'relationships': [(source_var, rel_type, target_var, pred_name)],
                'var_mapping': {sparql_var: cypher_var},
                'properties': {var: (node_var, property_name)},
                'literal_filters': [(node_var, attr_name, value)],
                'property_relations': {...}
            }
        """
        nodes = {}  # 变量 -> 标签
        relationships = []
        properties = {}  # 属性变量 -> (所属节点变量, 属性名)
        relationship_properties = {}  # 属性变量 -> (关系变量, 关系属性名)
        property_relations = {}
        literal_filters = []  # 存储字面值过滤条件
        relationship_literal_filters = []
        association_vars = {}  # RDF关联对象变量 -> 关联类名
        association_contexts = {}

        # 第一遍：识别节点类型
        for triple in triples:
            if self._is_type_predicate(triple['predicate']):
                var = triple['subject']
                if triple.get('object_kind') != 'iri':
                    raise ValueError(
                        "rdf:type object must be a fixed RDF class IRI"
                    )
                rdf_class = self._rdf_local_name(triple['object'])

                if rdf_class in self.relationship_class_mappings:
                    canonical_class = self.relationship_class_mappings[
                        rdf_class
                    ]["canonical_class"]
                    association_vars[var] = canonical_class
                    association_contexts.setdefault(var, {
                        'class': canonical_class,
                        'source_var': None,
                        'target_var': None,
                    })
                    continue

                if rdf_class in self.class_to_label:
                    label = self.class_to_label[rdf_class]
                    nodes[var] = label

        # Infer an omitted relationship-entity rdf:type only from a unique
        # structural role in the active native schema. Class aliases of the
        # same entity collapse to one canonical class; genuinely ambiguous
        # predicates remain uninferred and fail during normal binding checks.
        inferred_relationship_classes = {}
        for triple in triples:
            if self._is_type_predicate(triple['predicate']):
                continue
            pred_name = triple['predicate'].split(':')[-1]
            source_var = triple['subject']
            target = triple['object']
            if triple.get('object_kind') == 'variable':
                incoming_candidates = self.relationship_entity_predicate_roles[
                    "incoming"
                ].get(pred_name, set())
                if len(incoming_candidates) == 1:
                    inferred_relationship_classes.setdefault(target, set()).update(
                        incoming_candidates
                    )
                for role in ("source", "target"):
                    candidates = self.relationship_entity_predicate_roles[role].get(
                        pred_name, set()
                    )
                    if len(candidates) == 1:
                        inferred_relationship_classes.setdefault(
                            source_var, set()
                        ).update(candidates)

        for var, candidates in inferred_relationship_classes.items():
            if len(candidates) != 1:
                continue
            canonical_class = next(iter(candidates))
            explicit_class = association_vars.get(var)
            if explicit_class is not None and explicit_class != canonical_class:
                raise ValueError(
                    f"Relationship entity ?{var} has conflicting native-schema "
                    "class evidence"
                )
            if var in nodes:
                raise ValueError(
                    f"SPARQL variable ?{var} cannot be both a Neo4j node and "
                    "a relationship entity"
                )
            association_vars[var] = canonical_class
            association_contexts.setdefault(var, {
                'class': canonical_class,
                'source_var': None,
                'target_var': None,
            })

        # 第二遍：识别关系和数据属性
        for triple in triples:
            if self._is_type_predicate(triple['predicate']):
                continue

            pred_name = triple['predicate'].split(':')[-1]
            source_var = triple['subject']
            target = triple['object']

            # RDFLib has already classified the object term.
            is_variable = triple.get('object_kind') == 'variable'

            if source_var in association_vars:
                class_name = association_vars[source_var]
                rel_info = self.relationship_class_mappings[class_name]
                if pred_name in rel_info.get('rel_attributes', {}):
                    attr_name = rel_info['rel_attributes'][pred_name]
                    if is_variable:
                        relationship_properties[target] = (source_var, attr_name)
                    else:
                        relationship_literal_filters.append(
                            (source_var, attr_name, target)
                        )
                    continue
                if is_variable:
                    association_contexts.setdefault(source_var, {
                        'class': class_name,
                        'source_var': None,
                        'target_var': None,
                    })
                    if pred_name in rel_info.get(
                        'association_to_source_predicates', set()
                    ):
                        association_contexts[source_var]['source_var'] = target
                        nodes.setdefault(target, rel_info['source_label'])
                    elif pred_name in rel_info.get(
                        'association_to_target_predicates', set()
                    ):
                        association_contexts[source_var]['target_var'] = target
                        nodes.setdefault(target, rel_info['target_label'])
                    continue

            # 优先检查是否是数据属性
            if pred_name in self.property_to_attribute:
                attr_name = self.property_to_attribute[pred_name]
                owner_classes = self.property_to_classes.get(pred_name, set())
                if source_var not in nodes and len(owner_classes) == 1:
                    owner_class = next(iter(owner_classes))
                    nodes[source_var] = self.class_to_label[owner_class]

                if is_variable:
                    # target是变量，记录为属性绑定
                    properties[target] = (source_var, attr_name)
                else:
                    # target是字面值，记录为过滤条件
                    literal_filters.append((source_var, attr_name, target))
                continue

            # 检查是否是对象属性（关系）
            elif pred_name in self.property_to_relation:
                if not is_variable:
                    raise ValueError(
                        f"Object property {pred_name!r} requires a variable target"
                    )
                rel_type = self.property_to_relation[pred_name]

                if target in association_vars:
                    association_contexts.setdefault(target, {
                        'class': association_vars[target],
                        'source_var': None,
                        'target_var': None,
                    })
                    association_contexts[target]['source_var'] = source_var
                    rel_info = self.relationship_class_mappings[association_vars[target]]
                    nodes.setdefault(source_var, rel_info['source_label'])
                    continue

                if source_var in association_vars:
                    association_contexts.setdefault(source_var, {
                        'class': association_vars[source_var],
                        'source_var': None,
                        'target_var': None,
                    })
                    association_contexts[source_var]['target_var'] = target
                    rel_info = self.relationship_class_mappings[association_vars[source_var]]
                    nodes.setdefault(target, rel_info['target_label'])
                    continue

                relationships.append((source_var, rel_type, target, pred_name))

                # 如果目标节点类型未知，从关系方向推断
                if target not in nodes and pred_name in self.relation_directions:
                    rel_info = self.relation_directions[pred_name]
                    if rel_info.get('direction') == 'backward':
                        nodes[target] = rel_info['source_label']
                        if source_var not in nodes:
                            nodes[source_var] = rel_info['target_label']
                    else:
                        nodes[target] = rel_info['target_label']
                        if source_var not in nodes:
                            nodes[source_var] = rel_info['source_label']

            # 检查是否是属性式关系
            elif pred_name in self.property_based_relations:
                if not is_variable:
                    raise ValueError(
                        f"Property-backed relation {pred_name!r} requires "
                        "a variable target"
                    )
                rel_info = self.property_based_relations[pred_name]
                property_relations[pred_name] = {
                    'source_var': source_var,
                    'target_var': target,
                    'property_name': rel_info['property_name'],
                    'source_label': rel_info['source_label']
                }
                if source_var not in nodes:
                    nodes[source_var] = rel_info['source_label']

        relationship_edges = []
        for assoc_var, assoc_info in association_contexts.items():
            class_name = assoc_info['class']
            rel_info = self.relationship_class_mappings[class_name]
            source_var = assoc_info.get('source_var')
            target_var = assoc_info.get('target_var')
            if not source_var:
                continue
            if not target_var:
                target_var = f"{assoc_var}_target"
            nodes.setdefault(source_var, rel_info['source_label'])
            nodes.setdefault(target_var, rel_info['target_label'])
            relationship_edges.append({
                'assoc_var': assoc_var,
                'source_var': source_var,
                'target_var': target_var,
                'relation': rel_info['relation'],
            })

        # 生成简短的Cypher变量名
        var_mapping = {}
        used_names = set()

        for var in nodes.keys():
            short_name = var[0].lower()
            counter = 1
            while short_name in used_names:
                short_name = f"{var[0].lower()}{counter}"
                counter += 1
            var_mapping[var] = short_name
            used_names.add(short_name)

        relationship_var_mapping = {}
        for edge in relationship_edges:
            assoc_var = edge['assoc_var']
            short_name = 'r'
            counter = 1
            while short_name in used_names:
                short_name = f"r{counter}"
                counter += 1
            relationship_var_mapping[assoc_var] = short_name
            used_names.add(short_name)

        return {
            'nodes': nodes,
            'relationships': relationships,
            'relationship_edges': relationship_edges,
            'var_mapping': var_mapping,
            'relationship_var_mapping': relationship_var_mapping,
            'properties': properties,
            'relationship_properties': relationship_properties,
            'property_relations': property_relations,
            'literal_filters': literal_filters,
            'relationship_literal_filters': relationship_literal_filters
        }

    def _is_type_predicate(self, predicate: str) -> bool:
        """判断是否是类型谓词"""
        return predicate in {'a', 'rdf:type'}

    def _build_match(self, pattern: Dict) -> List[str]:
        """构建MATCH子句"""
        matches = []
        nodes = pattern['nodes']
        relationships = pattern['relationships']
        relationship_edges = pattern.get('relationship_edges', [])
        var_mapping = pattern['var_mapping']
        relationship_var_mapping = pattern.get('relationship_var_mapping', {})

        if relationships or relationship_edges:
            # 有关系的情况
            matched_nodes = set()

            for edge in relationship_edges:
                source_var = edge['source_var']
                target_var = edge['target_var']
                source_label = nodes.get(source_var, '')
                target_label = nodes.get(target_var, '')
                source_cypher = var_mapping.get(source_var, source_var[0])
                target_cypher = var_mapping.get(target_var, target_var[0])
                rel_cypher = relationship_var_mapping.get(edge['assoc_var'], 'r')
                rel_type = edge['relation']
                matches.append(
                    f"({source_cypher}:{source_label})-[{rel_cypher}:{rel_type}]->"
                    f"({target_cypher}:{target_label})"
                )
                matched_nodes.add(source_var)
                matched_nodes.add(target_var)

            for source_var, rel_type, target_var, pred_name in relationships:
                source_label = nodes.get(source_var, '')
                target_label = nodes.get(target_var, '')

                source_cypher = var_mapping.get(source_var, source_var[0])
                target_cypher = var_mapping.get(target_var, target_var[0])

                # 获取关系方向
                direction = 'forward'
                if pred_name in self.relation_directions:
                    rel_info = self.relation_directions[pred_name]
                    if rel_info.get('direction') == 'backward':
                        direction = 'backward'

                if direction == 'backward':
                    match_pattern = f"({source_cypher}:{source_label})<-[:{rel_type}]-({target_cypher}:{target_label})"
                else:
                    match_pattern = f"({source_cypher}:{source_label})-[:{rel_type}]->({target_cypher}:{target_label})"

                matches.append(match_pattern)
                matched_nodes.add(source_var)
                matched_nodes.add(target_var)

            # 添加未被关系覆盖的节点
            for var, label in nodes.items():
                if var not in matched_nodes:
                    cypher_var = var_mapping.get(var, var[0])
                    matches.append(f"({cypher_var}:{label})")
        else:
            # 只有节点，没有关系
            for var, label in nodes.items():
                cypher_var = var_mapping.get(var, var[0])
                matches.append(f"({cypher_var}:{label})")

        return matches

    def _build_where(self, filters: List[CompValue], pattern: Dict) -> List[str]:
        """
       构建WHERE条件，正确处理属性变量过滤
        """
        conditions = []
        var_mapping = pattern['var_mapping']
        relationship_var_mapping = pattern.get('relationship_var_mapping', {})
        properties = pattern.get('properties', {})  # 属性变量映射
        relationship_properties = pattern.get('relationship_properties', {})
        property_relations = pattern.get('property_relations', {})
        literal_filters = pattern.get('literal_filters', [])
        relationship_literal_filters = pattern.get('relationship_literal_filters', [])

        # 1. 首先处理字面值过滤条件（三元组中直接指定的字面值）
        for node_var, attr_name, literal_value in literal_filters:
            if node_var in var_mapping:
                cypher_var = var_mapping[node_var]
                conditions.append(
                    f"{cypher_var}.{attr_name} = "
                    f"{self._cypher_literal(literal_value)}"
                )

        for assoc_var, attr_name, literal_value in relationship_literal_filters:
            if assoc_var in relationship_var_mapping:
                rel_var = relationship_var_mapping[assoc_var]
                conditions.append(
                    f"{rel_var}.{attr_name} = "
                    f"{self._cypher_literal(literal_value)}"
                )

        # 2. Compile RDFLib algebra expressions; raw SPARQL text is never
        # reparsed here.
        for filter_expr in filters:
            condition = self._convert_filter_expression(
                filter_expr,
                var_mapping,
                properties,
                property_relations,
                relationship_properties,
                relationship_var_mapping,
                pattern.get('nodes', {}),
            )
            if condition:
                conditions.append(condition)

        return conditions

    @staticmethod
    def _cypher_literal(value: object) -> str:
        """Render an RDF term as a safe Cypher literal."""
        if isinstance(value, Literal):
            python_value = value.toPython()
            if isinstance(python_value, bool):
                return "true" if python_value else "false"
            if isinstance(python_value, Decimal):
                return format(python_value, "f")
            if isinstance(python_value, (int, float)):
                return repr(python_value)
            return json.dumps(str(value), ensure_ascii=False)
        if isinstance(value, URIRef):
            return json.dumps(str(value), ensure_ascii=False)
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, (int, float)):
            return repr(value)
        return json.dumps(str(value), ensure_ascii=False)

    def _resolve_filter_variable(
        self,
        var: str,
        var_mapping: Dict,
        properties: Dict,
        property_relations: Dict,
        relationship_properties: Dict,
        relationship_var_mapping: Dict,
        node_labels: Dict[str, str],
    ) -> str:
        if var in relationship_properties:
            assoc_var, attr_name = relationship_properties[var]
            if assoc_var in relationship_var_mapping:
                return (
                    f"{relationship_var_mapping[assoc_var]}.{attr_name}"
                )

        if var in properties:
            node_var, attr_name = properties[var]
            if node_var in var_mapping:
                return f"{var_mapping[node_var]}.{attr_name}"

        for relation_info in property_relations.values():
            if relation_info["target_var"] == var:
                source_var = relation_info["source_var"]
                if source_var in var_mapping:
                    return (
                        f"{var_mapping[source_var]}."
                        f"{relation_info['property_name']}"
                    )

        if var in var_mapping:
            identity = self._identity_attribute_for_node(
                var, {"nodes": node_labels}
            )
            return f"{var_mapping[var]}.{identity}"

        raise ValueError(f"FILTER variable ?{var} is not graph-bound")

    def _convert_scalar_expression(
        self,
        expression: object,
        var_mapping: Dict,
        properties: Dict,
        property_relations: Dict,
        relationship_properties: Dict,
        relationship_var_mapping: Dict,
        node_labels: Dict[str, str],
    ) -> str:
        """Compile the safe scalar subset used inside SPARQL FILTERs.

        RDFLib represents nested calls such as ``LCASE(STR(?label))`` as a
        tree of ``CompValue`` nodes.  Treating the outer function argument as
        if it had to be a bare ``Variable`` made otherwise valid, read-only
        identity probes fail before they reached Neo4j.  Compile this small
        standards-defined whitelist recursively; unknown functions still fail
        closed instead of being copied into Cypher.
        """
        if isinstance(expression, Variable):
            return self._resolve_filter_variable(
                str(expression),
                var_mapping,
                properties,
                property_relations,
                relationship_properties,
                relationship_var_mapping,
                node_labels,
            )
        if isinstance(expression, (Literal, URIRef)):
            return self._cypher_literal(expression)
        if not isinstance(expression, CompValue):
            raise ValueError(
                f"Unsupported SPARQL scalar expression: {expression!r}"
            )

        function_map = {
            "Builtin_STR": "toString",
            "Builtin_LCASE": "toLower",
            "Builtin_UCASE": "toUpper",
        }
        cypher_function = function_map.get(expression.name)
        if cypher_function is None:
            raise ValueError(
                f"Unsupported RDFLib scalar operator: {expression.name}"
            )
        argument = expression.get("arg")
        if argument is None:
            raise ValueError(
                f"SPARQL scalar operator {expression.name} requires one argument"
            )
        converted = self._convert_scalar_expression(
            argument,
            var_mapping,
            properties,
            property_relations,
            relationship_properties,
            relationship_var_mapping,
            node_labels,
        )
        return f"{cypher_function}({converted})"

    def _convert_algebra_filter(
        self,
        expression: CompValue,
        var_mapping: Dict,
        properties: Dict,
        property_relations: Dict,
        relationship_properties: Dict,
        relationship_var_mapping: Dict,
        node_labels: Dict[str, str],
    ) -> str:
        """Compile a normalized RDFLib SPARQL expression to Cypher."""
        name = expression.name

        if name in {"ConditionalAndExpression", "ConditionalOrExpression"}:
            operands = [expression["expr"], *expression.get("other", [])]
            converted = [
                self._convert_algebra_filter(
                    operand,
                    var_mapping,
                    properties,
                    property_relations,
                    relationship_properties,
                    relationship_var_mapping,
                    node_labels,
                )
                for operand in operands
            ]
            joiner = " AND " if name == "ConditionalAndExpression" else " OR "
            return "(" + joiner.join(converted) + ")"

        if name == "UnaryNot":
            inner = expression.get("expr")
            if not isinstance(inner, CompValue):
                raise ValueError("Unsupported SPARQL unary NOT operand")
            converted = self._convert_algebra_filter(
                inner,
                var_mapping,
                properties,
                property_relations,
                relationship_properties,
                relationship_var_mapping,
                node_labels,
            )
            return f"NOT ({converted})"

        if name == "Builtin_CONTAINS":
            haystack = expression.get("arg1")
            needle = expression.get("arg2")
            if not isinstance(needle, (Literal, URIRef)):
                raise ValueError(
                    "CONTAINS requires a graph-bound scalar expression "
                    "and a constant"
                )
            left = self._convert_scalar_expression(
                haystack,
                var_mapping,
                properties,
                property_relations,
                relationship_properties,
                relationship_var_mapping,
                node_labels,
            )
            return f"{left} CONTAINS {self._cypher_literal(needle)}"

        if name != "RelationalExpression":
            raise ValueError(
                f"Unsupported RDFLib FILTER operator: {name}"
            )

        left_expression = expression.get("expr")
        left = self._convert_scalar_expression(
            left_expression,
            var_mapping,
            properties,
            property_relations,
            relationship_properties,
            relationship_var_mapping,
            node_labels,
        )
        var_name = (
            str(left_expression)
            if isinstance(left_expression, Variable)
            else ""
        )
        operator = str(expression.get("op") or "=").upper()
        other = expression.get("other")

        if operator in {"IN", "NOT IN"}:
            values = list(other or [])
            if len(values) == 1 and isinstance(values[0], Literal):
                placeholder = self._MASKED_DEPENDENCY.fullmatch(
                    str(values[0])
                )
                if placeholder:
                    if not var_name:
                        raise ValueError(
                            "Native Neo4j dependency placeholders require "
                            "a bare SPARQL variable on the left"
                        )
                    membership = self._render_dependency_membership(
                        left, var_name, placeholder.group(1)
                    )
                    return (
                        f"NOT ({membership})"
                        if operator == "NOT IN"
                        else membership
                    )
            if not all(isinstance(value, (Literal, URIRef)) for value in values):
                raise ValueError(
                    "Native Neo4j IN only supports constant value lists"
                )
            rendered = ", ".join(
                self._cypher_literal(value) for value in values
            )
            membership = f"{left} IN [{rendered}]"
            return (
                f"NOT ({membership})" if operator == "NOT IN" else membership
            )

        operator_map = {"!=": "<>", "<>": "<>"}
        cypher_operator = operator_map.get(operator, operator)
        if cypher_operator not in {"=", "<>", "<", ">", "<=", ">="}:
            raise ValueError(
                f"Unsupported SPARQL relational operator: {operator}"
            )

        if isinstance(other, (Variable, Literal, URIRef, CompValue)):
            right = self._convert_scalar_expression(
                other,
                var_mapping,
                properties,
                property_relations,
                relationship_properties,
                relationship_var_mapping,
                node_labels,
            )
        else:
            raise ValueError(
                f"Unsupported SPARQL FILTER right operand: {other!r}"
            )
        return f"{left} {cypher_operator} {right}"

    def _convert_filter_expression(
        self,
        filter_expr: object,
        var_mapping: Dict,
        properties: Dict,
        property_relations: Dict,
        relationship_properties: Dict | None = None,
        relationship_var_mapping: Dict | None = None,
        node_labels: Dict[str, str] | None = None,
    ) -> str:
        """Compile an RDFLib SPARQL algebra FILTER into native Cypher."""
        if not isinstance(filter_expr, CompValue):
            raise ValueError(
                "FILTER must be supplied by the RDFLib SPARQL algebra frontend"
            )
        return self._convert_algebra_filter(
            filter_expr,
            var_mapping,
            properties,
            property_relations,
            relationship_properties or {},
            relationship_var_mapping or {},
            node_labels or {},
        )

    @staticmethod
    def _render_dependency_membership(
        cypher_expression: str,
        sparql_variable: str,
        subquery_num: str,
    ) -> str:
        """Preserve a dependency's semantic projection through conversion.

        A native graph schema may bind a SPARQL variable such as
        ``?entity_code`` to a differently named physical property such as
        ``n.raw_key``. Placeholder resolution happens after native conversion,
        so an internal Cypher comment carries the original variable until
        values are materialised. It contains structural metadata only, never a
        data value.
        """
        return (
            f"{cypher_expression} IN [<<SUBQUERY_{subquery_num}>>] "
            f"/* fqma:projection={sparql_variable} */"
        )

    def _build_return(
        self,
        select_vars: List[str],
        pattern: Dict,
        *,
        allow_unbound: bool = False,
    ) -> str:
        """构建RETURN子句"""
        return_items = []
        var_mapping = pattern['var_mapping']
        properties = pattern['properties']
        relationship_properties = pattern.get('relationship_properties', {})
        relationship_var_mapping = pattern.get('relationship_var_mapping', {})

        for var in select_vars:
            # 首先检查是否是数据属性变量
            if var in relationship_properties:
                assoc_var, attr_name = relationship_properties[var]
                if assoc_var in relationship_var_mapping:
                    rel_var = relationship_var_mapping[assoc_var]
                    return_items.append(f'{rel_var}.{attr_name} AS {var}')
                else:
                    raise ValueError(
                        f"SELECT variable ?{var} refers to an unbound relationship"
                    )

            elif var in properties:
                node_var, attr_name = properties[var]
                if node_var in var_mapping:
                    cypher_var = var_mapping[node_var]
                    return_items.append(f'{cypher_var}.{attr_name} AS {var}')
                else:
                    raise ValueError(
                        f"SELECT variable ?{var} refers to an unbound node ?{node_var}"
                    )

            # 如果变量对应一个节点本身，返回原生图模式声明的真实标识字段；例如
            # ``?microbiota`` 对应 ``m.name``，不能擅自假设 ``m.ID`` 存在。
            elif var in var_mapping:
                cypher_var = var_mapping[var]
                identity = self._identity_attribute_for_node(var, pattern)
                return_items.append(f'{cypher_var}.{identity} AS {var}')

            # 处理 xxx_id 格式的变量
            elif '_id' in var:
                base_var = var.replace('_id', '')
                if base_var in var_mapping:
                    cypher_var = var_mapping[base_var]
                    identity = self._identity_attribute_for_node(base_var, pattern)
                    return_items.append(f'{cypher_var}.{identity} AS {var}')
                else:
                    raise ValueError(
                        f"SELECT variable ?{var} is not bound by the mapped graph pattern"
                    )

            # Cypher rejects a bare SELECT name that was never introduced by
            # MATCH/WHERE. Fail during conversion so the workflow can try the
            # next compatible source rather than execute invalid Cypher.
            else:
                if allow_unbound:
                    # SPARQL UNION permits a projected variable to be unbound in
                    # one branch. NULL preserves that solution mapping while
                    # keeping every Cypher UNION branch's columns identical.
                    return_items.append(f'NULL AS {var}')
                else:
                    raise ValueError(
                        f"SELECT variable ?{var} is not bound by the mapped graph pattern"
                    )

        return ', '.join(return_items) if return_items else '*'

    def print_mapping_summary(self):
        """打印 Neo4j 原生图模式摘要（保留旧方法名以兼容调用方）。"""
        print("\n" + "=" * 70)
        print("Neo4j 原生图模式摘要")
        print("=" * 70)

        print("\n【RDF类 -> Neo4j标签】")
        for cls, label in sorted(self.class_to_label.items()):
            print(f"  {cls:30} → {label}")

        print("\n【RDF数据属性 -> Neo4j属性】")
        for prop, attr in sorted(self.property_to_attribute.items()):
            print(f"  {prop:30} → {attr}")

        print("\n【RDF谓词 -> Neo4j关系】")
        for prop, rel in sorted(self.property_to_relation.items()):
            if prop in self.relation_directions:
                info = self.relation_directions[prop]
                print(f"  {prop:30} → ({info['source_label']})-[:{rel}]->({info['target_label']})")
            else:
                print(f"  {prop:30} → {rel}")

        if self.property_based_relations:
            print("\n【属性式关系 (存储为节点属性)】")
            for prop, info in sorted(self.property_based_relations.items()):
                print(f"  {prop:30} → {info['source_label']}.{info['property_name']}")

        print("=" * 70 + "\n")


def main():
    raise SystemExit(
        "Instantiate SparqlToCypherConverter with dataset native_schema; "
        "Neo4j R2RML/TTL inputs are intentionally unsupported."
    )


if __name__ == "__main__":
    main()
