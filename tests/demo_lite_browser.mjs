import assert from "node:assert/strict";

const [port, url] = process.argv.slice(2);
const tabs = await fetch("http://127.0.0.1:" + port + "/json/list").then(response => response.json());
const socket = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});
const pending = new Map();
const observed = [];
let nextId = 0;
socket.addEventListener("message", event => {
  const message = JSON.parse(event.data);
  if (message.method === "Network.requestWillBeSent") observed.push(message.params.request);
  const reply = pending.get(message.id);
  if (!reply) return;
  pending.delete(message.id);
  if (message.error) reply.reject(new Error(message.error.message));
  else reply.resolve(message.result);
});

function cdp(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const result = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  assert(!result.exceptionDetails, expression);
  return result.result.value;
}

async function until(expression) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (await evaluate(expression)) return;
    await new Promise(resolve => setTimeout(resolve, 40));
  }
  assert.fail(expression);
}

async function navigate(section) {
  await evaluate(`location.hash = "${section}"`);
  await until(`!document.getElementById("${section}").hidden`);
}

async function key(name, code) {
  for (const type of ["keyDown", "keyUp"]) {
    await cdp("Input.dispatchKeyEvent", { type, key: name, code: name, windowsVirtualKeyCode: code });
  }
}

try {
  await cdp("Network.enable");
  await cdp("Page.navigate", { url });
  await until('document.getElementById("outstanding")?.textContent === "₦1,000.01"');
  assert.deepEqual(await evaluate(`["total-sales", "cash-received", "outstanding", "total-expenses"].map(
    id => document.getElementById(id).textContent)`), ["₦2,500.01", "₦1,500.00", "₦1,000.01", "₦200.00"]);
  assert.deepEqual(await evaluate(`[...document.querySelectorAll(".metrics span")].map(item => item.textContent)`),
    ["Money customers owe", "Money collected", "Total sales", "Business expenses"]);
  await key("Tab", 9);
  assert.equal(await evaluate("document.activeElement.textContent"), "Skip to content");
  await key("Tab", 9);
  await key("Tab", 9);
  assert.equal(await evaluate("document.activeElement.textContent"), "Customers");
  await key("Enter", 13);
  await until('document.activeElement.id === "customers-title"');
  assert.equal(await evaluate('document.getElementById("customer-debt").textContent'), "₦1,000.01");
  assert.equal(await evaluate('document.querySelectorAll("#customer-records li").length'), 2);

  for (const width of [320, 360, 390, 430, 768, 1440]) {
    await cdp("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false });
    for (const section of ["dashboard", "customers", "sales", "repayments", "expenses", "receipts", "history"]) {
      await navigate(section);
      assert(await evaluate(`innerWidth === ${width} && document.documentElement.scrollWidth <= innerWidth &&
        document.querySelector(".nav [aria-current='page']").getBoundingClientRect().height >= 44`),
      "Overflow or navigation target at " + width + " in " + section);
    }
  }

  await cdp("Emulation.setDeviceMetricsOverride", { width: 320, height: 900, deviceScaleFactor: 1, mobile: false });
  await evaluate('document.documentElement.style.fontSize = "200%"');
  assert.equal(await evaluate("getComputedStyle(document.documentElement).fontSize"), "32px");
  for (const section of ["dashboard", "customers", "sales", "repayments", "expenses", "receipts", "history"]) {
    await navigate(section);
    assert(await evaluate("document.documentElement.scrollWidth <= innerWidth"), "Text zoom overflow in " + section);
  }
  await evaluate('document.documentElement.style.removeProperty("font-size")');

  await navigate("sales");
  assert.equal(await evaluate(`{
    const total = document.getElementById("sale-amount");
    total.value = "1.02";
    total.dispatchEvent(new Event("input"));
    document.getElementById("sale-debt-preview").value;
  }`), "₦1.02", "Zero initial payment previews the full debt");
  await evaluate(`{
    const form = document.getElementById("sale-form");
    form.elements.amount.value = "<img src=x>";
    form.requestSubmit();
  }`);
  assert(await evaluate('!!document.querySelector("#sale-form [aria-invalid=true]") && !document.querySelector("img")'));
  for (const invalid of ["-1", "1.001", "1e2", "0"]) {
    assert(await evaluate(`{
      const form = document.getElementById("sale-form");
      form.elements.amount.value = ${JSON.stringify(invalid)};
      form.requestSubmit();
      !!form.querySelector("[aria-invalid=true]");
    }`));
  }
  await evaluate(`{
    const form = document.getElementById("sale-form");
    form.elements.amount.value = "1.02";
    form.elements.paid.value = "1.03";
    form.requestSubmit();
  }`);
  assert.equal(await evaluate("document.activeElement.id"), "sale-paid");
  assert.equal(await evaluate('document.getElementById("sale-amount").value'), "1.02");
  await evaluate(`{
    const form = document.getElementById("sale-form");
    form.elements.paid.value = "0.01";
    form.elements.paid.dispatchEvent(new Event("input"));
  }`);
  assert.equal(await evaluate('document.getElementById("sale-debt-preview").value'), "₦1.01");
  await evaluate(`{
    const form = document.getElementById("sale-form");
    const submit = form.querySelector("button");
    submit.click();
    submit.click();
    form.dispatchEvent(new Event("submit", { cancelable: true }));
  }`);
  assert.equal(await evaluate('document.querySelectorAll("#history-records li").length'), 4);
  assert.equal(await evaluate('document.getElementById("outstanding").textContent'), "₦1,001.02");

  await navigate("repayments");
  await evaluate(`{
    const form = document.getElementById("repayment-form");
    form.elements.amount.value = "1001.03";
    form.requestSubmit();
  }`);
  assert.match(await evaluate('document.querySelector("#repayment-form .error").textContent'), /exceed/);
  assert.equal(await evaluate('document.getElementById("repayment-amount").value'), "1001.03");
  assert.equal(await evaluate('document.getElementById("repayment-preview").value'), "—");
  await evaluate(`{
    const form = document.getElementById("repayment-form");
    form.elements.amount.value = "0.02";
    form.elements.amount.dispatchEvent(new Event("input"));
  }`);
  assert.equal(await evaluate('document.getElementById("repayment-preview").value'), "₦1,001.00");
  await evaluate(`{
    const form = document.getElementById("repayment-form");
    form.requestSubmit();
  }`);
  assert.match(await evaluate('document.getElementById("status").textContent'), /Musa Demo now owes ₦1,001.00/);
  await navigate("expenses");
  await evaluate(`{
    const form = document.getElementById("expense-form");
    form.elements.amount.value = "0.03";
    form.requestSubmit();
  }`);
  assert.deepEqual(await evaluate(`["total-sales", "cash-received", "outstanding", "total-expenses"].map(
    id => document.getElementById(id).textContent)`), ["₦2,501.03", "₦1,500.03", "₦1,001.00", "₦200.03"]);
  assert.deepEqual(await evaluate(`[...document.querySelectorAll("#history-records .meta")].map(
    item => item.textContent.split(" ")[0])`), ["DEMO-001", "DEMO-002", "DEMO-003", "DEMO-004", "DEMO-005", "DEMO-006"]);

  await navigate("receipts");
  await evaluate(`{
    const select = document.getElementById("receipt-select");
    select.value = "DEMO-004";
    select.dispatchEvent(new Event("change"));
    window.print = () => { window.printTriggered = true; };
    document.getElementById("print").click();
  }`);
  const receipt = await evaluate('document.getElementById("receipt").innerText');
  for (const item of ["Demonstration receipt", "DEMO-004", "₦1.02", "₦0.01", "₦1.01", "Musa Demo", "Lagos"]) {
    assert(receipt.includes(item), item);
  }
  assert(await evaluate("window.printTriggered"));
  await cdp("Emulation.setEmulatedMedia", { media: "print" });
  assert(await evaluate(`getComputedStyle(document.getElementById("receipt")).display !== "none" &&
    getComputedStyle(document.getElementById("print")).display === "none"`));
  await cdp("Emulation.setEmulatedMedia", { media: "screen" });

  await evaluate('document.getElementById("reset").click()');
  await until('!document.getElementById("dashboard").hidden && document.activeElement.id === "dashboard-title"');
  assert.equal(await evaluate('document.querySelectorAll("#history-records li").length'), 3);
  await navigate("expenses");
  await evaluate(`{
    const form = document.getElementById("expense-form");
    form.elements.amount.value = "1.00";
    form.requestSubmit();
  }`);
  assert.equal(await evaluate('document.getElementById("total-expenses").textContent'), "₦201.00");
  await cdp("Page.reload");
  await until('document.getElementById("total-expenses")?.textContent === "₦200.00"');
  assert(await evaluate("!localStorage.length && !sessionStorage.length && !document.cookie"));
  assert(await evaluate("indexedDB.databases().then(entries => entries.length === 0)"));
  assert(observed.length >= 3);
  for (const request of observed) {
    assert.equal(request.method, "GET");
    assert([url, url + "demo.js", url + "demo.css", url + "favicon.ico"].includes(request.url), request.url);
  }
} finally {
  socket.close();
}
