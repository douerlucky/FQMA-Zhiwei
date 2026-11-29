"""Ontop HTTP 客户端。

FQMA 负责生成、修复与路由 SPARQL；关系数据库上的 SPARQL 改写和执行
交给 Ontop。这样自动生成的标准 R2RML 不再需要被项目中的正则解析器
“翻译成旧格式”。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


from rdflib import BNode, Literal, URIRef


class RDFBindingValue(str):
    """Keep term identity for a federated VALUES clause while displaying its lexical value."""

    @classmethod
    def from_binding(cls, binding):
        if not binding:
            return None
        value = binding["value"]
        kind = binding.get("type")
        if kind == "bnode":
            # Blank nodes are local to a single SPARQL response, so they
            # cannot be transmitted as cross-endpoint identity values.
            term = BNode(value)
        elif kind == "uri":
            term = URIRef(value)
        elif binding.get("datatype") or binding.get("xml:lang"):
            datatype = binding.get("datatype")
            term = Literal(value, datatype=URIRef(datatype) if datatype else None,
                           lang=binding.get("xml:lang"), normalize=False)
        else:
            return value
        result = cls(value)
        result.rdf_term = term
        return result


class OntopClientError(RuntimeError):
    """Ontop 未启动、改写失败或查询失败时抛出的明确错误。"""


@dataclass(frozen=True)
class OntopSelectResult:
    """将 SPARQL JSON Results 转成 FQMA 聚合器可消费的二维表。"""

    columns: list[str]
    rows: list[list[Any]]
    native_sql: str | None = None


@contextmanager
def _trace_directory(endpoint):
    spool = os.environ.get("FQMA_ONTOP_TRACE_DIR")
    directory = None
    if spool and urlsplit(endpoint).hostname in {"localhost", "127.0.0.1", "::1"}:
        candidate = Path(spool) / uuid4().hex
        try:
            candidate.mkdir(mode=0o700)
            directory = candidate
        except OSError:
            pass
    try:
        yield directory
    finally:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)


def _native_select(plan):
    # Ontop prints the native leaf followed by its complete SQL. A branching
    # IQ or multiple leaves cannot be represented by a single SQL statement.
    if not isinstance(plan, str):
        return None
    nodes = list(re.finditer(r"(?m)^[ \t]*NATIVE[ \t]+\[[^\]\r\n]*\][ \t]*\r?\n", plan))
    if len(nodes) != 1:
        return None
    node = nodes[0]
    parents = plan[:node.start()].strip().splitlines()
    if not parents or not parents[0].lstrip().startswith("ans1("):
        return None
    if any(not re.match(r"(CONSTRUCT|DISTINCT|SLICE|ORDER_BY|FILTER|AGGREGATION)\b", line.strip())
           for line in parents[1:]):
        return None
    sql = plan[node.end():].strip()
    return sql if re.match(r"^\(*\s*(SELECT|WITH)\b", sql, re.I) else None


def _completed_sql(directory, row_count):
    if directory is None:
        return None
    # The endpoint may flush the HTTP response just before its completion event.
    event = directory / "complete.json"
    for attempt in range(11):
        try:
            record = json.loads(event.read_text(encoding="utf8"))
            payload = record["payload"]
            if (record["message"] == "query:all" and payload["resultCount"] == row_count
                    and payload["httpHeaders"]["x-zhiwei-query-id"] == directory.name):
                return _native_select(payload.get("reformulatedQuery"))
            return None
        except FileNotFoundError:
            if attempt < 10:
                time.sleep(0.01)
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return None


class OntopClient:
    """调用本机 Ontop SPARQL Endpoint 与 SQL 改写接口。"""

    def __init__(self, endpoint_url: str, timeout_seconds: float = 90.0):
        self.endpoint_url = endpoint_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    @property
    def reformulate_url(self) -> str:
        """Ontop 开发模式提供的“SPARQL → SQL”展示接口。"""
        if self.endpoint_url.endswith("/sparql"):
            return f"{self.endpoint_url[:-len('/sparql')]}/ontop/reformulate"
        return f"{self.endpoint_url}/ontop/reformulate"

    def reformulate(self, sparql_query: str) -> str:
        """返回 Ontop 实际准备执行的 PostgreSQL SQL，供 FQMA 前端展示。"""
        return self._request_text(
            self.reformulate_url,
            sparql_query,
            accept="text/plain, text/sql, */*;q=0.8",
        )

    def execute_select(self, sparql_query: str) -> OntopSelectResult:
        """把 SPARQL 发给 Ontop；Ontop 自己改写并查询 PostgreSQL。"""
        with _trace_directory(self.endpoint_url) as directory:
            headers = {"request_id": directory.name} if directory is not None else {}
            payload = self._request_text(
                self.endpoint_url,
                sparql_query,
                accept="application/sparql-results+json, application/json;q=0.9",
                **headers,
            )
            try:
                data = json.loads(payload)
                columns = list(data.get("head", {}).get("vars", []))
                rows = [
                    [RDFBindingValue.from_binding(binding.get(column)) for column in columns]
                    for binding in data.get("results", {}).get("bindings", [])
                ]
                return OntopSelectResult(columns=columns, rows=rows, native_sql=_completed_sql(directory, len(rows)))
            except (TypeError, ValueError, AttributeError) as exc:
                raise OntopClientError(f"Ontop 返回的不是标准 SPARQL JSON Results：{exc}") from exc

    def _request_text(self, url: str, sparql_query: str, *, accept: str, request_id: str | None = None) -> str:
        """以 SPARQL Protocol 的 form 参数提交查询，并统一转换网络错误。"""
        request = Request(
            url,
            data=urlencode({"query": sparql_query}).encode("utf-8"),
            headers={
                "Accept": accept,
                **({"X-Zhiwei-Query-Id": request_id} if request_id else {}),
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                return response.read().decode("utf-8")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise OntopClientError(f"Ontop 请求失败（HTTP {exc.code}）：{detail}") from exc
        except TimeoutError as exc:
            raise OntopClientError(
                f"Ontop request timed out ({self.endpoint_url}): {exc}"
            ) from exc
        except URLError as exc:
            raise OntopClientError(
                f"无法连接 Ontop Endpoint（{self.endpoint_url}）：{exc.reason}。"
                "请确认该数据源的 Ontop 服务已启动并在 dataset.json 中配置端点。"
            ) from exc
        except OSError as exc:
            # A peer that accepts TCP and then immediately closes the socket
            # (for example, a crashed/restarting Ontop process) is surfaced by
            # urllib as ConnectionResetError rather than URLError.  Normalize
            # every transport-level OS error so callers can reliably activate
            # the configured native R2RML fallback.
            raise OntopClientError(
                f"无法连接 Ontop Endpoint（{self.endpoint_url}）：{exc}。"
                "请确认该数据源的 Ontop 服务已启动并在 dataset.json 中配置端点。"
            ) from exc
