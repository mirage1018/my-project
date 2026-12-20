"""AI 插件工厂：根据开关状态返回本地 Ollama 插件 / 离线规则引擎 / 二者组合。"""
import os

from .base import AIAssistPlugin
from .null_plugin import NullAIPlugin

# 与本地 Ollama 中已拉取的模型保持一致（`ollama list` 可查看）
DEFAULT_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
DEFAULT_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")


def load_ai_plugin(
    enabled: bool,
    model: str | None = None,
    base_url: str | None = None,
    offline_fallback: bool = False,
    **kwargs,
) -> AIAssistPlugin:
    """根据参数加载 AI 插件。

    - enabled=False：返回 NullAIPlugin，不产生任何外部依赖；
    - enabled=True ：返回 LocalModelPlugin（Ollama）；
    - 再加 offline_fallback=True：返回 FallbackAIPlugin，模型不可用时自动用
      离线规则引擎继续完成任务（需求 3），界面/报告会标注"离线模式"。
    """
    if not enabled:
        return NullAIPlugin()

    plugin: AIAssistPlugin
    try:
        from .local_model_plugin import LocalModelPlugin

        plugin = LocalModelPlugin(
            model=model or DEFAULT_MODEL,
            base_url=base_url or DEFAULT_BASE_URL,
            **kwargs,
        )
    except Exception as e:  # 插件不可用不应拖垮主流程
        print(f"[警告] AI 插件加载失败，已降级为无 AI 模式: {e}")
        plugin = NullAIPlugin()

    if offline_fallback and not isinstance(plugin, NullAIPlugin):
        from .fallback_plugin import wrap_with_fallback

        return wrap_with_fallback(plugin)
    return plugin
