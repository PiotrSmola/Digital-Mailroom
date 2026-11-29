// The live-updates WebSocket client (docs/api/events.md): one socket while signed in,
// application-level heartbeat, reconnect with backoff, and a clear end on 4401.
// It knows nothing about TanStack Query; src/api/liveUpdates.ts turns its messages into
// cache invalidations.
import { WS_CLOSE, type DocumentEvent, type WsServerMessage } from '../api/types';

/**
 * - `connecting`: the first attempt is under way.
 * - `open`: subscribed (after `hello`).
 * - `reconnecting`: the socket dropped; the next attempt is scheduled.
 * - `unavailable`: several attempts failed before ever opening (usually the Origin is not
 *   allowed); still retrying, but the panel shows a quiet notice.
 * - `offline`: the browser is offline; waiting for the `online` event.
 * - `closed`: stopped (signed out, or the server said 4401).
 */
export interface HelloInfo {
  reconnect: boolean;
  userChanged: boolean;
}

/** Close reason of the server's 1000 when the user's role or department changed (events.md). */
export const USER_CHANGED_REASON = 'user_changed';

export type LiveSocketState = 'connecting' | 'open' | 'reconnecting' | 'unavailable' | 'offline' | 'closed';

export interface LiveSocketOptions {
  /** Absolute ws(s):// URL. */
  url: string;
  /** Document events. */
  onEvent: (event: DocumentEvent) => void;
  /**
   * Every `hello`, the first one included (`reconnect: true` when it follows a reconnect;
   * `userChanged: true` when the server closed the previous socket because the user's role
   * or department changed). The subscription is live from here on; the panel refetches
   * everything on each one.
   */
  onHello?: (info: HelloInfo) => void;
  /** The server closed with 4401: the session ended. No reconnect follows. */
  onUnauthorized: () => void;
  onStateChange?: (state: LiveSocketState) => void;
  /** Injection points for tests. */
  createSocket?: (url: string) => WebSocket;
  random?: () => number;
  log?: (message: string, detail?: unknown) => void;
}

/** Reconnect delays (events.md, "Backoff"); the last one repeats. */
export const BACKOFF_MS = [1_000, 2_000, 4_000, 8_000, 16_000, 30_000] as const;
/** +-20 % jitter on every delay. */
export const JITTER = 0.2;
/** A connection that stayed open this long resets the backoff. */
export const STABLE_AFTER_MS = 30_000;
/** Nothing received for this long: the socket is dead. */
export const SILENCE_TIMEOUT_MS = 60_000;
/** Consecutive failures before ever opening, after which the state is `unavailable`. */
export const UNAVAILABLE_AFTER = 3;

export function backoffDelay(attempt: number, random: () => number = Math.random): number {
  const base = BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)] ?? 30_000;
  return Math.round(base * (1 - JITTER + 2 * JITTER * random()));
}

/** The /ws URL on the page's own origin (ws: for http:, wss: for https:). */
export function liveSocketUrl(location: Location = window.location): string {
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${location.host}/ws`;
}

function parseMessage(data: unknown): WsServerMessage | null {
  if (typeof data !== 'string') return null;
  try {
    const message = JSON.parse(data) as unknown;
    if (message !== null && typeof message === 'object' && 'type' in message) {
      return message as WsServerMessage;
    }
  } catch {
    // Not JSON: ignored (the server never sends that).
  }
  return null;
}

export class LiveSocket {
  private readonly options: LiveSocketOptions;
  private socket: WebSocket | null = null;
  private state: LiveSocketState = 'closed';
  private stopped = true;
  /** Index into BACKOFF_MS for the next reconnect. */
  private attempt = 0;
  /** Failures in a row of sockets that never opened. */
  private failedBeforeOpen = 0;
  private helloCount = 0;
  /** The last socket was closed by the server with `1000 user_changed`. */
  private userChanged = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | undefined;
  private silenceTimer: ReturnType<typeof setTimeout> | undefined;
  private stableTimer: ReturnType<typeof setTimeout> | undefined;
  private readonly handleOnline = () => {
    if (this.stopped || this.state !== 'offline') return;
    this.connect();
  };

  constructor(options: LiveSocketOptions) {
    this.options = options;
  }

  get currentState(): LiveSocketState {
    return this.state;
  }

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.attempt = 0;
    this.failedBeforeOpen = 0;
    this.helloCount = 0;
    this.userChanged = false;
    window.addEventListener('online', this.handleOnline);
    this.setState('connecting');
    this.connect();
  }

  /** Closes the socket normally (1000) and stops reconnecting. */
  stop(): void {
    this.stopped = true;
    window.removeEventListener('online', this.handleOnline);
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    if (socket && socket.readyState < WebSocket.CLOSING) socket.close(WS_CLOSE.normal);
    this.setState('closed');
  }

  private setState(state: LiveSocketState): void {
    if (state === this.state) return;
    this.state = state;
    this.options.onStateChange?.(state);
  }

  private clearTimers(): void {
    clearTimeout(this.reconnectTimer);
    clearTimeout(this.silenceTimer);
    clearTimeout(this.stableTimer);
  }

  private connect(): void {
    if (this.stopped) return;
    if (typeof navigator !== 'undefined' && !navigator.onLine) {
      this.setState('offline');
      return;
    }
    const create = this.options.createSocket ?? ((url: string) => new WebSocket(url));
    let socket: WebSocket;
    try {
      socket = create(this.options.url);
    } catch (error) {
      this.options.log?.('live socket: could not be created', error);
      this.scheduleReconnect(false);
      return;
    }
    this.socket = socket;
    let opened = false;

    socket.addEventListener('open', () => {
      if (socket !== this.socket) return;
      opened = true;
      this.failedBeforeOpen = 0;
      this.armSilenceTimer();
      // A connection that lasts resets the backoff.
      this.stableTimer = setTimeout(() => {
        this.attempt = 0;
      }, STABLE_AFTER_MS);
    });

    socket.addEventListener('message', (event: MessageEvent) => {
      if (socket !== this.socket) return;
      this.armSilenceTimer();
      const message = parseMessage(event.data);
      if (!message) return;
      switch (message.type) {
        case 'hello':
          this.helloCount += 1;
          this.setState('open');
          this.options.onHello?.({ reconnect: this.helloCount > 1, userChanged: this.userChanged });
          this.userChanged = false;
          break;
        case 'ping':
          socket.send(JSON.stringify({ type: 'pong' }));
          break;
        case 'document.created':
        case 'document.status_changed':
        case 'document.removed':
          this.options.onEvent(message);
          break;
        default:
          this.options.log?.('live socket: unknown message', message);
      }
    });

    socket.addEventListener('close', (event: CloseEvent) => {
      if (socket !== this.socket) return;
      this.socket = null;
      clearTimeout(this.silenceTimer);
      clearTimeout(this.stableTimer);
      if (this.stopped) return;
      if (event.code === WS_CLOSE.notAuthenticated) {
        this.stop();
        this.options.onUnauthorized();
        return;
      }
      if (event.code === WS_CLOSE.normal && event.reason === USER_CHANGED_REASON) this.userChanged = true;
      if (event.code === WS_CLOSE.invalidMessage) {
        this.options.log?.('live socket: the server refused a client message (4400)');
      }
      // A normal close by the server (1000) means the user's role or department changed
      // (events.md, reason `user_changed`): reconnect, and the next `hello` refetches
      // everything under the new scope. The panel needs the socket while signed in, so
      // any other drop reconnects the same way.
      this.scheduleReconnect(opened);
    });
  }

  private armSilenceTimer(): void {
    clearTimeout(this.silenceTimer);
    this.silenceTimer = setTimeout(() => {
      // Nothing for 60 s: treat the socket as dead, close it and reconnect.
      const socket = this.socket;
      this.socket = null;
      socket?.close(WS_CLOSE.normal);
      this.scheduleReconnect(true);
    }, SILENCE_TIMEOUT_MS);
  }

  private scheduleReconnect(wasOpen: boolean): void {
    if (this.stopped) return;
    clearTimeout(this.reconnectTimer);
    if (!wasOpen) this.failedBeforeOpen += 1;
    this.setState(this.failedBeforeOpen >= UNAVAILABLE_AFTER ? 'unavailable' : 'reconnecting');
    const delay = backoffDelay(this.attempt, this.options.random);
    this.attempt = Math.min(this.attempt + 1, BACKOFF_MS.length - 1);
    this.reconnectTimer = setTimeout(() => {
      this.connect();
    }, delay);
  }
}
