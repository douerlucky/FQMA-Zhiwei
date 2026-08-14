"""Representative few-shots derived from the 364-question GMQA gold set.

Examples retain question/gold-query constraints and ontology-level structure,
but omit result rows and answer lists. Strict isolation does not load them;
the normal GMQA profile uses them as explicitly authorised prompt engineering.
"""

FEW_SHOT_SOURCE_IDS = ("2", "12", "79", "36", "100", "128", "348")

# Audit metadata only; insertion follows ``FEW_SHOT_SOURCE_IDS`` order and is
# never selected by the current question ID.
FEW_SHOT_COVERAGE = {
    "2": "direct qualitative graph relation without an invented numeric threshold",
    "12": "reified association with numeric range and experimental condition",
    "79": "same-source microbiota-metabolite-gene bridge followed by a cross-source pathway filter",
    "36": "same-source metabolite bridge when metabolites and linked gene-pathway networks are jointly requested",
    "100": "food intervention followed by an opposite-direction gene relation",
    "128": "drug intervention followed by a promoting gene relation",
    "348": "host-scoped disorder change with explicit abundance direction",
}


QueryPlannerSamplesList = [
    """

【GMQA 金标 few-shot｜ID 2｜仅示范结构，不含结果行】
问题：What are the genes and metabolic pathways regulating Clostridium, Lactobacillus, and Oscillibacter populations significantly associated with swine feeding efficiency?
1. [依赖: 无] [展示问题: Which of the named microbial populations are significantly associated with swine feeding efficiency?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:MicrobiotaName -> ont:correlatedwith_feed_efficiency -> ont:FeedEfficiency；仅在题目点名的微生物中筛选，不臆造 p 值阈值]
2. [依赖: 1] [展示问题: Which genes regulate the microbial populations found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:Gene -> ont:regulates_microbiota_abundance -> ont:MicrobiotaName；约束 ont:MicrobiotaName 为第1步结果]
3. [依赖: 2] [展示问题: Which metabolic pathways do the genes found in the previous step participate in?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果]
""",
    """

【GMQA 金标 few-shot｜ID 12｜仅示范结构，不含结果行】
问题：Under the 'Fattening phase: Unmedicated feed/Antibiotics+zinc oxide' regimen, which microbial populations show marginal associations (0.2<p<0.21) with swine feeding efficiency, and what are their regulatory genes and metabolic pathways?
1. [依赖: 无] [展示问题: Under the stated feeding regimen, which microbial populations have a marginal association with feeding efficiency in the specified p-value range?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:MicrobiotaName -> ont:has_phenotype_association -> ont:PhenotypeAssociation；使用 ont:pvalue 筛选 0.2<p<0.21，并使用 ont:condition 保留完整条件 "Fattening phase: Unmedicated feed/Antibiotics+zinc oxide"]
2. [依赖: 1] [展示问题: Which genes regulate the microbial populations found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:Gene -> ont:regulates_microbiota_abundance -> ont:MicrobiotaName；约束 ont:MicrobiotaName 为第1步结果]
3. [依赖: 2] [展示问题: Which metabolic pathways do those regulatory genes participate in?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果]
""",
    """

【GMQA 金标 few-shot｜ID 79｜仅示范结构，不含结果行】
问题：Which microbial groups among Dorea, Eubacterium, and Bacteroides are significantly associated with swine feeding efficiency, and which genes are linked to the metabolites produced by these microbes, with these genes being enriched in the pathways: hsa04060 Cytokine-cytokine receptor interaction, hsa04061 Viral protein interaction with cytokine and cytokine receptor, hsa04062 Chemokine signaling pathway, hsa01521 EGFR tyrosine kinase inhibitor resistance, mmu01521 EGFR tyrosine kinase inhibitor resistance, hsa04066 HIF-1 signaling pathway, hsa01524 Platinum drug resistance, mmu04152 AMPK signaling pathway, mmu04010 MAPK signaling pathway, mmu00220 Arginine biosynthesis, hsa04659 Th17 cell differentiation, mmu04714 Thermogenesis?
1. [依赖: 无] [展示问题: Which of Dorea, Eubacterium, and Bacteroides are significantly associated with swine feeding efficiency?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:MicrobiotaName -> ont:correlatedwith_feed_efficiency -> ont:FeedEfficiency；仅在题目点名的三个微生物中筛选]
2. [依赖: 1] [展示问题: Which genes are linked to metabolites produced by the microbial groups found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:MicrobiotaName -> ont:generates_metabolite -> ont:Metabolite 与 ont:Metabolite -> ont:changes_gene_expression_by_metabolite -> ont:Gene；物理能力证明两条边在同一关系源可联结，因此 ont:Metabolite 只作内部桥接，保留基因与上游微生物配对]
3. [依赖: 2] [展示问题: Which of the specified pathways contain the genes found in the previous step?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果，并保留题目给出的 hsa04060, hsa04061, hsa04062, hsa01521, mmu01521, hsa04066, hsa01524, mmu04152, mmu04010, mmu00220, hsa04659, mmu04714 通路代码筛选]
""",
    """

【GMQA 金标 few-shot｜ID 36｜仅示范结构，不含结果行】
问题：Which microbial populations in Clostridium, Lactobacillus, and Oscillibacter are significantly associated with swine feeding efficiency, and what are their key metabolites, linked genes, and metabolic pathways?
1. [依赖: 无] [展示问题: Which named microbial populations are significantly associated with swine feeding efficiency?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:MicrobiotaName -> ont:correlatedwith_feed_efficiency -> ont:FeedEfficiency；仅在题目点名的微生物中筛选，不臆造 p 值或 condition]
2. [依赖: 1] [展示问题: Which metabolites and linked genes are associated with the microbial populations found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:MicrobiotaName -> ont:generates_metabolite -> ont:Metabolite 与 ont:Metabolite -> ont:changes_gene_expression_by_metabolite -> ont:Gene；“metabolites, linked genes”表示 ont:Metabolite 是内部语义桥，且物理能力证明两条边可在同一关系源联结，一步返回基因与上游微生物配对]
3. [依赖: 2] [展示问题: Which metabolic pathways do the linked genes participate in?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果并保留基因配对]
""",
    """

【GMQA 金标 few-shot｜ID 100｜仅示范结构，不含结果行】
问题：Which host genes can suppress the proliferation of specific gut microbiota induced by a ketogenic diet through their expression, and which metabolic pathways do these genes participate in?
1. [依赖: 无] [展示问题: Which gut microbiota increase after the ketogenic-diet intervention?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:Food -> ont:increases_microbiota_abundance_by_food -> ont:MicrobiotaName；仅使用题目给出的 ketogenic diet 作为 ont:Food 筛选起点]
2. [依赖: 1] [展示问题: Which host genes can reduce the abundance of the microbiota found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:Gene -> ont:decreases_microbiota_abundance -> ont:MicrobiotaName；约束 ont:MicrobiotaName 为第1步结果]
3. [依赖: 2] [展示问题: Which metabolic pathways do those host genes participate in?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果]
""",
    """

【GMQA 金标 few-shot｜ID 128｜仅示范结构，不含结果行】
问题：Which host genes can upregulate the proliferation of specific gut microbiota induced by Metformin through their expression, and which glucose metabolism-microbiota co-regulatory pathways are transcriptionally activated by these genes?
1. [依赖: 无] [展示问题: Which gut microbiota increase after Metformin treatment?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:Drug -> ont:increases_microbiota_abundance_by_drug -> ont:MicrobiotaName；仅使用题目给出的 Metformin 作为 ont:Drug 筛选起点]
2. [依赖: 1] [展示问题: Which host genes can increase the abundance of the microbiota found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:Gene -> ont:increases_microbiota_abundance -> ont:MicrobiotaName；约束 ont:MicrobiotaName 为第1步结果]
3. [依赖: 2] [展示问题: Which glucose-metabolism and microbiota co-regulatory pathways involve those genes?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果]
""",
    """

【GMQA 金标 few-shot｜ID 348｜仅示范结构，不含结果行】
问题：In human hosts, which gut microbiota show significantly decreased abundance under Parkinson's Disease? Which key host gene expression changes are associated with the reduction of these microbiota, and what major metabolic pathways are these genes involved in?
1. [依赖: 无] [展示问题: In human hosts with Parkinson's Disease, which gut microbiota show decreased abundance?] [机器计划: 返回 ont:MicrobiotaName；遍历 ont:Disorder -> ont:changes_microbiota_abundance_by_disorder -> ont:MicrobiotaName；按题目给出的完整疾病名、human 宿主和 decrease 方向筛选]
2. [依赖: 1] [展示问题: Which host genes are associated with reducing the microbiota found in the previous step?] [机器计划: 返回 ont:Gene；遍历 ont:Gene -> ont:decreases_microbiota_abundance -> ont:MicrobiotaName；约束 ont:MicrobiotaName 为第1步结果]
3. [依赖: 2] [展示问题: Which major metabolic pathways involve those host genes?] [机器计划: 返回 ont:KEGGPathway；遍历 ont:Gene -> ont:participates_in_pathway -> ont:KEGGPathway；约束 ont:Gene 为第2步结果]
""",
]


# Double braces escape ``PromptTemplate.format`` and must remain doubled.
SparQLGeneratorSamplesList = [
    """

【GMQA 金标 SPARQL few-shot｜ID 2 / query_1｜不含结果行】
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?microbiota_name WHERE {{
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
  ?microbiota ont:correlatedwith_feed_efficiency ?feed_efficiency .
  ?feed_efficiency rdf:type ont:FeedEfficiency .
  FILTER (?microbiota_name IN ("Clostridium", "Lactobacillus", "Oscillibacter"))
}}
```
""",
    """

【GMQA 金标 SPARQL few-shot｜ID 12 / query_1｜不含结果行】
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?microbiota_name ?pvalue ?condition WHERE {{
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
  ?microbiota ont:has_phenotype_association ?association .
  ?association rdf:type ont:PhenotypeAssociation .
  ?association ont:pvalue ?pvalue .
  ?association ont:condition ?condition .
  FILTER (?pvalue > 0.2 && ?pvalue < 0.21)
  FILTER (?condition = "Fattening, Unmedicated feed formula / Antibiotics and zinc oxide")
}}
```
""",
    """

【GMQA 金标 SPARQL few-shot｜ID 79 / query_2-3｜不含结果行】
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?gene_symbol ?microbiota_name WHERE {{
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
  ?microbiota ont:generates_metabolite ?metabolite .
  ?metabolite rdf:type ont:Metabolite .
  ?metabolite ont:changes_gene_expression_by_metabolite ?gene .
  ?gene rdf:type ont:Gene .
  ?gene ont:gene_symbol ?gene_symbol .
  FILTER (?microbiota_name IN (<<SUBQUERY_1>>))
}}
```
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?pathway_name ?gene_symbol WHERE {{
  ?gene rdf:type ont:Gene .
  ?gene ont:gene_symbol ?gene_symbol .
  ?gene ont:participates_in_pathway ?pathway .
  ?pathway rdf:type ont:KEGGPathway .
  ?pathway ont:pathway_name ?pathway_name .
  FILTER (?gene_symbol IN (<<SUBQUERY_2>>))
  FILTER (
    CONTAINS(?pathway_name, "hsa04060") || CONTAINS(?pathway_name, "hsa04061") ||
    CONTAINS(?pathway_name, "hsa04062") || CONTAINS(?pathway_name, "hsa01521") ||
    CONTAINS(?pathway_name, "mmu01521") || CONTAINS(?pathway_name, "hsa04066") ||
    CONTAINS(?pathway_name, "hsa01524") || CONTAINS(?pathway_name, "mmu04152") ||
    CONTAINS(?pathway_name, "mmu04010") || CONTAINS(?pathway_name, "mmu00220") ||
    CONTAINS(?pathway_name, "hsa04659") || CONTAINS(?pathway_name, "mmu04714")
  )
}}
```
""",
    """

【GMQA 金标 SPARQL few-shot｜ID 100 / query_1-2｜不含结果行】
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?microbiota_name WHERE {{
  ?food rdf:type ont:Food .
  ?food ont:food_name "ketogenic diet" .
  ?food ont:increases_microbiota_abundance_by_food ?microbiota .
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
}}
```
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?gene_symbol ?microbiota_name WHERE {{
  ?gene rdf:type ont:Gene .
  ?gene ont:gene_symbol ?gene_symbol .
  ?gene ont:decreases_microbiota_abundance ?microbiota .
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
  FILTER (?microbiota_name IN (<<SUBQUERY_1>>))
}}
```
""",
    """

【GMQA 金标 SPARQL few-shot｜ID 128 / query_1-2｜不含结果行】
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?microbiota_name WHERE {{
  ?drug rdf:type ont:Drug .
  ?drug ont:drug_name "Metformin" .
  ?drug ont:increases_microbiota_abundance_by_drug ?microbiota .
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
}}
```
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?gene_symbol ?microbiota_name WHERE {{
  ?gene rdf:type ont:Gene .
  ?gene ont:gene_symbol ?gene_symbol .
  ?gene ont:increases_microbiota_abundance ?microbiota .
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
  FILTER (?microbiota_name IN (<<SUBQUERY_1>>))
}}
```
""",
    """

【GMQA 金标 SPARQL few-shot｜ID 348 / query_1｜不含结果行】
```sparql
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX ont: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#>
SELECT DISTINCT ?microbiota_name WHERE {{
  ?disorder rdf:type ont:Disorder .
  ?disorder ont:disorder_name "Parkinson's disease" .
  ?disorder ont:host_type "human" .
  ?disorder ont:alteration_type "decrease" .
  ?disorder ont:changes_microbiota_abundance_by_disorder ?microbiota .
  ?microbiota rdf:type ont:MicrobiotaName .
  ?microbiota ont:microbiota_name ?microbiota_name .
}}
```
""",
]


# GMQA gold has no failed/corrected SPARQL pairs, so no repair examples exist.
SPARQLRepairSampleList = []
