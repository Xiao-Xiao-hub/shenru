"use strict";
document.getElementById("print-report")?.addEventListener("click", () => window.print());
document.getElementById("go-back")?.addEventListener("click", () => history.back());
// 提交后把按钮标成“处理中”，避免重复点击；延后一拍再禁用，否则被点的按钮的值不会随表单提交。
document.querySelectorAll('form[method="post"]').forEach(form => form.addEventListener("submit", event => {
  const button = event.submitter;
  setTimeout(() => {
    form.querySelectorAll("button").forEach(el => { el.disabled = true; });
    button?.setAttribute("aria-busy", "true");
  }, 0);
}));
// 从浏览器的前进、后退缓存里回到页面时恢复按钮。
window.addEventListener("pageshow", event => {
  if (!event.persisted) return;
  document.querySelectorAll("button[aria-busy]").forEach(el => el.removeAttribute("aria-busy"));
  document.querySelectorAll('form[method="post"] button').forEach(el => { el.disabled = false; });
});
let closedDetails = [];
window.addEventListener("beforeprint", () => {
  closedDetails = [...document.querySelectorAll("details:not([open])")];
  closedDetails.forEach(el => { el.open = true; });
});
window.addEventListener("afterprint", () => closedDetails.forEach(el => { el.open = false; }));
document.getElementById("select-all")?.addEventListener("change", event => {
  document.querySelectorAll('input[name="selection"]').forEach(el => { el.checked = event.target.checked; });
});
document.getElementById("version-compare")?.addEventListener("submit", event => {
  event.preventDefault();
  const data = new FormData(event.target);
  location.assign(`/versions/${encodeURIComponent(data.get("a"))}/${encodeURIComponent(data.get("b"))}`);
});
document.querySelectorAll(".anchor-popup").forEach(link => link.addEventListener("click", async event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const dialog = document.getElementById("citation-dialog");
  const content = document.getElementById("dialog-content");
  content.textContent = "正在读取材料原文…";
  dialog.showModal();
  try {
    const target = new URL(link.href);
    const response = await fetch(target.pathname);
    if (!response.ok) throw new Error("材料不存在");
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const anchor = page.getElementById(decodeURIComponent(target.hash.slice(1)));
    if (!anchor) throw new Error("锚点不存在");
    content.replaceChildren(anchor.cloneNode(true));
    const source = document.createElement("a");
    source.href = link.href;
    source.textContent = "查看完整资料";
    content.append(source);
  } catch {
    content.textContent = "该处材料原文暂不可用，请打开资料详情核对。";
  }
}));
