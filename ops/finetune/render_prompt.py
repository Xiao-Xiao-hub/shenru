"""用 v2.8.5 SDK 的纯提示渲染模块重建平台系统段，验证九份记录里的配置摘要。"""

import argparse
import ast
import json
import subprocess
import sys
import types
import zipfile
from pathlib import Path

import yaml

from .common import PILOT, ROOT, save, sha


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sdk", type=Path, default=ROOT / "dist/nexent-2.8.5/sdk")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    revision = subprocess.check_output(
        ["git", "-C", str(a.sdk), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != "628b53d66c875094eb6fa1ed3b2dff6590bad9e5":
        raise ValueError("需要 Nexent v2.8.5")
    # 仅载入上游纯渲染模块，跳过顶层服务入口及其模型后端依赖。
    for name in (
        "nexent",
        "nexent.core",
        "nexent.core.agents",
        "nexent.core.agents.prompt",
        "nexent.core.agents.context",
    ):
        mod = types.ModuleType(name)
        mod.__path__ = [str(a.sdk.joinpath(*name.split(".")))]
        sys.modules[name] = mod
    from nexent.core.agents.context.models import normalize_context_inputs
    from nexent.core.agents.context.rendering import ContextItemRenderer
    from nexent.core.agents.prompt.bundle import AgentPromptBundle
    from nexent.core.agents.prompt.composer import AgentPromptComposer

    with zipfile.ZipFile(ROOT / "nexent/export/shenru-final-v12.zip") as z:
        agent = json.loads(z.read("agent.json"))["agent_info"]["2"]
    digest = sha(agent["prompt"])
    counts = 0
    for p in sorted((ROOT / "nexent/transcripts/v12-2").glob("*.json")):
        d = json.loads(p.read_text())
        if digest != d["agent_configuration"]["prompt_sha256"]:
            raise ValueError(f"{p.name} 配置提示摘要不同")
        counts += 1
    tools = {
        t["name"]: t | {"inputs": ast.literal_eval(t["inputs"])} for t in agent["tools"]
    }
    skills = []
    for name in agent["skill_names"]:
        header = (ROOT / "skills" / name / "SKILL.md").read_text().split("---", 2)[1]
        skills.append(yaml.safe_load(header))
    composer = AgentPromptComposer(
        AgentPromptBundle.from_resource(role="manager", language="zh")
    )
    items = composer.compose_context_inputs(
        prompt=agent["prompt"],
        tools=tools,
        skills=skills,
        sandbox_workspace_enabled=True,
    )
    messages = ContextItemRenderer().render(
        sorted(normalize_context_inputs(items), key=lambda i: i.layout_key)
    )
    system = "\n\n".join(part["text"] for m in messages for part in m["content"])
    print("平台配置校验份数、渲染字符", counts, len(system))
    if not a.dry_run:
        save(
            PILOT / "nexent_prompt.json",
            {
                "revision": revision,
                "config_sha256": digest,
                "system": system,
                "sha256": sha(system),
            },
        )


if __name__ == "__main__":
    main()
