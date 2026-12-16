import unittest

from app import COMMON_COMMANDS


class CommonCommandTests(unittest.TestCase):
    def test_one_click_test_uses_validated_reporting_mode(self) -> None:
        commands = dict(COMMON_COMMANDS)

        self.assertEqual(
            commands["一键开始测试"],
            "mmwc stop\nmmwc report points 100\nmmwc start",
        )
        self.assertEqual(commands["配置100帧处理"], "mmwc report points 100")
        self.assertEqual(commands["配置连续处理"], "mmwc report points 0")


if __name__ == "__main__":
    unittest.main()
