"use strict";

const $ = (id) => document.getElementById(id);
const SESSION_KEY = "hyperlearn.session";
let session = null;
// An event ID is reused until the server answers, so a retry cannot count twice.
const pending = new Map();

async function api(path, body) {
  const options = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : undefined;
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Request failed";
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return data;
}

// textContent only: server and learner text is never parsed as HTML.
function render(next) {
  session = next;
  localStorage.setItem(SESSION_KEY, next.id);
  $("session").hidden = false;
  $("prompt").textContent = next.question.prompt;
  const done = next.status === "completed";
  $("submit").disabled = done;
  $("hint").disabled = done;
}

async function sendEvent(type) {
  const sql = type === "answer" ? $("sql").value : undefined;
  const key = JSON.stringify([session.id, type, sql]);
  if (!pending.has(key)) pending.set(key, crypto.randomUUID());
  const result = await api(`/sessions/${session.id}/events`, {
    event_id: pending.get(key),
    type,
    question_id: session.question.id,
    question_version: session.question.version,
    sql,
  });
  pending.delete(key);
  render(result.session);
  if (type === "hint") $("hint-text").textContent = result.hint;
  else $("message").textContent = `${result.correct ? "Correct." : "Not yet."} ${result.feedback}`;
}

function showAuth(login) {
  const loggedIn = login !== null;
  $("whoami").textContent = loggedIn ? login : "";
  $("logout").hidden = !loggedIn;
  $("login").hidden = loggedIn;
  if ($("dev-login")) $("dev-login").hidden = loggedIn;
  $("app").hidden = !loggedIn;
}

function onClick(id, action) {
  $(id).addEventListener("click", async () => {
    $(id).disabled = true;
    $("message").textContent = "";
    try {
      await action();
    } catch (error) {
      $("message").textContent = error.message;
    } finally {
      $(id).disabled = ["hint", "submit"].includes(id) && session?.status === "completed";
    }
  });
}

onClick("start", async () => {
  render(await api("/sessions", { skill: $("skill").value || null }));
  $("sql").value = "";
  $("hint-text").textContent = "";
  $("explain-result").hidden = true;
});
onClick("hint", () => sendEvent("hint"));
onClick("submit", () => sendEvent("answer"));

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
  if (result.note) $("message").textContent = `${result.note}. Showing matching notes.`;
}

onClick("explain", async () => {
  $("explain-result").hidden = true;
  try {
    showExplanation(await api("/explain", { session_id: session.id }));
  } catch (error) {
    if (error.status === 503) throw new Error("Sync notes to enable");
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
  } catch {
    showAuth(null);
  }
}

onClick("logout", async () => {
  await api("/auth/logout", {});
  localStorage.removeItem(SESSION_KEY);
  session = null;
  $("session").hidden = true;
  showAuth(null);
});
if ($("dev-login")) {
  onClick("dev-login", async () => {
    await api("/auth/dev-login", {});
    await enter();
  });
}

enter();
