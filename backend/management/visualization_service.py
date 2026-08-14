"""把 RDF 本体与 R2RML Mapping 转成前端图形组件需要的数据。

这里刻意把“解析文件”的逻辑从 Flask 路由中抽出来：
路由只负责鉴权和返回 JSON；本文件只负责理解 RDF / R2RML。
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from rdflib import Graph, Namespace, RDF, RDFS, OWL, URIRef


RR = Namespace("http://www.w3.org/ns/r2rml#")
XSD_NAMESPACE = "http://www.w3.org/2001/XMLSchema#"

# 只调整管理端图示名称，不改动 TTL 中的真实 IRI。项目现有查询与
# Mapping 仍使用 ``MicrobiotaName``；答辩图中按领域概念显示为
# ``Microbiota``，而 ``microbiota_name`` 作为它的数据属性展示。
ONTOLOGY_DISPLAY_ALIASES = {
    "MicrobiotaName": "Microbiota",
}


def _label(term) -> str:
    """把 IRI 压缩成适合节点显示的短名称。"""
    text = str(term)
    if "#" in text:
        return text.rsplit("#", 1)[1]
    return text.rstrip("/").rsplit("/", 1)[-1]


def _labels(graph: Graph, term) -> dict:
    """优先用 rdfs:label；没有标签时用 IRI 最后一段。"""
    label = next((str(item) for item in graph.objects(term, RDFS.label)), _label(term))
    return {"undefined": label, "IRI-based": _label(term)}


def _mapping_label(value) -> str:
    """把 Mapping 中的完整 IRI / 模板压缩成图节点可读的短标签。"""
    text = str(value)
    if "://" in text:
        text = _label(text)
    return text if len(text) <= 34 else f"{text[:31]}…"


def _ontology_display_label(term) -> str:
    """返回管理端映射图使用的本体术语。"""
    label = _label(term)
    return ONTOLOGY_DISPLAY_ALIASES.get(label, label)


def _template_columns(template) -> list[str]:
    """提取 R2RML IRI 模板中真正参与映射的源字段。"""
    if template is None:
        return []
    return list(dict.fromkeys(re.findall(r"\{([^{}]+)\}", str(template))))


def _sql_source_tables(sql_query: str) -> list[str]:
    """从 SQL 的 FROM / JOIN 中提取被读取的数据表名，仅用于图谱说明。

    这不是 SQL 解析器：它不参与执行，也不会据此改写查询；目的只是把
    ``rr:sqlQuery`` 在图上会显示为具体的逻辑表规则，而不是笼统合并成
    一个“SQL 查询”节点。
    """
    # 覆盖常见的 ``schema.table``、``"schema"."table"`` 与反引号写法。
    pattern = r"\b(?:FROM|JOIN)\s+((?:[`\"]?\w+[`\"]?\s*\.\s*)*[`\"]?\w+[`\"]?)"
    sources: list[str] = []
    for raw_name in re.findall(pattern, sql_query, flags=re.IGNORECASE):
        name = re.sub(r"\s+", "", raw_name).replace("`", "").replace('"', "")
        if name and name not in sources:
            sources.append(name)
    return sources


def ontology_to_vowl(path: Path, name: str) -> dict:
    """将 RDF/XML 或 Turtle 本体转换成 WebVOWL 能直接加载的 JSON。

    OWL2VOWL 的完整转换器很大，而本项目只需要展示本体中的类、属性、
    domain、range 与继承关系；因此在后端生成这一份兼容的精简 VOWL JSON。
    """
    graph = Graph()
    graph.parse(path, format="turtle" if path.suffix.lower() == ".ttl" else "xml")

    classes = set(graph.subjects(RDF.type, OWL.Class)) | set(graph.subjects(RDF.type, RDFS.Class))
    object_properties = set(graph.subjects(RDF.type, OWL.ObjectProperty))
    datatype_properties = set(graph.subjects(RDF.type, OWL.DatatypeProperty))

    # 有些手写本体不会声明 owl:ObjectProperty，但有 domain/range 也应能看见。
    for property_iri in set(graph.subjects(RDFS.domain, None)) | set(graph.subjects(RDFS.range, None)):
        if property_iri not in object_properties and property_iri not in datatype_properties:
            ranges = set(graph.objects(property_iri, RDFS.range))
            (datatype_properties if any(str(item).startswith(XSD_NAMESPACE) for item in ranges) else object_properties).add(property_iri)

    # 把属性端点和父类也补入，避免边指向一个不存在的节点。
    for class_iri in list(classes):
        classes.update(item for item in graph.objects(class_iri, RDFS.subClassOf) if isinstance(item, URIRef))
    for property_iri in object_properties | datatype_properties:
        classes.update(item for item in graph.objects(property_iri, RDFS.domain) if isinstance(item, URIRef))
        classes.update(
            item
            for item in graph.objects(property_iri, RDFS.range)
            if isinstance(item, URIRef) and not str(item).startswith(XSD_NAMESPACE)
        )

    # WebVOWL 使用力导向布局。完全没有继承、domain 或 range 关系的类
    # 会被随机放到主图之外，形成看似“漂浮的 Class”。这里只在可视化
    # JSON 中省略这些零关系度类，原始 OWL 及其中的类定义不做任何修改。
    connected_classes = set()
    for child, parent in graph.subject_objects(RDFS.subClassOf):
        if isinstance(child, URIRef) and isinstance(parent, URIRef):
            connected_classes.update((child, parent))
    for property_iri in object_properties | datatype_properties:
        connected_classes.update(
            item for item in graph.objects(property_iri, RDFS.domain) if isinstance(item, URIRef)
        )
        connected_classes.update(
            item
            for item in graph.objects(property_iri, RDFS.range)
            if isinstance(item, URIRef) and not str(item).startswith(XSD_NAMESPACE)
        )

    isolated_class_count = 0
    if connected_classes:
        isolated_class_count = len(classes - connected_classes)
        classes.intersection_update(connected_classes)

    class_ids = {iri: str(index) for index, iri in enumerate(sorted(classes, key=str), start=1)}
    literal_id = str(len(class_ids) + 1)
    property_ids = {
        iri: str(index)
        for index, iri in enumerate(sorted(object_properties | datatype_properties, key=str), start=1)
    }

    vowl_classes = [{"id": identifier, "type": "owl:Class"} for identifier in class_ids.values()]
    class_attributes = [
        {
            "id": identifier,
            "iri": str(iri),
            "baseIri": str(iri).rsplit("#", 1)[0] if "#" in str(iri) else str(iri).rsplit("/", 1)[0],
            "label": _labels(graph, iri),
            "comment": {"undefined": str(next(iter(graph.objects(iri, RDFS.comment)), ""))},
        }
        for iri, identifier in class_ids.items()
    ]

    properties = []
    property_attributes = []
    for property_iri, identifier in property_ids.items():
        is_datatype = property_iri in datatype_properties
        domains = [item for item in graph.objects(property_iri, RDFS.domain) if item in class_ids]
        ranges = [item for item in graph.objects(property_iri, RDFS.range) if item in class_ids]
        properties.append({"id": identifier, "type": "owl:datatypeProperty" if is_datatype else "owl:objectProperty"})
        attribute = {
            "id": identifier,
            "iri": str(property_iri),
            "baseIri": str(property_iri).rsplit("#", 1)[0] if "#" in str(property_iri) else str(property_iri).rsplit("/", 1)[0],
            "label": _labels(graph, property_iri),
            "comment": {"undefined": str(next(iter(graph.objects(property_iri, RDFS.comment)), ""))},
            "attributes": ["datatype" if is_datatype else "object"],
        }
        if domains:
            attribute["domain"] = class_ids[domains[0]]
        if is_datatype:
            attribute["range"] = literal_id
        elif ranges:
            attribute["range"] = class_ids[ranges[0]]
        property_attributes.append(attribute)

    # rdfs:subClassOf 也作为一条 VOWL 属性，WebVOWL 会画出继承箭头。
    for child, parent in graph.subject_objects(RDFS.subClassOf):
        if child not in class_ids or parent not in class_ids:
            continue
        identifier = str(len(properties) + 1)
        properties.append({"id": identifier, "type": "rdfs:subClassOf"})
        property_attributes.append({"id": identifier, "domain": class_ids[child], "range": class_ids[parent]})

    return {
        "_comment": "Generated by FQMA WebVOWL adapter",
        "header": {
            "languages": ["undefined"],
            "baseIris": sorted({str(iri).rsplit("#", 1)[0] for iri in class_ids}),
            "iri": str(next(iter(graph.subjects(RDF.type, OWL.Ontology)), "urn:fqma:ontology")),
            "title": {"undefined": name},
            "description": {"undefined": "FQMA ontology visualization"},
        },
        "namespace": [],
        "metrics": {
            "classCount": len(class_ids),
            "omittedIsolatedClassCount": isolated_class_count,
            "datatypeCount": 1,
            "objectPropertyCount": len(object_properties),
            "datatypePropertyCount": len(datatype_properties),
            "propertyCount": len(properties),
            "nodeCount": len(class_ids) + 1,
        },
        "class": vowl_classes,
        "classAttribute": class_attributes,
        "datatype": [{"id": literal_id, "type": "rdfs:Literal"}],
        "datatypeAttribute": [{"id": literal_id, "iri": str(RDFS.Literal), "label": {"undefined": "Literal", "IRI-based": "Literal"}}],
        "property": properties,
        "propertyAttribute": property_attributes,
    }


def mapping_to_cytoscape(
    path: Path,
    mapping_name: str,
    ontology_name: str,
    database_name: str,
    engine: str = "",
) -> dict:
    """解析 R2RML，返回“数据层 → 映射层 → 本体层”图示数据。

    ``rules`` 是新的分层图数据契约：一个 TriplesMap 对应一个可独立
    讲解的映射块，块内每一条 Class / DP / OP 映射都保留真实源字段与
    目标本体术语。``nodes`` / ``edges`` 仍保留，供旧客户端兼容使用。
    """
    graph = Graph()
    graph.parse(path, format="turtle")
    nodes, edges, used_ids, used_edge_keys = [], [], set(), set()
    rules = []

    def add_node(node_id: str, label: str, kind: str, detail: str = ""):
        if node_id in used_ids:
            return
        used_ids.add(node_id)
        nodes.append({"data": {"id": node_id, "label": label, "kind": kind, "detail": detail}})

    def add_edge(source: str, target: str, label: str, kind: str = "", detail: str = ""):
        key = (source, target, label, kind)
        if key in used_edge_keys:
            return
        used_edge_keys.add(key)
        edges.append({"data": {"id": f"edge-{len(edges)}", "source": source, "target": target, "label": label, "kind": kind, "detail": detail}})

    # R2RML 允许省略 ``rdf:type rr:TriplesMap``；项目现有文件正是以
    # ``rr:logicalTable`` 作为 TriplesMap 的识别标志，因此两种写法都兼容。
    triples_maps = sorted({
        *graph.subjects(RDF.type, RR.TriplesMap),
        *graph.subjects(RR.logicalTable, None),
    }, key=str)
    if not triples_maps:
        return {
            "nodes": nodes,
            "edges": edges,
            "rules": rules,
            "summary": "该映射文件中还没有 rr:TriplesMap 规则。",
        }

    def class_info(class_iri) -> dict:
        return {
            "name": _ontology_display_label(class_iri),
            "raw_name": _label(class_iri),
            "iri": str(class_iri),
        }

    def class_node(class_iri) -> str:
        class_id = f"class-{class_iri}"
        info = class_info(class_iri)
        detail = info["iri"]
        if info["name"] != info["raw_name"]:
            detail += f"\n图示名称：{info['name']}"
        add_node(class_id, info["name"], "ontology-class", detail)
        return class_id

    # 预扫描：主体 IRI 模板前缀 → 本体类。OP 映射的对象是 IRI 模板（如
    # feed_efficiency_{name}），靠前缀匹配找回它指向的本体类，才能把对象属性
    # 画成「类 → 类」，而不是一根指向假字段的线。
    template_class = {}
    for tm in triples_maps:
        sm = next(iter(graph.objects(tm, RR.subjectMap)), None)
        cls = next(iter(graph.objects(sm, RR["class"])), None) if sm else None
        tpl = next(iter(graph.objects(sm, RR.template)), None) if sm else None
        if cls is not None and tpl:
            template_class[str(tpl).split("{", 1)[0]] = cls

    def resolve_object_class(template: str) -> tuple[str, dict]:
        prefix = template.split("{", 1)[0]
        best = None
        for known_prefix, cls in template_class.items():
            if prefix.startswith(known_prefix) and (best is None or len(known_prefix) > len(best[0])):
                best = (known_prefix, cls)
        if best:
            return class_node(best[1]), class_info(best[1])
        # 目标类不在本文件：用模板前缀尾部做占位类节点，保持图连通。
        tail = prefix.rstrip("_/#").rsplit("/", 1)[-1].rsplit("#", 1)[-1] or prefix
        external_id = f"class-ext-{prefix}"
        external_name = ONTOLOGY_DISPLAY_ALIASES.get(
            tail[:1].upper() + tail[1:],
            tail[:1].upper() + tail[1:],
        )
        add_node(external_id, external_name, "ontology-class", f"外部类（本映射未定义）：{prefix}")
        return external_id, {
            "name": external_name,
            "raw_name": tail[:1].upper() + tail[1:],
            "iri": prefix,
        }

    table_nodes = {}
    class_map_count = 0
    dp_count = 0
    op_count = 0

    for index, triples_map in enumerate(triples_maps, start=1):
        map_id = f"map-{index}"
        map_name = _label(triples_map)
        subject_map = next(iter(graph.objects(triples_map, RR.subjectMap)), None)
        subject_class = next(iter(graph.objects(subject_map, RR["class"])), None) if subject_map else None
        subject_template = next(iter(graph.objects(subject_map, RR.template)), None) if subject_map else None
        subject_columns = _template_columns(subject_template)

        logical_table = next(iter(graph.objects(triples_map, RR.logicalTable)), None)
        table_name = str(next(iter(graph.objects(logical_table, RR.tableName)), "")) if logical_table else ""
        sql_query = str(next(iter(graph.objects(logical_table, RR.sqlQuery)), "")) if logical_table else ""
        logical_query = sql_query
        source_tables = _sql_source_tables(logical_query) if logical_query else []
        if table_name:
            source_kind = "table"
            source_name = table_name
            source_detail = f"{database_name} · 真实数据表"
        elif logical_query:
            source_kind = "logical-query"
            source_name = f"SQL 逻辑表 · {_mapping_label(map_name)}"
            source_text = " + ".join(source_tables[:2]) or "自定义查询"
            if len(source_tables) > 2:
                source_text += f" 等 {len(source_tables)} 表"
            source_detail = f"读取：{source_text}\n\n{logical_query}"
        else:
            source_kind = "missing"
            source_name = "未声明逻辑表"
            source_detail = "该 TriplesMap 缺少 rr:tableName 或 rr:sqlQuery"

        # 谓词-对象映射按 DP / OP 分流：rr:column 是数据属性（列）；
        # IRI 模板或 parentTriplesMap 是对象属性（指向另一个类的实例）。
        dp_fields, op_targets = [], []
        for pom in graph.objects(triples_map, RR.predicateObjectMap):
            predicate = next(iter(graph.objects(pom, RR.predicate)), None)
            predicate_label = _label(predicate) if predicate else "字段映射"
            object_map = next(iter(graph.objects(pom, RR.objectMap)), None)
            column = next(iter(graph.objects(object_map, RR.column)), None)
            template = next(iter(graph.objects(object_map, RR.template)), None)
            term_type = next(iter(graph.objects(object_map, RR.termType)), None)
            parent_map = next(iter(graph.objects(object_map, RR.parentTriplesMap)), None)
            if parent_map is not None:
                parent_subject = next(iter(graph.objects(parent_map, RR.subjectMap)), None)
                parent_class = next(iter(graph.objects(parent_subject, RR["class"])), None) if parent_subject else None
                if parent_class is not None:
                    join_columns = []
                    for join_condition in graph.objects(object_map, RR.joinCondition):
                        child_column = next(iter(graph.objects(join_condition, RR.child)), None)
                        if child_column is not None:
                            join_columns.append(str(child_column))
                    op_targets.append({
                        "predicate_label": predicate_label,
                        "predicate_iri": str(predicate or ""),
                        "target_id": class_node(parent_class),
                        "target_class": class_info(parent_class),
                        "source_columns": list(dict.fromkeys(join_columns)),
                        "implementation": "",
                    })
            elif template is not None and str(term_type) != str(RR.Literal):
                target_id, target_class = resolve_object_class(str(template))
                op_targets.append({
                    "predicate_label": predicate_label,
                    "predicate_iri": str(predicate or ""),
                    "target_id": target_id,
                    "target_class": target_class,
                    "source_columns": _template_columns(template),
                    "implementation": logical_query,
                })
            elif column is not None or template is not None:
                source_columns = [str(column)] if column is not None else _template_columns(template)
                dp_fields.append({
                    "predicate_label": predicate_label,
                    "predicate_iri": str(predicate or ""),
                    "source_label": _mapping_label(column or template),
                    "source_columns": source_columns,
                })

        # Class 映射 + DP 映射：类 → 表 → 列。
        if dp_fields or not op_targets:
            if table_name:
                # 普通 rr:tableName 指向真实表：多个 TriplesMap 共用同一表时应合并。
                table_key = f"table-{table_name}"
                if table_key not in table_nodes:
                    table_nodes[table_key] = table_key
                    add_node(table_key, table_name, "table", f"{database_name} · 真实数据表")
            elif logical_query:
                # 每条 rr:sqlQuery 都可能不同，不能合并成一个笼统节点。
                table_key = f"query-{map_id}"
                add_node(
                    table_key,
                    # 节点标题优先显示规则名，同一张表上的多个查询也能一眼分辨。
                    f"SQL 逻辑表\n{_mapping_label(map_name)}",
                    "logical-query",
                    source_detail,
                )
            else:
                # 缺少 logicalTable 内容时也保留一个节点，让管理员在图上能定位坏规则。
                table_key = f"missing-table-{map_id}"
                add_node(table_key, "未声明逻辑表", "table", "该 TriplesMap 缺少 rr:tableName 或 rr:sqlQuery")
            if subject_class is not None:
                add_edge(class_node(subject_class), table_key, map_name, "class-map")
            else:
                # 缺 rr:class 的坏规则退回旧样式，保证管理员能在图上发现它。
                add_node(map_id, map_name, "triples-map", "R2RML TriplesMap（缺 rr:class）")
                add_edge(map_id, table_key, "对应表", "class-map")
            for dp_field in dp_fields:
                predicate_label = dp_field["predicate_label"]
                field_label = dp_field["source_label"]
                field_id = f"field-{table_key}-{field_label}"
                add_node(field_id, field_label, "column", "数据库字段")
                add_edge(table_key, field_id, predicate_label, "dp")

        # OP 映射：类 → 类（虚线）。
        if subject_class is not None:
            class_map_count += 1
            for op_target in op_targets:
                predicate_label = op_target["predicate_label"]
                target_id = op_target["target_id"]
                impl_query = op_target["implementation"]
                detail = f"由 {map_name} 实现" + (f"\n\n{impl_query}" if impl_query else "")
                add_edge(class_node(subject_class), target_id, predicate_label, "op", detail)
                op_count += 1

        dp_count += len(dp_fields)

        # 新图示契约：每一条物理字段映射都是独立项，前端会将其画成
        # “数据字段 → 智能化映射 → 本体术语”的一根完整连线。
        ontology_class = class_info(subject_class) if subject_class is not None else {
            "name": "未声明本体类",
            "raw_name": "",
            "iri": "",
        }
        mapping_items = []
        if subject_class is not None:
            mapping_items.append({
                "id": f"{map_id}-class",
                "kind": "class",
                "source_columns": subject_columns,
                "source_label": " + ".join(subject_columns) or "整行记录",
                "target_term": ontology_class["name"],
                "target_class": ontology_class["name"],
                "target_iri": ontology_class["iri"],
                "label": f"{(' + '.join(subject_columns) or '整行记录')} → {ontology_class['name']}",
            })
        for item_index, dp_field in enumerate(dp_fields, start=1):
            mapping_items.append({
                "id": f"{map_id}-dp-{item_index}",
                "kind": "dp",
                "source_columns": dp_field["source_columns"],
                "source_label": dp_field["source_label"],
                "target_term": dp_field["predicate_label"],
                "target_class": ontology_class["name"],
                "target_iri": dp_field["predicate_iri"],
                "label": f"{dp_field['source_label']} → {dp_field['predicate_label']}",
            })
        for item_index, op_target in enumerate(op_targets, start=1):
            source_label = " + ".join(op_target["source_columns"]) or "关系字段"
            mapping_items.append({
                "id": f"{map_id}-op-{item_index}",
                "kind": "op",
                "source_columns": op_target["source_columns"],
                "source_label": source_label,
                "target_term": op_target["predicate_label"],
                "target_class": op_target["target_class"]["name"],
                "source_class": ontology_class["name"],
                "target_iri": op_target["predicate_iri"],
                "label": f"{source_label} → {op_target['predicate_label']}",
            })

        all_source_columns = []
        for item in mapping_items:
            all_source_columns.extend(item["source_columns"])
        rules.append({
            "id": map_id,
            "name": map_name,
            "ontology": {
                "name": ontology_name,
                "class": ontology_class,
            },
            "source": {
                "database": database_name,
                "engine": engine,
                "kind": source_kind,
                "name": source_name,
                "tables": source_tables or ([table_name] if table_name else []),
                "columns": list(dict.fromkeys(all_source_columns)),
                "detail": source_detail,
            },
            "items": mapping_items,
        })

    summary = (
        f"已解析 {len(triples_maps)} 条语义映射规则，包含 "
        f"{class_map_count} 条类映射、{dp_count} 条数据属性映射和 {op_count} 条对象属性映射。"
    )
    return {
        "nodes": nodes,
        "edges": edges,
        "rules": rules,
        "summary": summary,
        "direction": "data-to-ontology",
    }
