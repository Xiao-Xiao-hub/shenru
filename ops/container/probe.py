"""在宿主机验证三组 MCP 监听、法规依据、作业结论和查看端首页。"""
import asyncio
import json
import re
from urllib.request import urlopen

from mcp import ClientSession
from mcp.client.sse import sse_client


async def main():
    checks = {}
    for port in (8901, 8902, 8903):
        async with sse_client(f"http://127.0.0.1:{port}/sse", sse_read_timeout=300) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = [tool.name for tool in (await client.list_tools()).tools]
                checks[port] = {"工具": tools}
                if port == 8901:
                    assert "cite" in tools
                    continue
                if port == 8902:
                    name = "regulation_lookup"
                    args = {"question": "监护人员可以进入有限空间参与作业吗？", "date": "2026-11-17", "queries": ["监护人员不得进入有限空间参与作业"]}
                else:
                    name = "job_check"
                    args = {"job_id": "DEMO-SEWAGE-GAS"}
                response = await client.call_tool(name, args)
                assert not response.isError
                data = json.loads(response.content[0].text)
                if port == 8902:
                    required = "\n".join(data["作答要点"]["必须写"])
                    anchors = sorted(set(re.findall(r"【([^】]+)】", required)))
                    assert anchors and "监护" in required
                    result = {"依据": anchors, "作答要点": data["作答要点"]}
                else:
                    assert data["作业"] == args["job_id"] and data["结论"] == "不得作业"
                    result = {"作业": data["作业"], "结论": data["结论"]}
                checks[port].update({"调用": name, "参数": args, "返回摘要": result})
    with urlopen("http://127.0.0.1:8900/", timeout=10) as page:
        assert page.status == 200 and "慎入" in page.read().decode("utf-8")
        checks[8900] = {"首页状态码": page.status}
    print(json.dumps(checks, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
