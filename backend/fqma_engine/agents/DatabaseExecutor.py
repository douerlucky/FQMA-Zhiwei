from neo4j import GraphDatabase, Query
import pymysql
import psycopg2
from psycopg2.extras import RealDictCursor
from time import monotonic


_MYSQL_TRANSIENT_DISCONNECT_CODES = frozenset({2006, 2013})
_MYSQL_FAST_RETRY_WINDOW_SECONDS = 5.0


class Neo4jQueryExecutor:
    def __init__(self, uri, user, password, database=None, timeout_seconds=90):
        # 创建数据库驱动；database 来自 dataset.json，因此不同数据源可各自接入 Neo4j 库。
        self.driver = GraphDatabase.driver(
            uri,
            auth=(user, password),
            connection_timeout=min(float(timeout_seconds), 15.0),
        )
        self.database = database
        self.timeout_seconds = float(timeout_seconds)

    def close(self):
        # 关闭驱动
        self.driver.close()

    def execute_query(self, converted_query):
        # 指定数据库名后不会意外落到 Neo4j 的默认库。
        with self.driver.session(database=self.database) as session:
            result = session.run(Query(converted_query, timeout=self.timeout_seconds))
            # 返回所有记录中所有字段拼成列表
            return [record.values() for record in result]


class MySQLQueryExecutor:
    def __init__(self, host, user, password, database, port=3306, timeout_seconds=90):
        self.timeout_seconds = max(1, int(timeout_seconds))
        self._connection_kwargs = dict(
            host=host,
            user=user,
            password=password,
            database=database,
            port=port,
            charset='utf8mb4',
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=min(self.timeout_seconds, 15),
            read_timeout=self.timeout_seconds,
            write_timeout=min(self.timeout_seconds, 30),
        )
        self.connection = self._connect_with_fast_retry()

    @staticmethod
    def _is_transient_disconnect(error):
        return (
            isinstance(error, pymysql.err.OperationalError)
            and bool(error.args)
            and error.args[0] in _MYSQL_TRANSIENT_DISCONNECT_CODES
        )

    @staticmethod
    def _is_read_only(sql_query):
        statement = sql_query.lstrip().upper()
        return statement.startswith(
            ("SELECT", "SHOW", "EXPLAIN", "DESCRIBE", "DESC")
        )

    def _connect_with_fast_retry(self):
        """Retry one quickly failed handshake, but never duplicate a long timeout."""
        started_at = monotonic()
        try:
            return pymysql.connect(**self._connection_kwargs)
        except Exception as error:
            elapsed = monotonic() - started_at
            if not (
                self._is_transient_disconnect(error)
                and elapsed <= _MYSQL_FAST_RETRY_WINDOW_SECONDS
            ):
                raise
            print("MySQL 连接瞬时中断，重新建立连接后重试一次")
            return pymysql.connect(**self._connection_kwargs)

    def _reconnect(self):
        if self.connection:
            try:
                self.connection.close()
            except Exception:
                pass
        self.connection = pymysql.connect(**self._connection_kwargs)

    def _execute_read_with_fast_retry(self, sql_query, operation):
        """Retry a read once only when the connection failed immediately.

        A 2013 raised near ``read_timeout`` usually means the server is still
        running an expensive query.  Replaying it would double server load, so
        only an early disconnect (typical of a brief VPN reset or stale socket)
        is eligible for the one-shot reconnect.
        """
        started_at = monotonic()
        try:
            return operation()
        except Exception as error:
            elapsed = monotonic() - started_at
            if not (
                self._is_read_only(sql_query)
                and self._is_transient_disconnect(error)
                and elapsed <= _MYSQL_FAST_RETRY_WINDOW_SECONDS
            ):
                raise
            print("MySQL 查询连接瞬时中断，重连后重试一次")
            self._reconnect()
            return operation()

    def close(self):
        if self.connection:
            self.connection.close()

    def execute_query(self, sql_query):
        def run():
            with self.connection.cursor() as cursor:
                cursor.execute(sql_query)
                results = cursor.fetchall()
                if not results:
                    return []
                if isinstance(results[0], dict):
                    return [list(record.values()) for record in results]
                return [list(record) for record in results]

        try:
            return self._execute_read_with_fast_retry(sql_query, run)
        except Exception as e:
            print(f"执行MySQL查询时出错: {e}")
            raise

    def execute_query_with_columns(self, sql_query):
        """
        执行查询并返回包含列名的结果

        返回:
            dict: {'columns': [列名列表], 'data': [数据列表]}
        """
        def run():
            with self.connection.cursor() as cursor:
                cursor.execute(sql_query)
                results = cursor.fetchall()
                if results:
                    if isinstance(results[0], dict):
                        columns = list(results[0].keys())
                        data = [list(record.values()) for record in results]
                    else:
                        columns = [desc[0] for desc in cursor.description]
                        data = [list(record) for record in results]
                    return {'columns': columns, 'data': data}
                return {'columns': [], 'data': []}

        try:
            return self._execute_read_with_fast_retry(sql_query, run)
        except Exception as e:
            print(f"执行MySQL查询时出错: {e}")
            raise


class PostgreQueryExecutor:
    def __init__(self, host, user, password, database, port=5432, timeout_seconds=90):
        # 创建数据库连接
        self.connection = psycopg2.connect(
            host=host,
            user=user,
            password=password,
            database=database,
            port=port,
            connect_timeout=min(int(timeout_seconds), 15),
            options=f"-c statement_timeout={int(float(timeout_seconds) * 1000)}",
        )

    def close(self):
        # 关闭数据库连接
        if self.connection:
            self.connection.close()

    def execute_query(self, sql_query):
        try:
            # A dict cursor collapses duplicate projection labels.  Federated
            # joins commonly select two different tables' ``ID`` columns;
            # preserve every positional value exactly as the generated SQL
            # projects it, even when their display labels are identical.
            with self.connection.cursor() as cursor:
                # 执行SQL查询
                cursor.execute(sql_query)
                # 获取所有结果
                results = cursor.fetchall()

                # 转换为列表格式，保持与其他执行器的输出一致
                if results:
                    return [list(record) for record in results]
                else:
                    return []

        except Exception as e:
            print(f"执行PostgreSQL查询时出错: {e}")
            raise

    def execute_query_with_columns(self, sql_query):
        """
        执行查询并返回包含列名的结果

        返回:
            dict: {'columns': [列名列表], 'data': [数据列表]}
        """
        try:
            with self.connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(sql_query)
                results = cursor.fetchall()

                if results:
                    columns = list(results[0].keys())
                    data = [list(record.values()) for record in results]

                    return {
                        'columns': columns,
                        'data': data
                    }
                else:
                    return {'columns': [], 'data': []}

        except Exception as e:
            print(f"执行PostgreSQL查询时出错: {e}")
            raise


if __name__ == "__main__":
    raise SystemExit("DatabaseExecutor 是库模块；请通过数据集配置和查询工作流调用。")
