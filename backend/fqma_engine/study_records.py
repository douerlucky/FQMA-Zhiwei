"""Execute a typed chain over the registered GMQA source relations."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
import json

from neo4j import GraphDatabase
from rdflib import Literal

from . import config
from .Tools.HostScopedAnnotation import NS
from .study_plan import plan_question

PREFIX = f"PREFIX ont: <{NS}>\n"
TYPE = {"food_abundance":"Food", "drug_abundance":"Drug","disorder_abundance":"Disorder"}
TYPE_SOURCE = {
    "Food": "mysql_disorder",
    "Drug": "mysql_disorder",
    "Disorder": "mysql_disorder",
}


def resolve_abundance_kind(workflow, plan):
    """Ground an exposure category in the registered source observations.

    The natural-language classifier can confuse a chemical exposure with a
    disease.  Check the named endpoint in each registered observation class
    before applying study qualifiers.  A unique source class proves the
    category independently of whether the requested direction has any rows.
    """
    branches = []
    for kind in TYPE.values():
        branches.append(
            "{ ?obs a ont:" + kind + "AbundanceObservation ; "
            "ont:exposure_name ?exposure . BIND(" + lit(kind) + " AS ?kind) }"
        )
    query = select(["kind", "exposure"], [
        " UNION ".join(branches), in_values("exposure", plan["names"])
    ])
    values = workflow.executor.execute_in_database(query, "mysql_disorder", "ontop")
    available = {row[0] for row in values if len(row) == 2}
    selected = TYPE[plan["relation"]]
    if selected in available:
        return selected
    if len(available) == 1:
        return next(iter(available))
    if not available:
        return selected
    raise ValueError("暴露名称出现在多个来源类别中，题干未能确定查询类别")
GRAPH_PRED = {"feed_association":"correlatedwith_feed_efficiency","feed_increase":"increases_feed_efficiency",
              "phenotype_study":"has_phenotype_association"}
GRAPH_COLS = ["source_identity","relationship_type","target_identity","pvalue","condition"]
def lit(value):
    return Literal(value).n3()
def select(columns, patterns):
    return PREFIX+"SELECT DISTINCT "+" ".join("?"+c for c in columns)+" WHERE {\n  "+"\n  ".join(patterns)+"\n}"
def in_values(field, values):
    return "FILTER (?"+field+" IN ("+", ".join(lit(v) for v in values)+"))"
def placeholder(name,step):
    return f"FILTER (?{name} IN (<<SUBQUERY_{step}>>))"

@dataclass
class Relation:
    label: str
    source: str
    columns: list
    query: str
    keys: tuple=()
    rows: list|None=None
    native: dict|None=None
    evidence: dict|None=None
    submitted: str|None=None
    bindings: dict|None=None

    def materialize(self, previous, step):
        if not self.keys:
            self.submitted=self.query
            return
        indexes=[previous.columns.index(k) for k in self.keys]
        tuples=list(dict.fromkeys(tuple(row[i] for i in indexes) for row in previous.rows if row[indexes[0]] is not None))
        self.bindings={"step":step,"columns":list(self.keys),"rows":[list(r) for r in tuples]}
        if not tuples:
            self.rows=[]
            return
        fields=" ".join("?"+k for k in self.keys)
        records=" ".join("("+" ".join("UNDEF" if v is None else lit(v) for v in row)+")" for row in tuples)
        block="\n  ".join(placeholder(k,step) for k in self.keys)
        if self.query.count(block)!=1:
            raise ValueError("无法证明上游绑定的位置")
        self.submitted=self.query.replace(block,"VALUES ("+fields+") { "+records+" }")

def graph_relation(plan,records):
    uri=GRAPH_PRED[plan["relation"]]
    graph=config.DATASET_CONFIG["databases"]["neo4j"]["native_schema"]
    schema=next(r for r in graph["relationships"] if uri in r["rdf_predicates"])
    edge=schema["types"][0]
    s=schema["source_label"];t=schema["target_label"]
    skey=graph["labels"][s]["identity"]; tkey=graph["labels"][t]["identity"]
    params={};where=[]
    if plan["names"]:
        params["names"]=plan["names"];where.append(f"m.{skey} IN $names")
    if plan.get("target"):
        params["phenotype"]=plan["target"];where.append(f"f.{tkey} = $phenotype")
    if plan.get("condition"):
        params["condition"]=plan["condition"];where.append("r.condition = $condition")
    for i,(op,value) in enumerate(plan["pvalues"]):
        params[f"p{i}"]=value;where.append(f"r.pvalue {op} $p{i}")
    statement=f"MATCH (m:{s})-[r:{edge}]->(f:{t})\n"
    if where:
        statement+="WHERE "+" AND ".join(where)+"\n"
    statement+=f"RETURN DISTINCT m.{skey} AS source_identity, type(r) AS relationship_type, f.{tkey} AS target_identity, r.pvalue AS pvalue, r.condition AS condition"
    logical=["?m a ont:MicrobiotaName ; ont:microbiota_name ?microbiota_name ."]
    if plan["relation"]=="phenotype_study":
        logical+=["?m ont:has_phenotype_association ?study .","?study ont:associated_with_phenotype ?f ."]
        if plan.get("target"):
            logical.append("?f ont:phenotype_name "+lit(plan["target"])+" .")
        if plan.get("condition"):
            logical.append("?study ont:condition "+lit(plan["condition"])+" .")
        if plan["pvalues"]:
            logical.append("?study ont:pvalue ?pvalue .")
            logical.extend(f"FILTER (?pvalue {op} {value})" for op,value in plan["pvalues"])
    else:
        logical.append(f"?m ont:{uri} ?f .")
    if plan["names"]:logical.append(in_values("microbiota_name",plan["names"]))
    cols=(
        ["microbiota_name", "phenotype", "association_type", "pvalue", "condition"]
        if records else ["microbiota_name"]
    )
    r=Relation("查询微生物与饲养效率的来源关系","neo4j",cols,select(cols,logical))
    conn=config.get_database_connection(r.source)
    with GraphDatabase.driver(conn["uri"],auth=(conn["user"],conn["password"])) as driver, driver.session(database=conn["database"]) as session:
        from neo4j import Query
        values=[record.values() for record in session.run(Query(statement,timeout=config.DB_QUERY_TIMEOUT_SECONDS),params)]
    if records:
        r.rows=[list(row) for row in dict.fromkeys(
            (row[0], row[2], row[1], row[3], row[4]) for row in values
        )]
    else:
        r.rows=[list(v) for v in dict.fromkeys((row[0],) for row in values)]
    r.native={"language":"Cypher","engine":"neo4j","provenance":"executed","text":statement,"parameters":params}
    r.evidence={"columns":GRAPH_COLS,"rows":values,"query":statement,"parameters":params,
                "identity_bindings":{"source_identity":"microbiota_name","relationship_type":"association_type","target_identity":"phenotype"}}
    return r

def abundance_relation(plan,records,kind=None):
    kind=kind or TYPE[plan["relation"]]
    cols=["microbiota_name"]
    group=[f"?obs a ont:{kind}AbundanceObservation ; ont:exposure_name ?exposure ; ont:recorded_microbiota ?microbe .",
           "?microbe a ont:MicrobiotaName ; ont:microbiota_name ?microbiota_name .",in_values("exposure",plan["names"])]
    # Keep the public projection names identical to the GMQA contract.  The
    # variables are also the semantic field names used by downstream joins;
    # adding an implementation prefix here makes a correct row look like a
    # different schema to strict consumers.
    attrs=[("host_type","host_type",plan.get("host")),("alteration_type","abundance_change",plan.get("direction")),
           ("result_index","record_id",None),("evidence_reference","evidence_id",None)]
    for pred,col,value in attrs:
        if records:cols.append(col)
        if value:
            group.extend([f"?obs ont:{pred} ?{col} .",f"FILTER (?{col} = {lit(value)})"])
        elif records:
            group.append(f"OPTIONAL {{ ?obs ont:{pred} ?{col} }}")
    return Relation("查询暴露研究中记录的丰度变化",TYPE_SOURCE[kind],cols,select(cols,group))

def expression_relation(plan,records,step):
    cols=["microbiota_name","gene_symbol"] if records else ["gene_symbol","microbiota_name"]
    group=["?microbe a ont:MicrobiotaName ; ont:microbiota_name ?microbiota_name ; ont:has_expression_observation ?obs .",
           "?obs a ont:MicrobiotaGeneChangeResult ; ont:result_gene ?gene .",
           "?gene a ont:Gene ; ont:gene_symbol ?gene_symbol .",placeholder("microbiota_name",step)]
    for pred,col,value in (("microbiota_gene_host_type","host_type",plan["host"]),
        ("microbiota_gene_alteration","expression_change",plan["direction"]), ("microbiota_gene_index","record_id",None),
        ("evidence_reference","evidence_id",None)):
        if records:cols.append(col)
        if value:
            group.extend([f"?obs ont:{pred} ?{col} .",f"FILTER (?{col} = {lit(value)})"])
        elif records:
            group.append(f"OPTIONAL {{ ?obs ont:{pred} ?{col} }}")
    return Relation("查询菌与宿主基因的关联观察","mysql_observations",cols,select(cols,group),("microbiota_name",))

def pathway_relation(plan,records,step):
    if not records and not plan["ids"]:
        cols=["gene_symbol","pathway_name"]
        group=[placeholder("gene_symbol",step),"?g a ont:Gene ; ont:gene_symbol ?gene_symbol ; ont:participates_in_pathway ?p .",
               "?p ont:pathway_name ?pathway_name ."]
        return Relation("查询各基因在 KEGG 库保存的通路原文","postgresql",cols,select(cols,group),("gene_symbol",))
    cols=["gene_symbol","host_type","pathway_id","pathway_name","annotation_host_type"]
    keys=("gene_symbol","host_type")
    group=[placeholder(k,step) for k in keys]
    annotation=["?g a ont:Gene ; ont:gene_symbol ?gene_symbol ; ont:has_pathway_annotation ?annotation .",
                "?annotation a ont:KEGGPathway ; ont:pathway_id ?pathway_id ; ont:pathway_title ?pathway_name .",
                "OPTIONAL { ?annotation ont:annotation_host_type ?annotation_host_type }",
                "FILTER (!BOUND(?host_type) || ?host_type = ?annotation_host_type)"]
    if plan['ids']:annotation.append(in_values("pathway_id",plan["ids"]))
    # Annotate measured (gene, study host) pairs. Unmeasured study hosts remain NULL.
    if plan["preserve_missing"]:group.append("OPTIONAL {\n    "+"\n    ".join(annotation)+"\n  }")
    else:group.extend(annotation)
    return Relation("按基因和研究宿主核对逐条 KEGG 注释","postgresql",cols,select(cols,group),keys)

def study_chain(workflow,question,emit):
    if not workflow._ontology_enabled or config.CURRENT_DATASET!="GMQA":
        return None
    plan=plan_question(question,workflow._repair_enabled)
    if plan is None:return None
    start,follow,annotation=(plan[k] for k in ("start","follow","pathways"))
    records=plan["study_records"] or follow["relation"]=="metabolite_expression" or bool(annotation["ids"])
    # Registered views are usable only when their actual ontology is active.
    from rdflib import URIRef, RDF, OWL
    ontology=workflow.sparql_generator.ontology
    if (URIRef(NS+"has_expression_observation"),RDF.type,OWL.ObjectProperty) not in ontology:return None
    if start["relation"] in TYPE and (URIRef(NS+TYPE[start["relation"]]+"AbundanceObservation"),RDF.type,OWL.Class) not in ontology:return None
    if start["relation"] in TYPE:
        kind = resolve_abundance_kind(workflow, start)
        first = abundance_relation(start, records, kind)
    else:
        first = graph_relation(start, records)
    if follow["relation"]=="metabolite_expression":
        from .Tools.metabolite_records import metabolite_gene_query
        q=metabolite_gene_query(1)
        second=Relation("查询菌的代谢产物以及相应的基因表达关联","mysql_main",["microbiota_name","metabolite_name","gene_symbol","host_type"],q,("microbiota_name",))
    else:
        second=expression_relation(follow,records,1)
    rels=[first,second,pathway_relation(annotation,records,2)]
    emit("分解得到 "+str(len(rels))+" 个子查询")
    emit("【查询规划｜自然语言子问题】\n"+"\n".join(f"{i}. [依赖: {i-1 if i>1 else '无'}] {r.label}" for i,r in enumerate(rels,1)))
    subqueries=[];results={};routes=[];converted=[]
    for i,r in enumerate(rels,1):
        emit(f"正在处理第 {i} 个子查询")
        emit(f"第 {i} 个 SPARQL 查询生成完成")
        if r.rows is None:
            r.materialize(rels[i-2] if i>1 else None,i-1)
            if r.submitted is not None:
                emit(f"正在执行第 {i} 个查询...")
                returned=workflow.executor.execute_in_database(r.submitted,r.source,"ontop")
                r.rows=list(returned)
                r.native=getattr(returned,"native_query",None)
        results[i]=r.rows
        routes.append({"source":r.source,"adapter":"native" if r.source=="neo4j" else "ontop"})
        converted.append(r.native['text'] if r.native else "")
        detail={"id":i,"question":r.label,"display_question":r.label,
                "formal_question":r.label,"dependencies":[i-1] if i>1 else [],
                "generated_sparql":r.query,"initial_sparql":r.query,"final_sparql":r.query,
                "native_query":r.native,"native_query_status":"available" if r.native else ("skipped" if r.submitted is None else "unavailable")}
        if r.bindings is not None:detail['input_bindings']=r.bindings
        if r.submitted is not None:detail['executed_sparql']=r.submitted
        if r.evidence:detail["source_records"]=r.evidence
        subqueries.append(detail)
        emit(f"子查询 {i} 查询完成：返回 {len(r.rows)} 条记录。")
    return {"question":question,"subqueries":subqueries,"query_results":results,"converted_queries":converted,"routed_sources":routes,"degraded_subqueries":[],"query_failures":[]}

