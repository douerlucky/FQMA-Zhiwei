"""面向 Web API 的 FQMA 引擎服务层。"""

from . import config
from .query_workflow import QueryWorkflow


class FqmaQueryService:
    """封装一次 FQMA 查询工作流，避免接口层直接依赖智能体细节。"""

    def __init__(self, *, use_ontology=None, use_repair=None):
        self.use_ontology = use_ontology
        self.use_repair = use_repair
        # 真正执行时再构建一次 workflow。旧实现在 __init__ 和 run
        # 各构建一次，会重复解析本体/映射，拖慢公网首问。
        self.workflow = None

    def run(self, question, thinking_callback=None):
        # 每次查询重建 workflow；保留本请求的不可变开关快照。
        self.workflow = QueryWorkflow(
            use_ontology=self.use_ontology,
            use_repair=self.use_repair,
        )
        result = self.workflow.run(question, thinking_callback=thinking_callback)
        if result.get("results"):
            queries = [step.get("generated_sparql", "") for step in result.get("subqueries", [])]
            result["result_columns"] = self.workflow.aggregator.extract_return_fields(queries, result["results"])
        return result

    @staticmethod
    def switch_dataset(dataset):
        if dataset not in config.DATASETS:
            raise ValueError(f"不支持的数据集：{dataset}")
        config.CURRENT_DATASET = dataset
        config.DATASET_CONFIG = config.DATASETS[dataset]
        # 数据源切换后，重新找到该数据源对应的 Ontop PostgreSQL Mapping。
        config.refresh_ontop_source()
        config.ontology_path = config.get_active_ontology_path()
        config.TTL_FILES = config._resolve_ttl_files(config.DATASET_CONFIG["ttl_files"])
        config.ENABLED_DATABASES = config.DATASET_CONFIG["enabled_databases"]
        # 管理端历史接口仍读取这几个默认连接；它们按“第一个同类引擎”动态刷新，
        # 不再假设每个数据源都有 neo4j/mysql_main/postgresql 等固定数据库键。
        config.Neo4j_config = config._first_connection("Neo4j")
        config.MySQL_config = config._first_connection("MySQL")
        config.Postgre_config = config._first_connection("PostgreSQL")
        config.Neo4j_user, config.Neo4j_pwd = config.Neo4j_config.get("user", ""), config.Neo4j_config.get("password", "")
        config.MySQL_user, config.MySQL_pwd = config.MySQL_config.get("user", ""), config.MySQL_config.get("password", "")
        config.Postgre_user, config.Postgre_pwd = config.Postgre_config.get("user", ""), config.Postgre_config.get("password", "")
        config.GutMDisorder_config = None
        return dataset
