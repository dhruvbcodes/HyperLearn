"use strict";

// Draws one card per question from the JSON block. Text only: nothing is parsed as HTML.
const ATTRIBUTES = {
  "data-provider-id": "provider_id",
  "data-version": "version",
  "data-topic": "topic",
  "data-skill": "skill",
  "data-difficulty": "difficulty",
  "data-ordered": "ordered",
  "data-datasets": "datasets",
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function card(question) {
  const article = element("article", "question");
  for (const [attribute, field] of Object.entries(ATTRIBUTES)) {
    article.setAttribute(attribute, String(question[field]));
  }
  article.append(element("h2", "title", `${question.skill} (${question.difficulty})`));
  article.append(element("p", "prompt", question.prompt));
  const reference = element("pre", "reference", question.reference_sql);
  article.append(reference);
  const hints = element("ol", "hints");
  for (const hint of question.hints) hints.append(element("li", "hint", hint));
  article.append(hints);
  return article;
}

const data = JSON.parse(document.getElementById("data").textContent);
document.getElementById("questions").append(...data.map(card));
