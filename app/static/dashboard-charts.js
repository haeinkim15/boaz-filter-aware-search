const el = (id) => document.getElementById(id);
const ns = "http://www.w3.org/2000/svg";
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const cents = new Intl.NumberFormat("en-US");

function node(tag, attrs = {}, text) {
  const element = document.createElementNS(ns, tag);
  for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
}

export function clearBenchmark(message = "비교를 실행하면 현재 검색 조건으로 새로 측정합니다.") {
  el("benchmark-message").textContent = message;
  el("benchmark-data").hidden = true;
  for (const id of ["latency-chart", "recall-chart"]) {
    const p = document.createElement("p"); p.className = "empty"; p.textContent = "측정 결과 없음";
    el(id).replaceChildren(p);
  }
}

function chart(id, metrics, field, isRecall) {
  const width = 560, height = 245, top = 20, bottom = 205, left = 48, right = 545;
  const values = metrics.map((m) => m[field]).filter((v) => v !== null);
  const max = isRecall ? 1 : Math.max(1, ...values) * 1.2;
  const y = (v) => bottom - (bottom - top) * v / max;
  const label = (v) => isRecall ? `${(v * 100).toFixed(0)}%` : v.toFixed(max < 10 ? 1 : 0);
  const svg = node("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": isRecall ? "현재 검색 조건의 두 엔진 Recall@10" : "현재 검색 조건의 두 엔진 검색 시간 p95" });
  for (let i = 0; i <= 4; i++) {
    const v = max * i / 4;
    svg.append(node("line", { x1: left, x2: right, y1: y(v), y2: y(v), stroke: "#e9e9eb" }));
    svg.append(node("text", { x: left - 10, y: y(v) + 4, "text-anchor": "end", fill: "#777", "font-size": 11 }, label(v)));
  }
  metrics.forEach((metric, i) => {
    const x = 190 + i * 220;
    const value = metric[field];
    svg.append(node("text", { x, y: 232, "text-anchor": "middle", fill: "#555", "font-size": 12 }, metric.engine === "qdrant" ? "Qdrant" : metric.engine));
    if (value === null) {
      svg.append(node("text", { x, y: 120, "text-anchor": "middle", fill: "#777", "font-size": 12 }, metric.samples === 5 && isRecall ? "기준 없음" : "측정 불가"));
      return;
    }
    const rect = node("rect", { x: x - 38, y: y(value), width: 76, height: Math.max(0, bottom - y(value)), fill: i ? "#aaaab0" : "#292929", rx: 1 });
    rect.append(node("title", {}, `${metric.engine}: ${isRecall ? (value*100).toFixed(1)+"%" : value.toFixed(2)+" ms"}`));
    svg.append(rect);
    svg.append(node("text", { x, y: Math.max(13, y(value) - 8), "text-anchor": "middle", fill: "#444", "font-size": 12 }, isRecall ? `${(value * 100).toFixed(1)}%` : `${value.toFixed(2)} ms`));
  });
  el(id).replaceChildren(svg);
}

export function renderBenchmark(payload, conditions) {
  const data = payload.benchmark;
  chart("latency-chart", data.metrics, "search_p95_ms", false);
  chart("recall-chart", data.metrics, "recall_at_10", true);
  const maxPrice = conditions.max_price === undefined
    ? "가격 전체"
    : `최대 ${usd.format(conditions.max_price / 100)} (${cents.format(conditions.max_price)} USD 센트)`;
  const filter = [conditions.query || "벡터 검색", maxPrice,
    conditions.in_stock === true ? "재고 있음" : conditions.in_stock === false ? "품절" : "재고 전체", conditions.category || "카테고리 전체"];
  el("benchmark-message").textContent = `${filter.join(" · ")} · ${data.repeats}회 반복${data.reference_count === 0 ? " · 대상 상품이 없어 Recall은 계산하지 않습니다." : ""}${data.error ? ` · ${data.error}` : ""}`;
  const container = el("benchmark-table"); container.replaceChildren();
  const info = document.createElement("p");
  info.textContent = "현재 검색어·필터와 같은 벡터로 측정했습니다. 워밍업은 제외하며, Recall@10은 pgvector 정확 검색 Top-10 기준입니다. p95는 인코딩을 제외한 엔진 요청 시간입니다.";
  container.append(info);
  const table = document.createElement("table");
  const head = table.createTHead().insertRow();
  for (const label of ["엔진", "성공 측정", "p95 (ms)", "Recall@10"]) { const th = document.createElement("th"); th.textContent = label; th.scope = "col"; head.append(th); }
  const body = table.createTBody();
  for (const metric of data.metrics) {
    const row = body.insertRow();
    for (const value of [metric.engine, `${metric.samples} / ${data.repeats}`, metric.search_p95_ms?.toFixed(2) ?? "—", metric.recall_at_10 === null ? "—" : `${(metric.recall_at_10 * 100).toFixed(1)}%`]) { const td = row.insertCell(); td.textContent = value; }
  }
  container.append(table); el("benchmark-data").hidden = false;
}
