"""单个启动钩子抛错时，后面的钩子仍会执行。"""
import unittest

from src.bot_core.lifespan_guard import run_hooks_isolated


class LifespanGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_hook_failure_does_not_stop_the_next(self):
        seen = []

        def broken():
            seen.append("broken")
            raise RuntimeError("plugin startup")

        async def later():
            seen.append("later")

        await run_hooks_isolated([broken, later])
        self.assertEqual(seen, ["broken", "later"])
