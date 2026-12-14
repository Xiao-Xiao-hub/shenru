"use strict";

const chatForm = document.getElementById("chat-form");
const questionBox = document.getElementById("question");
const chatLog = document.getElementById("chat-log");
const newChat = document.getElementById("new-chat");
const sendButton = chatForm.querySelector("button");
const turns = [];
const toolNames = {
  regulation_lookup: "查询法规", cite: "查阅原文", kg_search: "检索知识图谱",
  job_check: "核查作业", job_ingest_files: "读取作业材料", explain: "追溯依据",
  violation_determine: "认定违法情形", feedback_submit: "提交反馈", update_apply: "处理知识更新"
};

function append(parent, tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  parent.append(node);
  return node;
}

function showTool(parent, event) {
  const details = append(parent, "details");
  append(details, "summary", toolNames[event.name] || event.name, "chev");
  append(details, "code", event.name);
  append(details, "pre", JSON.stringify({参数: event.args, 结果: event.result}, null, 2));
}

function showAnswer(answer, event) {
  answer.className = "chat-answer";
  // 仅最终正文由服务端渲染并过滤。问题、流式片段和工具数据始终作为纯文本。
  if (event.html) answer.innerHTML = event.html;
  else answer.textContent = event.text;
  if (event.links?.length) {
    const sources = append(answer, "div", "查看依据", "chat-links");
    for (const link of event.links) {
      append(sources, "a", link.label).href = link.url;
    }
  }
  for (const link of answer.querySelectorAll("a")) {
    link.target = "_blank";
    link.rel = "noopener";
  }
}

async function* chatEvents(question) {
  const response = await fetch("/chat", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({question, history: turns})
  });
  if (!response.ok || !response.body) {
    throw new Error("对话服务暂时不可用，请检查慎入是否已启动。");
  }
  // 浏览器分块可能正好落在中文字符或事件分隔符中间。
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) throw new Error("连接提前结束，请检查慎入和 Ollama 是否仍在运行。");
      buffer += value;
      const events = buffer.split(/\r?\n\r?\n/);
      buffer = events.pop();
      for (const item of events) {
        if (item.startsWith("data:")) yield JSON.parse(item.slice(5));
      }
    }
  } finally {
    reader.releaseLock();
  }
}

newChat.addEventListener("click", () => {
  turns.length = 0;
  chatLog.replaceChildren();
  chatForm.reset();
  questionBox.focus();
});

questionBox.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!sendButton.disabled) chatForm.requestSubmit();
  }
});

chatForm.addEventListener("submit", async event => {
  event.preventDefault();
  const question = questionBox.value.trim();
  if (!question || sendButton.disabled) return;
  sendButton.disabled = newChat.disabled = true;
  questionBox.value = "";
  const turn = append(chatLog, "article");
  append(turn, "h2", "你");
  append(turn, "p", question, "chat-plain");
  append(turn, "h2", "慎入");
  const tools = append(turn, "div", "", "chat-tools");
  const answer = append(turn, "div", "", "chat-plain");
  const status = append(turn, "div", "正在查询，首次加载模型可能需要一些时间…", "muted");
  status.setAttribute("role", "status");
  turn.scrollIntoView({block: "nearest"});
  try {
    for await (const item of chatEvents(question)) {
      if (item.type === "tool") {
        showTool(tools, item);
        status.textContent = "正在整理依据…";
      } else if (item.type === "delta") {
        status.textContent = "正在回答…";
        answer.append(item.text);
      } else if (item.type === "done") {
        showAnswer(answer, item);
        turns.push({role: "user", content: question}, {role: "assistant", content: item.text});
        status.remove();
        break;
      } else if (item.type === "error") {
        throw new Error(item.text);
      }
    }
  } catch (error) {
    status.className = "chat-error";
    status.textContent = error instanceof TypeError || error instanceof SyntaxError
      ? "未能完整接收回答，请检查慎入和 Ollama 是否正常运行后重试。" : error.message;
    if (!questionBox.value) questionBox.value = question;
  } finally {
    sendButton.disabled = newChat.disabled = false;
  }
});
