"""Project requested abundance evidence from one mapped physical observation."""

from __future__ import annotations
import re
from rdflib import Literal, RDF, Variable, URIRef
from rdflib.plugins.sparql import prepareQuery

from fqma_engine.sparql_lexical import mask_sparql_comments_and_strings
from fqma_engine.Tools.HostScopedAnnotation import NS

FIELDS = ("host_type", "alteration_type", "result_index", "evidence_reference")
ALIASES = {k: k for k in FIELDS}
ALIASES.update(
    evidence_score="evidence_reference",
    drug_microbiota_index="result_index",
    food_microbiota_index="result_index",
)
TYPES = {k: k + "AbundanceObservation" for k in ("Food", "Drug", "Disorder")}


def _wants_record(question, step):
    if not re.search(r"丰度|abundance", question + " " + step, re.I) or re.search(
        r"(?:仅|只)(?:显示|返回|列出|要)[^，,。？?]{0,12}(?:数量|菌名|名称)(?:[，,。？?]|$)", step
    ):
        return False
    # Metadata requested for the later expression study belongs to its own step.
    passages = re.split(r"[。；;！？?\n]", question) + re.split(r"[。；;！？?\n]", step)
    for text in passages:
        if not re.search(r"丰度|abundance", text, re.I):
            continue
        if (
            re.search(r"宿主|物种|host|species", text, re.I)
            and re.search(r"文献|证据编号|PMID|reference", text, re.I)
            and not re.search(
                r"(?:不需要|不要|无需|不列出|不用)[^，,。]{0,16}(?:宿主|物种|文献|证据)", text
            )
        ):
            return True
    return False


def _shape(node):
    """Keep mandatory triples separate from OPTIONAL. Reject scoped constraints."""
    if node.name == "BGP":
        return [(t, False) for t in node["triples"]]
    if node.name not in {"Join", "LeftJoin"}:
        return None
    if node.name == "LeftJoin" and (
        node["expr"].name != "TrueFilter"
        or node["p2"].name != "BGP"
        or len(node["p2"]["triples"]) != 1
    ):
        return None
    left, right = (_shape(node[k]) for k in ("p1", "p2"))
    if left is None or right is None:
        return None
    return left + [(triple, nullable or node.name == "LeftJoin") for triple, nullable in right]


def _filters(query):
    mask = mask_sparql_comments_and_strings(query)
    expressions = []
    for match in re.finditer(r"\bFILTER\s*(\()", mask, re.I):
        depth = 0
        for i in range(match.start(1), len(mask)):
            depth += (mask[i] == "(") - (mask[i] == ")")
            if depth == 0:
                expressions.append(
                    (
                        query[match.start() : i + 1],
                        set(re.findall(r"\?(\w+)", mask[match.start() : i + 1])),
                    )
                )
                break
        else:
            return None
    if len(expressions) != len(re.findall(r"\bFILTER\b", mask, re.I)):
        return None
    return expressions


def _term(short):
    return URIRef(NS + short)


def compile_abundance_observation(query, question, step, mapping_groups):
    if not _wants_record(question, step):
        return None
    mask = mask_sparql_comments_and_strings(query)
    if re.search(
        r"\b(?:LIMIT|GROUP|ORDER|OFFSET|BIND|VALUES|EXISTS|GRAPH|SERVICE|UNION|MINUS|FROM|HAVING)\b",
        mask,
        re.I,
    ):
        return None
    try:
        tree = prepareQuery(query).algebra
    except Exception:
        return None
    if tree.name != "SelectQuery" or tree["datasetClause"]:
        return None
    projected = tree["PV"]
    n = tree["p"]
    while n.name in {"Distinct", "Reduced", "Project", "Filter"}:
        n = n["p"]
    patterns = _shape(n)
    if not patterns:
        return None
    filters = _filters(query)
    if filters is None:
        return None
    edges = []
    for (s, p, o), optional in patterns:
        for kind in TYPES:
            for verb, qualifier in (
                ("increases", "increase"),
                ("decreases", "decrease"),
                ("changes", ""),
            ):
                if p == _term(verb + "_microbiota_abundance_by_" + kind.lower()):
                    if optional or not isinstance(s, Variable) or not isinstance(o, Variable):
                        return None
                    edges.append((s, p, o, kind, qualifier))
    # Newer plans may already use the individual observation and its identity.
    row_types = [
        (s, k)
        for (s, p, o), opt in patterns
        for k, cls in TYPES.items()
        if not opt and p == RDF.type and o == _term(cls)
    ]
    if not edges and len(row_types) == 1:
        owner, k = row_types[0]
        edges = [
            (owner, p, o, k, "")
            for (s, p, o), opt in patterns
            if not opt
            and s == owner
            and p == _term("recorded_microbiota")
            and isinstance(o, Variable)
        ]
    if len(edges) != 1:
        return None
    source, relation, microbe, kind, direction = edges[0]
    if not isinstance(source, Variable) or source == microbe:
        return None
    available = {
        g.source_key
        for g in mapping_groups
        if g.class_uri == _term(TYPES[kind])
        and {_term(p) for p in (*FIELDS, "recorded_microbiota", "exposure_name")} <= g.predicates
    }
    if len(available) != 1:
        return None
    variables = set(re.findall(r"\?(\w+)", mask))

    def unused(name):
        while name in variables:
            name += "_row"
        variables.add(name)
        return name

    row = "?" + unused("abundance_observation")
    group = [f"{row} a ont:{TYPES[kind]} .", f"{row} ont:recorded_microbiota ?{microbe} ."]
    if direction:
        group.append(f'{row} ont:alteration_type "{direction}" .')
    bindings = {}
    has_exposure = False
    has_microbe = False
    names = set()
    for (s, p, o), optional in patterns:
        if (s, p, o) == (source, relation, microbe):
            continue
        if p == RDF.type:
            if (s, o) in {
                (source, _term(kind)),
                (source, _term(TYPES[kind])),
                (microbe, _term("MicrobiotaName")),
            }:
                if s == microbe:
                    group.append(f"?{microbe} a ont:MicrobiotaName .")
                continue
            return None
        if not str(p).startswith(NS) or not isinstance(o, (Literal, Variable)):
            return None
        pred = str(p)[len(NS) :]
        if s == source and pred in (kind.lower() + "_name", "exposure_name"):
            owner, prop = row, "exposure_name"
            has_exposure |= not optional
        elif s == microbe and pred == "microbiota_name":
            owner, prop = "?" + str(microbe), pred
            has_microbe |= not optional and isinstance(o, Variable) and o in projected
        elif s == source and pred in ALIASES:
            owner, prop = row, ALIASES[pred]
        else:
            return None
        # The old score is numeric, the requested evidence identifier is text.
        # A comparison or a literal against a score has a different meaning.
        if pred == "evidence_score" and (
            isinstance(o, Literal) or any(str(o) in used for _, used in filters)
        ):
            return None
        part = f"{owner} ont:{prop} {o.n3()} ."
        group.append("OPTIONAL { " + part + " }" if optional else part)
        if isinstance(o, Variable):
            name = str(o)
            if name in names and name not in bindings.get(prop, []):
                return None
            names.add(name)
            bindings.setdefault(prop, []).append(name)
    if not has_exposure or not has_microbe or any(str(c) not in names for c in projected):
        return None
    if any(not used <= names for _, used in filters):
        return None
    columns = list(dict.fromkeys(str(c) for c in projected))
    for field in FIELDS:
        existing = set(bindings.get(field, []))
        if len(existing) > 1:
            return None
        if existing:
            name = existing.pop()
        else:
            name = unused(field)
            group.append(f"OPTIONAL {{ {row} ont:{field} ?{name} . }}")
        if name not in columns:
            columns.append(name)
    # Preserve expression prefixes and every supported outer filter unchanged.
    sel = re.search(r"\bSELECT\b", mask, re.I)
    prefixes = query[: sel.start()]
    ns = re.search(r"\bPREFIX\s+ont:\s*<([^>]+)>", prefixes, re.I)
    if ns and ns[1] != NS:
        return None
    if not ns:
        prefixes += f"PREFIX ont: <{NS}>\n"
    group.extend(expr for expr, _ in filters)
    return (
        prefixes
        + "SELECT DISTINCT "
        + " ".join("?" + v for v in columns)
        + " WHERE {\n  "
        + "\n  ".join(group)
        + "\n}"
    )
