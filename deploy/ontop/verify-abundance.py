#!/usr/bin/env python3
"""Validate abundance source keys and the two published evidence projections."""
import argparse
from collections import Counter
import json
import os
import time
from urllib.parse import urlsplit

import pymysql
import requests


KINDS = ("food", "drug", "disorder")
NAMESPACE = "http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#"
FIELDS = ("kind", "entity", "microbiota", "host", "direction", "record", "evidence")


def source_rows():
    cfg = {key: os.environ["FQMA_GMQA_MYSQL_" + key.upper()] for key in ("host", "port", "user", "password")}
    cfg["port"] = int(cfg["port"])
    expected = Counter()
    with pymysql.connect(**cfg, read_timeout=30) as con, con.cursor() as cur:
        for kind in KINDS:
            rel = "relationship.has_abundance_change_results_by_" + kind
            detail = "gutmdisorder." + kind + "_gut_microbiota_change_results"
            cur.execute("SELECT COUNT(*), COUNT(DISTINCT `index`) FROM " + detail)
            count, unique = cur.fetchone()
            cur.execute("SELECT COUNT(*), COUNT(DISTINCT BINARY `index`) FROM " + rel)
            if cur.fetchone() != (count, count) or count != unique or not count:
                raise ValueError(f"{kind}: nonunique or unpaired abundance source indexes")
            cur.execute(f"""
                SELECT %s, h.relationship, h.microbiota_name, d.host_type, d.Alteration,
                       CAST(d.`index` AS CHAR), CAST(d.Evidence AS CHAR)
                FROM {rel} h JOIN {detail} d ON BINARY h.`index` = BINARY CAST(d.`index` AS CHAR)
                """, (kind,))
            rows = cur.fetchall()
            if len(rows) != count or any(row[1] is None or row[2] is None for row in rows):
                raise ValueError(f"{kind}: missing exposure, recorded name, or exact match")
            expected.update(rows)
    return expected


def evidence_query(object_identity):
    if object_identity:
        name = "gm:recorded_microbiota ?m . ?m a gm:MicrobiotaName ; gm:microbiota_name ?microbiota ."
    else:
        name = "gm:recorded_microbiota_name ?microbiota ."
    branches = []
    for kind in KINDS:
        branches.append(f"""{{ ?o a gm:{kind.title()}AbundanceObservation ; gm:exposure_name ?entity ;
            gm:result_index ?record ; {name}
            OPTIONAL {{ ?o gm:host_type ?host }} OPTIONAL {{ ?o gm:alteration_type ?direction }}
            OPTIONAL {{ ?o gm:evidence_reference ?evidence }}
            BIND("{kind}" AS ?kind)
        }}""")
    return f"PREFIX gm: <{NAMESPACE}> SELECT {' '.join('?' + f for f in FIELDS)} WHERE {{" + " UNION ".join(branches) + "}"


def validate(endpoint):
    expected = source_rows()
    counts = Counter({k: sum(v for row, v in expected.items() if row[0] == k) for k in KINDS})
    times = {}
    if endpoint:
        url = urlsplit(endpoint)
        if url.scheme != "http" or url.hostname != "127.0.0.1" or url.path != "/sparql" or url.query or url.fragment or url.username or url.password:
            raise ValueError("Provide the loopback Ontop SPARQL endpoint")
        for mode in ("literal", "identity"):
            start = time.monotonic()
            res = requests.post(endpoint, data={"query": evidence_query(mode == "identity")}, headers={"Accept": "application/sparql-results+json"}, timeout=60)
            res.raise_for_status()
            source = res.json()
            if source["head"]["vars"] != list(FIELDS):
                raise ValueError("Unexpected result projection")
            received = Counter()
            for binding in source["results"]["bindings"]:
                if binding["record"].get("datatype") != "http://www.w3.org/2001/XMLSchema#integer":
                    raise ValueError("Source record index must be an RDF integer")
                received[tuple(binding.get(f, {}).get("value") for f in FIELDS)] += 1
            if expected != received:
                raise ValueError(f"{mode}: missing {sum((expected-received).values())}, extra {sum((received-expected).values())}")
            times[mode] = round(time.monotonic() - start, 3)
    print(json.dumps({"source_rows": counts, "verified_query_seconds": times}))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--endpoint")
    validate(cli.parse_args().endpoint)
