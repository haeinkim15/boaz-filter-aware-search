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

function showComparison(payload) {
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
  el("compare-message").textContent = `1회 측정 · ${payload.mode === "ann" ? "근사 검색" : "정확 검색"} · 공통 인코딩 ${payload.encode_ms.toFixed(1)} ms · 실행 순서 ${payload.execution_order.join(" → ")}. 반복 실험 결과는 아래 벤치마크에서 확인합니다.`;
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
  el("result-message").textContent = "검색 중입니다.";
  el("compare-message").textContent = "두 엔진을 조회하고 있습니다. 첫 검색은 모델 준비에 시간이 걸릴 수 있습니다.";
  el("compare-button").disabled = true;
  for (const control of form.elements) control.disabled = true;
  el("compare-button").textContent = "비교 중…";
  form.setAttribute("aria-busy", "true");
  try {
    const payload = await request("/api/search/compare", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: current.signal });
    if (!current.signal.aborted) showComparison(payload);
  } catch (error) {
    if (!current.signal.aborted) { el("compare-message").textContent = error.message; el("result-message").textContent = "검색 결과를 불러오지 못했습니다."; }
  } finally {
    if (controller === current) { for (const control of form.elements) control.disabled = false; el("compare-button").textContent = "비교 실행"; form.removeAttribute("aria-busy"); }
  }
});
el("query").addEventListener("input", () => el("query").setCustomValidity(""));

let benchmark;
let benchmarkRequest;
const ns = "http://www.w3.org/2000/svg";
const percent = (value) => `${Number((value * 100).toFixed(2))}%`;

function svgNode(tag, attrs, text) {
  const node = document.createElementNS(ns, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function drawChart(target, metrics, field, title, bar) {
  target.replaceChildren();
  const available = metrics.filter((m) => m[field] !== null);
  if (!available.length) {
    const empty = document.createElement("p"); empty.className = "empty"; empty.textContent = "측정 결과 없음"; target.append(empty); return;
  }
  const levels = [...new Set(metrics.map((m) => m.target_selectivity))].sort((a, b) => b - a);
  const width = 560, height = 245, left = 48, right = 12, top = 35, bottom = 40;
  const chartWidth = width - left - right, chartHeight = height - top - bottom;
  const max = bar ? Math.max(1, ...available.map((m) => m[field])) * 1.15 : 1;
  const x = (index) => left + chartWidth * (index + .5) / levels.length;
  const y = (value) => top + chartHeight * (1 - value / max);
  const svg = svgNode("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `${title} 비교 그래프. 아래 측정값 표에서 수치를 확인할 수 있습니다.` });
  svg.append(svgNode("title", {}, title));
  for (let tick = 0; tick <= 4; tick++) {
    const value = max * tick / 4;
    svg.append(svgNode("line", { x1: left, x2: width - right, y1: y(value), y2: y(value), stroke: "#e9e9eb", "stroke-width": 1 }));
    svg.append(svgNode("text", { x: left - 9, y: y(value) + 4, "text-anchor": "end", fill: "#777", "font-size": 11 }, bar ? value.toFixed(max < 10 ? 1 : 0) : percent(value)));
  }
  levels.forEach((level, index) => svg.append(svgNode("text", { x: x(index), y: height - 17, "text-anchor": "middle", fill: "#666", "font-size": 11 }, percent(level))));
  svg.append(svgNode("text", { x: width / 2, y: height - 1, "text-anchor": "middle", fill: "#777", "font-size": 10 }, "목표 선택도"));
  ["pgvector", "qdrant"].forEach((engine, engineIndex) => {
    const color = engineIndex ? "#a5a5aa" : "#292929";
    const legendX = width - 190 + engineIndex * 100;
    svg.append(svgNode("line", { x1: legendX, x2: legendX + 17, y1: 12, y2: 12, stroke: color, "stroke-width": 3, ...(engineIndex && !bar ? { "stroke-dasharray": "4 3" } : {}) }));
    svg.append(svgNode("text", { x: legendX + 23, y: 16, fill: "#444", "font-size": 11 }, engine === "qdrant" ? "Qdrant" : engine));
    let previous;
    levels.forEach((level, index) => {
      const metric = available.find((m) => m.engine === engine && m.target_selectivity === level);
      if (!metric) { previous = undefined; return; }
      const value = metric[field];
      if (bar) {
        const barWidth = Math.min(28, chartWidth / levels.length / 3);
        const rect = svgNode("rect", { x: x(index) + (engineIndex ? 2 : -barWidth - 2), y: y(value), width: barWidth, height: Math.max(0, chartHeight * value / max), fill: color, rx: 1 });
        rect.append(svgNode("title", {}, `${engine} · 목표 ${percent(level)} · 실제 ${percent(metric.actual_selectivity)} · ${value.toFixed(2)} ms`)); svg.append(rect);
      } else {
        if (previous) svg.append(svgNode("line", { x1: previous.x, y1: previous.y, x2: x(index), y2: y(value), stroke: color, "stroke-width": 2, ...(engineIndex ? { "stroke-dasharray": "5 4" } : {}) }));
        const point = svgNode("circle", { cx: x(index), cy: y(value), r: 3.5, fill: color });
        point.append(svgNode("title", {}, `${engine} · 목표 ${percent(level)} · ${percent(value)}`)); svg.append(point);
        previous = { x: x(index), y: y(value) };
      }
    });
  });
  target.append(svg);
}

function renderBenchmark() {
  if (!benchmark) return;
  const mode = el("benchmark-mode").value;
  const metrics = benchmark.metrics.filter((m) => m.mode === mode && m.target_selectivity <= .5);
  drawChart(el("latency-chart"), metrics, "search_p95_ms", "선택도별 검색 요청 p95", true);
  drawChart(el("recall-chart"), metrics, "recall_at_10", "선택도별 Recall@10", false);
  el("benchmark-message").textContent = `${benchmark.rows.toLocaleString("ko-KR")}개 상품 · ${benchmark.repeats}회 반복 · 워밍업 ${benchmark.warmup}회 제외 · ${new Date(benchmark.finished_at).toLocaleString("ko-KR")}${metrics.length ? "" : " · 해당 모드의 측정 결과 없음"}`;
  const container = el("benchmark-table");
  container.replaceChildren();
  const info = document.createElement("p"); info.textContent = `실험 ${benchmark.id} · 코드 ${benchmark.source_revision}. p95는 인코딩 이후 엔진 요청 시간이며 연결 준비가 포함될 수 있습니다. 현재 검색 조건과 별개인 저장된 고정 데이터 실험입니다.`; container.append(info);
  const table = document.createElement("table");
  const head = table.createTHead().insertRow();
  for (const label of ["엔진", "목표 선택도", "실제 선택도", "후보 수", "요청 수", "p95 (ms)", "Recall@10"]) {
    const th = document.createElement("th"); th.scope = "col"; th.textContent = label; head.append(th);
  }
  const tbody = table.createTBody();
  for (const metric of metrics) {
    const row = tbody.insertRow();
    [metric.engine, percent(metric.target_selectivity), percent(metric.actual_selectivity), metric.eligible_count, metric.requests,
      metric.search_p95_ms?.toFixed(2) ?? "—", metric.recall_at_10 === null ? "—" : percent(metric.recall_at_10)].forEach((value, i) => cell(row, value, i > 0));
  }
  container.append(table);
  el("benchmark-data").hidden = false;
}

async function loadBenchmark() {
  benchmarkRequest?.abort();
  const current = new AbortController(); benchmarkRequest = current;
  try {
    benchmark = await request(`/api/benchmarks/${encodeURIComponent(el("benchmark-run").value)}`, { signal: current.signal });
    if (!current.signal.aborted) renderBenchmark();
  } catch (error) {
    if (current.signal.aborted) return;
    benchmark = undefined;
    el("benchmark-message").textContent = `벤치마크 결과를 불러오지 못했습니다. ${error.message}`;
    for (const id of ["latency-chart", "recall-chart"]) { const p = document.createElement("p"); p.className = "empty"; p.textContent = "측정 결과 없음"; el(id).replaceChildren(p); }
    el("benchmark-data").hidden = true;
  }
}

el("benchmark-run").addEventListener("change", loadBenchmark);
el("benchmark-mode").addEventListener("change", renderBenchmark);
async function initializeBenchmarks() {
  try {
    const { items } = await request("/api/benchmarks");
    if (!items.length) { el("benchmark-message").textContent = "저장된 반복 실험 결과가 없습니다."; return; }
    el("benchmark-run").replaceChildren(...items.map((run) => {
      const option = document.createElement("option"); option.value = run.id; option.textContent = `${run.rows.toLocaleString("ko-KR")}개 · ${run.repeats}회 · ${run.id}`; return option;
    }));
    el("benchmark-run").disabled = false;
    await loadBenchmark();
  } catch (error) { el("benchmark-message").textContent = `벤치마크 목록을 불러오지 못했습니다. ${error.message}`; }
}
initializeBenchmarks();
