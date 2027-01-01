// Message logic of preperoni-panel.js with minimal DOM stubs.
import test from "node:test";
import assert from "node:assert/strict";

const APP = "https://app.example";
let registered;
const listeners = [];
globalThis.HTMLElement = class { style = {}; };
globalThis.customElements = { define: (n, c) => (registered = [n, c]) };
globalThis.window = { addEventListener: (t, f) => listeners.push(f), removeEventListener() {}, location: { search: "" } };
const sent = [];
const frame = { contentWindow: { postMessage: (m, o) => sent.push([m, o]) }, style: {}, setAttribute() {} };
globalThis.document = {
  createElement: (tag) => (tag === "iframe" ? frame : { tag, style: {}, appendChild() {} }),
};

await import("../../custom_components/preperoni/frontend/preperoni-panel.js");

function make(auth) {
  listeners.length = 0;
  const el = new registered[1]();
  el.attachShadow = () => ({ appendChild() {} });
  el.panel = { config: { app_url: APP + "/" } };
  el.hass = { auth };
  el.connectedCallback();
  return el;
}
const send = (source, origin, type = "preperoni:token-request") =>
  Promise.all(listeners.map((f) => f({ source, origin, data: { type } })));
const tick = () => new Promise((r) => setTimeout(r, 0));

test("defines the element", () => assert.equal(registered[0], "preperoni-panel"));

test("replies to the app window and origin", async () => {
  sent.length = 0;
  make({ expired: false, accessToken: "T", data: { expires: 5, hassUrl: "http://ha" } });
  await send(frame.contentWindow, APP);
  await tick();
  assert.deepEqual(sent, [[{ type: "preperoni:token", accessToken: "T", expires: 5, hassUrl: "http://ha" }, APP]]);
});

test("ignores other origin and other window", async () => {
  sent.length = 0;
  make({ expired: false, accessToken: "T", data: {} });
  await send(frame.contentWindow, "https://evil.example");
  await send({}, APP);
  await tick();
  assert.equal(sent.length, 0);
});

test("refreshes an expired token first", async () => {
  sent.length = 0;
  const auth = {
    expired: true, accessToken: "old", data: { expires: 1, hassUrl: "h" },
    async refreshAccessToken() { auth.accessToken = "new"; auth.expired = false; },
  };
  make(auth);
  await send(frame.contentWindow, APP);
  await tick();
  assert.equal(sent[0][0].accessToken, "new");
});

test("replies with token-error when refresh fails", async () => {
  sent.length = 0;
  make({ expired: true, data: {}, async refreshAccessToken() { throw new Error("nope"); } });
  await send(frame.contentWindow, APP);
  await tick();
  assert.equal(sent[0][0].type, "preperoni:token-error");
  assert.equal(sent[0][0].message, "nope");
  assert.equal(sent[0][1], APP);
});

test("shows HA's menu button only on narrow screens", () => {
  const el = make({ expired: false, accessToken: "T", data: {} });
  el.narrow = true;
  assert.equal(el._bar.style.display, "flex");
  assert.equal(el._menu.narrow, true);
  assert.equal(el._menu.hass, el.hass);
  el.narrow = false;
  assert.equal(el._bar.style.display, "none");
});
