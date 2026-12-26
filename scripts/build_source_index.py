"""从源码结构生成阅读索引；解析源码与目录，不加载任何业务插件。

在 qqbot1 中执行 python scripts/build_source_index.py 更新 docs/SOURCE_INDEX.md。
加 --check 只比较现有索引是否与源码一致，不写文档、插件 README 或检查报告。
本脚本不读取密钥和运行数据，也不启动机器人或外部服务。
"""

import argparse
import ast
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.bot_core.plugin_catalog import iter_plugin_dirs
from src.command_catalog import plugin_label

DOCS = ROOT / "docs"


def summary(tree):
    text = ast.get_docstring(tree) or ""
    first = re.split(r"\n\s*\n", text, maxsplit=1)[0]
    first = re.sub(r"\s+", " ", first).strip()
    if not first:
        raise ValueError("源码缺少模块职责说明")
    # 首段若包含很长的补充阅读说明，优先在完整句子边界停止。
    if len(first) > 180:
        sentence_end = first.rfind("。", 0, 180)
        if sentence_end >= 35:
            first = first[:sentence_end + 1]
        else:
            first = first[:177] + "…"
    return first.replace("|", "\\|")


PREFERRED = {
    "src/bot_core/workload.py": ["Gate.acquire", "Gate.snapshot", "Workflow.phase", "use_workflow", "resource_phase", "run_blocking"],
    "src/bot_core/shared_cache.py": ["digest", "TTLCache.get", "TTLCache.put", "SharedWork.run"],
    "src/bot_core/subscription_queue.py": ["SubscriptionQueue", "load_journal", "source_key", "rotate_target"],
    "src/bot_core/share_preview.py": ["Share", "find_share", "allowed_url", "page_metadata", "download_images", "make_reply"],
    "src/bot_core/parsed_share.py": ["ParsedShare", "prepare_result", "mark_delivered", "finish_result", "deduplicate"],
    "src/bot_core/persona.py": ["PersonaFile", "list_personas", "find_persona", "load_persona_text", "set_global_persona", "set_group_persona", "current_self_name", "fill_self_name"],
    "src/bot_core/x_login.py": ["twitter_auth_token"],
    "src/plugins/ai_chat/handlers.py": ["_generate_reply", "_chat", "handle_chat", "handle_voice", "handle_persona_view", "handle_clear_personal", "_knowledge_hint", "_web_tool_models", "build_command_text"],
    "src/plugins/morning_news/handlers.py": ["build_brief", "format_brief", "handle_morning", "push_due", "_admin_push"],
    "src/plugins/morning_news/push.py": ["parse_clock", "due_jobs", "set_group", "mark_sent", "format_status"],
    "src/plugins/bot_info/handlers.py": ["format_info", "persona_label", "measure_latency", "handle_botinfo"],
    "src/plugins/group_quotes/store.py": ["clip_text", "extract_reply", "add_quote", "pick_quote", "delete_quote", "can_delete", "format_quote", "reset_for_tests"],
    "src/plugins/group_quotes/handlers.py": ["handle_quotes", "handle_quotes_add", "handle_quotes_del", "extract_at_user_id"],
    "src/plugins/holiday/calendar.py": ["days_to_weekend", "upcoming", "format_card", "weekend_line"],
    "src/plugins/holiday/handlers.py": ["handle_holiday"],
    "src/plugins/pick_one/pick.py": ["parse_request", "eligible_members", "pick_member", "pick_choice", "roll_number", "format_member"],
    "src/plugins/pick_one/handlers.py": ["handle_draw"],
    "src/plugins/today_history/client.py": ["parse_month_day", "parse_events", "format_card", "fetch_history"],
    "src/plugins/today_history/handlers.py": ["handle_history"],
    "src/plugins/hot_search/client.py": ["parse_source", "parse_weibo", "parse_baidu", "format_card", "fetch_card"],
    "src/plugins/hot_search/handlers.py": ["handle_hot"],
    "src/plugins/hitokoto/client.py": ["parse_type", "parse_payload", "format_card", "fetch_sentence"],
    "src/plugins/hitokoto/handlers.py": ["handle_hitokoto"],
    "src/plugins/answer_book/book.py": ["clip_question", "pick_answer", "format_card"],
    "src/plugins/answer_book/handlers.py": ["handle_answer"],
    "src/plugins/exchange_rate/client.py": ["parse_request", "parse_rates", "format_convert", "format_overview", "fetch_card"],
    "src/plugins/exchange_rate/handlers.py": ["handle_exchange"],
    "src/plugins/translate/client.py": ["parse_request", "parse_payload", "guess_target", "format_card", "fetch_card"],
    "src/plugins/translate/handlers.py": ["handle_translate", "reply_text"],
    "src/plugins/oil_price/client.py": ["resolve_region", "parse_payload", "format_card", "fetch_card"],
    "src/plugins/oil_price/handlers.py": ["handle_oil"],
    "src/plugins/gold_price/client.py": ["parse_request", "parse_payload", "parse_panjia", "format_card", "fetch_card"],
    "src/plugins/gold_price/handlers.py": ["handle_gold"],
    "src/plugins/traffic_limit/rules.py": ["parse_request", "restriction", "format_today", "format_week", "format_card"],
    "src/plugins/traffic_limit/handlers.py": ["handle_limit"],
    "src/plugins/ai_chat/group_context.py": ["handle_group_record", "handle_emoji_like", "note_own_send", "_append_group_entry", "_prune_expired_context", "build_group_context", "recent_chat_snapshot", "identity_partitions", "recent_image_targets", "private_image_targets", "format_own_private", "clear_group_context"],
    "src/plugins/ai_chat/context_speakers.py": ["speaker_names", "partition_speakers", "recent_accounts", "format_ambiguous"],
    "src/plugins/ai_chat/context_render.py": ["history_message_body", "_history_already_has", "render_recent", "chat_snapshot"],
    "src/plugins/ai_chat/context_images.py": ["asks_about_image", "image_refs_of", "group_targets", "remember_private", "private_targets"],
    "src/plugins/ai_chat/context_outbound.py": ["skip_outbound_context", "sent_content", "should_record", "remember_private", "format_private"],
    "src/plugins/ai_chat/group_diary.py": ["_ensure_loaded", "_write_group", "fold_entries", "format_diary", "clear_group", "flush"],
    "src/plugins/ai_chat/group_roster.py": ["format_roster", "roster_pairs", "parse_diary_line", "parse_knowledge_fact"],
    "src/plugins/ai_chat/config.py": ["should_skip_thinking", "load_persona", "load_slang_for_query"],
    "src/plugins/ai_chat/llm.py": ["call_model", "supports_web_search", "supports_web_fetch", "search_web", "fetch_url", "split_search_marker", "split_fetch_marker", "imagine_image"],
    "src/plugins/ai_chat/web_results.py": ["native_result", "format_search_results", "format_fetch_result"],
    "src/plugins/ai_chat/contextual_sticker.py": ["handle_sticker_collect", "_finish_ingest", "_run_backfill", "review_existing_stickers", "sticker_catalog_block", "outbound_sticker_instruction", "pick_sticker", "pick_sticker_async", "align_reply_with_sticker", "send_chosen_sticker", "maybe_send_contextual_sticker", "resolve_sticker_item", "correct_sticker", "set_sticker_disabled", "sticker_record", "list_sticker_records", "sticker_audit_stats", "backfill_one", "backfill_batch", "reset_for_tests"],
    "src/plugins/ai_chat/sticker_annotation.py": ["_judge_sticker", "_sticker_verdict", "_parse_annotation", "parse_sticker_correction", "is_incomplete", "annotation_state"],
    "src/plugins/ai_chat/sticker_catalog.py": ["_derive_short_name", "_unique_names", "catalog_block", "tool_catalog", "sticker_fit_brief", "format_sticker_annotation"],
    "src/plugins/ai_chat/sticker_search.py": ["tokenize", "_bm25_scores", "_rank", "select_sticker"],
    "src/plugins/ai_chat/sticker_wording.py": ["split_sticker_marker", "infer_sticker_query", "wording_needs_fit", "_fit_wording", "accept_fitted_reply"],
    "src/plugins/ai_chat/sticker_messages.py": ["_message_is_sticker_candidate", "_image_segs_from_event", "_scope_key", "send_image"],
    "src/plugins/ai_chat/sticker_storage.py": ["load_items", "save_items", "record_usage", "usage_stats"],
    "src/plugins/ai_chat/sticker_embed.py": ["configured", "index_item", "search_scores", "reset_store"],
    "src/plugins/ai_chat/sticker_audit.py": ["create_audit_app", "mount_sticker_audit"],
    "src/plugins/pixiv_parser/page_clues.py": ["is_fatal_image_error", "fill_ids", "parse_vision_json", "search_queries", "extract_clues"],
    "src/plugins/x_parser/shot.py": ["fill_ids", "parse_vision_json", "find_posts", "format_result"],
    "src/plugins/x_parser/shot_handlers.py": ["handle_shot"],
    "src/plugins/bilibili_parser/parser.py": ["_find_message_refs", "_classify_url", "_fetch_video", "_fetch_dynamic", "_fetch_article", "_fetch_space", "_send_forward"],
    "src/plugins/comment_analysis/client.py": ["VideoRef", "Samples", "find_ref", "get_comments", "get_danmaku", "collect"],
    "src/plugins/comment_analysis/analysis.py": ["RenderResult", "render_result", "grouped_samples", "enough_content", "model_messages", "summarize"],
    "src/plugins/douyin_parser/parser.py": ["_find_urls", "_find_article_share_codes", "_iter_article_share_codes", "_has_douyin", "_resolve_share_url", "_parse_article", "_parse_item", "_fetch_info"],
    "src/plugins/xiaohongshu_parser/parser.py": ["_find_urls", "_extract_initial_state", "_parse_note", "_fetch_note", "_format_info", "_send_forward"],
    "src/plugins/xianyu_parser/parser.py": ["_find_urls", "_extract_item_id", "_resolve_url", "_mtop_call", "_fetch_item", "_format_info", "_send_forward"],
    "src/plugins/steam_monitor/api.py": ["_api_get", "_get_summaries", "_get_owned_games_full", "_get_profile_game_achievements_cached", "_get_profile_equipped_cached", "_download_image"],
    "src/plugins/steam_monitor/card.py": ["_render_card", "_build_card", "_render_notify_background", "_render_notify_card"],
    "src/plugins/steam_monitor/config.py": ["_get_client", "_load_bindings", "_save_bindings", "_load_state", "_save_state", "_load_cache"],
    "src/plugins/steam_monitor/handlers.py": ["_start_polling", "handle_bind", "handle_info", "handle_test_card", "handle_group_status"],
    "src/plugins/bilibili_monitor/handlers.py": ["_poll_once", "_start_polling", "handle_subscribe", "handle_unsubscribe", "handle_list", "handle_test"],
    "src/plugins/twitter_monitor/handlers.py": ["_poll_once", "_start_polling", "handle_subscribe", "handle_unsubscribe", "handle_list", "handle_test"],
    "src/plugins/reminders/handlers.py": ["handle_remind", "handle_my_reminders", "handle_cancel_remind", "handle_natural_remind", "_fire_reminder", "_start_poll"],
    "src/plugins/image_store/handlers.py": ["handle_save", "handle_l", "handle_search_img", "handle_meme", "handle_index_img", "handle_vector_index"],
    "src/plugins/image_store/storage.py": ["_scope_of", "_find_by_id", "_search", "_search_semantic", "_get_image_bytes", "_save_index"],
    "src/plugins/_message_dashboard/web.py": ["create_dashboard_app"],
    "src/plugins/_message_dashboard/store.py": ["MessageStore"],
    "src/plugins/_message_dashboard/media.py": ["allowed_image_url", "MessageContent"],
    "src/plugins/_message_dashboard/sending.py": ["GroupSender"],
    "src/plugins/_message_dashboard/recorder.py": ["_capture", "_refresh_groups", "_maintain", "_start", "_stop"],
    "src/plugins/napcat_launcher/__init__.py": ["_launch_napcat", "_observe_napcat", "_start_napcat", "_on_bot_connect", "_on_bot_disconnect"],
    "src/plugins/oopz_monitor/client.py": ["_handle_voice", "_push_to_groups", "_connect_oopz", "_start_oopz", "_stop_oopz"],
    "src/plugins/xiaoheihe_parser/parser.py": ["_find_refs", "_classify_url", "_resolve_url", "_parse_post_content", "_fetch_post", "_send_forward"],
    "src/plugins/_game_party/handlers.py": ["handle_party_create", "handle_party_join", "handle_party_leave", "handle_party_status", "handle_party_disband", "_cleanup_loop"],
}


def _defined_names(definitions):
    available = {node.name for node in definitions}
    for node in definitions:
        if isinstance(node, ast.ClassDef):
            available.update(
                f"{node.name}.{method.name}" for method in node.body
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
    return available


def _definition_entries(relative, definitions):
    if relative in PREFERRED:
        names = PREFERRED[relative]
        absent = set(names) - _defined_names(definitions)
        if absent:
            raise ValueError(f"不存在的入口：{relative}: {sorted(absent)}")
        return "、".join(f"`{name}`" for name in names)
    # 对一般模块优先列出对外函数，再补内部实现；只列主要入口，完整定义见源文件。
    public = [node.name for node in definitions if not node.name.startswith("_")]
    private = [node.name for node in definitions if node.name.startswith("_")]
    chosen = (public + private)[:6]
    result = "、".join(f"`{name}`" for name in chosen)
    if len(definitions) > len(chosen):
        result += f"；另有 {len(definitions) - len(chosen)} 项模块级定义"
    return result


def _constant_names(tree):
    names = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        names.extend(target.id for target in targets if isinstance(target, ast.Name) and target.id.isupper())
    return names


def entries(path, tree):
    relative = path.relative_to(ROOT).as_posix()
    definitions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    if definitions or relative in PREFERRED:
        return _definition_entries(relative, definitions)
    imports = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level:
            if node.module:
                imports.append(node.module)
            else:
                imports.extend(alias.name for alias in node.names)
    if imports:
        return "从入口导入 " + "、".join(f"`{name}`" for name in dict.fromkeys(imports))
    # 社区包装可能没有本地函数；显示真正调用的加载器，而不是声称没有实现。
    calls = {
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    if "load_community" in calls:
        return "`load_community` 加载社区实现"
    if path.parent == ROOT / "scripts":
        return "模块顶层检查流程；执行前先读源码与参数说明"
    constants = _constant_names(tree)
    if constants:
        selected = constants[:6]
        return "常量 " + "、".join(f"`{name}`" for name in selected) + (" 等" if len(constants) > len(selected) else "")
    return "包说明；实际功能见同组子模块"


def table(paths):
    lines = ["| 文件 | 职责 | 主要函数、类或入口 |", "|---|---|---|"]
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        lines.append(f"| [{path.name}](../{relative}) | {summary(tree)} | {entries(path, tree)} |")
    return lines


FRONTEND = {
    "index.html": ("监控台页面结构、表单与元素 ID；按顺序加载三个浏览器脚本。", "`message-list`、`send-text`、`plugin-list`、`health-panel`；不是函数模块"),
    "app.css": ("页面颜色、间距、布局、附件和健康表格样式，以及手机端响应规则。", "`:root` 配色、`.sidebar`、`.composer`、`.plugin-panel`、`.health-panel`、`@media`"),
    "app.js": ("页面状态、访问验证、群/Bot 筛选、消息轮询、历史翻页和消息绘制。", "`api`、`loadOverview`、`loadMessages`、`messageRow`；`window.dashboard` 提供共享入口"),
    "features.js": ("发送群文字与查询回执、按需展开附件，以及群级/全局插件开关。", "`updateComposer`、`queryReceipt`、`loadContent`、`renderSegments`、插件管理的 `refresh`/`toggle`"),
    "health.js": ("获取并显示插件阶段健康、资源占用、缓存观测和外部服务状态。", "`cacheText`、`refresh`；使用 `window.dashboard.request` 请求后台"),
}
STICKER_FRONTEND = {
    "index.html": ("表情审核页的令牌、筛选、检索和批量补标入口。", "`token`、`filters`、`list`、`batch`"),
    "app.css": ("审核列表、预览卡、表单和窄屏布局。", "卡片与筛选控件样式"),
    "app.js": ("加载列表、延迟获取预览图、释放离屏图片和提交标注。", "`load`、`render`、`showImage`、`releaseImage`、`postBatch`"),
}

# 目录与文件共同确定入口，两个页面都有自己的 app.js。
_FUNCTIONS = {
    ("static", "app.js"): ("api", "loadOverview", "loadMessages", "messageRow"),
    ("static", "features.js"): ("updateComposer", "queryReceipt", "loadContent", "renderSegments", "refresh", "toggle"),
    ("static", "health.js"): ("cacheText", "refresh"),
    ("sticker_audit_static", "app.js"): ("load", "render", "showImage", "releaseImage", "postBatch"),
}
_ELEMENTS = {
    "static": ("message-list", "send-text", "plugin-list", "health-panel"),
    "sticker_audit_static": ("token", "filters", "list", "batch"),
}


def _check_frontend(path):
    source = path.read_text(encoding="utf-8-sig")
    directory = path.parent.name
    if path.suffix == ".js":
        names = re.findall(r"(?:async\s+)?function\s+(\w+)\s*\(", source)
        for name in _FUNCTIONS[directory, path.name]:
            if name not in names:
                raise ValueError(f"前端函数不存在：{path.name}: {name}")
    elif path.suffix == ".html":
        for element in _ELEMENTS[directory]:
            if f'id="{element}"' not in source:
                raise ValueError(f"前端元素不存在：{element}")


def _frontend_table(directory, descriptions):
    files = sorted(path for path in directory.iterdir() if path.suffix in {".html", ".css", ".js"})
    if {path.name for path in files} != set(descriptions):
        raise ValueError(f"前端文件与说明不一致：{directory}")
    lines = ["| 文件 | 职责 | 主要函数或阅读位置 |", "|---|---|---|"]
    for path in files:
        _check_frontend(path)
        description, main = descriptions[path.name]
        relative = path.relative_to(ROOT).as_posix()
        lines.append(f"| [{path.name}](../{relative}) | {description} | {main} |")
    return lines + [""]


def _frontend_sections(dashboard, stickers):
    return [
        "",
        '<a id="dashboard-static"></a>',
        f"## 监控台前端 `{dashboard.parent.name}/static/`",
        "",
        "阅读顺序为 `index.html` → `app.js` → `features.js` / `health.js`，样式在 `app.css`。",
        "浏览器脚本用页面元素 ID 协作，接口由同插件的 `web.py` 提供。",
        "",
    ] + _frontend_table(dashboard, FRONTEND) + [
        '<a id="sticker-static"></a>',
        f"## 表情审核前端 `{stickers.parent.name}/sticker_audit_static/`",
        "",
        "审核接口由 `sticker_audit.py` 提供。两个前端分别管理令牌和图片预览。",
        "",
    ] + _frontend_table(stickers, STICKER_FRONTEND)


# 配套入口位于核心 Python 与浏览器前端范围之外，单独列出，不混入上面的数量。
STARTUP_FILES = [
    ("../deploy/rsshub-server/server.mjs", "rsshub-server/server.mjs",
     "先读取同目录环境配置，再加载 RSSHub 包并监听本机 HTTP；由 rsshub_launcher 启动。",
     "顶层初始化顺序、路由加载与 /_qqbot1/health"),
    ("../deploy/启动QQ机器人.bat", "启动QQ机器人.bat",
     "从工作区进入 qqbot1，检查虚拟环境的 nb.exe 后启动机器人，停止后保留窗口提示。",
     "cd /d、虚拟环境存在性检查、nb.exe run"),
    ("../start_all.bat", "qqbot1/start_all.bat",
     "以批处理所在目录定位项目虚拟环境并运行 NoneBot，外部服务交给 launcher 管理。",
     "%~dp0、cd /d、nb.exe run"),
]


def _startup_section():
    lines = [
        '<a id="startup-files"></a>',
        "## 配套启动文件（另计 3 个）",
        "",
        "这 3 个文件也可作为启动流程的阅读入口，数量单独列出，不改变上面的 Python 和前端计数。",
        "RSSHub 的依赖目录与真实环境配置仍不属于阅读索引范围。",
        "",
        "| 文件 | 职责 | 主要阅读位置 |",
        "|---|---|---|",
    ]
    for destination, label, description, main in STARTUP_FILES:
        if not (DOCS / destination).resolve().is_file():
            raise ValueError("配套入口不存在：" + destination)
        lines.append(f"| [{label}]({destination}) | {description} | `{main}` |")
    lines.append("")
    return lines


def _plugin_tables(groups):
    lines = []
    for directory, paths in groups.items():
        anchor = "plugin-" + directory.name.replace("_", "-")
        label = plugin_label(directory.name.removeprefix("_"))
        lines.append(f"| [{label}](#{anchor}) | {len(paths)} | [README](../src/plugins/{directory.name}/README.md) |")
    for directory, paths in groups.items():
        paths.sort(key=lambda path: (path.name != "__init__.py", path.as_posix()))
        anchor = "plugin-" + directory.name.replace("_", "-")
        label = plugin_label(directory.name.removeprefix("_"))
        lines += [
            "",
            f'<a id="{anchor}"></a>',
            f"### {label}",
            "",
            f"功能与配置：[`{directory.name}/README.md`](../src/plugins/{directory.name}/README.md)。共 {len(paths)} 个 Python 文件。",
            "",
        ] + table(paths)
    return lines


def _validate_links(document):
    # 先核对链接再决定是否写入；发现坏链接时保留现有文档。
    for destination in re.findall(r"\]\(([^)]+)\)", document):
        if destination.startswith("#"):
            continue
        file_part = destination.split("#", 1)[0]
        if not (DOCS / file_part).resolve().is_file():
            raise AssertionError("无效索引链接：" + destination)


def build_index() -> tuple[str, str]:
    """生成索引并核对入口与链接。只读取声明的源码目录，不从导入时启动检查。"""
    plugins = {p.name: p.path for p in iter_plugin_dirs(ROOT / "src/plugins")}
    groups = {path: [] for path in sorted(plugins.values())}
    dashboard = plugins["message_dashboard"] / "static"
    stickers = plugins["ai_chat"] / "sticker_audit_static"
    source_files = sorted(
        path for path in (ROOT / "src").rglob("*.py")
        if "data" not in path.parts and "__pycache__" not in path.parts
    )
    scripts = ROOT / "scripts"
    script_files = sorted([*scripts.glob("*.py"), *(scripts / "patches").glob("*.py")])
    python_tests = len(list((ROOT / "tests").glob("test_*.py")))
    browser_tests = len(list((ROOT / "tests").glob("test_*.cjs")))
    frontend_count = len(FRONTEND) + len(STICKER_FRONTEND)
    top_level = [path for path in source_files if path.parent == ROOT / "src"]
    shared = [path for path in source_files if path.parent == ROOT / "src/bot_core"]
    plugin_files = [path for path in source_files if ROOT / "src/plugins" in path.parents]
    for path in plugin_files:
        directory = ROOT / "src/plugins" / path.relative_to(ROOT / "src/plugins").parts[0]
        groups[directory].append(path)
    if len(top_level) + len(shared) + len(plugin_files) != len(source_files):
        raise ValueError("发现未分组的源码")
    disabled = "、".join(f"`{path.name}`" for path in groups if path.name.startswith("_")) or "无"
    lines = [
        "# 完整源码阅读索引",
        "",
        "先读 [从零开始读代码](CODE_READING.md)，再按下面的职责找到源文件。此索引依据本地",
        "Python 源码的 AST（代码结构）和模块 docstring 整理，仅使用无加载副作用的公共目录表，",
        "不导入业务插件，也不读取密钥、Cookie、聊天历史与图片数据。文件链接都指向本项目真实源码。",
        "",
        f"另列机器人启动入口 `bot.py`。覆盖 **{len(source_files)} 个 `src/` Python 模块、{len(script_files)} 个辅助脚本和 {frontend_count} 个前端文件**，",
        f"其中顶层模块 {len(top_level)} 个、共享模块 {len(shared)} 个、{len(groups)} 个插件目录内模块 {len(plugin_files)} 个。",
        "只列主要函数、类或加载入口；`_` 开头通常表示内部实现，完整定义仍在源文件中。",
        "模块级代码与装饰器可能在导入时注册响应器、启动钩子或读配置；索引中的函数名不是执行记录。",
        "",
        f"本次阅读索引不包含第三方依赖和运行时。{python_tests} 个 Python 测试模块和 {browser_tests} 个前端回归脚本",
        "另见 [测试阅读说明](../tests/README.md)。",
        "",
        "维护：执行 `python scripts/build_source_index.py` 更新此索引；末尾加 `--check` 只核对，不写文件。",
        "",
        "## 快速定位",
        "",
        "- [顶层控制与权限](#top-level)：命令清单、权限、群设置、代理与运行控制。",
        "- [公共模块](#shared-modules)：缓存、资源、后台任务、订阅投递、媒体、存储与外部服务。",
        "- [本地插件](#plugins)：按插件目录逐一列出所有 Python 文件。",
        "- [辅助脚本](#scripts)：检查、诊断、安装与音频准备入口。",
        "- [监控台前端](#dashboard-static)：页面结构、样式、消息、发送与健康面板。",
        "- [表情审核前端](#sticker-static) 提供表情筛选、预览与补标。",
        "- [配套启动文件](#startup-files)：另外列出 3 个批处理/RSSHub 服务入口。",
        "",
        '<a id="top-level"></a>',
        "## 顶层控制与权限",
        "",
    ] + table([ROOT / "bot.py", *top_level]) + [
        "",
        '<a id="shared-modules"></a>',
        "## 公共模块 `src/bot_core/`",
        "",
    ] + table(shared) + [
        "",
        '<a id="plugins"></a>',
        "## 本地插件",
        "",
        "点击插件名查看其模块表，功能、命令和配置另见各插件 README。",
        f"禁用目录为 {disabled}。其他目录是否成功加载需查看运行日志。",
        "",
        "| 插件（英文 ID） | 模块数 | 功能说明 |",
        "|---|---:|---|",
    ]
    lines += _plugin_tables(groups)
    lines += [
        "",
        '<a id="scripts"></a>',
        "## 辅助脚本 `scripts/`",
        "",
        "这些脚本不是日常消息入口。有的脚本会请求真实网站、启动登录浏览器或安装依赖，",
        "执行前先看模块说明和参数；不要把查看脚本当成已经执行检查。",
        "",
    ] + table(script_files)
    lines += _frontend_sections(dashboard, stickers)
    lines += _startup_section()
    document = "\n".join(lines)
    document = re.sub(r'(<a id="[^"]+"></a>)\n(?=#+ )', r"\1\n\n", document)
    _validate_links(document)
    counts = (
        f"1 个启动入口、{len(source_files)} 个源码模块、{len(script_files)} 个辅助脚本、"
        f"{frontend_count} 个前端文件、{len(groups)} 个插件目录"
    )
    return document, counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只核对源码索引，不写文件")
    args = parser.parse_args()
    document, counts = build_index()
    output = DOCS / "SOURCE_INDEX.md"
    # 只读检查不更新任何文件；正常生成也仅在内容变化时写源码索引。
    actual = output.read_text(encoding="utf-8-sig") if output.is_file() else ""
    if args.check:
        if actual != document:
            print("源码索引未同步，请执行 python scripts/build_source_index.py。")
            raise SystemExit(1)
    elif actual != document:
        output.write_bytes(document.replace("\n", "\r\n").encode("utf-8"))
    print(f"源码索引{'核对通过' if args.check else '生成完成'}：{counts}。")


if __name__ == "__main__":
    main()
