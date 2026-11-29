"""Mapping-grounded candidates for zero-result semantic repair.

The module never knows a benchmark question, entity, database table, or answer.
It reads the active OWL plus the active R2RML files, finds entity paths with the
same target type as a failed path, and asks the caller to verify them against
the real source before using one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable, Sequence

from rdflib import Graph, Namespace, OWL, RDF, RDFS, URIRef, XSD
from rdflib.collection import Collection
from fqma_engine.sparql_lexical import mask_sparql_comments_and_strings


RR = Namespace("http://www.w3.org/ns/r2rml#")


@dataclass(frozen=True)
class EntityPath:
    """A subject label and outgoing relation exposed by one R2RML TriplesMap."""

    source_key: str
    class_uri: URIRef
    label_predicate: URIRef
    relation_predicate: URIRef
    # Properties exposed by this *same* TriplesMap.  A candidate may only keep
    # constraints that the selected mapping can actually express; otherwise
    # Ontop quite correctly returns an empty result for an unbound predicate.
    mapped_predicates: frozenset[URIRef]


@dataclass(frozen=True)
class QueryEntityBinding:
    """The entity portion of a generated SPARQL query that returned zero rows."""

    subject: str
    class_token: str
    class_uri: URIRef
    label_token: str
    label_uri: URIRef
    label_variable: str
    relation_token: str
    relation_uri: URIRef
    target: str
    target_class_uri: URIRef | None
    literal: str
    prefixes: dict[str, str]


@dataclass(frozen=True)
class MappingRepairCandidate:
    """A data-confirmed alternative. The workflow still executes it to verify."""
    source_key: str
    sparql: str
    evidence: str
    # Structural/OWL preference.  The workflow applies it only after the
    # complete candidate has executed successfully against the real source.
    score: int = 0
    # Deliberate constraint relaxation is a separate, fail-closed repair
    # class.  Ordinary entity/path candidates leave both fields at their
    # defaults, so a caller cannot accidentally authorize clause deletion by
    # routing an unrelated candidate through the relaxation verifier.
    relaxation_kind: str = ""
    removed_constraints: int = 0
    # Literal canonicalisation is not a relaxation: one mapped qualifier is
    # replaced by a source value with the same user-visible lexical meaning.
    # The workflow does not trust this marker; it independently reconstructs
    # the exact one-condition edit before executing the complete query.
    normalization_kind: str = ""


@dataclass(frozen=True)
class DatatypeLiteralConstraint:
    """One removable, syntactically isolated datatype literal condition."""

    subject: str
    predicate: URIRef
    literal: str
    spans: tuple[tuple[int, int], ...]
    prefixes: dict[str, str]
    # A projected property variable is answer-bearing and must remain bound.
    # In that safe form ``spans`` removes only the equality FILTER for value
    # discovery, while ``literal_span`` permits an exact literal replacement
    # without deleting the triple or SELECT projection.
    binding_variable: str = ""
    literal_span: tuple[int, int] | None = None


@dataclass(frozen=True)
class DirectionContainsConstraint:
    """One isolated same-variable OR of direction substring aliases."""

    subject: str
    predicate: URIRef
    variable: str
    literals: tuple[str, ...]
    spans: tuple[tuple[int, int], ...]
    prefixes: dict[str, str]


@dataclass(frozen=True)
class ProjectedIdentityContainsConstraint:
    """One standalone substring filter on a projected entity identity label."""

    subject: str
    predicate: URIRef
    variable: str
    literal: str
    span: tuple[int, int]
    prefixes: dict[str, str]


@dataclass(frozen=True)
class MappingPropertyGroup:
    """Properties co-exposed for one R2RML virtual entity identity.

    Several R2RML TriplesMaps may legally materialize properties of the same
    resource through an identical subject IRI template (for example, a label
    from a table and a derived identifier from a SQL view).  Grouping at that
    virtual-identity level is still much narrower than a source-wide predicate
    index, and keeps a repair tied to the entity that the Mapping declares.
    """

    source_key: str
    class_uri: URIRef | None
    predicates: frozenset[URIRef]
    # A datatype predicate is an identity only when its mapped source column
    # is part of this virtual entity's URI template.  This lets Rule 6 carry
    # a stable readable identifier across databases without guessing field
    # names from a benchmark.
    identity_predicates: frozenset[URIRef]


@dataclass(frozen=True)
class NativePropertyGroup:
    """One physical Neo4j node identity declared by ``native_schema``.

    This is intentionally separate from :class:`MappingPropertyGroup`:
    Neo4j is a native property graph and must never be represented as an
    R2RML TriplesMap.  RDF terms here are compiler aliases for a validated
    physical label/property contract.
    """

    source_key: str
    class_uri: URIRef
    predicates: frozenset[URIRef]
    identity_predicates: frozenset[URIRef]
    source_predicates: frozenset[URIRef]


class MappingGroundedRepair:
    """Derive safe entity-path alternatives from the current ontology and mappings."""

    def __init__(
        self,
        ontology_path: str,
        ttl_files: dict[str, str | list[str]],
        *,
        native_schemas: dict[str, dict] | None = None,
    ):
        self.ontology = Graph()
        suffix = Path(ontology_path).suffix.lower()
        self.ontology.parse(ontology_path, format="turtle" if suffix == ".ttl" else "xml")
        self.domains = self._property_constraints(RDFS.domain)
        self.ranges = self._property_constraints(RDFS.range)
        self.datatype_properties = {
            property_uri
            for property_uri in self.ontology.subjects(RDF.type, OWL.DatatypeProperty)
            if isinstance(property_uri, URIRef)
        }
        self.class_key_properties = self._class_key_properties()
        self.relation_text = self._relation_annotations()
        self.mapping_property_groups = self._load_mapping_property_groups(ttl_files)
        self.partial_match_predicates = self._load_partial_match_predicates(
            ttl_files
        )
        self.native_property_groups = self._load_native_property_groups(
            native_schemas or {}
        )
        self.paths = self._entity_paths_from_property_groups()

    def _property_constraints(self, predicate: URIRef) -> dict[URIRef, set[URIRef]]:
        result: dict[URIRef, set[URIRef]] = {}
        for prop, _, value in self.ontology.triples((None, predicate, None)):
            if isinstance(prop, URIRef) and isinstance(value, URIRef):
                result.setdefault(prop, set()).add(value)
        return result

    def _relation_annotations(self) -> dict[URIRef, str]:
        """Collect relation local names and ordinary labels only.

        Direction selection below must be grounded in the active ontology, not
        a project-specific list of predicates.  Free-form comments are
        excluded because they may contain imperative prompt-like prose.
        """
        result: dict[URIRef, str] = {}
        for relation in self.ontology.subjects(RDF.type, OWL.ObjectProperty):
            if not isinstance(relation, URIRef):
                continue
            fragments = [str(relation).rsplit("#", 1)[-1].rsplit("/", 1)[-1]]
            fragments.extend(str(item) for item in self.ontology.objects(relation, RDFS.label))
            result[relation] = " ".join(fragments).lower()
        return result

    def _class_key_properties(self) -> dict[URIRef, set[URIRef]]:
        """Read OWL ``hasKey`` declarations as formal identity evidence."""
        result: dict[URIRef, set[URIRef]] = {}
        for class_uri, key_list in self.ontology.subject_objects(OWL.hasKey):
            if not isinstance(class_uri, URIRef):
                continue
            try:
                members = Collection(self.ontology, key_list)
            except Exception:
                continue
            keys = {member for member in members if isinstance(member, URIRef)}
            if keys:
                result.setdefault(class_uri, set()).update(keys)
        return result

    @staticmethod
    def _direction_signals(text: str) -> set[str]:
        """Return every direction expressed by ordinary language.

        Keeping the set lets a dependency-aware caller distinguish an
        upstream descriptor (``increased entities``) from a current action
        (``genes that suppress them``).  A caller without formal dependency
        evidence must still treat both signals as ambiguous.
        """
        normalized = (text or "").lower()
        strong_increase_terms = (
            "increase", "increas", "upregulat", "promot", "induc", "elevat", "higher",
            "增加", "上升", "上调", "升高", "促进", "提高",
        )
        strong_decrease_terms = (
            "decrease", "decreas", "downregulat", "suppress", "inhibit", "lower",
            "reduc", "declin", "减少", "下降", "下调", "降低", "抑制",
        )
        weak_increase_terms = ("growth", "proliferat", "生长", "增殖")
        signals: set[str] = set()
        if any(item in normalized for item in strong_increase_terms):
            signals.add("increase")
        if any(item in normalized for item in strong_decrease_terms):
            signals.add("decrease")
        # Growth/proliferation names a process.  It is increase evidence only
        # in the absence of a strong action, so "suppress growth" is decrease.
        if not signals and any(item in normalized for item in weak_increase_terms):
            signals.add("increase")
        return signals

    @classmethod
    def _direction_signal(cls, text: str) -> str | None:
        """Return one unambiguous general-language direction.

        These are ordinary English/Chinese action words rather than entity,
        table, property, or benchmark-specific vocabulary.  The resulting
        signal is used only to *remove an opposite OWL relation candidate*;
        when the question has no direction we keep all candidates and fail
        closed on ambiguity.
        """
        signals = cls._direction_signals(text)
        return next(iter(signals)) if len(signals) == 1 else None

    @staticmethod
    def direction_context_before_enumeration(text: str) -> str:
        """Exclude colon-introduced title/value lists from relation polarity.

        Technical questions often append pathway, product, or category names
        after a colon.  Direction words inside those proper names must not
        refine a relation stated in the preceding clause.  This is punctuation
        scoping only; it knows no entity or dataset vocabulary.
        """
        return re.split(r"[:：]", text or "", maxsplit=1)[0]

    @classmethod
    def _literal_local_context(cls, text: str, literal: str) -> str:
        """Return the nearby clause fragment that assigns a literal its role.

        A multi-step question can legitimately contain opposite directions in
        different clauses.  Scoring an entity-path repair from the whole root
        question can therefore leak a later relation back into the current
        entity.  Anchor the context on the failed query's own literal and keep
        only a small lexical window around it.  The window is grammatical
        evidence from this request, not a domain vocabulary.
        """
        source = text or ""
        if not source or not literal:
            return ""
        anchors = [
            literal,
            re.sub(r"\s*\([^()]{1,40}\)\s*$", "", literal).strip(),
        ]
        start = -1
        end = -1
        lowered = source.casefold()
        for anchor in anchors:
            if not anchor:
                continue
            candidate_start = lowered.find(anchor.casefold())
            if candidate_start >= 0:
                start = candidate_start
                end = candidate_start + len(anchor)
                break
        if start < 0:
            return ""

        # Six preceding words retain the relation head in constructions such
        # as "... proliferation ... induced by <entity>" while excluding an
        # earlier clause subject.  Four following words cover short postposed
        # qualifiers without reaching a later coordinated relation.
        words = list(re.finditer(r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*", source))
        before = [match for match in words if match.end() <= start]
        after = [match for match in words if match.start() >= end]
        window_start = before[-6].start() if len(before) >= 6 else (
            before[0].start() if before else start
        )
        window_end = after[3].end() if len(after) >= 4 else (
            after[-1].end() if after else end
        )
        # The word-window above is intentionally good for whitespace-delimited
        # languages, but a Chinese clause surrounding an English biomedical
        # name has no separate ``after`` words.  In that common form the
        # window used to stop exactly at the entity literal and miss an
        # explicit phrase such as "丰度升高".  Extend only to the local
        # punctuation-bounded CJK clause; the grammatical boundary below still
        # cuts before a coordinated downstream request (for example "能否…").
        nearby = source[max(0, start - 48):min(len(source), end + 64)]
        if re.search(r"[\u3400-\u9fff]", nearby):
            clause_start = max(
                source.rfind(mark, max(0, start - 48), start)
                for mark in ("。", "！", "？", "；", ";", "!", "?")
            )
            if clause_start >= 0:
                clause_start += 1
            else:
                clause_start = max(0, start - 48)
            window_start = min(window_start, clause_start)
            window_end = max(window_end, min(len(source), end + 64))
        # Do not let a literal's upstream clause swallow the next requested
        # relation.  In ``... in X can be reduced ...`` the modal starts a new
        # predicate whose direction belongs to the downstream step.  The
        # boundary is ordinary grammar only; it contains no schema, entity or
        # benchmark vocabulary.  Punctuation is an equivalent hard boundary.
        boundary = re.search(
            r"[,;?!\uff0c\uff1b\uff01\uff1f]|"
            r"\b(?:can|could|may|might|must|shall|should|will|would|"
            r"who|which|whose|that)\b|(?:\u53ef\u4ee5|\u80fd\u591f|\u80fd|\u53ef|\u5e76\u4e14|\u800c)",
            source[end:window_end],
            re.IGNORECASE,
        )
        if boundary is not None:
            window_end = end + boundary.start()
        return source[window_start:window_end]

    @classmethod
    def direction_context_without_upstream_literals(
        cls,
        question: str,
        upstream_texts: Sequence[str],
    ) -> str:
        """Mask direction clauses already assigned to upstream literal inputs.

        Multi-step questions can state opposite changes in adjacent clauses.
        A downstream qualifier must not borrow the direction attached to an
        upstream intervention literal.  Literal values are read only from the
        already generated upstream SPARQL and must also occur verbatim in the
        current root question.  Their small grammatical windows are replaced
        with whitespace, leaving the downstream request text available for a
        direction check without introducing any entity or benchmark lexicon.
        """
        scoped = str(question or "")
        if not scoped:
            return ""
        literals: list[str] = []
        quoted = re.compile(
            r'"(?P<double>(?:\\.|[^"\\])*)"|'
            r"'(?P<single>(?:\\.|[^'\\])*)'"
        )
        for upstream_text in upstream_texts or ():
            for match in quoted.finditer(str(upstream_text or "")):
                value = match.group("double")
                quote = '"'
                if value is None:
                    value = match.group("single")
                    quote = "'"
                value = (value or "").replace("\\" + quote, quote).strip()
                if (
                    len(value) >= 2
                    and cls._question_mentions_literal(scoped, value)
                ):
                    literals.append(value)

        for literal in dict.fromkeys(literals):
            context = cls._literal_local_context(scoped, literal)
            if not context:
                continue
            start = scoped.casefold().find(context.casefold())
            if start < 0:
                continue
            end = start + len(context)
            scoped = scoped[:start] + (" " * (end - start)) + scoped[end:]
        return scoped

    def direction_context_near_query_binding(
        self,
        sparql: str,
        question: str,
    ) -> str:
        """Return the user's local clause around this query's bound literal.

        Compound requests may describe opposite directions in adjacent steps.
        The generated query's own entity binding provides a request-local
        grammatical anchor, while all returned text still comes verbatim from
        the user's question.  An empty string means no safe local clause was
        found.
        """
        binding = self._parse_binding(
            sparql,
            allow_dependency_placeholder=True,
        )
        if binding is None:
            return ""
        local_context = self._literal_local_context(question, binding.literal)
        if not local_context:
            return ""
        local_direction = self._direction_signal(local_context)
        if local_direction is not None:
            return local_context

        # In Chinese biomedical questions the condition name is often closed
        # by a comma and the actual qualifier follows in the next short phrase:
        # ``…acute pancreatitis）相关变化，其中丰度升高的菌群能否…``.
        # Look only forward to the first modal/coordinating boundary so the
        # later downstream action (after ``能否``/``can``) cannot leak back.
        source = str(question or "")
        anchor_start = source.casefold().find(binding.literal.casefold())
        if anchor_start < 0:
            return ""
        anchor_end = anchor_start + len(binding.literal)
        forward = source[anchor_end:anchor_end + 96]
        boundary = re.search(
            r"[;。！？；!?]|"
            r"\b(?:can|could|may|might|must|shall|should|will|would)\b|"
            r"(?:能否|能够|可以|可否|是否能|是否可)",
            forward,
            re.IGNORECASE,
        )
        if boundary is not None:
            forward = forward[:boundary.start()]
        return forward

    def direction_near_query_binding(
        self,
        sparql: str,
        question: str,
    ) -> str | None:
        """Return one unambiguous polarity from the local user clause."""
        return self._direction_signal(
            self.direction_context_near_query_binding(sparql, question)
        )

    def _relation_intent_score(self, path: EntityPath, question: str) -> int:
        requested = self._direction_signal(question)
        relation_direction = self._direction_signal(self.relation_text.get(path.relation_predicate, ""))
        if requested is None or relation_direction is None:
            return 0
        return 1 if requested == relation_direction else -1

    def _candidate_score(
        self,
        binding: QueryEntityBinding,
        path: EntityPath,
        question: str,
        *,
        label_value: str | None = None,
    ) -> int:
        """Prefer an alias-only correction over an unnecessary path rewrite.

        If the generated class and relationship are already an OWL/R2RML path,
        a zero row result is most often a label-normalization issue.  Keeping
        that verified path is strictly less invasive than switching to another
        relation merely because both relations happen to contain the same
        label.  This is structural comparison of current mapping terms, not a
        question/entity-specific preference.
        """
        score = self._relation_intent_score(path, question)
        if path.class_uri == binding.class_uri:
            score += 1
        if path.relation_predicate == binding.relation_uri:
            score += 2
        if path.label_predicate == binding.label_uri:
            score += 1
        # The probe is deliberately a ``CONTAINS`` lookup so that a generated
        # abbreviation can still discover a real mapped label.  When several
        # mapped labels match, however, an exact user-supplied literal is a
        # strictly stronger, data-derived identity signal than a compound
        # label which merely contains it.  This is not a domain vocabulary or
        # answer preference: it compares only the failed query's own literal
        # with a value just read from the active source.
        if label_value is not None and (
            self._normalized_text(label_value)
            == self._normalized_text(binding.literal)
            or self._whole_label_singular_plural_equivalent(
                binding.literal,
                label_value,
            )
        ):
            # An exact value read from another formally compatible entity role
            # (or the same complete value with one ordinary singular/plural
            # inflection) must outrank a merely containing label on the
            # model's guessed role.  Five is one point above the maximum
            # structural advantage (same class + label + relation) while an
            # opposite-direction path still loses through
            # ``_relation_intent_score``.
            score += 5
        return score

    @staticmethod
    def _iter_mapping_graphs(
        ttl_files: dict[str, str | list[str]],
    ) -> Iterable[tuple[str, Graph]]:
        """Yield parseable active Mapping graphs without retaining stale state."""
        for source_key, configured in ttl_files.items():
            mapping_paths = configured if isinstance(configured, list) else [configured]
            for mapping_path in mapping_paths:
                graph = Graph()
                try:
                    graph.parse(mapping_path, format="turtle")
                except Exception:
                    continue
                yield source_key, graph

    def _load_mapping_property_groups(
        self,
        ttl_files: dict[str, str | list[str]],
    ) -> list[MappingPropertyGroup]:
        """Index properties co-exposed by each current R2RML TriplesMap."""
        collected: dict[tuple[str, URIRef | None, str], tuple[set[URIRef], set[URIRef]]] = {}
        for source_key, graph in self._iter_mapping_graphs(ttl_files):
            for triples_map in graph.subjects(RR.logicalTable, None):
                subject_map = graph.value(triples_map, RR.subjectMap)
                class_uri = graph.value(subject_map, RR["class"])
                if class_uri is not None and not isinstance(class_uri, URIRef):
                    continue
                subject_template = graph.value(subject_map, RR.template)
                if subject_template is None:
                    # Without a stable IRI template we cannot prove that two
                    # maps describe the same virtual entity, so fail closed.
                    continue
                predicates = {
                    predicate
                    for pom in graph.objects(triples_map, RR.predicateObjectMap)
                    if isinstance((predicate := graph.value(pom, RR.predicate)), URIRef)
                }
                if predicates:
                    key = (source_key, class_uri, str(subject_template))
                    group_predicates, identity_predicates = collected.setdefault(key, (set(), set()))
                    group_predicates.update(predicates)
                    subject_columns = set(re.findall(r"\{([^{}]+)\}", str(subject_template)))
                    for pom in graph.objects(triples_map, RR.predicateObjectMap):
                        predicate = graph.value(pom, RR.predicate)
                        object_map = graph.value(pom, RR.objectMap)
                        column = graph.value(object_map, RR.column) if object_map is not None else None
                        if (
                            isinstance(predicate, URIRef)
                            and column is not None
                            and (
                                str(column) in subject_columns
                                or predicate in self.class_key_properties.get(class_uri, set())
                            )
                        ):
                            identity_predicates.add(predicate)
        groups = {
            MappingPropertyGroup(
                source_key=source_key,
                class_uri=class_uri,
                predicates=frozenset(predicates),
                identity_predicates=frozenset(identity_predicates),
            )
            for (source_key, class_uri, _template), (predicates, identity_predicates) in collected.items()
        }
        return sorted(groups, key=lambda item: (item.source_key, str(item.class_uri), tuple(sorted(map(str, item.predicates)))))

    def _load_partial_match_predicates(
        self,
        ttl_files: dict[str, str | list[str]],
    ) -> set[URIRef]:
        """Read unanimous partial-match annotations from active R2RML maps."""
        modes: dict[URIRef, set[str]] = {}
        for _source_key, graph in self._iter_mapping_graphs(ttl_files):
            for pom in graph.subjects(RR.predicate, None):
                predicate = graph.value(pom, RR.predicate)
                object_map = graph.value(pom, RR.objectMap)
                if not isinstance(predicate, URIRef) or object_map is None:
                    continue
                if graph.value(object_map, RR.column) is None:
                    continue
                declared = ""
                for annotation, value in graph.predicate_objects(object_map):
                    local = self._term_local_name(annotation)
                    if local.casefold() == "matchtype":
                        declared = str(value).strip().casefold()
                        break
                modes.setdefault(predicate, set()).add(declared or "exact")
        partial_modes = {"partial", "like", "contains"}
        return {
            predicate
            for predicate, values in modes.items()
            if values and values <= partial_modes
        }

    @staticmethod
    def _term_local_name(value: URIRef | str) -> str:
        return str(value).rsplit("#", 1)[-1].rsplit("/", 1)[-1]

    def rewrite_parenthesized_label_filter_to_identifier(
        self,
        sparql: str,
        natural_language_question: str,
    ) -> tuple[str, str] | None:
        """Route ``label (ID)`` filters through a mapped identifier field.

        This is a representation repair, not an answer lookup.  It requires a
        partial-match label property and an identifier property co-exposed for
        the same OWL class/source, both variables already bound in the query,
        and every extracted identifier to occur verbatim in the user's current
        question.  Ambiguous subjects/properties or mixed list forms fail
        closed.
        """
        if not sparql or not natural_language_question:
            return None
        prefixes = self._prefixes(sparql)
        triples = list(re.finditer(
            r"(?m)^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|[A-Za-z_]\w*:[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*$",
            sparql,
            re.IGNORECASE,
        ))
        variable_bindings: dict[str, list[tuple[str, URIRef]]] = {}
        for triple in triples:
            predicate = self._expand_term(
                triple.group("predicate"),
                prefixes,
            )
            if isinstance(predicate, URIRef):
                variable_bindings.setdefault(
                    triple.group("object"),
                    [],
                ).append((triple.group("subject"), predicate))

        # Identifier/title lists emitted by the generator are plain SPARQL
        # string literals.  Keep the list grammar deliberately narrow; an
        # escaped/multiline literal fails closed instead of being partially
        # rewritten.
        literal = r'(?:"[^"\r\n]*"|\'[^\'\r\n]*\')'
        filter_pattern = re.compile(
            rf"FILTER\s*\(\s*(?P<label_var>\?[A-Za-z_]\w*)\s+IN\s*\("
            rf"(?P<values>\s*{literal}(?:\s*,\s*{literal})*\s*)"
            r"\)\s*\)",
            re.IGNORECASE | re.DOTALL,
        )
        rewrites: list[tuple[re.Match[str], str, str]] = []
        for filter_match in filter_pattern.finditer(sparql):
            label_var = filter_match.group("label_var")
            label_bindings = variable_bindings.get(label_var, [])
            if len(label_bindings) != 1:
                continue
            subject, label_predicate = label_bindings[0]
            if label_predicate not in self.partial_match_predicates:
                continue
            identifier_bindings = [
                (variable, predicate)
                for variable, bindings in variable_bindings.items()
                for bound_subject, predicate in bindings
                if bound_subject == subject
                and re.search(
                    r"(?:^|_)(?:id|identifier)(?:$|_)",
                    self._term_local_name(predicate),
                    re.IGNORECASE,
                )
            ]
            if len(identifier_bindings) != 1:
                continue
            identifier_var, identifier_predicate = identifier_bindings[0]
            coexposed = any(
                label_predicate in group.predicates
                and identifier_predicate in group.predicates
                for group in self.mapping_property_groups
            )
            if not coexposed:
                continue
            values = re.findall(literal, filter_match.group("values"))
            identifiers: list[str] = []
            valid = bool(values)
            for token in values:
                plain = token[1:-1]
                suffix = re.search(r"\((?P<ids>[^()]*)\)\s*$", plain)
                codes = (
                    re.findall(r"[A-Za-z]{2,8}[0-9]{2,}", suffix.group("ids"))
                    if suffix
                    else []
                )
                if not codes or any(
                    not self._question_mentions_literal(
                        natural_language_question,
                        code,
                    )
                    for code in codes
                ):
                    valid = False
                    break
                identifiers.extend(codes)
            if not valid:
                continue
            unique_ids = list(dict.fromkeys(identifiers))
            replacement = (
                f"FILTER ({identifier_var} IN ("
                + ", ".join(
                    f'"{self._escape_sparql_literal(value)}"'
                    for value in unique_ids
                )
                + "))"
            )
            rewrites.append((filter_match, replacement, identifier_var))
        if len(rewrites) != 1:
            return None
        match, replacement, _identifier_var = rewrites[0]
        rewritten = sparql[:match.start()] + replacement + sparql[match.end():]
        return (
            rewritten,
            "OWL/R2RML 声明同一实体的部分匹配标签与标识符字段；"
            "已将原问句中的 label (identifier) 列表改为标识符过滤",
        )

    def remove_upstream_sentence_scoped_literal(
        self,
        sparql: str,
        upstream_sparqls: Sequence[str],
        root_question: str,
    ) -> tuple[str, str] | None:
        """Remove one qualifier already scoped to an earlier question sentence.

        A compound request commonly states a qualifier in its first question
        and then asks a dependent follow-up after ``?``.  If the generator
        copies that literal into the dependent query, the second source is
        over-constrained.  This rewrite requires the identical literal in an
        upstream executable query, exactly one occurrence before a question
        boundary in the user's root text, no occurrence afterwards, and a
        removable non-key datatype constraint in the current query.
        """
        if not sparql or not upstream_sparqls or not root_question:
            return None
        upstream_literals = {
            constraint.literal.casefold()
            for upstream in upstream_sparqls
            for constraint in self._isolated_datatype_literal_constraints(
                upstream,
            )
        }
        # The upstream query may combine several independently executed
        # equalities in one FILTER(A && B).  We only use these literals as
        # positive scope evidence; the upstream query itself is never edited.
        # Keeping the grammar to variable/literal equality avoids treating
        # arbitrary strings in functions or comments as executed qualifiers.
        literal_token = r'(?P<literal>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
        equality_patterns = (
            re.compile(
                rf"\?[A-Za-z_]\w*\s*=\s*{literal_token}",
                re.IGNORECASE,
            ),
            re.compile(
                rf"{literal_token}\s*=\s*\?[A-Za-z_]\w*",
                re.IGNORECASE,
            ),
        )
        for upstream in upstream_sparqls:
            for filter_clause in re.findall(
                r"FILTER\s*\((?P<body>[^()]*)\)",
                upstream,
                re.IGNORECASE,
            ):
                for pattern in equality_patterns:
                    for match in pattern.finditer(filter_clause):
                        value = self._literal_token_value(
                            match.group("literal")
                        )
                        if value is not None:
                            upstream_literals.add(value.casefold())
        if not upstream_literals:
            return None
        candidates: list[DatatypeLiteralConstraint] = []
        for constraint in self._isolated_datatype_literal_constraints(sparql):
            if (
                constraint.literal.casefold() not in upstream_literals
                or constraint.predicate
                in {
                    key
                    for keys in self.class_key_properties.values()
                    for key in keys
                }
                or self._protected_scalar_or_identifier(constraint.literal)
            ):
                continue
            occurrences = list(re.finditer(
                re.escape(constraint.literal),
                root_question,
                re.IGNORECASE,
            ))
            if len(occurrences) != 1:
                continue
            boundary = re.search(
                r"[?？]",
                root_question[occurrences[0].end():],
            )
            if boundary is None:
                continue
            boundary_index = occurrences[0].end() + boundary.start()
            if re.search(
                re.escape(constraint.literal),
                root_question[boundary_index + 1:],
                re.IGNORECASE,
            ):
                continue
            candidates.append(constraint)
        if len(candidates) != 1:
            return None
        constraint = candidates[0]
        rewritten = self._remove_query_spans(sparql, constraint.spans)
        return (
            rewritten,
            "该字面量已在上游查询中执行，且原问句用问号将其限定在"
            "上一句；从依赖子查询删除该非身份限定",
        )

    def remove_dependency_conflicting_key_literal(
        self,
        sparql: str,
        dependency_values: dict[int, Sequence[object]],
    ) -> tuple[str, str] | None:
        """Remove one key literal contradicted by a dependency hand-off.

        The candidate is structural and request-local: one variable must be
        constrained by exactly one ``<<SUBQUERY_n>>`` filter, bound through an
        OWL ``hasKey`` property, and the same entity/key must also carry one
        direct literal.  The literal may be removed only when the completed
        upstream hand-off is non-empty and contains no equal value.  Callers
        must still execute the full rewritten query before adopting it.
        """
        if not sparql or not dependency_values:
            return None
        prefixes = self._prefixes(sparql)
        filters = list(re.finditer(
            r"FILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s+IN\s*\(\s*"
            r"<<SUBQUERY_(?P<dependency>\d+)>>\s*\)\s*\)",
            sparql,
            re.IGNORECASE,
        ))
        if len(filters) != 1:
            return None
        dependency_id = int(filters[0].group("dependency"))
        handed_values = {
            str(value).strip().casefold()
            for value in dependency_values.get(dependency_id, ())
            if value is not None and str(value).strip()
        }
        if not handed_values:
            return None
        variable = filters[0].group("variable")
        variable_triples = list(re.finditer(
            rf"(?m)^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate><[^>]+>|[A-Za-z_]\w*:[^\s]+)\s+"
            rf"{re.escape(variable)}\s*\.\s*$",
            sparql,
            re.IGNORECASE,
        ))
        if len(variable_triples) != 1:
            return None
        subject = variable_triples[0].group("subject")
        predicate = self._expand_term(
            variable_triples[0].group("predicate"),
            prefixes,
        )
        all_keys = {
            key
            for keys in self.class_key_properties.values()
            for key in keys
        }
        if predicate not in all_keys:
            return None
        direct_constraints = [
            constraint
            for constraint in self._isolated_datatype_literal_constraints(sparql)
            if constraint.subject == subject and constraint.predicate == predicate
        ]
        if len(direct_constraints) != 1:
            return None
        constraint = direct_constraints[0]
        if constraint.literal.strip().casefold() in handed_values:
            return None
        rewritten = self._remove_query_spans(sparql, constraint.spans)
        return (
            rewritten,
            "同一 OWL hasKey 同时受上游身份传递与直接字面量约束，"
            "两者在已完成的上游结果中相互冲突；保留依赖身份并删除冗余直接字面量",
        )

    def remove_redundant_direction_literal_for_mapped_relation(
        self,
        sparql: str,
        source_key: str,
    ) -> tuple[str, str] | None:
        """Remove one direction literal already encoded by an OWL relation.

        The relation and literal must express the same unambiguous direction.
        In addition, the active source contract must expose the relation and
        datatype in different virtual entity groups; if one group owns both,
        the literal can be an independent business qualifier and is retained.
        The workflow independently executes the complete candidate before use.
        """
        if not sparql or not source_key:
            return None
        prefixes = self._prefixes(sparql)
        relation_triples: list[tuple[str, URIRef, str]] = []
        for match in re.finditer(
            r"(?m)^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|[A-Za-z_]\w*:[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*$",
            sparql,
            re.IGNORECASE,
        ):
            predicate = self._expand_term(match.group("predicate"), prefixes)
            if predicate in self.relation_text:
                relation_triples.append((
                    match.group("subject"),
                    predicate,
                    match.group("object"),
                ))
        relation_triples = list(dict.fromkeys(relation_triples))
        if len(relation_triples) != 1:
            return None
        relation_subject, relation_predicate, relation_object = relation_triples[0]
        relation_direction = self._direction_signal(
            self.relation_text.get(relation_predicate, "")
        )
        if relation_direction is None:
            return None

        all_keys = {
            key
            for keys in self.class_key_properties.values()
            for key in keys
        }
        candidates = [
            constraint
            for constraint in self._isolated_datatype_literal_constraints(sparql)
            if constraint.predicate not in all_keys
            and constraint.subject in {relation_subject, relation_object}
            and self._direction_signal(constraint.literal) == relation_direction
        ]
        if len(candidates) != 1:
            return None
        constraint = candidates[0]
        groups = [
            group
            for group in (
                list(self.mapping_property_groups)
                + list(self.native_property_groups)
            )
            if group.source_key == source_key
        ]
        relation_groups = [
            group for group in groups
            if relation_predicate in group.predicates
        ]
        datatype_groups = [
            group for group in groups
            if constraint.predicate in group.predicates
        ]
        if (
            not relation_groups
            or not datatype_groups
            or any(
                relation_predicate in group.predicates
                and constraint.predicate in group.predicates
                for group in groups
            )
        ):
            return None
        rewritten = self._remove_query_spans(sparql, constraint.spans)
        return (
            rewritten,
            "OWL 定向对象属性已编码同一增减方向，且当前 Mapping "
            "将该关系与额外方向字段放在不同虚拟实体中；"
            "删除无法在本关系原子中联结的重复方向限定",
        )

    def apply_declared_literal_match_modes(
        self,
        sparql: str,
    ) -> tuple[str, str] | None:
        """Compile mapping-declared partial fields into SPARQL ``CONTAINS``.

        Only variables bound by datatype predicates whose every active R2RML
        column map declares partial/like/contains semantics are eligible.  The
        rewrite does not inspect source rows, entity values, questions, or
        expected answers.
        """
        if not sparql or not self.partial_match_predicates:
            return None
        prefixes = self._prefixes(sparql)
        partial_variables: set[str] = set()
        for match in re.finditer(
            r"^[ \t]*\?[A-Za-z_]\w*\s+"
            r"(?P<predicate><[^>]+>|[A-Za-z_]\w*:[^\s]+)\s+"
            r"(?P<variable>\?[A-Za-z_]\w*)\s*\.\s*$",
            sparql,
            re.IGNORECASE | re.MULTILINE,
        ):
            predicate = self._expand_term(match.group("predicate"), prefixes)
            if predicate in self.partial_match_predicates:
                partial_variables.add(match.group("variable"))
        if not partial_variables:
            return None

        rewritten = sparql
        literal_pattern = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
        for variable in sorted(partial_variables, key=len, reverse=True):
            escaped_variable = re.escape(variable)
            rewritten = re.sub(
                rf"(?P<variable>{escaped_variable})\s*=\s*"
                rf"(?P<literal>{literal_pattern})",
                lambda match: (
                    f"CONTAINS(STR({match.group('variable')}), "
                    f"{match.group('literal')})"
                ),
                rewritten,
                flags=re.IGNORECASE,
            )
            rewritten = re.sub(
                rf"(?P<literal>{literal_pattern})\s*=\s*"
                rf"(?P<variable>{escaped_variable})",
                lambda match: (
                    f"CONTAINS(STR({match.group('variable')}), "
                    f"{match.group('literal')})"
                ),
                rewritten,
                flags=re.IGNORECASE,
            )
            in_pattern = re.compile(
                rf"{escaped_variable}\s+IN\s*\((?P<values>[^()\n]+)\)",
                re.IGNORECASE,
            )

            def replace_in(match: re.Match[str]) -> str:
                values = re.findall(literal_pattern, match.group("values"))
                if not values:
                    return match.group(0)
                return "(" + " || ".join(
                    f"CONTAINS(STR({variable}), {value})"
                    for value in values
                ) + ")"

            rewritten = in_pattern.sub(replace_in, rewritten)
        if rewritten == sparql:
            return None
        return (
            rewritten,
            "active R2RML object map declares partial/contains matching for "
            "the rewritten datatype field",
        )

    def prune_filter_only_nonkey_projection(
        self,
        sparql: str,
        display_question: str,
    ) -> tuple[str, str] | None:
        """Remove one unrequested FILTER helper while preserving an OWL key."""
        select = re.search(
            r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select or not re.fullmatch(
            r"(?:\s*\?[A-Za-z_]\w*\s*)+",
            select.group("projection"),
        ):
            return None
        projected = re.findall(r"\?[A-Za-z_]\w*", select.group("projection"))
        if len(projected) < 2:
            return None
        prefixes = self._prefixes(sparql)
        classes_by_variable, _ = self._query_variable_classes(sparql)
        bindings: dict[str, tuple[str, URIRef]] = {}
        for match in re.finditer(
            r"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate><[^>]+>|[A-Za-z_]\w*:[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*$",
            sparql or "",
            re.IGNORECASE | re.MULTILINE,
        ):
            predicate = self._expand_term(match.group("predicate"), prefixes)
            if predicate in self.datatype_properties:
                bindings[match.group("object")] = (
                    match.group("subject"),
                    predicate,
                )
        filter_regions = re.split(r"\bFILTER\b", sparql, flags=re.IGNORECASE)[1:]
        removable: list[str] = []
        for variable in projected:
            binding = bindings.get(variable)
            if binding is None or not any(
                variable in region for region in filter_regions
            ):
                continue
            subject, predicate = binding
            subject_classes = classes_by_variable.get(subject, set())
            if not subject_classes or any(
                predicate in self.class_key_properties.get(class_uri, set())
                for class_uri in subject_classes
            ):
                continue
            if self._question_explicitly_names_predicate(
                display_question or "",
                predicate,
            ):
                continue
            has_projected_key = any(
                other != variable
                and bindings.get(other, (None, None))[0] == subject
                and any(
                    bindings[other][1]
                    in self.class_key_properties.get(class_uri, set())
                    for class_uri in subject_classes
                )
                for other in projected
                if other in bindings
            )
            if has_projected_key:
                removable.append(variable)
        if len(removable) != 1:
            return None
        kept = [variable for variable in projected if variable != removable[0]]
        rewritten = (
            sparql[:select.start("projection")]
            + " ".join(kept) + " "
            + sparql[select.end("projection"):]
        )
        return (
            rewritten,
            "OWL hasKey preserves the returned entity identity while one "
            "unrequested non-key FILTER helper is removed from SELECT",
        )

    def _resolve_declared_ontology_term(
        self,
        value: object,
        rdf_types: set[URIRef],
    ) -> URIRef | None:
        """Resolve one native-schema RDF alias against the active OWL.

        Full IRIs and local names are accepted only when they identify exactly
        one term of the requested OWL kind.  Ambiguous or undeclared aliases
        fail closed; the physical graph contract cannot invent ontology terms.
        """
        text = str(value or "").strip()
        if not text:
            return None
        direct = URIRef(text) if "://" in text else None
        if direct is not None and any(
            (direct, RDF.type, rdf_type) in self.ontology
            for rdf_type in rdf_types
        ):
            return direct

        matches = {
            term
            for rdf_type in rdf_types
            for term in self.ontology.subjects(RDF.type, rdf_type)
            if (
                isinstance(term, URIRef)
                and self._term_local_name(term) == text
            )
        }
        return next(iter(matches)) if len(matches) == 1 else None

    def _load_native_property_groups(
        self,
        native_schemas: dict[str, dict],
    ) -> list[NativePropertyGroup]:
        """Index Neo4j identities from physical ``native_schema`` contracts."""
        class_types = {OWL.Class, RDFS.Class}
        property_types = {OWL.DatatypeProperty, OWL.ObjectProperty}
        datatype_types = {OWL.DatatypeProperty}
        collected: list[
            tuple[
                str,
                URIRef,
                frozenset[URIRef],
                frozenset[URIRef],
            ]
        ] = []
        source_predicates: dict[str, set[URIRef]] = {}

        for source_key, schema in native_schemas.items():
            if not isinstance(schema, dict):
                continue
            labels = schema.get("labels")
            relationships = schema.get("relationships", [])
            relationship_entities = schema.get("relationship_entities", [])
            if (
                not isinstance(labels, dict)
                or not isinstance(relationships, list)
                or not isinstance(relationship_entities, list)
            ):
                continue

            supported = source_predicates.setdefault(source_key, set())
            for specification in labels.values():
                if not isinstance(specification, dict):
                    continue
                identity_attribute = str(
                    specification.get("identity") or ""
                ).strip()
                raw_properties = specification.get("properties", {})
                raw_classes = specification.get("rdf_classes", [])
                if (
                    not identity_attribute
                    or not isinstance(raw_properties, dict)
                    or not isinstance(raw_classes, list)
                ):
                    continue

                properties: dict[URIRef, str] = {}
                for rdf_alias, physical_attribute in raw_properties.items():
                    predicate = self._resolve_declared_ontology_term(
                        rdf_alias,
                        datatype_types,
                    )
                    if predicate is None:
                        continue
                    properties[predicate] = str(physical_attribute)
                    supported.add(predicate)
                identity_predicates = frozenset(
                    predicate
                    for predicate, physical_attribute in properties.items()
                    if physical_attribute == identity_attribute
                )
                # A physical identity without a declared RDF property alias
                # cannot safely participate in SPARQL literal normalization.
                if not identity_predicates:
                    continue

                for rdf_alias in raw_classes:
                    class_uri = self._resolve_declared_ontology_term(
                        rdf_alias,
                        class_types,
                    )
                    if class_uri is None:
                        continue
                    collected.append((
                        source_key,
                        class_uri,
                        frozenset(properties),
                        identity_predicates,
                    ))

            for specification in relationships:
                if not isinstance(specification, dict):
                    continue
                aliases: list[object] = []
                for field in (
                    "rdf_predicates",
                ):
                    raw_aliases = specification.get(field, [])
                    if isinstance(raw_aliases, list):
                        aliases.extend(raw_aliases)
                for rdf_alias in aliases:
                    predicate = self._resolve_declared_ontology_term(
                        rdf_alias,
                        property_types,
                    )
                    if predicate is not None:
                        supported.add(predicate)

            # Reified Neo4j relationships expose datatype qualifiers directly
            # on a physical edge.  Index those aliases as a native property
            # group for every declared RDF class alias.  This remains wholly
            # separate from R2RML: the class/property contract comes only from
            # ``native_schema.relationship_entities``.
            for specification in relationship_entities:
                if not isinstance(specification, dict):
                    continue
                structural_aliases: list[object] = []
                for field in (
                    "incoming_predicates",
                    "source_predicates",
                    "target_predicates",
                ):
                    raw_aliases = specification.get(field, [])
                    if isinstance(raw_aliases, list):
                        structural_aliases.extend(raw_aliases)
                for rdf_alias in structural_aliases:
                    predicate = self._resolve_declared_ontology_term(
                        rdf_alias,
                        property_types,
                    )
                    if predicate is not None:
                        supported.add(predicate)

                property_predicates: set[URIRef] = set()
                raw_properties = specification.get("rdf_properties", {})
                if isinstance(raw_properties, dict):
                    for rdf_alias in raw_properties:
                        predicate = self._resolve_declared_ontology_term(
                            rdf_alias,
                            datatype_types,
                        )
                        if predicate is not None:
                            property_predicates.add(predicate)
                            supported.add(predicate)
                if not property_predicates:
                    continue

                raw_classes: list[object] = []
                if specification.get("rdf_class") is not None:
                    raw_classes.append(specification.get("rdf_class"))
                listed_classes = specification.get("rdf_classes", [])
                if isinstance(listed_classes, list):
                    raw_classes.extend(listed_classes)
                for rdf_alias in dict.fromkeys(raw_classes):
                    class_uri = self._resolve_declared_ontology_term(
                        rdf_alias,
                        class_types,
                    )
                    if class_uri is None:
                        continue
                    collected.append((
                        source_key,
                        class_uri,
                        frozenset(property_predicates),
                        frozenset(),
                    ))

        groups = {
            NativePropertyGroup(
                source_key=source_key,
                class_uri=class_uri,
                predicates=predicates,
                identity_predicates=identity_predicates,
                source_predicates=frozenset(
                    source_predicates.get(source_key, set())
                ),
            )
            for source_key, class_uri, predicates, identity_predicates in collected
        }
        return sorted(
            groups,
            key=lambda item: (
                item.source_key,
                str(item.class_uri),
                tuple(sorted(map(str, item.predicates))),
            ),
        )

    def _entity_paths_from_property_groups(self) -> list[EntityPath]:
        """Build relation paths after coalescing equal virtual identities.

        R2RML commonly places a class label and one of its relations in two
        TriplesMaps that share the same subject template.  Treating each map
        in isolation hides an otherwise explicit identity contract.  The
        property groups above merge only identical source/class/template
        identities, so combining them remains formal and source-local.
        """
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        paths: set[EntityPath] = set()
        for group in self.mapping_property_groups:
            if group.class_uri is None:
                continue
            labels = set(group.identity_predicates)
            relations = set(group.predicates) & object_properties
            for relation in relations:
                domains = self.domains.get(relation, set())
                if domains and group.class_uri not in domains:
                    continue
                for label in labels:
                    paths.add(EntityPath(
                        source_key=group.source_key,
                        class_uri=group.class_uri,
                        label_predicate=label,
                        relation_predicate=relation,
                        mapped_predicates=group.predicates,
                    ))
        # Neo4j remains a native property graph: these paths come directly
        # from ``native_schema`` aliases and never from an R2RML Mapping.  They
        # participate in the same read-only, data-verified repair ranking as
        # relational paths so a wrong descriptive node label can be relaxed
        # without inventing a Neo4j Mapping file.
        for group in self.native_property_groups:
            labels = set(group.identity_predicates)
            relations = set(group.source_predicates) & object_properties
            for relation in relations:
                domains = self.domains.get(relation, set())
                if domains and group.class_uri not in domains:
                    continue
                for label in labels:
                    paths.add(EntityPath(
                        source_key=group.source_key,
                        class_uri=group.class_uri,
                        label_predicate=label,
                        relation_predicate=relation,
                        # ``source_predicates`` is the native source's edge
                        # catalogue, not a declaration that every listed RDF
                        # field belongs to this node.  In particular, a
                        # reified Neo4j relationship owns its structural
                        # predicates and edge properties (for example a score
                        # or context).  Only the node's own physical
                        # properties and this selected outgoing edge are safe
                        # ownership evidence for subject alignment.
                        mapped_predicates=frozenset(
                            set(group.predicates) | {relation}
                        ),
                    ))
        return sorted(
            paths,
            key=lambda item: (
                item.source_key,
                str(item.class_uri),
                str(item.label_predicate),
                str(item.relation_predicate),
            ),
        )

    @staticmethod
    def _prefixes(sparql: str) -> dict[str, str]:
        return {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"PREFIX\s+(\w+):\s*<([^>]+)>", sparql, re.IGNORECASE
            )
        }

    @staticmethod
    def _expand_term(token: str, prefixes: dict[str, str]) -> URIRef | None:
        if token.startswith("<") and token.endswith(">"):
            return URIRef(token[1:-1])
        if ":" not in token:
            return None
        prefix, local = token.split(":", 1)
        namespace = prefixes.get(prefix)
        return URIRef(namespace + local) if namespace else None

    @staticmethod
    def _term_token(uri: URIRef, prefixes: dict[str, str]) -> str:
        value = str(uri)
        for prefix, namespace in prefixes.items():
            if value.startswith(namespace):
                return f"{prefix}:{value[len(namespace):]}"
        return f"<{value}>"

    def refine_directional_superproperty(
        self,
        sparql: str,
        question_context: str,
    ) -> tuple[str, str] | None:
        """Replace one neutral object property with its unique directed child.

        The direction comes from the current request.  Candidate properties,
        hierarchy, endpoints and executability come from the active OWL plus
        R2RML/native-schema contracts.  Ambiguity leaves the query unchanged.
        """
        requested_direction = self._direction_signal(question_context)
        if requested_direction is None:
            return None

        supported: set[URIRef] = set()
        for group in self.mapping_property_groups:
            supported.update(group.predicates)
        for group in self.native_property_groups:
            supported.update(group.predicates)
            supported.update(group.source_predicates)

        def refines(candidate: URIRef, ancestor: URIRef) -> bool:
            frontier = [candidate]
            visited: set[URIRef] = set()
            while frontier:
                current = frontier.pop()
                if current in visited:
                    continue
                visited.add(current)
                for parent in self.ontology.objects(current, RDFS.subPropertyOf):
                    if not isinstance(parent, URIRef):
                        continue
                    if parent == ancestor:
                        return True
                    frontier.append(parent)
            return False

        prefixes = self._prefixes(sparql)
        triple = re.compile(
            r"(?m)^[ \t]*(?:\?[A-Za-z_]\w*|<[^>]+>|\w+:[\w.-]+)\s+"
            r"(?P<predicate><[^>]+>|\w+:[\w.-]+)\s+"
            r"(?:\?[A-Za-z_]\w*|<[^>]+>|\w+:[\w.-]+)\s*\."
        )
        refinements: list[tuple[re.Match[str], URIRef, URIRef]] = []
        for match in triple.finditer(sparql or ""):
            current = self._expand_term(match.group("predicate"), prefixes)
            if current not in self.relation_text:
                continue
            if self._direction_signal(self.relation_text.get(current, "")) is not None:
                continue
            current_domains = self.domains.get(current, set())
            current_ranges = self.ranges.get(current, set())
            if not current_domains or not current_ranges:
                continue
            candidates = {
                candidate
                for candidate, annotation in self.relation_text.items()
                if (
                    candidate != current
                    and candidate in supported
                    and self.domains.get(candidate, set()) == current_domains
                    and self.ranges.get(candidate, set()) == current_ranges
                    and refines(candidate, current)
                    and self._direction_signal(annotation) == requested_direction
                )
            }
            if len(candidates) == 1:
                refinements.append((match, current, next(iter(candidates))))
        if len(refinements) != 1:
            return None

        match, current, candidate = refinements[0]
        start, end = match.span("predicate")
        rewritten = (
            sparql[:start]
            + self._term_token(candidate, prefixes)
            + sparql[end:]
        )
        evidence = (
            "原问题给出唯一关系方向，且当前 OWL/物理源契约仅有一个可执行子属性："
            f"{self._term_local_name(current)} → {self._term_local_name(candidate)}"
        )
        return rewritten, evidence

    @staticmethod
    def _filter_literal_for_variable(sparql: str, variable: str) -> str | None:
        # Filters may contain nested function calls. It is enough to inspect a
        # bounded region after each FILTER and accept a literal only when the
        # variable appears before it in that same expression.
        for match in re.finditer(r"\bFILTER\b", sparql, re.IGNORECASE):
            fragment = sparql[match.end():match.end() + 500]
            closing = fragment.find("\n")
            fragment = fragment if closing == -1 else fragment[:closing]
            if variable not in fragment:
                continue
            literal = re.search(r"(['\"])((?:\\.|(?!\1).)*)\1", fragment)
            if literal:
                return literal.group(2).replace("\\\"", '"').replace("\\'", "'")
        return None

    @staticmethod
    def _dependency_placeholder_label_variables(sparql: str) -> set[str]:
        """Return label variables constrained by an unresolved dependency.

        A dependency placeholder is an execution-boundary marker, not a data
        value.  This helper exposes only the variable on the left side of a
        standalone ``IN`` filter so formal mapping alignment can identify its
        resource subject.  It deliberately returns neither the dependency id
        nor any text that a value-probing repair could treat as a label.
        """
        return {
            match.group("variable")
            for match in re.finditer(
                r"\bFILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s+IN\s*"
                r"\(\s*<<SUBQUERY_\d+>>\s*\)\s*\)",
                sparql,
                re.IGNORECASE,
            )
        }

    @staticmethod
    def _expand_abbreviated_triples(sparql: str) -> str:
        """Expand standard ``;`` property lists for structural inspection.

        The original SPARQL is never rewritten here.  This small analysis
        normalizer lets the mapping repair recognize the same graph whether an
        LLM writes three explicit triples or a standards-compliant abbreviated
        property list.  It handles the one-predicate-per-line form emitted by
        the generators and intentionally leaves any unrecognized syntax alone.
        """
        explicit = re.compile(
            r"^(?P<indent>[ \t]*)(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|(?:\w+:|<[^>]+>)[^\s.]+)\s*"
            r"(?P<terminator>[;.])\s*$",
            re.IGNORECASE,
        )
        continuation = re.compile(
            r"^(?P<indent>[ \t]*)(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|(?:\w+:|<[^>]+>)[^\s.]+)\s*"
            r"(?P<terminator>[;.])\s*$",
            re.IGNORECASE,
        )
        active_subject: str | None = None
        expanded: list[str] = []
        for line in sparql.splitlines():
            match = explicit.match(line)
            if match:
                active_subject = match.group("subject") if match.group("terminator") == ";" else None
                expanded.append(
                    f"{match.group('indent')}{match.group('subject')} "
                    f"{match.group('predicate')} {match.group('object')} ."
                )
                continue
            match = continuation.match(line) if active_subject else None
            if match:
                expanded.append(
                    f"{match.group('indent')}{active_subject} "
                    f"{match.group('predicate')} {match.group('object')} ."
                )
                if match.group("terminator") == ".":
                    active_subject = None
                continue
            expanded.append(line)
        return "\n".join(expanded)

    @staticmethod
    def _property_identity_role(predicate: URIRef) -> tuple[str, str] | None:
        """Classify an OWL property suffix as an identifier or a display label.

        The rule intentionally operates on the *formal property local name*
        only.  It does not contain a dataset class, table, entity, or answer.
        A shared lexical stem such as ``resource_id`` / ``resource_name`` is
        the minimum schema evidence required before a query conjunction can be
        considered redundant.
        """
        local = str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        local = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", local).casefold()
        parts = [part for part in re.split(r"[^a-z0-9]+", local) if part]
        if len(parts) < 2:
            return None
        identifier_suffixes = {"id", "identifier", "code", "accession", "key", "number", "no"}
        label_suffixes = {"name", "label", "title", "description", "text"}
        suffix = parts[-1]
        if suffix in identifier_suffixes:
            return "_".join(parts[:-1]), "identifier"
        if suffix in label_suffixes:
            return "_".join(parts[:-1]), "label"
        return None

    def _query_variable_classes(
        self,
        sparql: str,
    ) -> tuple[dict[str, set[URIRef]], dict[str, str]]:
        """Infer query-variable classes only from active OWL type/domain/range."""
        analysis = self._expand_abbreviated_triples(sparql)
        prefixes = self._prefixes(analysis)
        triples = list(re.finditer(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|(?:\w+:|<[^>]+>)[^\s.]+|"
            r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|'
            r"[-+]?\d+(?:\.\d+)?)\s*\.",
            analysis,
            re.IGNORECASE,
        ))
        classes: dict[str, set[URIRef]] = {}
        for triple in triples:
            subject = triple.group("subject")
            predicate_token = triple.group("predicate")
            object_token = triple.group("object")
            if predicate_token.casefold() in {"rdf:type", "a"}:
                class_uri = self._expand_term(object_token, prefixes)
                if class_uri is not None:
                    classes.setdefault(subject, set()).add(class_uri)
                continue
            predicate_uri = self._expand_term(predicate_token, prefixes)
            if predicate_uri is None:
                continue
            domains = self.domains.get(predicate_uri, set())
            if domains:
                classes.setdefault(subject, set()).update(domains)
            if object_token.startswith("?"):
                ranges = self.ranges.get(predicate_uri, set())
                if ranges:
                    classes.setdefault(object_token, set()).update(ranges)
        return classes, prefixes

    def _reified_numeric_qualifier_contracts(
        self,
        sparql: str,
    ) -> list[tuple[str, URIRef, str, URIRef]]:
        """Return uniquely co-exposed numeric/context relation qualifiers.

        Each tuple is ``(relationship variable, numeric predicate, numeric
        value variable, context predicate)``.  A contract exists only when a
        query reaches the relationship entity through an OWL ObjectProperty,
        compares one numeric datatype property in FILTER, and one active
        R2RML/native property group co-exposes exactly one other string
        qualifier.  Native groups come directly from ``native_schema``.
        """
        analysis = self._expand_abbreviated_triples(sparql)
        classes, prefixes = self._query_variable_classes(analysis)
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:[A-Za-z_]\w*:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|(?:[A-Za-z_]\w*:|<[^>]+>)[^\s.]+)\s*\.",
            re.IGNORECASE,
        )
        triples = list(triple_pattern.finditer(analysis))
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        numeric_types = {
            XSD.byte,
            XSD.short,
            XSD.int,
            XSD.long,
            XSD.integer,
            XSD.nonNegativeInteger,
            XSD.positiveInteger,
            XSD.nonPositiveInteger,
            XSD.negativeInteger,
            XSD.unsignedByte,
            XSD.unsignedShort,
            XSD.unsignedInt,
            XSD.unsignedLong,
            XSD.decimal,
            XSD.float,
            XSD.double,
        }
        string_types = {XSD.string, RDF.langString}

        connected_relation_variables: set[str] = set()
        datatype_bindings: dict[str, list[tuple[URIRef, str]]] = {}
        for triple in triples:
            predicate = self._expand_term(triple.group("predicate"), prefixes)
            if predicate is None:
                continue
            subject = triple.group("subject")
            object_token = triple.group("object")
            if (
                predicate in object_properties
                and object_token.startswith("?")
                and self.ranges.get(predicate, set()) & classes.get(
                    object_token,
                    set(),
                )
            ):
                connected_relation_variables.add(object_token)
            if (
                predicate in self.datatype_properties
                and object_token.startswith("?")
            ):
                datatype_bindings.setdefault(subject, []).append((
                    predicate,
                    object_token,
                ))

        contracts: set[tuple[str, URIRef, str, URIRef]] = set()
        for subject in connected_relation_variables:
            subject_classes = classes.get(subject, set())
            if not subject_classes:
                continue
            for numeric_predicate, numeric_variable in datatype_bindings.get(
                subject,
                [],
            ):
                if not (self.ranges.get(numeric_predicate, set()) & numeric_types):
                    continue
                comparison = (
                    rf"(?:{re.escape(numeric_variable)}\s*(?:[<>]=?|=)\s*"
                    r"[-+]?\d|[-+]?\d(?:\.\d+)?\s*(?:[<>]=?|=)\s*"
                    rf"{re.escape(numeric_variable)})"
                )
                if not re.search(comparison, sparql, re.IGNORECASE):
                    continue
                context_sets: set[frozenset[URIRef]] = set()
                for group in self._identity_property_groups():
                    if (
                        group.class_uri not in subject_classes
                        or numeric_predicate not in group.predicates
                        or group.identity_predicates
                    ):
                        continue
                    contexts = frozenset(
                        predicate
                        for predicate in group.predicates
                        if predicate != numeric_predicate
                        and predicate in self.datatype_properties
                        and self.ranges.get(predicate, set()) & string_types
                    )
                    if contexts:
                        context_sets.add(contexts)
                if len(context_sets) != 1:
                    continue
                contexts = next(iter(context_sets))
                if len(contexts) != 1:
                    continue
                contracts.add((
                    subject,
                    numeric_predicate,
                    numeric_variable,
                    next(iter(contexts)),
                ))
        return sorted(
            contracts,
            key=lambda item: (item[0], str(item[1]), item[2], str(item[3])),
        )

    def complete_reified_qualifier_projection(
        self,
        sparql: str,
    ) -> tuple[str, str] | None:
        """Preserve one reified relation fact's numeric/context lineage.

        A relationship answer constrained by a numeric edge qualifier is not
        faithfully represented by the endpoint alone: repeated physical
        relation records can differ by the numeric value and its context.
        When the active source contract proves exactly one such pair, bind and
        project both.  The target node remains structural and is not added.
        """
        contracts = self._reified_numeric_qualifier_contracts(sparql)
        if len(contracts) != 1:
            return None
        subject, _numeric_predicate, numeric_variable, context_predicate = (
            contracts[0]
        )
        select = re.search(
            r"\bSELECT\b(?P<distinct>\s+DISTINCT)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return None
        projection = select.group("projection")
        projected = re.findall(r"\?[A-Za-z_]\w*", projection)
        if (
            not projected
            or re.sub(r"\?[A-Za-z_]\w*", "", projection).strip()
        ):
            return None
        prefixes = self._prefixes(sparql)
        context_token = self._term_token(context_predicate, prefixes)
        context_bindings = re.findall(
            rf"{re.escape(subject)}\s+{re.escape(context_token)}\s+"
            r"(\?[A-Za-z_]\w*)\s*[.;]",
            sparql,
            re.IGNORECASE,
        )
        additions: list[str] = []
        if len(set(context_bindings)) == 1:
            context_variable = context_bindings[0]
        elif context_bindings:
            return None
        else:
            base = "?" + re.sub(
                r"\W+",
                "_",
                self._term_local_name(context_predicate),
            ).strip("_")
            context_variable = base or "?relation_context"
            occupied = set(re.findall(r"\?[A-Za-z_]\w*", sparql))
            suffix = 2
            while context_variable in occupied:
                context_variable = f"{base}_{suffix}"
                suffix += 1
            additions.append(
                f"  {subject} {context_token} {context_variable} ."
            )

        new_projection = list(projected)
        for variable in (numeric_variable, context_variable):
            if variable not in new_projection:
                new_projection.append(variable)
        if new_projection == projected and not additions:
            return None
        replacement = "SELECT"
        if select.group("distinct"):
            replacement += " DISTINCT"
        replacement += " " + " ".join(new_projection) + " WHERE"
        rewritten = sparql[:select.start()] + replacement + sparql[select.end():]
        if additions:
            closing = self._outer_graph_closing_brace(rewritten)
            if closing < 0:
                return None
            rewritten = (
                rewritten[:closing].rstrip()
                + "\n"
                + "\n".join(additions)
                + "\n"
                + rewritten[closing:]
            )
        return (
            rewritten,
            "active OWL/source contract uniquely co-exposes the compared "
            "numeric relationship qualifier and its string context",
        )

    def normalize_reified_numeric_range(
        self,
        sparql: str,
        natural_language_question: str,
    ) -> tuple[str, str] | None:
        """Keep an unmarked two-bound relation interval open by default.

        Explicit ``<=``/``>=`` or inclusive wording is never changed.  For an
        OWL/source-proven reified numeric qualifier, a two-number ``a-b``,
        ``between a and b``, ``range a to b`` or explicit ``a < x < b`` form
        denotes two bounds; absent an inclusion marker, endpoint equality was
        not requested.  Only ``>=``/``<=`` on that proven variable are made
        strict.  A single-value equality is untouched.
        """
        contracts = self._reified_numeric_qualifier_contracts(sparql)
        if len(contracts) != 1:
            return None
        _subject, _predicate, variable, _context = contracts[0]
        lower = re.search(
            rf"{re.escape(variable)}\s*(?P<op>>=|>)\s*"
            r"(?P<value>[-+]?\d+(?:\.\d+)?)",
            sparql,
            re.IGNORECASE,
        )
        upper = re.search(
            rf"{re.escape(variable)}\s*(?P<op><=|<)\s*"
            r"(?P<value>[-+]?\d+(?:\.\d+)?)",
            sparql,
            re.IGNORECASE,
        )
        if not lower or not upper:
            return None
        if lower.group("op") == ">" and upper.group("op") == "<":
            return None
        question = str(natural_language_question or "")
        if re.search(
            r">=|<=|\u2265|\u2264|\b(?:inclusive|including endpoints?|"
            r"at least|at most|no less than|no more than)\b",
            question,
            re.IGNORECASE,
        ):
            return None
        low = re.escape(lower.group("value"))
        high = re.escape(upper.group("value"))
        two_bound_form = re.search(
            rf"(?:{low}\s*<[^<\n]{{0,30}}<\s*{high}|"
            rf"{low}\s*[-\u2013\u2014]\s*{high}|"
            rf"\bbetween\s+{low}\s+and\s+{high}\b|"
            rf"\brange\b[^\n]{{0,40}}?{low}[^\n]{{0,20}}?{high})",
            question,
            re.IGNORECASE,
        )
        if not two_bound_form:
            return None
        rewritten = sparql
        rewritten = re.sub(
            rf"{re.escape(variable)}\s*>=\s*{low}",
            f"{variable} > {lower.group('value')}",
            rewritten,
            count=1,
            flags=re.IGNORECASE,
        )
        rewritten = re.sub(
            rf"{re.escape(variable)}\s*<=\s*{high}",
            f"{variable} < {upper.group('value')}",
            rewritten,
            count=1,
            flags=re.IGNORECASE,
        )
        if rewritten == sparql:
            return None
        return (
            rewritten,
            "request gives two numeric bounds without an inclusive marker; "
            "strict comparisons preserve the open relation interval",
        )

    @staticmethod
    def _simple_in_filter_matches(sparql: str) -> dict[str, list[re.Match[str]]]:
        """Find standalone ``FILTER (?value IN (...))`` clauses conservatively."""
        matches: dict[str, list[re.Match[str]]] = {}
        pattern = re.compile(
            r"^[ \t]*FILTER\s*\(\s*(?P<variable>\?[A-Za-z_]\w*)\s+"
            r"IN\s*\([^\n)]*\)\s*\)\s*\.?\s*$",
            re.IGNORECASE | re.MULTILINE,
        )
        for match in pattern.finditer(sparql):
            matches.setdefault(match.group("variable"), []).append(match)
        return matches

    @staticmethod
    def _remove_query_spans(sparql: str, spans: Sequence[tuple[int, int]]) -> str:
        """Remove whole, independently validated query clauses without reflow."""
        result = sparql
        for start, end in sorted(spans, reverse=True):
            result = result[:start] + result[end:]
        return result

    def redundant_identifier_filter_candidates(self, sparql: str) -> list[MappingRepairCandidate]:
        """Offer data-mapped relaxations for a contradictory ID/name conjunction.

        This is a zero-result fallback, not a broadening rule: it requires two
        OWL datatype properties with the same formal stem, separate standalone
        IN filters, a non-projected helper variable, and an active R2RML
        virtual entity that maps both properties.  The caller then executes
        every candidate and accepts exactly one nonempty result, so neither
        natural-language guesses nor result counts alone can select a rewrite.
        """
        prefixes = self._prefixes(sparql)
        triple_pattern = re.compile(
            r"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*$",
            re.IGNORECASE | re.MULTILINE,
        )
        triples = list(triple_pattern.finditer(sparql))
        filters = self._simple_in_filter_matches(sparql)
        if not triples or not filters:
            return []

        where_match = re.search(r"\bWHERE\b", sparql, re.IGNORECASE)
        select_header = sparql[:where_match.start()] if where_match else ""
        class_by_variable, _ = self._query_variable_classes(sparql)
        candidates: list[MappingRepairCandidate] = []
        seen: set[tuple[str, str]] = set()

        # ``(subject, formal_stem)`` -> one ID binding and one label binding.
        paired: dict[tuple[str, str], dict[str, tuple[URIRef, str, re.Match[str]]]] = {}
        for triple in triples:
            predicate_uri = self._expand_term(triple.group("predicate"), prefixes)
            if predicate_uri not in self.datatype_properties:
                continue
            role = self._property_identity_role(predicate_uri)
            if role is None:
                continue
            stem, kind = role
            value_variable = triple.group("object")
            is_projected = bool(
                re.search(rf"(?<!\w){re.escape(value_variable)}\b", select_header)
            )
            if len(filters.get(value_variable, [])) != 1:
                continue
            # It must occur only in its triple/filter, plus optionally in the
            # SELECT header.  A BIND/OPTIONAL/join use fails closed.  For a
            # projected display label we remove its *filter* but retain the
            # binding so the requested column remains intact.
            expected_occurrences = 3 if is_projected else 2
            if len(re.findall(rf"(?<!\w){re.escape(value_variable)}\b", sparql)) != expected_occurrences:
                continue
            paired.setdefault((triple.group("subject"), stem), {})[kind] = (
                predicate_uri,
                value_variable,
                triple,
            )

        for (subject, stem), roles in paired.items():
            if set(roles) != {"identifier", "label"}:
                continue
            id_predicate, _id_var, _id_triple = roles["identifier"]
            label_predicate, _label_var, _label_triple = roles["label"]
            subject_classes = class_by_variable.get(subject, set())
            if not subject_classes:
                continue
            matching_groups = [
                group
                for group in self.mapping_property_groups
                if group.class_uri in subject_classes
                and {id_predicate, label_predicate}.issubset(group.predicates)
            ]
            for group in matching_groups:
                for kind, (predicate, variable, triple) in roles.items():
                    filter_match = filters[variable][0]
                    is_projected = bool(
                        re.search(rf"(?<!\w){re.escape(variable)}\b", select_header)
                    )
                    spans: list[tuple[int, int]] = [(filter_match.start(), filter_match.end())]
                    if not is_projected:
                        spans.append((triple.start(), triple.end()))
                    rewritten = self._remove_query_spans(
                        sparql,
                        spans,
                    )
                    key = (group.source_key, rewritten)
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append(MappingRepairCandidate(
                        source_key=group.source_key,
                        sparql=rewritten,
                        evidence=(
                            "当前 OWL 数据属性命名与同一 R2RML 虚拟实体映射"
                            f"确认 {self._term_token(id_predicate, prefixes)} / "
                            f"{self._term_token(label_predicate, prefixes)} 是同一 {stem!r} 的"
                            "标识符与显示标签；移除其中一个独立辅助限定，等待完整查询复验："
                            f"{self._term_token(predicate, prefixes)}"
                        ),
                        score=1,
                    ))
        return candidates

    def _query_relation_source(
        self,
        sparql: str,
        class_by_variable: dict[str, set[URIRef]],
        prefixes: dict[str, str],
    ) -> tuple[set[str], dict[str, set[URIRef]]] | None:
        """Resolve compatible sources from query relations and mapping evidence.

        Every OWL object-property triple in the query must have declared
        domain/range endpoints and at least one compatible current EntityPath.
        Intersecting those path source sets models the requirement that one
        source must support the complete query relation shape.  Multiple
        sources remain valid only when they later agree on one OWL/R2RML key.
        Incomplete or mutually incompatible evidence fails closed.
        """
        analysis = self._expand_abbreviated_triples(sparql)
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|(?:\w+:|<[^>]+>)[^\s.]+)\s*\.",
            re.IGNORECASE,
        )
        source_sets: list[set[str]] = []
        endpoint_classes: dict[str, set[URIRef]] = {}

        for triple in triple_pattern.finditer(analysis):
            predicate_uri = self._expand_term(triple.group("predicate"), prefixes)
            if predicate_uri not in object_properties:
                continue
            domains = self.domains.get(predicate_uri, set())
            ranges = self.ranges.get(predicate_uri, set())
            if not domains or not ranges:
                return None

            subject = triple.group("subject")
            object_token = triple.group("object")
            compatible_subject_classes = (
                class_by_variable.get(subject, set()) & domains
            )
            if not compatible_subject_classes:
                return None

            if object_token.startswith("?"):
                compatible_object_classes = (
                    class_by_variable.get(object_token, set()) & ranges
                )
                if not compatible_object_classes:
                    return None
                endpoint_classes.setdefault(object_token, set()).update(
                    compatible_object_classes
                )

            matching_sources = {
                path.source_key
                for path in self.paths
                if path.relation_predicate == predicate_uri
                and path.class_uri in compatible_subject_classes
            }
            if not matching_sources:
                return None
            source_sets.append(matching_sources)
            endpoint_classes.setdefault(subject, set()).update(
                compatible_subject_classes
            )

        if not source_sets:
            return None
        common_sources = set.intersection(*source_sets)
        if not common_sources:
            return None
        return common_sources, endpoint_classes

    def canonical_identity_projection(
        self,
        sparql: str,
        natural_language_question: str,
    ) -> tuple[str, str] | None:
        """Replace one projected entity IRI with its unique mapped identity.

        A federated dependency can only be substituted reliably when the
        upstream query returns a concrete identity value rather than an opaque
        virtual IRI.  The actual query relations must first identify exactly
        one source through OWL domain/range and current R2RML EntityPaths.  An
        identity predicate is then selected only from that source's mapping
        groups for the projected class.

        Variable names, field suffixes, question literals, source data, and
        dataset vocabularies are never identity evidence.
        """
        if re.search(r"\b(?:iri|uri|resource\s+identifier)\b|资源标识", natural_language_question or "", re.IGNORECASE):
            return None
        select_match = re.search(
            r"\bSELECT\b(?P<distinct>\s+DISTINCT)?(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select_match:
            return None
        projected = re.findall(r"\?[A-Za-z_]\w*", select_match.group("projection"))
        if not projected:
            return None

        class_by_variable, prefixes = self._query_variable_classes(sparql)
        source_evidence = self._query_relation_source(
            sparql,
            class_by_variable,
            prefixes,
        )
        if source_evidence is None:
            return None
        source_keys, relation_endpoints = source_evidence

        analysis = self._expand_abbreviated_triples(sparql)
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.",
            re.IGNORECASE,
        )
        triples = list(triple_pattern.finditer(analysis))
        existing_variables = set(re.findall(r"\?[A-Za-z_]\w*", sparql))

        for entity_variable in projected:
            endpoint_classes = relation_endpoints.get(entity_variable, set())
            if not endpoint_classes:
                continue
            classes = {
                class_uri
                for class_uri in class_by_variable.get(entity_variable, set())
                if class_uri in endpoint_classes
                and any(
                    group.source_key in source_keys and group.class_uri == class_uri
                    for group in self.mapping_property_groups
                )
            }
            if len(classes) != 1:
                continue
            class_uri = next(iter(classes))
            per_source_identities = []
            for source_key in sorted(source_keys):
                identities = {
                    predicate
                    for group in self.mapping_property_groups
                    if group.source_key == source_key and group.class_uri == class_uri
                    for predicate in group.identity_predicates
                }
                if not identities:
                    break
                per_source_identities.append(identities)
            identity_predicates = (
                set.intersection(*per_source_identities)
                if len(per_source_identities) == len(source_keys)
                else set()
            )
            if len(identity_predicates) != 1:
                continue
            identity_predicate = next(iter(identity_predicates))

            identity_variable = None
            for triple in triples:
                if triple.group("subject") != entity_variable:
                    continue
                predicate_uri = self._expand_term(triple.group("predicate"), prefixes)
                if predicate_uri == identity_predicate:
                    identity_variable = triple.group("object")
                    break
            if identity_variable is None:
                # A neutral generated name prevents variable/predicate suffixes
                # from becoming accidental semantic evidence.
                candidate_variable = "?__fqma_identity"
                suffix = 2
                identity_variable = candidate_variable
                while identity_variable in existing_variables:
                    identity_variable = f"{candidate_variable}_{suffix}"
                    suffix += 1
                predicate_token = self._term_token(identity_predicate, prefixes)
                insertion = f"\n  {entity_variable} {predicate_token} {identity_variable} ."
                closing = mask_sparql_comments_and_strings(sparql).rfind("}")
                rewritten = (
                    sparql[:closing].rstrip() + insertion + "\n" + sparql[closing:]
                    if closing != -1
                    else sparql.rstrip() + insertion
                )
            else:
                rewritten = sparql

            # Restrict replacement to the SELECT header; a relationship or
            # dependency filter must continue to use the entity variable.
            header = rewritten[:select_match.end("projection")]
            replaced_header = re.sub(
                rf"(?<!\w){re.escape(entity_variable)}\b",
                identity_variable,
                header,
                count=1,
            )
            if replaced_header == header:
                continue
            rewritten = replaced_header + rewritten[select_match.end("projection"):]
            # Replacing an entity IRI with an identity already projected by
            # the model can create ``SELECT ?name ?name``.  Deduplicate only
            # simple variable-only projections; expressions remain untouched.
            refreshed = re.search(
                r"\bSELECT\b(?P<distinct>\s+DISTINCT)?(?P<projection>.*?)\bWHERE\b",
                rewritten,
                re.IGNORECASE | re.DOTALL,
            )
            if refreshed:
                projection_text = refreshed.group("projection")
                variables = re.findall(r"\?[A-Za-z_]\w*", projection_text)
                residue = re.sub(r"\?[A-Za-z_]\w*", "", projection_text).strip()
                if variables and not residue:
                    variables = list(dict.fromkeys(variables))
                    prefix = "SELECT DISTINCT " if refreshed.group("distinct") else "SELECT "
                    replacement = prefix + " ".join(variables) + " WHERE"
                    rewritten = (
                        rewritten[:refreshed.start()]
                        + replacement
                        + rewritten[refreshed.end():]
                    )
            return (
                rewritten,
                "查询中的实际关系谓词经 OWL domain/range 与 R2RML EntityPath "
                f"定位到兼容 source_key={','.join(sorted(source_keys))}；这些来源中当前类共同且唯一的 "
                "subject-template 身份属性为 "
                f"{self._term_token(identity_predicate, prefixes)}，"
                "将虚拟实体投影改为可联邦传递的身份字段",
            )
        return None

    @staticmethod
    def _alpha_rename_sparql_variable(sparql: str, old: str, new: str) -> str:
        """Rename a variable outside literals, IRIs and comments only."""
        if not sparql or old == new:
            return sparql
        output: list[str] = []
        index = 0
        delimiter = ""
        in_comment = False
        while index < len(sparql):
            if in_comment:
                char = sparql[index]
                output.append(char)
                index += 1
                if char in "\r\n":
                    in_comment = False
                continue
            if delimiter:
                if sparql[index] == "\\" and index + 1 < len(sparql):
                    output.append(sparql[index:index + 2])
                    index += 2
                    continue
                if sparql.startswith(delimiter, index):
                    output.append(delimiter)
                    index += len(delimiter)
                    delimiter = ""
                    continue
                output.append(sparql[index])
                index += 1
                continue

            if sparql[index] == "#":
                in_comment = True
                output.append("#")
                index += 1
                continue
            if sparql.startswith('"""', index) or sparql.startswith("'''", index):
                delimiter = sparql[index:index + 3]
                output.append(delimiter)
                index += 3
                continue
            if sparql[index] in {'"', "'"}:
                delimiter = sparql[index]
                output.append(delimiter)
                index += 1
                continue
            iri_match = re.match(r"<[^\s>]*>", sparql[index:])
            if iri_match:
                output.append(iri_match.group(0))
                index += len(iri_match.group(0))
                continue
            variable_match = re.match(r"\?[A-Za-z_]\w*", sparql[index:])
            if variable_match:
                token = variable_match.group(0)
                output.append(new if token == old else token)
                index += len(token)
                continue
            output.append(sparql[index])
            index += 1
        return "".join(output)

    def _split_self_bound_dependency_key(
        self, sparql: str, target: str, class_uri: URIRef, key: URIRef, prefixes: dict
    ) -> str | None:
        """Split resource positions from a self-bound scalar key in a flat BGP."""
        structural = mask_sparql_comments_and_strings(sparql)
        if structural.count("{") != 1 or structural.count("}") != 1:
            return None
        if key not in self.datatype_properties or self.class_key_properties.get(class_uri) != {key}:
            return None
        start = structural.index("{") + 1
        end = structural.index("}", start)
        body = structural[start:end]
        # Keep the public variable, its aliases and its scalar constraints.
        # Only explicitly typed RDF-resource positions may receive a new name.
        excluded = set()
        for match in re.finditer(r"\bFILTER\s*\(", body, re.IGNORECASE):
            depth = 1
            pos = match.end()
            while depth and pos < len(body):
                depth += (body[pos] == "(") - (body[pos] == ")")
                pos += 1
            if depth:
                return None
            if re.search(r"\b(?:isIRI|isURI|sameTerm)\s*\(", body[match.start():pos], re.IGNORECASE):
                return None
            excluded.update(range(match.start(), pos))
        graph = "".join(" " if pos in excluded else ch for pos, ch in enumerate(body))
        var = r"\?[A-Za-z_]\w*"
        name = r"(?:<[^<>\s]+>|[A-Za-z_][\w.-]*:[\w.-]+)"
        triple = re.compile(rf"(?P<s>{var})\s+(?P<p>a|{name})\s+(?P<o>{var}|{name})\s*\.")
        resource, scalar, types = set(), set(), set()
        self_bindings = 0
        for m in triple.finditer(graph):
            subject, predicate, obj = m.group("s", "p", "o")
            if target not in (subject, obj):
                continue
            pred = RDF.type if predicate == "a" else self._expand_term(predicate, prefixes)
            if pred is None:
                return None
            if subject == target:
                resource.add(m.span("s"))
                if pred == RDF.type:
                    types.add(self._expand_term(obj, prefixes))
            if obj != target:
                continue
            if subject == target and pred == key:
                scalar.add(m.span("o"))
                self_bindings += 1
            elif (pred, RDF.type, OWL.ObjectProperty) in self.ontology:
                resource.add(m.span("o"))
            else:
                return None
        occurrences = {m.span() for m in re.finditer(re.escape(target) + r"(?!\w)", graph)}
        if self_bindings != 1 or types != {class_uri} or occurrences != resource | scalar:
            return None
        occupied = set(re.findall(var, structural))
        fresh = "?__fqma_dependency_resource"
        suffix = 2
        while fresh in occupied:
            fresh = f"?__fqma_dependency_resource_{suffix}"
            suffix += 1
        for left, right in sorted(resource, reverse=True):
            sparql = sparql[:start + left] + fresh + sparql[start + right:]
        return sparql

    def _bind_colliding_handoff_key(
        self, sparql: str, match: re.Match, class_uri: URIRef, key: URIRef, prefixes: dict
    ) -> str | None:
        """Keep the public scalar column when its name was reused for the RDF node."""
        target = match["target"]
        if key not in self.datatype_properties or self.class_key_properties.get(class_uri) != {key}:
            return None
        structural = mask_sparql_comments_and_strings(sparql)
        outer = self._outer_bgp_offsets(structural)
        if match.start() not in outer or re.search(r"\b(?:UNION|MINUS|SERVICE|EXISTS|GRAPH)\b", structural, re.I):
            return None
        body_start = structural.index("{") + 1
        if re.search(r"\b(?:SELECT|ASK|CONSTRUCT|DESCRIBE)\b", structural[body_start:], re.I):
            return None
        var = r"\?[A-Za-z_]\w*"
        term = r"(?:<[^<>\s]+>|[A-Za-z_][\w.-]*:[\w.-]+)"
        triple = re.compile(rf"(?P<s>{var})\s+(?P<p>a|{term})\s+(?P<o>{var}|{term})\s*\.")
        resources = set()
        key_objects = []
        types = set()
        for t in triple.finditer(structural, body_start):
            if target not in (t["s"], t["o"]):
                continue
            if t.start() not in outer:
                return None
            predicate = RDF.type if t["p"] == "a" else self._expand_term(t["p"], prefixes)
            if t["s"] == target:
                resources.add(t.span("s"))
                if predicate == RDF.type:
                    types.add(self._expand_term(t["o"], prefixes))
                elif predicate == key:
                    key_objects.append(t["o"])
            if t["o"] == target:
                if (predicate, RDF.type, OWL.ObjectProperty) not in self.ontology:
                    return None
                resources.add(t.span("o"))
        occurrences = {m.span() for m in re.compile(re.escape(target) + r"(?!\w)").finditer(structural, body_start)}
        if types != {class_uri} or len(key_objects) > 1 or occurrences != resources | {match.span("target")}:
            return None
        occupied = set(re.findall(var, structural))
        fresh = "?__fqma_dependency_resource"
        index = 2
        while fresh in occupied:
            fresh = f"?__fqma_dependency_resource_{index}"
            index += 1
        if key_objects:
            # The key already has a scalar name, possibly used elsewhere in
            # this query. Bind the public projection to the very same value.
            value = key_objects[0]
            if not value.startswith("?"):
                return None
            binding = f"BIND({value} AS {target})"
        else:
            binding = f"{fresh} {self._term_token(key, prefixes)} {target} ."
        # Put BIND after the triples that produce its input. FILTER is
        # evaluated over the complete enclosing group independent of order.
        closing = self._outer_graph_closing_brace(sparql)
        if closing < match.end():
            return None
        rewritten = sparql[:closing] + f"\n  {binding}\n" + sparql[closing:]
        for start, end in sorted(resources, reverse=True):
            rewritten = rewritten[:start] + fresh + rewritten[end:]
        return rewritten

    def align_dependency_identity(
        self,
        sparql: str,
        dependencies: Sequence[dict],
    ) -> tuple[str, str] | None:
        """Align one ``<<SUBQUERY_n>>`` filter with a mapped identity field.

        SPARQL variables identify virtual RDF resources, while a federated
        execution boundary can only carry scalar values.  When the upstream
        query has already projected a unique R2RML identity property and the
        downstream filter still targets the resource variable itself, add the
        same formally mapped identity binding on the downstream resource and
        move only that filter to the scalar variable.

        The rule fails closed unless the two resource variables have exactly
        the same OWL-inferred class and that class has exactly one active
        R2RML identity predicate.  It therefore never guesses a column name
        from a variable, an entity mention, or a benchmark result.
        """
        if not dependencies:
            return None

        by_id = {
            str(item.get("id")): item
            for item in dependencies
            if item.get("id") is not None and item.get("generated_sparql")
        }
        if not by_id:
            return None

        placeholder_pattern = re.compile(
            r"FILTER\s*\(\s*(?P<target>\?[A-Za-z_]\w*)\s+IN\s*\(\s*"
            r"<<SUBQUERY_(?P<dependency>\d+)>>\s*\)\s*\)",
            re.IGNORECASE,
        )
        current_classes, prefixes = self._query_variable_classes(sparql)
        existing_variables = set(re.findall(r"\?[A-Za-z_]\w*", sparql))
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.",
            re.IGNORECASE,
        )
        current_triples = list(triple_pattern.finditer(sparql))

        for filter_match in placeholder_pattern.finditer(mask_sparql_comments_and_strings(sparql)):
            dependency = by_id.get(filter_match.group("dependency"))
            if dependency is None:
                continue
            upstream = str(dependency.get("generated_sparql", ""))
            select_match = re.search(
                r"\bSELECT\b\s*(?:DISTINCT\s+)?(?P<projection>.*?)\bWHERE\b",
                upstream,
                re.IGNORECASE | re.DOTALL,
            )
            if not select_match:
                continue
            projection_text = select_match.group("projection")
            upstream_projection = re.findall(r"\?[A-Za-z_]\w*", projection_text)
            # The federated executor transfers output columns in SELECT order.
            # Accept a multi-column contract only when every output is a bare
            # variable; for expressions/aliases, a regex variable occurrence
            # is not necessarily the first result column and must fail closed.
            projection_residue = re.sub(
                r"\?[A-Za-z_]\w*",
                "",
                projection_text,
            ).strip()
            if not upstream_projection or projection_residue:
                continue
            upstream_has_multiple_columns = len(upstream_projection) > 1
            upstream_classes, upstream_prefixes = self._query_variable_classes(upstream)
            upstream_triples = list(triple_pattern.finditer(upstream))
            # The projected scalar is the *object* of its identity property,
            # so it does not itself inherit the class.  Trace it back to the
            # typed resource subject and verify that this exact predicate is
            # the class's unique mapped identity.
            source_classes_by_projection: dict[str, set[URIRef]] = {}
            for projected_variable in upstream_projection:
                source_classes: set[URIRef] = set()
                for triple in upstream_triples:
                    if triple.group("object") != projected_variable:
                        continue
                    subject_classes = upstream_classes.get(
                        triple.group("subject"), set()
                    )
                    if len(subject_classes) != 1:
                        continue
                    subject_class = next(iter(subject_classes))
                    identity_predicates = {
                        predicate
                        for group in self.mapping_property_groups
                        if group.class_uri == subject_class
                        for predicate in group.identity_predicates
                    }
                    if (
                        len(identity_predicates) == 1
                        and self._expand_term(
                            triple.group("predicate"), upstream_prefixes
                        )
                        == next(iter(identity_predicates))
                    ):
                        source_classes.add(subject_class)
                source_classes_by_projection[projected_variable] = source_classes

            declared_handoff_class = str(
                dependency.get("handoff_output_class", "") or ""
            ).strip()
            if declared_handoff_class:
                requested_local = self._term_local_name(
                    declared_handoff_class
                ).casefold()
                handoff_candidates = [
                    (variable, classes)
                    for variable, classes in source_classes_by_projection.items()
                    if len(classes) == 1
                    and self._term_local_name(next(iter(classes))).casefold()
                    == requested_local
                ]
                if len(handoff_candidates) != 1:
                    continue
                upstream_identity_variable, source_classes = handoff_candidates[0]
            else:
                # Compatibility for callers without the new planner metadata:
                # retain the historical single/first-column proof, but never
                # use it when a declared hand-off class failed to resolve.
                upstream_identity_variable = upstream_projection[0]
                source_classes = source_classes_by_projection.get(
                    upstream_identity_variable, set()
                )
            target_classes = current_classes.get(filter_match.group("target"), set())
            if len(source_classes) != 1:
                continue
            class_uri = next(iter(source_classes))
            identity_predicates = {
                predicate
                for group in self.mapping_property_groups
                if group.class_uri == class_uri
                for predicate in group.identity_predicates
            }
            if len(identity_predicates) != 1:
                continue
            identity_predicate = next(iter(identity_predicates))

            target_variable = filter_match.group("target")
            if any(
                triple.group("subject") == target_variable == triple.group("object")
                and self._expand_term(triple.group("predicate"), prefixes) == identity_predicate
                for triple in current_triples
            ):
                split = self._split_self_bound_dependency_key(
                    sparql, target_variable, class_uri, identity_predicate, prefixes
                )
                if split is not None:
                    return split, "按上游标量映射与 OWL 唯一键，将复用同名变量的 RDF 资源与标量身份分开"
                continue
            if target_classes != source_classes:
                continue
            if target_variable == upstream_identity_variable and upstream_has_multiple_columns:
                split = self._bind_colliding_handoff_key(
                    sparql, filter_match, class_uri, identity_predicate, prefixes
                )
                if split is not None:
                    return split, "按上游交接类的唯一映射键绑定标量列，保留下游独立的实体变量"
                continue
            identity_variable = None
            for triple in current_triples:
                if triple.group("subject") != target_variable:
                    continue
                if self._expand_term(triple.group("predicate"), prefixes) == identity_predicate:
                    identity_variable = triple.group("object")
                    break

            rewritten = sparql
            if identity_variable is None:
                # Reuse the upstream column name when it is free.  This keeps
                # the dependency contract explicit and makes the later
                # placeholder replacement choose the intended projection.
                identity_variable = upstream_identity_variable
                if identity_variable in existing_variables:
                    # With multiple upstream columns, the executor can choose
                    # the hand-off only when the downstream FILTER uses that
                    # exact projection name. A collision with another local
                    # variable is ambiguous, so do not invent an alias.
                    if upstream_has_multiple_columns:
                        continue
                    identity_variable = "?__fqma_dependency_identity"
                    suffix = 2
                    while identity_variable in existing_variables:
                        identity_variable = f"?__fqma_dependency_identity_{suffix}"
                        suffix += 1
                predicate_token = self._term_token(identity_predicate, prefixes)
                closing = mask_sparql_comments_and_strings(rewritten).rfind("}")
                if closing == -1:
                    continue
                insertion = (
                    f"\n  {target_variable} {predicate_token} "
                    f"{identity_variable} ."
                )
                rewritten = (
                    rewritten[:closing].rstrip()
                    + insertion
                    + "\n"
                    + rewritten[closing:]
                )

            rename_identity_to_handoff_projection = (
                upstream_has_multiple_columns
                and identity_variable != upstream_identity_variable
            )
            if (
                rename_identity_to_handoff_projection
                and upstream_identity_variable in existing_variables
            ):
                # Alpha-renaming would capture an unrelated downstream
                # variable.  Keep the original query rather than guessing.
                continue

            start, end = filter_match.span("target")
            rewritten = rewritten[:start] + identity_variable + rewritten[end:]
            if target_variable == upstream_identity_variable and identity_variable != target_variable:
                # The projected name came from the upstream scalar key. Using
                # that name for the RDF subject in this step would expose its
                # internal IRI alongside the actual cross-source identifier.
                header = re.search(
                    r"\bSELECT\s+(?:(?:DISTINCT|REDUCED)\s+)?"
                    r"(?P<fields>(?:\?[A-Za-z_]\w*\s+)+)WHERE\b",
                    mask_sparql_comments_and_strings(rewritten),
                    re.IGNORECASE,
                )
                if header and target_variable in header["fields"].split():
                    fields = [identity_variable if v == target_variable else v
                              for v in header["fields"].split()]
                    rewritten = (rewritten[:header.start("fields")]
                                 + " ".join(dict.fromkeys(fields)) + " "
                                 + rewritten[header.end("fields"):])
            if rename_identity_to_handoff_projection:
                # A pre-existing mapped identity binding may use a local name
                # that differs from the selected upstream hand-off column.  Alpha-renaming
                # that variable is semantics-preserving and lets the executor
                # select the declared column without falling back to another.
                rewritten = self._alpha_rename_sparql_variable(
                    rewritten,
                    identity_variable,
                    upstream_identity_variable,
                )
            return (
                rewritten,
                "当前 OWL 类型与 R2RML subject template 共同确认上下游是同一虚拟实体；"
                "将依赖过滤对齐到 OWL 交接类的唯一可传递身份字段",
            )
        return None

    def _parse_binding(
        self,
        sparql: str,
        *,
        allow_dependency_placeholder: bool = False,
    ) -> QueryEntityBinding | None:
        analysis_sparql = self._expand_abbreviated_triples(sparql)
        prefixes = self._prefixes(analysis_sparql)
        dependency_label_variables = (
            self._dependency_placeholder_label_variables(analysis_sparql)
            if allow_dependency_placeholder
            else set()
        )
        triples = list(re.finditer(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>"
            r"\?[A-Za-z_]\w*|"
            r"\"(?:\\.|[^\"\\])*\"(?:@[A-Za-z-]+|\^\^(?:\w+:[^\s.]+|<[^>]+>))?|"
            r"'(?:\\.|[^'\\])*'(?:@[A-Za-z-]+|\^\^(?:\w+:[^\s.]+|<[^>]+>))?|"
            r"(?:\w+:|<[^>]+>)[^\s.]+"
            r")\s*\.",
            analysis_sparql,
            re.IGNORECASE,
        ))
        typed: dict[str, tuple[str, URIRef]] = {}
        for triple in triples:
            predicate = triple.group("predicate")
            if predicate.lower() not in {"rdf:type", "a"}:
                continue
            class_uri = self._expand_term(triple.group("object"), prefixes)
            if class_uri:
                typed[triple.group("subject")] = (triple.group("object"), class_uri)

        # A generated query is still structurally interpretable when it omits
        # an explicit ``rdf:type`` triple: OWL gives the domain of each
        # property.  Infer a type only when every available domain assertion
        # for that variable agrees on exactly one class.  This is deliberately
        # fail-closed for ambiguous properties, so a repair cannot invent a
        # class from a natural-language guess or a benchmark-specific rule.
        inferred_domains: dict[str, set[URIRef]] = {}
        for triple in triples:
            predicate = triple.group("predicate")
            if predicate.lower() in {"rdf:type", "a"}:
                continue
            predicate_uri = self._expand_term(predicate, prefixes)
            if predicate_uri is None:
                continue
            domains = self.domains.get(predicate_uri, set())
            if domains:
                inferred_domains.setdefault(triple.group("subject"), set()).update(domains)
        for subject, domains in inferred_domains.items():
            if subject in typed or len(domains) != 1:
                continue
            class_uri = next(iter(domains))
            typed[subject] = (self._term_token(class_uri, prefixes), class_uri)

        binding_triples = triples
        if dependency_label_variables:
            # A query may also contain ordinary literal qualifiers.  For this
            # formal-only mode the dependency-constrained label is the source
            # identity anchor, independent of triple order in generated text.
            binding_triples = sorted(
                triples,
                key=lambda triple: (
                    0
                    if triple.group("object") in dependency_label_variables
                    else 1,
                    triple.start(),
                ),
            )

        for triple in binding_triples:
            subject = triple.group("subject")
            if subject not in typed:
                continue
            predicate = triple.group("predicate")
            if predicate.lower() in {"rdf:type", "a"}:
                continue
            label_uri = self._expand_term(predicate, prefixes)
            object_token = triple.group("object")
            if not label_uri:
                continue
            label_variable = object_token if object_token.startswith("?") else ""
            if label_variable:
                literal = self._filter_literal_for_variable(analysis_sparql, label_variable)
                dependency_constrained = label_variable in dependency_label_variables
            else:
                dependency_constrained = False
                literal_match = re.fullmatch(
                    r"(?P<quote>['\"])(?P<value>(?:\\.|(?!\1).)*)\1"
                    r"(?:@[A-Za-z-]+|\^\^(?:\w+:[^\s.]+|<[^>]+>))?",
                    object_token,
                )
                literal = (
                    literal_match.group("value")
                    .replace(r'\\"', '"')
                    .replace(r"\\'", "'")
                    if literal_match
                    else None
                )
            if not literal and not dependency_constrained:
                continue
            for relation in triples:
                if relation.group("subject") != subject:
                    continue
                relation_uri = self._expand_term(relation.group("predicate"), prefixes)
                target = relation.group("object")
                if not relation_uri or not target.startswith("?"):
                    continue
                # Only an OWL ObjectProperty can define an entity path.  A
                # datatype qualifier with a variable object (host, score,
                # direction, etc.) may appear earlier in generated SPARQL and
                # must never impersonate the relationship edge.
                if relation_uri not in self.relation_text:
                    continue
                if relation_uri == label_uri or relation.group("predicate").lower() in {"rdf:type", "a"}:
                    continue
                target_class = typed.get(target, ("", None))[1]
                return QueryEntityBinding(
                    subject=subject,
                    class_token=typed[subject][0],
                    class_uri=typed[subject][1],
                    label_token=predicate,
                    label_uri=label_uri,
                    label_variable=label_variable,
                    relation_token=relation.group("predicate"),
                    relation_uri=relation_uri,
                    target=target,
                    target_class_uri=target_class,
                    # Formal subject alignment never interprets this empty
                    # marker as a source value.  Data-probing call sites use
                    # the default parser mode and therefore cannot reach it.
                    literal=literal or "",
                    prefixes=prefixes,
                )
        return None

    def _parse_misowned_causal_target_binding(
        self,
        sparql: str,
        question: str,
    ) -> tuple[QueryEntityBinding, str, str, str] | None:
        """Recognize a causal input literal attached to the relation target.

        In ``targets induced by X``, ``X`` identifies the relation source, not
        the returned target.  A generator can nevertheless attach ``X`` to
        the target's ``owl:hasKey``.  This parser accepts only one direct OWL
        edge, one target key literal, and one source key binding, and requires
        the target class noun to occur before the causal connector in the
        request.  It reads no source values; those are verified later.
        """
        analysis = self._expand_abbreviated_triples(sparql)
        prefixes = self._prefixes(analysis)
        triple_pattern = re.compile(
            r"(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>a|(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|"
            r'"(?:\\.|[^"\\])*"(?:@[A-Za-z-]+|\^\^(?:\w+:[^\s.]+|<[^>]+>))?|'
            r"'(?:\\.|[^'\\])*'(?:@[A-Za-z-]+|\^\^(?:\w+:[^\s.]+|<[^>]+>))?|"
            r"(?:\w+:|<[^>]+>)[^\s.]+)\s*\.",
            re.IGNORECASE,
        )
        triples = list(triple_pattern.finditer(analysis))
        typed: dict[str, tuple[str, URIRef]] = {}
        for triple in triples:
            if triple.group("predicate").casefold() not in {"a", "rdf:type"}:
                continue
            class_uri = self._expand_term(triple.group("object"), prefixes)
            if isinstance(class_uri, URIRef):
                typed[triple.group("subject")] = (
                    triple.group("object"),
                    class_uri,
                )

        def literal_value(token: str) -> str | None:
            match = re.fullmatch(
                r'(?P<quote>[\'"])(?P<value>(?:\\.|(?!\1).)*)\1'
                r"(?:@[A-Za-z-]+|\^\^(?:\w+:[^\s.]+|<[^>]+>))?",
                token,
            )
            return match.group("value") if match else None

        def causal_target(class_uri: URIRef, value: str) -> bool:
            aliases = set(self._class_noun_aliases(class_uri))
            generic_suffixes = {"name", "type", "record", "entity", "result"}
            for alias in tuple(aliases):
                words = alias.split()
                if len(words) > 1 and words[-1] in generic_suffixes:
                    aliases.add(" ".join(words[:-1]))
            if not aliases:
                return False
            for occurrence in re.finditer(
                re.escape(value),
                question or "",
                re.IGNORECASE,
            ):
                prefix = question[max(0, occurrence.start() - 180):occurrence.start()]
                connector = re.search(
                    r"\b(?:induced\s+by|caused\s+by|driven\s+by|"
                    r"mediated\s+by|following|after|under|in\s+response\s+to)\b"
                    r"(?:\s+[A-Za-z][A-Za-z-]*){0,3}\s*$",
                    prefix,
                    re.IGNORECASE,
                )
                if connector is None:
                    continue
                target_clause = re.split(
                    r"[,.;?!\u3002\uff0c\uff1b\uff01\uff1f]",
                    prefix[:connector.start()],
                )[-1].casefold()
                if any(re.search(
                    rf"(?<![a-z0-9]){re.escape(alias)}(?:s|es)?(?![a-z0-9])",
                    target_clause,
                ) for alias in aliases if re.fullmatch(r"[a-z0-9 ]+", alias)):
                    return True
            return False

        matches: list[tuple[QueryEntityBinding, str, str, str]] = []
        for relation in triples:
            source = relation.group("subject")
            target = relation.group("object")
            relation_uri = self._expand_term(
                relation.group("predicate"),
                prefixes,
            )
            if (
                source not in typed
                or not target.startswith("?")
                or target not in typed
                or relation_uri not in self.relation_text
            ):
                continue
            source_class_token, source_class = typed[source]
            _target_class_token, target_class = typed[target]
            target_keys = self.class_key_properties.get(target_class, set())
            source_keys = self.class_key_properties.get(source_class, set())
            if len(source_keys) != 1 or not target_keys:
                continue
            source_key = next(iter(source_keys))
            source_labels = [
                triple
                for triple in triples
                if triple.group("subject") == source
                and self._expand_term(triple.group("predicate"), prefixes)
                == source_key
                and triple.group("object").startswith("?")
            ]
            if len(source_labels) > 1:
                continue
            target_literals: list[tuple[re.Match[str], str, str]] = []
            for triple in triples:
                if triple.group("subject") != target:
                    continue
                predicate_uri = self._expand_term(
                    triple.group("predicate"),
                    prefixes,
                )
                object_token = triple.group("object")
                value = literal_value(object_token)
                if predicate_uri not in target_keys:
                    continue
                if value:
                    target_literals.append((triple, value, object_token))
                    continue
                if object_token.startswith("?"):
                    filtered = self._filter_literal_for_variable(
                        analysis,
                        object_token,
                    )
                    if filtered:
                        target_literals.append((
                            triple,
                            filtered,
                            object_token,
                        ))
            if len(target_literals) != 1:
                continue
            target_literal, value, target_object = target_literals[0]
            if not causal_target(target_class, value):
                continue
            source_label = source_labels[0] if source_labels else None
            matches.append((
                QueryEntityBinding(
                    subject=source,
                    class_token=source_class_token,
                    class_uri=source_class,
                    label_token=(
                        source_label.group("predicate")
                        if source_label is not None
                        else self._term_token(source_key, prefixes)
                    ),
                    label_uri=source_key,
                    label_variable=(
                        source_label.group("object")
                        if source_label is not None
                        else ""
                    ),
                    relation_token=relation.group("predicate"),
                    relation_uri=relation_uri,
                    target=target,
                    target_class_uri=target_class,
                    literal=value,
                    prefixes=prefixes,
                ),
                target,
                target_literal.group("predicate"),
                target_object,
            ))
        return matches[0] if len(matches) == 1 else None

    def _rewrite_misowned_causal_target_binding(
        self,
        query: str,
        binding: QueryEntityBinding,
        target_subject: str,
        target_label_token: str,
        target_object: str,
        path: EntityPath,
        label_value: str,
    ) -> str | None:
        """Move one proven causal input from the target key to the source key."""
        prefixes = binding.prefixes
        rewritten = self._replace_once(
            query,
            binding.class_token,
            self._term_token(path.class_uri, prefixes),
        )
        rewritten = self._replace_once(
            rewritten,
            binding.relation_token,
            self._term_token(path.relation_predicate, prefixes),
        )
        escaped = self._escape_sparql_literal(label_value)
        if binding.label_variable:
            source_pattern = re.compile(
                rf"(?m)^(?P<indent>[ \t]*){re.escape(binding.subject)}\s+"
                rf"{re.escape(binding.label_token)}\s+"
                rf"{re.escape(binding.label_variable)}\s*\.\s*$",
                re.IGNORECASE,
            )
            source_match = source_pattern.search(rewritten)
            if source_match is None:
                return None
            rewritten = source_pattern.sub(
                f'{source_match.group("indent")}{binding.subject} '
                f'{self._term_token(path.label_predicate, prefixes)} "{escaped}" .',
                rewritten,
                count=1,
            )
        else:
            class_token = self._term_token(path.class_uri, prefixes)
            type_pattern = re.compile(
                rf"(?m)^(?P<indent>[ \t]*){re.escape(binding.subject)}\s+"
                rf"(?P<type>a|rdf:type)\s+{re.escape(class_token)}\s*\.\s*$",
                re.IGNORECASE,
            )
            type_match = type_pattern.search(rewritten)
            if type_match is None:
                return None
            source_label_line = (
                f'{type_match.group("indent")}{binding.subject} '
                f'{self._term_token(path.label_predicate, prefixes)} "{escaped}" .'
            )
            rewritten = type_pattern.sub(
                type_match.group(0) + "\n" + source_label_line,
                rewritten,
                count=1,
            )

        if target_object.startswith("?"):
            filter_pattern = re.compile(
                rf"(?mi)^[ \t]*FILTER\s*\(\s*{re.escape(target_object)}\s*=\s*"
                rf'''([\'"]){re.escape(binding.literal)}\1\s*\)\s*\n?''',
            )
            if len(filter_pattern.findall(rewritten)) != 1:
                return None
            return filter_pattern.sub("", rewritten, count=1)

        target_pattern = re.compile(
            rf"(?m)^[ \t]*{re.escape(target_subject)}\s+"
            rf"{re.escape(target_label_token)}\s+"
            rf'''([\'"]){re.escape(binding.literal)}\1\s*\.\s*\n?''',
            re.IGNORECASE,
        )
        if len(target_pattern.findall(rewritten)) != 1:
            return None
        return target_pattern.sub("", rewritten, count=1)

    def validate_causal_input_relocation_candidate(
        self,
        original_sparql: str,
        candidate_sparql: str,
        question: str,
        source_key: str,
    ) -> bool:
        """Reconstruct a causal-input relocation without trusting metadata."""
        parsed = self._parse_misowned_causal_target_binding(
            original_sparql,
            question,
        )
        candidate_binding = self._parse_binding(candidate_sparql)
        if parsed is None or candidate_binding is None:
            return False
        binding, target_subject, target_label_token, target_object = parsed
        matching_paths = [
            path
            for path in self.paths
            if path.source_key == source_key
            and path.class_uri == candidate_binding.class_uri
            and path.label_predicate == candidate_binding.label_uri
            and path.relation_predicate == candidate_binding.relation_uri
            and self._relation_matches_target(
                path,
                binding.target_class_uri,
            )
        ]
        if len(matching_paths) != 1 or not candidate_binding.literal:
            return False
        reconstructed = self._rewrite_misowned_causal_target_binding(
            original_sparql,
            binding,
            target_subject,
            target_label_token,
            target_object,
            matching_paths[0],
            candidate_binding.literal,
        )
        return reconstructed == candidate_sparql

    @staticmethod
    def _question_phrases(question: str, literal: str) -> list[str]:
        """Extract candidate long forms next to parenthetical aliases, generically."""
        values: list[str] = []
        # The generator may drop one request-local modifier immediately before
        # an entity name (for example a formulation/type word) while keeping
        # the rest of the literal.  Recover only that adjacent surface form
        # from the current question.  It is merely a probe candidate: the
        # active mapped source must return the complete canonical label before
        # any rewrite is allowed.
        if question and literal:
            stopwords = {
                "by", "after", "following", "under", "with", "from",
                "through", "via", "using", "for", "of", "to", "in",
                "the", "a", "an", "whose", "which", "that",
            }
            for occurrence in re.finditer(
                re.escape(literal),
                question,
                re.IGNORECASE,
            ):
                prefix = question[max(0, occurrence.start() - 80):occurrence.start()]
                prefix_tokens = re.findall(
                    r"[A-Za-z][A-Za-z0-9_-]*",
                    prefix,
                )
                if (
                    prefix_tokens
                    and prefix_tokens[-1].casefold() not in stopwords
                ):
                    values.append(f"{prefix_tokens[-1]} {literal}")
        # Prefer the generated literal with a trailing parenthetical alias
        # removed.  This common surface-form normalization is schema agnostic,
        # and the value still has to be read back from the active Mapping
        # source before any query can be rewritten.
        without_parenthetical = re.sub(r"\s*\([^()]{1,40}\)\s*$", "", literal or "").strip()
        if without_parenthetical:
            values.append(without_parenthetical)
        values.append(literal)
        # Add only ordinary final-word singular inflections.  Every variant is
        # still looked up in the active source and can rewrite a query only
        # when that real identity is returned.  This covers surface forms such
        # as ``... drugs`` vs a stored ``... drug`` without a domain lexicon.
        literal_words = re.findall(r"[A-Za-z][A-Za-z0-9_-]*", literal or "")
        if literal_words:
            last = literal_words[-1]
            singular = ""
            lowered = last.casefold()
            if lowered.endswith("ies") and len(last) > 4:
                singular = last[:-3] + "y"
            elif re.search(r"(?:ches|shes|xes|zes|ses)$", lowered) and len(last) > 4:
                singular = last[:-2]
            elif lowered.endswith("s") and not lowered.endswith(("ss", "us", "is")) and len(last) > 3:
                singular = last[:-1]
            if singular:
                values.append(" ".join([*literal_words[:-1], singular]))
        # A generated label can include a descriptive modifier while the data
        # stores the canonical suffix (for example, a product/formulation
        # modifier before a multi-token scientific name).  Probe only longer
        # suffixes and a concise head-tail form; each value is still verified
        # against the active Mapping source before it can rewrite a query.
        literal_tokens = re.findall(r"[A-Za-z][A-Za-z0-9_-]*", literal or "")
        if len(literal_tokens) >= 3:
            for start in range(1, len(literal_tokens) - 1):
                values.append(" ".join(literal_tokens[start:]))
            values.append(f"{literal_tokens[0]} {literal_tokens[-1]}")
        for match in re.finditer(r"\(([A-Za-z][A-Za-z0-9_-]{1,20})\)", question or ""):
            # Identifier-like parentheticals are often pathway/version codes,
            # not aliases for the entity being repaired. Treating all of them
            # as labels produces unnecessary probes and can broaden a repair.
            if re.fullmatch(r"[A-Za-z]{2,8}\d{2,}", match.group(1)):
                continue
            before = question[max(0, match.start() - 140):match.start()]
            tokens = re.findall(r"[A-Za-z][A-Za-z0-9_-]*", before)
            for width in range(2, min(7, len(tokens)) + 1):
                values.append(" ".join(tokens[-width:]))
            values.append(match.group(1))
        for quoted in re.findall(r"['\"]([^'\"]{2,100})['\"]", question or ""):
            values.append(quoted)
        # Preserve evidence quality order instead of sorting only by length:
        # an instruction-adjacent phrase can be longer than the entity label.
        # The first entries are derived directly from the failed literal, then
        # nearby long forms, suffixes and finally short aliases.
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))

    @staticmethod
    def _local_tokens(uri: URIRef) -> set[str]:
        local = str(uri).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", local)
        return {token.casefold() for token in re.findall(r"[A-Za-z0-9]+", expanded)}

    def _path_probe_priority(
        self,
        binding: QueryEntityBinding,
        path: EntityPath,
    ) -> tuple[int, int, int, int, str, str, str]:
        """Order read-only probes by formal similarity to the failed path.

        Probe budgets are intentionally small.  Mapping file order must not
        decide whether the current entity path or a one-token class variant is
        ever examined.  This ranking uses only OWL/R2RML identifiers and the
        generated query—never benchmark terms, answers, or source values.
        """
        current_tokens = self._local_tokens(binding.relation_uri)
        candidate_tokens = self._local_tokens(path.relation_predicate)
        overlap = len(current_tokens & candidate_tokens)
        return (
            1 if path.relation_predicate == binding.relation_uri else 0,
            1 if path.class_uri == binding.class_uri else 0,
            1 if path.label_predicate == binding.label_uri else 0,
            overlap,
            str(path.source_key),
            str(path.class_uri),
            str(path.relation_predicate),
        )

    def _relation_matches_target(self, path: EntityPath, target_class: URIRef | None) -> bool:
        if target_class is None:
            return True
        ranges = self.ranges.get(path.relation_predicate, set())
        return not ranges or target_class in ranges

    def _probe_query(self, path: EntityPath, prefixes: dict[str, str], phrase: str) -> str:
        class_token = self._term_token(path.class_uri, prefixes)
        label_token = self._term_token(path.label_predicate, prefixes)
        relation_token = self._term_token(path.relation_predicate, prefixes)
        rdf_token = "rdf:type" if "rdf" in prefixes else f"<{RDF.type}>"
        escaped = phrase.lower().replace("\\", "\\\\").replace('"', '\\"')
        prefix_text = "\n".join(f"PREFIX {prefix}: <{namespace}>" for prefix, namespace in prefixes.items())
        return (
            f"{prefix_text}\n"
            "SELECT DISTINCT ?__fqma_label WHERE {\n"
            f"  ?__fqma_entity {rdf_token} {class_token} .\n"
            f"  ?__fqma_entity {label_token} ?__fqma_label .\n"
            f"  ?__fqma_entity {relation_token} ?__fqma_target .\n"
            f"  FILTER(CONTAINS(LCASE(STR(?__fqma_label)), \"{escaped}\"))\n"
            "}\nLIMIT 5"
        )

    @staticmethod
    def _diversity_first_probe_schedule(
        paths: Sequence[EntityPath],
        phrases: Sequence[str],
    ) -> list[tuple[int, int, EntityPath, str]]:
        """Schedule one strong probe per formal entity role before retries.

        A small read-only budget must not be exhausted by several relation
        variants of the same ``class + identity property`` while another
        mapped entity role is never examined.  The caller has already ranked
        ``paths`` by OWL/R2RML similarity, so the first path seen for each role
        is its strongest formal candidate.  We probe that strongest path with
        the strongest surface form for every role first, then interleave weaker
        surface forms and remaining relation variants.

        The schedule depends only on the active mapping structure and the
        request-derived phrase order.  It never reads source values, benchmark
        identifiers, question IDs, or expected answers.
        """
        if not paths or not phrases:
            return []

        # A semantic role may be exposed by several physical sources.  Treat
        # each source contract as an independent first-pass role: otherwise a
        # missing/unavailable mirror can consume the whole bounded probe budget
        # before the source that actually contains the entity is examined.
        # This key is derived entirely from active source metadata.
        role_order: dict[tuple[str, URIRef, URIRef], int] = {}
        path_rank_in_role: dict[int, int] = {}
        role_counts: dict[tuple[str, URIRef, URIRef], int] = {}
        for path_index, path in enumerate(paths):
            role = (
                path.source_key,
                path.class_uri,
                path.label_predicate,
            )
            role_order.setdefault(role, len(role_order))
            path_rank_in_role[path_index] = role_counts.get(role, 0)
            role_counts[role] = path_rank_in_role[path_index] + 1

        scheduled = [
            (path_index, phrase_index, path, phrase)
            for path_index, path in enumerate(paths)
            for phrase_index, phrase in enumerate(phrases)
        ]

        def schedule_key(
            item: tuple[int, int, EntityPath, str],
        ) -> tuple[int, int, int, int, int]:
            path_index, phrase_index, path, _phrase = item
            role = (
                path.source_key,
                path.class_uri,
                path.label_predicate,
            )
            relation_rank = path_rank_in_role[path_index]
            role_rank = role_order[role]
            if relation_rank == 0 and phrase_index == 0:
                # Formal breadth first: every distinct entity role gets one
                # chance before any role spends budget on aliases/retries.
                return (0, role_rank, 0, 0, path_index)
            if relation_rank == 0 and phrase_index == 1:
                # Preserve one early canonical suffix/alias chance.  It is a
                # common label-only correction and costs just one probe per
                # role before relation alternatives are explored.
                return (1, role_rank, 0, 0, path_index)
            if phrase_index == 0:
                # Complete request literals on other formally compatible
                # relations outrank every further suffix/alias retry.
                return (1, role_rank, relation_rank, 0, path_index)
            if relation_rank == 0:
                # Then interleave weaker request-derived surface forms across
                # roles while retaining the strongest relation for each role.
                return (2, phrase_index, role_rank, 0, path_index)
            # Finally explore additional relation variants diagonally with
            # weaker phrases so no one role monopolises the remaining budget.
            return (
                3,
                relation_rank + phrase_index,
                phrase_index,
                role_rank,
                path_index,
            )

        return sorted(scheduled, key=schedule_key)

    @staticmethod
    def _replace_once(query: str, old: str, new: str) -> str:
        return re.sub(re.escape(old) + r"\b", new, query, count=1)

    def _relocate_relation_subject_constraints(
        self,
        query: str,
        binding: QueryEntityBinding,
        path: EntityPath,
    ) -> tuple[str, tuple[URIRef, ...]]:
        """Attach record qualifiers to the R2RML relation subject.

        The active TriplesMap is more specific than an OWL property whose
        domain is shared by several record classes: it says exactly which side
        of this relationship owns a qualifier in the physical data.  Move a
        non-label qualifier only when that same TriplesMap exposes both the
        relation and the qualifier.  The caller still executes the complete
        rewritten candidate before accepting it, so no merely structural
        rewrite can become a false positive.
        """
        triple_pattern = re.compile(
            r"^(?P<indent>[ \t]*)(?P<subject>\?[A-Za-z_]\w*)\s+"
            r"(?P<predicate>(?:\w+:|<[^>]+>)[^\s]+)\s+"
            r"(?P<object>\?[A-Za-z_]\w*|\"(?:\\.|[^\"\\])*\"|"
            r"'(?:\\.|[^'\\])*'|(?:\w+:|<[^>]+>)[^\s.]+)\s*\.\s*$",
            re.IGNORECASE,
        )
        relation_targets: set[str] = set()
        for line in query.splitlines():
            match = triple_pattern.match(line)
            if not match or match.group("subject") != binding.subject:
                continue
            if self._expand_term(match.group("predicate"), binding.prefixes) == path.relation_predicate:
                relation_targets.add(match.group("object"))
        if not relation_targets:
            return query, ()

        moved: list[URIRef] = []
        moved_from: set[str] = set()
        rewritten_lines: list[str] = []
        for line in query.splitlines(keepends=True):
            match = triple_pattern.match(line.rstrip("\r\n"))
            if not match or match.group("subject") not in relation_targets:
                rewritten_lines.append(line)
                continue
            predicate_uri = self._expand_term(match.group("predicate"), binding.prefixes)
            if (
                predicate_uri is None
                or predicate_uri not in path.mapped_predicates
                # A target's label identifies the entity reached by the
                # relation; it is not a source-record qualifier and must stay
                # on the target even when the mapping also lists it.
                or predicate_uri == path.label_predicate
            ):
                rewritten_lines.append(line)
                continue
            ending = "\n" if line.endswith("\n") else ""
            rewritten_lines.append(
                f"{match.group('indent')}{binding.subject} {match.group('predicate')} "
                f"{match.group('object')} .{ending}"
            )
            moved.append(predicate_uri)
            moved_from.add(match.group("subject"))

        if not moved:
            return query, ()

        # Remove a duplicate relation edge only when its old object is now
        # unreferenced everywhere else. This avoids leaving an accidental
        # cartesian branch after moving record-only fields.
        final_lines: list[str] = []
        for index, line in enumerate(rewritten_lines):
            match = triple_pattern.match(line.rstrip("\r\n"))
            is_orphan_relation = (
                match
                and match.group("subject") == binding.subject
                and match.group("object") in moved_from
                and self._expand_term(match.group("predicate"), binding.prefixes) == path.relation_predicate
            )
            if is_orphan_relation:
                other_text = "".join(rewritten_lines[:index] + rewritten_lines[index + 1:])
                if not re.search(rf"(?<!\w){re.escape(match.group('object'))}\b", other_text):
                    continue
            final_lines.append(line)
        return "".join(final_lines), tuple(dict.fromkeys(moved))

    def _drop_unmapped_subject_constraints(
        self,
        query: str,
        binding: QueryEntityBinding,
        path: EntityPath,
    ) -> tuple[str, tuple[URIRef, ...]]:
        """Preserve every user-visible constraint when changing a path.

        A Mapping that cannot express an original predicate is evidence that
        the candidate path is unsuitable, not permission to widen the query.
        The caller executes the unchanged constraints against the candidate
        Mapping; an unsupported path therefore stays empty and is rejected.
        """
        return query, ()

    def align_mapped_relation_subject_constraints(
        self,
        sparql: str,
    ) -> tuple[str, str] | None:
        """Move qualifiers to the owner proven by the current TriplesMap.

        This pre-execution repair does not inspect values or query results.  It
        applies only when the generated class, identity property and relation
        already select the same formal R2RML path, and every matching source
        yields one identical relocation.
        """
        binding = self._parse_binding(
            sparql,
            allow_dependency_placeholder=True,
        )
        if binding is None:
            return None
        rewrites: dict[str, tuple[URIRef, ...]] = {}
        for path in self.paths:
            if (
                path.class_uri != binding.class_uri
                or path.label_predicate != binding.label_uri
                or path.relation_predicate != binding.relation_uri
                or not self._relation_matches_target(path, binding.target_class_uri)
            ):
                continue
            rewritten, moved = self._relocate_relation_subject_constraints(
                sparql,
                binding,
                path,
            )
            if moved:
                rewrites[rewritten] = moved
        if len(rewrites) != 1:
            return None
        rewritten, moved = next(iter(rewrites.items()))
        evidence = ", ".join(
            self._term_token(predicate, binding.prefixes)
            for predicate in moved
        )
        return (
            rewritten,
            "当前关系的 R2RML TriplesMap 一致声明限定字段属于关系主体："
            + evidence,
        )

    def remove_entailed_direction_qualifier(
        self,
        sparql: str,
    ) -> tuple[str, str] | None:
        """Remove one mapped qualifier already entailed by a specific edge.

        A direction-specific ObjectProperty (for example, an ordinary
        increase/decrease relation) already carries its polarity.  Models may
        repeat that polarity as a datatype literal on either endpoint.  The
        extra triple can make a valid virtual-graph query empty when the
        physical mapping encodes direction in the relation's SQL selection.

        The rewrite is allowed only when one current R2RML path co-exposes the
        relation and non-identity datatype predicate, both literal and formal
        relation have the same unambiguous language-independent direction,
        and the condition is an isolated outer-BGP clause.  No row, entity,
        question id, or expected answer is consulted.
        """
        def separated_mapping_rewrite() -> tuple[str, str] | None:
            """Accept one identical rewrite proven across active sources."""
            source_keys = {
                group.source_key
                for group in (
                    list(self.mapping_property_groups)
                    + list(self.native_property_groups)
                )
                if group.source_key
            }
            proposals: dict[str, str] = {}
            for source_key in source_keys:
                proposed = self.remove_redundant_direction_literal_for_mapped_relation(
                    sparql,
                    source_key,
                )
                if proposed:
                    proposals[proposed[0]] = proposed[1]
            return next(iter(proposals.items())) if len(proposals) == 1 else None

        binding = self._parse_binding(
            sparql,
            allow_dependency_placeholder=True,
        )
        if binding is None:
            return separated_mapping_rewrite()
        relation_direction = self._direction_signal(
            self.relation_text.get(binding.relation_uri, "")
        )
        if relation_direction is None:
            return None

        compatible_paths = [
            path
            for path in self.paths
            if (
                path.class_uri == binding.class_uri
                and path.label_predicate == binding.label_uri
                and path.relation_predicate == binding.relation_uri
                and self._relation_matches_target(
                    path,
                    binding.target_class_uri,
                )
            )
        ]
        if not compatible_paths:
            return separated_mapping_rewrite()

        def predicate_is_supported_nonidentity(predicate: URIRef) -> bool:
            supporting_paths = [
                path
                for path in compatible_paths
                if predicate in path.mapped_predicates
            ]
            if len(supporting_paths) != len(compatible_paths):
                return False
            return not any(
                predicate in group.identity_predicates
                for path in supporting_paths
                for group in self.mapping_property_groups
                if (
                    group.source_key == path.source_key
                    and group.class_uri == path.class_uri
                    and predicate in group.predicates
                )
            )

        rewrites: dict[str, URIRef] = {}
        for constraint in self._isolated_datatype_literal_constraints(sparql):
            if constraint.subject not in {binding.subject, binding.target}:
                continue
            if constraint.predicate == binding.label_uri:
                continue
            if self._protected_scalar_or_identifier(constraint.literal):
                continue
            if self._direction_signal(constraint.literal) != relation_direction:
                continue
            if not predicate_is_supported_nonidentity(constraint.predicate):
                continue
            rewritten = self._remove_query_spans(sparql, constraint.spans)
            rewrites[rewritten] = constraint.predicate

        # The same redundant polarity is sometimes emitted as several surface
        # aliases joined by OR. Accept only a standalone outer-BGP filter whose
        # every atom targets one non-projected variable and whose every literal
        # has the relation's single direction.
        for constraint in self._isolated_direction_contains_constraints(sparql):
            if constraint.subject not in {binding.subject, binding.target}:
                continue
            if constraint.predicate == binding.label_uri:
                continue
            if any(
                self._protected_scalar_or_identifier(literal)
                or self._direction_signal(literal) != relation_direction
                for literal in constraint.literals
            ):
                continue
            if not predicate_is_supported_nonidentity(constraint.predicate):
                continue
            rewritten = self._remove_query_spans(sparql, constraint.spans)
            rewrites[rewritten] = constraint.predicate

        if len(rewrites) != 1:
            return separated_mapping_rewrite()
        rewritten, predicate = next(iter(rewrites.items()))
        return (
            rewritten,
            "方向专用 OWL 关系与同一 R2RML 路径的限定字段表达相同极性，"
            f"已移除冗余 {self._term_token(predicate, binding.prefixes)} 条件",
        )

    def _isolated_direction_contains_constraints(
        self,
        sparql: str,
    ) -> list[DirectionContainsConstraint]:
        """Parse a conservative OR-list of direction-only CONTAINS atoms."""
        prefixes = self._prefixes(sparql)
        outer_offsets = self._outer_bgp_offsets(sparql)
        literal_token = r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
        atom = re.compile(
            r"CONTAINS\s*\(\s*(?:STR\s*\(\s*)?"
            r"(?P<variable>\?[A-Za-z_]\w*)\s*\)?\s*,\s*"
            rf"(?P<literal>{literal_token})\s*\)",
            re.IGNORECASE,
        )
        filters = re.compile(
            r"^[ \t]*FILTER\s*\((?P<body>[^\r\n]*)\)\s*\.?\s*"
            r"(?:#[^\r\n]*)?(?:\r?\n|$)",
            re.IGNORECASE | re.MULTILINE,
        )
        predicate_token = r"(?:<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        triples = list(re.finditer(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{predicate_token})\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*"
            r"(?:#[^\r\n]*)?(?:\r?\n|$)",
            sparql or "",
            re.IGNORECASE | re.MULTILINE,
        ))
        result: list[DirectionContainsConstraint] = []
        for filter_match in filters.finditer(sparql or ""):
            if filter_match.start() not in outer_offsets:
                continue
            parts = re.split(r"\s*\|\|\s*", filter_match.group("body"))
            atoms = [atom.fullmatch(part.strip()) for part in parts]
            if not atoms or any(match is None for match in atoms):
                continue
            variables = {match.group("variable") for match in atoms if match}
            if len(variables) != 1:
                continue
            variable = next(iter(variables))
            bindings = [
                triple
                for triple in triples
                if triple.start() in outer_offsets
                and triple.group("object") == variable
            ]
            if len(bindings) != 1:
                continue
            if len(re.findall(
                rf"(?<!\w){re.escape(variable)}\b",
                sparql or "",
            )) != len(atoms) + 1:
                continue
            binding_match = bindings[0]
            predicate = self._expand_term(
                binding_match.group("predicate"),
                prefixes,
            )
            if predicate not in self.datatype_properties:
                continue
            literals = tuple(
                self._literal_token_value(match.group("literal"))
                for match in atoms
                if match
            )
            if not literals or any(value is None for value in literals):
                continue
            result.append(DirectionContainsConstraint(
                subject=binding_match.group("subject"),
                predicate=predicate,
                variable=variable,
                literals=tuple(str(value) for value in literals),
                spans=(
                    self._line_removal_span(sparql, binding_match),
                    self._line_removal_span(sparql, filter_match),
                ),
                prefixes=prefixes,
            ))
        return result

    @staticmethod
    def _escape_sparql_literal(value: str, quote: str = '"') -> str:
        return value.replace("\\", "\\\\").replace(quote, "\\" + quote)

    def _canonicalize_label_alternatives(
        self,
        query: str,
        binding: QueryEntityBinding,
        label_value: str,
    ) -> str:
        """Collapse a same-variable alias disjunction to the verified label.

        LLMs sometimes emit ``name = long form OR name = acronym``.  Once the
        mapping probe has established the one real label, retaining any stale
        alias makes an OR clause harmless, but a mixed conjunction or later
        rewriting can still make it misleading.  We normalize only a FILTER
        composed entirely of equality alternatives for the same bound label
        variable.  Mixed expressions are deliberately left unchanged.
        """
        if not binding.label_variable:
            return query
        variable = re.escape(binding.label_variable)
        equality = re.compile(
            rf"{variable}\s*=\s*(['\"])((?:\\.|(?!\1).)*)\1",
            re.IGNORECASE,
        )
        canonical = f'{binding.label_variable} = "{self._escape_sparql_literal(label_value)}"'
        output: list[str] = []
        for line in query.splitlines(keepends=True):
            filter_match = re.match(r"^(?P<indent>[ \t]*)FILTER\s*\((?P<body>.*)\)\s*$", line.rstrip("\r\n"), re.IGNORECASE)
            if not filter_match or "||" not in filter_match.group("body"):
                output.append(line)
                continue
            body = filter_match.group("body")
            matches = list(equality.finditer(body))
            if len(matches) < 2:
                output.append(line)
                continue
            remainder = equality.sub("", body)
            remainder = remainder.replace("||", "").replace("(", "").replace(")", "").strip()
            if remainder:
                output.append(line)
                continue
            ending = "\n" if line.endswith("\n") else ""
            output.append(f"{filter_match.group('indent')}FILTER ({canonical}){ending}")
        return "".join(output)

    def _rewrite(
        self,
        query: str,
        binding: QueryEntityBinding,
        path: EntityPath,
        label_value: str,
    ) -> tuple[str, tuple[URIRef, ...], tuple[URIRef, ...]]:
        prefixes = binding.prefixes
        rewritten = self._replace_once(query, binding.class_token, self._term_token(path.class_uri, prefixes))
        rewritten = self._replace_once(rewritten, binding.label_token, self._term_token(path.label_predicate, prefixes))
        rewritten = self._replace_once(rewritten, binding.relation_token, self._term_token(path.relation_predicate, prefixes))
        quoted_old = re.compile(r"(['\"])" + re.escape(binding.literal) + r"\1")

        def replace_literal(match: re.Match[str]) -> str:
            quote = match.group(1)
            escaped = self._escape_sparql_literal(label_value, quote)
            return f"{quote}{escaped}{quote}"

        rewritten = quoted_old.sub(replace_literal, rewritten, count=1)
        rewritten = self._canonicalize_label_alternatives(rewritten, binding, label_value)
        rewritten, relocated_predicates = self._relocate_relation_subject_constraints(
            rewritten,
            binding,
            path,
        )
        rewritten, dropped_predicates = self._drop_unmapped_subject_constraints(
            rewritten,
            binding,
            path,
        )
        return rewritten, dropped_predicates, relocated_predicates

    @staticmethod
    def _normalized_text(value: object) -> str:
        """Normalize literals for an exact, case-insensitive question match."""
        normalized = " ".join(str(value).casefold().strip().split())
        # Whitespace around punctuation is presentation, not identity.  This
        # keeps exact grounding stable for ``A/B`` vs ``A / B`` while making
        # no semantic synonym substitution.
        return re.sub(r"\s*([/,:;+])\s*", r"\1", normalized)

    @classmethod
    def _whole_label_singular_plural_equivalent(
        cls,
        left_value: object,
        right_value: object,
    ) -> bool:
        """Recognize one conservative word-level plural presentation change.

        The comparison covers the complete normalized label, requires the
        same number of alphabetic words, and permits exactly one mechanically
        derived English singular/plural pair.  A short query literal occurring
        inside a longer source label therefore cannot receive this identity
        bonus.  Irregular forms deliberately remain unsupported: every
        accepted rewrite is still read from the active source and its complete
        query must pass the workflow's real-data verification.
        """
        left = cls._normalized_text(left_value)
        right = cls._normalized_text(right_value)
        if left == right:
            return False
        if not re.fullmatch(r"[a-z]+(?: [a-z]+)*", left) or not re.fullmatch(
            r"[a-z]+(?: [a-z]+)*",
            right,
        ):
            return False
        left_words = left.split()
        right_words = right.split()
        if len(left_words) != len(right_words):
            return False
        differences = [
            (left_word, right_word)
            for left_word, right_word in zip(left_words, right_words)
            if left_word != right_word
        ]
        if len(differences) != 1:
            return False

        def plural_forms(word: str) -> set[str]:
            forms = {word + "s"}
            if len(word) > 2 and word.endswith("y") and word[-2] not in "aeiou":
                forms.add(word[:-1] + "ies")
            if word.endswith(("s", "x", "z", "ch", "sh")):
                forms.add(word + "es")
            return forms

        first, second = differences[0]
        return second in plural_forms(first) or first in plural_forms(second)

    @classmethod
    def _question_mentions_literal(cls, question: str, value: object) -> bool:
        """Return true only for a complete literal explicitly present in text.

        This deliberately does not use semantic guesses or a list of entity
        categories.  Values originate from the active mapping-backed source;
        the user must still spell the same value in the current question.
        """
        needle = cls._normalized_text(value)
        haystack = cls._normalized_text(question)
        if len(needle) < 2 or not haystack:
            return False
        if not re.fullmatch(r"[a-z0-9][a-z0-9 _.-]*", needle):
            return needle in haystack
        pattern = rf"(?<![a-z0-9_]){re.escape(needle)}(?![a-z0-9_])"
        return bool(re.search(pattern, haystack))

    @classmethod
    def _question_mentions_literal_or_inflection(
        cls,
        question: str,
        value: object,
    ) -> bool:
        """Match a real source value or one ordinary English inflection.

        Inflection is derived mechanically from the source value; there is no
        entity, field, benchmark, direction, or answer vocabulary here.  The
        conservative one-token rule is enough for forms such as a base verb
        appearing with ``-ed`` in the user's question while avoiding semantic
        synonym guesses.
        """
        if cls._question_mentions_literal(question, value):
            return True
        base = cls._normalized_text(value)
        if not re.fullmatch(r"[a-z]{3,32}", base):
            return False
        forms = {base + "s", base + "ed", base + "ing"}
        if base.endswith("e"):
            forms.update({base + "d", base[:-1] + "ing"})
        if base.endswith("y") and len(base) > 3:
            forms.update({base[:-1] + "ied", base[:-1] + "ies"})
        if (
            len(base) >= 3
            and base[-1] not in "aeiouy"
            and base[-2] in "aeiou"
            and base[-3] not in "aeiou"
        ):
            forms.update({base + base[-1] + "ed", base + base[-1] + "ing"})
        return any(cls._question_mentions_literal(question, form) for form in forms)

    @classmethod
    def _question_supports_literal_or_direction(
        cls,
        question: str,
        value: object,
    ) -> bool:
        """Require either an explicit surface form or one clear polarity.

        A Chinese request can explicitly say ``丰度升高`` while an LLM emits
        the English mapping qualifier ``increases``.  Requiring the generated
        English token to occur verbatim made the safer source-value
        canonicalisation unreachable and let the later relaxation delete the
        user's direction.  This remains schema-neutral: both sides must
        independently resolve to the same ordinary-language polarity.
        """
        if cls._question_mentions_literal_or_inflection(question, value):
            return True
        question_direction = cls._direction_signal(question)
        value_direction = cls._direction_signal(str(value or ""))
        return (
            question_direction is not None
            and value_direction is not None
            and question_direction == value_direction
        )

    @classmethod
    def _directionally_equivalent_literals(
        cls,
        generated_value: object,
        source_value: object,
    ) -> bool:
        """Match cross-language polarity labels without guessing an entity.

        Both values must independently express one unambiguous direction via
        the same schema-neutral language classifier.  This is intentionally
        narrower than synonym matching: it cannot translate names or answer
        values, and conflicting/undirected phrases fail closed.  Candidate
        values still come from the active source and the workflow later runs
        the complete rewritten query before accepting it.
        """
        generated_direction = cls._direction_signal(str(generated_value or ""))
        source_direction = cls._direction_signal(str(source_value or ""))
        return (
            generated_direction is not None
            and source_direction is not None
            and generated_direction == source_direction
        )

    @classmethod
    def _literal_surface_similarity(
        cls,
        generated_value: object,
        source_value: object,
    ) -> float:
        """Score only conservative lexical presentation variants.

        Real sources often insert a stage noun, a formula descriptor, or
        whitespace around separators while the question uses a compact slash
        form.  This helper permits no synonym dictionary or domain vocabulary:
        it requires high character similarity, high token containment and
        high token-set overlap at the same time.  Semantic paraphrases and a
        merely shared entity word therefore score zero.
        """
        left = re.sub(
            r"[^a-z0-9\u3400-\u9fff]+",
            " ",
            cls._normalized_text(generated_value),
        ).strip()
        right = re.sub(
            r"[^a-z0-9\u3400-\u9fff]+",
            " ",
            cls._normalized_text(source_value),
        ).strip()
        if not left or not right:
            return 0.0
        if left == right:
            return 1.0
        left_tokens = set(left.split())
        right_tokens = set(right.split())
        overlap = left_tokens & right_tokens
        if not overlap:
            return 0.0
        containment = len(overlap) / min(len(left_tokens), len(right_tokens))
        union_overlap = len(overlap) / len(left_tokens | right_tokens)
        sequence = SequenceMatcher(None, left, right).ratio()
        if sequence < 0.76 or containment < 0.80 or union_overlap < 0.60:
            return 0.0
        return (sequence + containment + union_overlap) / 3.0

    @staticmethod
    def _with_top_level_limit(sparql: str, count: int) -> str:
        """Cap discovery without changing LIMIT clauses in nested SELECTs."""
        top_level_code: set[int] = set()
        depth = 0
        quote = ""
        in_iri = False
        in_comment = False
        escaped = False
        for offset, character in enumerate(sparql):
            if in_comment:
                if character in {"\r", "\n"}:
                    in_comment = False
                continue
            if quote:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == quote:
                    quote = ""
                continue
            if in_iri:
                if character == ">":
                    in_iri = False
                continue
            if character == "#":
                in_comment = True
                continue
            if character in {"'", '"'}:
                quote = character
                continue
            if character == "<":
                in_iri = True
                continue
            if depth == 0:
                top_level_code.add(offset)
            if character == "{":
                depth += 1
            elif character == "}":
                depth = max(0, depth - 1)

        limits = [
            match
            for match in re.finditer(
                r"\bLIMIT\s+(?P<count>\d+)",
                sparql,
                re.IGNORECASE,
            )
            if match.start() in top_level_code
        ]
        if limits:
            outer = limits[-1]
            if int(outer.group("count")) == 0:
                return sparql
            start, end = outer.span("count")
            return sparql[:start] + str(count) + sparql[end:]
        offsets = [
            match
            for match in re.finditer(r"\bOFFSET\s+\d+", sparql, re.IGNORECASE)
            if match.start() in top_level_code
        ]
        if offsets:
            insertion = offsets[-1].start()
            return (
                sparql[:insertion].rstrip()
                + f"\nLIMIT {count}\n"
                + sparql[insertion:]
            )
        return sparql.rstrip() + f"\nLIMIT {count}"

    @staticmethod
    def _outer_graph_closing_brace(sparql: str) -> int:
        """Locate the real outer graph-pattern close, ignoring lexical text."""
        depth = 0
        closing = -1
        quote = ""
        in_iri = False
        in_comment = False
        escaped = False
        for offset, character in enumerate(sparql):
            if in_comment:
                if character in {"\r", "\n"}:
                    in_comment = False
                continue
            if quote:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == quote:
                    quote = ""
                continue
            if in_iri:
                if character == ">":
                    in_iri = False
                continue
            if character == "#":
                in_comment = True
            elif character in {"'", '"'}:
                quote = character
            elif character == "<" and re.match(
                r"(?:[A-Za-z][A-Za-z0-9+.-]*:|[#/])",
                sparql[offset + 1:],
            ):
                # ``<`` is also a SPARQL numeric comparator.  Enter IRI mode
                # only when the following token has an IRI/relative-IRI
                # prefix; otherwise a range filter must not hide the closing
                # graph brace from deterministic rewrites.
                in_iri = True
            elif character == "{":
                depth += 1
            elif character == "}":
                if depth == 1:
                    closing = offset
                depth = max(0, depth - 1)
        return closing

    def _mapped_property_value_probe(
        self,
        path: EntityPath,
        binding: QueryEntityBinding,
        predicate: URIRef,
        probe_sparql: str | None = None,
    ) -> str:
        """Build a source-local probe for values of one mapped record field.

        When a resolved query is supplied, retain its complete graph pattern
        and filters and add only the candidate field projection.  This keeps
        discovered values correlated with the actual entities, relationships,
        and upstream dependency values of the current execution.
        """
        prefixes = binding.prefixes
        if probe_sparql:
            if "<<SUBQUERY_" in probe_sparql:
                raise ValueError("dependency placeholder must be resolved before probing")
            value_variable = "?__fqma_value"
            existing_variables = set(re.findall(r"\?[A-Za-z_]\w*", probe_sparql))
            suffix = 2
            while value_variable in existing_variables:
                value_variable = f"?__fqma_value_{suffix}"
                suffix += 1
            predicate_token = self._term_token(predicate, prefixes)
            closing_brace = self._outer_graph_closing_brace(probe_sparql)
            if closing_brace == -1:
                raise ValueError("resolved SPARQL has no outer graph pattern")
            expanded = (
                probe_sparql[:closing_brace].rstrip()
                + f"\n  {binding.subject} {predicate_token} {value_variable} .\n"
                + probe_sparql[closing_brace:]
            )
            projected = self._replace_select_projection(expanded, value_variable)
            if projected is None:
                raise ValueError("resolved SPARQL has no outer SELECT/WHERE")
            # The extra row proves completeness whenever fewer than 65 values
            # are returned; callers fail closed at the boundary.
            return self._with_top_level_limit(projected, 65)

        class_token = self._term_token(path.class_uri, prefixes)
        label_token = self._term_token(path.label_predicate, prefixes)
        relation_token = self._term_token(path.relation_predicate, prefixes)
        predicate_token = self._term_token(predicate, prefixes)
        rdf_token = "rdf:type" if "rdf" in prefixes else f"<{RDF.type}>"
        escaped = self._escape_sparql_literal(binding.literal)
        prefix_text = "\n".join(
            f"PREFIX {prefix}: <{namespace}>"
            for prefix, namespace in prefixes.items()
        )
        return (
            f"{prefix_text}\n"
            "SELECT DISTINCT ?__fqma_value WHERE {\n"
            f"  ?__fqma_entity {rdf_token} {class_token} .\n"
            f"  ?__fqma_entity {label_token} ?__fqma_label .\n"
            f"  ?__fqma_entity {relation_token} ?__fqma_target .\n"
            f"  ?__fqma_entity {predicate_token} ?__fqma_value .\n"
            f"  FILTER (STR(?__fqma_label) = \"{escaped}\")\n"
            "}\nLIMIT 20"
        )

    @staticmethod
    def _append_literal_constraints(
        query: str,
        binding: QueryEntityBinding,
        constraints: Sequence[tuple[URIRef, str]],
    ) -> str:
        """Add verified record constraints to the mapped relation subject."""
        if not constraints:
            return query
        insertion: list[str] = []
        existing_variables = set(re.findall(r"\?[A-Za-z_]\w*", query))
        for index, (predicate, value) in enumerate(constraints, start=1):
            local = str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            base_variable = "?fqma_" + re.sub(r"\W+", "_", local).strip("_")
            variable = base_variable or "?fqma_condition"
            suffix = 2
            while variable in existing_variables:
                variable = f"{base_variable}_{suffix}"
                suffix += 1
            existing_variables.add(variable)
            predicate_token = MappingGroundedRepair._term_token(predicate, binding.prefixes)
            escaped = MappingGroundedRepair._escape_sparql_literal(value)
            insertion.extend((
                f"  {binding.subject} {predicate_token} {variable} .",
                f"  FILTER ({variable} = \"{escaped}\")",
            ))
        closing_brace = MappingGroundedRepair._outer_graph_closing_brace(query)
        if closing_brace == -1:
            return query.rstrip() + "\n" + "\n".join(insertion)
        return query[:closing_brace].rstrip() + "\n" + "\n".join(insertion) + "\n" + query[closing_brace:]

    @staticmethod
    def _literal_token_value(token: str) -> str | None:
        """Decode one quoted SPARQL literal without interpreting its datatype."""
        match = re.fullmatch(
            r'(?P<double>"(?:\\.|[^"\\])*")|(?P<single>\'(?:\\.|[^\'\\])*\')',
            token.strip(),
        )
        if not match:
            return None
        quoted = match.group("double") or match.group("single")
        quote = quoted[0]
        return (
            quoted[1:-1]
            .replace("\\" + quote, quote)
            .replace("\\\\", "\\")
        )

    @staticmethod
    def _line_removal_span(text: str, match: re.Match[str]) -> tuple[int, int]:
        """Include one following newline so a removed standalone clause is tidy."""
        end = match.end()
        if text[end:end + 2] == "\r\n":
            end += 2
        elif text[end:end + 1] in {"\r", "\n"}:
            end += 1
        return match.start(), end

    def _isolated_datatype_literal_constraints(
        self,
        sparql: str,
    ) -> list[DatatypeLiteralConstraint]:
        """Parse only independently removable literal constraints.

        Direct literal triples and a conservative two-line
        ``property-variable + equality FILTER`` form are supported.  Property
        lists, OPTIONAL blocks, expressions, projected helper variables and
        shared variables deliberately fail closed because deleting one token
        there could alter more than a single condition.
        """
        prefixes = self._prefixes(sparql)
        predicate_token = r"(?:<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        literal_token = (
            r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
        )
        suffix = (
            r"(?:@[A-Za-z-]+|\^\^(?:[A-Za-z_]\w*:[^\s.]+|<[^>]+>))?"
        )
        direct_pattern = re.compile(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{predicate_token})\s+"
            rf"(?P<value>(?P<literal>{literal_token}){suffix})"
            rf"\s*\.\s*(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )
        variable_pattern = re.compile(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{predicate_token})\s+"
            r"(?P<variable>\?[A-Za-z_]\w*)\s*\.\s*(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )
        filter_pattern = re.compile(
            rf"^[ \t]*FILTER\s*\(\s*"
            rf"(?:(?P<left_var>\?[A-Za-z_]\w*)\s*=\s*"
            rf"(?P<right_value>(?P<right_literal>{literal_token}){suffix})"
            rf"|(?P<left_value>(?P<left_literal>{literal_token}){suffix})"
            rf"\s*=\s*(?P<right_var>\?[A-Za-z_]\w*))"
            r"\s*\)\s*\.?\s*(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )

        # A removable condition must belong to the outer basic graph pattern.
        # Regex matches alone cannot distinguish that scope from an OPTIONAL,
        # UNION branch, GRAPH block, or nested SELECT.  Record lexical brace
        # depth and accept clauses only at depth one.  Braces inside strings,
        # IRIs, and comments do not affect the scope calculation.
        clause_offsets: set[int] = set()
        depth = 0
        quote = ""
        in_iri = False
        in_comment = False
        escaped = False
        for offset, character in enumerate(sparql):
            if in_comment:
                if character in {"\r", "\n"}:
                    in_comment = False
                continue
            if quote:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == quote:
                    quote = ""
                continue
            if in_iri:
                if character == ">":
                    in_iri = False
                continue
            if character == "#":
                in_comment = True
            elif character in {"'", '"'}:
                quote = character
            elif character == "<":
                in_iri = True
            elif character == "{":
                depth += 1
            elif character == "}":
                depth = max(0, depth - 1)
            if depth == 1:
                clause_offsets.add(offset)

        def outer_clause(match: re.Match[str]) -> bool:
            return match.start() in clause_offsets

        constraints: list[DatatypeLiteralConstraint] = []
        for match in direct_pattern.finditer(sparql):
            if not outer_clause(match):
                continue
            predicate = self._expand_term(match.group("predicate"), prefixes)
            literal = self._literal_token_value(match.group("literal"))
            if predicate not in self.datatype_properties or literal is None:
                continue
            constraints.append(DatatypeLiteralConstraint(
                subject=match.group("subject"),
                predicate=predicate,
                literal=literal,
                spans=(self._line_removal_span(sparql, match),),
                prefixes=prefixes,
            ))

        where_match = re.search(r"\bWHERE\b", sparql, re.IGNORECASE)
        select_header = sparql[:where_match.start()] if where_match else sparql
        filters_by_variable: dict[str, list[tuple[re.Match[str], str]]] = {}
        for match in filter_pattern.finditer(sparql):
            if not outer_clause(match):
                continue
            variable = match.group("left_var") or match.group("right_var")
            token = match.group("right_literal") or match.group("left_literal")
            literal = self._literal_token_value(token)
            if literal is not None:
                filters_by_variable.setdefault(variable, []).append((match, literal))

        for triple in variable_pattern.finditer(sparql):
            if not outer_clause(triple):
                continue
            variable = triple.group("variable")
            matches = filters_by_variable.get(variable, [])
            predicate = self._expand_term(triple.group("predicate"), prefixes)
            if predicate not in self.datatype_properties or len(matches) != 1:
                continue
            projected_occurrences = len(re.findall(
                rf"(?<!\w){re.escape(variable)}\b",
                select_header,
            ))
            total_occurrences = len(re.findall(
                rf"(?<!\w){re.escape(variable)}\b",
                sparql,
            ))
            # The variable may be private to the qualifier (two occurrences),
            # or appear exactly once more in SELECT because the user asks for
            # the recorded qualifier.  Any join/expression reuse fails closed.
            if not (
                (projected_occurrences == 0 and total_occurrences == 2)
                or (projected_occurrences == 1 and total_occurrences == 3)
            ):
                continue
            filter_match, literal = matches[0]
            filter_span = self._line_removal_span(sparql, filter_match)
            if projected_occurrences:
                literal_group = (
                    "right_literal"
                    if filter_match.group("right_literal") is not None
                    else "left_literal"
                )
                constraints.append(DatatypeLiteralConstraint(
                    subject=triple.group("subject"),
                    predicate=predicate,
                    literal=literal,
                    # Discovery drops only the equality condition.  The
                    # property triple and answer projection stay intact.
                    spans=(filter_span,),
                    prefixes=prefixes,
                    binding_variable=variable,
                    literal_span=filter_match.span(literal_group),
                ))
                continue
            constraints.append(DatatypeLiteralConstraint(
                subject=triple.group("subject"),
                predicate=predicate,
                literal=literal,
                spans=(
                    self._line_removal_span(sparql, triple),
                    filter_span,
                ),
                prefixes=prefixes,
            ))
        return constraints

    @staticmethod
    def _protected_scalar_or_identifier(value: str) -> bool:
        """Protect numeric, boolean, date-like and code-like user conditions."""
        normalized = value.strip()
        if not normalized:
            return True
        if re.fullmatch(
            r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
            normalized,
        ):
            return True
        if normalized.casefold() in {"true", "false", "null"}:
            return True
        # Digits are a conservative signal for thresholds, versions,
        # accessions, dates and identifiers.  False negatives are preferable
        # to broadening one of those exact conditions.
        if any(character.isdigit() for character in normalized):
            return True
        if re.fullmatch(r"[A-Z][A-Z0-9_.:/-]{1,31}", normalized):
            return True
        return bool(re.match(r"(?i)^(?:urn:|https?://)", normalized))

    @classmethod
    def _question_explicitly_quotes_literal(
        cls,
        question: str,
        value: str,
    ) -> bool:
        """Distinguish a user-supplied exact value from an ordinary adjective."""
        expected = cls._normalized_text(value)
        ascii_quoted = any(
            cls._normalized_text(quoted) == expected
            for groups in re.findall(
                r'(?:"((?:\\.|[^"\\])*)"|\'((?:\\.|[^\'\\])*)\')',
                question or "",
            )
            for quoted in groups
            if quoted
        )
        if ascii_quoted:
            return True
        # Curly and CJK quotation marks are equally explicit user syntax.
        # Treating only ASCII quotes as exact allowed a generated repair to
        # erase conditions copied verbatim from typographic text.
        for opening, closing in (("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』")):
            for quoted in re.findall(
                re.escape(opening) + r"(.*?)" + re.escape(closing),
                question or "",
                re.DOTALL,
            ):
                if cls._normalized_text(quoted) == expected:
                    return True
        return False

    def _question_explicitly_names_predicate(
        self,
        question: str,
        predicate: URIRef,
    ) -> bool:
        """Use only formal OWL names/labels to detect an explicit field request."""
        question_folded = (question or "").casefold()
        question_words = re.sub(r"[\W_]+", " ", question_folded)
        question_compact = re.sub(r"[\W_]+", "", question_folded)
        local = str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        local = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", local)
        descriptors = [local]
        descriptors.extend(str(value) for value in self.ontology.objects(predicate, RDFS.label))
        for descriptor in descriptors:
            folded = descriptor.casefold().strip()
            if not folded:
                continue
            words = re.sub(r"[\W_]+", " ", folded).strip()
            compact = re.sub(r"[\W_]+", "", folded)
            if words and words in question_words:
                return True
            if len(compact) >= 4 and compact in question_compact:
                return True
            for token in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", words):
                if len(token) >= 4 and re.search(
                    rf"(?<![a-z0-9_]){re.escape(token)}(?![a-z0-9_])",
                    question_words,
                ):
                    return True
                if re.fullmatch(r"[\u3400-\u9fff]+", token) and token in question_folded:
                    return True
        return False

    def _exact_mapped_literal_probe(
        self,
        constraint: DatatypeLiteralConstraint,
        class_uri: URIRef,
    ) -> str:
        """Build a read-only exact-value existence query for one mapped field."""
        prefix_text = "\n".join(
            f"PREFIX {prefix}: <{namespace}>"
            for prefix, namespace in constraint.prefixes.items()
        )
        class_token = self._term_token(class_uri, constraint.prefixes)
        predicate_token = self._term_token(constraint.predicate, constraint.prefixes)
        rdf_token = (
            "rdf:type"
            if "rdf" in constraint.prefixes
            else f"<{RDF.type}>"
        )
        escaped = self._escape_sparql_literal(constraint.literal)
        return (
            f"{prefix_text}\n"
            "SELECT DISTINCT ?__fqma_existing_value WHERE {\n"
            f"  ?__fqma_subject {rdf_token} {class_token} .\n"
            f"  ?__fqma_subject {predicate_token} ?__fqma_existing_value .\n"
            # Plain RDF literal equality is supported by both Ontop and the
            # native SPARQL-to-Cypher compiler.  Wrapping the variable in STR
            # is unnecessary for mapped string identities and previously made
            # a read-only absence probe uncompileable on native Neo4j.
            f'  FILTER (?__fqma_existing_value = "{escaped}")\n'
            "}\nLIMIT 1"
        )

    def _mapped_literal_value_discovery_probe(
        self,
        sparql: str,
        constraint: DatatypeLiteralConstraint,
    ) -> str:
        """Project real values after removing exactly one failed condition.

        The rest of the outer graph pattern is retained, so values are scoped
        to the same entities, relationships, dependency bindings and other
        explicit filters as the zero-row query.  This is intentionally more
        selective than scanning a whole property value domain.
        """
        base = self._remove_query_spans(sparql, constraint.spans)
        if constraint.binding_variable:
            # The mapped property is already bound and may be projected in the
            # answer.  Removing only its failed equality FILTER yields the
            # exact context-preserving source-value probe; adding a second
            # property binding would create an unnecessary self-join.
            projected = self._replace_select_projection(
                base,
                constraint.binding_variable,
            )
            if projected is None:
                raise ValueError("SPARQL has no outer SELECT/WHERE")
            return self._with_top_level_limit(projected, 65)
        variable = "?__fqma_literal_candidate"
        existing_variables = set(re.findall(r"\?[A-Za-z_]\w*", base))
        suffix = 2
        while variable in existing_variables:
            variable = f"?__fqma_literal_candidate_{suffix}"
            suffix += 1
        predicate_token = self._term_token(
            constraint.predicate,
            constraint.prefixes,
        )
        closing_brace = self._outer_graph_closing_brace(base)
        if closing_brace == -1:
            raise ValueError("SPARQL has no outer graph pattern")
        expanded = (
            base[:closing_brace].rstrip()
            + f"\n  {constraint.subject} {predicate_token} {variable} .\n"
            + base[closing_brace:]
        )
        projected = self._replace_select_projection(expanded, variable)
        if projected is None:
            raise ValueError("SPARQL has no outer SELECT/WHERE")
        return self._with_top_level_limit(projected, 65)

    @staticmethod
    def _append_subject_literal_constraint(
        query: str,
        *,
        subject: str,
        predicate: URIRef,
        value: str,
        prefixes: dict[str, str],
    ) -> str:
        """Append one exact datatype condition without changing other clauses."""
        local = str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        base_variable = "?fqma_normalized_" + re.sub(
            r"\W+",
            "_",
            local,
        ).strip("_")
        variable = base_variable or "?fqma_normalized_condition"
        existing_variables = set(re.findall(r"\?[A-Za-z_]\w*", query))
        suffix = 2
        while variable in existing_variables:
            variable = f"{base_variable}_{suffix}"
            suffix += 1
        predicate_token = MappingGroundedRepair._term_token(
            predicate,
            prefixes,
        )
        escaped = MappingGroundedRepair._escape_sparql_literal(value)
        insertion = (
            f"  {subject} {predicate_token} {variable} .\n"
            f'  FILTER ({variable} = "{escaped}")'
        )
        closing_brace = MappingGroundedRepair._outer_graph_closing_brace(query)
        if closing_brace == -1:
            return query.rstrip() + "\n" + insertion
        return (
            query[:closing_brace].rstrip()
            + "\n"
            + insertion
            + "\n"
            + query[closing_brace:]
        )

    def _rewrite_mapped_literal_constraint(
        self,
        sparql: str,
        constraint: DatatypeLiteralConstraint,
        source_value: str,
    ) -> str:
        if constraint.literal_span is not None:
            start, end = constraint.literal_span
            original_token = sparql[start:end]
            if (
                len(original_token) < 2
                or original_token[0] not in {"'", '"'}
                or original_token[-1] != original_token[0]
            ):
                return sparql
            quote = original_token[0]
            escaped = self._escape_sparql_literal(source_value, quote)
            return sparql[:start] + quote + escaped + quote + sparql[end:]
        base = self._remove_query_spans(sparql, constraint.spans)
        return self._append_subject_literal_constraint(
            base,
            subject=constraint.subject,
            predicate=constraint.predicate,
            value=source_value,
            prefixes=constraint.prefixes,
        )

    def normalized_qualifier_candidates(
        self,
        sparql: str,
        natural_language_question: str,
        lookup: Callable[[str, str], Sequence[Sequence[object]]],
        *,
        probe_sparql: str | None = None,
        source_keys: set[str] | None = None,
    ) -> list[MappingRepairCandidate]:
        """Canonicalise one explicit mapped qualifier from real source values.

        A candidate is emitted only when the generated literal is absent from
        every compatible source, the complete surrounding graph discovers a
        unique replacement value, and that value is grounded by the user's
        explicit literal through either lexical equivalence or an unambiguous
        cross-language direction.  No dataset vocabulary, field value, entity
        or benchmark id is embedded in this rule.
        """
        class_by_variable, _ = self._query_variable_classes(sparql)
        resolved_probe = probe_sparql or sparql
        if "<<SUBQUERY_" in resolved_probe:
            return []

        candidates: list[MappingRepairCandidate] = []
        seen: set[tuple[str, str]] = set()
        for constraint in self._isolated_datatype_literal_constraints(sparql):
            subject_classes = class_by_variable.get(constraint.subject, set())
            if (
                self._protected_scalar_or_identifier(constraint.literal)
                or not self._question_supports_literal_or_direction(
                    natural_language_question,
                    constraint.literal,
                )
            ):
                continue
            compatible_groups = [
                group
                for group in self._identity_property_groups()
                if group.class_uri in subject_classes
                and constraint.predicate in group.predicates
                and (
                    source_keys is None
                    or group.source_key in source_keys
                )
            ]
            if not compatible_groups or any(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            ):
                continue

            sources = sorted({group.source_key for group in compatible_groups})
            absence_proven = True
            for source_key in sources:
                classes = {
                    group.class_uri
                    for group in compatible_groups
                    if group.source_key == source_key
                    and group.class_uri is not None
                }
                # A relationship entity commonly has both an asserted child
                # class and an OWL-inferred parent alias (for example,
                # Observation + Association).  A projected qualifier uses the
                # already-complete query as its exact absence probe, so it
                # needs no synthetic class choice.  Direct literal probes must
                # still resolve one class and remain fail closed.
                if not constraint.binding_variable and len(classes) != 1:
                    absence_proven = False
                    break
                try:
                    absence_probe = (
                        self._with_top_level_limit(resolved_probe, 1)
                        if constraint.binding_variable
                        else self._exact_mapped_literal_probe(
                            constraint,
                            next(iter(classes)),
                        )
                    )
                    rows = lookup(
                        source_key,
                        absence_probe,
                    )
                except Exception:
                    absence_proven = False
                    break
                if rows:
                    absence_proven = False
                    break
            if not absence_proven:
                continue

            # Use the resolved dependency query for discovery, but remove the
            # exact spans parsed from the original.  Placeholder replacement
            # does not change those preceding graph clauses in the workflow's
            # generated query form.
            discovery_constraint = constraint
            if resolved_probe != sparql:
                resolved_constraints = [
                    item
                    for item in self._isolated_datatype_literal_constraints(
                        resolved_probe
                    )
                    if item.subject == constraint.subject
                    and item.predicate == constraint.predicate
                    and item.literal == constraint.literal
                ]
                if len(resolved_constraints) != 1:
                    continue
                discovery_constraint = resolved_constraints[0]

            for source_key in sources:
                try:
                    rows = lookup(
                        source_key,
                        self._mapped_literal_value_discovery_probe(
                            resolved_probe,
                            discovery_constraint,
                        ),
                    )
                except Exception:
                    continue
                if len(rows) >= 65:
                    continue
                source_values: dict[str, str] = {}
                for row in rows:
                    if not row or row[0] is None:
                        continue
                    value = str(row[0])
                    source_values.setdefault(self._normalized_text(value), value)
                exact_matches = {
                    key: value
                    for key, value in source_values.items()
                    if self._question_mentions_literal_or_inflection(
                        natural_language_question,
                        value,
                    )
                }
                if len(exact_matches) == 1:
                    source_value = next(iter(exact_matches.values()))
                    match_evidence = "exact ordinary inflection"
                elif exact_matches:
                    continue
                else:
                    direction_matches = {
                        key: value
                        for key, value in source_values.items()
                        if self._directionally_equivalent_literals(
                            constraint.literal,
                            value,
                        )
                    }
                    if len(direction_matches) == 1:
                        source_value = next(iter(direction_matches.values()))
                        match_evidence = (
                            "unique schema-neutral direction match"
                        )
                    elif direction_matches:
                        # More than one real value expresses the requested
                        # direction, so choosing a source spelling would be a
                        # guess rather than canonicalisation.
                        continue
                    else:
                        source_value = ""
                        match_evidence = ""

                if not source_value:
                    scored = sorted(
                        (
                            self._literal_surface_similarity(
                                constraint.literal,
                                value,
                            ),
                            key,
                            value,
                        )
                        for key, value in source_values.items()
                    )
                    scored = [item for item in scored if item[0] > 0]
                    if not scored:
                        continue
                    scored.sort(reverse=True)
                    if (
                        len(scored) > 1
                        and scored[0][0] - scored[1][0] < 0.08
                    ):
                        continue
                    source_value = scored[0][2]
                    match_evidence = (
                        "unique conservative lexical surface match"
                    )
                # SPARQL/RDF string equality compares the stored lexical form,
                # not our presentation-normalized form.  Thus ``A/B`` and
                # ``A / B`` can be the same user-visible condition while the
                # former still must be rewritten to the exact real value.
                if source_value == constraint.literal:
                    continue
                rewritten = self._rewrite_mapped_literal_constraint(
                    sparql,
                    constraint,
                    source_value,
                )
                key = (source_key, rewritten)
                if key in seen:
                    continue
                seen.add(key)
                predicate_token = self._term_token(
                    constraint.predicate,
                    constraint.prefixes,
                )
                candidates.append(MappingRepairCandidate(
                    source_key=source_key,
                    sparql=rewritten,
                    evidence=(
                        f"OWL/source-contract non-identity field {predicate_token} has no "
                        f"source value {constraint.literal!r}; the complete "
                        f"graph uniquely exposes {source_value!r} as a "
                        f"{match_evidence} of the explicit root-question value"
                    ),
                    score=2,
                    normalization_kind="mapped_nonidentity_literal",
                ))
        return candidates

    def validate_normalized_qualifier_candidate(
        self,
        original_sparql: str,
        candidate_sparql: str,
        *,
        natural_language_question: str,
        source_key: str,
    ) -> bool:
        """Reconstruct the sole allowed one-condition canonicalisation edit."""
        original_classes, _ = self._query_variable_classes(original_sparql)
        candidate_constraints = self._isolated_datatype_literal_constraints(
            candidate_sparql
        )
        matches = 0
        for original in self._isolated_datatype_literal_constraints(
            original_sparql
        ):
            subject_classes = original_classes.get(original.subject, set())
            groups = [
                group
                for group in self._identity_property_groups()
                if group.source_key == source_key
                and group.class_uri in subject_classes
                and original.predicate in group.predicates
            ]
            if (
                not groups
                or any(
                    original.predicate in group.identity_predicates
                    for group in groups
                )
                or not self._question_supports_literal_or_direction(
                    natural_language_question,
                    original.literal,
                )
            ):
                continue
            replacements = [
                item
                for item in candidate_constraints
                if item.subject == original.subject
                and item.predicate == original.predicate
                and item.literal != original.literal
                and (
                    self._question_mentions_literal_or_inflection(
                        natural_language_question,
                        item.literal,
                    )
                    or self._directionally_equivalent_literals(
                        original.literal,
                        item.literal,
                    )
                    or self._literal_surface_similarity(
                        original.literal,
                        item.literal,
                    ) > 0
                )
            ]
            for replacement in replacements:
                if self._rewrite_mapped_literal_constraint(
                    original_sparql,
                    original,
                    replacement.literal,
                ) == candidate_sparql:
                    matches += 1
        return matches == 1

    @staticmethod
    def _replace_select_projection(
        sparql: str,
        variable: str,
    ) -> str | None:
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return None
        replacement = f"SELECT DISTINCT {variable} WHERE"
        return sparql[:select.start()] + replacement + sparql[select.end():]

    @staticmethod
    def _outer_bgp_offsets(sparql: str) -> set[int]:
        """Return lexical offsets at outer graph-pattern depth one.

        Braces in strings, IRIs and comments are ignored.  The helper is used
        only to reject nested/OPTIONAL/UNION/subquery filter candidates; it
        never rewrites the query.
        """
        offsets: set[int] = set()
        depth = 0
        quote = ""
        escaped = False
        in_iri = False
        in_comment = False
        for offset, character in enumerate(sparql or ""):
            if in_comment:
                if character in {"\r", "\n"}:
                    in_comment = False
                continue
            if quote:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == quote:
                    quote = ""
                continue
            if in_iri:
                if character == ">":
                    in_iri = False
                continue
            if character == "#":
                in_comment = True
            elif character in {"'", '"'}:
                quote = character
            elif character == "<":
                in_iri = True
            elif character == "{":
                depth += 1
            elif character == "}":
                depth = max(0, depth - 1)
            if depth == 1:
                offsets.add(offset)
        return offsets

    def _projected_identity_contains_constraints(
        self,
        sparql: str,
        *,
        include_private: bool = False,
    ) -> list[ProjectedIdentityContainsConstraint]:
        """Parse only independently removable outer projected-label filters.

        The accepted shape is deliberately narrower than general SPARQL:
        one standalone ``CONTAINS`` filter, one projected variable, and one
        explicit datatype triple binding that variable.  Boolean expressions,
        property lists and nested graph patterns fail closed.
        """
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return []
        projection = re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection"),
        )
        if not projection:
            return []

        literal_token = r'(?P<literal>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
        contains = re.compile(
            r"^[ \t]*FILTER\s*\(\s*CONTAINS\s*\(\s*"
            r"(?:STR\s*\(\s*)?(?P<variable>\?[A-Za-z_]\w*)\s*\)?\s*,\s*"
            + literal_token
            + r"\s*\)\s*\)\s*\.?\s*(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )
        prefixes = self._prefixes(sparql)
        predicate_token = r"(?:<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        triples = list(re.finditer(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{predicate_token})\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*(?:#[^\r\n]*)?$",
            sparql or "",
            re.IGNORECASE | re.MULTILINE,
        ))
        outer_offsets = self._outer_bgp_offsets(sparql)
        result: list[ProjectedIdentityContainsConstraint] = []
        for match in contains.finditer(sparql or ""):
            if match.start() not in outer_offsets:
                continue
            variable = match.group("variable")
            is_projected = variable in projection
            if not is_projected and not include_private:
                continue
            bindings = [
                triple
                for triple in triples
                if triple.start() in outer_offsets
                and triple.group("object") == variable
            ]
            if len(bindings) != 1:
                continue
            # A projected identity has SELECT + datatype triple + FILTER;
            # a private identity has only datatype triple + FILTER.  Any
            # join, BIND, VALUES or second FILTER makes deletion unsafe.
            expected_uses = 3 if is_projected else 2
            if len(re.findall(rf"(?<!\w){re.escape(variable)}\b", sparql)) != expected_uses:
                continue
            binding = bindings[0]
            predicate = self._expand_term(binding.group("predicate"), prefixes)
            literal = self._literal_token_value(match.group("literal"))
            if predicate not in self.datatype_properties or literal is None:
                continue
            result.append(ProjectedIdentityContainsConstraint(
                subject=binding.group("subject"),
                predicate=predicate,
                variable=variable,
                literal=literal,
                span=self._line_removal_span(sparql, match),
                prefixes=prefixes,
            ))
        return result

    def _private_identity_contains_constraints(
        self,
        sparql: str,
    ) -> list[ProjectedIdentityContainsConstraint]:
        """Return private identity CONTAINS filters with no other use."""
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return []
        projected = set(re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection"),
        ))
        return [
            constraint
            for constraint in self._projected_identity_contains_constraints(
                sparql,
                include_private=True,
            )
            if constraint.variable not in projected
        ]

    def _projected_identity_exact_constraints(
        self,
        sparql: str,
        *,
        include_private: bool = False,
    ) -> list[ProjectedIdentityContainsConstraint]:
        """Parse one standalone exact/single-IN filter on a projected label.

        Unlike a removable qualifier, the identity binding and projection are
        retained; only the fabricated descriptive FILTER is eligible.  The
        accepted variable must occur exactly in SELECT, one datatype triple
        and this one filter, so joins and compound boolean expressions fail
        closed.
        """
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return []
        projection = set(re.findall(r"\?[A-Za-z_]\w*", select.group("projection")))
        if not projection:
            return []

        literal = r'(?P<literal>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
        filters = re.compile(
            r"^[ \t]*FILTER\s*\(\s*"
            r"(?P<variable>\?[A-Za-z_]\w*)\s*"
            r"(?:=\s*" + literal + r"|IN\s*\(\s*" + literal.replace(
                "?P<literal>", "?P<in_literal>"
            ) + r"\s*\))\s*\)\s*\.?\s*(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )
        predicate_token = r"(?:<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        triples = list(re.finditer(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{predicate_token})\s+"
            r"(?P<object>\?[A-Za-z_]\w*)\s*\.\s*(?:#[^\r\n]*)?$",
            sparql or "",
            re.IGNORECASE | re.MULTILINE,
        ))
        prefixes = self._prefixes(sparql)
        outer_offsets = self._outer_bgp_offsets(sparql)
        result: list[ProjectedIdentityContainsConstraint] = []
        for match in filters.finditer(sparql or ""):
            if match.start() not in outer_offsets:
                continue
            variable = match.group("variable")
            is_projected = variable in projection
            if not is_projected and not include_private:
                continue
            bindings = [
                triple
                for triple in triples
                if triple.start() in outer_offsets
                and triple.group("object") == variable
            ]
            if len(bindings) != 1:
                continue
            expected_uses = 3 if is_projected else 2
            if len(re.findall(rf"(?<!\w){re.escape(variable)}\b", sparql)) != expected_uses:
                continue
            binding = bindings[0]
            predicate = self._expand_term(binding.group("predicate"), prefixes)
            token = match.group("literal") or match.group("in_literal")
            value = self._literal_token_value(token or "")
            if predicate not in self.datatype_properties or value is None:
                continue
            result.append(ProjectedIdentityContainsConstraint(
                subject=binding.group("subject"),
                predicate=predicate,
                variable=variable,
                literal=value,
                span=self._line_removal_span(sparql, match),
                prefixes=prefixes,
            ))
        return result

    def _private_identity_exact_constraints(
        self,
        sparql: str,
    ) -> list[ProjectedIdentityContainsConstraint]:
        """Return private identity equality filters with no other use."""
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return []
        projected = set(re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection"),
        ))
        return [
            constraint
            for constraint in self._projected_identity_exact_constraints(
                sparql,
                include_private=True,
            )
            if constraint.variable not in projected
        ]

    def _private_identity_filter_is_relation_context(
        self,
        sparql: str,
        constraint: ProjectedIdentityContainsConstraint,
    ) -> bool:
        """Prove a private identity filter belongs to a returned relation end.

        A private label filter is not removable merely because it is absent
        from SELECT: it can still be the user's sole answer condition.  It is
        eligible only when another selected field is a source-proven identity
        of a *different* entity and an OWL ObjectProperty directly connects
        that selected entity to the filtered endpoint.  This distinguishes a
        relation-role description from filtering the answer entity itself.
        """
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        if not select:
            return False
        projected = set(re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection"),
        ))
        if not projected:
            return False
        classes, prefixes = self._query_variable_classes(sparql)
        term = r"(?:a|<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        triples = list(re.finditer(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{term})\s+"
            rf"(?P<object>\?[A-Za-z_]\w*|{term})\s*\.\s*"
            r"(?:#[^\r\n]*)?$",
            sparql or "",
            re.IGNORECASE | re.MULTILINE,
        ))
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        for binding in triples:
            if binding.group("object") not in projected:
                continue
            output_subject = binding.group("subject")
            if output_subject == constraint.subject:
                continue
            predicate = self._expand_term(binding.group("predicate"), prefixes)
            if predicate not in self.datatype_properties:
                continue
            subject_classes = classes.get(output_subject, set())
            compatible_groups = [
                group
                for group in self._identity_property_groups()
                if group.class_uri in subject_classes
                and predicate in group.predicates
            ]
            identity_proven = bool(compatible_groups) and (
                any(
                    predicate in self.class_key_properties.get(class_uri, set())
                    for class_uri in subject_classes
                )
                or all(
                    predicate in group.identity_predicates
                    for group in compatible_groups
                )
            )
            if not identity_proven:
                continue
            if any(
                self._expand_term(relation.group("predicate"), prefixes)
                in object_properties
                and {relation.group("subject"), relation.group("object")}
                == {output_subject, constraint.subject}
                for relation in triples
            ):
                return True
        return False

    def verified_identity_alias_candidates(
        self,
        sparql: str,
        *,
        source_key: str,
        original_literal: str,
        proposed_labels: Sequence[str],
    ) -> list[MappingRepairCandidate]:
        """Build exact-label rewrites for externally proposed aliases.

        This method deliberately does *not* decide whether two labels are
        synonyms.  A language model or another resolver may propose surface
        forms, but the formal layer only permits replacing one standalone
        equality/single-value ``IN`` condition on a proven OWL/source identity
        property.  The workflow must execute the complete rewritten query and
        accept exactly one real-data hit before adopting it.

        No dataset vocabulary, entity, answer row, or benchmark identifier is
        read here.  ``source_key`` and every identity predicate come from the
        active request's R2RML or Neo4j ``native_schema`` contract.
        """
        class_by_variable, _ = self._query_variable_classes(sparql)
        constraints = [
            constraint
            for constraint in self._projected_identity_exact_constraints(sparql)
            if self._normalized_text(constraint.literal)
            == self._normalized_text(original_literal)
        ]
        if len(constraints) != 1:
            return []
        constraint = constraints[0]
        subject_classes = class_by_variable.get(constraint.subject, set())
        compatible_groups = [
            group
            for group in self._identity_property_groups()
            if group.source_key == source_key
            and group.class_uri in subject_classes
            and constraint.predicate in group.predicates
        ]
        identity_proven = bool(compatible_groups) and (
            any(
                constraint.predicate
                in self.class_key_properties.get(class_uri, set())
                for class_uri in subject_classes
            )
            or all(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            )
        )
        if not identity_proven:
            return []

        segment = sparql[constraint.span[0]:constraint.span[1]]
        quoted = re.compile(
            r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
        )
        candidates: list[MappingRepairCandidate] = []
        seen: set[str] = set()
        for raw_label in proposed_labels:
            label = str(raw_label or "").strip()
            if (
                not label
                or len(label) > 200
                or any(ord(character) < 32 for character in label)
                # Neo4j/string SQL equality is normally case-sensitive.  A
                # case-only canonical label can therefore turn a genuine
                # zero-row identity lookup into a hit and must be allowed to
                # reach complete-query verification.  Only a byte-for-byte
                # no-op is discarded here.
                or label == str(original_literal or "").strip()
            ):
                continue
            escaped = self._escape_sparql_literal(label)
            rewritten_segment, replacements = quoted.subn(
                lambda _match: f'"{escaped}"',
                segment,
                count=1,
            )
            if replacements != 1:
                continue
            rewritten = (
                sparql[:constraint.span[0]]
                + rewritten_segment
                + sparql[constraint.span[1]:]
            )
            if rewritten in seen:
                continue
            seen.add(rewritten)
            candidates.append(MappingRepairCandidate(
                source_key=source_key,
                sparql=rewritten,
                evidence=(
                    "当前 OWL/源契约证明 "
                    f"{self._term_token(constraint.predicate, constraint.prefixes)} "
                    "是实体身份字段；候选标签 "
                    f"{label!r} 尚需通过完整查询实数据复验"
                ),
                score=1,
                normalization_kind="verified_identity_alias",
            ))
        return candidates

    def validate_verified_identity_alias_candidate(
        self,
        original_sparql: str,
        candidate_sparql: str,
        *,
        source_key: str,
        original_literal: str,
        proposed_labels: Sequence[str],
    ) -> bool:
        """Reconstruct the sole identity-literal edit, ignoring metadata."""
        return sum(
            candidate.sparql == candidate_sparql
            for candidate in self.verified_identity_alias_candidates(
                original_sparql,
                source_key=source_key,
                original_literal=original_literal,
                proposed_labels=proposed_labels,
            )
        ) == 1

    def _class_noun_aliases(self, class_uri: URIRef) -> set[str]:
        """Return request-matchable class nouns from OWL names and labels."""
        descriptors = [
            str(class_uri).rsplit("#", 1)[-1].rsplit("/", 1)[-1],
        ]
        descriptors.extend(
            str(value) for value in self.ontology.objects(class_uri, RDFS.label)
        )
        aliases: set[str] = set()
        for descriptor in descriptors:
            # Split both ordinary CamelCase and acronym boundaries.  OWL
            # classes commonly use names such as ``KEGGPathway``; treating
            # that as one token loses the request-facing noun ``pathway``.
            expanded = re.sub(
                r"(?<=[A-Z])(?=[A-Z][a-z])",
                " ",
                descriptor,
            )
            expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", expanded)
            words = re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff]+", expanded)
            if not words:
                continue
            aliases.add(" ".join(words).casefold())
            aliases.add(words[-1].casefold())
            # Chinese OWL labels commonly append the ontological kind to the
            # request-facing concept (for example, ``饲养效率表型``).  Natural
            # language normally uses the concept stem (``饲养效率``), so derive
            # that stem mechanically from the active ontology label.  This is
            # deliberately limited to the formal kind suffix ``表型``: it does
            # not introduce domain synonyms, entity values, or dataset-specific
            # aliases, and all callers still require key/mapping/source proof.
            for word in words:
                if re.fullmatch(r"[\u3400-\u9fff]+", word) and word.endswith("表型"):
                    concept_stem = word[:-2].strip()
                    if len(concept_stem) >= 2:
                        aliases.add(concept_stem.casefold())
        return {value for value in aliases if value}

    def _is_unquoted_class_modifier(
        self,
        question: str,
        literal: str,
        subject_classes: set[URIRef],
    ) -> bool:
        """Prove the literal occurs only as an unquoted pre-class modifier."""
        if (
            not question
            or not literal
            or self._question_explicitly_quotes_literal(question, literal)
            or self._protected_scalar_or_identifier(literal)
        ):
            return False
        literal_tokens = re.findall(
            r"[A-Za-z0-9]+|[\u3400-\u9fff]+",
            literal,
        )
        if not literal_tokens:
            return False
        occurrences = list(re.finditer(re.escape(literal), question, re.IGNORECASE))
        if len(occurrences) != 1:
            return False
        occurrence = occurrences[0]
        suffix = question[occurrence.end():occurrence.end() + 100]
        aliases = {
            alias
            for class_uri in subject_classes
            for alias in self._class_noun_aliases(class_uri)
        }
        if not aliases:
            return False
        # OWL class labels often use a noun/verb stem while ordinary questions
        # use its ``-ing`` form (``FeedEfficiency`` -> "feeding efficiency").
        # Derive that surface form mechanically from the active OWL label; no
        # domain synonym list or dataset value is consulted.
        surface_aliases = set(aliases)
        for alias in aliases:
            words = alias.split()
            if len(words) < 2 or not re.fullmatch(r"[a-z]{3,32}", words[0]):
                continue
            stem = words[0]
            gerunds = {stem + "ing"}
            if stem.endswith("e"):
                gerunds.add(stem[:-1] + "ing")
            if (
                len(stem) >= 3
                and stem[-1] not in "aeiouy"
                and stem[-2] in "aeiou"
                and stem[-3] not in "aeiou"
            ):
                gerunds.add(stem + stem[-1] + "ing")
            surface_aliases.update(
                " ".join([gerund, *words[1:]])
                for gerund in gerunds
            )
        aliases = surface_aliases
        modifier_only = self._without_trailing_class_noun(
            literal,
            subject_classes,
        )
        includes_class = (
            self._normalized_text(modifier_only)
            != self._normalized_text(literal)
            and len(re.findall(
                r"[A-Za-z0-9]+|[\u3400-\u9fff]+",
                modifier_only,
            )) >= 1
        )
        follows_class = any(
            # Permit a short adjective layer before the formal OWL class
            # noun (``immunomodulatory metabolic pathways``).  This is only
            # request grammar evidence; callers still require an OWL key,
            # mapped-source absence proof and a successful complete query.
            re.match(
                rf"^\s*(?:of\s+)?"
                rf"(?:[A-Za-z][A-Za-z-]*\s+){{0,2}}"
                rf"{re.escape(alias)}(?:s|es)?\b",
                suffix,
                re.IGNORECASE,
            )
            or re.match(
                rf"^\s*(?:的)?{re.escape(alias)}(?:类|类型)?",
                suffix,
                re.IGNORECASE,
            )
            for alias in aliases
        )
        if not follows_class and not includes_class:
            return False
        # A single unquoted adjective can still be a class modifier when it
        # occurs immediately before a formal OWL class noun (for example,
        # ``swine`` in ``swine feeding efficiency``).  This does not authorize
        # relaxation by itself: callers additionally prove that the field is a
        # private relation-end identity, that no mapped qualifier can carry the
        # modifier, that the value is absent from every compatible source, and
        # that the complete rewritten query uniquely returns data.
        if len(literal_tokens) == 1 and not follows_class:
            return False

        # An explicit label operation licenses CONTAINS and must never be
        # relaxed.  These are query-language operators, not domain vocabulary.
        context = question[max(0, occurrence.start() - 100):occurrence.end() + 120]
        if re.search(
            r"\b(?:name|label|title|identifier|code|accession)\b"
            r"|\b(?:contain|include|match|equal|start|end)(?:s|ed|ing)?\b"
            r"|\b(?:named|called|labelled|labeled|titled)\b"
            r"|(?:名称|名字|标签|标题|标识|编号|包含|含有|匹配|等于|命名为|称为)",
            context,
            re.IGNORECASE,
        ):
            return False
        return True

    def _without_trailing_class_noun(
        self,
        literal: str,
        subject_classes: set[URIRef],
    ) -> str:
        """Remove only a formal OWL class noun at a literal's right edge."""
        aliases = sorted(
            {
                alias
                for class_uri in subject_classes
                for alias in self._class_noun_aliases(class_uri)
            },
            key=len,
            reverse=True,
        )
        for alias in aliases:
            stripped = re.sub(
                rf"\s+(?:of\s+)?{re.escape(alias)}(?:s|es)?\s*$",
                "",
                literal or "",
                flags=re.IGNORECASE,
            ).strip()
            if stripped and stripped != (literal or "").strip():
                return stripped
            stripped = re.sub(
                rf"\s*(?:\u7684)?{re.escape(alias)}(?:\u7c7b|\u7c7b\u578b)?\s*$",
                "",
                literal or "",
                flags=re.IGNORECASE,
            ).strip()
            if stripped and stripped != (literal or "").strip():
                return stripped
        return (literal or "").strip()

    @staticmethod
    def _descriptor_tokens(value: str) -> set[str]:
        expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value or "")
        return {
            token.casefold()
            for token in re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff]+", expanded)
            if len(token) >= 4 or re.fullmatch(r"[\u3400-\u9fff]{2,}", token)
        }

    def _mapped_schema_can_carry_modifier(
        self,
        literal: str,
        subject_classes: set[URIRef],
        identity_predicate: URIRef,
    ) -> bool:
        """Whether a mapped non-identity field lexically represents a modifier."""
        mapped_predicates = {
            predicate
            for group in [
                *self.mapping_property_groups,
                *self.native_property_groups,
            ]
            if group.class_uri in subject_classes
            for predicate in group.predicates
            if predicate != identity_predicate
            and predicate not in group.identity_predicates
        }
        # With no mapped non-identity property there is formally nowhere else
        # on this class to store the modifier.  Establish this before lexical
        # tokenisation so a one-character Chinese modifier remains provable;
        # if any alternative field exists, an un-tokenisable value still fails
        # closed below.
        if not mapped_predicates:
            return False
        modifier_tokens = self._descriptor_tokens(
            self._without_trailing_class_noun(literal, subject_classes)
        )
        if not modifier_tokens:
            return True
        for predicate in mapped_predicates:
            descriptors = [
                str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1],
            ]
            descriptors.extend(
                str(value) for value in self.ontology.objects(predicate, RDFS.label)
            )
            if any(
                modifier_tokens & self._descriptor_tokens(descriptor)
                for descriptor in descriptors
            ):
                return True
        return False

    def _identity_property_groups(self):
        """Return relational and native node identities through one interface.

        ``NativePropertyGroup`` is sourced only from ``native_schema``.  It is
        combined here for identity-label reasoning, not converted into or
        persisted as a Mapping file.
        """
        return [*self.mapping_property_groups, *self.native_property_groups]

    def _contains_identity_probe(
        self,
        constraint: ProjectedIdentityContainsConstraint,
        class_uri: URIRef,
    ) -> str:
        prefix_text = "\n".join(
            f"PREFIX {prefix}: <{namespace}>"
            for prefix, namespace in constraint.prefixes.items()
        )
        class_token = self._term_token(class_uri, constraint.prefixes)
        predicate_token = self._term_token(
            constraint.predicate,
            constraint.prefixes,
        )
        rdf_token = (
            "rdf:type" if "rdf" in constraint.prefixes else f"<{RDF.type}>"
        )
        escaped = self._escape_sparql_literal(constraint.literal)
        return (
            f"{prefix_text}\n"
            "SELECT DISTINCT ?__fqma_contains_value WHERE {\n"
            f"  ?__fqma_subject {rdf_token} {class_token} .\n"
            f"  ?__fqma_subject {predicate_token} ?__fqma_contains_value .\n"
            "  FILTER (CONTAINS(STR(?__fqma_contains_value), "
            f'"{escaped}"))\n'
            "}\nLIMIT 1"
        )

    def _prune_parallel_leaf_beside_reified_qualifier(
        self,
        sparql: str,
        leaf_subject: str,
    ) -> tuple[str, bool]:
        """Drop one unprojected, unconditioned parallel relation leaf.

        A model can append an existential edge beside a fully-qualified
        reified relation fact.  The edge is removable only when its endpoint
        is not projected or conditioned and its complete local subtree is one
        ObjectProperty edge plus type assertions and otherwise-unused
        datatype metadata.  The primary qualified relation is never removed.

        This helper is deliberately structural: it does not inspect a natural
        language question, source row, entity value, benchmark ID, or answer.
        Callers still need to prove a successful complete-query candidate
        before adopting the rewrite.
        """
        contracts = self._reified_numeric_qualifier_contracts(sparql)
        if len(contracts) != 1:
            return sparql, False
        relation_subject = contracts[0][0]
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        if not select or leaf_subject in re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection"),
        ):
            return sparql, False

        term = r"(?:a|<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        triple_pattern = re.compile(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{term})\s+"
            rf"(?P<object>\?[A-Za-z_]\w*|{term})\s*\.\s*"
            r"(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )
        triples = list(triple_pattern.finditer(sparql))
        prefixes = self._prefixes(sparql)
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        incoming = [
            triple
            for triple in triples
            if triple.group("object") == relation_subject
            and self._expand_term(triple.group("predicate"), prefixes)
            in object_properties
        ]
        if len(incoming) != 1:
            return sparql, False
        source_subject = incoming[0].group("subject")
        leaf_edges = [
            triple
            for triple in triples
            if triple.group("subject") == source_subject
            and triple.group("object") == leaf_subject
            and self._expand_term(triple.group("predicate"), prefixes)
            in object_properties
        ]
        if len(leaf_edges) != 1 or leaf_subject == relation_subject:
            return sparql, False
        metadata_triples = []
        metadata_variables: set[str] = set()
        for triple in triples:
            if triple.group("subject") != leaf_subject:
                continue
            predicate_token = triple.group("predicate")
            predicate_uri = self._expand_term(predicate_token, prefixes)
            object_token = triple.group("object")
            if predicate_token.casefold() in {"a", "rdf:type"}:
                metadata_triples.append(triple)
                continue
            if predicate_uri not in self.datatype_properties:
                # A second relation means this is not a leaf.  Do not guess
                # whether that relation was meaningful to the user.
                return sparql, False
            if not object_token.startswith("?"):
                # An explicit literal is a user-visible condition and must
                # remain protected by the ordinary constraint guard.
                return sparql, False
            metadata_triples.append(triple)
            metadata_variables.add(object_token)

        removable = [leaf_edges[0], *metadata_triples]
        # No FILTER, join, identity binding or output may still use the leaf
        # itself.  Datatype variables inside the local leaf metadata must be
        # equally private to the removable subtree.
        if len(re.findall(rf"(?<!\w){re.escape(leaf_subject)}\b", sparql)) != len(
            removable
        ):
            return sparql, False
        projected = set(re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection"),
        ))
        if metadata_variables & projected:
            return sparql, False
        for variable in metadata_variables:
            if len(re.findall(rf"(?<!\w){re.escape(variable)}\b", sparql)) != 1:
                return sparql, False
        spans = [self._line_removal_span(sparql, match) for match in removable]
        return self._remove_query_spans(sparql, spans), True

    def prune_unprojected_parallel_leaf_beside_reified_qualifier(
        self,
        sparql: str,
    ) -> tuple[str, str] | None:
        """Offer one formally redundant leaf removal beside a qualifier fact.

        The method accepts exactly one reified numeric/context contract and
        exactly one other ObjectProperty leaf from the same source variable.
        Ambiguous branches, projected endpoints, user-conditioned metadata,
        and nested query constructs all fail closed.
        """
        if re.search(r"\b(?:OPTIONAL|UNION|MINUS|SERVICE)\b", sparql, re.I):
            return None
        contracts = self._reified_numeric_qualifier_contracts(sparql)
        if len(contracts) != 1:
            return None
        relation_subject = contracts[0][0]
        prefixes = self._prefixes(sparql)
        term = r"(?:a|<[^>]+>|[A-Za-z_]\w*:[A-Za-z_][\w.-]*)"
        triple_pattern = re.compile(
            rf"^[ \t]*(?P<subject>\?[A-Za-z_]\w*)\s+"
            rf"(?P<predicate>{term})\s+"
            rf"(?P<object>\?[A-Za-z_]\w*|{term})\s*\.\s*"
            r"(?:#[^\r\n]*)?$",
            re.IGNORECASE | re.MULTILINE,
        )
        triples = list(triple_pattern.finditer(sparql))
        object_properties = {
            prop
            for prop in self.ontology.subjects(RDF.type, OWL.ObjectProperty)
            if isinstance(prop, URIRef)
        }
        incoming = [
            triple
            for triple in triples
            if triple.group("object") == relation_subject
            and self._expand_term(triple.group("predicate"), prefixes)
            in object_properties
        ]
        if len(incoming) != 1:
            return None
        source_subject = incoming[0].group("subject")
        leaves = [
            triple.group("object")
            for triple in triples
            if triple.group("subject") == source_subject
            and triple.group("object").startswith("?")
            and triple.group("object") != relation_subject
            and self._expand_term(triple.group("predicate"), prefixes)
            in object_properties
        ]
        leaves = list(dict.fromkeys(leaves))
        if len(leaves) != 1:
            return None
        rewritten, changed = self._prune_parallel_leaf_beside_reified_qualifier(
            sparql,
            leaves[0],
        )
        if not changed:
            return None
        return (
            rewritten,
            "OWL 与当前物理关系限定契约证明同源未投影、未条件化的平行叶分支"
            "只重复存在性，已移除该叶分支以核验显式限定",
        )

    def validate_pruned_parallel_leaf_beside_reified_qualifier(
        self,
        original_sparql: str,
        candidate_sparql: str,
    ) -> bool:
        """Independently reconstruct the sole allowed structural leaf edit."""
        proposed = self.prune_unprojected_parallel_leaf_beside_reified_qualifier(
            original_sparql,
        )
        return proposed is not None and proposed[0] == candidate_sparql

    def descriptive_projected_identity_contains_candidates(
        self,
        sparql: str,
        natural_language_question: str,
        lookup: Callable[[str, str], Sequence[Sequence[object]]],
    ) -> list[MappingRepairCandidate]:
        """Relax one fabricated descriptive identity filter with full proof.

        Unlike a user-requested name search, an unquoted adjective phrase may
        merely describe the requested OWL class.  Removal is offered only when
        a projected or otherwise-private field is a formally proven identity,
        no mapped field can carry the modifier, and every compatible source
        proves the substring absent.  The workflow still executes the complete
        rewritten query.
        """
        class_by_variable, _ = self._query_variable_classes(sparql)
        candidates: list[MappingRepairCandidate] = []
        seen: set[tuple[str, str]] = set()
        identity_filter_constraints = [
            *self._projected_identity_contains_constraints(sparql),
            *self._projected_identity_exact_constraints(sparql),
            *self._private_identity_contains_constraints(sparql),
            *self._private_identity_exact_constraints(sparql),
        ]
        handled_filter_keys = {
            (
                constraint.subject,
                constraint.predicate,
                self._normalized_text(constraint.literal),
            )
            for constraint in identity_filter_constraints
        }
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        projected_variables = set(re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection") if select else "",
        ))
        for constraint in identity_filter_constraints:
            subject_classes = class_by_variable.get(constraint.subject, set())
            is_private_filter = constraint.variable not in projected_variables
            if not subject_classes or not self._is_unquoted_class_modifier(
                natural_language_question,
                constraint.literal,
                subject_classes,
            ):
                continue
            if is_private_filter and not self._private_identity_filter_is_relation_context(
                sparql,
                constraint,
            ):
                continue
            compatible_groups = [
                group
                for group in self._identity_property_groups()
                if group.class_uri in subject_classes
                and constraint.predicate in group.predicates
            ]
            if not compatible_groups:
                continue
            identity_proven = any(
                constraint.predicate in self.class_key_properties.get(
                    class_uri,
                    set(),
                )
                for class_uri in subject_classes
            ) or all(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            )
            if not identity_proven or self._mapped_schema_can_carry_modifier(
                constraint.literal,
                subject_classes,
                constraint.predicate,
            ):
                continue

            sources = sorted({group.source_key for group in compatible_groups})
            absence_proven = True
            for source_key in sources:
                classes = {
                    group.class_uri
                    for group in compatible_groups
                    if group.source_key == source_key
                    and group.class_uri is not None
                }
                if len(classes) != 1:
                    absence_proven = False
                    break
                try:
                    if lookup(
                        source_key,
                        self._contains_identity_probe(
                            constraint,
                            next(iter(classes)),
                        ),
                    ):
                        absence_proven = False
                        break
                except Exception:
                    absence_proven = False
                    break
            if not absence_proven:
                continue

            rewritten = self._remove_query_spans(sparql, [constraint.span])
            predicate_token = self._term_token(
                constraint.predicate,
                constraint.prefixes,
            )
            for source_key in sources:
                key = (source_key, rewritten)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(MappingRepairCandidate(
                    source_key=source_key,
                    sparql=rewritten,
                    evidence=(
                        f"OWL/source contract proves {predicate_token} is a "
                        + (
                            "projected identity label; "
                            if not is_private_filter
                            else "private relation-end identity field; "
                        )
                        + "the unquoted phrase is only a class "
                        "modifier, no mapped non-identity field represents it, "
                        "and its CONTAINS value is absent from every compatible "
                        "active source"
                    ),
                    score=1,
                    relaxation_kind=(
                        "descriptive_projected_identity_contains"
                        if constraint.variable in projected_variables
                        else "descriptive_identity_filter"
                    ),
                    removed_constraints=1,
                ))

        # The same descriptive mistake may be emitted as a direct identity
        # triple rather than a projected variable + FILTER.  Deleting that one
        # triple is safe only under the identical OWL/native-or-R2RML identity,
        # class-modifier and source-absence proof used above.
        for constraint in self._isolated_datatype_literal_constraints(sparql):
            # A variable triple plus equality FILTER is already handled above
            # by deleting only the FILTER.  Some parsers also expose the pair
            # as a synthetic literal constraint; do not offer the more invasive
            # deletion of both the identity triple and filter as a second,
            # spuriously ambiguous candidate.
            if (
                constraint.subject,
                constraint.predicate,
                self._normalized_text(constraint.literal),
            ) in handled_filter_keys:
                continue
            subject_classes = class_by_variable.get(constraint.subject, set())
            if not subject_classes or not self._is_unquoted_class_modifier(
                natural_language_question,
                constraint.literal,
                subject_classes,
            ):
                continue
            compatible_groups = [
                group
                for group in self._identity_property_groups()
                if group.class_uri in subject_classes
                and constraint.predicate in group.predicates
            ]
            if not compatible_groups:
                continue
            identity_proven = any(
                constraint.predicate in self.class_key_properties.get(
                    class_uri,
                    set(),
                )
                for class_uri in subject_classes
            ) or all(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            )
            if not identity_proven or self._mapped_schema_can_carry_modifier(
                constraint.literal,
                subject_classes,
                constraint.predicate,
            ):
                continue
            sources = sorted({group.source_key for group in compatible_groups})
            absence_proven = True
            for source_key in sources:
                classes = {
                    group.class_uri
                    for group in compatible_groups
                    if group.source_key == source_key
                    and group.class_uri is not None
                }
                if len(classes) != 1:
                    absence_proven = False
                    break
                try:
                    if lookup(
                        source_key,
                        self._exact_mapped_literal_probe(
                            constraint,
                            next(iter(classes)),
                        ),
                    ):
                        absence_proven = False
                        break
                except Exception:
                    absence_proven = False
                    break
            if not absence_proven:
                continue
            rewritten = self._remove_query_spans(sparql, constraint.spans)
            rewritten, pruned_parallel_leaf = (
                self._prune_parallel_leaf_beside_reified_qualifier(
                    rewritten,
                    constraint.subject,
                )
            )
            predicate_token = self._term_token(
                constraint.predicate,
                constraint.prefixes,
            )
            for source_key in sources:
                key = (source_key, rewritten)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(MappingRepairCandidate(
                    source_key=source_key,
                    sparql=rewritten,
                    evidence=(
                        f"OWL plus the active source contract proves "
                        f"{predicate_token} is an identity label; the "
                        "unquoted value is only a class modifier and the "
                        "exact identity is absent from every compatible "
                        "active source"
                        + (
                            "; its now-unconstrained parallel leaf is formally "
                            "redundant beside the qualified relation fact"
                            if pruned_parallel_leaf
                            else ""
                        )
                    ),
                    score=1,
                    relaxation_kind="descriptive_identity_literal",
                    removed_constraints=1,
                ))
        return candidates

    def validate_descriptive_projected_identity_contains_candidate(
        self,
        original_sparql: str,
        candidate_sparql: str,
        *,
        natural_language_question: str,
        source_key: str,
    ) -> bool:
        """Re-derive the exact one-filter edit without trusting metadata."""
        classes, _ = self._query_variable_classes(original_sparql)
        select = re.search(
            r"\bSELECT\b(?:\s+DISTINCT|\s+REDUCED)?"
            r"(?P<projection>.*?)\bWHERE\b",
            original_sparql or "",
            re.IGNORECASE | re.DOTALL,
        )
        projected_variables = set(re.findall(
            r"\?[A-Za-z_]\w*",
            select.group("projection") if select else "",
        ))
        # The same equality filter can be exposed by both the projected-
        # identity parser and the generic isolated-datatype parser. Count
        # reconstructed *edits*, not parser paths: two independent parsers
        # agreeing on the byte-identical one-clause removal is stronger
        # evidence, not ambiguity.
        matching_rewrites: set[str] = set()
        for constraint in [
            *self._projected_identity_contains_constraints(original_sparql),
            *self._projected_identity_exact_constraints(original_sparql),
            *self._private_identity_contains_constraints(original_sparql),
            *self._private_identity_exact_constraints(original_sparql),
        ]:
            subject_classes = classes.get(constraint.subject, set())
            is_private_filter = constraint.variable not in projected_variables
            if not subject_classes or not self._is_unquoted_class_modifier(
                natural_language_question,
                constraint.literal,
                subject_classes,
            ):
                continue
            if is_private_filter and not self._private_identity_filter_is_relation_context(
                original_sparql,
                constraint,
            ):
                continue
            compatible_groups = [
                group
                for group in self._identity_property_groups()
                if group.source_key == source_key
                and group.class_uri in subject_classes
                and constraint.predicate in group.predicates
            ]
            if not compatible_groups:
                continue
            identity_proven = any(
                constraint.predicate in self.class_key_properties.get(
                    class_uri,
                    set(),
                )
                for class_uri in subject_classes
            ) or all(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            )
            if (
                not identity_proven
                or self._mapped_schema_can_carry_modifier(
                    constraint.literal,
                    subject_classes,
                    constraint.predicate,
                )
            ):
                continue
            if self._remove_query_spans(
                original_sparql,
                [constraint.span],
            ) == candidate_sparql:
                matching_rewrites.add(candidate_sparql)
        for constraint in self._isolated_datatype_literal_constraints(
            original_sparql
        ):
            subject_classes = classes.get(constraint.subject, set())
            if not subject_classes or not self._is_unquoted_class_modifier(
                natural_language_question,
                constraint.literal,
                subject_classes,
            ):
                continue
            compatible_groups = [
                group
                for group in self._identity_property_groups()
                if group.source_key == source_key
                and group.class_uri in subject_classes
                and constraint.predicate in group.predicates
            ]
            if not compatible_groups:
                continue
            identity_proven = any(
                constraint.predicate in self.class_key_properties.get(
                    class_uri,
                    set(),
                )
                for class_uri in subject_classes
            ) or all(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            )
            if (
                not identity_proven
                or self._mapped_schema_can_carry_modifier(
                    constraint.literal,
                    subject_classes,
                    constraint.predicate,
                )
            ):
                continue
            reconstructed = self._remove_query_spans(
                original_sparql,
                constraint.spans,
            )
            reconstructed, _pruned = (
                self._prune_parallel_leaf_beside_reified_qualifier(
                    reconstructed,
                    constraint.subject,
                )
            )
            if reconstructed == candidate_sparql:
                matching_rewrites.add(candidate_sparql)
        return matching_rewrites == {candidate_sparql}

    def unverified_qualifier_candidates(
        self,
        sparql: str,
        natural_language_question: str,
        lookup: Callable[[str, str], Sequence[Sequence[object]]],
    ) -> list[MappingRepairCandidate]:
        """Offer one evidence-gated relaxation for a fabricated qualifier.

        This is intentionally much stricter than a generic zero-result
        broadening rule.  A condition is eligible only when all of the
        following are formally/data proven:

        * it is one isolated, non-identity OWL datatype condition;
        * the active R2RML maps that field for the condition's subject class;
        * neither the literal (quoted or unquoted) nor the OWL field name/label
          is explicit in the user's root question, and the value is not
          numeric/code-like;
        * every compatible mapped source confirms the exact value is absent.

        The caller must still syntax-check and execute every complete rewritten
        query, accepting it only when the successful rewrite is unique.
        """
        class_by_variable, _ = self._query_variable_classes(sparql)
        candidates: list[MappingRepairCandidate] = []
        seen: set[tuple[str, str]] = set()
        for constraint in self._isolated_datatype_literal_constraints(sparql):
            subject_classes = class_by_variable.get(constraint.subject, set())
            if (
                self._protected_scalar_or_identifier(constraint.literal)
                or self._question_explicitly_quotes_literal(
                    natural_language_question,
                    constraint.literal,
                )
                or self._question_mentions_literal(
                    natural_language_question,
                    constraint.literal,
                )
                or self._question_explicitly_names_predicate(
                    natural_language_question,
                    constraint.predicate,
                )
            ):
                continue

            compatible_groups = [
                group
                for group in self.mapping_property_groups
                if group.class_uri in subject_classes
                and constraint.predicate in group.predicates
            ]
            if not compatible_groups:
                continue
            # Identity status is a property of the mapped virtual entity.  If
            # any compatible map uses this predicate in its subject template or
            # OWL hasKey, deleting it could change entity identity.
            if any(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            ):
                continue

            sources = sorted({group.source_key for group in compatible_groups})
            absence_proven = True
            for source_key in sources:
                classes = {
                    group.class_uri
                    for group in compatible_groups
                    if group.source_key == source_key
                    and group.class_uri is not None
                }
                if len(classes) != 1:
                    absence_proven = False
                    break
                try:
                    rows = lookup(
                        source_key,
                        self._exact_mapped_literal_probe(
                            constraint,
                            next(iter(classes)),
                        ),
                    )
                except Exception:
                    absence_proven = False
                    break
                if rows:
                    absence_proven = False
                    break
            if not absence_proven:
                continue

            rewritten = self._remove_query_spans(sparql, constraint.spans)
            predicate_token = self._term_token(
                constraint.predicate,
                constraint.prefixes,
            )
            for source_key in sources:
                key = (source_key, rewritten)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(MappingRepairCandidate(
                    source_key=source_key,
                    sparql=rewritten,
                    evidence=(
                        "OWL/R2RML marks "
                        f"{predicate_token} as a mapped non-identity datatype "
                        "field; its generated exact literal is absent from all "
                        "compatible active sources and neither the exact "
                        "value nor the formal field name is explicit in the "
                        "user's root question"
                    ),
                    score=1,
                    relaxation_kind="unverified_nonidentity_literal",
                    removed_constraints=1,
                ))
        return candidates

    def validate_unverified_qualifier_candidate(
        self,
        original_sparql: str,
        candidate_sparql: str,
        *,
        natural_language_question: str,
        source_key: str,
    ) -> bool:
        """Verify the exact AST-like edit authorized by literal relaxation.

        Candidate metadata is not authority.  A valid candidate must equal
        the result of deleting exactly one independently parsed, outer-BGP,
        non-identity datatype condition from the original text.  Re-deriving
        the edit here prevents a forged ``relaxation_kind`` marker from
        smuggling an unrelated broadening rewrite through the workflow.
        """
        matches = 0
        classes, _ = self._query_variable_classes(original_sparql)
        for constraint in self._isolated_datatype_literal_constraints(
            original_sparql
        ):
            subject_classes = classes.get(constraint.subject, set())
            if (
                self._protected_scalar_or_identifier(constraint.literal)
                or self._question_explicitly_quotes_literal(
                    natural_language_question,
                    constraint.literal,
                )
                or self._question_mentions_literal(
                    natural_language_question,
                    constraint.literal,
                )
                or self._question_explicitly_names_predicate(
                    natural_language_question,
                    constraint.predicate,
                )
            ):
                continue
            compatible_groups = [
                group
                for group in self.mapping_property_groups
                if group.class_uri in subject_classes
                and constraint.predicate in group.predicates
                and group.source_key == source_key
            ]
            if not compatible_groups or any(
                constraint.predicate in group.identity_predicates
                for group in compatible_groups
            ):
                continue
            if self._remove_query_spans(
                original_sparql,
                constraint.spans,
            ) == candidate_sparql:
                matches += 1
        return matches == 1

    def explicit_constraint_candidates(
        self,
        sparql: str,
        natural_language_question: str,
        lookup: Callable[[str, str], Sequence[Sequence[object]]],
        *,
        probe_sparql: str | None = None,
    ) -> list[MappingRepairCandidate]:
        """Recover omitted, data-verified literal constraints before execution.

        Generators can omit an explicit qualifier even when they choose the
        correct OWL relation. This method considers only datatype properties
        exposed by that exact physical relation contract (R2RML for relational
        sources, ``native_schema`` for Neo4j), discovers their concrete values
        through the current complete graph pattern, and adds a
        constraint only if a source value (or an ordinary inflected form) is
        explicit in the user's root question.  It never uses a
        dataset-specific entity/value list, and callers still execute the
        complete candidate before accepting it.
        """
        binding = self._parse_binding(
            sparql,
            allow_dependency_placeholder=True,
        )
        if binding is None:
            return []
        resolved_probe = probe_sparql or sparql
        if "<<SUBQUERY_" in resolved_probe:
            # Dependency values are execution state, not text literals.  They
            # must be materialised by the workflow before a source is probed.
            return []

        used_predicates: set[URIRef] = set()
        for token in re.findall(r"(?:\w+:|<[^>]+>)[^\s.]+", self._expand_abbreviated_triples(sparql)):
            predicate = self._expand_term(token, binding.prefixes)
            if predicate is not None:
                used_predicates.add(predicate)

        candidates: list[MappingRepairCandidate] = []
        seen: set[tuple[str, str]] = set()
        for path in self.paths:
            if (
                path.class_uri != binding.class_uri
                or path.label_predicate != binding.label_uri
                or path.relation_predicate != binding.relation_uri
            ):
                continue
            conditions: list[tuple[URIRef, str]] = []
            for predicate in sorted(path.mapped_predicates, key=str):
                if (
                    predicate in used_predicates
                    or predicate == path.label_predicate
                    or predicate not in self.datatype_properties
                ):
                    continue
                try:
                    rows = lookup(
                        path.source_key,
                        self._mapped_property_value_probe(
                            path,
                            binding,
                            predicate,
                            resolved_probe,
                        ),
                    )
                except Exception:
                    continue
                if len(rows) >= 65:
                    # The discovery cap was reached, so the value domain is
                    # not proven complete and cannot authorize a condition.
                    continue
                values = [
                    str(row[0])
                    for row in rows
                    if row and row[0] is not None
                    and self._question_mentions_literal_or_inflection(
                        natural_language_question,
                        row[0],
                    )
                ]
                # One property may have several matching values (for example,
                # a short value nested in a longer source label).  Keep only a
                # unique longest value; otherwise fail closed on ambiguity.
                values = list(dict.fromkeys(values))
                if not values:
                    continue
                longest = max(values, key=lambda item: len(self._normalized_text(item)))
                if any(
                    self._normalized_text(item) != self._normalized_text(longest)
                    and self._normalized_text(item) not in self._normalized_text(longest)
                    for item in values
                ):
                    continue
                conditions.append((predicate, longest))
            if not conditions:
                continue
            rewritten = self._append_literal_constraints(sparql, binding, conditions)
            key = (path.source_key, rewritten)
            if key in seen:
                continue
            seen.add(key)
            evidence = "、".join(
                f"{self._term_token(predicate, binding.prefixes)}={value!r}"
                for predicate, value in conditions
            )
            candidates.append(MappingRepairCandidate(
                source_key=path.source_key,
                sparql=rewritten,
                evidence=f"当前数据源关系契约已实证补全显式条件：{evidence}",
                score=len(conditions),
            ))
        return candidates

    def candidates(
        self,
        sparql: str,
        natural_language_question: str,
        lookup: Callable[[str, str], Sequence[Sequence[object]]],
        *,
        entity_context: str | None = None,
    ) -> list[MappingRepairCandidate]:
        """Return alternatives whose label is verified by a real mapped source."""
        binding = self._parse_binding(sparql)
        misowned_target: tuple[str, str, str] | None = None
        if binding is None:
            misowned = self._parse_misowned_causal_target_binding(
                sparql,
                entity_context or natural_language_question,
            )
            if misowned is None:
                return []
            binding, target_subject, target_label_token, target_object = misowned
            misowned_target = (
                target_subject,
                target_label_token,
                target_object,
            )
        alternatives: list[tuple[int, MappingRepairCandidate]] = []
        seen: set[tuple[str, str]] = set()
        paths = sorted(
            (
                path
                for path in self.paths
                if self._relation_matches_target(path, binding.target_class_uri)
            ),
            key=lambda path: self._path_probe_priority(binding, path),
            reverse=True,
        )
        # Try the strongest label form across the most structurally similar
        # paths before spending the budget on weaker suffixes/aliases.  Explore
        # the two ranks diagonally rather than exhausting every path for one
        # phrase first: a descriptive modifier may make the full generated
        # literal miss while the current, formally strongest path would match
        # its next canonical suffix.  The ordering is derived only from the
        # existing formal path rank and generic surface-form rank.
        phrase_context = entity_context or natural_language_question
        phrases = self._question_phrases(phrase_context, binding.literal)
        score_context = (
            self._literal_local_context(entity_context or "", binding.literal)
            or natural_language_question
        )
        probe_schedule = self._diversity_first_probe_schedule(paths, phrases)
        resolved_paths: set[EntityPath] = set()
        for _path_index, _phrase_index, path, phrase in probe_schedule:
            if path in resolved_paths:
                continue
            try:
                rows = lookup(path.source_key, self._probe_query(path, binding.prefixes, phrase))
            except Exception:
                continue
            for row in rows:
                if not row or row[0] is None:
                    continue
                label_value = str(row[0])
                # The probe SPARQL asks the adapter for labels containing
                # ``phrase``.  A native fallback converter may not support
                # functions such as CONTAINS/LCASE and can therefore
                # return an unfiltered label scan.  Re-apply the exact
                # predicate locally before treating a row as evidence;
                # this uses only the probe input and returned label, never
                # a dataset vocabulary or expected answer.
                if self._normalized_text(phrase) not in self._normalized_text(
                    label_value
                ):
                    continue
                if misowned_target is None:
                    rewritten, dropped_predicates, relocated_predicates = self._rewrite(
                        sparql,
                        binding,
                        path,
                        label_value,
                    )
                else:
                    rewritten = self._rewrite_misowned_causal_target_binding(
                        sparql,
                        binding,
                        misowned_target[0],
                        misowned_target[1],
                        misowned_target[2],
                        path,
                        label_value,
                    )
                    if rewritten is None:
                        continue
                    dropped_predicates = ()
                    relocated_predicates = ()
                key = (path.source_key, rewritten)
                if key in seen:
                    continue
                seen.add(key)
                dropped_text = ""
                if dropped_predicates:
                    dropped_text = (
                        "；候选 TriplesMap 未暴露 "
                        + "、".join(
                            self._term_token(item, binding.prefixes)
                            for item in dropped_predicates
                        )
                        + "，已移除对应不可表示约束"
                    )
                relocated_text = ""
                if relocated_predicates:
                    relocated_text = (
                        "；按当前 TriplesMap 将记录限定字段重定位到关系主体："
                        + "、".join(
                            self._term_token(item, binding.prefixes)
                            for item in relocated_predicates
                        )
                    )
                score = self._candidate_score(
                    binding,
                    path,
                    score_context,
                    label_value=label_value,
                )
                alternatives.append((
                    score,
                    MappingRepairCandidate(
                        source_key=path.source_key,
                        sparql=rewritten,
                        evidence=(
                            f"{self._term_token(path.class_uri, binding.prefixes)} / "
                            f"{self._term_token(path.label_predicate, binding.prefixes)} "
                            f"命中真实映射值 {label_value!r}{dropped_text}{relocated_text}"
                            + (
                                "；原问句的因果短语与 OWL 目标类一致，"
                                "已将输入实体标识从关系目标移回关系源"
                                if misowned_target is not None
                                else ""
                            )
                        ),
                        score=score,
                    ),
                ))
                resolved_paths.add(path)
        # Independent active sources that expose the exact same canonical
        # spelling provide stronger identity evidence than a spelling seen in
        # only one mirror.  Add at most one corroboration point so this cannot
        # overwhelm the OWL/path score.  Case variants remain distinct here;
        # no result count or expected answer is used.
        sources_by_rewrite: dict[str, set[str]] = {}
        for _score, candidate in alternatives:
            sources_by_rewrite.setdefault(candidate.sparql, set()).add(
                candidate.source_key
            )
        corroborated: list[MappingRepairCandidate] = []
        for _score, candidate in alternatives:
            support = len(sources_by_rewrite.get(candidate.sparql, set()))
            corroborated.append(MappingRepairCandidate(
                source_key=candidate.source_key,
                sparql=candidate.sparql,
                evidence=(
                    candidate.evidence
                    + (
                        f"；该规范标签获得 {support} 个独立活跃源同时证实"
                        if support > 1
                        else ""
                    )
                ),
                score=candidate.score + (1 if support > 1 else 0),
                relaxation_kind=candidate.relaxation_kind,
                removed_constraints=candidate.removed_constraints,
                normalization_kind=candidate.normalization_kind,
            ))
        # Keep every data-probed candidate here.  The caller still executes
        # each complete rewritten query before adopting the highest uniquely
        # supported candidate.
        return corroborated
