#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insight —— 个人收藏 AI 总结与兴趣洞察命令行工具（按日 / 按周 / 按月 / 按年）

支持今日头条、知乎、小红书、B站收藏数据的主题聚类、兴趣迁移对比、跨平台交叉信号、
精选重读与行动建议，输出 Markdown + HTML，可自动上传到语雀等知识库对应目录。

常用方式：
  insight                                  进入交互式菜单
  insight --monthly                        生成月度洞察（默认取本地最新有数据的月份）
  insight --daily --date today             生成今日日度洞察
  insight --weekly --prev                  生成上一完整周（周一至周日）洞察
  insight -w 2026-W52                      生成指定 ISO 周洞察
  insight --yearly --year 2026             生成年度洞察
  insight --dry-run --weekly               预检周期与上传计划（不调模型、不写线上）
  insight config --ai-provider codebuddy-cli  切换模型通道
  insight doctor                           AI 模型通道自检
  insight status                           查看数据源条数、覆盖日期与同步概况
"""

__version__ = "1.1.0"

import argparse
import glob
import html as _html
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import termios
import tty
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.realpath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from kb_backends import create_target, default_target_configs, norm_target_key
from kb_backends.base import ensure_state_bucket
from ai_insights import (
    AI_DEFAULT_CONFIG,
    cmd_insights as _core_cmd_insights,
    doctor_report as _core_doctor_report,
)

PROVIDER_ALIASES = {
    "codex": "codex-cli", "codex-cli": "codex-cli",
    "codebuddy": "codebuddy-cli", "codebuddy-cli": "codebuddy-cli", "cbc": "codebuddy-cli",
    "auto": "auto", "openai": "openai", "ollama": "ollama",
    "claude": "claude-cli", "claude-cli": "claude-cli", "local": "local",
}
PROVIDER_CHOICES_HINT = "codex-cli / codebuddy-cli / auto / openai / ollama / claude-cli / local"

PLATFORM_ORDER = ["toutiao", "zhihu", "xiaohongshu", "bilibili"]
PLATFORM_SHORT = {
    "toutiao": "头条", "zhihu": "知乎", "xiaohongshu": "小红书", "bilibili": "B站",
    "notea": "小记", "dida": "滴答", "doubao": "豆包", "workbuddy": "WorkBuddy",
}
SRC_TAGS = {
    "toutiao": "【头条】", "zhihu": "【知乎】", "xiaohongshu": "【小红书】", "bilibili": "【B站】",
    "notea": "【小记】", "dida": "【滴答】", "doubao": "【豆包】", "workbuddy": "【WorkBuddy】",
}
PLATFORM_FULL = {
    "toutiao": "今日头条", "zhihu": "知乎", "xiaohongshu": "小红书", "bilibili": "哔哩哔哩",
    "notea": "语雀小记", "dida": "滴答清单", "doubao": "豆包对话", "workbuddy": "WorkBuddy 对话",
}
NOTE_WEB_URL = "https://www.yuque.com/dashboard/notes"
NOTE_TIME_FIELDS = ("created_at", "updated_at")
DIDA_WEB_URL = "https://www.dida365.com/"
DIDA_TIME_MODES = ("completed_or_created", "completed", "created", "due")
DIDA_SOURCES = ("cli", "mcp", "auto", "local")
DIDA_DEFAULT_MCP_URL = "https://mcp.dida365.com"
DIDA_API_PAGE_CAP = 200  # 滴答开放接口单次查询返回上限（完成/筛选接口均实测 200 条封顶）
COREDATA_EPOCH_OFFSET = 978307200  # Apple CoreData CFAbsoluteTime (2001-01-01 UTC) → Unix 秒偏移

PALETTE_CSS = """
  :root {
    color-scheme: light dark;
    --bg: #ffffff;
    --fg: #1f2328;
    --fg-soft: #3f4653;
    --muted: #667085;
    --faint: #98a1ae;
    --rule: #e5e7eb;
    --rule-soft: #f1f2f4;
    --surface: #f6f8fa;
    --tag-bg: #eef1f5;
    --tag-fg: #4b5563;
    --accent: #1d5fd6;
    --hover: #fafbfc;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #15171b;
      --fg: #e6e8ec;
      --fg-soft: #cdd2da;
      --muted: #9aa3af;
      --faint: #737c88;
      --rule: #2b2f37;
      --rule-soft: #23262d;
      --surface: #1c1f25;
      --tag-bg: #262a32;
      --tag-fg: #b7bec9;
      --accent: #7aa7ff;
      --hover: #1a1d22;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--fg);
         font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB",
                      "Microsoft YaHei", "Segoe UI", sans-serif;
         font-size: 16px; line-height: 1.85; -webkit-font-smoothing: antialiased; }
  a { color: var(--accent); }
  .dot { margin: 0 .5em; color: var(--faint); }
  @media print {
    :root { --bg: #fff; --fg: #1f2328; --fg-soft: #3f4653; --muted: #667085;
            --faint: #98a1ae; --rule: #e5e7eb; --rule-soft: #f1f2f4;
            --surface: #f6f8fa; --tag-bg: #eef1f5; --tag-fg: #4b5563; --accent: #1d5fd6; }
  }
"""


def log(msg=""):
    print(msg, flush=True)


def expand(path):
    return os.path.abspath(os.path.expanduser(str(path)))


# ==========================================================================
# 配置与状态
# ==========================================================================

DEFAULT_CONFIG = {
    "workdir": "",
    "data_dir": "",
    "include_notes": True,
    "notes_db": "",
    "notes_time_field": "created_at",
    "include_dida": True,
    "dida_db": "",
    "dida_time_mode": "completed_or_created",
    "dida_source": "cli",
    "dida_cli_bin": "",
    "dida_mcp_url": DIDA_DEFAULT_MCP_URL,
    "dida_token": "",
    "include_chats": True,
    "include_doubao": True,
    "include_workbuddy": True,
    "doubao_dir": "",
    "workbuddy_dir": "",
    "notify_on_complete": True,
    "notify_sound": "Glass",
    "ai": dict(AI_DEFAULT_CONFIG),
    "sync": {"target": "yuque"},
    "targets": default_target_configs(),
}


def config_path_from(args):
    p = getattr(args, "config", None)
    return expand(p) if p else os.path.join(BASE_DIR, "config.json")


def _resolve_rel_path(val, base_dir):
    val = (val or "").strip()
    if not val:
        return ""
    if os.path.isabs(os.path.expanduser(val)):
        return expand(val)
    return expand(os.path.join(base_dir, val))


def load_config(args):
    cfg_path = config_path_from(args)
    cfg_dir = os.path.dirname(cfg_path)
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    user_cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                user_cfg = json.load(f)
        except Exception as e:
            raise SystemExit("配置文件解析失败 %s: %s" % (cfg_path, e))
        if not isinstance(user_cfg, dict):
            raise SystemExit("配置文件顶层必须是 JSON 对象：%s" % cfg_path)

    for k, v in user_cfg.items():
        if k in ("targets",):
            continue
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v

    for tkey, tval in (user_cfg.get("targets") or {}).items():
        if isinstance(tval, dict):
            cfg.setdefault("targets", {}).setdefault(tkey, {}).update(tval)

    # 兼容顶层 yuque 配置块
    yq = cfg["targets"].get("yuque") or {}
    if isinstance(user_cfg.get("yuque"), dict):
        merged_yq = dict(yq)
        merged_yq.update(user_cfg["yuque"])
        yq = merged_yq
        cfg["targets"]["yuque"] = yq
    cfg["yuque"] = yq

    # workdir：放 out/、state.json 的目录（默认程序所在目录）
    wd_arg = (getattr(args, "workdir", None) or "").strip()
    if wd_arg:
        cfg["workdir"] = expand(wd_arg)
    else:
        cfg["workdir"] = _resolve_rel_path(cfg.get("workdir"), cfg_dir) or BASE_DIR

    # data_dir：收藏 JSON 数据所在目录（默认取 workdir）
    dd_arg = (getattr(args, "data_dir", None) or "").strip()
    if dd_arg:
        cfg["data_dir"] = expand(dd_arg)
    else:
        cfg["data_dir"] = _resolve_rel_path(cfg.get("data_dir"), cfg_dir) or cfg["workdir"]

    # 各扩展数据源开关与时间口径
    cfg["include_notes"] = bool(cfg.get("include_notes", True))
    if (cfg.get("notes_time_field") or "").strip() not in NOTE_TIME_FIELDS:
        cfg["notes_time_field"] = "created_at"
    cfg["include_dida"] = bool(cfg.get("include_dida", True))
    if (cfg.get("dida_time_mode") or "").strip() not in DIDA_TIME_MODES:
        cfg["dida_time_mode"] = "completed_or_created"
    if (cfg.get("dida_source") or "cli").strip() not in DIDA_SOURCES:
        cfg["dida_source"] = "cli"
    cfg["dida_mcp_url"] = (cfg.get("dida_mcp_url") or DIDA_DEFAULT_MCP_URL).strip().rstrip("/") or DIDA_DEFAULT_MCP_URL
    cfg["include_chats"] = bool(cfg.get("include_chats", True))
    cfg["include_doubao"] = bool(cfg.get("include_doubao", True))
    cfg["include_workbuddy"] = bool(cfg.get("include_workbuddy", True))
    cfg["notify_on_complete"] = bool(cfg.get("notify_on_complete", True))
    cfg["notify_sound"] = str(cfg.get("notify_sound", "Glass") or "")

    raw_target = (getattr(args, "target", None) or (cfg.get("sync") or {}).get("target") or "yuque")
    try:
        cfg.setdefault("sync", {})["target"] = norm_target_key(raw_target)
    except ValueError as e:
        raise SystemExit(str(e))

    cfg["_config_path"] = cfg_path
    return cfg


def load_state(workdir):
    p = os.path.join(workdir, "state.json")
    st = {}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            st = {}
    if not isinstance(st, dict):
        st = {}
    st.setdefault("targets", {})
    st.setdefault("platform_dirs", {})
    return st


def save_state(workdir, st):
    os.makedirs(workdir, exist_ok=True)
    p = os.path.join(workdir, "state.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)


def _atomic_write_json(path, obj):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    prev_mode = None
    if os.path.exists(path):
        try:
            prev_mode = os.stat(path).st_mode & 0o777
        except Exception:
            prev_mode = None
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    try:
        os.chmod(tmp, prev_mode if prev_mode is not None else 0o600)
    except Exception:
        pass
    os.replace(tmp, path)


# ==========================================================================
# 收藏数据源（读取 <plat>/favorites.json 紧凑记录）
# ==========================================================================

def _record_file_for(data_dir, plat):
    cands = [
        os.path.join(data_dir, plat, "favorites.json"),
        os.path.join(data_dir, "data", plat, "favorites.json"),
        os.path.join(data_dir, plat + ".json"),
    ]
    if plat == "toutiao":
        cands += [
            os.path.join(data_dir, "favorites.json"),
            os.path.join(data_dir, "data", "favorites.json"),
        ]
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def load_records(data_dir, plat):
    fp = _record_file_for(data_dir, plat)
    if not fp:
        return []
    try:
        with open(fp, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception as e:
        log("读取收藏文件失败 %s：%s" % (fp, e))
        return []
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict) and isinstance(obj.get("items"), list):
        return [r for r in obj["items"] if isinstance(r, dict)]
    return []


def load_merged_records(data_dir):
    merged = []
    for plat in PLATFORM_ORDER:
        for r in load_records(data_dir, plat):
            if not r.get("at"):
                continue
            r2 = dict(r)
            r2["_plat"] = plat
            merged.append(r2)
    return merged


def kind_of(r):
    p = r.get("_plat")
    if p == "notea" or r.get("_is_note"):
        return "笔记"
    if p == "dida" or r.get("_is_task"):
        return "任务"
    if p in ("doubao", "workbuddy") or r.get("_is_chat"):
        return "对话"
    k = r.get("kind")
    if k in ("视频", "文章", "图文"):
        return k
    ct = r.get("ct")
    if ct == 60:
        return "文章"
    if ct in (0, 49):
        return "视频"
    return "图文"


# --------------------------------------------------------------------------
# 语雀小记 / 笔记数据源（notea 的 SQLite 数据文件 notea.db，只读打开）
# --------------------------------------------------------------------------

def resolve_notes_db(cfg, args=None):
    """解析 notea 数据库路径：--notes-db > config.json notes_db > 环境变量 NOTEA_HOME / YUQUE_NOTES_HOME > ~/.notea/data/notea.db。"""
    p = (getattr(args, "notes_db", None) or "").strip() if args is not None else ""
    if p:
        return expand(p)
    p = (cfg.get("notes_db") or "").strip()
    if p:
        if os.path.isabs(os.path.expanduser(p)):
            return expand(p)
        return _resolve_rel_path(p, os.path.dirname(cfg.get("_config_path") or os.path.join(BASE_DIR, "config.json")))
    home_env = (os.environ.get("NOTEA_HOME") or os.environ.get("YUQUE_NOTES_HOME") or "").strip()
    if home_env:
        return os.path.join(expand(home_env), "data", "notea.db")
    return os.path.join(os.path.expanduser("~"), ".notea", "data", "notea.db")


def should_include_notes(cfg, args=None):
    if args is not None:
        if getattr(args, "no_notes", False):
            return False
        if getattr(args, "with_notes", False):
            return True
    return bool(cfg.get("include_notes", True))


def _iso_to_ts(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return None


def _decode_card_value(raw_attr):
    s = _html.unescape(raw_attr or "")
    if s.startswith("data:"):
        s = s[5:]
    if not s.lstrip().startswith("{") and "%" in s:
        try:
            s2 = urllib.parse.unquote(s)
            if s2.lstrip().startswith("{"):
                s = s2
        except Exception:
            pass
    try:
        return json.loads(s)
    except Exception:
        return None


def _card_plain_text(m):
    tag = m.group(0)
    nm = re.search(r'\bname="([^"]+)"', tag)
    cname = nm.group(1) if nm else ""
    vm = re.search(r'\bvalue="([^"]*)"', tag)
    val = _decode_card_value(vm.group(1)) if vm else None
    if not isinstance(val, dict):
        return " "

    def _d(k):
        d = val.get("detail")
        return d.get(k) if isinstance(d, dict) else None

    if val.get("code"):
        code = re.sub(r"\s+", " ", str(val["code"])).strip()
        return " 代码：" + code[:300] + " "
    if cname == "image":
        return " [图片] " if val.get("src") else " "

    title = val.get("text") or _d("title") or val.get("title") or ""
    u = val.get("src") or val.get("url") or ""
    title = str(title).strip() if title else ""
    if title and u:
        if title == u or (title.startswith(u[:60]) and len(title) < len(u) + 5):
            return " %s " % u
        return " %s（%s） " % (title, u)
    tail = (u or title).strip()
    return (" " + tail + " ") if tail else " "


def lake_html_to_title_and_text(raw):
    """把 notea 存的语雀 Lake HTML 正文提取为（首行摘要标题, 干净纯文本摘要）。"""
    if not raw:
        return "", ""
    text = re.sub(r"<!doctype\s+lake[^>]*>", " ", str(raw), flags=re.I)
    text = re.sub(r"<meta[^>]*?>", " ", text, flags=re.I)
    text = re.sub(r"<card\b[^>]*?>", _card_plain_text, text, flags=re.S)
    text = re.sub(r"</card>", " ", text)
    text = re.sub(r"<cursor\b[^>]*?(?:/>|>\s*</cursor>|>)", " ", text, flags=re.S)
    text = re.sub(r"</cursor>", " ", text)
    # 块级结束标签与换行标签转为换行，方便取首行作为标题
    text = re.sub(r"</(?:p|div|li|h[1-6]|blockquote|tr)>|<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = _html.unescape(text).replace("​", "").replace("\xa0", " ")
    lines = []
    for ln in text.splitlines():
        ln = re.sub(r"\s+", " ", ln).strip()
        if ln:
            lines.append(ln)
    if not lines:
        return "", ""
    first = lines[0]
    title = re.sub(r"\s+", " ", first).strip()
    if len(title) > 48:
        title = title[:48].rstrip() + "…"
    plain = " ".join(lines)
    return title, plain


def load_notea_records(db_path, time_field="created_at"):
    """从 notea 的 SQLite 库只读读取笔记，转成与收藏相同字段的紧凑记录（at 为 Unix 秒，_plat='notea'）。"""
    if not os.path.isfile(db_path):
        return []
    col = time_field if time_field in NOTE_TIME_FIELDS else "created_at"
    try:
        uri = Path(db_path).as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            rows = conn.execute("SELECT id, %s, content FROM notes" % col).fetchall()
        finally:
            conn.close()
    except Exception as e:
        log("读取笔记数据库失败 %s：%s" % (db_path, e))
        return []

    out = []
    for nid, t_str, content in rows:
        ts = _iso_to_ts(t_str)
        if not ts:
            continue
        title, plain = lake_html_to_title_and_text(content)
        if not plain and not title:
            continue
        out.append({
            "id": "note-%s" % nid,
            "at": ts,
            "t": title or ("小记 #%s" % nid),
            "ab": plain or title,
            "au": "我",
            "kind": "笔记",
            "u": NOTE_WEB_URL,
            "_plat": "notea",
            "_is_note": True,
            "note_id": nid,
        })
    return out


def _notea_db_summary(db_path, time_field="created_at"):
    """只读快速统计 notea 库总条数与指定时间字段的覆盖日期（不做全文 HTML 解析）。"""
    if not os.path.isfile(db_path):
        return None, "数据库文件不存在"
    col = time_field if time_field in NOTE_TIME_FIELDS else "created_at"
    try:
        conn = sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            total, lo, hi = conn.execute("SELECT COUNT(*), MIN(%s), MAX(%s) FROM notes" % (col, col)).fetchone()
        finally:
            conn.close()
    except Exception as e:
        return None, "读取失败：%s" % e
    def _fmt(s):
        ts = _iso_to_ts(s)
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "—"
    return int(total or 0), "%s 至 %s（按 %s）" % (_fmt(lo), _fmt(hi), col)


# --------------------------------------------------------------------------
# 滴答清单数据源（TickTick Mac CoreData SQLite，只读打开，离线秒出含已完成任务）
# --------------------------------------------------------------------------

def _default_dida_db():
    return os.path.join(os.path.expanduser("~"), "Library", "Group Containers",
                        "75TY9UT8AY.com.TickTick.task.mac", "OSXCoreDataObjC.storedata")


def _resolve_cfg_path(cfg, raw_path):
    if os.path.isabs(os.path.expanduser(raw_path)):
        return expand(raw_path)
    return _resolve_rel_path(raw_path, os.path.dirname(cfg.get("_config_path") or os.path.join(BASE_DIR, "config.json")))


def resolve_dida_db(cfg, args=None):
    p = (getattr(args, "dida_db", None) or "").strip() if args is not None else ""
    if p:
        return expand(p)
    p = (cfg.get("dida_db") or "").strip()
    if p:
        return _resolve_cfg_path(cfg, p)
    return _default_dida_db()


def should_include_dida(cfg, args=None):
    if args is not None:
        if getattr(args, "no_dida", False):
            return False
        if getattr(args, "with_dida", False):
            return True
    return bool(cfg.get("include_dida", True))


def _cd_ts(v):
    """CoreData CFAbsoluteTime（秒）→ Unix 秒。"""
    try:
        return int(float(v) + COREDATA_EPOCH_OFFSET) if v is not None and v != "" else None
    except Exception:
        return None


def load_dida_records(db_path, time_mode="completed_or_created"):
    """读取滴答本地任务库（只读），按 dida_time_mode 生成记录：
    - completed_or_created（默认）：已完成任务按完成时间、未完成任务按创建时间归期（每任务最多一条）
    - completed：只取已完成任务，按完成时间归期
    - created：所有未删除任务按创建时间归期
    - due：有到期时间的任务按到期时间归期
    """
    if not os.path.isfile(db_path):
        return []
    mode = time_mode if time_mode in DIDA_TIME_MODES else "completed_or_created"
    try:
        conn = sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            proj_map = {r[0]: (r[1] or "") for r in conn.execute("SELECT ZENTITYID, ZNAME FROM ZTTPROJECT")}
            rows = conn.execute(
                "SELECT ZENTITYID, ZTITLE, ZCONTENT, ZDEZCRIPTION, ZSTRINGOFTAGS, "
                "ZCREATIONDATE, ZCOMPLETIONDATE, ZSTARTDATE, ZSTATUS FROM ZTTTASK "
                "WHERE ZDELETIONSTATUS = 0 AND (ZSTATUS IS NULL OR ZSTATUS != -1)"
            ).fetchall()
        finally:
            conn.close()
    except Exception as e:
        log("读取滴答任务数据库失败 %s：%s" % (db_path, e))
        return []

    out = []
    for eid, title, content, desc, tags, c_v, comp_v, due_v, status in rows:
        title = re.sub(r"\s+", " ", (title or "")).strip()
        if not title:
            continue
        c_ts, comp_ts, due_ts = _cd_ts(c_v), _cd_ts(comp_v), _cd_ts(due_v)
        if mode == "created":
            at, state_label = c_ts, "新建/未完成任务"
        elif mode == "completed":
            at, state_label = comp_ts, "已完成"
        elif mode == "due":
            at, state_label = due_ts, "到期事项"
        else:
            if comp_ts:
                at, state_label = comp_ts, "已完成"
            else:
                at, state_label = c_ts, "待办（按创建时间）"
        if not at:
            continue
        proj = proj_map.get(eid) or ""
        note = (content or desc or "").strip()
        note = re.sub(r"\s+", " ", note)[:300]
        if isinstance(tags, list):
            tag_str = " ".join("#" + str(t).strip() for t in tags if str(t).strip())
        elif tags and isinstance(tags, str):
            tag_str = tags if tags.startswith("#") else " ".join("#" + t for t in re.split(r"[,，\s]+", tags) if t)
        else:
            tag_str = ""
        meta = "状态：%s" % state_label + ("｜清单：%s" % proj if proj else "")
        if tag_str:
            meta += "｜标签：%s" % tag_str
        ab = meta + ("｜备注：%s" % note if note else "")
        out.append({
            "id": "dida-%s" % (eid or hashlib_sha1_short(title + str(at))),
            "at": at,
            "t": title,
            "ab": ab,
            "au": proj or "滴答清单",
            "kind": "任务",
            "u": DIDA_WEB_URL,
            "_plat": "dida",
            "_is_task": True,
        })
    return out




# --------------------------------------------------------------------------
# 滴答清单远程数据源：dida-cli 子命令（--json）与官方远程 MCP（Streamable HTTP JSON-RPC）
# token 仅用于内存请求头，绝不打印、不落盘到公开文件。
# --------------------------------------------------------------------------

_DIDA_MCP_SESSION = {"key": None, "session_id": "", "initialized": False, "next_id": 1}
_DIDA_PROJ_CACHE = {}


def resolve_dida_source(cfg, args=None):
    if args is not None and getattr(args, "dida_source", None):
        return args.dida_source
    s = (cfg.get("dida_source") or "cli").strip()
    return s if s in DIDA_SOURCES else "cli"


def _dida_token(cfg):
    tok = (cfg.get("dida_token") or "").strip()
    if tok:
        return tok
    tok = (os.environ.get("DIDA_TOKEN") or os.environ.get("DIDA_ACCESS_TOKEN") or "").strip()
    if tok:
        return tok
    cj = os.path.join(os.path.expanduser("~"), ".config", "dida-cli", "config.json")
    if os.path.isfile(cj):
        try:
            with open(cj, encoding="utf-8") as f:
                return str((json.load(f) or {}).get("access_token") or "").strip()
        except Exception:
            return ""
    return ""


def _require_dida_token(cfg):
    tok = _dida_token(cfg)
    if not tok:
        raise RuntimeError("未找到滴答 access_token（请先运行 dida auth 登录或配置 API 口令于 ~/.config/dida-cli/config.json，或设置环境变量 DIDA_TOKEN）")
    return tok


def find_dida_cli(cfg, args=None):
    raw = ""
    if args is not None and getattr(args, "dida_cli_bin", None):
        raw = args.dida_cli_bin.strip()
    if not raw:
        raw = (cfg.get("dida_cli_bin") or "").strip()
    if raw:
        ep = expand(raw)
        return ep if (os.path.isfile(ep) and os.access(ep, os.X_OK)) else ""
    for name in ("dida-cli", "dida"):
        w = shutil.which(name)
        if w:
            return w
    home = os.path.expanduser("~")
    nvm_bins = sorted(glob.glob(os.path.join(home, ".nvm", "versions", "node", "*", "bin", "dida-cli")),
                      key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)
    cands = nvm_bins + [
        os.path.join(home, ".nvm", "current", "bin", "dida-cli"),
        os.path.join(home, ".local", "bin", "dida-cli"),
        "/usr/local/bin/dida-cli",
        "/opt/homebrew/bin/dida-cli",
    ]
    for c in cands:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def _dida_cli_env(bin_path):
    env = dict(os.environ)
    # 注意不能用 realpath：dida-cli 是软链，realpath 指向包目录 dist/，那里没有 node 可执行文件
    bin_dir = os.path.dirname(os.path.abspath(bin_path))
    env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
    env["NO_COLOR"] = "1"
    return env


def _run_dida_cli_json(cfg, bin_path, cli_args, timeout=60):
    cmd = [bin_path] + list(cli_args) + ["--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, env=_dida_cli_env(bin_path))
    except subprocess.TimeoutExpired:
        raise RuntimeError("dida-cli %s 超时（%ds）" % (" ".join(cli_args[:2]), timeout))
    except Exception as e:
        raise RuntimeError("dida-cli 启动失败：%s" % e)
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    err = (proc.stderr or b"").decode("utf-8", errors="replace")
    out = re.sub(r"\x1b\[[0-9;]*m", "", out).strip()
    if proc.returncode != 0:
        tail = (err or out)[-240:].strip()
        raise RuntimeError("dida-cli %s 退出码 %s：%s" % (" ".join(cli_args[:2]), proc.returncode, tail))
    # 兼容命令输出前夹杂彩色 banner 的情况，从首个 JSON 起始符开始解析
    starts = [i for i in (out.find("["), out.find("{")) if i >= 0]
    if not starts:
        raise RuntimeError("dida-cli %s 未输出 JSON" % " ".join(cli_args[:2]))
    s = out[min(starts):]
    try:
        data = json.loads(s)
    except Exception:
        # 若尾部有额外提示行，尝试 raw_decode 解析首个完整 JSON 值
        data, _ = json.JSONDecoder().raw_decode(s)
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, dict)]


def _dida_iso_local(dt):
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.strftime("%Y-%m-%dT%H:%M:%S%z")


def _dida_local_tz_name():
    tz_path = os.path.realpath("/etc/localtime")
    if "zoneinfo/" in tz_path:
        return tz_path.split("zoneinfo/", 1)[1]
    return ""


def _mcp_http_post(url, headers, payload, timeout=40):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = dict(headers)
    hdrs["Content-Type"] = "application/json"
    # MCP 规范要求 Accept 同时包含 application/json 与 text/event-stream，否则服务器返回 406
    hdrs["Accept"] = "application/json, text/event-stream"
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        raw = resp.read().decode("utf-8", errors="replace")
        ctype = resp.headers.get("Content-Type", "")
    msgs = []
    if "text/event-stream" in ctype or raw.lstrip().startswith(("event:", "data:")):
        for line in raw.splitlines():
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if chunk:
                    try:
                        msgs.append(json.loads(chunk))
                    except Exception:
                        pass
    elif raw.strip():
        obj = json.loads(raw)
        msgs = obj if isinstance(obj, list) else [obj]
    return msgs, sid


def _mcp_call_tool(cfg, tool_name, arguments, timeout=45):
    tok = _require_dida_token(cfg)
    url = (cfg.get("dida_mcp_url") or DIDA_DEFAULT_MCP_URL).strip().rstrip("/")
    skey = (url, tok[-6:])
    if _DIDA_MCP_SESSION["key"] != skey:
        _DIDA_MCP_SESSION.update({"key": skey, "session_id": "", "initialized": False})
    headers = {"Authorization": "Bearer %s" % tok}
    if _DIDA_MCP_SESSION["session_id"]:
        headers["Mcp-Session-Id"] = _DIDA_MCP_SESSION["session_id"]

    if not _DIDA_MCP_SESSION["initialized"]:
        init_params = {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "insight", "version": "1.0"}}
        msgs, sid = _mcp_http_post(url, headers, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": init_params}, timeout=timeout)
        if sid:
            _DIDA_MCP_SESSION["session_id"] = sid
            headers["Mcp-Session-Id"] = sid
        for m in msgs:
            if isinstance(m, dict) and m.get("error"):
                raise RuntimeError("MCP initialize 失败：%s" % str(m["error"].get("message") or m["error"])[:200])
        try:
            _mcp_http_post(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, timeout=15)
        except Exception:
            pass
        _DIDA_MCP_SESSION["initialized"] = True

    _DIDA_MCP_SESSION["next_id"] += 1
    rid = _DIDA_MCP_SESSION["next_id"]
    params = {"name": tool_name, "arguments": arguments}
    msgs, sid = _mcp_http_post(url, headers, {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": params}, timeout=timeout)
    if sid:
        _DIDA_MCP_SESSION["session_id"] = sid
    result = None
    for m in msgs:
        if not isinstance(m, dict):
            continue
        if m.get("error"):
            raise RuntimeError("MCP %s 报错：%s" % (tool_name, str(m["error"].get("message") or m["error"])[:200]))
        if m.get("id") == rid or result is None:
            result = m.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("MCP %s 返回为空" % tool_name)
    content = result.get("content") or []
    if result.get("isError"):
        err_txt = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict))[:200]
        raise RuntimeError("MCP %s isError：%s" % (tool_name, err_txt))

    sc = result.get("structuredContent")
    if isinstance(sc, dict) and isinstance(sc.get("result"), list):
        return [x for x in sc["result"] if isinstance(x, dict)]
    if isinstance(sc, list):
        return [x for x in sc if isinstance(x, dict)]

    out = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == "text":
            t = (b.get("text") or "").strip()
            if not t:
                continue
            try:
                obj = json.loads(t)
            except Exception:
                continue
            if isinstance(obj, list):
                out.extend(x for x in obj if isinstance(x, dict))
            elif isinstance(obj, dict):
                out.append(obj)
    return out


def _dida_projects(cfg, backend, bin_path=""):
    ckey = (backend, bin_path or (cfg.get("dida_mcp_url") or DIDA_DEFAULT_MCP_URL))
    if ckey in _DIDA_PROJ_CACHE:
        return _DIDA_PROJ_CACHE[ckey]
    if backend == "cli":
        plist = _run_dida_cli_json(cfg, bin_path, ["project", "list"])
    else:
        plist = _mcp_call_tool(cfg, "list_projects", {})
    pmap = {}
    for p in plist:
        pid = str(p.get("id") or "")
        if pid:
            pmap[pid] = str(p.get("name") or "").strip()
    _DIDA_PROJ_CACHE[ckey] = pmap
    return pmap


def _split_intervals_for_due(start_dt, end_dt, max_days=14):
    """list_undone_tasks_by_date 最大查询区间 14 天，按 14 天切片。"""
    cur = start_dt
    step = timedelta(days=max_days)
    while cur <= end_dt:
        chunk_end = min(end_dt, cur + step - timedelta(seconds=1))
        yield cur, chunk_end
        cur = chunk_end + timedelta(seconds=1)


def _bisect_capped(fetch_fn, start_dt, end_dt):
    """按整段拉取一次；若返回条数达到接口 200 上限则二分日期区间直至每段不足上限，确保不截断。"""
    items = fetch_fn(start_dt, end_dt)
    span = int(end_dt.timestamp() - start_dt.timestamp())
    if len(items) >= DIDA_API_PAGE_CAP and span > 3600:
        mid_ts = int((start_dt.timestamp() + end_dt.timestamp()) // 2)
        mid_dt = datetime.fromtimestamp(mid_ts)
        left_end = datetime.fromtimestamp(mid_ts - 1)
        return _bisect_capped(fetch_fn, start_dt, left_end) + _bisect_capped(fetch_fn, mid_dt, end_dt)
    return items


def _dida_completed_raw(cfg, backend, bin_path, start_dt, end_dt):
    def _once(s, e):
        if backend == "cli":
            return _run_dida_cli_json(cfg, bin_path, [
                "task", "completed", "--start-date", _dida_iso_local(s), "--end-date", _dida_iso_local(e)])
        args = {"search": {"startDate": _dida_iso_local(s), "endDate": _dida_iso_local(e)}}
        tz = _dida_local_tz_name()
        if tz:
            args["client_timezone"] = tz
        return _mcp_call_tool(cfg, "list_completed_tasks_by_date", args, timeout=60)
    return _bisect_capped(_once, start_dt, end_dt)


def _dida_undone_due_raw(cfg, backend, bin_path, start_dt, end_dt):
    out = []
    for cs, ce in _split_intervals_for_due(start_dt, end_dt, 14):
        def _once(s, e):
            if backend == "cli":
                return _run_dida_cli_json(cfg, bin_path, [
                    "task", "filter", "--start-date", _dida_iso_local(s), "--end-date", _dida_iso_local(e), "--status", "0"])
            args = {"search": {"startDate": _dida_iso_local(s), "endDate": _dida_iso_local(e)}}
            tz = _dida_local_tz_name()
            if tz:
                args["client_timezone"] = tz
            return _mcp_call_tool(cfg, "list_undone_tasks_by_date", args, timeout=45)
        out.extend(_bisect_capped(_once, cs, ce))
    return out


def _dida_undone_pool_raw(cfg, backend, bin_path):
    if backend == "cli":
        return _run_dida_cli_json(cfg, bin_path, ["task", "filter", "--status", "0"])
    return _mcp_call_tool(cfg, "filter_tasks", {"filter": {"status": [0]}}, timeout=45)


def _task_iso_ts(s):
    return _iso_to_ts(s)


def _dida_task_to_record(t, pmap, at_ts, state_label, backend):
    tid = str(t.get("id") or "")
    title = re.sub(r"\s+", " ", str(t.get("title") or "")).strip()
    if not title or not at_ts:
        return None
    proj = pmap.get(str(t.get("projectId") or ""), "") or "滴答清单"
    tags = t.get("tags")
    tag_str = ""
    if isinstance(tags, list) and tags:
        tag_str = " ".join("#" + str(x).strip().lstrip("#") for x in tags if str(x).strip())
    note = re.sub(r"\s+", " ", str(t.get("content") or t.get("desc") or "")).strip()[:300]
    items = t.get("items")
    chk_str = ""
    if isinstance(items, list) and items:
        done_n = sum(1 for it in items if isinstance(it, dict) and it.get("status") == 1)
        chk_str = "子任务：%d/%d 完成" % (done_n, len(items))
    meta = "状态：%s" % state_label
    if proj:
        meta += "｜清单：%s" % proj
    if tag_str:
        meta += "｜标签：%s" % tag_str
    if chk_str:
        meta += "｜%s" % chk_str
    ab = meta + ("｜备注：%s" % note if note else "")
    return {
        "id": "dida-%s" % (tid or hashlib_sha1_short(title + str(at_ts))),
        "at": int(at_ts),
        "t": title,
        "ab": ab,
        "au": proj,
        "kind": "任务",
        "u": DIDA_WEB_URL,
        "_plat": "dida",
        "_is_task": True,
        "_src": "dida-%s" % backend,
    }


def _merge_dt_ranges(ranges):
    if not ranges:
        now = datetime.now().astimezone()
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return [(day0 - timedelta(days=60), now + timedelta(days=1))]
    norm = []
    for s, e in ranges:
        if s > e:
            s, e = e, s
        norm.append((s, e))
    norm.sort(key=lambda x: x[0])
    merged = [norm[0]]
    for s, e in norm[1:]:
        ps, pe = merged[-1]
        if s.timestamp() <= pe.timestamp() + 2:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _in_ranges(ts, ranges):
    return any(int(s.timestamp()) <= ts <= int(e.timestamp()) for s, e in ranges)


def _fetch_dida_via_backend(cfg, backend, time_mode, ranges, args=None):
    bin_path = find_dida_cli(cfg, args) if backend == "cli" else ""
    if backend == "cli" and not bin_path:
        raise RuntimeError("未找到 dida-cli 可执行文件（已搜索 PATH、~/.nvm/versions/node/*/bin/dida-cli、/usr/local/bin 等）")
    pmap = _dida_projects(cfg, backend, bin_path)
    merged_ranges = _merge_dt_ranges(ranges)
    picked = {}

    def _put(t, ts, label, prio):
        rec = _dida_task_to_record(t, pmap, ts, label, backend)
        if not rec:
            return
        key = rec["id"]
        old = picked.get(key)
        if old is None or prio > old[0]:
            picked[key] = (prio, rec)

    if time_mode in ("completed_or_created", "completed"):
        for s, e in merged_ranges:
            for t in _dida_completed_raw(cfg, backend, bin_path, s, e):
                ts = _task_iso_ts(t.get("completedTime")) or _task_iso_ts(t.get("modifiedTime"))
                _put(t, ts, "已完成", 3)
    if time_mode == "completed_or_created" or time_mode == "created":
        label = "待办（按创建时间）" if time_mode == "completed_or_created" else "新建/未完成任务"
        pool = _dida_undone_pool_raw(cfg, backend, bin_path)
        for t in pool:
            cts = _task_iso_ts(t.get("createdTime"))
            if cts and _in_ranges(cts, merged_ranges):
                _put(t, cts, label, 2 if time_mode == "completed_or_created" else 3)
        if pool:
            log("提示：滴答未完成待办池单次接口返回上限 %d 条（本次返回 %d 条），按创建时间筛选的待办可能受该上限影响；已完成任务按区间查询无此限制。" % (
                DIDA_API_PAGE_CAP, len(pool)))
    elif time_mode == "due":
        for s, e in merged_ranges:
            for t in _dida_undone_due_raw(cfg, backend, bin_path, s, e):
                ts = _task_iso_ts(t.get("dueDate")) or _task_iso_ts(t.get("startDate"))
                if ts and _in_ranges(ts, [(s, e)]):
                    _put(t, ts, "到期事项", 3)

    out = [v[1] for v in picked.values()]
    out.sort(key=lambda r: (r["at"], r["id"]))
    return out


def load_dida_remote_records(cfg, time_mode="completed_or_created", ranges=None, source=None, args=None):
    """通过 dida-cli 或官方远程 MCP 拉取指定日期区间内的滴答任务；按模式自动降级，绝不因单个通道故障中断主流程。"""
    src = source if source in DIDA_SOURCES else resolve_dida_source(cfg, args)
    if src == "local":
        db_path = resolve_dida_db(cfg, args)
        if os.path.isfile(db_path):
            return load_dida_records(db_path, time_mode)
        log("提示：dida_source=local 但未找到滴答本地数据库 %s，本次跳过滴答数据源。" % db_path)
        return []

    if src == "cli":
        chain = ["cli", "mcp"]
    elif src == "mcp":
        chain = ["mcp", "cli"]
    else:  # auto：先纯 HTTP MCP（无需拉起 node，更快），再 dida-cli
        chain = ["mcp", "cli"]

    last_err = ""
    for backend in chain:
        try:
            recs = _fetch_dida_via_backend(cfg, backend, time_mode, ranges, args)
            src_label = "dida-cli" if backend == "cli" else "官方 MCP"
            log("滴答清单：已通过 %s 读取 %d 条任务（口径 %s）。" % (src_label, len(recs), time_mode))
            return recs
        except Exception as e:
            last_err = str(e)
            next_backend = chain[chain.index(backend) + 1] if chain.index(backend) + 1 < len(chain) else "local"
            next_label = "本地 SQLite 兜底" if next_backend == "local" else ("dida-cli" if next_backend == "cli" else "官方 MCP")
            log("提示：滴答 %s 通道读取失败（%s），改用%s。" % ("dida-cli" if backend == "cli" else "官方 MCP", last_err[:200], next_label))

    db_path = resolve_dida_db(cfg, args)
    if os.path.isfile(db_path):
        recs = load_dida_records(db_path, time_mode)
        log("滴答清单：已通过本地 SQLite 兜底读取 %d 条任务（如需纯接口数据请检查 dida-cli 登录与 token）。" % len(recs))
        return recs
    log("提示：滴答清单所有数据源均不可用（%s），本次跳过滴答来源。" % last_err[:200])
    return []


def hashlib_sha1_short(s):
    import hashlib
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:10]


# --------------------------------------------------------------------------
# AI 对话记录数据源（WorkBuddy 本地 JSONL 直读 + 豆包本地导出快照 JSON）
# --------------------------------------------------------------------------

def _clean_chat_text(t):
    if not t:
        return ""
    t = re.sub(r"<system-reminder.*?</system-reminder>", "", t, flags=re.S)
    t = re.sub(r"</?user_query>", "", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _content_text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"):
                txt = b.get("text")
                if isinstance(txt, str):
                    out.append(txt)
        return "\n".join(out).strip()
    return ""


def _chat_excerpt(user_texts, bot_texts, header=""):
    us = [re.sub(r"\s+", " ", x).strip() for x in user_texts if (x or "").strip()]
    bs = [re.sub(r"\s+", " ", x).strip() for x in bot_texts if (x or "").strip()]
    u_part = "；".join(u[:180] for u in us[:8])
    if len(us) > 8:
        u_part += " …（另有 %d 条提问）" % (len(us) - 8)
    b_part = "；".join(b[:240] for b in bs[:3])
    parts = [header] if header else []
    if u_part:
        parts.append("提问：" + u_part)
    if b_part:
        parts.append("AI回答：" + b_part)
    return "｜".join(parts)[:1400]


def resolve_doubao_dir(cfg, args=None):
    p = ""
    if args is not None:
        p = (getattr(args, "doubao_dir", None) or "").strip()
    if not p:
        p = (cfg.get("doubao_dir") or "").strip()
    if p:
        if args is not None and (getattr(args, "doubao_dir", None) or "").strip() and os.path.isabs(os.path.expanduser(p)):
            return expand(p)
        return _resolve_cfg_path(cfg, p)
    return os.path.join(cfg["workdir"], "data", "doubao")


def resolve_workbuddy_dir(cfg, args=None):
    p = ""
    if args is not None:
        p = (getattr(args, "workbuddy_dir", None) or "").strip()
    if not p:
        p = (cfg.get("workbuddy_dir") or "").strip()
    if p:
        return expand(p)
    return os.path.join(os.path.expanduser("~"), ".workbuddy")


def should_include_chats(cfg, args=None):
    if args is not None:
        if getattr(args, "no_chats", False):
            return False
        if getattr(args, "with_chats", False):
            return True
    return bool(cfg.get("include_chats", True))


def load_workbuddy_records(wb_dir, cache_path=None):
    """直接读 WorkBuddy 原始会话目录 projects/*/*.jsonl 与 workbuddy.db 标题表。
    用基于 (mtime, size) 的文件级索引缓存加速重复运行（只缓存 user/assistant 纯文本，不缓存工具输出）。"""
    if not os.path.isdir(wb_dir):
        return []

    title_map = {}
    db_path = os.path.join(wb_dir, "workbuddy.db")
    if os.path.isfile(db_path):
        try:
            conn = sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                for sid, title, ctitle in conn.execute("SELECT id, title, custom_title FROM sessions"):
                    title_map[sid] = (ctitle or title or "").strip()
            finally:
                conn.close()
        except Exception:
            pass

    cache = {"files": {}}
    if cache_path and os.path.isfile(cache_path):
        try:
            cache = json.load(open(cache_path, encoding="utf-8"))
            if not isinstance(cache.get("files"), dict):
                cache = {"files": {}}
        except Exception:
            cache = {"files": {}}

    files_map = {}
    jsonl_files = glob.glob(os.path.join(wb_dir, "projects", "*", "*.jsonl"))
    dirty = False
    for path in jsonl_files:
        try:
            st = os.stat(path)
        except OSError:
            continue
        ent = cache["files"].get(path)
        if ent and ent.get("mtime") == st.st_mtime and ent.get("size") == st.st_size:
            files_map[path] = ent.get("msgs") or []
            continue
        proj = os.path.basename(os.path.dirname(path))
        file_sid = os.path.splitext(os.path.basename(path))[0]
        msgs = []
        try:
            with open(path, "rb") as fh:
                for raw in fh:
                    if b'"role"' not in raw or b'"message"' not in raw:
                        continue
                    try:
                        o = json.loads(raw)
                    except Exception:
                        continue
                    if o.get("type") != "message" or o.get("role") not in ("user", "assistant"):
                        continue
                    ts = o.get("timestamp")
                    if not isinstance(ts, (int, float)):
                        continue
                    body = _clean_chat_text(_content_text_of(o.get("content")))[:600]
                    if body:
                        msgs.append([int(ts), o["role"], body, str(o.get("sessionId") or file_sid)])
        except OSError:
            continue
        cache["files"][path] = {"mtime": st.st_mtime, "size": st.st_size, "msgs": msgs}
        files_map[path] = msgs
        dirty = True

    stale = [k for k in cache["files"] if k not in files_map]
    if stale:
        for k in stale:
            cache["files"].pop(k, None)
        dirty = True

    if dirty and cache_path:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp = cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            os.replace(tmp, cache_path)
        except OSError:
            pass

    # 按（会话 × 本地自然日）聚合成片段记录
    buckets = {}
    for path, msgs in files_map.items():
        proj = os.path.basename(os.path.dirname(path))
        for m in msgs:
            ts_ms, role, text = m[0], m[1], m[2]
            sid = m[3] if len(m) > 3 and m[3] else os.path.splitext(os.path.basename(path))[0]
            day = datetime.fromtimestamp(ts_ms / 1000).strftime("%Y-%m-%d")
            b = buckets.setdefault((day, sid), {"project": proj, "msgs": []})
            b["msgs"].append((ts_ms, role, text))

    out = []
    for (day, sid), b in sorted(buckets.items()):
        msgs = sorted(b["msgs"], key=lambda m: m[0])
        if not msgs:
            continue
        us = [m[2] for m in msgs if m[1] == "user"]
        bs = [m[2] for m in msgs if m[1] == "assistant"]
        title = title_map.get(sid) or (us[0][:24] if us else "(无标题会话)")
        header = "项目：%s｜当日 %d 问 %d 答" % (b["project"], len(us), len(bs))
        out.append({
            "id": "wb-%s-%s" % (sid[:12], day),
            "at": int(msgs[-1][0] / 1000),
            "t": title,
            "ab": _chat_excerpt(us, bs, header),
            "au": "我",
            "kind": "对话",
            "u": "workbuddy://chat/%s" % sid,
            "_plat": "workbuddy",
            "_is_chat": True,
        })
    return out


def load_doubao_records(doubao_dir):
    """读取 doubao_dir 下按自然日分片的豆包会话快照（YYYY-MM-DD.json）。"""
    if not os.path.isdir(doubao_dir):
        return []
    out = []
    for fn in sorted(os.listdir(doubao_dir)):
        if not re.match(r"^\d{4}-\d{2}-\d{2}\.json$", fn):
            continue
        try:
            data = json.load(open(os.path.join(doubao_dir, fn), encoding="utf-8"))
        except Exception:
            continue
        for s in (data or {}).get("sessions") or []:
            at = s.get("at")
            if not at:
                continue
            title = (s.get("title") or "").strip() or "豆包会话"
            us, bs = s.get("user_msgs") or [], s.get("bot_msgs") or []
            header = "%s｜当日 %d 条提问" % (s.get("project") or "豆包会话", len(us)) if s.get("project") else "豆包会话｜当日 %d 条提问" % len(us)
            out.append({
                "id": "doubao-%s-%s" % (s.get("session_id") or "x", fn[:10]),
                "at": int(at),
                "t": title,
                "ab": _chat_excerpt(us, bs, header),
                "au": "我",
                "kind": "对话",
                "u": s.get("url") or ("https://www.doubao.com/chat/%s" % s.get("session_id") if s.get("session_id") else ""),
                "_plat": "doubao",
                "_is_chat": True,
            })
    return out


def _any_ts_to_epoch(v):
    if isinstance(v, (int, float)):
        return int(v / 1000) if v > 1e11 else int(v)
    if not v:
        return None
    s = str(v).strip()
    if s.isdigit():
        n = int(s)
        return int(n / 1000) if n > 1e11 else n
    return _iso_to_ts(s)


def _extract_import_conversations(obj, default_title="", default_sid=""):
    """把豆包消息接口导出（turns/messages）或 WorkBuddy 导出（transcript）统一解析成会话消息列表。"""
    convs = []
    if isinstance(obj, list):
        for item in obj:
            convs.extend(_extract_import_conversations(item, default_title, default_sid))
        return convs
    if not isinstance(obj, dict):
        return convs
    if isinstance(obj.get("conversations"), list):
        for c in obj["conversations"]:
            convs.extend(_extract_import_conversations(c, default_title, default_sid))
        return convs

    meta = obj.get("conversation") if isinstance(obj.get("conversation"), dict) else {}
    cid = str(obj.get("conversation_id") or obj.get("session_id") or meta.get("id") or meta.get("conversation_id") or default_sid or default_title or "conv")
    title = obj.get("title") or meta.get("title") or default_title or cid
    project = obj.get("project_name") or obj.get("project") or ""

    msgs = []
    if isinstance(obj.get("transcript"), list):
        # WorkBuddy 每日导出格式：date + HH:MM
        day = obj.get("date") or ""
        for t in obj["transcript"]:
            role = t.get("role")
            text = _clean_chat_text(t.get("text") or "")
            ts = _any_ts_to_epoch("%sT%s:00+08:00" % (day, t.get("t") or "12:00")) if day else _any_ts_to_epoch(t.get("ts"))
            if role in ("user", "assistant") and text and ts:
                msgs.append((ts, role, text))
    elif isinstance(obj.get("messages"), list) and not obj.get("turns"):
        for m in obj["messages"]:
            role = m.get("role")
            text = _clean_chat_text(_content_text_of(m.get("content")) or m.get("text") or "")
            ts = _any_ts_to_epoch(m.get("created_at") or m.get("timestamp") or m.get("ts"))
            if role in ("user", "assistant") and text and ts:
                msgs.append((ts, role, text))
    else:
        for turn in (obj.get("turns") or []):
            t_fallback = turn.get("started_at")
            for item in (turn.get("items") or []):
                if item.get("type") and item.get("type") != "message":
                    continue
                role = item.get("role")
                text = _clean_chat_text(_content_text_of(item.get("content")) or item.get("text") or "")
                if text.startswith('{"entities"'):
                    try:
                        text = _clean_chat_text(str(json.loads(text).get("text") or ""))
                    except Exception:
                        pass
                ts = _any_ts_to_epoch(item.get("created_at") or t_fallback)
                if role in ("user", "assistant") and text and ts:
                    msgs.append((ts, role, text))
    if msgs:
        convs.append({"session_id": cid, "title": str(title), "project": str(project or ""), "msgs": msgs})
    return convs


def _merge_chat_sessions_into_day_files(imported_convs, out_dir, agent_label="豆包"):
    """把导入的会话消息按本地自然日合并进 out_dir/YYYY-MM-DD.json（去重、原子写入）。返回受影响日期数与消息条数。"""
    os.makedirs(out_dir, exist_ok=True)
    by_day_conv = {}
    for c in imported_convs:
        by_day = {}
        for ts, role, text in c["msgs"]:
            d = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
            by_day.setdefault(d, []).append((ts, role, text))
        for d, items in by_day.items():
            items.sort(key=lambda x: x[0])
            slot = by_day_conv.setdefault(d, {}).setdefault(c["session_id"], {
                "session_id": c["session_id"], "title": c["title"], "project": c["project"],
                "url": ("https://www.doubao.com/chat/%s" % c["session_id"] if c["session_id"].isdigit() else ""),
                "at": 0, "user_msgs": [], "bot_msgs": [], "_msg_keys": set(),
            })
            if c["title"] and (slot["title"] in ("", slot["session_id"]) or len(c["title"]) > 4):
                slot["title"] = c["title"]
            if c["project"]:
                slot["project"] = c["project"]
            for ts, role, text in items:
                k = (role, text)
                if k in slot["_msg_keys"]:
                    continue
                slot["_msg_keys"].add(k)
                if role == "user":
                    slot["user_msgs"].append(text[:600])
                else:
                    slot["bot_msgs"].append(text[:800])
                slot["at"] = max(slot["at"], ts)

    touched = 0
    added_msgs = 0
    for d, cmap in sorted(by_day_conv.items()):
        fp = os.path.join(out_dir, d + ".json")
        existing = []
        if os.path.isfile(fp):
            try:
                existing = (json.load(open(fp, encoding="utf-8")) or {}).get("sessions") or []
            except Exception:
                existing = []
        merged = {}
        for s in existing:
            sid = s.get("session_id") or s.get("title") or ""
            slot = dict(s)
            slot["_msg_keys"] = {("user", t) for t in (s.get("user_msgs") or [])} | {("assistant", t) for t in (s.get("bot_msgs") or [])}
            merged[sid] = slot
        for sid, inc in cmap.items():
            if sid not in merged:
                inc.pop("_msg_keys", None)
                merged[sid] = inc
                added_msgs += len(inc["user_msgs"]) + len(inc["bot_msgs"])
            else:
                slot = merged[sid]
                before = len(slot.get("user_msgs") or []) + len(slot.get("bot_msgs") or [])
                for t in inc["user_msgs"]:
                    if ("user", t) not in slot["_msg_keys"]:
                        slot["_msg_keys"].add(("user", t))
                        slot.setdefault("user_msgs", []).append(t)
                for t in inc["bot_msgs"]:
                    if ("assistant", t) not in slot["_msg_keys"]:
                        slot["_msg_keys"].add(("assistant", t))
                        slot.setdefault("bot_msgs", []).append(t)
                slot["at"] = max(int(slot.get("at") or 0), int(inc["at"]))
                if not slot.get("url") and inc.get("url"):
                    slot["url"] = inc["url"]
                if inc.get("title"):
                    slot["title"] = inc["title"]
                if inc.get("project"):
                    slot["project"] = inc["project"]
                after = len(slot.get("user_msgs") or []) + len(slot.get("bot_msgs") or [])
                added_msgs += max(0, after - before)
                slot.pop("_msg_keys", None)
        # 清理已有条目辅助键并排序
        clean_sessions = []
        for s in sorted(merged.values(), key=lambda x: x.get("at") or 0):
            s.pop("_msg_keys", None)
            clean_sessions.append(s)
        payload = {"date": d, "agent": agent_label, "generated_at": datetime.now().isoformat(timespec="seconds"), "sessions": clean_sessions}
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        os.replace(tmp, fp)
        touched += 1
    return touched, added_msgs


def cmd_import_chats(args):
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    out_dir = resolve_doubao_dir(cfg, args)
    files = []
    for p in args.paths:
        ep = expand(p)
        if os.path.isdir(ep):
            for fn in sorted(os.listdir(ep)):
                if fn.endswith(".json") and fn != "latest.json":
                    files.append(os.path.join(ep, fn))
        elif os.path.isfile(ep):
            files.append(ep)
        else:
            log("路径不存在，已跳过：%s" % p)
    if not files:
        log("未找到可导入的 JSON 文件。用法：insight import-chats <json文件或目录> [--doubao-dir 目录]")
        return 1
    convs = []
    for fp in files:
        try:
            obj = json.load(open(fp, encoding="utf-8"))
        except Exception as e:
            log("解析 JSON 失败 %s：%s" % (fp, e))
            continue
        base = os.path.splitext(os.path.basename(fp))[0]
        convs.extend(_extract_import_conversations(obj, default_title="" if re.match(r"^\d{4}-\d{2}-\d{2}$", base) else base, default_sid=base))
    if not convs:
        log("未在输入文件中解析到有效的对话消息（支持含 turns/messages 的 JSON 对象或数组）。")
        return 1
    touched, added = _merge_chat_sessions_into_day_files(convs, out_dir)
    log("豆包对话导入完成：解析到 %d 个会话批次，写入/合并 %d 个按日分片（新增去重后消息约 %d 条）。" % (len(convs), touched, added))
    log("快照目录：%s（insight 默认自动读取此目录下的 YYYY-MM-DD.json）" % out_dir)
    return 0


def url_of(r, plat="toutiao"):
    if r.get("u"):
        return r["u"]
    p = plat or r.get("_plat") or "toutiao"
    if p == "notea":
        return NOTE_WEB_URL
    if p == "toutiao" and r.get("id"):
        seg = {"文章": "article", "视频": "video", "图文": "group"}[kind_of(r)]
        return "https://www.toutiao.com/%s/%s/" % (seg, r["id"])
    return ""


def src_tag(r):
    return SRC_TAGS.get(r.get("_plat") or "toutiao", "【头条】")


def build_ops(cfg, args=None):
    inc_notes = should_include_notes(cfg, args)
    notes_db = resolve_notes_db(cfg, args)
    ntf = cfg.get("notes_time_field") or "created_at"

    inc_dida = should_include_dida(cfg, args)
    dida_mode = cfg.get("dida_time_mode") or "completed_or_created"
    if args is not None and getattr(args, "dida_time_mode", None):
        dida_mode = args.dida_time_mode
    dida_source = resolve_dida_source(cfg, args)

    inc_chats = should_include_chats(cfg, args)
    inc_doubao = inc_chats and bool(cfg.get("include_doubao", True)) and not getattr(args, "no_doubao", False)
    inc_wb = inc_chats and bool(cfg.get("include_workbuddy", True)) and not getattr(args, "no_workbuddy", False)
    doubao_dir = resolve_doubao_dir(cfg, args)
    wb_dir = resolve_workbuddy_dir(cfg, args)
    wb_cache_path = os.path.join(cfg["workdir"], "data", "workbuddy_index.json")

    cache = {}

    def _combined(_wd, dida_ranges=None):
        ckey = (tuple((int(s.timestamp()), int(e.timestamp())) for s, e in dida_ranges) if dida_ranges else None)
        if cache.get("merged_key") != ckey or "merged" not in cache:
            merged = list(load_merged_records(cfg["data_dir"]))
            if inc_notes:
                if os.path.isfile(notes_db):
                    merged.extend(load_notea_records(notes_db, ntf))
                else:
                    log("提示：已开启笔记数据源（include_notes=true），但未找到 notea 数据库文件 %s；本次跳过该来源（可用 --notes-db 指定路径或 --no-notes 关闭提示）。" % notes_db)
            if inc_dida:
                merged.extend(load_dida_remote_records(cfg, time_mode=dida_mode, ranges=dida_ranges, source=dida_source, args=args))
            if inc_doubao:
                if os.path.isdir(doubao_dir):
                    merged.extend(load_doubao_records(doubao_dir))
                else:
                    log("提示：已开启豆包对话数据源，但本地快照目录 %s 尚不存在（可先运行 insight import-chats <导出JSON路径> 导入）。" % doubao_dir)
            if inc_wb:
                if os.path.isdir(wb_dir):
                    merged.extend(load_workbuddy_records(wb_dir, wb_cache_path))
                else:
                    log("提示：已开启 WorkBuddy 数据源，但未找到目录 %s（可用 --workbuddy-dir 指定或 --no-workbuddy 关闭）。" % wb_dir)
            cache["merged"] = merged
            cache["merged_key"] = ckey
        return list(cache["merged"])

    plat_order = list(PLATFORM_ORDER)
    if inc_notes:
        plat_order.append("notea")
    if inc_dida:
        plat_order.append("dida")
    if inc_doubao:
        plat_order.append("doubao")
    if inc_wb:
        plat_order.append("workbuddy")
    return {
        "load_merged_records": _combined,
        "kind_of": kind_of,
        "url_of": url_of,
        "src_tag": src_tag,
        "platform_order": plat_order,
        "platform_short": dict(PLATFORM_SHORT),
        "palette_css": PALETTE_CSS,
        "load_state": load_state,
        "save_state": save_state,
        "create_target": create_target,
    }


# ==========================================================================
# 子命令实现
# ==========================================================================

def send_system_notification(title, body, subtitle="", sound="Glass", open_target=""):
    """发送桌面系统通知，返回实际使用的后端名称（失败返回 ""，绝不抛异常）。

    优先级：
    1. macOS 上已安装 terminal-notifier：支持点击通知横幅直接打开 open_target 指定的报告文件；
    2. macOS 自带 osascript（零外部依赖）：标准系统通知横幅与提示音；
    3. Linux 上有 notify-send 时使用 notify-send。
    """
    title = str(title or "insight")[:80]
    body = str(body or "")[:220]
    subtitle = str(subtitle or "")[:80]
    try:
        if sys.platform == "darwin":
            tn = shutil.which("terminal-notifier")
            if tn:
                cmd = [tn, "-title", title, "-message", body]
                if subtitle:
                    cmd += ["-subtitle", subtitle]
                if sound:
                    cmd += ["-sound", str(sound)]
                if open_target:
                    url = Path(open_target).as_uri() if os.path.isfile(open_target) else str(open_target)
                    cmd += ["-open", url]
                r = subprocess.run(cmd, capture_output=True, timeout=15)
                if r.returncode == 0:
                    return "terminal-notifier"
            def _q(s):
                return str(s).replace("\\", "\\\\").replace('"', '\\"')
            script = 'display notification "%s" with title "%s"' % (_q(body), _q(title))
            if subtitle:
                script += ' subtitle "%s"' % _q(subtitle)
            if sound:
                script += ' sound name "%s"' % _q(sound)
            r = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
            return "osascript" if r.returncode == 0 else ""
        elif sys.platform.startswith("linux"):
            ns = shutil.which("notify-send")
            if ns:
                r = subprocess.run([ns, title, body], capture_output=True, timeout=10)
                return "notify-send" if r.returncode == 0 else ""
    except Exception:
        pass
    return ""


def _fmt_dur_short(sec):
    sec = max(0, int(round(sec)))
    if sec < 60:
        return "%d秒" % sec
    if sec < 3600:
        return "%d分%02d秒" % (sec // 60, sec % 60)
    return "%d小时%02d分" % (sec // 3600, (sec % 3600) // 60)


def _should_notify(args, cfg):
    n = getattr(args, "notify_opt", None)
    if n is not None:
        return bool(n)
    return bool(cfg.get("notify_on_complete", True))


def _notify_run_result(args, cfg, rc, elapsed):
    summary = getattr(args, "_run_summary", None) or {}
    sound = cfg.get("notify_sound", "Glass")
    html_paths = [p for p in (summary.get("paths") or []) if p.lower().endswith(".html") and os.path.isfile(p)]
    first_html = html_paths[0] if html_paths else ""

    if rc == 0:
        if summary.get("only_upload"):
            title = "✅ insight 上传完成"
            body = "已将 %d 篇本地洞察同步到知识库，用时 %s" % (summary.get("periods_count", 0), _fmt_dur_short(elapsed))
            subtitle = "仅上传模式"
            open_target = ""
        elif summary.get("titles"):
            titles = summary["titles"]
            title = "✅ insight 洞察已生成" if not summary.get("failed_periods") else "⚠️ insight 部分周期生成失败"
            label = titles[0] if len(titles) == 1 else ("%s 等 %d 篇" % (titles[0], len(titles)))
            body = "%s，共分析 %d 条记录，用时 %s" % (label, summary.get("items", 0), _fmt_dur_short(elapsed))
            if summary.get("upload_attempted"):
                body += "；已同步知识库" if summary.get("upload_rc") == 0 else "；本地已保存，上传未完成"
            else:
                body += "；已保存到本地"
            subtitle = "AI 模型生成" if summary.get("mode") != "local" else "本地离线生成"
            open_target = first_html
        else:
            title = "✅ insight 任务完成"
            body = "任务执行完毕，用时 %s" % _fmt_dur_short(elapsed)
            subtitle = "insight"
            open_target = first_html
        backend = send_system_notification(title, body, subtitle=subtitle, sound=sound, open_target=open_target)
        if backend:
            tip = "已发送系统通知提醒"
            if backend == "terminal-notifier" and open_target:
                tip += "（点击通知横幅可直接打开报告 HTML）"
            log("%s（单次关闭：--no-notify；默认关闭：insight config --notify false）" % tip)
    else:
        if summary.get("upload_rc") not in (None, 0):
            reason = "本地报告已生成保留，但上传知识库未成功（上传退出码 %s）" % summary.get("upload_rc")
        elif summary.get("failed_periods"):
            reason = "%d 个周期生成失败，其余 %d 个已保存本地（退出码 %s）" % (
                summary.get("failed_periods"), len(summary.get("titles") or []), rc)
        else:
            reason = "任务结束返回退出码 %s（可能指定区间无数据、模型未就绪或参数有误），详见终端日志" % rc
        backend = send_system_notification("⚠️ insight 任务未完全成功", "%s，用时 %s" % (reason, _fmt_dur_short(elapsed)),
                                           subtitle="异常提醒", sound="Basso")
        if backend:
            log("已发送失败提醒系统通知。")

    if getattr(args, "open_report", False) and first_html:
        try:
            webbrowser.open(Path(first_html).as_uri())
        except Exception:
            pass


def cmd_run(args):
    t0 = time.time()
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    ops = build_ops(cfg, args)
    try:
        rc = int(_core_cmd_insights(args, cfg, ops) or 0)
    except KeyboardInterrupt:
        raise
    except Exception as e:
        if not getattr(args, "dry_run", False) and _should_notify(args, cfg):
            send_system_notification("⚠️ insight 任务异常中断",
                                     "运行出现异常：%s（已耗时 %s，详见终端日志）" % (str(e)[:100], _fmt_dur_short(time.time() - t0)),
                                     subtitle="异常结束", sound="Basso")
        raise
    if not getattr(args, "dry_run", False) and _should_notify(args, cfg):
        _notify_run_result(args, cfg, rc, time.time() - t0)
    return rc


def cmd_doctor(args):
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    ops = build_ops(cfg, args)
    log(_core_doctor_report(cfg, ops))
    return 0


def _fmt_ts_range(items):
    ts = [int(r["at"]) for r in items if r.get("at")]
    if not ts:
        return "（无带时间戳的记录）"
    return "%s 至 %s" % (datetime.fromtimestamp(min(ts)).strftime("%Y-%m-%d"),
                         datetime.fromtimestamp(max(ts)).strftime("%Y-%m-%d"))


def cmd_status(args):
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    data_dir = cfg["data_dir"]
    aicfg = cfg.get("ai") or {}
    yc = ((cfg.get("targets") or {}).get("yuque")) or {}
    ins_ns = (yc.get("insights_namespace") or yc.get("namespace") or "").strip()
    ins_repo = (yc.get("insights_repo") or yc.get("repo") or "").strip()
    st = load_state(cfg["workdir"])
    scopes = ((st.get("targets") or {}).get("yuque") or {}).get("scopes") or {}
    ins_scope_key = "insights@%s/%s" % (ins_ns, ins_repo) if (ins_ns and ins_repo) else "insights"
    refs = (scopes.get(ins_scope_key) or {}).get("refs") or {}

    log("【insight 数据与配置概况】")
    log("配置文件：%s（%s）" % (cfg["_config_path"], "已存在" if os.path.exists(cfg["_config_path"]) else "未创建，使用默认值"))
    log("数据源目录 data_dir：%s" % data_dir)
    total = 0
    for plat in PLATFORM_ORDER:
        recs = load_records(data_dir, plat)
        dated = [r for r in recs if r.get("at")]
        fp = _record_file_for(data_dir, plat)
        total += len(dated)
        log("  - %-11s（%-4s）：%5d 条（带时间）  范围：%s  文件：%s" % (
            plat, PLATFORM_SHORT[plat], len(dated), _fmt_ts_range(dated),
            fp or "未找到对应 JSON"))
    log("四平台合计有效收藏：%d 条" % total)
    inc_notes = bool(cfg.get("include_notes", True))
    ndb = resolve_notes_db(cfg)
    ntf = cfg.get("notes_time_field") or "created_at"
    n_total, n_range = _notea_db_summary(ndb, ntf)
    log("笔记数据源（notea SQLite）：include_notes=%s（本次默认%s）" % ("true" if inc_notes else "false", "纳入" if inc_notes else "不纳入"))
    log("  - 数据库：%s（%s）" % (ndb, "存在" if os.path.isfile(ndb) else "未找到"))
    if n_total is not None:
        log("  - 库内小记：%d 条  范围：%s" % (n_total, n_range))
    else:
        log("  - %s" % n_range)
    if inc_notes and n_total is not None:
        log("全库总条数（不限周期）：%d（生成某个周期时只取该周期内开启来源的记录合并分析）" % (total + n_total))

    # 滴答清单数据源概况
    inc_dida = bool(cfg.get("include_dida", True))
    dsrc = resolve_dida_source(cfg)
    dida_db = resolve_dida_db(cfg)
    dmode = cfg.get("dida_time_mode") or "completed_or_created"
    cli_bin = find_dida_cli(cfg)
    tok_ok = bool(_dida_token(cfg))
    log("\n滴答清单数据源（include_dida=%s，dida_source=%s，dida_time_mode=%s）：" % ("true" if inc_dida else "false", dsrc, dmode))
    log("  - dida-cli：%s ｜ token：%s" % (cli_bin or "未找到（可 config --dida-cli 指定）", "已就绪（~/.config/dida-cli/config.json 或环境变量）" if tok_ok else "未找到"))
    log("  - 官方 MCP：%s" % (cfg.get("dida_mcp_url") or DIDA_DEFAULT_MCP_URL))
    log("  - 本地 SQLite 兜底库：%s（%s）" % (dida_db, "存在" if os.path.isfile(dida_db) else "未找到"))
    if inc_dida and tok_ok and dsrc != "local":
        now_dt = datetime.now().astimezone()
        s30 = (now_dt - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)
        e30 = now_dt.replace(hour=23, minute=59, second=59, microsecond=0)
        try:
            c_recs = _fetch_dida_via_backend(cfg, "cli" if dsrc in ("cli",) else "mcp", "completed", [(s30, e30)], None)
            log("  - 近 30 天已完成任务：%d 条（实际使用 %s 通道）" % (len(c_recs), (c_recs[0].get("_src") if c_recs else "远程接口").replace("dida-", "")))
        except Exception as e:
            log("  - 接口实测连接提示：%s" % e)
    elif os.path.isfile(dida_db):
        try:
            cdb = sqlite3.connect(Path(dida_db).as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                n_tasks = cdb.execute("SELECT COUNT(*) FROM ZTTTASK WHERE ZDELETIONSTATUS=0 AND (ZSTATUS IS NULL OR ZSTATUS != -1)").fetchone()[0]
                n_comp = cdb.execute("SELECT COUNT(*) FROM ZTTTASK WHERE ZDELETIONSTATUS=0 AND ZCOMPLETIONDATE IS NOT NULL").fetchone()[0]
            finally:
                cdb.close()
            log("  - 本地有效任务：%d 条（其中已完成 %d 条）" % (n_tasks, n_comp))
        except Exception as e:
            log("  - 读取统计失败：%s" % e)

    # AI 对话记录数据源概况
    inc_chats = bool(cfg.get("include_chats", True))
    log("\nAI 对话记录数据源（include_chats=%s）：" % ("true" if inc_chats else "false"))
    doubao_dir = resolve_doubao_dir(cfg)
    d_recs = load_doubao_records(doubao_dir) if os.path.isdir(doubao_dir) else []
    log("  - 豆包对话（include_doubao=%s）：%s（存在 %s）｜ 本地已聚合片段 %d 条，时间范围 %s" % (
        "true" if cfg.get("include_doubao", True) else "false",
        doubao_dir, "是" if os.path.isdir(doubao_dir) else "否", len(d_recs), _fmt_ts_range(d_recs)))
    if not os.path.isdir(doubao_dir):
        log("    提示：豆包本地库为加密数据库，先用 insight import-chats <JSON路径> 导入导出快照即可自动纳入。")
    wb_dir = resolve_workbuddy_dir(cfg)
    wb_recs = load_workbuddy_records(wb_dir, os.path.join(cfg["workdir"], "data", "workbuddy_index.json")) if os.path.isdir(wb_dir) else []
    log("  - WorkBuddy（include_workbuddy=%s）：%s（存在 %s）｜ 按会话×天聚合片段 %d 条，时间范围 %s" % (
        "true" if cfg.get("include_workbuddy", True) else "false",
        wb_dir, "是" if os.path.isdir(wb_dir) else "否", len(wb_recs), _fmt_ts_range(wb_recs)))
    log("本地输出目录：%s" % os.path.join(cfg["workdir"], "out", "insights"))
    out_dir = os.path.join(cfg["workdir"], "out", "insights")
    local_md = sorted(f for f in os.listdir(out_dir) if f.endswith(".md")) if os.path.isdir(out_dir) else []
    log("已生成 Markdown 洞察：%d 篇" % len(local_md))
    log("AI 模型通道 provider：%s ｜ 生成后自动上传 auto_upload：%s" % (aicfg.get("provider"), aicfg.get("auto_upload", True)))
    log("语雀目标知识库：%s ｜ 已登记线上文档引用：%d 篇（state.json scope=%s）" % (
        ("https://www.yuque.com/%s/%s" % (ins_ns, ins_repo)) if (ins_ns and ins_repo) else "（未配置 namespace/repo）",
        len(refs), ins_scope_key))
    return 0


def _parse_bool_str(s):
    v = str(s).strip().lower()
    if v in ("true", "yes", "on", "1"):
        return True
    if v in ("false", "no", "off", "0"):
        return False
    raise ValueError("布尔开关只支持 true/false（或 yes/no、1/0）：%s" % s)


def _print_config_summary(cfg):
    aicfg = cfg.get("ai") or {}
    yc = ((cfg.get("targets") or {}).get("yuque")) or {}
    ins_ns = (yc.get("insights_namespace") or yc.get("namespace") or "").strip()
    ins_repo = (yc.get("insights_repo") or yc.get("repo") or "").strip()
    log("【insight 当前配置】（%s）" % cfg["_config_path"])
    log("  data_dir（收藏数据源目录）：%s" % cfg["data_dir"])
    log("  include_notes（纳入语雀小记笔记）：%s ｜ notes_time_field（归入周期时间字段）：%s" % (
        cfg.get("include_notes", True), cfg.get("notes_time_field") or "created_at"))
    log("  notes_db（笔记数据库）：%s%s" % (
        resolve_notes_db(cfg), "" if os.path.isfile(resolve_notes_db(cfg)) else "（文件不存在）"))
    log("  滴答清单：include_dida=%s ｜ dida_source=%s ｜ dida_time_mode=%s ｜ cli=%s ｜ mcp=%s ｜ 兜底库=%s" % (
        cfg.get("include_dida", True), resolve_dida_source(cfg), cfg.get("dida_time_mode") or "completed_or_created",
        find_dida_cli(cfg) or "未找到", cfg.get("dida_mcp_url") or DIDA_DEFAULT_MCP_URL, resolve_dida_db(cfg)))
    log("  AI 对话：include_chats=%s（豆包=%s，WorkBuddy=%s）" % (
        cfg.get("include_chats", True), cfg.get("include_doubao", True), cfg.get("include_workbuddy", True)))
    log("  豆包快照目录：%s" % resolve_doubao_dir(cfg))
    log("  WorkBuddy 目录：%s" % resolve_workbuddy_dir(cfg))
    log("  workdir（输出与状态目录）：%s" % cfg["workdir"])
    log("  系统通知：notify_on_complete=%s ｜ 提示音 notify_sound=%s（留空表示静音）" % (
        cfg.get("notify_on_complete", True), cfg.get("notify_sound") or "（静音）"))
    log("  ai.provider（模型通道）：%s" % aicfg.get("provider"))
    log("  ai.model（指定模型，留空用默认）：%s" % (aicfg.get("model") or "（默认）"))
    log("  ai.auto_upload（生成后自动上传）：%s" % aicfg.get("auto_upload", True))
    log("  语雀洞察知识库：%s ｜ 目录布局 insights_layout=%s ｜ 外层目录=%s" % (
        ("%s/%s" % (ins_ns, ins_repo)) if (ins_ns or ins_repo) else "（未填写）",
        yc.get("insights_layout") or "year_month",
        ("「%s」" % yc["insights_dir_title"]) if yc.get("insights_dir_title") else "知识库根目录"))


def cmd_config(args):
    cfg_path = config_path_from(args)
    raw = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                raw = json.load(f) or {}
        except Exception as e:
            log("读取配置文件失败 %s：%s" % (cfg_path, e))
            return 1
    if not isinstance(raw, dict):
        raw = {}

    changed = []
    if getattr(args, "ai_provider", None):
        p = PROVIDER_ALIASES.get(args.ai_provider.strip().lower())
        if not p:
            log("不支持的模型通道：%s（可选：%s）" % (args.ai_provider, PROVIDER_CHOICES_HINT))
            return 1
        raw.setdefault("ai", {})["provider"] = p
        changed.append("ai.provider=%s" % p)
    if getattr(args, "auto_upload", None) is not None:
        try:
            au = _parse_bool_str(args.auto_upload)
        except ValueError as e:
            log(str(e))
            return 1
        raw.setdefault("ai", {})["auto_upload"] = au
        changed.append("ai.auto_upload=%s" % ("true" if au else "false"))
    if getattr(args, "set_data_dir", None) is not None:
        v = args.set_data_dir.strip()
        raw["data_dir"] = expand(v) if v else ""
        changed.append("data_dir=%s" % (raw["data_dir"] or "（默认 workdir）"))
    if getattr(args, "include_notes", None) is not None:
        try:
            iv = _parse_bool_str(args.include_notes)
        except ValueError as e:
            log(str(e))
            return 1
        raw["include_notes"] = iv
        changed.append("include_notes=%s" % ("true" if iv else "false"))
    if getattr(args, "set_notes_db", None) is not None:
        v = args.set_notes_db.strip()
        raw["notes_db"] = expand(v) if v else ""
        changed.append("notes_db=%s" % (raw["notes_db"] or "（自动定位 ~/.notea/data/notea.db）"))
    if getattr(args, "notes_time_field", None):
        tf = args.notes_time_field.strip()
        if tf not in NOTE_TIME_FIELDS:
            log("notes_time_field 只支持 created_at 或 updated_at。")
            return 1
        raw["notes_time_field"] = tf
        changed.append("notes_time_field=%s" % tf)

    for attr, key in (
        ("include_dida", "include_dida"), ("include_chats", "include_chats"),
        ("include_doubao", "include_doubao"), ("include_workbuddy", "include_workbuddy"),
    ):
        v = getattr(args, attr, None)
        if v is not None:
            try:
                bv = _parse_bool_str(v)
            except ValueError as e:
                log(str(e))
                return 1
            raw[key] = bv
            changed.append("%s=%s" % (key, "true" if bv else "false"))
    if getattr(args, "cfg_notify", None) is not None:
        try:
            nv = _parse_bool_str(args.cfg_notify)
        except ValueError as e:
            log(str(e))
            return 1
        raw["notify_on_complete"] = nv
        changed.append("notify_on_complete=%s" % ("true" if nv else "false"))
    if getattr(args, "notify_sound", None) is not None:
        raw["notify_sound"] = args.notify_sound.strip()
        changed.append("notify_sound=%s" % (raw["notify_sound"] or "（静音）"))
    for attr, key, empty_hint in (
        ("set_dida_db", "dida_db", "（默认自动定位 TickTick 本地库）"),
        ("set_doubao_dir", "doubao_dir", "（默认 <workdir>/data/doubao）"),
        ("set_workbuddy_dir", "workbuddy_dir", "（默认 ~/.workbuddy）"),
    ):
        v = getattr(args, attr, None)
        if v is not None:
            v = v.strip()
            raw[key] = expand(v) if v else ""
            changed.append("%s=%s" % (key, raw[key] or empty_hint))
    if getattr(args, "dida_time_mode", None):
        dm = args.dida_time_mode.strip()
        if dm not in DIDA_TIME_MODES:
            log("dida_time_mode 只支持：%s" % " / ".join(DIDA_TIME_MODES))
            return 1
        raw["dida_time_mode"] = dm
        changed.append("dida_time_mode=%s" % dm)
    if getattr(args, "set_dida_source", None):
        ds = args.set_dida_source.strip()
        if ds not in DIDA_SOURCES:
            log("dida_source 只支持：%s" % " / ".join(DIDA_SOURCES))
            return 1
        raw["dida_source"] = ds
        changed.append("dida_source=%s" % ds)
    if getattr(args, "set_dida_cli_bin", None) is not None:
        v = args.set_dida_cli_bin.strip()
        raw["dida_cli_bin"] = expand(v) if v else ""
        changed.append("dida_cli_bin=%s" % (raw["dida_cli_bin"] or "（自动查找）"))
    if getattr(args, "set_dida_mcp_url", None) is not None:
        v = args.set_dida_mcp_url.strip().rstrip("/")
        raw["dida_mcp_url"] = v or DIDA_DEFAULT_MCP_URL
        changed.append("dida_mcp_url=%s" % raw["dida_mcp_url"])

    if changed:
        _atomic_write_json(cfg_path, raw)
        log("已更新配置：%s" % "，".join(changed))

    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    if getattr(args, "test_notify", False):
        b = send_system_notification("insight 测试通知", "这是一条测试通知，收到说明桌面提醒已正常工作。",
                                     subtitle="通知测试", sound=cfg.get("notify_sound") or "Glass")
        log("测试通知发送结果：%s" % ("成功（后端 %s）" % b if b else "未成功（请检查 macOS 系统设置中的通知权限或专注模式）"))
    _print_config_summary(cfg)

    if getattr(args, "check", False):
        target_key = cfg.get("sync", {}).get("target") or "yuque"
        st = load_state(cfg["workdir"])
        t = create_target(target_key, cfg, args=args, st=st, save_state_fn=save_state)
        if getattr(t, "key", "") == "yuque":
            ns = (t.tcfg.get("insights_namespace") or "").strip()
            repo = (t.tcfg.get("insights_repo") or "").strip()
            if ns:
                t.tcfg["namespace"] = ns
            if repo:
                t.tcfg["repo"] = repo
        log("\n正在检查知识库目标「%s」连通性…" % t.label)
        return int(t.check_connection() or 0)
    return 0


# ==========================================================================
# 交互式菜单
# ==========================================================================

def _ask(prompt, default=""):
    try:
        s = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if s.lower() in ("q", "quit", "esc", "back"):
        return None
    return s or default


def _clear_screen():
    """清空当前屏幕显示（保留终端向上滚动历史），避免菜单与旧日志叠屏。"""
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()


def _wait_return_key(prompt="按任意键返回菜单…"):
    """结果页保持展示，等用户按任意键再返回菜单；非 TTY 直接返回不阻塞管道。"""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    out = sys.stdout
    out.write("\n\x1b[2m" + prompt + "\x1b[0m")
    out.flush()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        try:
            os.read(fd, 1)
        except Exception:
            pass
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        out.write("\r\n")
        out.flush()


def _display_width(text):
    """计算字符串在终端中的显示列宽（东亚全角/宽字符按 2 列计，组合字符按 0 列，其余按 1 列计）。"""
    import unicodedata
    w = 0
    for ch in str(text):
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def _pad_display(text, width):
    return text + " " * max(0, width - _display_width(text))


def _item_num_label(key, idx, items):
    """计算菜单编号前缀：back/exit 显示 0.，单字母 key 显示 a.，其余顺序显示 1. 2. ..."""
    if key == "back" or key == "exit":
        return "0."
    if isinstance(key, str) and len(key) == 1 and key.isalpha():
        return key.lower() + "."
    n = 0
    for k, _, _ in items[:idx + 1]:
        if k not in ("back", "exit") and not (isinstance(k, str) and len(k) == 1 and k.isalpha()):
            n += 1
    return "%d." % n


def _select_menu(title, items, default=0, subtitle=None):
    """统一交互菜单组件。

    items: [(key, label, desc), ...]（key 可为数字标识、'back'/'exit' 或单字母如 'a'/'b'）
    返回：选中项索引（0..n-1）；取消/按 0 / q / Esc 返回 None。
    TTY：清屏渲染，支持 ↑/↓（或 j/k）移动、Enter 确认、数字/字母单键直选（无需回车）；
    非 TTY：平铺 `1.` / `0.` 编号列表，input 输入编号/字母/key 回车。
    """
    items = [(it[0], it[1], (it[2] if len(it) > 2 else "")) for it in items]
    n = len(items)
    if not n:
        return None
    num_labels = [_item_num_label(it[0], i, items) for i, it in enumerate(items)]
    col_w = max(_display_width("%s %s" % (num_labels[i], items[i][1])) for i in range(n)) + 3
    is_tty = sys.stdin.isatty() and sys.stdout.isatty()

    if not is_tty:
        print("\n" + title)
        if subtitle:
            print(subtitle)
        for i, (_, label, desc) in enumerate(items):
            left = _pad_display("%s %s" % (num_labels[i], label), col_w)
            print("  %s%s" % (left, desc or ""))
        while True:
            try:
                raw = input("请选择（输入编号或字母，0/q 返回）: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return None
            if raw in ("0", "q", "quit", "exit", "esc", "back"):
                return None
            matched = []
            for i, it in enumerate(items):
                k = str(it[0]).lower()
                if raw == k or raw == num_labels[i].rstrip(".") or raw == items[i][1].lower():
                    matched.append(i)
            if matched:
                return matched[0]
            print("无效选择：%s（请输入列表编号或字母，0 返回）" % raw)

    # TTY 模式：进入菜单先清屏，每次只保留当前这一层菜单
    out = sys.stdout
    fd = sys.stdin.fileno()
    pos = default if 0 <= default < n else 0
    while not (0 <= pos < n) and n:
        pos = 0

    def render_lines():
        lines = ["\x1b[1m%s\x1b[0m" % title]
        if subtitle:
            for sl in subtitle.splitlines():
                lines.append("\x1b[2m%s\x1b[0m" % sl)
        for i, (_, label, desc) in enumerate(items):
            text = _pad_display("%s %s" % (num_labels[i], label), col_w) + (desc or "")
            if i == pos:
                lines.append("\x1b[36m\x1b[1m  ❯ %s\x1b[0m" % text)
            else:
                lines.append("    %s" % text)
        lines.append("\x1b[2m↑/↓ 或 j/k 移动 · Enter 确认 · 数字/字母键直选 · 0/q 返回\x1b[0m")
        return lines

    _clear_screen()
    lines = render_lines()
    out.write("\n".join(lines) + "\n")
    out.flush()
    n_lines = len(lines)

    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        out.write("\x1b[?25l")
        out.flush()
        while True:
            try:
                ch = os.read(fd, 1)
            except KeyboardInterrupt:
                return None
            if not ch:
                return None
            # 方向键序列
            if ch == b"\x1b":
                import select as _sel
                r, _, _ = _sel.select([fd], [], [], 0.05)
                if r:
                    seq = os.read(fd, 2)
                    if seq in (b"[A", b"OA"):
                        pos = (pos - 1) % n
                    elif seq in (b"[B", b"OB"):
                        pos = (pos + 1) % n
                else:
                    return None  # 单独按 Esc 返回
            elif ch in (b"\r", b"\n"):
                return pos
            else:
                try:
                    c = ch.decode("utf-8").lower()
                except Exception:
                    c = ""
                if c in ("q", "0"):
                    return None
                if c in ("j",):
                    pos = (pos + 1) % n
                elif c in ("k",):
                    pos = (pos - 1) % n
                else:
                    hit = None
                    for i, it in enumerate(items):
                        k = str(it[0]).lower()
                        if len(k) == 1 and k.isalpha() and c == k:
                            hit = i
                            break
                    if hit is None and c.isdigit():
                        for i, nl in enumerate(num_labels):
                            if nl == c + ".":
                                hit = i
                                break
                    if hit is not None:
                        return hit
                    continue

            # 重绘菜单区域（行数固定，原位覆盖）
            out.write("\x1b[%dA" % n_lines)
            for ln in render_lines():
                out.write("\r\x1b[2K" + ln + "\n")
            out.flush()
    except KeyboardInterrupt:
        return None
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        out.write("\x1b[?25h\r\n")
        out.flush()


def _exec_menu_command(argv):
    """菜单触发子命令的统一执行器：清屏 → 打印命令行 → 执行 → 停留展示结果等按键。"""
    _clear_screen()
    log(">>> 执行：insight %s" % " ".join(shlex.quote(str(a)) for a in argv))
    try:
        main(list(argv))
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        if code:
            log("[命令退出码 %d]" % code)
    except KeyboardInterrupt:
        log("\n已中断当前命令。")
    _wait_return_key()


def _ask_in_clean_screen(title, prompt, default=""):
    _clear_screen()
    log("【%s】" % title)
    return _ask(prompt, default)


def _ask_custom_period_args():
    items = [
        ("day", "按日洞察", "指定某天（YYYY-MM-DD 或 today）"),
        ("week", "按周洞察", "指定周内日期 YYYY-MM-DD 或周标识 YYYY-Www"),
        ("month", "按月洞察", "指定月份 YYYY-MM"),
        ("year", "按年洞察", "指定年份 YYYY"),
        ("back", "返回主菜单", "按数字键 0 返回"),
    ]
    while True:
        idx = _select_menu("【指定周期】请选择洞察粒度", items, default=2)
        if idx is None or items[idx][0] == "back":
            return None
        kind = items[idx][0]
        raw = _ask_in_clean_screen("指定周期", "请输入对应日期 / 周 / 月 / 年（输入 q 返回）：")
        if not raw:
            return None
        try:
            from ai_insights import parse_date_flexible, normalize_week_key, parse_period_key
            if kind == "day":
                return ["--daily", "--date", parse_date_flexible(raw).isoformat()]
            if kind == "week":
                if "-" in raw and raw.split("-")[1].upper().startswith("W"):
                    return ["--weekly", "--week", normalize_week_key(raw)]
                return ["--weekly", "--date", parse_date_flexible(raw).isoformat()]
            if kind == "month":
                if len(raw) == 4 and raw.isdigit():
                    return ["--monthly", "--date", raw + "-01"]
                parse_period_key("month", raw)
                return ["--monthly", "--month", raw]
            return ["--yearly", "--year", parse_period_key("year", raw)]
        except ValueError as e:
            log("输入格式有误：%s（3 秒后返回重输）" % e)
            time.sleep(3)


def _menu_notes(cfg):
    while True:
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit:
            pass
        subtitle = "当前：纳入笔记=%s，时间字段=%s，库路径=%s" % (
            cfg.get("include_notes", True), cfg.get("notes_time_field") or "created_at", resolve_notes_db(cfg))
        items = [
            ("inc", "开关「纳入笔记」", "insight config --include-notes true|false"),
            ("tf", "切换时间字段", "created_at 创建时间 / updated_at 更新时间"),
            ("path", "修改 notea.db 路径", "insight config --notes-db <路径>"),
            ("back", "返回主菜单", "按数字键 0 返回"),
        ]
        idx = _select_menu("【配置 · 语雀小记数据源】", items, subtitle=subtitle)
        if idx is None or items[idx][0] == "back":
            return
        key = items[idx][0]
        if key == "inc":
            cur = cfg.get("include_notes", True)
            _exec_menu_command(["config", "--include-notes", "false" if cur else "true"])
        elif key == "tf":
            tf = _ask_in_clean_screen("切换时间字段", "输入 created_at 或 updated_at（q 取消）：")
            if tf:
                _exec_menu_command(["config", "--notes-time-field", tf])
        elif key == "path":
            d = _ask_in_clean_screen("修改 notea.db 路径", "输入文件路径（auto 恢复自动定位，留空取消）：", "")
            if d:
                _exec_menu_command(["config", "--notes-db", "" if d.lower() == "auto" else d])


def _menu_extra_sources(cfg):
    while True:
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit:
            pass
        subtitle = "当前：滴答=%s（口径 %s）｜ 对话=%s（豆包=%s，WorkBuddy=%s）" % (
            cfg.get("include_dida", True), cfg.get("dida_time_mode") or "completed_or_created",
            cfg.get("include_chats", True), cfg.get("include_doubao", True), cfg.get("include_workbuddy", True))
        items = [
            ("dida", "开关滴答清单", "include_dida true/false"),
            ("dtm", "切换滴答时间口径", "completed_or_created / completed / created / due"),
            ("chats", "开关全部 AI 对话", "include_chats（豆包 + WorkBuddy）"),
            ("doubao", "单独开关豆包对话", "include_doubao true/false"),
            ("wb", "单独开关 WorkBuddy", "include_workbuddy true/false"),
            ("imp", "导入豆包对话 JSON", "insight import-chats <文件或目录...>"),
            ("dsrc", "切换滴答读取方式", "dida_source：cli（默认）/ mcp / auto / local"),
            ("back", "返回主菜单", "按数字键 0 返回"),
        ]
        idx = _select_menu("【配置 · 滴答与 AI 对话数据源】", items, subtitle=subtitle)
        if idx is None or items[idx][0] == "back":
            return
        key = items[idx][0]
        if key == "dida":
            _exec_menu_command(["config", "--include-dida", "false" if cfg.get("include_dida", True) else "true"])
        elif key == "dtm":
            dm = _ask_in_clean_screen("切换滴答时间口径", "输入口径（%s，q 取消）：" % "/".join(DIDA_TIME_MODES))
            if dm:
                _exec_menu_command(["config", "--dida-time-mode", dm])
        elif key == "chats":
            _exec_menu_command(["config", "--include-chats", "false" if cfg.get("include_chats", True) else "true"])
        elif key == "doubao":
            _exec_menu_command(["config", "--include-doubao", "false" if cfg.get("include_doubao", True) else "true"])
        elif key == "wb":
            _exec_menu_command(["config", "--include-workbuddy", "false" if cfg.get("include_workbuddy", True) else "true"])
        elif key == "imp":
            paths = _ask_in_clean_screen("导入豆包对话 JSON", "输入 JSON 文件或目录路径（多个用空格分隔，q 取消）：")
            if paths:
                _exec_menu_command(["import-chats"] + paths.split())
        elif key == "dsrc":
            ds = _ask_in_clean_screen("切换滴答读取方式", "输入读取方式（%s，当前 %s，q 取消）：" % ("/".join(DIDA_SOURCES), resolve_dida_source(cfg)))
            if ds:
                _exec_menu_command(["config", "--dida-source", ds])


def _menu_notifications(cfg):
    while True:
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit:
            pass
        subtitle = "当前：完成后通知=%s ｜ 提示音=%s" % (
            "开启" if cfg.get("notify_on_complete", True) else "关闭", cfg.get("notify_sound") or "（静音）")
        items = [
            ("toggle", "开关任务完成通知", "notify_on_complete true/false"),
            ("sound", "修改提示音", "Glass / Ping / Submarine 等；none 静音"),
            ("test", "立即发送测试通知", "insight config --test-notify"),
            ("back", "返回主菜单", "按数字键 0 返回"),
        ]
        idx = _select_menu("【配置 · 系统通知设置】", items, subtitle=subtitle)
        if idx is None or items[idx][0] == "back":
            return
        key = items[idx][0]
        if key == "toggle":
            _exec_menu_command(["config", "--notify", "false" if cfg.get("notify_on_complete", True) else "true"])
        elif key == "sound":
            s = _ask_in_clean_screen("修改提示音", "提示音名称（Glass/Ping/Submarine；none 静音，留空取消）：")
            if s:
                _exec_menu_command(["config", "--notify-sound", "" if s.lower() == "none" else s])
        elif key == "test":
            _clear_screen()
            b = send_system_notification("insight 测试通知", "这是一条测试通知，收到说明桌面提醒已正常工作。",
                                         subtitle="通知测试", sound=cfg.get("notify_sound") or "Glass")
            log("测试通知发送结果：%s" % ("成功（后端 %s）" % b if b else "未成功（请检查系统通知权限）"))
            _wait_return_key()


def _menu_config(cfg):
    while True:
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit:
            pass
        aicfg = cfg.get("ai") or {}
        subtitle = "当前：模型=%s ｜ 自动上传=%s ｜ 笔记=%s ｜ 滴答=%s ｜ 对话=%s" % (
            aicfg.get("provider"), "开" if aicfg.get("auto_upload", True) else "关",
            "开" if cfg.get("include_notes", True) else "关",
            "开" if cfg.get("include_dida", True) else "关",
            "开" if cfg.get("include_chats", True) else "关")
        items = [
            ("provider", "切换模型通道", "codex-cli / codebuddy-cli / auto 等"),
            ("au", "开关自动上传知识库", "ai.auto_upload true/false"),
            ("doctor", "模型通道自检", "insight doctor"),
            ("check", "语雀连通性检查", "insight config --check"),
            ("datadir", "修改收藏数据源目录", "config --data-dir <目录>"),
            ("notes", "语雀小记数据源设置", "开关 / 时间字段 / 库路径"),
            ("extra", "滴答与 AI 对话数据源", "开关 / 时间口径 / 导入豆包 JSON"),
            ("notify", "系统通知设置", "开关 / 提示音 / 测试通知"),
            ("back", "返回主菜单", "按数字键 0 返回"),
        ]
        idx = _select_menu("【配置】模型通道与数据源设置", items, subtitle=subtitle)
        if idx is None or items[idx][0] == "back":
            return
        key = items[idx][0]
        if key == "provider":
            log_hint = "可选通道：%s" % PROVIDER_CHOICES_HINT
            p = _ask_in_clean_screen("切换模型通道", "%s\n输入通道名称（codex / codebuddy 也可，q 取消）：" % log_hint)
            if p:
                _exec_menu_command(["config", "--ai-provider", p])
        elif key == "au":
            cur = (cfg.get("ai") or {}).get("auto_upload", True)
            v = _ask_in_clean_screen("开关自动上传知识库", "当前=%s，设为 true 还是 false？（留空取消）：" % ("true" if cur else "false"))
            if v:
                _exec_menu_command(["config", "--auto-upload", v])
        elif key == "doctor":
            _exec_menu_command(["doctor"])
        elif key == "check":
            _exec_menu_command(["config", "--check"])
        elif key == "datadir":
            d = _ask_in_clean_screen("修改收藏数据源目录", "新的 data_dir 绝对路径（留空取消）：", "")
            if d:
                _exec_menu_command(["config", "--data-dir", d])
        elif key == "notes":
            _menu_notes(cfg)
        elif key == "extra":
            _menu_extra_sources(cfg)
        elif key == "notify":
            _menu_notifications(cfg)


class _NS:
    workdir = None
    data_dir = None
    config = None
    target = None


NS_FOR_REPL = _NS()


def run_repl():
    log("进入 insight 交互模式（单键直选，按 0 或 q 退出）。")
    time.sleep(0.8)
    while True:
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit as e:
            log(str(e))
            return 1
        aicfg = cfg.get("ai") or {}
        au = aicfg.get("auto_upload", True)
        header = "\n".join([
            "insight · 多源洞察（v%s）" % __version__,
            "模型：%s ｜ 自动上传：%s ｜ 笔记：%s ｜ 滴答：%s ｜ 对话：%s" % (
                aicfg.get("provider"), "开" if au else "关",
                "开" if cfg.get("include_notes", True) else "关",
                "开" if cfg.get("include_dida", True) else "关",
                "开" if cfg.get("include_chats", True) else "关"),
            "收藏源：%s" % cfg["data_dir"],
        ])

        def _au_note(base=""):
            return " · ".join(x for x in (base, "生成后自动同步知识库" if au else "") if x)

        menu = [
            ("1", "今日洞察", _au_note(), ["--daily", "--date", "today"]),
            ("2", "昨日洞察", _au_note(), ["--daily", "--prev"]),
            ("3", "本周洞察", _au_note("本周一至今天所在周"), ["--weekly", "--date", "today"]),
            ("4", "上周洞察", _au_note("上一个完整周（周一至周日）"), ["--weekly", "--prev"]),
            ("5", "本月洞察", _au_note("本月截至今天"), ["--monthly", "--date", "today"]),
            ("6", "上月洞察", _au_note("上一个完整自然月"), ["--monthly", "--prev"]),
            ("7", "指定周期", "按指定日 / 周 / 月 / 年生成洞察", None),
            ("8", "离线版", "本月数据，免费秒出，仅本地不上传", ["--monthly", "--date", "today", "--local"]),
            ("9", "只上传", "只上传本地已生成的洞察到知识库（--upload-only）", ["--upload-only"]),
            ("a", "状态 status", "查看数据源条数、覆盖日期与同步概况", "status"),
            ("b", "配置 config", "模型通道、自动上传、数据源与系统通知配置", "config"),
            ("exit", "退出", "退出交互模式（也可按 0 / q / Esc）", None),
        ]
        items = [(k, lb, ds) for k, lb, ds, _spec in menu]
        idx = _select_menu("主菜单 · 请选择要执行的操作", items, subtitle=header)
        if idx is None or menu[idx][0] == "exit":
            log("再见。")
            return 0

        spec = menu[idx][3]
        if menu[idx][0] == "7":
            spec = _ask_custom_period_args()
            if not spec:
                continue
        if spec == "status":
            _exec_menu_command(["status"])
            continue
        if spec == "config":
            _menu_config(cfg)
            continue
        _exec_menu_command(spec)


# ==========================================================================
# argparse 入口
# ==========================================================================

def _add_common(p, with_data_dir=True):
    p.add_argument("--workdir", help="输出与 state.json 所在工作目录（默认程序所在目录）")
    p.add_argument("--config", help="配置文件路径（默认程序所在目录下的 config.json）")
    if with_data_dir:
        p.add_argument("--data-dir", dest="data_dir", default=None,
                       help="收藏数据源目录（指向包含 <平台>/favorites.json 或 data/<平台>/favorites.json 的目录）")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="insight",
        description="个人收藏 AI 总结与兴趣洞察 CLI（日 / 周 / 月 / 年四粒度，输出 Markdown + HTML，可自动同步知识库对应目录）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  insight                                      进入交互式菜单\n"
            "  insight --monthly                            生成本地最新月份洞察\n"
            "  insight --daily --date 2026-12-28            生成指定日洞察\n"
            "  insight --weekly --prev                      生成上一完整周洞察\n"
            "  insight -w 2026-W52 --provider codex-cli     指定 ISO 周与模型通道\n"
            "  insight --yearly --year 2026                 生成年度洞察\n"
            "  insight --no-upload --daily                  本次只生成到本地不上传\n"
            "  insight --upload-only --weekly               只上传本地已生成的周度洞察\n"
            "  insight config --ai-provider codebuddy-cli   切换默认模型通道\n"
            "  insight config --auto-upload false           全局关闭生成后自动上传\n"
            "  insight config --data-dir /path/to/data      设置默认收藏数据目录\n"
            "  insight status / insight doctor              查看数据概况 / 模型通道自检\n"
        ),
    )
    sub = parser.add_subparsers(dest="command")

    ins = sub.add_parser(
        "run", aliases=["generate", "g"],
        help="生成洞察（默认子命令：直接输 insight --daily 等参数也会进入此命令）",
        description="对本地收藏按日、自然周（周一至周日）、月或年生成 AI 收藏总结与兴趣洞察（Markdown + HTML）。\n"
                    "文件名与标题统一以「每日洞察-」「每周洞察-」「每月洞察-」「每年洞察-」开头。\n"
                    "默认模型通道为 codex-cli，可通过 --provider、config.json ai.provider 或 insight config --ai-provider 切换。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common(ins)
    pg = ins.add_mutually_exclusive_group()
    pg.add_argument("--period", metavar="day|week|month|year", default=None,
                    help="洞察粒度：day / week（自然周周一至周日）/ month（默认）/ year，也接受 daily/weekly/monthly/yearly 或中文 日/周/月/年")
    pg.add_argument("--daily", action="store_const", const="day", dest="period", help="按日洞察（等价于 --period day）")
    pg.add_argument("--weekly", action="store_const", const="week", dest="period", help="按周洞察（自然周周一至周日）")
    pg.add_argument("--monthly", action="store_const", const="month", dest="period", help="按月洞察（默认粒度）")
    pg.add_argument("--yearly", action="store_const", const="year", dest="period", help="按年洞察")
    ins.add_argument("--date", metavar="YYYY-MM-DD", default=None,
                     help="指定日期（按日取该天，按周取所在自然周，按月/年取所在月/年；也支持 today / yesterday）")
    ins.add_argument("-w", "--week", metavar="YYYY-Www", default=None,
                     help="指定 ISO 自然周（如 2026-W52），自动按周洞察；可与 --prev 搭配取上一周")
    ins.add_argument("--year", metavar="YYYY", default=None, help="指定年份（如 2026），自动按年洞察")
    ins.add_argument("-m", "--month", metavar="YYYY-MM", help="指定分析月份 YYYY-MM（默认本地最新有数据的月份）")
    ins.add_argument("--prev", "--last", action="store_true", dest="prev",
                     help="分析上一个完整日历周期（昨日/上周/上月/去年）；若同时给了日期类参数则相对该锚点前移一期")
    ins.add_argument("--last-month", action="store_true", help="明确分析上一个自然月（等价于 --monthly --prev）")
    ins.add_argument("--from", "--start", dest="start", metavar="起始周期",
                     help="批量生成起始周期（含）：按月 YYYY-MM（默认），按日 YYYY-MM-DD，按周 YYYY-MM-DD 或 YYYY-Www，按年 YYYY")
    ins.add_argument("--to", "--end", dest="end", metavar="结束周期", help="批量生成结束周期（含），格式同 --from")
    ins.add_argument("--provider", choices=("codex-cli", "codebuddy-cli", "auto", "openai", "ollama", "claude-cli", "local"),
                     default=None, help="单次指定模型通道（不改 config.json）")
    ins.add_argument("--local", action="store_true", help="离线本地规则版：不调用大模型，关键词聚类与精确统计秒出（默认不自动上传）")
    ins.add_argument("--model", help="覆盖模型名（codex-cli 的 -m 模型；codebuddy-cli 模型 ID；OpenAI 兼容接口模型名）")
    ins.add_argument("--base-url", help="覆盖 OpenAI 兼容接口 base_url")
    ins.add_argument("--max-items", type=int, default=None, help="每个周期最多送模型精读的条数（默认 1500，统计数字仍按全量算）")
    ins.add_argument("--batch-size", type=int, default=None, help="每批送模型条数（默认 250，超出自动分批并行归纳再汇总）")
    ins.add_argument("--workers", type=int, default=None, help="分批并行并发数（默认 3，范围 1-5）")
    ins.add_argument("--force", action="store_true", help="忽略本地 AI 缓存重新调用模型生成")
    ins.add_argument("--format", choices=("both", "md", "html"), default="both", help="输出格式：both（默认）/ md / html")
    ins.add_argument("--out", metavar="目录", help="洞察输出目录（默认 <workdir>/out/insights；自定义目录默认不自动上传）")
    upg = ins.add_mutually_exclusive_group()
    upg.add_argument("--upload", action="store_true", help="强制生成后上传到知识库（优先于 auto_upload 与安全边界）")
    upg.add_argument("--no-upload", action="store_true", dest="no_upload", help="本次生成后只在本地输出不上传（覆盖 ai.auto_upload=true）")
    ins.add_argument("--upload-only", action="store_true",
                     help="不调模型，只上传本地已生成的洞察：不带粒度/日期传全部本地洞察，指定粒度传该粒度全部篇目，指定日期只传对应篇")
    ins.add_argument("--force-upload", action="store_true", help="上传时忽略 sha1 指纹强制覆盖更新目标篇")
    ins.add_argument("--target", metavar="目标", default=None, help="知识库目标（默认 yuque，取 config.json 的 sync.target）")
    ins.add_argument("--token", help="知识库鉴权 token（默认自动读环境变量、项目 .env 或语雀 skill 配置）")
    ins.add_argument("--interval", type=float, default=None, metavar="秒", help="上传每篇请求间隔秒数（语雀默认 3 秒）")
    ins.add_argument("--retries", type=int, default=4, help="上传触发限流时的重试次数（默认 4）")
    ins.add_argument("--backoff", type=float, default=20.0, help="上传限流退避基数秒（默认 20）")
    ins.add_argument("--open-web", action="store_true", help="上传失败时自动在浏览器打开对应文档网页")
    ins.add_argument("--dry-run", action="store_true", help="只预检粒度/周期/条数/模型通道与上传计划，不调模型、不做任何线上写操作")
    ins.add_argument("--doctor", action="store_true", help="只做 AI 模型通道自检")
    ng = ins.add_mutually_exclusive_group()
    ng.add_argument("--with-notes", action="store_true", dest="with_notes", default=False,
                    help="本次强制纳入语雀小记笔记（覆盖 config.json 的 include_notes=false）")
    ng.add_argument("--no-notes", action="store_true", dest="no_notes", default=False,
                    help="本次只用收藏数据，不纳入语雀小记笔记（覆盖 include_notes=true）")
    ins.add_argument("--notes-db", default=None, metavar="路径",
                     help="单次指定 notea 的 SQLite 数据库文件路径（默认读 config.json notes_db 或自动定位 ~/.notea/data/notea.db）")
    dg = ins.add_mutually_exclusive_group()
    dg.add_argument("--with-dida", action="store_true", dest="with_dida", default=False, help="本次强制纳入滴答清单任务")
    dg.add_argument("--no-dida", action="store_true", dest="no_dida", default=False, help="本次不纳入滴答清单任务")
    ins.add_argument("--dida-db", default=None, metavar="路径", help="单次指定本地兜底滴答 CoreData 数据库路径（--dida-source local 或远程失败兜底时使用）")
    ins.add_argument("--dida-source", choices=DIDA_SOURCES, default=None,
                     help="单次指定滴答读取方式：cli（默认，dida-cli 优先回退 MCP）/ mcp（官方 MCP 优先）/ auto / local（本地 SQLite）")
    ins.add_argument("--dida-cli", dest="dida_cli_bin", default=None, metavar="路径",
                     help="单次指定 dida-cli 可执行文件路径（默认自动查找）")
    ins.add_argument("--dida-time-mode", choices=DIDA_TIME_MODES, default=None,
                     help="滴答任务归期口径：completed_or_created（默认，已完成按完成时间、未完成按创建时间）/ completed / created / due")
    cg = ins.add_mutually_exclusive_group()
    cg.add_argument("--with-chats", action="store_true", dest="with_chats", default=False, help="本次强制纳入 AI 对话记录（豆包 + WorkBuddy）")
    cg.add_argument("--no-chats", action="store_true", dest="no_chats", default=False, help="本次不纳入任何 AI 对话记录")
    ins.add_argument("--no-doubao", action="store_true", dest="no_doubao", default=False, help="本次不纳入豆包对话（其他对话源不受影响）")
    ins.add_argument("--no-workbuddy", action="store_true", dest="no_workbuddy", default=False, help="本次不纳入 WorkBuddy 对话")
    ins.add_argument("--doubao-dir", default=None, metavar="目录", help="单次指定豆包对话快照目录（YYYY-MM-DD.json）")
    ins.add_argument("--workbuddy-dir", default=None, metavar="目录", help="单次指定 WorkBuddy 根目录（含 projects/ 与 workbuddy.db）")
    ng_notify = ins.add_mutually_exclusive_group()
    ng_notify.add_argument("--notify", action="store_true", dest="notify_opt", default=None, help="本次任务结束后强制发送系统通知")
    ng_notify.add_argument("--no-notify", action="store_false", dest="notify_opt", help="本次任务结束后不发送系统通知")
    ins.add_argument("--open", action="store_true", dest="open_report", default=False,
                     help="任务完成后自动用浏览器打开第一篇生成的 HTML 报告")
    ins.set_defaults(func=cmd_run)

    c = sub.add_parser("config", help="查看或修改配置（模型通道、自动上传开关、数据源目录）及连通性检查")
    _add_common(c, with_data_dir=False)
    c.add_argument("--ai-provider", dest="ai_provider", metavar="通道", default=None,
                   help="设置默认模型通道并写入 config.json（支持 codex / codebuddy / cbc 等简写）：" + PROVIDER_CHOICES_HINT)
    c.add_argument("--auto-upload", dest="auto_upload", metavar="true|false", default=None,
                   help="设置生成后是否自动上传知识库（true / false），写入 config.json")
    c.add_argument("--data-dir", dest="set_data_dir", metavar="路径", default=None,
                   help="设置默认收藏数据源目录 data_dir 并写入 config.json")
    c.add_argument("--include-notes", metavar="true|false", default=None,
                   help="设置默认是否纳入语雀小记笔记（true / false），写入 config.json")
    c.add_argument("--notes-db", dest="set_notes_db", metavar="路径", default=None,
                   help="设置 notea.db 数据库文件路径并写入 config.json（传 \"\" 恢复自动定位 ~/.notea/data/notea.db）")
    c.add_argument("--notes-time-field", metavar="created_at|updated_at", default=None,
                   help="笔记按哪个时间归入洞察周期：created_at（创建时间，默认，与收藏时间口径一致）或 updated_at（最后更新时间）")
    c.add_argument("--include-dida", metavar="true|false", default=None, help="设置默认是否纳入滴答清单任务")
    c.add_argument("--dida-db", dest="set_dida_db", metavar="路径", default=None, help="设置滴答本地数据库文件路径（传 \"\" 恢复默认）")
    c.add_argument("--dida-source", dest="set_dida_source", metavar="cli|mcp|auto|local", default=None,
                   help="设置滴答读取方式：cli（默认）/ mcp / auto / local")
    c.add_argument("--dida-cli", dest="set_dida_cli_bin", metavar="路径", default=None,
                   help="设置 dida-cli 可执行文件路径（传 \"\" 恢复自动查找）")
    c.add_argument("--dida-mcp-url", dest="set_dida_mcp_url", metavar="URL", default=None,
                   help="设置滴答官方 MCP 地址（默认 %s）" % DIDA_DEFAULT_MCP_URL)
    c.add_argument("--dida-time-mode", metavar="completed_or_created|completed|created|due", default=None,
                   help="设置滴答任务归入周期的时间口径（默认 completed_or_created）")
    c.add_argument("--include-chats", metavar="true|false", default=None, help="设置默认是否纳入 AI 对话记录（豆包 + WorkBuddy）")
    c.add_argument("--include-doubao", metavar="true|false", default=None, help="设置默认是否纳入豆包对话快照")
    c.add_argument("--include-workbuddy", metavar="true|false", default=None, help="设置默认是否纳入 WorkBuddy 对话")
    c.add_argument("--doubao-dir", dest="set_doubao_dir", metavar="目录", default=None, help="设置豆包对话快照目录（传 \"\" 恢复默认 <workdir>/data/doubao）")
    c.add_argument("--workbuddy-dir", dest="set_workbuddy_dir", metavar="目录", default=None, help="设置 WorkBuddy 根目录（传 \"\" 恢复默认 ~/.workbuddy）")
    c.add_argument("--notify", dest="cfg_notify", metavar="true|false", default=None,
                   help="设置任务完成后是否发送桌面系统通知（true / false），写入 config.json")
    c.add_argument("--notify-sound", dest="notify_sound", metavar="提示音", default=None,
                   help="设置通知提示音名称（macOS 常用 Glass / Ping / Submarine，传 \"\" 关闭提示音），写入 config.json")
    c.add_argument("--test-notify", action="store_true", help="立即发送一条测试系统通知，验证通知权限与提示音")
    c.add_argument("--check", action="store_true", help="检查当前知识库目标接口连通性（语雀读取目录树测试）")
    c.set_defaults(func=cmd_config)

    ic = sub.add_parser("import-chats", help="把豆包对话导出 JSON 导入到本地按日快照目录（YYYY-MM-DD.json）")
    _add_common(ic, with_data_dir=False)
    ic.add_argument("paths", nargs="+", metavar="JSON路径", help="豆包对话 JSON 文件或目录（可多个；支持 turns/messages 结构）")
    ic.add_argument("--doubao-dir", default=None, metavar="目录", help="目标快照目录（默认 config.json doubao_dir 或 <workdir>/data/doubao）")
    ic.set_defaults(func=cmd_import_chats)

    d = sub.add_parser("doctor", help="AI 模型通道自检（Codex CLI 登录、CodeBuddy CLI、API Key、Ollama）")
    _add_common(d)
    d.set_defaults(func=cmd_doctor)

    s = sub.add_parser("status", aliases=["sources", "info"], help="查看数据源条数、日期范围、本地报告与知识库同步概况")
    _add_common(s)
    s.add_argument("--target", default=None)
    s.set_defaults(func=cmd_status)

    sub.add_parser("repl", help="进入交互式菜单").set_defaults(func=lambda _a: run_repl())
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        if sys.stdin.isatty():
            return run_repl()
        build_parser().print_help()
        return 0
    known_cmds = {"run", "generate", "g", "config", "doctor", "status", "sources", "info", "repl", "import-chats", "-h", "--help", "--version"}
    if argv[0] not in known_cmds:
        # 支持直接 insight --daily ... 或 help
        if argv[0] == "insight":
            argv = argv[1:]
        elif argv[0] == "help":
            build_parser().print_help()
            return 0
        if not argv:
            return 0
        if argv[0].startswith("-"):
            argv = ["run"] + argv
        else:
            build_parser().parse_args(argv)  # 触发标准未知命令报错
            return 2
    if argv and argv[0] == "repl":
        return run_repl()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    return int(args.func(args) or 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stdout.write("\n已中断。\n")
        sys.exit(130)
