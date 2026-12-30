"use strict";

const $ = (id) => document.getElementById(id);
const SESSION_KEY = "hyperlearn.session";
let session = null;
// An event ID is reused until the server answers, so a retry cannot count twice.
const pending = new Map();

async function api(path, body, method = body ? "POST" : "GET") {
  const options = body
    ? { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : { method };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Request failed";
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return data;
}

// textContent only: server and learner text is never parsed as HTML.
function fillList(list, lines) {
  list.replaceChildren(
    ...lines.map((line) => Object.assign(document.createElement("li"), { textContent: line })),
  );
}

// Status line. kind is "correct", "wrong" or "error"; anything else is neutral.
function say(text, kind = "", node = $("message")) {
  node.textContent = text;
  node.className = `status${kind ? ` is-${kind}` : ""}`;
  if (text && node.scrollIntoView) {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    node.scrollIntoView({ block: "nearest", behavior: calm ? "auto" : "smooth" });
  }
}

// The status line sits under the action bar while a session is open, elsewhere it stays in <main>.
function placeMessage(inSession) {
  const home = inSession ? $("session").querySelector(".results") : document.querySelector("main");
  if ($("message").parentElement !== home) home.prepend($("message"));
}

function render(next) {
  session = next;
  localStorage.setItem(SESSION_KEY, next.id);
  $("session").hidden = false;
  placeMessage(true);
  const source = next.question.source_note;
  $("source").hidden = !source;
  $("source-note").textContent = source ? `From your note: ${source}` : "";
  $("source-changed").hidden = !next.source_changed;
  $("prompt").textContent = next.question.prompt;
  const rubric = next.question.grader_type === "rubric";
  $("answer-label").textContent = rubric ? "Your answer" : "Your query";
  $("answer").spellcheck = rubric;
  $("criteria").hidden = !rubric;
  fillList($("criteria"), rubric ? next.question.criteria : []);
  const done = next.status === "completed";
  $("submit").disabled = done;
  $("submit").hidden = done;
  $("next").hidden = !done;
  $("hint").disabled = done;
  showTables(next);
}

// Rubric feedback is one line per criterion; SQL feedback stays a single message.
function showVerdict(result) {
  const verdict = result.correct ? "Correct." : "Not yet.";
  const kind = result.correct ? "correct" : "wrong";
  if (result.details) {
    say(verdict, kind);
    fillList($("feedback-lines"), result.feedback.split("\n"));
  } else {
    // Feedback on a correct answer already opens with "Correct".
    say(result.correct ? result.feedback : `${verdict} ${result.feedback}`, kind);
    fillList($("feedback-lines"), []);
  }
}

// The rows are fetched once per session; re-renders after a hint or an answer reuse them.
let tablesFor = null;

function element(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function tableView({ name, columns, rows }) {
  const head = element(
    "tr",
    {},
    ...columns.map((column) => element("th", { scope: "col", textContent: column })),
  );
  const body = rows.map((row) =>
    element(
      "tr",
      {},
      ...row.map((value) =>
        value === null
          ? element("td", { className: "null", textContent: "NULL" })
          : element("td", { textContent: String(value) }),
      ),
    ),
  );
  const table = element(
    "table",
    {},
    element("caption", { textContent: name }),
    element("thead", {}, head),
    element("tbody", {}, ...body),
  );
  // Focusable so the keyboard can scroll it.
  const frame = element("div", { className: "table-scroll", tabIndex: 0 }, table);
  frame.setAttribute("role", "region");
  frame.setAttribute("aria-label", `${name} rows`);
  return frame;
}

async function showTables({ id, question }) {
  if (question.grader_type === "rubric") {
    tablesFor = null;
    $("tables").hidden = true;
    return;
  }
  if (tablesFor === id) return;
  tablesFor = id;
  $("tables").hidden = true;
  $("tables-body").replaceChildren();
  try {
    const { tables } = await api(`/sessions/${id}/tables`);
    if (tablesFor !== id) return; // a newer session took over
    $("tables-body").replaceChildren(...tables.map(tableView));
    $("tables").hidden = tables.length === 0;
  } catch {
    if (tablesFor === id) tablesFor = null; // the next render tries again
  }
}

async function sendEvent(type) {
  const sent = session.id;
  const answer = type === "answer" ? $("answer").value : undefined;
  const key = JSON.stringify([sent, type, answer]);
  if (!pending.has(key)) pending.set(key, crypto.randomUUID());
  const result = await api(`/sessions/${sent}/events`, {
    event_id: pending.get(key),
    type,
    question_id: session.question.id,
    question_version: session.question.version,
    answer,
  });
  pending.delete(key);
  if (type === "answer") refreshProgress();
  if (session?.id !== sent) return; // another session was started meanwhile
  render(result.session);
  if (type === "hint") $("hint-text").textContent = result.hint;
  else showVerdict(result);
}

function showAuth(login) {
  const loggedIn = login !== null;
  $("whoami").textContent = loggedIn ? login : "";
  $("logout").hidden = !loggedIn;
  $("login").hidden = loggedIn;
  if ($("dev-login")) $("dev-login").hidden = loggedIn;
  $("app").hidden = !loggedIn;
  document.body.classList.toggle("signed-in", loggedIn);
  document.body.classList.remove("auth-pending");
  if (!loggedIn) placeMessage(false);
}

// Runs an action with the button busy. Errors go to `status`, next to what was pressed.
async function busy(button, action, status = $("message")) {
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  say("", "", status);
  try {
    await action();
  } catch (error) {
    say(error.message, "error", status);
  } finally {
    button.removeAttribute("aria-busy");
    button.disabled = ["hint", "submit"].includes(button.id) && session?.status === "completed";
  }
}

function bind(button, action, status) {
  button.addEventListener("click", () => busy(button, action, status));
}

const onClick = (id, action) => bind($(id), action);

// Start, Next question and Practise all open a session the same way, on a clean slate.
async function startSession(skill) {
  const next = await api("/sessions", { skill: skill || null });
  $("answer").value = "";
  fillList($("feedback-lines"), []);
  $("hint-text").textContent = "";
  $("explain-result").hidden = true;
  say("");
  render(next);
}

// Bring the new question to the top and put the cursor in the editor.
function focusEditor() {
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("answer").focus({ preventScroll: true });
  $("session").scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
}

onClick("start", () => startSession($("skill").value));
onClick("next", async () => {
  await startSession($("skill").value);
  focusEditor();
});
onClick("hint", () => sendEvent("hint"));
onClick("submit", () => sendEvent("answer"));

$("answer").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.repeat) return;
  event.preventDefault();
  const submit = $("submit");
  if (session && !submit.disabled && !submit.hidden) submit.click();
});

// Days are counted on the calendar, in the learner's own time zone.
function dueStatus(row) {
  if (row.due) return "Due now";
  if (!row.due_at) return "Not started";
  const midnight = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((midnight(new Date(row.due_at)) - midnight(new Date())) / 86_400_000);
  if (days <= 0) return "Due today";
  return days === 1 ? "Due tomorrow" : `Due in ${days} days`;
}

const counted = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;

function progressRow(row) {
  const practise = element("button", {
    className: "btn btn-quiet",
    type: "button",
    textContent: "Practise",
  });
  practise.setAttribute("aria-label", `Practise ${row.label}`);
  bind(practise, async () => {
    $("skill").value = row.skill;
    await startSession(row.skill);
    focusEditor();
  });
  const text = element(
    "div",
    {},
    element(
      "p",
      { className: "progress-name" },
      element("span", { textContent: row.label }),
      element("span", {
        className: row.due ? "progress-status is-due" : "progress-status",
        textContent: dueStatus(row),
      }),
    ),
  );
  if (row.attempts) {
    const detail = `${row.independent} solved without hints, ${counted(row.attempts, "attempt")}`;
    text.append(element("p", { className: "progress-detail", textContent: detail }));
  }
  return element("li", { className: "progress-row" }, text, practise);
}

function showProgress({ skills, due_count: due }) {
  $("progress-lead").textContent = due
    ? `${due === 1 ? "1 skill is" : `${due} skills are`} due for review.`
    : "Nothing is due. Suggested picks a skill for you.";
  const groups = new Map();
  for (const row of skills) {
    if (!groups.has(row.topic_label)) groups.set(row.topic_label, []);
    groups.get(row.topic_label).push(row);
  }
  $("progress-list").replaceChildren(
    ...[...groups].flatMap(([topic, rows]) => [
      element("h3", { textContent: topic }),
      element("ul", { className: "progress-rows" }, ...rows.map(progressRow)),
    ]),
  );
  $("progress").hidden = false;
}

// Progress is extra: if it cannot load, the rest of the page carries on.
let progressRequest = 0;

async function refreshProgress() {
  const request = ++progressRequest;
  try {
    const data = await api("/progress");
    if (request === progressRequest) showProgress(data);
  } catch {
    // keep whatever is already shown
  }
}

// ---------- Questions from your notes ----------

let deckRequest = 0; // bumped to drop answers that arrive too late
let folderRequest = 0;

const tellDecks = (text, kind = "") => say(text, kind, $("deck-status"));

function option(value, label) {
  return element("option", { value, textContent: label });
}

// Rebuild a select without losing what was picked.
function setOptions(select, options) {
  const picked = select.value;
  select.replaceChildren(...options);
  if (options.some((item) => item.value === picked)) select.value = picked;
}

async function loadFolders() {
  const request = ++folderRequest;
  const vault = $("deck-vault").value;
  const folders = await api(`/vaults/${encodeURIComponent(vault)}/folders`);
  if (request !== folderRequest) return;
  setOptions(
    $("deck-folder"),
    folders.map(({ folder, notes }) =>
      option(folder, `${folder || "Whole vault"} (${counted(notes, "note")})`),
    ),
  );
}

async function loadVaults() {
  const request = deckRequest;
  const vaults = (await api("/vaults")).filter((vault) => vault.notes > 0);
  if (request !== deckRequest) return;
  $("decks-empty").hidden = vaults.length > 0;
  $("deck-form").hidden = vaults.length === 0;
  setOptions($("deck-vault"), vaults.map(({ name }) => option(name, name)));
  if (vaults.length) await loadFolders();
}

// Decks are skills too: offer them next to the built-in ones.
function showDeckOptions(decks) {
  const picked = $("skill").value;
  $("deck-options")?.remove();
  const playable = decks.filter((deck) => deck.questions);
  if (playable.length) {
    const group = element("optgroup", { id: "deck-options", label: "From your notes" });
    group.append(...playable.map((deck) => option(deck.id, deck.label)));
    $("skill").append(group);
  }
  $("skill").value = picked;
  if ($("skill").selectedIndex < 0) $("skill").value = "";
}

function actionButton(label, style, name) {
  const button = element("button", { className: `btn ${style}`, type: "button", textContent: label });
  button.setAttribute("aria-label", `${label} ${name}`);
  return button;
}

function deckActions(deck, row) {
  const practise = actionButton("Practise", "btn-quiet", deck.label);
  const more = actionButton("Add more", "btn-quiet", deck.label);
  const remove = actionButton("Delete", "btn-danger", deck.label);
  bind(practise, async () => {
    $("skill").value = deck.id;
    await startSession(deck.id);
    focusEditor();
  }, $("deck-status"));
  bind(more, () => makeQuestions({ deck_id: deck.id }), $("deck-status"));
  remove.addEventListener("click", () => confirmDelete(deck, row));
  return element("div", { className: "deck-actions" }, practise, more, remove);
}

// Asked in the row itself: the same place, with a way back.
function confirmDelete(deck, row) {
  const actions = row.querySelector(".deck-actions");
  const yes = actionButton("Delete", "btn-danger", deck.label);
  const no = actionButton("Keep", "btn-quiet", deck.label);
  const question = element("span", { className: "deck-confirm", textContent: "Delete this deck?" });
  const ask = element("div", { className: "deck-actions" }, question, yes, no);
  no.addEventListener("click", () => {
    ask.replaceWith(actions);
    actions.lastElementChild.focus();
  });
  bind(yes, () => deleteDeck(deck), $("deck-status"));
  actions.replaceWith(ask);
  no.focus();
}

async function deleteDeck(deck) {
  await api(`/decks/${encodeURIComponent(deck.id)}`, undefined, "DELETE");
  if (session?.question.skill === deck.id) {
    session = null;
    localStorage.removeItem(SESSION_KEY);
    $("session").hidden = true;
    placeMessage(false);
    say("");
  }
  await refreshDecks();
  refreshProgress();
  tellDecks(`Deleted "${deck.label}".`);
}

function deckRow(deck) {
  const text = element(
    "div",
    { className: "deck-text" },
    element("p", { className: "progress-name", textContent: deck.label }),
    element("p", { className: "progress-detail", textContent: counted(deck.questions, "question") }),
  );
  if (deck.stale) {
    const note = `${counted(deck.stale, "question")} based on notes that have since changed`;
    text.append(element("p", { className: "progress-detail", textContent: note }));
  }
  const row = element("li", { className: "deck-row" }, text);
  row.append(deckActions(deck, row));
  return row;
}

async function refreshDecks() {
  const request = ++deckRequest;
  let decks;
  try {
    decks = await api("/decks");
  } catch {
    return; // no database here, so there is nothing to offer
  }
  if (request !== deckRequest) return;
  $("decks").hidden = false;
  $("deck-list").replaceChildren(...decks.map(deckRow));
  showDeckOptions(decks);
  await loadVaults().catch((error) => tellDecks(error.message, "error"));
}

async function makeQuestions(body) {
  tellDecks("Reading your notes and writing questions. This can take up to a minute.");
  const made = await api("/decks", body);
  await refreshDecks();
  refreshProgress();
  const left = made.skipped ? ` ${made.skipped} did not pass the checks and were left out.` : "";
  tellDecks(`Added ${counted(made.added, "question")} to "${made.label}".${left}`, "correct");
}

$("deck-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const topic = $("deck-topic").value.trim();
  const source = topic ? { topic } : { folder: $("deck-folder").value };
  busy(
    $("make-deck"),
    async () => {
      await makeQuestions({ vault: $("deck-vault").value, ...source });
      $("deck-topic").value = "";
      $("deck-folder").disabled = false;
    },
    $("deck-status"),
  );
});

$("deck-vault").addEventListener("change", () => {
  loadFolders().catch((error) => tellDecks(error.message, "error"));
});

// A typed topic takes the place of the folder.
$("deck-topic").addEventListener("input", () => {
  $("deck-folder").disabled = $("deck-topic").value.trim() !== "";
});

// Notes are synced from a terminal, so look again when the learner comes back to the page.
window.addEventListener("focus", () => {
  if (!$("decks").hidden && !$("app").hidden) loadVaults().catch(() => {});
});

// ---------- AI model: the learner's own key ----------

let keyRequest = 0;

const tellKey = (text, kind = "") => say(text, kind, $("key-status"));

function keyRow(saved, provider) {
  const text = element(
    "div",
    { className: "deck-text" },
    element("p", {
      className: "progress-name",
      textContent: `Using your ${provider.label} key ending ${saved.last4}`,
    }),
    element("p", { className: "progress-detail", textContent: `Model: ${provider.model}` }),
  );
  const remove = actionButton("Remove", "btn-danger", `${provider.label} key`);
  const actions = element("div", { className: "deck-actions" }, remove);
  remove.addEventListener("click", () => {
    const yes = actionButton("Remove", "btn-danger", `${provider.label} key`);
    const no = actionButton("Keep", "btn-quiet", `${provider.label} key`);
    const question = element("span", { className: "deck-confirm", textContent: "Remove this key?" });
    const ask = element("div", { className: "deck-actions" }, question, yes, no);
    no.addEventListener("click", () => {
      ask.replaceWith(actions);
      remove.focus();
    });
    bind(yes, removeKey, $("key-status"));
    actions.replaceWith(ask);
    no.focus();
  });
  return element("li", { className: "deck-row" }, text, actions);
}

function showKey({ key, providers }) {
  const provider = key && providers.find(({ id }) => id === key.provider);
  setOptions($("key-provider"), providers.map(({ id, label }) => option(id, label)));
  $("key-form").hidden = Boolean(provider);
  $("key-saved").replaceChildren(...(provider ? [keyRow(key, provider)] : []));
  // Say where note text really goes.
  $("decks-provider").textContent = provider ? provider.label : "Groq";
  $("ai").hidden = false;
}

async function loadKey() {
  const request = ++keyRequest;
  let data;
  try {
    data = await api("/llm-key");
  } catch {
    return; // not offered on this server
  }
  if (request === keyRequest) showKey(data);
}

async function removeKey() {
  await api("/llm-key", undefined, "DELETE");
  await loadKey();
  tellKey("Key removed. The shared model is used again.");
}

$("key-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const body = { provider: $("key-provider").value, key: $("key-value").value };
  if (!body.key.trim()) return tellKey("Paste your API key first.", "error");
  busy(
    $("save-key"),
    async () => {
      const sent = api("/llm-key", body, "PUT");
      $("key-value").value = ""; // the page keeps no copy
      await sent;
      await loadKey();
      tellKey("Key checked and saved.", "correct");
    },
    $("key-status"),
  );
});

function showExplanation(result) {
  $("explain-result").hidden = false;
  $("explain-badge").hidden = result.grounded;
  $("explain-answer").textContent = result.answer ?? "";
  const list = $("explain-citations");
  list.replaceChildren();
  for (const cite of result.citations) {
    const item = document.createElement("li");
    item.textContent = cite.heading ? `${cite.path} \u203a ${cite.heading}` : cite.path;
    list.append(item);
  }
  if (result.note) say(`${result.note}. Showing matching notes.`);
}

onClick("explain", async () => {
  $("explain-result").hidden = true;
  const asked = session.id;
  try {
    const result = await api("/explain", { session_id: asked });
    if (session?.id === asked) showExplanation(result);
  } catch (error) {
    if (error.status === 503 && /notes/i.test(error.message)) {
      throw new Error("Sync notes to enable");
    }
    throw error;
  }
});

function restoreSession() {
  const saved = localStorage.getItem(SESSION_KEY);
  if (!saved) return;
  api(`/sessions/${encodeURIComponent(saved)}`)
    .then(render)
    .catch((error) => {
      if (error.status === 404) localStorage.removeItem(SESSION_KEY);
    });
}

async function enter() {
  try {
    showAuth((await api("/auth/me")).login);
    restoreSession();
    refreshProgress();
    refreshDecks();
    loadKey();
    loadTokens().catch(() => {});
  } catch {
    showAuth(null);
  }
}

// One row per token: name, expiry and a Revoke button. The secret itself is never listed.
function tokenRow(token) {
  const row = Object.assign(document.createElement("li"), { className: "token-row" });
  const expires = new Date(token.expires_at).toLocaleDateString();
  row.append(
    Object.assign(document.createElement("span"), { className: "token-name", textContent: token.name }),
    Object.assign(document.createElement("span"), {
      className: "token-expiry",
      textContent: `Expires ${expires}`,
    }),
  );
  const revoke = Object.assign(document.createElement("button"), {
    className: "btn btn-danger",
    type: "button",
    textContent: "Revoke",
  });
  revoke.addEventListener("click", async () => {
    try {
      await api(`/tokens/${token.id}`, undefined, "DELETE");
      await loadTokens();
    } catch (error) {
      say(error.message, "error");
    }
  });
  row.append(revoke);
  return row;
}

async function loadTokens() {
  $("token-list").replaceChildren(...(await api("/tokens")).map(tokenRow));
}

onClick("new-token", async () => {
  const result = await api("/tokens", { name: "tutor-sync" });
  $("token-value").textContent = result.token;
  $("token-field").hidden = false;
  $("token-help").hidden = false;
  await loadTokens();
});

$("copy-token").addEventListener("click", async () => {
  const button = $("copy-token");
  try {
    await navigator.clipboard.writeText($("token-value").textContent);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 1500);
  } catch {
    say("Could not copy. Select the token and copy it by hand.", "error");
  }
});

onClick("logout", async () => {
  await api("/auth/logout", {});
  localStorage.removeItem(SESSION_KEY);
  session = null;
  $("session").hidden = true;
  tablesFor = null;
  $("tables-body").replaceChildren();
  progressRequest += 1; // drop any answer still on its way
  $("progress").hidden = true;
  $("progress-list").replaceChildren();
  deckRequest += 1;
  folderRequest += 1;
  $("decks").hidden = true;
  $("deck-list").replaceChildren();
  $("deck-options")?.remove();
  $("deck-vault").replaceChildren();
  $("deck-folder").replaceChildren();
  $("deck-topic").value = "";
  $("deck-folder").disabled = false;
  tellDecks("");
  keyRequest += 1;
  $("ai").hidden = true;
  $("key-value").value = "";
  $("key-saved").replaceChildren();
  $("decks-provider").textContent = "Groq";
  tellKey("");
  $("source").hidden = true;
  $("source-note").textContent = "";
  $("token-value").textContent = "";
  $("token-field").hidden = true;
  $("token-help").hidden = true;
  showAuth(null);
});
if ($("dev-login")) {
  onClick("dev-login", async () => {
    await api("/auth/dev-login", {});
    await enter();
  });
}

enter();
