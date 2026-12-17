import { paper } from "./papers.js";

const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="litsearch-token"]').content;
const client = {client_id: crypto.randomUUID()};
const sources = [...document.querySelectorAll("#sources input")];
const selected = new Set();
let config, presets, snapshot, jobId, page = 1, revision = 0;
let screenTimer, toastTimer, heartbeat, stopped = false, enriching = false;

async function api(path, body, keepalive = false) {
  const headers = {"X-Litsearch-Token": token};
  const options = {headers, keepalive};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = body instanceof File ? body : JSON.stringify(body);
  }
  const response = await fetch("/api/" + path, options);
  if (!response.ok) throw Error((await response.json()).error);
  return path === "export" ? response : response.json();
}

function showError(error) {
  const target = $($("preferences").open ? "settings-error" : "error");
  target.hidden = !error;
  target.textContent = error ? error.message : "";
}

async function run(action) {
  showError(null);
  try {
    await action();
  } catch (error) {
    showError(error);
  }
}

function toast(message) {
  clearTimeout(toastTimer);
  $("toast").textContent = message;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => $("toast").hidden = true, 3200);
}

function disclosure(button, open) {
  $(button).setAttribute("aria-expanded", String(open));
  $($(button).getAttribute("aria-controls")).hidden = !open;
}

function addGroup(words = []) {
  const row = document.createElement("div");
  const input = document.createElement("input");
  input.placeholder = "同义词用逗号分隔，例如 protist, ciliate";
  input.setAttribute("aria-label", "同义词概念组");
  input.value = words.join(", ");
  const remove = document.createElement("button");
  remove.textContent = "移除";
  remove.type = "button";
  remove.onclick = () => {
    row.remove();
    disclosure("explain", false);
  };
  row.append(input, remove);
  $("concepts").append(row);
  if (!words.length) input.focus();
}

function resizeQuery() {
  const query = $("queries");
  query.rows = Math.min(6, query.value.split("\n").length);
}

function setSources(names) {
  for (const source of sources) {
    source.checked = names.includes(source.value) && (source.id !== "oa" || config.openalex_configured);
  }
}

function fillPlan(plan) {
  $("queries").value = plan.queries.join("\n");
  resizeQuery();
  $("concepts").replaceChildren();
  for (const group of plan.concepts) addGroup(group);
  setSources(plan.sources.map(name => name.trim().toLowerCase()));
  $("year").value = plan.year || "";
  $("limit").value = plan.limit;
  $("sort").value = plan.sort;
  $("oa-only").checked = Boolean(plan.oa_only);
  $("require").value = plan.require.map(group => group.join(", ")).join("; ");
  $("exclude").value = plan.exclude.join(", ");
  disclosure("explain", false);
}

function terms(text, separator = /[,，]/) {
  return text.split(separator).map(word => word.trim()).filter(Boolean);
}

function rules() {
  return {
    sort: $("sort").value,
    require: terms($("require").value, /[;；]/).map(group => terms(group)),
    exclude: terms($("exclude").value),
    local_text: $("text").value.trim(),
    has_abstract: $("has").checked,
    only_a: $("only-a").checked
  };
}

function plan() {
  return {
    ...rules(),
    queries: terms($("queries").value, /\n/),
    concepts: [...document.querySelectorAll("#concepts input")].map(node => terms(node.value)),
    sources: sources.filter(source => source.checked).map(source => source.value),
    year: $("year").value.trim() || null,
    limit: $("limit").valueAsNumber,
    oa_only: $("oa-only").checked,
    preset: $("preset").value || null
  };
}

function parameters() {
  return {...rules(), snapshot_id: snapshot.snapshot_id, page};
}

function message(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
}

async function explain() {
  if (!$("preview").hidden) {
    disclosure("explain", false);
    return;
  }
  const request = plan();
  const result = await api("explain", request);
  if (JSON.stringify(request) !== JSON.stringify(plan())) return;
  const panel = $("preview");
  panel.replaceChildren();
  for (const source of result.sources) {
    message(panel, "strong", source.source + " · " + source.query_count + " 条查询");
    for (const query of result.compiled_queries) {
      if (query.source === source.source) message(panel, "code", query.remote_query);
    }
  }
  for (const warning of result.diagnostics) message(panel, "p", warning.message);
  disclosure("explain", true);
}

function updateBatch() {
  $("batch").hidden = !selected.size;
  $("batch").textContent = "批量补摘要 · " + selected.size;
}

function selectPaper(id, checked) {
  if (checked) selected.add(id);
  else selected.delete(id);
  updateBatch();
}

function display(result) {
  revision++;
  snapshot = result.snapshot;
  page = result.page;
  $("count").textContent = result.count + " / " + snapshot.count + " 篇";
  $("sort").value = result.sort;
  for (const id of ["copy-cli", "copy-doi", "export-box", "local"]) $(id).hidden = false;
  $("copy-cli").onclick = () => run(async () => {
    await navigator.clipboard.writeText(result.cli);
    toast(result.cli.includes("--from-json") ? "命令已复制，请在下载完整快照后运行" : "已复制 CLI 命令");
  });

  $("empty").hidden = true;
  $("notices").hidden = !result.diagnostics.length;
  const notices = $("notices").querySelector("div");
  notices.replaceChildren();
  for (const warning of result.diagnostics) message(notices, "p", warning.message);

  const list = $("papers");
  list.replaceChildren();
  if (!result.count) {
    message(list, "p", snapshot.count ? "没有符合筛选条件的文献，请放宽条件。" : "未检索到文献，请调整关键词或来源。");
  }
  for (const item of result.records) {
    list.append(paper(item, selected.has(item.rec_id), selectPaper, ids => run(() => enrich(ids))));
  }
  $("pagination").hidden = result.pages === 1;
  $("pages").textContent = page + " / " + result.pages;
  $("prev").disabled = page === 1;
  $("next").disabled = page === result.pages;
  updateBatch();
}

async function screen(number = 1) {
  const ticket = ++revision;
  const result = await api("screen", {...parameters(), page: number});
  if (ticket === revision) display(result);
}

function rescreen() {
  revision++;
  clearTimeout(screenTimer);
  selected.clear();
  updateBatch();
  if (snapshot && !jobId && !enriching) screenTimer = setTimeout(() => run(screen), 160);
}

function busy(message) {
  $("progress").hidden = !message;
  $("progress").textContent = message;
  $("submit").hidden = Boolean(jobId);
  $("submit").disabled = enriching;
  $("cancel").hidden = !jobId;
  $("import").disabled = enriching;
  $("sort").disabled = Boolean(jobId) || enriching;
  $("papers").inert = Boolean(jobId) || enriching;
}

async function watch(id) {
  jobId = id;
  busy("正在连接检索来源…");
  try {
    while (id === jobId) {
      const job = await api("jobs/" + id);
      if (id !== jobId) return;
      if (job.status === "failed") throw Error(job.error);
      if (job.status === "cancelled") {
        toast("已取消检索");
        return;
      }
      if (job.status === "completed") {
        selected.clear();
        display(job.result);
        return;
      }
      if (job.progress.length) {
        busy(job.progress.map(item => item.stage === "merge" ? "正在合并候选" :
          item.source + "  " + item.query_index + "/" + item.query_count + " · 已抓取 " + item.fetched_count + " 条").join("　"));
      }
      await new Promise(resolve => setTimeout(resolve, 350));
    }
  } finally {
    if (jobId === id) {
      jobId = null;
      busy("");
    }
  }
}

async function search() {
  if (jobId || enriching) return;
  clearTimeout(screenTimer);
  const request = plan();
  $("submit").disabled = true;
  try {
    const job = await api("search", request);
    await watch(job.job_id);
    if (snapshot && JSON.stringify(request) !== JSON.stringify(plan())) await screen();
  } finally {
    $("submit").disabled = false;
  }
}

async function enrich(ids) {
  if (jobId || enriching) return;
  enriching = true;
  busy("正在向 Europe PMC 查询摘要…");
  const original = JSON.stringify(rules());
  try {
    const result = await api("enrich", {...parameters(), ids});
    selected.clear();
    display(result);
    const stats = result.enrichment;
    toast("补齐 " + stats.filled + " 篇，未查到 " + stats.not_found + " 篇，缓存命中 " + stats.cache_hits);
    if (original !== JSON.stringify(rules())) await screen();
  } finally {
    enriching = false;
    busy("");
  }
}

async function importFile(file) {
  if (!file || enriching) return;
  if (file.size > 32 * 1024 * 1024) throw Error("导入文件超过 32 MiB 上限");
  clearTimeout(screenTimer);
  const result = await api("snapshot/import", file);
  jobId = null;
  busy("");
  selected.clear();
  $("search-form").reset();
  $("concepts").replaceChildren();
  setSources(["crossref", "europepmc"]);
  if (result.snapshot.plan) fillPlan(result.snapshot.plan);
  $("require").value = $("exclude").value = $("text").value = "";
  $("only-a").checked = $("has").checked = false;
  disclosure("explain", false);
  display(result);
  toast("已导入 " + snapshot.count + " 篇候选");
}

async function download(format) {
  const response = await api("export", {...parameters(), format});
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.download = response.headers.get("Content-Disposition").split('"')[1];
  anchor.href = url;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function settings(unlock = false) {
  $("guide").hidden = !unlock;
  $("key").value = "";
  $("clear-key").checked = false;
  $("mailto").value = config.mailto || "";
  $("port").value = config.port;
  $("settings-error").hidden = true;
  const fields = {"api_keys.openalex": "key-origin", mailto: "mail-origin", "ui.port": "port-origin"};
  for (const [key, target] of Object.entries(fields)) {
    const masked = config.overridden.includes(key);
    const origin = config.origins[key];
    $(target).classList.toggle("masked", masked);
    $(target).textContent = (origin === "default" ? "默认值" : "来源 · " + origin) +
      (masked ? "（优先级更高，将覆盖用户设置）" : "");
  }
  $("key-origin").prepend(config.openalex_configured ? "已配置 · " : "未配置 · ");
  $("preferences").showModal();
  if (unlock) $("key").focus();
}

async function saveSettings() {
  const change = {clear_key: $("clear-key").checked, openalex_key: $("key").value.trim() || null};
  if ($("mailto").value !== (config.mailto || "")) change.mailto = $("mailto").value.trim();
  if ($("port").valueAsNumber !== config.port) change.port = $("port").valueAsNumber;
  config = await api("config", change);
  $("key").value = "";
  $("key-lock").toggleAttribute("hidden", config.openalex_configured);
  if (!config.openalex_configured) $("oa").checked = false;
  else if (!$("guide").hidden) $("oa").checked = true;
  $("preferences").close();
  toast(config.overridden.length ? "已保存，部分设置受更高优先级配置覆盖" : "设置已保存");
}

$("queries").oninput = resizeQuery;
$("queries").onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("search-form").requestSubmit();
  }
};
$("search-form").onsubmit = event => {
  event.preventDefault();
  run(search);
};
$("search-form").oninput = () => disclosure("explain", false);
$("cancel").onclick = () => run(async () => {
  await api("jobs/" + jobId + "/cancel", {});
  jobId = null;
  busy("");
  toast("已取消检索");
});
$("add").onclick = () => addGroup();
$("filters").onclick = () => disclosure("filters", $("criteria").hidden);
$("explain").onclick = () => run(explain);
$("preset").onchange = () => {
  const name = $("preset").value;
  if (name) {
    fillPlan(presets[name]);
    if (presets[name].sources.includes("openalex") && !config.openalex_configured) settings(true);
    rescreen();
  }
};
$("oa").onclick = event => {
  if (!config.openalex_configured) {
    event.preventDefault();
    settings(true);
  }
};
for (const id of ["sort", "require", "exclude", "text", "has", "only-a"]) $(id).oninput = rescreen;
$("prev").onclick = () => run(() => screen(page - 1));
$("next").onclick = () => run(() => screen(page + 1));
$("batch").onclick = () => run(() => enrich([...selected]));
$("copy-doi").onclick = () => run(async () => {
  const response = await api("export", {...parameters(), format: "doi"});
  const dois = await response.text();
  if (!dois) return toast("当前结果没有 DOI");
  await navigator.clipboard.writeText(dois);
  toast("已复制全部 DOI");
});
document.onclick = event => {
  const open = event.target.closest("#export") && $("formats").hidden;
  $("formats").hidden = !open;
  $("export").setAttribute("aria-expanded", String(Boolean(open)));
  const option = event.target.closest("[data-format]");
  if (option) run(() => download(option.dataset.format));
};
$("import").onclick = () => $("file").click();
$("file").onchange = event => {
  const file = event.target.files[0];
  event.target.value = "";
  run(() => importFile(file));
};
document.ondragover = event => {
  event.preventDefault();
  document.body.classList.add("dragging");
};
document.ondragleave = event => {
  if (!event.relatedTarget) document.body.classList.remove("dragging");
};
document.ondrop = event => {
  event.preventDefault();
  document.body.classList.remove("dragging");
  run(() => importFile(event.dataTransfer.files[0]));
};
$("open-settings").onclick = () => settings();
$("close").onclick = () => $("preferences").close();
$("preferences").onclose = () => $("key").value = "";
$("settings-form").onsubmit = event => {
  event.preventDefault();
  run(saveSettings);
};
$("exit").onclick = () => run(async () => {
  await api("shutdown", {});
  stopped = true;
  clearInterval(heartbeat);
  document.querySelector("main").replaceChildren();
  document.querySelector("header").inert = true;
  message(document.querySelector("main"), "h2", "litsearch 已退出，可以关闭此标签页。");
});

function ping() {
  if (!stopped) api("ping", client).catch(showError);
}

window.addEventListener("pageshow", () => {
  if (!stopped) {
    ping();
    heartbeat = setInterval(ping, 30000);
  }
});
window.addEventListener("pagehide", () => {
  clearInterval(heartbeat);
  if (!stopped) api("client/leave", client, true);
});

run(async () => {
  const state = await api("bootstrap");
  config = state.config;
  presets = state.presets;
  for (const name of Object.keys(presets)) $("preset").add(new Option(name, name));
  $("preset").hidden = !Object.keys(presets).length;
  $("key-lock").toggleAttribute("hidden", config.openalex_configured);
  setSources(state.sources);
  if (state.job_id) return watch(state.job_id);
  if (state.snapshot) {
    snapshot = state.snapshot;
    if (snapshot.plan) fillPlan(snapshot.plan);
    $("sort").value = snapshot.default_sort;
    await screen();
  }
});
