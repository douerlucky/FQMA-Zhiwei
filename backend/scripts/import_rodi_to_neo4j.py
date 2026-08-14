#!/usr/bin/env python3
"""
RODI 数据导入 Neo4j 脚本
======================
从 PostgreSQL rodiConference 读取学术会议数据，导入到 Neo4j 图数据库。

生成的 Neo4j 图结构：
  节点：  Person, Paper, Conference, Committee
  关系：  AUTHORED (Person→Paper), SUBMITTED_AT (Paper→Conference),
         MEMBER_OF (Person→Committee)

使用方式：
  python import_rodi_to_neo4j.py [--clear]
"""

import argparse
import sys
from pathlib import Path

import psycopg2
from neo4j import GraphDatabase

# 该脚本是 RODI 的物化导入工具；连接信息仍完全由 dataset.json + .env 提供。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fqma_engine import config


def main():
    parser = argparse.ArgumentParser(description="RODI PG → Neo4j 导入")
    parser.add_argument("--clear", action="store_true", help="导入前清除已有 RODI 数据")
    parser.add_argument("--source", required=True, help="dataset.json 中的 PostgreSQL 数据源键")
    parser.add_argument("--graph-source", required=True, help="dataset.json 中的 Neo4j 数据源键")
    args = parser.parse_args()
    pg_config = config.get_database_connection(args.source)
    neo4j_config = config.get_database_connection(args.graph_source)
    if pg_config["engine"] != "PostgreSQL" or neo4j_config["engine"] != "Neo4j":
        raise SystemExit("--source 必须指向 PostgreSQL，--graph-source 必须指向 Neo4j")

    # ── 连接数据库 ───────────────────────────────────────────
    try:
        pg_conn = psycopg2.connect(
            host=pg_config["host"], port=pg_config["port"], user=pg_config["user"],
            password=pg_config["password"], dbname=pg_config["database"],
        )
        print(f"✓ 已连接 PostgreSQL 数据源: {args.source}")
    except Exception as e:
        print(f"✗ 无法连接 PostgreSQL: {e}")
        sys.exit(1)

    driver = GraphDatabase.driver(neo4j_config["uri"], auth=(neo4j_config["user"], neo4j_config["password"]))
    try:
        with driver.session() as session:
            session.run("RETURN 1")
        print(f"✓ 已连接 Neo4j 数据源: {args.graph_source}")
    except Exception as e:
        print(f"✗ 无法连接 Neo4j: {e}")
        pg_conn.close()
        sys.exit(1)

    counts = {}

    try:
        # ── 清理 ─────────────────────────────────────────────
        if args.clear:
            print("\n>>> 清理已有 RODI 数据...")
            for label in ["Person", "Paper", "Conference", "Committee"]:
                try:
                    with driver.session() as session:
                        r = session.run(f"MATCH (n:`{label}`) DETACH DELETE n")
                        deleted = r.consume().counters.nodes_deleted
                        if deleted:
                            print(f"    已清除 {deleted} 个 {label} 节点")
                except Exception as e:
                    print(f"    ⚠ {label}: {e}")

        # ── 索引 ─────────────────────────────────────────────
        print("\n>>> 创建索引...")
        with driver.session() as session:
            for label, prop in [("Person","ID"), ("Paper","ID"),
                                 ("Conference","ID"), ("Committee","ID")]:
                session.run(f"CREATE INDEX IF NOT EXISTS FOR (n:{label}) ON (n.{prop})")
        print("    ✓ 索引已就绪")

        # ── 检测 Person 表结构 ──────────────────────────────
        with pg_conn.cursor() as cur:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", ("Person",))
            cols = {r[0] for r in cur.fetchall()}
            print(f"\n    Person 列: {cols}")

            fn_col = "has_the_first_name" if "has_the_first_name" in cols else "first_name"
            ln_col = "has_the_last_name" if "has_the_last_name" in cols else "last_name"

        # ── Person 节点 ──────────────────────────────────────
        print("\n>>> 导入 Person 节点...")
        with pg_conn.cursor() as cur:
            col_names = ["ID", fn_col, ln_col]
            if "is_Reviewer" in cols:
                col_names.append("is_Reviewer")
            if "is_Committee_member" in cols:
                col_names.append("is_Committee_member")
            if "is_Conference_contributor" in cols:
                col_names.append("is_Conference_contributor")
            quoted = [f'"{c}"' for c in col_names]
            cur.execute(f"SELECT {', '.join(quoted)} FROM \"Person\"")
            rows = cur.fetchall()

        batch_size = 1000
        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = []
                for row in batch:
                    p = {
                        "id": row[0],
                        "first_name": row[1] or "",
                        "last_name": row[2] or "",
                    }
                    idx = 3
                    p["is_reviewer"] = bool(row[idx]) if idx < len(row) and "is_Reviewer" in cols else False
                    if "is_Reviewer" in cols:
                        idx += 1
                    p["is_committee_member"] = bool(row[idx]) if idx < len(row) and "is_Committee_member" in cols else False
                    if "is_Committee_member" in cols:
                        idx += 1
                    p["is_contributor"] = bool(row[idx]) if idx < len(row) and "is_Conference_contributor" in cols else False
                    params.append(p)
                session.run("""
                    UNWIND $params AS p
                    CREATE (n:Person {
                        ID: p.id, first_name: p.first_name, last_name: p.last_name,
                        is_Reviewer: p.is_reviewer, is_Committee_member: p.is_committee_member,
                        is_Conference_contributor: p.is_contributor
                    })
                """, params=params)
        counts["Person"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 个 Person 节点")

        # ── Paper 节点 ───────────────────────────────────────
        print(">>> 导入 Paper 节点...")
        with pg_conn.cursor() as cur:
            cur.execute('SELECT "ID", "has_a_paper_title", "is_submitted_at" FROM "Paper"')
            rows = cur.fetchall()

        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = [{"id": r[0], "title": r[1] or "", "submitted_at": r[2]} for r in batch]
                session.run("""
                    UNWIND $params AS p
                    CREATE (n:Paper {ID: p.id, title: p.title, submitted_at: p.submitted_at})
                """, params=params)
        counts["Paper"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 个 Paper 节点")

        # ── Conference 节点 ──────────────────────────────────
        print(">>> 导入 Conference 节点...")
        with pg_conn.cursor() as cur:
            cur.execute('SELECT "ID", "has_a_name", "has_a_location" FROM "Conference_volume"')
            rows = cur.fetchall()

        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = [{"id": r[0], "name": r[1] or "", "location": r[2] or ""} for r in batch]
                session.run("""
                    UNWIND $params AS c
                    CREATE (n:Conference {ID: c.id, name: c.name, location: c.location})
                """, params=params)
        counts["Conference"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 个 Conference 节点")

        # ── Committee 节点 ───────────────────────────────────
        print(">>> 导入 Committee 节点...")
        with pg_conn.cursor() as cur:
            cur.execute('SELECT "ID", "has_a_name", "TYPE" FROM "Committee"')
            rows = cur.fetchall()

        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = [{"id": r[0], "name": r[1] or "", "type": r[2] or ""} for r in batch]
                session.run("""
                    UNWIND $params AS c
                    CREATE (n:Committee {ID: c.id, name: c.name, TYPE: c.type})
                """, params=params)
        counts["Committee"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 个 Committee 节点")

        # ── AUTHORED 关系 (Person → Paper) ──────────────────
        print(">>> 导入 AUTHORED 关系...")
        with pg_conn.cursor() as cur:
            cur.execute("""
                SELECT c."Person", c."Conference_document"
                FROM "contributes" c
                JOIN "Paper" p ON c."Conference_document" = p."ID"
            """)
            rows = cur.fetchall()

        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = [{"pid": r[0], "paid": r[1]} for r in batch]
                session.run("""
                    UNWIND $params AS r
                    MATCH (p:Person {ID: r.pid})
                    MATCH (pa:Paper {ID: r.paid})
                    CREATE (p)-[:AUTHORED]->(pa)
                """, params=params)
        counts["AUTHORED"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 条 AUTHORED 关系")

        # ── SUBMITTED_AT 关系 (Paper → Conference) ──────────
        print(">>> 导入 SUBMITTED_AT 关系...")
        with pg_conn.cursor() as cur:
            cur.execute('SELECT "ID", "is_submitted_at" FROM "Paper" WHERE "is_submitted_at" IS NOT NULL')
            rows = cur.fetchall()

        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = [{"paid": r[0], "cid": r[1]} for r in batch]
                session.run("""
                    UNWIND $params AS r
                    MATCH (pa:Paper {ID: r.paid})
                    MATCH (c:Conference {ID: r.cid})
                    CREATE (pa)-[:SUBMITTED_AT]->(c)
                """, params=params)
        counts["SUBMITTED_AT"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 条 SUBMITTED_AT 关系")

        # ── MEMBER_OF 关系 (Person → Committee) ─────────────
        print(">>> 导入 MEMBER_OF 关系...")
        with pg_conn.cursor() as cur:
            cur.execute("""
                SELECT hm."Committee_member", hm."Committee"
                FROM "has_members" hm
                JOIN "Person" p ON hm."Committee_member" = p."ID"
                JOIN "Committee" c ON hm."Committee" = c."ID"
            """)
            rows = cur.fetchall()

        with driver.session() as session:
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                params = [{"pid": r[0], "cid": r[1]} for r in batch]
                session.run("""
                    UNWIND $params AS r
                    MATCH (p:Person {ID: r.pid})
                    MATCH (c:Committee {ID: r.cid})
                    CREATE (p)-[:MEMBER_OF]->(c)
                """, params=params)
        counts["MEMBER_OF"] = len(rows)
        print(f"    ✓ 导入了 {len(rows)} 条 MEMBER_OF 关系")

        # ── 汇总 ─────────────────────────────────────────────
        print("\n" + "=" * 60)
        print("  ✅ 导入完成！统计：")
        total = 0
        for name, cnt in counts.items():
            print(f"    {name:20s}: {cnt}")
            total += cnt
        print(f"    {'─' * 20}")
        print(f"    {'总计':20s}: {total}")
        print("=" * 60)

    finally:
        driver.close()
        pg_conn.close()
        print("\n连接已关闭。")


if __name__ == "__main__":
    main()
