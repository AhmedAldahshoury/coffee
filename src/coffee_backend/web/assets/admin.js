export function setupAdminPage({ request, byId, make, notice, variantName, parameterLabels }) {
  let viewer;
  let profile;
  let rangesPreview;
  let importPreview;
  let columns = [];
  let optionRevision = 0;
  let limitRevision = 0;
  let loadRevision = 0;
  let columnRevision = 0;

  async function run(button, noticeId, action) {
    button.disabled = true;
    notice(noticeId, "");
    try {
      await action();
    } catch (error) {
      notice(noticeId, error.message, true);
    } finally {
      button.disabled = false;
    }
  }

  function actionButton(label, action) {
    const button = make("button", "button secondary", label);
    button.type = "button";
    button.addEventListener("click", () => run(button, "admin-users-notice", action));
    return button;
  }

  function accountLabel(user) {
    const label = user.name ? `${user.name} (${user.email})` : user.email;
    return user.is_active ? label : `${label} · inactive`;
  }

  async function listAllUsers() {
    const all = [];
    let page = 1;
    while (true) {
      const { items, total } = await request(`/admin/users?page=${page}&page_size=100`);
      all.push(...items);
      if (!items.length || all.length >= total) return all;
      page += 1;
    }
  }

  async function loadUsers() {
    const revision = loadRevision;
    const current = await listAllUsers();
    if (revision !== loadRevision) return;
    const users = current;
    const list = byId("admin-user-list");
    const rows = users.map((user) => {
      const role = make("select");
      role.setAttribute("aria-label", `Role for ${user.email}`);
      role.append(new Option("Member", "member"), new Option("Admin", "admin"));
      role.value = user.role;

      async function updateAccess(change) {
        const saved = await request(`/admin/users/${user.id}`, {
          method: "PATCH",
          json: change,
        });
        if (saved.id === viewer.id && (!saved.is_active || saved.role !== "admin")) {
          window.location.assign("/");
          return;
        }
        await loadUsers();
        notice("admin-users-notice", "Account access updated.");
      }

      const buttons = make("div", "admin-user-actions");
      const save = actionButton("Save role", () => updateAccess({ role: role.value }));
      save.disabled = true;
      role.addEventListener("change", () => { save.disabled = role.value === user.role; });
      const toggle = actionButton(user.is_active ? "Deactivate" : "Reactivate",
        () => updateAccess({ is_active: !user.is_active }));
      buttons.append(role, save, toggle);
      if (user.id !== viewer.id) {
        buttons.append(actionButton("Reset password", async () => {
          if (!window.confirm(`Reset the password for ${user.email}? This signs them out on all devices.`)) return;
          const revision = loadRevision;
          hideTemporaryPassword();
          const issued = await request(`/admin/users/${user.id}/reset-password`, { method: "POST" });
          if (revision === loadRevision) showTemporaryPassword(issued);
        }));
      }
      const row = make("li");
      row.append(make("span", "", accountLabel(user)), buttons);
      return row;
    });
    list.replaceChildren(...rows);
    const owner = byId("admin-import-owner");
    const selected = owner.value || viewer.id;
    owner.replaceChildren(...users.map((user) => new Option(accountLabel(user), user.id)));
    owner.value = selected;
    if (!owner.value) owner.value = viewer.id;
    await loadTasters();
  }

  async function loadInvitations() {
    const revision = loadRevision;
    const invitations = await request("/admin/invitations");
    if (revision !== loadRevision) return;
    byId("admin-invitations").replaceChildren(...invitations.map((invitation) => {
      const row = make("li");
      const revoke = actionButton("Revoke", async () => {
        await request(`/admin/invitations/${invitation.id}`, { method: "DELETE" });
        byId("admin-invite-result").hidden = true;
        byId("admin-invite-link").value = "";
        await loadInvitations();
        notice("admin-users-notice", "Invitation revoked.");
      });
      row.append(make("span", "", `Invited: ${invitation.email}`), revoke);
      return row;
    }));
  }

  byId("admin-invite-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const email = byId("admin-invite-email");
    const revision = loadRevision;
    run(event.submitter, "admin-users-notice", async () => {
      const invited = await request("/admin/invitations", { json: { email: email.value.trim() } });
      if (revision !== loadRevision) return;
      const link = new URL("/join", window.location.origin);
      link.hash = invited.token;
      byId("admin-invite-link").value = link.href;
      byId("admin-invite-result").hidden = false;
      email.value = "";
      await loadInvitations();
      byId("admin-invite-link").focus();
      byId("admin-invite-link").select();
    });
  });

  async function copyValue(input, label) {
    try {
      await navigator.clipboard.writeText(input.value);
      notice("admin-users-notice", `${label} copied.`);
    } catch {
      input.focus();
      input.select();
      notice("admin-users-notice", `Copy the selected ${label.toLowerCase()}.`);
    }
  }

  byId("admin-copy-invite").addEventListener("click", () => {
    copyValue(byId("admin-invite-link"), "Invitation link");
  });

  function hideTemporaryPassword() {
    byId("admin-password-result").hidden = true;
    byId("admin-temporary-password").value = "";
    byId("admin-password-label").textContent = "Temporary password";
  }

  function showTemporaryPassword(issued) {
    byId("admin-password-label").textContent = `Temporary password for ${issued.email}`;
    const input = byId("admin-temporary-password");
    input.value = issued.temporary_password;
    byId("admin-password-result").hidden = false;
    input.focus();
    input.select();
  }

  byId("admin-create-user-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const json = {
      email: byId("admin-create-email").value.trim(),
      name: byId("admin-create-name").value.trim() || null,
    };
    const revision = loadRevision;
    hideTemporaryPassword();
    run(event.submitter, "admin-users-notice", async () => {
      const issued = await request("/admin/users", { json });
      if (revision !== loadRevision) return;
      event.target.reset();
      showTemporaryPassword(issued);
      await Promise.all([loadUsers(), loadInvitations()]);
    });
  });

  byId("admin-copy-password").addEventListener("click", () => {
    copyValue(byId("admin-temporary-password"), "Temporary password");
  });
  byId("admin-hide-password").addEventListener("click", hideTemporaryPassword);

  function invalidateRanges() {
    rangesPreview = null;
    byId("admin-save-limits").disabled = true;
    notice("admin-limits-notice", "");
  }

  async function loadProfile() {
    const revision = ++limitRevision;
    const option = byId("admin-variant").selectedOptions[0];
    invalidateRanges();
    profile = null;
    byId("admin-preview-limits").disabled = true;
    byId("admin-profile-version").textContent = "";
    byId("admin-ranges").replaceChildren();
    if (!option) return;
    try {
      const current = await request(`/methods/${option.dataset.method}/${option.value}`);
      if (revision !== limitRevision) return;
      showProfile(current);
    } catch (error) {
      if (revision === limitRevision) notice("admin-limits-notice", error.message, true);
    }
  }

  function showProfile(current) {
    profile = current;
    byId("admin-profile-version").textContent = `Active profile version ${profile.schema_version}`;
    const fields = profile.parameters.filter(({ type }) => type === "int" || type === "float");
    const labels = { ...parameterLabels, steep_s: "Steep time", plunge_s: "Press time" };
    const rows = fields.map((definition) => {
      const row = make("fieldset");
      const title = labels[definition.name] ?? definition.name;
      const legend = make("legend", "", definition.unit ? `${title} (${definition.unit})` : title);
      const group = make("div", "admin-range-inputs");
      for (const [key, labelText] of [["min", "Minimum"], ["max", "Maximum"], ["step", "Step"]]) {
        const label = make("label", "field", labelText);
        const input = make("input");
        input.type = "number";
        input.required = true;
        input.step = definition.type === "int" ? "1" : "any";
        input.name = `${definition.name}.${key}`;
        input.value = definition[key] ?? 1;
        label.append(input);
        group.append(label);
      }
      row.append(legend, group);
      return row;
    });
    byId("admin-ranges").replaceChildren(...rows);
    byId("admin-preview-limits").disabled = false;
  }

  async function loadMethods() {
    const { methods } = await request("/methods");
    const variants = methods.flatMap(({ method_id, variants }) => variants.map(({ variant_id }) => {
      const option = new Option(variantName(variant_id), variant_id);
      option.dataset.method = method_id;
      return option;
    }));
    const select = byId("admin-variant");
    select.replaceChildren(...variants);
    if (variants.some(({ value }) => value === "aeropress_inverted")) select.value = "aeropress_inverted";
    await loadProfile();
  }

  byId("admin-variant").addEventListener("change", loadProfile);
  byId("admin-ranges").addEventListener("input", invalidateRanges);
  byId("admin-limits-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!profile) return;
    const base = profile;
    const path = `/admin/optuna/${base.method_id}/${base.variant_id}`;
    const limits = {};
    for (const input of byId("admin-ranges").querySelectorAll("input")) {
      const [parameter, bound] = input.name.split(".");
      (limits[parameter] ??= {})[bound] = input.valueAsNumber;
    }
    const json = { expected_version: base.schema_version, limits };
    const inputs = [...byId("admin-ranges").querySelectorAll("input")];
    run(event.submitter, "admin-limits-notice", async () => {
      invalidateRanges();
      // Keep the preview tied to the exact values sent to the server.
      inputs.forEach((input) => { input.disabled = true; });
      try {
        const preview = await request(`${path}/preview`, { json });
        if (profile !== base) return;
        const changed = preview.current_version !== preview.proposed_version;
        if (changed) rangesPreview = { path, json };
        byId("admin-save-limits").disabled = !changed;
        notice("admin-limits-notice", changed
          ? `${preview.proposed_compatible} of ${preview.scored_brews} scored brews fit, compared with ${preview.current_compatible} now. Publishing creates version ${preview.proposed_version}.`
          : "These are the current limits.");
      } finally {
        inputs.forEach((input) => { input.disabled = false; });
      }
    });
  });

  byId("admin-save-limits").addEventListener("click", async (event) => {
    if (!rangesPreview) return;
    const { path, json } = rangesPreview;
    const button = event.currentTarget;
    const revision = limitRevision;
    const noticeId = "admin-limits-notice";
    await run(button, noticeId, async () => {
      const published = await request(path, { method: "PUT", json });
      if (revision !== limitRevision) return;
      invalidateRanges();
      showProfile(published);
      notice(noticeId, `Version ${published.schema_version} is active for new suggestions.`);
    });
    button.disabled = !rangesPreview;
  });

  function invalidateImport() {
    importPreview = null;
    byId("admin-apply-csv").disabled = true;
    notice("admin-csv-notice", "");
  }

  async function loadTasters() {
    const revision = ++optionRevision;
    const owner = byId("admin-import-owner").value;
    const fields = byId("admin-csv-mapping");
    if (!columns.length || !owner) return;
    const previous = new Map([...fields.querySelectorAll("select")].map((field) => [field.name, field.value]));
    byId("admin-preview-csv").disabled = true;
    const accounts = await request(`/admin/journal/owners/${owner}/tasters`);
    if (revision !== optionRevision) return;
    fields.replaceChildren(...columns.map((column) => {
      const label = make("label", "field", column);
      const select = make("select");
      select.name = column;
      select.append(new Option("Keep as guest rating", ""), ...accounts.map(
        (user) => new Option(accountLabel(user), user.id),
      ));
      if (accounts.some(({ id }) => previous.get(column) === id)) select.value = previous.get(column);
      label.append(select);
      return label;
    }));
    byId("admin-preview-csv").disabled = false;
  }

  const csvFile = byId("admin-csv-file");
  csvFile.addEventListener("change", async () => {
    const revision = ++columnRevision;
    optionRevision += 1;
    invalidateImport();
    columns = [];
    byId("admin-csv-mapping").replaceChildren();
    byId("admin-preview-csv").disabled = true;
    if (!csvFile.files.length) return;
    const form = new FormData();
    form.append("file", csvFile.files[0]);
    try {
      const result = await request("/admin/journal/columns", { method: "POST", form });
      if (revision !== columnRevision) return;
      columns = result.columns;
      if (columns.length) await loadTasters();
      else byId("admin-preview-csv").disabled = false;
    } catch (error) {
      if (revision === columnRevision) notice("admin-csv-notice", error.message, true);
    }
  });

  byId("admin-import-owner").addEventListener("change", () => {
    invalidateImport();
    byId("admin-csv-mapping").replaceChildren();
    loadTasters().catch((error) => notice("admin-csv-notice", error.message, true));
  });
  byId("admin-csv-mapping").addEventListener("change", invalidateImport);
  byId("admin-csv-corrections").addEventListener("input", invalidateImport);

  function corrections() {
    return byId("admin-csv-corrections").value.split("\n").map((line) => line.trim())
      .filter(Boolean).map((line) => {
        const match = /^(\d+):(.+)=([^=]+)$/.exec(line);
        if (!match) throw new Error("Use record:column=score for each correction.");
        const [, record, column, score] = match;
        if (!score.trim()) throw new Error("Enter a score after the equals sign.");
        return { record: Number(record), column: column.trim(), score: Number(score) };
      });
  }

  function uploadJournal(file, options, action) {
    const form = new FormData();
    form.append("file", file);
    form.append("options", JSON.stringify({ ...options, action }));
    return request("/admin/journal", { method: "POST", form });
  }

  byId("admin-import-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!csvFile.files.length) return;
    const file = csvFile.files[0];
    run(event.submitter, "admin-csv-notice", async () => {
      const fields = [...byId("admin-import-form").querySelectorAll("input, select, textarea")];
      const options = {
        owner_id: byId("admin-import-owner").value,
        mapping: Object.fromEntries([...byId("admin-csv-mapping").querySelectorAll("select")]
          .filter((select) => select.value).map(({ name, value }) => [name, value])),
        corrections: corrections(),
      };
      invalidateImport();
      fields.forEach((field) => { field.disabled = true; });
      try {
        const result = await uploadJournal(file, options, "preview");
        importPreview = { file, options };
        byId("admin-apply-csv").disabled = !result.brews;
        notice("admin-csv-notice",
          `${result.brews} brews, ${result.ratings} ratings, and ${result.failed} failed brews. ${result.compatible} scored brews fit the current Optuna limits. Unfinished rows skipped: ${result.unfinished}.`);
      } finally {
        fields.forEach((field) => { field.disabled = false; });
      }
    });
  });

  byId("admin-apply-csv").addEventListener("click", async (event) => {
    if (!importPreview) return;
    const { file, options } = importPreview;
    const button = event.currentTarget;
    const revision = columnRevision;
    await run(button, "admin-csv-notice", async () => {
      const result = await uploadJournal(file, options, "import");
      if (revision !== columnRevision) return;
      invalidateImport();
      notice("admin-csv-notice",
        `New brews saved: ${result.created}. Brews already in the journal: ${result.brews - result.created}.`);
    });
    button.disabled = !importPreview;
  });

  byId("admin-export-csv").addEventListener("click", (event) => {
    const revision = loadRevision;
    const noticeId = "admin-export-notice";
    run(event.currentTarget, noticeId, async () => {
      notice(noticeId, "Preparing brew history…");
      const csv = await request("/admin/journal/export", { blob: true });
      if (revision !== loadRevision) return;
      const url = URL.createObjectURL(csv);
      const link = make("a");
      link.href = url;
      link.download = "brews.csv";
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
      notice(noticeId, "Download started.");
    });
  });

  return {
    async open(user) {
      viewer = user;
      loadRevision += 1;
      byId("admin-controls").hidden = false;
      notice("admin-notice", "");
      try {
        await Promise.all([loadUsers(), loadInvitations(), loadMethods()]);
      } catch (error) {
        notice("admin-notice", error.message, true);
      }
    },
    reset() {
      loadRevision += 1;
      limitRevision += 1;
      columnRevision += 1;
      optionRevision += 1;
      byId("admin-controls").hidden = true;
      byId("admin-invite-form").reset();
      byId("admin-create-user-form").reset();
      hideTemporaryPassword();
      byId("admin-invite-result").hidden = true;
      byId("admin-invite-link").value = "";
      byId("admin-import-form").reset();
      for (const id of ["admin-user-list", "admin-invitations", "admin-csv-mapping", "admin-import-owner"]) {
        byId(id).replaceChildren();
      }
      columns = [];
      viewer = null;
      byId("admin-preview-csv").disabled = true;
      invalidateImport();
      invalidateRanges();
      notice("admin-export-notice", "");
    },
  };
}
