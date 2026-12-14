"""验证配置恢复及记录保真，避免重复创建资源或吞掉 SSE 数据。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

OPS = Path(__file__).resolve().parents[1] / "ops/nexent"
sys.path.insert(0, str(OPS))
from setup import Nexent, load_env, prompt_sections, save_missing, agent_revision
from run_checks import parse_sse, project_final_answer
from ask import summarize


def test_environment_override_and_append_only(tmp_path, monkeypatch):
    path = tmp_path / "credentials.env"
    path.write_text('\ufeff# 注释\nTEST_ADDRESS="old"\nPASSWORD=preserve\n', encoding="utf-8")
    monkeypatch.setenv("TEST_ADDRESS", "override")
    values = load_env(path)
    assert values["TEST_ADDRESS"] == "override"
    original = path.read_bytes()
    save_missing(path, values, {"PASSWORD": "do-not-replace", "NEW_KEY": "new"})
    assert path.read_bytes().startswith(original)
    assert load_env(path)["PASSWORD"] == "preserve"
    first = path.read_bytes()
    save_missing(path, values, {"NEW_KEY": "new"})
    assert path.read_bytes() == first


def test_prompt_roundtrip_preserves_every_section(tmp_path):
    path = tmp_path / "prompt.md"
    path.write_text('## 职责（duty）\n\n职责原文。\n\n## 约束（constraint）\n\n不改数值 7 ppm。\n\n## 示例（few-shot）\n\n例：`cite`。\n', encoding="utf-8")
    assert prompt_sections(path) == {"duty": "职责原文。", "constraint": "不改数值 7 ppm。", "few_shot": "例：`cite`。"}
    path.write_text("缺少段落", encoding="utf-8")
    with pytest.raises(ValueError, match="缺少段落"):
        prompt_sections(path)


def test_sse_keeps_multiline_data_and_unparsed_done():
    raw = ': keepalive\r\n\r\ndata: {"type":"tool",\r\ndata: "content":"原文"}\r\n\r\ndata: [DONE]\r\n\r\n'
    assert parse_sse(raw) == [{"type": "tool", "content": "原文"}, {"unparsed_data": "[DONE]"}]


def test_ask_reports_real_calls_and_fails_without_answer():
    record = {"http_status": 200, "events": [
        {"type": "model_output", "content": "print(kg_search('例'))"},
        {"type": "tool", "tool_name": "cite", "tool_arguments": {"anchor_id": "A#1"}, "tool_call_id": "x"},
        {"type": "execution_logs", "tool_name": "cite", "tool_call_id": "x"}],
        "request": {"conversation_id": 9}, "final_answer": "",
        "conversation_readback": {"data": [{"message": [{"role": "assistant", "status": "completed"}]}]}}
    result = summarize(record)
    assert not result["success"]
    assert [c["name"] for c in result["tools"]] == ["cite"]
    record["final_answer"] = "已取得原文。"
    assert summarize(record)["success"]
    record["events"].append({"type": "error", "content": "运行失败"})
    assert not summarize(record)["success"]


@pytest.mark.parametrize("failure", [
    {"type": "max_steps_reached", "content": "达到最大步数"},
    {"type": "final_answer", "content": "模型连续未遵循 Agent 输出协议，本次运行已安全终止。请重试或更换模型。"},
])
def test_ask_rejects_protocol_failure_even_when_persisted_completed(failure):
    record = {"http_status": 200, "events": [failure], "final_answer": "运行终止。",
              "conversation_readback": {"data": [{"message": [{"role": "assistant", "status": "completed"}]}]}}
    assert not summarize(record)["success"]


def test_final_answer_reclassification_and_retry_rollback():
    events = [{"type": "model_attempt_control", "attempt_id": "bad", "phase": "begin"},
              {"type": "model_output_thinking", "step_id": "s", "content": "失败尝试"},
              {"type": "model_attempt_control", "attempt_id": "bad", "phase": "rollback"},
              {"type": "model_output_deep_thinking", "step_id": "s", "content": "不是最终回答"},
              {"type": "model_output_thinking", "step_id": "s", "content": "实际答案"},
              {"type": "final_answer", "step_id": "s", "content": "", "reclassify_step": True,
               "answer_phase": "complete"}]
    assert project_final_answer(events) == "实际答案"
    events += [{"type": "final_answer", "invocation_id": "child", "content": "子任务答案"}]
    assert project_final_answer(events) == "实际答案"


def test_existing_tenant_and_account_are_reused(tmp_path):
    env = tmp_path / "private.env"
    env.write_text("NEXENT_SUPER_ADMIN_EMAIL=admin@example.com\nNEXENT_SUPER_ADMIN_PASSWORD=secret\n", encoding="utf-8")
    client = Nexent(env)
    requests = []

    def handle(request):
        requests.append((request.method, request.url.path))
        if request.url.path == "/user/signin":
            payload = {"data": {"session": {"access_token": "test-token"}, "user": {"id": "user"}}}
        elif request.url.path == "/tenants/tenant-list":
            payload = {"data": [{"tenant_name": "慎入", "tenant_id": "tenant"}]}
        elif request.url.path == "/users/list":
            payload = {"data": [{"username": client.env["SHENRU_ADMIN_EMAIL"], "role": "ADMIN"}]}
        else:
            pytest.fail(f"重复创建或未知请求：{request.url.path}")
        return httpx.Response(200, json=payload)

    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handle))
    client.identity()
    client.identity()
    assert client.tenant_id == "tenant"
    assert requests.count(("POST", "/user/signin")) == 4
    assert ("POST", "/tenants") not in requests
    assert ("POST", "/user/signup") not in requests
    client.client.close()


def test_agent_revision_ignores_audit_but_detects_runtime_changes():
    import copy
    draft = {"prompt": "原文", "max_steps": 12, "version_no": 0,
             "tools": [{"name": "job_check", "enabled": True, "params": [{"name": "detail", "default": "problems"}]}],
             "skills": [{"skill_id": 7, "enabled": True, "config_values": {}}]}
    published = copy.deepcopy(draft)
    published.update(version_no=1, updated_at="另一个时间")
    assert agent_revision(draft) == agent_revision(published)
    published["tools"][0]["params"][0]["default"] = "all"
    assert agent_revision(draft) != agent_revision(published)


def test_b7_skills_and_main_prompt_align_with_default_tools_and_contracts(kg):
    import re
    from conftest import load_job
    from setup import AGENT_TOOLS
    from shenru.api import Service

    root = Path(__file__).resolve().parents[1]
    prompt_path = root / "nexent/prompts/shenru-main.md"
    sections = prompt_sections(prompt_path)
    prompt_text = prompt_path.read_text(encoding="utf-8")
    assert set(sections) == {"duty", "constraint", "few_shot"}

    # 1) 四种结论齐全，且不把“2022年5月”补成“2022-05-01”
    for verdict in ("可作业", "需补证", "不得作业", "无法判断"):
        assert verdict in prompt_text
        assert verdict in (root / "skills/confined-space-permit-check/SKILL.md").read_text(encoding="utf-8")
        assert verdict in (root / "skills/confined-space-permit-check/reference.md").read_text(encoding="utf-8")
    assert "2022-05-01" not in prompt_text and 'date="2022-05"' in sections["few_shot"]
    assert "2022-05-01" not in (root / "skills/confined-space-violation-determination/SKILL.md").read_text(encoding="utf-8")

    # 2) 主提示词与所有 SKILL.md 中的 print(...) 调用示例全部落在默认 9 工具内
    call_pat = re.compile(r"print\(([A-Za-z_][A-Za-z0-9_]*)\(")
    for doc in [prompt_path, *sorted((root / "skills").glob("*/SKILL.md"))]:
        calls = call_pat.findall(doc.read_text(encoding="utf-8"))
        assert set(calls) <= set(AGENT_TOOLS), f"{doc} 示例包含非默认工具：{set(calls) - set(AGENT_TOOLS)}"

    # 3) 法规问答手册注明 13 号令与国标并行适用而非顺次替代；迁移模板不暗示免审或零代码改动
    reg_ref = (root / "skills/confined-space-regulation-qa/reference.md").read_text(encoding="utf-8")
    assert "并行" in reg_ref and "13 号令（2024-01-01 起）→ 国标" not in reg_ref
    transfer = (root / "skills/domain-transfer-template/SKILL.md").read_text(encoding="utf-8")
    assert "人只需要看后两类" not in transfer
    assert "迁移 = 换数据文件，不改程序" not in transfer
    assert "people.guardian" not in transfer
    assert "均不免审" in transfer

    # 4) R-18：登记阶段的 _issues 解析告警贯穿到 job_check 与答复草稿
    jid = load_job(kg, job_id="B7-ISSUE", mutate=lambda f: f.update(_issues=[{"file": "审批表.docx", "reason": "签字栏待人工辨认"}]))
    rep = Service(kg).job_check_plain(jid)
    assert rep["解析告警"] and "材料解析告警" in rep["答复草稿"] and "签字栏待人工辨认" in rep["答复草稿"]


@pytest.mark.skipif(not (Path(__file__).resolve().parents[1] / "docs/讲解手册.md").exists(),
                    reason="答辩讲解手册与 PPT 生成脚本只在研发仓库保留")
def test_b10_four_materials_align_on_e2_e6_confirmation_and_denominators() -> None:
    root = Path(__file__).resolve().parents[1]
    materials = {
        name: (root / name).read_text(encoding="utf-8")
        for name in ("docs/开发设计文档.md", "docs/架构设计.md", "docs/讲解手册.md", "ops/docs/build_pptx.py")
    }
    for name, text in materials.items():
        assert "经人工确认" in text, name
        assert "待队员确认" not in text and "尚未落实" not in text, name
        assert "221/297" in text, name
        for frac in ("137/150", "15/17", "64/75", "110", "4/21"):
            assert frac in text, (name, frac)
    design = materials["docs/开发设计文档.md"]
    for frac in ("185/241", "185/199", "78/150", "22/26", "15/24", "15/22", "24/26", "345", "32/58", "32/78"):
        assert frac in design, frac
