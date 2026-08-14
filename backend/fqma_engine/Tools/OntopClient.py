"""Ontop HTTP 客户端。

FQMA 负责生成、修复与路由 SPARQL；关系数据库上的 SPARQL 改写和执行
交给 Ontop。这样自动生成的标准 R2RML 不再需要被项目中的正则解析器
“翻译成旧格式”。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class OntopClientError(RuntimeError):
    """Ontop 未启动、改写失败或查询失败时抛出的明确错误。"""


@dataclass(frozen=True)
class OntopSelectResult:
    """将 SPARQL JSON Results 转成 FQMA 聚合器可消费的二维表。"""

    columns: list[str]
    rows: list[list[Any]]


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
        payload = self._request_text(
            self.endpoint_url,
            sparql_query,
            accept="application/sparql-results+json, application/json;q=0.9",
        )
        try:
            data = json.loads(payload)
            columns = list(data.get("head", {}).get("vars", []))
            rows = [
                [binding.get(column, {}).get("value") for column in columns]
                for binding in data.get("results", {}).get("bindings", [])
            ]
            return OntopSelectResult(columns=columns, rows=rows)
        except (TypeError, ValueError, AttributeError) as exc:
            raise OntopClientError(f"Ontop 返回的不是标准 SPARQL JSON Results：{exc}") from exc

    def _request_text(self, url: str, sparql_query: str, *, accept: str) -> str:
        """以 SPARQL Protocol 的 form 参数提交查询，并统一转换网络错误。"""
        request = Request(
            url,
            data=urlencode({"query": sparql_query}).encode("utf-8"),
            headers={
                "Accept": accept,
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
