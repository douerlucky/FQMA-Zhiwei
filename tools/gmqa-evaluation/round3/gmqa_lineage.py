"""Resolve record columns from the routed R2RML class, predicate and physical column."""
import json
from collections import defaultdict

from rdflib import Graph, Namespace

RR = Namespace("http://www.w3.org/ns/r2rml#")
GM = "http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#"
ABUNDANCE = {exposure + kind for exposure in ("Drug", "Food", "Disorder")
             for kind in ("MicrobiotaChangeResult", "AbundanceObservation")}
EXPRESSION = "MicrobiotaGeneChangeResult"

# Each permitted column is an actual logical-table column or a verified SQL
# projection alias. A reference label or a returned value cannot establish one.
RECORD_FIELDS = {
    "recorded_microbiota_name": ({"microbiota_name"}, "microbiota_name"),
    "result_index": ({"index", "record_index"}, "record_id"),
    "drug_microbiota_index": ({"index", "record_index"}, "record_id"),
    "food_microbiota_index": ({"index", "record_index"}, "record_id"),
    "disorder_microbiota_index": ({"index", "record_index"}, "record_id"),
    "microbiota_gene_index": ({"index", "record_index"}, "record_id"),
    "evidence_reference": ({"evidence", "evidence_reference"}, "evidence_id"),
    "evidence_score": ({"evidence"}, "evidence_id"),
    "microbiota_gene_evidence": ({"evidence"}, "evidence_id"),
    "host_type": ({"host_type"}, "host_type"),
    "microbiota_gene_host_type": ({"host_type"}, "host_type"),
    "gene_host_type": ({"host_type"}, "host_type"),
    "alteration_type": ({"alteration", "alteration_type"}, None),
    "microbiota_gene_alteration": ({"alteration", "alteration_type"}, None),
    "annotation_host_type": ({"annotation_host"}, "annotation_host_type"),
}

def local(uri):
    text = str(uri)
    return text[len(GM):] if text.startswith(GM) else None


class SourceColumns:
    def __init__(self, mappings):
        self.columns = defaultdict(set)
        for source, paths in mappings.items():
            for path in paths:
                graph = Graph().parse(path, format="turtle")
                for tm, sm in graph.subject_objects(RR.subjectMap):
                    classes = [local(c) for c in graph.objects(sm, RR["class"])]
                    for pom in graph.objects(tm, RR.predicateObjectMap):
                        props = [local(p) for p in graph.objects(pom, RR.predicate)]
                        for obj in graph.objects(pom, RR.objectMap):
                            col = graph.value(obj, RR.column)
                            if col is None:
                                continue
                            for cls in filter(None, classes):
                                for prop in filter(None, props):
                                    self.columns[source, cls, prop].add(str(col).casefold())

    @classmethod
    def read_registry(cls, path):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        mappings = {}
        for source, config in manifest["databases"].items():
            files = []
            for spec in config.get("mappings", []):
                if isinstance(spec, str):
                    files.append(path.parent / spec)
                elif spec.get("active", True) and spec.get("path"):
                    files.append(path.parent / spec["path"])
            mappings[source] = files
        return cls(mappings)

    def meaning(self, source, classes, predicate):
        """Return a proved label, otherwise None. No rows or expected columns enter."""
        if predicate not in RECORD_FIELDS:
            return None
        allowed, meaning = RECORD_FIELDS[predicate]
        record_classes = set(classes) & (ABUNDANCE | {EXPRESSION})
        if len(record_classes) > 1:
            return None
        if predicate == "annotation_host_type":
            candidates = set(classes) & {"KEGGPathway"}
        elif predicate == "gene_host_type":
            candidates = set(classes) & {"Gene"}
        elif record_classes:
            candidates = record_classes
        elif predicate in {"host_type", "alteration_type"}:
            candidates = set(classes) & {"Food", "Drug", "Disorder"}
        else:
            return None
        if len(candidates) != 1:
            return None
        owner = next(iter(candidates))
        cols = self.columns.get((source, owner, predicate), set())
        if not cols or not cols <= allowed:
            return None
        if meaning:
            return meaning
        if owner == EXPRESSION:
            return "expression_change"
        if owner in ABUNDANCE | {"Food","Drug","Disorder"}:
            return "abundance_change"
        return None
