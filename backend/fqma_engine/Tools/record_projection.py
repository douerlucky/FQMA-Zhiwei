"""Expand explicitly requested fields on one physically keyed observation."""
from collections import defaultdict
import re

from rdflib import RDF, URIRef, Variable
from rdflib.namespace import Namespace
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql.parser import parseQuery

from fqma_engine.sparql_lexical import dependency_placeholders_as_sparql_literals, mask_sparql_comments_and_strings

RR = Namespace("http://www.w3.org/ns/r2rml#")
ROLE = {
    "direction": (r"direction|alteration|polarity|trend", r"变化方向|表达方向|变化趋势|(?:direction|polarity) of|(?:change|expression) direction"),
    "host": (r"host", r"宿主物种|研究宿主|宿主类型|host species|study host"),
    "reference": (r"reference|evidence", r"文献(?:编号|号)|证据文献|参考文献|references?|publication (?:id|number)"),
}
SCOPE = {
    "expression": r"表达(?:研究|变化|上调|下调|证据)|基因(?:的)?表达|gene expression|expression stud",
    "abundance": r"丰度(?:研究|变化|上升|下降|证据)|微生物丰度|abundance",
}


def index_record_columns(planner, source, graph, tm, subject_map, owners):
    template = str(graph.value(subject_map, RR.template) or "")
    keys = re.findall(r"\{([^{}]+)\}", template)
    if len(keys) != 1:
        return
    fields = defaultdict(set)
    for pom in graph.objects(tm, RR.predicateObjectMap):
        maps = list(graph.objects(pom, RR.objectMap))
        if len(maps) != 1:
            continue
        column = graph.value(maps[0], RR.column)
        if column is not None:
            for pred in graph.objects(pom, RR.predicate):
                if str(pred) in planner._plan_datatype_property_aliases:
                    fields[str(column)].add(str(pred))
    for owner in map(str, owners):
        key_props = planner._plan_class_key_properties.get(owner, set())
        if len(key_props) == 1 and key_props <= fields[keys[0]]:
            planner._plan_record_columns.setdefault((source, owner), []).append(
                (next(iter(key_props)), dict(fields))
            )


def requested_roles(root, scope):
    """Assign explicit output requests to the named study in each sentence."""
    found = set()
    active = set()
    for clause in re.split(r"[。！？?;；]|(?<=[A-Za-z])\.\s+", root or ""):
        clause = clause.strip()
        if not clause:
            continue
        matches = {key for key, expr in SCOPE.items() if re.search(expr, clause, re.I)}
        if matches:
            active = matches
        elif re.search(r"通路|pathways?", clause, re.I):
            active = set()
        elif re.match(r"(?:允许|不要|不能|不将|请区分|两类|这两种|these studies)", clause, re.I):
            active = set()
        if scope not in active:
            continue
        if len(active) > 1 and not re.search(r"分别(?:列出|给出|标明|注明)|for each stud", clause, re.I):
            continue
        if not re.search(r"列出|注明|给出|标明|列举|分别是|分别为|分别提供|逐条|逐项|\b(?:list|include|report|show|give)\b",
                         clause, re.I):
            continue
        # A negative reminder or an explicit omission does not request a column.
        outputs = re.split(r"(?:不要|不必|无需|无须|不需要|勿|\bdo not\b|\bomit\b|\bexclude\b)", clause, maxsplit=1, flags=re.I)[0]
        if re.search(r"只(?:需|要|列出|给出)|仅(?:需|要|列出|给出)|\bonly\b", outputs, re.I):
            continue
        for role, (_, cue) in ROLE.items():
            if re.search(cue, outputs, re.I):
                found.add(role)
        if re.search(r"逐(?:条|项)|每(?:一)?(?:条|项)记录|记录(?:编号|号)|each (?:record|observation)|record id", outputs, re.I):
            found.add("key")
    return found


def query_triples(query):
    """Separate required bindings from optional projections and reject other scopes."""
    try:
        node = translateQuery(parseQuery(dependency_placeholders_as_sparql_literals(query))).algebra
    except Exception:
        return None
    triples, assigned = [], set()

    def collect(expr, optional=False):
        if expr.name == "BGP":
            triples.extend((a, p, b, optional) for a, p, b in expr["triples"])
            return True
        if expr.name in {"SelectQuery", "Project", "Distinct", "Reduced", "Filter", "OrderBy", "Slice", "Extend"}:
            if expr.name == "Extend":
                assigned.add(expr["var"])
            return collect(expr["p"], optional)
        if expr.name in {"Join", "LeftJoin"}:
            return collect(expr["p1"], optional) and collect(expr["p2"], optional or expr.name == "LeftJoin")
        return False

    return (triples, assigned) if collect(node) else None


def complete_record_projection(planner, query, formal, root):
    structural = mask_sparql_comments_and_strings(query)
    select = re.search(r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?(?P<vars>(?:\?\w+\s+)+)WHERE\b", structural, re.I)
    if not select or len(re.findall(r"\bSELECT\b", structural, re.I)) != 1 or not re.search(r"列出|给出|注明|标明|list|report|show|give", root, re.I):
        return query
    plan = planner._mask_quoted_plan_literals(formal)
    outputs = set(planner._ordered_explicit_output_classes(plan))
    relations = planner._object_properties_mentioned_in_plan_line(plan)
    if len(relations) < 2:
        return query
    tokens = {token for r in relations for token in planner._local_name(r).lower().split("_")}
    scopes = tokens & SCOPE.keys()
    if len(scopes) != 1:
        return query
    roles = requested_roles(root, next(iter(scopes)))
    if len(roles - {"key"}) < 2 and "key" not in roles:
        return query
    shared = set.intersection(*(set(planner._plan_property_sources.get(r, ())) for r in relations))
    if len(shared) != 1:
        return query
    source = shared.pop()
    parsed = query_triples(query)
    if parsed is None:
        return query
    triples, assigned = parsed
    records = set()
    for subject, pred, cls, opt in triples:
        if opt or pred != RDF.type or not isinstance(subject, Variable) or str(cls) not in outputs:
            continue
        owns = planner._plan_record_columns.get((source, str(cls)), [])
        links = {p for a,p,b,optional in triples if not optional and str(p) in relations and subject in (a,b)}
        if len(links) >= 2 and len(owns) == 1:
            records.add((subject, str(cls)))
    if len(records) != 1:
        return query
    subject, cls = records.pop()
    key, columns = planner._plan_record_columns[source, cls][0]
    declared = planner._datatype_properties_mentioned_in_plan_line(plan)
    additions, patterns = [], []
    variables = set(re.findall(r"\?(\w+)", query))
    for role in (*ROLE, "key"):
        if role not in roles:
            continue
        if role == "key":
            candidates = [values for values in columns.values() if key in values]
        else:
            pattern = ROLE[role][0]
            candidates = [
                values for values in columns.values() if any(
                    re.fullmatch(pattern, token, re.I)
                    for prop in values for token in planner._local_name(prop).split("_")
                )
            ]
        if len(candidates) != 1:
            continue
        values = candidates[0]
        existing = {obj for sub,pred,obj,_ in triples if sub == subject and str(pred) in values and isinstance(obj, Variable)}
        if len(existing) > 1 or existing & assigned:
            continue
        if existing:
            variable = str(next(iter(existing)))
        else:
            # R2RML puts these predicates on the same column of the SAME
            # triples map. Prefer the formal plan alias or the OWL key itself.
            prop = key if role == "key" else min(values & declared or values, key=lambda x: (len(x), x))
            variable = planner._local_name(prop)
            if not re.fullmatch(r"[A-Za-z_]\w*", variable) or variable in variables:
                continue
            variables.add(variable)
            patterns.append(f"  OPTIONAL {{ ?{subject} <{prop}> ?{variable} . }}")
        if "?"+variable not in select["vars"].split():
            additions.append("?"+variable)
    if not additions and not patterns:
        return query
    if patterns:
        end = structural.rfind("}")
        if end < 0:
            return query
        query = query[:end] + "\n" + "\n".join(patterns) + "\n" + query[end:]
    if additions:
        query = query[:select.end("vars")] + " ".join(additions) + " " + query[select.end("vars"):]
    return query