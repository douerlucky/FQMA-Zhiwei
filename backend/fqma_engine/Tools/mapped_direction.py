"""Source-verified spelling of scalar direction constraints on mapped records."""
import re

import requests

from fqma_engine.Tools.MappingGroundedRepair import MappingGroundedRepair


def literal_direction(value):
    """Only scalar direction labels qualify, never arbitrary entity names."""
    word = re.sub(r"[\s_-]+", "", value.strip().casefold())
    spellings = {
        "increase": {"increase", "increases", "increased", "up", "upregulation", "upregulated",
                     "上调", "增加", "升高", "提高", "上升"},
        "decrease": {"decrease", "decreases", "decreased", "down", "downregulation", "downregulated",
                     "下调", "减少", "降低", "下降"},
    }
    return next((direction for direction, words in spellings.items() if word in words), None)


def mapped_direction_literal(query, planner, source, endpoint):
    """At most one positive equality in a flat BGP, using the selected source's
    real text labels for the exact record class and mapped property.
    """
    # Nested optional projections cannot supply a mandatory record proof. Strip
    # simple optional groups solely for matching, preserving the original query.
    mandatory = re.sub(r"(?im)^\s*OPTIONAL\s*\{[^{}]*\}\s*\.?[ \t]*$", "", query)
    if mandatory.count("{") != 1 or mandatory.count("}") != 1:
        return query
    prefixes = MappingGroundedRepair._prefixes(query)
    statements = mandatory.partition("{")[2].rpartition("}")[0]
    name = r"(?:[A-Za-z_]\w*:[\w.-]+|<[^<>\s]+>)"
    var = r"\?[A-Za-z_]\w*"
    scalar = r"""(?P<quote>["'])(?P<value>[\w -]{1,32})(?P=quote)"""
    parsed = []
    filters = {}
    classes = {}
    for line in statements.splitlines():
        line = line.strip()
        triple = re.fullmatch(rf"({var})\s+(a|{name})\s+({var}|{name})\s*\.", line)
        if triple:
            subject, predicate, obj = triple.groups()
            if predicate == "a" or str(MappingGroundedRepair._expand_term(predicate, prefixes)) == (
                "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
            ):
                classes.setdefault(subject, set()).add(str(MappingGroundedRepair._expand_term(obj, prefixes)))
            elif obj.startswith("?"):
                parsed.append((subject, predicate, obj))
            continue
        filt = re.fullmatch(rf"FILTER\s*\(\s*({var})\s*=\s*{scalar}\s*\)\s*\.?", line, re.I)
        if filt:
            filters.setdefault(filt[1], []).append((line, filt["value"]))
        direct = re.fullmatch(rf"({var})\s+({name})\s+{scalar}\s*\.", line)
        if direct:
            parsed.append((direct[1], direct[2], (line, direct["value"])))
    candidates = []
    for subject, predicate, obj in parsed:
        pred = str(MappingGroundedRepair._expand_term(predicate, prefixes))
        if not re.search(r"(?:[#/_])(?:[\w]+_)?(?:direction|alteration|polarity|trend)(?:_\w+)?$", pred, re.I):
            continue
        valid_types = {t for t in classes.get(subject, ())
                       if pred in planner._plan_mapped_record_fields.get((source, t), ())}
        if len(valid_types) != 1:
            continue
        if isinstance(obj, str):
            if sum(other == obj for _, _, other in parsed) != 1:
                continue
            comparisons = filters.get(obj, [])
        else:
            comparisons = [obj]
        if len(comparisons) == 1 and literal_direction(comparisons[0][1]):
            candidates.append((*comparisons[0], valid_types.pop(), pred))
    if len(candidates) != 1:
        return query
    line, raw, owner, pred = candidates[0]
    if query.count(line) != 1:
        return query
    probe = f"SELECT DISTINCT ?v WHERE {{ ?s a <{owner}> ; <{pred}> ?v }} LIMIT 17"
    response = requests.get(endpoint, params={"query": probe}, headers={"Accept": "application/sparql-results+json"},
                            timeout=(1.0, 3.0), allow_redirects=False)
    response.raise_for_status()
    bindings = response.json()["results"]["bindings"]
    if not 0 < len(bindings) <= 16:
        return query
    values = set()
    for row in bindings:
        term = row.get("v", {})
        if (term.get("type") != "literal" or term.get("xml:lang")
                or term.get("datatype", "http://www.w3.org/2001/XMLSchema#string")
                   != "http://www.w3.org/2001/XMLSchema#string"):
            return query
        values.add(term["value"])
    if raw in values:
        return query
    canonical = [v for v in values if literal_direction(v) == literal_direction(raw)]
    if len(canonical) != 1:
        return query
    changed = re.sub(r"""(["'])""" + re.escape(raw) + r"""\1""",
                     lambda m: m[1] + canonical[0] + m[1], line, count=1)
    return query.replace(line, changed, 1)