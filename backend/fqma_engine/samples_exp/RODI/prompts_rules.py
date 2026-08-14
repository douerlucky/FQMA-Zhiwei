"""Legacy RODI profile kept as a dataset-neutral compatibility alias.

Runtime ontology and source contracts are the only allowed source of domain
terms.  The historical RODI templates and fixed-ID examples are deliberately
not available through this compatibility module.
"""

from fqma_engine.samples_exp.generic.prompts_rules import (
    QueryCheckerRules,
    QueryPlannerRules,
    QueryPlannerStructuralRetryRules,
    QueryRepairRules,
    ResultAggregation_template,
    SparQLGeneratorRules,
    SubQuerySchedulerRules,
)

__all__ = [
    "QueryCheckerRules",
    "QueryPlannerRules",
    "QueryPlannerStructuralRetryRules",
    "QueryRepairRules",
    "ResultAggregation_template",
    "SparQLGeneratorRules",
    "SubQuerySchedulerRules",
]
