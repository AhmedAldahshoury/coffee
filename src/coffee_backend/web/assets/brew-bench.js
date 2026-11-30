import { setupAccountPage } from "./account.js";
import { setupAdminPage } from "./admin.js";

const API = "/api/v1";
const SHARED_PAGE_SIZE = 20;
const byId = (id) => document.getElementById(id);
const controls = {
  variant: byId("variant"),
  bean: byId("bean"),
  equipment: byId("equipment"),
  members: byId("member-fields"),
  recipe: byId("get-recipe"),
  repeat: byId("repeat-best"),
  score: byId("score"),
  failed: byId("failed"),
  comments: byId("comments"),
  submit: byId("submit-result"),
};
const STORAGE_PREFIX = "brew-bench:";
let invitationToken = window.location.pathname === "/join" ? window.location.hash.slice(1) : "";
let publicRegistration = true;
let passwordSetupToken = null;
const VARIANT_NAMES = {
  aeropress_standard: "AeroPress Standard",
  aeropress_inverted: "AeroPress Inverted",
  v60_default: "V60",
};
const PARAMETER_LABELS = {
  agitation: "Agitation",
  bloom_ratio: "Bloom ratio",
  bloom_s: "Bloom",
  dose_g: "Coffee dose",
  grind_step: "Grind setting",
  plunge_s: "Plunge",
  pours: "Pours",
  ratio: "Coffee-to-water ratio",
  steep_s: "Steep",
  stir_count: "Stirs",
  temp_c: "Water temperature",
  total_time_s: "Total time",
  water_g: "Water",
};
const PARAMETER_UNITS = {
  bloom_s: "s",
  dose_g: "g",
  plunge_s: "s",
  steep_s: "s",
  temp_c: "°C",
  total_time_s: "s",
  water_g: "g",
};
const state = {
  token: readStorage(sessionStorage, "token"),
  user: null,
  catalog: { variants: [], beans: [], equipment: [], members: [] },
  profile: null,
  draft: null,
  best: null,
  authMode: "login",
  assetType: null,
  busy: false,
  contextRevision: 0,
  sharedRevision: 0,
  sharedPage: 0,
  sharedBrews: [],
};
const dateFormat = Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const numberFormat = Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const timers = new Set();

function make(tag, className, text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text != null) result.textContent = text;
  return result;
}

function readStorage(storage, key) {
  try {
    return JSON.parse(storage.getItem(STORAGE_PREFIX + key));
  } catch {
    return null;
  }
}

function writeStorage(storage, key, value) {
  try {
    if (value === null) storage.removeItem(STORAGE_PREFIX + key);
    else storage.setItem(STORAGE_PREFIX + key, JSON.stringify(value));
  } catch {
    // Storage can be disabled by the browser. The current session can still be used.
  }
}

function notice(id, text, error = false) {
  const target = byId(id);
  target.textContent = text;
  target.hidden = !text;
  target.classList.toggle("error", error);
}

function errorMessage(body, fallback) {
  if (!body || typeof body !== "object") return fallback;
  if (Array.isArray(body.detail)) {
    return body.detail.map((error) => {
      const field = error.loc?.at(-1);
      return field ? `${field}: ${error.msg}` : error.msg;
    }).join(" ");
  }
  if (body.fields && typeof body.fields === "object") {
    return Object.entries(body.fields)
      .map(([name, reason]) => `${PARAMETER_LABELS[name] ?? name}: ${reason}`)
      .join(" ");
  }
  return typeof body.detail === "string" ? body.detail : fallback;
}

class RequestError extends Error {
  constructor(status, message, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request(path, { json, form, method, idempotencyKey, blob = false, auth = true, authToken } = {}) {
  const headers = { Accept: blob ? "*/*" : "application/json" };
  const bearer = authToken ?? (auth ? state.token : null);
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (json !== undefined) headers["Content-Type"] = "application/json";
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  let response;
  try {
    response = await fetch(API + path, {
      method: method ?? (json === undefined ? "GET" : "POST"),
      headers,
      body: form ?? (json === undefined ? undefined : JSON.stringify(json)),
      cache: "no-store",
    });
  } catch {
    throw new RequestError(0, "The server could not be reached. Check your connection and try again.");
  }
  if (blob && response.ok) return response.blob();
  let body;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    if (response.status === 401 && auth && bearer && state.token === bearer) {
      const message = "Your session expired. Sign in to continue.";
      endSession(message);
      throw new RequestError(response.status, message, body?.code);
    }
    const fallback = response.status >= 500 ? "The server could not finish this request. Try again." : "The request could not be completed.";
    throw new RequestError(response.status, errorMessage(body, fallback), body?.code);
  }
  return body;
}

function setSessionToken(token) {
  state.token = token;
  writeStorage(sessionStorage, "token", token);
}

async function changePassword(payload) {
  const current = state.token;
  const response = await request("/auth/change-password", { json: payload });
  if (state.token === current) setSessionToken(response.access_token);
}

const loadAccountPage = setupAccountPage({ request, byId, make, notice, changePassword });
const adminPage = setupAdminPage({
  request, byId, make, notice, variantName, parameterLabels: PARAMETER_LABELS,
});

function variantName(variant) {
  return VARIANT_NAMES[variant] ?? variant?.replaceAll("_", " ") ?? "";
}

function coffeeName(beanId) {
  if (!beanId) return "Unassigned coffee";
  return state.catalog.beans.find(({ id }) => id === beanId)?.name ?? "Shared coffee";
}

function memberName(memberId, names = {}) {
  if (names?.[memberId]) return names[memberId];
  if (memberId === state.user?.id) return "You";
  const member = state.catalog.members.find(({ id }) => id === memberId);
  return member?.name ?? member?.email ?? "Member";
}

function memberLabels(ids, names) {
  const members = ids.map((id) => ({ id, name: memberName(id, names) }));
  const counts = new Map();
  for (const { name } of members) {
    const key = name.toLowerCase();
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return members.map(({ id, name }) => {
    if (counts.get(name.toLowerCase()) === 1) return { id, name };
    const email = id === state.user?.id ? state.user.email :
      state.catalog.members.find((member) => member.id === id)?.email;
    return { id, name: email ? `${name} (${email})` : name };
  });
}

function snapshotMemberNames(ids) {
  return Object.fromEntries(memberLabels(ids).map(({ id, name }) => [id, name]));
}

function renderMemberOptions(context) {
  const selected = context.member_ids ?? [];
  const assigned = new Set([state.user.id, ...state.catalog.members.map(({ id }) => id)]);
  // Keep unavailable names visible on saved drafts so they can be reviewed or discarded.
  const memberIds = state.draft ? [...new Set([...assigned, ...selected])] : [...assigned];
  const options = memberLabels(memberIds, state.draft?.memberNames).map(({ id, name }) => {
    const input = make("input");
    input.type = "checkbox";
    input.value = id;
    input.checked = selected.includes(id);
    const label = make("label", "check");
    label.append(input, document.createTextNode(name));
    return label;
  });
  byId("member-options").replaceChildren(...options);
  const legacy = context.tasters ?? [];
  const status = byId("member-status");
  status.hidden = !legacy.length;
  status.textContent = legacy.length ? `Guest tasters for this saved recipe: ${legacy.join(", ")}` : "";
}

function currentContext() {
  const variant = controls.variant.selectedOptions[0];
  return {
    method_id: variant?.dataset.method,
    variant_id: variant?.value,
    bean_id: controls.bean.value || null,
    equipment_id: controls.equipment.value || null,
    member_ids: Array.from(byId("member-options").querySelectorAll(":checked"), ({ value }) => value),
  };
}

function contextQuery(context, { unassigned = false } = {}) {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(context)) {
    if (Array.isArray(value)) value.forEach((item) => query.append(name, item));
    else if (value != null) query.set(name, value);
    else if (unassigned) query.set(name, "none");
  }
  return query;
}

function fillSelect(select, options, selected, placeholder) {
  const rows = options.map(({ value, label, method }) => {
    const option = new Option(label, value);
    if (method) option.dataset.method = method;
    return option;
  });
  if (placeholder) rows.unshift(new Option(placeholder, ""));
  select.replaceChildren(...rows);
  if (rows.some(({ value }) => value === selected)) select.value = selected;
}

function applyContext(context = {}) {
  renderMemberOptions(context);
  const selectedVariant = context.variant_id || "aeropress_standard";
  fillSelect(controls.variant, state.catalog.variants, selectedVariant);
  const beans = state.catalog.beans.map((bean) => ({
    value: bean.id,
    label: bean.roaster ? `${bean.name} · ${bean.roaster}` : bean.name,
  }));
  if (context.bean_id && !beans.some(({ value }) => value === context.bean_id)) {
    beans.push({ value: context.bean_id, label: "Shared coffee" });
  }
  fillSelect(controls.bean, beans, context.bean_id, "Unassigned coffee");
  const equipment = state.catalog.equipment
    .filter(({ method }) => method === currentContext().method_id)
    .map((gear) => ({
      value: gear.id,
      label: gear.details?.name ?? gear.grinder_model ?? gear.filter_type ?? "Equipment",
      method: gear.method,
    }));
  const knownEquipment = state.catalog.equipment.some(({ id }) => id === context.equipment_id);
  if (context.equipment_id && !knownEquipment) {
    equipment.push({
      value: context.equipment_id, label: "Shared equipment", method: context.method_id,
    });
  }
  fillSelect(controls.equipment, equipment, context.equipment_id, "No equipment selected");
}

function saveDraft() {
  if (state.user) writeStorage(localStorage, `draft:${state.user.id}`, state.draft);
}

function saveContext() {
  if (state.user) writeStorage(localStorage, `context:${state.user.id}`, currentContext());
}

function resetResult() {
  byId("recipe-card").hidden = true;
  byId("result-card").hidden = true;
  byId("actual-fields").replaceChildren();
  byId("actual").open = false;
  byId("result-form").reset();
  byId("past-date").disabled = true;
  byId("past-date").required = false;
  byId("discard-draft").hidden = true;
  notice("result-notice", "");
  clearTimers();
}

function endSession(message = "") {
  setSessionToken(null);
  state.user = null;
  state.draft = null;
  state.best = null;
  state.contextRevision++;
  state.sharedRevision++;
  state.sharedPage = 0;
  state.sharedBrews = [];
  byId("account").hidden = true;
  byId("workspace").hidden = true;
  byId("account-page").hidden = true;
  byId("admin-page").hidden = true;
  byId("admin-link").hidden = true;
  adminPage.reset();
  byId("welcome").hidden = false;
  byId("password").value = "";
  byId("change-password-form").reset();
  notice("account-password-notice", "");
  showPasswordSetup(null);
  byId("locks").open = false;
  resetResult();
  setAuthMode("login");
  notice("auth-notice", message, Boolean(message));
  byId("email").focus();
}

function showPasswordSetup(token) {
  passwordSetupToken = token;
  byId("password-setup-form").reset();
  byId("password-setup-form").hidden = !token;
  byId("auth-form").hidden = Boolean(token);
  notice("password-setup-notice", "");
  if (token) byId("setup-password").focus();
}

async function completePasswordSetup(event) {
  event.preventDefault();
  const token = passwordSetupToken;
  if (!token) return;
  const newPassword = byId("setup-password").value;
  if (newPassword !== byId("setup-confirm").value) {
    notice("password-setup-notice", "The passwords must match.", true);
    return;
  }
  event.submitter.disabled = true;
  byId("password-setup-cancel").disabled = true;
  notice("password-setup-notice", "Saving your password…");
  try {
    const completed = await request("/auth/complete-password-setup", {
      auth: false, authToken: token, json: { new_password: newPassword },
    });
    showPasswordSetup(null);
    setSessionToken(completed.access_token);
    await openWorkspace();
  } catch (error) {
    if (error.status === 401 || error.status === 409) {
      showPasswordSetup(null);
      notice("auth-notice", "Sign in again. If your temporary password has expired, ask an admin for a new one.", true);
      byId("password").focus();
    } else {
      notice(passwordSetupToken ? "password-setup-notice" : "auth-notice", error.message, true);
    }
  } finally {
    event.submitter.disabled = false;
    byId("password-setup-cancel").disabled = false;
  }
}

function setAuthMode(mode) {
  state.authMode = mode;
  const invited = mode === "invite";
  const signingUp = mode === "register";
  const creating = invited || signingUp;
  byId("auth-heading").textContent = invited ? "Accept invitation" : creating ? "Create an account" : "Sign in";
  byId("auth-intro").textContent = invited ? "Choose a password for your Brew Bench account." :
    creating ? "Save your recipes and tasting scores." : "Pick up where you left off.";
  byId("auth-submit").textContent = creating ? "Create account" : "Sign in";
  byId("auth-email-label").hidden = invited;
  byId("email").hidden = invited;
  byId("email").required = !invited;
  byId("password").minLength = invited ? 8 : 0;
  byId("auth-switch").hidden = invited || !publicRegistration;
  byId("auth-question").textContent = signingUp ? "Already have an account?" : "New to Brew Bench?";
  byId("auth-mode").textContent = signingUp ? "Sign in" : "Create account";
  byId("password").autocomplete = creating ? "new-password" : "current-password";
}

async function signIn(event) {
  event.preventDefault();
  const credentials = { email: byId("email").value.trim(), password: byId("password").value };
  const registering = state.authMode === "register";
  const invited = state.authMode === "invite";
  byId("auth-submit").disabled = true;
  byId("auth-mode").disabled = true;
  notice("auth-notice", registering || invited ? "Creating your account…" : "Signing in…");
  try {
    if (registering) {
      await request("/auth/register", { json: credentials, auth: false });
      setAuthMode("login");
    }
    if (invited) {
      const joined = await request("/auth/accept-invitation", {
        json: { token: invitationToken, password: credentials.password },
        auth: false,
      });
      invitationToken = "";
      credentials.email = joined.email;
      byId("email").value = joined.email;
      window.history.replaceState(null, "", "/");
      setAuthMode("login");
    }
    const login = await request("/auth/login", { json: credentials, auth: false });
    byId("password").value = "";
    if (login.password_change_required) {
      setSessionToken(null);
      setAuthMode("login");
      notice("auth-notice", "");
      showPasswordSetup(login.password_setup_token);
      return;
    }
    setSessionToken(login.access_token);
    await openWorkspace();
  } catch (error) {
    notice("auth-notice", error.message, true);
  } finally {
    byId("auth-submit").disabled = false;
    byId("auth-mode").disabled = false;
  }
}

async function openWorkspace() {
  const page = window.location.pathname;
  if (page === "/account" || page === "/admin") {
    state.user = await request("/auth/me");
    byId("account-name").textContent = state.user.name ?? state.user.email;
    byId("account").hidden = false;
    byId("admin-link").hidden = state.user.role !== "admin";
    byId("welcome").hidden = true;
    if (page === "/account") {
      byId("account-page").hidden = false;
      await loadAccountPage();
    } else {
      byId("admin-page").hidden = false;
      if (state.user.role === "admin") await adminPage.open(state.user);
      else notice("admin-notice", "Administrator access is required.", true);
    }
    return;
  }
  const [user, methods, beans, equipment, members] = await Promise.all([
    request("/auth/me"),
    request("/methods", { auth: false }),
    request("/beans"),
    request("/equipment"),
    request("/account/brew-tasters"),
  ]);
  state.user = user;
  state.catalog = {
    variants: methods.methods.flatMap(({ method_id, variants }) =>
      [...new Set(variants.map(({ variant_id }) => variant_id).filter(Boolean))]
        .map((value) => ({ value, method: method_id, label: variantName(value) }))),
    beans,
    equipment,
    members,
  };
  byId("manage-brew-connections").hidden = user.role === "admin";
  byId("member-help").textContent = user.role === "admin"
    ? "Choose any active account. Leave everyone unchecked to brew solo."
    : "Leave everyone unchecked to brew solo.";
  state.draft = readStorage(localStorage, `draft:${user.id}`);
  applyContext(state.draft?.context ?? readStorage(localStorage, `context:${user.id}`) ?? {});
  byId("account-name").textContent = user.name ?? user.email;
  byId("account").hidden = false;
  byId("admin-link").hidden = user.role !== "admin";
  byId("workspace").hidden = false;
  byId("welcome").hidden = true;
  notice("workspace-notice", "");
  updateSetupControls();
  if (state.draft?.suggestion?.id) await recoverDraft();
  else if (state.draft?.manual) await showDraft();
  await Promise.all([refreshContext(), refreshSharedHistory()]);
}

function updateSetupControls() {
  const active = Boolean(state.draft);
  for (const control of [
    controls.variant, controls.bean, controls.equipment, controls.members, controls.recipe,
    byId("add-bean"), byId("add-equipment"), byId("lock-fields"), byId("log-past-brew"),
  ]) control.disabled = active || state.busy;
  controls.repeat.disabled = !canRepeat();
  document.querySelectorAll("[data-tasting-repeat], [data-shared-action]").forEach((button) => {
    button.disabled = !canRepeat();
  });
  byId("setup-locked").hidden = !active;
  byId("setup-locked").textContent = state.draft && isCompleted(state.draft.suggestion) ? "Brew saved" : "In progress";
  byId("setup-hint").textContent = active || state.busy ? "" : "A recipe uses the selected coffee and equipment.";
}

async function refreshContext() {
  const context = state.draft?.context ?? currentContext();
  if (!context.method_id) return;
  const revision = ++state.contextRevision;
  const memberCount = context.member_ids?.length ?? 0;
  const guestCount = context.tasters?.length ?? 0;
  const tasting = memberCount || guestCount;
  const endpoint = memberCount ? "member-recipes" : guestCount ? "tasting-recipes" : "best-recipe";
  const { member_ids, tasters, ...setup } = context;
  const historyQuery = contextQuery(setup, { unassigned: true });
  historyQuery.delete("method_id");
  historyQuery.set("method", context.method_id);
  historyQuery.set("page", "1");
  historyQuery.set("page_size", "8");
  byId("best-recipe").replaceChildren(make("p", "muted", "Checking this setup…"));
  byId("brew-history").replaceChildren(make("p", "muted", "Loading recent brews…"));
  controls.repeat.hidden = true;
  const [profile, best, history] = await Promise.allSettled([
    getProfile(context),
    request(`/analytics/${endpoint}?${contextQuery(context)}`),
    tasting ? Promise.resolve(null) : request(`/brews?${historyQuery}`),
  ]);
  if (revision !== state.contextRevision) return;
  state.profile = profile.status === "fulfilled" ? profile.value : null;
  renderParameterFields(byId("lock-fields"), fieldsFor(state.profile), {}, true);
  byId("best-heading").textContent = tasting ? "Tasting results" : "Highest-rated brew";
  if (tasting) renderTastingRecipes(best.status === "fulfilled" ? best.value : null, tasting, !guestCount);
  else renderBest(best.status === "fulfilled" ? best.value : null);
  if (best.status === "rejected") {
    byId("best-recipe").replaceChildren(make("p", "muted", best.reason.message));
  }
  if (tasting) {
    renderHistory(best.status === "fulfilled" ? best.value.recent : []);
  } else if (history.status === "fulfilled") {
    renderHistory(history.value.items ?? history.value);
  } else {
    byId("brew-history").replaceChildren(make("p", "muted", history.reason.message));
  }
}

function getProfile(context, version) {
  const suffix = version ? `?profile_version=${encodeURIComponent(version)}` : "";
  return request(
    `/methods/${encodeURIComponent(context.method_id)}/${encodeURIComponent(context.variant_id)}${suffix}`,
    { auth: false },
  );
}

function fieldsFor(profile, values = {}) {
  if (profile?.parameters) return profile.parameters;
  return Object.entries(values).map(([name, value]) => ({
    name,
    type: typeof value === "number" ? (Number.isInteger(value) ? "int" : "float") : typeof value,
    default: value,
    unit: PARAMETER_UNITS[name],
  }));
}

function fieldLabel(name) {
  return PARAMETER_LABELS[name] ?? name.replaceAll("_", " ");
}

function displayValue(name, value, definitions) {
  const unit = PARAMETER_UNITS[name] ?? definitions?.find((item) => item.name === name)?.unit;
  const shown = typeof value === "number" ? numberFormat.format(value) : String(value);
  return unit && !["steps", "count"].includes(unit) ? `${shown} ${unit}` : shown;
}

function renderValues(target, values, definitions) {
  const rows = Object.entries(values).map(([key, value]) => {
    const row = make("div");
    row.append(make("dt", "", fieldLabel(key)), make("dd", "", displayValue(key, value, definitions)));
    return row;
  });
  target.replaceChildren(...rows);
}

function makeParameterInput(parameter, id, value) {
  const input = make("input");
  input.id = id;
  input.dataset.parameter = parameter.name;
  if (parameter.type === "bool" || parameter.type === "boolean") {
    input.type = "checkbox";
    input.checked = Boolean(value);
    return input;
  }
  input.required = true;
  if (["int", "float"].includes(parameter.type)) {
    input.type = "number";
    input.inputMode = parameter.type === "int" ? "numeric" : "decimal";
    input.step = String(parameter.step ?? (parameter.type === "int" ? 1 : "any"));
    if (parameter.min != null) input.min = String(parameter.min);
    if (parameter.max != null) input.max = String(parameter.max);
  } else {
    input.type = "text";
  }
  input.value = value == null ? "" : String(value);
  return input;
}

function renderParameterFields(container, parameters, values, lockable) {
  const entries = parameters.map((parameter) => {
    const id = `${lockable ? "lock" : "actual"}-${parameter.name}`;
    const field = make("div", "field");
    const unit = parameter.unit ?? PARAMETER_UNITS[parameter.name];
    const label = make("label", "", `${fieldLabel(parameter.name)}${unit && !["steps", "count"].includes(unit) ? ` (${unit})` : ""}`);
    label.htmlFor = id;
    const value = Object.hasOwn(values, parameter.name) ? values[parameter.name] : parameter.default;
    const input = makeParameterInput(parameter, id, value);
    field.append(label, input);
    if (lockable) {
      const lockLabel = make("label", "check");
      const toggle = make("input");
      toggle.type = "checkbox";
      toggle.checked = Object.hasOwn(values, parameter.name);
      toggle.setAttribute("aria-label", `Lock ${fieldLabel(parameter.name)}`);
      input.disabled = !toggle.checked;
      toggle.addEventListener("change", () => { input.disabled = !toggle.checked; });
      lockLabel.append(toggle, document.createTextNode("Lock this value"));
      field.append(lockLabel);
    }
    return field;
  });
  if (container.tagName === "FIELDSET") {
    const legend = make("legend", "visually-hidden", "Variables to lock");
    entries.unshift(legend);
  }
  container.replaceChildren(...entries);
}

function parameterValues(container) {
  const entries = Array.from(container.querySelectorAll("[data-parameter]"))
    .filter((input) => !input.disabled)
    .map((input) => {
      let value = input.value;
      if (input.type === "checkbox") value = input.checked;
      if (input.type === "number") value = Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : null;
      return [input.dataset.parameter, value];
    });
  return Object.fromEntries(entries);
}

function isPending(suggestion) {
  return ["pending", "processing", "retryable"].includes(suggestion.feedback_status)
    || ["pending", "processing"].includes(suggestion.status);
}

function isCompleted(suggestion) {
  return Boolean(suggestion.brew_id) && !isPending(suggestion);
}

function canRepeat() {
  return !state.busy && (!state.draft || isCompleted(state.draft.suggestion));
}

function displayedParameters(draft) {
  return draft.suggestion.actual_params ?? draft.payload?.parameters
    ?? draft.renderedParams ?? draft.suggestion.suggested_params;
}

async function requestRecipe(repeatBrewId = null) {
  if (state.busy || state.draft) return;
  const context = currentContext();
  if (!context.method_id) return;
  const locked = parameterValues(byId("lock-fields"));
  const extra = repeatBrewId ? { repeat_brew_id: repeatBrewId } : { locked_params: locked };
  state.busy = true;
  updateSetupControls();
  notice("workspace-notice", repeatBrewId ? "Preparing this recipe again…" : "Finding a recipe…");
  try {
    const suggestion = await request("/optimisation/suggest", { json: { ...context, ...extra } });
    state.draft = {
      suggestion,
      context,
      actual: suggestion.suggested_params,
      memberNames: snapshotMemberNames(context.member_ids),
    };
    saveDraft();
    notice("workspace-notice", "");
    await showDraft({ focus: true });
  } catch (error) {
    notice("workspace-notice", error.message, true);
  } finally {
    state.busy = false;
    updateSetupControls();
  }
}

async function recoverDraft() {
  const draft = state.draft;
  if (!draft) return;
  try {
    const refreshed = await request(`/optimisation/suggestions/${encodeURIComponent(draft.suggestion.id)}`);
    if (state.draft !== draft) return;
    draft.suggestion = refreshed;
    if (refreshed.variant_id && refreshed.method_id) {
      draft.context = {
        method_id: refreshed.method_id,
        variant_id: refreshed.variant_id,
        bean_id: refreshed.bean_id,
        equipment_id: refreshed.equipment_id,
        tasters: refreshed.tasters ?? [],
        member_ids: refreshed.member_ids ?? draft.context.member_ids ?? [],
      };
      applyContext(draft.context);
    }
    saveDraft();
  } catch (error) {
    if (error.status === 404) {
      beginNewPlan();
      notice("workspace-notice", "The saved suggestion is unavailable. You can get a new recipe.");
      return;
    }
    if (state.draft !== draft) return;
    notice("workspace-notice", "The saved recipe was recovered from this browser. The server could not confirm its status.", true);
  }
  await showDraft();
}

async function showDraft({ focus = false } = {}) {
  const draft = state.draft;
  if (!draft) return;
  const { context, suggestion } = draft;
  byId("recipe-card").hidden = Boolean(draft.manual);
  byId("result-card").hidden = false;
  byId("result-heading").textContent = draft.manual ? "Log a past brew" : "Log the brew";
  byId("actual-heading").textContent = draft.manual ? "Brew settings" : "Edit the settings you brewed";
  byId("past-date-field").hidden = !draft.manual;
  byId("past-date").disabled = !draft.manual;
  byId("past-date").required = Boolean(draft.manual);
  byId("past-date").value = draft.brewedAt ?? "";
  byId("recipe-context").textContent = `${variantName(context.variant_id)} · ${coffeeName(context.bean_id)}`;
  byId("recipe-heading").textContent = isCompleted(suggestion) ? "Recipe brewed" : "Your recipe";
  renderValues(byId("recipe-values"), displayedParameters(draft));
  renderParameterFields(
    byId("actual-fields"), fieldsFor(null, suggestion.suggested_params),
    draft.actual ?? suggestion.suggested_params, false,
  );
  controls.score.value = draft.score ?? "";
  renderTasterScores(draft);
  controls.failed.checked = draft.failed ?? false;
  controls.comments.value = draft.comments ?? "";
  byId("actual").open = Boolean(draft.edited);
  updateScoreField();
  updateResultControls();
  if (focus) byId(draft.manual ? "result-heading" : "recipe-heading").scrollIntoView({ block: "start", behavior: "smooth" });

  const [profile] = await Promise.allSettled([
    getProfile(context, draft.payload?.profile_version ?? suggestion.profile_version),
    draft.manual ? Promise.resolve() : refreshSteps(false),
  ]);
  if (state.draft !== draft || profile.status !== "fulfilled" || draft.payload) return;
  renderParameterFields(
    byId("actual-fields"), fieldsFor(profile.value, suggestion.suggested_params),
    draft.actual ?? suggestion.suggested_params, false,
  );
  renderValues(byId("recipe-values"), displayedParameters(draft), profile.value.parameters);
}

function localNow() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

async function logPastBrew() {
  if (state.busy || state.draft) return;
  const context = currentContext();
  if (!context.method_id) return;
  state.busy = true;
  updateSetupControls();
  notice("workspace-notice", "");
  try {
    const profile = await getProfile(context);
    const parameters = Object.fromEntries(profile.parameters.map(({ name, default: value }) => [name, value]));
    state.draft = {
      manual: true,
      context,
      suggestion: { profile_version: profile.schema_version, suggested_params: parameters },
      memberNames: snapshotMemberNames(context.member_ids),
      actual: parameters,
      brewedAt: localNow(),
      edited: true,
    };
    saveDraft();
    await showDraft({ focus: true });
  } catch (error) {
    notice("workspace-notice", error.message, true);
  } finally {
    state.busy = false;
    updateSetupControls();
  }
}

async function refreshSteps(useActual) {
  const draft = state.draft;
  if (!draft) return;
  const steps = byId("recipe-steps");
  const retry = byId("refresh-steps");
  const parameters = useActual ? parameterValues(byId("actual-fields")) : displayedParameters(draft);
  const query = new URLSearchParams({
    method_id: draft.context.method_id,
    variant_id: draft.context.variant_id,
    params: JSON.stringify(parameters),
  });
  const version = draft.payload?.profile_version ?? draft.suggestion.profile_version;
  if (version) query.set("profile_version", version);
  try {
    const result = await request(`/recipes/render?${query}`, { auth: false });
    if (state.draft !== draft) return;
    clearTimers();
    steps.replaceChildren(...result.steps.map((step, index) => {
      const item = make("li");
      item.append(make("span", "", step.text));
      if (step.timer_seconds) item.append(timerControls(step.timer_seconds, index + 1));
      return item;
    }));
    retry.hidden = isCompleted(draft.suggestion);
    retry.textContent = "Refresh steps with edited settings";
    if (useActual) {
      draft.renderedParams = result.parameters ?? parameters;
      saveDraft();
      renderValues(byId("recipe-values"), result.parameters ?? parameters);
      notice("result-notice", "Recipe steps updated.");
    }
  } catch (error) {
    if (state.draft !== draft) return;
    retry.hidden = false;
    retry.textContent = "Retry loading recipe steps";
    if (!steps.children.length) steps.replaceChildren(make("li", "muted", error.message));
    else notice("result-notice", error.message, true);
  }
}

function clearTimers() {
  for (const timer of timers) timer.stop();
  timers.clear();
  byId("recipe-steps").replaceChildren();
}

function timerControls(seconds, step) {
  const group = make("div", "timer-controls");
  const time = make("span", "timer-time");
  const start = make("button", "button secondary", "Start");
  const reset = make("button", "button secondary", "Reset");
  const announcement = make("span", "visually-hidden");
  announcement.setAttribute("role", "status");
  start.type = reset.type = "button";
  reset.setAttribute("aria-label", `Reset timer for step ${step}`);
  let remaining = seconds * 1000;
  let deadline = 0;
  let interval = null;

  function display() {
    const whole = Math.ceil(remaining / 1000);
    time.textContent = `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
    start.textContent = interval ? "Pause" : remaining === 0 || remaining === seconds * 1000 ? "Start" : "Resume";
    start.setAttribute("aria-label", `${start.textContent} timer for step ${step}`);
  }

  function stop() {
    if (interval) clearInterval(interval);
    interval = null;
    display();
  }

  function tick() {
    remaining = Math.max(0, deadline - Date.now());
    if (remaining === 0) {
      stop();
      announcement.textContent = `Step ${step} timer finished.`;
    } else display();
  }

  start.addEventListener("click", () => {
    if (interval) {
      tick();
      stop();
      return;
    }
    if (remaining === 0) remaining = seconds * 1000;
    announcement.textContent = "";
    deadline = Date.now() + remaining;
    interval = setInterval(tick, 200);
    display();
  });
  reset.addEventListener("click", () => {
    stop();
    remaining = seconds * 1000;
    announcement.textContent = "";
    display();
  });
  timers.add({ stop });
  display();
  group.append(time, start, reset, announcement);
  return group;
}

function updateScoreField() {
  const individual = Boolean(state.draft && resultRoster(state.draft));
  byId("solo-score").hidden = individual;
  byId("taster-scores").hidden = !individual;
  controls.score.disabled = individual || controls.failed.checked;
  controls.score.required = !controls.score.disabled;
  byId("taster-scores").disabled = !individual || controls.failed.checked;
}

function resultRoster(draft) {
  const members = draft.suggestion.member_ids ?? draft.context.member_ids ?? [];
  const guests = draft.suggestion.tasters ?? draft.context.tasters ?? [];
  if (members.length) {
    const names = { ...draft.memberNames, ...draft.suggestion.member_names };
    return {
      field: "member_scores",
      tasters: memberLabels(members, names),
    };
  }
  if (guests.length) return { field: "taster_scores", tasters: guests.map((id) => ({ id, name: id })) };
  return null;
}

function renderTasterScores(draft) {
  const roster = resultRoster(draft);
  const fields = (roster?.tasters ?? []).map(({ id, name }, index) => {
    const label = make("label", "field", name);
    const input = make("input");
    input.id = `taster-score-${index}`;
    input.dataset.taster = id;
    input.type = "number";
    input.min = "0";
    input.max = "10";
    input.step = "any";
    input.inputMode = "decimal";
    input.required = true;
    input.value = draft.tasterScores?.[id] ?? "";
    label.append(input);
    return label;
  });
  byId("taster-score-fields").replaceChildren(...fields);
}

function rememberResultFields() {
  const draft = state.draft;
  if (!draft || draft.payload) return;
  draft.actual = parameterValues(byId("actual-fields"));
  draft.score = controls.score.value;
  draft.tasterScores = Object.fromEntries(
    [...byId("taster-score-fields").querySelectorAll("input")]
      .map((input) => [input.dataset.taster, input.value]),
  );
  draft.failed = controls.failed.checked;
  draft.comments = controls.comments.value;
  draft.edited = byId("actual").open;
  if (draft.manual) draft.brewedAt = byId("past-date").value;
  saveDraft();
}

function updateResultControls() {
  const { suggestion, payload, failed } = state.draft;
  const done = isCompleted(suggestion);
  byId("result-fields").disabled = Boolean(payload) || done;
  controls.submit.hidden = done;
  controls.submit.textContent = payload ? "Retry saving brew" : "Save brew";
  byId("continue-brew").hidden = !done;
  const discard = byId("discard-draft");
  discard.hidden = done || Boolean(payload) || (!state.draft.manual && !state.draft.connectionUnavailable);
  discard.textContent = state.draft.manual ? "Cancel" : "Discard unsaved brew";
  if (done) {
    let explanation = "Brew saved. Your next suggestions can use this result.";
    if (state.draft.manual) explanation = "Past brew saved to your journal.";
    else if (failed && resultRoster(state.draft)) explanation = "Failed brew saved in the tasting history.";
    else if (suggestion.feedback_status === "ineligible") {
      explanation = "Brew saved to your journal. These settings are outside the study and won’t influence suggestions.";
    }
    notice("result-notice", explanation);
  } else if (isPending(suggestion)) {
    notice("result-notice", "Brew saved. Feedback is pending. Retry to finish recording it.");
  }
}

function buildResultPayload(draft) {
  const roster = resultRoster(draft);
  const payload = {
    parameters: draft.actual,
    brewed_at: draft.manual ? new Date(draft.brewedAt).toISOString() : new Date().toISOString(),
    comments: draft.comments.trim() || null,
    profile_version: draft.suggestion.profile_version ?? null,
  };
  if (!roster) payload.score = draft.failed ? null : Number(draft.score);
  if (roster && (!draft.failed || draft.manual)) {
    payload[roster.field] = Object.fromEntries(roster.tasters.map(({ id }) => [
      id, draft.failed ? null : Number(draft.tasterScores[id]),
    ]));
  }
  if (draft.manual) {
    const { method_id, variant_id, bean_id, equipment_id } = draft.context;
    Object.assign(payload, {
      method: method_id, variant_id, bean_id, equipment_id, status: draft.failed ? "failed" : "ok",
    });
  } else {
    payload.failed = draft.failed;
  }
  return payload;
}

function newIdempotencyKey() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

async function submitResult(event) {
  event.preventDefault();
  const draft = state.draft;
  if (!draft || isCompleted(draft.suggestion) || controls.submit.disabled) return;
  if (!draft.payload) {
    rememberResultFields();
    draft.payload = buildResultPayload(draft);
  }
  if (draft.manual) draft.idempotencyKey ??= newIdempotencyKey();
  saveDraft();
  controls.submit.disabled = true;
  byId("result-fields").disabled = true;
  notice("result-notice", "Saving your brew…");
  try {
    const path = draft.manual ? "/brews" : `/optimisation/suggestions/${encodeURIComponent(draft.suggestion.id)}/submit`;
    const result = await request(path, { json: draft.payload, idempotencyKey: draft.idempotencyKey });
    if (state.draft !== draft) return;
    draft.suggestion = draft.manual ? {
      ...draft.suggestion, brew_id: result.id, actual_params: result.parameters, status: "applied",
    } : result;
    saveDraft();
    updateSetupControls();
    await showDraft();
    await Promise.all([refreshContext(), refreshSharedHistory()]);
  } catch (error) {
    if (state.draft !== draft) return;
    if (error.status === 422 || error.status === 400 || error.code === "member_not_connected") {
      draft.payload = null;
      draft.idempotencyKey = null;
      if (error.code === "member_not_connected") draft.connectionUnavailable = true;
      saveDraft();
    }
    updateResultControls();
    notice("result-notice", error.message, true);
  } finally {
    controls.submit.disabled = false;
  }
}

function renderBest(best) {
  state.best = best?.brew ?? null;
  controls.repeat.hidden = !state.best;
  controls.repeat.disabled = !canRepeat();
  const target = byId("best-recipe");
  if (!state.best) {
    target.replaceChildren(make("p", "muted", "A scored brew will show up here."));
    return;
  }
  const score = make("p", "best-score", numberFormat.format(state.best.score));
  score.append(make("small", "", "/ 10"));
  const count = best.repeat_count;
  const stats = [];
  if (count != null) stats.push(`${count} ${count === 1 ? "brew" : "brews"} with these settings`);
  if (best.score_stddev != null && count > 1) {
    stats.push(`score variation ${numberFormat.format(best.score_stddev)}`);
  }
  const values = make("dl", "recipe-values");
  renderValues(values, state.best.parameters);
  target.replaceChildren(score, ...(stats.length ? [make("p", "muted", stats.join(" · "))] : []), values);
}

function ratingSummary(brew) {
  const members = Object.entries(brew.member_scores ?? {})
    .map(([id, score]) => [memberName(id, brew.member_names), score]);
  return [...members, ...Object.entries(brew.taster_scores ?? {})]
    .filter(([, score]) => score != null)
    .map(([name, score]) => `${name} ${numberFormat.format(score)}`)
    .join(" · ");
}

function tastingRecipe(label, brew, allowRepeat) {
  const details = make("details", "tasting-recipe");
  const title = make("summary", "", label);
  const values = make("dl", "recipe-values");
  renderValues(values, brew.parameters);
  details.append(title, values);
  if (!allowRepeat) return details;
  const repeat = make("button", "button inverse", "Brew this recipe");
  repeat.type = "button";
  repeat.dataset.tastingRepeat = "";
  repeat.disabled = !canRepeat();
  repeat.addEventListener("click", () => {
    if (!canRepeat()) return;
    if (state.draft) beginNewPlan();
    requestRecipe(brew.id);
  });
  details.append(repeat);
  return details;
}

function renderTastingRecipes(result, tasterCount, allowRepeat) {
  state.best = null;
  controls.repeat.hidden = true;
  const target = byId("best-recipe");
  const cards = (result?.favorites ?? []).map(({ name, score, brew }) =>
    tastingRecipe(`${name}’s highest score · ${numberFormat.format(score)} / 10`, brew, allowRepeat),
  );
  if (!cards.length) cards.push(make("p", "muted", "Individual scores will show up after a tasting."));
  if (tasterCount > 1 && result?.candidates?.length) {
    cards.push(make("h3", "", "Recipes to compare"));
    result.candidates.forEach((brew) => cards.push(tastingRecipe(ratingSummary(brew), brew, allowRepeat)));
  }
  target.replaceChildren(...cards);
}

function renderHistory(brews, { shared = false } = {}) {
  const history = byId(shared ? "shared-history" : "brew-history");
  if (!brews.length) {
    const empty = shared ? "Brews shared with your account will appear here." : "No brews for this setup yet.";
    history.replaceChildren(make("p", "muted", empty));
    return;
  }
  const list = make("ul");
  for (const brew of brews) {
    const row = make("li");
    const details = make("div");
    if (shared) {
      const setup = `${variantName(brew.variant_id)} · ${coffeeName(brew.bean_id)}`;
      details.append(make("span", "shared-context", setup));
    }
    const rawTimestamp = brew.brewed_at;
    const timestamp = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(rawTimestamp) ? rawTimestamp : `${rawTimestamp}Z`);
    const time = make("time", "", dateFormat.format(timestamp));
    time.dateTime = brew.brewed_at;
    details.append(time);
    if (brew.comments) details.append(make("span", "history-note", brew.comments));
    if (shared) {
      const recipe = make("details", "shared-recipe");
      const values = make("dl", "recipe-values");
      renderValues(values, brew.parameters);
      recipe.append(make("summary", "", "View recipe"), values);
      details.append(recipe);
    }
    if (shared && state.catalog.variants.some(({ value }) => value === brew.variant_id)) {
      const setup = make("button", "text-button shared-action", "Get recipe for this setup");
      setup.type = "button";
      setup.dataset.sharedAction = "";
      setup.disabled = !canRepeat();
      setup.addEventListener("click", () => startSharedSetup(brew));
      details.append(setup);
    }
    const summary = brew.status === "failed" ? "Failed"
      : ratingSummary(brew) || (brew.score == null ? "Unscored" : `${numberFormat.format(brew.score)} / 10`);
    row.append(details, make("span", "history-score", summary));
    list.append(row);
  }
  history.replaceChildren(list);
}

async function refreshSharedHistory({ append = false } = {}) {
  const user = state.user;
  const revision = ++state.sharedRevision;
  const page = append ? state.sharedPage + 1 : 1;
  const more = byId("more-shared");
  more.disabled = true;
  notice("shared-notice", "");
  try {
    const data = await request(`/brews/shared?page=${page}&page_size=${SHARED_PAGE_SIZE}`);
    if (state.user !== user || revision !== state.sharedRevision) return;
    const brews = data.items ?? data;
    const rows = append ? [...state.sharedBrews, ...brews] : brews;
    state.sharedBrews = [...new Map(rows.map((brew) => [brew.id, brew])).values()];
    state.sharedPage = page;
    more.hidden = brews.length < SHARED_PAGE_SIZE;
    renderHistory(state.sharedBrews, { shared: true });
  } catch (error) {
    if (state.user === user && revision === state.sharedRevision) notice("shared-notice", error.message, true);
  } finally {
    if (revision === state.sharedRevision) more.disabled = false;
  }
}

function startSharedSetup(brew) {
  if (!canRepeat()) return;
  if (state.draft) beginNewPlan();
  applyContext({
    method_id: brew.method,
    variant_id: brew.variant_id,
    bean_id: brew.bean_id,
    equipment_id: brew.equipment_id,
    member_ids: [],
  });
  saveContext();
  refreshContext();
  requestRecipe();
}

function openAssetDialog(kind) {
  state.assetType = kind;
  const bean = kind === "bean";
  byId("add-heading").textContent = bean ? "Add coffee" : "Add equipment";
  byId("asset-name-label").textContent = bean ? "Coffee name" : "Equipment name";
  const detail = bean ? "Roaster" : "Grinder model";
  byId("asset-detail-label").replaceChildren(document.createTextNode(`${detail} `), make("span", "label-detail", "optional"));
  byId("asset-form").reset();
  notice("asset-notice", "");
  byId("add-dialog").showModal();
}

async function createAsset(event) {
  event.preventDefault();
  const bean = state.assetType === "bean";
  const name = byId("asset-name").value.trim();
  const detail = byId("asset-detail").value.trim() || null;
  if (!name) {
    notice("asset-notice", "Enter a name.", true);
    return;
  }
  const context = currentContext();
  byId("asset-save").disabled = true;
  try {
    const saved = await request(bean ? "/beans" : "/equipment", {
      json: bean ? { name, roaster: detail } : {
        method: context.method_id, grinder_model: detail, details: { name },
      },
    });
    state.catalog[bean ? "beans" : "equipment"].push(saved);
    applyContext({ ...context, [bean ? "bean_id" : "equipment_id"]: saved.id });
    saveContext();
    byId("add-dialog").close();
    await refreshContext();
  } catch (error) {
    notice("asset-notice", error.message, true);
  } finally {
    byId("asset-save").disabled = false;
  }
}

byId("auth-form").addEventListener("submit", signIn);
byId("password-setup-form").addEventListener("submit", completePasswordSetup);
byId("password-setup-cancel").addEventListener("click", () => {
  showPasswordSetup(null);
  byId("password").focus();
});
byId("auth-mode").addEventListener("click", () => {
  setAuthMode(state.authMode === "login" ? "register" : "login");
  notice("auth-notice", "");
  byId("email").focus();
});
byId("sign-out").addEventListener("click", () => endSession());
byId("setup-form").addEventListener("submit", (event) => {
  event.preventDefault();
  requestRecipe();
});
for (const control of [controls.variant, controls.bean, controls.equipment, controls.members]) {
  control.addEventListener("change", () => {
    if (control === controls.variant) {
      const context = currentContext();
      const equipmentMethod = controls.equipment.selectedOptions[0]?.dataset.method;
      if (equipmentMethod !== context.method_id) context.equipment_id = null;
      applyContext(context);
    }
    saveContext();
    refreshContext();
  });
}
byId("add-bean").addEventListener("click", () => openAssetDialog("bean"));
byId("add-equipment").addEventListener("click", () => openAssetDialog("equipment"));
byId("log-past-brew").addEventListener("click", logPastBrew);
byId("more-shared").addEventListener("click", () => refreshSharedHistory({ append: true }));
byId("asset-form").addEventListener("submit", createAsset);
byId("asset-cancel").addEventListener("click", () => byId("add-dialog").close());
byId("refresh-steps").addEventListener("click", () => refreshSteps(!state.draft?.payload));
byId("actual").addEventListener("toggle", rememberResultFields);
byId("result-form").addEventListener("input", rememberResultFields);
controls.failed.addEventListener("change", updateScoreField);
byId("result-form").addEventListener("submit", submitResult);
function beginNewPlan() {
  const context = currentContext();
  state.draft = null;
  saveDraft();
  resetResult();
  renderMemberOptions(context);
  saveContext();
  updateSetupControls();
}

byId("continue-brew").addEventListener("click", () => {
  beginNewPlan();
  refreshContext();
  controls.recipe.focus();
});
byId("discard-draft").addEventListener("click", async () => {
  const draft = state.draft;
  if (!draft || draft.payload || isCompleted(draft.suggestion)) return;
  beginNewPlan();
  if (draft.connectionUnavailable) {
    const user = state.user;
    renderMemberOptions({ member_ids: [] });
    saveContext();
    try {
      const members = await request("/account/brew-tasters");
      if (state.user === user && !state.draft) {
        state.catalog.members = members;
        renderMemberOptions(currentContext());
      }
    } catch (error) {
      if (state.user === user) notice("workspace-notice", error.message, true);
    }
    if (state.user === user && !state.draft) refreshContext();
  }
  (draft.manual ? byId("log-past-brew") : controls.recipe).focus();
});
controls.repeat.addEventListener("click", () => {
  if (!state.best || !canRepeat()) return;
  if (state.draft) beginNewPlan();
  requestRecipe(state.best.id);
});

request("/auth/registration", { auth: false }).then((registration) => {
  publicRegistration = registration.public;
  byId("auth-switch").hidden = Boolean(invitationToken) || !publicRegistration;
}).catch(() => {});

if (invitationToken) {
  setAuthMode("invite");
} else if (state.token) {
  openWorkspace().catch((error) => notice("auth-notice", error.message, true));
}
