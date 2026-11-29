const API = "/api/v1";
const byId = (id) => document.getElementById(id);
const controls = {
  variant: byId("variant"),
  bean: byId("bean"),
  equipment: byId("equipment"),
  tasters: byId("tasters"),
  recipe: byId("get-recipe"),
  repeat: byId("repeat-best"),
  score: byId("score"),
  failed: byId("failed"),
  comments: byId("comments"),
  submit: byId("submit-result"),
};
const STORAGE_PREFIX = "brew-bench:";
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
  catalog: { variants: [], beans: [], equipment: [] },
  profile: null,
  draft: null,
  best: null,
  authMode: "login",
  assetType: null,
  busy: false,
  contextRevision: 0,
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
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function request(path, { json, auth = true } = {}) {
  const headers = { Accept: "application/json" };
  if (auth && state.token) headers.Authorization = `Bearer ${state.token}`;
  if (json !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(API + path, {
      method: json === undefined ? "GET" : "POST",
      headers,
      body: json === undefined ? undefined : JSON.stringify(json),
      cache: "no-store",
    });
  } catch {
    throw new RequestError(0, "The server could not be reached. Check your connection and try again.");
  }
  let body;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    if (response.status === 401 && auth && state.token) endSession("Your session expired. Sign in to continue.");
    const fallback = response.status >= 500 ? "The server could not finish this request. Try again." : "The request could not be completed.";
    throw new RequestError(response.status, errorMessage(body, fallback));
  }
  return body;
}

function variantName(variant) {
  return VARIANT_NAMES[variant] ?? variant?.replaceAll("_", " ") ?? "";
}

function coffeeName(beanId) {
  return state.catalog.beans.find(({ id }) => id === beanId)?.name ?? "Unassigned coffee";
}

function currentContext() {
  const variant = controls.variant.selectedOptions[0];
  return {
    method_id: variant?.dataset.method,
    variant_id: variant?.value,
    bean_id: controls.bean.value || null,
    equipment_id: controls.equipment.value || null,
    tasters: controls.tasters.value.split(",").map((name) => name.trim()).filter(Boolean),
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
  controls.tasters.value = (context.tasters ?? []).join(", ");
  const selectedVariant = context.variant_id || "aeropress_standard";
  fillSelect(controls.variant, state.catalog.variants, selectedVariant);
  fillSelect(controls.bean, state.catalog.beans.map((bean) => ({
    value: bean.id,
    label: bean.roaster ? `${bean.name} · ${bean.roaster}` : bean.name,
  })), context.bean_id, "Unassigned coffee");
  fillSelect(controls.equipment, state.catalog.equipment
    .filter(({ method }) => method === currentContext().method_id)
    .map((gear) => ({
      value: gear.id,
      label: gear.details?.name ?? gear.grinder_model ?? gear.filter_type ?? "Equipment",
    })), context.equipment_id, "No equipment selected");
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
  notice("result-notice", "");
  clearTimers();
}

function endSession(message = "") {
  state.token = null;
  state.user = null;
  state.draft = null;
  state.best = null;
  state.contextRevision++;
  writeStorage(sessionStorage, "token", null);
  byId("account").hidden = true;
  byId("workspace").hidden = true;
  byId("welcome").hidden = false;
  byId("password").value = "";
  byId("locks").open = false;
  resetResult();
  setAuthMode("login");
  notice("auth-notice", message, Boolean(message));
  byId("email").focus();
}

function setAuthMode(mode) {
  state.authMode = mode;
  const signingUp = mode === "register";
  byId("auth-heading").textContent = signingUp ? "Create an account" : "Sign in";
  byId("auth-intro").textContent = signingUp ? "Save your recipes and tasting scores." : "Pick up where you left off.";
  byId("auth-submit").textContent = signingUp ? "Create account" : "Sign in";
  byId("auth-question").textContent = signingUp ? "Already have an account?" : "New to Brew Bench?";
  byId("auth-mode").textContent = signingUp ? "Sign in" : "Create account";
  byId("password").autocomplete = signingUp ? "new-password" : "current-password";
}

async function signIn(event) {
  event.preventDefault();
  const credentials = { email: byId("email").value.trim(), password: byId("password").value };
  const registering = state.authMode === "register";
  byId("auth-submit").disabled = true;
  byId("auth-mode").disabled = true;
  notice("auth-notice", registering ? "Creating your account…" : "Signing in…");
  try {
    if (registering) {
      await request("/auth/register", { json: credentials, auth: false });
      setAuthMode("login");
    }
    const login = await request("/auth/login", { json: credentials, auth: false });
    state.token = login.access_token;
    writeStorage(sessionStorage, "token", state.token);
    byId("password").value = "";
    await openWorkspace();
  } catch (error) {
    notice("auth-notice", error.message, true);
  } finally {
    byId("auth-submit").disabled = false;
    byId("auth-mode").disabled = false;
  }
}

async function openWorkspace() {
  const [user, methods, beans, equipment] = await Promise.all([
    request("/auth/me"),
    request("/methods", { auth: false }),
    request("/beans"),
    request("/equipment"),
  ]);
  state.user = user;
  state.catalog = {
    variants: methods.methods.flatMap(({ method_id, variants }) =>
      [...new Set(variants.map(({ variant_id }) => variant_id).filter(Boolean))]
        .map((value) => ({ value, method: method_id, label: variantName(value) }))),
    beans,
    equipment,
  };
  state.draft = readStorage(localStorage, `draft:${user.id}`);
  applyContext(state.draft?.context ?? readStorage(localStorage, `context:${user.id}`) ?? {});
  byId("account-name").textContent = user.email;
  byId("account").hidden = false;
  byId("workspace").hidden = false;
  byId("welcome").hidden = true;
  notice("workspace-notice", "");
  updateSetupControls();
  if (state.draft?.suggestion?.id) await recoverDraft();
  await refreshContext();
}

function updateSetupControls() {
  const active = Boolean(state.draft);
  for (const control of [
    controls.variant, controls.bean, controls.equipment, controls.tasters, controls.recipe,
    byId("add-bean"), byId("add-equipment"), byId("lock-fields"),
  ]) control.disabled = active || state.busy;
  controls.repeat.disabled = !canRepeat();
  document.querySelectorAll("[data-tasting-repeat]").forEach((button) => {
    button.disabled = !canRepeat();
  });
  byId("setup-locked").hidden = !active;
  byId("setup-locked").textContent = state.draft && isCompleted(state.draft.suggestion) ? "Brew saved" : "In progress";
  byId("setup-hint").textContent = active || state.busy ? "" : "A recipe uses the selected coffee and equipment.";
}

async function refreshContext() {
  const context = currentContext();
  if (!context.method_id) return;
  const revision = ++state.contextRevision;
  const tasting = context.tasters.length > 0;
  const historyQuery = contextQuery(context, { unassigned: true });
  historyQuery.delete("method_id");
  historyQuery.set("method", context.method_id);
  historyQuery.set("page", "1");
  historyQuery.set("page_size", "8");
  byId("best-recipe").replaceChildren(make("p", "muted", "Checking this setup…"));
  byId("brew-history").replaceChildren(make("p", "muted", "Loading recent brews…"));
  controls.repeat.hidden = true;
  const [profile, best, history] = await Promise.allSettled([
    getProfile(context),
    request(`/analytics/${tasting ? "tasting-recipes" : "best-recipe"}?${contextQuery(context)}`),
    tasting ? Promise.resolve(null) : request(`/brews?${historyQuery}`),
  ]);
  if (revision !== state.contextRevision) return;
  state.profile = profile.status === "fulfilled" ? profile.value : null;
  renderParameterFields(byId("lock-fields"), fieldsFor(state.profile), {}, true);
  byId("best-heading").textContent = tasting ? "Tasting results" : "Highest-rated brew";
  if (tasting) renderTastingRecipes(best.status === "fulfilled" ? best.value : null, context.tasters);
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
    state.draft = { suggestion, context, actual: suggestion.suggested_params };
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
      };
      applyContext(draft.context);
    }
    saveDraft();
  } catch (error) {
    if (error.status === 404) {
      state.draft = null;
      saveDraft();
      notice("workspace-notice", "The saved suggestion is unavailable. You can get a new recipe.");
      updateSetupControls();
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
  byId("recipe-card").hidden = false;
  byId("result-card").hidden = false;
  byId("recipe-context").textContent = `${variantName(context.variant_id)} · ${coffeeName(context.bean_id)}`;
  byId("recipe-heading").textContent = isCompleted(suggestion) ? "Recipe brewed" : "Your recipe";
  renderValues(byId("recipe-values"), displayedParameters(draft));
  renderParameterFields(
    byId("actual-fields"), fieldsFor(null, suggestion.suggested_params),
    draft.actual ?? suggestion.suggested_params, false,
  );
  controls.score.value = draft.score ?? "";
  renderTasterScores(suggestion.tasters ?? [], draft.tasterScores ?? {});
  controls.failed.checked = draft.failed ?? false;
  controls.comments.value = draft.comments ?? "";
  byId("actual").open = Boolean(draft.edited);
  updateScoreField();
  updateResultControls();
  if (focus) byId("recipe-heading").scrollIntoView({ block: "start", behavior: "smooth" });

  const [profile] = await Promise.allSettled([
    getProfile(context, draft.payload?.profile_version ?? suggestion.profile_version),
    refreshSteps(false),
  ]);
  if (state.draft !== draft || profile.status !== "fulfilled" || draft.payload) return;
  renderParameterFields(
    byId("actual-fields"), fieldsFor(profile.value, suggestion.suggested_params),
    draft.actual ?? suggestion.suggested_params, false,
  );
  renderValues(byId("recipe-values"), displayedParameters(draft), profile.value.parameters);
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
  const individual = Boolean(state.draft?.suggestion.tasters?.length);
  byId("solo-score").hidden = individual;
  byId("taster-scores").hidden = !individual;
  controls.score.disabled = individual || controls.failed.checked;
  controls.score.required = !controls.score.disabled;
  byId("taster-scores").disabled = !individual || controls.failed.checked;
}

function renderTasterScores(tasters, values) {
  const fields = tasters.map((name, index) => {
    const label = make("label", "field", name);
    const input = make("input");
    input.id = `taster-score-${index}`;
    input.dataset.taster = name;
    input.type = "number";
    input.min = "0";
    input.max = "10";
    input.step = "any";
    input.inputMode = "decimal";
    input.required = true;
    input.value = values[name] ?? "";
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
  saveDraft();
}

function updateResultControls() {
  const { suggestion, payload, failed } = state.draft;
  const done = isCompleted(suggestion);
  byId("result-fields").disabled = Boolean(payload) || done;
  controls.submit.hidden = done;
  controls.submit.textContent = payload ? "Retry saving brew" : "Save brew";
  byId("continue-brew").hidden = !done;
  if (done) {
    const explanation = failed && suggestion.tasters?.length
      ? "Failed brew saved in the tasting history."
      : suggestion.feedback_status === "ineligible"
      ? "Brew saved to your journal. These settings are outside the study and won’t influence suggestions."
      : "Brew saved. Your next suggestions can use this result.";
    notice("result-notice", explanation);
  } else if (isPending(suggestion)) {
    notice("result-notice", "Brew saved. Feedback is pending. Retry to finish recording it.");
  }
}

async function submitResult(event) {
  event.preventDefault();
  const draft = state.draft;
  if (!draft || isCompleted(draft.suggestion) || controls.submit.disabled) return;
  if (!draft.payload) {
    rememberResultFields();
    const individual = Boolean(draft.suggestion.tasters?.length);
    draft.payload = {
      parameters: draft.actual,
      brewed_at: new Date().toISOString(),
      score: draft.failed || individual ? null : Number(draft.score),
      ...(individual && !draft.failed ? {
        taster_scores: Object.fromEntries(
          Object.entries(draft.tasterScores).map(([name, value]) => [name, Number(value)]),
        ),
      } : {}),
      failed: draft.failed,
      comments: draft.comments.trim() || null,
      profile_version: draft.suggestion.profile_version ?? null,
    };
    saveDraft();
  }
  controls.submit.disabled = true;
  byId("result-fields").disabled = true;
  notice("result-notice", "Saving your brew…");
  try {
    const suggestion = await request(`/optimisation/suggestions/${encodeURIComponent(draft.suggestion.id)}/submit`, {
      json: draft.payload,
    });
    if (state.draft !== draft) return;
    draft.suggestion = suggestion;
    saveDraft();
    updateSetupControls();
    await showDraft();
    await refreshContext();
  } catch (error) {
    if (state.draft !== draft) return;
    if (error.status === 422 || error.status === 400) {
      draft.payload = null;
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

function ratingSummary(scores) {
  return Object.entries(scores ?? {}).filter(([, score]) => score != null)
    .map(([name, score]) => `${name} ${numberFormat.format(score)}`).join(" · ");
}

function tastingRecipe(label, brew) {
  const details = make("details", "tasting-recipe");
  const title = make("summary", "", label);
  const values = make("dl", "recipe-values");
  renderValues(values, brew.parameters);
  const repeat = make("button", "button inverse", "Brew this recipe");
  repeat.type = "button";
  repeat.dataset.tastingRepeat = "";
  repeat.disabled = !canRepeat();
  repeat.addEventListener("click", () => {
    if (!canRepeat()) return;
    if (state.draft) beginNewPlan();
    requestRecipe(brew.id);
  });
  details.append(title, values, repeat);
  return details;
}

function renderTastingRecipes(result, tasters) {
  state.best = null;
  controls.repeat.hidden = true;
  const target = byId("best-recipe");
  const cards = (result?.favorites ?? []).map(({ name, score, brew }) =>
    tastingRecipe(`${name}’s highest score · ${numberFormat.format(score)} / 10`, brew),
  );
  if (!cards.length) cards.push(make("p", "muted", "Individual scores will show up after a tasting."));
  if (tasters.length > 1 && result?.candidates.length) {
    cards.push(make("h3", "", "Recipes to compare"));
    result.candidates.forEach((brew) => cards.push(tastingRecipe(ratingSummary(brew.taster_scores), brew)));
  }
  target.replaceChildren(...cards);
}

function renderHistory(brews) {
  const history = byId("brew-history");
  if (!brews.length) {
    history.replaceChildren(make("p", "muted", "No brews for this setup yet."));
    return;
  }
  const list = make("ul");
  for (const brew of brews) {
    const row = make("li");
    const details = make("div");
    const rawTimestamp = brew.brewed_at;
    const timestamp = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(rawTimestamp) ? rawTimestamp : `${rawTimestamp}Z`);
    const time = make("time", "", dateFormat.format(timestamp));
    time.dateTime = brew.brewed_at;
    details.append(time);
    if (brew.comments) details.append(make("span", "history-note", brew.comments));
    const summary = brew.status === "failed" ? "Failed" : brew.taster_scores
      ? ratingSummary(brew.taster_scores)
      : brew.score == null ? "Unscored" : `${numberFormat.format(brew.score)} / 10`;
    row.append(details, make("span", "history-score", summary));
    list.append(row);
  }
  history.replaceChildren(list);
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
for (const control of [controls.variant, controls.bean, controls.equipment, controls.tasters]) {
  control.addEventListener("change", () => {
    if (control === controls.variant) applyContext(currentContext());
    saveContext();
    refreshContext();
  });
}
byId("add-bean").addEventListener("click", () => openAssetDialog("bean"));
byId("add-equipment").addEventListener("click", () => openAssetDialog("equipment"));
byId("asset-form").addEventListener("submit", createAsset);
byId("asset-cancel").addEventListener("click", () => byId("add-dialog").close());
byId("refresh-steps").addEventListener("click", () => refreshSteps(!state.draft?.payload));
byId("actual").addEventListener("toggle", rememberResultFields);
byId("result-form").addEventListener("input", rememberResultFields);
controls.failed.addEventListener("change", updateScoreField);
byId("result-form").addEventListener("submit", submitResult);
function beginNewPlan() {
  state.draft = null;
  saveDraft();
  resetResult();
  updateSetupControls();
}

byId("continue-brew").addEventListener("click", () => {
  beginNewPlan();
  controls.recipe.focus();
});
controls.repeat.addEventListener("click", () => {
  if (!state.best || !canRepeat()) return;
  if (state.draft) beginNewPlan();
  requestRecipe(state.best.id);
});

if (state.token) {
  openWorkspace().catch((error) => notice("auth-notice", error.message, true));
}
