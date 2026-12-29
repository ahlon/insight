"""知识库同步目标注册表（与数据源平台解耦，通过 --target 或 config.json 选择目标）。

已实现目标：在 TARGET_CLASSES 中注册 KnowledgeBaseTarget 子类。
规划中目标：列在 PLANNED_SPECS 中，提供配置默认值、凭证说明与接口设计约束；
           后续实现时只需写 kb_backends/<key>.py 并调用 register_target() 即可自动接管。
"""

from .base import (
    KnowledgeBaseTarget,
    PlannedTarget,
    UPLOAD_MODES,
    ensure_state_bucket,
)
from .yuque import YuqueTarget

TARGET_CLASSES = {
    "yuque": YuqueTarget,
}

TARGET_ORDER = ["yuque", "feishu", "ima", "obsidian"]

PLANNED_SPECS = {
    "feishu": {
        "key": "feishu",
        "label": "飞书文档",
        "defaults": {
            "app_id": "",
            "app_secret": "",
            "folder_token": "",
            "wiki_space_id": "",
            "parent_node_token": "",
            "interval": 1.0,
            "merged_dir_title": "文章收藏",
        },
        "auth_note": "飞书开放平台自建应用 app_id + app_secret（tenant_access_token），或用户 access_token；环境变量可用 FEISHU_APP_ID / FEISHU_APP_SECRET。",
        "notes": [
            "文档引用 ref 使用飞书 document_id（或 obj_token），存于 state.json 的 targets.feishu 下。",
            "容器标识为云空间文件夹 folder_token 或知识库节点 parent_node_token；merged_dir_title 作为目标文件夹名。",
            "正文为 Markdown：可走飞书导入（import task）或转换为 docx 块批量写入；更新前需先清空或替换已有块，保证按月文档可幂等覆盖。",
        ],
    },
    "ima": {
        "key": "ima",
        "label": "ima 知识库",
        "defaults": {
            "mode": "notes",
            "knowledge_base_id": "",
            "client_id": "",
            "api_key": "",
            "interval": 2.0,
            "merged_dir_title": "文章收藏",
        },
        "auth_note": "IMA OpenAPI 的 client_id + api_key（ima.qq.com/agent-interface 获取）；环境变量 IMA_OPENAPI_CLIENTID / IMA_OPENAPI_APIKEY。",
        "notes": [
            "mode='notes'：调用 notes import_doc 创建笔记，正文必须为合法 UTF-8；注意 IMA 笔记仅支持 append_doc 追加、不支持整篇覆盖——月文档变更建议新建当月笔记并在 refs 中换绑新 note_id，或按日期分块追加。",
            "mode='knowledge_base'：上传 Markdown/HTML 文件到指定 knowledge_base_id（create_media → 临时 COS → add_knowledge），同名重复条目需先查重处理。",
            "IMA 知识库无树状文件夹层级，supports_containers 可设为 False，以 merged_dir_title 前缀或笔记命名体现归属。",
        ],
    },
    "obsidian": {
        "key": "obsidian",
        "label": "Obsidian",
        "defaults": {
            "vault_path": "",
            "sub_dir": "文章收藏",
            "format": "markdown",
        },
        "auth_note": "纯本地文件系统，无需 token；只需填写 vault_path（Obsidian 仓库根目录绝对路径）。",
        "notes": [
            "目标容器即本地文件夹 <vault_path>/<sub_dir>/，ensure_container 只需 os.makedirs(..., exist_ok=True) 并返回路径。",
            "文档引用 ref 为本地 .md 文件绝对路径（或相对路径），create/update 直接幂等写入文章收藏-YYYY年MM月.md 与汇总文件。",
            "Obsidian 原生支持标准 Markdown 链接与 [[双链]]；当前导出的普通 Markdown 链接可直接使用，也可后续加 frontmatter（tags/月份/来源）便于检索。",
        ],
    },
}

TARGET_ALIASES = {
    "yuque": "yuque", "语雀": "yuque",
    "feishu": "feishu", "lark": "feishu", "飞书": "feishu", "飞书文档": "feishu",
    "ima": "ima", "ima知识库": "ima", "ima copilot": "ima",
    "obsidian": "obsidian", "ob": "obsidian", "黑曜石": "obsidian",
}


def register_target(cls):
    """注册新的知识库目标实现（KnowledgeBaseTarget 子类）。注册后 CLI --target、config.json sync.target 均可识别。"""
    key = cls.key
    if not key:
        raise ValueError("注册目标必须设置非空 key")
    TARGET_CLASSES[key] = cls
    PLANNED_SPECS.pop(key, None)
    TARGET_ALIASES[key] = key
    TARGET_ALIASES[key.lower()] = key
    if getattr(cls, "label", ""):
        TARGET_ALIASES[cls.label] = key
    if key not in TARGET_ORDER:
        TARGET_ORDER.append(key)
    return cls


def norm_target_key(name):
    raw = (name or "").strip()
    s = raw.lower()
    if not s:
        raise ValueError("知识库目标不能为空，可选：%s" % " / ".join(TARGET_ORDER))
    if raw in TARGET_ALIASES:
        return TARGET_ALIASES[raw]
    if s in TARGET_CLASSES or s in PLANNED_SPECS:
        return s
    if s in TARGET_ALIASES:
        return TARGET_ALIASES[s]
    raise ValueError("不支持的知识库目标：%s（可选：%s）" % (name, " / ".join(TARGET_ORDER)))


def is_implemented(key):
    return norm_target_key(key) in TARGET_CLASSES


def default_target_configs():
    out = {}
    for key in TARGET_ORDER:
        if key in TARGET_CLASSES:
            out[key] = dict(TARGET_CLASSES[key].default_config())
        else:
            out[key] = dict(PLANNED_SPECS[key]["defaults"])
    return out


def list_targets():
    """返回目标概览列表：{key, label, implemented}。"""
    out = []
    for key in TARGET_ORDER:
        if key in TARGET_CLASSES:
            cls = TARGET_CLASSES[key]
            out.append({"key": key, "label": cls.label, "implemented": True})
        else:
            out.append({"key": key, "label": PLANNED_SPECS[key]["label"], "implemented": False})
    return out


def create_target(key, cfg, args=None, st=None, save_state_fn=None):
    key = norm_target_key(key)
    if key in TARGET_CLASSES:
        return TARGET_CLASSES[key](cfg, args=args, st=st, save_state_fn=save_state_fn)
    return PlannedTarget(PLANNED_SPECS[key], cfg, args=args, st=st, save_state_fn=save_state_fn)
