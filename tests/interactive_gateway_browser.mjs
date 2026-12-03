import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const [debugPort, appUrl] = process.argv.slice(2);
const { email, password } = JSON.parse(readFileSync(0, "utf8"));
const tabs = await fetch("http://127.0.0.1:" + debugPort + "/json/list").then(r => r.json());
const socket = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});
const replies = new Map();
let nextId = 0;
socket.addEventListener("message", event => {
  const info = JSON.parse(event.data);
  const pending = replies.get(info.id);
  if (!pending) return;
  replies.delete(info.id);
  info.error ? pending.reject(new Error("Browser operation failed")) : pending.resolve(info.result);
});
function cdp(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    replies.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const result = await cdp("Runtime.evaluate", { expression, returnByValue: true });
  assert(!result.exceptionDetails, "Browser script failed");
  return result.result.value;
}
async function until(expression, label) {
  for (let i = 0; i < 100; i++) {
    if (await evaluate(expression)) return;
    await new Promise(resolve => setTimeout(resolve, 70));
  }
  assert.fail(label);
}

try {
  await cdp("Page.navigate", { url: appUrl + "#reset=" + "a".repeat(43) });
  await until('document.readyState === "complete" && !!document.getElementById("account-link-form")', "App did not load");
  assert(await evaluate('!location.hash && !document.getElementById("account-link-form").hidden'));
  await evaluate('document.querySelector("#account-link-form .auth-back").click()');
  await evaluate('document.getElementById("email").value=' + JSON.stringify(email) +
    ';document.getElementById("password").value=' + JSON.stringify(password) +
    ';document.getElementById("login-form").requestSubmit()');
  await until('!document.getElementById("dashboard").hidden && document.body.innerText.includes("1,000.01")',
    "Dashboard login and report did not complete");
  for (const width of [320, 360, 390, 430, 768, 1440]) {
    await cdp("Emulation.setDeviceMetricsOverride", { width, height: 960, deviceScaleFactor: 1, mobile: false });
    for (const view of ["overview", "customers", "sales", "repayments", "expenses", "receipts", "recovery"]) {
      assert(await evaluate(`(() => {
        const button = document.querySelector(".nav [data-open='${view}']");
        button.click();
        return !document.querySelector("[data-screen='${view}']").hidden &&
          document.documentElement.scrollWidth <= innerWidth &&
          button.getBoundingClientRect().height >= 32;
      })()`), "Navigation, touch target or overflow at " + width + " " + view);
    }
  }
  await evaluate('document.querySelector(".nav [data-open=sales]").click()');
  assert(await evaluate('document.querySelector("#sale-form").elements.customer_id.options.length === 2'));
  await evaluate(`(() => {
    document.querySelector(".nav [data-open=receipts]").click();
    const form = document.getElementById("receipt-search");
    form.elements.kind.value = "sale";
    form.elements.reference.value = "DEMO-SALE-1";
    form.requestSubmit();
  })()`);
  await until('!document.getElementById("receipt-panel").hidden && document.getElementById("receipt-details").textContent.includes("2,500.01")',
    "Receipt did not render through the gateway");
  assert(await evaluate('!document.getElementById("receipt-print").disabled'));
} finally {
  socket.close();
}
