"use strict";

// One URL per page, one document for all of them. app.js signs in and fills the views;
// this only decides which one shows, so anything typed or loaded survives a change of page.
const router = (() => {
  const PAGES = {
    "/": { view: "home", title: "HyperLearn" },
    "/app/practice": { view: "practice", title: "Practice · HyperLearn" },
    "/app/notes": { view: "notes", title: "Notes · HyperLearn" },
    "/app/progress": { view: "progress", title: "Progress · HyperLearn" },
    "/app/settings": { view: "settings", title: "Settings · HyperLearn" },
  };
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const views = [...document.querySelectorAll(".view")];
  const scrolls = new Map(); // history entry -> where it was scrolled to
  let entry = history.state?.entry ?? 0;
  let last = entry;
  let signedIn = null; // not known until app.js says

  const current = () => (Object.hasOwn(PAGES, location.pathname) ? location.pathname : "/");

  function apply() {
    const path = current();
    document.body.classList.toggle("off-home", path !== "/");
    for (const link of document.querySelectorAll("#sections a")) {
      if (link.pathname === path) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    document.title = PAGES[path].title;
    if (signedIn === null) return;
    const signedOut = path === "/" ? null : "gate";
    const name = signedIn ? PAGES[path].view : signedOut;
    for (const view of views) view.hidden = view.dataset.view !== name;
  }

  // Results and errors belong to the visit that caused them. The verdict on an open
  // question stays with it, and so does a message about work still running.
  function tidy() {
    const left = views.filter((view) => !view.hidden);
    const done = ".status.is-error, .status.is-correct:not(#message)";
    const nodes = [document.getElementById("page-status")];
    for (const view of left) nodes.push(...view.querySelectorAll(done));
    for (const node of nodes) {
      node.textContent = "";
      node.className = "status";
    }
  }

  function swap(top) {
    tidy();
    apply();
    const view = views.find((item) => !item.hidden);
    if (!view) return window.scrollTo(0, top);
    // Coming back is not the same as appearing: skip the entrance animations.
    for (const animation of view.getAnimations({ subtree: true })) {
      if (animation.animationName === "fade-in") animation.finish();
    }
    view.querySelector("h1").focus({ preventScroll: true });
    window.scrollTo(0, top);
  }

  // Resolves once the new page is in the document, before any fade has finished.
  function show(top = 0) {
    if (!document.startViewTransition || calm.matches) {
      swap(top);
      return Promise.resolve();
    }
    const transition = document.startViewTransition(() => swap(top));
    // A quicker click skips the fade, which is fine.
    transition.ready.catch(() => {});
    transition.finished.catch(() => {});
    return transition.updateCallbackDone;
  }

  function push(path) {
    scrolls.set(entry, window.scrollY);
    entry = ++last;
    history.pushState({ entry }, "", path);
  }

  function go(path) {
    if (path !== location.pathname) push(path);
    return show();
  }

  history.scrollRestoration = "manual";
  history.replaceState({ entry }, "");

  window.addEventListener("popstate", () => {
    scrolls.set(entry, window.scrollY);
    entry = history.state?.entry ?? 0;
    last = Math.max(last, entry);
    show(scrolls.get(entry) ?? 0);
  });

  // Only a plain click is ours; new tab, new window and downloads stay with the browser.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    const modified = event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;
    if (!link || event.defaultPrevented || event.button !== 0 || modified) return;
    if (link.target || link.hasAttribute("download") || link.origin !== location.origin) return;
    if (!Object.hasOwn(PAGES, link.pathname)) return;
    event.preventDefault();
    go(link.pathname);
  });

  // `path` moves there in the same step, so logging out never shows the page in between.
  function auth(loggedIn, path) {
    signedIn = loggedIn;
    if (path && path !== location.pathname) push(path);
    apply();
  }

  apply();
  return { go, auth };
})();

// The home page's lines. Anything not loaded keeps its plain description, never a zero.
const HOME_PLAIN = new Map(
  ["home-due", "home-notes-status", "home-progress-status"].map((id) => [
    id,
    document.getElementById(id).textContent,
  ]),
);

function showHome({ session, progress, decks, synced }) {
  const set = (id, text) => {
    document.getElementById(id).textContent = text ?? HOME_PLAIN.get(id);
  };
  const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;
  const unfinished = session && session.status !== "completed";
  document.getElementById("home-practise").textContent = unfinished
    ? "Continue your question"
    : "Start practising";

  const due = progress?.due_count;
  const dueText = due ? `${plural(due, "skill")} due for review.` : "Nothing is due for review.";
  set("home-due", progress ? dueText : null);

  let started = null;
  if (progress) {
    const count = progress.skills.filter((row) => row.attempts).length;
    started = `${count} of ${progress.skills.length} skills started`;
    if (due) started = `${plural(due, "skill")} due, ${count} started`;
    else if (!count) started = "No skills started yet";
  }
  set("home-progress-status", started);

  let notes = null;
  let target = "/app/notes";
  if (decks?.length) {
    const questions = decks.reduce((sum, deck) => sum + deck.questions, 0);
    notes = `${plural(decks.length, "deck")}, ${plural(questions, "question")}`;
  } else if (synced === 0) {
    notes = "Sync your notes to begin";
    target = "/app/settings";
  } else if (decks && synced) {
    notes = "No decks yet";
  }
  set("home-notes-status", notes);
  document.getElementById("home-notes").setAttribute("href", target);
}
