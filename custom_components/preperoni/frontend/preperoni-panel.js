// Shows the Preperoni app in an iframe and hands it HA's access token,
// so the app needs no login of its own. With ?pair in the address it pairs the tablets instead.
const PAIRING = `
<style>
  main { max-width: 420px; margin: 0 auto; padding: 24px 16px; font-size: 16px; line-height: 1.4; color: var(--primary-text-color); }
  section { background: var(--card-background-color); border-radius: 12px; padding: 20px; margin-bottom: 16px; }
  h1 { font-size: 22px; margin: 0 0 4px; } h2 { font-size: 17px; margin: 0 0 8px; }
  p { margin: 0 0 14px; }
  input, button { box-sizing: border-box; font: inherit; width: 100%; min-height: 48px; border-radius: 12px; border: 1px solid var(--divider-color); }
  input { font-size: 24px; letter-spacing: .1em; text-align: center; text-transform: uppercase; color: inherit; background: none; }
  button { margin-top: 10px; font-weight: 600; cursor: pointer; color: var(--primary-text-color); background: none; }
  button.main { color: var(--text-primary-color); background: var(--primary-color); }
  button:disabled { opacity: .5; }
  ul { list-style: none; margin: 0; padding: 0; }
  li { display: flex; align-items: center; gap: 12px; padding: 8px 0; } li div { flex: 1; }
  li small { display: block; color: var(--secondary-text-color); } li button { width: auto; margin: 0; padding: 0 16px; }
  #note { min-height: 22px; margin: 10px 0 0; } .bad { color: var(--error-color); }
  [hidden] { display: none !important; }
</style>
<main>
  <section>
    <h1>Pair a tablet</h1>
    <form id="ask">
      <p>Open the recipe app on the tablet and type the code that it shows.</p>
      <input id="code" aria-label="Code on the tablet" placeholder="BCDF-GHJK" maxlength="12" autocomplete="off" autocapitalize="characters" spellcheck="false" required>
      <button class="main">Continue</button>
    </form>
    <div id="confirm" hidden>
      <p>Continue only if you hold the <b class="name"></b>. It can then read and edit the recipes, also away from home.</p>
      <button id="yes" class="main">Pair the <span class="name"></span></button>
      <button id="no">Cancel</button>
    </div>
    <p id="note" role="status"></p>
  </section>
  <section id="paired" hidden>
    <h2>Paired tablets</h2>
    <ul></ul>
  </section>
</main>`;

/** The page that approves and removes tablets. `call` sends a body to Home Assistant, or asks for the list. */
function pairing(call) {
  const page = document.createElement("div");
  Object.assign(page.style, { flex: "1", overflow: "auto" });
  page.innerHTML = PAIRING;
  const $ = (s) => page.querySelector(s);
  const note = (text, bad) => { $("#note").textContent = text; $("#note").className = bad ? "bad" : ""; };
  const show = (name) => {
    $("#ask").hidden = !!name;
    $("#confirm").hidden = !name;
    page.querySelectorAll(".name").forEach((e) => (e.textContent = name || ""));
  };
  const run = async (button, work) => {
    button.disabled = true;
    try {
      await work();
    } catch (err) {
      show();
      note((err && err.body && err.body.message) || "Home Assistant does not answer.", true);
    }
    button.disabled = false;
  };
  const list = (tablets) => {
    $("#paired").hidden = !tablets.length;
    $("#paired ul").replaceChildren(...tablets.map((t) => {
      const [row, text, more, button] = ["li", "div", "small", "button"].map((n) => document.createElement(n));
      more.textContent = `Since ${new Date(t.since).toLocaleDateString()}${t.by ? `, by ${t.by}` : ""}`;
      text.append(t.name, more);
      button.textContent = "Remove";
      button.onclick = () => run(button, async () => { list(await call({ remove: t.name })); note(`The ${t.name} has no access now.`); });
      row.append(text, button);
      return row;
    }));
  };
  $("#ask").onsubmit = (event) => {
    event.preventDefault();
    note("");
    run($("#ask button"), async () => show((await call({ code: $("#code").value })).name));
  };
  $("#no").onclick = () => show();
  $("#yes").onclick = () => run($("#yes"), async () => {
    const name = $("#yes .name").textContent;
    list(await call({ code: $("#code").value, yes: true }));
    show();
    $("#code").value = "";
    note(`The ${name} is paired.`);
  });
  run($("#ask button"), async () => list(await call()));
  return page;
}

class PreperoniPanel extends HTMLElement {
  connectedCallback() {
    if (this._frame) return;
    this._origin = new URL(this.panel.config.app_url).origin;
    this._frame = document.createElement("iframe");
    this._frame.setAttribute("allow", "clipboard-write");
    this._frame.setAttribute("src", `${this._origin}/?embed=1`);
    Object.assign(this._frame.style, { width: "100%", height: "100%", border: "0", display: "block", flex: "1" });
    // On narrow screens HA hides the sidebar; its menu button is the only way back.
    this._menu = document.createElement("ha-menu-button");
    this._bar = document.createElement("div");
    Object.assign(this._bar.style, { height: "56px", display: "flex", alignItems: "center", padding: "0 4px" });
    this._bar.appendChild(this._menu);
    Object.assign(this.style, { display: "flex", flexDirection: "column", height: "100vh" });
    this._onMessage = (event) => this._handle(event);
    window.addEventListener("message", this._onMessage);
    const root = this.attachShadow({ mode: "open" });
    root.appendChild(this._bar);
    root.appendChild(this._frame);
    this._root = root;
    this._sync();
  }

  set hass(value) {
    this._hass = value;
    this._sync();
  }

  get hass() {
    return this._hass;
  }

  set narrow(value) {
    this._narrow = value;
    this._sync();
  }

  // Home Assistant sets it when the address changes, also while the panel is open.
  set route(value) {
    this._sync();
  }

  _sync() {
    if (!this._menu) return;
    const pair = new URLSearchParams(window.location.search).has("pair");
    if (pair && !this._pairing && this._hass) {
      this._pairing = pairing((body) => this._hass.callApi(body ? "POST" : "GET", "preperoni/tablets", body));
      this._root.appendChild(this._pairing);
    } else if (!pair && this._pairing) {
      this._pairing.remove();
      this._pairing = undefined;
    }
    this._frame.style.display = pair ? "none" : "block";
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    this._bar.style.display = this._narrow ? "flex" : "none";
  }

  disconnectedCallback() {
    window.removeEventListener("message", this._onMessage);
  }

  async _handle(event) {
    // Only our iframe at the app origin may ask for the token.
    if (event.source !== this._frame.contentWindow || event.origin !== this._origin) return;
    if (!event.data || event.data.type !== "preperoni:token-request") return;
    let reply;
    try {
      const auth = this.hass.auth;
      if (auth.expired) await auth.refreshAccessToken();
      reply = {
        type: "preperoni:token",
        accessToken: auth.accessToken,
        expires: auth.data.expires,
        hassUrl: auth.data.hassUrl,
      };
    } catch (err) {
      reply = { type: "preperoni:token-error", message: String((err && err.message) || err) };
    }
    this._frame.contentWindow.postMessage(reply, this._origin);
  }
}

customElements.define("preperoni-panel", PreperoniPanel);
