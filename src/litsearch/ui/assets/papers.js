const reasons = {
  ancillary: "附属记录", all_groups_matched: "命中全部主题组",
  abstract_available: "有摘要", group_matched: "命中主题组",
  multiple_retrieval_lists: "多个检索列表命中", top_10: "来源排名前 10",
  no_priority_signal: "无优先复核信号"
};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function link(label, address) {
  if (!address || !/^https?:\/\//i.test(address)) return document.createTextNode(label);
  const anchor = element("a", label);
  anchor.href = address;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  return anchor;
}

function abstractBlock(text) {
  const block = element("p", text, "abstract");
  block.tabIndex = 0;
  block.setAttribute("role", "button");
  block.setAttribute("aria-expanded", "false");
  block.title = "展开或收起摘要";
  block.onclick = () => block.setAttribute("aria-expanded", String(block.getAttribute("aria-expanded") === "false"));
  block.onkeydown = event => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      block.click();
    }
  };
  return block;
}

export function paper(item, selected, onSelect, onEnrich) {
  const card = element("article");
  const heading = element("div", "", "paper-head");
  const title = item.title || item.doi || "无标题";
  const doiLink = item.doi ? "https://doi.org/" + encodeURIComponent(item.doi).replaceAll("%2F", "/") : null;
  const name = element("h3");
  name.append(link(title, doiLink || item.landing_page_url || item.oa_url || item.pdf_url));
  if (item.enrichment_eligible) {
    const check = element("input");
    check.type = "checkbox";
    check.checked = selected;
    check.setAttribute("aria-label", "选择补摘要 · " + title);
    check.onchange = () => onSelect(item.rec_id, check.checked);
    heading.append(check);
  }
  heading.append(name);
  const info = [item.year, item.venue, item.authors.join(", ")];
  if (item.citation_count !== null) info.push("被引 " + item.citation_count);
  const meta = element("p", info.filter(Boolean).join("  ·  "), "meta");
  meta.title = meta.textContent;
  card.append(heading, meta);
  if (item.abstract) card.append(abstractBlock(item.abstract));

  const actions = element("div", "", "paper-actions");
  const bucket = element("span", item.bucket, "bucket " + item.bucket);
  bucket.title = item.bucket_reasons.map(reason => reasons[reason]).join("、");
  actions.append(bucket, element("span", item.sources.join(" / ")));
  if (item.doi) actions.append(link(item.doi, doiLink));
  if (item.pdf_url) actions.append(link("PDF ↗", item.pdf_url));
  if (item.oa_url && item.oa_url !== item.pdf_url) actions.append(link("开放阅读 ↗", item.oa_url));
  actions.append(element("div", "", "spacer"));
  if (item.enrichment_eligible) {
    const enrich = element("button", "补摘要", "outline");
    enrich.onclick = () => onEnrich([item.rec_id]);
    actions.append(enrich);
  } else if (!item.abstract) {
    actions.append(element("span", item.enrichment_status === "not_found" ? "未查到" : "无 DOI"));
  }
  card.append(actions);
  return card;
}
