"""人设文件的读取与切换，不加载聊天插件。

正文放在 ``ai_chat/personas/<id>.txt``。文件名即人设 ID。以下划线开头的
``.txt`` 不进切换列表，也不注入模型。
``persona_state.json`` 记住全局当前项和按群覆盖。旧版 ``persona.txt`` 只在
``personas/`` 里没有可选人设时作为回退。

这里只读写文件，不注册命令、不请求模型。调用方传入 ``ai_chat`` 插件目录。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .json_store import atomic_write_json, load_json


SHARED_PREFIX = "_"
STATE_NAME = "persona_state.json"
PERSONAS_DIRNAME = "personas"
LEGACY_NAME = "persona.txt"
DEFAULT_SELF_NAME = "千花"
_NAME_TOKEN = "{name}"

_bound_dir: Path | None = None
_request_group: ContextVar[int | None] = ContextVar("persona_request_group", default=None)


@dataclass(frozen=True)
class PersonaFile:
    """一份可选人设：id 是文件名去掉 .txt，name 来自文件头或回退成 id。"""

    id: str
    name: str
    path: Path
    self_name: str = ""


# plugin_dir 是 ai_chat 插件目录，不是 personas 子目录。
def personas_dir(plugin_dir: Path) -> Path:
    """人设正文所在目录。"""
    return plugin_dir / PERSONAS_DIRNAME


def state_path(plugin_dir: Path) -> Path:
    """全局当前项与按群覆盖的状态文件。"""
    return plugin_dir / STATE_NAME


def legacy_path(plugin_dir: Path) -> Path:
    """旧版单文件人设，仅在目录为空时读取。"""
    return plugin_dir / LEGACY_NAME


# 允许字母数字、下划线、连字符和中文；不能以下划线开头，那种文件不注入。
def is_persona_id(value: str) -> bool:
    """判断字符串能不能当人设 ID 用。"""
    if not value or value.startswith(SHARED_PREFIX):
        return False
    for char in value:
        if char.isalnum() or char in "_-" or "\u4e00" <= char <= "\u9fff":
            continue
        return False
    return True


# 文件头里的「# 名称：」「# 自称：」只给人看和命令显示用；注入模型时会去掉全部 # 注释行。
def parse_persona_text(raw: str) -> tuple[str, str]:
    """从人设文件原文拆出显示名和注入正文。"""
    name, _self_name, body = parse_persona_fields(raw)
    return name, body


def parse_persona_fields(raw: str) -> tuple[str, str, str]:
    """从人设文件原文拆出显示名、自称短名和注入正文。"""
    name = ""
    self_name = ""
    body_lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            marker = stripped[1:].strip()
            label, sep, rest = _split_header(marker)
            if sep and label in {"名称", "name"} and rest:
                name = rest
            elif sep and label in {"自称", "self", "self_name", "简称"} and rest:
                self_name = rest
            continue
        body_lines.append(line)
    return name, self_name, "\n".join(body_lines).strip()


def guess_self_name(display_name: str) -> str:
    """没有「# 自称：」时，从显示名收一个口头自称。"""
    name = (display_name or "").strip()
    if not name:
        return DEFAULT_SELF_NAME
    if len(name) >= 4 and all("\u4e00" <= char <= "\u9fff" for char in name):
        return name[-2:]
    return name


def _split_header(marker: str) -> tuple[str, str, str]:
    """把「名称：千花」拆成标签和值；没有冒号则整段当标签。"""
    for sep in ("：", ":"):
        if sep in marker:
            label, rest = marker.split(sep, 1)
            return label.strip().casefold(), sep, rest.strip()
    return marker.strip().casefold(), "", ""


# 读不到或不是 .txt 时跳过这一份，不让坏文件挡住其它人设。
def read_persona_file(path: Path) -> PersonaFile | None:
    """读取一份人设文件的元数据和正文头。"""
    if path.suffix.casefold() != ".txt" or path.name.startswith(SHARED_PREFIX):
        return None
    persona_id = path.stem.strip()
    if not is_persona_id(persona_id):
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    name, self_name, body = parse_persona_fields(raw)
    if not body:
        return None
    display = name or persona_id
    return PersonaFile(
        id=persona_id,
        name=display,
        path=path,
        self_name=self_name or guess_self_name(display),
    )


def list_personas(plugin_dir: Path) -> list[PersonaFile]:
    """列出可切换的人设，按 ID 排序。目录不存在时返回空列表。"""
    folder = personas_dir(plugin_dir)
    if not folder.is_dir():
        return []
    items: list[PersonaFile] = []
    for path in folder.iterdir():
        if not path.is_file():
            continue
        item = read_persona_file(path)
        if item is not None:
            items.append(item)
    items.sort(key=lambda item: item.id.casefold())
    return items


def find_persona(plugin_dir: Path, query: str) -> PersonaFile | None:
    """按 ID 或显示名查找人设；大小写不敏感，重名时优先精确 ID。"""
    needle = query.strip()
    if not needle:
        return None
    items = list_personas(plugin_dir)
    lowered = needle.casefold()
    for item in items:
        if item.id.casefold() == lowered:
            return item
    named = [item for item in items if item.name.casefold() == lowered]
    if len(named) == 1:
        return named[0]
    return None


# 状态损坏时按「没有覆盖」处理，避免一次坏 JSON 让所有对话失去人设。
def load_state(plugin_dir: Path) -> dict[str, Any]:
    """读取切换状态；缺文件或格式不对时返回空的默认结构。"""
    path = state_path(plugin_dir)
    if not path.exists():
        return {"active": "", "groups": {}}
    try:
        data = load_json(path)
    except Exception:
        return {"active": "", "groups": {}}
    if not isinstance(data, dict):
        return {"active": "", "groups": {}}
    active = data.get("active")
    groups = data.get("groups")
    return {
        "active": active.strip() if isinstance(active, str) else "",
        "groups": {
            str(group_id): str(persona_id).strip()
            for group_id, persona_id in groups.items()
            if isinstance(groups, dict) and str(persona_id).strip()
        } if isinstance(groups, dict) else {},
    }


def save_state(plugin_dir: Path, state: dict[str, Any]) -> None:
    """把当前项和按群覆盖写回状态文件。"""
    payload = {
        "active": str(state.get("active") or "").strip(),
        "groups": {
            str(group_id): str(persona_id).strip()
            for group_id, persona_id in dict(state.get("groups") or {}).items()
            if str(persona_id).strip()
        },
    }
    atomic_write_json(state_path(plugin_dir), payload)


def _available_ids(plugin_dir: Path) -> dict[str, PersonaFile]:
    return {item.id.casefold(): item for item in list_personas(plugin_dir)}


def active_persona(plugin_dir: Path, group_id: int | None = None) -> PersonaFile | None:
    """当前生效的人设：本群覆盖优先于全局当前项，再回退到目录里的第一份。"""
    items = _available_ids(plugin_dir)
    if not items:
        return None
    state = load_state(plugin_dir)
    if group_id is not None:
        override = state["groups"].get(str(group_id), "")
        found = items.get(override.casefold())
        if found is not None:
            return found
    active = state["active"]
    found = items.get(active.casefold())
    if found is not None:
        return found
    ordered = list_personas(plugin_dir)
    return ordered[0] if ordered else None


def _read_legacy(plugin_dir: Path) -> str:
    path = legacy_path(plugin_dir)
    try:
        if path.exists():
            _, body = parse_persona_text(path.read_text(encoding="utf-8"))
            if body:
                return body
    except OSError:
        return ""
    return ""


def load_persona_text(
    plugin_dir: Path,
    group_id: int | None = None,
    *,
    fallback: str = "",
) -> str:
    """只读当前人设正文。没有可选人设时回退旧文件或 fallback。"""
    current = active_persona(plugin_dir, group_id)
    if current is None:
        legacy = _read_legacy(plugin_dir)
        return legacy or fallback
    try:
        raw = current.path.read_text(encoding="utf-8")
    except OSError:
        return fallback
    _, body = parse_persona_text(raw)
    return body or fallback


def set_global_persona(plugin_dir: Path, query: str) -> PersonaFile:
    """把全局当前人设改成 query 对应的那一份。找不到会抛 ValueError。"""
    item = find_persona(plugin_dir, query)
    if item is None:
        raise ValueError(f"没有叫 {query} 的人设")
    state = load_state(plugin_dir)
    state["active"] = item.id
    save_state(plugin_dir, state)
    return item


def set_group_persona(plugin_dir: Path, group_id: int, query: str) -> PersonaFile:
    """给一个群单独指定人设。找不到会抛 ValueError。"""
    item = find_persona(plugin_dir, query)
    if item is None:
        raise ValueError(f"没有叫 {query} 的人设")
    state = load_state(plugin_dir)
    groups = dict(state["groups"])
    groups[str(group_id)] = item.id
    state["groups"] = groups
    save_state(plugin_dir, state)
    return item


def bind_plugin_dir(path: Path | None) -> Path | None:
    """绑定人设目录，供随机话术读取当前自称。返回之前绑定的目录。"""
    global _bound_dir
    previous = _bound_dir
    _bound_dir = path
    return previous


def set_request_group(group_id: int | None) -> Token:
    """记下当前这条消息所在的群，供同一次处理里的随机话术使用。"""
    return _request_group.set(group_id)


def request_group_id() -> int | None:
    """当前请求里记下的群号；私聊或后台任务为空。"""
    return _request_group.get()


def current_self_name(group_id: int | None = None) -> str:
    """当前生效人设的口头自称；未绑定目录时回退默认短名。"""
    if group_id is None:
        group_id = request_group_id()
    if _bound_dir is None:
        return DEFAULT_SELF_NAME
    item = active_persona(_bound_dir, group_id)
    if item is None:
        return DEFAULT_SELF_NAME
    return item.self_name or guess_self_name(item.name) or DEFAULT_SELF_NAME


def fill_self_name(text: str, *, group_id: int | None = None) -> str:
    """把话术里的 {name} 换成当前自称；旧稿里写死的「千花」一并替换。"""
    name = current_self_name(group_id)
    filled = (text or "").replace(_NAME_TOKEN, name)
    if name != DEFAULT_SELF_NAME:
        filled = filled.replace(DEFAULT_SELF_NAME, name)
    return filled


def clear_group_persona(plugin_dir: Path, group_id: int) -> bool:
    """去掉本群覆盖，之后跟随全局当前项。返回是否确实删掉过覆盖。"""
    state = load_state(plugin_dir)
    groups = dict(state["groups"])
    removed = groups.pop(str(group_id), None) is not None
    if removed:
        state["groups"] = groups
        save_state(plugin_dir, state)
    return removed
