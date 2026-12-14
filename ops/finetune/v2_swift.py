"""对齐 Ollama v0.34.3 原生 Qwen3.5 工具参数渲染。仅在显式加载此插件时生效。"""

import json

from swift.agent_template import agent_template_map
from swift.agent_template.qwen3_coder import Qwen3_5AgentTemplate


class OllamaQwen35(Qwen3_5AgentTemplate):
    @staticmethod
    def _parse_tool_call(content):
        tool = Qwen3_5AgentTemplate._parse_tool_call(content)
        # 只影响工具参数的显示形式，训练文件和工具接口仍保留原始 JSON 类型。
        tool["arguments"] = {
            k: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            if isinstance(v, (list, dict))
            else v
            for k, v in tool["arguments"].items()
        }
        return tool


agent_template_map["qwen3_5"] = OllamaQwen35
