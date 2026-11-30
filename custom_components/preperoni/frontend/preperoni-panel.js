// Shows the Preperoni app in an iframe and hands it HA's access token,
// so the app needs no login of its own.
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

  _sync() {
    if (!this._menu) return;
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
