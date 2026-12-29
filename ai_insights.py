#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ai_insights.py —— insight 的「AI 收藏总结与兴趣洞察」核心模块（按日 / 按周 / 按月 / 按年）

把四平台合并收藏中的某日、某个自然周（周一至周日）、某个月或某年的数据做深度总结与洞察，输出 Markdown + HTML：
  - 核心兴趣主题聚类（主题概括、兴趣信号、主题内平台分布，附真实链接代表收藏）
  - 兴趣迁移与环比变化（与昨日 / 上周 / 上月 / 去年基线对比：新出现 / 升温 / 持续 / 降温）
  - 跨平台交叉信号（同一兴趣在多个平台同时出现等强信号）
  - 值得重读的精选收藏、可执行行动清单、兴趣画像标签
  - 本地精确统计底稿（渠道、类型、时段、活跃天数、作者 Top 榜——数字一律由 Python 计算）

模型提供方（ai.provider）：
  - codex-cli（默认）：调用本机 codex exec（复用 codex login 的登录态，无需另配 API Key）
  - codebuddy-cli：调用本机 codebuddy -p（复用本机 CodeBuddy 账号登录态，无需另配 API Key；
                   可用 ai.model / --model 指定模型 ID，留空用 CodeBuddy 默认模型）
  - auto：自动选择：优先已配置的 OpenAI 兼容 API Key → 本机已登录的 Codex CLI
          → 本机 CodeBuddy CLI → 本机 Ollama 服务
  - openai：任意 OpenAI 兼容 /chat/completions 接口（豆包火山方舟 / DeepSeek / OpenAI / 通义千问等）
  - ollama：本机 Ollama 的 OpenAI 兼容接口（默认 http://127.0.0.1:11434/v1）
  - local：离线本地规则版（不调用大模型，基于关键词聚类与统计，免费秒出）

外部接口约束：本模块不反向 import insight.py；数据源与知识库操作函数通过 ops 字典注入 cmd_insights(args, cfg, ops)。
"""

import concurrent.futures
import glob
import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, date, timedelta

PROMPT_VERSION = "insight-v4"

AI_DEFAULT_CONFIG = {
    "provider": "codex-cli",
    "auto_upload": True,
    "preset": "",
    "base_url": "",
    "model": "",
    "api_key_env": "",
    "timeout": 240,
    "batch_size": 250,
    "max_items": 1500,
    "workers": 3,
    "temperature": 0.3,
    "insights_dir_title": "",
}

# OpenAI 兼容服务的常用预设（只放公开地址与模型名，不含任何密钥）
HTTP_PRESETS = {
    "doubao": {
        "label": "豆包（火山方舟）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "",
        "key_env": "ARK_API_KEY",
        "notes": "在 .env 写 ARK_API_KEY=你的Key，并在 config.json 的 ai.model 填模型 ID 或推理接入点 ID（ep-...）。",
    },
    "ark": None,  # 下方映射到 doubao
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
        "notes": "在 .env 写 DEEPSEEK_API_KEY=你的Key 即可（默认模型 deepseek-chat，可用 ai.model 改）。",
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "key_env": "OPENAI_API_KEY",
        "notes": "在 .env 写 OPENAI_API_KEY=sk-... 即可（默认模型 gpt-4o-mini，可用 ai.model 改）。",
    },
    "qwen": {
        "label": "通义千问（阿里云百炼）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "key_env": "DASHSCOPE_API_KEY",
        "notes": "在 .env 写 DASHSCOPE_API_KEY=sk-... 即可（默认模型 qwen-plus，可用 ai.model 改）。",
    },
    "ollama": {
        "label": "Ollama（本机）",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "",
        "key_env": "",
        "notes": "本机已启动 ollama 且有模型时自动识别，也可用 ai.model 指定模型名。",
    },
}
HTTP_PRESETS["ark"] = HTTP_PRESETS["doubao"]

MAX_THEMES = 8
MIN_ITEMS_FOR_CLUSTER = 12


# ==========================================================================
# 基础工具
# ==========================================================================

def _log(msg):
    print(msg, flush=True)


def _h(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def _clean_text(s):
    s = re.sub(r"<[^>]+>", " ", str(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _md_link_text(s):
    return str(s or "").replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _read_dotenv(workdir):
    """只读解析 <workdir>/.env 的 KEY=VALUE，不修改全局环境变量。"""
    out = {}
    for path in (os.path.join(workdir, ".env"),):
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip()
                    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                        v = v[1:-1]
                    if k and k not in out:
                        out[k] = v
        except Exception:
            continue
    return out


def _cred_lookup(workdir, key):
    if not key:
        return ""
    return (os.environ.get(key) or _read_dotenv(workdir).get(key) or "").strip()


def _extract_json(text):
    """从模型输出里稳健提取第一个完整 JSON 对象。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = s.find("{")
    candidates = []
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    chunk = s[start:i + 1]
                    try:
                        obj = json.loads(chunk)
                        if isinstance(obj, dict):
                            score = (10 if "themes" in obj else 0) + (5 if "partial_themes" in obj else 0) + len(obj)
                            candidates.append((score, -start, obj))
                    except Exception:
                        pass
                    break
        start = s.find("{", start + 1)
    if candidates:
        candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
        return candidates[0][2]
    raise ValueError("模型输出中没有可解析的 JSON 对象")


def _fmt_duration(sec):
    sec = max(0, int(round(sec)))
    if sec < 60:
        return "%d 秒" % sec
    return "%d分%02d秒" % (sec // 60, sec % 60)


def _ym_label(ym):
    y, m = ym.split("-")[:2]
    return "%d年%02d月" % (int(y), int(m))


def _prev_cal_month(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return "%04d-%02d" % (y, m)


# ---------------- 日 / 周 / 月 / 年 周期计算 ----------------

PERIOD_KINDS = ("day", "week", "month", "year")
PERIOD_KIND_CN = {"day": "日度", "week": "周度", "month": "月度", "year": "年度"}
PERIOD_CUR_WORD = {"day": "当日", "week": "本周", "month": "本月", "year": "本年"}
PERIOD_PREV_WORD = {"day": "昨日", "week": "上周", "month": "上月", "year": "去年"}
PERIOD_UNIT_NOUN = {"day": "天", "week": "周", "month": "个月", "year": "年"}
_WEEKDAYS_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def normalize_period_kind(val):
    s = str(val or "").strip().lower()
    table = {
        "day": "day", "daily": "day", "d": "day", "日": "day", "日度": "day", "按日": "day",
        "week": "week", "weekly": "week", "w": "week", "周": "week", "周度": "week", "按周": "week",
        "month": "month", "monthly": "month", "m": "month", "月": "month", "月度": "month", "按月": "month",
        "year": "year", "yearly": "year", "annual": "year", "y": "year", "年": "year", "年度": "year", "按年": "year",
    }
    if s not in table:
        raise ValueError("未知洞察粒度 %r（可选 day/week/month/year，或中文 日/周/月/年）" % val)
    return table[s]


def week_key_of(d):
    iso = d.isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1])


def period_key_from_date(kind, d):
    if kind == "day":
        return d.strftime("%Y-%m-%d")
    if kind == "week":
        return week_key_of(d)
    if kind == "month":
        return d.strftime("%Y-%m")
    if kind == "year":
        return "%04d" % d.year
    raise ValueError("未知洞察粒度：%s" % kind)


def normalize_week_key(raw):
    m = re.match(r"^(\d{4})-W(\d{1,2})$", str(raw or "").strip(), re.I)
    if not m:
        raise ValueError("周格式不正确：%r（请用 YYYY-Www 格式，如 2026-W52；也可直接用 --date 传周内任意日期）" % raw)
    y, w = int(m.group(1)), int(m.group(2))
    try:
        date.fromisocalendar(y, w, 1)
    except ValueError as e:
        raise ValueError("无效 ISO 周：%s（%s）" % (raw, e))
    return "%04d-W%02d" % (y, w)


def parse_date_flexible(raw):
    s = str(raw or "").strip()
    low = s.lower()
    today = datetime.now().date()
    if low in ("today", "today0") or s == "今天":
        return today
    if low == "yesterday" or s == "昨天":
        return today - timedelta(days=1)
    s2 = s.replace("/", "-").replace(".", "-")
    try:
        return datetime.strptime(s2, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("日期格式不正确：%r（请用 YYYY-MM-DD，或直接写 today / yesterday）" % raw)


def parse_period_key(kind, raw):
    s = str(raw or "").strip()
    if kind == "day":
        return parse_date_flexible(s).isoformat()
    if kind == "week":
        if re.match(r"^\d{4}-W\d{1,2}$", s, re.I):
            return normalize_week_key(s)
        return week_key_of(parse_date_flexible(s))
    if kind == "month":
        return normalize_period_key_input(s)
    if kind == "year":
        if not re.match(r"^\d{4}$", s):
            raise ValueError("年份格式不正确：%r（请用 4 位年份，如 2026）" % raw)
        y = int(s)
        if not (1 <= y <= 9999):
            raise ValueError("年份超出范围：%s" % s)
        return "%04d" % y
    raise ValueError("未知洞察粒度：%s" % kind)


def normalize_period_key_input(s):
    s2 = str(s or "").strip().replace("/", "-").replace(".", "-")
    m = re.match(r"^(\d{4})-(\d{1,2})$", s2)
    if not m or not (1 <= int(m.group(2)) <= 12):
        raise ValueError("月份格式不正确：%r（请用 YYYY-MM，如 2026-12）" % s)
    return "%04d-%02d" % (int(m.group(1)), int(m.group(2)))


def period_bounds(kind, pk):
    """返回 [开始日期, 结束日期（含当天）]。"""
    if kind == "day":
        d0 = date.fromisoformat(pk)
        return d0, d0
    if kind == "week":
        key = normalize_week_key(pk)
        y, w = int(key[:4]), int(key[6:])
        d0 = date.fromisocalendar(y, w, 1)
        return d0, d0 + timedelta(days=6)
    if kind == "month":
        y, m = int(pk[:4]), int(pk[5:7])
        d0 = date(y, m, 1)
        d1 = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
        return d0, d1 - timedelta(days=1)
    if kind == "year":
        y = int(pk)
        return date(y, 1, 1), date(y, 12, 31)
    raise ValueError("未知洞察粒度：%s" % kind)


def prev_period_key(kind, pk):
    if kind == "month":
        return _prev_cal_month(pk)
    d0 = period_bounds(kind, pk)[0]
    if kind == "day":
        return (d0 - timedelta(days=1)).isoformat()
    if kind == "week":
        return week_key_of(d0 - timedelta(days=7))
    if kind == "year":
        return "%04d" % (int(pk) - 1)
    raise ValueError("未知洞察粒度：%s" % kind)


def next_period_key(kind, pk):
    d0, d1 = period_bounds(kind, pk)
    return period_key_from_date(kind, d1 + timedelta(days=1))


def period_key_matches_kind(kind, key):
    pat = {"day": r"\d{4}-\d{2}-\d{2}", "week": r"\d{4}-W\d{2}",
           "month": r"\d{4}-\d{2}", "year": r"\d{4}"}[kind]
    return bool(re.fullmatch(pat, key or ""))


def period_label(kind, pk):
    if kind == "day":
        d0 = date.fromisoformat(pk)
        return "%d年%02d月%02d日" % (d0.year, d0.month, d0.day)
    if kind == "week":
        key = normalize_week_key(pk)
        return "%d年第%d周" % (int(key[:4]), int(key[6:]))
    if kind == "month":
        return _ym_label(pk)
    if kind == "year":
        return "%d年" % int(pk)
    raise ValueError("未知洞察粒度：%s" % kind)


def period_full_label(kind, pk):
    d0, d1 = period_bounds(kind, pk)
    if kind == "day":
        return "%s（%s）" % (period_label(kind, pk), _WEEKDAYS_CN[d0.weekday()])
    if kind == "week":
        end_txt = "%d月%d日" % (d1.month, d1.day)
        if d0.year != d1.year:
            return "%s（%d月%d日–%s，共 7 天）" % (period_label(kind, pk), d0.month, d0.day, "%d年%d月%d日" % (d1.year, d1.month, d1.day))
        return "%s（%d月%d日–%s，共 7 天）" % (period_label(kind, pk), d0.month, d0.day, end_txt)
    if kind == "month":
        return period_label(kind, pk)
    return "%s（1月1日–12月31日）" % period_label(kind, pk)


PERIOD_DOC_PREFIX = {
    "day": "每日洞察",
    "week": "每周洞察",
    "month": "每月洞察",
    "year": "每年洞察",
}


def period_doc_title(kind, pk):
    """洞察报告标题与本地文件名前缀：每日洞察 / 每周洞察 / 每月洞察 / 每年洞察。"""
    return PERIOD_DOC_PREFIX[kind] + "-" + period_label(kind, pk)


def parse_doc_title_key(fn):
    """从本地洞察 Markdown 文件名还原 (kind, pk)；兼容新旧两种命名前缀，不匹配返回 None。"""
    base = fn[:-3] if fn.endswith(".md") else fn
    patterns = [
        ("day", r"^(?:每日洞察|文章收藏日度洞察)-(\d{4})年(\d{1,2})月(\d{1,2})日$", lambda m: "%04d-%02d-%02d" % tuple(int(x) for x in m.groups())),
        ("week", r"^(?:每周洞察|文章收藏周度洞察)-(\d{4})年第(\d{1,2})周$", lambda m: "%04d-W%02d" % (int(m.group(1)), int(m.group(2)))),
        ("month", r"^(?:每月洞察|文章收藏洞察)-(\d{4})年(\d{1,2})月$", lambda m: "%04d-%02d" % (int(m.group(1)), int(m.group(2)))),
        ("year", r"^(?:每年洞察|文章收藏年度洞察)-(\d{4})年$", lambda m: m.group(1)),
    ]
    for kind, pat, conv in patterns:
        m = re.match(pat, base)
        if m:
            try:
                return kind, parse_period_key(kind, conv(m))
            except Exception:
                return None
    return None


def _short_url_host(u):
    m = re.match(r"https?://([^/]+)", str(u or ""))
    return m.group(1).lower().lstrip("www.") if m else ""


# ==========================================================================
# 模型客户端
# ==========================================================================

class OpenAICompatClient:
    """任意 OpenAI 兼容 /chat/completions 接口（含 Ollama 本地服务）。"""

    kind = "openai"

    def __init__(self, base_url, model, api_key="", timeout=240, temperature=0.3, label=None):
        self.base_url = (base_url or "").rstrip("/")
        self.model = model or ""
        self.api_key = api_key or ""
        self.timeout = float(timeout or 240)
        self.temperature = temperature
        self._label = label

    @property
    def label(self):
        return self._label or ("OpenAI 兼容接口 · %s" % (self.model or "未指定模型"))

    @property
    def cache_model_key(self):
        return "openai|%s|%s" % (self.base_url, self.model)

    def chat_json(self, system_prompt, user_prompt):
        url = self.base_url + "/chat/completions"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
        }
        last_err = None
        for attempt in range(2):
            body = dict(payload)
            if attempt == 1:
                body.pop("response_format", None)
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = "Bearer " + self.api_key
            req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                         headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", errors="replace")[:400]
                except Exception:
                    pass
                if attempt == 0 and e.code == 400 and "response_format" in detail:
                    continue
                raise RuntimeError("AI 接口 HTTP %s：%s" % (e.code, detail or e.reason))
            except Exception as e:
                last_err = RuntimeError("AI 接口请求失败：%s" % e)
                break
            try:
                data = json.loads(raw)
                content = data["choices"][0]["message"]["content"]
                if isinstance(content, list):
                    content = "".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in content)
                return _extract_json(content)
            except Exception as e:
                last_err = RuntimeError("AI 响应解析失败：%s" % e)
                break
        raise last_err or RuntimeError("AI 接口调用失败")


class CodexCliClient:
    """调用本机 codex exec（复用用户已登录的 ChatGPT 账号 / Codex 配置）。"""

    kind = "codex-cli"

    def __init__(self, bin_path, model="", timeout=240):
        self.bin_path = bin_path
        self.model = model or ""
        self.timeout = float(timeout or 240)

    @property
    def label(self):
        return "Codex CLI（本机 ChatGPT 订阅）" + (" · " + self.model if self.model else "（默认模型）")

    @property
    def cache_model_key(self):
        return "codex-cli|%s" % (self.model or "default")

    def chat_json(self, system_prompt, user_prompt):
        full_prompt = system_prompt + "\n\n" + user_prompt
        last_err = None
        for attempt in range(2):
            prompt = full_prompt
            if attempt == 1:
                prompt += "\n\n（注意：上一次输出无法被解析为合法 JSON。这次请务必只输出一个合法 JSON 对象，不要代码围栏、不要多余解释。）"
            with tempfile.TemporaryDirectory(prefix="insight-ai-") as td:
                last_file = os.path.join(td, "last_message.txt")
                cmd = [
                    self.bin_path, "exec",
                    "--ephemeral", "--sandbox", "read-only", "--skip-git-repo-check",
                    "--color", "never", "--output-last-message", last_file,
                ]
                if self.model:
                    cmd += ["-m", self.model]
                cmd.append("-")
                proc = subprocess.Popen(cmd, cwd=td, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, start_new_session=True)
                try:
                    out, err = proc.communicate(input=prompt, timeout=self.timeout)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, 9)
                    except Exception:
                        proc.kill()
                    proc.wait()
                    last_err = RuntimeError("Codex CLI 单次分析超过 %d 秒超时" % int(self.timeout))
                    continue
                text = ""
                if os.path.exists(last_file):
                    try:
                        with open(last_file, encoding="utf-8") as f:
                            text = f.read().strip()
                    except Exception:
                        pass
                if proc.returncode != 0:
                    msg = (err or out or "").strip().replace("\n", " ")[-300:]
                    last_err = RuntimeError("Codex CLI 返回码 %s：%s" % (proc.returncode, msg))
                    continue
                try:
                    return _extract_json(text or out)
                except Exception as e:
                    last_err = RuntimeError("Codex CLI JSON 解析失败：%s" % e)
                    continue
        raise last_err or RuntimeError("Codex CLI 调用失败")


class ClaudeCliClient:
    """可选：调用已登录的 claude -p（Claude Code CLI）。"""

    kind = "claude-cli"

    def __init__(self, bin_path, model="", timeout=240):
        self.bin_path = bin_path
        self.model = model or ""
        self.timeout = float(timeout or 240)

    @property
    def label(self):
        return "Claude CLI（claude -p）" + (" · " + self.model if self.model else "")

    @property
    def cache_model_key(self):
        return "claude-cli|%s" % (self.model or "default")

    def chat_json(self, system_prompt, user_prompt):
        cmd = [self.bin_path, "-p", "--output-format", "text", "--max-turns", "1"]
        if self.model:
            cmd += ["--model", self.model]
        last_err = None
        for attempt in range(2):
            prompt = system_prompt + "\n\n" + user_prompt
            if attempt == 1:
                prompt += "\n\n请只输出合法 JSON 对象，不要代码围栏或多余文字。"
            proc = subprocess.Popen(cmd, cwd=tempfile.gettempdir(), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    start_new_session=True)
            try:
                out, err = proc.communicate(input=prompt, timeout=self.timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, 9)
                except Exception:
                    proc.kill()
                proc.wait()
                last_err = RuntimeError("Claude CLI 超时")
                continue
            if proc.returncode != 0:
                msg = (err or out or "").strip().replace("\n", " ")[-200:]
                raise RuntimeError("Claude CLI 不可用（返回码 %s）：%s" % (proc.returncode, msg))
            try:
                return _extract_json(out)
            except Exception as e:
                last_err = RuntimeError("Claude CLI JSON 解析失败：%s" % e)
        raise last_err


class CodeBuddyCliClient:
    """调用本机 codebuddy -p（CodeBuddy Code CLI，复用本机已登录的 CodeBuddy 账号）。"""

    kind = "codebuddy-cli"

    def __init__(self, bin_path, model="", timeout=240):
        self.bin_path = bin_path
        self.model = model or ""
        self.timeout = float(timeout or 240)

    @property
    def label(self):
        return "CodeBuddy CLI（codebuddy -p）" + (" · " + self.model if self.model else "（默认模型）")

    @property
    def cache_model_key(self):
        return "codebuddy-cli|%s" % (self.model or "default")

    def _env(self):
        # nvm 安装的 codebuddy 是 node 脚本，确保其所在 bin 目录（含 node）在 PATH 最前
        env = dict(os.environ)
        bindir = os.path.dirname(os.path.abspath(self.bin_path))
        env["PATH"] = bindir + (os.pathsep + env["PATH"] if env.get("PATH") else "")
        return env

    @staticmethod
    def _parse_stdout(out):
        """从 --output-format json 的事件数组里提取最终 assistant 结果文本，并识别模型侧报错。"""
        s = (out or "").strip()
        if not s:
            return ""
        try:
            data = json.loads(s)
        except Exception:
            return s
        if isinstance(data, dict) and isinstance(data.get("result"), str):
            data = [data]
        if isinstance(data, list):
            last_result = None
            last_assistant = None
            for it in data:
                if not isinstance(it, dict):
                    continue
                if it.get("type") == "result":
                    last_result = it
                elif it.get("type") == "message" and it.get("role") == "assistant":
                    content = it.get("content")
                    if isinstance(content, str):
                        last_assistant = content
                    elif isinstance(content, list):
                        parts = [str(c.get("text") or "") for c in content
                                 if isinstance(c, dict) and c.get("text")]
                        if parts:
                            last_assistant = "\n".join(parts)
            if last_result is not None:
                if last_result.get("is_error"):
                    raise RuntimeError("CodeBuddy CLI 模型返回错误：%s" % str(last_result.get("result") or "")[:300])
                if last_result.get("result"):
                    return str(last_result["result"])
            return last_assistant or ""
        return s

    def chat_json(self, system_prompt, user_prompt):
        cmd = [
            self.bin_path, "-p", "--output-format", "text",
            "--no-session-persistence", "--max-turns", "1",
            "--tools", "", "--strict-mcp-config",
            "--system-prompt", system_prompt,
        ]
        if self.model:
            cmd += ["--model", self.model]
        last_err = None
        for attempt in range(2):
            prompt = user_prompt
            if attempt == 1:
                prompt += "\n\n（注意：上一次输出无法被解析为合法 JSON。这次请务必只输出一个合法 JSON 对象，不要代码围栏、不要多余解释。）"
            with tempfile.TemporaryDirectory(prefix="insight-cb-") as td:
                proc = subprocess.Popen(cmd, cwd=td, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, start_new_session=True,
                                        env=self._env())
                try:
                    out_b, err_b = proc.communicate(input=prompt.encode("utf-8"), timeout=self.timeout)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, 9)
                    except Exception:
                        proc.kill()
                    proc.wait()
                    last_err = RuntimeError("CodeBuddy CLI 单次分析超过 %d 秒超时" % int(self.timeout))
                    continue
                out = (out_b or b"").decode("utf-8", errors="replace")
                err = (err_b or b"").decode("utf-8", errors="replace")
                if proc.returncode != 0:
                    msg = (err or out or "").strip().replace("\n", " ")[-300:]
                    raise RuntimeError("CodeBuddy CLI 不可用（返回码 %s）：%s" % (proc.returncode, msg))
                try:
                    text = out.strip()
                    return _extract_json(text)
                except RuntimeError:
                    raise
                except Exception as e:
                    last_err = RuntimeError("CodeBuddy CLI JSON 解析失败：%s" % e)
        raise last_err or RuntimeError("CodeBuddy CLI 调用失败")


def _find_codebuddy_bin():
    """查找 CodeBuddy CLI 可执行文件：PATH 优先，其次 cbc，再扫常见 nvm 版本目录与全局安装路径。"""
    for name in ("codebuddy", "cbc"):
        p = shutil.which(name)
        if p:
            return p
    nvm_bins = glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/codebuddy"))

    def _vkey(path):
        try:
            ver = path.split("/versions/node/")[1].split("/")[0].lstrip("v")
            return tuple(int(x) if x.isdigit() else 0 for x in ver.split("."))
        except Exception:
            return (0,)

    nvm_bins.sort(key=_vkey, reverse=True)
    for c in nvm_bins + [
        os.path.expanduser("~/.local/bin/codebuddy"),
        "/usr/local/bin/codebuddy",
        "/opt/homebrew/bin/codebuddy",
    ]:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def _find_bin(name, extra_candidates=()):
    p = shutil.which(name)
    if p:
        return p
    for c in extra_candidates:
        c = os.path.expanduser(c)
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def _codex_login_status(bin_path):
    """返回 (是否已登录, 状态说明)。只读 codex login status，不发起模型请求。"""
    try:
        r = subprocess.run([bin_path, "login", "status"], capture_output=True, text=True, timeout=15)
        txt = ((r.stdout or "") + " " + (r.stderr or "")).strip()
        if r.returncode == 0 and "logged in" in txt.lower():
            return True, txt.splitlines()[0][:120] if txt else "已登录"
        return False, (txt.splitlines()[0][:120] if txt else "未登录")
    except Exception as e:
        return False, "状态检查失败：%s" % e


def _ollama_models(base_url="http://127.0.0.1:11434/v1", timeout=2.0):
    """Ollama 在线时返回本地已安装模型名列表，否则空列表。"""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    try:
        with urllib.request.urlopen(root + "/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [m.get("name") for m in (data.get("models") or []) if m.get("name")]
    except Exception:
        return []


def _resolve_http_settings(aicfg, workdir, override_base="", override_model=""):
    """合并 ai.preset / ai.base_url / ai.model 与对应密钥，返回 (base_url, model, api_key, preset_info)。"""
    preset_key = (aicfg.get("preset") or "").strip().lower()
    preset = HTTP_PRESETS.get(preset_key) if preset_key else None
    base_url = (override_base or aicfg.get("base_url") or (preset or {}).get("base_url") or "").strip()
    model = (override_model or aicfg.get("model") or (preset or {}).get("model") or "").strip()
    api_key = (aicfg.get("api_key") or "").strip()

    key_env_candidates = []
    if aicfg.get("api_key_env"):
        key_env_candidates.append(aicfg["api_key_env"].strip())
    if preset and preset.get("key_env"):
        key_env_candidates.append(preset["key_env"])
    key_env_candidates.append("AI_API_KEY")
    b_low = base_url.lower()
    if "volces.com" in b_low or "ark" in b_low:
        key_env_candidates.append("ARK_API_KEY")
    if "deepseek" in b_low:
        key_env_candidates.append("DEEPSEEK_API_KEY")
    if "dashscope" in b_low:
        key_env_candidates.append("DASHSCOPE_API_KEY")
    if "openai.com" in b_low:
        key_env_candidates.append("OPENAI_API_KEY")
    if "moonshot" in b_low:
        key_env_candidates.append("MOONSHOT_API_KEY")

    if not api_key:
        for k in key_env_candidates:
            api_key = _cred_lookup(workdir, k)
            if api_key:
                break

    # 本地接口（Ollama / LM Studio 等）允许空 Key
    is_local_http = ("127.0.0.1" in b_low or "localhost" in b_low)
    if not model and is_local_http and (preset_key == "ollama" or not preset):
        ms = _ollama_models(base_url)
        if ms:
            model = ms[0]
    return base_url, model, api_key, preset


def resolve_ai_client(args, cfg, allow_local_flag=True):
    """解析并返回 (client 或 None, 说明/报错信息, source_label)。allow_local_flag 时 --local 走离线规则。"""
    workdir = cfg["workdir"]
    aicfg = dict(AI_DEFAULT_CONFIG)
    aicfg.update(cfg.get("ai") or {})
    # DEFAULT_CONFIG 之外的 config.json ai 配置在 load_config 已合并进 cfg['ai']
    provider = (getattr(args, "provider", None) or aicfg.get("provider") or "auto").strip().lower()
    if allow_local_flag and getattr(args, "local", False):
        provider = "local"

    override_base = (getattr(args, "base_url", None) or "").strip()
    override_model = (getattr(args, "model", None) or "").strip()
    timeout = aicfg.get("timeout") or 240
    try:
        timeout = max(30, int(timeout))
    except Exception:
        timeout = 240

    if provider == "local":
        return None, "", "local"

    # 显式 OpenAI 兼容
    if provider in ("openai", "openai-compat", "http", "ollama"):
        aicfg2 = dict(aicfg)
        if provider == "ollama" and not aicfg2.get("preset"):
            aicfg2["preset"] = "ollama"
        base_url, model, api_key, preset = _resolve_http_settings(aicfg2, workdir, override_base, override_model)
        if not base_url:
            base_url = (preset or {}).get("base_url") or "https://api.openai.com/v1"
        is_local_http = ("127.0.0.1" in base_url or "localhost" in base_url)
        if not model:
            return None, ("已选 %s 模式，但还没有指定模型名。请在 config.json 的 ai.model 里填写模型 ID"
                          "（火山方舟也可填推理接入点 ep-...），或用 --model 指定。" % provider), ""
        if not api_key and not is_local_http:
            key_hint = (preset or {}).get("key_env") or aicfg.get("api_key_env") or "AI_API_KEY"
            return None, ("没有找到该接口的 API Key。任选一种方式提供后重试：\n"
                          "  1. 在项目目录 .env 文件追加一行：%s=你的Key\n"
                          "  2. 或临时设环境变量后运行：export %s=你的Key\n"
                          "也可以先运行 insight --local 体验免费离线洞察。" % (key_hint, key_hint)), ""
        label = ((preset or {}).get("label") or "OpenAI 兼容接口") + " · " + model
        client = OpenAICompatClient(base_url, model, api_key, timeout=timeout,
                                    temperature=aicfg.get("temperature", 0.3), label=label)
        return client, "", "openai"

    # 显式 Codex CLI
    if provider in ("codex", "codex-cli"):
        bin_path = _find_bin("codex", ("/usr/local/bin/codex", "~/.local/bin/codex"))
        if not bin_path:
            return None, "未在 PATH 中找到 codex 命令（请先安装 Codex CLI 并执行 codex login）。", ""
        ok, msg = _codex_login_status(bin_path)
        if not ok:
            return None, ("本机 Codex CLI 尚未登录（%s）。请先在终端运行 codex login 完成 ChatGPT 登录；\n"
                          "也可以配置 API Key（见 README 的 AI 配置小节）或用 insight --local。" % msg), ""
        client = CodexCliClient(bin_path, model=override_model or aicfg.get("model") or "", timeout=timeout)
        return client, "", "codex-cli"

    # 显式 Claude CLI
    if provider in ("claude", "claude-cli"):
        bin_path = _find_bin("claude", ("~/.local/bin/claude", "/usr/local/bin/claude"))
        if not bin_path:
            return None, "未在 PATH 中找到 claude 命令（Claude Code CLI）。", ""
        client = ClaudeCliClient(bin_path, model=override_model or aicfg.get("model") or "", timeout=timeout)
        return client, "", "claude-cli"

    # 显式 CodeBuddy CLI
    if provider in ("codebuddy", "codebuddy-cli", "cbc"):
        bin_path = _find_codebuddy_bin()
        if not bin_path:
            return None, ("未找到 CodeBuddy CLI（codebuddy / cbc 命令）。\n"
                          "可先用 npm 安装：npm install -g @tencent-ai/codebuddy-code，并在终端运行一次 codebuddy 完成登录后重试。"), ""
        client = CodeBuddyCliClient(bin_path, model=override_model or aicfg.get("model") or "", timeout=timeout)
        return client, "", "codebuddy-cli"

    # auto：1) 显式 base_url/preset + key；2) 环境/.env 里已有的常见 Key；3) Codex CLI 已登录；4) Ollama
    if aicfg.get("base_url") or aicfg.get("preset"):
        base_url, model, api_key, preset = _resolve_http_settings(aicfg, workdir, override_base, override_model)
        is_local_http = ("127.0.0.1" in base_url or "localhost" in base_url)
        if base_url and (api_key or is_local_http) and (model or is_local_http):
            if not model and is_local_http:
                ms = _ollama_models(base_url)
                model = ms[0] if ms else ""
            if model:
                label = ((preset or {}).get("label") or "OpenAI 兼容接口") + " · " + model
                client = OpenAICompatClient(base_url, model, api_key, timeout=timeout,
                                            temperature=aicfg.get("temperature", 0.3), label=label)
                return client, "", "openai"

    # 环境/.env 中现成的常见 API Key（无 ark key 时仅在 model 已配置时尝试 ark）
    for preset_name in ("deepseek", "openai", "qwen"):
        p = HTTP_PRESETS[preset_name]
        key = _cred_lookup(workdir, p["key_env"])
        if key:
            model = override_model or aicfg.get("model") or p["model"]
            client = OpenAICompatClient(p["base_url"], model, key, timeout=timeout,
                                        temperature=aicfg.get("temperature", 0.3),
                                        label=p["label"] + " · " + model)
            return client, "", "openai"
    ark_key = _cred_lookup(workdir, "ARK_API_KEY")
    if ark_key and (override_model or aicfg.get("model")):
        model = override_model or aicfg.get("model")
        p = HTTP_PRESETS["doubao"]
        client = OpenAICompatClient(p["base_url"], model, ark_key, timeout=timeout,
                                    temperature=aicfg.get("temperature", 0.3),
                                    label=p["label"] + " · " + model)
        return client, "", "openai"

    codex_bin = _find_bin("codex", ("/usr/local/bin/codex", "~/.local/bin/codex"))
    if codex_bin:
        ok, _ = _codex_login_status(codex_bin)
        if ok:
            model = override_model or aicfg.get("model") or ""
            return CodexCliClient(codex_bin, model=model, timeout=timeout), "", "codex-cli"

    cb_bin = _find_codebuddy_bin()
    if cb_bin:
        model = override_model or aicfg.get("model") or ""
        return CodeBuddyCliClient(cb_bin, model=model, timeout=timeout), "", "codebuddy-cli"

    ollama_ms = _ollama_models()
    if ollama_ms:
        model = override_model or aicfg.get("model") or ollama_ms[0]
        client = OpenAICompatClient("http://127.0.0.1:11434/v1", model, "", timeout=timeout,
                                    temperature=aicfg.get("temperature", 0.3),
                                    label="Ollama（本机）· " + model)
        return client, "", "openai"

    return None, (
        "当前没有自动找到可用的 AI 模型通道。你有四种任选方式：\n"
        "  1. 本机 Codex CLI（推荐零额外 Key）：终端运行 codex login 登录 ChatGPT 后重跑；\n"
        "  2. 本机 CodeBuddy CLI：在 config.json 把 ai.provider 设为 codebuddy-cli（或运行 insight config --ai-provider codebuddy-cli）；\n"
        "  3. DeepSeek / OpenAI / 通义千问 API：在项目目录 .env 写 DEEPSEEK_API_KEY=... 或 OPENAI_API_KEY=...；\n"
        "  4. 豆包火山方舟：.env 写 ARK_API_KEY=...，并在 config.json 的 ai.model 填模型或接入点 ID；\n"
        "  5. 不想接模型时：直接运行 insight --local 生成离线本地规则版洞察（免费秒出）。"
    ), ""


# ==========================================================================
# 统计与本地规则聚类（所有数字由 Python 精确计算）
# ==========================================================================

def _compute_stats(ym, items, ops, kind="month"):
    plat_cnt = Counter(r.get("_plat") for r in items)
    kind_cnt = Counter(ops["kind_of"](r) for r in items)
    day_set = set()
    author_cnt = Counter()
    daypart = Counter()
    by_day = Counter()
    domain_cnt = Counter()
    for r in items:
        ts = int(r.get("at") or 0)
        dt = datetime.fromtimestamp(ts)
        day_set.add(dt.date().isoformat())
        by_day[dt.strftime("%Y-%m-%d")] += 1
        h = dt.hour
        slot = "凌晨 0–6 点" if h < 6 else ("上午 6–12 点" if h < 12 else ("下午 12–18 点" if h < 18 else "晚上 18–24 点"))
        daypart[slot] += 1
        au = _clean_text(r.get("au"))
        if au:
            author_cnt[au] += 1
        host = _short_url_host(ops["url_of"](r, r.get("_plat")))
        if host:
            domain_cnt[host] += 1
    plat_dict = {}
    for pkey in ops["platform_order"]:
        if plat_cnt.get(pkey):
            plat_dict[ops["platform_short"].get(pkey, pkey)] = plat_cnt[pkey]
    for pkey in sorted(k for k in plat_cnt if k not in ops["platform_order"]):
        plat_dict[ops["platform_short"].get(pkey, pkey)] = plat_cnt[pkey]

    days_sorted = sorted(by_day.items())
    first_dt = datetime.fromtimestamp(min(int(r["at"]) for r in items)) if items else None
    last_dt = datetime.fromtimestamp(max(int(r["at"]) for r in items)) if items else None
    return {
        "ym": ym,
        "period_kind": kind,
        "period_label": period_label(kind, ym),
        "total": len(items),
        "platforms": plat_dict,
        "types": {k: v for k, v in kind_cnt.items() if v},
        "active_days": len(day_set),
        "span": [first_dt.strftime("%Y-%m-%d") if first_dt else "", last_dt.strftime("%Y-%m-%d") if last_dt else ""],
        "top_authors": author_cnt.most_common(10),
        "author_total": len(author_cnt),
        "daypart": {k: daypart[k] for k in ("上午 6–12 点", "下午 12–18 点", "晚上 18–24 点", "凌晨 0–6 点") if daypart.get(k)},
        "busiest_days": sorted(by_day.items(), key=lambda kv: (-kv[1], kv[0]))[:3],
        "daily_counts": days_sorted,
        "top_domains": domain_cnt.most_common(8),
    }


def _prev_keyword_baseline(prev_items, ops, top_n=25):
    """没有上月 AI 缓存时，用上月真实标题/摘要抽取高频词作为趋势对比基线。"""
    df = Counter()
    for r in prev_items:
        for term in set(_tokenize(_kw_text((r.get("t") or "") + " " + (r.get("ab") or "")[:80]))):
            df[term] += 1
    return [t for t, n in df.most_common(top_n) if n >= 2]


def _source_noun(plats):
    s = set(plats or []) - {"toutiao", "zhihu", "xiaohongshu", "bilibili"}
    if not s:
        return "收藏"
    if s == {"notea"}:
        return "收藏与笔记"
    return "多源记录"


def _source_kind_title(plats):
    return {"收藏": "收藏洞察", "收藏与笔记": "收藏与笔记洞察", "多源记录": "多源综合洞察"}[_source_noun(plats)]


def _format_item_lines(entries):
    lines = []
    for e in entries:
        lim = 600 if e["kind"] == "对话" else (260 if e["kind"] in ("笔记", "任务") else 140)
        ab = e["ab"][:lim] + ("…" if len(e["ab"]) > lim else "")
        title = e["title"][:100] + ("…" if len(e["title"]) > 100 else "")
        line = "[%d] %s｜%s｜%s｜%s｜%s" % (e["idx"], e["plat_label"], e["kind"], e["date"], e["author"][:18], title)
        if ab and ab != title:
            line += "｜" + ab
        lines.append(line)
    return "\n".join(lines)


def _select_entries(all_entries, max_items):
    """max_items 限制时优先保留有摘要、信息密度高且时间新的条目；返回按 idx 排好的子集。"""
    n = len(all_entries)
    if not max_items or max_items <= 0 or n <= max_items:
        return list(all_entries), False
    scored = sorted(all_entries, key=lambda e: (-min(len(e["ab"]), 500 if e["kind"] == "对话" else 160), -e["at"]))[:max_items]
    return sorted(scored, key=lambda e: e["idx"]), True


def _clean_indices(vals, valid_set):
    out, seen = [], set()
    if not isinstance(vals, list):
        return out
    for v in vals:
        try:
            i = int(v)
        except Exception:
            continue
        if i in valid_set and i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _norm_result_shape(raw, valid_set):
    """清洗模型返回的最终洞察 JSON 结构，过滤非法编号并补齐默认字段。"""
    res = {
        "headline": _clean_text(raw.get("headline") or "")[:140],
        "overview": _clean_text(raw.get("overview") or "")[:1200],
        "profile_tags": [_clean_text(t)[:20].lstrip("#") for t in (raw.get("profile_tags") or []) if _clean_text(t)][:8],
        "themes": [],
        "trend": {"new": [], "growing": [], "continuing": [], "cooling": []},
        "cross_platform": [],
        "deep_picks": [],
        "actions": [],
    }
    if not isinstance(raw.get("themes"), list):
        raw["themes"] = []
    for t in raw["themes"]:
        if not isinstance(t, dict):
            continue
        inds = _clean_indices(t.get("indices"), valid_set)
        tops = [i for i in _clean_indices(t.get("top_indices"), valid_set) if i in set(inds)] or inds[:5]
        name = _clean_text(t.get("name") or "")[:30]
        if not name:
            continue
        res["themes"].append({
            "name": name,
            "summary": _clean_text(t.get("summary") or "")[:400],
            "interest_signal": _clean_text(t.get("interest_signal") or "")[:400],
            "indices": inds,
            "top_indices": tops[:6],
        })
    res["themes"] = res["themes"][:MAX_THEMES]

    tr = raw.get("trend") if isinstance(raw.get("trend"), dict) else {}
    for k_src, k_dst in (("new", "new"), ("growing", "growing"), ("continuing", "continuing"), ("cooling", "cooling")):
        vals = tr.get(k_src)
        if isinstance(vals, list):
            res["trend"][k_dst] = [_clean_text(x)[:200] for x in vals if _clean_text(x)][:4]

    if isinstance(raw.get("cross_platform"), list):
        res["cross_platform"] = [_clean_text(x)[:240] for x in raw["cross_platform"] if _clean_text(x)][:6]

    if isinstance(raw.get("deep_picks"), list):
        seen_p = set()
        for p in raw["deep_picks"]:
            if not isinstance(p, dict):
                continue
            ids = _clean_indices([p.get("index")], valid_set)
            if not ids or ids[0] in seen_p:
                continue
            seen_p.add(ids[0])
            res["deep_picks"].append({
                "index": ids[0],
                "reason": _clean_text(p.get("reason") or "")[:300],
                "insight": _clean_text(p.get("insight") or "")[:400],
            })
    res["deep_picks"] = res["deep_picks"][:10]

    if isinstance(raw.get("actions"), list):
        for a in raw["actions"]:
            if not isinstance(a, dict):
                continue
            title = _clean_text(a.get("title") or "")[:100]
            if not title:
                continue
            res["actions"].append({
                "title": title,
                "detail": _clean_text(a.get("detail") or "")[:300],
                "related_indices": _clean_indices(a.get("related_indices"), valid_set)[:4],
            })
    res["actions"] = res["actions"][:8]
    return res


SYSTEM_PROMPT = (
    "你是「个人认知与行动研究分析师」。你的任务是从一个人同一时间段内的四类记录里提炼有洞察力的总结与兴趣分析："
    "① 外部收藏（头条/知乎/小红书/B站等平台收藏，外部信息输入）；"
    "② 本人笔记（来源「小记」、类型「笔记」、作者「我」，本人写下的思考与备忘）；"
    "③ 滴答任务（来源「滴答」、类型「任务」，包含「状态：已完成 / 待办」与清单名，代表计划与执行落地，不要当成外部阅读材料）；"
    "④ AI 对话记录（来源「豆包」「WorkBuddy」、类型「对话」，是号主与 AI 助手的问答探讨，摘要里区分「提问：」（号主本人的提问）与「AI回答：」（助手的回复要点）——重点分析号主的提问意图与思考方向，AI 的回答只是背景上下文）。\n"
    "来源区分与联动原则：特别留意「外部收藏输入 → 与 AI 对话探讨 → 自己写下笔记 → 列入滴答任务或完成」这一认知到行动的转化链路，"
    "分析号主在关注什么、哪些问题在反复追问、兴趣如何迁移、哪些收藏或探讨真正转化成了思考沉淀与具体行动。\n"
    "工作原则：\n"
    "1. 只根据给定收藏的标题、摘要、平台、作者与给定统计数字进行分析，绝不编造链接、作者或外部事实。\n"
    "2. 所有引用具体收藏的地方，只能使用方括号条目行首的整数编号（如 indices、top_indices、index、related_indices 里的数字）。"
    "调用方会用编号自动回填真实标题与链接，你不要在文本里编造链接。\n"
    "3. 不要停留在复述标题：要合并同义主题，识别「看似分散但本质相同」的关注点，区分随手一存与持续深挖；"
    "留意技术/职业、投资理财、家庭生活/教育、健康、工具效率、兴趣消费等不同生活面向之间的关联。\n"
    "4. 分析文字要具体、自然、有信息密度，避免空话套话（如『体现了对生活的热爱』这类没有信息量的句子）。"
    "时间尺度要匹配报告粒度：日度报告写当日快照与即时关注点，不要夸大成月度趋势；年度报告关注长期主线与阶段演变。\n"
    "5. 只输出一个合法的 JSON 对象：UTF-8 编码、双引号、无尾逗号，不要用 Markdown 代码围栏包裹，不要输出 JSON 以外的任何文字。"
)


def _shape_hint(kind):
    return {
        "day": ("1-4 个（按当日真实主题数量，宁缺毋滥，单一主题只有 2-3 条也很正常，不要硬拆主题凑数）",
                "2-5 条（当日条目少则相应减少）", "2-4 条"),
        "week": ("3-6 个", "4-8 条", "3-5 条"),
        "month": ("5-%d 个互斥性尽量好的主题" % MAX_THEMES, "6-10 条高价值非同质内容", "4-6 条"),
        "year": ("6-%d 个（按全年长期主线归并，不必纠结短期热点碎项）" % MAX_THEMES, "8-10 条", "4-6 条"),
    }[kind]


def _trend_section_text(kind, prev_ctx):
    if kind == "day":
        tip = "与昨日（或上一有数据日）对比：昨天关注而今天新冒出、或今天明显密集的主题"
    elif kind == "week":
        tip = "与上周（或上一有数据周）对比：本周新出现、升温、持续、降温的方向"
    elif kind == "month":
        tip = "与上月（或上一有数据月）对比：本月新出现、升温、持续、降温的方向"
    else:
        tip = "与去年（或上一有数据年）对比：本年度新出现、升温、持续、降温的长期方向"
    fallback = "（无更早同期数据可供对比，trend 里主要写本期内部的兴趣脉络，不强行对比）"
    return tip, (prev_ctx or fallback)


def _single_prompt(kind, pk, stats, entries, prev_ctx, sampled_note):
    kind_cn = PERIOD_KIND_CN[kind]
    cur_w, prev_w = PERIOD_CUR_WORD[kind], PERIOD_PREV_WORD[kind]
    t_tip, prev_text = _trend_section_text(kind, prev_ctx)
    th_hint, dp_hint, act_hint = _shape_hint(kind)
    valid_parts = [
        "请对以下收藏数据生成【%s AI 总结与兴趣洞察】最终报告所需的 JSON。" % kind_cn,
        "分析周期：%s（内部标识 %s，粒度：%s）" % (period_full_label(kind, pk), pk, kind_cn),
        "",
        "## 本地精确统计（这些数字已经算好，直接引用，不要自己重新数）",
        json.dumps(stats, ensure_ascii=False),
        "",
        "## 兴趣环比背景（用于趋势对比，若为空则说明这是首期基线）",
        prev_text,
        "",
        "## 收藏明细（每行格式：[编号] 平台｜类型｜%s｜作者｜标题｜摘要）" % ("收藏时刻" if kind == "day" else "收藏日期"),
        sampled_note or ("共 %d 条，全部纳入精读：" % len(entries)),
        _format_item_lines(entries),
        "",
        "## 输出 JSON 结构（严格使用这些键名）",
        "{",
        '  "headline": "一句话概括%s收藏核心关注点（35-70字，要有观点）",' % cur_w,
        '  "overview": "%s兴趣全景总结（200-350字，2-4句：核心主线、精力投向%s）",' % (cur_w, ("和昨日相比的特点" if kind == "day" else "和以往相比的特点")),
        '  "profile_tags": ["5-8个简短兴趣画像标签（2-6字，如 AI工程化、量化交易；条目少时可给 3-5 个）"],',
        '  "themes": [',
        "    {",
        '      "name": "主题名（4-10字，具体如「AI Agent 工程落地」而非「学习成长」）",',
        '      "summary": "这个主题下收藏了哪些具体内容、在解决什么问题（60-120字）",',
        '      "interest_signal": "背后动机/兴趣信号解读：是一次性工具需求还是持续投入信号（50-100字）",',
        '      "indices": [属于该主题的条目编号整数数组（尽量完整覆盖相关条目，只用行首真实编号）],',
        '      "top_indices": [该主题最值得回看的 3-6 个条目编号]',
        "    }",
        "  ],",
        '  "trend": {',
        '    "new": ["%s新出现的兴趣点及依据（1-4条，无则空数组）"],' % cur_w,
        '    "growing": ["相比%s明显升温的方向（结合高频词或主题对比写）"],' % prev_w,
        '    "continuing": ["持续关注的长期主线"],',
        '    "cooling": ["%s减少或不再集中的方向（没有就写空数组）"]' % cur_w,
        "  },",
        '  "cross_platform": ["跨来源交叉观察（如某主题同时出现在多个外部平台，或「收藏资料 + AI对话探讨 + 小记思考 + 滴答任务」围绕同一主题形成链路，2-5条；单一来源少时可少写）"],',
        '  "deep_picks": [',
        '    {"index": 某条目编号, "reason": "为什么值得花时间重读（30-60字）", "insight": "这条内容可能带来的核心启发或可用点（40-80字）"}',
        "  ],",
        '  "actions": [',
        '    {"title": "一条具体可落地的行动建议（动词开头，如「花1小时整理…」「挑选…做一次…」）", "detail": "怎么做、预期产出什么（40-80字）", "related_indices": [关联条目编号1-4个]}',
        "  ]",
        "}",
        "提示：环比维度重点是%s。themes 给出 %s；deep_picks 挑 %s；actions 给出 %s。" % (t_tip, th_hint, dp_hint, act_hint),
    ]
    return "\n".join(valid_parts)


def _map_prompt(kind, pk, batch_entries, batch_no, total_batches):
    kind_cn = PERIOD_KIND_CN[kind]
    lines = [
        "这是 %s（%s）%s收藏的第 %d/%d 批明细（本批共 %d 条），请先对本批做归纳。"
        "后续会有汇总模型合并各批结果，所以你只需输出本批局部结论 JSON。" % (
            period_label(kind, pk), period_full_label(kind, pk), kind_cn, batch_no, total_batches, len(batch_entries)),
        "",
        "## 本批收藏明细（[编号] 平台｜类型｜日期｜作者｜标题｜摘要）",
        _format_item_lines(batch_entries),
        "",
        "## 输出 JSON 结构",
        "{",
        '  "partial_themes": [',
        '    {"name": "具体主题名（4-10字）", "summary": "本批内该主题在关注什么（30-70字）", "indices": [属于该主题的条目编号数组]}',
        "  ],",
        '  "highlights": [{"index": 值得重读的条目编号, "reason": "一句话理由（20-45字）"}],',
        '  "signals": ["本批观察到的兴趣信号短句（2-4条）"]',
        "}",
        "要求：partial_themes 给出 3-7 个，indices 只使用本批真实存在的编号；highlights 挑 4-8 条；只输出 JSON。",
    ]
    return "\n".join(lines)


def _reduce_prompt(kind, pk, stats, batch_summaries, prev_ctx):
    kind_cn = PERIOD_KIND_CN[kind]
    cur_w = PERIOD_CUR_WORD[kind]
    th_hint, dp_hint, act_hint = _shape_hint(kind)
    # 汇总各批候选主题（附合并后的 indices 与真实抽样标题，供最终模型引用编号）
    cand_lines = []
    hl_pool = []
    hl_seen = set()
    notes_all = []
    for b in batch_summaries:
        notes_all.extend(b.get("signals") or [])
        for h in (b.get("highlights") or []):
            idx = h.get("index")
            if isinstance(idx, int) and idx not in hl_seen and h.get("title"):
                hl_seen.add(idx)
                hl_pool.append("[%d] %s｜%s" % (idx, h["title"][:80], h.get("reason", "")[:50]))
        for t in b.get("partial_themes") or []:
            inds = t.get("indices") or []
            samples = t.get("sample_titles") or []
            cand_lines.append("- 主题「%s」：%s（约 %d 条）；成员编号：%s；代表标题抽样：%s" % (
                t.get("name"), t.get("summary", ""), len(inds),
                json.dumps(inds[:200], ensure_ascii=False),
                " / ".join(s[:50] for s in samples[:6])))

    cand_lines = cand_lines[:90]
    parts = [
        "各批局部归纳已完成。请把下面所有批次的候选主题合并、去重、提炼为一份高质量的【%s AI 总结与兴趣洞察】最终 JSON。" % kind_cn,
        "分析周期：%s（%s）" % (period_full_label(kind, pk), pk),
        "",
        "## 本地精确统计（数字直接引用，不要重新估算）",
        json.dumps(stats, ensure_ascii=False),
        "",
        "## 兴趣环比背景",
        prev_ctx or "（无更早同期基线）",
        "",
        "## 各批汇总信号（参考）",
        "；".join(notes_all[:20]) or "（无）",
        "",
        "## 各批候选主题池（每个主题附了成员编号与抽样标题；合并主题时把相关成员编号合并进新主题的 indices）",
        "\n".join(cand_lines) or "（候选主题池为空）",
        "",
        "## 精选重读候选池（index 只能从下面这些真实编号里选，也可从上面主题代表标题对应的高价值项里挑）",
        "\n".join(hl_pool[:90]) or "（无候选池，deep_picks 可从主题编号中挑选）",
        "",
        "## 输出 JSON 结构（严格使用这些键名）",
        "{",
        '  "headline": "一句话概括%s收藏核心关注点（35-70字，要有观点）",' % cur_w,
        '  "overview": "%s兴趣全景总结（200-350字，2-4句：核心主线、精力投向、环比特点）",' % cur_w,
        '  "profile_tags": ["5-8个简短兴趣画像标签（2-6字）"],',
        '  "themes": [',
        "    {",
        '      "name": "合并后的具体主题名（4-10字）",',
        '      "summary": "这个主题下收藏了哪些具体内容（60-120字）",',
        '      "interest_signal": "兴趣动机解读（50-100字）",',
        '      "indices": [合并该主题下所有相关的成员编号整数数组，尽量完整覆盖相关编号],',
        '      "top_indices": [其中最值得回看的 3-6 个编号]',
        "    }",
        "  ],",
        '  "trend": {"new": ["..."], "growing": ["..."], "continuing": ["..."], "cooling": ["..."]},',
        '  "cross_platform": ["跨来源交叉观察（外部平台间交叉，以及收藏/AI对话/小记/滴答任务之间的联动呼应）2-5 条"],',
        '  "deep_picks": [{"index": 真实编号, "reason": "值得重读的理由（30-60字）", "insight": "核心启发（40-80字）"}],',
        '  "actions": [{"title": "具体可落地的行动建议", "detail": "怎么做、产出什么（40-80字）", "related_indices": [1-4个编号]}]',
        "}",
        "要求：themes 控制在 %s；deep_picks 挑 %s 且编号互不重复；actions %s；trend 各子键数组 0-4 条；只输出 JSON。" % (th_hint, dp_hint, act_hint),
    ]
    return "\n".join(parts)


# ---------------- 离线本地规则版 ----------------

_STOP_CHARS = set("的了是在和与我就你他她这那有没个为人为不对很都也还又而及或要等之其于把被让从到去来上下中大小多")
_STOP_WORDS = {
    "什么", "怎么", "为什么", "如何", "一个", "我们", "你们", "可以", "这个", "那个", "这些", "那些",
    "自己", "没有", "还是", "就是", "视频", "文章", "收藏", "分享", "真的", "知道", "时候", "东西",
    "问题", "内容", "比较", "非常", "如果", "因为", "所以", "但是", "然后", "现在", "已经", "可能",
    "提问", "回答", "当日", "状态", "清单",
}


_KW_META_RE = re.compile(r"状态：[^｜|\n]{1,24}(?:｜|$)|我的提问：|AI回答要点：|提问：|AI回答：|项目：[^｜|\n]{0,40}")


def _kw_text(text):
    return _KW_META_RE.sub(" ", str(text or ""))


def _tokenize(text):
    text = str(text or "")
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9+#._-]{1,24}", text):
        wl = w.lower().strip(".-_")
        if len(wl) >= 2 and wl not in ("the", "and", "for", "with", "that", "this", "you", "are", "from", "https", "com"):
            out.append(wl.upper() if wl in ("ai", "llm", "rag", "api", "sdk", "mcp", "etf", "pe", "pb", "ipo") else wl)
    for run in re.findall(r"[一-龥]{2,}", text):
        n = len(run)
        # 2-gram 和 4-gram 兼顾精确词与短语
        for k in (2, 3):
            if n >= k:
                for i in range(n - k + 1):
                    g = run[i:i + k]
                    if g[0] in _STOP_CHARS or g[-1] in _STOP_CHARS:
                        continue
                    if g in _STOP_WORDS:
                        continue
                    out.append(g)
    return out


def _build_local_result(ym, all_entries, items, prev_items, ops, kind="month"):
    """完全离线、确定性的规则洞察（用于 --local 或无模型环境兜底）。"""
    kind_cn = PERIOD_KIND_CN[kind]
    cur_w, prev_w = PERIOD_CUR_WORD[kind], PERIOD_PREV_WORD[kind]
    unit_n = PERIOD_UNIT_NOUN[kind]
    stats = _compute_stats(ym, items, ops, kind)
    # 词频 -> 精选种子词聚类（按文档频率）
    df = Counter()
    item_terms = {}
    for e in all_entries:
        terms = set(_tokenize(_kw_text(e["title"] + " " + e["ab"][:100])))
        item_terms[e["idx"]] = terms
        for t in terms:
            df[t] += 1

    total = max(1, len(all_entries))
    min_df = 1 if total < 20 else max(4, int(total * 0.012))
    max_df = max(min_df + 2, int(total * 0.45))
    # 过滤纯子串包含的冗余词（若长词 df 接近短词则保留长词）
    cand = [(t, c) for t, c in df.most_common(400) if min_df <= c <= max_df]
    cand.sort(key=lambda kv: (-kv[1], -len(kv[0])))
    seeds = []
    for t, c in cand:
        redundant = False
        for st, sc in seeds:
            if t in st or st in t:
                if min(c, sc) / max(c, sc) > 0.72:
                    redundant = True
                    break
        if not redundant:
            seeds.append((t, c))
        if len(seeds) >= 40:
            break

    assigned = set()
    themes = []
    for seed, _ in seeds:
        members = [e for e in all_entries if seed in item_terms[e["idx"]]]
        min_members = 2 if total < 20 else max(4, int(total * 0.015))
        if len(members) < min_members:
            continue
        member_idx = [e["idx"] for e in members]
        overlap = sum(1 for i in member_idx if i in assigned)
        if member_idx and overlap / len(member_idx) > 0.65:
            continue
        assigned.update(member_idx)
        # 该主题内的共现高频词与高频作者
        sub_terms = Counter()
        sub_authors = Counter()
        plat_c = Counter()
        for e in members:
            plat_c[e["plat_label"]] += 1
            if e["author"] and e["author"] != "作者未显示":
                sub_authors[e["author"]] += 1
            for t in item_terms[e["idx"]]:
                sub_terms[t] += 1
        co_terms = [t for t, _ in sub_terms.most_common(6) if t != seed][:4]
        top_idx = [e["idx"] for e in sorted(members, key=lambda e: (-len(e["ab"]), -e["at"]))[:5]]
        plat_txt = " · ".join("%s %d" % (k, v) for k, v in plat_c.most_common())
        summary = "围绕「%s」及其关联方向（%s）的收藏共 %d 条，来源分布：%s。" % (
            seed, "、".join(co_terms) if co_terms else "相关实操与经验", len(members), plat_txt)
        signal = "由 %d 位不同作者贡献（最高频：%s）；关键词覆盖占%s收藏的 %.1f%%。" % (
            len(sub_authors), sub_authors.most_common(1)[0][0] if sub_authors else "—",
            cur_w, len(member_idx) * 100.0 / total)
        themes.append({
            "name": seed,
            "summary": summary,
            "interest_signal": signal,
            "indices": member_idx,
            "top_indices": top_idx,
            "_count_sort": len(member_idx),
        })
        if len(themes) >= MAX_THEMES:
            break
    themes.sort(key=lambda t: -t["_count_sort"])
    for t in themes:
        t.pop("_count_sort", None)

    # 环比：与上月关键词频次对比
    trend = {"new": [], "growing": [], "continuing": [], "cooling": []}
    if prev_items:
        prev_df = Counter()
        for r in prev_items:
            for t in set(_tokenize((r.get("t") or "") + " " + (r.get("ab") or "")[:100])):
                prev_df[t] += 1
        prev_total = max(1, len(prev_items))
        cur_df = Counter()
        for e in all_entries:
            for t in item_terms[e["idx"]]:
                cur_df[t] += 1
        cur_share = {t: c / total for t, c in cur_df.items() if c >= min_df}
        prev_share = {t: c / prev_total for t, c in prev_df.items() if c >= (1 if prev_total < 20 else 4)}
        scored_g = []
        for t, cs in cur_share.items():
            ps = prev_share.get(t, 0.0)
            scored_g.append(((cs - ps) * 100, t, int(round(cs * total)), int(round(ps * prev_total))))
        scored_g.sort(reverse=True)
        min_new_n = 2 if total < 20 else 5
        for diff, t, cn, pn in scored_g:
            if diff <= 0.3:
                break
            if pn == 0 and cn < min_new_n:
                continue
            if pn == 0 and cn >= min_new_n and len(trend["new"]) < 4:
                trend["new"].append("「%s」在%s几乎未集中出现（约 0–1 条），%s相关收藏约 %d 条。" % (t, prev_w, cur_w, cn))
            elif pn > 0 and len(trend["growing"]) < 4:
                trend["growing"].append("「%s」相关占比由%s约 %.1f%% 升至%s约 %.1f%%。" % (t, prev_w, ps * 100, cur_w, cs * 100))
        both = [(t, cn) for t, cn in cur_df.most_common(30) if prev_share.get(t, 0) >= 0.01]
        for t, cn in both[:4]:
            trend["continuing"].append("「%s」在%s与%s都保持较高出现频率（%s约 %d 条）。" % (t, prev_w, cur_w, cur_w, cn))
        drops = []
        for t, ps in prev_share.items():
            cs = cur_share.get(t, 0.0)
            if ps - cs >= (0.15 if prev_total < 20 else 0.012):
                drops.append((ps - cs, t, int(round(ps * prev_total)), int(round(cs * total))))
        drops.sort(reverse=True)
        for _, t, pn, cn in drops[:3]:
            trend["cooling"].append("「%s」相关收藏由%s约 %d 条降至%s约 %d 条。" % (t, prev_w, pn, cur_w, cn))

    # 跨平台信号：多平台分布宽的主题 + 近似标题跨平台重复收藏
    cross = []
    by_idx = {e["idx"]: e for e in all_entries}
    for t in themes[:6]:
        pcs = Counter(by_idx[i]["plat_label"] for i in t["indices"] if i in by_idx)
        if len(pcs) >= 3:
            cross.append("「%s」在 %d 个平台同时出现（%s），属于跨渠道交叉验证的强兴趣信号。" % (
                t["name"], len(pcs), "、".join("%s %d" % (k, v) for k, v in pcs.most_common())))

    title_groups = defaultdict(list)
    for e in all_entries:
        norm = re.sub(r"[\W_]+", "", e["title"])[:28]
        if len(norm) >= 8:
            title_groups[norm].append(e)
    dup_cnt = 0
    for _, es in title_groups.items():
        plats = {e["plat_label"] for e in es}
        if len(plats) >= 2 and dup_cnt < 3:
            cross.append("同一主题内容在不同平台被多次收藏（%s），典型如《%s》。" % ("、".join(sorted(plats)), es[0]["title"][:45]))
            dup_cnt += 1

    # 本地精选：摘要详实且非重复的条目优先
    scored_entries = sorted(all_entries, key=lambda e: (-min(len(e["ab"]), 220), -e["at"]))
    deep_picks, seen_norm = [], set()
    for e in scored_entries:
        key = e["title"][:18]
        if key in seen_norm or not e["ab"]:
            continue
        seen_norm.add(key)
        deep_picks.append({
            "index": e["idx"],
            "reason": "摘要信息较完整（涉及 %s），在本地规则筛选中信息密度靠前。" % e["plat_label"],
            "insight": e["ab"][:140] + ("…" if len(e["ab"]) > 140 else ""),
        })
        if len(deep_picks) >= 8:
            break

    top_tags = [t["name"] for t in themes[:6]]
    top_names = "、".join("「%s」" % t["name"] for t in themes[:3]) or "（主题分散）"
    src_noun = _source_noun({r.get("_plat") for r in items})
    result = {
        "headline": "本地统计主线集中在 %s；共收录 %d 条%s，覆盖 %d 个自然日。" % (top_names, stats["total"], src_noun, stats["active_days"]),
        "overview": ("%s共收录 %d 条%s（%s），其中内容类型以 %s 为主。关键词聚类归纳出 %d 个主要主题：%s。"
                     "本报告为离线本地规则版（%s），主题名称与解读基于词频与统计模板生成，未调用大模型；"
                     "如需主题命名与动机层面的语义洞察，可配置模型通道后运行不带 --local 的正式洞察。" % (
                         cur_w, stats["total"], src_noun, "，".join("%s %d 条" % (k, v) for k, v in stats["platforms"].items()),
                         max(stats["types"].items(), key=lambda kv: kv[1])[0] if stats["types"] else "图文",
                         len(themes), top_names, kind_cn)),
        "profile_tags": top_tags,
        "themes": themes,
        "trend": trend,
        "cross_platform": cross or ["%s各主题主要集中于单一来源渠道，未检出明显的多平台交叉收藏信号。" % cur_w],
        "deep_picks": deep_picks,
        "actions": [
            {"title": "挑出「%s」主题里的 %d 条精读" % (t["name"], min(3, len(t["indices"]))),
             "detail": "该主题%s收藏了 %d 条，优先看下方列出的代表条目，提炼一页可复用笔记。" % (cur_w, len(t["indices"])),
             "related_indices": t["top_indices"][:3]}
            for t in themes[:4]
        ],
    }
    return result


# ==========================================================================
# AI 分析主流程（带缓存与 map-reduce）
# ==========================================================================

def _load_cached_result(out_dir, ym, kind="month"):
    fp = os.path.join(out_dir, "cache", "%s.json" % ym)
    if not os.path.exists(fp):
        return None
    try:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
        if (isinstance(data, dict) and data.get("ym") == ym and isinstance(data.get("result"), dict)
                and data.get("period_kind", "month") == kind):
            return data
    except Exception:
        pass
    return None


def _save_cached_result(out_dir, data):
    cdir = os.path.join(out_dir, "cache")
    os.makedirs(cdir, exist_ok=True)
    tmp = os.path.join(cdir, ".tmp-%s-%d.json" % (data["ym"], os.getpid()))
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, os.path.join(cdir, "%s.json" % data["ym"]))


def _find_prev_context(out_dir, kind, pk, prev_cal_pk, prev_items, ops):
    """优先找同粒度下早于 pk 且已有 AI 洞察缓存的周期（优先紧邻上一周期），再叠加紧邻上一周期真实关键词基线。"""
    kind_cn = PERIOD_KIND_CN[kind]
    prev_w = PERIOD_PREV_WORD[kind]
    cdir = os.path.join(out_dir, "cache")
    best_cached = None
    if os.path.isdir(cdir):
        for fn in os.listdir(cdir):
            if not fn.endswith(".json"):
                continue
            cand_pk = fn[:-5]
            if not period_key_matches_kind(kind, cand_pk) or cand_pk >= pk:
                continue
            data = _load_cached_result(out_dir, cand_pk, kind)
            if not data or data.get("mode") == "local":
                continue
            if not (data.get("result") or {}).get("themes"):
                continue
            if cand_pk == prev_cal_pk:
                best_cached = data
                break
            if best_cached is None or cand_pk > best_cached["ym"]:
                best_cached = data

    parts = []
    if best_cached:
        py = best_cached["ym"]
        r = best_cached["result"]
        theme_lines = ["- %s（覆盖约 %d 个成员编号）" % (t.get("name"), len(t.get("indices") or []))
                       for t in (r.get("themes") or [])[:8]]
        parts.append("已有一份更早%s周期（%s，%s）的 AI 洞察可供对比（若非紧邻上一周期，请在文字里如实写明实际对比的周期）：\n总览：%s\n主题：\n%s" % (
            kind_cn, period_full_label(kind, py), py, r.get("headline") or "", "\n".join(theme_lines)))

    if prev_items:
        # 优先取紧邻自然上一周期内的记录；若 prev_items 是更早的有数据周期，则直接统计它
        cal_items = [r for r in prev_items if period_key_from_date(kind, datetime.fromtimestamp(int(r["at"])).date()) == prev_cal_pk]
        p_items = cal_items or prev_items
        p0 = prev_cal_pk if cal_items else prev_period_key(kind, pk)
        if not cal_items:
            p0_set = sorted({period_key_from_date(kind, datetime.fromtimestamp(int(r["at"])).date()) for r in p_items})
            p0 = p0_set[-1]
            p_items = [r for r in p_items if period_key_from_date(kind, datetime.fromtimestamp(int(r["at"])).date()) == p0]
        kws = _prev_keyword_baseline(p_items, ops, top_n=20)
        days = len({datetime.fromtimestamp(int(r["at"])).date() for r in p_items})
        label_prev = period_full_label(kind, p0) if kind in ("day", "week") else period_label(kind, p0)
        tag = "紧邻%s（%s）" % (prev_w, label_prev) if cal_items else "最近一个更早有数据的%s周期（%s）" % (kind_cn, label_prev)
        parts.append("%s本地真实数据：共 %d 条收藏、%d 天有收藏；标题/摘要高频词基线为：%s。"
                     % (tag, len(p_items), days, "、".join(kws) or "（样本较少未提取到高频词）"))
    return "\n\n".join(parts) if parts else ""


def _run_ai_analysis(client, kind, ym, all_entries, items, prev_items, prev_cal_pk, ops, out_dir, cfg_aicfg, args):
    """返回 (cleaned_result, meta_dict, error_str)。meta 包含 cache/耗时/批数/覆盖范围等信息。"""
    max_items = int(getattr(args, "max_items", None) or cfg_aicfg.get("max_items") or 1500)
    batch_size = max(60, int(getattr(args, "batch_size", None) or cfg_aicfg.get("batch_size") or 250))
    workers = max(1, min(5, int(getattr(args, "workers", None) or cfg_aicfg.get("workers") or 3)))
    kind_cn = PERIOD_KIND_CN[kind]

    selected, sampled = _select_entries(all_entries, max_items)
    valid_set = {e["idx"] for e in selected}
    by_idx = {e["idx"]: e for e in all_entries}

    fp_src = json.dumps([
        client.cache_model_key, PROMPT_VERSION, kind, ym, len(all_entries), sampled,
        [[e["idx"], e["at"]] for e in all_entries],
    ], ensure_ascii=False)
    fp = hashlib.sha1(fp_src.encode("utf-8")).hexdigest()[:16]

    force = bool(getattr(args, "force", False))
    if not force:
        cached = _load_cached_result(out_dir, ym, kind)
        if cached and cached.get("fp") == fp and cached.get("mode") != "local":
            _log("命中本地 AI 分析缓存（%s 生成，未重复调用模型；加 --force 强制重新生成）" % (cached.get("generated_at") or "")[:16])
            return cached["result"], {
                "from_cache": True, "fp": fp, "model_label": cached.get("model_label") or client.label,
                "total": len(all_entries), "analyzed": cached.get("coverage", {}).get("analyzed", len(selected)),
                "batches": cached.get("coverage", {}).get("batches", 1),
                "failed_batches": cached.get("coverage", {}).get("failed_batches", 0),
                "elapsed": 0.0, "mode": "ai",
            }, ""

    stats = _compute_stats(ym, items, ops, kind)
    prev_ctx = _find_prev_context(out_dir, kind, ym, prev_cal_pk, prev_items, ops)
    sampled_note = ("本地该%s共 %d 条收藏，AI 精读分析其中信息密度最高（优先长摘要与近期）的 %d 条："
                    % (PERIOD_UNIT_NOUN[kind], len(all_entries), len(selected))) if sampled else ""
    t0 = time.time()

    batches = [selected[i:i + batch_size] for i in range(0, len(selected), batch_size)]
    total_batches = len(batches)
    failed_batches = 0
    reduce_used_fallback = False

    if total_batches == 1:
        _log("调用模型：%s（单批 %d 条一次成稿）…" % (client.label, len(selected)))
        prompt = _single_prompt(kind, ym, stats, selected, prev_ctx, sampled_note)
        raw = client.chat_json(SYSTEM_PROMPT, prompt)
        result = _norm_result_shape(raw, valid_set)
        if not result.get("themes"):
            _log("模型返回缺少有效 themes，追加严格约束重试一次…")
            raw2 = client.chat_json(SYSTEM_PROMPT, prompt + "\n\n（重要提醒：上次返回结果缺少非空 themes 数组或顶层键名不对。这次请只返回顶层含 headline、overview、themes、deep_picks 等键的纯 JSON 对象，不要任何说明文字或示例片段。）")
            result2 = _norm_result_shape(raw2, valid_set)
            if result2.get("themes"):
                result = result2
        batches_info = 1
    else:
        _log("调用模型：%s（共 %d 条，分 %d 批并行归纳，并发 %d）…" % (client.label, len(selected), total_batches, min(workers, total_batches)))
        batch_summaries = [None] * total_batches
        lock = threading.Lock()

        def _do_map(bi):
            bt = time.time()
            sub = batches[bi]
            local_valid = {e["idx"] for e in sub}
            raw = client.chat_json(SYSTEM_PROMPT, _map_prompt(kind, ym, sub, bi + 1, total_batches))
            pts = []
            for t in (raw.get("partial_themes") or []):
                if not isinstance(t, dict):
                    continue
                inds = _clean_indices(t.get("indices"), local_valid)
                if not inds:
                    continue
                samples = [by_idx[i]["title"] for i in inds[:8] if i in by_idx]
                pts.append({
                    "name": _clean_text(t.get("name") or "")[:30],
                    "summary": _clean_text(t.get("summary") or "")[:200],
                    "indices": inds,
                    "sample_titles": samples,
                })
            hls = []
            for h in (raw.get("highlights") or []):
                if not isinstance(h, dict):
                    continue
                ids = _clean_indices([h.get("index")], local_valid)
                if ids:
                    hls.append({"index": ids[0], "reason": _clean_text(h.get("reason") or ""), "title": by_idx[ids[0]]["title"]})
            sigs = [_clean_text(s) for s in (raw.get("signals") or []) if _clean_text(s)][:5]
            return bi, {"partial_themes": pts, "highlights": hls, "signals": sigs, "_dt": time.time() - bt, "_n": len(sub)}

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, total_batches)) as ex:
            fut_map = {ex.submit(_do_map, bi): bi for bi in range(total_batches)}
            done_n = 0
            for fut in concurrent.futures.as_completed(fut_map):
                bi = fut_map[fut]
                done_n += 1
                try:
                    idx_ret, bsum = fut.result()
                    batch_summaries[idx_ret] = bsum
                    with lock:
                        _log("  ✓ 第 %d/%d 批归纳完成（%d 条，耗时 %s）" % (bi + 1, total_batches, bsum["_n"], _fmt_duration(bsum["_dt"])))
                except Exception as e:
                    failed_batches += 1
                    batch_summaries[bi] = {"partial_themes": [], "highlights": [], "signals": ["第 %d 批分析失败：%s" % (bi + 1, str(e)[:120])]}
                    with lock:
                        _log("  ⚠ 第 %d/%d 批归纳失败（不影响其余批次，对应条目仍计入本地统计）：%s" % (bi + 1, total_batches, str(e)[:180]))

        if failed_batches >= total_batches:
            return None, {}, "全部分批 AI 分析均失败。可稍后重试，或改用 insight --local 离线生成。"

        _log("批次归纳完成，正在合并提炼最终主题与洞察…")
        rt0 = time.time()
        valid_after_map = set(valid_set)
        raw_final = None
        try:
            raw_final = client.chat_json(SYSTEM_PROMPT, _reduce_prompt(kind, ym, stats, batch_summaries, prev_ctx))
        except Exception as e:
            _log("⚠ 最终汇总模型调用失败（%s），改用本地合并各批主题生成报告。" % str(e)[:160])
        if raw_final and isinstance(raw_final.get("themes"), list):
            result = _norm_result_shape(raw_final, valid_after_map)
        else:
            reduce_used_fallback = True
            # 本地兜底合并 map 主题：按主题名直接聚合，避免汇总调用失败时没有报告
            merged = {}
            for bs in batch_summaries:
                if not bs:
                    continue
                for t in bs["partial_themes"]:
                    m = merged.setdefault(t["name"], {"name": t["name"], "summary": t["summary"], "indices": [], "top": []})
                    m["indices"].extend(i for i in t["indices"] if i not in m["indices"])
                    for i in t["indices"][:5]:
                        if i not in m["top"]:
                            m["top"].append(i)
            ordered = sorted(merged.values(), key=lambda m: -len(m["indices"]))[:MAX_THEMES]
            cur_w_fb = PERIOD_CUR_WORD[kind]
            result = _norm_result_shape({
                "headline": "%s围绕 %s 等方向展开收藏（部分批次由本地规则合并）。" % (cur_w_fb, "、".join(t["name"] for t in ordered[:3])),
                "overview": "共 %d 条收藏。因最终汇总调用未成功，以下主题由各批 AI 局部结果直接合并生成，成员编号与链接均来自真实收藏。" % len(all_entries),
                "profile_tags": [t["name"] for t in ordered[:6]],
                "themes": [{"name": m["name"], "summary": m["summary"], "interest_signal": "跨批次归并主题，共聚合 %d 个条目引用。" % len(m["indices"]),
                            "indices": m["indices"], "top_indices": m["top"][:5]} for m in ordered],
                "trend": {}, "cross_platform": [],
                "deep_picks": [{"index": idx, "reason": h["reason"], "insight": by_idx[idx]["ab"][:120] if idx in by_idx else ""}
                               for bs in batch_summaries if bs for h in bs["highlights"] for idx in [h["index"]]][:8],
                "actions": [],
            }, valid_after_map)
        _log("  ✓ 最终汇总完成（耗时 %s）" % _fmt_duration(time.time() - rt0))
        batches_info = total_batches

    if not result.get("themes"):
        # 保底：若模型意外给了空主题，退回本地规则主题，但保留模型其他文字（若有）
        local_res = _build_local_result(ym, all_entries, items, prev_items, ops, kind=kind)
        if not result.get("themes"):
            result["themes"] = local_res["themes"]
        if not result.get("headline"):
            result["headline"] = local_res["headline"]
        if not result.get("deep_picks"):
            result["deep_picks"] = local_res["deep_picks"]
        if not result.get("actions"):
            result["actions"] = local_res["actions"]

    elapsed = time.time() - t0
    meta = {
        "from_cache": False, "fp": fp, "model_label": client.label,
        "total": len(all_entries), "analyzed": len(selected),
        "batches": batches_info, "failed_batches": failed_batches,
        "elapsed": elapsed, "mode": "ai",
    }
    _save_cached_result(out_dir, {
        "version": 1, "ym": ym, "period_kind": kind, "fp": fp, "mode": "ai",
        "model_label": client.label, "provider_kind": client.kind,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "coverage": {"total": len(all_entries), "analyzed": len(selected),
                     "batches": batches_info, "failed_batches": failed_batches},
        "result": result,
    })
    return result, meta, ""


# ==========================================================================
# Markdown 与 HTML 渲染（链接/标题全部来自本地真实数据）
# ==========================================================================

def _display_title(title, limit=72):
    t = _clean_text(title) or "（无标题）"
    return t if len(t) <= limit else t[:limit].rstrip() + "…"


def _item_ref_md(idx, by_idx, ops):
    e = by_idx.get(idx)
    if not e:
        return ""
    r = e["record"]
    url = ops["url_of"](r, r.get("_plat"))
    tag = ops["src_tag"](r)
    title = _md_link_text(_display_title(e["title"]))
    au = _clean_text(e["author"]) or "作者未显示"
    if url:
        return "%s[%s](%s)（%s）" % (tag, title, url, au)
    return "%s%s（%s）" % (tag, title, au)


def render_insight_markdown(ym, result, meta, stats, prev_stats, ops, kind="month"):
    kind_cn = PERIOD_KIND_CN[kind]
    cur_w, prev_w = PERIOD_CUR_WORD[kind], PERIOD_PREV_WORD[kind]
    mode_label = meta.get("model_label") or ("离线本地规则版" if meta.get("mode") == "local" else "AI 洞察")
    by_idx = meta["by_idx"]
    total = stats["total"]

    h1_title = "%s · %s" % (PERIOD_DOC_PREFIX[kind], period_full_label(kind, ym))
    L = ["# %s\n" % h1_title]
    plat_str = " · ".join("%s %d" % (k, v) for k, v in stats["platforms"].items())
    src_noun = _source_noun(meta.get("src_plats"))
    L.append("> 分析模式：%s　|　%s%s **%d** 条（%s）　|　生成时间：%s\n" % (
        mode_label, cur_w, src_noun, total, plat_str, datetime.now().strftime("%Y-%m-%d %H:%M")))
    cov_note = ("%s共 %d 条，AI 精读覆盖 %d 条（优先长摘要与近期条目）" % (cur_w, meta["total"], meta["analyzed"])
                if meta.get("analyzed", total) < meta.get("total", total)
                else "%s %d 条%s全部纳入分析" % (cur_w, total, src_noun))
    L.append("> 分析范围：%s　|　数据底稿：下方统计数字全部由本地原始数据精确计算\n" % cov_note)
    L.append("\n---\n")

    L.append("\n## 一句话总览\n")
    L.append("> **%s**\n" % (result.get("headline") or ("%s收藏主题较分散，详见下方主题拆解。" % cur_w)))
    if result.get("overview"):
        L.append("\n" + result["overview"] + "\n")
    if result.get("profile_tags"):
        L.append("\n兴趣画像标签：" + "　".join("`#%s`" % t for t in result["profile_tags"]) + "\n")

    # 主题（按有效成员数排序）
    themes = list(result.get("themes") or [])
    for t in themes:
        t["_n"] = len(t.get("indices") or [])
    themes.sort(key=lambda t: -t["_n"])
    L.append("\n---\n\n## 核心兴趣主题\n")
    sum_members = sum(t["_n"] for t in themes)
    union_members = len({ix for t in themes for ix in (t.get("indices") or [])})
    if sum_members > union_members and sum_members > 0:
        L.append("> 注：主题占比按各主题覆盖条数 ÷ %s总收藏计算；少量跨领域条目会同时关联多个主题，故占比之和可能略超 100%%。\n" % cur_w)
    for i, t in enumerate(themes, 1):
        inds = t.get("indices") or []
        n = len(inds)
        pct = (n * 100.0 / total) if total else 0.0
        plat_c = Counter(by_idx[ix]["plat_label"] for ix in inds if ix in by_idx)
        plat_mix = " · ".join("%s %d" % (k, v) for k, v in plat_c.most_common())
        cross_badge = "　🏷️ **跨平台共振主题**" if len(plat_c) >= 3 else ""
        L.append("\n### %d. %s · %d 条（%.1f%%）%s\n" % (i, t["name"], n, pct, cross_badge))
        if plat_mix:
            L.append("- 主题内平台分布：%s" % plat_mix)
        if t.get("summary"):
            L.append("- **内容概括**：%s" % t["summary"])
        if t.get("interest_signal"):
            L.append("- **兴趣信号**：%s" % t["interest_signal"])
        tops = t.get("top_indices") or inds[:5]
        if tops:
            L.append("- 代表收藏（真实链接）：")
            for ix in tops[:5]:
                ref = _item_ref_md(ix, by_idx, ops)
                if ref:
                    L.append("  - " + ref)

    # 兴趣迁移
    L.append("\n---\n\n## 兴趣迁移与环比变化\n")
    tr = result.get("trend") or {}
    if prev_stats:
        delta = total - prev_stats["total"]
        pct_d = (delta * 100.0 / prev_stats["total"]) if prev_stats["total"] else 0.0
        prev_plabel = period_label(kind, prev_stats["ym"])
        cur_plabel = period_label(kind, stats["ym"])
        L.append("- 总量对比：%s（%s）**%d** 条 / %d 天活跃 → %s（%s）**%d** 条 / %d 天活跃（%s%d 条，%s%.1f%%）\n" % (
            prev_w, prev_plabel, prev_stats["total"], prev_stats["active_days"],
            cur_w, cur_plabel, total, stats["active_days"],
            "+" if delta >= 0 else "", delta, "+" if pct_d >= 0 else "", pct_d))
    else:
        L.append("- 暂无可对比的%s数据，%s作为兴趣趋势基线。\n" % (prev_w, cur_w))
    trend_blocks = [("🆕 新出现的关注点", tr.get("new")), ("📈 持续升温的方向", tr.get("growing")),
                    ("🔄 长期持续关注的主线", tr.get("continuing")), ("📉 较上期减少或降温的方向", tr.get("cooling"))]
    for label, vals in trend_blocks:
        if vals:
            L.append("\n**%s**\n" % label)
            for v in vals:
                L.append("- %s" % v)
    if not any(tr.get(k) for k in ("new", "growing", "continuing", "cooling")):
        L.append("\n- %s未形成明确的环比迁移信号，可先看上方核心主题结构。\n" % cur_w)

    # 跨平台
    if result.get("cross_platform"):
        L.append("\n---\n\n## 跨平台交叉信号\n")
        for c in result["cross_platform"]:
            L.append("- %s" % c)
        L.append("")

    # 精选
    if result.get("deep_picks"):
        L.append("\n---\n\n## 值得重读的精选收藏\n")
        for i, p in enumerate(result["deep_picks"], 1):
            ref = _item_ref_md(p["index"], by_idx, ops)
            if not ref:
                continue
            L.append("\n%d. %s" % (i, ref))
            if p.get("reason"):
                L.append("   - 推荐理由：%s" % p["reason"])
            if p.get("insight"):
                L.append("   - 核心启发：%s" % p["insight"])
        L.append("")

    # 行动清单
    if result.get("actions"):
        L.append("\n---\n\n## 可执行行动清单\n")
        for i, a in enumerate(result["actions"], 1):
            L.append("- [ ] **%s**" % a["title"])
            if a.get("detail"):
                L.append("  - %s" % a["detail"])
            rels = [x for x in (a.get("related_indices") or []) if x in by_idx][:3]
            if rels:
                L.append("  - 相关收藏：" + "；".join(_item_ref_md(ix, by_idx, ops) for ix in rels))

    # 数据底稿
    L.append("\n---\n\n## 数据底稿（本地精确统计）\n")
    L.append("\n| 平台 | %s收藏条数 | 占比 |" % cur_w)
    L.append("| --- | ---: | ---: |")
    for k, v in stats["platforms"].items():
        L.append("| %s | %d | %.1f%% |" % (k, v, v * 100.0 / max(1, total)))
    L.append("")
    L.append("- **类型构成**：%s" % " · ".join("%s %d 条（%.1f%%）" % (k, v, v * 100.0 / max(1, total)) for k, v in stats["types"].items()))
    if stats.get("daypart"):
        L.append("- **收藏时段**：%s" % " · ".join("%s %d 条" % (k, v) for k, v in stats["daypart"].items()))
    if kind == "day":
        L.append("- **收藏节奏**：当日共 **%d** 条收藏行为" % total)
    else:
        L.append("- **收藏节奏**：%d 天有收藏行为（日均 %.1f 条）%s" % (
            stats["active_days"], total / max(1, stats["active_days"]),
            ("；最活跃：" + "、".join("%s（%d 条）" % (d[5:], c) for d, c in stats["busiest_days"])) if stats.get("busiest_days") else ""))
    if stats.get("top_authors"):
        L.append("- **高频作者 Top 10**：" + "、".join("%s（%d）" % (a, n) for a, n in stats["top_authors"]))

    L.append("\n\n---\n")
    L.append("\n> 说明：主题命名、动机解读与行动建议由 %s 生成，供%s复盘参考；报告内所有链接、标题、作者与统计数字均直接取自本地真实收藏记录。\n" % (mode_label, kind_cn))
    md = "\n".join(L)
    return re.sub(r"\n{3,}", "\n\n", md).strip() + "\n"


INSIGHT_CSS = """
  .page { max-width: 54rem; margin: 0 auto; padding: 52px 24px 84px; }
  .topline { display: flex; justify-content: space-between; align-items: center; }
  .kicker { font-size: 12.5px; letter-spacing: .08em; color: var(--faint); }
  .back { font-size: 13px; text-decoration: none; }
  h1 { margin: 8px 0 10px; font-size: 32px; line-height: 1.25; letter-spacing: -.01em; }
  .lede { margin: 0; font-size: 14px; color: var(--muted); }
  .lede b { color: var(--fg); font-weight: 600; }
  .exported { margin: 6px 0 0; font-size: 12.5px; color: var(--faint); }
  .stats { display: flex; flex-wrap: wrap; gap: 10px; margin: 22px 0 8px; }
  .stat { padding: 10px 16px; border: 1px solid var(--rule); border-radius: 10px;
          background: var(--surface); font-size: 12.5px; color: var(--muted); }
  .stat b { display: block; margin-bottom: 1px; font-size: 19px; font-weight: 600;
            color: var(--fg); line-height: 1.35; font-variant-numeric: tabular-nums; }
  .hero { margin: 22px 0 8px; padding: 18px 22px; border-left: 4px solid var(--accent);
          background: var(--surface); border-radius: 0 10px 10px 0; }
  .hero p { margin: 0 0 8px; font-size: 16.5px; font-weight: 600; line-height: 1.6; }
  .hero .overview { font-weight: 400; font-size: 14.5px; color: var(--fg-soft); line-height: 1.85; margin: 0; }
  .tags { margin: 12px 0 0; display: flex; flex-wrap: wrap; gap: 8px; }
  .tag { padding: 3px 10px; border-radius: 999px; font-size: 12.5px; background: var(--tag-bg); color: var(--tag-fg); }
  h2 { margin: 46px 0 16px; font-size: 20px; font-weight: 650; letter-spacing: -.005em;
       padding-top: 20px; border-top: 1px solid var(--rule); }
  .card { margin: 0 0 16px; padding: 18px 22px; border: 1px solid var(--rule); border-radius: 12px; background: var(--bg); }
  .card-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px; }
  .card h3 { margin: 0; font-size: 16.5px; font-weight: 650; }
  .count { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .bar-track { height: 6px; background: var(--rule-soft); border-radius: 4px; margin: 10px 0 12px; overflow: hidden; }
  .bar-fill { height: 100%; background: var(--accent); opacity: .6; border-radius: 4px; }
  .meta-line { font-size: 13px; color: var(--muted); margin: 0 0 8px; }
  .body-p { margin: 8px 0; font-size: 14.5px; color: var(--fg-soft); line-height: 1.85; }
  .body-p b { color: var(--fg); font-weight: 600; }
  ul.pick-list { margin: 10px 0 0; padding-left: 20px; font-size: 14px; }
  ul.pick-list li { margin: 5px 0; line-height: 1.7; }
  .src-tag { color: var(--accent); font-weight: 600; margin-right: 3px; }
  .au { color: var(--faint); font-size: 12.5px; margin-left: 4px; }
  .trend-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
  .trend-box { padding: 14px 16px; border: 1px solid var(--rule); border-radius: 10px; background: var(--surface); }
  .trend-box h4 { margin: 0 0 8px; font-size: 14px; font-weight: 650; }
  .trend-box ul { margin: 0; padding-left: 18px; font-size: 13.5px; color: var(--fg-soft); }
  .trend-box li { margin: 5px 0; line-height: 1.7; }
  .deep-item { margin: 0 0 14px; padding: 14px 18px; border: 1px solid var(--rule); border-radius: 10px; }
  .deep-item .dt { font-size: 14.5px; font-weight: 600; line-height: 1.65; }
  .deep-item p { margin: 6px 0 0; font-size: 13.5px; color: var(--muted); line-height: 1.75; }
  .action-list { list-style: none; padding: 0; margin: 0; }
  .action-list li { margin: 0 0 12px; padding: 14px 18px; border: 1px solid var(--rule); border-radius: 10px; }
  .action-list .chk { font-weight: 600; font-size: 14.5px; }
  .action-list p { margin: 5px 0 0; font-size: 13.5px; color: var(--muted); }
  .plain-box { padding: 12px 18px; border: 1px solid var(--rule); border-radius: 10px; background: var(--surface); font-size: 13.5px; color: var(--muted); }
  .kv-table { width: 100%; border-collapse: collapse; font-size: 14px; margin-bottom: 14px; }
  .kv-table th, .kv-table td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--rule-soft); }
  .kv-table th { color: var(--muted); font-weight: 500; font-size: 12.5px; }
  .kv-table td.num, .kv-table th.num { text-align: right; font-variant-numeric: tabular-nums; }
  .foot { margin-top: 40px; padding-top: 18px; border-top: 1px solid var(--rule); font-size: 12.5px; color: var(--faint); line-height: 1.8; }
  @media (max-width: 640px) { .page { padding: 30px 16px 56px; } h1 { font-size: 25px; } }
  @media print { .page { max-width: none; padding: 0; } .card, .deep-item, .action-list li { break-inside: avoid; } }
"""


def render_insight_html(ym, result, meta, stats, prev_stats, ops, kind="month"):
    kind_cn = PERIOD_KIND_CN[kind]
    cur_w, prev_w = PERIOD_CUR_WORD[kind], PERIOD_PREV_WORD[kind]
    by_idx = meta["by_idx"]
    total = max(1, stats["total"])
    mode_label = meta.get("model_label") or ("离线本地规则版" if meta.get("mode") == "local" else "AI 洞察")
    plat_str = " · ".join("%s %d" % (k, v) for k, v in stats["platforms"].items())
    full_label = period_full_label(kind, ym)
    doc_title = period_doc_title(kind, ym)

    def item_html(ix):
        e = by_idx.get(ix)
        if not e:
            return ""
        r = e["record"]
        url = ops["url_of"](r, r.get("_plat")) or "#"
        tag = _h(ops["src_tag"](r))
        full_t = _h(_clean_text(e["title"]) or "（无标题）")
        t = _h(_display_title(e["title"]))
        au = _h(e["author"] or "作者未显示")
        return ('<span class="src-tag">%s</span><a href="%s" title="%s" target="_blank" rel="noopener">%s</a>'
                '<span class="au">%s</span>') % (tag, _h(url), full_t, t, au)

    H = ['<div class="page">']
    H.append('<div class="topline"><span class="kicker">INSIGHT · %s洞察</span></div>' % kind_cn)
    H.append("<h1>%s</h1>" % _h("%s · %s" % (PERIOD_DOC_PREFIX[kind], period_full_label(kind, ym))))
    src_noun = _source_noun(meta.get("src_plats"))
    H.append('<p class="lede">%s<span class="dot">·</span>%s%s共 <b>%d</b> 条</p>' % (_h(plat_str), cur_w, src_noun, stats["total"]))
    if kind == "week":
        H.append('<p class="exported">统计周期：%s</p>' % _h(full_label))
    H.append('<p class="exported">分析模式：%s<span class="dot">·</span>生成时间 %s</p>' % (_h(mode_label), datetime.now().strftime("%Y-%m-%d %H:%M")))

    H.append('<div class="stats">')
    H.append('<div class="stat"><b>%d</b>%s收藏</div>' % (stats["total"], cur_w))
    H.append('<div class="stat"><b>%d</b>核心主题</div>' % len(result.get("themes") or []))
    H.append('<div class="stat"><b>%d</b>收藏天数</div>' % stats["active_days"])
    H.append('<div class="stat"><b>%d</b>画像标签</div>' % len(result.get("profile_tags") or []))
    H.append("</div>")

    H.append('<div class="hero">')
    H.append("<p>%s</p>" % _h(result.get("headline") or "%s洞察总览" % cur_w))
    if result.get("overview"):
        H.append('<p class="overview">%s</p>' % _h(result["overview"]))
    H.append("</div>")
    if result.get("profile_tags"):
        H.append('<div class="tags">' + "".join('<span class="tag">#%s</span>' % _h(t) for t in result["profile_tags"]) + "</div>")

    themes = list(result.get("themes") or [])
    themes.sort(key=lambda t: -len(t.get("indices") or []))
    H.append("<h2>核心兴趣主题</h2>")
    for i, t in enumerate(themes, 1):
        inds = t.get("indices") or []
        pct = len(inds) * 100.0 / total
        plat_c = Counter(by_idx[ix]["plat_label"] for ix in inds if ix in by_idx)
        mix = " · ".join("%s %d" % (k, v) for k, v in plat_c.most_common())
        H.append('<div class="card">')
        H.append('<div class="card-head"><h3>%d. %s</h3><span class="count">%d 条 · %.1f%%%s</span></div>' % (
            i, _h(t["name"]), len(inds), pct, " · 跨平台共振" if len(plat_c) >= 3 else ""))
        H.append('<div class="bar-track"><div class="bar-fill" style="width:%.1f%%"></div></div>' % min(100, pct))
        if mix:
            H.append('<p class="meta-line">主题内平台：%s</p>' % _h(mix))
        if t.get("summary"):
            H.append('<p class="body-p"><b>内容概括：</b>%s</p>' % _h(t["summary"]))
        if t.get("interest_signal"):
            H.append('<p class="body-p"><b>兴趣信号：</b>%s</p>' % _h(t["interest_signal"]))
        tops = t.get("top_indices") or inds[:5]
        lis = [item_html(ix) for ix in tops[:5] if item_html(ix)]
        if lis:
            H.append('<ul class="pick-list">%s</ul>' % "".join("<li>%s</li>" % x for x in lis))
        H.append("</div>")

    H.append("<h2>兴趣迁移与环比变化</h2>")
    if prev_stats:
        delta = stats["total"] - prev_stats["total"]
        pct_d = (delta * 100.0 / prev_stats["total"]) if prev_stats["total"] else 0.0
        H.append('<div class="plain-box">对比%s（%s）：%s <b>%d</b> 条（%d 天活跃） → %s（%s） <b>%d</b> 条（%d 天活跃），环比 %s%d 条（%s%.1f%%）。</div>' % (
            prev_w, _h(period_label(kind, prev_stats["ym"])), prev_w, prev_stats["total"], prev_stats["active_days"],
            cur_w, _h(period_label(kind, ym)), stats["total"], stats["active_days"],
            "+" if delta >= 0 else "", delta, "+" if pct_d >= 0 else "", pct_d))
    tr = result.get("trend") or {}
    boxes = []
    for label, key in (("🆕 新出现", "new"), ("📈 升温中", "growing"), ("🔄 持续关注", "continuing"), ("📉 降温 / 减少", "cooling")):
        vals = tr.get(key) or []
        if vals:
            boxes.append('<div class="trend-box"><h4>%s</h4><ul>%s</ul></div>' % (label, "".join("<li>%s</li>" % _h(v) for v in vals)))
    if boxes:
        H.append('<div class="trend-grid" style="margin-top:12px">%s</div>' % "".join(boxes))
    elif not prev_stats:
        H.append('<p class="meta-line">首期基线报告，后续生成更早/相邻周期对比后即可看到兴趣迁移。</p>')

    if result.get("cross_platform"):
        H.append("<h2>跨平台交叉信号</h2>")
        H.append('<div class="card"><ul class="pick-list" style="margin-top:0">%s</ul></div>' %
                 "".join("<li>%s</li>" % _h(c) for c in result["cross_platform"]))

    if result.get("deep_picks"):
        H.append("<h2>值得重读的精选收藏</h2>")
        for p in result["deep_picks"]:
            ih = item_html(p["index"])
            if not ih:
                continue
            H.append('<div class="deep-item"><div class="dt">%s</div>' % ih)
            if p.get("reason"):
                H.append("<p><b>推荐理由：</b>%s</p>" % _h(p["reason"]))
            if p.get("insight"):
                H.append("<p><b>核心启发：</b>%s</p>" % _h(p["insight"]))
            H.append("</div>")

    if result.get("actions"):
        H.append("<h2>可执行行动清单</h2>")
        H.append('<ul class="action-list">')
        for a in result["actions"]:
            H.append("<li><div class=\"chk\">☐ %s</div>" % _h(a["title"]))
            if a.get("detail"):
                H.append("<p>%s</p>" % _h(a["detail"]))
            rels = "".join('<div style="margin-top:4px;font-size:12.5px">%s</div>' % item_html(ix)
                           for ix in (a.get("related_indices") or [])[:2] if ix in by_idx)
            H.append(rels + "</li>")
        H.append("</ul>")

    H.append("<h2>数据底稿（本地精确统计）</h2>")
    H.append('<table class="kv-table"><tr><th>平台</th><th class="num">条数</th><th class="num">占比</th></tr>')
    for k, v in stats["platforms"].items():
        H.append('<tr><td>%s</td><td class="num">%d</td><td class="num">%.1f%%</td></tr>' % (_h(k), v, v * 100.0 / total))
    H.append("</table>")
    H.append('<div class="plain-box">类型构成：%s<br>收藏时段：%s<br>高频作者：%s</div>' % (
        _h(" · ".join("%s %d 条" % (k, v) for k, v in stats["types"].items())),
        _h(" · ".join("%s %d 条" % (k, v) for k, v in (stats.get("daypart") or {}).items())),
        _h("、".join("%s（%d）" % (a, n) for a, n in stats.get("top_authors", [])[:10]))))

    H.append('<div class="foot">由 insight 生成。主题解读与行动建议来自 %s，供%s复盘参考；所有标题、链接、作者与统计数字均直接取自本地真实收藏库。</div>' % (_h(mode_label), kind_cn))
    H.append("</div>")
    return ('<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<title>%s</title>\n<style>%s%s</style>\n</head>\n<body>\n%s\n</body>\n</html>\n') % (
                _h(doc_title), ops["palette_css"], INSIGHT_CSS, "\n".join(H))


# ==========================================================================
# 主命令入口
# ==========================================================================

def _insight_doc_title(kind, pk):
    return period_doc_title(kind, pk)


def _dida_ranges_for_args(args, kind):
    """计算本次分析需要拉取的滴答日期区间：目标周期区间 + 上一周期基线区间 + 近期默认兜底区间。"""
    ranges = []
    out_dir = getattr(args, "out", None) or os.path.join(tempfile.gettempdir(), "insight_out")
    explicit = bool(getattr(args, "period", None))
    pks = []
    if args is not None:
        try:
            pks = [pk for _k, pk in _resolve_targets(args, kind, explicit, {}, out_dir) or []]
        except Exception:
            pks = []
    today_d = datetime.now().date()
    if not pks:
        pks = [period_key_from_date(kind, today_d)]
    for pk in pks:
        for cand in (pk, prev_period_key(kind, pk)):
            try:
                s_d, e_d = period_bounds(kind, cand)
                ranges.append((datetime(s_d.year, s_d.month, s_d.day, 0, 0, 0),
                               datetime(e_d.year, e_d.month, e_d.day, 23, 59, 59)))
            except Exception:
                pass
    # 默认非显式目标从最新收藏周期解析，补一个最近 14 天窗口确保默认日报/周报能拉到最新任务
    t0 = today_d - timedelta(days=14)
    ranges.append((datetime(t0.year, t0.month, t0.day, 0, 0, 0),
                   datetime(today_d.year, today_d.month, today_d.day, 23, 59, 59)))
    return ranges


def _collect_period_groups(ops, workdir, kind, args=None):
    by_period = defaultdict(list)
    loader = ops["load_merged_records"]
    ranges = _dida_ranges_for_args(args, kind) if args is not None else None
    try:
        merged = loader(workdir, dida_ranges=ranges)
    except TypeError:
        merged = loader(workdir)
    for r in merged:
        at = r.get("at")
        if not at:
            continue
        try:
            d = datetime.fromtimestamp(int(at)).date()
        except Exception:
            continue
        by_period[period_key_from_date(kind, d)].append(r)
    for k in by_period:
        by_period[k].sort(key=lambda r: (int(r["at"]), str(r.get("id"))))
    return by_period


def _entries_for_period(pk, items, ops, kind="month"):
    entries = []
    for i, r in enumerate(items, 1):
        ab = _clean_text(r.get("ab") or "")
        title = _clean_text(r.get("t") or "") or "（无标题）"
        pkey = r.get("_plat") or "toutiao"
        plat_label = ops["platform_short"].get(pkey, pkey)
        dt = datetime.fromtimestamp(int(r["at"]))
        entries.append({
            "idx": i, "title": title, "ab": ab, "author": _clean_text(r.get("au") or "") or "作者未显示",
            "kind": ops["kind_of"](r), "plat": pkey, "plat_label": plat_label,
            "at": int(r["at"]), "date": dt.strftime("%H:%M") if kind == "day" else dt.strftime("%m-%d"),
            "record": r,
        })
    return entries


def _iter_period_keys_between(kind, from_pk, to_pk):
    out = []
    cur = from_pk
    for _ in range(20000):
        if cur > to_pk:
            break
        out.append(cur)
        cur = next_period_key(kind, cur)
    return out


def _insight_doc_dirs(kind, pk, layout="year_month"):
    """返回某周期洞察相对目标知识库根目录（或外层包裹目录）的子文件夹路径。

    year_month 布局：年目录为 YYYY；日/周/月洞察放在「YYYY/YYYY-MM」月份子目录，
    年度洞察直接放在「YYYY」年份目录下；周按该周周一（起始日）归属年月。
    """
    if layout != "year_month":
        return []
    start_d, _ = period_bounds(kind, pk)
    year_seg = "%04d" % start_d.year
    if kind == "year":
        return [year_seg]
    return [year_seg, "%04d-%02d" % (start_d.year, start_d.month)]


def _do_upload(ops, cfg, args, target_pairs, out_dir):
    """target_pairs: [(kind, pk), ...]"""
    target_key = getattr(args, "target", None) or (cfg.get("sync") or {}).get("target") or "yuque"
    st = ops["load_state"](cfg["workdir"])
    target = ops["create_target"](target_key, cfg, args=args, st=st, save_state_fn=ops["save_state"])
    if not getattr(target, "implemented", False):
        _log("知识库目标「%s」目前只是预留接口，尚未实现同步（当前可用：语雀 yuque）。" % target_key)
        return 2

    # 洞察可单独指定知识库（如 targets.yuque.insights_repo），不改动月度收藏的主 repo
    aicfg = dict(AI_DEFAULT_CONFIG)
    aicfg.update(cfg.get("ai") or {})
    orig_ns = (target.tcfg.get("namespace") or "").strip()
    orig_repo = (target.tcfg.get("repo") or "").strip()
    if getattr(target, "key", "") == "yuque":
        ins_ns = ((target.tcfg.get("insights_namespace") or aicfg.get("insights_namespace") or "") or "").strip()
        ins_repo = ((target.tcfg.get("insights_repo") or aicfg.get("insights_repo") or "") or "").strip()
        if ins_ns:
            target.tcfg["namespace"] = ins_ns
        if ins_repo:
            target.tcfg["repo"] = ins_repo
    cur_ns = (target.tcfg.get("namespace") or orig_ns or "").strip()
    cur_repo = (target.tcfg.get("repo") or orig_repo or "").strip()
    scope = "insights" if (cur_ns == orig_ns and cur_repo == orig_repo) else "insights@%s/%s" % (cur_ns, cur_repo)

    # 目录布局：year_month（默认，年/月子目录；外层 dir_title 为空即直接放知识库根目录）或 flat（单层目录）
    layout = ((target.tcfg.get("insights_layout") or "year_month") or "year_month").strip()
    if getattr(target, "key", "") == "yuque":
        dir_title = (target.tcfg.get("insights_dir_title") or "").strip()
    else:
        dir_title = (target.tcfg.get("insights_dir_title") or aicfg.get("insights_dir_title") or "文章收藏洞察").strip()

    dry_run = bool(getattr(args, "dry_run", False))
    missing = []
    docs = []
    doc_dirs = {}
    for kind, pk in target_pairs:
        title = _insight_doc_title(kind, pk)
        p = os.path.join(out_dir, title + ".md")
        doc_dirs[pk] = _insight_doc_dirs(kind, pk, layout)
        if os.path.exists(p):
            docs.append((pk, title, p))
        else:
            missing.append(title)
    if missing and not docs:
        if dry_run:
            _log("[dry-run] 尚未生成本地文件，正式运行时将先调用模型生成再新建：%s" % "、".join(missing))
            return 0
        _log("本地还没有找到对应的洞察 Markdown（%s）。请先不带 --upload-only 生成一次。" % "、".join(missing))
        return 3
    if missing:
        _log("提示：%s 尚未在本地生成洞察文件，本次只上传已存在的 %d 篇。" % ("、".join(missing), len(docs)))
    if not docs:
        return 0

    home = target.home_url() if hasattr(target, "home_url") else ""
    repo_web = "https://www.yuque.com/%s/%s" % (cur_ns, cur_repo) if (getattr(target, "key", "") == "yuque" and cur_ns and cur_repo) else home
    _log("目标知识库：%s（%s；scope=%s，目录布局=%s，外层目录=%s）" % (
        target.label, repo_web, scope, layout, "「%s」" % dir_title if dir_title else "知识库根目录（无包裹层）"))
    _log("本次只同步 %d 篇指定周期洞察（不会顺带传其他本地报告）：" % len(docs))
    for k, title, _p in docs:
        rel_dirs = ([dir_title] if dir_title else []) + list(doc_dirs.get(k) or [])
        dir_str = " / ".join(rel_dirs) if rel_dirs else "知识库根目录"
        _log("  预期落点：%s  →  目录「%s」" % (title, dir_str))

    kw = dict(force=bool(getattr(args, "force_upload", False)),
              dry_run=dry_run, open_web=bool(getattr(args, "open_web", False)))
    try:
        rc = target.upload_documents(docs, scope=scope, dir_title=dir_title, doc_dirs=doc_dirs, **kw)
    except TypeError:
        # 兼容不支持 doc_dirs 参数的旧版第三方自定义后端
        rc = target.upload_documents(docs, scope=scope, dir_title=dir_title or "文章收藏洞察", **kw)
    if not dry_run:
        refs_map = (target.state_bucket(scope).get("refs") or {}) if hasattr(target, "state_bucket") else {}
        _log("\n线上洞察落点核对（知识库：%s）：" % (repo_web or target.label))
        for k, title, _p in docs:
            ref_val = refs_map.get(k)
            if ref_val and hasattr(target, "document_url"):
                rel_dir = ([dir_title] if dir_title else []) + list(doc_dirs.get(k) or [])
                dir_str = " / ".join(rel_dir) if rel_dir else "知识库根目录"
                _log("  - %s  →  目录「%s」  %s" % (title, dir_str, target.document_url(ref_val)))
    if rc == 0 and repo_web and not dry_run:
        _log("知识库首页：%s" % repo_web)
    return int(rc or 0)

def _norm_range_bound(kind, s):
    s = str(s or "").strip()
    if not s:
        return ""
    return parse_period_key(kind, s)


def _resolve_targets(args, p_kind, explicit_period, by_period, out_dir):
    """解析要生成/上传的目标 [(kind, pk), ...]；失败抛 ValueError。"""
    norm_month = normalize_period_key_input
    m_raw = getattr(args, "month", None) or ""
    m_arg = norm_month(m_raw) if m_raw else ""
    date_arg = (getattr(args, "date", None) or "").strip()
    week_arg = (getattr(args, "week", None) or "").strip()
    year_arg = (getattr(args, "year", None) or "").strip()
    start_raw = getattr(args, "from_ym", None) or getattr(args, "start", None) or ""
    end_raw = getattr(args, "to_ym", None) or getattr(args, "end", None) or ""
    last_month_flag = bool(getattr(args, "last_month", False))
    prev_flag = bool(getattr(args, "prev", False))

    if last_month_flag and p_kind != "month":
        raise ValueError("--last-month 仅用于按月洞察；按日请用 --daily --prev，按周用 --weekly --prev，按年用 --yearly --prev。")
    if m_arg and p_kind != "month":
        raise ValueError("--month 仅用于按月洞察；按日/按周/按年请分别用 --date、--week 或 --year。")
    if week_arg and p_kind != "week":
        raise ValueError("--week 仅用于按周洞察（如 --weekly --week 2026-W52）；其他粒度请用 --date YYYY-MM-DD。")
    if year_arg and p_kind != "year":
        raise ValueError("--year 仅用于按年洞察（如 --yearly --year 2026）。")
    if last_month_flag and (m_arg or date_arg or week_arg or year_arg or start_raw or end_raw):
        raise ValueError("--last-month 不能与 --month/--date/--week/--year/--from/--to 同时使用。")
    if last_month_flag and prev_flag:
        raise ValueError("--last-month 与 --prev 含义相同，请只保留一个。")

    upload_only = bool(getattr(args, "upload_only", False))

    if upload_only and not (m_arg or date_arg or week_arg or year_arg or start_raw or end_raw or last_month_flag or prev_flag):
        # --upload-only 不带日期参数：显式指定粒度则传该粒度本地全部报告；完全不指定则传全部粒度所有本地报告
        kinds_to_scan = [p_kind] if explicit_period else list(PERIOD_KINDS)
        found = set()
        if os.path.isdir(out_dir):
            for fn in os.listdir(out_dir):
                pr = parse_doc_title_key(fn)
                if pr and pr[0] in kinds_to_scan:
                    found.add(pr)
        return sorted(found, key=lambda t: t[1], reverse=True)

    if start_raw or end_raw:
        if m_arg or date_arg or week_arg or year_arg:
            raise ValueError("--from/--to 区间参数不能与 --month/--date/--week/--year 同时使用。")
        f_pk = _norm_range_bound(p_kind, start_raw) if start_raw else ""
        t_pk = _norm_range_bound(p_kind, end_raw) if end_raw else ""
        if f_pk and t_pk and f_pk > t_pk:
            raise ValueError("起始周期不能晚于结束周期：%s > %s" % (period_label(p_kind, f_pk), period_label(p_kind, t_pk)))
        all_keys = sorted(by_period.keys())
        if f_pk and t_pk:
            # 先展开区间内所有日历周期键，后面再筛有数据的周期
            keys = _iter_period_keys_between(p_kind, f_pk, t_pk)
        else:
            keys = [k for k in all_keys if (not f_pk or k >= f_pk) and (not t_pk or k <= t_pk)]
        if prev_flag:
            keys = [prev_period_key(p_kind, k) for k in keys]
        return [(p_kind, k) for k in keys]

    if m_arg:
        pk = m_arg
    elif week_arg:
        pk = normalize_week_key(week_arg)
    elif year_arg:
        pk = parse_period_key("year", year_arg)
    elif date_arg:
        pk = period_key_from_date(p_kind, parse_date_flexible(date_arg))
    elif last_month_flag or prev_flag:
        today = datetime.now().date()
        base_pk = period_key_from_date(p_kind, today)
        pk = prev_period_key(p_kind, base_pk)
    else:
        # 默认：本地有数据的最新该粒度周期（与原有默认最新月份逻辑一致）
        keys = sorted(by_period.keys())
        return [(p_kind, keys[-1])] if keys else []

    if prev_flag and (m_arg or week_arg or year_arg or date_arg):
        pk = prev_period_key(p_kind, pk)
    return [(p_kind, pk)]


def _should_auto_upload(args, cfg, out_dir, mode_kind, upload_only):
    """判断本次正式生成完成后是否自动上传洞察知识库。

    优先级：显式 --upload > 显式 --no-upload > config.json ai.auto_upload（默认 True）。
    即使开启 ai.auto_upload，以下两种场景也默认只写本地（除非显式加 --upload）：
      1. --local 离线规则版：避免覆盖线上同名正式 AI 报告；
      2. 自定义 --out 目录：避免测试/临时输出目录污染线上知识库。
    """
    if upload_only:
        return False
    if getattr(args, "upload", False):
        return True
    if getattr(args, "no_upload", False):
        return False
    aicfg = dict(AI_DEFAULT_CONFIG)
    aicfg.update(cfg.get("ai") or {})
    if not aicfg.get("auto_upload", True):
        return False
    if mode_kind == "local":
        return False
    custom_out = (getattr(args, "out", None) or "").strip()
    default_out = os.path.join(os.path.abspath(cfg["workdir"]), "out", "insights")
    if custom_out and os.path.abspath(os.path.expanduser(custom_out)) != default_out:
        return False
    return True


def cmd_insights(args, cfg, ops):
    workdir = cfg["workdir"]
    aicfg = dict(AI_DEFAULT_CONFIG)
    aicfg.update(cfg.get("ai") or {})

    out_dir = os.path.expanduser(getattr(args, "out", None) or "")
    out_dir = os.path.abspath(out_dir) if out_dir else os.path.join(workdir, "out", "insights")

    upload_only = bool(getattr(args, "upload_only", False))
    explicit_upload = bool(getattr(args, "upload", False))
    no_upload = bool(getattr(args, "no_upload", False))
    do_upload = explicit_upload or upload_only
    dry_run = bool(getattr(args, "dry_run", False))

    try:
        explicit_period = bool(getattr(args, "period", None))
        p_kind = normalize_period_kind(args.period) if explicit_period else "month"
        # 未显式指定粒度但给了专属参数时自动推断对应粒度
        if not explicit_period:
            if getattr(args, "week", None):
                p_kind = "week"
            elif getattr(args, "year", None):
                p_kind = "year"
            elif getattr(args, "last_month", False) or getattr(args, "month", None):
                p_kind = "month"
    except ValueError as e:
        _log("参数有误：%s" % e)
        return 1

    # ---- 模型通道自检（优先处理，无需本地有数据）----
    if getattr(args, "doctor", False):
        _log(doctor_report(cfg, ops))
        return 0

    by_period = _collect_period_groups(ops, workdir, p_kind, args)

    try:
        target_pairs = _resolve_targets(args, p_kind, explicit_period, by_period, out_dir)
    except ValueError as e:
        _log("参数有误：%s" % e)
        return 1

    if not upload_only:
        if not by_period:
            _log("未在数据源目录找到收藏或笔记数据（可用 --data-dir 指定收藏目录、--notes-db 指定笔记数据库，或先运行 insight status 查看数据源状态）。")
            return 3
        non_empty = [(k, pk) for (k, pk) in target_pairs if by_period.get(pk)]
        skipped_empty = len(target_pairs) - len(non_empty)
        if skipped_empty and len(target_pairs) > 1:
            _log("提示：所选区间内有 %d 个周期没有本地收藏/笔记，已自动跳过（只处理有数据的 %d 个周期）。" % (skipped_empty, len(non_empty)))
        target_pairs = non_empty
        if not target_pairs:
            p_label = {"day": "日期", "week": "周", "month": "月份", "year": "年份"}[p_kind]
            all_d = sorted({datetime.fromtimestamp(int(r["at"])).date().isoformat()
                            for pk_list in by_period.values() for r in pk_list if r.get("at")})
            _log("指定%s范围内没有本地收藏/笔记数据（本地数据覆盖 %s 至 %s）。可加 --date 指定日期，或用 --prev 复盘上一完整周期。" % (
                p_label, min(all_d) if all_d else "—", max(all_d) if all_d else "—"))
            return 1

    if not target_pairs:
        _log("没有找到可处理的周期或已生成的本地洞察文档（可先不带 --upload-only 运行一次生成）。")
        return 1

    # ---- 只上传模式 ----
    if upload_only:
        urc = _do_upload(ops, cfg, args, target_pairs, out_dir)
        args._run_summary = {"only_upload": True, "dry_run": dry_run, "upload_attempted": not dry_run,
                             "upload_rc": urc, "periods_count": len(target_pairs)}
        return urc

    # ---- 解析模型客户端 ----
    client, err, mode_kind = resolve_ai_client(args, cfg)
    if mode_kind == "local" and err == "":
        pass
    elif not client and err:
        if dry_run:
            _log("【预检】模型通道暂未就绪（正式生成时会返回退出码 2）：\n" + err)
        else:
            _log(err)
            return 2

    auto_upload_active = _should_auto_upload(args, cfg, out_dir, mode_kind, upload_only)
    do_upload = do_upload or auto_upload_active
    if auto_upload_active and not explicit_upload:
        _log("已开启「生成后自动上传到洞察知识库对应目录」（ai.auto_upload=true，本次仅同步本次生成的篇目；加 --no-upload 可仅本地生成）。")

    # 预检 / dry-run 计划
    total_analyzed_items = sum(len(by_period.get(pk, [])) for _, pk in target_pairs)
    if dry_run:
        _log("【insights 预检（不调用模型、不写线上知识库）】")
        _log("输出目录：%s" % out_dir)
        _log("模型通道：%s" % ("离线本地规则版（--local）" if mode_kind == "local" else (client.label if client else "（未就绪，见上方提示）")))
        bsize = max(60, int(getattr(args, "batch_size", None) or aicfg.get("batch_size") or 250))
        for k, pk in target_pairs:
            items = by_period.get(pk) or []
            nb = max(1, math.ceil(min(len(items), int(aicfg.get("max_items") or 1500)) / bsize))
            c = _load_cached_result(out_dir, pk, k)
            hit = "有同粒度缓存记录（指纹一致时直接复用）" if c else "未生成过"
            _log("  - %s（%s）：%d 条，预计 %d 个批次（%s）→ 文件 %s" % (
                period_full_label(k, pk), PERIOD_KIND_CN[k], len(items), nb, hit, period_doc_title(k, pk)))
        all_target_plats = {r.get("_plat") for _, pk in target_pairs for r in (by_period.get(pk) or [])}
        _log("合计分析 %d 条%s。去掉 --dry-run 即可正式生成。" % (total_analyzed_items, _source_noun(all_target_plats)))
        if do_upload:
            _log("")
            urc = _do_upload(ops, cfg, args, target_pairs, out_dir)
            if urc != 0:
                args._run_summary = {"dry_run": True, "upload_attempted": False, "upload_rc": urc, "titles": []}
                return urc
        args._run_summary = {"dry_run": True, "upload_attempted": False, "upload_rc": None, "titles": []}
        return 0

    # ---- 逐周期生成 ----
    processed = []
    exit_rc = 0
    run_summary = {"dry_run": False, "only_upload": False, "titles": [], "items": 0, "paths": [],
                   "failed_periods": 0, "upload_attempted": False, "upload_rc": None,
                   "mode": "local" if getattr(args, "local", False) else "ai"}
    for kind, pk in target_pairs:
        items = by_period[pk]
        entries = _entries_for_period(pk, items, ops, kind)
        by_idx = {e["idx"]: e for e in entries}
        stats = _compute_stats(pk, items, ops, kind)

        prev_cal_pk = prev_period_key(kind, pk)
        prev_items = by_period.get(prev_cal_pk, [])
        prev_stats = _compute_stats(prev_cal_pk, prev_items, ops, kind) if prev_items else None

        _log("\n=== 生成 %s（%s）%s（%d 条） ===" % (
            period_full_label(kind, pk), PERIOD_KIND_CN[kind],
            _source_kind_title({r.get("_plat") for r in items}),
            len(items)))
        if mode_kind == "local":
            result = _build_local_result(pk, entries, items, prev_items, ops, kind=kind)
            meta = {"mode": "local", "model_label": "离线本地规则版（关键词聚类 + 精确统计，未调用大模型）",
                    "total": len(items), "analyzed": len(items), "from_cache": False,
                    "elapsed": 0.0, "batches": 0, "failed_batches": 0}
        else:
            result, meta, err = _run_ai_analysis(client, kind, pk, entries, items, prev_items, prev_cal_pk, ops, out_dir, aicfg, args)
            if err:
                _log("生成失败：%s" % err)
                exit_rc = 3
                run_summary["failed_periods"] += 1
                continue
            if not meta.get("from_cache"):
                _log("AI 洞察生成完成（耗时 %s，覆盖 %d/%d 条）。" % (_fmt_duration(meta["elapsed"]), meta["analyzed"], meta["total"]))

        meta["by_idx"] = by_idx
        meta["has_notes"] = any(e.get("plat") == "notea" for e in entries)
        meta["src_plats"] = sorted({r.get("_plat") for r in items if r.get("_plat")})
        fmt = (getattr(args, "format", None) or "both").lower()
        os.makedirs(out_dir, exist_ok=True)
        title = _insight_doc_title(kind, pk)
        md_path = html_path = None
        if fmt in ("both", "md"):
            md_path = os.path.join(out_dir, title + ".md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(render_insight_markdown(pk, result, meta, stats, prev_stats, ops, kind=kind))
            _log("✓ 已写出 %s" % md_path)
        if fmt in ("both", "html"):
            html_path = os.path.join(out_dir, title + ".html")
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(render_insight_html(pk, result, meta, stats, prev_stats, ops, kind=kind))
            _log("✓ 已写出 %s" % html_path)
        processed.append((kind, pk))
        run_summary["titles"].append(title)
        run_summary["items"] += int(meta.get("analyzed") or len(items))
        run_summary["paths"].extend(p for p in (md_path, html_path) if p and os.path.isfile(p))
        if meta.get("failed_batches"):
            run_summary["failed_periods"] += 1

    # ---- 上传知识库 ----
    if do_upload and processed:
        run_summary["upload_attempted"] = not dry_run
        tag = "自动上传" if (auto_upload_active and not explicit_upload) else "手动指定上传"
        _log("\n=== %s：同步本次生成的 %d 篇洞察到知识库对应目录 ===" % (tag, len(processed)))
        if dry_run:
            _log("（--dry-run 模式：上传仅做预演）")
        urc = _do_upload(ops, cfg, args, processed, out_dir)
        run_summary["upload_rc"] = urc
        if urc != 0:
            _log("提示：本地洞察文件已生成保留，仅上传环节未完全成功；排查后可运行 `insight --upload-only` 加对应粒度/日期参数补传。")
            exit_rc = urc

    args._run_summary = run_summary
    return exit_rc


def doctor_report(cfg, ops):
    """返回 AI 通道自检文字列表（供 config 或 insights --doctor 使用）。"""
    lines = []
    workdir = cfg["workdir"]
    aicfg = dict(AI_DEFAULT_CONFIG)
    aicfg.update(cfg.get("ai") or {})
    lines.append("AI 洞察配置（config.json 的 ai 段）：provider=%r, preset=%r, base_url=%r, model=%r" % (
        aicfg.get("provider"), aicfg.get("preset"), aicfg.get("base_url") or "（未填）", aicfg.get("model") or "（未填）"))

    codex_bin = _find_bin("codex", ("/usr/local/bin/codex", "~/.local/bin/codex"))
    if codex_bin:
        ok, msg = _codex_login_status(codex_bin)
        lines.append("Codex CLI（%s）：%s" % (codex_bin, ("已登录 ChatGPT，可直接用于 AI 洞察" if ok else "未登录（%s）" % msg)))
    else:
        lines.append("Codex CLI：未安装（不影响 API 模式）")

    cb_bin = _find_codebuddy_bin()
    if cb_bin:
        cb_ver = ""
        try:
            env = dict(os.environ)
            bindir = os.path.dirname(os.path.abspath(cb_bin))
            env["PATH"] = bindir + (os.pathsep + env["PATH"] if env.get("PATH") else "")
            pr = subprocess.run([cb_bin, "--version"], capture_output=True, text=True, timeout=10, env=env)
            cb_ver = (pr.stdout or pr.stderr or "").strip().splitlines()[0] if (pr.stdout or pr.stderr).strip() else ""
        except Exception as e:
            cb_ver = "（版本探测失败：%s）" % e
        lines.append("CodeBuddy CLI（%s）：已找到，版本 %s；可在 ai.provider 设为 codebuddy-cli 后使用（默认复用 CodeBuddy 账号模型）" % (cb_bin, cb_ver or "未知"))
    else:
        lines.append("CodeBuddy CLI：未找到（可在 config.json 的 ai.provider 设为 codebuddy-cli 前先安装并登录 CodeBuddy Code CLI）")

    for k, p in (("DeepSeek", "DEEPSEEK_API_KEY"), ("OpenAI", "OPENAI_API_KEY"),
                 ("火山方舟豆包", "ARK_API_KEY"), ("通义千问", "DASHSCOPE_API_KEY"), ("通用 AI_API_KEY", "AI_API_KEY")):
        lines.append(".env/环境变量 %s：%s" % (p, ("已找到（长度 %d）" % len(_cred_lookup(workdir, p))) if _cred_lookup(workdir, p) else "未配置"))

    oms = _ollama_models()
    lines.append("本机 Ollama（11434 端口）：%s" % ("在线，可用模型 " + "、".join(oms[:5]) if oms else "未启动或未安装"))

    # 用不强制 local 的解析预览 auto 结果
    from types import SimpleNamespace as NS
    ns_cfg = NS(provider=None, local=False, model="", base_url="")
    client_cfg, err_cfg, _ = resolve_ai_client(ns_cfg, cfg)
    lines.append("当前 ai.provider=%r 解析结果：%s" % (aicfg.get("provider"), client_cfg.label if client_cfg else "不可用（原因见下）"))
    if not client_cfg and err_cfg:
        lines.append(err_cfg)
    ns = NS(provider="auto", local=False, model="", base_url="")
    client, err, mk = resolve_ai_client(ns, cfg)
    lines.append("auto 自动选择结果：" + (client.label if client else "未自动匹配到模型（可 --local 离线运行；原因见下）"))
    if not client and err:
        lines.append(err)
    return "\n".join(lines)
