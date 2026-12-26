"""监控台发送流程：检查 Bot/群、发送纯文字、保存结果。测试时注入假 Bot。

主线：先持久化发送请求编号 → 核对在线 Bot 和目标群 → 调用 QQ 接口 → 保存回执。
同一编号只允许同一份内容；已占位的编号直接查回执，避免重复发言。
发送超时只能说明结果未知，不能断定 QQ 没收到，因此不能自动重新发送。
"""

import asyncio
import logging

from nonebot.adapters.onebot.v11 import ActionFailed

from src.bot_core.qq_ids import is_canonical_qq_number

_LOG = logging.getLogger(__name__)


class GroupSender:
    def __init__(self, store, bots_provider):
        self.store = store
        self.bots_provider = bots_provider

    async def _reserve(self, request_id: str, bot_id: str, group_id: str, text: str):
        """在调用 QQ 接口前完成占位。即使取消也等待落盘并记录状态。"""
        # to_thread 被取消时，SQLite 线程仍会继续运行。保护占位任务，取消请求后
        # 等它确认落盘，再记为失败；否则会留下永远显示“正在发送”的 pending 回执。
        reservation = asyncio.create_task(asyncio.to_thread(
            self.store.reserve_send, request_id, bot_id, group_id, text,
        ))
        try:
            return await asyncio.shield(reservation)
        except asyncio.CancelledError:
            cleanup = asyncio.create_task(self._finish_cancelled_reservation(reservation, request_id))
            while True:
                try:
                    # 停机与连接断开可能连续取消同一个请求；收尾不能跟着取消，
                    # 也不能放任它成为无人等待的任务。保存完成后再传播原始取消。
                    await asyncio.shield(cleanup)
                    break
                except asyncio.CancelledError:
                    # 事件循环关闭时可能把收尾任务也取消。已取消的子任务无法
                    # 再等出结果，必须退出；否则 shield 会立即抛错而形成死循环。
                    if cleanup.cancelled():
                        raise
                    continue
            raise

    # 输入 request_id 标识一次逻辑发送，bot_id/group_id 明确目标，text 始终构造成纯文字消息段。
    # 先持久化发送占位，再核对在线 Bot 与群成员关系，最后发送并记录 QQ 返回的消息 ID。
    # 超时/连接中断可能是已送达但未收到回执，保留编号标记未知；重复查询不会重新发送。
    async def send(self, request_id: str, bot_id: str, group_id: str, text: str):
        """同一请求编号只发送一次：先保存占位，再验证目标、调用QQ、记录回执。
        dispatch_started 区分“确定没发送”与“发送结果未知”，后者不能自动重发。"""
        created, receipt = await self._reserve(request_id, bot_id, group_id, text)
        if not created:
            return receipt
        group_name = ""
        # 取消发生在调用 QQ 发送接口之后时，结果才可能是“已经送达”。
        dispatch_started = False
        try:
            if not is_canonical_qq_number(bot_id) or not is_canonical_qq_number(group_id):
                return await self._finish(request_id, "failed", "目标账号或群号格式不正确，本次未发送。")
            bot = self.bots_provider().get(bot_id)
            if bot is None:
                return await self._finish(request_id, "failed", "该 Bot 当前离线，请连接后再发送。")
            # 使用当前群列表，避免仅凭历史数据库向已经退出的群发送。
            try:
                groups = await asyncio.wait_for(bot.get_group_list(), timeout=8)
                group = next((
                    item for item in groups
                    if isinstance(item, dict) and str(item.get("group_id")) == group_id
                ), None)
            except Exception:
                return await self._finish(request_id, "failed", "无法确认 Bot 的群列表，本次未发送，请稍后重试。")
            if group is None:
                return await self._finish(request_id, "failed", "该 Bot 当前不在目标群中，本次未发送。")
            group_name = str(group.get("group_name") or group_id)
            dispatch_started = True
            # 显式使用 text 消息段，用户输入的 [CQ:...] 也只会作为文字发送。
            result = await asyncio.wait_for(bot.call_api(
                "send_group_msg", group_id=int(group_id),
                message=[{"type": "text", "data": {"text": text}}],
            ), timeout=15)
            message_id = result.get("message_id") if isinstance(result, dict) else None
            # OneBot 允许负编号和长整数文本。布尔值、浮点数或空值不能确认送达。
            mid = str(message_id).strip() if type(message_id) in (int, str) else ""
            digits = mid.removeprefix("-")
            if not digits.isascii() or not digits.isdecimal():
                return await self._finish(request_id, "unknown", "QQ 未返回消息 ID，结果未确认，请先查看目标群。", group_name=group_name)
            return await self._finish(request_id, "sent", "QQ 接口已确认发送。", mid, group_name)
        except ActionFailed:
            return await self._finish(request_id, "failed", "QQ 拒绝了发送，请检查 Bot 是否被禁言或受到发送限制。", group_name=group_name)
        except asyncio.CancelledError:
            # 任务取消也要留下一条回执，前端才能据此决定是否检查目标群。
            await self._finish(request_id, "unknown" if dispatch_started else "failed",
                               "发送过程被中断，请先查看目标群再决定是否重发。", group_name=group_name)
            raise
        except Exception as exc:
            # 超时不等于没有送达，不能自动重试；也不把原始错误/凭证/消息正文暴露到日志。
            if not dispatch_started:
                _LOG.warning("监控台发送准备失败：%s", type(exc).__name__)
                return await self._finish(request_id, "failed", "检查目标群失败，本次未发送。")
            _LOG.warning("监控台发送结果未确认：%s", type(exc).__name__)
            return await self._finish(request_id, "unknown", "发送结果未确认，请先查看目标群，系统不会自动重发。", group_name=group_name)

    async def _finish_cancelled_reservation(self, reservation, request_id):
        """等待占位线程结束，只结束当前任务新建的回执。"""
        created, _ = await reservation
        if created:
            # 相同编号的重复请求被取消时，不能改掉另一个任务正在发送或已成功的回执。
            await self._finish(request_id, "failed", "发送在准备阶段被中断，本次未发送。")

    # SQLite 是同步操作，放入线程避免阻塞事件循环；回执落盘失败继续交给调用层处理。
    async def _finish(self, *args, **kwargs):
        # SQLite 写盘放在线程里，避免慢磁盘阻塞其他群消息的事件循环。
        return await asyncio.to_thread(self.store.finish_send, *args, **kwargs)
