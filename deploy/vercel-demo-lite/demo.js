"use strict";

const byId = id => document.getElementById(id);
const types = { sale: "Sale", repayment: "Repayment", expense: "Expense" };
const money = kobo => {
  const digits = String(kobo).padStart(3, "0");
  return "₦" + digits.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + digits.slice(-2);
};
const date = new Intl.DateTimeFormat("en-NG", {
  timeZone: "Africa/Lagos", dateStyle: "medium", timeStyle: "short",
});
const seed = [
  { type: "sale", amount: 250001, paid: 100000, time: "2026-01-12T08:00:00Z", reference: "DEMO-001" },
  { type: "repayment", amount: 50000, time: "2026-01-12T09:00:00Z", reference: "DEMO-002" },
  { type: "expense", amount: 20000, time: "2026-01-12T10:00:00Z", reference: "DEMO-003" },
];
let records = [...seed];

function totals() {
  const result = { sales: 0, cash: 0, debt: 0, expenses: 0 };
  for (const record of records) {
    if (record.type === "sale") {
      result.sales += record.amount;
      result.cash += record.paid;
      result.debt += record.amount - record.paid;
    } else if (record.type === "repayment") {
      result.cash += record.amount;
      result.debt -= record.amount;
    } else {
      result.expenses += record.amount;
    }
  }
  return result;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function list(id, entries) {
  byId(id).replaceChildren(...entries.map(record => {
    const item = document.createElement("li");
    item.append(element("strong", types[record.type]), element("span", money(record.amount)),
      element("span", record.reference + " · " + date.format(new Date(record.time)), "meta"));
    return item;
  }));
}

function renderReceipt() {
  const record = records.find(item => item.reference === byId("receipt-select").value);
  const details = document.createElement("dl");
  const rows = [
    ["Reference", record.reference], ["Type", types[record.type]],
    ["Lagos date and time", date.format(new Date(record.time))],
    ["Amount", money(record.amount)],
  ];
  if (record.type !== "expense") rows.splice(2, 0, ["Customer", "Musa Demo"]);
  if (record.type === "sale") {
    rows.push(["Paid at sale", money(record.paid)], ["Debt created", money(record.amount - record.paid)]);
  }
  for (const [label, value] of rows) details.append(element("dt", label), element("dd", value));
  byId("receipt").replaceChildren(element("h2", "Demonstration receipt"),
    element("p", "KudiLedger Demo Provision Store"), details,
    element("p", "Fictional record for demonstration only. No real payment recorded."));
}

function render() {
  const { sales, cash, debt, expenses } = totals();
  byId("total-sales").textContent = money(sales);
  byId("cash-received").textContent = money(cash);
  byId("outstanding").textContent = money(debt);
  byId("total-expenses").textContent = money(expenses);
  byId("customer-debt").textContent = money(debt);
  byId("repayment-debt").textContent = money(debt);
  updatePreview(byId("sale-form"), "sale", debt);
  updatePreview(byId("repayment-form"), "repayment", debt);

  const latest = [...records].reverse();
  list("recent", latest.slice(0, 3));
  list("history-records", records);
  list("customer-records", latest.filter(record => record.type !== "expense"));
  const select = byId("receipt-select");
  const previous = select.value;
  select.replaceChildren(...latest.map(record => new Option(
    record.reference + " · " + types[record.type] + " · " + money(record.amount), record.reference)));
  if (records.some(record => record.reference === previous)) select.value = previous;
  renderReceipt();
}

function parseAmount(input) {
  const value = input.trim();
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(value)) return null;
  const [naira, fraction = ""] = value.split(".");
  return Number(naira) * 100 + Number(fraction.padEnd(2, "0"));
}

function readEntry(form, type, debt) {
  const controls = form.elements;
  const amount = parseAmount(controls.amount.value);
  if (!amount) {
    return { field: controls.amount, message: "Enter a positive amount with up to two decimal places." };
  }
  const paid = type === "sale" ? parseAmount(controls.paid.value) : null;
  if (type === "sale" && (paid === null || paid > amount)) {
    return { field: controls.paid, message: "Enter an amount from zero up to the sale total." };
  }
  if (type === "repayment" && amount > debt) {
    return { field: controls.amount, message: "Repayment cannot exceed what the customer owes." };
  }
  return { amount, paid };
}

function updatePreview(form, type, debt) {
  const output = form.querySelector("output");
  if (!output) return;
  const entry = readEntry(form, type, debt);
  const remaining = type === "sale" ? entry.amount - entry.paid : debt - entry.amount;
  const display = entry.field ? "—" : money(remaining);
  if (output.value !== display) output.value = display;
}

function simulate(form, type) {
  const controls = form.elements;
  const error = form.querySelector(".error");
  const fields = [...form.querySelectorAll("input")];
  const submit = form.querySelector("button");
  function clearError() {
    error.textContent = "";
    fields.forEach(field => field.removeAttribute("aria-invalid"));
  }
  function reject(field, message) {
    field.setAttribute("aria-invalid", "true");
    error.textContent = message;
    field.focus();
  }
  fields.forEach(field => field.addEventListener("input", () => {
    clearError();
    submit.disabled = false;
    byId("status").textContent = "";
    updatePreview(form, type, totals().debt);
  }));
  form.addEventListener("reset", () => {
    clearError();
    submit.disabled = false;
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (submit.disabled) return;
    clearError();
    const debt = totals().debt;
    const { amount, paid, field, message } = readEntry(form, type, debt);
    if (field) return reject(field, message);
    if (records.length >= 100) return reject(controls.amount, "Reset the demo to add more records.");
    const reference = "DEMO-" + String(records.length + 1).padStart(3, "0");
    records.push({ type, amount, paid, reference, time: new Date().toISOString() });
    form.reset();
    submit.disabled = true;
    render();
    byId("receipt-select").value = reference;
    renderReceipt();
    byId("status").textContent = type === "repayment"
      ? "Demo repayment recorded. Musa Demo now owes " + money(debt - amount) + ". Reference " + reference + "."
      : types[type] + " simulated. Reference " + reference + ".";
    controls.amount.focus();
  });
}

const sections = [...document.querySelectorAll("main > section")];
function navigate(moveFocus) {
  const section = sections.find(item => "#" + item.id === location.hash) || sections[0];
  sections.forEach(item => { item.hidden = item !== section; });
  for (const link of document.querySelectorAll(".nav a")) {
    if (link.hash === "#" + section.id) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (moveFocus) section.querySelector("h1").focus();
}
simulate(byId("sale-form"), "sale");
simulate(byId("repayment-form"), "repayment");
simulate(byId("expense-form"), "expense");
byId("receipt-select").addEventListener("change", renderReceipt);
byId("print").addEventListener("click", () => window.print());
byId("reset").addEventListener("click", () => {
  records = [...seed];
  document.querySelectorAll("form").forEach(form => form.reset());
  byId("receipt-select").value = "";
  render();
  byId("status").textContent = "Original demo records restored.";
  if (location.hash === "#dashboard") navigate(true);
  else location.hash = "dashboard";
});
document.querySelector(".skip").addEventListener("click", event => {
  event.preventDefault();
  byId("main").focus();
});
window.addEventListener("hashchange", () => navigate(true));
render();
navigate(false);
