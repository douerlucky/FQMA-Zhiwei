"""Offline GMQA projection-contract checks on a synthetic registered R2RML source."""
import tempfile
import unittest
from pathlib import Path

from gmqa_lineage import SourceColumns

PREFIXES = """@prefix rr: <http://www.w3.org/ns/r2rml#> .
@prefix gm: <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#> .
@prefix ex: <https://example.invalid/mapping/> .
"""

def record_map(name, rdf_type, pairs):
    triples = [f'ex:{name} rr:subjectMap [ rr:class gm:{rdf_type} ]']
    triples.extend(f'rr:predicateObjectMap [ rr:predicate gm:{prop} ; rr:objectMap [ rr:column "{col}" ] ]'
                   for prop, col in pairs)
    return ' ;\n'.join(triples) + ' .\n'


class FieldLineageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        abundance = directory / 'abundance.ttl'
        expression = directory / 'expression.ttl'
        annotation = directory / 'annotation.ttl'
        abundance.write_text(PREFIXES + record_map('study','DrugAbundanceObservation',[
            ('recorded_microbiota_name','microbiota_name'),('host_type','host_type'),
            ('result_index','record_index'),('evidence_reference','evidence_reference'),
            ('alteration_type','alteration_type')]) + record_map('legacy','DrugMicrobiotaChangeResult',[
            ('evidence_score','Evidence')]) + record_map('unrelated','FoodMicrobiotaChangeResult',[
            ('evidence_score','Confidence')]))
        expression.write_text(PREFIXES + record_map('trial','MicrobiotaGeneChangeResult',[
            ('evidence_reference','Evidence'),('microbiota_gene_index','index'),
            ('host_type','host_type'),('alteration_type','Alteration')]))
        annotation.write_text(PREFIXES + record_map('annotation','KEGGPathway',[('annotation_host_type','annotation_host')]))
        self.mapping = SourceColumns({'a':[abundance],'e':[expression],'p':[annotation]})

    def test_record_identity_and_citation(self):
        resolve=self.mapping.meaning
        self.assertEqual(resolve('a', ['DrugAbundanceObservation'],'result_index'), 'record_id')
        self.assertEqual(resolve('a', ['DrugAbundanceObservation'],'evidence_reference'), 'evidence_id')
        self.assertEqual(resolve('a', ['DrugMicrobiotaChangeResult'],'evidence_score'), 'evidence_id')
        self.assertIsNone(resolve('a', ['FoodMicrobiotaChangeResult'],'evidence_score'))
        self.assertIsNone(resolve('a', ['Drug'],'evidence_score'))

    def test_owner_and_source(self):
        resolve=self.mapping.meaning
        self.assertEqual(resolve('a',['DrugAbundanceObservation'],'alteration_type'), 'abundance_change')
        self.assertEqual(resolve('e',['MicrobiotaGeneChangeResult'],'alteration_type'), 'expression_change')
        self.assertIsNone(resolve('a',['MicrobiotaGeneChangeResult'],'alteration_type'))
        self.assertIsNone(resolve('a',['DrugAbundanceObservation','MicrobiotaGeneChangeResult'],'alteration_type'))

    def test_study_host_and_annotation_host(self):
        resolve=self.mapping.meaning
        self.assertEqual(resolve('e',['MicrobiotaGeneChangeResult'],'host_type'), 'host_type')
        self.assertEqual(resolve('p',['KEGGPathway'],'annotation_host_type'), 'annotation_host_type')
        self.assertIsNone(resolve('p',['KEGGPathway'],'host_type'))
        self.assertIsNone(resolve('e',['MicrobiotaGeneChangeResult'],'annotation_host_type'))


if __name__ == '__main__':
    unittest.main()
