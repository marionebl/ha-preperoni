// Shows the Preperoni app in an iframe and hands it HA's access token,
// so the app needs no login of its own.
class PreperoniPanel extends HTMLElement {
  connectedCallback() {
    if (this._frame) return;
    this._origin = new URL(this.panel.config.app_url).origin;
    this._frame = document.createElement("iframe");
    this._frame.setAttribute("allow", "clipboard-write");
    this._frame.setAttribute("src", `${this._origin}/?embed=1`);
    Object.assign(this._frame.style, { width: "100%", height: "100vh", border: "0", display: "block" });
    this._onMessage = (event) => this._handle(event);
    window.addEventListener("message", this._onMessage);
    this.attachShadow({ mode: "open" }).appendChild(this._frame);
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
