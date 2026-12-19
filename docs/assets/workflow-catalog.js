(() => {
  const catalog = document.querySelector("[data-workflow-catalog]");
  if (!catalog) return;

  const form = catalog.querySelector("[data-workflow-controls]");
  const query = form.elements.namedItem("q");
  const tag = form.elements.namedItem("tag");
  const integration = form.elements.namedItem("integration");
  const sort = form.elements.namedItem("sort");
  const list = catalog.querySelector(".workflow-results");
  const entries = Array.from(list.children);
  const status = catalog.querySelector("[data-workflow-status]");
  const empty = catalog.querySelector("[data-workflow-empty]");
  const searchable = entries.map((entry) => ({
    entry,
    text: entry.dataset.workflowSearch.toLocaleLowerCase(),
    tags: JSON.parse(entry.dataset.workflowTags),
    integrations: JSON.parse(entry.dataset.workflowIntegrations),
  }));
  const params = new URLSearchParams(window.location.search);
  query.value = params.get("q") || "";
  tag.value = params.get("tag") || "";
  if (!tag.value) tag.value = "";
  integration.value = params.get("integration") || "";
  if (!integration.value) integration.value = "";
  sort.value = params.get("sort") === "za" ? "za" : "az";

  function update() {
    const words = query.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
    let visible = 0;
    for (const item of searchable) {
      const matches = words.every((word) => item.text.includes(word))
        && (!tag.value || item.tags.includes(tag.value))
        && (!integration.value || item.integrations.includes(integration.value));
      item.entry.hidden = !matches;
      if (matches) visible += 1;
    }
    const ordered = sort.value === "za" ? [...entries].reverse() : entries;
    for (const entry of ordered) list.append(entry);
    status.textContent = `${visible} of ${entries.length} workflows`;
    empty.hidden = visible !== 0;

    const next = new URL(window.location.href);
    for (const [key, value] of [["q", query.value], ["tag", tag.value], ["integration", integration.value], ["sort", sort.value === "za" ? "za" : ""]]) {
      if (value) next.searchParams.set(key, value);
      else next.searchParams.delete(key);
    }
    window.history.replaceState(null, "", next);
  }

  form.addEventListener("input", update);
  form.addEventListener("change", update);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    update();
  });
  form.addEventListener("reset", () => {
    query.value = "";
    tag.value = "";
    integration.value = "";
    sort.value = "az";
    update();
  });
  update();
  form.hidden = false;
})();
