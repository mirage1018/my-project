"""AI 辅助能力的统一接口。

设计约定：
1. 所有方法失败时都必须“安静降级”——返回 None，让数据处理主流程继续；
2. 绝不因为本地模型服务不可用而中断清洗 / 分析 / 导出；
3. 子类通过 ``name`` 标识自身实现，方便日志区分。
"""
from abc import ABC, abstractmethod
from typing import List, Optional


class AIAssistPlugin(ABC):
    """AI 辅助能力接口（本地 Ollama 模型 / 无 AI 降级实现）。"""

    #: 插件名称，用于日志显示
    name = "base"

    # ------------------------------------------------------------------
    # 必选能力：所有插件都必须给出明确实现
    # ------------------------------------------------------------------
    @abstractmethod
    def is_available(self) -> bool:
        """插件是否真正可用（模型服务在线且模型存在 / 依赖已安装）。"""

    @abstractmethod
    def generate_insight(self, stats_summary: str, sample_texts=None) -> Optional[str]:
        """根据统计摘要（可附带样本文本）生成洞察报告；失败返回 None。"""

    @abstractmethod
    def suggest_cleaning_rule(self, column_desc: str) -> Optional[str]:
        """根据列描述生成清洗规则/代码片段；返回 None 表示无建议。"""

    @abstractmethod
    def explain_error(self, error_msg: str, context: str = "") -> Optional[str]:
        """解释数据处理中的异常；返回 None 表示不处理。"""

    # ------------------------------------------------------------------
    # 可选能力：默认不做任何事
    # ------------------------------------------------------------------
    def analyze_texts(self, texts, max_items: int = 3) -> Optional[List[dict]]:
        """逐条抽取“关键词 + 一句话要点”，参与 AI 数据处理；默认不处理。"""
        return None

    def chat(self, prompt: str) -> Optional[str]:
        """通用单轮对话入口；默认不处理。"""
        return None

    #: 当前工作模式（"model" 表示大模型参与，"offline" 表示规则引擎兜底）
    mode = "none"
    #: 是否处于降级状态（界面用来显示"离线模式"）
    degraded = False

    def summarize(self, texts, stats_summary: str = "", max_sentences: int = 5) -> Optional[dict]:
        """生成结构化总结：{"title", "summary", "points", "keywords", "mode"}。

        默认不处理，由具体插件实现；返回 None 时调用方应改用离线规则引擎。
        """
        return None

    def suggest_chart(self, profile: dict, options=None) -> Optional[dict]:
        """根据数据画像建议可视化类型：{"kind": "line|bar|wordcloud|...", "reason"}。

        ``options`` 是当前数据可选的图表类型（见 ``text_tool.charts.alternatives``），
        模型只能在这个范围内挑选。
        """
        return None

    def suggest_wordcloud(self, freq_rows, stats_summary: str = "") -> Optional[dict]:
        """AI 辅助词云：{"title", "keywords": [{"word", "weight"}], "palette"}。"""
        return None

    def check_connection(self) -> dict:
        """连通性自检信息，供 UI 的“测试连接”按钮使用。"""
        return {"ok": False, "message": f"{self.name} 未实现连通性检测"}
