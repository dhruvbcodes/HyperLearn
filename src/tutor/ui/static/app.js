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
function say(text, kind = "") {
  const node = $("message");
  node.textContent = text;
  node.className = kind ? `is-${kind}` : "";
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
  $("prompt").textContent = next.question.prompt;
  const rubric = next.question.grader_type === "rubric";
  $("answer-label").textContent = rubric ? "Your answer" : "Your query";
  $("answer").spellcheck = rubric;
  $("criteria").hidden = !rubric;
  fillList($("criteria"), rubric ? next.question.criteria : []);
  const done = next.status === "completed";
  $("submit").disabled = done;
  $("hint").disabled = done;
}

// Rubric feedback is one line per criterion; SQL feedback stays a single message.
function showVerdict(result) {
  const verdict = result.correct ? "Correct." : "Not yet.";
  const kind = result.correct ? "correct" : "wrong";
  if (result.details) {
    say(verdict, kind);
    fillList($("feedback-lines"), result.feedback.split("\n"));
  } else {
    say(`${verdict} ${result.feedback}`, kind);
    fillList($("feedback-lines"), []);
  }
}

async function sendEvent(type) {
  const answer = type === "answer" ? $("answer").value : undefined;
  const key = JSON.stringify([session.id, type, answer]);
  if (!pending.has(key)) pending.set(key, crypto.randomUUID());
  const result = await api(`/sessions/${session.id}/events`, {
    event_id: pending.get(key),
    type,
    question_id: session.question.id,
    question_version: session.question.version,
    answer,
  });
  pending.delete(key);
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

function onClick(id, action) {
  $(id).addEventListener("click", async () => {
    $(id).disabled = true;
    $(id).setAttribute("aria-busy", "true");
    say("");
    try {
      await action();
    } catch (error) {
      say(error.message, "error");
    } finally {
      $(id).removeAttribute("aria-busy");
      $(id).disabled = ["hint", "submit"].includes(id) && session?.status === "completed";
    }
  });
}

onClick("start", async () => {
  render(await api("/sessions", { skill: $("skill").value || null }));
  $("answer").value = "";
  fillList($("feedback-lines"), []);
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
  if (result.note) say(`${result.note}. Showing matching notes.`);
}

onClick("explain", async () => {
  $("explain-result").hidden = true;
  try {
    showExplanation(await api("/explain", { session_id: session.id }));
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
