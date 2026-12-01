import { clearBenchmark, renderBenchmark } from "./dashboard-charts.js";

const el = (id) => document.getElementById(id);
const form = el("compare-form");
const prefixes = { pgvector: "pg", qdrant: "qd" };
let controller;

async function request(path, options = {}) {
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(payload.detail) ? payload.detail.map((v) => v.msg).join(" / ") : payload.detail;
    throw new Error(detail || "요청에 실패했습니다.");
  }
  return payload;
}

function cell(row, value, numeric = false) {
  const td = document.createElement("td");
  td.textContent = value;
  if (numeric) td.className = "numeric";
  row.append(td);
  return td;
}

function clearComparison() {
  for (const prefix of Object.values(prefixes)) {
    el(`${prefix}-time`).textContent = "—";
    el(`${prefix}-count`).textContent = "—";
    el(`${prefix}-error`).hidden = true;
    el(`${prefix}-detail`).hidden = true;
  }
  el("comparison-results").replaceChildren();
  el("result-count").textContent = "";
  el("result-message").hidden = false;
}

function showComparison(payload, conditions) {
  const products = new Map();
  let succeeded = 0;
  for (const entry of payload.results) {
    const prefix = prefixes[entry.engine];
    if (entry.error) {
      el(`${prefix}-error`).textContent = entry.error;
      el(`${prefix}-error`).hidden = false;
      continue;
    }
    succeeded++;
    const result = entry.result;
    el(`${prefix}-time`).textContent = result.timings.search_ms.toFixed(1);
    el(`${prefix}-count`).textContent = result.items.length;
    el(`${prefix}-detail`).hidden = false;
    el(`${prefix}-detail-text`).textContent = `엔진 요청 ${result.timings.search_ms.toFixed(2)} ms · 상품 조회 포함 ${result.timings.total_ms.toFixed(2)} ms${result.unavailable_count ? ` · 조회 불가 ${result.unavailable_count}개` : ""}`;
    result.items.forEach((item, index) => {
      if (!products.has(item.product_id)) products.set(item.product_id, { item });
      products.get(item.product_id)[entry.engine] = { rank: index + 1, score: item.score };
    });
  }
  const rows = [...products.values()].sort((a, b) => Math.min(a.pgvector?.rank ?? Infinity, a.qdrant?.rank ?? Infinity) - Math.min(b.pgvector?.rank ?? Infinity, b.qdrant?.rank ?? Infinity) || a.item.product_id - b.item.product_id);
  for (const product of rows) {
    const row = document.createElement("tr");
    const name = cell(row, "");
    const link = document.createElement("a");
    link.className = "product-link";
    link.textContent = product.item.name;
    link.href = `/catalog?product_id=${product.item.product_id}`;
    name.append(link);
    const id = document.createElement("span");
    id.className = "product-id";
    id.textContent = `#${product.item.product_id}`;
    name.append(id);
    for (const engine of ["pgvector", "qdrant"]) {
      cell(row, product[engine]?.rank ?? "—", true);
      cell(row, product[engine] ? product[engine].score.toFixed(4) : "—", true);
    }
    el("comparison-results").append(row);
  }
  const common = rows.filter((r) => r.pgvector && r.qdrant).length;
  el("result-count").textContent = succeeded === 2 ? `공통 ${common}개 · 전체 ${rows.length}개` : `조회 성공한 엔진의 결과 ${rows.length}개`;
  el("result-message").textContent = succeeded ? "조건에 맞는 검색 결과가 없습니다." : "두 엔진을 조회하지 못했습니다.";
  el("result-message").hidden = rows.length > 0;
  el("compare-message").textContent = `${payload.mode === "ann" ? "근사 검색" : "정확 검색"} · 현재 조건으로 5회 측정 완료 · 카드에는 마지막 검색 시간을 표시합니다.`;
  renderBenchmark(payload, conditions);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  controller?.abort();
  const current = new AbortController();
  controller = current;
  const data = new FormData(form);
  const query = data.get("query").trim();
  if (!query) { el("query").setCustomValidity("검색어를 입력하세요."); el("query").reportValidity(); return; }
  const body = { query, mode: data.get("mode"), k: 10, ef_search: 100 };
  if (data.get("max_price")) body.max_price = Math.round(Number(data.get("max_price")) * 100);
  if (data.get("category").trim()) body.category = data.get("category").trim();
  if (data.get("in_stock")) body.in_stock = data.get("in_stock") === "true";
  clearComparison();
  clearBenchmark("현재 검색 조건으로 반복 측정 중입니다.");
  el("result-message").textContent = "검색 중입니다.";
  el("compare-message").textContent = "현재 검색 조건으로 두 엔진을 5회 측정하고 있습니다. 첫 검색은 모델 준비에 시간이 걸릴 수 있습니다.";
  el("compare-button").disabled = true;
  for (const control of form.elements) control.disabled = true;
  el("compare-button").textContent = "비교 중…";
  form.setAttribute("aria-busy", "true");
  try {
    const payload = await request("/api/search/compare", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: current.signal });
    if (!current.signal.aborted) showComparison(payload, Object.fromEntries(data));
  } catch (error) {
    if (!current.signal.aborted) { el("compare-message").textContent = error.message; el("result-message").textContent = "검색 결과를 불러오지 못했습니다."; clearBenchmark("측정을 완료하지 못했습니다. 다시 실행하세요."); }
  } finally {
    if (controller === current) { for (const control of form.elements) control.disabled = false; el("compare-button").textContent = "비교 실행"; form.removeAttribute("aria-busy"); }
  }
});
el("query").addEventListener("input", () => el("query").setCustomValidity(""));
