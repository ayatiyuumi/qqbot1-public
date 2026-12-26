"""把同一来源的多条订阅更新整理成一份摘要。

policy 从调用方的普通配置得出 (是否合并, 等待窗口秒数, 每份最多条数)；
make_payload 把已选中的载荷合成简短文字、详情链接和每条一张图片。
本模块只处理内存数据；入队时机、群权限、发送确认由 subscription_queue 管理。
"""


def policy(cfg, gid):
    """默认开启短时合并；每群可以通过管理员命令恢复逐条发送。"""
    groups = cfg.get("digest_groups") or {}
    enabled = groups.get(str(gid), True) if isinstance(groups, dict) else True
    def integer(key, default, minimum, maximum):
        # 配置无效时用默认值，数字过大/过小时夹到允许范围内。
        try:
            return min(maximum, max(minimum, int(cfg.get(key, default))))
        except (TypeError, ValueError, OverflowError):
            return default
    return bool(enabled), integer("digest_window_seconds", 60, 0, 300), integer("digest_max_items", 8, 2, 10)


def make_payload(items):
    """摘要只取每条一张图，并保留详情链接；单条仍使用完整的原发送流程。"""
    # 单条原样返回，平台发送器因此仍可沿用完整正文和全部原有图片布局。
    if len(items) == 1:
        return items[0]
    rows, images = [], []
    for index, item in enumerate(items, 1):
        text = " ".join(str(item.get("text") or "（查看原文）").split())
        rows.append(f"{index}. {text[:160]}{'…' if len(text) > 160 else ''}")
        if item.get("link"):
            rows.append(str(item["link"]))
        if item.get("images"):
            images.append(item["images"][0])
    return {"text": f"最近 {len(items)} 条更新\n\n" + "\n".join(rows),
            "author": items[-1].get("author") or "", "link": "", "images": images,
            "digest_count": len(items)}
