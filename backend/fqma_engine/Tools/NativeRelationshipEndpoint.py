"""Normalize reified Neo4j relationship endpoints from formal contracts.

Neo4j is compiled from SPARQL through ``native_schema`` and never through an
R2RML Mapping.  A relationship entity is a physical edge, so its declared
``source_label`` and ``target_label`` are authoritative for that edge.  The
SPARQL generator can nevertheless add a narrower OWL type to an endpoint
(for example, a subclass of the class represented by the physical label).

This module replaces only such ontology-proven narrower endpoint types with
the RDF class alias declared for the physical endpoint label.  Incompatible
types fail closed instead of silently compiling an impossible Cypher pattern.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from rdflib import Graph, OWL, RDF, RDFS, URIRef


@dataclass(frozen=True)
class NativeEndpointNormalization:
    """One complete-query rewrite and its formal evidence."""

    sparql: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class _RelationshipEntityContract:
    class_aliases: frozenset[str]
    source_label: str
    target_label: str
    incoming_predicates: frozenset[str]
    source_predicates: frozenset[str]
    target_predicates: frozenset[str]
    qualifier_predicates: frozenset[str]


@dataclass(frozen=True)
class _DirectRelationshipContract:
    source_label: str
    target_label: str
    predicates: frozenset[str]


@dataclass(frozen=True)
class _Triple:
    subject: str
    subject_span: tuple[int, int]
    predicate_token: str
    predicate: str
    predicate_span: tuple[int, int]
    object_token: str
    object_span: tuple[int, int]


class NativeRelationshipEndpointNormalizer:
    """Apply one Neo4j physical-edge contract without reading Mapping files."""

    _TRIPLE = re.compile(
        r"(?P<subject>\?[A-Za-z_]\w*)\s+"
        r"(?P<predicate>a|(?:[A-Za-z_]\w*:|<[^>]+>)[^\s]+)\s+"
        r"(?P<object>\?[A-Za-z_]\w*|(?:[A-Za-z_]\w*:|<[^>]+>)[^\s.]+)"
        r"\s*\.",
        re.IGNORECASE,
    )

    def __init__(self, native_schema: dict, ontology_path: str):
        if not isinstance(native_schema, dict):
            raise TypeError("Neo4j endpoint normalization requires native_schema")
        labels = native_schema.get("labels")
        entities = native_schema.get("relationship_entities", [])
        relationships = native_schema.get("relationships", [])
        if (
            not isinstance(labels, dict)
            or not isinstance(entities, list)
            or not isinstance(relationships, list)
        ):
            raise ValueError("invalid Neo4j native_schema endpoint contract")

        self.ontology = Graph()
        suffix = Path(ontology_path).suffix.lower()
        self.ontology.parse(
            ontology_path,
            format="turtle" if suffix == ".ttl" else "xml",
        )
        self._class_by_local = self._ontology_classes_by_local()
        self._property_by_local = self._ontology_properties_by_local()

        self.label_classes: dict[str, tuple[URIRef, ...]] = {}
        self.class_to_label: dict[URIRef, str] = {}
        for raw_label, specification in labels.items():
            if not isinstance(specification, dict):
                continue
            resolved = tuple(
                class_uri
                for alias in specification.get("rdf_classes", [])
                if (class_uri := self._resolve_class_alias(alias)) is not None
            )
            if not resolved:
                continue
            label = str(raw_label)
            self.label_classes[label] = resolved
            for class_uri in resolved:
                previous = self.class_to_label.get(class_uri)
                if previous is not None and previous != label:
                    raise ValueError(
                        f"RDF class {class_uri} maps to conflicting Neo4j labels"
                    )
                self.class_to_label[class_uri] = label

        self.contracts: tuple[_RelationshipEntityContract, ...] = tuple(
            contract
            for specification in entities
            if isinstance(specification, dict)
            and (contract := self._contract(specification)) is not None
        )
        self.direct_contracts: tuple[_DirectRelationshipContract, ...] = tuple(
            contract
            for specification in relationships
            if isinstance(specification, dict)
            and (contract := self._direct_contract(specification)) is not None
        )

    @staticmethod
    def _local_name(value: object) -> str:
        return str(value).rsplit("#", 1)[-1].rsplit("/", 1)[-1]

    def _ontology_classes_by_local(self) -> dict[str, tuple[URIRef, ...]]:
        classes: dict[str, set[URIRef]] = {}
        declared = set(self.ontology.subjects(RDF.type, OWL.Class))
        declared.update(self.ontology.subjects(RDF.type, RDFS.Class))
        for child, parent in self.ontology.subject_objects(RDFS.subClassOf):
            declared.update((child, parent))
        for value in declared:
            if isinstance(value, URIRef):
                classes.setdefault(self._local_name(value), set()).add(value)
        return {
            local: tuple(sorted(values, key=str))
            for local, values in classes.items()
        }

    def _ontology_properties_by_local(self) -> dict[str, tuple[URIRef, ...]]:
        properties: dict[str, set[URIRef]] = {}
        for property_type in (OWL.ObjectProperty, OWL.DatatypeProperty):
            for value in self.ontology.subjects(RDF.type, property_type):
                if isinstance(value, URIRef):
                    properties.setdefault(self._local_name(value), set()).add(value)
        return {
            local: tuple(sorted(values, key=str))
            for local, values in properties.items()
        }

    def _resolve_class_alias(self, alias: object) -> URIRef | None:
        text = str(alias or "").strip()
        if not text:
            return None
        if "://" in text:
            uri = URIRef(text)
            return uri if self._is_declared_class(uri) else None
        matches = self._class_by_local.get(text, ())
        return matches[0] if len(matches) == 1 else None

    def _resolve_property_alias(self, alias: object) -> URIRef | None:
        text = str(alias or "").strip()
        if not text:
            return None
        if "://" in text:
            uri = URIRef(text)
            return uri if any(
                (uri, RDF.type, property_type) in self.ontology
                for property_type in (OWL.ObjectProperty, OWL.DatatypeProperty)
            ) else None
        matches = self._property_by_local.get(text, ())
        return matches[0] if len(matches) == 1 else None

    def _is_declared_class(self, value: URIRef) -> bool:
        return bool(
            (value, RDF.type, OWL.Class) in self.ontology
            or (value, RDF.type, RDFS.Class) in self.ontology
            or any(self.ontology.objects(value, RDFS.subClassOf))
            or any(self.ontology.subjects(RDFS.subClassOf, value))
        )

    @staticmethod
    def _identifier_set(value: object) -> frozenset[str]:
        if not isinstance(value, list):
            return frozenset()
        return frozenset(str(item).strip() for item in value if str(item).strip())

    def _contract(
        self,
        specification: dict,
    ) -> _RelationshipEntityContract | None:
        aliases: list[object] = []
        if specification.get("rdf_class") is not None:
            aliases.append(specification["rdf_class"])
        if isinstance(specification.get("rdf_classes"), list):
            aliases.extend(specification["rdf_classes"])
        class_aliases = frozenset(
            str(class_uri)
            for alias in aliases
            if (class_uri := self._resolve_class_alias(alias)) is not None
        )
        source_label = str(specification.get("source_label") or "").strip()
        target_label = str(specification.get("target_label") or "").strip()
        if (
            not class_aliases
            or source_label not in self.label_classes
            or target_label not in self.label_classes
        ):
            return None
        return _RelationshipEntityContract(
            class_aliases=class_aliases,
            source_label=source_label,
            target_label=target_label,
            incoming_predicates=self._identifier_set(
                specification.get("incoming_predicates")
            ),
            source_predicates=self._identifier_set(
                specification.get("source_predicates")
            ),
            target_predicates=self._identifier_set(
                specification.get("target_predicates")
            ),
            qualifier_predicates=frozenset(
                str(value).strip()
                for value in (
                    specification.get("rdf_properties", {}) or {}
                )
                if str(value).strip()
            ),
        )

    def _direct_contract(
        self,
        specification: dict,
    ) -> _DirectRelationshipContract | None:
        source_label = str(specification.get("source_label") or "").strip()
        target_label = str(specification.get("target_label") or "").strip()
        predicates = self._identifier_set(specification.get("rdf_predicates"))
        if (
            not predicates
            or source_label not in self.label_classes
            or target_label not in self.label_classes
        ):
            return None
        return _DirectRelationshipContract(
            source_label=source_label,
            target_label=target_label,
            predicates=predicates,
        )

    @staticmethod
    def _prefixes(sparql: str) -> dict[str, str]:
        return {
            prefix: namespace
            for prefix, namespace in re.findall(
                r"PREFIX\s+([A-Za-z_]\w*):\s*<([^>]+)>",
                sparql,
                re.IGNORECASE,
            )
        }

    @staticmethod
    def _expand_term(token: str, prefixes: dict[str, str]) -> URIRef | None:
        text = token.strip()
        if text.startswith("<") and text.endswith(">"):
            return URIRef(text[1:-1])
        if ":" not in text:
            return None
        prefix, local = text.split(":", 1)
        namespace = prefixes.get(prefix)
        return URIRef(namespace + local) if namespace is not None else None

    @staticmethod
    def _term_token(value: URIRef, prefixes: dict[str, str]) -> str:
        text = str(value)
        matches = [
            (len(namespace), f"{prefix}:{text[len(namespace):]}")
            for prefix, namespace in prefixes.items()
            if text.startswith(namespace)
        ]
        return max(matches, default=(0, f"<{text}>"))[1]

    def _triples(self, sparql: str, prefixes: dict[str, str]) -> list[_Triple]:
        triples: list[_Triple] = []
        for match in self._TRIPLE.finditer(sparql):
            predicate_token = match.group("predicate")
            predicate_uri = (
                RDF.type
                if predicate_token.casefold() in {"a", "rdf:type"}
                else self._expand_term(predicate_token, prefixes)
            )
            if predicate_uri is None:
                continue
            triples.append(_Triple(
                subject=match.group("subject"),
                subject_span=match.span("subject"),
                predicate_token=predicate_token,
                predicate=str(predicate_uri),
                predicate_span=match.span("predicate"),
                object_token=match.group("object"),
                object_span=match.span("object"),
            ))
        return triples

    def _subclass_distance(self, child: URIRef, parent: URIRef) -> int | None:
        if child == parent:
            return 0
        frontier: list[tuple[URIRef, int]] = [(child, 0)]
        visited: set[URIRef] = set()
        while frontier:
            current, distance = frontier.pop(0)
            if current in visited:
                continue
            visited.add(current)
            for candidate in self.ontology.objects(current, RDFS.subClassOf):
                if not isinstance(candidate, URIRef):
                    continue
                if candidate == parent:
                    return distance + 1
                frontier.append((candidate, distance + 1))
        return None

    def _expected_class(
        self,
        actual: URIRef,
        expected_label: str,
    ) -> URIRef | None:
        ranked = [
            (distance, candidate)
            for candidate in self.label_classes.get(expected_label, ())
            if (distance := self._subclass_distance(actual, candidate)) is not None
        ]
        if not ranked:
            return None
        minimum = min(distance for distance, _ in ranked)
        nearest = {candidate for distance, candidate in ranked if distance == minimum}
        return next(iter(nearest)) if len(nearest) == 1 else None

    @staticmethod
    def _unique_contracts_by_predicate(
        contracts: Iterable[_RelationshipEntityContract],
        field: str,
    ) -> dict[str, _RelationshipEntityContract]:
        grouped: dict[str, set[_RelationshipEntityContract]] = {}
        for contract in contracts:
            for predicate in getattr(contract, field):
                grouped.setdefault(predicate, set()).add(contract)
        return {
            predicate: next(iter(values))
            for predicate, values in grouped.items()
            if len(values) == 1
        }

    def normalize(self, sparql: str) -> NativeEndpointNormalization:
        prefixes = self._prefixes(sparql)
        triples = self._triples(sparql, prefixes)
        typed: dict[str, list[_Triple]] = {}
        for triple in triples:
            if triple.predicate == str(RDF.type):
                typed.setdefault(triple.subject, []).append(triple)

        by_class = {
            class_uri: contract
            for contract in self.contracts
            for class_uri in contract.class_aliases
        }
        incoming = self._unique_contracts_by_predicate(
            self.contracts, "incoming_predicates"
        )
        source_roles = self._unique_contracts_by_predicate(
            self.contracts, "source_predicates"
        )
        target_roles = self._unique_contracts_by_predicate(
            self.contracts, "target_predicates"
        )
        direct_grouped: dict[
            str,
            set[_DirectRelationshipContract],
        ] = {}
        for contract in self.direct_contracts:
            for predicate in contract.predicates:
                direct_grouped.setdefault(predicate, set()).add(contract)
        direct_by_predicate = {
            predicate: next(iter(values))
            for predicate, values in direct_grouped.items()
            if len(values) == 1
        }

        association_contracts: dict[str, set[_RelationshipEntityContract]] = {}
        endpoints: list[
            tuple[str, str, _RelationshipEntityContract, str, str]
        ] = []
        incoming_bindings: list[
            tuple[str, str, _RelationshipEntityContract]
        ] = []
        replacements: list[tuple[int, int, str]] = []
        evidence: list[str] = []
        for variable, type_triples in typed.items():
            for triple in type_triples:
                class_uri = self._expand_term(triple.object_token, prefixes)
                contract = by_class.get(str(class_uri)) if class_uri else None
                if contract is not None:
                    association_contracts.setdefault(variable, set()).add(contract)

        for triple in triples:
            predicate_local = self._local_name(triple.predicate)
            if predicate_local in incoming and triple.object_token.startswith("?"):
                contract = incoming[predicate_local]
                association_contracts.setdefault(
                    triple.object_token, set()
                ).add(contract)
                incoming_bindings.append((
                    triple.subject,
                    triple.object_token,
                    contract,
                ))
                endpoints.append((
                    triple.subject,
                    contract.source_label,
                    contract,
                    "source",
                    triple.object_token,
                ))
            if predicate_local in source_roles:
                contract = source_roles[predicate_local]
                association_contracts.setdefault(triple.subject, set()).add(contract)
                if triple.object_token.startswith("?"):
                    endpoints.append((
                        triple.object_token,
                        contract.source_label,
                        contract,
                        "source",
                        triple.subject,
                    ))
            if predicate_local in target_roles:
                contract = target_roles[predicate_local]
                association_contracts.setdefault(triple.subject, set()).add(contract)
                if triple.object_token.startswith("?"):
                    endpoints.append((
                        triple.object_token,
                        contract.target_label,
                        contract,
                        "target",
                        triple.subject,
                    ))

        # A model may express one qualified relationship fact twice: once as
        # the reified edge carrying pvalue/condition, and again as an
        # unqualified direct summary edge to a narrower endpoint class.  When
        # native_schema and OWL prove that the direct target is exactly the
        # compatible physical endpoint of the reified edge, replace the
        # redundant direct predicate with the relationship entity's declared
        # target predicate.  This preserves the endpoint constraint while
        # avoiding an accidental intersection of two different physical edge
        # types.  No Mapping file or dataset value is consulted.
        select_match = re.search(
            r"\bSELECT\b(?P<body>.*?)\bWHERE\b",
            sparql,
            re.IGNORECASE | re.DOTALL,
        )
        projected_variables = set(
            re.findall(
                r"\?[A-Za-z_]\w*",
                select_match.group("body") if select_match else "",
            )
        )
        for source_variable, association_variable, contract in incoming_bindings:
            if association_contracts.get(association_variable) != {contract}:
                continue
            if not any(
                triple.subject == association_variable
                and self._local_name(triple.predicate)
                in contract.qualifier_predicates
                for triple in triples
            ):
                continue
            target_uris = {
                uri
                for predicate in contract.target_predicates
                if (uri := self._resolve_property_alias(predicate)) is not None
            }
            if len(target_uris) != 1:
                continue
            target_uri = next(iter(target_uris))

            candidates: list[tuple[_Triple, str, URIRef]] = []
            for direct_triple in triples:
                if (
                    direct_triple.subject != source_variable
                    or not direct_triple.object_token.startswith("?")
                ):
                    continue
                predicate_local = self._local_name(direct_triple.predicate)
                direct_contract = direct_by_predicate.get(predicate_local)
                if (
                    direct_contract is None
                    or direct_contract.source_label != contract.source_label
                ):
                    continue
                target_variable = direct_triple.object_token
                if target_variable in projected_variables:
                    continue
                target_types = typed.get(target_variable, [])
                if len(target_types) != 1:
                    continue
                actual = self._expand_term(
                    target_types[0].object_token,
                    prefixes,
                )
                if actual is None:
                    continue
                actual_label = self.class_to_label.get(actual)
                if (
                    actual_label != direct_contract.target_label
                    or self._expected_class(actual, contract.target_label) is None
                ):
                    continue
                related = [
                    triple
                    for triple in triples
                    if triple.subject == target_variable
                    or triple.object_token == target_variable
                ]
                allowed = {direct_triple, *target_types}
                if any(triple not in allowed for triple in related):
                    continue
                if any(
                    triple.subject == association_variable
                    and self._local_name(triple.predicate)
                    in contract.target_predicates
                    for triple in triples
                ):
                    continue
                candidates.append((direct_triple, target_variable, actual))

            if len(candidates) != 1:
                continue
            direct_triple, target_variable, _actual = candidates[0]
            replacements.extend((
                (
                    direct_triple.subject_span[0],
                    direct_triple.subject_span[1],
                    association_variable,
                ),
                (
                    direct_triple.predicate_span[0],
                    direct_triple.predicate_span[1],
                    self._term_token(target_uri, prefixes),
                ),
            ))
            endpoints.append((
                target_variable,
                contract.target_label,
                contract,
                "target",
                association_variable,
            ))
            evidence.append(
                "qualified relationship_entity target path replaces one "
                "redundant unqualified direct endpoint edge"
            )

        # Structural triples can appear before or without an explicit
        # relationship-entity rdf:type.  Retain only endpoints whose owner has
        # one unambiguous native contract.
        endpoints = [
            endpoint
            for endpoint in endpoints
            if association_contracts.get(endpoint[4]) == {endpoint[2]}
        ]

        # The role indexes above are already unique.  Deduplicate endpoints
        # discovered through both explicit class and structural evidence.
        unique_endpoints = list(dict.fromkeys(endpoints))
        for variable, expected_label, _contract, role, _owner in unique_endpoints:
            for type_triple in typed.get(variable, []):
                actual = self._expand_term(type_triple.object_token, prefixes)
                if actual is None:
                    continue
                actual_label = self.class_to_label.get(actual)
                if actual_label is None or actual_label == expected_label:
                    continue
                expected = self._expected_class(actual, expected_label)
                if expected is None:
                    raise ValueError(
                        "Neo4j relationship_entity endpoint type conflict: "
                        f"{variable} maps to :{actual_label}, but the native "
                        f"{role}_label is :{expected_label} and OWL does not "
                        "prove a compatible narrowing"
                    )
                replacements.append((
                    type_triple.object_span[0],
                    type_triple.object_span[1],
                    self._term_token(expected, prefixes),
                ))
                evidence.append(
                    f"native relationship_entity {role}_label :{expected_label} "
                    f"overrides ontology-compatible narrower type "
                    f"{self._local_name(actual)} with {self._local_name(expected)}"
                )

        rewritten = sparql
        for start, end, replacement in sorted(replacements, reverse=True):
            rewritten = rewritten[:start] + replacement + rewritten[end:]
        return NativeEndpointNormalization(rewritten, tuple(evidence))


def normalize_native_relationship_endpoints(
    sparql: str,
    native_schema: dict,
    ontology_path: str,
) -> NativeEndpointNormalization:
    """Convenience entry point used by generation and execution boundaries."""

    return NativeRelationshipEndpointNormalizer(
        native_schema,
        ontology_path,
    ).normalize(sparql)
