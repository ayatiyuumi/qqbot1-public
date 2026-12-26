"""小黑盒接口的 hkey 请求签名。

小黑盒网页端接口要求带 hkey / nonce / _time 三个参数，否则会返回失败。
本模块把官方网页里的签名算法原样搬过来（纯 Python 实现，无第三方依赖）。

RequestSigner 给小黑盒请求参数补时间、随机数和签名字段。
签名只影响接口请求参数，不负责解析帖子或发送回复；调用位置见 parser.py 的 _fetch_post。
"""

# hashlib：算 md5 摘要；random：生成随机数；time：取时间戳
import hashlib
import random
import time


class RequestSigner:
    """生成小黑盒接口所需的 _time、nonce、hkey 三个签名参数。"""

    # 签名用到的字符表（官方网页 JS 里的常量，长度 36）
    CHAR_TABLE = "AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89"

    def sign_path(self, path: str) -> dict:
        """对某个接口路径生成签名参数，返回 {"hkey": ..., "_time": ..., "nonce": ...}。"""
        now = int(time.time())
        # nonce 是「当前时间戳 + 随机数」的 md5（大写）
        nonce = (
            hashlib.md5((str(now) + str(random.random())).encode()).hexdigest().upper()
        )
        return {
            "hkey": self.ov(path, now + 1, nonce),
            "_time": now,
            "nonce": nonce,
        }

    def ov(self, path: str, timestamp: int, nonce: str) -> str:
        """核心签名函数：把时间戳、路径、nonce 三者交错后算 md5 再加工成 hkey。"""
        # 路径统一成「/xxx/yyy/」这种带首尾斜杠的形式
        normalized_path = "/" + "/".join(part for part in path.split("/") if part) + "/"
        # 三个部分各做一次字符表映射，再按「第 0 位、第 1 位…」交错拼接，只取前 20 位
        interleaved = self.interleave(
            [
                self.av(str(timestamp), -2),
                self.sv(normalized_path),
                self.sv(nonce),
            ]
        )[:20]
        digest = hashlib.md5(interleaved.encode()).hexdigest()
        # 前缀：对 md5 前 5 位做映射；后缀：对后 6 位做「列混合」求和后取模 100
        prefix = self.av(digest[:5], -4)
        suffix = str(
            sum(self.mix_columns([ord(character) for character in digest[-6:]])) % 100
        ).zfill(2)
        return prefix + suffix

    def av(self, text: str, cut: int) -> str:
        """用「截短后的字符表」做一次映射（cut 为负数表示去掉表尾若干字符）。"""
        table = self.CHAR_TABLE[:cut]
        return "".join(table[ord(character) % len(table)] for character in text)

    def sv(self, text: str) -> str:
        """用「完整字符表」做一次映射。"""
        return "".join(
            self.CHAR_TABLE[ord(character) % len(self.CHAR_TABLE)] for character in text
        )

    @staticmethod
    def interleave(parts: list) -> str:
        """把多个字符串按「第 0 位、第 1 位…」交错拼成一个字符串。"""
        result = []
        for index in range(max(len(part) for part in parts)):
            for part in parts:
                if index < len(part):
                    result.append(part[index])
        return "".join(result)

    # ---- 下面是 mix_columns 用到的 AES 列混合简化实现（官方网页 JS 里就是这么算的）----

    # 左移一个二进制位；原最高位为 1 时与 0x1B 异或，再限制到一个字节范围。
    @staticmethod
    def xtime(value: int) -> int:
        return ((value << 1) ^ 27) & 0xFF if value & 128 else value << 1

    # 把 xtime(value) 与原字节异或，供现有签名算法的组合变换复用。
    @classmethod
    def mul3(cls, value: int) -> int:
        return cls.xtime(value) ^ value

    # 按现有调用链先做 xtime，再调用 mul3；保持算法中各步的先后次序。
    @classmethod
    def mul6(cls, value: int) -> int:
        return cls.mul3(cls.xtime(value))

    # 依次组合 xtime、mul3 和 mul6；这里说明实际调用步骤，不只依据方法名推导替代公式。
    @classmethod
    def mul12(cls, value: int) -> int:
        return cls.mul6(cls.mul3(cls.xtime(value)))

    # 对 mul12、mul6、mul3 的结果进行异或，供 mix_columns 组装最终字节。
    @classmethod
    def mul14(cls, value: int) -> int:
        return cls.mul12(value) ^ cls.mul6(value) ^ cls.mul3(value)

    @classmethod
    def mix_columns(cls, column: list) -> list:
        """对 4 个字节做一次 AES 列混合（不足 4 位补 0）。"""
        values = list(column)
        while len(values) < 4:
            values.append(0)
        mixed = [
            cls.mul14(values[0]) ^ cls.mul12(values[1]) ^ cls.mul6(values[2]) ^ cls.mul3(values[3]),
            cls.mul3(values[0]) ^ cls.mul14(values[1]) ^ cls.mul12(values[2]) ^ cls.mul6(values[3]),
            cls.mul6(values[0]) ^ cls.mul3(values[1]) ^ cls.mul14(values[2]) ^ cls.mul12(values[3]),
            cls.mul12(values[0]) ^ cls.mul6(values[1]) ^ cls.mul3(values[2]) ^ cls.mul14(values[3]),
        ]
        if len(values) > 4:
            mixed.extend(values[4:])
        return mixed
