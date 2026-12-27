(() => {
  const catalog = document.querySelector("[data-extension-catalog]");
  if (!catalog) return;

  const form = catalog.querySelector("[data-extension-controls]");
  const fields = Object.fromEntries(
    ["q", "category", "effect", "tag", "sort"].map((name) => [name, form.elements.namedItem(name)])
  );
  const list = catalog.querySelector(".workflow-results");
  const entries = Array.from(list.children);
  const status = catalog.querySelector("[data-extension-status]");
  const empty = catalog.querySelector("[data-extension-empty]");
  const searchable = entries.map((entry) => ({
    entry,
    text: entry.dataset.extensionSearch.toLocaleLowerCase(),
    category: entry.dataset.extensionCategory,
    effect: entry.dataset.extensionEffect,
    tags: JSON.parse(entry.dataset.extensionTags),
  }));
  const params = new URLSearchParams(window.location.search);
  for (const name of ["q", "category", "effect", "tag"]) {
    fields[name].value = params.get(name) || "";
    if (!fields[name].value) fields[name].value = "";
  }
  fields.sort.value = params.get("sort") === "za" ? "za" : "az";

  function update() {
    const words = fields.q.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
    let visible = 0;
    for (const item of searchable) {
      const matches = words.every((word) => item.text.includes(word))
        && (!fields.category.value || item.category === fields.category.value)
        && (!fields.effect.value || item.effect === fields.effect.value)
        && (!fields.tag.value || item.tags.includes(fields.tag.value));
      item.entry.hidden = !matches;
      if (matches) visible += 1;
    }
    const ordered = fields.sort.value === "za" ? [...entries].reverse() : entries;
    for (const entry of ordered) list.append(entry);
    status.textContent = `${visible} of ${entries.length} extensions`;
    empty.hidden = visible !== 0;

    const next = new URL(window.location.href);
    for (const [name, field] of Object.entries(fields)) {
      const value = name === "sort" && field.value === "az" ? "" : field.value;
      if (value) next.searchParams.set(name, value);
      else next.searchParams.delete(name);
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
    for (const field of Object.values(fields)) field.value = "";
    fields.sort.value = "az";
    update();
  });
  update();
  form.hidden = false;
})();
