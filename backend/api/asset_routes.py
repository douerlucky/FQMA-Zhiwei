import json
import logging

from flask import Blueprint, jsonify, request
from werkzeug.utils import secure_filename

from management.auth import require_admin_request
from management import asset_service as assets
from management import visualization_service
from utils import ma4rom_runner

asset_bp = Blueprint("assets", __name__, url_prefix="/api/admin")


def admin_only():
    # 只需要“是否为管理员”而不关心具体是谁的接口，使用这个简化封装。
    _, error = require_admin_request(); return error


@asset_bp.route("/ontologies", methods=["GET", "POST", "OPTIONS"])
def list_ontologies():
    # GET 读取列表；POST 在指定数据源创建一个可继续编辑的空白本体。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    if request.method == "GET":
        return jsonify({"items": [assets.serialize_ontology(item) for item in assets.list_ontologies()]})
    data = request.get_json(silent=True) or {}
    try:
        record = assets.create_ontology(data.get("dataset_id"), data.get("name"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "本体已创建", "item": assets.serialize_ontology(record)}), 201


@asset_bp.route("/ontologies/<ontology_id>", methods=["GET", "PUT", "OPTIONS"])
def manage_ontology(ontology_id):
    # 同一个 URL 根据 HTTP 方法承担两件事：GET 读取本体，PUT 保存本体修改。
    if request.method == "OPTIONS": return "", 204

    # 1. 管理员身份验证，并保留 actor 用于记录“谁进行了保存”。
    _actor, error = require_admin_request()
    if error: return error

    # 2. 根据 URL 中的 ontology_id 找到对应本体文件。
    record = assets.ontology_record(ontology_id)
    if not record or not record["path"].is_file(): return jsonify({"error": "本体不存在", "code": 404}), 404

    # 3A. GET：读取文件正文，与元数据一起返回给前端编辑器。
    if request.method == "GET": return jsonify({**assets.serialize_ontology(record), "content": record["path"].read_text(encoding="utf-8")})

    # 3B. PUT：读取编辑器提交的新正文。
    content = (request.get_json(silent=True) or {}).get("content")
    if not isinstance(content, str) or not content.strip(): return jsonify({"error": "本体内容不能为空", "code": 400}), 400

    # 4. 先检查 RDF 语法；通过后才覆盖原文件，防止损坏可用本体。
    try: triples = assets.validate_ontology_content(content, record["path"].name)
    except Exception as exc: return jsonify({"error": f"语法检查未通过：{exc}", "code": 422}), 422

    # 5. 写文件、记录管理员操作并返回最新元数据。
    record["path"].write_text(content, encoding="utf-8")
    logging.info("本体已保存: id=%s editor=%s", ontology_id, actor["username"])
    return jsonify({"success": True, "message": "本体已保存", "triples": triples, **assets.serialize_ontology(record)})

@asset_bp.route("/ontologies/<ontology_id>/delete", methods=["POST", "OPTIONS"])
def delete_ontology(ontology_id):
    if request.method == "OPTIONS":
        return "", 204
    _actor, error = require_admin_request()
    if error:
        return error
    # 按 id 找到本体记录
    record = assets.ontology_record(ontology_id)
    if not record or not record["path"].is_file():
        return jsonify({"error": "本体不存在", "code": 404}), 404
    # 内置本体属于系统资源，禁止删除
    if record["kind"] != "custom":
        return jsonify({"error": "内置本体不允许删除", "code": 403}), 403
    if record.get("active"):
        return jsonify({"error": "当前本体正在生效，请先停用再删除", "code": 409}), 409
    # 删除管理员上传的本体文件
    try:
        record["path"].unlink()
    except OSError:
        logging.exception("删除本体失败: id=%s", ontology_id)
        return jsonify({"error": "删除本体文件失败", "code": 500}), 500
    # 记录操作并返回成功
    logging.info("本体已删除: id=%s editor=%s", ontology_id, actor["username"])
    return jsonify({"success": True, "message": "本体已删除"})


@asset_bp.route("/ontologies/<ontology_id>/assign", methods=["POST", "OPTIONS"])
def assign_ontology(ontology_id):
    """为自定义本体重新分配所属数据源；实质是安全移动本地文件。"""
    if request.method == "OPTIONS": return "", 204
    actor, error = require_admin_request()
    if error: return error
    try:
        target_dataset_id = (request.get_json(silent=True) or {}).get("dataset_id")
        record = assets.assign_ontology_to_dataset(ontology_id, target_dataset_id)
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400

    logging.info(
        "本体已重新分配: id=%s target_dataset=%s editor=%s",
        ontology_id,
        record["dataset_id"],
        actor["username"],
    )
    return jsonify({"success": True, "message": "本体所属数据源已更新", "item": assets.serialize_ontology(record)})


@asset_bp.route("/ontologies/<ontology_id>/metadata", methods=["PUT", "OPTIONS"])
def update_ontology_metadata(ontology_id):
    """修改本体名称；自定义本体还可同时改变所属数据源。"""
    if request.method == "OPTIONS": return "", 204
    actor, error = require_admin_request()
    if error: return error
    data = request.get_json(silent=True) or {}
    try:
        record = assets.update_ontology_metadata(
            ontology_id,
            data.get("name"),
            data.get("dataset_id"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    logging.info("本体元数据已修改: id=%s editor=%s", ontology_id, actor["username"])
    return jsonify({"success": True, "message": "本体信息已保存", "item": assets.serialize_ontology(record)})

@asset_bp.route("/ontologies/<ontology_id>/validate", methods=["POST", "OPTIONS"])
def validate_ontology(ontology_id):
    # 语法校验只解析前端传来的文本，不写文件；用于“保存前检查”按钮。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    record = assets.ontology_record(ontology_id)
    if not record: return jsonify({"error": "本体不存在", "code": 404}), 404
    content = (request.get_json(silent=True) or {}).get("content")
    try: triples = assets.validate_ontology_content(content, record["path"].name)
    except Exception as exc: return jsonify({"valid": False, "error": f"语法检查未通过：{exc}", "code": 422}), 422
    return jsonify({"valid": True, "message": f"语法检查通过，共解析 {triples} 条三元组", "triples": triples})


@asset_bp.route(
    "/ontologies/<ontology_id>/active",
    methods=["PUT", "POST", "OPTIONS"],
)
def set_ontology_active(ontology_id):
    """切换本体运行时状态；POST 兼容会拦截 PUT 的部署入口。"""
    if request.method == "OPTIONS":
        return "", 204
    actor, error = require_admin_request()
    if error:
        return error
    active = (request.get_json(silent=True) or {}).get("active")
    if not isinstance(active, bool):
        return jsonify({"error": "active 必须是布尔值", "code": 400}), 400
    try:
        record = assets.set_ontology_active(ontology_id, active)
    except Exception as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    logging.info(
        "本体活动状态已修改: id=%s active=%s editor=%s",
        ontology_id,
        active,
        actor["username"],
    )
    return jsonify({
        "success": True,
        "message": "本体已启用" if active else "本体已停用，已回退到系统主本体",
        "item": assets.serialize_ontology(record),
    })


@asset_bp.route("/ontologies/<ontology_id>/vowl", methods=["GET", "OPTIONS"])
def visualize_ontology(ontology_id):
    """把当前本体转换为 WebVOWL JSON；不改动原始 RDF/OWL 文件。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    record = assets.ontology_record(ontology_id)
    if not record or not record["path"].is_file():
        return jsonify({"error": "本体不存在", "code": 404}), 404
    try:
        return jsonify(visualization_service.ontology_to_vowl(record["path"], record["name"]))
    except Exception as exc:
        logging.exception("WebVOWL 转换失败: id=%s", ontology_id)
        return jsonify({"error": f"本体图谱转换失败：{exc}", "code": 422}), 422


@asset_bp.route("/ontologies/upload", methods=["POST", "OPTIONS"])
def upload_ontology():
    # 1. 管理员通过 multipart/form-data 上传一个本体文件。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    # 2. 上传本体必须归属到一个已有数据源；dataset_id 来自当前前端所选数据源。
    dataset = assets.dataset_record(request.form.get("dataset_id", ""))
    if not dataset:
        return jsonify({"error": "请选择有效的数据源后再导入本体", "code": 400}), 400

    # 3. 读取前端字段名为 file 的上传文件，并校验扩展名。
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename: return jsonify({"error": "请选择本体文件", "code": 400}), 400
    filename = secure_filename(uploaded.filename)
    if not filename or assets.Path(filename).suffix.lower() not in assets.ALLOWED_ONTOLOGY_SUFFIXES: return jsonify({"error": "仅支持 ttl、owl、rdf、xml 本体文件", "code": 400}), 400
    # 4. 先读取内容并做 RDF 语法校验；校验失败时不落盘。
    content = uploaded.read().decode("utf-8")
    try: triples = assets.validate_ontology_content(content, filename)
    except Exception as exc: return jsonify({"error": f"语法检查未通过：{exc}", "code": 422}), 422
    # 5. 上传成功后保存到 data/<数据源>/ontology/custom，返回新建资源元信息。
    directory = assets.custom_ontology_dir(dataset)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_text(content, encoding="utf-8")
    ontology_id = f"{dataset['id'].lower()}__custom__{filename}"
    return jsonify({"success": True, "message": "本体导入成功", "triples": triples, **assets.serialize_ontology(assets.ontology_record(ontology_id))}), 201


@asset_bp.route("/datasets", methods=["GET", "POST", "OPTIONS"])
def manage_datasets():
    """数据源侧边栏：读取或新建 backend/data/<数据源> 本地资源目录。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error

    if request.method == "GET":
        return jsonify({"items": assets.list_datasets()})

    data = request.get_json(silent=True) or {}
    try:
        item = assets.create_dataset(data.get("id"), data.get("name"), data.get("description"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "数据源已创建", "item": item}), 201


@asset_bp.route("/datasets/<dataset_id>", methods=["GET", "PUT", "DELETE", "OPTIONS"])
def manage_dataset(dataset_id):
    """单个数据源的详情、名称说明修改与本地资产删除。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    dataset = assets.dataset_record(dataset_id)
    if not dataset:
        return jsonify({"error": "数据源不存在", "code": 404}), 404

    if request.method == "GET":
        return jsonify(assets.serialize_dataset(dataset))
    if request.method == "PUT":
        data = request.get_json(silent=True) or {}
        try:
            item = assets.update_dataset(dataset_id, data.get("name"), data.get("description"))
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": 400}), 400
        return jsonify({"success": True, "message": "数据源信息已保存", "item": item})

    try:
        assets.delete_dataset(dataset_id)
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "数据源本地配置与资产已删除；真实数据库未受影响"})


@asset_bp.route("/datasets/<dataset_id>/databases", methods=["GET", "POST", "OPTIONS"])
def manage_dataset_databases(dataset_id):
    """中间数据库侧边栏：列出或新增指定数据源下的数据库接入配置。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    if request.method == "GET":
        try:
            return jsonify({"items": assets.list_dataset_databases(dataset_id)})
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": 404}), 404

    data = request.get_json(silent=True) or {}
    try:
        item = assets.create_database(
            dataset_id,
            data.get("source_key"),
            data.get("engine"),
            data.get("database"),
            data.get("display_name"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "数据库接入已创建", "item": item}), 201


@asset_bp.route("/database-options", methods=["GET", "OPTIONS"])
def database_options():
    """新建/编辑数据库接入时，给前端下拉框提供服务器已有数据库名称。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    try:
        engine = request.args.get("engine", "")
        return jsonify({"engine": engine, "items": assets.list_server_databases(engine)})
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 422}), 422


@asset_bp.route("/database-imports/preview", methods=["POST", "OPTIONS"])
def preview_database_import():
    """上传 CSV 并返回预览信息：列名、推断类型、样例行和总行数。"""
    if request.method == "OPTIONS":
        return "", 204
    actor, error = require_admin_request()
    if error:
        return error

    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return jsonify({"error": "请选择 CSV 文件", "code": 400}), 400
    if assets.Path(uploaded.filename).suffix.lower() != ".csv":
        return jsonify({"error": "当前仅支持导入 CSV 文件", "code": 400}), 400

    try:
        preview = assets.preview_csv_import(uploaded.read())
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    except Exception as exc:
        logging.exception("CSV 预览失败")
        return jsonify({"error": f"CSV 预览失败：{exc}", "code": 500}), 500

    return jsonify({"success": True, **preview}), 200


@asset_bp.route("/database-imports", methods=["POST", "OPTIONS"])
def import_database_file():
    """接收 CSV，并将数据真正写入管理员选择的数据库。"""
    if request.method == "OPTIONS":
        return "", 204

    actor, error = require_admin_request()
    if error:
        return error

    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return jsonify({"error": "请选择 CSV 文件", "code": 400}), 400
    if assets.Path(uploaded.filename).suffix.lower() != ".csv":
        return jsonify({"error": "当前仅支持导入 CSV 文件", "code": 400}), 400

    # 解析可选的列映射参数（JSON 字符串）
    def _parse_json_field(field_name):
        value = request.form.get(field_name)
        if not value:
            return None
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None

    try:
        result = assets.import_csv_to_database(
            request.form.get("engine"),
            request.form.get("database"),
            request.form.get("target_name"),
            request.form.get("mode", "append"),
            uploaded.read(),
            column_types=_parse_json_field("column_types"),
            column_rename=_parse_json_field("column_rename"),
            skip_columns=_parse_json_field("skip_columns"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    except Exception as exc:
        logging.exception("数据库文件导入失败")
        return jsonify({"error": f"数据库导入失败：{exc}", "code": 500}), 500

    logging.info(
        "CSV已导入: engine=%s database=%s target=%s rows=%s editor=%s",
        result["engine"], result["database"], result["target_name"],
        result["row_count"], actor["username"],
    )
    return jsonify({"success": True, "message": "CSV 数据已导入数据库", **result}), 201


@asset_bp.route("/datasets/<dataset_id>/databases/<source_key>", methods=["PUT", "DELETE", "OPTIONS"])
def manage_dataset_database(dataset_id, source_key):
    """更新或删除一个数据库接入配置；不会操作远程真实数据库。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error

    if request.method == "PUT":
        data = request.get_json(silent=True) or {}
        try:
            item = assets.update_database(
                dataset_id,
                source_key,
                data.get("engine"),
                data.get("database"),
                data.get("display_name"),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": 400}), 400
        return jsonify({"success": True, "message": "数据库接入已保存", "item": item})

    try:
        assets.delete_database(dataset_id, source_key)
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "数据库接入配置已删除；真实数据库未受影响"})


@asset_bp.route("/data-sources", methods=["GET", "OPTIONS"])
def list_data_sources():
    # 返回所有登记的数据源及其实时可用状态、表数量和总行数。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    return jsonify({"items": [assets.inspect_data_source(item) for item in assets.list_data_sources()]})


@asset_bp.route("/data-sources/<source_id>", methods=["GET", "OPTIONS"])
def data_source_detail(source_id):
    # 查看单个数据源的详细表/标签列表，用于管理端详情抽屉或页面。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    record = assets.data_source_record(source_id)
    if not record: return jsonify({"error": "数据源不存在", "code": 404}), 404
    return jsonify(assets.inspect_data_source(record))


@asset_bp.route("/data-sources/<source_id>/tables/<path:table_name>", methods=["GET", "OPTIONS"])
def data_source_table_detail(source_id, table_name):
    """管理员查看一个表/节点标签的字段和分页样例，不向浏览器暴露数据库连接。"""
    if request.method == "OPTIONS":
        return "", 204
    if (error := admin_only()):
        return error
    record = assets.data_source_record(source_id)
    if not record:
        return jsonify({"error": "数据源不存在", "code": 404}), 404
    try:
        return jsonify(assets.inspect_data_source_table(
            record,
            table_name,
            page=request.args.get("page", 1),
            page_size=request.args.get("page_size", 20),
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    except Exception as exc:
        logging.exception("读取数据表详情失败: source=%s table=%s", source_id, table_name)
        return jsonify({"error": f"读取表详情失败：{exc}", "code": 503}), 503


@asset_bp.route("/mappings", methods=["GET", "POST", "OPTIONS"])
def list_mappings():
    # GET 返回摘要；POST 创建一个带 Turtle 模板的新 Mapping。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    if request.method == "GET":
        return jsonify({"items": [assets.serialize_mapping(item) for item in assets.list_mappings() if item["path"].is_file()]})
    data = request.get_json(silent=True) or {}
    try:
        record = assets.create_mapping(
            data.get("dataset_id"),
            data.get("source_key"),
            data.get("name"),
            data.get("ontology_id"),
            data.get("content"),
        )
    except (ValueError, Exception) as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "Mapping 已创建", "item": assets.serialize_mapping(record)}), 201


@asset_bp.route("/mapping-generation-jobs", methods=["POST", "OPTIONS"])
def start_mapping_generation_job():
    """启动 MA4ROM 后台任务，立即返回 job id，不阻塞 Flask 请求。"""
    if request.method == "OPTIONS":
        return "", 204
    actor, error = require_admin_request()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    try:
        job = ma4rom_runner.start_job(
            data.get("name"),
            data.get("dataset_id"),
            data.get("ontology_id"),
            data.get("source_key"),
            actor["username"],
            use_cache=data.get("use_cache", True),
            force_refresh=data.get("force_refresh", False),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "映射生成任务已启动", "job": job}), 202


@asset_bp.route("/mapping-generation-jobs/<job_id>", methods=["GET", "OPTIONS"])
def get_mapping_generation_job(job_id):
    """前端定时轮询该接口，获取 MA4ROM 进度、日志和最终 Mapping。"""
    if request.method == "OPTIONS":
        return "", 204
    if (error := admin_only()):
        return error
    job = ma4rom_runner.get_job(job_id)
    if not job:
        return jsonify({"error": "Mapping 生成任务不存在", "code": 404}), 404
    return jsonify({"job": job})


@asset_bp.route("/mapping-generation-jobs/<job_id>/cancel", methods=["POST", "OPTIONS"])
def cancel_mapping_generation_job(job_id):
    """取消正在运行的 MA4ROM 任务；取消后不会登记半成品 Mapping。"""
    if request.method == "OPTIONS":
        return "", 204
    _actor, error = require_admin_request()
    if error:
        return error
    job = ma4rom_runner.cancel_job(job_id)
    if not job:
        return jsonify({"error": "Mapping 生成任务不存在", "code": 404}), 404
    return jsonify({"success": True, "message": "映射生成任务已请求取消", "job": job})


@asset_bp.route("/mappings/upload", methods=["POST", "OPTIONS"])
def upload_mapping():
    """上传 TTL Mapping，并登记数据源、源本体名称和映射数据库。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return jsonify({"error": "请选择 TTL 映射文件", "code": 400}), 400
    filename = secure_filename(uploaded.filename)
    if not filename or assets.Path(filename).suffix.lower() != ".ttl":
        return jsonify({"error": "仅支持 TTL 映射文件", "code": 400}), 400
    try:
        content = uploaded.read().decode("utf-8")
        record = assets.create_mapping(
            request.form.get("dataset_id"),
            request.form.get("source_key"),
            request.form.get("name") or assets.Path(filename).stem,
            request.form.get("ontology_id"),
            content,
        )
    except Exception as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "message": "Mapping 导入成功", "item": assets.serialize_mapping(record)}), 201


@asset_bp.route("/mappings/<mapping_id>", methods=["GET", "PUT", "OPTIONS"])
def manage_mapping(mapping_id):
    # 与本体管理相同：GET 读取 Mapping 正文，PUT 保存已通过语法校验的修改。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    # 1. 通过 URL 中 mapping_id 找到关联的数据集、数据源和 TTL 文件。
    record = assets.mapping_record(mapping_id)
    if not record or not record["path"].is_file(): return jsonify({"error": "映射文件不存在", "code": 404}), 404
    # 2A. GET：供前端编辑器加载原始 Mapping 文本。
    if request.method == "GET": return jsonify({**assets.serialize_mapping(record), "content": record["path"].read_text(encoding="utf-8")})

    # 2B. PUT：校验新 Mapping 内容，避免非法 Turtle 覆盖原有文件。
    content = (request.get_json(silent=True) or {}).get("content")
    try: triples = assets.validate_mapping_content(content)
    except Exception as exc: return jsonify({"error": f"语法检查未通过：{exc}", "code": 422}), 422
    # 3. 校验通过后持久化到磁盘，并将最新信息返回给前端。
    record["path"].write_text(content, encoding="utf-8")
    return jsonify({"success": True, "message": "映射文件已保存", "triples": triples, **assets.serialize_mapping(record)})


@asset_bp.route("/mappings/<mapping_id>/validate", methods=["POST", "OPTIONS"])
def validate_mapping(mapping_id):
    # Mapping 校验接口同样只验证文本，不执行保存。
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    record = assets.mapping_record(mapping_id)
    if not record: return jsonify({"error": "映射文件不存在", "code": 404}), 404
    try: triples = assets.validate_mapping_content((request.get_json(silent=True) or {}).get("content"))
    except Exception as exc: return jsonify({"valid": False, "error": f"语法检查未通过：{exc}", "code": 422}), 422
    return jsonify({"valid": True, "message": f"语法检查通过，共解析 {triples} 条三元组", "triples": triples})


@asset_bp.route(
    "/mappings/<mapping_id>/active",
    methods=["PUT", "POST", "OPTIONS"],
)
def set_mapping_active(mapping_id):
    """切换关系库 Mapping；POST 兼容会拦截 PUT 的部署入口。"""
    if request.method == "OPTIONS":
        return "", 204
    actor, error = require_admin_request()
    if error:
        return error
    active = (request.get_json(silent=True) or {}).get("active")
    if not isinstance(active, bool):
        return jsonify({"error": "active 必须是布尔值", "code": 400}), 400
    try:
        record = assets.set_mapping_active(mapping_id, active)
    except Exception as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    logging.info(
        "Mapping 活动状态已修改: id=%s active=%s editor=%s",
        mapping_id,
        active,
        actor["username"],
    )
    return jsonify({
        "success": True,
        "message": "Mapping 已启用" if active else "Mapping 已停用，已切换到其他活动映射",
        "item": assets.serialize_mapping(record),
    })


@asset_bp.route("/mappings/<mapping_id>/graph", methods=["GET", "OPTIONS"])
def visualize_mapping(mapping_id):
    """解析 R2RML，返回“数据层 → 映射层 → 本体层”分层图。"""
    if request.method == "OPTIONS": return "", 204
    if (error := admin_only()): return error
    record = assets.mapping_record(mapping_id)
    if not record or not record["path"].is_file():
        return jsonify({"error": "映射文件不存在", "code": 404}), 404
    try:
        return jsonify(visualization_service.mapping_to_cytoscape(
            record["path"],
            record["name"],
            record["ontology_name"],
            record["source"],
            record["engine"],
        ))
    except Exception as exc:
        logging.exception("Mapping 图谱转换失败: id=%s", mapping_id)
        return jsonify({"error": f"Mapping 图谱转换失败：{exc}", "code": 422}), 422


@asset_bp.route("/mappings/<mapping_id>/metadata", methods=["PUT", "OPTIONS"])
def update_mapping_metadata(mapping_id):
    """修改 Mapping 名称、数据源、源本体名称和映射数据库。"""
    if request.method == "OPTIONS": return "", 204
    actor, error = require_admin_request()
    if error: return error
    data = request.get_json(silent=True) or {}
    try:
        record = assets.update_mapping_metadata(
            mapping_id,
            data.get("name"),
            data.get("ontology_id"),
            data.get("dataset_id"),
            data.get("source_key"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    logging.info("Mapping 元数据已修改: id=%s editor=%s", mapping_id, actor["username"])
    return jsonify({"success": True, "message": "Mapping 信息已保存", "item": assets.serialize_mapping(record)})


@asset_bp.route("/mappings/<mapping_id>/delete", methods=["POST", "OPTIONS"])
def delete_mapping(mapping_id):
    """删除 Mapping 配置；无其他引用时同时删除本地 TTL 文件。"""
    if request.method == "OPTIONS": return "", 204
    actor, error = require_admin_request()
    if error: return error

    record = assets.mapping_record(mapping_id)
    if not record or not record["path"].is_file():
        return jsonify({"error": "映射文件不存在", "code": 404}), 404
    try:
        assets.delete_mapping_asset(mapping_id)
    except (OSError, ValueError):
        logging.exception("删除 Mapping 失败: id=%s", mapping_id)
        return jsonify({"error": "删除 Mapping 文件失败", "code": 500}), 500

    logging.info("Mapping 已删除: id=%s editor=%s", mapping_id, actor["username"])
    return jsonify({"success": True, "message": "Mapping 已删除"})
