#!/usr/bin/env python3
"""Mirror GMQA intervention observations from canonical CSV exports to Neo4j.

The relational export is split in two: the ``gutmdisorder`` CSV stores the
observation qualifiers while the ``relationship`` CSV stores the intervention
and microbiota joined by ``index``.  This script performs that join locally and
materialises one graph node per observation.  Keeping observations distinct is
important: host and alteration filters must remain correlated with the exact
microbiota edge that supplied them.

The import is deliberately merge-only.  It owns only intervention nodes marked
``fqma_source=gutmdisorder_csv`` and never deletes graph data.  Connection
secrets are read from environment variables (with ``backend/.env`` loaded
before the project-root fallback).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


FQMA_SOURCE = "gutmdisorder_csv"
URI_ENV = "FQMA_GMQA_NEO4J_URI"
USER_ENV = "FQMA_GMQA_NEO4J_USER"
PASSWORD_ENV = "FQMA_GMQA_NEO4J_PASSWORD"
DATABASE_ENV = "FQMA_GMQA_NEO4J_DATABASE"


@dataclass(frozen=True)
class InterventionSpec:
    kind: str
    label: str
    name_property: str
    generic_relationship: str
    increase_relationship: str
    decrease_relationship: str


SPECS: dict[str, InterventionSpec] = {
    "food": InterventionSpec(
        kind="food",
        label="Food",
        name_property="food_name",
        generic_relationship="CHANGES_MICROBIOTA_ABUNDANCE_BY_FOOD",
        increase_relationship="INCREASES_MICROBIOTA_ABUNDANCE_BY_FOOD",
        decrease_relationship="DECREASES_MICROBIOTA_ABUNDANCE_BY_FOOD",
    ),
    "drug": InterventionSpec(
        kind="drug",
        label="Drug",
        name_property="drug_name",
        generic_relationship="CHANGES_MICROBIOTA_ABUNDANCE_BY_DRUG",
        increase_relationship="INCREASES_MICROBIOTA_ABUNDANCE_BY_DRUG",
        decrease_relationship="DECREASES_MICROBIOTA_ABUNDANCE_BY_DRUG",
    ),
    "disorder": InterventionSpec(
        kind="disorder",
        label="Disorder",
        name_property="disorder_name",
        generic_relationship="CHANGES_MICROBIOTA_ABUNDANCE_BY_DISORDER",
        increase_relationship="INCREASES_MICROBIOTA_ABUNDANCE_BY_DISORDER",
        decrease_relationship="DECREASES_MICROBIOTA_ABUNDANCE_BY_DISORDER",
    ),
}


@dataclass(frozen=True)
class JoinedRecord:
    source_record_key: str
    source_index: str
    intervention_name: str
    microbiota_name: str
    host_type: str
    alteration_type: str
    direction: str
    sequencing_technology: str
    evidence_score: int | str

    def to_neo4j(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceStats:
    observation_rows: int
    relationship_rows: int
    joined_rows: int
    distinct_interventions: int
    distinct_microbiota: int
    directions: dict[str, int]
    expected_generic_relationships: int
    expected_direction_relationships: int


@dataclass
class MutationStats:
    query_batches: int = 0
    nodes_created: int = 0
    relationships_created: int = 0
    properties_set: int = 0

    def add_summary(self, result: Any) -> None:
        """Accumulate Neo4j counters without coupling tests to driver classes."""

        consume = getattr(result, "consume", None)
        if not callable(consume):
            return
        counters = getattr(consume(), "counters", None)
        if counters is None:
            return
        self.nodes_created += int(getattr(counters, "nodes_created", 0) or 0)
        self.relationships_created += int(
            getattr(counters, "relationships_created", 0) or 0
        )
        self.properties_set += int(getattr(counters, "properties_set", 0) or 0)


def _normalised_headers(fieldnames: Sequence[str] | None, path: Path) -> dict[str, str]:
    if not fieldnames:
        raise ValueError(f"CSV 没有表头: {path}")
    result: dict[str, str] = {}
    for header in fieldnames:
        clean = (header or "").lstrip("\ufeff").strip()
        if clean:
            result[clean.casefold()] = header
    return result


def _required_header(headers: Mapping[str, str], name: str, path: Path) -> str:
    actual = headers.get(name.casefold())
    if actual is None:
        raise ValueError(f"CSV {path} 缺少必需列: {name}")
    return actual


def _required_value(row: Mapping[str, str], column: str, path: Path, line: int) -> str:
    value = str(row.get(column, "") or "").strip()
    if not value:
        raise ValueError(f"CSV {path} 第 {line} 行的 {column} 为空")
    return value


def _evidence_value(value: str) -> int | str:
    """Keep non-numeric source values losslessly while typing normal IDs."""

    try:
        return int(value)
    except ValueError:
        return value


def load_joined_records(
    kind: str,
    observation_csv: str | Path,
    relationship_csv: str | Path,
) -> tuple[list[JoinedRecord], SourceStats]:
    """Load and validate one intervention family, joining rows by ``index``."""

    if kind not in SPECS:
        raise ValueError(f"未知 intervention 类型: {kind}")
    observation_path = Path(observation_csv)
    relationship_path = Path(relationship_csv)

    observations: dict[str, dict[str, Any]] = {}
    with observation_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = _normalised_headers(reader.fieldnames, observation_path)
        index_col = _required_header(headers, "index", observation_path)
        host_col = _required_header(headers, "host_type", observation_path)
        alteration_col = _required_header(headers, "Alteration", observation_path)
        sequencing_col = _required_header(
            headers, "sequencing_technology", observation_path
        )
        evidence_col = _required_header(headers, "Evidence", observation_path)
        for line, row in enumerate(reader, start=2):
            index = _required_value(row, index_col, observation_path, line)
            if index in observations:
                raise ValueError(
                    f"CSV {observation_path} 中 index={index} 重复，无法唯一关联"
                )
            evidence = _required_value(row, evidence_col, observation_path, line)
            observations[index] = {
                "host_type": _required_value(row, host_col, observation_path, line),
                "alteration_type": _required_value(
                    row, alteration_col, observation_path, line
                ),
                "sequencing_technology": _required_value(
                    row, sequencing_col, observation_path, line
                ),
                "evidence_score": _evidence_value(evidence),
            }

    records: list[JoinedRecord] = []
    relationship_indices: set[str] = set()
    relationship_rows = 0
    with relationship_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = _normalised_headers(reader.fieldnames, relationship_path)
        index_col = _required_header(headers, "index", relationship_path)
        microbiota_col = _required_header(headers, "microbiota_name", relationship_path)
        intervention_col = _required_header(headers, "relationship", relationship_path)
        for line, row in enumerate(reader, start=2):
            relationship_rows += 1
            index = _required_value(row, index_col, relationship_path, line)
            observation = observations.get(index)
            if observation is None:
                raise ValueError(
                    f"CSV {relationship_path} 第 {line} 行 index={index} "
                    f"在 {observation_path} 中不存在"
                )
            relationship_indices.add(index)
            alteration = str(observation["alteration_type"])
            direction = alteration.casefold()
            records.append(
                JoinedRecord(
                    source_record_key=f"{FQMA_SOURCE}:{kind}:{index}",
                    source_index=index,
                    intervention_name=_required_value(
                        row, intervention_col, relationship_path, line
                    ),
                    microbiota_name=_required_value(
                        row, microbiota_col, relationship_path, line
                    ),
                    host_type=str(observation["host_type"]),
                    alteration_type=alteration,
                    direction=direction,
                    sequencing_technology=str(observation["sequencing_technology"]),
                    evidence_score=observation["evidence_score"],
                )
            )

    unused_indices = sorted(set(observations) - relationship_indices)
    if unused_indices:
        preview = ", ".join(unused_indices[:5])
        suffix = "..." if len(unused_indices) > 5 else ""
        raise ValueError(
            f"CSV {observation_path} 有 {len(unused_indices)} 条观察无关联行: "
            f"{preview}{suffix}"
        )

    directions = Counter(record.direction for record in records)
    direction_count = directions.get("increase", 0) + directions.get("decrease", 0)
    stats = SourceStats(
        observation_rows=len(observations),
        relationship_rows=relationship_rows,
        joined_rows=len(records),
        distinct_interventions=len({r.intervention_name for r in records}),
        distinct_microbiota=len({r.microbiota_name for r in records}),
        directions=dict(sorted(directions.items())),
        expected_generic_relationships=len(records),
        expected_direction_relationships=direction_count,
    )
    return records, stats


def _index_queries() -> tuple[str, ...]:
    return tuple(
        f"CREATE INDEX fqma_{spec.kind}_source_record IF NOT EXISTS "
        f"FOR (n:{spec.label}) ON (n.source_record_key)"
        for spec in SPECS.values()
    ) + (
        "CREATE INDEX fqma_microbiota_name IF NOT EXISTS "
        "FOR (n:MicrobiotaName) ON (n.name)",
    )


def _merge_query(spec: InterventionSpec) -> str:
    # All interpolated identifiers come exclusively from the constant schema
    # above.  CSV values stay parameters and can never alter Cypher structure.
    return f"""
UNWIND $rows AS row
MERGE (intervention:{spec.label} {{
  source_record_key: row.source_record_key,
  fqma_source: $fqma_source
}})
SET intervention.{spec.name_property} = row.intervention_name,
    intervention.source_index = row.source_index,
    intervention.host_type = row.host_type,
    intervention.alteration_type = row.alteration_type,
    intervention.sequencing_technology = row.sequencing_technology,
    intervention.evidence_score = row.evidence_score
MERGE (microbiota:MicrobiotaName {{name: row.microbiota_name}})
MERGE (intervention)-[:{spec.generic_relationship}]->(microbiota)
FOREACH (_ IN CASE WHEN row.direction = 'increase' THEN [1] ELSE [] END |
  MERGE (intervention)-[:{spec.increase_relationship}]->(microbiota)
)
FOREACH (_ IN CASE WHEN row.direction = 'decrease' THEN [1] ELSE [] END |
  MERGE (intervention)-[:{spec.decrease_relationship}]->(microbiota)
)
""".strip()


def _batches(rows: Sequence[JoinedRecord], batch_size: int) -> Iterable[list[dict[str, Any]]]:
    if batch_size <= 0:
        raise ValueError("batch_size 必须大于 0")
    for start in range(0, len(rows), batch_size):
        yield [record.to_neo4j() for record in rows[start : start + batch_size]]


def mirror_to_neo4j(
    driver: Any,
    records_by_kind: Mapping[str, Sequence[JoinedRecord]],
    *,
    database: str = "neo4j",
    batch_size: int = 500,
) -> MutationStats:
    """Run deterministic, idempotent MERGE batches against a Neo4j driver."""

    if batch_size <= 0:
        raise ValueError("batch_size 必须大于 0")
    unknown = sorted(set(records_by_kind) - set(SPECS))
    if unknown:
        raise ValueError(f"未知 intervention 类型: {', '.join(unknown)}")

    mutations = MutationStats()
    with driver.session(database=database) as session:
        for query in _index_queries():
            session.run(query).consume()
        for kind in SPECS:
            records = records_by_kind.get(kind, ())
            query = _merge_query(SPECS[kind])
            for rows in _batches(records, batch_size):
                result = session.run(query, rows=rows, fqma_source=FQMA_SOURCE)
                mutations.query_batches += 1
                mutations.add_summary(result)
    return mutations


def _load_env_files() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    backend_dir = Path(__file__).resolve().parents[1]
    for env_file in (backend_dir / ".env", backend_dir.parent / ".env"):
        if env_file.is_file():
            load_dotenv(env_file, override=False)


def _required_environment(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少 Neo4j 连接环境变量: {name}")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="将 GMQA food/drug/disorder CSV 全量、幂等镜像到 Neo4j"
    )
    for kind in SPECS:
        parser.add_argument(
            f"--{kind}-gutmdisorder-csv",
            f"--{kind}-observations",
            dest=f"{kind}_observations",
            type=Path,
            required=True,
            help=f"gutmdisorder {kind} 观察 CSV",
        )
        parser.add_argument(
            f"--{kind}-relationship-csv",
            f"--{kind}-relationships",
            dest=f"{kind}_relationships",
            type=Path,
            required=True,
            help=f"relationship {kind} 关联 CSV",
        )
    parser.add_argument("--batch-size", type=int, default=500, help="UNWIND 批次大小")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只校验、关联并输出统计，不连接 Neo4j",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size 必须大于 0")

    records_by_kind: dict[str, list[JoinedRecord]] = {}
    source_stats: dict[str, SourceStats] = {}
    for kind in SPECS:
        records, stats = load_joined_records(
            kind,
            getattr(args, f"{kind}_observations"),
            getattr(args, f"{kind}_relationships"),
        )
        records_by_kind[kind] = records
        source_stats[kind] = stats

    report: dict[str, Any] = {
        "mode": "dry-run" if args.dry_run else "merge",
        "fqma_source": FQMA_SOURCE,
        "merge_only": True,
        "sources": {kind: asdict(stats) for kind, stats in source_stats.items()},
        "totals": {
            "observation_rows": sum(s.observation_rows for s in source_stats.values()),
            "relationship_rows": sum(s.relationship_rows for s in source_stats.values()),
            "joined_rows": sum(s.joined_rows for s in source_stats.values()),
            "expected_generic_relationships": sum(
                s.expected_generic_relationships for s in source_stats.values()
            ),
            "expected_direction_relationships": sum(
                s.expected_direction_relationships for s in source_stats.values()
            ),
        },
    }

    if not args.dry_run:
        _load_env_files()
        uri = _required_environment(URI_ENV)
        user = _required_environment(USER_ENV)
        password = _required_environment(PASSWORD_ENV)
        database = os.getenv(DATABASE_ENV, "neo4j").strip() or "neo4j"
        try:
            from neo4j import GraphDatabase
        except ImportError as exc:
            raise RuntimeError("未安装 neo4j Python 驱动") from exc

        driver = GraphDatabase.driver(uri, auth=(user, password))
        try:
            driver.verify_connectivity()
            mutations = mirror_to_neo4j(
                driver,
                records_by_kind,
                database=database,
                batch_size=args.batch_size,
            )
        finally:
            driver.close()
        report["neo4j_mutations"] = asdict(mutations)

    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"导入失败: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
