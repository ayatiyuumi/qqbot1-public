"""抽签插件安装时使用的兼容配置，负责校验签文、主题和资源路径。"""

# Adapted from nonebot-plugin-fortune 0.4.12, Copyright (c) 2022 KafCoppelia.
# MIT license and permission notice: see THIRD_PARTY_NOTICES.md in the project root.

import json
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, List, Union

from nonebot import get_driver
from nonebot.log import logger
from pydantic.v1 import BaseModel, Extra, root_validator

from .download import ResourceError, download_resource

"""
	抽签主题对应表，第一键值为“抽签设置”或“主题列表”展示的主题名称
	Key-Value: 主题资源文件夹名-主题别名
"""
FortuneThemesDict: Dict[str, List[str]] = {
    "random": ["随机"],
    "amazing_grace": ["奇异恩典"],
    "arknights": ["明日方舟", "方舟", "arknights", "鹰角", "Arknights", "舟游"],
    "asoul": ["Asoul", "asoul", "a手", "A手", "as", "As"],
    "azure": ["碧蓝航线", "碧蓝", "azure", "Azure"],
    "dc4": ["dc4", "DC4", "Dc4"],
    "einstein": ["爱因斯坦携爱敬上", "爱因斯坦", "einstein", "Einstein"],
    "genshin": ["原神", "Genshin Impact", "genshin", "Genshin", "op", "原批"],
    "granblue_fantasy": ["碧蓝幻想", "Granblue Fantasy", "granblue fantasy", "幻想"],
    "hololive": ["Hololive", "hololive", "Vtb", "vtb", "管人", "Holo", "holo", "管人痴"],
    "hoshizora": ["星空列车与白的旅行", "星空列车"],
    "liqingge": ["李清歌", "清歌"],
    "onmyoji": ["阴阳师", "yys", "Yys", "痒痒鼠"],
    "pcr": ["PCR", "公主链接", "公主连结", "Pcr", "pcr"],
    "pretty_derby": ["赛马娘", "马", "马娘", "赛马"],
    "punishing": ["战双", "战双帕弥什"],
    "sakura": ["樱色之云绯色之恋", "樱云之恋", "樱云绯恋", "樱云"],
    "summer_pockets": ["夏日口袋", "夏兜", "sp", "SP"],
    "sweet_illusion": ["灵感满溢的甜蜜创想", "甜蜜一家人", "富婆妹"],
    "touhou": ["东方", "touhou", "Touhou", "车万"],
    "touhou_lostword": ["东方归言录", "东方lostword", "touhou lostword"],
    "touhou_old": ["旧东方", "旧版东方", "老东方", "老版东方", "经典东方"],
    "warship_girls_r": ["战舰少女R", "舰r", "舰R", "wsgr", "WSGR", "战舰少女r"],
}


class PluginConfig(BaseModel, extra=Extra.ignore):
    fortune_path: Path = Path(__file__).parent / "resource"
    # Default off: local copywriting/themes are enough; raw.fgit.ml often fails in CN.
    fortune_auto_update: bool = False


class ThemesFlagConfig(BaseModel, extra=Extra.ignore):
    """
    Switches of themes only valid in random divination.
    Make sure NOT ALL FALSE!
    """

    amazing_grace_flag: bool = True
    arknights_flag: bool = True
    asoul_flag: bool = True
    azure_flag: bool = True
    dc4_flag: bool = True
    einstein_flag: bool = True
    genshin_flag: bool = True
    granblue_fantasy_flag: bool = True
    hololive_flag: bool = True
    hoshizora_flag: bool = True
    liqingge_flag: bool = True
    onmyoji_flag: bool = True
    pcr_flag: bool = True
    pretty_derby_flag: bool = True
    punishing_flag: bool = True
    sakura_flag: bool = True
    summer_pockets_flag: bool = True
    sweet_illusion_flag: bool = True
    touhou_flag: bool = True
    touhou_lostword_flag: bool = True
    touhou_old_flag: bool = True
    warship_girls_r_flag: bool = True

    @root_validator
    def check_all_disabled(cls, values: dict) -> dict:
        """随机抽签至少需要启用一个主题。"""
        if not any(values.values()):
            raise ValueError("Fortune themes ALL disabled! Please check!")
        return values


class FortuneConfig(PluginConfig, ThemesFlagConfig):
    pass


class DateTimeEncoder(json.JSONEncoder):
    def default(self, obj) -> Union[str, Any]:
        if isinstance(obj, datetime):
            return obj.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(obj, date):
            return obj.strftime("%Y-%m-%d")

        return json.JSONEncoder.default(self, obj)


driver = get_driver()
fortune_config: PluginConfig = PluginConfig.parse_obj(driver.config.dict())
themes_flag_config: ThemesFlagConfig = ThemesFlagConfig.parse_obj(driver.config.dict())


def _write_json(path: Path, data: dict) -> None:
    """这个补丁会安装进第三方包，写入不能依赖项目的导入路径。"""
    content = json.dumps(data, ensure_ascii=False, indent=4, cls=DateTimeEncoder)
    stream = NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


async def _check_resources(folder: Path) -> None:
    fonts = folder / "font"
    fonts.mkdir(parents=True, exist_ok=True)
    for font in ("Mamelon.otf", "sakura.ttf"):
        if not (fonts / font).exists():
            raise ResourceError(f"Resource {font} is missing! Please check!")

    copywriting = folder / "fortune" / "copywriting.json"
    copywriting.parent.mkdir(parents=True, exist_ok=True)
    if fortune_config.fortune_auto_update or not copywriting.exists():
        downloaded = await download_resource(copywriting, "copywriting.json", "fortune")
        if not downloaded and not copywriting.exists():
            raise ResourceError("Resource copywriting.json is missing! Please check!")


def _migrate_data(path: Path) -> None:
    """旧版本用 is_divined 表示当天是否抽过签。新格式已就绪时无需重复写盘。"""
    if not path.exists():
        _write_json(path, {})
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    for group in data.values():
        if not group:
            continue
        for record in group.values():
            for key in ("nickname", "gid", "uid"):
                if key in record:
                    del record[key]
                    changed = True
            if "is_divined" in record:
                record["last_sign_date"] = date.today() if record.pop("is_divined") else 0
                changed = True
    if changed:
        _write_json(path, data)


def group_rules_transfer(fortune_setting_dir: Path, group_rules_dir: Path) -> bool:
    """兼容旧版本的群主题。空字典也表示已经设置过群主题字段。"""
    data = json.loads(fortune_setting_dir.read_text(encoding="utf-8"))
    rules = data.get("group_rule")
    _write_json(group_rules_dir, rules if rules is not None else {})
    return rules is not None


def specific_rules_transfer(fortune_setting_dir: Path, specific_rules_dir: Path) -> bool:
    """旧版指定签底没有条目时，允许使用空配置或已启用的自动更新。"""
    data = json.loads(fortune_setting_dir.read_text(encoding="utf-8"))
    rules = data.get("specific_rule")
    _write_json(specific_rules_dir, rules or {})
    return bool(rules)


async def _prepare_rules(folder: Path) -> None:
    legacy = folder / "fortune_setting.json"
    groups = folder / "group_rules.json"
    specific = folder / "specific_rules.json"
    if not groups.exists():
        if legacy.exists():
            group_rules_transfer(legacy, groups)
        else:
            _write_json(groups, {})
    if specific.exists():
        return
    if legacy.exists() and specific_rules_transfer(legacy, specific):
        # 新规则文件存在后不会重复迁移，旧设置仍保留作恢复依据。
        logger.info("已从旧版抽签设置迁移指定签底规则")
        return
    if fortune_config.fortune_auto_update and await download_resource(specific, "specific_rules.json"):
        return
    _write_json(specific, {})


@driver.on_startup
async def fortune_check() -> None:
    folder = fortune_config.fortune_path
    await _check_resources(folder)
    _migrate_data(folder / "fortune_data.json")
    await _prepare_rules(folder)
