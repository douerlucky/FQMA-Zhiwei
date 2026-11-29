from __future__ import annotations

import re
from functools import lru_cache

from rdflib import RDF, Literal, URIRef, Variable
from rdflib.plugins.sparql import prepareQuery

from fqma_engine.sparql_lexical import (
    dependency_placeholders_as_sparql_literals,
    mask_sparql_comments_and_strings,
)

# Predicates from the expression-observation and per-annotation R2RML mappings.
# Each observation links its gene and study host. Each annotation has a host
# derived by the PostgreSQL mapping independently of the expression evidence.
NS = "http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#"


def term(name):
    return URIRef(NS + name)


@lru_cache(maxsize=32)
def _structure(query):
    try:
        a = prepareQuery(dependency_placeholders_as_sparql_literals(query)).algebra
        if a.name != "SelectQuery" or a["datasetClause"]:
            return None
        columns = tuple(a["PV"])
        n = a["p"]
        while n.name in {"Project", "Distinct", "Reduced", "Filter"}:
            n = n["p"]
        return columns, n
    except (KeyError, ValueError, TypeError):
        return None
    except Exception:
        # Unsupported or incomplete model output must retain its normal validation.
        return None


def _observation_patterns(node):
    """Return mandatory bindings separately from optional evidence attributes."""
    if node.name == "BGP":
        return list(node["triples"]), []
    if node.name not in {"Join", "LeftJoin"}:
        return None
    left = _observation_patterns(node["p1"])
    right = _observation_patterns(node["p2"])
    if left is None or right is None:
        return None
    required, optional = left
    other_required, other_optional = right
    if node.name == "Join":
        return required + other_required, optional + other_optional
    return required, optional + other_required + other_optional


def _upstream_keys(dependency):
    shape = _structure(dependency.get("generated_sparql") or "")
    if not shape:
        return ()
    columns, node = shape
    patterns = _observation_patterns(node)
    if patterns is None:
        return ()
    required, optional = patterns
    triples = required + optional
    keys = set()
    for observation, relation, gene in required:
        if relation != term("result_gene"):
            continue
        symbols = _objects(required, gene, {term("gene_symbol")})
        allowed_hosts = {
            (observation, term("host_type")), (observation, term("microbiota_gene_host_type")),
            (gene, term("gene_host_type")),
        }
        for subject, predicate, host in triples:
            if (subject, predicate) not in allowed_hosts or host not in columns:
                continue
            # A nullable variable can be bound by a later different OPTIONAL.
            # A shared variable name alone cannot establish its provenance.
            if any((s, p) not in allowed_hosts for s, p, obj in triples if obj == host):
                return ()
            if any(s == host for s, _, _ in triples):
                return ()
            keys.update((str(symbol), str(host)) for symbol in symbols if symbol in columns)
    return next(iter(keys)) if len(keys) == 1 else ()


def _objects(triples, subject, predicates):
    return {o for s, p, o in triples if s == subject and p in predicates}


def _annotation(triples):
    edges = [(s, o) for s, p, o in triples if p == term("has_pathway_annotation")]
    if len(edges) != 1:
        return None
    gene, annot = edges[0]
    symbols = _objects(triples, gene, {term("gene_symbol")})
    if len(symbols) != 1 or not all(isinstance(v, Variable) for v in (gene, annot, *symbols)):
        return None
    # Moving a different predicate inside OPTIONAL could accidentally preserve
    # an input which failed an independent filter. Restrict this to the mapped
    # annotation record, including its endpoint types.
    for s, p, o in triples:
        if p == RDF.type and ((s, o) == (gene, term("Gene")) or (s, o) == (annot, term("KEGGPathway"))):
            continue
        if s == gene and p in {term("gene_symbol"), term("has_pathway_annotation")}:
            continue
        if s == annot and p in {term("pathway_id"), term("pathway_title"), term("pathway_name"), term("annotation_host_type")} and isinstance(o, Variable):
            continue
        return None
    return gene, annot, next(iter(symbols))


KEY_FILTER = re.compile(
    r"\bFILTER\s*\(\s*\?(?P<var>[A-Za-z_]\w*)\s+IN\s*\(\s*"
    r"<<SUBQUERY_(?P<step>\d+)>>\s*\)\s*\)", re.I,
)
SELECT = re.compile(
    r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?(?P<vars>(?:\?[A-Za-z_]\w*\s+)+)"
    r"WHERE\s*\{", re.I,
)


def validated_annotation_row_keys(query, dependency):
    """Prove a repeated placeholder consumes one measured (identity, host) row."""
    keys = _upstream_keys(dependency)
    shape = _structure(query)
    if not keys or not shape or shape[1].name != "LeftJoin":
        return ()
    projection, join = shape
    origin = join["p1"]
    if (origin.name != "Extend" or origin["p"].name != "BGP" or origin["p"]["triples"]
            or origin["expr"].name != "Builtin_BOUND" or origin["expr"]["arg"] != Variable(keys[1])
            or join["p2"].name != "BGP"):
        return ()
    mask = mask_sparql_comments_and_strings(query)
    boundary = re.search(r"\bOPTIONAL\s*\{", mask, re.I)
    filters = list(KEY_FILTER.finditer(mask))
    if (not boundary or len(filters) != 2 or any(f.end() > boundary.start() for f in filters)
            or {f["var"] for f in filters} != set(keys)
            or any(f["step"] != str(dependency.get("id")) for f in filters)):
        return ()
    triples = join["p2"]["triples"]
    annotation = _annotation(triples)
    if not annotation or str(annotation[2]) != keys[0]:
        return ()
    hosts = _objects(triples, annotation[1], {term("annotation_host_type")})
    if Variable(keys[1]) not in hosts or not all(Variable(k) in projection for k in keys):
        return ()
    guard = re.compile(r"\bFILTER\s*\(\s*\?" + re.escape(str(origin["var"])) + r"\s*&&\s*\?"
                       + re.escape(keys[1]) + r"\s*=\s*\?(\w+)\s*\)", re.I)
    condition = guard.search(mask, boundary.end())
    if not condition or Variable(condition[1]) not in hosts - {Variable(keys[1])}:
        return ()
    return keys


def restore_declared_annotation_projection(query, dependencies, formal_question):
    """Keep a mapped annotation field when the plan lists it as output and filter."""
    # Only accept an isolated list of QNames. Conditions, paths, and prose do
    # not declare result columns.
    clause = re.search(r"(?:^|[;；\n])\s*数据属性\s*[:：]\s*([^;；\n]+)", formal_question)
    if not clause or len(dependencies) != 1:
        return query
    fields = re.split(r"\s*[,，、]\s*", clause[1].strip())
    if not all(re.fullmatch(r"ont:[A-Za-z_]\w*", name) for name in fields):
        return query
    dependency = dependencies[0]
    keys = validated_annotation_row_keys(query, dependency)
    if not keys:
        return query
    columns, join = _structure(query)
    triples = join["p2"]["triples"]
    gene, annotation, _ = _annotation(triples)
    selected = list(columns)
    for name in fields:
        predicate = term(name.removeprefix("ont:"))
        owner = gene if predicate == term("gene_symbol") else annotation
        values = _objects(triples, owner, {predicate})
        # The individual annotation vocabulary exposes name/title aliases.
        if not values and predicate in {term("pathway_name"), term("pathway_title")}:
            values = _objects(triples, owner, {term("pathway_name"), term("pathway_title")})
        if predicate == term("annotation_host_type"):
            values.discard(Variable(keys[1]))
        if len(values) == 1:
            value = next(iter(values))
            if predicate in {term("pathway_title"), term("pathway_name")}:
                titles = _objects(triples, annotation, {term("pathway_title"), term("pathway_name")})
                if any(alias in selected for alias in titles):
                    continue
            if isinstance(value, Variable) and value not in selected:
                selected.append(value)
    if len(selected) == len(columns):
        return query
    select = SELECT.search(mask_sparql_comments_and_strings(query))
    if not select:
        return query
    return query[:select.start("vars")] + " ".join("?" + str(v) for v in selected) + " " + query[select.end("vars"):]


def _enrichment_intent(root, step):
    # The row-preserving contract applies to follow-up annotations of reported
    # study records. Explicit selection of matching genes is an inner filter.
    if re.search(r"(?:仅|只|筛选|只列出|仅返回)[^。！？?]{0,25}(?:有|具有|匹配|命中|注释到|参与)[^。！？?]{0,25}(?:的基因|的记录|的观察)|(?:排除|忽略|剔除|去除|不保留).{0,8}(?:无|未|没有).{0,8}(?:注释|通路)|(?:only|exclude|omit|drop)\s+(?:those\s+)?(?:genes|records|observations|unannotated|unmatched)", root + " " + step, re.I):
        return False
    describes_observations = re.search(r"(?:注明|列出|记录|给出|报告|提供|保留|显示|标明|返回)[^。！？?]{0,55}(?:宿主|物种|方向|文献)|(?:report|include|retain|provide|show)[^.!?]{0,65}(?:host|species|evidence)", root, re.I)
    asks_for_annotations = re.search(r"通路|注释|pathways?|annotations?", step, re.I)
    return bool(describes_observations and asks_for_annotations)


def _unwrap_optional_annotation(query, join):
    """Rebuild a single annotation group only if its outer pattern is the identity."""
    if join["p1"].name != "BGP" or join["p2"].name != "BGP":
        return None
    outer = join["p1"]["triples"]
    inner = join["p2"]["triples"]
    annotation = _annotation([
        (s, term("has_pathway_annotation") if p == term("participates_in_pathway") else p, o)
        for s, p, o in outer + inner
    ])
    if not annotation:
        return None
    gene, record, symbol = annotation
    if set(outer) - {(gene, RDF.type, term("Gene")), (gene, term("gene_symbol"), symbol)}:
        return None
    mask = mask_sparql_comments_and_strings(query)
    select = SELECT.search(mask)
    end = mask.rstrip().rfind("}")
    if not select or mask[end+1:].strip():
        return None
    body = mask[select.end():end]
    group = re.fullmatch(r"(?P<before>[^{}]*?)\bOPTIONAL\s*\{(?P<inner>[^{}]*)\}(?P<after>[^{}]*)", body, re.I | re.S)
    if not group:
        return None
    # An outer FILTER other than a dependency can turn the left join into an
    # intentional inner selection. Moving it into the group would change results.
    outer_text = KEY_FILTER.sub("", group["before"] + " " + group["after"])
    if re.search(r"\bFILTER\b", outer_text, re.I) or KEY_FILTER.search(group["inner"]):
        return None
    start = select.end()
    return (query[:start + group.end("before")] + " " +
            query[start + group.start("inner"):start + group.end("inner")] + " " +
            query[start + group.start("after"):])


def _matches_requested_codes(query, code, requested):
    node = prepareQuery(dependency_placeholders_as_sparql_literals(query)).algebra["p"]
    filters = []
    while node.name in {"Distinct", "Reduced", "Project", "Filter"}:
        if node.name == "Filter":
            filters.append(node["expr"])
        node = node["p"]
    matched = False
    while filters:
        expr = filters.pop()
        if expr.name == "ConditionalAndExpression":
            filters.extend([expr["expr"], *expr["other"]])
        elif expr.name == "RelationalExpression" and expr.get("expr") == code and expr.get("op") in {"IN", "="}:
            values = expr["other"] if expr["op"] == "IN" else [expr["other"]]
            if not all(isinstance(v, Literal) for v in values) or set(map(str, values)) != requested:
                return False
            matched = True
    return matched


def _individual_pathway_query(query, triples, root_question, display_question):
    """Resolve requests for individual KEGG annotations using their mapped edge."""
    legacy = term("participates_in_pathway")
    edges = [(s, o) for s, p, o in triples if p == legacy]
    if not edges:
        return query
    if len(edges) != 1:
        return None
    gene, record = edges[0]
    identifier = r"(?<![A-Za-z0-9_])[a-z]{2,4}[0-9]{5}(?![A-Za-z0-9_])"
    requested = set(re.findall(identifier, root_question))
    if requested:
        codes = _objects(triples, record, {term("pathway_id")})
        if len(codes) != 1:
            return None
        code = next(iter(codes))
        if not isinstance(code, Variable) or not _matches_requested_codes(query, code, requested):
            return None
    else:
        # The legacy edge stores one concatenated text value. Change its grain
        # only for an enumeration; comparisons against that text are different.
        separate = r"(?:哪些|每条|逐条|各条|分别)[^？?。；;]{0,25}(?:通路|pathways?)|(?:which|each|individual)\s+(?:KEGG\s+)?pathways?"
        raw = r"原始字段|拼接|整串|汇总字符串|raw\s+(?:field|column)|concatenated|(?:仅|只)[^。？?]{0,15}原文"
        if (not re.search(separate, display_question, re.I)
                or re.search(raw, root_question + " " + display_question, re.I)
                or re.search(r"\bFILTER\b", KEY_FILTER.sub("", mask_sparql_comments_and_strings(query)), re.I)):
            return None
    mask = mask_sparql_comments_and_strings(query)
    prefixes = re.findall(r"\bPREFIX\s+([\w-]*):\s*<" + re.escape(NS) + r">", mask, re.I)
    names = [re.escape("<" + str(legacy) + ">")]
    names.extend(re.escape(prefix + ":participates_in_pathway") for prefix in prefixes)
    rel = re.compile(r"(?:\?" + re.escape(str(gene)) + r"\s+|;\s*)(?P<predicate>" +
                     "|".join(names) + r")\s+\?" + re.escape(str(record)) + r"(?!\w)")
    occurrences = list(rel.finditer(mask))
    if len(occurrences) != 1:
        return None
    start, end = occurrences[0].span("predicate")
    return query[:start] + query[start:end].replace("participates_in_pathway", "has_pathway_annotation") + query[end:]


def complete_annotation_enrichment(query, dependencies, root_question, display_question):
    if len(dependencies) != 1 or not _enrichment_intent(root_question, display_question):
        return None
    dependency = dependencies[0]
    keys = _upstream_keys(dependency)
    shape = _structure(query)
    if not keys or not shape:
        return None
    if shape[1].name == "LeftJoin":
        query = _unwrap_optional_annotation(query, shape[1])
        if not query:
            return None
        shape = _structure(query)
    if not shape or shape[1].name != "BGP":
        return None
    columns, node = shape
    triples = node["triples"]
    row_query = _individual_pathway_query(query, triples, root_question, display_question)
    if row_query is None:
        return None
    if row_query != query:
        query = row_query
        columns, node = _structure(query)
        triples = node["triples"]
    annotation = _annotation(triples)
    if not annotation:
        return None
    gene, annot, symbol = annotation
    mask = mask_sparql_comments_and_strings(query)
    sel = SELECT.search(mask)
    end = mask.rstrip().rfind("}")
    if (not sel or end < sel.end() or mask[end+1:].strip()
            or re.search(r"[{}]|\b(?:EXISTS|BIND|VALUES|SELECT)\b", mask[sel.end():end], re.I)):
        return None
    # Every original non-dependency FILTER must belong to annotation fields.
    # An upstream identity criterion placed inside OPTIONAL would widen the answer.
    details = {str(o) for s,p,o in triples if s == annot and isinstance(o, Variable)}
    if not details:
        return None
    dep_filters = list(KEY_FILTER.finditer(mask))
    if (not dep_filters or any(f["step"] != str(dependency.get("id")) for f in dep_filters)
            or mask.count("<<SUBQUERY_") != len(dep_filters)):
        return None
    cut = query[sel.end():end]
    for f in reversed(dep_filters):
        i,j=f.start()-sel.end(),f.end()-sel.end()
        if i < 0 or j > len(cut):
            return None
        cut = cut[:i] + cut[j:]
    clean_mask = mask_sparql_comments_and_strings(cut)
    # Inspect each balanced FILTER extent, including nested expressions. The
    # literal text is kept byte for byte in the emitted group.
    for f in re.finditer(r"\bFILTER\s*\(", clean_mask, re.I):
        depth = 1
        for j in range(f.end(), len(clean_mask)):
            depth += (clean_mask[j] == "(") - (clean_mask[j] == ")")
            if depth == 0:
                break
        if depth or not set(re.findall(r"\?(\w+)", clean_mask[f.end():j])) <= details:
            return None
    identity, host = keys
    original_vars = set(re.findall(r"\?(\w+)", mask))
    if str(symbol) != identity and identity in original_vars:
        return None
    if any(f["var"] not in {str(symbol), identity, host} for f in dep_filters):
        return None
    if host in original_vars and Variable(host) not in _objects(triples, annot, {term("annotation_host_type")}):
        return None
    def rename_symbol(text):
        if str(symbol) == identity:
            return text
        pat = re.compile(r"\?" + re.escape(str(symbol)) + r"(?!\w)")
        # Replace variable references only, never matching literal content.
        for m in reversed(list(pat.finditer(mask_sparql_comments_and_strings(text)))):
            text = text[:m.start()] + "?" + identity + text[m.end():]
        return text
    cut = rename_symbol(cut).strip()
    projection = [identity if c == symbol else str(c) for c in columns]
    used = original_vars | {identity,host}
    prefix = re.search(r"\bPREFIX\s+([\w-]*):\s*<" + re.escape(NS) + r">", mask, re.I)
    if not prefix:
        return None
    additions = []
    def field(predicates, default):
        values = _objects(triples, annot, {term(p) for p in predicates})
        if default == "annotation_host_type":
            values.discard(Variable(host))
        if len(values) > 1:
            raise ValueError
        if values:
            return str(next(iter(values)))
        var = default
        while var in used:
            var += "_annotation"
        used.add(var)
        additions.append(f"?{annot} {prefix[1]}:{predicates[0]} ?{var} .")
        return var
    try:
        code = field(("pathway_id",), "pathway_id")
        # Both names map to the same title on an individual annotation.
        # Retain every original binding, filter and projected alias.
        title_predicates = ("pathway_name",) if _objects(triples, annot, {term("pathway_name")}) else ("pathway_title",)
        title = field(title_predicates, "pathway_name")
        annotation_host = field(("annotation_host_type",), "annotation_host_type")
    except ValueError:
        return None
    # The row mapping assigns the same PostgreSQL title column to the two
    # predicates. Keep their graph bindings for FILTERs. Show the title once,
    # unless the user asked for both named columns explicitly.
    title_literals = _objects(triples, annot, {term("pathway_title")})
    names = _objects(triples, annot, {term("pathway_name")})
    explicit_aliases = all(p in root_question for p in ("pathway_title", "pathway_name"))
    if (not explicit_aliases and len(names) == len(title_literals) == 1
            and names != title_literals and str(next(iter(names))) in projection):
        alias = str(next(iter(title_literals)))
        projection = [name for name in projection if name != alias]
    if Variable(host) not in _objects(triples, annot, {term("annotation_host_type")}):
        additions.append(f"?{annot} {prefix[1]}:annotation_host_type ?{host} .")
    known_host = "__fqma_study_host_bound"
    while known_host in used:
        known_host += "_row"
    additions.append(f"FILTER (?{known_host} && ?{host} = ?{annotation_host})")
    projection = list(dict.fromkeys([*projection, identity, host, code, title, annotation_host]))
    prefix_text = query[:sel.start("vars")]
    placeholder = f"<<SUBQUERY_{dependency['id']}>>"
    optional_body = "\n".join([cut, *additions])
    result = (prefix_text + " ".join("?" + v for v in projection) + " WHERE {\n"
              + f"  FILTER (?{identity} IN ({placeholder}))\n  FILTER (?{host} IN ({placeholder}))\n"
              + f"  BIND (BOUND(?{host}) AS ?{known_host})\n"
              + f"  OPTIONAL {{\n{optional_body}\n  }}\n}}")
    return result if validated_annotation_row_keys(result, dependency) == keys else None
