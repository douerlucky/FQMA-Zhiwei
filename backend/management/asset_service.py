"""本体、数据源及映射文件的管理业务。"""

import csv
import io
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path

import psycopg2
import pymysql
from neo4j import GraphDatabase
from psycopg2.extras import RealDictCursor
from pymysql.cursors import DictCursor
from rdflib import Graph, Namespace, RDF
from werkzeug.utils import secure_filename

from fqma_engine import config

# 数据资产根目录与查询引擎共用：backend/data/<数据源>/...
DATA_ROOT = config.DATA_ROOT
ALLOWED_ONTOLOGY_SUFFIXES = {".ttl", ".owl", ".rdf", ".xml"}
ALLOWED_MAPPING_SUFFIXES = {".ttl"}
DATASET_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
SOURCE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ALLOWED_DATABASE_ENGINES = {"Neo4j", "MySQL", "PostgreSQL"}
IMPORT_TARGET_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_IMPORT_ROWS = 100_000
RR = Namespace("http://www.w3.org/ns/r2rml#")
RELATIONAL_MAPPING_ENGINES = {"MySQL", "PostgreSQL"}


def ontology_format(name): return "turtle" if Path(name).suffix.lower() == ".ttl" else "xml"
def validate_ontology_content(content, filename):
    # 用 RDFLib 解析文本；解析成功即代表本体文件语法基本正确，返回三元组数量。
    graph = Graph(); graph.parse(data=content, format=ontology_format(filename)); return len(graph)
def validate_mapping_content(content):
    """校验关系数据库 Mapping 的 Turtle 语法和基本 R2RML 结构。"""
    graph = Graph()
    graph.parse(data=content, format="turtle")

    # 很多历史 Mapping 省略了 ``a rr:TriplesMap``，但只要拥有
    # rr:logicalTable 仍然是一个可识别的 TriplesMap，所以两种写法都兼容。
    triples_maps = set(graph.subjects(RDF.type, RR.TriplesMap)) | set(graph.subjects(RR.logicalTable, None))
    for triples_map in triples_maps:
        logical_tables = list(graph.objects(triples_map, RR.logicalTable))
        if not logical_tables:
            raise ValueError("每个 rr:TriplesMap 必须声明 rr:logicalTable")
        has_query_source = any(
            any(graph.objects(table, predicate))
            for table in logical_tables
            for predicate in (RR.tableName, RR.sqlQuery)
        )
        if not has_query_source:
            raise ValueError("rr:logicalTable 必须包含 rr:tableName 或 rr:sqlQuery")
    return len(graph)


def _mysql_metadata_connection(connection_info, *, database=None):
    """Open a bounded MySQL connection for administrator metadata reads."""
    return pymysql.connect(
        host=connection_info.get("host", "127.0.0.1"),
        port=int(connection_info.get("port", 3306)),
        user=connection_info.get("user", ""),
        password=connection_info.get("password", ""),
        database=database,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
        connect_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
        read_timeout=config.ADMIN_DB_METADATA_TIMEOUT_SECONDS,
        write_timeout=config.ADMIN_DB_METADATA_TIMEOUT_SECONDS,
    )


def _postgres_metadata_connection(connection_info, *, database=None):
    """Open a bounded PostgreSQL connection for administrator metadata reads."""
    return psycopg2.connect(
        host=connection_info.get("host", "127.0.0.1"),
        port=int(connection_info.get("port", 5432)),
        user=connection_info.get("user", ""),
        password=connection_info.get("password", ""),
        database=database or connection_info.get("database", "postgres"),
        connect_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
        options=(
            "-c statement_timeout="
            f"{config.ADMIN_DB_METADATA_TIMEOUT_SECONDS * 1000}"
        ),
    )


def _admin_connection_hint(record, exc):
    """Explain common network failures without exposing connection secrets."""
    message = str(exc)
    if record.get("engine") == "MySQL" and any(
        marker in message for marker in ("(1049", "Unknown database")
    ):
        return (
            f"MySQL 服务可连通，但物理数据库 {record.get('database', '')} 尚未创建或导入。"
            "这不是 VPN 或账号密码故障；请先执行该数据集的数据库初始化/同步脚本，"
            "或在‘编辑接入’中选择服务器上确实存在的数据库。"
        )
    if record.get("engine") == "MySQL" and any(
        marker in message for marker in ("(2013", "Lost connection")
    ):
        return (
            "MySQL 在读取数据库元数据时中断了连接。请确认 VPN 仍在线，然后重启本地 9098 后端并刷新页面；"
            "新版管理页会改用一次 information_schema 元数据查询，不再逐表执行 COUNT(*)。"
        )
    if record.get("engine") == "MySQL" and any(
        marker in message for marker in ("(2003", "Can't connect")
    ):
        return (
            "本机后端尚未连通服务器 MySQL。请确认 VPN、数据源配置的服务器地址和 3306 端口；"
            "页面地址为 localhost:9097 时，实际连接由本机 9098 后端发起。"
        )
    if record.get("engine") == "PostgreSQL" and any(
        marker in message for marker in ("timeout", "could not connect", "connection")
    ):
        return (
            "本机后端未能稳定访问服务器 PostgreSQL。请确认 VPN、数据源配置的服务器地址和 5432 端口，"
            "然后重启本地 9098 后端后重试。"
        )
    return "请检查该数据源自己的主机、端口、账号以及网络可达性；凭据不会在页面中显示。"


def normalize_asset_name(name):
    """校验用户输入的本体/Mapping 展示名称，防止名称变成非法文件路径。"""
    value = str(name or "").strip()
    if not value:
        raise ValueError("名称不能为空")
    if any(char in value for char in ("/", "\\", "\0")) or value in {".", ".."}:
        raise ValueError("名称不能包含路径分隔符")
    return value


def asset_filename(name, suffix):
    """展示名称转文件名；若用户已经写了正确扩展名，则不重复追加。"""
    value = normalize_asset_name(name)
    return value if value.lower().endswith(suffix) else f"{value}{suffix}"


def dataset_record(dataset_id):
    """按数据源 ID 读取 dataset.json 已加载的配置。"""
    return config.DATASETS.get(str(dataset_id).upper())


def normalize_dataset_id(dataset_id):
    """校验管理员输入的数据源 ID，并统一转换成大写目录名。"""
    value = str(dataset_id or "").strip()
    if not DATASET_ID_PATTERN.fullmatch(value):
        raise ValueError("数据源 ID 仅支持字母开头的字母、数字、下划线和短横线，长度不超过 32")
    return value.upper()


def dataset_manifest_path(dataset_id):
    """返回 backend/data/<数据源>/dataset.json 的安全路径。"""
    return DATA_ROOT / normalize_dataset_id(dataset_id) / "dataset.json"


def read_dataset_manifest(dataset_id):
    path = dataset_manifest_path(dataset_id)
    if not path.is_file():
        raise ValueError("数据源不存在")
    return path, json.loads(path.read_text(encoding="utf-8"))


def write_dataset_manifest(path, manifest):
    """用临时文件替换配置，避免写到一半时留下损坏的 dataset.json。"""
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    config.reload_datasets()


def serialize_dataset(dataset):
    """将内部数据源配置转换为前端侧边栏需要的摘要信息。"""
    return {
        "id": dataset["id"],
        "name": dataset["name"],
        "description": dataset["description"],
        "database_count": len(dataset["databases"]),
        "ontology_filename": Path(dataset["ontology_file"]).name,
    }


def list_datasets():
    """返回每个数据源文件夹的摘要；用于数据源管理左侧栏。"""
    return [serialize_dataset(dataset) for dataset in config.DATASETS.values()]


def create_dataset(dataset_id, name, description=""):
    """创建一个新的本地数据源目录和可继续编辑的空白配置。"""
    dataset_id = normalize_dataset_id(dataset_id)
    directory = DATA_ROOT / dataset_id
    if directory.exists():
        raise ValueError("同名数据源已存在")

    # 新数据源先带一个合法但空的 RDF/XML 主本体，后续可在本体管理页继续编辑。
    ontology_dir = directory / "ontology"
    (directory / "mapping" / "custom").mkdir(parents=True, exist_ok=False)
    ontology_dir.mkdir(parents=True, exist_ok=True)
    ontology_path = ontology_dir / "ontology.owl"
    ontology_path.write_text(
        "<?xml version=\"1.0\"?>\n"
        "<rdf:RDF xmlns=\"urn:fqma:ontology:\"\n"
        "  xmlns:owl=\"http://www.w3.org/2002/07/owl#\"\n"
        "  xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">\n"
        f"  <owl:Ontology rdf:about=\"urn:fqma:dataset:{dataset_id}\"/>\n"
        "</rdf:RDF>\n",
        encoding="utf-8",
    )
    manifest = {
        "id": dataset_id,
        "name": str(name or dataset_id).strip() or dataset_id,
        "description": str(description or "").strip(),
        "ontology": {
            "path": "ontology/ontology.owl",
            "name": f"{dataset_id} 主本体",
            "description": "管理员新建的数据源主本体",
        },
        "databases": {},
    }
    path = directory / "dataset.json"
    write_dataset_manifest(path, manifest)
    return serialize_dataset(config.DATASETS[dataset_id])


def update_dataset(dataset_id, name, description):
    """修改数据源展示名称和说明，不改动其数据库或文件资产。"""
    path, manifest = read_dataset_manifest(dataset_id)
    manifest["name"] = str(name or manifest["id"]).strip() or manifest["id"]
    manifest["description"] = str(description or "").strip()
    write_dataset_manifest(path, manifest)
    return serialize_dataset(config.DATASETS[manifest["id"].upper()])


def delete_dataset(dataset_id):
    """删除本地数据源目录；绝不会执行 DROP DATABASE 删除远程真实数据库。"""
    dataset = dataset_record(dataset_id)
    if not dataset:
        raise ValueError("数据源不存在")
    if dataset["id"] == config.CURRENT_DATASET:
        raise ValueError("当前正在使用的数据源不能删除，请先切换到其他数据源")
    directory = Path(dataset["root_path"]).resolve()
    if directory.parent != DATA_ROOT.resolve():
        raise ValueError("数据源目录不合法，拒绝删除")
    shutil.rmtree(directory)
    config.reload_datasets()


def list_dataset_databases(dataset_id):
    dataset = dataset_record(dataset_id)
    if not dataset:
        raise ValueError("数据源不存在")
    return [item for item in list_data_sources() if item["dataset"] == dataset["id"]]


def list_server_databases(engine):
    """连接已配置的数据库服务器，返回管理员可选择的真实数据库名称。

    这里仅读取服务器元数据：不会新建、修改或删除任何真实数据库。
    """
    if engine not in ALLOWED_DATABASE_ENGINES:
        raise ValueError("数据库类型仅支持 Neo4j、MySQL 或 PostgreSQL")

    try:
        if engine == "MySQL":
            # 不指定 database 即可连接 MySQL 服务端，再通过 SHOW DATABASES 读取所有库名。
            connection = _mysql_metadata_connection(config.MySQL_config)
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SHOW DATABASES")
                    names = [row["Database"] for row in cursor.fetchall()]
            finally:
                connection.close()
        elif engine == "PostgreSQL":
            # PostgreSQL 的系统目录 pg_database 保存服务器上的全部数据库名称。
            connection = _postgres_metadata_connection(
                config.Postgre_config,
                database="postgres",
            )
            try:
                with connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute(
                        "SELECT datname FROM pg_database "
                        "WHERE datistemplate = false ORDER BY datname"
                    )
                    names = [row["datname"] for row in cursor.fetchall()]
            finally:
                connection.close()
        else:
            # Neo4j 的数据库元数据在 system 数据库中；SHOW DATABASES 只读返回可选名称。
            driver = GraphDatabase.driver(
                config.Neo4j_config["uri"],
                auth=(config.Neo4j_user, config.Neo4j_pwd),
                connection_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
                connection_acquisition_timeout=config.ADMIN_DB_METADATA_TIMEOUT_SECONDS,
            )
            try:
                with driver.session(database="system") as session:
                    names = [row["name"] for row in session.run("SHOW DATABASES YIELD name RETURN name ORDER BY name")]
            finally:
                driver.close()
    except Exception as exc:
        logging.warning("读取 %s 数据库列表失败: %s", engine, exc)
        raise ValueError(f"无法连接 {engine} 服务读取数据库列表：{exc}") from exc

    # 排序和去重后再返回给前端 select；空字符串不会成为可选项。
    return sorted({str(name) for name in names if name})


def create_database(dataset_id, source_key, engine, database, display_name=""):
    """向 dataset.json 新增一个数据库接入配置，不会创建真实数据库。"""
    source_key = str(source_key or "").strip().lower()
    if not SOURCE_KEY_PATTERN.fullmatch(source_key):
        raise ValueError("数据库键仅支持小写字母开头的小写字母、数字和下划线")
    if engine not in ALLOWED_DATABASE_ENGINES:
        raise ValueError("数据库类型仅支持 Neo4j、MySQL 或 PostgreSQL")
    if not str(database or "").strip():
        raise ValueError("请输入数据库名称")

    path, manifest = read_dataset_manifest(dataset_id)
    if source_key in manifest["databases"]:
        raise ValueError("该数据源中已存在相同数据库键")
    manifest["databases"][source_key] = {
        "engine": engine,
        "database": str(database).strip(),
        # 数据库类型已由 engine 单独保存；展示名称只写业务名，例如 GutMGene。
        "display_name": str(display_name or database).strip(),
        "mappings": [],
    }
    write_dataset_manifest(path, manifest)
    return data_source_record(f"{normalize_dataset_id(dataset_id).lower()}__{source_key}")


def update_database(dataset_id, source_key, engine, database, display_name):
    """修改数据库接入信息；仅更新 FQMA 配置，不会修改真实数据库。"""
    path, manifest = read_dataset_manifest(dataset_id)
    current = manifest["databases"].get(source_key)
    if not current:
        raise ValueError("数据库接入不存在")
    if engine not in ALLOWED_DATABASE_ENGINES:
        raise ValueError("数据库类型仅支持 Neo4j、MySQL 或 PostgreSQL")
    if not str(database or "").strip():
        raise ValueError("请输入数据库名称")
    current.update({
        "engine": engine,
        "database": str(database).strip(),
        "display_name": str(display_name or database).strip(),
    })
    write_dataset_manifest(path, manifest)
    return data_source_record(f"{normalize_dataset_id(dataset_id).lower()}__{source_key}")


def delete_database(dataset_id, source_key):
    """从 dataset.json 移除数据库接入；保留本地 Mapping 文件供后续重新挂载。"""
    path, manifest = read_dataset_manifest(dataset_id)
    if source_key not in manifest["databases"]:
        raise ValueError("数据库接入不存在")
    del manifest["databases"][source_key]
    write_dataset_manifest(path, manifest)


def custom_ontology_dir(dataset):
    """每个数据源的管理员自定义本体目录。"""
    return Path(dataset["root_path"]) / "ontology" / "custom"


def custom_mapping_dir(dataset, source_key):
    """每个数据源、每个数据库的管理员自定义 Mapping 目录。"""
    return Path(dataset["root_path"]) / "mapping" / "custom" / source_key


def ontology_record(ontology_id):
    """把本体 ID 解析为前端可管理的一条本体记录。"""
    parts = ontology_id.split("__", 2)
    dataset = dataset_record(parts[0])
    if not dataset:
        return None

    # 主本体：每个数据源的 ontology/ontology.owl，是 FQMA 查询引擎使用的系统资产。
    if len(parts) == 2 and parts[1] == "main":
        ontology = dataset.get("base_ontology", dataset["ontology"])
        return {
            "id": ontology_id,
            "dataset_id": dataset["id"],
            "dataset_name": dataset["name"],
            "name": ontology.get("name", Path(ontology["path"]).stem),
            "description": ontology.get("description", "系统本体"),
            "path": Path(ontology["path"]),
            "kind": "built_in",
            "active": dataset.get("active_ontology") is None,
        }

    # 自定义本体：仅允许从该数据源的 ontology/custom 目录读取。
    if len(parts) == 3 and parts[1] == "custom":
        filename = parts[2]
        if not filename or Path(filename).name != filename:
            return None
        path = custom_ontology_dir(dataset) / filename
        if filename and path.is_file() and path.suffix.lower() in ALLOWED_ONTOLOGY_SUFFIXES:
            return {
                "id": ontology_id,
                "dataset_id": dataset["id"],
                "dataset_name": dataset["name"],
                "name": path.stem,
                "description": "管理员导入的自定义本体",
                "path": path,
                "kind": "custom",
                "active": (
                    dataset.get("active_ontology") is not None
                    and Path(dataset["ontology"]["path"]).resolve() == path.resolve()
                ),
            }
    return None


def serialize_ontology(record):
    # Path 对象不能直接 JSON 返回；这里转换为前端可使用的普通字典。
    stat = record["path"].stat()
    return {
        "id": record["id"],
        "dataset_id": record["dataset_id"],
        "dataset_name": record["dataset_name"],
        "name": record["name"],
        "description": record["description"],
        "kind": record["kind"],
        "active": bool(record.get("active")),
        "filename": record["path"].name,
        "size": stat.st_size,
        "updated_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
    }


def list_ontologies():
    """按“数据源 → 主本体 / 自定义本体”收集所有可管理本体。"""
    result = []
    for dataset in config.DATASETS.values():
        # 每个数据源至少有一个主本体。
        result.append(ontology_record(f"{dataset['id'].lower()}__main"))

        # 管理员额外导入的本体归属于该数据源的 custom 目录。
        directory = custom_ontology_dir(dataset)
        if directory.is_dir():
            for path in sorted(directory.iterdir()):
                if path.is_file() and path.suffix.lower() in ALLOWED_ONTOLOGY_SUFFIXES:
                    result.append(ontology_record(f"{dataset['id'].lower()}__custom__{path.name}"))
    return [item for item in result if item and item["path"].is_file()]


def create_ontology(dataset_id, name):
    """在指定数据源下创建一个可编辑的空白 RDF/XML 自定义本体。"""
    dataset = dataset_record(dataset_id)
    if not dataset:
        raise ValueError("数据源不存在")
    filename = asset_filename(name, ".owl")
    directory = custom_ontology_dir(dataset)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    if path.exists():
        raise ValueError("该数据源中已存在同名本体")
    path.write_text(
        "<?xml version=\"1.0\"?>\n"
        f"<rdf:RDF xmlns=\"urn:fqma:{dataset['id'].lower()}:\"\n"
        "  xmlns:owl=\"http://www.w3.org/2002/07/owl#\"\n"
        "  xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">\n"
        f"  <owl:Ontology rdf:about=\"urn:fqma:ontology:{Path(filename).stem}\"/>\n"
        "</rdf:RDF>\n",
        encoding="utf-8",
    )
    return ontology_record(f"{dataset['id'].lower()}__custom__{filename}")


def set_ontology_active(ontology_id, active):
    """Select one ontology as the dataset runtime ontology.

    The built-in ontology remains the immutable baseline.  Removing the
    optional ``active_ontology`` override therefore performs a safe rollback
    without deleting either file.
    """

    record = ontology_record(ontology_id)
    if not record or not record["path"].is_file():
        raise ValueError("本体不存在")
    if not isinstance(active, bool):
        raise ValueError("active 必须是布尔值")
    if record["kind"] == "built_in" and not active:
        raise ValueError("每个数据源必须保留一个活动本体；启用其他本体会自动切换")

    # Enabling affects every subsequent planning/repair request, so parse the
    # saved file again immediately before publishing the runtime pointer.
    if active:
        validate_ontology_content(
            record["path"].read_text(encoding="utf-8"),
            record["path"].name,
        )

    manifest_path, manifest = read_dataset_manifest(record["dataset_id"])
    relative_path = str(record["path"].relative_to(manifest_path.parent))
    current = manifest.get("active_ontology")
    current_path = current.get("path") if isinstance(current, dict) else None
    if active and record["kind"] == "custom":
        manifest["active_ontology"] = {
            "path": relative_path,
            "name": record["name"],
            "description": record["description"],
            "kind": "custom",
        }
    elif record["kind"] == "built_in" or current_path == relative_path:
        manifest.pop("active_ontology", None)
    write_dataset_manifest(manifest_path, manifest)

    refreshed = ontology_record(ontology_id)
    if not refreshed:
        raise ValueError("本体状态已更新，但重新加载失败")
    return refreshed


def set_custom_ontology_active(ontology_id, active):
    """保留旧调用方的兼容入口。"""
    return set_ontology_active(ontology_id, active)


def update_ontology_metadata(ontology_id, name, target_dataset_id=None):
    """修改本体名称；自定义本体还可同时重新分配所属数据源。"""
    record = ontology_record(ontology_id)
    if not record or not record["path"].is_file():
        raise ValueError("本体不存在")
    display_name = normalize_asset_name(name)

    if record["kind"] == "built_in":
        if target_dataset_id and str(target_dataset_id).upper() != record["dataset_id"]:
            raise ValueError("系统主本体不能分配到其他数据源")
        path, manifest = read_dataset_manifest(record["dataset_id"])
        manifest["ontology"]["name"] = display_name
        write_dataset_manifest(path, manifest)
        return ontology_record(ontology_id)

    target_dataset = dataset_record(target_dataset_id or record["dataset_id"])
    if not target_dataset:
        raise ValueError("目标数据源不存在")
    if record.get("active") and target_dataset["id"] != record["dataset_id"]:
        raise ValueError("当前本体正在生效，请先停用再移动到其他数据源")
    suffix = record["path"].suffix.lower()
    filename = asset_filename(display_name, suffix)
    target_dir = custom_ontology_dir(target_dataset)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / filename
    if target_path != record["path"] and target_path.exists():
        raise ValueError("目标数据源中已存在同名本体")

    old_id = record["id"]
    record["path"].replace(target_path)
    new_id = f"{target_dataset['id'].lower()}__custom__{filename}"
    if record.get("active"):
        manifest_path, manifest = read_dataset_manifest(record["dataset_id"])
        active_entry = manifest.get("active_ontology", {})
        active_entry["path"] = str(target_path.relative_to(manifest_path.parent))
        active_entry["name"] = display_name
        manifest["active_ontology"] = active_entry
        write_dataset_manifest(manifest_path, manifest)
    update_mapping_ontology_references(old_id, new_id)
    return ontology_record(new_id)


def assign_ontology_to_dataset(ontology_id, target_dataset_id):
    """将自定义本体移动到另一个数据源的 ontology/custom 目录。

    系统主本体不能移动：它是该数据源查询引擎当前使用的核心资产。
    """
    record = ontology_record(ontology_id)
    if not record or not record["path"].is_file():
        raise ValueError("本体不存在")
    if record["kind"] != "custom":
        raise ValueError("系统主本体固定归属当前数据源，不允许重新分配")

    return update_ontology_metadata(ontology_id, record["name"], target_dataset_id)


def source_label(dataset_name, source_key):
    # 给前端生成更易读的数据库名称，例如“Neo4j · PGMKG”。
    database = config.DATASETS[dataset_name]["databases"][source_key]
    return database["display_name"]


def list_data_sources():
    # 一个数据源文件夹下可以登记多个数据库；前端据此做“数据源 → 数据库”两层展示。
    records = []
    for dataset_name, dataset in config.DATASETS.items():
        for source_key, database in dataset["databases"].items():
            records.append({
                "id": f"{dataset_name.lower()}__{source_key}",
                "dataset": dataset_name,
                "dataset_name": dataset["name"],
                "source_key": source_key,
                "engine": database["engine"],
                "database": database["database"],
                "name": source_label(dataset_name, source_key),
                "description": f"{dataset['name']} 下辖的 {database['display_name']} 数据库",
            })
    return records


def data_source_record(source_id):
    # next(...) 找到第一条 ID 匹配的数据源；没有则返回 None。
    return next((item for item in list_data_sources() if item["id"] == source_id), None)
def quote_identifier(identifier, quote): return f"{quote}{identifier.replace(quote, quote + quote)}{quote}"


def parse_import_csv(file_bytes):
    """解析管理员上传的 CSV，返回字段名和数据行。

    首行必须是不重复的字段名；为避免一次导入占用过多内存，限制为 20 MB / 10 万行。
    """
    if not file_bytes:
        raise ValueError("CSV 文件不能为空")
    if len(file_bytes) > MAX_IMPORT_BYTES:
        raise ValueError("CSV 文件不能超过 20 MB")

    try:
        content = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV 请使用 UTF-8 编码") from exc

    try:
        dialect = csv.Sniffer().sniff(content[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(io.StringIO(content), dialect)
    try:
        raw_headers = next(reader)
    except StopIteration as exc:
        raise ValueError("CSV 缺少表头") from exc

    headers = [str(item).strip() for item in raw_headers]
    if not headers or any(not item for item in headers):
        raise ValueError("CSV 表头不能包含空字段名")
    if len(set(headers)) != len(headers):
        raise ValueError("CSV 表头存在重复字段名")

    rows = []
    for line_number, values in enumerate(reader, start=2):
        if not values or all(not str(value).strip() for value in values):
            continue
        if len(values) != len(headers):
            raise ValueError(
                f"CSV 第 {line_number} 行共 {len(values)} 列，"
                f"与表头 {len(headers)} 列不一致"
            )
        rows.append(dict(zip(headers, values)))
        if len(rows) > MAX_IMPORT_ROWS:
            raise ValueError("CSV 单次最多导入 100000 行")

    if not rows:
        raise ValueError("CSV 没有可导入的数据行")
    return headers, rows


def infer_column_types(headers, rows):
    """对每列取前 100 个非空值做简单类型推断，返回 TEXT 兼容建表类型。"""
    import re

    type_map = {}
    sample_pool = rows[:100]
    for header in headers:
        values = [
            str(row.get(header, "")).strip()
            for row in sample_pool
            if str(row.get(header, "")).strip()
        ]
        if not values:
            type_map[header] = "TEXT"
            continue

        # 尝试 INTEGER
        if all(_is_int(v) for v in values):
            type_map[header] = "INTEGER"
        elif all(_is_float(v) for v in values):
            type_map[header] = "REAL"
        elif all(re.match(r"^(true|false|yes|no)$", v, re.IGNORECASE) for v in values):
            type_map[header] = "BOOLEAN"
        elif all(re.match(r"^\d{4}-\d{2}-\d{2}", v) for v in values):
            type_map[header] = "DATE"
        else:
            type_map[header] = "TEXT"

    return type_map


def _is_int(value: str) -> bool:
    try:
        int(value)
        return True
    except ValueError:
        return False


def _is_float(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def preview_csv_import(file_bytes):
    """解析 CSV 并返回预览信息：列名、推断类型、样例行和总行数。"""
    headers, rows = parse_import_csv(file_bytes)
    inferred_types = infer_column_types(headers, rows)
    return {
        "columns": headers,
        "inferred_types": inferred_types,
        "sample_rows": rows[:10],
        "total_rows": len(rows),
        "file_size_bytes": len(file_bytes),
    }


def validate_import_target(target_name):
    """校验目标表名或 Neo4j Label，防止用户输入被拼接成非预期查询。"""
    value = str(target_name or "").strip()
    if not IMPORT_TARGET_PATTERN.fullmatch(value):
        raise ValueError("目标名称仅支持字母、数字和下划线，且不能以数字开头")
    return value


def import_csv_to_database(engine, database, target_name, mode, file_bytes,
                          column_types=None, column_rename=None, skip_columns=None):
    """把 CSV 直接导入 MySQL / PostgreSQL 数据表或 Neo4j 节点标签。

    column_types: dict, {原列名: "INTEGER"|"REAL"|"BOOLEAN"|"DATE"|"TEXT"}
    column_rename: dict, {原列名: 新列名}
    skip_columns: list, 需要跳过的列名
    """
    if engine not in ALLOWED_DATABASE_ENGINES:
        raise ValueError("数据库类型仅支持 Neo4j、MySQL 或 PostgreSQL")
    database = str(database or "").strip()
    if not database:
        raise ValueError("请选择目标数据库")
    target_name = validate_import_target(target_name)
    if mode not in {"append", "replace"}:
        raise ValueError("导入方式仅支持 append 或 replace")
    column_types = column_types or {}
    column_rename = column_rename or {}
    skip_columns = skip_columns or []

    headers, rows = parse_import_csv(file_bytes)

    # 应用列映射：重命名 → 跳过 → 类型
    effective_headers = [column_rename.get(h, h) for h in headers if h not in skip_columns]
    if not effective_headers:
        raise ValueError("所有列都被跳过，没有可导入的列")

    def _col_type(header):
        t = column_types.get(header, "TEXT").upper()
        if engine == "MySQL":
            if t == "INTEGER":
                return "INT"
            elif t == "REAL":
                return "DOUBLE"
            elif t == "BOOLEAN":
                return "TINYINT(1)"
            return "TEXT"
        elif engine == "PostgreSQL":
            if t == "INTEGER":
                return "INTEGER"
            elif t == "REAL":
                return "REAL"
            elif t == "BOOLEAN":
                return "BOOLEAN"
            elif t == "DATE":
                return "DATE"
            return "TEXT"
        return "TEXT"

    def _cast_value(header, value):
        t = column_types.get(header, "TEXT").upper()
        if t == "INTEGER":
            return int(value) if str(value).strip() else None
        elif t == "REAL":
            return float(value) if str(value).strip() else None
        elif t == "BOOLEAN":
            v = str(value).strip().lower()
            return v in ("true", "yes", "1") if v else None
        return str(value) if value is not None else ""

    if engine == "MySQL":
        connection = pymysql.connect(
            host=config.MySQL_config.get("host", "localhost"),
            user=config.MySQL_user,
            password=config.MySQL_pwd,
            database=database,
            charset="utf8mb4",
        )
        try:
            table = quote_identifier(target_name, "`")
            columns = ", ".join(
                f"{quote_identifier(header, '`')} {_col_type(h)} NULL"
                for h, header in zip([h for h in headers if h not in skip_columns], effective_headers)
            )
            insert_columns = ", ".join(
                quote_identifier(header, "`") for header in effective_headers
            )
            placeholders = ", ".join(["%s"] * len(effective_headers))
            values = [
                [_cast_value(h, row[h]) for h in headers if h not in skip_columns]
                for row in rows
            ]
            with connection.cursor() as cursor:
                if mode == "replace":
                    cursor.execute(f"DROP TABLE IF EXISTS {table}")
                cursor.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} ({columns}) "
                    "CHARACTER SET utf8mb4"
                )
                cursor.executemany(
                    f"INSERT INTO {table} ({insert_columns}) VALUES ({placeholders})",
                    values,
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    elif engine == "PostgreSQL":
        connection = psycopg2.connect(
            host=config.Postgre_config.get("host", "localhost"),
            user=config.Postgre_user,
            password=config.Postgre_pwd,
            database=database,
        )
        try:
            table = quote_identifier(target_name, '"')
            columns = ", ".join(
                f"{quote_identifier(header, chr(34))} {_col_type(h)}"
                for h, header in zip([h for h in headers if h not in skip_columns], effective_headers)
            )
            insert_columns = ", ".join(
                quote_identifier(header, '"') for header in effective_headers
            )
            placeholders = ", ".join(["%s"] * len(effective_headers))
            values = [
                [_cast_value(h, row[h]) for h in headers if h not in skip_columns]
                for row in rows
            ]
            with connection.cursor() as cursor:
                if mode == "replace":
                    cursor.execute(f"DROP TABLE IF EXISTS {table}")
                cursor.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
                cursor.executemany(
                    f"INSERT INTO {table} ({insert_columns}) VALUES ({placeholders})",
                    values,
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    else:
        driver = GraphDatabase.driver(
            config.Neo4j_config["uri"],
            auth=(config.Neo4j_user, config.Neo4j_pwd),
        )
        # Neo4j 也需要应用列映射
        neo_rows = []
        for row in rows:
            mapped = {}
            for h in headers:
                if h in skip_columns:
                    continue
                new_key = column_rename.get(h, h)
                mapped[new_key] = _cast_value(h, row[h]) if column_types.get(h) else str(row.get(h, ""))
            neo_rows.append(mapped)
        try:
            with driver.session(database=database) as session:
                if mode == "replace":
                    session.run(f"MATCH (node:`{target_name}`) DETACH DELETE node").consume()
                for start in range(0, len(neo_rows), 500):
                    session.run(
                        f"UNWIND $rows AS row CREATE (node:`{target_name}`) SET node += row",
                        rows=neo_rows[start:start + 500],
                    ).consume()
        finally:
            driver.close()

    return {
        "engine": engine,
        "database": database,
        "target_name": target_name,
        "mode": mode,
        "row_count": len(rows),
        "column_count": len(effective_headers),
        "columns": effective_headers,
    }


def inspect_data_source(record):
    # 按数据源类型建立连接，读取表/节点标签和行数，生成用于管理端展示的状态信息。
    try:
        # 管理页可同时浏览多个应用领域；连接必须从这条记录所属的
        # dataset/source_key 解析，绝不能偷用“当前查询数据集”的全局连接。
        connection_info = config.get_dataset_database_connection(
            record["dataset"],
            record["source_key"],
        )
        if record["engine"] == "MySQL":
            # 一次读取表清单与估算行数，避免对每张大表执行 COUNT(*) 导致
            # 管理页长时间占用连接甚至被服务器断开。
            connection = _mysql_metadata_connection(
                connection_info,
                database=record["database"],
            )
            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT TABLE_NAME AS table_name, COALESCE(TABLE_ROWS, 0) AS row_count "
                        "FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' "
                        "ORDER BY TABLE_NAME",
                        (record["database"],),
                    )
                    tables = [
                        {
                            "name": row["table_name"],
                            "kind": "数据表",
                            "row_count": row["row_count"],
                            "row_count_is_estimate": True,
                        }
                        for row in cursor.fetchall()
                    ]
            finally: connection.close()
        elif record["engine"] == "PostgreSQL":
            # reltuples 是 PostgreSQL 维护的估算行数，适合快速资产总览。
            # 真实数据预览使用分页接口，不在此处扫描整张表。
            connection = _postgres_metadata_connection(
                connection_info,
                database=record["database"],
            )
            try:
                with connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute(
                        "SELECT c.relname AS table_name, "
                        "GREATEST(COALESCE(c.reltuples, 0), 0)::bigint AS row_count "
                        "FROM pg_catalog.pg_class c "
                        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE c.relkind = 'r' AND n.nspname = 'public' "
                        "ORDER BY c.relname"
                    )
                    tables = [
                        {
                            "name": row["table_name"],
                            "kind": "数据表",
                            "row_count": row["row_count"],
                            "row_count_is_estimate": True,
                        }
                        for row in cursor.fetchall()
                    ]
            finally: connection.close()
        else:
            # Neo4j：标签相当于关系型数据库中的“表”，统计每个标签的节点数量。
            driver = GraphDatabase.driver(
                connection_info["uri"],
                auth=(connection_info["user"], connection_info["password"]),
                connection_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
                connection_acquisition_timeout=config.ADMIN_DB_METADATA_TIMEOUT_SECONDS,
            )
            try:
                with driver.session(database=record["database"]) as session:
                    labels = [row["label"] for row in session.run("CALL db.labels() YIELD label RETURN label ORDER BY label")]
                    tables = [{"name": label, "kind": "节点标签", "row_count": session.run(f"MATCH (node:`{label.replace('`', '``')}`) RETURN count(node) AS row_count").single()["row_count"]} for label in labels]
            finally: driver.close()
        # 检测成功时返回原始元信息 + 可用状态 + 表结构摘要。
        return {**record, "available": True, "tables": tables, "table_count": len(tables), "total_rows": sum(int(item["row_count"] or 0) for item in tables)}
    except Exception as exc:
        # 单个数据源不可用不应让整个管理页崩溃，改为返回 available=False。
        logging.warning("数据源检测失败: id=%s error=%s", record.get("id"), exc)
        return {
            **record,
            "available": False,
            "tables": [],
            "table_count": 0,
            "total_rows": 0,
            "error": str(exc),
            "connection_hint": _admin_connection_hint(record, exc),
        }


def _preview_page(page, page_size):
    """Validate bounded, read-only pagination for table previews."""
    try:
        normalized_page = int(page)
        normalized_size = int(page_size)
    except (TypeError, ValueError) as exc:
        raise ValueError("页码和每页行数必须是整数") from exc
    if normalized_page < 1:
        raise ValueError("页码必须从 1 开始")
    if not 1 <= normalized_size <= 100:
        raise ValueError("每页行数必须在 1 到 100 之间")
    return normalized_page, normalized_size


def _preview_table_name(table_name):
    """Accept a display name, then quote it separately for each SQL dialect."""
    name = str(table_name or "").strip()
    if not name or len(name) > 128 or "\x00" in name:
        raise ValueError("数据表或节点标签名称不合法")
    return name


def _json_preview_value(value):
    """Convert database-driver values to JSON-safe preview cells."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_preview_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_preview_value(item) for item in value]
    return str(value)


def _preview_result(record, table_name, columns, rows, total_rows, *, page, page_size, estimated):
    return {
        "source_id": record["id"],
        "dataset": record["dataset"],
        "database": record["database"],
        "engine": record["engine"],
        "table_name": table_name,
        "columns": columns,
        "rows": [{str(key): _json_preview_value(value) for key, value in row.items()} for row in rows],
        "total_rows": int(total_rows or 0),
        "row_count_is_estimate": estimated,
        "page": page,
        "page_size": page_size,
    }


def inspect_data_source_table(record, table_name, *, page=1, page_size=20):
    """Return fields and a bounded sample page for one administrator-selected table.

    The browser never receives a database connection.  It receives only the
    explicitly selected source's field metadata and at most 100 rows, after
    this service validates the asset, table/label and pagination values.
    """
    name = _preview_table_name(table_name)
    page, page_size = _preview_page(page, page_size)
    offset = (page - 1) * page_size
    connection_info = config.get_dataset_database_connection(
        record["dataset"],
        record["source_key"],
    )

    if record["engine"] == "MySQL":
        connection = _mysql_metadata_connection(connection_info, database=record["database"])
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT COLUMN_NAME AS name, COLUMN_TYPE AS data_type, "
                    "IS_NULLABLE AS nullable "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
                    "ORDER BY ORDINAL_POSITION",
                    (record["database"], name),
                )
                columns = [
                    {
                        "name": row["name"],
                        "data_type": row["data_type"],
                        "nullable": row["nullable"] == "YES",
                    }
                    for row in cursor.fetchall()
                ]
                if not columns:
                    raise ValueError("数据表不存在或当前账号没有读取字段元数据的权限")
                cursor.execute(
                    "SELECT COALESCE(TABLE_ROWS, 0) AS row_count "
                    "FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
                    (record["database"], name),
                )
                total = cursor.fetchone() or {"row_count": 0}
                cursor.execute(
                    f"SELECT * FROM {quote_identifier(name, '`')} LIMIT %s OFFSET %s",
                    (page_size, offset),
                )
                rows = cursor.fetchall()
        finally:
            connection.close()
        return _preview_result(
            record, name, columns, rows, total["row_count"],
            page=page, page_size=page_size, estimated=True,
        )

    if record["engine"] == "PostgreSQL":
        connection = _postgres_metadata_connection(connection_info, database=record["database"])
        try:
            with connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    "SELECT column_name AS name, data_type, is_nullable AS nullable "
                    "FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = %s "
                    "ORDER BY ordinal_position",
                    (name,),
                )
                columns = [
                    {
                        "name": row["name"],
                        "data_type": row["data_type"],
                        "nullable": row["nullable"] == "YES",
                    }
                    for row in cursor.fetchall()
                ]
                if not columns:
                    raise ValueError("数据表不存在或当前账号没有读取字段元数据的权限")
                cursor.execute(
                    "SELECT GREATEST(COALESCE(c.reltuples, 0), 0)::bigint AS row_count "
                    "FROM pg_catalog.pg_class c "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = %s AND c.relkind = 'r'",
                    (name,),
                )
                total = cursor.fetchone() or {"row_count": 0}
                cursor.execute(
                    f"SELECT * FROM {quote_identifier(name, chr(34))} LIMIT %s OFFSET %s",
                    (page_size, offset),
                )
                rows = cursor.fetchall()
        finally:
            connection.close()
        return _preview_result(
            record, name, columns, rows, total["row_count"],
            page=page, page_size=page_size, estimated=True,
        )

    driver = GraphDatabase.driver(
        connection_info["uri"],
        auth=(connection_info["user"], connection_info["password"]),
        connection_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
        connection_acquisition_timeout=config.ADMIN_DB_METADATA_TIMEOUT_SECONDS,
    )
    safe_label = name.replace("`", "``")
    try:
        with driver.session(database=record["database"]) as session:
            labels = {row["label"] for row in session.run(
                "CALL db.labels() YIELD label RETURN label"
            )}
            if name not in labels:
                raise ValueError("节点标签不存在或当前账号无权读取")
            total_record = session.run(
                f"MATCH (node:`{safe_label}`) RETURN count(node) AS row_count"
            ).single()
            sample = session.run(
                f"MATCH (node:`{safe_label}`) RETURN properties(node) AS row "
                "SKIP $offset LIMIT $limit",
                offset=offset,
                limit=page_size,
            )
            rows = [dict(item["row"] or {}) for item in sample]
    finally:
        driver.close()

    column_names = sorted({key for row in rows for key in row})
    columns = [
        {
            "name": column,
            "data_type": next(
                (
                    type(row[column]).__name__
                    for row in rows
                    if column in row and row[column] is not None
                ),
                "未知",
            ),
            "nullable": any(column not in row or row[column] is None for row in rows),
        }
        for column in column_names
    ]
    return _preview_result(
        record, name, columns, rows,
        total_record["row_count"] if total_record else 0,
        page=page, page_size=page_size, estimated=False,
    )


def list_mappings():
    """从 dataset.json 收集完整 Mapping 元数据。

    新格式的 mappings 元素是对象；旧格式的路径字符串会自动补默认名称和主本体。
    """
    records = []
    for dataset_id, dataset in config.DATASETS.items():
        for source_key, database in dataset["databases"].items():
            if database["engine"] not in RELATIONAL_MAPPING_ENGINES:
                continue
            entries = database.get("mapping_entries", [])
            active_paths = {
                Path(value).resolve()
                for value in database.get("mappings", [])
            }
            for index, raw_entry in enumerate(entries):
                entry = raw_entry if isinstance(raw_entry, dict) else {"path": raw_entry}
                relative_path = entry["path"]
                path = Path(dataset["root_path"]) / relative_path
                ontology_id = entry.get("ontology_id", f"{dataset_id.lower()}__main")
                ontology = ontology_record(ontology_id)
                records.append({
                    "id": f"{dataset_id.lower()}__{source_key}__mapping__{index}",
                    "name": entry.get("name", Path(relative_path).stem),
                    "dataset": dataset_id,
                    "dataset_name": dataset["name"],
                    "source_key": source_key,
                    "ontology_id": ontology_id,
                    "ontology_name": ontology["name"] if ontology else "源本体不存在",
                    "source": database["display_name"],
                    "source_id": f"{dataset_id.lower()}__{source_key}",
                    "database": database["database"],
                    "engine": database["engine"],
                    "mapping_format": entry.get("mapping_format", "R2RML / Turtle"),
                    "path": path,
                    "relative_path": relative_path,
                    "kind": entry.get("kind", "built_in"),
                    "active": path.resolve() in active_paths,
                    "manifest_index": index,
                })
    return records


def mapping_record(mapping_id):
    # 根据 Mapping ID 查找一条记录，供正文和元数据接口复用。
    return next((item for item in list_mappings() if item["id"] == mapping_id), None)


def mapping_source_bindings(path):
    """提取 R2RML 中可核验的“源表.字段 → 本体谓词”关系。

    管理端只展示 Mapping 的归属关系还不够：答辩时需要从一条映射直接打开它
    真实使用的源字段。这里仅读取本地 TTL 的标准 R2RML 声明，不猜测 SQL 字段，
    因而不会把无依据的字段链接到数据源页面。
    """
    graph = Graph()
    try:
        graph.parse(path, format="turtle")
    except Exception:
        # 文件可能正在编辑且暂未保存为合法 Turtle；列表页仍应可用。
        logging.warning("无法提取 Mapping 源字段: %s", path, exc_info=True)
        return []

    triples_maps = set(graph.subjects(RDF.type, RR.TriplesMap)) | set(
        graph.subjects(RR.logicalTable, None)
    )
    bindings = set()
    for triples_map in triples_maps:
        logical_table = next(iter(graph.objects(triples_map, RR.logicalTable)), None)
        if logical_table is None:
            continue
        table_name = next(iter(graph.objects(logical_table, RR.tableName)), None)
        # rr:sqlQuery 的结果没有一个可安全直达的实体表，因此只作为说明展示。
        sql_query = next(iter(graph.objects(logical_table, RR.sqlQuery)), None)
        source_table = str(table_name) if table_name is not None else ""
        source_kind = "table" if source_table else "sql_query"
        source_display = source_table or "SQL 查询结果"

        for predicate_object_map in graph.objects(triples_map, RR.predicateObjectMap):
            predicate = next(iter(graph.objects(predicate_object_map, RR.predicate)), None)
            object_map = next(iter(graph.objects(predicate_object_map, RR.objectMap)), None)
            if predicate is None or object_map is None:
                continue
            for source_column in graph.objects(object_map, RR.column):
                bindings.add((
                    source_kind,
                    source_display,
                    str(source_column),
                    str(predicate),
                    bool(sql_query),
                ))

    return [
        {
            "source_table": source_table,
            "source_column": source_column,
            "ontology_predicate": predicate,
            "previewable": source_kind == "table",
            "source_description": "实体表" if source_kind == "table" else "SQL 查询结果",
        }
        for source_kind, source_table, source_column, predicate, _has_query in sorted(bindings)
    ]


def serialize_mapping(record):
    # Path 文件信息与“数据源 → 源本体名称 → 映射数据库”关系一并返回前端。
    stat = record["path"].stat()
    keys = (
        "id", "name", "dataset", "dataset_name", "source_key", "ontology_id",
        "ontology_name", "source", "source_id", "database", "engine",
        "mapping_format", "kind", "active",
    )
    return {key: record[key] for key in keys} | {
        "filename": record["path"].name,
        "size": stat.st_size,
        "updated_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "source_bindings": mapping_source_bindings(record["path"]),
    }


def update_mapping_ontology_references(old_ontology_id, new_ontology_id):
    """本体改名或移动后，同步更新所有 Mapping 的源本体引用。"""
    for dataset_id in list(config.DATASETS):
        path, manifest = read_dataset_manifest(dataset_id)
        changed = False
        for database in manifest.get("databases", {}).values():
            for entry in database.get("mappings", []):
                if isinstance(entry, dict) and entry.get("ontology_id") == old_ontology_id:
                    entry["ontology_id"] = new_ontology_id
                    changed = True
        if changed:
            write_dataset_manifest(path, manifest)


def create_mapping(dataset_id, source_key, name, ontology_id, content=None):
    """创建并登记一个自定义 Mapping；内容为空时生成可编辑的 Turtle 模板。"""
    dataset = dataset_record(dataset_id)
    if not dataset or source_key not in dataset["databases"]:
        raise ValueError("数据源或映射数据库不存在")
    if dataset["databases"][source_key]["engine"] not in RELATIONAL_MAPPING_ENGINES:
        raise ValueError(
            "Neo4j 不使用 R2RML Mapping；请配置 native_schema，"
            "查询会直接由 SPARQL 编译为 Cypher"
        )
    if not ontology_record(ontology_id):
        raise ValueError("源本体不存在")
    display_name = normalize_asset_name(name)
    filename = asset_filename(display_name, ".ttl")
    directory = custom_mapping_dir(dataset, source_key)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    if path.exists():
        raise ValueError("该数据库下已存在同名 Mapping")
    mapping_content = content if isinstance(content, str) and content.strip() else (
        "@prefix rr: <http://www.w3.org/ns/r2rml#> .\n"
        "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n\n"
        "# 在此编写 R2RML / Turtle 映射规则。\n"
    )
    validate_mapping_content(mapping_content)
    path.write_text(mapping_content, encoding="utf-8")

    manifest_path, manifest = read_dataset_manifest(dataset_id)
    entries = manifest["databases"][source_key].setdefault("mappings", [])
    entries.append({
        "path": str(path.relative_to(Path(dataset["root_path"]))),
        "name": display_name.removesuffix(".ttl"),
        "ontology_id": ontology_id,
        "mapping_format": "R2RML / Turtle",
        "kind": "custom",
    })
    write_dataset_manifest(manifest_path, manifest)
    return next(
        item for item in list_mappings()
        if item["dataset"] == dataset["id"]
        and item["source_key"] == source_key
        and item["path"].name == filename
    )


def upsert_generated_mapping(
    dataset_id,
    source_key,
    name,
    ontology_id,
    content,
    *,
    activate=False,
):
    """登记一次自动生成结果，并允许同名的历史生成结果幂等更新。

    自动生成是可重复的演示动作。把 ``generated`` 资产更新到原文件，
    可以避免第二次演示因为同名文件已存在而失败；内置金标准文件和
    管理员手工 ``custom`` 文件永远不会被覆盖。
    """
    dataset = dataset_record(dataset_id)
    if not dataset or source_key not in dataset["databases"]:
        raise ValueError("数据源或映射数据库不存在")
    if dataset["databases"][source_key]["engine"] not in RELATIONAL_MAPPING_ENGINES:
        raise ValueError("Neo4j 不使用 R2RML Mapping；请配置 native_schema")
    if not ontology_record(ontology_id):
        raise ValueError("源本体不存在")
    display_name = normalize_asset_name(name)
    filename = asset_filename(display_name, ".ttl")
    directory = custom_mapping_dir(dataset, source_key)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename

    if not isinstance(content, str) or not content.strip():
        raise ValueError("自动生成结果为空")
    validate_mapping_content(content)

    manifest_path, manifest = read_dataset_manifest(dataset_id)
    entries = manifest["databases"][source_key].setdefault("mappings", [])
    target_index = None
    target_was_active = False
    for index, raw_entry in enumerate(entries):
        entry = raw_entry if isinstance(raw_entry, dict) else {"path": raw_entry}
        was_active = entry.get("active") is True
        # 一个数据库接入只能有一组活动 Mapping，避免新旧映射叠加后
        # 重复物化。内置文件仍保留，可随时在管理端回退。
        if (
            activate
            and isinstance(raw_entry, dict)
            and raw_entry.get("active") is True
        ):
            raw_entry["active"] = False
        entry_path = Path(entry.get("path", ""))
        if entry_path == path.relative_to(Path(dataset["root_path"])):
            kind = entry.get("kind", "built_in")
            if kind not in {"generated"}:
                raise ValueError("同名文件属于内置或手工 Mapping，自动生成不会覆盖它")
            target_index = index
            target_was_active = was_active
            break

    path.write_text(content, encoding="utf-8")
    entry_value = {
        "path": str(path.relative_to(Path(dataset["root_path"]))),
        "name": display_name.removesuffix(".ttl"),
        "ontology_id": ontology_id,
        "mapping_format": "R2RML / Turtle",
        "kind": "generated",
        # activate 只由完成真实数据库探测的调用方设置。普通登记不会
        # 擅自替换查询运行时正在使用的 Mapping。
        "active": bool(activate or target_was_active),
    }
    if target_index is None:
        entries.append(entry_value)
    else:
        entries[target_index] = entry_value
    write_dataset_manifest(manifest_path, manifest)
    return next(
        item for item in list_mappings()
        if item["dataset"] == dataset["id"]
        and item["source_key"] == source_key
        and item["path"].resolve() == path.resolve()
    )


def set_mapping_active(mapping_id, active):
    """切换任意关系库 Mapping 的运行时状态。

    内置 Mapping 是经过验收的基线组：启用其中一项时恢复该数据库
    的整个内置组。自定义/生成 Mapping 作为一个独立版本启用，避免
    和基线重复物化。停用独立版本后自动回退内置基线。
    """

    record = mapping_record(mapping_id)
    if not record or not record["path"].is_file():
        raise ValueError("映射文件不存在")
    # 任何资产进入运行时前都重新检查 Turtle/R2RML。
    if active:
        validate_mapping_content(record["path"].read_text(encoding="utf-8"))

    manifest_path, manifest = read_dataset_manifest(record["dataset"])
    entries = manifest["databases"][record["source_key"]].setdefault(
        "mappings", []
    )
    target_index = int(record["manifest_index"])
    if target_index < 0 or target_index >= len(entries):
        raise ValueError("Mapping 配置已变更，请刷新后重试")

    # 旧 dataset.json 的 Mapping 是路径字符串。首次切换时
    # 就地升级为带状态的对象，不改变文件内容。
    normalized_entries = []
    for raw_entry in entries:
        if isinstance(raw_entry, dict):
            normalized_entries.append(dict(raw_entry))
        else:
            normalized_entries.append({
                "path": raw_entry,
                "name": Path(raw_entry).stem,
                "kind": "built_in",
            })
    entries[:] = normalized_entries
    target = entries[target_index]
    target_kind = str(target.get("kind", "built_in")).strip().lower()

    if active:
        if target_kind == "built_in":
            # 内置文件可能是同一逻辑 Mapping 的多个必需分卷。
            # 恢复时整组启用，避免只启一卷造成语义缺口。
            for entry in entries:
                entry["active"] = (
                    str(entry.get("kind", "built_in")).strip().lower()
                    == "built_in"
                )
        else:
            for entry in entries:
                entry["active"] = False
            target["active"] = True
    else:
        if not record.get("active"):
            return record
        if target_kind != "built_in":
            target["active"] = False
        else:
            current_active_paths = {
                item["path"].resolve()
                for item in list_mappings()
                if item["dataset"] == record["dataset"]
                and item["source_key"] == record["source_key"]
                and item["active"]
                and item["id"] != mapping_id
            }
            if not current_active_paths:
                raise ValueError("每个关系数据库至少需要一个活动 Mapping")
            dataset_root = Path(dataset_record(record["dataset"])["root_path"])
            for entry in entries:
                entry_path = (dataset_root / entry["path"]).resolve()
                entry["active"] = entry_path in current_active_paths
    write_dataset_manifest(manifest_path, manifest)

    refreshed = next(
        (
            item
            for item in list_mappings()
            if item["dataset"] == record["dataset"]
            and item["source_key"] == record["source_key"]
            and item["path"].resolve() == record["path"].resolve()
        ),
        None,
    )
    if refreshed is None:
        raise ValueError("Mapping 状态已更新，但重新加载失败")
    return refreshed


def set_generated_mapping_active(mapping_id, active):
    """保留旧调用方的兼容入口。"""
    return set_mapping_active(mapping_id, active)


def mapping_path_reference_count(target_path):
    resolved = Path(target_path).resolve()
    return sum(1 for item in list_mappings() if item["path"].resolve() == resolved)


def update_mapping_metadata(mapping_id, name, ontology_id, target_dataset_id, source_key):
    """修改名称、数据源、源本体和映射数据库，并同步移动 TTL。"""
    record = mapping_record(mapping_id)
    if not record or not record["path"].is_file():
        raise ValueError("映射文件不存在")
    ontology = ontology_record(ontology_id)
    if not ontology:
        raise ValueError("源本体不存在")
    target_dataset = dataset_record(target_dataset_id)
    if not target_dataset or source_key not in target_dataset["databases"]:
        raise ValueError("数据源或映射数据库不存在")
    if (
        target_dataset["databases"][source_key]["engine"]
        not in RELATIONAL_MAPPING_ENGINES
    ):
        raise ValueError(
            "Neo4j 不使用 R2RML Mapping；请配置 native_schema，"
            "查询会直接由 SPARQL 编译为 Cypher"
        )

    display_name = normalize_asset_name(name)
    filename = asset_filename(display_name, ".ttl")
    target_dir = custom_mapping_dir(target_dataset, source_key)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / filename
    if target_path != record["path"] and target_path.exists():
        raise ValueError("目标数据库下已存在同名 Mapping")

    source_manifest_path, source_manifest = read_dataset_manifest(record["dataset"])
    old_entry = source_manifest["databases"][record["source_key"]]["mappings"].pop(record["manifest_index"])
    new_entry = {
        "path": str(target_path.relative_to(Path(target_dataset["root_path"]))),
        "name": display_name.removesuffix(".ttl"),
        "ontology_id": ontology_id,
        "mapping_format": "R2RML / Turtle",
        "kind": record["kind"],
    }

    # 一个物理文件可能同时被两个数据库引用；有其他引用时复制，否则直接移动。
    if target_path != record["path"]:
        if mapping_path_reference_count(record["path"]) > 1:
            shutil.copy2(record["path"], target_path)
        else:
            record["path"].replace(target_path)

    if target_dataset["id"] == record["dataset"]:
        source_manifest["databases"][source_key].setdefault("mappings", []).append(new_entry)
        write_dataset_manifest(source_manifest_path, source_manifest)
    else:
        target_manifest_path, target_manifest = read_dataset_manifest(target_dataset["id"])
        target_manifest["databases"][source_key].setdefault("mappings", []).append(new_entry)
        write_dataset_manifest(source_manifest_path, source_manifest)
        write_dataset_manifest(target_manifest_path, target_manifest)

    return next(
        item for item in list_mappings()
        if item["dataset"] == target_dataset["id"]
        and item["source_key"] == source_key
        and item["path"].name == filename
    )


def delete_mapping_asset(mapping_id):
    """删除 Mapping 配置；物理文件无其他引用时一并删除。"""
    record = mapping_record(mapping_id)
    if not record or not record["path"].is_file():
        raise ValueError("映射文件不存在")
    references = mapping_path_reference_count(record["path"])
    manifest_path, manifest = read_dataset_manifest(record["dataset"])
    manifest["databases"][record["source_key"]]["mappings"].pop(record["manifest_index"])
    write_dataset_manifest(manifest_path, manifest)
    if references <= 1 and record["path"].is_file():
        record["path"].unlink()
