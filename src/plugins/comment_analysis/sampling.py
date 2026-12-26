"""在已经取得的有限数据中均匀选样，不把接口顺序的前部当成全部。

这里的均匀选样是按列表位置等距取项，并不是每个时间区间各取一条。
弹幕时间完整时先按时间排序，缺失时保留接口顺序；返回样本数、原总数
和取样说明，供群消息与模型明确交代覆盖范围。
"""
import math


def evenly(items, count):
    """同时覆盖开头和末尾；少于目标数量时保留所有项。"""
    if len(items) <= count:
        return list(items)
    if count <= 0:
        return []
    if count == 1:
        return [items[len(items) // 2]]
    # 把 count 个位置等距映射到 0..末尾下标；整数除法取有效列表下标。
    # count=1 已单独处理，避免除数为零，并选择中间项。
    return [items[index * (len(items) - 1) // (count - 1)] for index in range(count)]


def danmaku_sample(root):
    """提取每条有效文字及其出现时间，返回 (最多五百条样本, 原有效条数, 取样说明)。
    只有全部时间合法时才按时间排序；否则保留列表顺序，避免假装有可靠时间覆盖。
    """
    rows = []
    for item in root.iter("d"):
        text = (item.text or "").strip()[:500]
        if not text:
            continue
        try:
            position = float(item.attrib.get("p", "").split(",")[0])
            if not math.isfinite(position) or position < 0:
                raise ValueError
        except ValueError:
            position = None
        rows.append((position, text))
    timed = bool(rows) and all(position is not None for position, _ in rows)
    if timed:
        rows.sort(key=lambda row: row[0])
    texts = [row[1] for row in evenly(rows, 500)]
    method = "按弹幕出现时间排序后均匀选样" if timed else "时间信息不完整，按接口列表位置均匀选样"
    return texts, len(rows), method
