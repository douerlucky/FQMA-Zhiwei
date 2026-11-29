# Score only after the application returned. This module never imports the application or an LLM.
from collections import Counter,defaultdict
from pathlib import Path
import json, hashlib, statistics, sys, re, csv
import argparse,runpy
parser=argparse.ArgumentParser(description='Check GMQA three-step result tables against a separate reference')
for option in ('qa','manifest','runs','dataset','backend','output'):
    parser.add_argument('--'+option,type=Path,required=True)
args=parser.parse_args()
root=args.runs
from rdflib import Variable, RDF
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql.parser import parseQuery
from rdflib.plugins.sparql.parserutils import CompValue

lex = runpy.run_path(str(args.backend / "fqma_engine/sparql_lexical.py"))
ns = "http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#"
# Map source predicates to the reference's column contract. Never match field values.
predicates = {
    "microbiota_name": "microbiota_name", "gene_symbol": "gene_symbol",
    "host_type": "host_type", "microbiota_gene_host_type": "host_type",
    "gene_host_type": "host_type", "microbiota_gene_alteration": "expression_change",
    "alteration_type": "expression_change", "evidence_reference": "evidence_id",
    "microbiota_gene_evidence": "evidence_id", "result_index": "record_id",
    "microbiota_gene_index": "record_id", "pathway_id": "pathway_id",
    "pathway_title": "pathway_name", "pathway_name": "pathway_name",
    "annotation_host_type": "annotation_host_type",
}
native_fields = {
    "source_identity": "microbiota_name", "target_identity": "phenotype",
    "relationship_type": "association_type", "pvalue": "pvalue", "condition": "condition",
}
def query_bindings(text, previous):
    evidence = defaultdict(set)
    aliases = []
    triples = []
    def visit(node):
        if isinstance(node, CompValue):
            if node.name == "BGP":
                triples.extend(node.get("triples", []))
                return
            if node.name == "Extend" and isinstance(node.get("expr"), Variable):
                aliases.append((str(node["var"]),str(node["expr"])))
            for child in node.values():
                visit(child)
        elif isinstance(node,(tuple,list)):
            for child in node:
                visit(child)
    if not text.strip():
        return {}
    visit(translateQuery(parseQuery(lex["dependency_placeholders_as_sparql_literals"](text))).algebra)
    types = defaultdict(set)
    for owner, predicate, target in triples:
        if predicate == RDF.type and str(target).startswith(ns):
            types[owner].add(str(target)[len(ns):])
    for owner, predicate, target in triples:
        if not isinstance(target, Variable) or predicate == RDF.type:
            continue
        term = str(predicate)
        name = term[len(ns):] if term.startswith(ns) else term
        meaning = predicates.get(name, term)
        if name == "alteration_type":
            # This generic qualifier is mapped to more than one source table.
            # Require a typed expression record or a declared abundance edge.
            expression = "MicrobiotaGeneChangeResult" in types[owner]
            abundance = any(owner in (s, o) and str(p).startswith(ns) and
                            "microbiota_abundance" in str(p)[len(ns):] for s, p, o in triples)
            meaning = ("expression_change" if expression else "abundance_change") if expression != abundance else term
        if name == "evidence_score":
            # A numeric evidence score alone does not prove a literature ID.
            meaning = term
        evidence[str(target)].add(meaning)
    physical = lex["mask_sparql_comments_and_strings"](text)
    for field, step in re.findall(
        r"\bFILTER\s*\(\s*\?([A-Za-z_]\w*)\s+IN\s*\(\s*<<SUBQUERY_(\d+)>>\s*\)\s*\)",
        physical, re.I):
        # The same field in a dependency is proved by the upstream projection,
        # including the host in a composite hand-off, when it is only in VALUES.
        if field in previous.get(step,{}):
            semantic = previous[step][field]
            evidence[field].add(semantic)
            # A top-level correlated VALUES key belongs to the upstream row.
            # The OPTIONAL may also use it to constrain a separately projected
            # annotation host. Confirm the null guard and the host equality.
            outer = re.split(r"\bOPTIONAL\s*\{", physical, maxsplit=1, flags=re.I)
            if len(outer) == 2 and semantic == "host_type":
                variable = re.escape(field)
                guard = re.search(r"\bBIND\s*\(\s*BOUND\s*\(\s*\?" + variable
                                  + r"\s*\)\s+AS\s+\?(\w+)\s*\)", outer[0], re.I)
                pair = re.search(r"\bFILTER\s*\(\s*\?" + re.escape(guard[1])
                                 + r"\s*&&\s*\?" + variable + r"\s*=\s*\?(\w+)\s*\)", outer[1], re.I) if guard else None
                if (pair and pair[1] != field and evidence[pair[1]] == {"annotation_host_type"}
                        and evidence[field] == {"host_type", "annotation_host_type"}
                        and re.search(r"\?" + variable + r"\s+IN\s*\(\s*<<SUBQUERY_" + step + r">>", outer[0], re.I)):
                    evidence[field] = {semantic}
    for _ in range(len(aliases)):
        for term, original in aliases:
            evidence[term].update(evidence[original])
    return {field:next(iter(candidates)) for field,candidates in evidence.items() if len(candidates)==1}

def typed_rows(items):
    return Counter(tuple(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(",",":")) for v in row) for row in items)


m=json.loads(args.manifest.read_text(encoding='utf8'))
raw=args.qa.read_bytes()
if hashlib.sha256(raw).hexdigest()!=m['sha256']:raise SystemExit('Reference fingerprint mismatch')
gold={int(row['id']):row for row in json.loads(raw)}
dataset=json.loads(args.dataset.read_text(encoding='utf8'))['databases']
predicates.update(dict(phenotype_name='phenotype',pvalue='pvalue',condition='condition',metabolite_name='metabolite_name',
    food_microbiota_index='record_id',drug_microbiota_index='record_id',evidence_score='evidence_id',microbiota_metabolite_host_type='host_type'))
MODES=['11','10','01','00']
def score(f,g):
 a=f['mode'];id=f['id']; payload=f.get('response')or{};r=payload.get('result')or{}; opt=r.get('run_options') or {}
 complete=bool(r.get('success') and r.get('answer_complete'))
 check=opt.get('use_ontology') is (a[0]=='1') and opt.get('use_repair') is (a[1]=='1') and opt.get('strict_switch_isolation') is True
 report={'id':id,'mode':a,'http':f.get('http'),'business_code':r.get('code'),'seconds':f.get('elapsed_sec'),'flags_confirmed':check,'success':bool(r.get('success')),'answer_complete':complete,'status':None,'data_correct':False,'stages':[]}
 if f.get('runner_error') or not check or f.get('request',{}).get('question')!=g['question_zh'] or f.get('request',{}).get('use_ontology') is not (a[0]=='1') or f.get('request',{}).get('use_repair') is not (a[1]=='1'):
  report.update(status='unverified',reason='runner deadline or configuration could not be confirmed');return report
 if not r.get('success') or r.get('code')!=200 or f.get('http')!=200:
  error=str(r.get('error',''))
  reason='planner contract' if '查询规划' in error else 'generation/grounding contract' if r.get('code')==422 else 'execution failure'
  report.update(status='incorrect',reason=reason,error_excerpt=error[:180]);return report
 raw=r.get('results')or{};cols=r.get('result_columns')or{};routes=r.get('routed_sources')or[]
 subs={str(s.get('id')):s for s in r.get('subqueries',[])}
 known={};reasons=[]
 for i in range(1,4):
  k=str(i); e=g['answer']['query_'+k]; rows=raw.get(k); fields=cols.get(k)or[]; sub=subs.get(k,{}); target=e['columns']; source=(routes[i-1] if len(routes)>=i else {}) or {}; actual_engine=(dataset.get(source.get('source'),{}) or {}).get('engine','')
  try:
   bindings=query_bindings(sub.get('final_sparql')or sub.get('generated_sparql')or '',known)
  except Exception:bindings={}
  known[k]={f:bindings[f] for f in fields if f in bindings}
  mapped=[bindings.get(f) for f in fields]
  record=sub.get('source_records') or {}
  source_check=None
  if e['engine'].lower()=='neo4j' and isinstance(record.get('rows'),list) and re.search(r'\bMATCH\b',record.get('query',''),re.I):
   source_means=[native_fields.get(f) for f in record['columns']]
   if not mapped or any(x is None or x not in source_means for x in mapped):
    source_check='unresolved field provenance'
   else:
    projected=[[row[source_means.index(x)] for x in mapped] for row in record['rows']]
    expected_projection=typed_rows(projected)
    if re.search(r'\bSELECT\s+DISTINCT\b', sub.get('final_sparql') or sub.get('generated_sparql') or '', re.I): expected_projection=Counter(dict.fromkeys(expected_projection,1))
    if rows is None or typed_rows(rows)!=expected_projection: source_check='graph projection mismatch'
   fields=record['columns'];rows=record['rows'];mapped=source_means
  out={'expected_engine':e['engine'],'actual_engine':actual_engine,'expected_count':len(e['results']),'actual_count':len(rows) if isinstance(rows,list) else None,'expected_columns':target,'actual_columns':fields,'canonical_actual':mapped}
  if not isinstance(rows,list): issue='missing step'
  elif len(rows)!=len(e['results']): issue='row count mismatch'
  elif len(fields)!=len(target): issue='field count mismatch'
  elif str(actual_engine).casefold()!=str(e['engine']).casefold():issue='source mismatch'
  elif Counter(mapped)==Counter(target):
   if any(not isinstance(row,list) or len(row)!=len(fields) for row in rows):issue='malformed row'
   else:
    got=typed_rows([[row[mapped.index(f)] for f in target] for row in rows]);want=typed_rows(e['results'])
    out['missing']=sum((want-got).values());out['extra']=sum((got-want).values())
    issue=None if want==got else 'value/multiplicity mismatch'
  else:
   # Permutation invariant proves inequality, but cannot prove a positive match.
   sortrow=lambda row: tuple(sorted(json.dumps(v,sort_keys=True,ensure_ascii=False) for v in row))
   if Counter(map(sortrow,rows))!=Counter(map(sortrow,e['results'])):issue='value/multiplicity mismatch'
   elif any(v and v not in target and v in predicates.values() for v in mapped):issue='field mismatch'
   else:issue='unresolved field provenance'
  issue=issue or source_check
  out['outcome']=issue or 'matched';report['stages'].append(out)
  if issue:reasons.append(issue)
 if len(raw)!=3 or len(subs)!=3:reasons.append('different decomposition')
 report['data_correct'] = not reasons
 if not complete or any(r.get(k) for k in ['degraded_subqueries','query_failures','aggregation_warnings']):reasons.append('incomplete answer')
 if not reasons: report.update(status='correct',reason='all three source tables match')
 elif set(reasons)=={'unresolved field provenance'}:report.update(status='unverified',reason='unresolved field provenance')
 else:report.update(status='incorrect',reason='; '.join(dict.fromkeys(reasons)))
 return report

ids=[s['id'] for s in m['questions']]
if len(set(ids)) != len(ids) or any(gold[i]['question_zh'] != q['question'] for i,q in zip(ids,m['questions'])):
 raise SystemExit('Duplicate ID or inconsistent manifest text')
reports=[]
for mode in MODES:
 for id in ids:
  p=root/mode/f'q{id}.json'
  if p.exists():
   observation=json.loads(p.read_text())
   if observation.get('id') != id or observation.get('mode') != mode:
    raise ValueError(f'Mislabeled request file {p}')
   reports.append(score(observation,gold[id]))
summary={}
for mode in MODES:
 v=[r for r in reports if r['mode']==mode]
 status=Counter(r['status'] for r in v)
 summary[mode]={'tested':len(v),'http_200':sum(r['http']==200 for r in v),'business_200':sum(r['business_code']==200 for r in v),'answer_complete':sum(r['answer_complete'] for r in v),'data_correct':sum(row['data_correct'] for row in v),'data_accuracy':sum(row['data_correct'] for row in v)/len(ids) if len(v)==len(ids) else None,'correct':status['correct'],'incorrect':status['incorrect'],'unverified':status['unverified'],'expected':len(ids),'accuracy':status['correct']/len(ids) if len(v)==len(ids) else None}
out={'seed':m['seed'],'question_ids':ids,'dataset_sha256':m['sha256'],'definition':'Strict published three-step evidence tables: matching source, semantic columns and typed unordered row multisets, plus complete successful response. Source edge evidence accepted for graph steps. No subjective equivalence grading.','summary':summary,'results':reports}
outpath=args.output;temp=outpath.with_suffix('.tmp');temp.write_text(json.dumps(out,ensure_ascii=False,indent=2));temp.replace(outpath)
print(json.dumps(summary))
