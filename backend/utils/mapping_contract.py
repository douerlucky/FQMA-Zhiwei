"""R2RML 映射的通用结构检查与规范化选择。

MA4ROM 的候选结果来自数据库 Schema 与本体推断，候选结果可能因为
Schema 不完整、网络中断或模型输出波动而缺少一部分 TriplesMap。这个模块
只检查形式化资产：RDF/Turtle、R2RML 数据源、本体类和属性，以及映射的
语义签名；它不读取题目、答案或查询文本。

数据源清单中已经登记的映射可以作为该数据源的“规范契约”。候选映射和
契约的签名不一致时，调用方可采用契约内容完成确定性的规范化修复。没有
契约的自定义数据源仍然走普通候选校验，不会被本模块凭空生成内容。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
from typing import Iterable

from rdflib import BNode, Graph, Namespace, RDF
from rdflib.namespace import OWL, RDFS


R2RML = Namespace("http://www.w3.org/ns/r2rml#")
RDF_TYPE = str(RDF.type)


class MappingContractError(ValueError):
    """映射无法通过最低可执行契约时抛出。"""


@dataclass(frozen=True)
class MappingInspection:
    """一次映射检查的可序列化结果。"""

    triple_count: int
    map_count: int
    executable_map_count: int
    classes: tuple[str, ...]
    predicates: tuple[str, ...]
    resource_bases: tuple[str, ...]
    signature: tuple
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.errors and self.executable_map_count > 0

    def as_dict(self) -> dict:
        """供后台任务日志/接口返回的稳定摘要。"""
        result = asdict(self)
        # tuple 在 JSON 中会自动转为数组，但显式转换便于单元测试和调用方。
        for key in ("classes", "predicates", "resource_bases", "errors", "warnings"):
            result[key] = list(result[key])
        result["signature_size"] = len(self.signature)
        result.pop("signature", None)
        result["valid"] = self.valid
        return result


def triples_maps(graph: Graph) -> set:
    """兼容带/不带 ``a rr:TriplesMap`` 的历史 R2RML 文件。"""
    return set(graph.subjects(RDF.type, R2RML.TriplesMap)) | set(
        graph.subjects(R2RML.logicalTable, None)
    )


def _parse_turtle(content: str) -> Graph:
    graph = Graph()
    graph.parse(data=content, format="turtle")
    return graph


def _ontology_terms(path: str | Path | None) -> tuple[set[str], set[str]]:
    if not path:
        return set(), set()
    ontology_path = Path(path)
    graph = Graph()
    fmt = "turtle" if ontology_path.suffix.lower() == ".ttl" else "xml"
    graph.parse(ontology_path, format=fmt)

    classes = {str(item) for item in graph.subjects(RDF.type, OWL.Class)}
    properties = {
        str(item)
        for kind in (OWL.ObjectProperty, OWL.DatatypeProperty)
        for item in graph.subjects(RDF.type, kind)
    }
    # 一些轻量本体只在 domain/range 或 subclassOf 中声明命名类。
    for child, parent in graph.subject_objects(RDFS.subClassOf):
        if not isinstance(child, BNode):
            classes.add(str(child))
        if not isinstance(parent, BNode):
            classes.add(str(parent))
    for _, _, value in graph.triples((None, RDFS.domain, None)):
        if not isinstance(value, BNode):
            classes.add(str(value))
    for _, _, value in graph.triples((None, RDFS.range, None)):
        if not isinstance(value, BNode):
            classes.add(str(value))
    return classes, properties


def _normalize_sql(value: object) -> str:
    return " ".join(str(value).split()).strip().rstrip(";")


def _resource_base_from_templates(templates: Iterable[str]) -> str | None:
    """从模板前缀推导资源 URI 根，不依赖数据集名称。"""
    prefixes = [str(item).split("{", 1)[0] for item in templates if "{" in str(item)]
    if not prefixes:
        return None
    common = prefixes[0]
    for prefix in prefixes[1:]:
        length = 0
        for left, right in zip(common, prefix):
            if left != right:
                break
            length += 1
        common = common[:length]
        if not common:
            break
    # 资源根应停在 URL 的 / 或 #，避免把实体名称的一部分带入根。
    slash = max(common.rfind("/"), common.rfind("#"))
    if slash < 0:
        return None
    return common[: slash + 1]


def resource_base(content: str) -> str | None:
    """返回映射模板中最常见的资源 URI 根。"""
    graph = _parse_turtle(content)
    templates = [str(item) for item in graph.objects(None, R2RML.template)]
    return _resource_base_from_templates(templates)


def ontology_namespace(path: str | Path | None) -> str | None:
    """从本体中的命名类/属性推导默认资源 URI 根。"""
    if not path:
        return None
    ontology_path = Path(path)
    graph = Graph()
    graph.parse(
        ontology_path,
        format="turtle" if ontology_path.suffix.lower() == ".ttl" else "xml",
    )
    terms = []
    for kind in (OWL.Class, OWL.ObjectProperty, OWL.DatatypeProperty):
        terms.extend(str(item) for item in graph.subjects(RDF.type, kind))
    if not terms:
        return None
    prefixes = []
    for term in terms:
        if "#" in term:
            prefixes.append(term.rsplit("#", 1)[0] + "#")
        elif "/" in term:
            prefixes.append(term.rsplit("/", 1)[0] + "/")
    if not prefixes:
        return None
    # 以出现次数最多的命名空间为默认值；标准 RDF/OWL 词汇不会出现在
    # 命名类/属性集合中，因此不会把它们误当作业务根。
    return max(set(prefixes), key=lambda item: (prefixes.count(item), len(item)))


def _object_signature(graph: Graph, object_map) -> tuple:
    columns = tuple(sorted(str(item) for item in graph.objects(object_map, R2RML.column)))
    templates = tuple(sorted(str(item) for item in graph.objects(object_map, R2RML.template)))
    constants = tuple(sorted(str(item) for item in graph.objects(object_map, R2RML.constant)))
    parent_maps = tuple(sorted(str(item) for item in graph.objects(object_map, R2RML.parentTriplesMap)))
    joins = []
    for join in graph.objects(object_map, R2RML.joinCondition):
        child = tuple(sorted(str(item) for item in graph.objects(join, R2RML.child)))
        parent = tuple(sorted(str(item) for item in graph.objects(join, R2RML.parent)))
        joins.append((child, parent))
    datatypes = tuple(sorted(str(item) for item in graph.objects(object_map, R2RML.datatype)))
    term_types = tuple(sorted(str(item) for item in graph.objects(object_map, R2RML.termType)))
    return (columns, templates, constants, parent_maps, tuple(sorted(joins)), datatypes, term_types)


def _map_signature(graph: Graph, triples_map) -> tuple:
    logical = next(iter(graph.objects(triples_map, R2RML.logicalTable)), None)
    if logical is None:
        source = ("missing", "")
    else:
        tables = tuple(sorted(str(item) for item in graph.objects(logical, R2RML.tableName)))
        sql = tuple(sorted(_normalize_sql(item) for item in graph.objects(logical, R2RML.sqlQuery)))
        source = ("table", tables) if tables else ("sql", sql)

    subjects = []
    for subject_map in graph.objects(triples_map, R2RML.subjectMap):
        templates = tuple(sorted(str(item) for item in graph.objects(subject_map, R2RML.template)))
        classes = tuple(sorted(str(item) for item in graph.objects(subject_map, R2RML['class'])))
        subjects.append((templates, classes))

    predicates = []
    for pom in graph.objects(triples_map, R2RML.predicateObjectMap):
        predicate = tuple(sorted(str(item) for item in graph.objects(pom, R2RML.predicate)))
        objects = tuple(sorted(_object_signature(graph, item) for item in graph.objects(pom, R2RML.objectMap)))
        predicates.append((predicate, objects))

    return (source, tuple(sorted(subjects)), tuple(sorted(predicates)))


def inspect_mapping(content: str, ontology_path: str | Path | None = None) -> MappingInspection:
    """检查 Turtle/R2RML 的可执行结构和本体术语引用。"""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        graph = _parse_turtle(content)
    except Exception as exc:  # pragma: no cover - 具体解析异常由 rdflib 提供
        return MappingInspection(0, 0, 0, (), (), (), (), (f"Turtle 无法解析：{exc}",), ())

    classes, properties = _ontology_terms(ontology_path)
    maps = triples_maps(graph)
    executable = set()
    signatures = []
    referenced_classes: set[str] = set()
    referenced_predicates: set[str] = set()
    templates: list[str] = []

    for triples_map in sorted(maps, key=str):
        logical_tables = list(graph.objects(triples_map, R2RML.logicalTable))
        subject_maps = list(graph.objects(triples_map, R2RML.subjectMap))
        predicate_maps = list(graph.objects(triples_map, R2RML.predicateObjectMap))
        label = str(triples_map)
        if not logical_tables:
            errors.append(f"{label} 缺少 rr:logicalTable")
        elif not any(
            list(graph.objects(item, R2RML.tableName))
            or list(graph.objects(item, R2RML.sqlQuery))
            for item in logical_tables
        ):
            errors.append(f"{label} 的 rr:logicalTable 没有 rr:tableName 或 rr:sqlQuery")
        if not subject_maps:
            errors.append(f"{label} 缺少 rr:subjectMap")
        else:
            if not any(graph.value(item, R2RML.template) is not None for item in subject_maps):
                errors.append(f"{label} 的 rr:subjectMap 缺少 rr:template")
            for subject_map in subject_maps:
                templates.extend(str(item) for item in graph.objects(subject_map, R2RML.template))
                for rdf_class in graph.objects(subject_map, R2RML['class']):
                    value = str(rdf_class)
                    referenced_classes.add(value)
                    if classes and value not in classes:
                        errors.append(f"映射类未由当前本体声明：{value}")
        if not predicate_maps:
            errors.append(f"{label} 缺少 rr:predicateObjectMap")
        else:
            executable.add(triples_map)
            for pom in predicate_maps:
                predicates = list(graph.objects(pom, R2RML.predicate))
                if not predicates:
                    errors.append(f"{label} 的 predicateObjectMap 缺少 rr:predicate")
                for predicate in predicates:
                    value = str(predicate)
                    referenced_predicates.add(value)
                    if properties and value not in properties and value not in {RDF_TYPE}:
                        errors.append(f"映射谓词未由当前本体声明：{value}")
                object_maps = list(graph.objects(pom, R2RML.objectMap))
                if not object_maps and not list(graph.objects(pom, R2RML.object)):
                    errors.append(f"{label} 的 predicateObjectMap 缺少 rr:objectMap/rr:object")
                for object_map in object_maps:
                    templates.extend(str(item) for item in graph.objects(object_map, R2RML.template))
                    if not any(
                        list(graph.objects(object_map, predicate))
                        for predicate in (R2RML.column, R2RML.template, R2RML.constant, R2RML.parentTriplesMap)
                    ):
                        warnings.append(f"{label} 的 objectMap 没有直接值来源，需检查 joinCondition")
        signatures.append(_map_signature(graph, triples_map))

    bases = tuple(sorted({base for base in (_resource_base_from_templates(templates),) if base}))
    if not maps:
        errors.append("没有可识别的 rr:TriplesMap 或 rr:logicalTable")

    return MappingInspection(
        triple_count=len(graph),
        map_count=len(maps),
        executable_map_count=len(executable),
        classes=tuple(sorted(referenced_classes)),
        predicates=tuple(sorted(referenced_predicates)),
        resource_bases=bases,
        signature=tuple(sorted(signatures)),
        errors=tuple(dict.fromkeys(errors)),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def canonicalize_mapping(
    candidate_content: str,
    reference_content: str | None,
    ontology_path: str | Path | None = None,
) -> tuple[str, dict]:
    """选择候选或规范映射，并返回可审计的选择报告。

    只要候选与规范映射的形式化签名不一致，就采用规范内容。这样不会把
    某次模型输出的偶然缺图、错误 IRI 或错误 SQL 带入演示资产；没有规范
    内容时则严格要求候选自身通过检查。
    """
    candidate = inspect_mapping(candidate_content, ontology_path)
    reference = inspect_mapping(reference_content, ontology_path) if reference_content else None

    if reference is not None and not reference.valid:
        raise MappingContractError(
            "已登记规范映射本身未通过 R2RML/本体检查：" + "; ".join(reference.errors)
        )

    reasons: list[str] = []
    selected = "candidate"
    content = candidate_content
    if reference is not None:
        if not candidate.valid:
            reasons.extend(candidate.errors or ("候选映射没有可执行 TriplesMap",))
        elif candidate.signature != reference.signature:
            reasons.append("候选映射的 TriplesMap/字段/谓词/模板签名与规范契约不一致")
        if reasons:
            selected = "normalized_contract"
            content = reference_content
    elif not candidate.valid:
        raise MappingContractError("候选映射未通过检查：" + "; ".join(candidate.errors))

    report = {
        "selected": selected,
        "reasons": reasons,
        "candidate": candidate.as_dict(),
        "reference": reference.as_dict() if reference is not None else None,
        "candidate_sha256": hashlib.sha256(candidate_content.encode("utf-8")).hexdigest(),
        "selected_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "reference_sha256": (
            hashlib.sha256(reference_content.encode("utf-8")).hexdigest()
            if reference_content is not None
            else None
        ),
    }
    return content, report
