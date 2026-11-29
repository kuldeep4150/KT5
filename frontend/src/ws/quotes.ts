/* Live price socket (docs/market-data-api.md): reconnect with backoff, subscribe,
 * authenticate for the active account's group pricing, measure latency. */
import { api } from "../api/client";
import { journal } from "../store/journal";
import { useMarket } from "../store/market";

export class QuoteSocket {
  private ws: WebSocket | null = null;
  private login: number | null = null;
  private backoff = 500;
  private stopped = false;
  private pingTimer: ReturnType<typeof setInterval> | undefined;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private lastPong = 0;

  constructor(private url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/quotes`) {}

  start(login: number | null) {
    this.stopped = false;
    this.login = login;
    this.connect();
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.retryTimer);
    clearInterval(this.pingTimer);
    this.ws?.close();
    this.ws = null;
  }

  /** Switch pricing to another account's group. */
  setAccount(login: number | null) {
    if (login === this.login) return;
    this.login = login;
    this.auth();
  }

  private send(obj: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(obj));
  }

  private auth() {
    const token = api.accessToken;
    if (this.login !== null && token) this.send({ op: "auth", token, login: this.login });
  }

  private connect() {
    if (this.stopped) return;
    useMarket.getState().setFeed("connecting");
    const ws = new WebSocket(this.url);
    this.ws = ws;
    ws.onmessage = (ev) => this.onMessage(JSON.parse(ev.data));
    ws.onclose = () => {
      if (this.ws !== ws) return;
      clearInterval(this.pingTimer);
      if (this.stopped) return;
      if (useMarket.getState().feed === "online") journal("error", "Feed", "price connection lost");
      useMarket.getState().setFeed("offline");
      this.retryTimer = setTimeout(() => this.connect(), this.backoff);
      this.backoff = Math.min(this.backoff * 2, 10_000);
    };
  }

  private onMessage(m: { t: string; [k: string]: any }) {
    const market = useMarket.getState();
    switch (m.t) {
      case "welcome":
        this.backoff = 500;
        market.setFeed("online");
        journal("ok", "Feed", "price connection established");
        this.auth();
        this.send({ op: "subscribe", symbols: m.symbols });
        this.lastPong = Date.now();
        clearInterval(this.pingTimer);
        this.pingTimer = setInterval(() => {
          // a half-open socket never closes by itself: reconnect if pongs stop
          if (Date.now() - this.lastPong > 15_000) this.ws?.close();
          else this.send({ op: "ping", id: Date.now() });
        }, 5000);
        this.send({ op: "ping", id: Date.now() });
        break;
      case "authed":
        journal("info", "Feed", `pricing: group ${m.group}`);
        market.setTradable(m.symbols);
        this.send({ op: "subscribe", symbols: m.symbols });
        break;
      case "q":
        market.applyQuotes(m.q);
        break;
      case "pong":
        this.lastPong = Date.now();
        if (typeof m.id === "number") market.setPing(Math.max(0, Date.now() - m.id));
        break;
      case "error":
        if (m.code === "INVALID_TOKEN") void api.refresh().then((ok) => ok && this.auth());
        else journal("warn", "Feed", `${m.code}: ${m.msg}`);
        break;
    }
  }
}
