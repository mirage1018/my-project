"""用户关闭 AI 时使用的空插件。

实现基类全部抽象方法，保证 ``NullAIPlugin()`` 可以被正常实例化
（早期版本漏实现 ``generate_insight``，会导致 TypeError）。
"""
from .base import AIAssistPlugin


class NullAIPlugin(AIAssistPlugin):
    """无外部依赖、立即返回 None 的降级实现。"""

    name = "null"

    def suggest_cleaning_rule(self, column_desc: str):
        return None

    def explain_error(self, error_msg: str, context: str = ""):
        return None

    def is_available(self) -> bool:
        return False

    def generate_insight(self, stats_summary: str, sample_texts=None):
        return None

    def analyze_texts(self, texts, max_items: int = 3):
        return None

    def check_connection(self) -> dict:
        return {"ok": False, "message": "AI 辅助未启用（使用内置规则处理数据）"}
