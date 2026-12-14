"""逐项比较导出配置、SDK重渲染和九份运行记录。不会将回放题干送入制数流程。"""

import argparse
import json
import subprocess
import sys
import zipfile

from .common import PILOT, ROOT, save, sha
from .v1_sources import OUT


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    exported = ROOT / "nexent/export/shenru-final-v12.zip"
    with zipfile.ZipFile(exported) as z:
        agent = json.loads(z.read("agent.json"))["agent_info"]["2"]
    snapshot = json.loads((PILOT / "nexent_prompt.json").read_text())
    code = ROOT / "dist/nexent-2.8.5/sdk/nexent/core/agents/core_agent.py"
    assert 'observation = "Execution logs:\\n" + code_output.logs' in code.read_text()
    local = (ROOT / "nexent/prompts/shenru-main.md").read_text().replace("\r\n", "\n")
    crlf = sha(local.replace("\n", "\r\n"))
    original = (PILOT / "nexent_prompt.json").read_bytes()
    # render_prompt 对 SDK commit 做硬校验。用独立进程避免覆盖本进程模块路径。
    subprocess.run(
        [sys.executable, "-m", "ops.finetune.render_prompt"], cwd=ROOT, check=True
    )
    assert original == (PILOT / "nexent_prompt.json").read_bytes()
    fields = [
        "agent_id",
        "model_ids",
        "max_steps",
        "requested_output_tokens",
        "context_policy",
        "model_params_override",
    ]
    out = []
    for p in sorted((ROOT / "nexent/transcripts/v12-2").glob("*.json")):
        d = json.loads(p.read_text())
        c = d["agent_configuration"]
        checks = {k: c[k] == agent[k] for k in fields}
        checks.update(
            导出业务提示=sha(agent["prompt"]) == c["prompt_sha256"],
            部署提示文件CRLF=crlf == d["environment"]["prompt_sha256"],
        )
        assert all(checks.values())
        types = [e["type"] for e in d["events"]]
        out.append(
            {
                "文件": p.name,
                "逐项相等": checks,
                "无历史轮次": not d["request"]["history"],
                "解析事件": types.count("parse"),
                "工具事件": types.count("tool"),
                "观察事件": types.count("execution_logs"),
                "最终回答事件": types.count("final_answer"),
            }
        )
    save(
        OUT / "nexent_alignment.json",
        {
            "SDK提交": snapshot["revision"],
            "系统字符": len(snapshot["system"]),
            "系统SHA256": sha(snapshot["system"]),
            "业务提示SHA256": sha(agent["prompt"]),
            "部署提示文件CRLF摘要": crlf,
            "工具数": len(agent["tools"]),
            "技能": agent["skill_names"],
            "九题": out,
            "仍无法核实": [
                "线上拼装并最终发送给模型的完整 system 消息没有逐字节请求原包",
                "上线的临时沙箱说明、运行时环境与动态上下文在历史请求中的最终顺序、空白与分段",
                "历史模型使用 low；数据与目标部署依人工决定关闭思考",
            ],
        },
    )
    print("可比配置字段与九份记录一致，SDK重渲染与已保存快照逐字节一致")


if __name__ == "__main__":
    main()
