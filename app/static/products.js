const byId = (id) => document.getElementById(id);
const listBody = byId("products");
const filters = byId("filters");
const previousButton = byId("previous");
const nextButton = byId("next");
const createDialog = byId("create-dialog");
const createForm = byId("create-form");
const categorySelect = byId("category-path-select");
const categoryPreview = byId("category-path-preview");
const categorySearch = byId("category-search");
let categoryPaths = [];
const detailDialog = byId("detail-dialog");
const detailContent = byId("detail-content");
const updateForm = byId("update-form");
const deleteConfirm = byId("delete-confirm");
const deleteButton = byId("delete-product");
const writeTokenDialog = byId("write-token-dialog");
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const number = new Intl.NumberFormat("ko-KR");
const dateTime = new Intl.DateTimeFormat("ko-KR", { dateStyle: "medium", timeStyle: "short" });
const pageSize = 20;

let appliedFilters = new URLSearchParams();
let appliedSearch = null;
let pageOffset = 0;
let listRequest;
let detailRequest;
let currentProduct;
let detailPending = false;
let refreshTimer;
let detailStatusTimer;
let writeToken;
let writeTokenRequest;

function embeddingLabel(product) {
  if (product.has_embedding) return "pgvector 준비 완료";
  return {pending: "임베딩 대기", running: "임베딩 생성 중", failed: "임베딩 생성 실패"}[product.embedding_status] || "임베딩 대기";
}

function qdrantLabel(product) {
  return {waiting_embedding: "임베딩 생성 후 반영", pending: "Qdrant 반영 대기", running: "Qdrant 반영 중",
    ready: "Qdrant 준비 완료", failed: "Qdrant 반영 실패"}[product.qdrant_status] || "Qdrant 반영 대기";
}

function hasPendingWork(product) {
  return ["pending", "running"].includes(product.embedding_status) ||
    ["pending", "running"].includes(product.qdrant_status);
}

function scheduleRefresh(items) {
  clearTimeout(refreshTimer);
  if (items.some(hasPendingWork)) refreshTimer = setTimeout(() => loadPage(pageOffset), 3000);
}

function setMessage(element, message = "") {
  element.textContent = message;
  element.hidden = !message;
}

async function api(path, { method = "GET", body, signal, token } = {}) {
  const headers = new Headers();
  if (body !== undefined) headers.set("Content-Type", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(path, {
    method,
    signal,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    let message = payload.detail;
    if (Array.isArray(message)) {
      message = message.map(({ loc, msg }) => {
        const field = loc.slice(1).join(".");
        return field ? `${field}: ${msg}` : msg;
      }).join(" / ");
    }
    const error = new Error(message || "서버 요청에 실패했습니다.");
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? undefined : response.json();
}

function requestWriteToken() {
  if (!writeTokenRequest) {
    writeTokenDialog.returnValue = "";
    writeTokenDialog.showModal();
    writeTokenRequest = new Promise(resolve => {
      writeTokenDialog.addEventListener("close", () => {
        const input = byId("write-token");
        const token = writeTokenDialog.returnValue === "authorize" ? input.value.trim() : "";
        input.value = "";
        writeTokenRequest = undefined;
        resolve(token);
      }, { once: true });
    });
  }
  return writeTokenRequest;
}

async function writeProduct(path, options) {
  const previousToken = writeToken;
  try {
    return await api(path, { ...options, token: previousToken });
  } catch (error) {
    if (error.status !== 401) throw error;
  }
  const token = writeToken !== previousToken && writeToken ? writeToken : await requestWriteToken();
  if (!token) throw new Error("상품 변경을 취소했습니다.");
  writeToken = token;
  try {
    return await api(path, { ...options, token });
  } catch (error) {
    if (error.status === 401 && writeToken === token) writeToken = undefined;
    throw error;
  }
}


// 기존 상품의 카테고리 경로 불러오기
function renderCategoryPaths() {
  const keyword = categorySearch.value.trim().toLowerCase();

  const matched = categoryPaths.filter(path =>
    path.join(" / ").toLowerCase().includes(keyword)
  );

  categorySelect.replaceChildren(
    new Option(`카테고리를 선택하세요 (${matched.length}개)`, "")
  );

  for (const path of matched) {
    categorySelect.append(
      new Option(path.join(" / "), JSON.stringify(path))
    );
  }

  categoryPreview.textContent = "";
}

async function loadCategoryPaths() {
  categorySelect.disabled = true;
  categorySearch.value = "";
  categoryPaths = [];

  try {
    categoryPaths = await api("/api/categories");

    if (categoryPaths.length === 0) {
      throw new Error("등록 가능한 카테고리가 없습니다.");
    }

    renderCategoryPaths();
    categorySelect.disabled = false;

  } catch (error) {
    categoryPreview.textContent =
      `카테고리 조회 실패: ${error.message}`;
    throw error;
  }
}

categorySearch.addEventListener("input", renderCategoryPaths);


function textElement(tag, value, className = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  element.className = className;
  return element;
}

function productRow(product, rank) {
  const row = document.createElement("tr");
  const name = document.createElement("td");
  name.append(
    textElement("span", product.name, "product-name"),
    textElement("span", `${rank ? `${rank}위 · ` : ""}#${product.product_id} · ${product.parent_asin}`, "secondary"),
  );
  const embedding = document.createElement("td");
  embedding.append(textElement(
    "span", embeddingLabel(product), product.has_embedding ? "badge present" : "badge",
  ));
  embedding.append(textElement("span", qdrantLabel(product), "secondary"));
  const actions = document.createElement("td");
  const detail = textElement("button", "상세");
  detail.type = "button";
  detail.setAttribute("aria-label", `${product.name} 상세`);
  detail.addEventListener("click", () => openDetail(product.product_id));
  actions.append(detail);
  row.append(
    name,
    textElement("td", product.category),
    textElement("td", usd.format(product.price / 100), "numeric"),
    textElement("td", number.format(product.stock), "numeric"),
    embedding,
  );
  if (appliedSearch) row.append(textElement("td", product.score.toFixed(4), "numeric"));
  row.append(actions);
  return row;
}

async function loadPage(offset) {
  clearTimeout(refreshTimer);
  if (appliedSearch) return loadSearch();
  listRequest?.abort();
  const request = new AbortController();
  listRequest = request;
  byId("score-heading").hidden = true;
  byId("pagination-controls").hidden = false;
  setMessage(byId("search-summary"));
  previousButton.disabled = true;
  nextButton.disabled = true;
  listBody.replaceChildren();
  byId("page-status").textContent = "";
  byId("list-message").textContent = "상품을 불러오는 중입니다.";
  const params = new URLSearchParams(appliedFilters);
  params.set("limit", pageSize);
  params.set("offset", offset);

  try {
    const page = await api(`/api/products?${params}`, { signal: request.signal });
    if (request.signal.aborted) return;
    if (offset && page.items.length === 0) {
      return loadPage(0);
    }
    pageOffset = page.offset;
    listBody.replaceChildren(...page.items.map((product) => productRow(product)));
    byId("list-message").textContent = page.items.length ? "" : "조건에 맞는 상품이 없습니다.";
    byId("page-status").textContent = page.items.length ? `${pageOffset + 1}–${pageOffset + page.items.length}번째 상품` : "";
    previousButton.disabled = pageOffset === 0;
    nextButton.disabled = !page.has_more;
    scheduleRefresh(page.items);
  } catch (error) {
    if (request.signal.aborted) return;
    byId("list-message").textContent = error.status === 503
      ? "PostgreSQL에 연결할 수 없습니다. 서버 설정과 DB 실행 상태를 확인하세요."
      : `상품을 불러오지 못했습니다. ${error.message}`;
  }
}

async function loadSearch() {
  clearTimeout(refreshTimer);
  listRequest?.abort();
  const request = new AbortController();
  listRequest = request;
  const search = { ...appliedSearch };
  for (const [key, value] of appliedFilters) {
    search[key] = key === "in_stock" ? value === "true" : key === "category" ? value : Number(value);
  }
  pageOffset = 0;
  previousButton.disabled = true;
  nextButton.disabled = true;
  byId("score-heading").hidden = false;
  byId("pagination-controls").hidden = true;
  byId("search-submit").disabled = true;
  filters.setAttribute("aria-busy", "true");
  listBody.replaceChildren();
  byId("page-status").textContent = "";
  setMessage(byId("search-summary"));
  byId("list-message").textContent = "유사한 상품을 찾고 있습니다. 첫 텍스트 검색은 모델 준비로 시간이 걸릴 수 있습니다.";
  try {
    const result = await api("/api/search", { method: "POST", body: search, signal: request.signal });
    if (request.signal.aborted) return;
    listBody.replaceChildren(...result.items.map((product, index) => productRow(product, index + 1)));
    byId("list-message").textContent = result.items.length ? "" : "조건에 맞는 검색 결과가 없습니다.";
    byId("page-status").textContent = `유사도순 상위 ${result.items.length}개 / 요청 ${result.k}개`;
    const engine = result.engine === "qdrant" ? "Qdrant" : "pgvector";
    const mode = result.mode === "exact" ? "정확 검색" : "근사 검색";
    const times = result.timings;
    let summary = `${engine} · ${mode} · 검색 ${times.search_ms.toFixed(1)} ms · 인코딩 ${times.encode_ms.toFixed(1)} ms · 전체 ${times.total_ms.toFixed(1)} ms. 유사도는 값이 클수록 비슷합니다.`;
    if (result.unavailable_count) summary += ` 삭제되었거나 조회할 수 없는 상품 ${result.unavailable_count}개를 제외했습니다.`;
    setMessage(byId("search-summary"), summary);
    scheduleRefresh(result.items);
  } catch (error) {
    if (!request.signal.aborted) byId("list-message").textContent = `검색하지 못했습니다. ${error.message}`;
  } finally {
    if (listRequest === request) {
      byId("search-submit").disabled = false;
      filters.removeAttribute("aria-busy");
    }
  }
}

function updateSearchControls() {
  const hasQuery = Boolean(filters.elements.query.value.trim());
  const isAnn = filters.elements.mode.value === "ann";
  byId("ef-control").hidden = !hasQuery || !isAnn;
  filters.elements.k.disabled = !hasQuery;
  filters.elements.ef_search.disabled = !hasQuery || !isAnn;
  byId("qdrant-note").hidden = !hasQuery || filters.elements.engine.value !== "qdrant";
  byId("search-submit").textContent = hasQuery ? "벡터 검색" : "조회";
}

filters.addEventListener("input", updateSearchControls);
filters.addEventListener("change", updateSearchControls);
filters.addEventListener("submit", (event) => {
  event.preventDefault();
  appliedFilters = new URLSearchParams();
  const form = new FormData(filters);
  for (const key of ["category", "min_price", "max_price", "in_stock"]) {
    const value = form.get(key).trim();
    if (value) appliedFilters.set(key, value);
  }
  const query = form.get("query").trim();
  appliedSearch = query ? {
    query, engine: form.get("engine"), mode: form.get("mode"), k: Number(form.get("k")),
    ef_search: Number(filters.elements.ef_search.value),
  } : null;
  loadPage(0);
});
filters.addEventListener("reset", () => {
  appliedFilters = new URLSearchParams();
  appliedSearch = null;
  byId("search-submit").disabled = false;
  filters.removeAttribute("aria-busy");
  // The reset event fires before the browser restores the form's default values.
  setTimeout(updateSearchControls, 0);
  loadPage(0);
});
previousButton.addEventListener("click", () => loadPage(Math.max(0, pageOffset - pageSize)));
nextButton.addEventListener("click", () => loadPage(pageOffset + pageSize));

for (const dialog of [createDialog, detailDialog]) {
  dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (dialog.querySelector("[data-close]").disabled) event.preventDefault();
  });
}

byId("new-product").addEventListener("click", async () => {
  createForm.reset();
  createForm.querySelector("details").open = false;
  setMessage(createForm.querySelector(".form-error"));

  const submit = createForm.querySelector("[type=submit]");
  submit.disabled = true;

  createDialog.showModal();

  try {
    await loadCategoryPaths();
    submit.disabled = false;
  } catch (error) {
    setMessage(
      createForm.querySelector(".form-error"),
      error.message
    );
  }
});

createForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(createForm);
  const errorMessage = createForm.querySelector(".form-error");
  const submit = createForm.querySelector("[type=submit]");
  const close = createDialog.querySelector("[data-close]");
  const payload = {
    product_id: Number(form.get("product_id")),
    parent_asin: form.get("parent_asin"),
    name: form.get("name"),
    description: form.get("description"),
    price: Number(form.get("price")),
    stock: Number(form.get("stock")),
    category_path: JSON.parse(form.get("category_path")),
  };
  const embedding = form.get("embedding").trim();
  if (embedding) {
    try {
      payload.embedding = JSON.parse(embedding);
    } catch {
      setMessage(errorMessage, "임베딩을 JSON 배열 형식으로 입력하세요.");
      return;
    }
  }
  setMessage(errorMessage);
  submit.disabled = true;
  close.disabled = true;
  try {
    const product = await writeProduct("/api/products", { method: "POST", body: payload });
    createDialog.close();
    setMessage(byId("notice"), product.has_embedding
      ? "상품이 등록되었습니다. Qdrant 반영을 기다리고 있습니다."
      : "상품이 등록되었습니다. 임베딩 생성 후 두 검색 엔진에 순서대로 반영됩니다.");
    loadPage(0);
  } catch (error) {
    setMessage(errorMessage, error.status === 409 ? "이미 사용 중인 상품 ID 또는 Parent ASIN입니다." : error.message);
  } finally {
    submit.disabled = false;
    close.disabled = false;
  }
});

function displayDetail(product) {
  currentProduct = product;
  byId("detail-title").textContent = product.name;
  byId("detail-meta").textContent = `#${product.product_id} · ${product.parent_asin}`;
  byId("detail-description").textContent = product.description;
  byId("detail-category").textContent = product.category_path.join(" / ");
  displaySearchState(product);
  byId("detail-updated").textContent = dateTime.format(new Date(product.updated_at));
  updateForm.elements.price.value = product.price;
  updateForm.elements.stock.value = product.stock;
  detailContent.hidden = false;
}

function displaySearchState(product) {
  byId("detail-embedding").textContent = embeddingLabel(product);
  byId("detail-qdrant").textContent = qdrantLabel(product);
  clearTimeout(detailStatusTimer);
  if (hasPendingWork(product) && detailDialog.open) {
    detailStatusTimer = setTimeout(async () => {
      try {
        const latest = await api(`/api/products/${product.product_id}`, {signal: detailRequest.signal});
        if (detailDialog.open && currentProduct?.product_id === latest.product_id) displaySearchState(latest);
      } catch (error) {
        if (error.name !== "AbortError") setMessage(byId("detail-message"), error.message);
      }
    }, 3000);
  }
}

async function openDetail(productId) {
  clearTimeout(detailStatusTimer);
  detailRequest?.abort();
  const request = new AbortController();
  detailRequest = request;
  currentProduct = undefined;
  detailContent.hidden = true;
  deleteConfirm.hidden = true;
  setMessage(updateForm.querySelector(".form-error"));
  setMessage(byId("detail-message"), "상품을 불러오는 중입니다.");
  byId("detail-title").textContent = "상품 상세";
  detailDialog.showModal();
  try {
    const product = await api(`/api/products/${productId}`, { signal: request.signal });
    if (request.signal.aborted) return;
    setMessage(byId("detail-message"));
    displayDetail(product);
  } catch (error) {
    if (!request.signal.aborted) setMessage(byId("detail-message"), error.message);
  }
}

detailDialog.addEventListener("close", () => {
  detailRequest?.abort();
  clearTimeout(detailStatusTimer);
});

function setDetailPending(pending) {
  detailPending = pending;
  for (const button of detailDialog.querySelectorAll("button")) button.disabled = pending;
}

updateForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (detailPending) return;
  const errorMessage = updateForm.querySelector(".form-error");
  const payload = {};
  for (const field of ["price", "stock"]) {
    const value = Number(updateForm.elements[field].value);
    if (value !== currentProduct[field]) payload[field] = value;
  }
  if (!Object.keys(payload).length) {
    setMessage(errorMessage, "변경된 값이 없습니다.");
    return;
  }
  setMessage(errorMessage);
  setDetailPending(true);
  try {
    const product = await writeProduct(`/api/products/${currentProduct.product_id}`, { method: "PATCH", body: payload });
    displayDetail(product);
    deleteConfirm.hidden = true;
    setMessage(byId("detail-message"), "상품이 수정되었습니다.");
    loadPage(pageOffset);
  } catch (error) {
    setMessage(errorMessage, error.message);
  } finally {
    setDetailPending(false);
  }
});

byId("show-delete").addEventListener("click", () => {
  setMessage(deleteConfirm.querySelector(".form-error"));
  deleteConfirm.hidden = false;
  byId("cancel-delete").focus();
});
byId("cancel-delete").addEventListener("click", () => {
  deleteConfirm.hidden = true;
  byId("show-delete").focus();
});
deleteButton.addEventListener("click", async () => {
  if (detailPending) return;
  const errorMessage = deleteConfirm.querySelector(".form-error");
  setMessage(errorMessage);
  setDetailPending(true);
  try {
    await writeProduct(`/api/products/${currentProduct.product_id}`, { method: "DELETE" });
    detailDialog.close();
    setMessage(byId("notice"), "상품이 삭제되었습니다.");
    loadPage(pageOffset);
  } catch (error) {
    setMessage(errorMessage, error.status === 409 ? "변경 이력이 있는 상품은 삭제할 수 없습니다." : error.message);
  } finally {
    setDetailPending(false);
  }
});

async function loadFilterCategories() {
  const select = byId("filter-category");

  try {
    const categories = await api("/api/categories/filters");

    select.replaceChildren(new Option("전체", ""));

    for (const category of categories) {
      select.append(new Option(category, category));
    }
  } catch (error) {
    setMessage(
      byId("notice"),
      `카테고리 조회 실패: ${error.message}`
    );
  }
}

updateSearchControls();
loadFilterCategories();
loadPage(0);
const selectedProductId = new URLSearchParams(location.search).get("product_id");
if (selectedProductId && /^[1-9]\d*$/.test(selectedProductId)) openDetail(Number(selectedProductId));
