"""B站/X 共用的持久化投递队列。

抓取游标和待发内容在同一个 JSON 原子落盘。逐群确认、按源保序；安静或退订
的目标消费后不补发。网络成功但确认落盘前断电仍可能重发，不能承诺恰好一次。

阅读顺序：enqueue 组装队列 → drain 选择到期目标 → _deliver_target 发送 → update 写入确认。
配置模块提供订阅和状态的读写接口；sender 负责平台消息布局，并在分段成功时调用 ack。
一条 event 是一份待发载荷，targets 是逐群进度；cursor 用于避免重试已确认的分段。
generation 和 target token 用来识别改源、退订再订阅后的新关系，旧事件不会混入新订阅。
"""
import asyncio
import logging
import math
import time
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4
from src.bot_core import health
from src.bot_core.left_group import drop_push_target, is_left_group_error
from src.group_settings_access import should_skip_push
from src.bot_core.subscription_digest import policy as digest_policy, make_payload


class DeliverySkipped(Exception):
    """发送器发现目标已禁用/退订时使用，队列消费该目标且不重试。"""
    pass


class PersistenceError(Exception):
    """确认写盘失败；不能按普通网络失败重试，否则可能重复发送已成功的分段。"""
    pass


def source_key(sub):
    """B站按 uid，X 按 screen_name 得到来源身份；不是一条更新的作品 ID。"""
    return str(sub.get("uid") or sub.get("screen_name") or "").strip().lstrip("@").lower()


# feed_url 的摘要表示来源配置版本；更换订阅地址后，同账号的旧队列不应继续发给新关系。
# 摘要用于身份比对，不把可能含敏感参数的完整地址放进队列键或面板。
def source_generation(sub):
    # 配置中的 feed_url 可能带认证参数，队列只保存摘要。
    return sha256(str(sub.get("feed_url") or "").encode()).hexdigest()


def rotate_target(sub, gid):
    """订阅关系更新时分配新令牌，让同群旧队列目标失效。"""
    sub.setdefault("target_tokens", {})[str(gid)] = uuid4().hex


async def delivery_images(item, config, download, still_current, *, error):
    """同一批图片只解析一次代理。退订就停止，一张下载失败就保留这批的未确认状态。"""
    cfg = config._load_config()
    urls = (item.get("images") or [])[:config._max_images(cfg)]
    if not urls:
        return []
    if not still_current():
        raise DeliverySkipped()
    proxy = config._proxy(cfg)
    images = []
    for url in urls:
        image = await download(url, proxy)
        if not still_current():
            raise DeliverySkipped()
        if not image:
            raise ConnectionError(error)
        images.append(image)
    return images


def _queue_payload(item):
    """只持久化投递需要的字段，并限制单条更新的大小。"""
    payload = {
        key: str(item.get(key) or "")[:12000]
        for key in ("id", "status_id", "text", "link", "author")
    }
    payload["images"] = [str(url)[:2048] for url in (item.get("images") or [])[:12]]
    return payload


def _find_open_digest(events, source, generation, target, now, maximum):
    """从最新到最旧，找同一订阅关系仍可追加的单群摘要。"""
    for event in reversed(events):
        if not event.get("digest") or event.get("sealed"):
            continue
        if event["source"] != source or event["generation"] != generation:
            continue
        if len(event["targets"]) != 1:
            continue
        existing = event["targets"][0]
        if existing["gid"] != target["gid"] or existing["token"] != target["token"]:
            continue
        if existing["done"] or existing["cursor"] or existing["attempts"]:
            continue
        if now < event.get("not_before", 0) and len(event.get("items", [])) < maximum:
            return event
    return None


class SubscriptionQueue:
    """最多保留 256 个事件、1 小时有效期，每个群目标最多尝试三次。

    enqueue 修改调用方传入的 state，调用方需把游标和事件一起保存；
    drain/update/seal 会通过 config 读写状态文件，只有 sender 执行真实群发送。
    """
    ttl = 3600
    limit = 256
    max_attempts = 3

    # config 提供实时配置和状态读写，sender 负责实际 QQ 投递，bot_provider 在发送时取当前在线连接。
    # asyncio.Lock 只串行化本队列的发送轮次，抓取任务仍可以把新事件入队。
    def __init__(self, plugin, config, sender, bot_provider):
        self.plugin, self.config, self.sender = plugin, config, sender
        self.bot_provider, self.lock = bot_provider, asyncio.Lock()

    def enqueue(self, state, sub, items):
        """调用者在推进游标后一次保存 state；这里不单独写文件。"""
        events = state.setdefault("events", [])
        groups = dict.fromkeys(str(g) for g in sub.get("groups", []))
        tokens = sub.get("target_tokens") or {}
        targets = [
            {"gid": gid, "token": tokens.get(gid, ""), "cursor": 0,
             "done": False, "attempts": 0, "next_attempt_at": 0}
            for gid in groups if not should_skip_push(gid, self.plugin)
        ]
        cfg = self.config._load_config()
        if not items or not targets:
            self.prune(state)
            return

        source = source_key(sub)
        if not source:
            raise ValueError("InvalidDeliverySource")
        _validate_targets(targets)
        generation = source_generation(sub)
        policies = {t["gid"]: digest_policy(cfg, t["gid"]) for t in targets}
        has_digest = any(enabled for enabled, _, _ in policies.values())
        for item in items:
            payload = _queue_payload(item)
            if not has_digest:
                # 全部逐条投递时，同一条更新共用载荷，每个群单独确认进度。
                events.append({
                    "id": uuid4().hex, "source": source, "generation": generation,
                    "created_at": time.time(), "item": payload, "targets": deepcopy(targets),
                })
                continue

            for target in targets:
                enabled, window, maximum = policies[target["gid"]]
                now = time.time()
                if enabled:
                    digest = _find_open_digest(events, source, generation, target, now, maximum)
                    if digest is not None:
                        digest["items"].append(deepcopy(payload))
                        continue
                events.append({
                    "id": uuid4().hex, "source": source, "generation": generation,
                    "created_at": now, "item": deepcopy(payload), "items": [deepcopy(payload)],
                    "digest": enabled, "not_before": now + window if enabled else 0,
                    "targets": [deepcopy(target)],
                })
        self.prune(state)

    def prune(self, state):
        """删除已消费/过期事件，容量超限时保留较新的事件，并更新当前积压指标。"""
        live = []
        dropped = 0
        for event in state.get("events", []):
            if all(target["done"] for target in event["targets"]):
                continue
            if time.time() - event["created_at"] < self.ttl:
                live.append(event)
            else:
                dropped += 1
        dropped += max(0, len(live) - self.limit)
        state["events"] = live[-self.limit:]
        if dropped:
            health.record(self.plugin, "expired", ok=False)
            logging.getLogger(__name__).warning("%s 队列丢弃 %s 个过期/超容量事件", self.plugin, dropped)
        self.observe(state)

    def observe(self, state):
        """统计的是未完成的“群目标”，同一事件发三个群会占三个 pending。"""
        targets = [t for e in state.get("events", []) for t in e["targets"] if not t["done"]]
        health.gauge(self.plugin, pending=len(targets), retrying=sum(t["attempts"] > 0 for t in targets))

    # 发送前重读订阅和群开关，同时核对来源版本与群目标令牌；退订再订也不会继承旧积压。
    # 无效或安静目标返回 None，交给 drain 消费并跳过，不解除安静后补发旧消息。
    def current(self, event, target):
        """发送前重读配置；只有目标仍属于同一个有效订阅关系才返回订阅字典。"""
        if time.time() - event["created_at"] >= self.ttl or should_skip_push(target["gid"], self.plugin):
            return None
        cfg = self.config._load_config()
        if not isinstance(cfg, dict) or not isinstance(cfg.get("subscriptions"), list):
            # 读取失败时不知道用户是否退订。保留进度，不消费目标也不计为发送失败。
            raise PersistenceError("UnavailableSubscriptions")
        for sub in self.config._subscriptions(cfg):
            if (source_key(sub) == event["source"] and source_generation(sub) == event["generation"]
                    and target["gid"] in {str(g) for g in sub.get("groups", [])}
                    and (sub.get("target_tokens") or {}).get(target["gid"], "") == target["token"]):
                return sub
        return None

    # 按事件 ID 和群 ID 重读磁盘上的最新状态再修改，避免用发送前旧快照覆盖抓取任务的新入队内容。
    # 写盘失败抛 PersistenceError；已送到 QQ 的分段不能按普通网络失败重新发送。
    def update(self, eid, gid, **changes):
        """按事件/群定位最新状态并写盘；不拿旧内存快照覆盖抓取任务的新入队事件。"""
        state, event = self._find_event(eid)
        target = next((item for item in event["targets"] if item["gid"] == gid), None)
        if target is None:
            raise PersistenceError("MissingConfirmationTarget")
        target.update(changes)
        self._persist(state)
        self.observe(state)

    def _find_event(self, eid):
        try:
            state = self.config._load_state()
        except Exception as exc:
            raise PersistenceError(type(exc).__name__) from exc
        for event in state.get("events", []):
            if event["id"] == eid:
                return state, event
        raise PersistenceError("MissingDeliveryEvent")

    def _persist(self, state):
        try:
            self.config._save_state(state)
        except Exception as exc:
            raise PersistenceError(type(exc).__name__) from exc

    async def drain(self):
        """按入队顺序投递；延迟或待重试的目标只阻塞本轮同源同群的后续事件。"""
        if self.bot_provider() is None:
            return
        async with self.lock:
            state = self.config._load_state()
            # prune 只移除事件；数量变化时才需要把清理结果写回。
            event_count = len(state.get("events", []))
            self.prune(state)
            if len(state["events"]) != event_count:
                self._persist(state)

            blocked = set()
            started_round = time.monotonic()
            attempted = 0
            for event in state["events"]:
                for target in event["targets"]:
                    if attempted >= 16 or time.monotonic() - started_round >= 60:
                        return
                    gid = target["gid"]
                    key = event["source"], gid
                    if target["done"] or key in blocked:
                        continue
                    sub = self.current(event, target)
                    if sub is None:
                        self.update(event["id"], gid, done=True)
                        continue
                    if target["next_attempt_at"] > time.time() or event.get("not_before", 0) > time.time():
                        blocked.add(key)
                        continue

                    # 前一次发送等待期间可能有更新入队，封口后再使用最新载荷。
                    event.update(self.seal(event["id"]))
                    attempted += 1
                    needs_retry = await self._deliver_target(event, gid, sub)
                    if needs_retry:
                        blocked.add(key)

    async def _deliver_target(self, event, gid, sub) -> bool:
        """投递已封口事件给一个群，返回该目标是否仍待重试。"""
        eid = event["id"]
        target = next(entry for entry in event["targets"] if entry["gid"] == gid)

        def ack(cursor):
            # 分段成功立即写盘，写盘失败则中止本轮。
            self.update(eid, gid, cursor=cursor)
            target["cursor"] = cursor

        def still_current():
            return self.current(event, target) is not None

        started = time.monotonic()
        try:
            payload = make_payload(event.get("items") or [event["item"]])
            await self.sender(int(gid), sub, payload, target["cursor"], ack, still_current)
        except DeliverySkipped:
            self.update(eid, gid, done=True)
        except PersistenceError:
            raise
        except Exception as exc:
            return self._record_delivery_failure(eid, target, exc, started)
        else:
            self.update(eid, gid, done=True, attempts=0)
            health.record(self.plugin, "delivery", elapsed=time.monotonic() - started)
        return False

    def _record_delivery_failure(self, eid, target, exc, started) -> bool:
        """记录失败并更新群目标。只有还能重试的目标需要等待退避。"""
        gid = target["gid"]
        logger = logging.getLogger(__name__)
        if is_left_group_error(exc):
            try:
                drop_push_target(gid)
            except Exception:
                logger.exception("%s 群 %s 确认已退群，但摘推送目标失败", self.plugin, gid)
            self.update(eid, gid, done=True)
            logger.warning("%s 群 %s 已不在群内，这条不再重试，并已尝试摘掉推送目标", self.plugin, gid)
            return False

        attempts = target["attempts"] + 1
        needs_retry = attempts < self.max_attempts
        self.update(eid, gid, attempts=attempts, done=not needs_retry,
                    next_attempt_at=time.time() + 60 * 2 ** (attempts - 1))
        health.record(self.plugin, "delivery", ok=False, error=exc, elapsed=time.monotonic() - started)
        logger.warning("%s 群 %s 投递失败，尝试 %s/%s：%s",
                       self.plugin, gid, attempts, self.max_attempts, type(exc).__name__)
        return needs_retry

    # 摘要开始发送前先标记封口并重新取载荷；后到的新更新只能进入下一份摘要。
    # 返回深拷贝，sender 组织消息时不会修改持久化队列的内部数据。
    def seal(self, eid):
        """开始发送前按最新载荷封口，后来的更新将进入下一份摘要。"""
        state, event = self._find_event(eid)
        if not event.get("sealed"):
            event["sealed"] = True
            self._persist(state)
        return deepcopy(event)

    async def run(self):
        """独立发送任务；QQ 上传慢时，抓取任务仍可继续推进并原子入队。"""
        await asyncio.sleep(15)
        while True:
            try:
                await self.drain()
            except Exception as exc:
                health.record(self.plugin, "delivery_worker", ok=False, error=exc)
                logging.getLogger(__name__).warning("%s 投递任务失败：%s", self.plugin, type(exc).__name__)
            else:
                health.record(self.plugin, "delivery_worker")
            await asyncio.sleep(15)


def _timestamp(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _validate_targets(targets: list) -> None:
    if not isinstance(targets, list) or not targets:
        raise ValueError("InvalidDeliveryTargets")
    seen = set()
    for target in targets:
        if not isinstance(target, dict):
            raise ValueError("InvalidDeliveryTarget")
        gid = target.get("gid")
        if not isinstance(gid, str) or not gid.isascii() or not gid.isdecimal() or gid in seen:
            raise ValueError("InvalidDeliveryGroup")
        seen.add(gid)
        if not isinstance(target.get("token"), str) or type(target.get("done")) is not bool:
            raise ValueError("InvalidDeliveryTarget")
        if not _timestamp(target.get("next_attempt_at")):
            raise ValueError("InvalidDeliveryRetry")
        if any(type(target.get(key)) is not int or target[key] < 0 for key in ("attempts", "cursor")):
            raise ValueError("InvalidDeliveryProgress")


def _validate_events(events: list) -> None:
    seen = set()
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("item"), dict):
            raise ValueError("InvalidDeliveryEvent")
        if not all(isinstance(event.get(key), str) and event[key] for key in ("id", "source", "generation")):
            raise ValueError("InvalidDeliveryIdentity")
        if event["id"] in seen:
            raise ValueError("DuplicateDeliveryEvent")
        seen.add(event["id"])
        if not _timestamp(event.get("created_at")) or not _timestamp(event.get("not_before", 0)):
            raise ValueError("InvalidDeliveryTime")
        items = event.get("items", [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError("InvalidDeliveryDigest")
        _validate_targets(event.get("targets"))


# 新队列文件存在就必须正确读取；损坏时停止当前轮询，不能偷偷退回旧游标再群发一次。
# 只有新文件不存在时才从旧状态迁移基线，返回 version、游标表和空 events。
def load_journal(path, legacy_path, state_key):
    """新队列损坏时停止轮询；不能退回旧游标并重复群发。"""
    from src.bot_core.json_store import load_json
    if path.exists():
        data = load_json(path)
        if (not isinstance(data, dict) or not isinstance(data.get(state_key), dict)
                or not isinstance(data.get("events"), list)):
            raise ValueError("InvalidDeliveryJournal")
        _validate_events(data["events"])
        return data
    legacy = load_json(legacy_path) if legacy_path.exists() else {}
    if not isinstance(legacy, dict) or not isinstance(legacy.get(state_key, {}), dict):
        raise ValueError("InvalidLegacyState")
    return {"version": 1, state_key: legacy.get(state_key, {}), "events": []}
